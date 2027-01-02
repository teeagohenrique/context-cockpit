from __future__ import annotations

import builtins
import inspect
import io
import json
import sys
import urllib.error
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from benchmarks.h1 import runner_v2_1  # noqa: E402
from benchmarks.h1.runner import (  # noqa: E402
    BASE_SHA,
    FROZEN_MODEL,
    INTER_RUN_COOLDOWN_SECONDS,
    AgentProcessResult,
    _enforce_inter_run_cooldown,
)
from benchmarks.h1.runner_v2_1 import (  # noqa: E402
    EXIT_BUDGET_CAP,
    EXIT_INVALID_RUN,
    EXIT_OK,
    EXIT_PHASE_2_GATE,
    EXIT_PREFLIGHT,
    METRIC_KEYS,
    OPENROUTER_KEY_URL,
    PER_CALL_MAX_TOKENS_RESERVE_USD,
    PREFLIGHT_INSUFFICIENT,
    PREFLIGHT_KEY_FAILED,
    PREFLIGHT_UNLIMITED_KEY,
    PROTOCOL_VERSION,
    SCOPE_BOUNDARY,
    SHORT_INSTRUCTION,
    SUBPHASE_1_SCHEDULE,
    SUBPHASE_2_SCHEDULE,
    KeyHeadroom,
    VerifyOutcome,
    _classify_read,
    _effective_run_spend_usd,
    _extract_unreconciled_diagnostics,
    _is_valid_completed_run,
    _load_runs_payload,
    _sum_accumulated_cost,
    _verify_workspace_timed,
    capture_line_counts,
    capture_workspace_line_counts,
    compose_arm_prompt,
    estimate_campaign_budget,
    evaluate_preflight,
    evaluate_v2_1_report,
    expected_prompt_hashes,
    get_phase_schedule,
    main,
    parse_v2_1_ndjson,
    query_openrouter_key_headroom,
    required_campaign_headroom,
    required_slot_headroom,
    run_live_campaign,
    sanitize_ndjson_text,
    validate_reserve_compatibility,
    validate_runs_output_path,
)

_PROMPT_HASHES = expected_prompt_hashes()


def _bind_wrapper(real_fn: object, return_fn: object) -> object:
    """Valida a assinatura real da função mockada antes de delegar."""
    sig = inspect.signature(real_fn)  # type: ignore[arg-type]

    def _wrapped(*args: Any, **kwargs: Any) -> Any:
        sig.bind(*args, **kwargs)
        return return_fn(*args, **kwargs)  # type: ignore[operator]

    return _wrapped


def _make_ndjson(
    *,
    tool_events: list[dict[str, Any]] | None = None,
    steps: tuple[tuple[int, int, int, int, int, float], ...] = (
        (100, 50, 200, 20, 10, 0.05),
        (50, 25, 100, 10, 5, 0.03),
    ),
    extra_lines: list[str] | None = None,
) -> str:
    lines: list[str] = []
    for idx, (inp, out, cr, cw, rsn, cost) in enumerate(steps, start=1):
        lines.append(
            json.dumps(
                {
                    "type": "step_start",
                    "sessionID": "ses_test_1",
                    "part": {"id": f"ss_{idx}"},
                }
            )
        )
        if idx == 1 and tool_events:
            for ev in tool_events:
                lines.append(json.dumps(ev))
        lines.append(
            json.dumps(
                {
                    "type": "step_finish",
                    "sessionID": "ses_test_1",
                    "part": {
                        "id": f"sf_{idx}",
                        "cost": cost,
                        "tokens": {
                            "input": inp,
                            "output": out,
                            "reasoning": rsn,
                            "cache": {"read": cr, "write": cw},
                        },
                    },
                }
            )
        )
    if extra_lines:
        lines.extend(extra_lines)
    return "\n".join(lines) + "\n"


def _make_valid_run(
    task_id: str,
    rep: int,
    arm: str,
    *,
    actual_tokens: int = 1000,
    cost_usd: float = 0.20,
    task_succeeded: bool = True,
    scope_valid: bool = True,
    oracle_tampered: bool = False,
    pytest_rc: int = 0,
    ruff_rc: int = 0,
    run_status: str = "completed",
    telemetry_reconciled: bool = True,
    tool_telemetry_valid: bool = True,
    step_finish_valid: bool = True,
    drift: int = 0,
) -> dict[str, Any]:
    return {
        "run_id": f"run_{task_id}_{rep}_{arm}",
        "protocol_version": PROTOCOL_VERSION,
        "base_sha": BASE_SHA,
        "model": FROZEN_MODEL,
        "prompt_sha256": _PROMPT_HASHES[(task_id, arm)],
        "phase": 1 if rep == 1 else 2,
        "subphase": 1 if rep == 1 else 2,
        "task_id": task_id,
        "rep": rep,
        "arm": arm,
        "run_status": run_status,
        "cost_usd": cost_usd,
        "actual_tokens": actual_tokens,
        "telemetry_reconciled": telemetry_reconciled,
        "tool_telemetry_valid": tool_telemetry_valid,
        "step_finish_valid": step_finish_valid,
        "drift": drift,
        "scope_valid": scope_valid,
        "task_succeeded": task_succeeded,
        "oracle_tampered": oracle_tampered,
        "pytest_rc": pytest_rc,
        "ruff_rc": ruff_rc,
    }


def _make_subphase_runs(
    phase: int,
    overrides: dict[tuple[str, int, str], dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    schedule = get_phase_schedule(phase)
    runs: list[dict[str, Any]] = []
    for task_id, rep, arm in schedule:
        base_tok = 1000 if arm == "control" else 800
        base_cost = 0.20 if arm == "control" else 0.16
        rec = _make_valid_run(
            task_id, rep, arm, actual_tokens=base_tok, cost_usd=base_cost
        )
        if overrides and (task_id, rep, arm) in overrides:
            rec.update(overrides[(task_id, rep, arm)])
        runs.append(rec)
    return runs


# ---------------------------------------------------------------------------
# 1. Agendas, braços e travas de saída
# ---------------------------------------------------------------------------


def test_schedules_counterbalanced_and_duplicate_detection() -> None:
    assert len(SUBPHASE_1_SCHEDULE) == 4
    assert len(SUBPHASE_2_SCHEDULE) == 12
    assert SUBPHASE_2_SCHEDULE[:4] == SUBPHASE_1_SCHEDULE
    assert set(SUBPHASE_1_SCHEDULE) == {
        ("T3", 1, "instruction_only"),
        ("T3", 1, "control"),
        ("T5", 1, "control"),
        ("T5", 1, "instruction_only"),
    }
    for rep in (1, 2, 3):
        rep_slots = [s for s in SUBPHASE_2_SCHEDULE if s[1] == rep]
        assert len(rep_slots) == 4
        assert {s[0] for s in rep_slots} == {"T3", "T5"}
        assert {s[2] for s in rep_slots} == {"control", "instruction_only"}

    with pytest.raises(ValueError):
        get_phase_schedule(3)

    runs = _make_subphase_runs(1)
    runs.append(dict(runs[0]))
    report = evaluate_v2_1_report(runs, phase=1)
    assert report["verdict"] == "INVALID_DUPLICATE_SLOTS"
    assert report["scope_boundary"] == SCOPE_BOUNDARY
    assert all(report["metrics"][k] is None for k in METRIC_KEYS)


def test_compose_arms_and_forbidden_output_paths(tmp_path: Path) -> None:
    base = "Corrija `fn` em `src/cockpit/a.py`."
    ctrl = compose_arm_prompt("control", base)
    inst = compose_arm_prompt("instruction_only", base)
    assert ctrl.prompt == base
    assert inst.prompt == f"{SHORT_INSTRUCTION}\n\n---\n\n{base}"
    assert "Python AST Outline" not in inst.prompt

    for name in ("runs_v1_5.json", "runs_v1_6.json", "runs_v2_0.json", "runs.json"):
        with pytest.raises(ValueError):
            validate_runs_output_path(tmp_path / name)


# ---------------------------------------------------------------------------
# 2. Telemetria dupla (target_* vs all_*) e target_line_counts pré-edição
# ---------------------------------------------------------------------------


def test_dual_read_telemetry_and_pre_edit_line_counts(tmp_path: Path) -> None:
    target_rel = "src/cockpit/target.py"
    test_rel = "tests/test_target.py"
    (tmp_path / "src" / "cockpit").mkdir(parents=True)
    (tmp_path / "tests").mkdir(parents=True)
    (tmp_path / target_rel).write_text("line1\nline2\nline3\nline4\nline5\n", encoding="utf-8")
    (tmp_path / test_rel).write_text("t1\nt2\nt3\n", encoding="utf-8")

    # Captura antes da edição do agente
    target_counts = capture_line_counts(tmp_path, [target_rel])
    all_counts = capture_line_counts(tmp_path, [target_rel, test_rel])
    assert target_counts == {target_rel: 5}
    assert all_counts == {target_rel: 5, test_rel: 3}

    # Simula o agente expandindo o arquivo após captura
    (tmp_path / target_rel).write_text("x\n" * 50, encoding="utf-8")

    tool_events = [
        {
            "type": "tool_use",
            "part": {
                "id": "t1",
                "tool": "read",
                "state": {"input": {"filePath": target_rel, "offset": 1, "limit": 5}, "output": "abcde"},
            },
        },
        {
            "type": "tool_use",
            "part": {
                "id": "t2",
                "tool": "read",
                "state": {"input": {"filePath": target_rel, "offset": 2, "limit": 2}, "output": "xy"},
            },
        },
        {
            "type": "tool_use",
            "part": {
                "id": "t3",
                "tool": "read",
                "state": {"input": {"filePath": test_rel, "offset": 2, "limit": 1}, "output": "t2_out"},
            },
        },
        {
            "type": "tool_use",
            "part": {
                "id": "t4",
                "tool": "grep",
                "state": {"input": {"pattern": "line"}, "output": "hit1\nhit2"},
            },
        },
    ]
    ndjson = _make_ndjson(tool_events=tool_events)
    tel = parse_v2_1_ndjson(
        ndjson,
        targets=(target_rel,),
        target_line_counts=target_counts,
        all_line_counts=all_counts,
    )

    assert tel.telemetry_reconciled is True
    assert tel.drift == 0
    assert tel.step_finish_valid is True
    assert tel.tool_telemetry_valid is True
    # 5 linhas pré-edição -> limit=5 com offset=1 é full read no alvo
    assert tel.target_full_reads_count == 1
    assert tel.target_partial_reads_count == 1
    assert tel.target_unknown_reads_count == 0
    assert tel.target_read_output_chars == len("abcde") + len("xy")
    # Leitura do arquivo de teste entra só em all_*
    assert tel.all_full_reads_count == 1
    assert tel.all_partial_reads_count == 2
    assert tel.all_unknown_reads_count == 0
    assert tel.all_read_output_chars == len("abcde") + len("xy") + len("t2_out")
    assert tel.grep_calls_count == 1
    assert tel.all_grep_output_chars == len("hit1\nhit2")
    assert tel.actual_tokens == (100 + 50 + 20 + 10) + (50 + 25 + 10 + 5)
    assert tel.cache_read_tokens == 300


def test_unknown_read_without_line_count_and_workspace_line_counts() -> None:
    # Sem line_count conhecido, offset=1 + limit=2500 é 'unknown' (jamais 'full')
    ndjson_unk = _make_ndjson(
        tool_events=[
            {
                "type": "tool_use",
                "part": {
                    "id": "u1",
                    "tool": "read",
                    "state": {
                        "input": {"filePath": "src/cockpit/unknown.py", "offset": 1, "limit": 2500},
                        "output": "conteudo",
                    },
                },
            }
        ]
    )
    tel_unk = parse_v2_1_ndjson(ndjson_unk, targets=("src/cockpit/unknown.py",))
    assert tel_unk.target_full_reads_count == 0
    assert tel_unk.target_partial_reads_count == 0
    assert tel_unk.target_unknown_reads_count == 1
    assert tel_unk.all_full_reads_count == 0
    assert tel_unk.all_unknown_reads_count == 1
    assert tel_unk.target_read_output_chars == len("conteudo")
    assert tel_unk.all_read_output_chars == len("conteudo")

    # capture_workspace_line_counts coleta arquivos de texto de before_snap e ignora binários
    snap = {
        "src/cockpit/a.py": ("h1", b"a\nb\nc\n"),
        "assets/img.bin": ("h2", b"\xff\xfe\x00\x80"),
        "link": ("h3", b"<SYMLINK>"),
    }
    ws_counts = capture_workspace_line_counts(snap)
    assert ws_counts == {"src/cockpit/a.py": 3}


# ---------------------------------------------------------------------------
# 3. JSONDecodeError fail-closed e sanitize_ndjson_text
# ---------------------------------------------------------------------------


def test_ndjson_decode_error_fail_closed_and_sanitize_preserves_code_identifiers() -> None:
    ndjson_bad = _make_ndjson(extra_lines=["{broken_json_line"])
    tel = parse_v2_1_ndjson(ndjson_bad, targets=("src/cockpit/a.py",))
    assert tel.step_finish_valid is False
    assert tel.tool_telemetry_valid is False
    assert tel.ndjson_decode_error_count == 1
    assert tel.telemetry_reconciled is False

    sample_events = [
        json.dumps(
            {
                "type": "tool_use",
                "user_id": "raw_sensitive_id",
                "part": {
                    "tool": "read",
                    "state": {
                        "output": (
                            "def fn(user_input, user_data): pass\n"
                            "visit https://openrouter.ai/settings/keys/abc123 "
                            "and user_AbCdEf12345678901234"
                        )
                    },
                },
            }
        ),
        "{non_json https://openrouter.ai/org/keys/xyz user_ZyXwVu98765432101234",
    ]
    cleaned = sanitize_ndjson_text("\n".join(sample_events) + "\n")
    out_lines = cleaned.splitlines()
    parsed_first = json.loads(out_lines[0])
    assert parsed_first["user_id"] == "<OPENROUTER_USER_ID>"
    out_text = parsed_first["part"]["state"]["output"]
    assert "user_input" in out_text
    assert "user_data" in out_text
    assert "https://openrouter.ai" not in out_text
    assert "<OPENROUTER_KEY_URL>" in out_text
    assert "user_AbCdEf12345678901234" not in out_text
    assert "<OPENROUTER_USER_ID>" in out_text
    assert "<OPENROUTER_KEY_URL>" in out_lines[1]
    assert "<OPENROUTER_USER_ID>" in out_lines[1]


# ---------------------------------------------------------------------------
# 4. Pré-voo de headroom OpenRouter (offline via monkeypatch)
# ---------------------------------------------------------------------------


def test_query_openrouter_key_headroom_and_preflight_rules(monkeypatch: pytest.MonkeyPatch) -> None:
    def _fake_resp(status: int, body: bytes) -> object:
        class _Resp(io.BytesIO):
            def __init__(self, st: int, b: bytes) -> None:
                super().__init__(b)
                self.status = st

            def __enter__(self) -> _Resp:
                return self

            def __exit__(self, *args: Any) -> None:
                self.close()

        return _Resp(status, body)

    with monkeypatch.context() as mp:
        # 1. Saldo suficiente
        mp.setattr(
            runner_v2_1.urllib.request,
            "urlopen",
            _bind_wrapper(
                runner_v2_1.urllib.request.urlopen,
                lambda req, timeout=None: _fake_resp(
                    200,
                    json.dumps({"data": {"limit": 10.0, "limit_remaining": 4.5, "usage": 5.5}}).encode(),
                ),
            ),
        )
        hr = query_openrouter_key_headroom("sk-or-v1-test")
        assert hr.ok is True
        assert hr.limit_remaining == 4.5
        dec_ok = evaluate_preflight(hr, required_campaign_headroom(2.5))
        assert dec_ok.ok is True

        # 2. Saldo insuficiente para campanha
        dec_low = evaluate_preflight(hr, required_campaign_headroom(4.0))
        assert dec_low.ok is False
        assert dec_low.code == PREFLIGHT_INSUFFICIENT

        # 3. Chave ilimitada (limit=None, limit_remaining=None) -> fail-closed por padrão
        mp.setattr(
            runner_v2_1.urllib.request,
            "urlopen",
            _bind_wrapper(
                runner_v2_1.urllib.request.urlopen,
                lambda req, timeout=None: _fake_resp(
                    200,
                    json.dumps({"data": {"limit": None, "limit_remaining": None, "usage": 1.2}}).encode(),
                ),
            ),
        )
        hr_unlim = query_openrouter_key_headroom("sk-or-v1-test")
        assert hr_unlim.ok is True and hr_unlim.unlimited is True
        dec_unlim_denied = evaluate_preflight(hr_unlim, 99.0)
        assert dec_unlim_denied.ok is False
        assert dec_unlim_denied.code == PREFLIGHT_UNLIMITED_KEY
        assert evaluate_preflight(hr_unlim, 99.0, allow_unlimited_key=True).ok is True

        # 4. Inconsistente: limit presente, limit_remaining None -> fail-closed
        mp.setattr(
            runner_v2_1.urllib.request,
            "urlopen",
            _bind_wrapper(
                runner_v2_1.urllib.request.urlopen,
                lambda req, timeout=None: _fake_resp(
                    200,
                    json.dumps({"data": {"limit": 10.0, "limit_remaining": None}}).encode(),
                ),
            ),
        )
        hr_inc = query_openrouter_key_headroom("sk-or-v1-test")
        assert hr_inc.ok is False
        assert evaluate_preflight(hr_inc, 1.5).code == PREFLIGHT_KEY_FAILED

        # 5. JSON malformado -> fail-closed
        mp.setattr(
            runner_v2_1.urllib.request,
            "urlopen",
            _bind_wrapper(
                runner_v2_1.urllib.request.urlopen,
                lambda req, timeout=None: _fake_resp(200, b"{not-json"),
            ),
        )
        assert query_openrouter_key_headroom("sk-or-v1-test").ok is False

        # 6. HTTP 401 -> fail-closed
        def _raise_http(req: Any, timeout: Any = None) -> Any:
            raise urllib.error.HTTPError(
                OPENROUTER_KEY_URL, 401, "Unauthorized", None, None  # type: ignore[arg-type]
            )

        mp.setattr(
            runner_v2_1.urllib.request,
            "urlopen",
            _bind_wrapper(runner_v2_1.urllib.request.urlopen, _raise_http),
        )
        assert query_openrouter_key_headroom("sk-or-v1-test").reason == "http_401"

        # 7. Assinatura sem 'url' e envio exclusivo para OPENROUTER_KEY_URL
        assert "url" not in inspect.signature(query_openrouter_key_headroom).parameters
        captured_urls: list[str] = []

        def _capture_url(req: Any, timeout: Any = None) -> Any:
            captured_urls.append(req.full_url)
            return _fake_resp(
                200,
                json.dumps({"data": {"limit": 10.0, "limit_remaining": 5.0, "usage": 5.0}}).encode(),
            )

        mp.setattr(
            runner_v2_1.urllib.request,
            "urlopen",
            _bind_wrapper(runner_v2_1.urllib.request.urlopen, _capture_url),
        )
        assert query_openrouter_key_headroom("sk-or-v1-test").ok is True
        assert captured_urls == [OPENROUTER_KEY_URL]

        # 8. Valores negativos, bool, NaN, inf, string e limit_remaining > limit -> fail-closed
        bad_payloads = [
            ({"limit": -1.0, "limit_remaining": 1.0}, "invalid_limit"),
            ({"limit": 5.0, "limit_remaining": -0.1}, "invalid_limit_remaining"),
            ({"limit": 5.0, "limit_remaining": 2.0, "usage": -0.5}, "invalid_usage"),
            ({"limit": True, "limit_remaining": 2.0}, "invalid_limit"),
            ({"limit": "5.0", "limit_remaining": 2.0}, "invalid_limit"),
            ({"limit": 5.0, "limit_remaining": 6.0}, "inconsistent_limit_remaining"),
        ]
        for data_obj, expected_reason in bad_payloads:
            mp.setattr(
                runner_v2_1.urllib.request,
                "urlopen",
                _bind_wrapper(
                    runner_v2_1.urllib.request.urlopen,
                    lambda req, timeout=None, d=data_obj: _fake_resp(
                        200, json.dumps({"data": d}).encode()
                    ),
                ),
            )
            res = query_openrouter_key_headroom("sk-or-v1-test")
            assert res.ok is False and res.reason == expected_reason

    assert required_campaign_headroom(0.0) == PER_CALL_MAX_TOKENS_RESERVE_USD
    assert required_campaign_headroom(0.05) == round(PER_CALL_MAX_TOKENS_RESERVE_USD + 0.05, 6)
    assert required_campaign_headroom(3.0) == round(PER_CALL_MAX_TOKENS_RESERVE_USD + 3.0, 6)
    assert required_slot_headroom(0.0) == round(PER_CALL_MAX_TOKENS_RESERVE_USD + 0.20, 6)
    assert required_slot_headroom(0.05) == round(PER_CALL_MAX_TOKENS_RESERVE_USD + 0.20, 6)
    assert required_slot_headroom(2.0) == round(PER_CALL_MAX_TOKENS_RESERVE_USD + 0.30, 6)


def test_preflight_blocks_before_agent_and_after_accumulated_spend(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runs_path = tmp_path / "runs_v2_1a.json"
    agent_calls = 0

    def _fake_agent(*args: Any, **kwargs: Any) -> AgentProcessResult:
        nonlocal agent_calls
        agent_calls += 1
        return AgentProcessResult(
            status="completed",
            returncode=0,
            stdout=_make_ndjson(),
            stderr="",
            elapsed_sec=1.25,
            proxy_summary={"cost_usd": 0.08},
        )

    with monkeypatch.context() as mp:
        mp.setattr(
            runner_v2_1,
            "_resolve_provider_credential",
            _bind_wrapper(runner_v2_1._resolve_provider_credential, lambda *a, **k: ("OPENROUTER_API_KEY", "sk-or-v1-x")),
        )
        mp.setattr(
            runner_v2_1,
            "query_openrouter_key_headroom",
            _bind_wrapper(
                query_openrouter_key_headroom,
                lambda *a, **k: KeyHeadroom(ok=True, reason="ok", limit=5.0, limit_remaining=1.50),
            ),
        )
        mp.setattr(
            runner_v2_1,
            "_run_opencode_agent",
            _bind_wrapper(runner_v2_1._run_opencode_agent, _fake_agent),
        )
        rc = run_live_campaign(
            phase=1,
            cost_cap=1.0,
            runs_path=runs_path,
            repo_root=tmp_path,
            cooldown_sec=INTER_RUN_COOLDOWN_SECONDS,
            confirm_live=True,
        )
        assert rc == EXIT_PREFLIGHT
        assert agent_calls == 0

    # Agora testa bloqueio pré-slot dentro do try...finally (após prepare/before_snap) e cleanup
    headrooms = iter(
        [
            KeyHeadroom(ok=True, reason="ok", limit=5.0, limit_remaining=3.00),  # campanha ok (>=2.28)
            KeyHeadroom(ok=True, reason="ok", limit=5.0, limit_remaining=2.00),  # slot 1 ok (>=1.58)
            KeyHeadroom(ok=True, reason="ok", limit=5.0, limit_remaining=1.35),  # slot 2 fail (<1.58)
        ]
    )
    events_order: list[str] = []
    cleaned_dirs: list[Path] = []

    def _track_prepare(repo: Path, dest: Path) -> None:
        events_order.append("prepare")
        dest.mkdir(parents=True, exist_ok=True)

    def _track_preflight(*args: Any, **kwargs: Any) -> KeyHeadroom:
        events_order.append("preflight")
        return next(headrooms)

    def _track_agent(*args: Any, **kwargs: Any) -> AgentProcessResult:
        events_order.append("agent")
        return _fake_agent(*args, **kwargs)

    def _track_cleanup(*paths: Path) -> tuple[bool, str]:
        cleaned_dirs.extend(paths)
        for p in paths:
            if p.exists():
                for child in sorted(p.rglob("*"), reverse=True):
                    if child.is_file():
                        child.unlink()
                    elif child.is_dir():
                        child.rmdir()
                p.rmdir()
        return True, ""

    with monkeypatch.context() as mp:
        mp.setattr(
            runner_v2_1,
            "_resolve_provider_credential",
            _bind_wrapper(runner_v2_1._resolve_provider_credential, lambda *a, **k: ("OPENROUTER_API_KEY", "sk-or-v1-x")),
        )
        mp.setattr(
            runner_v2_1,
            "query_openrouter_key_headroom",
            _bind_wrapper(query_openrouter_key_headroom, _track_preflight),
        )
        mp.setattr(
            runner_v2_1,
            "_enforce_v2_1_inter_run_cooldown",
            _bind_wrapper(_enforce_inter_run_cooldown, lambda *a, **k: 0.0),
        )
        mp.setattr(
            runner_v2_1,
            "_prepare_clean_workspace",
            _bind_wrapper(runner_v2_1._prepare_clean_workspace, _track_prepare),
        )
        mp.setattr(
            runner_v2_1,
            "load_base_prompt",
            _bind_wrapper(runner_v2_1.load_base_prompt, lambda tid: "prompt"),
        )
        mp.setattr(
            runner_v2_1,
            "_snapshot_workspace_files",
            _bind_wrapper(runner_v2_1._snapshot_workspace_files, lambda wt: {}),
        )
        mp.setattr(
            runner_v2_1,
            "_run_opencode_agent",
            _bind_wrapper(runner_v2_1._run_opencode_agent, _track_agent),
        )
        mp.setattr(
            runner_v2_1,
            "_archive_ndjson_outside_repo",
            _bind_wrapper(runner_v2_1._archive_ndjson_outside_repo, lambda *a, **k: tmp_path),
        )
        mp.setattr(
            runner_v2_1,
            "_reconcile_round_proxy",
            _bind_wrapper(runner_v2_1._reconcile_round_proxy, lambda *a, **k: (True, [])),
        )
        mp.setattr(
            runner_v2_1,
            "check_workspace_scope",
            _bind_wrapper(runner_v2_1.check_workspace_scope, lambda **k: (True, [], [], "abc")),
        )
        mp.setattr(
            runner_v2_1,
            "_verify_workspace_timed",
            _bind_wrapper(
                _verify_workspace_timed,
                lambda **k: VerifyOutcome(True, "ok", 0, 0, 2.345, 0.456, False),
            ),
        )
        mp.setattr(
            runner_v2_1,
            "_cleanup_paths",
            _bind_wrapper(runner_v2_1._cleanup_paths, _track_cleanup),
        )
        rc2 = run_live_campaign(
            phase=1,
            cost_cap=1.0,
            runs_path=runs_path,
            repo_root=tmp_path,
            cooldown_sec=INTER_RUN_COOLDOWN_SECONDS,
            confirm_live=True,
        )
        assert rc2 == EXIT_PREFLIGHT
        assert agent_calls == 1
        assert events_order == ["preflight", "prepare", "preflight", "agent", "prepare", "preflight"]
        assert len(cleaned_dirs) == 6
        assert all(not p.exists() for p in cleaned_dirs)
        saved = json.loads(runs_path.read_text(encoding="utf-8"))
        assert len(saved["runs"]) == 1
        rec = saved["runs"][0]
        assert rec["base_sha"] == BASE_SHA
        assert rec["agent_elapsed_sec"] == 1.25
        assert rec["pytest_elapsed_sec"] == 2.345
        assert rec["ruff_elapsed_sec"] == 0.456
        assert isinstance(rec["mission_elapsed_sec"], float)


# ---------------------------------------------------------------------------
# 5. Verificação pós-sessão: tempos separados e detecção de adulteração do oráculo
# ---------------------------------------------------------------------------


def test_verify_workspace_timed_measures_tools_and_detects_oracle_tamper(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "repo"
    oracle_dir = repo / "benchmarks" / "h1" / "tasks" / "T3"
    oracle_dir.mkdir(parents=True)
    (oracle_dir / "test_oracle.py").write_text("def test_ok(): assert True\n", encoding="utf-8")

    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "pyproject.toml").write_text("[project]\nname='x'\n", encoding="utf-8")
    ver = tmp_path / "ver"
    ver.mkdir()

    ticks = iter([10.0, 12.5, 20.0, 20.4])

    def _fake_verify_tool(
        cmd: list[str], *, cwd: Path, env: dict[str, str], timeout_seconds: int, timeout_label: str
    ) -> tuple[int, str, str]:
        if "pytest" in cmd:
            # Simula adulteração no oráculo isolado
            (ver / "test_oracle.py").write_text("# tampered\n", encoding="utf-8")
        return 0, "ok", ""

    with monkeypatch.context() as mp:
        mp.setattr(
            runner_v2_1,
            "_now_monotonic",
            _bind_wrapper(runner_v2_1._now_monotonic, lambda: next(ticks)),
        )
        mp.setattr(
            runner_v2_1,
            "_run_verify_tool_with_timeout",
            _bind_wrapper(runner_v2_1._run_verify_tool_with_timeout, _fake_verify_tool),
        )
        outcome = _verify_workspace_timed(
            repo_root=repo, workspace_dir=ws, verifier_dir=ver, task_id="T3"
        )

    assert outcome.oracle_tampered is True
    assert outcome.ok is False
    assert outcome.pytest_elapsed_sec == 2.5
    assert outcome.ruff_elapsed_sec == 0.4
    assert "oracle_tampered=True" in outcome.detail


# ---------------------------------------------------------------------------
# 6. Matriz completa de vereditos de evaluate_v2_1_report
# ---------------------------------------------------------------------------


def test_evaluate_v2_1_report_subphase_1_verdict_matrix() -> None:
    # INCOMPLETE
    inc = evaluate_v2_1_report(_make_subphase_runs(1)[:-1], phase=1)
    assert inc["verdict"] == "INCOMPLETE"
    assert inc["scope_boundary"] == SCOPE_BOUNDARY
    assert all(inc["metrics"][k] is None for k in METRIC_KEYS)

    # INCONCLUSIVE_COMPARATOR_FAILED (A falha qualidade)
    comp_fail = evaluate_v2_1_report(
        _make_subphase_runs(1, {("T3", 1, "control"): {"task_succeeded": False}}), phase=1
    )
    assert comp_fail["verdict"] == "INCONCLUSIVE_COMPARATOR_FAILED"

    # NO_GO_QUALITY_REGRESSION (B falha qualidade)
    qual_fail = evaluate_v2_1_report(
        _make_subphase_runs(1, {("T5", 1, "instruction_only"): {"ruff_rc": 1}}), phase=1
    )
    assert qual_fail["verdict"] == "NO_GO_QUALITY_REGRESSION"

    # NO_GO_KILL_GATE (B reduz em T3 mas não em custo de T5)
    kill = evaluate_v2_1_report(
        _make_subphase_runs(1, {("T5", 1, "instruction_only"): {"cost_usd": 0.21}}), phase=1
    )
    assert kill["verdict"] == "NO_GO_KILL_GATE"

    # GO_SUBPHASE_2 (nunca GO final)
    go2 = evaluate_v2_1_report(_make_subphase_runs(1), phase=1)
    assert go2["verdict"] == "GO_SUBPHASE_2"
    assert go2["metrics"]["tokens_aggregate_median_pct"] == pytest.approx(20.0)


def test_evaluate_v2_1_report_subphase_2_verdict_matrix() -> None:
    # INCOMPLETE
    assert evaluate_v2_1_report(_make_subphase_runs(2)[:-1], phase=2)["verdict"] == "INCOMPLETE"

    # GO_INSTRUCTION_BASELINE
    go = evaluate_v2_1_report(_make_subphase_runs(2), phase=2)
    assert go["verdict"] == "GO_INSTRUCTION_BASELINE"
    assert go["scope_boundary"] == SCOPE_BOUNDARY
    assert go["metrics"]["tokens_aggregate_median_pct"] == pytest.approx(20.0)
    assert go["metrics"]["cost_aggregate_median_pct"] == pytest.approx(20.0)

    # Tokens >= 10% mas custo < 10% -> NO_GO_INSUFFICIENT_GAIN
    low_cost = _make_subphase_runs(
        2,
        {
            (t, r, "instruction_only"): {"actual_tokens": 800, "cost_usd": 0.19}
            for t in ("T3", "T5")
            for r in (1, 2, 3)
        },
    )
    r_low_cost = evaluate_v2_1_report(low_cost, phase=2)
    assert r_low_cost["verdict"] == "NO_GO_INSUFFICIENT_GAIN"
    assert "d_aggregate_median_cost_ge_10" in r_low_cost["failed_criteria"]

    # Custo >= 10% mas tokens < 10% -> NO_GO_INSUFFICIENT_GAIN
    low_tok = _make_subphase_runs(
        2,
        {
            (t, r, "instruction_only"): {"actual_tokens": 950, "cost_usd": 0.16}
            for t in ("T3", "T5")
            for r in (1, 2, 3)
        },
    )
    r_low_tok = evaluate_v2_1_report(low_tok, phase=2)
    assert r_low_tok["verdict"] == "NO_GO_INSUFFICIENT_GAIN"
    assert "d_aggregate_median_tokens_ge_10" in r_low_tok["failed_criteria"]

    # Uma tarefa mascara regressão na outra no agregado (T3 +30%, T5 -2%, média +14% >= 10%)
    masked = _make_subphase_runs(
        2,
        {
            **{
                ("T3", r, "instruction_only"): {"actual_tokens": 700, "cost_usd": 0.14}
                for r in (1, 2, 3)
            },
            **{
                ("T5", r, "instruction_only"): {"actual_tokens": 1020, "cost_usd": 0.204}
                for r in (1, 2, 3)
            },
        },
    )
    r_masked = evaluate_v2_1_report(masked, phase=2)
    assert r_masked["verdict"] == "NO_GO_INSUFFICIENT_GAIN"
    assert "c_per_task_median_positive" in r_masked["failed_criteria"]

    # Guardrail de regressão severa < -5% em um único par, mesmo com mediana >= 10%
    severe = _make_subphase_runs(
        2,
        {
            ("T3", 1, "instruction_only"): {"actual_tokens": 750, "cost_usd": 0.15},
            ("T3", 2, "instruction_only"): {"actual_tokens": 750, "cost_usd": 0.15},
            ("T3", 3, "instruction_only"): {"actual_tokens": 1060, "cost_usd": 0.212},  # -6%
            ("T5", 1, "instruction_only"): {"actual_tokens": 750, "cost_usd": 0.15},
            ("T5", 2, "instruction_only"): {"actual_tokens": 750, "cost_usd": 0.15},
            ("T5", 3, "instruction_only"): {"actual_tokens": 750, "cost_usd": 0.15},
        },
    )
    r_severe = evaluate_v2_1_report(severe, phase=2)
    assert r_severe["verdict"] == "NO_GO_INSUFFICIENT_GAIN"
    assert r_severe["severe_regression_detected"] is True
    assert "e_no_severe_regression" in r_severe["failed_criteria"]
    assert r_severe["metrics"]["tokens_max_regression_pct"] == pytest.approx(6.0)

    # Qualidade B e comparador A
    assert (
        evaluate_v2_1_report(
            _make_subphase_runs(2, {("T3", 2, "instruction_only"): {"oracle_tampered": True}}),
            phase=2,
        )["verdict"]
        == "NO_GO_QUALITY_REGRESSION"
    )
    assert (
        evaluate_v2_1_report(
            _make_subphase_runs(2, {("T5", 3, "control"): {"pytest_rc": 1}}),
            phase=2,
        )["verdict"]
        == "INCONCLUSIVE_COMPARATOR_FAILED"
    )


# ---------------------------------------------------------------------------
# 7. Gasto parcial em HTTP 402 e interrupção por cost_cap
# ---------------------------------------------------------------------------


def test_unreconciled_402_spend_and_cost_cap_stop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ndjson_partial = _make_ndjson(steps=((100, 50, 200, 20, 10, 0.11),))
    ndjson_partial += json.dumps({"type": "error", "error": {"status": 402}}) + "\n"
    proxy_cost, part_tok, part_cost = _extract_unreconciled_diagnostics(
        ndjson_partial, {"cost_usd": 0.1814}, reconciled=False
    )
    assert proxy_cost == 0.1814
    assert part_tok == 180
    assert part_cost == 0.11
    assert (
        _effective_run_spend_usd(
            {
                "cost_usd": None,
                "telemetry_reconciled": False,
                "unreconciled_proxy_cost_usd": proxy_cost,
                "unreconciled_ndjson_partial_cost_usd": part_cost,
            }
        )
        == 0.1814
    )

    runs_path = tmp_path / "runs_v2_1a.json"
    first = _make_valid_run("T3", 1, "instruction_only", actual_tokens=800, cost_usd=0.25)
    runs_path.write_text(
        json.dumps({"protocol_version": PROTOCOL_VERSION, "base_sha": BASE_SHA, "runs": [first]}),
        encoding="utf-8",
    )
    with monkeypatch.context() as mp:
        mp.setattr(
            runner_v2_1,
            "_resolve_provider_credential",
            _bind_wrapper(runner_v2_1._resolve_provider_credential, lambda *a, **k: ("OPENROUTER_API_KEY", "sk-or-v1-x")),
        )
        rc = run_live_campaign(
            phase=1,
            cost_cap=0.25,
            runs_path=runs_path,
            repo_root=tmp_path,
            cooldown_sec=INTER_RUN_COOLDOWN_SECONDS,
            confirm_live=True,
        )
    assert rc == EXIT_BUDGET_CAP

    # Gasto parcial não reconciliado reduz remaining_cost_cap sem arredondamento para baixo
    assert _sum_accumulated_cost(
        [
            {"cost_usd": None, "telemetry_reconciled": False, "unreconciled_proxy_cost_usd": 0.1234567},
            {"cost_usd": None, "telemetry_reconciled": False, "unreconciled_ndjson_partial_cost_usd": 0.1234567},
        ]
    ) == pytest.approx(0.2469134, rel=0, abs=1e-12)

    dup_path = tmp_path / "runs_dup.json"
    dup_path.write_text(
        json.dumps(
            {"protocol_version": PROTOCOL_VERSION, "base_sha": BASE_SHA, "runs": [first, first]}
        ),
        encoding="utf-8",
    )
    assert (
        run_live_campaign(
            phase=1,
            cost_cap=1.0,
            runs_path=dup_path,
            repo_root=tmp_path,
            cooldown_sec=INTER_RUN_COOLDOWN_SECONDS,
            confirm_live=True,
        )
        == EXIT_INVALID_RUN
    )


# ---------------------------------------------------------------------------
# 8. CLI (--dry-run, --report-only, --live fail-closed)
# ---------------------------------------------------------------------------


def test_cli_dry_run_report_only_and_live_guards(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["--dry-run", "--phase", "1"]) == EXIT_OK
    dry_out = capsys.readouterr().out
    assert "H1-V2.1A DRY-RUN" in dry_out
    assert SCOPE_BOUNDARY in dry_out
    assert "subphase_1 | 4 | 0.8 | 1.2 | 1.2 | 2.48" in dry_out
    assert "subphase_2_isolated | 8 | 1.6 | 3.0 | 2.2 | 3.48" in dry_out
    assert "full_campaign | 12 | 2.4 | 3.0 | 3.0 | 4.28" in dry_out
    sub2_budget = estimate_campaign_budget(8)
    assert sub2_budget["recommended_cost_cap_usd"] == 3.0
    assert sub2_budget["remaining_cap_usd"] == 2.2
    assert sub2_budget["required_free_balance_usd"] == 3.48

    runs_file = tmp_path / "runs_v2_1a.json"
    runs_file.write_text(
        json.dumps(
            {
                "protocol_version": PROTOCOL_VERSION,
                "base_sha": BASE_SHA,
                "runs": _make_subphase_runs(1),
            }
        ),
        encoding="utf-8",
    )
    assert main(["--report-only", "--phase", "1", "--output", str(runs_file)]) == EXIT_OK
    rep = json.loads(capsys.readouterr().out)
    assert rep["verdict"] == "GO_SUBPHASE_2"
    assert rep["scope_boundary"] == SCOPE_BOUNDARY

    with pytest.raises(SystemExit):
        main(["--live", "--phase", "1", "--cost-cap", "1.0"])
    with pytest.raises(SystemExit):
        main(["--live", "--phase", "1", "--confirm-live"])

    # Dummy usage of SimpleNamespace to ensure clean typing if needed
    _ = SimpleNamespace(ok=True)


def test_phase_2_kill_gate_blocks_without_network_and_releases_on_go_subphase_2(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def _fail_if_called(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("Não deveria consultar credencial, pré-voo nem agente quando Subfase 1 bloqueia.")

    cases = [
        ("INCOMPLETE", _make_subphase_runs(1)[:-1]),
        (
            "NO_GO_KILL_GATE",
            _make_subphase_runs(1, {("T5", 1, "instruction_only"): {"cost_usd": 0.25}}),
        ),
        (
            "NO_GO_QUALITY_REGRESSION",
            _make_subphase_runs(1, {("T3", 1, "instruction_only"): {"pytest_rc": 1}}),
        ),
    ]
    for idx, (expected_verdict, s1_runs) in enumerate(cases):
        p = tmp_path / f"runs_block_{idx}.json"
        p.write_text(
            json.dumps(
                {"protocol_version": PROTOCOL_VERSION, "base_sha": BASE_SHA, "runs": s1_runs}
            ),
            encoding="utf-8",
        )
        with monkeypatch.context() as mp:
            mp.setattr(
                runner_v2_1,
                "_resolve_provider_credential",
                _bind_wrapper(runner_v2_1._resolve_provider_credential, _fail_if_called),
            )
            mp.setattr(
                runner_v2_1,
                "query_openrouter_key_headroom",
                _bind_wrapper(query_openrouter_key_headroom, _fail_if_called),
            )
            mp.setattr(
                runner_v2_1,
                "_run_opencode_agent",
                _bind_wrapper(runner_v2_1._run_opencode_agent, _fail_if_called),
            )
            rc = run_live_campaign(
                phase=2,
                cost_cap=3.0,
                runs_path=p,
                repo_root=tmp_path,
                cooldown_sec=INTER_RUN_COOLDOWN_SECONDS,
                confirm_live=True,
            )
        assert rc == EXIT_PHASE_2_GATE
        out = capsys.readouterr().out
        assert f"PHASE_2_BLOCKED_BY_SUBPHASE_1_GATE: verdict={expected_verdict}" in out

    # Libera quando Subfase 1 == GO_SUBPHASE_2 (e para no pré-voo se chave sem teto sem flag)
    go_path = tmp_path / "runs_go.json"
    go_path.write_text(
        json.dumps(
            {
                "protocol_version": PROTOCOL_VERSION,
                "base_sha": BASE_SHA,
                "runs": _make_subphase_runs(1),
            }
        ),
        encoding="utf-8",
    )
    preflight_calls = 0

    def _unlim_headroom(*args: Any, **kwargs: Any) -> KeyHeadroom:
        nonlocal preflight_calls
        preflight_calls += 1
        return KeyHeadroom(ok=True, reason="unlimited_key", unlimited=True)

    with monkeypatch.context() as mp:
        mp.setattr(
            runner_v2_1,
            "_resolve_provider_credential",
            _bind_wrapper(runner_v2_1._resolve_provider_credential, lambda *a, **k: ("OPENROUTER_API_KEY", "sk-or-v1-x")),
        )
        mp.setattr(
            runner_v2_1,
            "query_openrouter_key_headroom",
            _bind_wrapper(query_openrouter_key_headroom, _unlim_headroom),
        )
        rc_unlim_blocked = run_live_campaign(
            phase=2,
            cost_cap=3.0,
            runs_path=go_path,
            repo_root=tmp_path,
            cooldown_sec=INTER_RUN_COOLDOWN_SECONDS,
            confirm_live=True,
        )
    assert rc_unlim_blocked == EXIT_PREFLIGHT
    assert preflight_calls == 1
    assert PREFLIGHT_UNLIMITED_KEY in capsys.readouterr().out

    # Com allow_unlimited_key=True avança do pré-voo de campanha até tentar preparar o 1o slot de rep=2
    with monkeypatch.context() as mp:
        mp.setattr(
            runner_v2_1,
            "_resolve_provider_credential",
            _bind_wrapper(runner_v2_1._resolve_provider_credential, lambda *a, **k: ("OPENROUTER_API_KEY", "sk-or-v1-x")),
        )
        mp.setattr(
            runner_v2_1,
            "query_openrouter_key_headroom",
            _bind_wrapper(query_openrouter_key_headroom, _unlim_headroom),
        )
        mp.setattr(
            runner_v2_1,
            "_enforce_v2_1_inter_run_cooldown",
            _bind_wrapper(_enforce_inter_run_cooldown, lambda *a, **k: 0.0),
        )
        mp.setattr(
            runner_v2_1,
            "_prepare_clean_workspace",
            _bind_wrapper(
                runner_v2_1._prepare_clean_workspace,
                lambda repo, dest: (_ for _ in ()).throw(RuntimeError("reached_rep2_slot")),
            ),
        )
        with pytest.raises(RuntimeError, match="reached_rep2_slot"):
            run_live_campaign(
                phase=2,
                cost_cap=3.0,
                runs_path=go_path,
                repo_root=tmp_path,
                cooldown_sec=INTER_RUN_COOLDOWN_SECONDS,
                confirm_live=True,
                allow_unlimited_key=True,
            )


def test_provenance_validation_reserve_compatibility_and_bool_rep_rejection(
    tmp_path: Path,
) -> None:
    # 1. _load_runs_payload rejeita protocol_version e base_sha divergentes
    bad_ver = tmp_path / "bad_ver.json"
    bad_ver.write_text(
        json.dumps({"protocol_version": "h1-v2.0", "base_sha": BASE_SHA, "runs": []}),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="protocol_version"):
        _load_runs_payload(bad_ver)

    bad_sha = tmp_path / "bad_sha.json"
    bad_sha.write_text(
        json.dumps({"protocol_version": PROTOCOL_VERSION, "base_sha": "deadbeef", "runs": []}),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="base_sha"):
        _load_runs_payload(bad_sha)

    # 2. Run com model/base_sha/protocol_version/prompt_sha256 divergente -> INCOMPLETE
    for field, bad_val in (
        ("model", "openrouter/other/model"),
        ("base_sha", "0" * 40),
        ("protocol_version", "h1-v2.0"),
        ("prompt_sha256", "wrong_hash"),
    ):
        runs = _make_subphase_runs(1, {("T3", 1, "control"): {field: bad_val}})
        assert evaluate_v2_1_report(runs, phase=1)["verdict"] == "INCOMPLETE"

    # 3. rep=True (bool) não pode casar com rep=1
    runs_bool_rep = _make_subphase_runs(1, {("T3", 1, "control"): {"rep": True}})
    assert evaluate_v2_1_report(runs_bool_rep, phase=1)["verdict"] == "INCOMPLETE"

    # 4. scope_valid=False falha qualidade mesmo com task_succeeded=True
    runs_bad_scope = _make_subphase_runs(
        1, {("T3", 1, "instruction_only"): {"scope_valid": False, "task_succeeded": True}}
    )
    assert evaluate_v2_1_report(runs_bad_scope, phase=1)["verdict"] == "NO_GO_QUALITY_REGRESSION"

    # 5. validate_reserve_compatibility
    validate_reserve_compatibility()
    with pytest.raises(ValueError, match="Reserva incompatível com model="):
        validate_reserve_compatibility(model="openrouter/other/model")
    with pytest.raises(ValueError, match="abaixo do mínimo compatível"):
        validate_reserve_compatibility(max_output_rate_usd_per_m=20.0, reserve_usd=1.28)
    with pytest.raises(ValueError, match="abaixo do mínimo compatível"):
        validate_reserve_compatibility(reserve_usd=1.00)
    with pytest.raises(ValueError, match="max_tokens inválido para reserva"):
        validate_reserve_compatibility(max_tokens=True)  # type: ignore[arg-type]


def test_fail_closed_prompt_hash_and_classify_read_invalid_types() -> None:
    valid_rec = _make_valid_run("T3", 1, "control")
    assert _is_valid_completed_run(valid_rec) is True

    tampered_rec = dict(valid_rec)
    tampered_rec["prompt_sha256"] = "tampered_" + valid_rec["prompt_sha256"][9:]
    assert _is_valid_completed_run(tampered_rec) is False

    runs = _make_subphase_runs(1, {("T3", 1, "control"): {"prompt_sha256": "tampered_hash"}})
    assert evaluate_v2_1_report(runs, phase=1)["verdict"] == "INCOMPLETE"

    assert _classify_read(True, 10, 100) == "unknown"
    assert _classify_read("1", 10, 100) == "unknown"
    assert _classify_read(1, True, 100) == "unknown"
    assert _classify_read(1, "10", 100) == "unknown"
    assert _classify_read(1, -1, 100) == "unknown"
    assert _classify_read(None, 50, 50) == "full"
    assert _classify_read(1, 49, 50) == "partial"
    assert _classify_read(1, 50, None) == "unknown"


# ---------------------------------------------------------------------------
# 10. Hardening Defeito Zero (--output, write-ahead, error, cooldown mínimo)
# ---------------------------------------------------------------------------


def test_forbidden_output_paths_windows_normalization(tmp_path: Path) -> None:
    for name in (
        "RUNS_V2_0.json",
        "Runs_v1_5.JSON",
        "RUNS_V1_6.json",
        "RUNS.JSON",
        "runs_v2_0.json.",
        "runs_v2_0.json ",
    ):
        with pytest.raises(ValueError, match="Caminho de saída proibido"):
            validate_runs_output_path(tmp_path / name)


def _setup_live_slot_mocks(
    mp: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    agent_fn: Any,
    verify_fn: Any = None,
    headroom_fn: Any = None,
) -> None:
    mp.setattr(
        runner_v2_1,
        "_resolve_provider_credential",
        _bind_wrapper(
            runner_v2_1._resolve_provider_credential,
            lambda *a, **k: ("OPENROUTER_API_KEY", "sk-or-v1-x"),
        ),
    )
    mp.setattr(
        runner_v2_1,
        "query_openrouter_key_headroom",
        _bind_wrapper(
            query_openrouter_key_headroom,
            headroom_fn
            or (lambda *a, **k: KeyHeadroom(ok=True, reason="ok", limit=5.0, limit_remaining=3.0)),
        ),
    )
    mp.setattr(
        runner_v2_1,
        "_enforce_v2_1_inter_run_cooldown",
        _bind_wrapper(_enforce_inter_run_cooldown, lambda *a, **k: 0.0),
    )
    mp.setattr(
        runner_v2_1,
        "_prepare_clean_workspace",
        _bind_wrapper(
            runner_v2_1._prepare_clean_workspace,
            lambda repo, dest: dest.mkdir(parents=True, exist_ok=True),
        ),
    )
    mp.setattr(
        runner_v2_1,
        "load_base_prompt",
        _bind_wrapper(runner_v2_1.load_base_prompt, lambda tid: "prompt"),
    )
    mp.setattr(
        runner_v2_1,
        "_snapshot_workspace_files",
        _bind_wrapper(runner_v2_1._snapshot_workspace_files, lambda wt: {}),
    )
    mp.setattr(
        runner_v2_1,
        "_run_opencode_agent",
        _bind_wrapper(runner_v2_1._run_opencode_agent, agent_fn),
    )
    mp.setattr(
        runner_v2_1,
        "_archive_ndjson_outside_repo",
        _bind_wrapper(runner_v2_1._archive_ndjson_outside_repo, lambda *a, **k: tmp_path),
    )
    mp.setattr(
        runner_v2_1,
        "_reconcile_round_proxy",
        _bind_wrapper(runner_v2_1._reconcile_round_proxy, lambda *a, **k: (True, [])),
    )
    mp.setattr(
        runner_v2_1,
        "check_workspace_scope",
        _bind_wrapper(runner_v2_1.check_workspace_scope, lambda **k: (True, [], [], "abc")),
    )
    mp.setattr(
        runner_v2_1,
        "_verify_workspace_timed",
        _bind_wrapper(
            _verify_workspace_timed,
            verify_fn or (lambda **k: VerifyOutcome(True, "ok", 0, 0, 1.0, 0.2, False)),
        ),
    )


def test_write_ahead_started_and_inplace_completed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runs_path = tmp_path / "runs_v2_1a.json"
    observed_mid_flight: list[dict[str, Any]] = []

    def _agent_check_started(*args: Any, **kwargs: Any) -> AgentProcessResult:
        payload = json.loads(runs_path.read_text(encoding="utf-8"))
        observed_mid_flight.extend(payload["runs"])
        return AgentProcessResult(
            status="completed",
            returncode=0,
            stdout=_make_ndjson(),
            stderr="",
            elapsed_sec=1.0,
            proxy_summary={"cost_usd": 0.08},
        )

    headrooms = iter(
        [
            KeyHeadroom(ok=True, reason="ok", limit=5.0, limit_remaining=3.0),
            KeyHeadroom(ok=True, reason="ok", limit=5.0, limit_remaining=3.0),
            KeyHeadroom(ok=True, reason="ok", limit=5.0, limit_remaining=1.0),
        ]
    )
    with monkeypatch.context() as mp:
        _setup_live_slot_mocks(
            mp,
            tmp_path,
            agent_fn=_agent_check_started,
            headroom_fn=lambda *a, **k: next(headrooms),
        )
        rc = run_live_campaign(
            phase=1,
            cost_cap=1.0,
            runs_path=runs_path,
            repo_root=tmp_path,
            cooldown_sec=INTER_RUN_COOLDOWN_SECONDS,
            confirm_live=True,
        )
    assert rc == EXIT_PREFLIGHT
    assert len(observed_mid_flight) == 1
    started_rec = observed_mid_flight[0]
    assert started_rec["run_status"] == "started"
    assert started_rec["cost_usd"] is None
    assert started_rec["telemetry_reconciled"] is False
    assert started_rec["finished_at"] is None

    final_payload = json.loads(runs_path.read_text(encoding="utf-8"))
    assert len(final_payload["runs"]) == 1
    assert final_payload["runs"][0]["run_status"] == "completed"


def test_agent_exception_and_keyboard_interrupt_persist_error_and_block_resume(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for exc_cls, exc_msg in (
        (RuntimeError, "SECRET_TOKEN_SHOULD_NOT_LEAK"),
        (KeyboardInterrupt, "CTRL_C_SECRET_DETAIL"),
    ):
        runs_path = tmp_path / f"runs_{exc_cls.__name__}.json"
        agent_calls = 0

        def _raise_agent(
            *args: Any,
            _exc_cls: type[BaseException] = exc_cls,
            _exc_msg: str = exc_msg,
            **kwargs: Any,
        ) -> AgentProcessResult:
            nonlocal agent_calls
            agent_calls += 1
            raise _exc_cls(_exc_msg)

        with monkeypatch.context() as mp:
            _setup_live_slot_mocks(mp, tmp_path, agent_fn=_raise_agent)
            with pytest.raises(exc_cls):
                run_live_campaign(
                    phase=1,
                    cost_cap=1.0,
                    runs_path=runs_path,
                    repo_root=tmp_path,
                    cooldown_sec=INTER_RUN_COOLDOWN_SECONDS,
                    confirm_live=True,
                )

        assert agent_calls == 1
        raw_text = runs_path.read_text(encoding="utf-8")
        assert exc_msg not in raw_text
        payload = json.loads(raw_text)
        assert len(payload["runs"]) == 1
        rec = payload["runs"][0]
        assert rec["run_status"] == "error"
        assert rec["error_type"] == exc_cls.__name__

        # Retomada deve falhar fail-closed sem chamar o agente novamente
        resume_calls = 0

        def _fail_if_called(*args: Any, **kwargs: Any) -> AgentProcessResult:
            nonlocal resume_calls
            resume_calls += 1
            raise AssertionError("Não deveria chamar o agente na retomada após erro.")

        with monkeypatch.context() as mp:
            _setup_live_slot_mocks(mp, tmp_path, agent_fn=_fail_if_called)
            rc = run_live_campaign(
                phase=1,
                cost_cap=1.0,
                runs_path=runs_path,
                repo_root=tmp_path,
                cooldown_sec=INTER_RUN_COOLDOWN_SECONDS,
                confirm_live=True,
            )
        assert rc == EXIT_INVALID_RUN
        assert resume_calls == 0


def test_post_agent_verify_exception_preserves_unreconciled_spend(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runs_path = tmp_path / "runs_verify_err.json"
    ndjson_partial = _make_ndjson(steps=((100, 50, 200, 20, 10, 0.11),))

    def _agent_partial(*args: Any, **kwargs: Any) -> AgentProcessResult:
        return AgentProcessResult(
            status="completed",
            returncode=0,
            stdout=ndjson_partial,
            stderr="",
            elapsed_sec=1.5,
            proxy_summary={"cost_usd": 0.1814},
        )

    def _verify_boom(**kwargs: Any) -> VerifyOutcome:
        raise RuntimeError("verify_crash_secret_msg")

    with monkeypatch.context() as mp:
        _setup_live_slot_mocks(mp, tmp_path, agent_fn=_agent_partial, verify_fn=_verify_boom)
        with pytest.raises(RuntimeError, match="verify_crash_secret_msg"):
            run_live_campaign(
                phase=1,
                cost_cap=1.0,
                runs_path=runs_path,
                repo_root=tmp_path,
                cooldown_sec=INTER_RUN_COOLDOWN_SECONDS,
                confirm_live=True,
            )

    raw_text = runs_path.read_text(encoding="utf-8")
    assert "verify_crash_secret_msg" not in raw_text
    payload = json.loads(raw_text)
    assert len(payload["runs"]) == 1
    rec = payload["runs"][0]
    assert rec["run_status"] == "error"
    assert rec["error_type"] == "RuntimeError"
    assert rec["unreconciled_proxy_cost_usd"] == 0.1814
    assert rec["unreconciled_ndjson_partial_cost_usd"] == 0.11
    assert _sum_accumulated_cost(payload["runs"]) == pytest.approx(0.1814, rel=0, abs=1e-12)

    resume_calls = 0

    def _fail_if_called(*args: Any, **kwargs: Any) -> AgentProcessResult:
        nonlocal resume_calls
        resume_calls += 1
        raise AssertionError("Não deveria chamar o agente na retomada após erro.")

    with monkeypatch.context() as mp:
        _setup_live_slot_mocks(
            mp,
            tmp_path,
            agent_fn=_fail_if_called,
        )
        rc = run_live_campaign(
            phase=1,
            cost_cap=1.0,
            runs_path=runs_path,
            repo_root=tmp_path,
            cooldown_sec=INTER_RUN_COOLDOWN_SECONDS,
            confirm_live=True,
        )
    assert rc == EXIT_INVALID_RUN
    assert resume_calls == 0


def test_post_save_keyboard_interrupt_preserves_completed_status(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runs_path = tmp_path / "runs_post_save_ctrl_c.json"
    real_print = builtins.print

    def _agent_ok(*args: Any, **kwargs: Any) -> AgentProcessResult:
        return AgentProcessResult(
            status="completed",
            returncode=0,
            stdout=_make_ndjson(),
            stderr="",
            elapsed_sec=1.0,
            proxy_summary={"cost_usd": 0.08},
        )

    def _print_interrupt_on_budget(*args: Any, **kwargs: Any) -> None:
        if any("POST_RUN_BUDGET" in str(a) for a in args):
            raise KeyboardInterrupt("CTRL_C_AFTER_SAVE")
        real_print(*args, **kwargs)

    with monkeypatch.context() as mp:
        _setup_live_slot_mocks(mp, tmp_path, agent_fn=_agent_ok)
        mp.setattr(builtins, "print", _print_interrupt_on_budget)
        with pytest.raises(KeyboardInterrupt, match="CTRL_C_AFTER_SAVE"):
            run_live_campaign(
                phase=1,
                cost_cap=1.0,
                runs_path=runs_path,
                repo_root=tmp_path,
                cooldown_sec=INTER_RUN_COOLDOWN_SECONDS,
                confirm_live=True,
            )

    payload = json.loads(runs_path.read_text(encoding="utf-8"))
    assert len(payload["runs"]) == 1
    rec = payload["runs"][0]
    assert rec["run_status"] == "completed"
    assert rec["cost_usd"] == 0.08
    assert rec["telemetry_reconciled"] is True
    assert "error_type" not in rec


def test_started_and_error_compatible_with_cooldown_and_report(tmp_path: Path) -> None:
    from datetime import UTC, datetime, timedelta

    now = datetime(2027, 1, 1, 12, 0, 0, tzinfo=UTC)
    started_ts = (now - timedelta(seconds=10)).isoformat()
    error_ts = (now - timedelta(seconds=20)).isoformat()

    started_rec = dict(_make_valid_run("T3", 1, "instruction_only"))
    started_rec["run_status"] = "started"
    started_rec["started_at"] = started_ts
    started_rec["finished_at"] = None
    started_rec["cost_usd"] = None
    started_rec["telemetry_reconciled"] = False

    error_rec = dict(_make_valid_run("T3", 1, "control"))
    error_rec["run_status"] = "error"
    error_rec["error_type"] = "RuntimeError"
    error_rec["started_at"] = error_ts
    error_rec["finished_at"] = error_ts
    error_rec["cost_usd"] = None
    error_rec["telemetry_reconciled"] = False

    runs_started = tmp_path / "runs_started_recent.json"
    runs_started.write_text(
        json.dumps(
            {
                "protocol_version": PROTOCOL_VERSION,
                "base_sha": BASE_SHA,
                "runs": [error_rec, started_rec],
            }
        ),
        encoding="utf-8",
    )

    slept_started: list[float] = []
    res_started = runner_v2_1._enforce_v2_1_inter_run_cooldown(
        runs_started,
        INTER_RUN_COOLDOWN_SECONDS,
        sleep_fn=slept_started.append,
        now_fn=lambda: now,
    )
    assert len(slept_started) == 1
    assert 300.0 <= slept_started[0] <= 360.0
    assert slept_started[0] == pytest.approx(350.0, abs=0.01)
    assert isinstance(res_started, float)
    assert res_started == pytest.approx(10.0, abs=0.01)

    runs_error = tmp_path / "runs_error_recent.json"
    runs_error.write_text(
        json.dumps(
            {
                "protocol_version": PROTOCOL_VERSION,
                "base_sha": BASE_SHA,
                "runs": [error_rec],
            }
        ),
        encoding="utf-8",
    )

    slept_error: list[float] = []
    res_error = runner_v2_1._enforce_v2_1_inter_run_cooldown(
        runs_error,
        INTER_RUN_COOLDOWN_SECONDS,
        sleep_fn=slept_error.append,
        now_fn=lambda: now,
    )
    assert len(slept_error) == 1
    assert 300.0 <= slept_error[0] <= 360.0
    assert slept_error[0] == pytest.approx(340.0, abs=0.01)
    assert isinstance(res_error, float)
    assert res_error == pytest.approx(20.0, abs=0.01)

    rep = evaluate_v2_1_report([error_rec, started_rec], phase=1)
    assert rep["verdict"] == "INCOMPLETE"


def test_live_rejects_cooldown_below_minimum(tmp_path: Path) -> None:
    runs_path = tmp_path / "runs_v2_1a.json"
    for bad_cooldown in (0, 359, -1, False, True):
        with pytest.raises(ValueError, match="cooldown"):
            run_live_campaign(
                phase=1,
                cost_cap=1.0,
                runs_path=runs_path,
                repo_root=tmp_path,
                cooldown_sec=bad_cooldown,  # type: ignore[arg-type]
                confirm_live=True,
            )

    with pytest.raises(SystemExit) as exc:
        main(
            [
                "--live",
                "--phase",
                "1",
                "--cost-cap",
                "1.0",
                "--confirm-live",
                "--cooldown-seconds",
                "0",
            ]
        )
    assert exc.value.code == 2
