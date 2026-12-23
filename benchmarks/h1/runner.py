"""Runner isolado e avaliador de veredito para o Experimento A/B da H1."""

from __future__ import annotations

import argparse
import contextlib
import difflib
import gc
import hashlib
import json
import math
import os
import re
import shutil
import sqlite3
import stat
import statistics
import subprocess
import sys
import tempfile
import time
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

BASE_SHA = "f7b71d94c670dc3b573e82058273bfbb2a4a41eb"
PROTOCOL_VERSION = "h1-v1.4"
FROZEN_MODEL = "openrouter/anthropic/claude-sonnet-5.6"
DEFAULT_PROJECT_ID = "prj_ced2e27d0084"
MAX_REWORK_ROUNDS = 2
DEFAULT_TIMEOUT_SECONDS = 300

VerdictType = Literal["GANHO_REAL_COMPROVADO", "FALHA_HONESTA", "INCONCLUSIVO"]
RunStatusType = Literal[
    "completed",
    "process_error",
    "timeout",
    "startup_error",
    "interrupted",
    "scope_violation",
]

TASK_SPECS: dict[str, dict[str, Any]] = {
    "T1": {
        "order": ("without_cockpit", "with_cockpit"),
        "targets": ["src/cockpit/export/renderer.py"],
        "subsystem_tests": [
            "tests/test_renderer.py",
            "tests/test_progressive_disclosure_contract.py",
        ],
    },
    "T2": {
        "order": ("with_cockpit", "without_cockpit"),
        "targets": [
            "src/cockpit/services/observability_correlation.py",
            "src/cockpit/services/observability_summary.py",
            "src/cockpit/api/evolution_routes.py",
        ],
        "subsystem_tests": [
            "tests/test_observability_summary.py",
            "tests/test_observability_correlation.py",
        ],
    },
    "T3": {
        "order": ("without_cockpit", "with_cockpit"),
        "targets": [
            "src/cockpit/services/egress_governance.py",
            "src/cockpit/services/agent_gateway.py",
            "src/cockpit/services/agent_proposal.py",
        ],
        "subsystem_tests": [
            "tests/test_egress_governance.py",
            "tests/test_propose_egress_gate.py",
        ],
    },
    "T4": {
        "order": ("with_cockpit", "without_cockpit"),
        "targets": [
            "src/cockpit/ingestion/skill_resources.py",
            "src/cockpit/services/skill_resource_governance.py",
            "src/cockpit/api/app.py",
        ],
        "subsystem_tests": [
            "tests/test_skill_resources_security.py",
            "tests/test_skill_resource_governance.py",
            "tests/test_api_n3_resources.py",
        ],
    },
    "T5": {
        "order": ("without_cockpit", "with_cockpit"),
        "targets": [
            "src/cockpit/services/planner.py",
            "src/cockpit/services/compiler.py",
        ],
        "subsystem_tests": [
            "tests/test_controlled_planning.py",
            "tests/test_compiler_v03.py",
        ],
    },
}

_WIN_USER_PATH_RE = re.compile(
    r"(?:[A-Za-z]:)?(?:\\+|/+)Users(?:\\+|/+)[^\s\"'`]+", re.IGNORECASE
)
_POSIX_HOME_RE = re.compile(r"/(?:home|Users)/[^\s\"'`]+")
_SECRET_KEY_RE = re.compile(
    r"\b(?:sk-or-v1-[A-Za-z0-9_\-]+|AIza[A-Za-z0-9_\-]+|gsk_[A-Za-z0-9_\-]+|sk-[A-Za-z0-9_\-]+)"
)


def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _is_strict_non_neg_int(val: Any) -> bool:
    return isinstance(val, int) and not isinstance(val, bool) and val >= 0


def _is_strict_non_neg_number(val: Any) -> bool:
    return (
        isinstance(val, (int, float))
        and not isinstance(val, bool)
        and math.isfinite(float(val))
        and float(val) >= 0.0
    )


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def sanitize_text(text: str) -> str:
    """Remove caminhos locais de usuário e segredos antes de persistir saídas."""
    cleaned = _WIN_USER_PATH_RE.sub("<USER_PATH>", text)
    cleaned = _POSIX_HOME_RE.sub("<USER_PATH>", cleaned)
    return _SECRET_KEY_RE.sub("<REDACTED_KEY>", cleaned)


def _extract_error_detail(returncode: int, stdout: str, stderr: str) -> str:
    parts: list[str] = []
    last_err = ""
    for line in stdout.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        try:
            ev = json.loads(stripped)
        except json.JSONDecodeError:
            continue
        if isinstance(ev, dict) and ev.get("type") == "error":
            err_obj = ev.get("error")
            if isinstance(err_obj, dict):
                last_err = str(err_obj.get("message") or err_obj)
            else:
                last_err = str(err_obj)
    if last_err:
        parts.append(f"ndjson_error={last_err}")
    stderr_lines = [ln.strip() for ln in stderr.splitlines() if ln.strip()]
    if stderr_lines:
        parts.append("stderr=" + " | ".join(stderr_lines[-3:]))
    detail = sanitize_text("; ".join(parts))[:500]
    return f"exit_code={returncode}: {detail}" if detail else f"exit_code={returncode}"


@dataclass(frozen=True)
class ParsedNdjsonMetrics:
    """Métricas agregadas de múltiplos eventos ``step_finish`` (fail-closed)."""

    tokens_source: Literal["PROVIDER_REPORTED", "UNAVAILABLE"]
    cost_source: Literal["PROVIDER_REPORTED", "UNAVAILABLE"]
    input_uncached: int | None
    cache_read: int | None
    cache_write: int | None
    output: int | None
    reasoning: int | None
    actual_tokens: int | None
    total_tokens_with_cache: int | None
    cost_usd: float | None
    step_count: int
    provider_used: bool = False
    unreported_fields: tuple[str, ...] = ()
    error_reason: str = ""


def _unavailable_metrics(reason: str, *, provider_used: bool = False) -> ParsedNdjsonMetrics:
    return ParsedNdjsonMetrics(
        tokens_source="UNAVAILABLE",
        cost_source="UNAVAILABLE",
        input_uncached=None,
        cache_read=None,
        cache_write=None,
        output=None,
        reasoning=None,
        actual_tokens=None,
        total_tokens_with_cache=None,
        cost_usd=None,
        step_count=0,
        provider_used=provider_used,
        error_reason=reason,
    )


_UTILIZATION_EVENT_TYPES = frozenset(
    {"step_start", "step_finish", "text", "reasoning", "tool_use"}
)


def parse_multistep_ndjson(raw_stdout: str) -> ParsedNdjsonMetrics:
    """Soma todos os ``step_finish`` do NDJSON classificando tokens e custo de forma independente."""
    step_count = 0
    total_in = 0
    total_out = 0
    total_cache_read = 0
    total_cache_write = 0
    total_reasoning = 0
    total_cost = 0.0

    provider_used = False
    any_cache_read_reported = False
    any_cache_write_reported = False
    any_reasoning_reported = False
    tokens_invalid = False
    any_tokens_reported = False
    any_cost_reported = False
    cost_invalid = False
    tokens_error_reason = ""
    unreported: set[str] = set()

    for line in raw_stdout.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        try:
            event = json.loads(stripped)
        except json.JSONDecodeError:
            return _unavailable_metrics("malformed_ndjson_line", provider_used=provider_used)
        if not isinstance(event, dict):
            return _unavailable_metrics("non_object_ndjson_event", provider_used=provider_used)
        ev_type = event.get("type")
        if ev_type in _UTILIZATION_EVENT_TYPES:
            provider_used = True
        if ev_type != "step_finish":
            continue

        part = event.get("part")
        if not isinstance(part, dict):
            return _unavailable_metrics("step_finish_missing_part", provider_used=provider_used)

        if "cost" in part and part["cost"] is not None:
            if not _is_strict_non_neg_number(part["cost"]):
                cost_invalid = True
            else:
                total_cost += float(part["cost"])
                any_cost_reported = True
        else:
            cost_invalid = True

        tokens = part.get("tokens")
        if not isinstance(tokens, dict):
            tokens_invalid = True
            tokens_error_reason = tokens_error_reason or "step_finish_missing_tokens"
            continue

        inp = tokens.get("input")
        out = tokens.get("output")
        if not _is_strict_non_neg_int(inp) or not _is_strict_non_neg_int(out):
            tokens_invalid = True
            tokens_error_reason = tokens_error_reason or "invalid_input_or_output_tokens"
            continue

        if "reasoning" in tokens and tokens["reasoning"] is not None:
            if not _is_strict_non_neg_int(tokens["reasoning"]):
                tokens_invalid = True
                tokens_error_reason = tokens_error_reason or "invalid_reasoning_tokens"
                continue
            total_reasoning += tokens["reasoning"]
            any_reasoning_reported = True
        else:
            unreported.add("reasoning")

        if "cache" in tokens and tokens["cache"] is not None:
            cache = tokens["cache"]
            if not isinstance(cache, dict):
                tokens_invalid = True
                tokens_error_reason = tokens_error_reason or "invalid_cache_object"
                continue
            if "read" in cache and cache["read"] is not None:
                if not _is_strict_non_neg_int(cache["read"]):
                    tokens_invalid = True
                    tokens_error_reason = tokens_error_reason or "invalid_cache_read_tokens"
                    continue
                total_cache_read += cache["read"]
                any_cache_read_reported = True
            else:
                unreported.add("cache.read")
            if "write" in cache and cache["write"] is not None:
                if not _is_strict_non_neg_int(cache["write"]):
                    tokens_invalid = True
                    tokens_error_reason = tokens_error_reason or "invalid_cache_write_tokens"
                    continue
                total_cache_write += cache["write"]
                any_cache_write_reported = True
            else:
                unreported.add("cache.write")
        else:
            unreported.update({"cache.read", "cache.write"})

        step_count += 1
        any_tokens_reported = True
        total_in += inp
        total_out += out

    cost_source: Literal["PROVIDER_REPORTED", "UNAVAILABLE"] = (
        "PROVIDER_REPORTED" if (any_cost_reported and not cost_invalid) else "UNAVAILABLE"
    )
    tokens_ok = any_tokens_reported and not tokens_invalid and step_count > 0
    if not tokens_ok:
        return ParsedNdjsonMetrics(
            tokens_source="UNAVAILABLE",
            cost_source=cost_source,
            input_uncached=None,
            cache_read=None,
            cache_write=None,
            output=None,
            reasoning=None,
            actual_tokens=None,
            total_tokens_with_cache=None,
            cost_usd=round(total_cost, 8) if cost_source == "PROVIDER_REPORTED" else None,
            step_count=step_count,
            provider_used=provider_used,
            error_reason=tokens_error_reason or "no_step_finish_events",
        )

    actual = total_in + total_cache_write + total_out + total_reasoning
    return ParsedNdjsonMetrics(
        tokens_source="PROVIDER_REPORTED",
        cost_source=cost_source,
        input_uncached=total_in,
        cache_read=total_cache_read if any_cache_read_reported else None,
        cache_write=total_cache_write if any_cache_write_reported else None,
        output=total_out,
        reasoning=total_reasoning if any_reasoning_reported else None,
        actual_tokens=actual,
        total_tokens_with_cache=actual + total_cache_read,
        cost_usd=round(total_cost, 8) if cost_source == "PROVIDER_REPORTED" else None,
        step_count=step_count,
        provider_used=provider_used,
        unreported_fields=tuple(sorted(unreported)),
    )


def evaluate_h1_verdict(runs: list[dict[str, Any]]) -> dict[str, Any]:
    """Valida os 5 pares completos (10 execuções) e calcula o veredito oficial da H1."""
    expected_tasks = set(TASK_SPECS.keys())
    expected_arms = ("without_cockpit", "with_cockpit")

    if len(runs) != 10:
        return {
            "verdict": "INCONCLUSIVO",
            "reason": f"Amostra incompleta: esperadas 10 execuções, recebidas {len(runs)}.",
            "valid_pairs_count": 0,
        }

    by_pair: dict[tuple[str, str], dict[str, Any]] = {}
    for rec in runs:
        tid = rec.get("task_id")
        arm = rec.get("arm")
        if tid not in expected_tasks or arm not in expected_arms:
            return {
                "verdict": "INCONCLUSIVO",
                "reason": f"Registro com task_id ou arm inválido: ({tid!r}, {arm!r}).",
                "valid_pairs_count": 0,
            }
        key = (tid, arm)
        if key in by_pair:
            return {
                "verdict": "INCONCLUSIVO",
                "reason": f"Execução duplicada para o par ({tid}, {arm}).",
                "valid_pairs_count": 0,
            }
        by_pair[key] = rec

    for tid in sorted(expected_tasks):
        for arm in expected_arms:
            if (tid, arm) not in by_pair:
                return {
                    "verdict": "INCONCLUSIVO",
                    "reason": f"Par ausente para ({tid}, {arm}).",
                    "valid_pairs_count": 0,
                }

    paired_diffs: list[dict[str, Any]] = []
    without_tokens: list[int] = []
    with_tokens: list[int] = []
    without_rework: list[int] = []
    with_rework: list[int] = []
    without_successes = 0
    with_successes = 0

    for tid in sorted(expected_tasks):
        sem = by_pair[(tid, "without_cockpit")]
        com = by_pair[(tid, "with_cockpit")]
        for label, rec in (("without_cockpit", sem), ("with_cockpit", com)):
            if rec.get("tokens_source", "PROVIDER_REPORTED") != "PROVIDER_REPORTED":
                return {
                    "verdict": "INCONCLUSIVO",
                    "reason": f"Telemetria indisponível em ({tid}, {label}).",
                    "valid_pairs_count": 0,
                }
            if rec.get("scope_valid", True) is not True:
                return {
                    "verdict": "INCONCLUSIVO",
                    "reason": f"Violação de escopo em ({tid}, {label}).",
                    "valid_pairs_count": 0,
                }
            if rec.get("run_status", "completed") != "completed":
                return {
                    "verdict": "INCONCLUSIVO",
                    "reason": f"Execução não concluída ({rec.get('run_status')}) em ({tid}, {label}).",
                    "valid_pairs_count": 0,
                }
            if not isinstance(rec.get("task_succeeded"), bool):
                return {
                    "verdict": "INCONCLUSIVO",
                    "reason": f"task_succeeded inválido/ausente em ({tid}, {label}).",
                    "valid_pairs_count": 0,
                }
            if not _is_strict_non_neg_int(rec.get("actual_tokens")):
                return {
                    "verdict": "INCONCLUSIVO",
                    "reason": f"actual_tokens inválido/ausente em ({tid}, {label}).",
                    "valid_pairs_count": 0,
                }
            if not _is_strict_non_neg_int(rec.get("rework_rounds")):
                return {
                    "verdict": "INCONCLUSIVO",
                    "reason": f"rework_rounds inválido/ausente em ({tid}, {label}).",
                    "valid_pairs_count": 0,
                }

        sem_tok = int(sem["actual_tokens"])
        com_tok = int(com["actual_tokens"])
        sem_rew = int(sem["rework_rounds"])
        com_rew = int(com["rework_rounds"])
        without_tokens.append(sem_tok)
        with_tokens.append(com_tok)
        without_rework.append(sem_rew)
        with_rework.append(com_rew)
        if sem["task_succeeded"]:
            without_successes += 1
        if com["task_succeeded"]:
            with_successes += 1

        paired_diffs.append(
            {
                "task_id": tid,
                "tokens_diff": sem_tok - com_tok,
                "tokens_reduction_pct": round(
                    ((sem_tok - com_tok) / sem_tok) * 100.0 if sem_tok > 0 else 0.0,
                    2,
                ),
                "rework_diff": sem_rew - com_rew,
                "sem_succeeded": sem["task_succeeded"],
                "com_succeeded": com["task_succeeded"],
            }
        )

    without_rate = without_successes / 5.0
    with_rate = with_successes / 5.0
    med_tok_without = float(statistics.median(without_tokens))
    med_tok_with = float(statistics.median(with_tokens))
    med_rew_without = float(statistics.median(without_rework))
    med_rew_with = float(statistics.median(with_rework))

    tok_reduction_pct = (
        ((med_tok_without - med_tok_with) / med_tok_without) * 100.0
        if med_tok_without > 0
        else 0.0
    )
    rew_reduction_pct = (
        ((med_rew_without - med_rew_with) / med_rew_without) * 100.0
        if med_rew_without > 0
        else (0.0 if med_rew_with == 0 else -100.0)
    )

    all_succeeded = without_successes == 5 and with_successes == 5
    success_worsened = with_rate < without_rate
    rework_worsened = med_rew_with > med_rew_without
    tokens_worsened = med_tok_with > med_tok_without

    verdict: VerdictType
    if success_worsened:
        verdict = "FALHA_HONESTA"
    elif all_succeeded and (
        (tok_reduction_pct >= 20.0 and not rework_worsened)
        or (rew_reduction_pct >= 30.0 and not tokens_worsened)
    ):
        verdict = "GANHO_REAL_COMPROVADO"
    elif tok_reduction_pct < 10.0 and med_rew_with >= med_rew_without:
        verdict = "FALHA_HONESTA"
    else:
        verdict = "INCONCLUSIVO"

    return {
        "verdict": verdict,
        "valid_pairs_count": 5,
        "without_cockpit_success_rate": without_rate,
        "with_cockpit_success_rate": with_rate,
        "median_actual_tokens_without": med_tok_without,
        "median_actual_tokens_with": med_tok_with,
        "token_reduction_pct": round(tok_reduction_pct, 2),
        "median_rework_without": med_rew_without,
        "median_rework_with": med_rew_with,
        "rework_reduction_pct": round(rew_reduction_pct, 2),
        "median_paired_token_diff": float(
            statistics.median(d["tokens_diff"] for d in paired_diffs)
        ),
        "median_paired_rework_diff": float(
            statistics.median(d["rework_diff"] for d in paired_diffs)
        ),
        "paired_diffs": paired_diffs,
    }


_PROVIDER_ENV_ALLOWLIST: dict[str, tuple[str, ...]] = {
    "google": ("GOOGLE_GENERATIVE_AI_API_KEY", "GEMINI_API_KEY"),
    "openrouter": ("OPENROUTER_API_KEY",),
}


def _resolve_provider_credential(model: str) -> tuple[str, str]:
    """Resolve credencial estritamente pela allowlist do provedor sem vazar outras chaves."""
    provider = model.split("/", 1)[0].strip().lower() if "/" in model else ""
    allowed_keys = _PROVIDER_ENV_ALLOWLIST.get(provider)
    if not allowed_keys:
        raise RuntimeError(f"Provedor não suportado pela allowlist H1: {provider!r}.")

    for key in allowed_keys:
        val = os.environ.get(key, "").strip()
        if val:
            return key, val

    candidates = []
    user_profile = os.environ.get("USERPROFILE", "").strip()
    if user_profile:
        candidates.append(Path(user_profile) / ".local" / "share" / "opencode" / "opencode.db")
    local_app = os.environ.get("LOCALAPPDATA", "").strip()
    if local_app:
        candidates.append(Path(local_app) / "opencode" / "opencode.db")
    for db_path in candidates:
        if not db_path.is_file() or db_path.is_symlink():
            continue
        with contextlib.closing(
            sqlite3.connect(f"{db_path.resolve().as_uri()}?mode=ro", uri=True)
        ) as conn:
            row = conn.execute(
                "SELECT value FROM credential WHERE integration_id=? AND active=1 "
                "ORDER BY time_updated DESC LIMIT 1",
                (provider,),
            ).fetchone()
            if row and isinstance(row[0], str) and row[0].strip():
                val = row[0].strip()
                if val.startswith("{"):
                    parsed = json.loads(val)
                    for field in ("key", "apiKey", "token"):
                        cand = parsed.get(field)
                        if isinstance(cand, str) and cand.strip():
                            return allowed_keys[0], cand.strip()
                return allowed_keys[0], val
    raise RuntimeError(
        f"Credencial para provedor {provider!r} não encontrada em ambiente nem em opencode.db."
    )


def _prepare_clean_workspace(repo_root: Path, dest_dir: Path) -> None:
    if dest_dir.exists():
        shutil.rmtree(dest_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="h1-archive-") as tmp_arch:
        tar_path = Path(tmp_arch) / "base.tar"
        subprocess.run(
            ["git", "archive", "--format=tar", "-o", str(tar_path), BASE_SHA],
            cwd=str(repo_root),
            check=True,
        )
        subprocess.run(["tar", "-xf", str(tar_path), "-C", str(dest_dir)], check=True)


def _snapshot_workspace_files(workspace_dir: Path) -> dict[str, tuple[str, bytes]]:
    """Captura hashes e bytes originais de todos os arquivos do workspace antes do agente."""
    snap: dict[str, tuple[str, bytes]] = {}
    for p in sorted(workspace_dir.rglob("*")):
        if p.is_symlink() or p.is_file():
            rel = p.relative_to(workspace_dir).as_posix()
            raw = p.read_bytes() if not p.is_symlink() else b"<SYMLINK>"
            snap[rel] = (_sha256_bytes(raw), raw)
    return snap


_EPHEMERAL_DB_PATHS = frozenset(
    {"data/cockpit.db", "data/cockpit.db-wal", "data/cockpit.db-shm"}
)


def _is_ephemeral_workspace_artifact(rel: str) -> bool:
    parts = rel.split("/")
    if parts[0] in {".pytest_cache", ".ruff_cache"}:
        return True
    if "__pycache__" in parts:
        return True
    if rel.endswith((".pyc", ".pyo")):
        return True
    if rel == ".coverage" or rel.startswith(".coverage."):
        return True
    return rel in _EPHEMERAL_DB_PATHS


def check_workspace_scope(
    *,
    baseline: dict[str, tuple[str, bytes]],
    workspace_dir: Path,
    allowed_targets: list[str],
) -> tuple[bool, list[str], list[str], str]:
    """Verifica independentemente se apenas ``allowed_targets`` foram alterados pelo agente."""
    allowed_set = set(allowed_targets)
    current: dict[str, tuple[str, bytes]] = {}
    for p in sorted(workspace_dir.rglob("*")):
        if p.is_symlink() or p.is_file():
            rel = p.relative_to(workspace_dir).as_posix()
            raw = p.read_bytes() if not p.is_symlink() else b"<SYMLINK>"
            current[rel] = (_sha256_bytes(raw), raw)

    changed: set[str] = set()
    for rel, (digest, _) in current.items():
        if rel not in baseline:
            if _is_ephemeral_workspace_artifact(rel):
                continue
            changed.add(rel)
        elif baseline[rel][0] != digest:
            changed.add(rel)
    for rel in baseline:
        if rel not in current:
            changed.add(rel)

    unauthorized = sorted(rel for rel in changed if rel not in allowed_set)
    modified_targets = sorted(rel for rel in changed if rel in allowed_set)

    diff_chunks: list[str] = []
    for rel in modified_targets:
        before_txt = baseline.get(rel, ("", b""))[1].decode("utf-8", errors="replace").splitlines()
        after_txt = current.get(rel, ("", b""))[1].decode("utf-8", errors="replace").splitlines()
        diff_chunks.extend(
            difflib.unified_diff(before_txt, after_txt, fromfile=f"a/{rel}", tofile=f"b/{rel}")
        )
    diff_hash = _sha256_bytes("\n".join(diff_chunks).encode("utf-8"))
    return len(unauthorized) == 0, unauthorized, modified_targets, diff_hash


def _compile_cockpit_context(
    *,
    repo_root: Path,
    workspace_dir: Path,
    db_copy: Path,
    project_id: str,
) -> tuple[str, float, dict[str, Any]]:
    """Copia ``data/cockpit.db`` para %TEMP% e compila um pacote real com isolamento de imports."""
    src_db = repo_root / "data" / "cockpit.db"
    if not src_db.is_file():
        raise FileNotFoundError("data/cockpit.db não encontrado para cópia descartável.")
    shutil.copy2(src_db, db_copy)

    db_sha = _sha256_file(db_copy)
    db_bytes = db_copy.stat().st_size
    with contextlib.closing(
        sqlite3.connect(f"{db_copy.resolve().as_uri()}?mode=ro", uri=True)
    ) as conn:
        user_version = int(conn.execute("PRAGMA user_version").fetchone()[0])

    t0 = time.monotonic()
    ws_src = (workspace_dir / "src").resolve()
    orig_sys_path = list(sys.path)
    saved_cockpit = {
        k: sys.modules.pop(k)
        for k in list(sys.modules)
        if k == "cockpit" or k.startswith("cockpit.")
    }
    try:
        sys.path.insert(0, str(ws_src))
        import cockpit.services.compiler as compiler_mod  # noqa: PLC0415
        from cockpit.domain.enums import RouteType, ServiceStatus  # noqa: PLC0415
        from cockpit.repositories.database import Database  # noqa: PLC0415
        from cockpit.repositories.store import CockpitRepository  # noqa: PLC0415
        from cockpit.services.compiler import ContextCompiler  # noqa: PLC0415

        mod_file = getattr(compiler_mod, "__file__", None)
        if not mod_file or not Path(mod_file).resolve().is_relative_to(ws_src):
            raise RuntimeError(f"Isolamento de import falhou: {mod_file!r} fora de {ws_src}.")

        db = Database(db_copy)
        repo = CockpitRepository(db)
        stages = repo.list_stages(project_id)
        if not stages:
            raise RuntimeError(f"Nenhuma stage encontrada para {project_id}.")
        selected_stage = stages[0]
        pkg = ContextCompiler(repo).compile_route(
            selected_stage.id,
            RouteType.FOCUS,
            8000,
        )
        if pkg.status != ServiceStatus.OK:
            raise RuntimeError(
                f"Compilação rejeitada: status={pkg.status.value}; blockers={pkg.blocking_reasons}"
            )
        if not isinstance(pkg.markdown_render, str) or not pkg.markdown_render.strip():
            raise RuntimeError("Compilação retornou markdown_render vazio.")

        elapsed = time.monotonic() - t0
        db_meta = {
            "db_copy_sha256": db_sha,
            "db_copy_bytes": db_bytes,
            "db_copy_user_version": user_version,
            "selected_stage_id": selected_stage.id,
            "selected_stage_title": selected_stage.title,
            "compile_status": pkg.status.value,
            "compile_estimated_tokens": pkg.estimated_tokens,
            "compile_content_hash": pkg.content_hash,
        }
        return pkg.markdown_render, round(elapsed, 3), db_meta
    finally:
        for k in [m for m in list(sys.modules) if m == "cockpit" or m.startswith("cockpit.")]:
            sys.modules.pop(k, None)
        sys.modules.update(saved_cockpit)
        sys.path[:] = orig_sys_path
        gc.collect()


@dataclass(frozen=True)
class AgentProcessResult:
    """Resultado explícito da execução do processo ``opencode``."""

    status: Literal["completed", "process_error", "timeout", "startup_error"]
    returncode: int | None
    stdout: str
    stderr: str
    elapsed_sec: float
    error_message: str = ""


def _run_opencode_agent(
    *,
    workspace_dir: Path,
    xdg_dir: Path,
    prompt_text: str,
    model: str,
    timeout_seconds: int,
    round_idx: int = 0,
) -> AgentProcessResult:
    for sub in ("data/opencode", "config/opencode", "cache", "state", "tmp", "localappdata"):
        (xdg_dir / sub).mkdir(parents=True, exist_ok=True)
    (xdg_dir / "config" / "opencode" / "opencode.json").write_text(
        json.dumps({"mcp": {}}, indent=2),
        encoding="utf-8",
    )
    prompt_file = xdg_dir / f"prompt_round_{round_idx}.md"
    prompt_file.write_text(prompt_text, encoding="utf-8")
    env = {
        k: os.environ[k]
        for k in ("PATH", "PATHEXT", "SYSTEMROOT", "COMSPEC", "WINDIR")
        if k in os.environ
    }
    cred_key, cred_val = _resolve_provider_credential(model)
    env.update(
        {
            "USERPROFILE": str(xdg_dir),
            "HOME": str(xdg_dir),
            "LOCALAPPDATA": str(xdg_dir / "localappdata"),
            "XDG_DATA_HOME": str(xdg_dir / "data"),
            "XDG_CONFIG_HOME": str(xdg_dir / "config"),
            "XDG_CACHE_HOME": str(xdg_dir / "cache"),
            "XDG_STATE_HOME": str(xdg_dir / "state"),
            "TEMP": str(xdg_dir / "tmp"),
            "TMP": str(xdg_dir / "tmp"),
            "PYTHONDONTWRITEBYTECODE": "1",
            cred_key: cred_val,
        }
    )
    t0 = time.monotonic()
    try:
        res = subprocess.run(
            [
                "opencode",
                "run",
                "--standalone",
                "--format",
                "json",
                "--archived",
                "--model",
                model,
                "--file",
                str(prompt_file),
                "--",
                "Execute the task described in the attached file in this workspace.",
            ],
            cwd=str(workspace_dir),
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
        )
        elapsed = round(time.monotonic() - t0, 3)
        status: Literal["completed", "process_error"] = (
            "completed" if res.returncode == 0 else "process_error"
        )
        return AgentProcessResult(
            status=status,
            returncode=res.returncode,
            stdout=res.stdout,
            stderr=res.stderr,
            elapsed_sec=elapsed,
            error_message=(
                "" if res.returncode == 0 else _extract_error_detail(res.returncode, res.stdout, res.stderr)
            ),
        )
    except subprocess.TimeoutExpired as exc:
        elapsed = round(time.monotonic() - t0, 3)
        out = (
            exc.stdout.decode("utf-8", errors="replace")
            if isinstance(exc.stdout, bytes)
            else (exc.stdout or "")
        )
        err = (
            exc.stderr.decode("utf-8", errors="replace")
            if isinstance(exc.stderr, bytes)
            else (exc.stderr or "")
        )
        return AgentProcessResult(
            status="timeout",
            returncode=None,
            stdout=out,
            stderr=err,
            elapsed_sec=elapsed,
            error_message=f"timeout_after_{timeout_seconds}s",
        )
    except OSError as exc:
        elapsed = round(time.monotonic() - t0, 3)
        return AgentProcessResult(
            status="startup_error",
            returncode=None,
            stdout="",
            stderr="",
            elapsed_sec=elapsed,
            error_message=sanitize_text(f"{type(exc).__name__}: {exc}"),
        )


_PYTEST_COLLECTED_RE = re.compile(r"collected\s+(\d+)\s+item", re.IGNORECASE)
_PYTEST_COUNTS_RE = re.compile(r"(\d+)\s+(?:passed|failed|error|skipped)", re.IGNORECASE)


def _parse_pytest_diagnostics(returncode: int, stdout: str, stderr: str) -> dict[str, Any]:
    if returncode == 0:
        outcome = "passed"
    elif returncode == 1:
        outcome = "test_failed"
    elif returncode == 2:
        outcome = "collection_or_usage_error"
    else:
        outcome = "error"

    combined = f"{stdout}\n{stderr}"
    collected: int | None = None
    m = _PYTEST_COLLECTED_RE.search(combined)
    if m:
        collected = int(m.group(1))
    else:
        matches = _PYTEST_COUNTS_RE.findall(combined)
        if matches:
            collected = sum(int(x) for x in matches)

    tail_lines = [ln.strip() for ln in combined.splitlines() if ln.strip()][-6:]
    summary = sanitize_text(" | ".join(tail_lines))[:400]
    return {
        "pytest_outcome": outcome,
        "pytest_collected_count": collected,
        "pytest_summary": summary,
    }


def _verify_workspace(
    *,
    repo_root: Path,
    workspace_dir: Path,
    task_id: str,
) -> tuple[bool, str, int, int, dict[str, Any]]:
    spec = TASK_SPECS[task_id]
    oracle = repo_root / "benchmarks" / "h1" / "tasks" / task_id / "test_oracle.py"
    env = dict(os.environ)
    env["PYTHONPATH"] = str(workspace_dir / "src")

    pytest_cmd = [
        sys.executable,
        "-m",
        "pytest",
        "-q",
        str(oracle),
        *spec["subsystem_tests"],
    ]
    p_res = subprocess.run(
        pytest_cmd,
        cwd=str(workspace_dir),
        env=env,
        capture_output=True,
        text=True,
    )
    ruff_cmd = [sys.executable, "-m", "ruff", "check", *spec["targets"]]
    r_res = subprocess.run(
        ruff_cmd,
        cwd=str(workspace_dir),
        env=env,
        capture_output=True,
        text=True,
    )
    ok = p_res.returncode == 0 and r_res.returncode == 0
    diag = _parse_pytest_diagnostics(p_res.returncode, p_res.stdout, p_res.stderr)
    feedback = sanitize_text(
        f"pytest_rc={p_res.returncode}\n{p_res.stdout[-1500:]}\n{p_res.stderr[-500:]}\n"
        f"ruff_rc={r_res.returncode}\n{r_res.stdout[-800:]}"
    )
    return ok, feedback, p_res.returncode, r_res.returncode, diag


def _cleanup_paths(*paths: Path) -> tuple[bool, str]:
    temp_root = Path(tempfile.gettempdir()).resolve()

    def _handle_remove_readonly(func: Any, target: str, _exc: BaseException) -> None:
        tp = Path(target)
        if not tp.is_symlink() and tp.resolve().is_relative_to(temp_root):
            os.chmod(target, stat.S_IWRITE)
            func(target)
            return
        raise _exc

    errors: list[str] = []
    for p in paths:
        if not p.exists():
            continue
        try:
            if p.is_dir():
                shutil.rmtree(p, onexc=_handle_remove_readonly)
            else:
                if not p.is_symlink() and p.resolve().is_relative_to(temp_root):
                    with contextlib.suppress(OSError):
                        os.chmod(p, stat.S_IWRITE)
                p.unlink()
        except OSError as exc:
            errors.append(sanitize_text(f"{p.name}: {exc}"))
    return len(errors) == 0, "; ".join(errors)


def _persist_run_record(runs_path: Path | None, record: dict[str, Any]) -> None:
    if runs_path is None:
        return
    payload = json.loads(runs_path.read_text(encoding="utf-8"))
    payload.setdefault("runs", []).append(record)
    runs_path.write_text(
        json.dumps(payload, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )


def execute_single_run(
    *,
    repo_root: Path,
    task_id: str,
    arm: Literal["without_cockpit", "with_cockpit"],
    model: str = FROZEN_MODEL,
    timeout_seconds: int = DEFAULT_TIMEOUT_SECONDS,
    human_sec: float | None = None,
    runs_path: Path | None = None,
) -> dict[str, Any]:
    """Executa uma corrida isolada em %TEMP% com até MAX_REWORK_ROUNDS rodadas e limpeza garantida."""
    run_id = f"run_{uuid.uuid4().hex[:12]}"
    started_at = _utc_now_iso()
    runs_root = Path(tempfile.gettempdir()) / "h1-runs"
    runs_root.mkdir(parents=True, exist_ok=True)
    suffix = "com" if arm == "with_cockpit" else "sem"
    ws = runs_root / f"{task_id}-{suffix}-{run_id}"
    xdg = runs_root / f"{task_id}-{suffix}-xdg-{run_id}"
    db_copy = runs_root / f"{task_id}-{suffix}-cockpit-{run_id}.db"

    prompt_path = repo_root / "benchmarks" / "h1" / "tasks" / task_id / "prompt.md"
    oracle_path = repo_root / "benchmarks" / "h1" / "tasks" / task_id / "test_oracle.py"
    prompt_sha256 = _sha256_file(prompt_path)
    oracle_sha256 = _sha256_file(oracle_path)
    effective_order = list(TASK_SPECS[task_id]["order"])

    compile_sec = 0.0
    db_meta: dict[str, Any] = {}
    total_in = total_cr = total_cw = total_out = total_reas = total_steps = 0
    total_cost = 0.0
    total_agent_sec = 0.0
    tokens_source: Literal["PROVIDER_REPORTED", "UNAVAILABLE"] = "UNAVAILABLE"
    cost_source: Literal["PROVIDER_REPORTED", "UNAVAILABLE"] = "UNAVAILABLE"
    tokens_invalidated = False
    cost_invalidated = False
    succeeded = False
    rework_rounds = 0
    run_status: RunStatusType = "completed"
    scope_valid = True
    unauthorized_files: list[str] = []
    modified_targets: list[str] = []
    diff_sha256 = ""
    pytest_rc: int | None = None
    ruff_rc: int | None = None
    pytest_diag: dict[str, Any] = {
        "pytest_outcome": None,
        "pytest_collected_count": None,
        "pytest_summary": "",
    }
    error_detail = ""
    cleanup_verified = True
    cleanup_error = ""

    record: dict[str, Any] | None = None
    try:
        _prepare_clean_workspace(repo_root, ws)
        xdg.mkdir(parents=True, exist_ok=True)
        baseline = _snapshot_workspace_files(ws)

        context_prefix = ""
        if arm == "with_cockpit":
            context_prefix, compile_sec, db_meta = _compile_cockpit_context(
                repo_root=repo_root,
                workspace_dir=ws,
                db_copy=db_copy,
                project_id=DEFAULT_PROJECT_ID,
            )

        base_prompt = prompt_path.read_text(encoding="utf-8")
        full_prompt = (
            f"{context_prefix}\n\n---\n\n{base_prompt}" if context_prefix else base_prompt
        )
        last_feedback = ""

        for round_idx in range(MAX_REWORK_ROUNDS + 1):
            prompt_to_send = (
                full_prompt
                if round_idx == 0
                else f"{full_prompt}\n\n## Falhas anteriores (corrija):\n{last_feedback}"
            )
            proc = _run_opencode_agent(
                workspace_dir=ws,
                xdg_dir=xdg,
                prompt_text=prompt_to_send,
                model=model,
                timeout_seconds=timeout_seconds,
                round_idx=round_idx,
            )
            total_agent_sec += proc.elapsed_sec

            parsed = parse_multistep_ndjson(proc.stdout)
            if parsed.provider_used:
                if not tokens_invalidated:
                    if (
                        parsed.tokens_source == "PROVIDER_REPORTED"
                        and parsed.actual_tokens is not None
                    ):
                        total_in += parsed.input_uncached or 0
                        total_cr += parsed.cache_read or 0
                        total_cw += parsed.cache_write or 0
                        total_out += parsed.output or 0
                        total_reas += parsed.reasoning or 0
                        total_steps += parsed.step_count
                        tokens_source = "PROVIDER_REPORTED"
                    else:
                        tokens_invalidated = True
                        tokens_source = "UNAVAILABLE"

                if not cost_invalidated:
                    if parsed.cost_source == "PROVIDER_REPORTED" and parsed.cost_usd is not None:
                        total_cost += parsed.cost_usd
                        cost_source = "PROVIDER_REPORTED"
                    else:
                        cost_invalidated = True
                        cost_source = "UNAVAILABLE"

            scope_ok, unauth, mod_targets, diff_sha256 = check_workspace_scope(
                baseline=baseline,
                workspace_dir=ws,
                allowed_targets=TASK_SPECS[task_id]["targets"],
            )
            unauthorized_files = unauth
            modified_targets = mod_targets
            if not scope_ok:
                scope_valid = False
                run_status = "scope_violation"
                succeeded = False
                error_detail = f"unauthorized_files={','.join(unauth)}"
                rework_rounds = round_idx
                break

            if proc.status != "completed":
                run_status = proc.status
                succeeded = False
                error_detail = proc.error_message
                rework_rounds = round_idx
                break

            verify_res = _verify_workspace(
                repo_root=repo_root,
                workspace_dir=ws,
                task_id=task_id,
            )
            ok, feedback, pytest_rc, ruff_rc = verify_res[:4]
            if len(verify_res) > 4:
                pytest_diag = verify_res[4]
            if ok:
                succeeded = True
                run_status = "completed"
                rework_rounds = round_idx
                break
            rework_rounds = round_idx + 1
            last_feedback = feedback

    except KeyboardInterrupt:
        run_status = "interrupted"
        succeeded = False
        error_detail = "KeyboardInterrupt"
        raise
    except Exception as exc:  # noqa: BLE001
        run_status = "startup_error"
        succeeded = False
        error_detail = sanitize_text(f"{type(exc).__name__}: {exc}")
    finally:
        cleanup_verified, cleanup_error = _cleanup_paths(ws, xdg, db_copy)
        actual_tokens = (
            total_in + total_cw + total_out + total_reas
            if tokens_source == "PROVIDER_REPORTED"
            else None
        )
        record = {
            "run_id": run_id,
            "task_id": task_id,
            "arm": arm,
            "effective_order": effective_order,
            "model": model,
            "base_sha": BASE_SHA,
            "started_at": started_at,
            "finished_at": _utc_now_iso(),
            "run_status": run_status,
            "task_succeeded": succeeded,
            "scope_valid": scope_valid,
            "unauthorized_files": unauthorized_files,
            "modified_targets": modified_targets,
            "rework_rounds": min(rework_rounds, MAX_REWORK_ROUNDS),
            "tokens_source": tokens_source,
            "cost_source": cost_source,
            "input_uncached": total_in if tokens_source == "PROVIDER_REPORTED" else None,
            "cache_read": total_cr if tokens_source == "PROVIDER_REPORTED" else None,
            "cache_write": total_cw if tokens_source == "PROVIDER_REPORTED" else None,
            "output": total_out if tokens_source == "PROVIDER_REPORTED" else None,
            "reasoning": total_reas if tokens_source == "PROVIDER_REPORTED" else None,
            "actual_tokens": actual_tokens,
            "total_tokens_with_cache": (
                (actual_tokens + total_cr) if actual_tokens is not None else None
            ),
            "cost_usd": (
                round(total_cost, 8)
                if cost_source == "PROVIDER_REPORTED"
                else None
            ),
            "step_count": total_steps,
            "human_sec": round(human_sec, 3) if human_sec is not None else None,
            "human_sec_measured": human_sec is not None,
            "compile_sec": compile_sec,
            "agent_sec": round(total_agent_sec, 3),
            "prompt_sha256": prompt_sha256,
            "oracle_sha256": oracle_sha256,
            "diff_sha256": diff_sha256,
            "pytest_rc": pytest_rc,
            "ruff_rc": ruff_rc,
            **pytest_diag,
            "error_detail": error_detail,
            "cleanup_verified": cleanup_verified,
            "cleanup_error": cleanup_error,
            **db_meta,
            "missing_context": [],
            "unnecessary_context": [],
        }
        _persist_run_record(runs_path, record)

    assert record is not None
    return record


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Runner isolado e relatório do Experimento H1.")
    parser.add_argument("--runs-file", default="benchmarks/h1/runs.json")
    parser.add_argument("--report", action="store_true")
    parser.add_argument("--task", choices=sorted(TASK_SPECS.keys()))
    parser.add_argument("--arm", choices=["without_cockpit", "with_cockpit"])
    parser.add_argument("--human-sec", type=float, default=None)
    args = parser.parse_args(argv)

    repo_root = Path(__file__).resolve().parents[2]
    runs_path = (repo_root / args.runs_file).resolve()
    payload = json.loads(runs_path.read_text(encoding="utf-8"))

    if args.report:
        report = evaluate_h1_verdict(payload.get("runs", []))
        print(json.dumps(report, indent=2, ensure_ascii=False))
        return 0

    if args.task and args.arm:
        record = execute_single_run(
            repo_root=repo_root,
            task_id=args.task,
            arm=args.arm,
            human_sec=args.human_sec,
            runs_path=runs_path,
        )
        print(json.dumps(record, indent=2, ensure_ascii=False))
        return 0 if record["task_succeeded"] else 1

    parser.print_help()
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
