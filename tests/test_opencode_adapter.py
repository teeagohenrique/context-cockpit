"""Testes unitários determinísticos do OpenCodeAdapter (Etapa 5B.2, sem LLM real)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from pydantic import ValidationError

from cockpit.domain.security import compute_content_hash
from cockpit.services.agent_gateway import compute_proposal_request_hash
from cockpit.services.opencode_adapter import (
    AgentProposalRequest,
    AgentProposalStatus,
    OpenCodeAdapter,
    OpenCodeAdapterError,
    OpenCodeDisabledError,
    OpenCodeEgressUnverifiedError,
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
        egress_verifier=lambda _req, _cfg: None,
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
            stream_readers_finished=True,
        )

    adapter = OpenCodeAdapter(
        egress_verifier=lambda _req, _cfg: None,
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
        egress_verifier=lambda _req, _cfg: None,
        opencode_exe="opencode",
        env_source={"COCKPIT_OPENCODE_ENABLED": "true"},
        runner=lambda _inv: OpenCodeRawProcessResult(
            exit_code=0,
            stdout_bytes=json.dumps(payload).encode("utf-8"),
            stderr_bytes=b"",
            output_truncated=False,
            stream_readers_finished=True,
        ),
    )
    res = adapter.generate_proposal(_base_request(repo_root=None))
    assert res.status == AgentProposalStatus.PROPOSAL_READY
    assert res.observable_repo_integrity_verified is False


def test_secret_blocked_on_input_and_output_without_leaking() -> None:
    secret_tok = "ghp_1234567890abcdefghijklmnopqrstuvwxyz1234"
    adapter_in = OpenCodeAdapter(
        egress_verifier=lambda _req, _cfg: None,
        opencode_exe="opencode",
        env_source={"COCKPIT_OPENCODE_ENABLED": "1"},
        runner=lambda _inv: pytest.fail("runner não deve rodar quando entrada tem segredo"),
    )
    res_in = adapter_in.generate_proposal(_base_request(compiled_context=f"tok={secret_tok}"))
    assert res_in.status == AgentProposalStatus.SECRET_BLOCKED
    assert res_in.termination_state == "not_started"
    assert secret_tok not in res_in.model_dump_json()

    adapter_out = OpenCodeAdapter(
        egress_verifier=lambda _req, _cfg: None,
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
        egress_verifier=lambda _req, _cfg: None,
        opencode_exe="opencode",
        env_source={"COCKPIT_OPENCODE_ENABLED": "1"},
        runner=lambda _inv: OpenCodeRawProcessResult(
            exit_code=0, stdout_bytes=b"not-json", stderr_bytes=b"", output_truncated=False
        ),
    )
    assert ad_invalid.generate_proposal(_base_request()).status == AgentProposalStatus.INVALID_OUTPUT

    # 2) AGENT_FAILED
    ad_fail = OpenCodeAdapter(
        egress_verifier=lambda _req, _cfg: None,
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
            egress_verifier=lambda _req, _cfg: None,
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
        egress_verifier=lambda _req, _cfg: None,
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
        egress_verifier=lambda _req, _cfg: None,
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
        egress_verifier=lambda _req, _cfg: None,
        opencode_exe="opencode",
        env_source={"COCKPIT_OPENCODE_ENABLED": "1"},
        runner=lambda _inv: OpenCodeRawProcessResult(
            exit_code=0,
            stdout_bytes=json.dumps(payload).encode("utf-8"),
            stderr_bytes=b"",
            output_truncated=False,
            stream_readers_finished=True,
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
        egress_verifier=lambda _req, _cfg: None,
        opencode_exe="opencode",
        env_source={"COCKPIT_OPENCODE_ENABLED": "1"},
        runner=lambda _inv: OpenCodeRawProcessResult(
            exit_code=0,
            stdout_bytes=json.dumps(payload).encode("utf-8"),
            stderr_bytes=b"",
            output_truncated=False,
            stream_readers_finished=True,
        ),
    )
    res = adapter.generate_proposal(_base_request())
    assert res.status == AgentProposalStatus.PROPOSAL_READY
    assert res.cleanup_verified is False
    assert "PermissionError" in res.cleanup_error


def test_ndjson_v230_real_fixture_returns_proposal_ready() -> None:
    ndjson_stdout = "\r\n".join(
        [
            json.dumps(
                {
                    "type": "step_start",
                    "timestamp": 1797476569034,
                    "sessionID": "ses_d7e0cae72ffe84gCUhiYwSyH5P",
                    "part": {
                        "id": "prt_281f3cfca001Sfd39AIxy1shHj",
                        "sessionID": "ses_d7e0cae72ffe84gCUhiYwSyH5P",
                        "messageID": "msg_281f35920001Rg9Xpb2hif0Pur",
                        "type": "step-start",
                    },
                }
            ),
            json.dumps(
                {
                    "type": "text",
                    "timestamp": 1797476582409,
                    "sessionID": "ses_d7e0cae72ffe84gCUhiYwSyH5P",
                    "part": {
                        "id": "prt_281f3cfd8001WNooIpZBMZo6D8",
                        "sessionID": "ses_d7e0cae72ffe84gCUhiYwSyH5P",
                        "messageID": "msg_281f35920001Rg9Xpb2hif0Pur",
                        "type": "text",
                        "text": (
                            '```json\n{\n  "proposal_kind": "draft_plan",\n'
                            '  "proposed_plan": {\n    "goal": "add sub",\n'
                            '    "steps": [\n      {\n        "title": "add sub"\n      }\n    ]\n  },\n'
                            '  "proposed_files": [\n    "calc.py",\n    "test_calc.py"\n  ]\n}\n```'
                        ),
                        "time": {"start": 1797476569048, "end": 1797476582409},
                    },
                }
            ),
            json.dumps(
                {
                    "type": "step_finish",
                    "timestamp": 1797476582424,
                    "sessionID": "ses_d7e0cae72ffe84gCUhiYwSyH5P",
                    "part": {
                        "id": "prt_281f40418001FcNa3oFJMyQ9UL",
                        "sessionID": "ses_d7e0cae72ffe84gCUhiYwSyH5P",
                        "messageID": "msg_281f35920001Rg9Xpb2hif0Pur",
                        "type": "step-finish",
                        "reason": "stop",
                        "cost": 0,
                        "tokens": {"input": 747, "output": 72, "reasoning": 0, "cache": {"read": 4, "write": 0}},
                    },
                }
            ),
        ]
    ) + "\r\n"

    adapter = OpenCodeAdapter(
        egress_verifier=lambda _req, _cfg: None,
        opencode_exe="opencode",
        env_source={"COCKPIT_OPENCODE_ENABLED": "1"},
        runner=lambda _inv: OpenCodeRawProcessResult(
            exit_code=0,
            stdout_bytes=ndjson_stdout.encode("utf-8"),
            stderr_bytes=b"",
            output_truncated=False,
            stream_readers_finished=True,
        ),
    )
    res = adapter.generate_proposal(_base_request())
    assert res.status == AgentProposalStatus.PROPOSAL_READY
    assert res.proposal_kind == "draft_plan"
    assert res.proposed_plan == {"goal": "add sub", "steps": [{"title": "add sub"}]}
    assert res.proposed_files == ["calc.py", "test_calc.py"]
    assert res.output_hash == compute_content_hash(ndjson_stdout)
    assert res.mission_completed is False
    assert res.patch_integrated is False


def test_ndjson_secret_inside_part_text_returns_secret_blocked() -> None:
    secret_tok = "ghp_1234567890abcdefghijklmnopqrstuvwxyz1234"
    ndjson_stdout = "\n".join(
        [
            json.dumps({"type": "step_start", "part": {"type": "step-start"}}),
            json.dumps(
                {
                    "type": "text",
                    "part": {
                        "type": "text",
                        "text": json.dumps(
                            {
                                "proposal_kind": "patch_proposal",
                                "proposed_patch_summary": f"token={secret_tok}",
                                "proposed_files": ["calc.py"],
                            }
                        ),
                    },
                }
            ),
            json.dumps({"type": "step_finish", "part": {"type": "step-finish", "reason": "stop"}}),
        ]
    )
    adapter = OpenCodeAdapter(
        egress_verifier=lambda _req, _cfg: None,
        opencode_exe="opencode",
        env_source={"COCKPIT_OPENCODE_ENABLED": "1"},
        runner=lambda _inv: OpenCodeRawProcessResult(
            exit_code=0,
            stdout_bytes=ndjson_stdout.encode("utf-8"),
            stderr_bytes=b"",
            output_truncated=False,
        ),
    )
    res = adapter.generate_proposal(_base_request())
    assert res.status == AgentProposalStatus.SECRET_BLOCKED
    assert res.proposed_plan is None
    assert res.proposed_patch_summary is None
    assert res.proposed_files == []
    assert secret_tok not in res.model_dump_json()


def test_ndjson_malformed_or_invalid_part_text_returns_invalid_output() -> None:
    cases = [
        # Linha NDJSON malformada
        '{"type":"step_start"}\n{not-valid-json}\n',
        # Evento error explícito
        "\n".join(
            [
                json.dumps({"type": "error", "error": {"message": "boom"}}),
                json.dumps(
                    {
                        "type": "text",
                        "part": {
                            "type": "text",
                            "text": '{"proposal_kind":"draft_plan","proposed_plan":{"goal":"x"}}',
                        },
                    }
                ),
            ]
        ),
        # part.text sem JSON válido
        "\n".join(
            [
                json.dumps({"type": "step_start", "part": {"type": "step-start"}}),
                json.dumps({"type": "text", "part": {"type": "text", "text": "just plain text"}}),
            ]
        ),
        # Dois blocos JSON concatenados
        "\n".join(
            [
                json.dumps(
                    {
                        "type": "text",
                        "part": {
                            "type": "text",
                            "text": '{"proposal_kind":"draft_plan","proposed_plan":{"goal":"a"}}{"proposal_kind":"draft_plan","proposed_plan":{"goal":"b"}}',
                        },
                    }
                ),
            ]
        ),
    ]
    for stdout in cases:
        adapter = OpenCodeAdapter(
            egress_verifier=lambda _req, _cfg: None,
            opencode_exe="opencode",
            env_source={"COCKPIT_OPENCODE_ENABLED": "1"},
            runner=lambda _inv, s=stdout: OpenCodeRawProcessResult(
                exit_code=0,
                stdout_bytes=s.encode("utf-8"),
                stderr_bytes=b"",
                output_truncated=False,
            ),
        )
        res = adapter.generate_proposal(_base_request())
        assert res.status == AgentProposalStatus.INVALID_OUTPUT
        assert res.output_hash == ""


def test_job_object_teardown_terminates_surviving_child_and_confirms(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import ctypes

    import cockpit.services.opencode_adapter as mod

    events: list[str] = []
    now = [0.0]

    def _fake_monotonic() -> float:
        return now[0]

    def _fake_sleep(seconds: float) -> None:
        events.append(f"sleep:{seconds:.3f}")
        now[0] += seconds

    monkeypatch.setattr(mod.time, "monotonic", _fake_monotonic)
    monkeypatch.setattr(mod.time, "sleep", _fake_sleep)

    class _FakeKernel32:
        def __init__(self) -> None:
            self.terminated = False
            self.query_calls = 0

        def QueryInformationJobObject(
            self, _job: object, _info_class: int, buf: object, _size: int, _ret: object
        ) -> int:
            self.query_calls += 1
            acct = ctypes.cast(
                buf, ctypes.POINTER(mod._JOBOBJECT_BASIC_ACCOUNTING_INFORMATION)
            ).contents
            if not self.terminated or self.query_calls <= 5:
                acct.ActiveProcesses = 1
                events.append(f"query:{self.query_calls}:active=1")
            else:
                acct.ActiveProcesses = 0
                events.append(f"query:{self.query_calls}:active=0")
            return 1

        def TerminateJobObject(self, _job: object, exit_code: int) -> int:
            self.terminated = True
            events.append(f"terminate:{exit_code}")
            return 1

    k32 = _FakeKernel32()
    state = mod._confirm_or_terminate_job_object(
        k32,
        object(),
        timed_out=False,
        grace_seconds=0.10,
        poll_interval=0.05,
        terminate_timeout_seconds=1.0,
    )
    assert state == "termination_confirmed"
    assert k32.terminated is True
    # Garante que houve espera graciosa antes do TerminateJobObject e confirmação pós-término
    term_idx = events.index("terminate:0")
    assert any(e.startswith("sleep:") for e in events[:term_idx])
    assert events[-1].endswith(":active=0")

    # Fail-closed: se ActiveProcesses permanecer > 0 após timeout, retorna termination_unconfirmed
    now[0] = 0.0

    class _StuckKernel32(_FakeKernel32):
        def QueryInformationJobObject(
            self, _job: object, _info_class: int, buf: object, _size: int, _ret: object
        ) -> int:
            acct = ctypes.cast(
                buf, ctypes.POINTER(mod._JOBOBJECT_BASIC_ACCOUNTING_INFORMATION)
            ).contents
            acct.ActiveProcesses = 1
            return 1

    stuck_state = mod._confirm_or_terminate_job_object(
        _StuckKernel32(),
        object(),
        timed_out=False,
        grace_seconds=0.10,
        poll_interval=0.05,
        terminate_timeout_seconds=0.20,
    )
    assert stuck_state == "termination_unconfirmed"


def test_termination_unconfirmed_rejects_proposal_but_preserves_hash_and_repo_integrity(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    raw_stdout = json.dumps(
        {
            "proposal_kind": "draft_plan",
            "proposed_plan": {"goal": "add sub", "steps": [{"title": "add sub"}]},
            "proposed_files": ["calc.py"],
        }
    )
    adapter = OpenCodeAdapter(
        egress_verifier=lambda _req, _cfg: None,
        opencode_exe="opencode",
        env_source={"COCKPIT_OPENCODE_ENABLED": "1"},
        runner=lambda _inv: OpenCodeRawProcessResult(
            exit_code=0,
            stdout_bytes=raw_stdout.encode("utf-8"),
            stderr_bytes=b"",
            output_truncated=False,
            termination_state="termination_unconfirmed",
        ),
    )
    res = adapter.generate_proposal(_base_request(repo_root=str(repo)))
    assert res.status == AgentProposalStatus.TERMINATION_UNCONFIRMED
    assert res.termination_state == "termination_unconfirmed"
    assert res.proposal_kind == "none"
    assert res.proposed_plan is None
    assert res.proposed_files == []
    assert res.output_hash == compute_content_hash(raw_stdout)
    assert res.observable_repo_integrity_verified is True
    assert res.mission_completed is False
    assert res.patch_integrated is False


def test_local_only_injects_zero_credentials_even_when_present_in_host(tmp_path: Path) -> None:
    auth_file = tmp_path / "host_auth.json"
    auth_file.write_text(
        json.dumps({"groq": {"type": "api", "key": "dummy_groq_auth"}, "openai": {"type": "api", "key": "dummy_openai_auth"}}),
        encoding="utf-8",
    )
    captured_envs: list[dict[str, str]] = []
    auth_present_in_xdg: list[bool] = []

    def _runner(inv: OpenCodeInvocation) -> OpenCodeRawProcessResult:
        captured_envs.append(dict(inv.env))
        xdg_data = Path(inv.env["XDG_DATA_HOME"])
        auth_present_in_xdg.append((xdg_data / "opencode" / "auth.json").exists())
        return OpenCodeRawProcessResult(exit_code=0, stdout_bytes=b"{}", stderr_bytes=b"", output_truncated=False)

    adapter = OpenCodeAdapter(
        egress_verifier=lambda _req, _cfg: None,
        opencode_exe="opencode",
        env_source={
            "COCKPIT_OPENCODE_ENABLED": "1",
            "GROQ_API_KEY": "dummy_groq_host",
            "OPENAI_API_KEY": "dummy_openai_host",
            "GITHUB_TOKEN": "dummy_gh_host",
        },
        host_auth_path=auth_file,
        runner=_runner,
    )
    for mode in (None, "local_only"):
        adapter.generate_proposal(_base_request(model="groq/openai/gpt-oss-20b", egress_mode=mode))

    assert len(captured_envs) == 2
    for env in captured_envs:
        assert "GROQ_API_KEY" not in env
        assert "OPENAI_API_KEY" not in env
        assert "GITHUB_TOKEN" not in env
    assert auth_present_in_xdg == [False, False]


def test_cloud_allowlisted_injects_only_matching_provider_env_or_auth_entry(tmp_path: Path) -> None:
    captured_envs: list[dict[str, str]] = []
    captured_auth_contents: list[dict[str, object] | None] = []
    captured_cfgs: list[dict[str, object]] = []

    def _runner(inv: OpenCodeInvocation) -> OpenCodeRawProcessResult:
        captured_envs.append(dict(inv.env))
        captured_cfgs.append(json.loads(inv.opencode_config_path.read_text(encoding="utf-8")))
        auth_dest = Path(inv.env["XDG_DATA_HOME"]) / "opencode" / "auth.json"
        captured_auth_contents.append(
            json.loads(auth_dest.read_text(encoding="utf-8")) if auth_dest.exists() else None
        )
        return OpenCodeRawProcessResult(exit_code=0, stdout_bytes=b"{}", stderr_bytes=b"", output_truncated=False)

    adapter_env = OpenCodeAdapter(
        egress_verifier=lambda _req, _cfg: None,
        opencode_exe="opencode",
        env_source={
            "COCKPIT_OPENCODE_ENABLED": "1",
            "GROQ_API_KEY": "dummy_only_groq",
            "OPENAI_API_KEY": "dummy_must_not_leak",
            "GITHUB_TOKEN": "dummy_gh_must_not_leak",
        },
        runner=_runner,
    )
    adapter_env.generate_proposal(
        _base_request(model="groq/openai/gpt-oss-20b", egress_mode="cloud_allowlisted")
    )
    assert "GROQ_API_KEY" not in captured_envs[-1]
    assert "OPENAI_API_KEY" not in captured_envs[-1]
    assert "GITHUB_TOKEN" not in captured_envs[-1]
    assert captured_auth_contents[-1] is None
    groq_opts = captured_cfgs[-1]["provider"]["groq"]["options"]  # type: ignore[index]
    assert str(groq_opts["baseURL"]).startswith("http://127.0.0.1:")
    assert groq_opts["apiKey"] != "dummy_only_groq"
    assert len(str(groq_opts["apiKey"])) >= 32

    auth_file = tmp_path / "host_auth.json"
    auth_file.write_text(
        json.dumps(
            {
                "groq": {"type": "api", "key": "dummy_from_auth"},
                "openai": {"type": "api", "key": "dummy_other_provider"},
            }
        ),
        encoding="utf-8",
    )
    adapter_auth = OpenCodeAdapter(
        egress_verifier=lambda _req, _cfg: None,
        opencode_exe="opencode",
        env_source={"COCKPIT_OPENCODE_ENABLED": "1", "GITHUB_TOKEN": "dummy_gh_must_not_leak"},
        host_auth_path=auth_file,
        runner=_runner,
    )
    adapter_auth.generate_proposal(
        _base_request(model="groq/openai/gpt-oss-20b", egress_mode="cloud_allowlisted")
    )
    assert "GROQ_API_KEY" not in captured_envs[-1]
    assert "GITHUB_TOKEN" not in captured_envs[-1]
    assert captured_auth_contents[-1] is None
    groq_opts_auth = captured_cfgs[-1]["provider"]["groq"]["options"]  # type: ignore[index]
    assert groq_opts_auth["apiKey"] != "dummy_from_auth"


def test_cloud_allowlisted_unmapped_provider_fails_closed(tmp_path: Path) -> None:
    auth_file = tmp_path / "host_auth.json"
    auth_file.write_text(json.dumps({"unknown_prov": {"key": "dummy_secret"}}), encoding="utf-8")
    captured_envs: list[dict[str, str]] = []

    def _runner(inv: OpenCodeInvocation) -> OpenCodeRawProcessResult:
        captured_envs.append(dict(inv.env))
        return OpenCodeRawProcessResult(exit_code=0, stdout_bytes=b"{}", stderr_bytes=b"", output_truncated=False)

    adapter = OpenCodeAdapter(
        egress_verifier=lambda _req, _cfg: None,
        opencode_exe="opencode",
        env_source={"COCKPIT_OPENCODE_ENABLED": "1", "GROQ_API_KEY": "dummy_must_not_leak"},
        host_auth_path=auth_file,
        runner=_runner,
    )
    with pytest.raises(OpenCodeAdapterError, match="não suportado|ausente"):
        adapter.generate_proposal(
            _base_request(model="unknown_prov/model-x", egress_mode="cloud_allowlisted")
        )
    assert captured_envs == []


def test_minimal_env_preserves_uppercase_comspec_systemroot_and_scoped_opencode_db(
    tmp_path: Path,
) -> None:
    import sqlite3

    db_path = tmp_path / "opencode.db"
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            """
            CREATE TABLE credential (
                id TEXT PRIMARY KEY,
                integration_id TEXT,
                label TEXT NOT NULL,
                value TEXT NOT NULL,
                connector_id TEXT,
                method_id TEXT,
                active INTEGER,
                time_created INTEGER NOT NULL,
                time_updated INTEGER NOT NULL
            );
            """
        )
        conn.execute(
            "INSERT INTO credential VALUES (?, ?, ?, ?, NULL, NULL, ?, ?, ?)",
            ("c1", "groq", "Groq", json.dumps({"key": "dummy_db_groq"}), 1, 100, 200),
        )
        conn.execute(
            "INSERT INTO credential VALUES (?, ?, ?, ?, NULL, NULL, ?, ?, ?)",
            ("c2", "openai", "OpenAI", json.dumps({"key": "dummy_db_openai"}), 1, 100, 200),
        )

    captured_envs: list[dict[str, str]] = []

    def _runner(inv: OpenCodeInvocation) -> OpenCodeRawProcessResult:
        captured_envs.append(dict(inv.env))
        return OpenCodeRawProcessResult(exit_code=0, stdout_bytes=b"{}", stderr_bytes=b"", output_truncated=False)

    adapter = OpenCodeAdapter(
        egress_verifier=lambda _req, _cfg: None,
        opencode_exe="opencode",
        env_source={
            "COCKPIT_OPENCODE_ENABLED": "1",
            "COMSPEC": r"C:\Windows\System32\cmd.exe",
            "SYSTEMROOT": r"C:\Windows",
        },
        host_auth_path=tmp_path / "auth.json",
        runner=_runner,
    )
    adapter.generate_proposal(
        _base_request(model="groq/openai/gpt-oss-20b", egress_mode="cloud_allowlisted")
    )
    env = captured_envs[-1]
    assert env.get("ComSpec") == r"C:\Windows\System32\cmd.exe"
    assert env.get("SystemRoot") == r"C:\Windows"
    assert "GROQ_API_KEY" not in env
    assert "OPENAI_API_KEY" not in env


def test_compute_proposal_request_hash_includes_repo_root_and_adapter_matches(
    tmp_path: Path,
) -> None:
    req_none = _base_request(repo_root=None)
    assert compute_proposal_request_hash(req_none) == compute_content_hash(
        req_none.model_dump(mode="json")
    )

    repo_a = tmp_path / "repo_a"
    repo_b = tmp_path / "repo_b"
    _init_git_repo(repo_a)
    _init_git_repo(repo_b)

    req_a = _base_request(repo_root=repo_a)
    req_b = _base_request(repo_root=repo_b)
    assert compute_proposal_request_hash(req_a) != compute_proposal_request_hash(req_none)
    assert compute_proposal_request_hash(req_a) != compute_proposal_request_hash(req_b)

    proposal_json = json.dumps(
        {
            "proposal_kind": "draft_plan",
            "proposed_plan": {"steps": ["Verificar hash canônico"]},
            "proposed_files": [],
        }
    )

    def _runner(_inv: OpenCodeInvocation) -> OpenCodeRawProcessResult:
        return OpenCodeRawProcessResult(
            exit_code=0,
            stdout_bytes=proposal_json.encode("utf-8"),
            stderr_bytes=b"",
            output_truncated=False,
            stream_readers_finished=True,
        )

    verified_hashes: list[str] = []

    def _asserting_egress_verifier(request: AgentProposalRequest, config_dict: dict[str, object]) -> None:
        if request.project_id != "prj_1" or request.model != req_none.model:
            raise OpenCodeEgressUnverifiedError("Metadados inesperados no egress_verifier.")
        perm = config_dict.get("permission")
        if (
            not isinstance(perm, dict)
            or perm.get("*") != "deny"
            or request.model not in json.dumps(config_dict)
        ):
            raise OpenCodeEgressUnverifiedError("Configuração restritiva inválida no egress_verifier.")
        verified_hashes.append(compute_proposal_request_hash(request))

    adapter = OpenCodeAdapter(
        egress_verifier=_asserting_egress_verifier,
        opencode_exe="opencode",
        env_source={"COCKPIT_OPENCODE_ENABLED": "1"},
        runner=_runner,
    )
    res_none = adapter.generate_proposal(req_none)
    res_a = adapter.generate_proposal(req_a)
    assert res_none.request_hash == compute_proposal_request_hash(req_none)
    assert res_a.request_hash == compute_proposal_request_hash(req_a)
    assert res_a.observable_repo_integrity_verified is True
    assert verified_hashes == [
        compute_proposal_request_hash(req_none),
        compute_proposal_request_hash(req_a),
    ]


def test_prompt_declares_exact_json_schema_types_and_invokes_real_egress_verifier() -> None:
    captured_cmds: list[list[str]] = []
    verifier_calls: list[str] = []

    def _real_verifier(request: AgentProposalRequest, config_dict: dict[str, object]) -> None:
        if not request.model.strip():
            raise OpenCodeEgressUnverifiedError("Modelo ausente no request.")
        agent_cfg = config_dict.get("agent")
        if not isinstance(agent_cfg, dict) or "cockpit_proposal_only" not in agent_cfg:
            raise OpenCodeEgressUnverifiedError("Configuração restritiva ausente.")
        verifier_calls.append(request.model)

    def _runner(inv: OpenCodeInvocation) -> OpenCodeRawProcessResult:
        captured_cmds.append(list(inv.cmd))
        payload = json.dumps(
            {
                "proposal_kind": "draft_plan",
                "proposed_plan": {"steps": ["Gerar proposta"]},
                "proposed_patch_summary": None,
                "proposed_files": ["src/a.py"],
            }
        )
        return OpenCodeRawProcessResult(
            exit_code=0,
            stdout_bytes=payload.encode("utf-8"),
            stderr_bytes=b"",
            output_truncated=False,
            stream_readers_finished=True,
        )

    adapter = OpenCodeAdapter(
        egress_verifier=_real_verifier,
        opencode_exe="opencode",
        env_source={"COCKPIT_OPENCODE_ENABLED": "1"},
        runner=_runner,
    )
    res = adapter.generate_proposal(_base_request())
    assert res.status == AgentProposalStatus.PROPOSAL_READY
    assert len(verifier_calls) == 1
    assert len(captured_cmds) == 1
    prompt_arg = captured_cmds[0][-1]
    assert "proposal_kind" in prompt_arg
    assert '"draft_plan"' in prompt_arg
    assert '"patch_proposal"' in prompt_arg
    assert "proposed_plan" in prompt_arg
    assert "objeto JSON" in prompt_arg
    assert "nunca uma lista" in prompt_arg
    assert "proposed_patch_summary" in prompt_arg
    assert "string de texto" in prompt_arg
    assert "proposed_files" in prompt_arg
    assert "lista JSON de strings" in prompt_arg
    assert "nunca lista de objetos" in prompt_arg


def test_ndjson_wave5_4b3_schema_contract_rejects_list_plan_or_object_files_and_accepts_valid_contract() -> None:
    def _wrap_ndjson(inner_obj: dict[str, object]) -> bytes:
        return "\n".join(
            [
                json.dumps({"type": "step_start", "part": {"type": "step-start"}}),
                json.dumps(
                    {
                        "type": "text",
                        "part": {"type": "text", "text": json.dumps(inner_obj)},
                    }
                ),
                json.dumps(
                    {"type": "step_finish", "part": {"type": "step-finish", "reason": "stop"}}
                ),
            ]
        ).encode("utf-8")

    def _make_verifier(calls: list[str]):
        def _real_verifier(request: AgentProposalRequest, config_dict: dict[str, object]) -> None:
            if not request.model.strip() or not isinstance(config_dict.get("permission"), dict):
                raise OpenCodeEgressUnverifiedError("Contrato inválido no egress_verifier.")
            calls.append(request.model)

        return _real_verifier

    invalid_cases = [
        {
            "proposal_kind": "draft_plan",
            "proposed_plan": ["passo 1"],
            "proposed_files": [{"path": "src/allowed/wave5_4b3_out.py"}],
        },
        {
            "proposal_kind": "draft_plan",
            "proposed_plan": {"steps": ["passo 1"]},
            "proposed_files": [{"path": "src/allowed/wave5_4b3_out.py"}],
        },
        {
            "proposal_kind": "draft_plan",
            "proposed_plan": ["passo 1"],
            "proposed_files": ["src/allowed/wave5_4b3_out.py"],
        },
    ]

    for case in invalid_cases:
        calls: list[str] = []
        ndjson_bytes = _wrap_ndjson(case)
        adapter = OpenCodeAdapter(
            egress_verifier=_make_verifier(calls),
            opencode_exe="opencode",
            env_source={"COCKPIT_OPENCODE_ENABLED": "1"},
            runner=lambda _inv, b=ndjson_bytes: OpenCodeRawProcessResult(
                exit_code=0,
                stdout_bytes=b,
                stderr_bytes=b"",
                output_truncated=False,
                stream_readers_finished=True,
            ),
        )
        res = adapter.generate_proposal(_base_request())
        assert len(calls) == 1
        assert res.status == AgentProposalStatus.INVALID_OUTPUT

    valid_case = {
        "proposal_kind": "draft_plan",
        "proposed_plan": {"steps": ["Gravar marcador em src/allowed/wave5_4b3_out.py"]},
        "proposed_patch_summary": None,
        "proposed_files": ["src/allowed/wave5_4b3_out.py"],
    }
    valid_calls: list[str] = []
    adapter_ok = OpenCodeAdapter(
        egress_verifier=_make_verifier(valid_calls),
        opencode_exe="opencode",
        env_source={"COCKPIT_OPENCODE_ENABLED": "1"},
        runner=lambda _inv: OpenCodeRawProcessResult(
            exit_code=0,
            stdout_bytes=_wrap_ndjson(valid_case),
            stderr_bytes=b"",
            output_truncated=False,
            stream_readers_finished=True,
        ),
    )
    res_ok = adapter_ok.generate_proposal(_base_request())
    assert len(valid_calls) == 1
    assert res_ok.status == AgentProposalStatus.PROPOSAL_READY
    assert isinstance(res_ok.proposed_plan, dict)
    assert res_ok.proposed_files == ["src/allowed/wave5_4b3_out.py"]
    assert res_ok.execution_kind == "proposal_only"
    assert res_ok.mission_completed is False


def _seed_opencode_db(db_path: Path, rows: list[tuple[str, str, str, int, int]]) -> None:
    import sqlite3

    with sqlite3.connect(db_path) as conn:
        conn.execute(
            """
            CREATE TABLE credential (
                id TEXT PRIMARY KEY,
                integration_id TEXT,
                label TEXT NOT NULL,
                value TEXT NOT NULL,
                connector_id TEXT,
                method_id TEXT,
                active INTEGER,
                time_created INTEGER NOT NULL,
                time_updated INTEGER NOT NULL
            );
            """
        )
        for cid, integration_id, value, active, time_updated in rows:
            conn.execute(
                "INSERT INTO credential VALUES (?, ?, ?, ?, NULL, NULL, ?, ?, ?)",
                (cid, integration_id, integration_id, value, active, 100, time_updated),
            )


def _ndjson_proposal_bytes(payload: dict[str, object]) -> bytes:
    return "\n".join(
        [
            json.dumps({"type": "text", "part": {"text": json.dumps(payload)}}),
            json.dumps(
                {
                    "type": "step_finish",
                    "part": {
                        "reason": "stop",
                        "cost": 0.0,
                        "tokens": {"input": 1, "output": 1, "reasoning": 0, "cache": {"read": 0, "write": 0}},
                    },
                }
            ),
        ]
    ).encode("utf-8")


def _asserting_cloud_verifier(verified: list[str]):
    def _verify(request: AgentProposalRequest, config_dict: dict[str, object]) -> None:
        assert request.egress_mode == "cloud_allowlisted"
        assert isinstance(config_dict, dict)
        verified.append(request.envelope_id)

    return _verify


def test_credential_precedence_env_over_opencode_db_over_auth_json(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import cockpit.services.opencode_adapter as oa

    auth_file = tmp_path / "auth.json"
    auth_file.write_text(json.dumps({"openrouter": {"key": "sk-or-from-auth-json"}}), encoding="utf-8")
    _seed_opencode_db(
        tmp_path / "opencode.db",
        [("c1", "openrouter", json.dumps({"key": "sk-or-from-opencode-db"}), 1, 200)],
    )
    host_env = {"COCKPIT_OPENCODE_ENABLED": "1", "OPENROUTER_API_KEY": "sk-or-from-env"}

    resolved = oa._resolve_trusted_provider_credential(
        host_env=host_env,
        model="openrouter/anthropic/claude-haiku-5.5",
        egress_mode="cloud_allowlisted",
        host_auth_path=auth_file,
    )
    assert resolved == "sk-or-from-env"

    captured_real_creds: list[str] = []
    orig_proxy = oa.LocalCredentialEgressProxy

    class _SpyProxy(orig_proxy):
        def __init__(self, *args, **kwargs):
            captured_real_creds.append(kwargs["real_credential"])
            super().__init__(*args, **kwargs)

    verifier_calls: list[str] = []
    proposal_json = json.dumps(
        {"proposal_kind": "draft_plan", "proposed_plan": {"steps": ["ok"]}, "proposed_files": []}
    )
    with monkeypatch.context() as mp:
        mp.setattr(oa, "LocalCredentialEgressProxy", _SpyProxy)
        adapter = OpenCodeAdapter(
            egress_verifier=_asserting_cloud_verifier(verifier_calls),
            opencode_exe="opencode",
            env_source=host_env,
            host_auth_path=auth_file,
            runner=lambda _inv: OpenCodeRawProcessResult(
                exit_code=0,
                stdout_bytes=_ndjson_proposal_bytes(json.loads(proposal_json)),
                stderr_bytes=b"",
                output_truncated=False,
                stream_readers_finished=True,
            ),
        )
        res = adapter.generate_proposal(
            _base_request(model="openrouter/anthropic/claude-haiku-5.5", egress_mode="cloud_allowlisted")
        )
    assert res.status == AgentProposalStatus.PROPOSAL_READY
    assert verifier_calls == ["env_1"]
    assert captured_real_creds == ["sk-or-from-env"]


def test_credential_precedence_active_opencode_db_newest_over_auth_json(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import cockpit.services.opencode_adapter as oa

    auth_file = tmp_path / "auth.json"
    auth_file.write_text(json.dumps({"openrouter": {"key": "sk-or-from-auth-json"}}), encoding="utf-8")
    _seed_opencode_db(
        tmp_path / "opencode.db",
        [
            ("c_old", "openrouter", json.dumps({"key": "sk-or-db-older"}), 1, 150),
            ("c_new", "openrouter", json.dumps({"key": "sk-or-db-newest"}), 1, 300),
            ("c_inact", "openrouter", json.dumps({"key": "sk-or-db-inactive"}), 0, 500),
        ],
    )
    host_env = {"COCKPIT_OPENCODE_ENABLED": "1"}

    resolved = oa._resolve_trusted_provider_credential(
        host_env=host_env,
        model="openrouter/anthropic/claude-haiku-5.5",
        egress_mode="cloud_allowlisted",
        host_auth_path=auth_file,
    )
    assert resolved == "sk-or-db-newest"

    captured_real_creds: list[str] = []
    orig_proxy = oa.LocalCredentialEgressProxy

    class _SpyProxy(orig_proxy):
        def __init__(self, *args, **kwargs):
            captured_real_creds.append(kwargs["real_credential"])
            super().__init__(*args, **kwargs)

    verifier_calls: list[str] = []
    with monkeypatch.context() as mp:
        mp.setattr(oa, "LocalCredentialEgressProxy", _SpyProxy)
        adapter = OpenCodeAdapter(
            egress_verifier=_asserting_cloud_verifier(verifier_calls),
            opencode_exe="opencode",
            env_source=host_env,
            host_auth_path=auth_file,
            runner=lambda _inv: OpenCodeRawProcessResult(
                exit_code=0,
                stdout_bytes=_ndjson_proposal_bytes(
                    {"proposal_kind": "draft_plan", "proposed_plan": {"steps": ["ok"]}, "proposed_files": []}
                ),
                stderr_bytes=b"",
                output_truncated=False,
                stream_readers_finished=True,
            ),
        )
        res = adapter.generate_proposal(
            _base_request(model="openrouter/anthropic/claude-haiku-5.5", egress_mode="cloud_allowlisted")
        )
    assert res.status == AgentProposalStatus.PROPOSAL_READY
    assert verifier_calls == ["env_1"]
    assert captured_real_creds == ["sk-or-db-newest"]


def test_credential_fallback_to_auth_json_when_db_has_only_inactive_or_other_provider(
    tmp_path: Path,
) -> None:
    import cockpit.services.opencode_adapter as oa

    auth_file = tmp_path / "auth.json"
    auth_file.write_text(json.dumps({"openrouter": {"key": "sk-or-legacy-auth"}}), encoding="utf-8")
    _seed_opencode_db(
        tmp_path / "opencode.db",
        [
            ("c_inact", "openrouter", json.dumps({"key": "sk-or-db-inactive"}), 0, 500),
            ("c_other", "openai", json.dumps({"key": "sk-openai-active"}), 1, 600),
        ],
    )
    resolved = oa._resolve_trusted_provider_credential(
        host_env={"COCKPIT_OPENCODE_ENABLED": "1"},
        model="openrouter/anthropic/claude-haiku-5.5",
        egress_mode="cloud_allowlisted",
        host_auth_path=auth_file,
    )
    assert resolved == "sk-or-legacy-auth"


@pytest.mark.parametrize(
    ("bad_cred", "distinctive_token", "expected_reason"),
    [
        ("sk-or-internal space-9911", "9911", "exige caracteres ASCII imprimíveis"),
        (" sk-or-edge-space-9922", "9922", "contém espaços ou quebras de linha nas bordas"),
        ("sk-or-edge-crlf-9933\r\n", "9933", "contém espaços ou quebras de linha nas bordas"),
        ("sk-or-mid\nnewline-9944", "9944", "exige caracteres ASCII imprimíveis"),
        ('"sk-or-double-quote-9955"', "9955", "contém aspas delimitadoras"),
        ("'sk-or-single-quote-9966'", "9966", "contém aspas delimitadoras"),
        ("sk-or-non-ascii-é-9977", "9977", "exige caracteres ASCII imprimíveis"),
        ("sk-or-nul-\x00-9988", "9988", "exige caracteres ASCII imprimíveis"),
    ],
)
@pytest.mark.parametrize("source_kind", ["env", "opencode_db"])
def test_malformed_credential_fails_fast_without_fallback_proxy_or_secret_leak(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    bad_cred: str,
    distinctive_token: str,
    expected_reason: str,
    source_kind: str,
) -> None:
    import cockpit.services.opencode_adapter as oa

    auth_file = tmp_path / "auth.json"
    auth_file.write_text(json.dumps({"openrouter": {"key": "sk-or-valid-legacy-fallback"}}), encoding="utf-8")

    host_env: dict[str, str] = {"COCKPIT_OPENCODE_ENABLED": "1"}
    if source_kind == "env":
        host_env["OPENROUTER_API_KEY"] = bad_cred
    else:
        _seed_opencode_db(
            tmp_path / "opencode.db",
            [("c_bad", "openrouter", json.dumps({"key": bad_cred}), 1, 500)],
        )

    proxy_instantiations = [0]
    runner_calls = [0]

    class _CountingProxy(oa.LocalCredentialEgressProxy):
        def __init__(self, *args, **kwargs):
            proxy_instantiations[0] += 1
            super().__init__(*args, **kwargs)

    verifier_calls: list[str] = []
    with monkeypatch.context() as mp:
        mp.setattr(oa, "LocalCredentialEgressProxy", _CountingProxy)
        adapter = OpenCodeAdapter(
            egress_verifier=_asserting_cloud_verifier(verifier_calls),
            opencode_exe="opencode",
            env_source=host_env,
            host_auth_path=auth_file,
            runner=lambda _inv: (
                runner_calls.__setitem__(0, runner_calls[0] + 1)
                or OpenCodeRawProcessResult(exit_code=0, stdout_bytes=b"{}", stderr_bytes=b"", output_truncated=False)
            ),
        )
        with pytest.raises(OpenCodeAdapterError) as exc_info:
            adapter.generate_proposal(
                _base_request(model="openrouter/anthropic/claude-haiku-5.5", egress_mode="cloud_allowlisted")
            )

    err_msg = str(exc_info.value)
    assert expected_reason in err_msg
    assert distinctive_token not in err_msg
    assert "sk-or-" not in err_msg
    assert proxy_instantiations[0] == 0
    assert runner_calls[0] == 0
    assert verifier_calls == ["env_1"]


@pytest.mark.parametrize(
    ("db_raw_value", "expected_reason"),
    [
        (b"\x00\x01\x02\x03", "está vazia ou em formato inválido"),
        (None, "está vazia ou em formato inválido"),
        ("", "está vazia ou em formato inválido"),
        ("   \t\n", "está vazia ou em formato inválido"),
        ('{"key": "sk-or-truncated', "contém JSON inválido"),
        ("[1, 2, 3]", "deve ser objeto JSON com campo 'key'"),
        ("null", "deve ser objeto JSON com campo 'key'"),
        ("12345", "deve ser objeto JSON com campo 'key'"),
        ("-1", "deve ser objeto JSON com campo 'key'"),
        ("1.5", "deve ser objeto JSON com campo 'key'"),
        ("1e5", "deve ser objeto JSON com campo 'key'"),
        ("true", "deve ser objeto JSON com campo 'key'"),
        ("false", "deve ser objeto JSON com campo 'key'"),
        ('"sk-or-bare-json-str-9001"', "deve ser objeto JSON com campo 'key'"),
        (json.dumps({"accessToken": "oauth-secret-9002"}), "não possui campo 'key' string não vazia"),
        (json.dumps({"key": ""}), "não possui campo 'key' string não vazia"),
        (json.dumps({"key": "   "}), "não possui campo 'key' string não vazia"),
    ],
)
def test_opencode_db_active_invalid_row_fails_closed_without_auth_json_fallback(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    db_raw_value: object,
    expected_reason: str,
) -> None:
    import sqlite3

    import cockpit.services.opencode_adapter as oa

    auth_file = tmp_path / "auth.json"
    auth_file.write_text(json.dumps({"openrouter": {"key": "sk-or-valid-legacy-fallback"}}), encoding="utf-8")
    db_path = tmp_path / "opencode.db"
    if db_raw_value is None:
        with sqlite3.connect(db_path) as conn:
            conn.execute(
                "CREATE TABLE credential (id TEXT PRIMARY KEY, integration_id TEXT, value TEXT, active INTEGER, time_updated INTEGER);"
            )
            conn.execute(
                "INSERT INTO credential VALUES (?, ?, NULL, ?, ?);",
                ("c_null", "openrouter", 1, 500),
            )
    else:
        _seed_opencode_db(db_path, [("c_invalid", "openrouter", db_raw_value, 1, 500)])  # type: ignore[list-item]

    proxy_instantiations = [0]
    runner_calls = [0]

    class _CountingProxy(oa.LocalCredentialEgressProxy):
        def __init__(self, *args, **kwargs):
            proxy_instantiations[0] += 1
            super().__init__(*args, **kwargs)

    verifier_calls: list[str] = []
    with monkeypatch.context() as mp:
        mp.setattr(oa, "LocalCredentialEgressProxy", _CountingProxy)
        adapter = OpenCodeAdapter(
            egress_verifier=_asserting_cloud_verifier(verifier_calls),
            opencode_exe="opencode",
            env_source={"COCKPIT_OPENCODE_ENABLED": "1"},
            host_auth_path=auth_file,
            runner=lambda _inv: (
                runner_calls.__setitem__(0, runner_calls[0] + 1)
                or OpenCodeRawProcessResult(exit_code=0, stdout_bytes=b"{}", stderr_bytes=b"", output_truncated=False)
            ),
        )
        with pytest.raises(OpenCodeAdapterError) as exc_info:
            adapter.generate_proposal(
                _base_request(model="openrouter/anthropic/claude-haiku-5.5", egress_mode="cloud_allowlisted")
            )

    err_msg = str(exc_info.value)
    assert expected_reason in err_msg
    assert "oauth-secret-9002" not in err_msg
    assert "9001" not in err_msg
    assert "sk-or-" not in err_msg
    assert proxy_instantiations[0] == 0
    assert runner_calls[0] == 0
    assert verifier_calls == ["env_1"]


def test_corrupted_opencode_db_fails_closed_without_auth_json_fallback(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import cockpit.services.opencode_adapter as oa

    auth_file = tmp_path / "auth.json"
    auth_file.write_text(json.dumps({"openrouter": {"key": "sk-or-valid-legacy-fallback"}}), encoding="utf-8")
    (tmp_path / "opencode.db").write_bytes(b"NOT A VALID SQLITE DATABASE HEADER\x00\xff")

    proxy_instantiations = [0]
    runner_calls = [0]

    class _CountingProxy(oa.LocalCredentialEgressProxy):
        def __init__(self, *args, **kwargs):
            proxy_instantiations[0] += 1
            super().__init__(*args, **kwargs)

    verifier_calls: list[str] = []
    with monkeypatch.context() as mp:
        mp.setattr(oa, "LocalCredentialEgressProxy", _CountingProxy)
        adapter = OpenCodeAdapter(
            egress_verifier=_asserting_cloud_verifier(verifier_calls),
            opencode_exe="opencode",
            env_source={"COCKPIT_OPENCODE_ENABLED": "1"},
            host_auth_path=auth_file,
            runner=lambda _inv: (
                runner_calls.__setitem__(0, runner_calls[0] + 1)
                or OpenCodeRawProcessResult(exit_code=0, stdout_bytes=b"{}", stderr_bytes=b"", output_truncated=False)
            ),
        )
        with pytest.raises(OpenCodeAdapterError, match="inválido ou corrompido"):
            adapter.generate_proposal(
                _base_request(model="openrouter/anthropic/claude-haiku-5.5", egress_mode="cloud_allowlisted")
            )

    assert proxy_instantiations[0] == 0
    assert runner_calls[0] == 0
    assert verifier_calls == ["env_1"]


def test_auth_json_invalid_utf8_fails_closed(tmp_path: Path) -> None:
    import cockpit.services.opencode_adapter as oa

    auth_file = tmp_path / "auth.json"
    auth_file.write_bytes(b"\xff\xfe\xfd\x80invalid-utf8")

    with pytest.raises(OpenCodeAdapterError, match="auth.json inválido ou ilegível"):
        oa._resolve_trusted_provider_credential(
            host_env={"COCKPIT_OPENCODE_ENABLED": "1"},
            model="openrouter/anthropic/claude-haiku-5.5",
            egress_mode="cloud_allowlisted",
            host_auth_path=auth_file,
        )


@pytest.mark.parametrize("empty_val", ["", "   \t\n"])
def test_scoped_env_explicit_empty_value_fails_closed_without_db_or_auth_fallback(
    tmp_path: Path,
    empty_val: str,
) -> None:
    import cockpit.services.opencode_adapter as oa

    auth_file = tmp_path / "auth.json"
    auth_file.write_text(json.dumps({"openrouter": {"key": "sk-or-valid-legacy-fallback"}}), encoding="utf-8")
    _seed_opencode_db(
        tmp_path / "opencode.db",
        [("c_ok", "openrouter", json.dumps({"key": "sk-or-valid-db-fallback"}), 1, 500)],
    )

    with pytest.raises(OpenCodeAdapterError, match="está vazia ou inválida"):
        oa._resolve_trusted_provider_credential(
            host_env={"COCKPIT_OPENCODE_ENABLED": "1"},
            scoped_env={"OPENROUTER_API_KEY": empty_val},
            model="openrouter/anthropic/claude-haiku-5.5",
            egress_mode="cloud_allowlisted",
            host_auth_path=auth_file,
        )


def test_cli_version_detection_caches_by_stat_and_handles_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import subprocess

    import cockpit.services.opencode_adapter as oa

    fake_exe = tmp_path / "opencode.exe"
    fake_exe.write_bytes(b"MZ-fake-binary-v1")

    calls: list[list[str]] = []

    def _ok_run(cmd, **kwargs):
        assert "OPENROUTER_API_KEY" not in kwargs["env"]
        assert kwargs["stdin"] is subprocess.DEVNULL
        calls.append(list(cmd))
        return subprocess.CompletedProcess(cmd, 0, stdout="\nopencode v2.3.0\n", stderr="")

    with monkeypatch.context() as mp:
        mp.setattr(oa, "_CLI_VERSION_CACHE", {})
        mp.setattr(oa.subprocess, "run", _ok_run)
        v1 = oa._detect_opencode_cli_version(str(fake_exe), {"PATH": str(tmp_path), "OPENROUTER_API_KEY": "secret"})
        v2 = oa._detect_opencode_cli_version(str(fake_exe), {"PATH": str(tmp_path)})
        assert v1 == "opencode v2.3.0"
        assert v2 == "opencode v2.3.0"
        assert len(calls) == 1

    def _fail_run(cmd, **_kwargs):
        raise subprocess.TimeoutExpired(cmd, 5)

    with monkeypatch.context() as mp:
        mp.setattr(oa, "_CLI_VERSION_CACHE", {})
        mp.setattr(oa.subprocess, "run", _fail_run)
        v_err = oa._detect_opencode_cli_version(str(fake_exe), {"PATH": str(tmp_path)})
        assert v_err == ""


def test_opencode_run_command_includes_deterministic_title(tmp_path: Path) -> None:
    captured_cmds: list[list[str]] = []
    verifier_calls: list[str] = []

    def _local_verifier(req, _cfg) -> None:
        assert req.egress_mode == "local_only"
        verifier_calls.append(req.envelope_id)

    def _spy_runner(inv):
        captured_cmds.append(list(inv.cmd))
        return OpenCodeRawProcessResult(
            exit_code=0,
            stdout_bytes=_ndjson_proposal_bytes(
                {"proposal_kind": "draft_plan", "proposed_plan": {"steps": ["ok"]}, "proposed_files": []}
            ),
            stderr_bytes=b"",
            output_truncated=False,
            cli_version="opencode v2.3.0",
            stream_readers_finished=True,
        )

    adapter = OpenCodeAdapter(
        egress_verifier=_local_verifier,
        opencode_exe="opencode",
        env_source={"COCKPIT_OPENCODE_ENABLED": "1"},
        runner=_spy_runner,
    )
    res = adapter.generate_proposal(_base_request(egress_mode="local_only"))
    assert res.status == AgentProposalStatus.PROPOSAL_READY
    assert verifier_calls == ["env_1"]
    assert len(captured_cmds) == 1
    cmd = captured_cmds[0]
    assert "--title" in cmd
    title_idx = cmd.index("--title")
    assert cmd[title_idx + 1] == "cockpit-proposal"
