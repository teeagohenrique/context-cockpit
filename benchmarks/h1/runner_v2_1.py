"""Runner experimental isolado e avaliador de veredito para h1-v2.1a (B vs A).

Mede exclusivamente ``instruction_only`` contra ``control`` em tarefas locais de código.
Não mede MCP Progressive Disclosure nem conhecimento governado (reservado a h1-v2.1b).
Protocolo congelado em ``benchmarks/h1/PROTOCOL_v2_1.md``.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import shutil
import statistics
import sys
import tempfile
import time
import urllib.error
import urllib.request
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from benchmarks.h1.runner import (
    BASE_SHA,
    DEFAULT_TIMEOUT_SECONDS,
    FROZEN_MODEL,
    INTER_RUN_COOLDOWN_SECONDS,
    PYTEST_VERIFY_TIMEOUT_SECONDS,
    RUFF_VERIFY_TIMEOUT_SECONDS,
    TASK_SPECS,
    _cleanup_paths,
    _prepare_clean_workspace,
    _reconcile_round_proxy,
    _resolve_provider_credential,
    _run_opencode_agent,
    _run_verify_tool_with_timeout,
    _sha256_file,
    _snapshot_workspace_files,
    check_workspace_scope,
    parse_multistep_ndjson,
    sanitize_text,
)

PROTOCOL_VERSION = "h1-v2.1a"
SCOPE_BOUNDARY = "instruction_only_vs_control_not_mcp"
DEFAULT_RUNS_PATH = Path("benchmarks/h1/runs_v2_1a.json")
FORBIDDEN_RUNS_FILENAMES = frozenset(
    {"runs_v1_5.json", "runs_v1_6.json", "runs_v2_0.json", "runs.json"}
)
_TASKS_DIR = Path(__file__).resolve().parent / "tasks"

OPENROUTER_KEY_URL = "https://openrouter.ai/api/v1/key"
KEY_QUERY_TIMEOUT_SECONDS = 15.0
RESERVE_BOUND_MODEL = "openrouter/anthropic/claude-sonnet-5.6"
RESERVE_MAX_TOKENS = 128_000
RESERVE_MAX_OUTPUT_RATE_USD_PER_M = 10.0
PER_CALL_MAX_TOKENS_RESERVE_USD = 1.28
MAX_SINGLE_RUN_ESTIMATE_USD = 0.30
PER_SLOT_FLOOR_USD = 0.20
ESTIMATED_RUN_COST_USD = 0.20
_PCT_EPS = 1e-9  # tolerância numérica para limiares de ponto flutuante (10.0 e -5.0)

EXIT_OK = 0
EXIT_INVALID_RUN = 1
EXIT_BUDGET_CAP = 2
EXIT_PREFLIGHT = 3
EXIT_PHASE_2_GATE = 4
PREFLIGHT_INSUFFICIENT = "PREFLIGHT_INSUFFICIENT_HEADROOM"
PREFLIGHT_KEY_FAILED = "PREFLIGHT_KEY_CHECK_FAILED"
PREFLIGHT_UNLIMITED_KEY = "PREFLIGHT_UNLIMITED_KEY_UNVERIFIED"

_OPENROUTER_KEY_URL_RE = re.compile(
    r"https://openrouter\.ai/[^\s\"'<>]*/keys/[^\s\"'<>]+",
    re.IGNORECASE,
)
_OPENROUTER_USER_ID_RE = re.compile(r"\buser_(?=[A-Za-z0-9]*\d)[A-Za-z0-9]{20,}\b")

SHORT_INSTRUCTION = (
    "Eficiência de leitura: evite ler arquivos extensos por completo quando precisar apenas de "
    "símbolos ou trechos específicos. Use `grep` para localizar rapidamente funções, classes ou "
    "linhas relevantes e leia apenas os intervalos necessários com `read` usando `offset` e "
    "`limit`. Você continua livre para consultar qualquer trecho do código original sempre que "
    "necessário para garantir correção total."
)

ArmName = Literal["control", "instruction_only"]
SlotKey = tuple[str, int, str]

SUBPHASE_1_SCHEDULE: tuple[tuple[str, int, ArmName], ...] = (
    ("T3", 1, "instruction_only"),
    ("T3", 1, "control"),
    ("T5", 1, "control"),
    ("T5", 1, "instruction_only"),
)

SUBPHASE_2_SCHEDULE: tuple[tuple[str, int, ArmName], ...] = (
    *SUBPHASE_1_SCHEDULE,
    ("T3", 2, "control"),
    ("T3", 2, "instruction_only"),
    ("T5", 2, "instruction_only"),
    ("T5", 2, "control"),
    ("T3", 3, "instruction_only"),
    ("T3", 3, "control"),
    ("T5", 3, "control"),
    ("T5", 3, "instruction_only"),
)

METRIC_KEYS = (
    "tokens_aggregate_median_pct",
    "cost_aggregate_median_pct",
    "tokens_per_task_median_pct",
    "cost_per_task_median_pct",
    "tokens_min_reduction_pct",
    "tokens_max_regression_pct",
    "cost_min_reduction_pct",
    "cost_max_regression_pct",
)


@dataclass(frozen=True)
class ComposedPrompt:
    arm: ArmName
    prompt: str
    prompt_chars: int
    prompt_sha256: str


@dataclass(frozen=True)
class KeyHeadroom:
    """Resultado fail-closed da consulta ``GET /api/v1/key`` (sem chave nem identificadores)."""

    ok: bool
    reason: str
    limit: float | None = None
    limit_remaining: float | None = None
    usage: float | None = None
    unlimited: bool = False


@dataclass(frozen=True)
class PreflightDecision:
    ok: bool
    code: str
    detail: str
    required_usd: float
    limit_remaining: float | None


@dataclass(frozen=True)
class ParsedV21Telemetry:
    cost_usd: float | None
    actual_tokens: int | None
    input_tokens: int | None
    cache_write_tokens: int | None
    cache_read_tokens: int | None
    output_tokens: int | None
    reasoning_tokens: int | None
    total_tokens_with_cache: int | None
    telemetry_reconciled: bool
    drift: int | None
    steps: int
    step_finish_valid: bool
    target_full_reads_count: int
    target_partial_reads_count: int
    target_unknown_reads_count: int
    target_read_output_chars: int
    all_full_reads_count: int
    all_partial_reads_count: int
    all_unknown_reads_count: int
    all_read_output_chars: int
    grep_calls_count: int
    all_grep_output_chars: int
    tool_telemetry_valid: bool
    malformed_tool_use_count: int
    ndjson_decode_error_count: int
    error_reason: str


@dataclass(frozen=True)
class VerifyOutcome:
    ok: bool
    detail: str
    pytest_rc: int
    ruff_rc: int
    pytest_elapsed_sec: float
    ruff_elapsed_sec: float
    oracle_tampered: bool


def _sha256_str(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _now_monotonic() -> float:
    return time.monotonic()


def _is_non_neg_int(val: Any) -> bool:
    return isinstance(val, int) and not isinstance(val, bool) and val >= 0


def _is_finite_number(val: Any) -> bool:
    return isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(float(val))


def validate_reserve_compatibility(
    *,
    model: str = FROZEN_MODEL,
    max_tokens: int = RESERVE_MAX_TOKENS,
    max_output_rate_usd_per_m: float = RESERVE_MAX_OUTPUT_RATE_USD_PER_M,
    reserve_usd: float = PER_CALL_MAX_TOKENS_RESERVE_USD,
) -> None:
    """Valida fail-closed a compatibilidade da reserva por chamada com modelo e tarifa."""
    if model != RESERVE_BOUND_MODEL:
        raise ValueError(
            f"Reserva incompatível com model={model!r} (esperado {RESERVE_BOUND_MODEL!r})."
        )
    if isinstance(max_tokens, bool) or not isinstance(max_tokens, int) or max_tokens <= 0:
        raise ValueError(f"max_tokens inválido para reserva: {max_tokens!r}")
    if not _is_finite_number(max_output_rate_usd_per_m) or float(max_output_rate_usd_per_m) <= 0.0:
        raise ValueError(f"max_output_rate_usd_per_m inválido: {max_output_rate_usd_per_m!r}")
    if not _is_finite_number(reserve_usd) or float(reserve_usd) <= 0.0:
        raise ValueError(f"reserve_usd inválido: {reserve_usd!r}")
    required_min = (max_tokens * float(max_output_rate_usd_per_m)) / 1_000_000.0
    if float(reserve_usd) + 1e-9 < required_min:
        raise ValueError(
            f"reserve_usd={reserve_usd} abaixo do mínimo compatível ({required_min})."
        )


def validate_runs_output_path(runs_path: Path) -> Path:
    """Recusa fail-closed qualquer tentativa de gravar nos arquivos v1.5/v1.6/v2.0/legado."""
    normalized_name = runs_path.name.rstrip(" .").casefold()
    forbidden_folded = {name.casefold() for name in FORBIDDEN_RUNS_FILENAMES}
    if normalized_name in forbidden_folded:
        raise ValueError(
            f"Caminho de saída proibido para h1-v2.1a: {runs_path.name!r}. "
            "Use benchmarks/h1/runs_v2_1a.json."
        )
    return runs_path


def get_phase_schedule(phase: int) -> tuple[tuple[str, int, ArmName], ...]:
    if phase == 1:
        return SUBPHASE_1_SCHEDULE
    if phase == 2:
        return SUBPHASE_2_SCHEDULE
    raise ValueError(f"Fase inválida: {phase!r}. Valores aceitos: 1 ou 2.")


def load_base_prompt(task_id: str) -> str:
    return (_TASKS_DIR / task_id / "prompt.md").read_text(encoding="utf-8")


def compose_arm_prompt(arm: ArmName, base_prompt: str) -> ComposedPrompt:
    if arm == "control":
        prompt = base_prompt
    elif arm == "instruction_only":
        prompt = f"{SHORT_INSTRUCTION}\n\n---\n\n{base_prompt}"
    else:
        raise ValueError(f"Braço experimental desconhecido: {arm!r}")
    return ComposedPrompt(
        arm=arm,
        prompt=prompt,
        prompt_chars=len(prompt),
        prompt_sha256=_sha256_str(prompt),
    )


def expected_prompt_hashes(tasks: Sequence[str] = ("T3", "T5")) -> dict[tuple[str, str], str]:
    """Calcula os hashes congelados de prompt para cada ``(task_id, arm)``."""
    hashes: dict[tuple[str, str], str] = {}
    for task_id in tasks:
        base_prompt = load_base_prompt(task_id)
        for arm in ("control", "instruction_only"):
            hashes[(task_id, arm)] = compose_arm_prompt(arm, base_prompt).prompt_sha256  # type: ignore[arg-type]
    return hashes


_default_expected_prompt_hashes = expected_prompt_hashes


# ---------------------------------------------------------------------------
# Pré-voo de headroom OpenRouter
# ---------------------------------------------------------------------------


def _headroom_fail(reason: str) -> KeyHeadroom:
    return KeyHeadroom(ok=False, reason=reason)


def query_openrouter_key_headroom(
    api_key: str,
    *,
    timeout_seconds: float = KEY_QUERY_TIMEOUT_SECONDS,
) -> KeyHeadroom:
    """Consulta ``GET /api/v1/key`` no endpoint fixo em modo fail-closed."""
    if not isinstance(api_key, str) or not api_key.strip():
        return _headroom_fail("missing_api_key")
    request = urllib.request.Request(  # noqa: S310
        OPENROUTER_KEY_URL,
        method="GET",
        headers={"Authorization": f"Bearer {api_key.strip()}", "Accept": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout_seconds) as resp:  # noqa: S310
            status = getattr(resp, "status", None)
            raw = resp.read()
    except urllib.error.HTTPError as exc:
        return _headroom_fail(f"http_{exc.code}")
    except urllib.error.URLError as exc:
        return _headroom_fail("timeout" if isinstance(exc.reason, TimeoutError) else "url_error")
    except TimeoutError:
        return _headroom_fail("timeout")
    except OSError:
        return _headroom_fail("os_error")

    if status != 200:
        return _headroom_fail(f"http_{status}")
    try:
        text = raw.decode("utf-8") if isinstance(raw, bytes | bytearray) else str(raw)
        payload = json.loads(text)
    except (UnicodeDecodeError, json.JSONDecodeError):
        return _headroom_fail("malformed_json")
    if not isinstance(payload, dict) or not isinstance(payload.get("data"), dict):
        return _headroom_fail("malformed_payload")

    data = payload["data"]
    limit = data.get("limit")
    remaining = data.get("limit_remaining")
    usage = data.get("usage")
    if usage is not None and (not _is_finite_number(usage) or float(usage) < 0.0):
        return _headroom_fail("invalid_usage")
    usage_val = float(usage) if usage is not None else None

    if limit is None and remaining is None:
        return KeyHeadroom(ok=True, reason="unlimited_key", usage=usage_val, unlimited=True)
    if limit is None:
        return _headroom_fail("inconsistent_limit_fields")
    if not _is_finite_number(limit) or float(limit) < 0.0:
        return _headroom_fail("invalid_limit")
    if remaining is None:
        return _headroom_fail("limit_remaining_missing_with_limit")
    if not _is_finite_number(remaining) or float(remaining) < 0.0:
        return _headroom_fail("invalid_limit_remaining")
    if float(remaining) > float(limit) + 1e-9:
        return _headroom_fail("inconsistent_limit_remaining")
    return KeyHeadroom(
        ok=True,
        reason="ok",
        limit=float(limit),
        limit_remaining=float(remaining),
        usage=usage_val,
    )


def required_campaign_headroom(remaining_cost_cap: float) -> float:
    return round(max(0.0, float(remaining_cost_cap)) + PER_CALL_MAX_TOKENS_RESERVE_USD, 6)


def required_slot_headroom(remaining_cost_cap: float) -> float:
    base = min(max(0.0, float(remaining_cost_cap)), MAX_SINGLE_RUN_ESTIMATE_USD)
    floor = PER_CALL_MAX_TOKENS_RESERVE_USD + PER_SLOT_FLOOR_USD
    return round(max(base + PER_CALL_MAX_TOKENS_RESERVE_USD, floor), 6)


def evaluate_preflight(
    headroom: KeyHeadroom,
    required_usd: float,
    *,
    allow_unlimited_key: bool = False,
) -> PreflightDecision:
    if not headroom.ok:
        return PreflightDecision(False, PREFLIGHT_KEY_FAILED, headroom.reason, required_usd, None)
    if headroom.unlimited or headroom.limit_remaining is None:
        if not allow_unlimited_key:
            return PreflightDecision(
                False,
                PREFLIGHT_UNLIMITED_KEY,
                "unlimited_key_requires_allow_unlimited_key",
                required_usd,
                None,
            )
        return PreflightDecision(True, "OK", "unlimited_key", required_usd, None)
    if headroom.limit_remaining + 1e-9 >= required_usd:
        return PreflightDecision(True, "OK", "ok", required_usd, headroom.limit_remaining)
    return PreflightDecision(
        False,
        PREFLIGHT_INSUFFICIENT,
        f"required={required_usd} limit_remaining={headroom.limit_remaining}",
        required_usd,
        headroom.limit_remaining,
    )


def _run_preflight(
    api_key: str,
    required_usd: float,
    *,
    allow_unlimited_key: bool = False,
) -> PreflightDecision:
    return evaluate_preflight(
        query_openrouter_key_headroom(api_key),
        required_usd,
        allow_unlimited_key=allow_unlimited_key,
    )


# ---------------------------------------------------------------------------
# Parser NDJSON (telemetria dupla target_* / all_*)
# ---------------------------------------------------------------------------


def _normalize_tool_rel_path(raw_path: str) -> str:
    norm = raw_path.replace("\\", "/")
    while norm.startswith("./"):
        norm = norm[2:]
    return norm


def _matches_target_path(norm_fp: str, norm_targets: tuple[str, ...]) -> str | None:
    for target in norm_targets:
        if norm_fp == target or norm_fp.endswith(f"/{target}"):
            return target
    return None


def _lookup_line_count(norm_fp: str, counts: Mapping[str, int]) -> int | None:
    if norm_fp in counts:
        return counts[norm_fp]
    for key, value in counts.items():
        if norm_fp.endswith(f"/{key}"):
            return value
    return None


def _classify_read(
    offset: Any, limit: Any, line_count: int | None
) -> Literal["full", "partial", "unknown"]:
    if offset is not None and (isinstance(offset, bool) or not isinstance(offset, int)):
        return "unknown"
    if offset not in (None, 0, 1):
        return "partial"
    if limit is None:
        return "full"
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 0:
        return "unknown"
    if line_count is not None:
        return "full" if limit >= line_count else "partial"
    return "unknown"


def capture_line_counts(worktree_root: Path, rel_paths: Sequence[str]) -> dict[str, int]:
    """Conta linhas dos arquivos no worktree limpo (chamar ANTES de executar o agente)."""
    counts: dict[str, int] = {}
    for rel in rel_paths:
        path = worktree_root / rel
        if path.is_file():
            counts[_normalize_tool_rel_path(rel)] = len(
                path.read_text(encoding="utf-8").splitlines()
            )
    return counts


def capture_workspace_line_counts(
    snapshot: Mapping[str, tuple[str, bytes]],
) -> dict[str, int]:
    """Conta linhas de todos os arquivos de texto em ``before_snap`` (ignora binários)."""
    counts: dict[str, int] = {}
    for rel, (_, raw_bytes) in snapshot.items():
        if raw_bytes == b"<SYMLINK>":
            continue
        try:
            text = raw_bytes.decode("utf-8")
        except UnicodeDecodeError:
            continue
        counts[_normalize_tool_rel_path(rel)] = len(text.splitlines())
    return counts


def parse_v2_1_ndjson(
    raw_stdout: str,
    *,
    targets: Sequence[str] = (),
    target_line_counts: Mapping[str, int] | None = None,
    all_line_counts: Mapping[str, int] | None = None,
) -> ParsedV21Telemetry:
    """Extrai tokens/custo e telemetria dupla de leitura (alvo vs todas) em modo fail-closed."""
    base = parse_multistep_ndjson(raw_stdout)

    step_finish_count = 0
    step_finish_sum = 0
    step_finish_valid = True
    tool_telemetry_valid = True
    malformed = 0
    decode_errors = 0
    tgt_full = tgt_part = tgt_unk = tgt_chars = 0
    all_full = all_part = all_unk = all_chars = 0
    grep_calls = grep_chars = 0
    norm_targets = tuple(_normalize_tool_rel_path(t) for t in targets)
    counts: dict[str, int] = {
        _normalize_tool_rel_path(k): v for k, v in (all_line_counts or {}).items()
    }
    counts.update({_normalize_tool_rel_path(k): v for k, v in (target_line_counts or {}).items()})

    for line in raw_stdout.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        try:
            ev = json.loads(stripped)
        except json.JSONDecodeError:
            step_finish_valid = False
            tool_telemetry_valid = False
            decode_errors += 1
            continue
        if not isinstance(ev, dict):
            step_finish_valid = False
            tool_telemetry_valid = False
            decode_errors += 1
            continue

        ev_type = ev.get("type")
        part = ev.get("part")

        if ev_type == "step_finish":
            step_finish_count += 1
            tokens = part.get("tokens") if isinstance(part, dict) else None
            cache = tokens.get("cache") if isinstance(tokens, dict) else None
            if not isinstance(cache, dict):
                step_finish_valid = False
                continue
            inp, out, rsn = tokens.get("input"), tokens.get("output"), tokens.get("reasoning")
            cw, cr = cache.get("write"), cache.get("read")
            if all(_is_non_neg_int(v) for v in (inp, out, rsn, cw, cr)):
                step_finish_sum += inp + out + cw + rsn
            else:
                step_finish_valid = False
        elif ev_type == "tool_use":
            if not isinstance(part, dict):
                tool_telemetry_valid = False
                malformed += 1
                continue
            tool_name = str(part.get("tool") or "").strip().lower()
            state = part.get("state")
            tool_input = state.get("input") if isinstance(state, dict) else None
            if not tool_name or not isinstance(state, dict) or not isinstance(tool_input, dict):
                tool_telemetry_valid = False
                malformed += 1
                continue
            output = state.get("output")
            out_chars = len(output) if isinstance(output, str) else 0

            if tool_name == "grep":
                grep_calls += 1
                grep_chars += out_chars
            elif tool_name == "read":
                raw_fp = tool_input.get("filePath")
                if raw_fp is None:
                    raw_fp = tool_input.get("path")
                norm_fp = (
                    _normalize_tool_rel_path(raw_fp)
                    if isinstance(raw_fp, str) and raw_fp.strip()
                    else ""
                )
                offset = tool_input.get("offset")
                limit = tool_input.get("limit")
                if (
                    not norm_fp
                    or (offset is not None and not _is_non_neg_int(offset))
                    or (limit is not None and not _is_non_neg_int(limit))
                ):
                    tool_telemetry_valid = False
                    malformed += 1
                    continue
                kind = _classify_read(offset, limit, _lookup_line_count(norm_fp, counts))
                all_chars += out_chars
                if kind == "full":
                    all_full += 1
                elif kind == "partial":
                    all_part += 1
                else:
                    all_unk += 1
                if _matches_target_path(norm_fp, norm_targets) is not None:
                    tgt_chars += out_chars
                    if kind == "full":
                        tgt_full += 1
                    elif kind == "partial":
                        tgt_part += 1
                    else:
                        tgt_unk += 1

    step_finish_valid = step_finish_valid and step_finish_count > 0
    cost_valid = (
        base.cost_usd is not None
        and _is_finite_number(base.cost_usd)
        and float(base.cost_usd) >= 0.0
    )
    if (
        base.tokens_source == "PROVIDER_REPORTED"
        and base.actual_tokens is not None
        and step_finish_valid
        and cost_valid
    ):
        drift: int | None = abs(step_finish_sum - base.actual_tokens)
        reconciled = drift == 0
    else:
        drift = None
        reconciled = False

    return ParsedV21Telemetry(
        cost_usd=base.cost_usd,
        actual_tokens=base.actual_tokens,
        input_tokens=base.input_uncached,
        cache_write_tokens=base.cache_write,
        cache_read_tokens=base.cache_read,
        output_tokens=base.output,
        reasoning_tokens=base.reasoning,
        total_tokens_with_cache=base.total_tokens_with_cache,
        telemetry_reconciled=reconciled,
        drift=drift,
        steps=base.step_count,
        step_finish_valid=step_finish_valid,
        target_full_reads_count=tgt_full,
        target_partial_reads_count=tgt_part,
        target_unknown_reads_count=tgt_unk,
        target_read_output_chars=tgt_chars,
        all_full_reads_count=all_full,
        all_partial_reads_count=all_part,
        all_unknown_reads_count=all_unk,
        all_read_output_chars=all_chars,
        grep_calls_count=grep_calls,
        all_grep_output_chars=grep_chars,
        tool_telemetry_valid=tool_telemetry_valid,
        malformed_tool_use_count=malformed,
        ndjson_decode_error_count=decode_errors,
        error_reason=base.error_reason,
    )


# ---------------------------------------------------------------------------
# Sanitização estrutural e arquivamento
# ---------------------------------------------------------------------------


def _sanitize_text_extended(text: str) -> str:
    cleaned = sanitize_text(text)
    cleaned = _OPENROUTER_KEY_URL_RE.sub("<OPENROUTER_KEY_URL>", cleaned)
    return _OPENROUTER_USER_ID_RE.sub("<OPENROUTER_USER_ID>", cleaned)


def _sanitize_json_value(value: Any) -> Any:
    if isinstance(value, dict):
        sanitized: dict[Any, Any] = {}
        for key, item in value.items():
            if key == "user_id" and isinstance(item, str):
                sanitized[key] = "<OPENROUTER_USER_ID>"
            else:
                sanitized[key] = _sanitize_json_value(item)
        return sanitized
    if isinstance(value, list):
        return [_sanitize_json_value(item) for item in value]
    if isinstance(value, str):
        return _sanitize_text_extended(value)
    return value


def sanitize_ndjson_text(raw_ndjson: str) -> str:
    """Sanitiza NDJSON estruturalmente sem corromper JSON válido nem vazar identificadores."""
    if not raw_ndjson:
        return ""
    out_lines: list[str] = []
    for line in raw_ndjson.splitlines():
        if not line.strip():
            out_lines.append("")
            continue
        try:
            parsed = json.loads(line)
        except json.JSONDecodeError:
            out_lines.append(_sanitize_text_extended(line))
            continue
        out_lines.append(json.dumps(_sanitize_json_value(parsed), ensure_ascii=False))
    result = "\n".join(out_lines)
    if raw_ndjson.endswith("\n"):
        result += "\n"
    return result


def _archive_ndjson_outside_repo(
    run_id: str,
    round_idx: int,
    raw_stdout: str,
    stderr: str,
    *,
    archive_root: Path | None = None,
) -> Path:
    root = archive_root or (Path(tempfile.gettempdir()) / "cockpit_h1_v2_1a_diag_archive")
    archive_dir = root / run_id
    archive_dir.mkdir(parents=True, exist_ok=True)
    (archive_dir / f"round_{round_idx}.ndjson").write_text(
        sanitize_ndjson_text(raw_stdout), encoding="utf-8"
    )
    (archive_dir / f"round_{round_idx}.stderr.log").write_text(
        _sanitize_text_extended(stderr), encoding="utf-8"
    )
    return archive_dir


# ---------------------------------------------------------------------------
# Contabilidade
# ---------------------------------------------------------------------------


def _load_runs_payload(runs_path: Path) -> dict[str, Any]:
    if not runs_path.is_file():
        return {"protocol_version": PROTOCOL_VERSION, "base_sha": BASE_SHA, "runs": []}
    payload = json.loads(runs_path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("Arquivo de runs deve ser um objeto JSON.")
    if payload.get("protocol_version") != PROTOCOL_VERSION:
        raise ValueError(
            f"protocol_version incompatível: {payload.get('protocol_version')!r} != {PROTOCOL_VERSION!r}"
        )
    if payload.get("base_sha") != BASE_SHA:
        raise ValueError(
            f"base_sha incompatível: {payload.get('base_sha')!r} != {BASE_SHA!r}"
        )
    runs_raw = payload.get("runs")
    if not isinstance(runs_raw, list) or not all(isinstance(item, dict) for item in runs_raw):
        raise ValueError("Campo 'runs' deve ser uma lista de objetos JSON.")
    return payload


def _save_runs_payload(runs_path: Path, payload: dict[str, Any]) -> None:
    validate_runs_output_path(runs_path)
    runs_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = runs_path.with_name(runs_path.name + ".tmp")
    tmp_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(tmp_path, runs_path)


def _effective_run_spend_usd(rec: Mapping[str, Any]) -> float:
    cost = rec.get("cost_usd")
    if (
        rec.get("telemetry_reconciled") is True
        and _is_finite_number(cost)
        and float(cost) >= 0.0
    ):
        return float(cost)
    candidates: list[float] = []
    for key in ("cost_usd", "unreconciled_proxy_cost_usd", "unreconciled_ndjson_partial_cost_usd"):
        val = rec.get(key)
        if _is_finite_number(val) and float(val) > 0.0:
            candidates.append(float(val))
    return max(candidates) if candidates else 0.0


def _sum_accumulated_cost(runs: list[dict[str, Any]]) -> float:
    return math.fsum(_effective_run_spend_usd(rec) for rec in runs)


def _extract_unreconciled_diagnostics(
    raw_stdout: str,
    proxy_summary: Mapping[str, Any] | None,
    *,
    reconciled: bool,
) -> tuple[float | None, int | None, float | None]:
    """Custo/tokens parciais apenas para rastreabilidade contábil de runs não reconciliados."""
    if reconciled:
        return None, None, None

    proxy_cost: float | None = None
    if isinstance(proxy_summary, Mapping):
        raw_pc = proxy_summary.get("cost_usd")
        if _is_finite_number(raw_pc) and float(raw_pc) >= 0.0:
            proxy_cost = round(float(raw_pc), 6)

    partial_tokens = 0
    partial_cost = 0.0
    valid_steps = 0
    for line in raw_stdout.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        try:
            ev = json.loads(stripped)
        except json.JSONDecodeError:
            break
        if not isinstance(ev, dict) or ev.get("type") == "error":
            break
        if ev.get("type") != "step_finish":
            continue
        part = ev.get("part")
        tokens = part.get("tokens") if isinstance(part, dict) else None
        cache = tokens.get("cache") if isinstance(tokens, dict) else None
        if not isinstance(cache, dict):
            continue
        inp, out, rsn = tokens.get("input"), tokens.get("output"), tokens.get("reasoning")
        cw, cr = cache.get("write"), cache.get("read")
        cost_val = part.get("cost")
        if (
            all(_is_non_neg_int(v) for v in (inp, out, rsn, cw, cr))
            and _is_finite_number(cost_val)
            and float(cost_val) >= 0.0
        ):
            partial_tokens += inp + out + cw + rsn
            partial_cost += float(cost_val)
            valid_steps += 1

    if valid_steps == 0:
        return proxy_cost, None, None
    return proxy_cost, partial_tokens, round(partial_cost, 6)


# ---------------------------------------------------------------------------
# Verificação pós-sessão com tempos separados
# ---------------------------------------------------------------------------


def _verify_workspace_timed(
    *,
    repo_root: Path,
    workspace_dir: Path,
    verifier_dir: Path,
    task_id: str,
    pytest_timeout_seconds: int = PYTEST_VERIFY_TIMEOUT_SECONDS,
    ruff_timeout_seconds: int = RUFF_VERIFY_TIMEOUT_SECONDS,
) -> VerifyOutcome:
    """Espelha ``runner._verify_workspace`` cronometrando pytest e ruff separadamente."""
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
            "PSModuleAnalysisCachePath": str(
                verifier_dir / "localappdata" / "ps_module_analysis_cache"
            ),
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
    pytest_t0 = _now_monotonic()
    p_rc, p_out, p_err = _run_verify_tool_with_timeout(
        pytest_cmd,
        cwd=workspace_dir,
        env=env,
        timeout_seconds=pytest_timeout_seconds,
        timeout_label="pytest_timeout",
    )
    pytest_elapsed = round(_now_monotonic() - pytest_t0, 3)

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
    ruff_t0 = _now_monotonic()
    r_rc, r_out, r_err = _run_verify_tool_with_timeout(
        ruff_cmd,
        cwd=workspace_dir,
        env=env,
        timeout_seconds=ruff_timeout_seconds,
        timeout_label="ruff_timeout",
    )
    ruff_elapsed = round(_now_monotonic() - ruff_t0, 3)

    ok = (not oracle_tampered) and p_rc == 0 and r_rc == 0
    tamper_note = "oracle_tampered=True\n" if oracle_tampered else ""
    detail = sanitize_text(
        f"{tamper_note}pytest_rc={p_rc}\n{p_out[-1500:]}\n{p_err[-500:]}\n"
        f"ruff_rc={r_rc}\n{r_out[-800:]}\n{r_err[-300:]}"
    )
    return VerifyOutcome(
        ok=ok,
        detail=detail,
        pytest_rc=p_rc,
        ruff_rc=r_rc,
        pytest_elapsed_sec=pytest_elapsed,
        ruff_elapsed_sec=ruff_elapsed,
        oracle_tampered=oracle_tampered,
    )


# ---------------------------------------------------------------------------
# Avaliador
# ---------------------------------------------------------------------------


def reduction_pct(baseline: float | int, treatment: float | int) -> float | None:
    if baseline <= 0:
        return None
    return ((baseline - treatment) / baseline) * 100.0


def _extract_slot_key(r: Mapping[str, Any]) -> SlotKey | None:
    task_id = r.get("task_id")
    rep = r.get("rep")
    arm = r.get("arm")
    if (
        not isinstance(task_id, str)
        or isinstance(rep, bool)
        or not isinstance(rep, int)
        or not isinstance(arm, str)
    ):
        return None
    return (task_id, rep, arm)


def _is_valid_completed_run(
    r: Mapping[str, Any],
    *,
    expected_hashes: Mapping[tuple[str, str], str] | None = None,
) -> bool:
    drift = r.get("drift")
    tokens = r.get("actual_tokens")
    cost = r.get("cost_usd")
    hashes = _default_expected_prompt_hashes() if expected_hashes is None else expected_hashes
    task_id = r.get("task_id")
    arm = r.get("arm")
    if not isinstance(task_id, str) or not isinstance(arm, str):
        return False
    exp = hashes.get((task_id, arm))
    hashes_ok = isinstance(exp, str) and r.get("prompt_sha256") == exp
    return (
        r.get("protocol_version") == PROTOCOL_VERSION
        and r.get("base_sha") == BASE_SHA
        and r.get("model") == FROZEN_MODEL
        and hashes_ok
        and r.get("run_status") == "completed"
        and r.get("telemetry_reconciled") is True
        and r.get("tool_telemetry_valid") is True
        and r.get("step_finish_valid") is True
        and isinstance(drift, int)
        and not isinstance(drift, bool)
        and drift == 0
        and _is_non_neg_int(tokens)
        and _is_finite_number(cost)
        and float(cost) >= 0.0
    )


def _is_quality_passing_run(r: Mapping[str, Any]) -> bool:
    return (
        r.get("scope_valid") is True
        and r.get("task_succeeded") is True
        and r.get("oracle_tampered") is False
        and r.get("pytest_rc") == 0
        and r.get("ruff_rc") == 0
        and not isinstance(r.get("pytest_rc"), bool)
        and not isinstance(r.get("ruff_rc"), bool)
    )


def _report(
    phase: int,
    verdict: str,
    reason: str,
    *,
    metrics: dict[str, Any] | None = None,
    by_task: dict[str, Any] | None = None,
    pairs: list[dict[str, Any]] | None = None,
    failed_criteria: list[str] | None = None,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    report: dict[str, Any] = {
        "protocol_version": PROTOCOL_VERSION,
        "scope_boundary": SCOPE_BOUNDARY,
        "phase": phase,
        "verdict": verdict,
        "reason": reason,
        "metrics": metrics if metrics is not None else {k: None for k in METRIC_KEYS},
        "by_task": by_task,
        "pairs": pairs,
        "failed_criteria": failed_criteria if failed_criteria is not None else [],
    }
    if extra:
        report.update(extra)
    return report


def evaluate_v2_1_report(
    runs: list[dict[str, Any]],
    *,
    phase: int,
    expected_prompt_hashes: Mapping[tuple[str, str], str] | None = None,
) -> dict[str, Any]:
    """Avalia B vs A com as regras pré-registradas em ``PROTOCOL_v2_1.md`` (Seção 6)."""
    schedule = get_phase_schedule(phase)
    expected: set[SlotKey] = set(schedule)
    ordered_tasks = list(dict.fromkeys(task for task, _, _ in schedule))
    reps = sorted({rep for _, rep, _ in schedule})
    resolved_hashes = (
        _default_expected_prompt_hashes()
        if expected_prompt_hashes is None
        else expected_prompt_hashes
    )

    counts: dict[SlotKey, int] = {}
    by_slot: dict[SlotKey, Mapping[str, Any]] = {}
    for r in runs:
        key = _extract_slot_key(r)
        if key is not None and key in expected:
            counts[key] = counts.get(key, 0) + 1
            by_slot[key] = r
    duplicates = sorted(k for k, c in counts.items() if c > 1)
    if duplicates:
        return _report(
            phase,
            "INVALID_DUPLICATE_SLOTS",
            f"Slots duplicados detectados: {duplicates}.",
            extra={"duplicate_slots": [list(k) for k in duplicates]},
        )

    valid = {
        k
        for k in expected
        if k in by_slot and _is_valid_completed_run(by_slot[k], expected_hashes=resolved_hashes)
    }
    if valid != expected:
        return _report(
            phase,
            "INCOMPLETE",
            f"Slots concluídos e reconciliados: {len(valid)}/{len(expected)}.",
        )

    a_runs = [by_slot[k] for k in schedule if k[2] == "control"]
    b_runs = [by_slot[k] for k in schedule if k[2] == "instruction_only"]
    if not all(_is_quality_passing_run(r) for r in a_runs):
        return _report(
            phase,
            "INCONCLUSIVE_COMPARATOR_FAILED",
            "Run de control (A) falhou no gate de qualidade; comparação inválida.",
        )
    if not all(_is_quality_passing_run(r) for r in b_runs):
        return _report(
            phase,
            "NO_GO_QUALITY_REGRESSION",
            "Run de instruction_only (B) falhou no gate de qualidade.",
        )

    pairs: list[dict[str, Any]] = []
    for task in ordered_tasks:
        for rep in reps:
            a = by_slot[(task, rep, "control")]
            b = by_slot[(task, rep, "instruction_only")]
            r_tok = reduction_pct(a["actual_tokens"], b["actual_tokens"])
            r_cost = reduction_pct(float(a["cost_usd"]), float(b["cost_usd"]))
            if r_tok is None or r_cost is None:
                return _report(
                    phase,
                    "INCONCLUSIVE_COMPARATOR_FAILED",
                    f"Baseline não positivo em ({task}, rep={rep}); redução incalculável.",
                )
            pairs.append(
                {
                    "task_id": task,
                    "rep": rep,
                    "a_actual_tokens": a["actual_tokens"],
                    "b_actual_tokens": b["actual_tokens"],
                    "a_cost_usd": float(a["cost_usd"]),
                    "b_cost_usd": float(b["cost_usd"]),
                    "r_tokens_pct": r_tok,
                    "r_cost_pct": r_cost,
                }
            )

    tok_by_task = {
        t: statistics.median(p["r_tokens_pct"] for p in pairs if p["task_id"] == t)
        for t in ordered_tasks
    }
    cost_by_task = {
        t: statistics.median(p["r_cost_pct"] for p in pairs if p["task_id"] == t)
        for t in ordered_tasks
    }
    all_tok = [p["r_tokens_pct"] for p in pairs]
    all_cost = [p["r_cost_pct"] for p in pairs]
    tok_agg = statistics.median(tok_by_task.values())
    cost_agg = statistics.median(cost_by_task.values())
    metrics: dict[str, Any] = {
        "tokens_aggregate_median_pct": tok_agg,
        "cost_aggregate_median_pct": cost_agg,
        "tokens_per_task_median_pct": tok_by_task,
        "cost_per_task_median_pct": cost_by_task,
        "tokens_min_reduction_pct": min(all_tok),
        "tokens_max_regression_pct": max(0.0, -min(all_tok)),
        "cost_min_reduction_pct": min(all_cost),
        "cost_max_regression_pct": max(0.0, -min(all_cost)),
    }
    by_task = {
        t: {
            "median_tokens_pct": tok_by_task[t],
            "median_cost_pct": cost_by_task[t],
            "pairs": [p for p in pairs if p["task_id"] == t],
        }
        for t in ordered_tasks
    }
    per_task_positive = all(tok_by_task[t] > 0.0 and cost_by_task[t] > 0.0 for t in ordered_tasks)

    if phase == 1:
        if per_task_positive:
            return _report(
                phase,
                "GO_SUBPHASE_2",
                "Kill-gate aprovado: B reduziu actual_tokens e cost_usd em T3 e T5 "
                "(não é GO final).",
                metrics=metrics,
                by_task=by_task,
                pairs=pairs,
            )
        return _report(
            phase,
            "NO_GO_KILL_GATE",
            "B regrediu ou não reduziu actual_tokens ou cost_usd em ao menos uma tarefa.",
            metrics=metrics,
            by_task=by_task,
            pairs=pairs,
            failed_criteria=["kill_gate_per_task_positive"],
        )

    severe = any(v < -5.0 - _PCT_EPS for v in (*all_tok, *all_cost))
    failed: list[str] = []
    if not per_task_positive:
        failed.append("c_per_task_median_positive")
    if tok_agg < 10.0 - _PCT_EPS:
        failed.append("d_aggregate_median_tokens_ge_10")
    if cost_agg < 10.0 - _PCT_EPS:
        failed.append("d_aggregate_median_cost_ge_10")
    if severe:
        failed.append("e_no_severe_regression")
    if failed:
        return _report(
            phase,
            "NO_GO_INSUFFICIENT_GAIN",
            f"Critérios pré-registrados não atendidos: {failed}.",
            metrics=metrics,
            by_task=by_task,
            pairs=pairs,
            failed_criteria=failed,
            extra={"severe_regression_detected": severe},
        )
    return _report(
        phase,
        "GO_INSTRUCTION_BASELINE",
        "Subfase 2 atendeu todos os critérios pré-registrados (a)-(e); "
        "não é evidência sobre MCP nem conhecimento governado.",
        metrics=metrics,
        by_task=by_task,
        pairs=pairs,
        extra={"severe_regression_detected": False},
    )


# ---------------------------------------------------------------------------
# Orçamento, dry-run e campanha live
# ---------------------------------------------------------------------------


_RECOMMENDED_BUDGET_SPECS: dict[int, tuple[float, float]] = {
    4: (1.20, 1.20),
    8: (3.00, 2.20),
    12: (3.00, 3.00),
}


def estimate_campaign_budget(num_runs: int) -> dict[str, float | int]:
    estimated = round(num_runs * ESTIMATED_RUN_COST_USD, 6)
    if num_runs in _RECOMMENDED_BUDGET_SPECS:
        recommended_cap, remaining_cap = _RECOMMENDED_BUDGET_SPECS[num_runs]
    else:
        fallback = round(math.ceil((estimated * 1.25) * 10 - 1e-9) / 10, 2)
        recommended_cap, remaining_cap = fallback, fallback
    required_balance = round(remaining_cap + PER_CALL_MAX_TOKENS_RESERVE_USD, 2)
    return {
        "runs": num_runs,
        "estimated_cost_usd": estimated,
        "recommended_cost_cap_usd": recommended_cap,
        "remaining_cap_usd": remaining_cap,
        "required_free_balance_usd": required_balance,
    }


def run_dry_run(phase: int) -> int:
    schedule = get_phase_schedule(phase)
    print(f"=== H1-V2.1A DRY-RUN (PHASE {phase}, BASE_SHA={BASE_SHA}) ===")
    print(f"scope_boundary={SCOPE_BOUNDARY}")
    print("slot | task_id | rep | arm | prompt_chars | prompt_sha256")
    base_prompts: dict[str, str] = {}
    for idx, (task_id, rep, arm) in enumerate(schedule, start=1):
        base = base_prompts.setdefault(task_id, load_base_prompt(task_id))
        composed = compose_arm_prompt(arm, base)
        print(f"{idx} | {task_id} | {rep} | {arm} | {composed.prompt_chars} | "
              f"{composed.prompt_sha256}")
    print("\n=== BUDGET TABLE (estimated) ===")
    print(
        "scope | runs | estimated_cost_usd | recommended_cost_cap_usd | "
        "remaining_cap_usd | required_free_balance_usd"
    )
    for label, n in (("subphase_1", 4), ("subphase_2_isolated", 8), ("full_campaign", 12)):
        b = estimate_campaign_budget(n)
        print(
            f"{label} | {b['runs']} | {b['estimated_cost_usd']} | "
            f"{b['recommended_cost_cap_usd']} | {b['remaining_cap_usd']} | "
            f"{b['required_free_balance_usd']}"
        )
    print(f"per_call_max_tokens_reserve_usd={PER_CALL_MAX_TOKENS_RESERVE_USD}")
    return EXIT_OK


def _parse_iso_utc(raw: Any) -> datetime | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        dt = datetime.fromisoformat(raw.strip())
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt


def _enforce_v2_1_inter_run_cooldown(
    runs_path: Path | None,
    cooldown_seconds: int,
    *,
    sleep_fn: Callable[[float], None] = time.sleep,
    now_fn: Callable[[], datetime] | None = None,
) -> float | None:
    """Garante pausa inter-execução considerando ``finished_at`` e ``started_at``."""
    if runs_path is None or not runs_path.is_file() or cooldown_seconds <= 0:
        return None
    try:
        payload = json.loads(runs_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    runs = payload.get("runs", [])
    if not isinstance(runs, list):
        return None

    timestamps: list[datetime] = []
    for rec in runs:
        if not isinstance(rec, dict):
            continue
        if rec.get("run_status") in ("startup_error", "budget_cap_reached", "pilot_gate_blocked"):
            continue
        for field in ("finished_at", "started_at"):
            dt = _parse_iso_utc(rec.get(field))
            if dt is not None:
                timestamps.append(dt)
    if not timestamps:
        return None

    last_ts = max(timestamps)
    now = now_fn() if now_fn is not None else datetime.now(UTC)
    if now.tzinfo is None:
        now = now.replace(tzinfo=UTC)

    elapsed = (now - last_ts).total_seconds()
    if 0.0 <= elapsed < cooldown_seconds:
        sleep_fn(cooldown_seconds - elapsed)
        after = now_fn() if now_fn is not None else datetime.now(UTC)
        if after.tzinfo is None:
            after = after.replace(tzinfo=UTC)
        real_elapsed = (after - last_ts).total_seconds()
        return round(max(0.0, real_elapsed), 3)
    return round(elapsed, 3)


def _slot_dirs(run_id: str) -> tuple[Path, Path, Path]:
    tmp = Path(tempfile.gettempdir())
    return (
        tmp / f"cockpit_v21a_wt_{run_id}",
        tmp / f"cockpit_v21a_xdg_{run_id}",
        tmp / f"cockpit_v21a_ver_{run_id}",
    )


def run_live_campaign(
    *,
    phase: int,
    cost_cap: float,
    runs_path: Path,
    repo_root: Path,
    cooldown_sec: int = INTER_RUN_COOLDOWN_SECONDS,
    sleep_fn: Callable[[float], None] = time.sleep,
    confirm_live: bool = False,
    allow_unlimited_key: bool = False,
) -> int:
    """Campanha LIVE serializada com pré-voo de headroom, cooldown, zero retry e fail-closed.

    ``cost_cap`` é uma trava entre execuções; não impede que uma chamada em voo o ultrapasse.
    """
    if confirm_live is not True:
        raise ValueError("--live exige confirmação explícita (--confirm-live).")
    validate_reserve_compatibility(model=FROZEN_MODEL)
    validate_runs_output_path(runs_path)
    if (
        isinstance(cost_cap, bool)
        or not isinstance(cost_cap, (int, float))
        or not math.isfinite(float(cost_cap))
        or float(cost_cap) <= 0.0
    ):
        raise ValueError("--cost-cap deve ser número finito > 0 no modo --live.")
    if (
        isinstance(cooldown_sec, bool)
        or not isinstance(cooldown_sec, int)
        or cooldown_sec < INTER_RUN_COOLDOWN_SECONDS
    ):
        raise ValueError(
            f"--cooldown-seconds deve ser inteiro >= {INTER_RUN_COOLDOWN_SECONDS} no modo --live."
        )

    payload = _load_runs_payload(runs_path)
    runs: list[dict[str, Any]] = list(payload.get("runs", []))
    schedule = get_phase_schedule(phase)
    schedule_set = set(schedule)
    prompt_hashes = _default_expected_prompt_hashes()

    seen: dict[SlotKey, int] = {}
    for r in runs:
        key = _extract_slot_key(r)
        if key is not None and key in schedule_set:
            seen[key] = seen.get(key, 0) + 1
    dups = sorted(k for k, c in seen.items() if c > 1)
    if dups:
        print(f"DUPLICATE_SLOTS_IN_RUNS_FILE: {dups}")
        return EXIT_INVALID_RUN

    done: set[SlotKey] = set()
    for r in runs:
        key = _extract_slot_key(r)
        if key is None or key not in schedule_set:
            continue
        if not _is_valid_completed_run(r, expected_hashes=prompt_hashes):
            print(f"INVALID_EXISTING_SLOT_BLOCKING_RESUME: {key}")
            return EXIT_INVALID_RUN
        done.add(key)

    if phase == 2:
        subphase1_report = evaluate_v2_1_report(
            runs, phase=1, expected_prompt_hashes=prompt_hashes
        )
        if subphase1_report["verdict"] != "GO_SUBPHASE_2":
            print(f"PHASE_2_BLOCKED_BY_SUBPHASE_1_GATE: verdict={subphase1_report['verdict']}")
            return EXIT_PHASE_2_GATE

    pending = [slot for slot in schedule if slot not in done]
    if not pending:
        return EXIT_OK

    _, api_key = _resolve_provider_credential(repo_root, FROZEN_MODEL)

    accumulated = _sum_accumulated_cost(runs)
    if accumulated >= float(cost_cap):
        print(f"BUDGET_CAP_REACHED: accumulated={accumulated} >= cost_cap={cost_cap}")
        return EXIT_BUDGET_CAP
    campaign = _run_preflight(
        api_key,
        required_campaign_headroom(float(cost_cap) - accumulated),
        allow_unlimited_key=allow_unlimited_key,
    )
    if not campaign.ok:
        print(f"{campaign.code}: {campaign.detail}")
        return EXIT_PREFLIGHT

    for task_id, rep, arm in pending:
        accumulated = _sum_accumulated_cost(runs)
        if accumulated >= float(cost_cap):
            print(f"BUDGET_CAP_REACHED: accumulated={accumulated} >= cost_cap={cost_cap}")
            return EXIT_BUDGET_CAP
        remaining_spend = max(0.0, float(cost_cap) - accumulated)

        observed_cooldown = _enforce_v2_1_inter_run_cooldown(
            runs_path, cooldown_sec, sleep_fn=sleep_fn
        )

        run_id = f"run_v21a_{uuid.uuid4().hex[:12]}"
        worktree_dir, xdg_dir, verifier_dir = _slot_dirs(run_id)
        started_at = datetime.now(UTC).isoformat()
        mission_t0 = _now_monotonic()
        agent_res: Any = None
        slot_idx: int | None = None
        final_saved = False

        try:
            xdg_dir.mkdir(parents=True, exist_ok=True)
            verifier_dir.mkdir(parents=True, exist_ok=True)
            _prepare_clean_workspace(repo_root, worktree_dir)
            spec = TASK_SPECS[task_id]
            targets = tuple(spec["targets"])
            composed = compose_arm_prompt(arm, load_base_prompt(task_id))
            before_snap = _snapshot_workspace_files(worktree_dir)
            target_line_counts = capture_line_counts(worktree_dir, targets)
            all_line_counts = capture_workspace_line_counts(before_snap)

            slot = _run_preflight(
                api_key,
                required_slot_headroom(remaining_spend),
                allow_unlimited_key=allow_unlimited_key,
            )
            if not slot.ok:
                print(f"{slot.code}: {slot.detail}")
                return EXIT_PREFLIGHT

            started_rec: dict[str, Any] = {
                "run_id": run_id,
                "protocol_version": PROTOCOL_VERSION,
                "base_sha": BASE_SHA,
                "phase": phase,
                "subphase": 1 if rep == 1 else 2,
                "task_id": task_id,
                "rep": rep,
                "arm": arm,
                "model": FROZEN_MODEL,
                "run_status": "started",
                "started_at": started_at,
                "finished_at": None,
                "observed_cooldown_sec": observed_cooldown,
                "prompt_chars": composed.prompt_chars,
                "prompt_sha256": composed.prompt_sha256,
                "preflight_required_usd": slot.required_usd,
                "preflight_limit_remaining_usd": slot.limit_remaining,
                "cost_usd": None,
                "telemetry_reconciled": False,
                "task_succeeded": False,
                "unreconciled_proxy_cost_usd": None,
                "unreconciled_ndjson_partial_tokens": None,
                "unreconciled_ndjson_partial_cost_usd": None,
            }
            slot_idx = len(runs)
            runs.append(started_rec)
            payload["runs"] = runs
            _save_runs_payload(runs_path, payload)

            agent_res = _run_opencode_agent(
                repo_root=repo_root,
                workspace_dir=worktree_dir,
                xdg_dir=xdg_dir,
                prompt_text=composed.prompt,
                model=FROZEN_MODEL,
                timeout_seconds=DEFAULT_TIMEOUT_SECONDS,
                task_id=task_id,
                arm=arm,
                round_idx=0,
                max_spend_usd=remaining_spend,
            )
            _archive_ndjson_outside_repo(run_id, 0, agent_res.stdout, agent_res.stderr)
            parsed_metrics = parse_multistep_ndjson(agent_res.stdout)
            tel = parse_v2_1_ndjson(
                agent_res.stdout,
                targets=targets,
                target_line_counts=target_line_counts,
                all_line_counts=all_line_counts,
            )
            proxy_ok, proxy_errs = _reconcile_round_proxy(agent_res.proxy_summary, parsed_metrics)

            scope_ok, scope_violations, modified_files, diff_sha256 = check_workspace_scope(
                baseline=before_snap,
                workspace_dir=worktree_dir,
                allowed_targets=list(targets),
            )
            verify = _verify_workspace_timed(
                repo_root=repo_root,
                workspace_dir=worktree_dir,
                verifier_dir=verifier_dir,
                task_id=task_id,
            )
            finished_at = datetime.now(UTC).isoformat()
            mission_elapsed = round(_now_monotonic() - mission_t0, 3)

            cost_ok = tel.cost_usd is not None and _is_finite_number(tel.cost_usd)
            cost_ok = bool(cost_ok and float(tel.cost_usd) >= 0.0)  # type: ignore[arg-type]
            reconciled = bool(tel.telemetry_reconciled and proxy_ok and cost_ok)
            unrec_proxy, unrec_tokens, unrec_cost = _extract_unreconciled_diagnostics(
                agent_res.stdout, agent_res.proxy_summary, reconciled=reconciled
            )

            rec: dict[str, Any] = {
                "run_id": run_id,
                "protocol_version": PROTOCOL_VERSION,
                "base_sha": BASE_SHA,
                "phase": phase,
                "subphase": 1 if rep == 1 else 2,
                "task_id": task_id,
                "rep": rep,
                "arm": arm,
                "model": FROZEN_MODEL,
                "run_status": (
                    "completed"
                    if agent_res.status == "completed" and agent_res.returncode == 0
                    else agent_res.status
                ),
                "started_at": started_at,
                "finished_at": finished_at,
                "observed_cooldown_sec": observed_cooldown,
                "agent_elapsed_sec": round(float(agent_res.elapsed_sec), 3),
                "pytest_elapsed_sec": verify.pytest_elapsed_sec,
                "ruff_elapsed_sec": verify.ruff_elapsed_sec,
                "mission_elapsed_sec": mission_elapsed,
                "prompt_chars": composed.prompt_chars,
                "prompt_sha256": composed.prompt_sha256,
                "preflight_required_usd": slot.required_usd,
                "preflight_limit_remaining_usd": slot.limit_remaining,
                "cost_usd": tel.cost_usd,
                "actual_tokens": tel.actual_tokens,
                "input_tokens": tel.input_tokens,
                "cache_write_tokens": tel.cache_write_tokens,
                "cache_read_tokens": tel.cache_read_tokens,
                "output_tokens": tel.output_tokens,
                "reasoning_tokens": tel.reasoning_tokens,
                "total_tokens_with_cache": tel.total_tokens_with_cache,
                "telemetry_reconciled": reconciled,
                "drift": tel.drift,
                "steps": tel.steps,
                "step_finish_valid": tel.step_finish_valid,
                "tool_telemetry_valid": tel.tool_telemetry_valid,
                "malformed_tool_use_count": tel.malformed_tool_use_count,
                "ndjson_decode_error_count": tel.ndjson_decode_error_count,
                "target_full_reads_count": tel.target_full_reads_count,
                "target_partial_reads_count": tel.target_partial_reads_count,
                "target_unknown_reads_count": tel.target_unknown_reads_count,
                "target_read_output_chars": tel.target_read_output_chars,
                "all_full_reads_count": tel.all_full_reads_count,
                "all_partial_reads_count": tel.all_partial_reads_count,
                "all_unknown_reads_count": tel.all_unknown_reads_count,
                "all_read_output_chars": tel.all_read_output_chars,
                "grep_calls_count": tel.grep_calls_count,
                "all_grep_output_chars": tel.all_grep_output_chars,
                "target_line_counts": target_line_counts,
                "task_succeeded": bool(verify.ok and scope_ok),
                "scope_valid": scope_ok,
                "scope_detail": f"violations={scope_violations}; diff_sha256={diff_sha256}",
                "modified_files": modified_files,
                "verify_detail": verify.detail,
                "pytest_rc": verify.pytest_rc,
                "ruff_rc": verify.ruff_rc,
                "oracle_tampered": verify.oracle_tampered,
                "proxy_detail": proxy_errs,
                "unreconciled_proxy_cost_usd": unrec_proxy,
                "unreconciled_ndjson_partial_tokens": unrec_tokens,
                "unreconciled_ndjson_partial_cost_usd": unrec_cost,
            }

            runs[slot_idx] = rec
            payload["runs"] = runs
            _save_runs_payload(runs_path, payload)
            final_saved = True

            post = _sum_accumulated_cost(runs)
            print(
                f"POST_RUN_BUDGET: accumulated={post} cost_cap={cost_cap} "
                f"remaining={round(float(cost_cap) - post, 6)}"
            )
            if post >= float(cost_cap):
                print(f"BUDGET_CAP_REACHED_POST_RUN: accumulated={post} >= cost_cap={cost_cap}")
                return EXIT_BUDGET_CAP
            if not _is_valid_completed_run(rec, expected_hashes=prompt_hashes):
                return EXIT_INVALID_RUN
        except BaseException as exc:
            if slot_idx is not None and not final_saved:
                err_rec = dict(runs[slot_idx])
                err_rec["run_status"] = "error"
                err_rec["error_type"] = type(exc).__name__
                err_rec["finished_at"] = datetime.now(UTC).isoformat()
                err_rec["mission_elapsed_sec"] = round(_now_monotonic() - mission_t0, 3)
                if agent_res is not None:
                    try:
                        u_proxy, u_tok, u_cost = _extract_unreconciled_diagnostics(
                            agent_res.stdout,
                            agent_res.proxy_summary,
                            reconciled=False,
                        )
                        err_rec["unreconciled_proxy_cost_usd"] = u_proxy
                        err_rec["unreconciled_ndjson_partial_tokens"] = u_tok
                        err_rec["unreconciled_ndjson_partial_cost_usd"] = u_cost
                    except Exception:
                        pass
                runs[slot_idx] = err_rec
                payload["runs"] = runs
                _save_runs_payload(runs_path, payload)
            raise
        finally:
            _cleanup_paths(worktree_dir, xdg_dir, verifier_dir)
    return EXIT_OK


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Runner experimental h1-v2.1a (B vs A).")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dry-run", action="store_true", help="Dry-run 100% offline ($0,00).")
    mode.add_argument("--report-only", action="store_true", help="Avalia o arquivo de runs.")
    mode.add_argument("--live", action="store_true", help="Campanha LIVE (exige --cost-cap).")
    parser.add_argument("--phase", type=int, default=1, choices=(1, 2))
    parser.add_argument("--cost-cap", type=float, default=None)
    parser.add_argument("--confirm-live", action="store_true", help="Confirmação explícita.")
    parser.add_argument(
        "--allow-unlimited-key",
        action="store_true",
        help="Aceita chave OpenRouter sem teto (limit=None) no pré-voo.",
    )
    parser.add_argument("--output", type=Path, default=DEFAULT_RUNS_PATH)
    parser.add_argument("--cooldown-seconds", type=int, default=INTER_RUN_COOLDOWN_SECONDS)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    validate_runs_output_path(args.output)

    if args.dry_run:
        return run_dry_run(args.phase)

    if args.report_only:
        payload = _load_runs_payload(args.output)
        report = evaluate_v2_1_report(list(payload.get("runs", [])), phase=args.phase)
        print(json.dumps(report, indent=2, ensure_ascii=False))
        return EXIT_OK

    if args.live:
        if args.cost_cap is None or not math.isfinite(args.cost_cap) or args.cost_cap <= 0.0:
            parser.error("--live exige --cost-cap finito > 0 (trava fail-closed).")
        if not args.confirm_live:
            parser.error("--live exige --confirm-live (confirmação explícita).")
        if args.cooldown_seconds < INTER_RUN_COOLDOWN_SECONDS:
            parser.error(
                f"--cooldown-seconds não pode ser menor que {INTER_RUN_COOLDOWN_SECONDS}."
            )
        return run_live_campaign(
            phase=args.phase,
            cost_cap=args.cost_cap,
            runs_path=args.output,
            repo_root=Path.cwd(),
            cooldown_sec=args.cooldown_seconds,
            confirm_live=True,
            allow_unlimited_key=args.allow_unlimited_key,
        )
    return EXIT_BUDGET_CAP


if __name__ == "__main__":
    os.environ.setdefault("PYTHONDONTWRITEBYTECODE", "1")
    sys.exit(main())
