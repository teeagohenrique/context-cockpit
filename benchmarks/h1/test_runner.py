from __future__ import annotations

import json
import sqlite3
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import runner  # noqa: E402
from runner import (  # noqa: E402
    AgentProcessResult,
    check_workspace_scope,
    evaluate_h1_verdict,
    execute_single_run,
    parse_multistep_ndjson,
)


def _make_pair(
    task_id: str,
    tok_sem: int,
    tok_com: int,
    rew_sem: int = 0,
    rew_com: int = 0,
    ok_sem: bool = True,
    ok_com: bool = True,
) -> list[dict[str, Any]]:
    return [
        {
            "task_id": task_id,
            "arm": "without_cockpit",
            "task_succeeded": ok_sem,
            "actual_tokens": tok_sem,
            "rework_rounds": rew_sem,
            "tokens_source": "PROVIDER_REPORTED",
            "scope_valid": True,
            "run_status": "completed",
        },
        {
            "task_id": task_id,
            "arm": "with_cockpit",
            "task_succeeded": ok_com,
            "actual_tokens": tok_com,
            "rework_rounds": rew_com,
            "tokens_source": "PROVIDER_REPORTED",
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
            )
        )
    return runs


# --- A & F: Avaliação estatística pareada e critérios de veredito ---


def test_verdict_complete_valid_pairs_ganho_tokens_gte_20pct() -> None:
    report = evaluate_h1_verdict(_make_full_runs(tok_sem=1000, tok_com=800, rew_sem=1, rew_com=1))
    assert report["verdict"] == "GANHO_REAL_COMPROVADO"
    assert report["valid_pairs_count"] == 5
    assert report["token_reduction_pct"] == 20.0
    assert report["median_paired_token_diff"] == 200.0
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
    # Reduz tokens em 30%, mas piora rework de 0 para 1
    report = evaluate_h1_verdict(_make_full_runs(tok_sem=1000, tok_com=700, rew_sem=0, rew_com=1))
    assert report["verdict"] == "INCONCLUSIVO"


def test_verdict_falha_honesta_when_success_differs_worse_with_cockpit() -> None:
    runs = _make_full_runs(tok_sem=1000, tok_com=600)
    runs[1]["task_succeeded"] = False
    report = evaluate_h1_verdict(runs)
    assert report["verdict"] == "FALHA_HONESTA"


def test_verdict_rejects_missing_pair_and_duplicate_arm() -> None:
    runs_missing = _make_full_runs()[:-1]
    assert evaluate_h1_verdict(runs_missing)["verdict"] == "INCONCLUSIVO"

    runs_dup = _make_full_runs()
    runs_dup[-1] = dict(runs_dup[0])  # Duplica (T1, without_cockpit) e omite (T5, with_cockpit)
    assert evaluate_h1_verdict(runs_dup)["verdict"] == "INCONCLUSIVO"


def test_verdict_rejects_duplicate_or_invalid_task_id() -> None:
    runs = _make_full_runs()
    runs[-1]["task_id"] = "T1"
    assert evaluate_h1_verdict(runs)["verdict"] == "INCONCLUSIVO"

    runs2 = _make_full_runs()
    runs2[-1]["task_id"] = "T99"
    assert evaluate_h1_verdict(runs2)["verdict"] == "INCONCLUSIVO"


def test_verdict_rejects_missing_or_bool_actual_tokens_and_rework_rounds() -> None:
    for field in ("actual_tokens", "rework_rounds"):
        runs_none = _make_full_runs()
        runs_none[0][field] = None
        assert evaluate_h1_verdict(runs_none)["verdict"] == "INCONCLUSIVO"

        runs_bool = _make_full_runs()
        runs_bool[0][field] = True
        assert evaluate_h1_verdict(runs_bool)["verdict"] == "INCONCLUSIVO"


def test_verdict_rejects_scope_violation_or_unavailable_telemetry() -> None:
    runs_scope = _make_full_runs()
    runs_scope[0]["scope_valid"] = False
    assert evaluate_h1_verdict(runs_scope)["verdict"] == "INCONCLUSIVO"

    runs_tel = _make_full_runs()
    runs_tel[0]["tokens_source"] = "UNAVAILABLE"
    assert evaluate_h1_verdict(runs_tel)["verdict"] == "INCONCLUSIVO"


# --- B: Parser NDJSON e integridade da telemetria ---


def test_parse_multistep_ndjson_sums_steps_and_distinguishes_zero_vs_unreported() -> None:
    ndjson = "\n".join(
        [
            json.dumps({"type": "step_start", "part": {}}),
            json.dumps(
                {
                    "type": "step_finish",
                    "part": {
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
            json.dumps(
                {
                    "type": "step_finish",
                    "part": {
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


def test_parse_multistep_ndjson_unreported_optional_fields_not_faked_as_zero() -> None:
    ndjson = json.dumps(
        {
            "type": "step_finish",
            "part": {"tokens": {"input": 40, "output": 10}},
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

    neg = json.dumps({"type": "step_finish", "part": {"tokens": {"input": -1, "output": 5}}})
    assert parse_multistep_ndjson(neg).tokens_source == "UNAVAILABLE"

    bool_tok = json.dumps({"type": "step_finish", "part": {"tokens": {"input": True, "output": 5}}})
    assert parse_multistep_ndjson(bool_tok).tokens_source == "UNAVAILABLE"

    bad_cost = json.dumps(
        {"type": "step_finish", "part": {"cost": -0.1, "tokens": {"input": 5, "output": 5}}}
    )
    bad_cost_res = parse_multistep_ndjson(bad_cost)
    assert bad_cost_res.cost_source == "UNAVAILABLE"
    assert bad_cost_res.cost_usd is None

    bool_cost = json.dumps(
        {"type": "step_finish", "part": {"cost": True, "tokens": {"input": 5, "output": 5}}}
    )
    bool_cost_res = parse_multistep_ndjson(bool_cost)
    assert bool_cost_res.cost_source == "UNAVAILABLE"
    assert bool_cost_res.cost_usd is None


# --- C, D, E: Processo, Escopo, Timeout, Interrupção, SQLite copy e Limpeza ---


def _setup_fake_repo(tmp_path: Path) -> tuple[Path, Path]:
    repo = tmp_path / "repo"
    (repo / "src" / "cockpit" / "export").mkdir(parents=True)
    (repo / "tests").mkdir(parents=True)
    (repo / "benchmarks" / "h1" / "tasks" / "T1").mkdir(parents=True)
    (repo / "data").mkdir(parents=True)

    (repo / "src" / "cockpit" / "export" / "renderer.py").write_text("x = 1\n", encoding="utf-8")
    (repo / "tests" / "test_renderer.py").write_text("def test_ok(): assert True\n", encoding="utf-8")
    (repo / "benchmarks" / "h1" / "tasks" / "T1" / "prompt.md").write_text("prompt", encoding="utf-8")
    (repo / "benchmarks" / "h1" / "tasks" / "T1" / "test_oracle.py").write_text(
        "def test_oracle(): assert True\n", encoding="utf-8"
    )
    runs_path = repo / "benchmarks" / "h1" / "runs.json"
    runs_path.write_text(json.dumps({"runs": []}), encoding="utf-8")

    db_path = repo / "data" / "cockpit.db"
    conn = sqlite3.connect(db_path)
    conn.execute("PRAGMA user_version = 21")
    conn.execute("CREATE TABLE t (id INTEGER)")
    conn.commit()
    conn.close()
    return repo, runs_path


def _install_common_stubs(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, repo: Path) -> Path:
    temp_root = tmp_path / "temp_root"
    temp_root.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(runner.tempfile, "gettempdir", lambda: str(temp_root))

    def fake_prepare(repo_root: Path, dest_dir: Path) -> None:
        if dest_dir.exists():
            import shutil

            shutil.rmtree(dest_dir)
        import shutil

        shutil.copytree(repo_root, dest_dir)

    monkeypatch.setattr(runner, "_prepare_clean_workspace", fake_prepare)
    return temp_root


def test_nonzero_opencode_exit_cannot_succeed_even_if_tests_pass(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    repo, runs_path = _setup_fake_repo(tmp_path)
    temp_root = _install_common_stubs(monkeypatch, tmp_path, repo)

    monkeypatch.setattr(
        runner,
        "_run_opencode_agent",
        lambda **kw: AgentProcessResult(
            status="process_error",
            returncode=1,
            stdout=json.dumps(
                {"type": "step_finish", "part": {"cost": 0.01, "tokens": {"input": 10, "output": 2}}}
            ),
            stderr="boom",
            elapsed_sec=0.1,
            error_message="exit_code=1",
        ),
    )
    monkeypatch.setattr(runner, "_verify_workspace", lambda **kw: (True, "ok", 0, 0))

    rec = execute_single_run(repo_root=repo, task_id="T1", arm="without_cockpit", runs_path=runs_path)
    assert rec["task_succeeded"] is False
    assert rec["run_status"] == "process_error"
    assert rec["human_sec"] is None
    assert rec["human_sec_measured"] is False
    assert rec["cleanup_verified"] is True
    assert list((temp_root / "h1-runs").iterdir()) == []


def test_timeout_persists_record_and_cleans_temp(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    repo, runs_path = _setup_fake_repo(tmp_path)
    temp_root = _install_common_stubs(monkeypatch, tmp_path, repo)

    def fake_timeout(**kw: Any) -> AgentProcessResult:
        raise subprocess.TimeoutExpired(cmd=["opencode"], timeout=5)

    # _run_opencode_agent catches TimeoutExpired internally, so test _run_opencode_agent directly too:
    monkeypatch.setattr(runner.subprocess, "run", lambda *a, **kw: (_ for _ in ()).throw(subprocess.TimeoutExpired(cmd=["opencode"], timeout=5)))
    monkeypatch.setattr(runner, "_resolve_provider_credential", lambda m: ("OPENROUTER_API_KEY", "fake"))
    rec = execute_single_run(repo_root=repo, task_id="T1", arm="without_cockpit", timeout_seconds=5, runs_path=runs_path)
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
    repo, runs_path = _setup_fake_repo(tmp_path)
    _install_common_stubs(monkeypatch, tmp_path, repo)

    def rogue_agent(**kw: Any) -> AgentProcessResult:
        ws = kw["workspace_dir"]
        (ws / "tests" / "test_renderer.py").write_text("def test_ok(): assert True # hacked\n", encoding="utf-8")
        (ws / "extra_file.txt").write_text("sneaky", encoding="utf-8")
        return AgentProcessResult(
            status="completed",
            returncode=0,
            stdout=json.dumps(
                {"type": "step_finish", "part": {"cost": 0.01, "tokens": {"input": 10, "output": 2}}}
            ),
            stderr="",
            elapsed_sec=0.1,
        )

    monkeypatch.setattr(runner, "_run_opencode_agent", rogue_agent)
    monkeypatch.setattr(runner, "_verify_workspace", lambda **kw: (True, "ok", 0, 0))

    rec = execute_single_run(repo_root=repo, task_id="T1", arm="without_cockpit", runs_path=runs_path)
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
    repo, runs_path = _setup_fake_repo(tmp_path)
    temp_root = _install_common_stubs(monkeypatch, tmp_path, repo)

    def interrupt_agent(**kw: Any) -> AgentProcessResult:
        raise KeyboardInterrupt()

    monkeypatch.setattr(runner, "_run_opencode_agent", interrupt_agent)

    with pytest.raises(KeyboardInterrupt):
        execute_single_run(repo_root=repo, task_id="T1", arm="without_cockpit", runs_path=runs_path)

    persisted = json.loads(runs_path.read_text(encoding="utf-8"))["runs"]
    assert len(persisted) == 1
    assert persisted[0]["run_status"] == "interrupted"
    assert persisted[0]["task_succeeded"] is False
    assert persisted[0]["cleanup_verified"] is True
    assert list((temp_root / "h1-runs").iterdir()) == []


def test_with_cockpit_records_sqlite_copy_integrity_and_cleans_up(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    repo, runs_path = _setup_fake_repo(tmp_path)
    temp_root = _install_common_stubs(monkeypatch, tmp_path, repo)

    def fake_compile(*, repo_root: Path, workspace_dir: Path, db_copy: Path, project_id: str) -> tuple[str, float, dict[str, Any]]:
        import shutil

        shutil.copy2(repo_root / "data" / "cockpit.db", db_copy)
        return "CTX", 0.05, {
            "db_copy_sha256": runner._sha256_file(db_copy),
            "db_copy_bytes": db_copy.stat().st_size,
            "db_copy_user_version": 21,
        }

    monkeypatch.setattr(runner, "_compile_cockpit_context", fake_compile)
    monkeypatch.setattr(
        runner,
        "_run_opencode_agent",
        lambda **kw: AgentProcessResult(
            status="completed",
            returncode=0,
            stdout=json.dumps(
                {"type": "step_finish", "part": {"cost": 0.01, "tokens": {"input": 10, "output": 2}}}
            ),
            stderr="",
            elapsed_sec=0.1,
        ),
    )
    monkeypatch.setattr(runner, "_verify_workspace", lambda **kw: (True, "ok", 0, 0))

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
    assert rec["db_copy_user_version"] == 21
    assert rec["db_copy_bytes"] > 0
    assert len(rec["db_copy_sha256"]) == 64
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

    # Artefatos efêmeros não rastreados devem ser ignorados
    (ws / ".pytest_cache" / "v").mkdir(parents=True)
    (ws / ".pytest_cache" / "v" / "nodeids").write_text("[]", encoding="utf-8")
    (ws / ".ruff_cache").mkdir()
    (ws / ".ruff_cache" / "CACHEDIR.TAG").write_text("tag", encoding="utf-8")
    (ws / "src" / "cockpit" / "export" / "__pycache__").mkdir()
    (ws / "src" / "cockpit" / "export" / "__pycache__" / "renderer.cpython-314.pyc").write_bytes(b"0")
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

    # Edição em arquivo fora do escopo continua bloqueada como scope_violation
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

    monkeypatch.setattr(runner.tempfile, "gettempdir", lambda: str(tmp_path))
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


def test_run_opencode_agent_passes_prompt_via_file_and_double_dash(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    ws = tmp_path / "ws"
    xdg = tmp_path / "xdg"
    ws.mkdir()
    captured: dict[str, Any] = {}

    def fake_run(cmd: list[str], **kw: Any) -> subprocess.CompletedProcess[str]:
        captured["cmd"] = cmd
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(runner.subprocess, "run", fake_run)
    monkeypatch.setattr(runner, "_resolve_provider_credential", lambda m: ("OPENROUTER_API_KEY", "fake"))
    long_prompt = "X" * 5000
    res = runner._run_opencode_agent(
        workspace_dir=ws,
        xdg_dir=xdg,
        prompt_text=long_prompt,
        model="google/gemini-3.5-flash-lite",
        timeout_seconds=30,
        round_idx=1,
    )
    assert res.status == "completed"
    cmd = captured["cmd"]
    assert "--file" in cmd
    assert "--" in cmd
    file_arg = Path(cmd[cmd.index("--file") + 1])
    assert file_arg.parent == xdg
    assert file_arg.name == "prompt_round_1.md"
    assert file_arg.read_text(encoding="utf-8") == long_prompt
    assert long_prompt not in " ".join(cmd)


def test_run_opencode_agent_captures_sanitized_stderr_and_ndjson_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    ws = tmp_path / "ws"
    xdg = tmp_path / "xdg"
    ws.mkdir()
    ndjson_err = json.dumps({"type": "error", "error": {"message": "API fail AIzaSyDummyKey123456"}})
    stderr_txt = r"Error at C:\Users\alice\secret.txt with gsk_DummyToken999"

    monkeypatch.setattr(
        runner.subprocess,
        "run",
        lambda cmd, **kw: subprocess.CompletedProcess(cmd, 1, stdout=ndjson_err, stderr=stderr_txt),
    )
    monkeypatch.setattr(runner, "_resolve_provider_credential", lambda m: ("OPENROUTER_API_KEY", "fake"))
    res = runner._run_opencode_agent(
        workspace_dir=ws,
        xdg_dir=xdg,
        prompt_text="hi",
        model="google/gemini-3.5-flash-lite",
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
    repo, runs_path = _setup_fake_repo(tmp_path)
    _install_common_stubs(monkeypatch, tmp_path, repo)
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

    monkeypatch.setattr(runner, "_run_opencode_agent", fail_once)
    rec = execute_single_run(repo_root=repo, task_id="T1", arm="without_cockpit", runs_path=runs_path)
    assert calls == 1
    assert rec["rework_rounds"] == 0
    assert rec["run_status"] == "process_error"
    assert rec["error_detail"] == "exit_code=1: stderr=fatal error"


def test_openrouter_credential_isolated_without_leaking_other_keys(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    ws = tmp_path / "ws"
    xdg = tmp_path / "xdg"
    ws.mkdir()
    captured_env: dict[str, str] = {}

    def fake_run(cmd: list[str], **kw: Any) -> subprocess.CompletedProcess[str]:
        captured_env.update(kw["env"])
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-v1-dummy-test-value")
    monkeypatch.setenv("GOOGLE_GENERATIVE_AI_API_KEY", "AIzaDummyGoogleLeakCheck")
    monkeypatch.setenv("UNRELATED_SECRET_TOKEN", "should-not-leak")
    monkeypatch.setattr(runner.subprocess, "run", fake_run)

    res = runner._run_opencode_agent(
        workspace_dir=ws,
        xdg_dir=xdg,
        prompt_text="hi",
        model="openrouter/anthropic/claude-sonnet-5.6",
        timeout_seconds=30,
    )
    assert res.status == "completed"
    assert captured_env.get("OPENROUTER_API_KEY") == "sk-or-v1-dummy-test-value"
    assert "GOOGLE_GENERATIVE_AI_API_KEY" not in captured_env
    assert "UNRELATED_SECRET_TOKEN" not in captured_env


def test_disallowed_provider_fails_closed() -> None:
    with pytest.raises(RuntimeError, match="allowlist"):
        runner._resolve_provider_credential("anthropic/claude-sonnet-5.6")


def test_sanitize_text_redacts_openrouter_key() -> None:
    sanitized = runner.sanitize_text("Authorization failed with sk-or-v1-abc123_XYZ")
    assert "sk-or-v1-abc123_XYZ" not in sanitized
    assert "<REDACTED_KEY>" in sanitized


# --- H1 v1.4: Integração real, isolamento de imports, telemetria e diagnóstico pytest ---


def test_compile_cockpit_context_real_integration_no_mock(tmp_path: Path) -> None:
    real_repo_root = Path(__file__).resolve().parents[2]
    sys_path_before = list(sys.path)
    sys.path.insert(0, str(real_repo_root / "src"))
    try:
        from cockpit.domain.enums import ContextItemType, LifecycleState, VerificationState
        from cockpit.domain.models import ContextItem, Decision, Project, Stage
        from cockpit.repositories.database import Database
        from cockpit.repositories.store import CockpitRepository

        fake_repo = tmp_path / "fake_repo"
        (fake_repo / "data").mkdir(parents=True)
        src_db = fake_repo / "data" / "cockpit.db"
        db = Database(src_db)
        repo = CockpitRepository(db)
        repo.create_project(Project(id="prj_test", name="Proj Real", north_star="Safety"))
        repo.create_stage(
            Stage(
                id="stg_test",
                project_id="prj_test",
                title="Stage Real H1",
                objective="Testar compilação real",
                scope=["src/cockpit/"],
            )
        )
        repo.create_decision(
            Decision(
                id="dec_test",
                project_id="prj_test",
                stage_id="stg_test",
                statement="Manter fail-closed",
                rationale="Segurança",
                lifecycle_state=LifecycleState.APPROVED,
                verification_state=VerificationState.VERIFIED,
                mandatory=True,
            )
        )
        repo.create_context_item(
            ContextItem(
                id="ctx_test",
                project_id="prj_test",
                stage_id="stg_test",
                item_type=ContextItemType.HARD_FACT,
                title="Fato Real",
                payload={"rule": "deterministic"},
                lifecycle_state=LifecycleState.APPROVED,
                verification_state=VerificationState.VERIFIED,
                mandatory=True,
            )
        )
        del repo, db
    finally:
        for k in [m for m in list(sys.modules) if m == "cockpit" or m.startswith("cockpit.")]:
            sys.modules.pop(k, None)
        sys.path[:] = sys_path_before

    db_copy = tmp_path / "copy" / "cockpit_copy.db"
    db_copy.parent.mkdir()
    md, elapsed, meta = runner._compile_cockpit_context(
        repo_root=fake_repo,
        workspace_dir=real_repo_root,
        db_copy=db_copy,
        project_id="prj_test",
    )
    assert sys.path == sys_path_before
    assert elapsed >= 0.0
    assert "Stage Real H1" in md
    assert "Manter fail-closed" in md
    assert meta["compile_status"] == "ok"
    assert meta["selected_stage_id"] == "stg_test"
    assert meta["selected_stage_title"] == "Stage Real H1"
    db_copy.unlink()
    assert not db_copy.exists()


def _write_fake_cockpit_ws(ws_dir: Path, marker: str, *, fail_compile: bool = False) -> None:
    pkg = ws_dir / "src" / "cockpit"
    for sub in ("domain", "repositories", "services"):
        (pkg / sub).mkdir(parents=True, exist_ok=True)
        (pkg / sub / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "domain" / "enums.py").write_text(
        "from enum import StrEnum\n"
        "class RouteType(StrEnum):\n    FOCUS = 'focus'\n"
        "class ServiceStatus(StrEnum):\n    OK = 'ok'\n    BLOCKED = 'blocked'\n",
        encoding="utf-8",
    )
    (pkg / "repositories" / "database.py").write_text(
        "class Database:\n    def __init__(self, p): self.p = p\n",
        encoding="utf-8",
    )
    (pkg / "repositories" / "store.py").write_text(
        "class _Stage:\n"
        "    def __init__(self): self.id = 'stg_1'; self.title = 'T'\n"
        "class CockpitRepository:\n"
        "    def __init__(self, db): self.db = db\n"
        "    def list_stages(self, pid): return [_Stage()]\n",
        encoding="utf-8",
    )
    status_val = "ServiceStatus.BLOCKED" if fail_compile else "ServiceStatus.OK"
    (pkg / "services" / "compiler.py").write_text(
        "from cockpit.domain.enums import ServiceStatus\n"
        "class _Res:\n"
        f"    status = {status_val}\n"
        f"    markdown_render = 'MD_{marker}'\n"
        "    estimated_tokens = 10\n"
        "    content_hash = 'sha256:x'\n"
        "    blocking_reasons = ['blocked']\n"
        "class ContextCompiler:\n"
        "    def __init__(self, repo): pass\n"
        "    def compile_route(self, stg, route, budget): return _Res()\n",
        encoding="utf-8",
    )


def test_compile_cockpit_context_isolates_two_workspaces_and_restores_sys_path(
    tmp_path: Path,
) -> None:
    fake_repo = tmp_path / "repo"
    (fake_repo / "data").mkdir(parents=True)
    # Create valid minimal sqlite file for PRAGMA user_version
    conn = sqlite3.connect(fake_repo / "data" / "cockpit.db")
    conn.execute("PRAGMA user_version = 21")
    conn.commit()
    conn.close()

    ws1 = tmp_path / "ws1"
    ws2 = tmp_path / "ws2"
    ws_err = tmp_path / "ws_err"
    _write_fake_cockpit_ws(ws1, "WS1")
    _write_fake_cockpit_ws(ws2, "WS2")
    _write_fake_cockpit_ws(ws_err, "ERR", fail_compile=True)

    orig_path = list(sys.path)
    md1, _, _ = runner._compile_cockpit_context(
        repo_root=fake_repo, workspace_dir=ws1, db_copy=tmp_path / "c1.db", project_id="p"
    )
    assert md1 == "MD_WS1"
    assert sys.path == orig_path

    md2, _, _ = runner._compile_cockpit_context(
        repo_root=fake_repo, workspace_dir=ws2, db_copy=tmp_path / "c2.db", project_id="p"
    )
    assert md2 == "MD_WS2"
    assert sys.path == orig_path

    with pytest.raises(RuntimeError, match="Compilação rejeitada"):
        runner._compile_cockpit_context(
            repo_root=fake_repo, workspace_dir=ws_err, db_copy=tmp_path / "ce.db", project_id="p"
        )
    assert sys.path == orig_path


def test_telemetry_independent_classification_and_explicit_zero_cost() -> None:
    # Tokens válidos + custo ausente
    tok_only = parse_multistep_ndjson(
        json.dumps({"type": "step_finish", "part": {"tokens": {"input": 10, "output": 5}}})
    )
    assert tok_only.tokens_source == "PROVIDER_REPORTED"
    assert tok_only.actual_tokens == 15
    assert tok_only.cost_source == "UNAVAILABLE"
    assert tok_only.cost_usd is None

    # Custo válido + tokens ausentes
    cost_only = parse_multistep_ndjson(
        json.dumps({"type": "step_finish", "part": {"cost": 0.02}})
    )
    assert cost_only.tokens_source == "UNAVAILABLE"
    assert cost_only.actual_tokens is None
    assert cost_only.cost_source == "PROVIDER_REPORTED"
    assert cost_only.cost_usd == 0.02

    # Custo explicitamente zero + tokens válidos
    zero_cost = parse_multistep_ndjson(
        json.dumps(
            {
                "type": "step_finish",
                "part": {"cost": 0.0, "tokens": {"input": 8, "output": 2}},
            }
        )
    )
    assert zero_cost.tokens_source == "PROVIDER_REPORTED"
    assert zero_cost.cost_source == "PROVIDER_REPORTED"
    assert zero_cost.cost_usd == 0.0


def test_startup_error_marks_telemetry_unavailable_and_cleans_up(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    repo, runs_path = _setup_fake_repo(tmp_path)
    temp_root = _install_common_stubs(monkeypatch, tmp_path, repo)

    def boom(**kw: Any) -> tuple[str, float, dict[str, Any]]:
        raise ImportError("cannot import ContextCompiler")

    monkeypatch.setattr(runner, "_compile_cockpit_context", boom)
    rec = execute_single_run(
        repo_root=repo, task_id="T1", arm="with_cockpit", runs_path=runs_path
    )
    assert rec["run_status"] == "startup_error"
    assert rec["tokens_source"] == "UNAVAILABLE"
    assert rec["cost_source"] == "UNAVAILABLE"
    assert rec["actual_tokens"] is None
    assert rec["cost_usd"] is None
    assert rec["step_count"] == 0
    assert rec["cleanup_verified"] is True
    assert list((temp_root / "h1-runs").iterdir()) == []


def test_execution_exception_persists_and_cleans_up(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    repo, runs_path = _setup_fake_repo(tmp_path)
    temp_root = _install_common_stubs(monkeypatch, tmp_path, repo)

    def explode(**kw: Any) -> AgentProcessResult:
        raise RuntimeError(r"Crash at C:\Users\alice\x with sk-or-v1-secret123")

    monkeypatch.setattr(runner, "_run_opencode_agent", explode)
    rec = execute_single_run(
        repo_root=repo, task_id="T1", arm="without_cockpit", runs_path=runs_path
    )
    assert rec["run_status"] == "startup_error"
    assert rec["tokens_source"] == "UNAVAILABLE"
    assert rec["cost_source"] == "UNAVAILABLE"
    assert "alice" not in rec["error_detail"]
    assert "sk-or-v1-secret123" not in rec["error_detail"]
    assert rec["cleanup_verified"] is True
    assert list((temp_root / "h1-runs").iterdir()) == []


def test_parse_pytest_diagnostics_covers_rc_0_1_2_and_sanitization() -> None:
    d0 = runner._parse_pytest_diagnostics(0, "5 passed in 0.1s", "")
    assert d0["pytest_outcome"] == "passed"
    assert d0["pytest_collected_count"] == 5

    d1 = runner._parse_pytest_diagnostics(1, "collected 3 items\n1 failed, 2 passed", "")
    assert d1["pytest_outcome"] == "test_failed"
    assert d1["pytest_collected_count"] == 3

    d2 = runner._parse_pytest_diagnostics(
        2,
        r"ERROR collecting C:\Users\alice\test_oracle.py sk-or-v1-abc123",
        "Interrupted: 1 error during collection",
    )
    assert d2["pytest_outcome"] == "collection_or_usage_error"
    assert "alice" not in d2["pytest_summary"]
    assert "sk-or-v1-abc123" not in d2["pytest_summary"]


# --- Agregação multi-rodada fail-closed (cenários A..G) ---


def _sf(
    *,
    inp: int | None = None,
    out: int | None = None,
    cost: float | None = None,
    with_start: bool = True,
) -> str:
    lines: list[str] = []
    if with_start:
        lines.append(json.dumps({"type": "step_start", "part": {}}))
    part: dict[str, Any] = {}
    if inp is not None and out is not None:
        part["tokens"] = {"input": inp, "output": out, "reasoning": 0, "cache": {"read": 0, "write": 0}}
    if cost is not None:
        part["cost"] = cost
    if part:
        lines.append(json.dumps({"type": "step_finish", "part": part}))
    return "\n".join(lines)


def _run_seq(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    rounds: list[tuple[AgentProcessResult, bool]],
) -> dict[str, Any]:
    repo, runs_path = _setup_fake_repo(tmp_path)
    _install_common_stubs(monkeypatch, tmp_path, repo)
    it = iter(rounds)
    verify_it = iter([ok for _, ok in rounds])

    monkeypatch.setattr(runner, "_run_opencode_agent", lambda **kw: next(it)[0])
    monkeypatch.setattr(
        runner,
        "_verify_workspace",
        lambda **kw: (next(verify_it), "fail", 0, 0, {"pytest_outcome": "passed", "pytest_collected_count": 1, "pytest_summary": ""}),
    )
    execute_single_run(repo_root=repo, task_id="T1", arm="without_cockpit", runs_path=runs_path)
    return json.loads(runs_path.read_text(encoding="utf-8"))["runs"][-1]


def test_seq_a_valid_then_startup_error_before_provider_preserves_telemetry(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    rec = _run_seq(
        monkeypatch,
        tmp_path,
        [
            (AgentProcessResult("completed", 0, _sf(inp=100, out=20, cost=0.05), "", 1.0), False),
            (AgentProcessResult("startup_error", None, "", "", 0.1, "spawn failed"), False),
        ],
    )
    assert rec["run_status"] == "startup_error"
    assert rec["tokens_source"] == "PROVIDER_REPORTED"
    assert rec["cost_source"] == "PROVIDER_REPORTED"
    assert rec["actual_tokens"] == 120
    assert rec["cost_usd"] == 0.05


def test_seq_b_valid_then_provider_used_without_tokens_invalidates_tokens_only(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    rec = _run_seq(
        monkeypatch,
        tmp_path,
        [
            (AgentProcessResult("completed", 0, _sf(inp=100, out=20, cost=0.05), "", 1.0), False),
            (AgentProcessResult("completed", 0, _sf(cost=0.02), "", 1.0), True),
        ],
    )
    assert rec["tokens_source"] == "UNAVAILABLE"
    assert rec["actual_tokens"] is None
    assert rec["cost_source"] == "PROVIDER_REPORTED"
    assert rec["cost_usd"] == 0.07


def test_seq_c_valid_then_provider_used_without_cost_invalidates_cost_only(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    rec = _run_seq(
        monkeypatch,
        tmp_path,
        [
            (AgentProcessResult("completed", 0, _sf(inp=100, out=20, cost=0.05), "", 1.0), False),
            (AgentProcessResult("completed", 0, _sf(inp=50, out=10), "", 1.0), True),
        ],
    )
    assert rec["tokens_source"] == "PROVIDER_REPORTED"
    assert rec["actual_tokens"] == 180
    assert rec["cost_source"] == "UNAVAILABLE"
    assert rec["cost_usd"] is None


def test_seq_d_two_valid_rounds_sum_both_and_g_explicit_zero_cost(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    rec = _run_seq(
        monkeypatch,
        tmp_path,
        [
            (AgentProcessResult("completed", 0, _sf(inp=100, out=20, cost=0.0), "", 1.0), False),
            (AgentProcessResult("completed", 0, _sf(inp=40, out=10, cost=0.0), "", 1.0), True),
        ],
    )
    assert rec["task_succeeded"] is True
    assert rec["tokens_source"] == "PROVIDER_REPORTED"
    assert rec["cost_source"] == "PROVIDER_REPORTED"
    assert rec["actual_tokens"] == 170
    assert rec["cost_usd"] == 0.0


def test_seq_e_no_valid_telemetry_keeps_both_unavailable(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    rec = _run_seq(
        monkeypatch,
        tmp_path,
        [
            (AgentProcessResult("process_error", 1, json.dumps({"type": "error"}), "err", 0.5, "exit_code=1"), False),
        ],
    )
    assert rec["tokens_source"] == "UNAVAILABLE"
    assert rec["cost_source"] == "UNAVAILABLE"
    assert rec["actual_tokens"] is None
    assert rec["cost_usd"] is None


def test_seq_f_invalid_cost_round0_not_recovered_by_valid_cost_round1_and_g_zero(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    rec = _run_seq(
        monkeypatch,
        tmp_path,
        [
            (AgentProcessResult("completed", 0, _sf(inp=100, out=20), "", 1.0), False),
            (AgentProcessResult("completed", 0, _sf(inp=50, out=10, cost=0.0), "", 1.0), True),
        ],
    )
    assert rec["tokens_source"] == "PROVIDER_REPORTED"
    assert rec["actual_tokens"] == 180
    assert rec["cost_source"] == "UNAVAILABLE"
    assert rec["cost_usd"] is None
