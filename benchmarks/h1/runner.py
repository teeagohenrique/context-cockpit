"""Runner isolado e avaliador de veredito para o Experimento A/B da H1 (h1-v1.6)."""

from __future__ import annotations

import argparse
import collections
import contextlib
import difflib
import hashlib
import json
import math
import os
import re
import shutil
import signal
import stat
import statistics
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

BASE_SHA = "f7b71d94c670dc3b573e82058273bfbb2a4a41eb"
PROTOCOL_VERSION = "h1-v1.6"
FROZEN_MODEL = "openrouter/anthropic/claude-sonnet-5.6"
MAX_REWORK_ROUNDS = 2
DEFAULT_TIMEOUT_SECONDS = 900
INTER_RUN_COOLDOWN_SECONDS = 360
MAX_COST_PER_RUN_USD = 0.60
MAX_TOTAL_COST_USD = 3.00
T1_PILOT_MAX_COST_USD = 0.80
POST_STOP_GRACE_SECONDS = 10.0
PYTEST_VERIFY_TIMEOUT_SECONDS = 600
RUFF_VERIFY_TIMEOUT_SECONDS = 60

VerdictType = Literal["GANHO_REAL_COMPROVADO", "FALHA_HONESTA", "INCONCLUSIVO"]
RunStatusType = Literal[
    "completed",
    "process_error",
    "timeout",
    "post_stop_hang",
    "startup_error",
    "interrupted",
    "scope_violation",
    "budget_cap_reached",
    "pilot_gate_blocked",
    "order_violation",
    "duplicate_run",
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
_PROXY_PLACEHOLDER_KEY = "sk-or-v1-cockpit-h1-proxy-placeholder"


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


def _sha256_text_lf(path: Path) -> str:
    normalized = path.read_text(encoding="utf-8").replace("\r\n", "\n").replace("\r", "\n")
    return _sha256_bytes(normalized.encode("utf-8"))


def _ensure_main_src_on_sys_path(repo_root: Path) -> None:
    repo_str = str(repo_root.resolve())
    if repo_str not in sys.path:
        sys.path.insert(0, repo_str)
    src_str = str((repo_root / "src").resolve())
    if src_str in sys.path:
        sys.path.remove(src_str)
    sys.path.insert(0, src_str)


_ensure_main_src_on_sys_path(Path(__file__).resolve().parents[2])


def sanitize_text(text: str) -> str:
    """Remove caminhos locais de usuário e segredos antes de persistir saídas."""
    cleaned = _WIN_USER_PATH_RE.sub("<USER_PATH>", text)
    cleaned = _POSIX_HOME_RE.sub("<USER_PATH>", cleaned)
    return _SECRET_KEY_RE.sub("<REDACTED_KEY>", cleaned)


def _extract_error_detail(returncode: int | None, stdout: str, stderr: str) -> str:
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
    unreported_fields: tuple[str, ...] = ()
    error_reason: str = ""


def _unavailable_metrics(reason: str) -> ParsedNdjsonMetrics:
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
        error_reason=reason,
    )


def parse_multistep_ndjson(raw_stdout: str) -> ParsedNdjsonMetrics:
    """Soma todos os ``step_finish`` do NDJSON em modo estritamente fail-closed."""
    step_start_count = 0
    step_count = 0
    total_in = 0
    total_out = 0
    total_cache_read = 0
    total_cache_write = 0
    total_reasoning = 0
    total_cost = 0.0

    any_cache_read_reported = False
    any_cache_write_reported = False
    any_reasoning_reported = False
    any_cost_reported = False
    cost_invalid = False
    unreported: set[str] = set()
    session_ids: set[str] = set()
    part_ids: list[str] = []

    for line in raw_stdout.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        try:
            event = json.loads(stripped)
        except json.JSONDecodeError:
            return _unavailable_metrics("malformed_ndjson_line")
        if not isinstance(event, dict):
            return _unavailable_metrics("non_object_ndjson_event")

        ev_type = event.get("type")
        if ev_type == "error":
            return _unavailable_metrics("ndjson_error_event")

        if ev_type in ("step_start", "step_finish"):
            sid = event.get("sessionID")
            if not isinstance(sid, str) or not sid.strip():
                return _unavailable_metrics("missing_session_id")
            session_ids.add(sid)
            if len(session_ids) > 1:
                return _unavailable_metrics("inconsistent_session_id")

        if ev_type == "step_start":
            step_start_count += 1
            continue
        if ev_type != "step_finish":
            continue

        part = event.get("part")
        if not isinstance(part, dict):
            return _unavailable_metrics("step_finish_missing_part")
        pid = part.get("id")
        if not isinstance(pid, str) or not pid.strip():
            return _unavailable_metrics("missing_step_finish_part_id")
        part_ids.append(pid)

        tokens = part.get("tokens")
        if not isinstance(tokens, dict):
            return _unavailable_metrics("step_finish_missing_tokens")

        inp = tokens.get("input")
        out = tokens.get("output")
        if not _is_strict_non_neg_int(inp) or not _is_strict_non_neg_int(out):
            return _unavailable_metrics("invalid_input_or_output_tokens")

        if "reasoning" in tokens and tokens["reasoning"] is not None:
            if not _is_strict_non_neg_int(tokens["reasoning"]):
                return _unavailable_metrics("invalid_reasoning_tokens")
            total_reasoning += tokens["reasoning"]
            any_reasoning_reported = True
        else:
            unreported.add("reasoning")

        if "cache" in tokens and tokens["cache"] is not None:
            cache = tokens["cache"]
            if not isinstance(cache, dict):
                return _unavailable_metrics("invalid_cache_object")
            if "read" in cache and cache["read"] is not None:
                if not _is_strict_non_neg_int(cache["read"]):
                    return _unavailable_metrics("invalid_cache_read_tokens")
                total_cache_read += cache["read"]
                any_cache_read_reported = True
            else:
                unreported.add("cache.read")
            if "write" in cache and cache["write"] is not None:
                if not _is_strict_non_neg_int(cache["write"]):
                    return _unavailable_metrics("invalid_cache_write_tokens")
                total_cache_write += cache["write"]
                any_cache_write_reported = True
            else:
                unreported.add("cache.write")
        else:
            unreported.update({"cache.read", "cache.write"})

        if "cost" in part and part["cost"] is not None:
            if not _is_strict_non_neg_number(part["cost"]):
                return _unavailable_metrics("invalid_cost")
            total_cost += float(part["cost"])
            any_cost_reported = True
        else:
            cost_invalid = True

        step_count += 1
        total_in += inp
        total_out += out

    if step_count == 0:
        return _unavailable_metrics("no_step_finish_events")

    if step_start_count > 0 and step_start_count != step_count:
        return _unavailable_metrics("step_start_finish_mismatch")

    if part_ids:
        counts = collections.Counter(part_ids)
        if any(cnt != 1 for cnt in counts.values()):
            return _unavailable_metrics("duplicate_step_finish_part_id")

    actual = total_in + total_cache_write + total_out + total_reasoning
    cost_source: Literal["PROVIDER_REPORTED", "UNAVAILABLE"] = (
        "PROVIDER_REPORTED" if (any_cost_reported and not cost_invalid) else "UNAVAILABLE"
    )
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
        unreported_fields=tuple(sorted(unreported)),
    )


def _is_valid_completed_record(rec: Any) -> bool:
    if not isinstance(rec, dict):
        return False
    return (
        rec.get("protocol_version") == PROTOCOL_VERSION
        and rec.get("base_sha") == BASE_SHA
        and rec.get("model") == FROZEN_MODEL
        and rec.get("run_status") == "completed"
        and rec.get("scope_valid") is True
        and rec.get("tokens_source") == "PROVIDER_REPORTED"
        and rec.get("telemetry_reconciled") is True
        and isinstance(rec.get("task_succeeded"), bool)
        and _is_strict_non_neg_int(rec.get("actual_tokens"))
        and _is_strict_non_neg_int(rec.get("total_tokens_with_cache"))
        and _is_strict_non_neg_int(rec.get("rework_rounds"))
    )


def _count_valid_pairs(valid_runs: list[dict[str, Any]]) -> int:
    seen: dict[tuple[str, str], dict[str, Any]] = {}
    for rec in valid_runs:
        if not _is_valid_completed_record(rec):
            continue
        tid = rec.get("task_id")
        arm = rec.get("arm")
        if tid in TASK_SPECS and arm in ("without_cockpit", "with_cockpit"):
            seen[(tid, arm)] = rec
    return sum(
        1
        for tid in TASK_SPECS
        if (tid, "without_cockpit") in seen and (tid, "with_cockpit") in seen
    )


def evaluate_h1_verdict(runs: list[dict[str, Any]]) -> dict[str, Any]:
    """Valida os 5 pares completos (10 execuções) e calcula o veredito oficial da H1."""
    expected_tasks = set(TASK_SPECS.keys())
    expected_arms = ("without_cockpit", "with_cockpit")

    excluded_startup_errors: list[dict[str, Any]] = []
    valid_runs: list[dict[str, Any]] = []
    for rec in runs:
        if rec.get("run_status") == "startup_error":
            step_cnt = rec.get("step_count")
            act_tok = rec.get("actual_tokens")
            cost_val = rec.get("cost_usd")
            proxy_cost_val = rec.get("proxy_cost_usd")
            if (
                step_cnt == 0
                and act_tok is None
                and cost_val in (None, 0.0)
                and proxy_cost_val in (None, 0.0)
            ):
                excluded_startup_errors.append(rec)
                continue
            return {
                "verdict": "INCONCLUSIVO",
                "reason": "startup_error com consumo parcial/não-zero não pode ser excluído.",
                "valid_pairs_count": _count_valid_pairs(valid_runs),
                "excluded_startup_errors_count": len(excluded_startup_errors),
            }
        valid_runs.append(rec)

    partial_valid_pairs = _count_valid_pairs(valid_runs)
    if len(valid_runs) != 10:
        return {
            "verdict": "INCONCLUSIVO",
            "reason": f"Amostra incompleta: esperadas 10 execuções válidas, recebidas {len(valid_runs)}.",
            "valid_pairs_count": partial_valid_pairs,
            "excluded_startup_errors_count": len(excluded_startup_errors),
        }

    by_pair: dict[tuple[str, str], dict[str, Any]] = {}
    for rec in valid_runs:
        tid = rec.get("task_id")
        arm = rec.get("arm")
        if tid not in expected_tasks or arm not in expected_arms:
            return {
                "verdict": "INCONCLUSIVO",
                "reason": f"Registro com task_id ou arm inválido: ({tid!r}, {arm!r}).",
                "valid_pairs_count": partial_valid_pairs,
                "excluded_startup_errors_count": len(excluded_startup_errors),
            }
        key = (tid, arm)
        if key in by_pair:
            return {
                "verdict": "INCONCLUSIVO",
                "reason": f"Execução duplicada para o par ({tid}, {arm}).",
                "valid_pairs_count": partial_valid_pairs,
                "excluded_startup_errors_count": len(excluded_startup_errors),
            }
        by_pair[key] = rec

    for tid in sorted(expected_tasks):
        for arm in expected_arms:
            if (tid, arm) not in by_pair:
                return {
                    "verdict": "INCONCLUSIVO",
                    "reason": f"Par ausente para ({tid}, {arm}).",
                    "valid_pairs_count": partial_valid_pairs,
                    "excluded_startup_errors_count": len(excluded_startup_errors),
                }

    paired_diffs: list[dict[str, Any]] = []
    without_tokens: list[int] = []
    with_tokens: list[int] = []
    without_total_cache: list[int] = []
    with_total_cache: list[int] = []
    without_rework: list[int] = []
    with_rework: list[int] = []
    without_successes = 0
    with_successes = 0

    for tid in sorted(expected_tasks):
        sem = by_pair[(tid, "without_cockpit")]
        com = by_pair[(tid, "with_cockpit")]
        for label, rec in (("without_cockpit", sem), ("with_cockpit", com)):
            if rec.get("protocol_version") != PROTOCOL_VERSION:
                return {
                    "verdict": "INCONCLUSIVO",
                    "reason": f"protocol_version divergente ou ausente em ({tid}, {label}).",
                    "valid_pairs_count": partial_valid_pairs,
                    "excluded_startup_errors_count": len(excluded_startup_errors),
                }
            if rec.get("base_sha") != BASE_SHA:
                return {
                    "verdict": "INCONCLUSIVO",
                    "reason": f"base_sha divergente ou ausente em ({tid}, {label}).",
                    "valid_pairs_count": partial_valid_pairs,
                    "excluded_startup_errors_count": len(excluded_startup_errors),
                }
            if rec.get("model") != FROZEN_MODEL:
                return {
                    "verdict": "INCONCLUSIVO",
                    "reason": f"model divergente ou ausente em ({tid}, {label}).",
                    "valid_pairs_count": partial_valid_pairs,
                    "excluded_startup_errors_count": len(excluded_startup_errors),
                }
            if rec.get("tokens_source") != "PROVIDER_REPORTED":
                return {
                    "verdict": "INCONCLUSIVO",
                    "reason": f"Telemetria indisponível ou ausente em ({tid}, {label}).",
                    "valid_pairs_count": partial_valid_pairs,
                    "excluded_startup_errors_count": len(excluded_startup_errors),
                }
            if rec.get("telemetry_reconciled") is not True:
                return {
                    "verdict": "INCONCLUSIVO",
                    "reason": f"telemetry_mismatch em ({tid}, {label}).",
                    "valid_pairs_count": partial_valid_pairs,
                    "excluded_startup_errors_count": len(excluded_startup_errors),
                }
            if rec.get("scope_valid") is not True:
                return {
                    "verdict": "INCONCLUSIVO",
                    "reason": f"Violação de escopo em ({tid}, {label}).",
                    "valid_pairs_count": partial_valid_pairs,
                    "excluded_startup_errors_count": len(excluded_startup_errors),
                }
            if rec.get("run_status") != "completed":
                return {
                    "verdict": "INCONCLUSIVO",
                    "reason": f"Execução não concluída ({rec.get('run_status')}) em ({tid}, {label}).",
                    "valid_pairs_count": partial_valid_pairs,
                    "excluded_startup_errors_count": len(excluded_startup_errors),
                }
            if not isinstance(rec.get("task_succeeded"), bool):
                return {
                    "verdict": "INCONCLUSIVO",
                    "reason": f"task_succeeded inválido/ausente em ({tid}, {label}).",
                    "valid_pairs_count": partial_valid_pairs,
                    "excluded_startup_errors_count": len(excluded_startup_errors),
                }
            if not _is_strict_non_neg_int(rec.get("actual_tokens")):
                return {
                    "verdict": "INCONCLUSIVO",
                    "reason": f"actual_tokens inválido/ausente em ({tid}, {label}).",
                    "valid_pairs_count": partial_valid_pairs,
                    "excluded_startup_errors_count": len(excluded_startup_errors),
                }
            if not _is_strict_non_neg_int(rec.get("total_tokens_with_cache")):
                return {
                    "verdict": "INCONCLUSIVO",
                    "reason": f"total_tokens_with_cache inválido/ausente em ({tid}, {label}).",
                    "valid_pairs_count": partial_valid_pairs,
                    "excluded_startup_errors_count": len(excluded_startup_errors),
                }
            if not _is_strict_non_neg_int(rec.get("rework_rounds")):
                return {
                    "verdict": "INCONCLUSIVO",
                    "reason": f"rework_rounds inválido/ausente em ({tid}, {label}).",
                    "valid_pairs_count": partial_valid_pairs,
                    "excluded_startup_errors_count": len(excluded_startup_errors),
                }

        sem_tok = int(sem["actual_tokens"])
        com_tok = int(com["actual_tokens"])
        sem_tot = int(sem["total_tokens_with_cache"])
        com_tot = int(com["total_tokens_with_cache"])
        sem_rew = int(sem["rework_rounds"])
        com_rew = int(com["rework_rounds"])

        without_tokens.append(sem_tok)
        with_tokens.append(com_tok)
        without_total_cache.append(sem_tot)
        with_total_cache.append(com_tot)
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
                "total_with_cache_diff": sem_tot - com_tot,
                "rework_diff": sem_rew - com_rew,
                "sem_succeeded": sem["task_succeeded"],
                "com_succeeded": com["task_succeeded"],
            }
        )

    without_rate = without_successes / 5.0
    with_rate = with_successes / 5.0
    med_tok_without = float(statistics.median(without_tokens))
    med_tok_with = float(statistics.median(with_tokens))
    med_tot_without = float(statistics.median(without_total_cache))
    med_tot_with = float(statistics.median(with_total_cache))
    med_rew_without = float(statistics.median(without_rework))
    med_rew_with = float(statistics.median(with_rework))

    tok_reduction_pct = (
        ((med_tok_without - med_tok_with) / med_tok_without) * 100.0
        if med_tok_without > 0
        else 0.0
    )
    tot_cache_reduction_pct = (
        ((med_tot_without - med_tot_with) / med_tot_without) * 100.0
        if med_tot_without > 0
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
        "protocol_version": PROTOCOL_VERSION,
        "valid_pairs_count": 5,
        "excluded_startup_errors_count": len(excluded_startup_errors),
        "without_cockpit_success_rate": without_rate,
        "with_cockpit_success_rate": with_rate,
        "median_actual_tokens_without": med_tok_without,
        "median_actual_tokens_with": med_tok_with,
        "token_reduction_pct": round(tok_reduction_pct, 2),
        "median_total_tokens_with_cache_without": med_tot_without,
        "median_total_tokens_with_cache_with": med_tot_with,
        "total_tokens_with_cache_reduction_pct": round(tot_cache_reduction_pct, 2),
        "median_paired_total_with_cache_diff": float(
            statistics.median(d["total_with_cache_diff"] for d in paired_diffs)
        ),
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


def _resolve_provider_credential(repo_root: Path, model: str) -> tuple[str, str]:
    """Reutiliza ``opencode_adapter`` da ``main`` para resolver e validar credencial."""
    _ensure_main_src_on_sys_path(repo_root)
    from cockpit.services.opencode_adapter import (  # noqa: PLC0415
        _PROVIDER_ENV_ALLOWLIST,
        OpenCodeAdapterError,
        _extract_model_provider,
        _resolve_trusted_provider_credential,
        _validate_provider_credential_format,
    )

    provider = _extract_model_provider(model)
    allowed_keys = _PROVIDER_ENV_ALLOWLIST.get(provider)
    if not allowed_keys:
        raise RuntimeError(f"Provedor não suportado pela allowlist H1: {provider!r}.")

    try:
        cred = _resolve_trusted_provider_credential(
            host_env=os.environ,
            model=model,
            egress_mode="cloud_allowlisted",
        )
        if cred is None:
            raise OpenCodeAdapterError(
                f"Credencial para provedor {provider!r} não encontrada em ambiente, opencode.db nem auth.json."
            )
        validated = _validate_provider_credential_format(cred, provider=provider)
    except OpenCodeAdapterError as exc:
        raise RuntimeError(sanitize_text(str(exc))) from exc
    return allowed_keys[0], validated


def _prepare_clean_workspace(repo_root: Path, dest_dir: Path) -> None:
    if dest_dir.exists():
        shutil.rmtree(dest_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="h1-archive-") as tmp_arch:
        tar_path = Path(tmp_arch) / "base.tar"
        subprocess.run(
            ["git", "archive", "--format=tar", "-o", str(tar_path), BASE_SHA],
            cwd=str(repo_root),
            stdin=subprocess.DEVNULL,
            check=True,
        )
        subprocess.run(
            ["tar", "-xf", str(tar_path), "-C", str(dest_dir)],
            stdin=subprocess.DEVNULL,
            check=True,
        )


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
) -> tuple[str, float, dict[str, Any]]:
    """Compila contexto limpo de ``f7b71d94`` via Context Engine v2 da ``main`` em ``%TEMP%``."""
    from benchmarks.h1.seed_f7b71d94 import build_and_compile_clean_f7b71d94_context  # noqa: PLC0415

    return build_and_compile_clean_f7b71d94_context(
        repo_root=repo_root,
        db_copy=db_copy,
        budget_limit=8000,
        baseline_dir=workspace_dir,
    )


@dataclass(frozen=True)
class AgentProcessResult:
    """Resultado explícito da execução do processo ``opencode``."""

    status: Literal["completed", "process_error", "timeout", "post_stop_hang", "startup_error"]
    returncode: int | None
    stdout: str
    stderr: str
    elapsed_sec: float
    error_message: str = ""
    post_stop_hang: bool = False
    proxy_summary: dict[str, Any] | None = None
    stdout_events: tuple[dict[str, Any], ...] = ()


def _is_structural_stop_event(line: str) -> bool:
    stripped = line.strip()
    if not stripped:
        return False
    try:
        ev = json.loads(stripped)
    except json.JSONDecodeError:
        return False
    if not isinstance(ev, dict) or ev.get("type") != "step_finish":
        return False
    part = ev.get("part")
    if not isinstance(part, dict):
        return False
    part_type = part.get("type")
    if part_type is not None and part_type != "step-finish":
        return False
    return part.get("reason") == "stop"


def _kill_process_tree(proc: subprocess.Popen[str]) -> None:
    if proc.poll() is not None:
        return
    if os.name == "nt":
        with contextlib.suppress(OSError, subprocess.SubprocessError):
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=10,
            )
    else:
        with contextlib.suppress(OSError):
            os.killpg(proc.pid, signal.SIGKILL)
    if proc.poll() is None:
        with contextlib.suppress(OSError):
            proc.kill()
    with contextlib.suppress(OSError, subprocess.TimeoutExpired):
        proc.wait(timeout=5)


_LAST_STDOUT_EVENTS = threading.local()


def _run_subprocess_with_tree_kill(
    cmd: list[str],
    *,
    cwd: Path,
    env: dict[str, str],
    timeout_seconds: int,
    post_stop_grace_seconds: float = POST_STOP_GRACE_SECONDS,
) -> tuple[str, int | None, str, str, float, bool]:
    """Executa ``opencode`` com detecção estrutural de ``stop`` e tree-kill garantido."""
    t0 = time.monotonic()
    popen_kwargs: dict[str, Any] = {
        "cwd": str(cwd),
        "env": env,
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
    }
    if os.name == "nt":
        popen_kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        popen_kwargs["start_new_session"] = True

    proc = subprocess.Popen(cmd, **popen_kwargs)
    stdout_lines: list[str] = []
    stdout_events: list[dict[str, Any]] = []
    stderr_lines: list[str] = []
    stop_seen_at: list[float] = []
    stop_lock = threading.Lock()

    def _read_stdout() -> None:
        assert proc.stdout is not None
        try:
            for line in proc.stdout:
                stdout_lines.append(line)
                stdout_events.append(
                    {
                        "elapsed_sec": round(time.monotonic() - t0, 3),
                        "ts": _utc_now_iso(),
                        "raw": line,
                    }
                )
                if _is_structural_stop_event(line):
                    with stop_lock:
                        if not stop_seen_at:
                            stop_seen_at.append(time.monotonic())
        finally:
            with contextlib.suppress(OSError):
                proc.stdout.close()

    def _read_stderr() -> None:
        assert proc.stderr is not None
        try:
            for line in proc.stderr:
                stderr_lines.append(line)
        finally:
            with contextlib.suppress(OSError):
                proc.stderr.close()

    t_out = threading.Thread(target=_read_stdout, daemon=True)
    t_err = threading.Thread(target=_read_stderr, daemon=True)
    t_out.start()
    t_err.start()

    timed_out = False
    post_stop_hang = False
    deadline = t0 + timeout_seconds

    while True:
        rc = proc.poll()
        if rc is not None:
            break
        now = time.monotonic()
        with stop_lock:
            stopped_ts = stop_seen_at[0] if stop_seen_at else None
        if stopped_ts is not None and (now - stopped_ts) >= post_stop_grace_seconds:
            post_stop_hang = True
            _kill_process_tree(proc)
            break
        if now >= deadline:
            timed_out = True
            _kill_process_tree(proc)
            break
        time.sleep(0.05)

    t_out.join(timeout=2.0)
    t_err.join(timeout=2.0)
    elapsed = round(time.monotonic() - t0, 3)
    out_str = "".join(stdout_lines)
    err_str = "".join(stderr_lines)
    final_rc = proc.poll()
    _LAST_STDOUT_EVENTS.events = stdout_events

    if timed_out:
        return "timeout", final_rc, out_str, err_str, elapsed, False
    if post_stop_hang:
        return "post_stop_hang", final_rc, out_str, err_str, elapsed, True
    if final_rc == 0:
        return "completed", final_rc, out_str, err_str, elapsed, False
    return "process_error", final_rc, out_str, err_str, elapsed, False


def _run_opencode_agent(
    *,
    repo_root: Path,
    workspace_dir: Path,
    xdg_dir: Path,
    prompt_text: str,
    model: str,
    timeout_seconds: int,
    task_id: str = "T1",
    arm: str = "without_cockpit",
    round_idx: int = 0,
    upstream_base_url: str | None = None,
    post_stop_grace_seconds: float = POST_STOP_GRACE_SECONDS,
    max_spend_usd: float | None = None,
) -> AgentProcessResult:
    from benchmarks.h1.diagnostic_proxy import (  # noqa: PLC0415
        DEFAULT_OPENROUTER_BASE_URL,
        DiagnosticOpenRouterProxy,
    )

    for sub in (
        "data/opencode",
        "config/opencode",
        "cache",
        "state",
        "tmp",
        "localappdata",
        "AppData/Local",
        "AppData/Roaming",
    ):
        (xdg_dir / sub).mkdir(parents=True, exist_ok=True)

    cred_key, cred_val = _resolve_provider_credential(repo_root, model)
    provider = model.split("/", 1)[0].strip().lower() if "/" in model else ""
    model_id = model.split("/", 1)[1].strip() if "/" in model else model

    prompt_file = xdg_dir / f"prompt_round_{round_idx}.md"
    prompt_file.write_text(prompt_text, encoding="utf-8")

    env = {
        k: os.environ[k]
        for k in ("PATH", "PATHEXT", "SYSTEMROOT", "COMSPEC", "WINDIR")
        if k in os.environ
    }
    env.update(
        {
            "USERPROFILE": str(xdg_dir),
            "HOME": str(xdg_dir),
            "APPDATA": str(xdg_dir / "AppData" / "Roaming"),
            "LOCALAPPDATA": str(xdg_dir / "localappdata"),
            "PSModuleAnalysisCachePath": str(xdg_dir / "localappdata" / "ps_module_analysis_cache"),
            "XDG_DATA_HOME": str(xdg_dir / "data"),
            "XDG_CONFIG_HOME": str(xdg_dir / "config"),
            "XDG_CACHE_HOME": str(xdg_dir / "cache"),
            "XDG_STATE_HOME": str(xdg_dir / "state"),
            "TEMP": str(xdg_dir / "tmp"),
            "TMP": str(xdg_dir / "tmp"),
            "PYTHONDONTWRITEBYTECODE": "1",
        }
    )

    effective_upstream = upstream_base_url or DEFAULT_OPENROUTER_BASE_URL
    proxy: DiagnosticOpenRouterProxy | None = None
    try:
        if provider == "openrouter":
            proxy = DiagnosticOpenRouterProxy(
                real_credential=cred_val,
                upstream_base_url=effective_upstream,
                timeout_seconds=float(timeout_seconds),
                max_spend_usd=max_spend_usd,
            )
            proxy.start()
            cfg = {
                "mcp": {},
                "provider": {
                    "openrouter": {
                        "options": {
                            "baseURL": proxy.base_url,
                            "apiKey": _PROXY_PLACEHOLDER_KEY,
                        },
                        "models": {
                            model_id: {"name": model_id},
                        },
                    }
                },
            }
            env[cred_key] = _PROXY_PLACEHOLDER_KEY
        else:
            cfg = {"mcp": {}}
            env[cred_key] = cred_val

        (xdg_dir / "config" / "opencode" / "opencode.json").write_text(
            json.dumps(cfg, indent=2),
            encoding="utf-8",
        )

        cmd = [
            "opencode",
            "run",
            "--standalone",
            "--format",
            "json",
            "--archived",
            "--title",
            f"h1-{task_id}-{arm}-r{round_idx}",
            "--model",
            model,
            "--file",
            str(prompt_file),
            "--",
            "Execute the task described in the attached file in this workspace.",
        ]

        _LAST_STDOUT_EVENTS.events = ()
        try:
            status, rc, stdout, stderr, elapsed, post_stop_hang = _run_subprocess_with_tree_kill(
                cmd,
                cwd=workspace_dir,
                env=env,
                timeout_seconds=timeout_seconds,
                post_stop_grace_seconds=post_stop_grace_seconds,
            )
        except OSError as exc:
            return AgentProcessResult(
                status="startup_error",
                returncode=None,
                stdout="",
                stderr="",
                elapsed_sec=0.0,
                error_message=sanitize_text(f"{type(exc).__name__}: {exc}"),
                proxy_summary=proxy.summary().to_dict() if proxy is not None else None,
            )
        captured_events = tuple(getattr(_LAST_STDOUT_EVENTS, "events", ()) or ())
        _LAST_STDOUT_EVENTS.events = ()

        err_msg = ""
        if status == "timeout":
            err_msg = f"timeout_after_{timeout_seconds}s"
        elif status == "post_stop_hang":
            err_msg = f"post_stop_hang_after_{post_stop_grace_seconds}s"
        elif status == "process_error":
            err_msg = _extract_error_detail(rc, stdout, stderr)

        return AgentProcessResult(
            status=status,  # type: ignore[arg-type]
            returncode=rc,
            stdout=stdout,
            stderr=stderr,
            elapsed_sec=elapsed,
            error_message=err_msg,
            post_stop_hang=post_stop_hang,
            proxy_summary=proxy.summary().to_dict() if proxy is not None else None,
            stdout_events=captured_events,
        )
    finally:
        if proxy is not None:
            proxy.stop()


def _run_verify_tool_with_timeout(
    cmd: list[str],
    *,
    cwd: Path,
    env: dict[str, str],
    timeout_seconds: int,
    timeout_label: str,
) -> tuple[int, str, str]:
    """Executa ferramenta de verificação com timeout e tree-kill garantido."""
    popen_kwargs: dict[str, Any] = {
        "cwd": str(cwd),
        "env": env,
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
    }
    if os.name == "nt":
        popen_kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        popen_kwargs["start_new_session"] = True

    proc = subprocess.Popen(cmd, **popen_kwargs)
    try:
        out, err = proc.communicate(timeout=timeout_seconds)
        return int(proc.returncode or 0), out or "", err or ""
    except subprocess.TimeoutExpired:
        _kill_process_tree(proc)
        with contextlib.suppress(OSError, subprocess.TimeoutExpired):
            out, err = proc.communicate(timeout=2)
        return -1, "", f"{timeout_label}_after_{timeout_seconds}s"


def _verify_workspace(
    *,
    repo_root: Path,
    workspace_dir: Path,
    verifier_dir: Path,
    task_id: str,
    pytest_timeout_seconds: int = PYTEST_VERIFY_TIMEOUT_SECONDS,
    ruff_timeout_seconds: int = RUFF_VERIFY_TIMEOUT_SECONDS,
) -> tuple[bool, str, int, int]:
    """Executa ``pytest`` e ``ruff`` com env por allowlist e oráculo isolado fora do workspace."""
    spec = TASK_SPECS[task_id]
    oracle_src = repo_root / "benchmarks" / "h1" / "tasks" / task_id / "test_oracle.py"
    for sub in ("appdata", "localappdata"):
        (verifier_dir / sub).mkdir(parents=True, exist_ok=True)
    isolated_oracle = verifier_dir / "test_oracle.py"
    shutil.copy2(oracle_src, isolated_oracle)
    oracle_sha_before = _sha256_file(isolated_oracle)

    env = {
        k: os.environ[k]
        for k in ("PATH", "PATHEXT", "SYSTEMROOT", "COMSPEC", "WINDIR")
        if k in os.environ
    }
    env.update(
        {
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONPATH": str(workspace_dir / "src"),
            "TEMP": str(verifier_dir),
            "TMP": str(verifier_dir),
            "USERPROFILE": str(verifier_dir),
            "HOME": str(verifier_dir),
            "APPDATA": str(verifier_dir / "appdata"),
            "LOCALAPPDATA": str(verifier_dir / "localappdata"),
            "PSModuleAnalysisCachePath": str(verifier_dir / "localappdata" / "ps_module_analysis_cache"),
        }
    )

    pytest_cmd = [
        sys.executable,
        "-m",
        "pytest",
        "-q",
        "-c",
        str(workspace_dir / "pyproject.toml"),
        "--rootdir",
        str(workspace_dir),
        "-o",
        f"cache_dir={verifier_dir / '.pytest_cache'}",
        *sorted(spec["subsystem_tests"]),
        str(isolated_oracle),
    ]
    p_rc, p_out, p_err = _run_verify_tool_with_timeout(
        pytest_cmd,
        cwd=workspace_dir,
        env=env,
        timeout_seconds=pytest_timeout_seconds,
        timeout_label="pytest_timeout",
    )

    oracle_tampered = (
        not isolated_oracle.is_file() or _sha256_file(isolated_oracle) != oracle_sha_before
    )

    ruff_cmd = [
        sys.executable,
        "-m",
        "ruff",
        "check",
        "--config",
        str(workspace_dir / "pyproject.toml"),
        "--cache-dir",
        str(verifier_dir / ".ruff_cache"),
        *spec["targets"],
    ]
    r_rc, r_out, r_err = _run_verify_tool_with_timeout(
        ruff_cmd,
        cwd=workspace_dir,
        env=env,
        timeout_seconds=ruff_timeout_seconds,
        timeout_label="ruff_timeout",
    )

    ok = (not oracle_tampered) and p_rc == 0 and r_rc == 0
    tamper_note = "oracle_tampered=True\n" if oracle_tampered else ""
    feedback = sanitize_text(
        f"{tamper_note}pytest_rc={p_rc}\n{p_out[-1500:]}\n{p_err[-500:]}\n"
        f"ruff_rc={r_rc}\n{r_out[-800:]}\n{r_err[-300:]}"
    )
    return ok, feedback, p_rc, r_rc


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


def _record_effective_cost(rec: dict[str, Any]) -> float:
    candidates = [
        float(rec[k])
        for k in ("cost_usd", "proxy_cost_usd", "effective_cost_usd")
        if _is_strict_non_neg_number(rec.get(k))
    ]
    return max(candidates) if candidates else 0.0


def _sum_existing_runs_cost(runs_path: Path | None) -> float:
    if runs_path is None or not runs_path.is_file():
        return 0.0
    try:
        payload = json.loads(runs_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return 0.0
    total = 0.0
    for rec in payload.get("runs", []):
        if isinstance(rec, dict):
            total += _record_effective_cost(rec)
    return total


def _check_t1_pilot_gate(
    runs_path: Path | None,
    *,
    max_pilot_cost: float = T1_PILOT_MAX_COST_USD,
) -> tuple[bool, str]:
    """Exige par ``T1`` A/B completo e reconciliado dentro do teto antes de liberar ``T2..T5``."""
    if runs_path is None or not runs_path.is_file():
        return False, "runs_file_missing"
    try:
        payload = json.loads(runs_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False, "runs_file_unreadable"
    runs = payload.get("runs", [])
    if not isinstance(runs, list):
        return False, "runs_list_invalid"

    valid_t1: dict[str, dict[str, Any]] = {}
    for rec in runs:
        if not isinstance(rec, dict) or rec.get("task_id") != "T1":
            continue
        arm = rec.get("arm")
        if arm not in ("without_cockpit", "with_cockpit"):
            continue
        if (
            rec.get("protocol_version") == PROTOCOL_VERSION
            and rec.get("base_sha") == BASE_SHA
            and rec.get("model") == FROZEN_MODEL
            and rec.get("run_status") == "completed"
            and rec.get("scope_valid") is True
            and rec.get("tokens_source") == "PROVIDER_REPORTED"
            and rec.get("telemetry_reconciled") is True
        ):
            valid_t1[arm] = rec

    missing = [arm for arm in ("without_cockpit", "with_cockpit") if arm not in valid_t1]
    if missing:
        return False, "missing_valid_t1_arms:" + ",".join(missing)

    pilot_cost = sum(_record_effective_cost(valid_t1[arm]) for arm in ("without_cockpit", "with_cockpit"))
    if pilot_cost > max_pilot_cost:
        return False, f"t1_pilot_cost_exceeded:{round(pilot_cost, 6)}>{max_pilot_cost}"
    return True, "ok"


def _reconcile_round_proxy(
    proxy_summary_dict: dict[str, Any] | None,
    parsed: ParsedNdjsonMetrics,
) -> tuple[bool, list[str]]:
    if proxy_summary_dict is None:
        return False, ["missing_proxy_summary"]
    from benchmarks.h1.diagnostic_proxy import (  # noqa: PLC0415
        ProxyUsageSummary,
        reconcile_proxy_vs_ndjson,
    )

    summary_obj = ProxyUsageSummary(
        request_count=int(proxy_summary_dict["request_count"]),
        max_concurrent_requests=int(proxy_summary_dict["max_concurrent_requests"]),
        status_codes=tuple(int(c) for c in proxy_summary_dict["status_codes"]),
        prompt_tokens=int(proxy_summary_dict["prompt_tokens"]),
        completion_tokens=int(proxy_summary_dict["completion_tokens"]),
        cached_tokens=int(proxy_summary_dict["cached_tokens"]),
        cache_write_tokens=int(proxy_summary_dict["cache_write_tokens"]),
        reasoning_tokens=int(proxy_summary_dict["reasoning_tokens"]),
        cost_usd=proxy_summary_dict["cost_usd"],
        cost_reported=bool(proxy_summary_dict["cost_reported"]),
        parse_errors=tuple(str(e) for e in proxy_summary_dict["parse_errors"]),
    )
    return reconcile_proxy_vs_ndjson(summary_obj, parsed)


def _enforce_inter_run_cooldown(
    runs_path: Path | None,
    cooldown_seconds: int,
    *,
    sleep_fn: Callable[[float], None] = time.sleep,
    now_fn: Callable[[], datetime] | None = None,
) -> float | None:
    """Garante pausa inter-execução em relação ao último ``finished_at`` válido em ``runs.json``."""
    if runs_path is None or not runs_path.is_file() or cooldown_seconds <= 0:
        return None
    try:
        payload = json.loads(runs_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    runs = payload.get("runs", [])
    if not isinstance(runs, list):
        return None

    last_finished_raw: str | None = None
    for rec in reversed(runs):
        if not isinstance(rec, dict):
            continue
        if rec.get("run_status") in ("startup_error", "budget_cap_reached", "pilot_gate_blocked"):
            continue
        fin = rec.get("finished_at")
        if isinstance(fin, str) and fin.strip():
            last_finished_raw = fin.strip()
            break
    if last_finished_raw is None:
        return None

    last_finished = datetime.fromisoformat(last_finished_raw)
    if last_finished.tzinfo is None:
        last_finished = last_finished.replace(tzinfo=UTC)
    now = now_fn() if now_fn is not None else datetime.now(UTC)
    if now.tzinfo is None:
        now = now.replace(tzinfo=UTC)

    elapsed = (now - last_finished).total_seconds()
    if 0.0 <= elapsed < cooldown_seconds:
        sleep_fn(cooldown_seconds - elapsed)
        after = now_fn() if now_fn is not None else datetime.now(UTC)
        if after.tzinfo is None:
            after = after.replace(tzinfo=UTC)
        real_elapsed = (after - last_finished).total_seconds()
        return round(max(0.0, real_elapsed), 3)
    return round(elapsed, 3)


def _save_diagnostic_round_logs(
    *,
    run_id: str,
    round_idx: int,
    stdout: str,
    stderr: str,
    elapsed_sec: float = 0.0,
    stdout_events: tuple[dict[str, Any], ...] = (),
) -> bool:
    """Salva NDJSON e stderr sanitizados em ``%TEMP%/h1-diagnostics/<run_id>``."""
    diag_dir = Path(tempfile.gettempdir()) / "h1-diagnostics" / run_id
    try:
        diag_dir.mkdir(parents=True, exist_ok=True)
        ndjson_lines: list[str] = []
        if stdout_events:
            for ev in stdout_events:
                raw_line = str(ev.get("raw") or "").strip()
                if not raw_line:
                    continue
                ndjson_lines.append(
                    json.dumps(
                        {
                            "elapsed_sec": ev.get("elapsed_sec", elapsed_sec),
                            "ts": ev.get("ts") or _utc_now_iso(),
                            "raw": sanitize_text(raw_line),
                        },
                        ensure_ascii=False,
                    )
                )
        else:
            ts = _utc_now_iso()
            for raw_line in stdout.splitlines():
                stripped = raw_line.strip()
                if not stripped:
                    continue
                ndjson_lines.append(
                    json.dumps(
                        {
                            "elapsed_sec": elapsed_sec,
                            "ts": ts,
                            "raw": sanitize_text(stripped),
                        },
                        ensure_ascii=False,
                    )
                )
        (diag_dir / f"round_{round_idx}.ndjson").write_text(
            ("\n".join(ndjson_lines) + "\n") if ndjson_lines else "",
            encoding="utf-8",
        )
        (diag_dir / f"round_{round_idx}.stderr.txt").write_text(
            sanitize_text(stderr),
            encoding="utf-8",
        )
        return True
    except OSError:
        return False


def _check_arm_preconditions(
    runs_path: Path | None,
    *,
    task_id: str,
    arm: str,
) -> tuple[RunStatusType | None, str]:
    """Impede repetição de par já registrado e violação da ordem declarada em ``TASK_SPECS``."""
    order = TASK_SPECS[task_id]["order"]
    first_arm = order[0]
    if runs_path is None or not runs_path.is_file():
        if arm != first_arm:
            return "order_violation", f"arm_order_violation:expected_first={first_arm}"
        return None, "ok"
    try:
        payload = json.loads(runs_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return "order_violation", "runs_file_unreadable"
    runs = payload.get("runs", [])
    if not isinstance(runs, list):
        return "order_violation", "runs_list_invalid"

    existing_first_valid = False
    for rec in runs:
        if not isinstance(rec, dict) or rec.get("task_id") != task_id:
            continue
        if rec.get("protocol_version") != PROTOCOL_VERSION:
            continue
        rec_arm = rec.get("arm")
        if rec_arm == arm:
            is_zero_startup = (
                rec.get("run_status") == "startup_error"
                and rec.get("step_count") == 0
                and rec.get("actual_tokens") is None
                and rec.get("cost_usd") in (None, 0.0)
                and rec.get("proxy_cost_usd") in (None, 0.0)
            )
            if not is_zero_startup:
                return "duplicate_run", f"duplicate_pair_exists:({task_id},{arm})"
        if rec_arm == first_arm and _is_valid_completed_record(rec):
            existing_first_valid = True

    if arm != first_arm and not existing_first_valid:
        return "order_violation", f"arm_order_violation:expected_first={first_arm}"
    return None, "ok"


def execute_single_run(
    *,
    repo_root: Path,
    task_id: str,
    arm: Literal["without_cockpit", "with_cockpit"],
    model: str = FROZEN_MODEL,
    timeout_seconds: int = DEFAULT_TIMEOUT_SECONDS,
    human_sec: float | None = None,
    runs_path: Path | None = None,
    max_cost_per_run: float = MAX_COST_PER_RUN_USD,
    max_total_cost: float = MAX_TOTAL_COST_USD,
    cooldown_seconds: int = INTER_RUN_COOLDOWN_SECONDS,
    require_t1_pilot: bool = True,
    max_pilot_cost: float = T1_PILOT_MAX_COST_USD,
    _sleep_fn: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Executa uma corrida isolada em ``%TEMP%`` com até ``MAX_REWORK_ROUNDS`` e limpeza garantida."""
    run_id = f"run_{uuid.uuid4().hex[:12]}"
    started_at = _utc_now_iso()
    runs_root = Path(tempfile.gettempdir()) / "h1-runs"
    runs_root.mkdir(parents=True, exist_ok=True)
    suffix = "com" if arm == "with_cockpit" else "sem"
    ws = runs_root / f"{task_id}-{suffix}-{run_id}"
    xdg = runs_root / f"{task_id}-{suffix}-xdg-{run_id}"
    verifier_dir = runs_root / f"{task_id}-{suffix}-verifier-{run_id}"
    db_copy = runs_root / f"{task_id}-{suffix}-cockpit-{run_id}.db"

    prompt_path = repo_root / "benchmarks" / "h1" / "tasks" / task_id / "prompt.md"
    oracle_path = repo_root / "benchmarks" / "h1" / "tasks" / task_id / "test_oracle.py"
    prompt_sha256 = _sha256_text_lf(prompt_path)
    oracle_sha256 = _sha256_text_lf(oracle_path)
    effective_order = list(TASK_SPECS[task_id]["order"])

    compile_sec = 0.0
    db_meta: dict[str, Any] = {}
    total_in = total_cr = total_cw = total_out = total_reas = total_steps = 0
    total_cost = 0.0
    total_proxy_cost = 0.0
    any_proxy_cost_seen = False
    total_agent_sec = 0.0
    tokens_source: Literal["PROVIDER_REPORTED", "UNAVAILABLE"] = "PROVIDER_REPORTED"
    cost_source: Literal["PROVIDER_REPORTED", "UNAVAILABLE"] = "PROVIDER_REPORTED"
    succeeded = False
    rework_rounds = 0
    run_status: RunStatusType = "completed"
    scope_valid = True
    unauthorized_files: list[str] = []
    modified_targets: list[str] = []
    diff_sha256 = ""
    pytest_rc: int | None = None
    ruff_rc: int | None = None
    error_detail = ""
    cleanup_verified = True
    cleanup_error = ""
    post_stop_hang_any = False
    telemetry_reconciled = True
    telemetry_reconciliation_errors: list[str] = []
    proxy_summaries: list[dict[str, Any]] = []
    observed_cooldown_sec: float | None = None
    diagnostic_logs_saved = False
    pre_spend_blocked = False

    prior_total_cost = _sum_existing_runs_cost(runs_path)

    record: dict[str, Any] | None = None
    try:
        pre_status, pre_reason = _check_arm_preconditions(runs_path, task_id=task_id, arm=arm)
        if pre_status is not None:
            run_status = pre_status
            succeeded = False
            tokens_source = "UNAVAILABLE"
            cost_source = "UNAVAILABLE"
            telemetry_reconciled = False
            error_detail = pre_reason
            pre_spend_blocked = True
        if not pre_spend_blocked and task_id != "T1" and require_t1_pilot:
            pilot_ok, pilot_reason = _check_t1_pilot_gate(
                runs_path, max_pilot_cost=max_pilot_cost
            )
            if not pilot_ok:
                run_status = "pilot_gate_blocked"
                succeeded = False
                tokens_source = "UNAVAILABLE"
                cost_source = "UNAVAILABLE"
                telemetry_reconciled = False
                error_detail = f"t1_pilot_gate_blocked:{pilot_reason}"
                pre_spend_blocked = True
        if not pre_spend_blocked and prior_total_cost >= max_total_cost:
            run_status = "budget_cap_reached"
            succeeded = False
            tokens_source = "UNAVAILABLE"
            cost_source = "UNAVAILABLE"
            telemetry_reconciled = False
            error_detail = (
                f"max_total_cost_reached:{round(prior_total_cost, 6)}>={max_total_cost}"
            )
            pre_spend_blocked = True
        if not pre_spend_blocked:
            observed_cooldown_sec = _enforce_inter_run_cooldown(
                runs_path, cooldown_seconds, sleep_fn=_sleep_fn
            )
            _prepare_clean_workspace(repo_root, ws)
            xdg.mkdir(parents=True, exist_ok=True)
            verifier_dir.mkdir(parents=True, exist_ok=True)
            baseline = _snapshot_workspace_files(ws)

            context_prefix = ""
            if arm == "with_cockpit":
                context_prefix, compile_sec, db_meta = _compile_cockpit_context(
                    repo_root=repo_root,
                    workspace_dir=ws,
                    db_copy=db_copy,
                )

            base_prompt = prompt_path.read_text(encoding="utf-8")
            full_prompt = (
                f"{context_prefix}\n\n---\n\n{base_prompt}" if context_prefix else base_prompt
            )
            last_feedback = ""

            for round_idx in range(MAX_REWORK_ROUNDS + 1):
                effective_run_cost = max(total_cost, total_proxy_cost)
                if effective_run_cost >= max_cost_per_run:
                    run_status = "budget_cap_reached"
                    succeeded = False
                    error_detail = (
                        f"max_cost_per_run_reached:{round(effective_run_cost, 6)}>={max_cost_per_run}"
                    )
                    rework_rounds = round_idx
                    break
                if (prior_total_cost + effective_run_cost) >= max_total_cost:
                    run_status = "budget_cap_reached"
                    succeeded = False
                    error_detail = (
                        f"max_total_cost_reached:{round(prior_total_cost + effective_run_cost, 6)}>={max_total_cost}"
                    )
                    rework_rounds = round_idx
                    break

                remaining_budget = max(
                    0.0,
                    min(
                        max_cost_per_run - effective_run_cost,
                        max_total_cost - prior_total_cost - effective_run_cost,
                    ),
                )
                prompt_to_send = (
                    full_prompt
                    if round_idx == 0
                    else f"{full_prompt}\n\n## Falhas anteriores (corrija):\n{last_feedback}"
                )
                proc = _run_opencode_agent(
                    repo_root=repo_root,
                    workspace_dir=ws,
                    xdg_dir=xdg,
                    prompt_text=prompt_to_send,
                    model=model,
                    timeout_seconds=timeout_seconds,
                    task_id=task_id,
                    arm=arm,
                    round_idx=round_idx,
                    max_spend_usd=remaining_budget,
                )
                total_agent_sec += proc.elapsed_sec
                if _save_diagnostic_round_logs(
                    run_id=run_id,
                    round_idx=round_idx,
                    stdout=proc.stdout,
                    stderr=proc.stderr,
                    elapsed_sec=proc.elapsed_sec,
                    stdout_events=proc.stdout_events,
                ):
                    diagnostic_logs_saved = True
                if proc.post_stop_hang:
                    post_stop_hang_any = True
                if proc.proxy_summary is not None:
                    proxy_summaries.append(proc.proxy_summary)
                    p_cost = proc.proxy_summary.get("cost_usd")
                    if _is_strict_non_neg_number(p_cost):
                        total_proxy_cost += float(p_cost)
                        any_proxy_cost_seen = True

                parsed = parse_multistep_ndjson(proc.stdout)
                if parsed.tokens_source != "PROVIDER_REPORTED" or parsed.actual_tokens is None:
                    tokens_source = "UNAVAILABLE"
                    cost_source = "UNAVAILABLE"
                    telemetry_reconciled = False
                    telemetry_reconciliation_errors.append(
                        f"round_{round_idx}:ndjson:{parsed.error_reason}"
                    )
                else:
                    total_in += parsed.input_uncached or 0
                    total_cr += parsed.cache_read or 0
                    total_cw += parsed.cache_write or 0
                    total_out += parsed.output or 0
                    total_reas += parsed.reasoning or 0
                    total_steps += parsed.step_count
                    if parsed.cost_source == "PROVIDER_REPORTED" and parsed.cost_usd is not None:
                        total_cost += parsed.cost_usd
                    else:
                        cost_source = "UNAVAILABLE"

                    rec_ok, rec_errs = _reconcile_round_proxy(proc.proxy_summary, parsed)
                    if not rec_ok:
                        telemetry_reconciled = False
                        telemetry_reconciliation_errors.extend(
                            f"round_{round_idx}:{e}" for e in rec_errs
                        )

                scope_ok, unauth, mod_targets, diff_sha256 = check_workspace_scope(
                    baseline=baseline,
                    workspace_dir=ws,
                    allowed_targets=TASK_SPECS[task_id]["targets"],
                )
                unauthorized_files = unauth
                modified_targets = mod_targets
                if not scope_ok:
                    scope_valid = False

                if proc.status != "completed":
                    run_status = proc.status
                    succeeded = False
                    scope_note = f"unauthorized_files={','.join(unauth)}" if not scope_ok else ""
                    if proc.error_message and scope_note:
                        error_detail = f"{proc.error_message}; {scope_note}"
                    else:
                        error_detail = proc.error_message or scope_note
                    rework_rounds = round_idx
                    break

                if not scope_ok:
                    run_status = "scope_violation"
                    succeeded = False
                    error_detail = f"unauthorized_files={','.join(unauth)}"
                    rework_rounds = round_idx
                    break

                ok, feedback, pytest_rc, ruff_rc = _verify_workspace(
                    repo_root=repo_root,
                    workspace_dir=ws,
                    verifier_dir=verifier_dir,
                    task_id=task_id,
                )

                post_scope_ok, post_unauth, post_mod, diff_sha256 = check_workspace_scope(
                    baseline=baseline,
                    workspace_dir=ws,
                    allowed_targets=TASK_SPECS[task_id]["targets"],
                )
                modified_targets = post_mod
                if not post_scope_ok:
                    scope_valid = False
                    unauthorized_files = post_unauth
                    run_status = "scope_violation"
                    succeeded = False
                    error_detail = f"post_verify_unauthorized_files={','.join(post_unauth)}"
                    rework_rounds = round_idx
                    break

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
        if total_steps == 0:
            tokens_source = "UNAVAILABLE"
            cost_source = "UNAVAILABLE"
            telemetry_reconciled = False
        error_detail = sanitize_text(f"{type(exc).__name__}: {exc}")
    finally:
        cleanup_verified, cleanup_error = _cleanup_paths(ws, xdg, verifier_dir, db_copy)
        actual_tokens = (
            total_in + total_cw + total_out + total_reas
            if tokens_source == "PROVIDER_REPORTED"
            else None
        )
        record = {
            "run_id": run_id,
            "protocol_version": PROTOCOL_VERSION,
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
            "telemetry_reconciled": telemetry_reconciled,
            "telemetry_reconciliation_errors": telemetry_reconciliation_errors,
            "proxy_summary": proxy_summaries[-1] if proxy_summaries else None,
            "proxy_summaries": proxy_summaries,
            "post_stop_hang": post_stop_hang_any,
            "inter_run_cooldown_sec": cooldown_seconds,
            "observed_cooldown_sec": observed_cooldown_sec,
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
                if tokens_source == "PROVIDER_REPORTED" and cost_source == "PROVIDER_REPORTED"
                else None
            ),
            "proxy_cost_usd": round(total_proxy_cost, 8) if any_proxy_cost_seen else None,
            "effective_cost_usd": round(max(total_cost, total_proxy_cost), 8),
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
            "error_detail": error_detail,
            "cleanup_verified": cleanup_verified,
            "cleanup_error": cleanup_error,
            "diagnostic_dir_name": run_id,
            "diagnostic_logs_saved": diagnostic_logs_saved,
            **db_meta,
            "missing_context": [],
            "unnecessary_context": [],
        }
        if not pre_spend_blocked:
            _persist_run_record(runs_path, record)

    assert record is not None
    return record


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Runner isolado e relatório do Experimento H1.")
    parser.add_argument("--runs-file", default="benchmarks/h1/runs_v1_6.json")
    parser.add_argument("--report", action="store_true")
    parser.add_argument("--print-compiled-context", action="store_true")
    parser.add_argument("--task", choices=sorted(TASK_SPECS.keys()))
    parser.add_argument("--arm", choices=["without_cockpit", "with_cockpit"])
    parser.add_argument("--human-sec", type=float, default=None)
    parser.add_argument("--cooldown-sec", type=int, default=INTER_RUN_COOLDOWN_SECONDS)
    args = parser.parse_args(argv)

    repo_root = Path(__file__).resolve().parents[2]

    if args.print_compiled_context:
        from benchmarks.h1.seed_f7b71d94 import build_and_compile_clean_f7b71d94_context  # noqa: PLC0415

        with tempfile.TemporaryDirectory(prefix="h1-preview-ctx-") as tmp_dir:
            db_copy = Path(tmp_dir) / "seed_preview.db"
            rendered_md, elapsed, db_meta = build_and_compile_clean_f7b71d94_context(
                repo_root=repo_root,
                db_copy=db_copy,
            )
        print(json.dumps({"compile_sec": elapsed, "db_meta": db_meta}, indent=2, ensure_ascii=False))
        print("\n--- COMPILED_MARKDOWN_BEGIN ---")
        print(rendered_md, end="")
        print("--- COMPILED_MARKDOWN_END ---")
        return 0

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
            cooldown_seconds=args.cooldown_sec,
        )
        print(json.dumps(record, indent=2, ensure_ascii=False))
        return 0 if record["task_succeeded"] else 1

    parser.print_help()
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
