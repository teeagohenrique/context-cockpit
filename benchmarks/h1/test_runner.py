from __future__ import annotations

import http.server
import json
import os
import subprocess
import sys
import threading
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))
if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

import runner  # noqa: E402
from benchmarks.h1.diagnostic_proxy import (  # noqa: E402
    DiagnosticOpenRouterProxy,
    ProxyUsageSummary,
    reconcile_proxy_vs_ndjson,
)
from benchmarks.h1.seed_f7b71d94 import build_and_compile_clean_f7b71d94_context  # noqa: E402
from runner import (  # noqa: E402
    BASE_SHA,
    FROZEN_MODEL,
    PROTOCOL_VERSION,
    TASK_SPECS,
    AgentProcessResult,
    check_workspace_scope,
    evaluate_h1_verdict,
    execute_single_run,
    parse_multistep_ndjson,
)


@pytest.fixture(autouse=True)
def _restore_sys_path_and_cockpit_modules() -> Any:
    """Restaura ``sys.path`` e ``sys.modules['cockpit*']`` após cada teste (LOW 3)."""
    saved_path = list(sys.path)
    saved_modules = {
        k: v for k, v in sys.modules.items() if k == "cockpit" or k.startswith("cockpit.")
    }
    try:
        yield
    finally:
        sys.path[:] = saved_path
        for k in list(sys.modules.keys()):
            if k == "cockpit" or k.startswith("cockpit."):
                if k in saved_modules:
                    sys.modules[k] = saved_modules[k]
                else:
                    del sys.modules[k]
        for k, v in saved_modules.items():
            sys.modules[k] = v


def _make_pair(
    task_id: str,
    tok_sem: int,
    tok_com: int,
    rew_sem: int = 0,
    rew_com: int = 0,
    ok_sem: bool = True,
    ok_com: bool = True,
    cache_read_sem: int = 100,
    cache_read_com: int = 50,
) -> list[dict[str, Any]]:
    return [
        {
            "task_id": task_id,
            "arm": "without_cockpit",
            "protocol_version": PROTOCOL_VERSION,
            "base_sha": BASE_SHA,
            "model": FROZEN_MODEL,
            "task_succeeded": ok_sem,
            "actual_tokens": tok_sem,
            "total_tokens_with_cache": tok_sem + cache_read_sem,
            "rework_rounds": rew_sem,
            "tokens_source": "PROVIDER_REPORTED",
            "telemetry_reconciled": True,
            "scope_valid": True,
            "run_status": "completed",
        },
        {
            "task_id": task_id,
            "arm": "with_cockpit",
            "protocol_version": PROTOCOL_VERSION,
            "base_sha": BASE_SHA,
            "model": FROZEN_MODEL,
            "task_succeeded": ok_com,
            "actual_tokens": tok_com,
            "total_tokens_with_cache": tok_com + cache_read_com,
            "rework_rounds": rew_com,
            "tokens_source": "PROVIDER_REPORTED",
            "telemetry_reconciled": True,
            "scope_valid": True,
            "run_status": "completed",
        },
    ]


def _make_full_runs(
    *,
    tok_sem: int = 1000,
    tok_com: int = 750,
    rew_sem: int = 1,
    rew_com: int = 1,
    ok_sem: bool = True,
    ok_com: bool = True,
    cache_read_sem: int = 100,
    cache_read_com: int = 50,
) -> list[dict[str, Any]]:
    runs: list[dict[str, Any]] = []
    for i in range(1, 6):
        runs.extend(
            _make_pair(
                f"T{i}",
                tok_sem=tok_sem,
                tok_com=tok_com,
                rew_sem=rew_sem,
                rew_com=rew_com,
                ok_sem=ok_sem,
                ok_com=ok_com,
                cache_read_sem=cache_read_sem,
                cache_read_com=cache_read_com,
            )
        )
    return runs


# --- A & F: Avaliação estatística pareada, sensibilidade e critérios de veredito ---


def test_verdict_complete_valid_pairs_ganho_tokens_gte_20pct_and_sensitivity() -> None:
    report = evaluate_h1_verdict(
        _make_full_runs(
            tok_sem=1000,
            tok_com=800,
            rew_sem=1,
            rew_com=1,
            cache_read_sem=500,
            cache_read_com=200,
        )
    )
    assert report["verdict"] == "GANHO_REAL_COMPROVADO"
    assert report["protocol_version"] == PROTOCOL_VERSION
    assert report["valid_pairs_count"] == 5
    assert report["token_reduction_pct"] == 20.0
    assert report["median_paired_token_diff"] == 200.0
    assert report["median_total_tokens_with_cache_without"] == 1500.0
    assert report["median_total_tokens_with_cache_with"] == 1000.0
    assert report["total_tokens_with_cache_reduction_pct"] == pytest.approx(33.33, abs=0.01)
    assert report["median_paired_total_with_cache_diff"] == 500.0
    assert len(report["paired_diffs"]) == 5


def test_verdict_ganho_rework_gte_30pct() -> None:
    report = evaluate_h1_verdict(_make_full_runs(tok_sem=1000, tok_com=990, rew_sem=2, rew_com=1))
    assert report["verdict"] == "GANHO_REAL_COMPROVADO"
    assert report["rework_reduction_pct"] == 50.0


def test_verdict_falha_honesta_below_10pct() -> None:
    report = evaluate_h1_verdict(_make_full_runs(tok_sem=1000, tok_com=910, rew_sem=1, rew_com=1))
    assert report["verdict"] == "FALHA_HONESTA"
    assert report["token_reduction_pct"] == 9.0


def test_verdict_inconclusivo_between_10_and_20pct() -> None:
    report = evaluate_h1_verdict(_make_full_runs(tok_sem=1000, tok_com=850, rew_sem=1, rew_com=1))
    assert report["verdict"] == "INCONCLUSIVO"
    assert report["token_reduction_pct"] == 15.0


def test_verdict_inconclusivo_on_tradeoff() -> None:
    report = evaluate_h1_verdict(_make_full_runs(tok_sem=1000, tok_com=700, rew_sem=0, rew_com=1))
    assert report["verdict"] == "INCONCLUSIVO"


def test_verdict_falha_honesta_when_success_differs_worse_with_cockpit() -> None:
    runs = _make_full_runs(tok_sem=1000, tok_com=600)
    runs[1]["task_succeeded"] = False
    report = evaluate_h1_verdict(runs)
    assert report["verdict"] == "FALHA_HONESTA"


def test_verdict_rejects_missing_defaults_and_metadata_mismatch() -> None:
    for missing_key in ("tokens_source", "scope_valid", "run_status", "telemetry_reconciled"):
        runs = _make_full_runs()
        del runs[0][missing_key]
        rep = evaluate_h1_verdict(runs)
        assert rep["verdict"] == "INCONCLUSIVO"

    for field, bad_val, expected_substr in (
        ("protocol_version", "h1-v1.3", "protocol_version"),
        ("base_sha", "0" * 40, "base_sha"),
        ("model", "google/gemini-3.5-flash-lite", "model"),
        ("telemetry_reconciled", False, "telemetry_mismatch"),
    ):
        runs = _make_full_runs()
        runs[0][field] = bad_val
        rep = evaluate_h1_verdict(runs)
        assert rep["verdict"] == "INCONCLUSIVO"
        assert expected_substr in rep["reason"]


def test_verdict_separates_zero_cost_startup_error_but_rejects_paid_startup_error() -> None:
    runs = _make_full_runs(tok_sem=1000, tok_com=700)
    runs.append(
        {
            "task_id": "T1",
            "arm": "without_cockpit",
            "run_status": "startup_error",
            "step_count": 0,
            "actual_tokens": None,
            "cost_usd": 0.0,
        }
    )
    rep_ok = evaluate_h1_verdict(runs)
    assert rep_ok["verdict"] == "GANHO_REAL_COMPROVADO"
    assert rep_ok["excluded_startup_errors_count"] == 1

    runs_paid = _make_full_runs(tok_sem=1000, tok_com=700)
    runs_paid.append(
        {
            "task_id": "T1",
            "arm": "without_cockpit",
            "run_status": "startup_error",
            "step_count": 1,
            "actual_tokens": 50,
            "cost_usd": 0.01,
        }
    )
    rep_bad = evaluate_h1_verdict(runs_paid)
    assert rep_bad["verdict"] == "INCONCLUSIVO"
    assert "startup_error" in rep_bad["reason"]


def test_verdict_rejects_missing_pair_and_duplicate_arm() -> None:
    runs_missing = _make_full_runs()[:-1]
    assert evaluate_h1_verdict(runs_missing)["verdict"] == "INCONCLUSIVO"

    runs_dup = _make_full_runs()
    runs_dup[-1] = dict(runs_dup[0])
    assert evaluate_h1_verdict(runs_dup)["verdict"] == "INCONCLUSIVO"


def test_verdict_rejects_missing_or_bool_actual_tokens_and_rework_rounds() -> None:
    for field in ("actual_tokens", "total_tokens_with_cache", "rework_rounds"):
        runs_none = _make_full_runs()
        runs_none[0][field] = None
        assert evaluate_h1_verdict(runs_none)["verdict"] == "INCONCLUSIVO"

        runs_bool = _make_full_runs()
        runs_bool[0][field] = True
        assert evaluate_h1_verdict(runs_bool)["verdict"] == "INCONCLUSIVO"


# --- B: Parser NDJSON fail-closed (LOW 1) ---


def test_parse_multistep_ndjson_sums_steps_and_validates_session_and_part_ids() -> None:
    ndjson = "\n".join(
        [
            json.dumps({"type": "step_start", "sessionID": "ses_1", "part": {}}),
            json.dumps(
                {
                    "type": "step_finish",
                    "sessionID": "ses_1",
                    "part": {
                        "id": "prt_1",
                        "cost": 0.005,
                        "tokens": {
                            "input": 100,
                            "output": 20,
                            "reasoning": 0,
                            "cache": {"read": 0, "write": 30},
                        },
                    },
                }
            ),
            json.dumps({"type": "step_start", "sessionID": "ses_1", "part": {}}),
            json.dumps(
                {
                    "type": "step_finish",
                    "sessionID": "ses_1",
                    "part": {
                        "id": "prt_2",
                        "cost": 0.0025,
                        "tokens": {
                            "input": 50,
                            "output": 10,
                            "reasoning": 5,
                            "cache": {"read": 200, "write": 0},
                        },
                    },
                }
            ),
        ]
    )
    res = parse_multistep_ndjson(ndjson)
    assert res.tokens_source == "PROVIDER_REPORTED"
    assert res.cost_source == "PROVIDER_REPORTED"
    assert res.step_count == 2
    assert res.input_uncached == 150
    assert res.cache_read == 200
    assert res.cache_write == 30
    assert res.output == 30
    assert res.reasoning == 5
    assert res.actual_tokens == 150 + 30 + 30 + 5
    assert res.total_tokens_with_cache == res.actual_tokens + 200
    assert res.cost_usd == 0.0075
    assert res.unreported_fields == ()


def test_parse_multistep_ndjson_fail_closed_on_duplicate_part_session_mismatch_and_error() -> None:
    dup_part = "\n".join(
        [
            json.dumps(
                {
                    "type": "step_finish",
                    "sessionID": "ses_1",
                    "part": {"id": "prt_1", "tokens": {"input": 1, "output": 1}},
                }
            ),
            json.dumps(
                {
                    "type": "step_finish",
                    "sessionID": "ses_1",
                    "part": {"id": "prt_1", "tokens": {"input": 2, "output": 2}},
                }
            ),
        ]
    )
    assert parse_multistep_ndjson(dup_part).error_reason == "duplicate_step_finish_part_id"

    multi_ses = "\n".join(
        [
            json.dumps(
                {
                    "type": "step_finish",
                    "sessionID": "ses_1",
                    "part": {"id": "p1", "tokens": {"input": 1, "output": 1}},
                }
            ),
            json.dumps(
                {
                    "type": "step_finish",
                    "sessionID": "ses_2",
                    "part": {"id": "p2", "tokens": {"input": 2, "output": 2}},
                }
            ),
        ]
    )
    assert parse_multistep_ndjson(multi_ses).error_reason == "inconsistent_session_id"

    step_mismatch = "\n".join(
        [
            json.dumps({"type": "step_start", "sessionID": "ses_1", "part": {}}),
            json.dumps({"type": "step_start", "sessionID": "ses_1", "part": {}}),
            json.dumps(
                {
                    "type": "step_finish",
                    "sessionID": "ses_1",
                    "part": {"id": "p1", "tokens": {"input": 1, "output": 1}},
                }
            ),
        ]
    )
    assert parse_multistep_ndjson(step_mismatch).error_reason == "step_start_finish_mismatch"

    err_ev = "\n".join(
        [
            json.dumps(
                {
                    "type": "step_finish",
                    "sessionID": "ses_1",
                    "part": {"id": "p1", "tokens": {"input": 1, "output": 1}},
                }
            ),
            json.dumps({"type": "error", "error": {"message": "upstream fail"}}),
        ]
    )
    assert parse_multistep_ndjson(err_ev).error_reason == "ndjson_error_event"

    no_sid = json.dumps({"type": "step_finish", "part": {"id": "p1", "tokens": {"input": 1, "output": 1}}})
    assert parse_multistep_ndjson(no_sid).error_reason == "missing_session_id"

    no_pid = json.dumps({"type": "step_finish", "sessionID": "ses_1", "part": {"tokens": {"input": 1, "output": 1}}})
    assert parse_multistep_ndjson(no_pid).error_reason == "missing_step_finish_part_id"


# --- CRITICAL 2: Proxy HTTP de diagnóstico + conciliação 1:1 ---


def test_diagnostic_proxy_json_and_sse_reconciliation_loopback() -> None:
    import urllib.request

    received_headers: list[dict[str, str]] = []

    class _FakeUpstream(http.server.BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def do_POST(self) -> None:
            received_headers.append({k.lower(): v for k, v in self.headers.items()})
            n = int(self.headers.get("Content-Length") or "0")
            _ = self.rfile.read(n)
            if self.path.endswith("/sse"):
                sse = (
                    b'data: {"choices":[{"delta":{"content":"ok"}}]}\n\n'
                    b'data: {"usage":{"prompt_tokens":100,"completion_tokens":30,'
                    b'"prompt_tokens_details":{"cached_tokens":20,"cache_write_tokens":10},'
                    b'"completion_tokens_details":{"reasoning_tokens":5},"cost":0.002}}\n\n'
                    b"data: [DONE]\n\n"
                )
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Content-Length", str(len(sse)))
                self.end_headers()
                self.wfile.write(sse)
            else:
                body = json.dumps(
                    {
                        "usage": {
                            "prompt_tokens": 50,
                            "completion_tokens": 15,
                            "prompt_tokens_details": {"cached_tokens": 10, "cache_write_tokens": 0},
                            "completion_tokens_details": {"reasoning_tokens": 5},
                            "cost": 0.001,
                        }
                    }
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _FakeUpstream)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        upstream_url = f"http://127.0.0.1:{srv.server_address[1]}/api/v1"
        with DiagnosticOpenRouterProxy(
            real_credential="sk-or-v1-real-secret-only-in-proxy",
            upstream_base_url=upstream_url,
        ) as proxy:
            for endpoint in ("/chat/completions", "/chat/completions/sse"):
                req = urllib.request.Request(
                    f"{proxy.base_url}{endpoint}",
                    data=b"{}",
                    headers={
                        "Authorization": "Bearer sk-or-v1-placeholder",
                        "Accept-Encoding": "gzip, deflate",
                        "Content-Type": "application/json",
                    },
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=5) as resp:
                    assert resp.status == 200
                    _ = resp.read()
            summary = proxy.summary()
    finally:
        srv.shutdown()
        srv.server_close()

    assert len(received_headers) == 2
    for hdrs in received_headers:
        assert hdrs.get("authorization") == "Bearer sk-or-v1-real-secret-only-in-proxy"
        assert hdrs.get("accept-encoding") == "identity"

    # Proxy acumulou: prompt=150 (cached=30, cache_write=10 => uncached=110),
    # completion=45 (reasoning=10 => output=35), cost=0.003
    ndjson = "\n".join(
        [
            json.dumps(
                {
                    "type": "step_finish",
                    "sessionID": "ses_1",
                    "part": {
                        "id": "p1",
                        "cost": 0.001,
                        "tokens": {
                            "input": 40,
                            "output": 10,
                            "reasoning": 5,
                            "cache": {"read": 10, "write": 0},
                        },
                    },
                }
            ),
            json.dumps(
                {
                    "type": "step_finish",
                    "sessionID": "ses_1",
                    "part": {
                        "id": "p2",
                        "cost": 0.002,
                        "tokens": {
                            "input": 70,
                            "output": 25,
                            "reasoning": 5,
                            "cache": {"read": 20, "write": 10},
                        },
                    },
                }
            ),
        ]
    )
    parsed = parse_multistep_ndjson(ndjson)
    ok, errs = reconcile_proxy_vs_ndjson(summary, parsed)
    assert ok is True, errs
    assert errs == []

    # Divergência proposital deve falhar fechado
    bad_summary = ProxyUsageSummary(
        request_count=2,
        max_concurrent_requests=1,
        status_codes=(200, 200),
        prompt_tokens=999,
        completion_tokens=45,
        cached_tokens=30,
        cache_write_tokens=10,
        reasoning_tokens=10,
        cost_usd=0.003,
        cost_reported=True,
        parse_errors=(),
    )
    ok_bad, errs_bad = reconcile_proxy_vs_ndjson(bad_summary, parsed)
    assert ok_bad is False
    assert any("input_mismatch" in e for e in errs_bad)


def test_run_opencode_agent_uses_proxy_placeholder_title_and_devnull(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    ws = tmp_path / "ws"
    xdg = tmp_path / "xdg"
    ws.mkdir()
    captured: dict[str, Any] = {}

    def fake_run_tree(
        cmd: list[str],
        *,
        cwd: Path,
        env: dict[str, str],
        timeout_seconds: int,
        post_stop_grace_seconds: float = 10.0,
    ) -> tuple[str, int | None, str, str, float, bool]:
        captured["cmd"] = cmd
        captured["env"] = env
        captured["cfg"] = json.loads(
            (xdg / "config" / "opencode" / "opencode.json").read_text(encoding="utf-8")
        )
        return "completed", 0, "", "", 0.1, False

    with monkeypatch.context() as mp:
        mp.setenv("OPENROUTER_API_KEY", "sk-or-v1-real-secret-never-in-agent-env")
        mp.setattr(runner, "_run_subprocess_with_tree_kill", fake_run_tree)
        res = runner._run_opencode_agent(
            repo_root=_REPO_ROOT,
            workspace_dir=ws,
            xdg_dir=xdg,
            prompt_text="hi",
            model=FROZEN_MODEL,
            timeout_seconds=30,
            task_id="T2",
            arm="with_cockpit",
            round_idx=1,
        )

    assert res.status == "completed"
    assert "--title" in captured["cmd"]
    assert "h1-T2-with_cockpit-r1" in captured["cmd"]
    assert captured["env"]["OPENROUTER_API_KEY"] != "sk-or-v1-real-secret-never-in-agent-env"
    assert "sk-or-v1-real-secret-never-in-agent-env" not in json.dumps(captured["cfg"])
    assert captured["cfg"]["provider"]["openrouter"]["options"]["baseURL"].startswith("http://127.0.0.1:")


# --- CRITICAL 1: _verify_workspace isolado + pós-pytest scope check ---


def test_verify_workspace_isolates_env_and_detects_oracle_tamper(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    ws = tmp_path / "ws"
    ver = tmp_path / "verifier"
    (ws / "src").mkdir(parents=True)
    (ws / "pyproject.toml").write_text("[tool.pytest.ini_options]\ntestpaths=['tests']\n", encoding="utf-8")

    captured_envs: list[dict[str, str]] = []

    def fake_run(cmd: list[str], **kw: Any) -> tuple[int, str, str]:
        captured_envs.append(dict(kw["env"]))
        if "pytest" in cmd:
            oracle_path = Path(cmd[-3]) if "test_oracle.py" in cmd[-3] else Path(cmd[-2])
            for arg in cmd:
                if arg.endswith("test_oracle.py"):
                    oracle_path = Path(arg)
                    break
            oracle_path.write_text("# tampered\n", encoding="utf-8")
        return 0, "ok", ""

    with monkeypatch.context() as mp:
        mp.setenv("OPENROUTER_API_KEY", "sk-or-v1-must-not-leak-to-pytest")
        mp.setenv("MY_CUSTOM_SECRET", "super-secret")
        mp.setattr(runner, "_run_verify_tool_with_timeout", fake_run)
        ok, feedback, _, _ = runner._verify_workspace(
            repo_root=_REPO_ROOT,
            workspace_dir=ws,
            verifier_dir=ver,
            task_id="T1",
        )

    assert ok is False
    assert "oracle_tampered=True" in feedback
    for env in captured_envs:
        assert "OPENROUTER_API_KEY" not in env
        assert "MY_CUSTOM_SECRET" not in env
        assert env["PYTHONDONTWRITEBYTECODE"] == "1"


def test_execute_single_run_catches_post_verify_scope_violation(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    temp_root = tmp_path / "temp_root"
    temp_root.mkdir()
    runs_path = tmp_path / "runs.json"
    runs_path.write_text(json.dumps({"runs": []}), encoding="utf-8")

    def fake_prepare(repo_root: Path, dest_dir: Path) -> None:
        (dest_dir / "src" / "cockpit" / "export").mkdir(parents=True)
        (dest_dir / "src" / "cockpit" / "export" / "renderer.py").write_text("x=1\n", encoding="utf-8")

    def fake_verify(**kw: Any) -> tuple[bool, str, int, int]:
        # Simula teste que escreve arquivo fora do escopo dentro do workspace durante pytest
        (kw["workspace_dir"] / "rogue_artifact.txt").write_text("dirty", encoding="utf-8")
        return True, "ok", 0, 0

    with monkeypatch.context() as mp:
        mp.setattr(runner.tempfile, "gettempdir", lambda: str(temp_root))
        mp.setattr(runner, "_prepare_clean_workspace", fake_prepare)
        mp.setattr(
            runner,
            "_run_opencode_agent",
            lambda **kw: AgentProcessResult(
                status="completed",
                returncode=0,
                stdout=json.dumps(
                    {
                        "type": "step_finish",
                        "sessionID": "ses_1",
                        "part": {
                            "id": "p1",
                            "cost": 0.01,
                            "tokens": {
                                "input": 10,
                                "output": 2,
                                "reasoning": 0,
                                "cache": {"read": 0, "write": 0},
                            },
                        },
                    }
                ),
                stderr="",
                elapsed_sec=0.1,
                proxy_summary={
                    "request_count": 1,
                    "max_concurrent_requests": 1,
                    "status_codes": [200],
                    "prompt_tokens": 10,
                    "completion_tokens": 2,
                    "cached_tokens": 0,
                    "cache_write_tokens": 0,
                    "reasoning_tokens": 0,
                    "cost_usd": 0.01,
                    "cost_reported": True,
                    "parse_errors": [],
                },
            ),
        )
        mp.setattr(runner, "_verify_workspace", fake_verify)
        rec = execute_single_run(
            repo_root=_REPO_ROOT,
            task_id="T1",
            arm="without_cockpit",
            runs_path=runs_path,
        )

    assert rec["scope_valid"] is False
    assert rec["run_status"] == "scope_violation"
    assert rec["task_succeeded"] is False
    assert "post_verify_unauthorized_files=rogue_artifact.txt" in rec["error_detail"]


# --- HIGH: Tree-kill em timeout e detecção estrutural de POST_STOP_HANG ---


def test_tree_kill_terminates_parent_and_child_processes_on_timeout(tmp_path: Path) -> None:
    child_pid_file = tmp_path / "child.pid"
    script = (
        "import subprocess, sys, time; "
        f"p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)']); "
        f"open(r'{child_pid_file}', 'w').write(str(p.pid)); "
        "time.sleep(30)"
    )
    status, rc, _, _, _, hang = runner._run_subprocess_with_tree_kill(
        [sys.executable, "-c", script],
        cwd=tmp_path,
        env=dict(os.environ),
        timeout_seconds=1,
        post_stop_grace_seconds=1.0,
    )
    assert status == "timeout"
    assert hang is False
    assert rc is not None
    child_pid = int(child_pid_file.read_text(encoding="utf-8").strip())
    time.sleep(0.3)
    if os.name == "nt":
        probe = subprocess.run(
            ["tasklist", "/FI", f"PID eq {child_pid}", "/NH"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        assert str(child_pid) not in probe.stdout
    else:
        with pytest.raises(ProcessLookupError):
            os.kill(child_pid, 0)


def test_structural_stop_detection_and_post_stop_hang_never_fakes_rc0(tmp_path: Path) -> None:
    assert runner._is_structural_stop_event(
        json.dumps({"type": "text", "part": {"text": '"reason":"stop"'}})
    ) is False
    assert runner._is_structural_stop_event(
        json.dumps({"type": "step_finish", "part": {"type": "step-finish", "reason": "stop"}})
    ) is True

    hang_script = (
        "import json, sys, time; "
        "print(json.dumps({'type':'step_finish','part':{'type':'step-finish','reason':'stop'}}), flush=True); "
        "time.sleep(10)"
    )
    status, rc, stdout, _, _, hang = runner._run_subprocess_with_tree_kill(
        [sys.executable, "-c", hang_script],
        cwd=tmp_path,
        env=dict(os.environ),
        timeout_seconds=15,
        post_stop_grace_seconds=0.3,
    )
    assert status == "post_stop_hang"
    assert hang is True
    assert rc != 0
    assert "step_finish" in stdout


# --- MEDIUM 2 & Orçamento: Credencial inválida fail-closed e budget cap ---


def test_invalid_credential_format_fails_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    with monkeypatch.context() as mp:
        mp.setenv("OPENROUTER_API_KEY", "sk-or-v1-bad key with spaces")
        with pytest.raises(RuntimeError, match="ASCII imprimíveis"):
            runner._resolve_provider_credential(_REPO_ROOT, FROZEN_MODEL)


def test_budget_cap_reached_prevents_paid_call(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    runs_path = tmp_path / "runs.json"
    runs_path.write_text(json.dumps({"runs": [{"cost_usd": 3.0}]}), encoding="utf-8")
    called = False

    def should_not_run(**kw: Any) -> AgentProcessResult:
        nonlocal called
        called = True
        raise AssertionError("Não deveria chamar o agente após atingir max_total_cost")

    with monkeypatch.context() as mp:
        mp.setattr(runner, "_run_opencode_agent", should_not_run)
        rec = execute_single_run(
            repo_root=_REPO_ROOT,
            task_id="T1",
            arm="without_cockpit",
            runs_path=runs_path,
        )
    assert called is False
    assert rec["run_status"] == "budget_cap_reached"
    assert rec["task_succeeded"] is False
    assert json.loads(runs_path.read_text(encoding="utf-8"))["runs"] == [{"cost_usd": 3.0}]


# --- Seed f7b71d94 limpo + zero leakage ---


def test_seed_f7b71d94_compiles_cleanly_without_noise_or_task_leakage(tmp_path: Path) -> None:
    db_copy = tmp_path / "seed_test.db"
    rendered_md, compile_sec, db_meta = build_and_compile_clean_f7b71d94_context(
        repo_root=_REPO_ROOT,
        db_copy=db_copy,
    )
    assert compile_sec >= 0.0
    assert db_meta["seed_version"] == "f7b71d94-clean-v1"
    assert db_meta["db_copy_user_version"] == 23
    assert db_meta["compiled_estimated_tokens"] > 0

    forbidden_terms = [
        "Teste UI",
        "Teste UX Remoto",
        "DecisionRoomView",
        "não alterar rotas FastAPI",
        "caracteres nulos",
        "mutação in-place",
        "sumarização",
        "metadados e autorização",
        "somar tokens em duplicidade",
        "compute_snapshot_section_token_breakdown",
        "render_token_breakdown_markdown",
        "compute_effective_input_tokens",
        "tokens_effective_input_total",
        "cache_hit_ratio",
        "validate_egress_target_metadata",
        "summarize_discovered_resources",
        "build_resource_summary",
        "compute_dag_execution_waves",
        "estimate_plan_steps_token_footprint",
    ]
    for term in forbidden_terms:
        assert term not in rendered_md


# --- Cooldown real e método HTTP inesperado no proxy ---


def test_enforce_inter_run_cooldown_sleeps_when_elapsed_lt_cooldown(tmp_path: Path) -> None:
    runs_path = tmp_path / "runs.json"
    clock = [datetime(2026, 12, 29, 6, 0, 0, tzinfo=UTC)]
    recent = (clock[0] - timedelta(seconds=10)).isoformat()
    runs_path.write_text(
        json.dumps({"runs": [{"run_status": "completed", "finished_at": recent}]}),
        encoding="utf-8",
    )
    sleeps: list[float] = []

    def fake_sleep(sec: float) -> None:
        sleeps.append(sec)
        clock[0] = clock[0] + timedelta(seconds=sec + 0.25)

    obs = runner._enforce_inter_run_cooldown(
        runs_path, 360, sleep_fn=fake_sleep, now_fn=lambda: clock[0]
    )
    assert len(sleeps) == 1
    assert sleeps[0] == pytest.approx(350.0, abs=0.01)
    assert obs == pytest.approx(360.25, abs=0.01)

    old = (clock[0] - timedelta(seconds=400)).isoformat()
    runs_path.write_text(
        json.dumps({"runs": [{"run_status": "completed", "finished_at": old}]}),
        encoding="utf-8",
    )
    sleeps_old: list[float] = []
    obs_old = runner._enforce_inter_run_cooldown(
        runs_path, 360, sleep_fn=sleeps_old.append, now_fn=lambda: clock[0]
    )
    assert sleeps_old == []
    assert obs_old == pytest.approx(400.0, abs=0.01)

    # Sem avanço do relógio durante sleep_fn, retorna o elapsed real (sem desvio de teste)
    runs_path.write_text(
        json.dumps({"runs": [{"run_status": "completed", "finished_at": recent}]}),
        encoding="utf-8",
    )
    obs_no_advance = runner._enforce_inter_run_cooldown(
        runs_path, 360, sleep_fn=lambda _s: None, now_fn=lambda: datetime(2026, 12, 29, 6, 0, 0, tzinfo=UTC)
    )
    assert obs_no_advance == pytest.approx(10.0, abs=0.01)


def test_diagnostic_proxy_rejects_unexpected_get_method() -> None:
    import urllib.request

    class _GetUpstream(http.server.BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def do_GET(self) -> None:
            body = b'{"ok":true}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _GetUpstream)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        with DiagnosticOpenRouterProxy(
            real_credential="sk-or-v1-real-secret-only-in-proxy",
            upstream_base_url=f"http://127.0.0.1:{srv.server_address[1]}/api/v1",
        ) as proxy:
            req = urllib.request.Request(f"{proxy.base_url}/models", method="GET")
            with urllib.request.urlopen(req, timeout=5) as resp:
                assert resp.status == 200
            summary = proxy.summary()
    finally:
        srv.shutdown()
        srv.server_close()

    assert "unexpected_http_method:GET" in summary.parse_errors
    parsed = parse_multistep_ndjson(
        json.dumps(
            {
                "type": "step_finish",
                "sessionID": "ses_1",
                "part": {"id": "p1", "cost": 0.0, "tokens": {"input": 0, "output": 0}},
            }
        )
    )
    ok, errs = reconcile_proxy_vs_ndjson(summary, parsed)
    assert ok is False
    assert any("unexpected_http_method:GET" in e for e in errs)


def test_proxy_circuit_breaker_blocks_upstream_after_max_spend_usd() -> None:
    import urllib.error
    import urllib.request

    upstream_calls = 0

    class _CostUpstream(http.server.BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def do_POST(self) -> None:
            nonlocal upstream_calls
            upstream_calls += 1
            n = int(self.headers.get("Content-Length") or "0")
            _ = self.rfile.read(n)
            body = json.dumps(
                {
                    "usage": {
                        "prompt_tokens": 10,
                        "completion_tokens": 5,
                        "cost": 0.001,
                    }
                }
            ).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _CostUpstream)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        with DiagnosticOpenRouterProxy(
            real_credential="sk-or-v1-real-secret-only-in-proxy",
            upstream_base_url=f"http://127.0.0.1:{srv.server_address[1]}/api/v1",
            max_spend_usd=0.001,
        ) as proxy:
            req1 = urllib.request.Request(
                f"{proxy.base_url}/chat/completions", data=b"{}", method="POST"
            )
            with urllib.request.urlopen(req1, timeout=5) as resp1:
                assert resp1.status == 200
            req2 = urllib.request.Request(
                f"{proxy.base_url}/chat/completions", data=b"{}", method="POST"
            )
            with pytest.raises(urllib.error.HTTPError) as exc_info:
                urllib.request.urlopen(req2, timeout=5)
            assert exc_info.value.code == 402
            assert b"proxy_budget_cap_exceeded" in exc_info.value.read()
            summary = proxy.summary()
    finally:
        srv.shutdown()
        srv.server_close()

    assert upstream_calls == 1
    assert summary.cost_usd == pytest.approx(0.001, abs=1e-9)
    assert "proxy_budget_cap_exceeded" in summary.parse_errors


def test_proxy_cost_tracks_spend_under_ndjson_failure_and_blocks_paid_startup_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    repo, runs_path = _setup_fake_repo_for_unit_tests(tmp_path)
    with monkeypatch.context() as mp:
        _install_unit_stubs(mp, tmp_path)
        mp.setattr(
            runner,
            "_run_opencode_agent",
            lambda **kw: AgentProcessResult(
                status="timeout",
                returncode=-1,
                stdout="{bad-ndjson",
                stderr="",
                elapsed_sec=1.0,
                error_message="timeout",
                proxy_summary={
                    "request_count": 1,
                    "max_concurrent_requests": 1,
                    "status_codes": [200],
                    "prompt_tokens": 100,
                    "completion_tokens": 20,
                    "cached_tokens": 0,
                    "cache_write_tokens": 0,
                    "reasoning_tokens": 0,
                    "cost_usd": 3.0,
                    "cost_reported": True,
                    "parse_errors": [],
                },
            ),
        )
        rec1 = execute_single_run(
            repo_root=repo, task_id="T1", arm="without_cockpit", runs_path=runs_path
        )
    assert rec1["tokens_source"] == "UNAVAILABLE"
    assert rec1["cost_usd"] is None
    assert rec1["proxy_cost_usd"] == 3.0
    assert rec1["effective_cost_usd"] == 3.0

    called = False

    def should_not_run(**kw: Any) -> AgentProcessResult:
        nonlocal called
        called = True
        raise AssertionError("Não deveria chamar agente após proxy_cost_usd >= max_total_cost")

    with monkeypatch.context() as mp:
        mp.setattr(runner, "_run_opencode_agent", should_not_run)
        rec2 = execute_single_run(
            repo_root=repo,
            task_id="T2",
            arm="with_cockpit",
            runs_path=runs_path,
            require_t1_pilot=False,
        )
    assert called is False
    assert rec2["run_status"] == "budget_cap_reached"

    runs = _make_full_runs(tok_sem=1000, tok_com=700)
    runs.append(
        {
            "task_id": "T1",
            "arm": "without_cockpit",
            "run_status": "startup_error",
            "step_count": 0,
            "actual_tokens": None,
            "cost_usd": None,
            "proxy_cost_usd": 0.01,
        }
    )
    rep = evaluate_h1_verdict(runs)
    assert rep["verdict"] == "INCONCLUSIVO"
    assert "startup_error" in rep["reason"]


def test_t1_pilot_gate_blocks_t2_until_valid_t1_pair_within_budget(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    runs_path = tmp_path / "runs.json"
    runs_path.write_text(json.dumps({"runs": []}), encoding="utf-8")
    called = False

    def should_not_run(**kw: Any) -> AgentProcessResult:
        nonlocal called
        called = True
        raise AssertionError("T2 deve ser bloqueada antes de preparar workspace ou chamar agente")

    with monkeypatch.context() as mp:
        mp.setattr(runner, "_run_opencode_agent", should_not_run)
        rec_blocked = execute_single_run(
            repo_root=_REPO_ROOT, task_id="T2", arm="with_cockpit", runs_path=runs_path
        )
    assert called is False
    assert rec_blocked["run_status"] == "pilot_gate_blocked"
    assert "missing_valid_t1_arms" in rec_blocked["error_detail"]

    # Par T1 válido mas excedendo teto do piloto ($0.80) deve continuar bloqueando
    t1_expensive = _make_pair("T1", tok_sem=1000, tok_com=800)
    t1_expensive[0]["cost_usd"] = 0.45
    t1_expensive[1]["cost_usd"] = 0.45
    runs_path.write_text(json.dumps({"runs": t1_expensive}), encoding="utf-8")
    ok_exp, reason_exp = runner._check_t1_pilot_gate(runs_path)
    assert ok_exp is False
    assert "t1_pilot_cost_exceeded" in reason_exp

    # Par T1 válido dentro do teto ($0.80) libera T2
    t1_ok = _make_pair("T1", tok_sem=1000, tok_com=800)
    t1_ok[0]["cost_usd"] = 0.30
    t1_ok[1]["cost_usd"] = 0.30
    runs_path.write_text(json.dumps({"runs": t1_ok}), encoding="utf-8")
    ok_pass, reason_pass = runner._check_t1_pilot_gate(runs_path)
    assert ok_pass is True
    assert reason_pass == "ok"


# --- Regressões restauradas (adaptadas a h1-v1.5) ---


def _setup_fake_repo_for_unit_tests(tmp_path: Path) -> tuple[Path, Path]:
    repo = tmp_path / "repo"
    (repo / "src" / "cockpit" / "export").mkdir(parents=True)
    (repo / "tests").mkdir(parents=True)
    (repo / "benchmarks" / "h1" / "tasks" / "T1").mkdir(parents=True)
    (repo / "benchmarks" / "h1" / "tasks" / "T2").mkdir(parents=True)
    (repo / "src" / "cockpit" / "export" / "renderer.py").write_text("x = 1\n", encoding="utf-8")
    (repo / "tests" / "test_renderer.py").write_text("def test_ok(): assert True\n", encoding="utf-8")
    (repo / "benchmarks" / "h1" / "tasks" / "T1" / "prompt.md").write_text("prompt", encoding="utf-8")
    (repo / "benchmarks" / "h1" / "tasks" / "T1" / "test_oracle.py").write_text(
        "def test_oracle(): assert True\n", encoding="utf-8"
    )
    (repo / "benchmarks" / "h1" / "tasks" / "T2" / "prompt.md").write_text("prompt", encoding="utf-8")
    (repo / "benchmarks" / "h1" / "tasks" / "T2" / "test_oracle.py").write_text(
        "def test_oracle(): assert True\n", encoding="utf-8"
    )
    runs_path = repo / "benchmarks" / "h1" / "runs.json"
    runs_path.write_text(json.dumps({"runs": []}), encoding="utf-8")
    return repo, runs_path


def _install_unit_stubs(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    temp_root = tmp_path / "temp_root"
    temp_root.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(runner.tempfile, "gettempdir", lambda: str(temp_root))

    def fake_prepare(repo_root: Path, dest_dir: Path) -> None:
        import shutil

        if dest_dir.exists():
            shutil.rmtree(dest_dir)
        shutil.copytree(repo_root, dest_dir)

    monkeypatch.setattr(runner, "_prepare_clean_workspace", fake_prepare)
    return temp_root


def test_verdict_rejects_duplicate_or_invalid_task_id() -> None:
    runs = _make_full_runs()
    runs[-1]["task_id"] = "T1"
    assert evaluate_h1_verdict(runs)["verdict"] == "INCONCLUSIVO"

    runs2 = _make_full_runs()
    runs2[-1]["task_id"] = "T99"
    assert evaluate_h1_verdict(runs2)["verdict"] == "INCONCLUSIVO"


def test_parse_multistep_ndjson_unreported_optional_fields_not_faked_as_zero() -> None:
    ndjson = json.dumps(
        {
            "type": "step_finish",
            "sessionID": "ses_1",
            "part": {"id": "prt_1", "tokens": {"input": 40, "output": 10}},
        }
    )
    res = parse_multistep_ndjson(ndjson)
    assert res.tokens_source == "PROVIDER_REPORTED"
    assert res.cost_source == "UNAVAILABLE"
    assert res.cost_usd is None
    assert res.reasoning is None
    assert res.cache_read is None
    assert res.cache_write is None
    assert set(res.unreported_fields) == {"cache.read", "cache.write", "reasoning"}
    assert res.actual_tokens == 50


def test_parse_multistep_ndjson_fail_closed_on_malformed_negative_bool_or_invalid_cost() -> None:
    assert parse_multistep_ndjson("{not-json\n").error_reason == "malformed_ndjson_line"
    assert parse_multistep_ndjson('{"type":"text"}\n').error_reason == "no_step_finish_events"

    neg = json.dumps(
        {
            "type": "step_finish",
            "sessionID": "ses_1",
            "part": {"id": "p1", "tokens": {"input": -1, "output": 5}},
        }
    )
    assert parse_multistep_ndjson(neg).tokens_source == "UNAVAILABLE"

    bool_tok = json.dumps(
        {
            "type": "step_finish",
            "sessionID": "ses_1",
            "part": {"id": "p1", "tokens": {"input": True, "output": 5}},
        }
    )
    assert parse_multistep_ndjson(bool_tok).tokens_source == "UNAVAILABLE"

    bad_cost = json.dumps(
        {
            "type": "step_finish",
            "sessionID": "ses_1",
            "part": {"id": "p1", "cost": -0.1, "tokens": {"input": 5, "output": 5}},
        }
    )
    assert parse_multistep_ndjson(bad_cost).tokens_source == "UNAVAILABLE"

    bool_cost = json.dumps(
        {
            "type": "step_finish",
            "sessionID": "ses_1",
            "part": {"id": "p1", "cost": True, "tokens": {"input": 5, "output": 5}},
        }
    )
    assert parse_multistep_ndjson(bool_cost).tokens_source == "UNAVAILABLE"


def test_nonzero_opencode_exit_cannot_succeed_even_if_tests_pass(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    repo, runs_path = _setup_fake_repo_for_unit_tests(tmp_path)
    with monkeypatch.context() as mp:
        temp_root = _install_unit_stubs(mp, tmp_path)
        mp.setattr(
            runner,
            "_run_opencode_agent",
            lambda **kw: AgentProcessResult(
                status="process_error",
                returncode=1,
                stdout=json.dumps(
                    {
                        "type": "step_finish",
                        "part": {"cost": 0.01, "tokens": {"input": 10, "output": 2}},
                    }
                ),
                stderr="boom",
                elapsed_sec=0.1,
                error_message="exit_code=1",
            ),
        )
        mp.setattr(runner, "_verify_workspace", lambda **kw: (True, "ok", 0, 0))
        rec = execute_single_run(
            repo_root=repo, task_id="T1", arm="without_cockpit", runs_path=runs_path
        )
    assert rec["task_succeeded"] is False
    assert rec["run_status"] == "process_error"
    assert rec["human_sec"] is None
    assert rec["human_sec_measured"] is False
    assert rec["cleanup_verified"] is True
    assert list((temp_root / "h1-runs").iterdir()) == []


def test_timeout_persists_record_and_cleans_temp(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    repo, runs_path = _setup_fake_repo_for_unit_tests(tmp_path)
    with monkeypatch.context() as mp:
        temp_root = _install_unit_stubs(mp, tmp_path)
        mp.setenv("OPENROUTER_API_KEY", "sk-or-v1-dummy-timeout-test")
        mp.setattr(
            runner,
            "_run_subprocess_with_tree_kill",
            lambda *a, **kw: ("timeout", -1, "", "", 5.0, False),
        )
        rec = execute_single_run(
            repo_root=repo,
            task_id="T1",
            arm="without_cockpit",
            timeout_seconds=5,
            runs_path=runs_path,
        )
    assert rec["run_status"] == "timeout"
    assert rec["task_succeeded"] is False
    assert rec["tokens_source"] == "UNAVAILABLE"
    assert rec["cleanup_verified"] is True
    assert list((temp_root / "h1-runs").iterdir()) == []
    persisted = json.loads(runs_path.read_text(encoding="utf-8"))["runs"]
    assert len(persisted) == 1
    assert persisted[0]["run_status"] == "timeout"


def test_scope_violation_and_reference_test_modification_blocked(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    repo, runs_path = _setup_fake_repo_for_unit_tests(tmp_path)
    with monkeypatch.context() as mp:
        _install_unit_stubs(mp, tmp_path)

        def rogue_agent(**kw: Any) -> AgentProcessResult:
            ws = kw["workspace_dir"]
            (ws / "tests" / "test_renderer.py").write_text(
                "def test_ok(): assert True # hacked\n", encoding="utf-8"
            )
            (ws / "extra_file.txt").write_text("sneaky", encoding="utf-8")
            return AgentProcessResult(
                status="completed",
                returncode=0,
                stdout=json.dumps(
                    {
                        "type": "step_finish",
                        "part": {"cost": 0.01, "tokens": {"input": 10, "output": 2}},
                    }
                ),
                stderr="",
                elapsed_sec=0.1,
            )

        mp.setattr(runner, "_run_opencode_agent", rogue_agent)
        mp.setattr(runner, "_verify_workspace", lambda **kw: (True, "ok", 0, 0))
        rec = execute_single_run(
            repo_root=repo, task_id="T1", arm="without_cockpit", runs_path=runs_path
        )
    assert rec["scope_valid"] is False
    assert rec["run_status"] == "scope_violation"
    assert rec["task_succeeded"] is False
    assert "tests/test_renderer.py" in rec["unauthorized_files"]
    assert "extra_file.txt" in rec["unauthorized_files"]


def test_check_workspace_scope_allows_only_task_targets(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    (ws / "src" / "cockpit" / "export").mkdir(parents=True)
    target = ws / "src" / "cockpit" / "export" / "renderer.py"
    target.write_text("a = 1\n", encoding="utf-8")
    baseline = runner._snapshot_workspace_files(ws)
    target.write_text("a = 2\n", encoding="utf-8")
    ok, unauth, mod, diff_hash = check_workspace_scope(
        baseline=baseline,
        workspace_dir=ws,
        allowed_targets=["src/cockpit/export/renderer.py"],
    )
    assert ok is True
    assert unauth == []
    assert mod == ["src/cockpit/export/renderer.py"]
    assert len(diff_hash) == 64


def test_keyboard_interrupt_persists_interrupted_and_cleans_up(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    repo, runs_path = _setup_fake_repo_for_unit_tests(tmp_path)
    with monkeypatch.context() as mp:
        temp_root = _install_unit_stubs(mp, tmp_path)

        def interrupt_agent(**kw: Any) -> AgentProcessResult:
            raise KeyboardInterrupt()

        mp.setattr(runner, "_run_opencode_agent", interrupt_agent)
        with pytest.raises(KeyboardInterrupt):
            execute_single_run(
                repo_root=repo, task_id="T1", arm="without_cockpit", runs_path=runs_path
            )
    persisted = json.loads(runs_path.read_text(encoding="utf-8"))["runs"]
    assert len(persisted) == 1
    assert persisted[0]["run_status"] == "interrupted"
    assert persisted[0]["task_succeeded"] is False
    assert persisted[0]["cleanup_verified"] is True
    assert list((temp_root / "h1-runs").iterdir()) == []


def test_with_cockpit_records_seed_integrity_and_cleans_up(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    repo, runs_path = _setup_fake_repo_for_unit_tests(tmp_path)
    runs_path.write_text(
        json.dumps({"runs": [_make_pair("T1", tok_sem=100, tok_com=80)[0]]}),
        encoding="utf-8",
    )
    with monkeypatch.context() as mp:
        temp_root = _install_unit_stubs(mp, tmp_path)
        mp.setattr(
            runner,
            "_compile_cockpit_context",
            lambda **kw: build_and_compile_clean_f7b71d94_context(
                repo_root=_REPO_ROOT, db_copy=kw["db_copy"]
            ),
        )
        mp.setattr(
            runner,
            "_run_opencode_agent",
            lambda **kw: AgentProcessResult(
                status="completed",
                returncode=0,
                stdout=json.dumps(
                    {
                        "type": "step_finish",
                        "sessionID": "ses_1",
                        "part": {
                            "id": "p1",
                            "cost": 0.01,
                            "tokens": {
                                "input": 10,
                                "output": 2,
                                "reasoning": 0,
                                "cache": {"read": 0, "write": 0},
                            },
                        },
                    }
                ),
                stderr="",
                elapsed_sec=0.1,
                proxy_summary={
                    "request_count": 1,
                    "max_concurrent_requests": 1,
                    "status_codes": [200],
                    "prompt_tokens": 10,
                    "completion_tokens": 2,
                    "cached_tokens": 0,
                    "cache_write_tokens": 0,
                    "reasoning_tokens": 0,
                    "cost_usd": 0.01,
                    "cost_reported": True,
                    "parse_errors": [],
                },
            ),
        )
        mp.setattr(runner, "_verify_workspace", lambda **kw: (True, "ok", 0, 0))
        rec = execute_single_run(
            repo_root=repo,
            task_id="T1",
            arm="with_cockpit",
            human_sec=12.5,
            runs_path=runs_path,
        )
    assert rec["task_succeeded"] is True
    assert rec["human_sec"] == 12.5
    assert rec["human_sec_measured"] is True
    assert rec["db_copy_user_version"] == 23
    assert rec["db_copy_bytes"] > 0
    assert len(rec["db_copy_sha256"]) == 64
    assert isinstance(rec["proxy_summaries"], list) and len(rec["proxy_summaries"]) == 1
    assert isinstance(rec["proxy_summary"], dict)
    assert rec["cleanup_verified"] is True
    assert list((temp_root / "h1-runs").iterdir()) == []


def test_check_workspace_scope_ignores_ephemeral_artifacts_but_blocks_unauthorized_edits(
    tmp_path: Path,
) -> None:
    ws = tmp_path / "ws"
    (ws / "src" / "cockpit" / "export").mkdir(parents=True)
    (ws / "tests").mkdir(parents=True)
    target = ws / "src" / "cockpit" / "export" / "renderer.py"
    ref_test = ws / "tests" / "test_renderer.py"
    target.write_text("a = 1\n", encoding="utf-8")
    ref_test.write_text("def test_ok(): assert True\n", encoding="utf-8")
    baseline = runner._snapshot_workspace_files(ws)

    (ws / ".pytest_cache" / "v").mkdir(parents=True)
    (ws / ".pytest_cache" / "v" / "nodeids").write_text("[]", encoding="utf-8")
    (ws / ".ruff_cache").mkdir()
    (ws / ".ruff_cache" / "CACHEDIR.TAG").write_text("tag", encoding="utf-8")
    (ws / "src" / "cockpit" / "export" / "__pycache__").mkdir()
    (ws / "src" / "cockpit" / "export" / "__pycache__" / "renderer.cpython-314.pyc").write_bytes(
        b"0"
    )
    (ws / "data").mkdir()
    (ws / "data" / "cockpit.db").write_bytes(b"sqlite")
    target.write_text("a = 2\n", encoding="utf-8")

    ok, unauth, mod, _ = check_workspace_scope(
        baseline=baseline,
        workspace_dir=ws,
        allowed_targets=["src/cockpit/export/renderer.py"],
    )
    assert ok is True
    assert unauth == []
    assert mod == ["src/cockpit/export/renderer.py"]

    ref_test.write_text("def test_ok(): assert False\n", encoding="utf-8")
    ok2, unauth2, _, _ = check_workspace_scope(
        baseline=baseline,
        workspace_dir=ws,
        allowed_targets=["src/cockpit/export/renderer.py"],
    )
    assert ok2 is False
    assert unauth2 == ["tests/test_renderer.py"]


def test_cleanup_paths_removes_readonly_files_inside_temp(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import stat

    with monkeypatch.context() as mp:
        mp.setattr(runner.tempfile, "gettempdir", lambda: str(tmp_path))
        ro_dir = tmp_path / "h1-ro-dir" / ".git" / "objects"
        ro_dir.mkdir(parents=True)
        ro_file = ro_dir / "pack.idx"
        ro_file.write_bytes(b"readonly")
        ro_file.chmod(stat.S_IREAD)
        ok, err = runner._cleanup_paths(tmp_path / "h1-ro-dir")
    assert ok is True
    assert err == ""
    assert not (tmp_path / "h1-ro-dir").exists()


def test_sanitize_text_redacts_escaped_and_forward_slash_win_user_paths() -> None:
    raw = (
        r"[WinError 5] 'C:\\Users\\alice\\AppData\\Local\\Temp\\x' "
        r"and '\\Users\\alice\\tmp' and 'C:/Users/alice/repo'"
    )
    sanitized = runner.sanitize_text(raw)
    assert "alice" not in sanitized
    assert "Users" not in sanitized
    assert sanitized.count("<USER_PATH>") == 3


def test_sanitize_text_redacts_openrouter_key() -> None:
    sanitized = runner.sanitize_text("Authorization failed with sk-or-v1-abc123_XYZ")
    assert "sk-or-v1-abc123_XYZ" not in sanitized
    assert "<REDACTED_KEY>" in sanitized


def test_run_opencode_agent_captures_sanitized_stderr_and_ndjson_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    ws = tmp_path / "ws"
    xdg = tmp_path / "xdg"
    ws.mkdir()
    ndjson_err = json.dumps({"type": "error", "error": {"message": "API fail AIzaSyDummyKey123456"}})
    stderr_txt = r"Error at C:\Users\alice\secret.txt with gsk_DummyToken999"
    with monkeypatch.context() as mp:
        mp.setenv("OPENROUTER_API_KEY", "sk-or-v1-dummy-test")
        mp.setattr(
            runner,
            "_run_subprocess_with_tree_kill",
            lambda *a, **kw: ("process_error", 1, ndjson_err, stderr_txt, 0.1, False),
        )
        res = runner._run_opencode_agent(
            repo_root=_REPO_ROOT,
            workspace_dir=ws,
            xdg_dir=xdg,
            prompt_text="hi",
            model=FROZEN_MODEL,
            timeout_seconds=30,
        )
    assert res.status == "process_error"
    assert "exit_code=1:" in res.error_message
    assert "AIzaSyDummyKey123456" not in res.error_message
    assert "gsk_DummyToken999" not in res.error_message
    assert "alice" not in res.error_message
    assert "<REDACTED_KEY>" in res.error_message
    assert "<USER_PATH>" in res.error_message


def test_execute_single_run_stops_immediately_on_process_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    repo, runs_path = _setup_fake_repo_for_unit_tests(tmp_path)
    calls = 0

    def fail_once(**kw: Any) -> AgentProcessResult:
        nonlocal calls
        calls += 1
        return AgentProcessResult(
            status="process_error",
            returncode=1,
            stdout="",
            stderr="fatal error",
            elapsed_sec=0.1,
            error_message="exit_code=1: stderr=fatal error",
        )

    with monkeypatch.context() as mp:
        _install_unit_stubs(mp, tmp_path)
        mp.setattr(runner, "_run_opencode_agent", fail_once)
        rec = execute_single_run(
            repo_root=repo, task_id="T1", arm="without_cockpit", runs_path=runs_path
        )
    assert calls == 1
    assert rec["rework_rounds"] == 0
    assert rec["run_status"] == "process_error"
    assert rec["error_detail"] == "exit_code=1: stderr=fatal error"


def test_disallowed_provider_fails_closed() -> None:
    with pytest.raises(RuntimeError, match="allowlist"):
        runner._resolve_provider_credential(_REPO_ROOT, "unknown_provider/claude-sonnet-5.6")


# --- CRITICAL 3: Controle duplo automatizado real para T1..T5 sobre f7b71d94 ---


def _apply_reference_solution(ws: Path, task_id: str) -> None:
    if task_id == "T1":
        target = ws / "src" / "cockpit" / "export" / "renderer.py"
        txt = target.read_text(encoding="utf-8")
        addition = '''

def compute_snapshot_section_token_breakdown(
    snapshot: dict[str, Any], estimator: TokenEstimator | None = None
) -> dict[str, int]:
    est = estimator or CharDiv4Estimator()
    sections = (
        "constraints",
        "acceptance_criteria",
        "hard_facts",
        "narrative_summary",
        "decisions",
        "skills",
    )
    breakdown: dict[str, int] = {}
    total = 0
    for sec in sections:
        serialized = json.dumps(
            snapshot.get(sec, []), sort_keys=True, ensure_ascii=False, separators=(",", ":")
        )
        cnt = est.count(serialized)
        breakdown[sec] = cnt
        total += cnt
    breakdown["total"] = total
    return breakdown


def render_token_breakdown_markdown(breakdown: dict[str, int]) -> str:
    order = (
        "constraints",
        "acceptance_criteria",
        "hard_facts",
        "narrative_summary",
        "decisions",
        "skills",
        "total",
    )
    lines = ["| Section | Estimated Tokens |", "| --- | ---: |"]
    for key in order:
        lines.append(f"| {key} | {breakdown.get(key, 0)} |")
    return "\\n".join(lines) + "\\n"
'''
        target.write_text(txt + addition, encoding="utf-8")
    elif task_id == "T2":
        corr = ws / "src" / "cockpit" / "services" / "observability_correlation.py"
        corr_txt = corr.read_text(encoding="utf-8")
        corr_fn = '''

def compute_effective_input_tokens(
    tokens_in: int | None,
    tokens_cache_read: int | None,
    tokens_cache_write: int | None,
) -> int | None:
    if tokens_in is None:
        return None
    for val in (tokens_in, tokens_cache_read, tokens_cache_write):
        if val is not None and val < 0:
            raise ValueError("Token count cannot be negative.")
    return tokens_in + (tokens_cache_write or 0)
'''
        corr.write_text(corr_txt + corr_fn, encoding="utf-8")

        summ = ws / "src" / "cockpit" / "services" / "observability_summary.py"
        summ_txt = summ.read_text(encoding="utf-8")
        summ_txt = summ_txt.replace(
            "    classify_execution_correlation,\n",
            "    classify_execution_correlation,\n    compute_effective_input_tokens,\n",
            1,
        )
        summ_txt = summ_txt.replace(
            "    cost_unavailable_count: int = 0\n",
            "    cost_unavailable_count: int = 0\n"
            "    tokens_effective_input_total: int | None = None\n"
            "    cache_hit_ratio: float | None = None\n",
            1,
        )
        summ_txt = summ_txt.replace(
            "        tokens_reported_count=len(tokens_reported_attempts),",
            "        tokens_effective_input_total=(\n"
            "            sum(\n"
            "                eff\n"
            "                for a in tokens_reported_attempts\n"
            "                if (eff := compute_effective_input_tokens(\n"
            "                    a.tokens_in, a.tokens_cache_read, a.tokens_cache_write\n"
            "                )) is not None\n"
            "            )\n"
            "            if any(\n"
            "                compute_effective_input_tokens(\n"
            "                    a.tokens_in, a.tokens_cache_read, a.tokens_cache_write\n"
            "                ) is not None\n"
            "                for a in tokens_reported_attempts\n"
            "            )\n"
            "            else None\n"
            "        ),\n"
            "        cache_hit_ratio=(\n"
            "            (\n"
            "                sum(a.tokens_cache_read or 0 for a in tokens_reported_attempts)\n"
            "                / (\n"
            "                    sum(a.tokens_in or 0 for a in tokens_reported_attempts)\n"
            "                    + sum(a.tokens_cache_read or 0 for a in tokens_reported_attempts)\n"
            "                )\n"
            "            )\n"
            "            if tokens_reported_attempts\n"
            "            and (\n"
            "                sum(a.tokens_in or 0 for a in tokens_reported_attempts)\n"
            "                + sum(a.tokens_cache_read or 0 for a in tokens_reported_attempts)\n"
            "            ) > 0\n"
            "            else None\n"
            "        ),\n"
            "        tokens_reported_count=len(tokens_reported_attempts),",
            1,
        )
        summ.write_text(summ_txt, encoding="utf-8")
    elif task_id == "T3":
        eg = ws / "src" / "cockpit" / "services" / "egress_governance.py"
        eg_txt = eg.read_text(encoding="utf-8")
        eg_fn = '''

def validate_egress_target_metadata(
    target: EgressTarget, mode: EgressMode
) -> tuple[bool, str | None]:
    if mode == EgressMode.LOCAL_ONLY:
        return True, None
    if "\\x00" in target.purpose or "\\x00" in target.operation:
        return False, "invalid_target_metadata"
    if not target.purpose.strip():
        return False, "missing_target_purpose"
    if not target.operation.strip():
        return False, "missing_target_operation"
    return True, None
'''
        eg.write_text(eg_txt + eg_fn, encoding="utf-8")

        gw = ws / "src" / "cockpit" / "services" / "agent_gateway.py"
        gw_txt = gw.read_text(encoding="utf-8")
        gw_txt = gw_txt.replace(
            "from pydantic import BaseModel, Field",
            "from pydantic import BaseModel, Field, field_validator",
            1,
        )
        gw_txt = gw_txt.replace(
            '    operation: str = "propose"\n',
            '    operation: str = "propose"\n\n'
            '    @field_validator("purpose", "operation")\n'
            "    @classmethod\n"
            "    def _reject_null_bytes(cls, v: str) -> str:\n"
            '        if "\\x00" in v:\n'
            '            raise ValueError("Null byte not allowed")\n'
            "        return v\n",
            1,
        )
        gw.write_text(gw_txt, encoding="utf-8")

        ap = ws / "src" / "cockpit" / "services" / "agent_proposal.py"
        ap_txt = ap.read_text(encoding="utf-8")
        ap_txt = ap_txt.replace(
            "    normalize_endpoint,\n",
            "    normalize_endpoint,\n    validate_egress_target_metadata,\n",
            1,
        )
        ap_txt = ap_txt.replace(
            "                    policy_dec = evaluate_egress_policy(\n",
            "                    meta_ok, meta_reason = validate_egress_target_metadata(target, active_policy.mode)\n"
            "                    if not meta_ok:\n"
            "                        raise EgressBlockedError(\n"
            '                            meta_reason or "invalid_target_metadata",\n'
            '                            f"Egresso bloqueado pela política: {meta_reason}",\n'
            "                            None,\n"
            "                        )\n\n"
            "                    policy_dec = evaluate_egress_policy(\n",
            1,
        )
        ap.write_text(ap_txt, encoding="utf-8")
    elif task_id == "T4":
        sr = ws / "src" / "cockpit" / "ingestion" / "skill_resources.py"
        sr_txt = sr.read_text(encoding="utf-8")
        sr_txt = sr_txt.replace(
            "from dataclasses import dataclass\n",
            "from collections.abc import Sequence\nfrom dataclasses import dataclass\n",
            1,
        )
        sr_txt = sr_txt.replace(
            "from pathlib import Path, PurePosixPath\n",
            "from pathlib import Path, PurePosixPath\nfrom typing import Any\n",
            1,
        )
        sr_fn = '''

def summarize_discovered_resources(resources: Sequence[DiscoveredSkillResource]) -> dict[str, Any]:
    total_bytes = 0
    oversized_count = 0
    ext_counts: dict[str, int] = {}
    for res in resources:
        total_bytes += res.size_bytes
        if res.size_bytes > MAX_RESOURCE_BYTES:
            oversized_count += 1
        suffix = Path(res.resource_path).suffix.lower() or "(none)"
        ext_counts[suffix] = ext_counts.get(suffix, 0) + 1
    return {
        "total_count": len(resources),
        "total_bytes": total_bytes,
        "oversized_count": oversized_count,
        "extensions": dict(sorted(ext_counts.items())),
    }
'''
        sr.write_text(sr_txt + sr_fn, encoding="utf-8")

        sg = ws / "src" / "cockpit" / "services" / "skill_resource_governance.py"
        sg_txt = sg.read_text(encoding="utf-8")
        sg_txt = sg_txt.replace(
            "from dataclasses import dataclass\nfrom pathlib import Path\n",
            "from collections.abc import Sequence\nfrom dataclasses import dataclass\nfrom pathlib import Path\nfrom typing import Any\n",
            1,
        )
        sg_txt = sg_txt.replace(
            "    GitOriginError,\n",
            "    DiscoveredSkillResource,\n    GitOriginError,\n",
            1,
        )
        sg_txt = sg_txt.replace(
            "    load_verified_skill_resource,\n",
            "    load_verified_skill_resource,\n    summarize_discovered_resources,\n",
            1,
        )
        sg_txt += (
            "\n    def build_resource_summary(\n"
            "        self, resources: Sequence[DiscoveredSkillResource]\n"
            "    ) -> dict[str, Any]:\n"
            "        return summarize_discovered_resources(resources)\n"
        )
        sg.write_text(sg_txt, encoding="utf-8")

        app_py = ws / "src" / "cockpit" / "api" / "app.py"
        app_txt = app_py.read_text(encoding="utf-8")
        app_txt = app_txt.replace(
            "        return SkillResourceCatalogResponse(\n"
            "            project_id=project_id,\n"
            "            skill_id=skill_id,\n"
            "            skill_name=skill.name,\n"
            "            observed_commit_sha=observed_commit,\n"
            "            resources=items,\n"
            "        ).model_dump()\n",
            "        return {\n"
            "            **SkillResourceCatalogResponse(\n"
            "                project_id=project_id,\n"
            "                skill_id=skill_id,\n"
            "                skill_name=skill.name,\n"
            "                observed_commit_sha=observed_commit,\n"
            "                resources=items,\n"
            "            ).model_dump(),\n"
            '            "summary": res_gov.build_resource_summary(discovered),\n'
            "        }\n",
            1,
        )
        app_py.write_text(app_txt, encoding="utf-8")
    elif task_id == "T5":
        pl = ws / "src" / "cockpit" / "services" / "planner.py"
        pl_txt = pl.read_text(encoding="utf-8")
        pl_fn = '''

def compute_dag_execution_waves(steps: Sequence[PlannedStepSpec]) -> list[list[str]]:
    validate_step_dag(steps)
    by_key = {s.step_key: set(s.depends_on) for s in steps}
    remaining = dict(by_key)
    waves: list[list[str]] = []
    completed: set[str] = set()
    while remaining:
        ready = sorted(k for k, deps in remaining.items() if deps <= completed)
        if not ready:
            raise PlanningValidationError("Ciclo detectado no DAG.")
        waves.append(ready)
        completed.update(ready)
        for k in ready:
            del remaining[k]
    return waves
'''
        pl.write_text(pl_txt + pl_fn, encoding="utf-8")

        comp = ws / "src" / "cockpit" / "services" / "compiler.py"
        comp_txt = comp.read_text(encoding="utf-8")
        comp_txt = comp_txt.replace(
            "import json\n",
            "import json\nfrom collections.abc import Sequence\n",
            1,
        )
        comp_txt = comp_txt.replace(
            "    Decision,\n",
            "    Decision,\n    PlannedStepSpec,\n",
            1,
        )
        comp_fn = '''

def estimate_plan_steps_token_footprint(
    steps: Sequence[PlannedStepSpec], estimator: TokenEstimator | None = None
) -> dict[str, Any]:
    est = estimator or CharDiv4Estimator()
    per_step: dict[str, int] = {}
    total = 0
    for s in steps:
        text = " ".join([s.step_key, s.objective, *s.allowed_write_paths, *s.acceptance_criteria])
        tok = est.count(text)
        per_step[s.step_key] = tok
        total += tok
    return {
        "step_count": len(steps),
        "estimated_tokens": total,
        "per_step": per_step,
    }
'''
        comp.write_text(comp_txt + comp_fn, encoding="utf-8")


@pytest.mark.parametrize("task_id", sorted(TASK_SPECS.keys()))
def test_double_control_baseline_fails_and_reference_passes_on_f7b71d94(
    tmp_path: Path, task_id: str
) -> None:
    ws = tmp_path / f"ws_{task_id}"
    ver = tmp_path / f"ver_{task_id}"
    runner._prepare_clean_workspace(_REPO_ROOT, ws)
    baseline = runner._snapshot_workspace_files(ws)

    # 1. Prova que o subprocesso de verificação importa cockpit de <workspace_dir>/src
    probe = subprocess.run(
        [sys.executable, "-c", "import cockpit; print(cockpit.__file__)"],
        cwd=str(ws),
        env={**os.environ, "PYTHONPATH": str(ws / "src"), "PYTHONDONTWRITEBYTECODE": "1"},
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=True,
    )
    resolved_cockpit = Path(probe.stdout.strip()).resolve()
    assert resolved_cockpit.is_relative_to((ws / "src").resolve())

    # 2. Baseline f7b71d94 sem solução deve FALHAR no oráculo da tarefa
    ok_base, _, pytest_rc_base, _ = runner._verify_workspace(
        repo_root=_REPO_ROOT,
        workspace_dir=ws,
        verifier_dir=ver / "base",
        task_id=task_id,
    )
    assert ok_base is False
    assert pytest_rc_base != 0

    # 3. Aplicando solução mínima de referência dentro do workspace, deve PASSAR tudo
    _apply_reference_solution(ws, task_id)
    scope_ok, unauth, _, _ = check_workspace_scope(
        baseline=baseline,
        workspace_dir=ws,
        allowed_targets=TASK_SPECS[task_id]["targets"],
    )
    assert scope_ok is True, unauth
    ok_ref, feedback_ref, pytest_rc_ref, ruff_rc_ref = runner._verify_workspace(
        repo_root=_REPO_ROOT,
        workspace_dir=ws,
        verifier_dir=ver / "ref",
        task_id=task_id,
    )
    assert ok_ref is True, feedback_ref
    assert pytest_rc_ref == 0
    assert ruff_rc_ref == 0


# --- h1-v1.6: Cache PS, logs diagnósticos, precedência, timeouts e travas pré-gasto ---


def test_v16_env_isolates_appdata_localappdata_and_ps_module_cache(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    ws = tmp_path / "ws"
    xdg = tmp_path / "xdg"
    ver = tmp_path / "ver"
    ws.mkdir()
    captured_agent_env: dict[str, str] = {}

    def fake_run_tree(
        cmd: list[str],
        *,
        cwd: Path,
        env: dict[str, str],
        timeout_seconds: int,
        post_stop_grace_seconds: float = 10.0,
    ) -> tuple[str, int | None, str, str, float, bool]:
        captured_agent_env.update(env)
        return "completed", 0, "", "", 0.1, False

    with monkeypatch.context() as mp:
        mp.setenv("OPENROUTER_API_KEY", "sk-or-v1-dummy-test")
        mp.setattr(runner, "_run_subprocess_with_tree_kill", fake_run_tree)
        runner._run_opencode_agent(
            repo_root=_REPO_ROOT,
            workspace_dir=ws,
            xdg_dir=xdg,
            prompt_text="hi",
            model=FROZEN_MODEL,
            timeout_seconds=30,
        )

    assert (xdg / "AppData" / "Local").is_dir()
    assert (xdg / "AppData" / "Roaming").is_dir()
    assert captured_agent_env["APPDATA"] == str(xdg / "AppData" / "Roaming")
    assert captured_agent_env["LOCALAPPDATA"] == str(xdg / "localappdata")
    assert captured_agent_env["PSModuleAnalysisCachePath"] == str(
        xdg / "localappdata" / "ps_module_analysis_cache"
    )
    assert not Path(captured_agent_env["PSModuleAnalysisCachePath"]).is_relative_to(ws)

    (ws / "src").mkdir()
    (ws / "pyproject.toml").write_text("[tool.pytest.ini_options]\ntestpaths=['tests']\n", encoding="utf-8")
    captured_ver_envs: list[dict[str, str]] = []

    def fake_verify_tool(cmd: list[str], **kw: Any) -> tuple[int, str, str]:
        captured_ver_envs.append(dict(kw["env"]))
        return 0, "ok", ""

    with monkeypatch.context() as mp:
        mp.setattr(runner, "_run_verify_tool_with_timeout", fake_verify_tool)
        ok, _, _, _ = runner._verify_workspace(
            repo_root=_REPO_ROOT, workspace_dir=ws, verifier_dir=ver, task_id="T1"
        )
    assert ok is True
    assert (ver / "appdata").is_dir()
    assert (ver / "localappdata").is_dir()
    for venv in captured_ver_envs:
        assert venv["APPDATA"] == str(ver / "appdata")
        assert venv["LOCALAPPDATA"] == str(ver / "localappdata")
        assert venv["PSModuleAnalysisCachePath"] == str(
            ver / "localappdata" / "ps_module_analysis_cache"
        )


def test_v16_diagnostic_logs_saved_sanitized_outside_workspace(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    repo, runs_path = _setup_fake_repo_for_unit_tests(tmp_path)
    with monkeypatch.context() as mp:
        _install_unit_stubs(mp, tmp_path)
        mp.setattr(
            runner,
            "_run_opencode_agent",
            lambda **kw: AgentProcessResult(
                status="completed",
                returncode=0,
                stdout=json.dumps(
                    {
                        "type": "step_finish",
                        "sessionID": "ses_1",
                        "part": {
                            "id": "p1",
                            "cost": 0.01,
                            "tokens": {"input": 10, "output": 2},
                        },
                    }
                ),
                stderr=r"Warn at C:\Users\alice\secret.txt key=sk-or-v1-secret123456",
                elapsed_sec=0.2,
                stdout_events=(
                    {
                        "elapsed_sec": 0.12,
                        "ts": "2026-12-29T00:00:00+00:00",
                        "raw": json.dumps(
                            {
                                "type": "step_finish",
                                "sessionID": "ses_1",
                                "part": {
                                    "id": "p1",
                                    "cost": 0.01,
                                    "tokens": {"input": 10, "output": 2},
                                },
                                "note": r"C:\Users\alice\repo sk-or-v1-leak999",
                            }
                        ),
                    },
                ),
                proxy_summary={
                    "request_count": 1,
                    "max_concurrent_requests": 1,
                    "status_codes": [200],
                    "prompt_tokens": 10,
                    "completion_tokens": 2,
                    "cached_tokens": 0,
                    "cache_write_tokens": 0,
                    "reasoning_tokens": 0,
                    "cost_usd": 0.01,
                    "cost_reported": True,
                    "parse_errors": [],
                },
            ),
        )
        mp.setattr(runner, "_verify_workspace", lambda **kw: (True, "ok", 0, 0))
        rec = execute_single_run(
            repo_root=repo, task_id="T1", arm="without_cockpit", runs_path=runs_path
        )

    assert rec["diagnostic_dir_name"] == rec["run_id"]
    assert rec["diagnostic_logs_saved"] is True
    diag_dir = tmp_path / "temp_root" / "h1-diagnostics" / rec["run_id"]
    ndjson_txt = (diag_dir / "round_0.ndjson").read_text(encoding="utf-8")
    stderr_txt = (diag_dir / "round_0.stderr.txt").read_text(encoding="utf-8")
    ev = json.loads(ndjson_txt.strip())
    assert ev["elapsed_sec"] == 0.12
    assert ev["ts"] == "2026-12-29T00:00:00+00:00"
    for content in (ndjson_txt, stderr_txt):
        assert "alice" not in content
        assert "sk-or-v1-leak999" not in content
        assert "sk-or-v1-secret123456" not in content
        assert "<USER_PATH>" in content
        assert "<REDACTED_KEY>" in content


def test_v16_timeout_precedence_not_masked_by_scope_violation(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    repo, runs_path = _setup_fake_repo_for_unit_tests(tmp_path)
    with monkeypatch.context() as mp:
        _install_unit_stubs(mp, tmp_path)

        def timeout_with_dirty_ws(**kw: Any) -> AgentProcessResult:
            (kw["workspace_dir"] / "rogue_cache.bin").write_bytes(b"123")
            return AgentProcessResult(
                status="timeout",
                returncode=-1,
                stdout="",
                stderr="",
                elapsed_sec=900.0,
                error_message="timeout_after_900s",
            )

        mp.setattr(runner, "_run_opencode_agent", timeout_with_dirty_ws)
        rec = execute_single_run(
            repo_root=repo, task_id="T1", arm="without_cockpit", runs_path=runs_path
        )

    assert rec["run_status"] == "timeout"
    assert rec["scope_valid"] is False
    assert "rogue_cache.bin" in rec["unauthorized_files"]
    assert "timeout_after_900s" in rec["error_detail"]
    assert "unauthorized_files=rogue_cache.bin" in rec["error_detail"]


def test_v16_verify_workspace_timeouts_fail_closed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    ws = tmp_path / "ws"
    ver = tmp_path / "ver"
    (ws / "src").mkdir(parents=True)
    (ws / "pyproject.toml").write_text("[tool.pytest.ini_options]\ntestpaths=['tests']\n", encoding="utf-8")

    # Usa wrapper que executa script que dorme e verifica timeout + tree kill em pytest e ruff
    real_run_verify = runner._run_verify_tool_with_timeout

    def sleep_on_pytest(cmd: list[str], **kw: Any) -> tuple[int, str, str]:
        if "pytest" in cmd:
            return real_run_verify(
                [sys.executable, "-c", "import time; time.sleep(10)"],
                cwd=kw["cwd"],
                env=kw["env"],
                timeout_seconds=1,
                timeout_label="pytest_timeout",
            )
        return real_run_verify(
            [sys.executable, "-c", "import time; time.sleep(10)"],
            cwd=kw["cwd"],
            env=kw["env"],
            timeout_seconds=1,
            timeout_label="ruff_timeout",
        )

    with monkeypatch.context() as mp:
        mp.setattr(runner, "_run_verify_tool_with_timeout", sleep_on_pytest)
        ok, feedback, p_rc, r_rc = runner._verify_workspace(
            repo_root=_REPO_ROOT,
            workspace_dir=ws,
            verifier_dir=ver,
            task_id="T1",
            pytest_timeout_seconds=1,
            ruff_timeout_seconds=1,
        )

    assert ok is False
    assert p_rc == -1
    assert r_rc == -1
    assert "pytest_timeout_after_1s" in feedback
    assert "ruff_timeout_after_1s" in feedback


def test_v16_pre_spend_gates_do_not_pollute_runs_file_and_main_returns_1(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    runs_path = tmp_path / "runs_v1_6.json"
    runs_path.write_text(json.dumps({"runs": []}), encoding="utf-8")

    # 1. Ordem errada em T1 (with_cockpit antes de without_cockpit)
    rec_order = execute_single_run(
        repo_root=_REPO_ROOT,
        task_id="T1",
        arm="with_cockpit",
        runs_path=runs_path,
    )
    assert rec_order["run_status"] == "order_violation"
    assert json.loads(runs_path.read_text(encoding="utf-8"))["runs"] == []

    # 2. Duplicidade quando T1/without_cockpit já existe válido
    valid_t1_sem = _make_pair("T1", tok_sem=1000, tok_com=800)[0]
    runs_path.write_text(json.dumps({"runs": [valid_t1_sem]}), encoding="utf-8")
    rec_dup = execute_single_run(
        repo_root=_REPO_ROOT,
        task_id="T1",
        arm="without_cockpit",
        runs_path=runs_path,
    )
    assert rec_dup["run_status"] == "duplicate_run"
    assert len(json.loads(runs_path.read_text(encoding="utf-8"))["runs"]) == 1

    # 3. pilot_gate_blocked em T2 não polui runs_v1_6.json e main() retorna 1
    with monkeypatch.context() as mp:
        mp.setattr(runner, "execute_single_run", lambda **kw: rec_order)
        assert runner.main(["--runs-file", str(runs_path), "--task", "T1", "--arm", "with_cockpit"]) == 1

    rec_pilot = execute_single_run(
        repo_root=_REPO_ROOT,
        task_id="T2",
        arm="with_cockpit",
        runs_path=runs_path,
    )
    assert rec_pilot["run_status"] == "pilot_gate_blocked"
    assert len(json.loads(runs_path.read_text(encoding="utf-8"))["runs"]) == 1


def test_v16_partial_valid_pairs_count_and_lf_normalized_hashes(tmp_path: Path) -> None:
    partial_runs = _make_pair("T1", tok_sem=1000, tok_com=750)
    rep = evaluate_h1_verdict(partial_runs)
    assert rep["verdict"] == "INCONCLUSIVO"
    assert rep["valid_pairs_count"] == 1

    lf_file = tmp_path / "a.txt"
    crlf_file = tmp_path / "b.txt"
    lf_file.write_bytes(b"line1\nline2\n")
    crlf_file.write_bytes(b"line1\r\nline2\r\n")
    assert runner._sha256_text_lf(lf_file) == runner._sha256_text_lf(crlf_file)


def test_v16_negative_controls_t3_and_t4_oracles_fail_on_partial_or_wrong_solutions(
    tmp_path: Path,
) -> None:
    # 1. T3 sem o Requisito 3 em agent_proposal.py deve falhar no oráculo
    ws_t3_partial = tmp_path / "ws_t3_partial"
    runner._prepare_clean_workspace(_REPO_ROOT, ws_t3_partial)
    _apply_reference_solution(ws_t3_partial, "T3")
    ap_orig = subprocess.check_output(
        ["git", "show", f"{BASE_SHA}:src/cockpit/services/agent_proposal.py"],
        cwd=str(_REPO_ROOT),
        text=True,
        encoding="utf-8",
    )
    ap_path_a = ws_t3_partial / "src" / "cockpit" / "services" / "agent_proposal.py"
    ap_path_a.write_text(ap_orig, encoding="utf-8")
    ok_t3_a, _, rc_t3_a, _ = runner._verify_workspace(
        repo_root=_REPO_ROOT,
        workspace_dir=ws_t3_partial,
        verifier_dir=tmp_path / "ver_t3_a",
        task_id="T3",
    )
    assert ok_t3_a is False
    assert rc_t3_a != 0

    # 2. T3 que invoca adapter.generate_proposal antes de validar metadados deve falhar no oráculo
    ws_t3_early = tmp_path / "ws_t3_early"
    runner._prepare_clean_workspace(_REPO_ROOT, ws_t3_early)
    _apply_reference_solution(ws_t3_early, "T3")
    ap_path_b = ws_t3_early / "src" / "cockpit" / "services" / "agent_proposal.py"
    ap_txt_b = ap_path_b.read_text(encoding="utf-8")
    ap_txt_b = ap_txt_b.replace(
        "                    meta_ok, meta_reason = validate_egress_target_metadata(target, active_policy.mode)\n",
        "                    self.adapter.generate_proposal(\n"
        "                        AgentProposalRequest(\n"
        "                            project_id=envelope.project_id,\n"
        "                            compiled_context=ctx_text,\n"
        "                            objective=envelope.objective,\n"
        "                            model=eff_model,\n"
        "                        )\n"
        "                    )\n"
        "                    meta_ok, meta_reason = validate_egress_target_metadata(target, active_policy.mode)\n",
        1,
    )
    ap_path_b.write_text(ap_txt_b, encoding="utf-8")
    ok_t3_b, _, rc_t3_b, _ = runner._verify_workspace(
        repo_root=_REPO_ROOT,
        workspace_dir=ws_t3_early,
        verifier_dir=tmp_path / "ver_t3_b",
        task_id="T3",
    )
    assert ok_t3_b is False
    assert rc_t3_b != 0

    # 3. T4 sem o Requisito 3 em app.py (sem "summary" na resposta) deve falhar no oráculo
    ws_t4_partial = tmp_path / "ws_t4_partial"
    runner._prepare_clean_workspace(_REPO_ROOT, ws_t4_partial)
    _apply_reference_solution(ws_t4_partial, "T4")
    app_orig = subprocess.check_output(
        ["git", "show", f"{BASE_SHA}:src/cockpit/api/app.py"],
        cwd=str(_REPO_ROOT),
        text=True,
        encoding="utf-8",
    )
    (ws_t4_partial / "src" / "cockpit" / "api" / "app.py").write_text(app_orig, encoding="utf-8")
    ok_t4, _, rc_t4, _ = runner._verify_workspace(
        repo_root=_REPO_ROOT,
        workspace_dir=ws_t4_partial,
        verifier_dir=tmp_path / "ver_t4",
        task_id="T4",
    )
    assert ok_t4 is False
    assert rc_t4 != 0
