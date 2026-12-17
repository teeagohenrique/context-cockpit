"""Testes unitários determinísticos do OpenCodeAdapter (Etapa 5B.2, sem LLM real)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from pydantic import ValidationError

from cockpit.services.opencode_adapter import (
    AgentProposalRequest,
    AgentProposalStatus,
    OpenCodeAdapter,
    OpenCodeDisabledError,
    OpenCodeInvocation,
    OpenCodeRawProcessResult,
)


def _init_git_repo(repo_dir: Path) -> None:
    repo_dir.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "-C", str(repo_dir), "init"], check=True, stdout=subprocess.DEVNULL)
    subprocess.run(["git", "-C", str(repo_dir), "config", "user.name", "Test"], check=True)
    subprocess.run(["git", "-C", str(repo_dir), "config", "user.email", "t@local"], check=True)
    (repo_dir / "app.py").write_text("print('hello')\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo_dir), "add", "-A"], check=True)
    subprocess.run(
        ["git", "-C", str(repo_dir), "commit", "-m", "init"],
        check=True,
        stdout=subprocess.DEVNULL,
    )


def _base_request(**overrides) -> AgentProposalRequest:
    data = {
        "project_id": "prj_1",
        "mission_id": "msn_1",
        "envelope_id": "env_1",
        "compiled_context": "# Contexto compilado",
        "objective": "Propor melhoria segura",
        "model": "ollama/qwen2.5-coder:7b",
        "timeout_seconds": 30,
        "max_output_bytes": 4096,
    }
    data.update(overrides)
    return AgentProposalRequest(**data)


def test_opt_in_gate_and_model_flag_injection_rejected() -> None:
    adapter = OpenCodeAdapter(
        opencode_exe="opencode",
        env_source={},
        runner=lambda _inv: pytest.fail("runner não deve ser chamado sem opt-in"),
    )
    with pytest.raises(OpenCodeDisabledError):
        adapter.generate_proposal(_base_request())

    with pytest.raises(ValidationError):
        _base_request(model="--auto")

    with pytest.raises(ValidationError):
        _base_request(model="ollama/model --evil")


def test_proposal_ready_isolated_env_restrictive_config_and_cleanup(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_git_repo(repo)

    observed: dict[str, object] = {}

    def _fake_runner(inv: OpenCodeInvocation) -> OpenCodeRawProcessResult:
        observed["cmd"] = list(inv.cmd)
        observed["cwd"] = inv.cwd
        observed["env"] = dict(inv.env)
        observed["sandbox_root"] = inv.cwd.parent
        observed["config_json"] = json.loads(inv.opencode_config_path.read_text(encoding="utf-8"))
        observed["context_exists"] = inv.context_file.exists()

        payload = {
            "proposal_kind": "draft_plan",
            "proposed_plan": {"objective": "Refatorar módulo", "steps": []},
            "proposed_patch_summary": "Proposta em DRAFT",
            "proposed_files": ["src/app.py"],
        }
        return OpenCodeRawProcessResult(
            exit_code=0,
            stdout_bytes=json.dumps(payload).encode("utf-8"),
            stderr_bytes=b"",
            output_truncated=False,
            cli_version="opencode v2.3.0",
        )

    adapter = OpenCodeAdapter(
        opencode_exe="opencode.exe",
        runner=_fake_runner,
        env_source={
            "COCKPIT_OPENCODE_ENABLED": "1",
            "PATH": "C:\\Windows\\System32",
            "SECRET_HOST_API_KEY": "should_not_leak_to_child",
            "USERPROFILE": "C:\\Users\\real_user",
        },
    )

    res = adapter.generate_proposal(_base_request(repo_root=repo))
    assert res.status == AgentProposalStatus.PROPOSAL_READY
    assert res.execution_kind == "proposal_only"
    assert res.mission_completed is False
    assert res.patch_integrated is False
    assert res.observable_repo_integrity_verified is True
    assert res.proposal_kind == "draft_plan"
    assert res.proposed_files == ["src/app.py"]
    assert res.output_hash.startswith("sha256:")

    cmd = observed["cmd"]
    assert isinstance(cmd, list)
    assert "--standalone" in cmd
    assert "--format" in cmd and "json" in cmd
    assert "--archived" in cmd
    assert "--agent" in cmd and "cockpit_proposal_only" in cmd
    assert "--" in cmd
    assert "--auto" not in cmd
    assert "--worktree" not in cmd
    assert observed["cwd"] != repo
    assert observed["context_exists"] is True

    child_env = observed["env"]
    assert isinstance(child_env, dict)
    assert "SECRET_HOST_API_KEY" not in child_env
    assert child_env["USERPROFILE"] != "C:\\Users\\real_user"
    assert "_oc_xdg" in child_env["LOCALAPPDATA"]
    assert "_oc_xdg" in child_env["XDG_CONFIG_HOME"]

    cfg = observed["config_json"]
    assert isinstance(cfg, dict)
    assert cfg["default_agent"] == "cockpit_proposal_only"
    assert cfg["permission"]["*"] == "deny"
    perm = cfg["agent"]["cockpit_proposal_only"]["permission"]
    assert perm["*"] == "deny"
    assert perm["bash"] == "deny"
    assert perm["write"] == "deny"
    assert perm["edit"] == "deny"

    # Diretórios efêmeros removidos em finally
    sandbox_root = observed["sandbox_root"]
    assert isinstance(sandbox_root, Path)
    assert not sandbox_root.exists()


def test_repo_integrity_false_when_repo_root_none() -> None:
    payload = {
        "proposal_kind": "patch_proposal",
        "proposed_plan": None,
        "proposed_patch_summary": "Ajuste textual",
        "proposed_files": [],
    }
    adapter = OpenCodeAdapter(
        opencode_exe="opencode",
        env_source={"COCKPIT_OPENCODE_ENABLED": "true"},
        runner=lambda _inv: OpenCodeRawProcessResult(
            exit_code=0,
            stdout_bytes=json.dumps(payload).encode("utf-8"),
            stderr_bytes=b"",
            output_truncated=False,
        ),
    )
    res = adapter.generate_proposal(_base_request(repo_root=None))
    assert res.status == AgentProposalStatus.PROPOSAL_READY
    assert res.observable_repo_integrity_verified is False


def test_secret_blocked_on_input_and_output_without_leaking() -> None:
    secret_tok = "ghp_1234567890abcdefghijklmnopqrstuvwxyz1234"
    adapter_in = OpenCodeAdapter(
        opencode_exe="opencode",
        env_source={"COCKPIT_OPENCODE_ENABLED": "1"},
        runner=lambda _inv: pytest.fail("runner não deve rodar quando entrada tem segredo"),
    )
    res_in = adapter_in.generate_proposal(_base_request(compiled_context=f"tok={secret_tok}"))
    assert res_in.status == AgentProposalStatus.SECRET_BLOCKED
    assert res_in.termination_state == "not_started"
    assert secret_tok not in res_in.model_dump_json()

    adapter_out = OpenCodeAdapter(
        opencode_exe="opencode",
        env_source={"COCKPIT_OPENCODE_ENABLED": "1"},
        runner=lambda _inv: OpenCodeRawProcessResult(
            exit_code=0,
            stdout_bytes=json.dumps(
                {
                    "proposal_kind": "patch_proposal",
                    "proposed_patch_summary": f"use {secret_tok}",
                    "proposed_files": ["a.py"],
                }
            ).encode("utf-8"),
            stderr_bytes=b"",
            output_truncated=False,
        ),
    )
    res_out = adapter_out.generate_proposal(_base_request())
    assert res_out.status == AgentProposalStatus.SECRET_BLOCKED
    assert res_out.proposed_plan is None
    assert res_out.proposed_patch_summary is None
    assert res_out.proposed_files == []
    assert secret_tok not in res_out.model_dump_json()


def test_failure_status_taxonomy_and_project_mutation_detected(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_git_repo(repo)

    # 1) INVALID_OUTPUT (exit_code == 0, não-JSON)
    ad_invalid = OpenCodeAdapter(
        opencode_exe="opencode",
        env_source={"COCKPIT_OPENCODE_ENABLED": "1"},
        runner=lambda _inv: OpenCodeRawProcessResult(
            exit_code=0, stdout_bytes=b"not-json", stderr_bytes=b"", output_truncated=False
        ),
    )
    assert ad_invalid.generate_proposal(_base_request()).status == AgentProposalStatus.INVALID_OUTPUT

    # 2) AGENT_FAILED
    ad_fail = OpenCodeAdapter(
        opencode_exe="opencode",
        env_source={"COCKPIT_OPENCODE_ENABLED": "1"},
        runner=lambda _inv: OpenCodeRawProcessResult(
            exit_code=2, stdout_bytes=b"", stderr_bytes=b"boom", output_truncated=False
        ),
    )
    assert ad_fail.generate_proposal(_base_request()).status == AgentProposalStatus.AGENT_FAILED

    # 3) TIMED_OUT, CANCELLED, TERMINATION_UNCONFIRMED
    for kw, expected in (
        ({"exit_code": None, "timed_out": True}, AgentProposalStatus.TIMED_OUT),
        ({"exit_code": None, "cancelled": True}, AgentProposalStatus.CANCELLED),
        (
            {"exit_code": None, "termination_state": "termination_unconfirmed"},
            AgentProposalStatus.TERMINATION_UNCONFIRMED,
        ),
    ):
        ad = OpenCodeAdapter(
            opencode_exe="opencode",
            env_source={"COCKPIT_OPENCODE_ENABLED": "1"},
            runner=lambda _inv, k=kw: OpenCodeRawProcessResult(
                stdout_bytes=b"", stderr_bytes=b"", output_truncated=False, **k
            ),
        )
        res = ad.generate_proposal(_base_request())
        assert res.status == expected
        assert res.mission_completed is False
        assert res.patch_integrated is False

    # 4) PROJECT_MUTATION_DETECTED
    def _mutating_runner(_inv: OpenCodeInvocation) -> OpenCodeRawProcessResult:
        (repo / "sneaky.txt").write_text("mutated", encoding="utf-8")
        return OpenCodeRawProcessResult(
            exit_code=0,
            stdout_bytes=b'{"proposal_kind":"patch_proposal","proposed_patch_summary":"ok","proposed_files":[]}',
            stderr_bytes=b"",
            output_truncated=False,
        )

    ad_mut = OpenCodeAdapter(
        opencode_exe="opencode",
        env_source={"COCKPIT_OPENCODE_ENABLED": "1"},
        runner=_mutating_runner,
    )
    res_mut = ad_mut.generate_proposal(_base_request(repo_root=repo))
    assert res_mut.status == AgentProposalStatus.PROJECT_MUTATION_DETECTED
    assert res_mut.observable_repo_integrity_verified is False
    assert res_mut.proposed_patch_summary is None


def test_real_subprocess_streaming_cap_and_timeout_cleanup(tmp_path: Path) -> None:
    # Testa o runner real de SO (Win32 Job Object / POSIX) com python.exe local simulando saída grande e timeout
    adapter = OpenCodeAdapter(
        opencode_exe=sys.executable,
        env_source={"COCKPIT_OPENCODE_ENABLED": "1", **os.environ},
    )
    # Verifica apenas o runner padrão direto com invocation controlada (sem depender do CLI opencode)
    from cockpit.services.opencode_adapter import _build_minimal_env, _default_subprocess_runner

    work = tmp_path / "w"
    xdg = tmp_path / "x"
    work.mkdir()
    xdg.mkdir()
    inv = OpenCodeInvocation(
        cmd=[sys.executable, "-c", "import time; print('X' * 5000, flush=True); time.sleep(5)"],
        cwd=work,
        env=_build_minimal_env(os.environ, xdg),
        timeout_seconds=1,
        max_output_bytes=1024,
        context_file=work / "ctx.md",
        opencode_config_path=xdg / "opencode.json",
    )
    res = _default_subprocess_runner(inv)
    assert res.timed_out is True
    assert res.termination_state == "termination_confirmed"
    assert res.output_truncated is True
    assert len(res.stdout_bytes) <= 1024
    # Confirma também que adapter mantém atributo adapter_name
    assert adapter.adapter_name == "opencode_proposal_only"


def test_cleanup_retry_succeeds_after_transient_win32_lock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import shutil

    import cockpit.services.opencode_adapter as mod

    calls = [0]
    real_rmtree = shutil.rmtree

    def _flaky_rmtree(path, **kwargs):
        calls[0] += 1
        if calls[0] <= 2:
            raise PermissionError(5, "locked transiently")
        return real_rmtree(path, **kwargs)

    monkeypatch.setattr(mod.shutil, "rmtree", _flaky_rmtree)
    monkeypatch.setattr(mod.time, "sleep", lambda _s: None)

    payload = {
        "proposal_kind": "patch_proposal",
        "proposed_patch_summary": "ok",
        "proposed_files": [],
    }
    adapter = OpenCodeAdapter(
        opencode_exe="opencode",
        env_source={"COCKPIT_OPENCODE_ENABLED": "1"},
        runner=lambda _inv: OpenCodeRawProcessResult(
            exit_code=0,
            stdout_bytes=json.dumps(payload).encode("utf-8"),
            stderr_bytes=b"",
            output_truncated=False,
        ),
    )
    res = adapter.generate_proposal(_base_request())
    assert res.status == AgentProposalStatus.PROPOSAL_READY
    assert res.cleanup_verified is True
    assert res.cleanup_error == ""
    assert calls[0] == 3


def test_cleanup_persistent_failure_preserves_result_with_cleanup_verified_false(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import cockpit.services.opencode_adapter as mod

    def _always_locked(_path, **_kwargs):
        raise PermissionError(32, "file in use")

    monkeypatch.setattr(mod.shutil, "rmtree", _always_locked)
    monkeypatch.setattr(mod.time, "sleep", lambda _s: None)

    payload = {
        "proposal_kind": "patch_proposal",
        "proposed_patch_summary": "ok",
        "proposed_files": [],
    }
    adapter = OpenCodeAdapter(
        opencode_exe="opencode",
        env_source={"COCKPIT_OPENCODE_ENABLED": "1"},
        runner=lambda _inv: OpenCodeRawProcessResult(
            exit_code=0,
            stdout_bytes=json.dumps(payload).encode("utf-8"),
            stderr_bytes=b"",
            output_truncated=False,
        ),
    )
    res = adapter.generate_proposal(_base_request())
    assert res.status == AgentProposalStatus.PROPOSAL_READY
    assert res.cleanup_verified is False
    assert "PermissionError" in res.cleanup_error
