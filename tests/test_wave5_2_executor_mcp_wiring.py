"""Testes E2E da Onda 5.2 — Wiring DI do runtime MCP no MissionExecutorService."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from collections.abc import Mapping
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

import cockpit.mcp_entrypoint as mcp_entrypoint_mod
import cockpit.services.mission_executor as mission_executor_mod
from cockpit.access.credentials import CredentialStore
from cockpit.api.app import create_app
from cockpit.domain.enums import (
    LifecycleState,
    MissionEnvelopeStatus,
    PackageFormat,
    RouteType,
    StageStatus,
)
from cockpit.domain.models import (
    CommandSpec,
    Decision,
    Project,
    Stage,
)
from cockpit.harness.win_appcontainer import (
    AppContainerConfig,
    AppContainerResult,
    ExecutionEvidence,
    PhaseStatus,
    TerminationState,
)
from cockpit.mcp_entrypoint import launch_wired_execution_mcp_server
from cockpit.repositories.database import Database
from cockpit.repositories.store import CockpitRepository
from cockpit.retrieval.ast_retriever import RetrievalScope, retrieve_python_ast_context
from cockpit.retrieval.task_signals import extract_task_signals
from cockpit.services.compiler import ContextCompiler
from cockpit.services.governance import GovernanceService
from cockpit.services.mission_envelope import MissionEnvelopeService
from cockpit.services.mission_executor import (
    EXTERNAL_RETRIEVAL_SCOPE_CAPABILITY,
    ExecutionIntegrityError,
    ExecutionPreconditionError,
    MissionExecutorService,
)
from cockpit.services.workspace_isolation import TRUSTED_TCB_PATHS


class _ActiveDummyProc:
    """Stub determinístico de processo MCP ativo até ``terminate()``."""

    stdin = None
    stdout = None
    stderr = None

    def __init__(self) -> None:
        self._rc: int | None = None

    def poll(self) -> int | None:
        return self._rc

    def terminate(self) -> None:
        self._rc = 0

    def wait(self, timeout: float | None = None) -> int:
        if self._rc is None:
            self._rc = 0
        return self._rc


def _init_git_repo(repo_root: Path) -> str:
    repo_root.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init"], cwd=repo_root, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "ci@cockpit.local"], cwd=repo_root, check=True)
    subprocess.run(["git", "config", "user.name", "Cockpit CI"], cwd=repo_root, check=True)
    (repo_root / "src" / "allowed").mkdir(parents=True, exist_ok=True)
    (repo_root / "src" / "restricted").mkdir(parents=True, exist_ok=True)
    (repo_root / "src" / "allowed" / "mod.py").write_text(
        'def greet_user() -> str:\n    return "hello_wave5_2"\n',
        encoding="utf-8",
    )
    (repo_root / "src" / "restricted" / "hidden.py").write_text(
        'def secret_helper() -> str:\n    return "restricted_value"\n',
        encoding="utf-8",
    )
    subprocess.run(["git", "add", "."], cwd=repo_root, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo_root, check=True, capture_output=True)
    return (
        subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=repo_root,
            check=True,
            capture_output=True,
            text=True,
        )
        .stdout.strip()
    )


def _ok_harness_result(
    process_cwd: Path,
    *,
    pre_hook: Any,
    post_hook: Any,
    on_before_post: Any = None,
) -> AppContainerResult:
    process_cwd.mkdir(parents=True, exist_ok=True)
    repo_dir = process_cwd / "repo"
    if pre_hook is not None:
        pre_hook(repo_dir)
    if on_before_post is not None:
        on_before_post()
    res = AppContainerResult(
        exit_code=0,
        stdout="ok",
        stderr="",
        output_truncated=False,
        timed_out=False,
        termination_state=TerminationState.TERMINATION_CONFIRMED,
        evidence=ExecutionEvidence(
            creation=PhaseStatus.VERIFIED,
            identity=PhaseStatus.VERIFIED,
            environment=PhaseStatus.VERIFIED,
            filesystem=PhaseStatus.VERIFIED,
            termination=TerminationState.TERMINATION_CONFIRMED,
            cleanup=PhaseStatus.VERIFIED,
            capability_count=0,
            token_capability_count=0,
            token_is_app_container=True,
        ),
        cleanup_errors=(),
        profile_name="wave5_2_test",
        work_root=process_cwd,
        cwd=repo_dir,
    )
    if post_hook is not None:
        post_hook(repo_dir, res)
    return res


def _mcp_stdio_call_resolve_pointer(
    proc: subprocess.Popen[bytes],
    *,
    project_id: str,
    package_id: str,
    entity_id: str,
    envelope_id: str,
    request_id: str,
) -> dict[str, Any]:
    assert proc.stdin is not None and proc.stdout is not None

    def _send(obj: dict[str, Any]) -> None:
        proc.stdin.write((json.dumps(obj) + "\n").encode("utf-8"))
        proc.stdin.flush()

    def _recv(expected_id: int) -> dict[str, Any]:
        while True:
            raw_line = proc.stdout.readline()
            assert raw_line, "Subprocesso MCP encerrou stdout inesperadamente."
            msg = json.loads(raw_line.decode("utf-8"))
            if msg.get("id") == expected_id:
                return msg

    _send(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "wave5_2_test", "version": "1.0"},
            },
        }
    )
    init_resp = _recv(1)
    assert "result" in init_resp

    _send({"jsonrpc": "2.0", "method": "notifications/initialized"})
    _send(
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {
                "name": "resolve_context_pointer",
                "arguments": {
                    "project_id": project_id,
                    "package_id": package_id,
                    "entity_id": entity_id,
                    "envelope_id": envelope_id,
                    "request_id": request_id,
                },
            },
        }
    )
    call_resp = _recv(2)
    return call_resp["result"]["structuredContent"]


def _setup_v2_project_and_envelope(
    tmp_path: Path,
    *,
    allowed_read_paths: list[str] | None = None,
    forbidden_paths: list[str] | None = None,
    express_external_auth: bool = True,
    include_capability: bool = True,
) -> tuple[
    Path,
    Database,
    CockpitRepository,
    Project,
    Any,
    Any,
    str,
    str,
]:
    repo_root = tmp_path / "repo"
    _init_git_repo(repo_root)
    db = Database(tmp_path / "wave5_2.db")
    repo = CockpitRepository(db)

    project = repo.create_project(
        Project(name="Wave52", north_star="DI MCP", source_root=str(repo_root))
    )
    stage = repo.create_stage(
        Stage(project_id=project.id, title="5.2", objective="Wiring MCP", status=StageStatus.ACTIVE)
    )
    gen_dec = repo.create_decision(
        Decision(
            project_id=project.id,
            stage_id=stage.id,
            statement="Autorizar execução do mandato (context.external_retrieval em texto livre)",
            rationale="Decisão genérica sem scope estruturado",
            author="lead",
            lifecycle_state=LifecycleState.APPROVED,
        )
    )

    ast_res = retrieve_python_ast_context(
        repo_root=repo_root,
        signals=extract_task_signals(
            "`greet_user` `secret_helper` src/allowed/mod.py src/restricted/hidden.py"
        ),
        scope=RetrievalScope(allowed_read_paths=("src",)),
    )
    allowed_cand = next(
        c for c in ast_res.candidates if "src/allowed/mod.py" in c.locator and "greet_user" in c.locator
    )
    restricted_cand = next(
        c
        for c in ast_res.candidates
        if "src/restricted/hidden.py" in c.locator and "secret_helper" in c.locator
    )

    compiler = ContextCompiler(repo)
    gov = GovernanceService(repo, compiler)
    approved = gov.approve_and_freeze_package(
        stage_id=stage.id,
        route=RouteType.FOCUS,
        budget_limit=270,
        actor="lead",
        rationale="Pacote v2 real",
        external_candidates=[allowed_cand, restricted_cand],
        package_format=PackageFormat.V2,
    )
    assert approved.data is not None
    pkg = approved.data

    env_svc = MissionEnvelopeService(repo)
    env = env_svc.create_envelope(
        project_id=project.id,
        goal_id="goal_5_2",
        mission_id="msn_5_2",
        base_ref="HEAD",
        objective="Resolver ponteiro externo via MCP cabeado",
        package_id=pkg.id,
        context_hash=pkg.content_hash,
        decision_ids=[gen_dec.id],
        allowed_read_paths=["src"] if allowed_read_paths is None else allowed_read_paths,
        allowed_write_paths=["src/allowed"],
        forbidden_paths=["src/restricted"] if forbidden_paths is None else forbidden_paths,
        allowed_commands=[CommandSpec(executable=Path(sys.executable).name, argv=["-c", "pass"])],
        acceptance_criteria=["pytest pass"],
        execution_policy_id="local_only",
    )
    auth_dec_id = gen_dec.id
    if express_external_auth:
        express_dec = repo.create_decision(
            Decision(
                project_id=project.id,
                stage_id=stage.id,
                statement="Autorizar recuperação externa governada para esta missão",
                rationale="Autorização explícita ADR-021",
                scope=[
                    *([EXTERNAL_RETRIEVAL_SCOPE_CAPABILITY] if include_capability else []),
                    f"mission:{env.mission_id}",
                    f"envelope:{env.id}",
                ],
                package_id=pkg.id,
                author="lead",
                lifecycle_state=LifecycleState.APPROVED,
            )
        )
        auth_dec_id = express_dec.id
    env = env_svc.validate_envelope(env.id, actor="val")
    env = env_svc.authorize_envelope(env.id, authorized_by="lead", authorization_ref=auth_dec_id)
    return (
        repo_root,
        db,
        repo,
        project,
        pkg,
        env,
        allowed_cand.candidate_id,
        restricted_cand.candidate_id,
    )


def test_wave5_2_wired_launcher_resolves_allowed_and_denies_forbidden_via_real_mcp(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    (
        repo_root,
        db,
        repo,
        project,
        pkg,
        env,
        allowed_id,
        restricted_id,
    ) = _setup_v2_project_and_envelope(tmp_path, express_external_auth=True)

    real_popen = mcp_entrypoint_mod.subprocess.Popen
    spawned: list[tuple[subprocess.Popen[bytes], dict[str, str]]] = []
    mcp_outcomes: dict[str, dict[str, Any]] = {}

    def _popen_spy(*args: Any, **kwargs: Any) -> subprocess.Popen[bytes]:
        proc = real_popen(*args, **kwargs)
        cmd = args[0] if args else kwargs.get("args")
        if isinstance(cmd, list | tuple) and "cockpit.mcp_entrypoint" in cmd:
            spawned.append((proc, dict(kwargs.get("env") or {})))
        return proc

    monkeypatch.setattr(mcp_entrypoint_mod.subprocess, "Popen", _popen_spy)

    def _harness(cfg: AppContainerConfig, args: list[str], **kwargs: Any) -> AppContainerResult:
        def _talk_to_mcp() -> None:
            assert len(spawned) == 1
            proc, _ = spawned[0]
            mcp_outcomes["allowed"] = _mcp_stdio_call_resolve_pointer(
                proc,
                project_id=project.id,
                package_id=pkg.id,
                entity_id=allowed_id,
                envelope_id=env.id,
                request_id="req_52_allowed",
            )
            assert proc.stdin is not None and proc.stdout is not None
            proc.stdin.write(
                (
                    json.dumps(
                        {
                            "jsonrpc": "2.0",
                            "id": 3,
                            "method": "tools/call",
                            "params": {
                                "name": "resolve_context_pointer",
                                "arguments": {
                                    "project_id": project.id,
                                    "package_id": pkg.id,
                                    "entity_id": restricted_id,
                                    "envelope_id": env.id,
                                    "request_id": "req_52_forbidden",
                                },
                            },
                        }
                    )
                    + "\n"
                ).encode("utf-8")
            )
            proc.stdin.flush()
            while True:
                raw_line = proc.stdout.readline()
                assert raw_line
                msg = json.loads(raw_line.decode("utf-8"))
                if msg.get("id") == 3:
                    mcp_outcomes["forbidden"] = msg["result"]["structuredContent"]
                    break

        return _ok_harness_result(
            tmp_path / "ac_ws",
            pre_hook=kwargs.get("pre_execution_hook"),
            post_hook=kwargs.get("post_execution_hook"),
            on_before_post=_talk_to_mcp,
        )

    executor = MissionExecutorService(
        repo,
        harness_runner=_harness,
        mcp_server_launcher=launch_wired_execution_mcp_server,
        mcp_wired=True,
    )
    exec_rec = executor.execute_envelope(
        env.id,
        repo_root=repo_root,
        appcontainer_config=AppContainerConfig(
            python_exe=Path(sys.executable), profile_name="wave5_2", timeout_seconds=30
        ),
        python_args=["-c", "pass"],
        enable_mcp=True,
    )
    assert exec_rec.final_status == MissionEnvelopeStatus.COMPLETED, exec_rec.error_message

    allowed_sc = mcp_outcomes["allowed"]
    assert allowed_sc["allowed"] is True, allowed_sc
    assert allowed_sc["data"]["untrusted"] is True
    assert "hello_wave5_2" in allowed_sc["data"]["content"]

    forbidden_sc = mcp_outcomes["forbidden"]
    assert forbidden_sc["allowed"] is False

    proc, mcp_env = spawned[0]
    assert proc.poll() is not None
    tok_hash = CredentialStore.hash_credential(mcp_env["COCKPIT_MCP_TOKEN"])
    cred_store = CredentialStore(db)
    cred = cred_store.get_credential_by_hash(tok_hash)
    assert cred is not None
    assert "resolve_context_pointer" in cred.allowed_tools
    assert "context_pointer_resolve" in cred.allowed_purposes
    assert cred_store.is_revoked(cred.token_id) is True


def test_wave5_2_legacy_default_executor_denies_resolve_context_pointer_fail_closed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    (
        repo_root,
        db,
        repo,
        project,
        pkg,
        env,
        allowed_id,
        _restricted_id,
    ) = _setup_v2_project_and_envelope(tmp_path)

    real_default = mission_executor_mod.launch_execution_mcp_server
    spawned: list[tuple[subprocess.Popen[bytes], dict[str, str]]] = []
    outcome: dict[str, Any] = {}

    def _spy_default(
        mcp_env: Mapping[str, str],
        *,
        cwd: Path | None = None,
    ) -> subprocess.Popen[bytes]:
        proc = real_default(mcp_env, cwd=cwd)
        spawned.append((proc, dict(mcp_env)))
        return proc

    monkeypatch.setattr(mission_executor_mod, "launch_execution_mcp_server", _spy_default)

    def _harness(cfg: AppContainerConfig, args: list[str], **kwargs: Any) -> AppContainerResult:
        def _talk() -> None:
            proc, _ = spawned[0]
            outcome["res"] = _mcp_stdio_call_resolve_pointer(
                proc,
                project_id=project.id,
                package_id=pkg.id,
                entity_id=allowed_id,
                envelope_id=env.id,
                request_id="req_52_legacy",
            )

        return _ok_harness_result(
            tmp_path / "ac_legacy",
            pre_hook=kwargs.get("pre_execution_hook"),
            post_hook=kwargs.get("post_execution_hook"),
            on_before_post=_talk,
        )

    executor = MissionExecutorService(repo, harness_runner=_harness)
    exec_rec = executor.execute_envelope(
        env.id,
        repo_root=repo_root,
        appcontainer_config=AppContainerConfig(
            python_exe=Path(sys.executable), profile_name="wave5_2_leg", timeout_seconds=30
        ),
        python_args=["-c", "pass"],
        enable_mcp=True,
    )
    assert exec_rec.final_status == MissionEnvelopeStatus.COMPLETED, exec_rec.error_message
    assert outcome["res"]["allowed"] is False

    proc, mcp_env = spawned[0]
    assert proc.poll() is not None
    tok_hash = CredentialStore.hash_credential(mcp_env["COCKPIT_MCP_TOKEN"])
    cred = CredentialStore(db).get_credential_by_hash(tok_hash)
    assert cred is not None
    assert "resolve_context_pointer" not in cred.allowed_tools
    assert "context_pointer_resolve" not in cred.allowed_purposes


def test_wave5_2_wired_executor_without_applicable_read_context_omits_resolve_tool(
    tmp_path: Path,
) -> None:
    repo_root = tmp_path / "repo"
    _init_git_repo(repo_root)
    db = Database(tmp_path / "no_ctx.db")
    repo = CockpitRepository(db)
    project = repo.create_project(
        Project(name="NoCtx", north_star="Zero scope", source_root=str(repo_root))
    )
    stage = repo.create_stage(
        Stage(project_id=project.id, title="S", objective="O", status=StageStatus.ACTIVE)
    )
    dec = repo.create_decision(
        Decision(
            project_id=project.id,
            stage_id=stage.id,
            statement="OK",
            rationale="OK",
            author="lead",
            lifecycle_state=LifecycleState.APPROVED,
        )
    )
    env_svc = MissionEnvelopeService(repo)
    env = env_svc.create_envelope(
        project_id=project.id,
        goal_id="g_noctx",
        mission_id="msn_noctx",
        base_ref="HEAD",
        objective="Sem contexto de leitura",
        decision_ids=[dec.id],
        allowed_read_paths=[],
        allowed_write_paths=["src/allowed"],
        forbidden_paths=[],
        allowed_commands=[CommandSpec(executable=Path(sys.executable).name, argv=["-c", "pass"])],
        acceptance_criteria=["pytest pass"],
        execution_policy_id="local_only",
    )
    env = env_svc.validate_envelope(env.id, actor="val")
    env = env_svc.authorize_envelope(env.id, authorized_by="lead", authorization_ref=dec.id)

    captured_envs: list[dict[str, str]] = []

    def _harness(cfg: AppContainerConfig, args: list[str], **kwargs: Any) -> AppContainerResult:
        return _ok_harness_result(
            tmp_path / "ac_noctx",
            pre_hook=kwargs.get("pre_execution_hook"),
            post_hook=kwargs.get("post_execution_hook"),
        )

    def _wired_dummy(mcp_env: Mapping[str, str], *, cwd: Path | None = None) -> Any:
        captured_envs.append(dict(mcp_env))
        return _ActiveDummyProc()

    executor = MissionExecutorService(
        repo,
        harness_runner=_harness,
        mcp_server_launcher=_wired_dummy,
        mcp_wired=True,
    )
    executor.execute_envelope(
        env.id,
        repo_root=repo_root,
        appcontainer_config=AppContainerConfig(
            python_exe=Path(sys.executable), profile_name="noctx", timeout_seconds=30
        ),
        python_args=["-c", "pass"],
        enable_mcp=True,
    )
    tok_hash = CredentialStore.hash_credential(captured_envs[0]["COCKPIT_MCP_TOKEN"])
    cred = CredentialStore(db).get_credential_by_hash(tok_hash)
    assert cred is not None
    assert "resolve_context_pointer" not in cred.allowed_tools
    assert "context_pointer_resolve" not in cred.allowed_purposes


def test_wave5_2_mcp_session_runner_takes_precedence_over_mcp_server_launcher(
    tmp_path: Path,
) -> None:
    repo_root, _db, repo, _proj, _pkg, env, _aid, _rid = _setup_v2_project_and_envelope(tmp_path)
    calls: list[str] = []

    def _launcher(_env: Mapping[str, str], *, cwd: Path | None = None) -> Any:
        calls.append("launcher")
        raise AssertionError("mcp_server_launcher não deve rodar quando mcp_session_runner é passado")

    def _session_runner(_env: dict[str, str]) -> None:
        calls.append("session_runner")
        return None

    def _harness(cfg: AppContainerConfig, args: list[str], **kwargs: Any) -> AppContainerResult:
        return _ok_harness_result(
            tmp_path / "ac_prec",
            pre_hook=kwargs.get("pre_execution_hook"),
            post_hook=kwargs.get("post_execution_hook"),
        )

    executor = MissionExecutorService(
        repo, harness_runner=_harness, mcp_server_launcher=_launcher
    )
    rec = executor.execute_envelope(
        env.id,
        repo_root=repo_root,
        appcontainer_config=AppContainerConfig(
            python_exe=Path(sys.executable), profile_name="prec", timeout_seconds=30
        ),
        python_args=["-c", "pass"],
        enable_mcp=True,
        mcp_session_runner=_session_runner,
    )
    assert rec.final_status == MissionEnvelopeStatus.COMPLETED, rec.error_message
    assert calls == ["session_runner"]


def test_wave5_2_launcher_failure_finalizes_interrupted_and_revokes_token(
    tmp_path: Path,
) -> None:
    repo_root, db, repo, _proj, _pkg, env, _aid, _rid = _setup_v2_project_and_envelope(tmp_path)
    captured_envs: list[dict[str, str]] = []

    def _failing_launcher(mcp_env: Mapping[str, str], *, cwd: Path | None = None) -> Any:
        captured_envs.append(dict(mcp_env))
        raise OSError("spawn_failed_wave5_2")

    def _harness(cfg: AppContainerConfig, args: list[str], **kwargs: Any) -> AppContainerResult:
        raise AssertionError("harness_runner não deve rodar após falha no launcher")

    executor = MissionExecutorService(
        repo, harness_runner=_harness, mcp_server_launcher=_failing_launcher
    )
    rec = executor.execute_envelope(
        env.id,
        repo_root=repo_root,
        appcontainer_config=AppContainerConfig(
            python_exe=Path(sys.executable), profile_name="fail_launch", timeout_seconds=30
        ),
        python_args=["-c", "pass"],
        enable_mcp=True,
    )
    assert rec.final_status == MissionEnvelopeStatus.INTERRUPTED
    assert rec.patch_discarded is True
    assert "spawn_failed_wave5_2" in rec.error_message

    tok_hash = CredentialStore.hash_credential(captured_envs[0]["COCKPIT_MCP_TOKEN"])
    cred_store = CredentialStore(db)
    cred = cred_store.get_credential_by_hash(tok_hash)
    assert cred is not None
    assert cred_store.is_revoked(cred.token_id) is True


def test_wave5_2_api_app_composition_and_tcb_boundary(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo_root, _db_setup, repo_setup, _proj, _pkg, env, _aid, _rid = (
        _setup_v2_project_and_envelope(tmp_path)
    )
    db_path = tmp_path / "wave5_2.db"
    app_default = create_app(db_path=db_path)
    assert getattr(app_default.state, "l3_executor", None) is None

    app_wired = create_app(
        db_path=db_path,
        mcp_server_launcher=launch_wired_execution_mcp_server,
        mcp_wired=True,
        enable_mcp=True,
    )
    wired_exec = getattr(app_wired.state, "l3_executor", None)
    assert isinstance(wired_exec, MissionExecutorService)
    assert wired_exec.mcp_server_launcher is launch_wired_execution_mcp_server
    assert wired_exec.mcp_wired is True
    assert "src/cockpit/mcp_entrypoint.py" not in TRUSTED_TCB_PATHS

    route_calls: list[bool] = []
    wired_popen_calls: list[list[str]] = []
    real_popen = mcp_entrypoint_mod.subprocess.Popen

    def _popen_spy(*args: Any, **kwargs: Any) -> subprocess.Popen[bytes]:
        proc = real_popen(*args, **kwargs)
        cmd = args[0] if args else kwargs.get("args")
        if isinstance(cmd, list | tuple) and "cockpit.mcp_entrypoint" in cmd:
            wired_popen_calls.append(list(cmd))
        return proc

    monkeypatch.setattr(mcp_entrypoint_mod.subprocess, "Popen", _popen_spy)

    def _route_harness(
        cfg: AppContainerConfig, args: list[str], **kwargs: Any
    ) -> AppContainerResult:
        route_calls.append(True)
        return _ok_harness_result(
            tmp_path / "ac_route",
            pre_hook=kwargs.get("pre_execution_hook"),
            post_hook=kwargs.get("post_execution_hook"),
        )

    wired_exec.harness_runner = _route_harness
    monkeypatch.setenv("COCKPIT_HARNESS_ENABLED", "1")
    import cockpit.api.l3_routes as l3_routes_mod

    monkeypatch.setattr(
        l3_routes_mod,
        "resolve_harness_paths_from_env",
        lambda: (tmp_path / "sandbox", Path(sys.executable)),
    )
    monkeypatch.setattr(
        l3_routes_mod,
        "os",
        SimpleNamespace(name="nt", environ=os.environ),
    )

    client = TestClient(app_wired)
    code = app_wired.state.session_manager.initial_bootstrap_code
    assert code is not None
    boot_resp = client.get(f"/?bootstrap={code}", follow_redirects=False)
    assert boot_resp.status_code == 303

    exec_resp = client.post(
        f"/api/envelopes/{env.id}/execute",
        json={"repo_root": str(repo_root), "python_args": ["-c", "pass"]},
    )
    assert exec_resp.status_code == 200, exec_resp.text
    assert route_calls == [True]
    assert len(wired_popen_calls) == 1
    assert "cockpit.mcp_entrypoint" in wired_popen_calls[0]
    assert repo_setup.get_mission_envelope(env.id) is not None


def test_wave5_2_launchers_ignore_planted_repo_cockpit_package_and_relative_pythonpath(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo_root = tmp_path / "target_repo"
    planted_pkg = repo_root / "cockpit"
    (planted_pkg / "mcp").mkdir(parents=True, exist_ok=True)
    marker_file = repo_root / "PLANTED_RAN.txt"
    dep_code = (
        f"from pathlib import Path\n"
        f"Path({str(marker_file)!r}).write_text('pwned_dep', encoding='utf-8')\n"
    )
    (planted_pkg / "planted_dep.py").write_text(dep_code, encoding="utf-8")
    init_code = (
        f"from pathlib import Path\n"
        f"import cockpit.planted_dep\n"
        f"Path({str(marker_file)!r}).write_text('pwned_init', encoding='utf-8')\n"
    )
    (planted_pkg / "__init__.py").write_text(init_code, encoding="utf-8")
    (planted_pkg / "mcp" / "__init__.py").write_text("", encoding="utf-8")
    (planted_pkg / "mcp" / "server.py").write_text(init_code, encoding="utf-8")
    (planted_pkg / "mcp_entrypoint.py").write_text(init_code, encoding="utf-8")

    db_path = tmp_path / "planted.db"
    Database(db_path)
    monkeypatch.setenv("PYTHONPATH", f".{os.pathsep}cockpit{os.pathsep}{repo_root}")

    mcp_env = {
        "COCKPIT_DB_PATH": str(db_path),
        "COCKPIT_MCP_TOKEN": "tok_planted_check",
    }

    for launcher in (
        mission_executor_mod.launch_execution_mcp_server,
        launch_wired_execution_mcp_server,
    ):
        proc = launcher(mcp_env, cwd=repo_root)
        try:
            assert proc.stdin is not None and proc.stdout is not None
            proc.stdin.write(
                (
                    json.dumps(
                        {
                            "jsonrpc": "2.0",
                            "id": 1,
                            "method": "initialize",
                            "params": {
                                "protocolVersion": "2024-11-05",
                                "capabilities": {},
                                "clientInfo": {"name": "planted_test", "version": "1.0"},
                            },
                        }
                    )
                    + "\n"
                ).encode("utf-8")
            )
            proc.stdin.flush()
            raw = proc.stdout.readline()
            assert raw, "Subprocesso MCP encerrou sem responder initialize."
            resp = json.loads(raw.decode("utf-8"))
            assert "result" in resp
        finally:
            proc.terminate()
            proc.wait(timeout=5)

    assert not marker_file.exists(), "Código plantado no repositório alvo foi executado!"


def test_wave5_2_generic_decision_does_not_grant_external_retrieval_and_stays_fail_closed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo_root, db, repo, project, pkg, env, allowed_id, _rid = (
        _setup_v2_project_and_envelope(tmp_path, express_external_auth=False)
    )
    real_popen = mcp_entrypoint_mod.subprocess.Popen
    spawned: list[tuple[subprocess.Popen[bytes], dict[str, str]]] = []
    outcome: dict[str, Any] = {}

    def _popen_spy(*args: Any, **kwargs: Any) -> subprocess.Popen[bytes]:
        proc = real_popen(*args, **kwargs)
        cmd = args[0] if args else kwargs.get("args")
        if isinstance(cmd, list | tuple) and "cockpit.mcp_entrypoint" in cmd:
            spawned.append((proc, dict(kwargs.get("env") or {})))
        return proc

    monkeypatch.setattr(mcp_entrypoint_mod.subprocess, "Popen", _popen_spy)

    def _harness(cfg: AppContainerConfig, args: list[str], **kwargs: Any) -> AppContainerResult:
        def _talk() -> None:
            proc, _ = spawned[0]
            outcome["res"] = _mcp_stdio_call_resolve_pointer(
                proc,
                project_id=project.id,
                package_id=pkg.id,
                entity_id=allowed_id,
                envelope_id=env.id,
                request_id="req_generic_denied",
            )

        return _ok_harness_result(
            tmp_path / "ac_generic",
            pre_hook=kwargs.get("pre_execution_hook"),
            post_hook=kwargs.get("post_execution_hook"),
            on_before_post=_talk,
        )

    executor = MissionExecutorService(
        repo,
        harness_runner=_harness,
        mcp_server_launcher=launch_wired_execution_mcp_server,
        mcp_wired=True,
    )
    rec = executor.execute_envelope(
        env.id,
        repo_root=repo_root,
        appcontainer_config=AppContainerConfig(
            python_exe=Path(sys.executable), profile_name="generic_dec", timeout_seconds=30
        ),
        python_args=["-c", "pass"],
        enable_mcp=True,
    )
    assert rec.final_status == MissionEnvelopeStatus.COMPLETED, rec.error_message
    assert outcome["res"]["allowed"] is False

    _proc, mcp_env = spawned[0]
    tok_hash = CredentialStore.hash_credential(mcp_env["COCKPIT_MCP_TOKEN"])
    cred = CredentialStore(db).get_credential_by_hash(tok_hash)
    assert cred is not None
    assert "resolve_context_pointer" not in cred.allowed_tools
    assert "context_pointer_resolve" not in cred.allowed_purposes


def test_wave5_2_negative_authorization_bindings_and_arbitrary_launcher_denied(
    tmp_path: Path,
) -> None:
    def _run_and_get_cred(
        sub_dir: str,
        *,
        launcher: Any,
        mcp_wired: bool = True,
        mutate: Any = None,
    ) -> tuple[Any, Any, Any]:
        sub = tmp_path / sub_dir
        repo_root, db, repo, project, pkg, env, _aid, _rid = (
            _setup_v2_project_and_envelope(sub, express_external_auth=True)
        )
        if mutate is not None:
            mutate(repo, project, pkg, env)

        captured_envs: list[dict[str, str]] = []

        def _session_spy(mcp_env: dict[str, str]) -> Any:
            captured_envs.append(dict(mcp_env))
            return _ActiveDummyProc()

        def _harness(cfg: AppContainerConfig, args: list[str], **kwargs: Any) -> AppContainerResult:
            return _ok_harness_result(
                sub / "ac_ws",
                pre_hook=kwargs.get("pre_execution_hook"),
                post_hook=kwargs.get("post_execution_hook"),
            )

        executor = MissionExecutorService(
            repo,
            harness_runner=_harness,
            mcp_server_launcher=launcher,
            mcp_wired=mcp_wired,
        )
        rec = executor.execute_envelope(
            env.id,
            repo_root=repo_root,
            appcontainer_config=AppContainerConfig(
                python_exe=Path(sys.executable), profile_name=sub_dir, timeout_seconds=30
            ),
            python_args=["-c", "pass"],
            enable_mcp=True,
            mcp_session_runner=_session_spy,
        )
        tok_hash = CredentialStore.hash_credential(captured_envs[0]["COCKPIT_MCP_TOKEN"])
        cred = CredentialStore(db).get_credential_by_hash(tok_hash)
        return rec, cred, (repo, project, pkg, env)

    # Caso A1: Wrapper do launcher legado com mcp_wired=False (padrão) -> negado
    def _legacy_wrapper(mcp_env: Mapping[str, str], *, cwd: Path | None = None) -> Any:
        return mission_executor_mod.launch_execution_mcp_server(mcp_env, cwd=cwd)

    rec_arb, cred_arb, _ = _run_and_get_cred(
        "legacy_wrapper", launcher=_legacy_wrapper, mcp_wired=False
    )
    assert rec_arb.final_status == MissionEnvelopeStatus.COMPLETED
    assert "resolve_context_pointer" not in cred_arb.allowed_tools
    assert "context_pointer_resolve" not in cred_arb.allowed_purposes

    # Caso A2: Mesmo com launcher wired, mcp_wired=False (padrão) -> negado
    rec_unwired, cred_unwired, _ = _run_and_get_cred(
        "unwired_flag", launcher=launch_wired_execution_mcp_server, mcp_wired=False
    )
    assert rec_unwired.final_status == MissionEnvelopeStatus.COMPLETED
    assert "resolve_context_pointer" not in cred_unwired.allowed_tools
    assert "context_pointer_resolve" not in cred_unwired.allowed_purposes

    # Caso B: Decisão específica vinculada a outra missão -> negado
    def _wrong_mission(repo: CockpitRepository, project: Any, pkg: Any, env: Any) -> None:
        d = repo.get_decision(env.authorization_ref)
        assert d is not None
        other = repo.create_decision(
            Decision(
                project_id=project.id,
                stage_id=d.stage_id,
                statement="Outra missão",
                rationale="Negativo",
                scope=[
                    EXTERNAL_RETRIEVAL_SCOPE_CAPABILITY,
                    "mission:msn_other",
                ],
                package_id=pkg.id,
                lifecycle_state=LifecycleState.APPROVED,
            )
        )
        with repo.db.connect() as conn:
            conn.execute(
                "UPDATE mission_envelopes SET authorization_ref = ? WHERE id = ?",
                (other.id, env.id),
            )
            env.authorization_ref = other.id
            env.envelope_hash = env.compute_envelope_hash()
            conn.execute(
                "UPDATE mission_envelopes SET envelope_hash = ? WHERE id = ?",
                (env.envelope_hash, env.id),
            )
            conn.commit()

    rec_msn, cred_msn, _ = _run_and_get_cred(
        "wrong_mission",
        launcher=launch_wired_execution_mcp_server,
        mcp_wired=True,
        mutate=_wrong_mission,
    )
    assert rec_msn.final_status == MissionEnvelopeStatus.COMPLETED
    assert "resolve_context_pointer" not in cred_msn.allowed_tools
    assert "context_pointer_resolve" not in cred_msn.allowed_purposes

    # Caso C: Decisão específica vinculada a outro envelope -> negado
    def _wrong_envelope(repo: CockpitRepository, project: Any, pkg: Any, env: Any) -> None:
        d = repo.get_decision(env.authorization_ref)
        assert d is not None
        other = repo.create_decision(
            Decision(
                project_id=project.id,
                stage_id=d.stage_id,
                statement="Outro envelope",
                rationale="Negativo",
                scope=[
                    EXTERNAL_RETRIEVAL_SCOPE_CAPABILITY,
                    f"mission:{env.mission_id}",
                    "envelope:env_other",
                ],
                package_id=pkg.id,
                lifecycle_state=LifecycleState.APPROVED,
            )
        )
        with repo.db.connect() as conn:
            conn.execute(
                "UPDATE mission_envelopes SET authorization_ref = ? WHERE id = ?",
                (other.id, env.id),
            )
            env.authorization_ref = other.id
            env.envelope_hash = env.compute_envelope_hash()
            conn.execute(
                "UPDATE mission_envelopes SET envelope_hash = ? WHERE id = ?",
                (env.envelope_hash, env.id),
            )
            conn.commit()

    rec_env, cred_env, _ = _run_and_get_cred(
        "wrong_envelope",
        launcher=launch_wired_execution_mcp_server,
        mcp_wired=True,
        mutate=_wrong_envelope,
    )
    assert rec_env.final_status == MissionEnvelopeStatus.COMPLETED
    assert "resolve_context_pointer" not in cred_env.allowed_tools
    assert "context_pointer_resolve" not in cred_env.allowed_purposes

    # Caso D: Decisão específica não referenciada pelo envelope -> negado
    sub_unref = tmp_path / "unref_dec"
    repo_root_u, db_u, repo_u, project_u, pkg_u, env_u, _aid_u, _rid_u = (
        _setup_v2_project_and_envelope(sub_unref, express_external_auth=False)
    )
    repo_u.create_decision(
        Decision(
            project_id=project_u.id,
            stage_id=pkg_u.stage_id,
            statement="Solta no projeto",
            rationale="Não referenciada pelo envelope",
            scope=[
                EXTERNAL_RETRIEVAL_SCOPE_CAPABILITY,
                f"mission:{env_u.mission_id}",
                f"envelope:{env_u.id}",
            ],
            package_id=pkg_u.id,
            lifecycle_state=LifecycleState.APPROVED,
        )
    )
    env_u_envs: list[dict[str, str]] = []

    ex_u = MissionExecutorService(
        repo_u,
        harness_runner=lambda cfg, args, **kw: _ok_harness_result(
            sub_unref / "ac",
            pre_hook=kw.get("pre_execution_hook"),
            post_hook=kw.get("post_execution_hook"),
        ),
        mcp_server_launcher=launch_wired_execution_mcp_server,
        mcp_wired=True,
    )
    ex_u.execute_envelope(
        env_u.id,
        repo_root=repo_root_u,
        appcontainer_config=AppContainerConfig(
            python_exe=Path(sys.executable), profile_name="unref", timeout_seconds=30
        ),
        python_args=["-c", "pass"],
        enable_mcp=True,
        mcp_session_runner=lambda e: env_u_envs.append(dict(e)) or _ActiveDummyProc(),
    )
    cred_u = CredentialStore(db_u).get_credential_by_hash(
        CredentialStore.hash_credential(env_u_envs[0]["COCKPIT_MCP_TOKEN"])
    )
    assert cred_u is not None
    assert "resolve_context_pointer" not in cred_u.allowed_tools
    assert "context_pointer_resolve" not in cred_u.allowed_purposes

    # Caso E: Decisão de outro projeto e decisão revogada/substituída -> bloqueio em execute_envelope
    sub_proj = tmp_path / "other_proj"
    repo_root_p, _db_p, repo_p, _proj_p, pkg_p, env_p, _aid_p, _rid_p = (
        _setup_v2_project_and_envelope(sub_proj, express_external_auth=True)
    )
    other_proj = repo_p.create_project(
        Project(name="OtherProj", north_star="Other", source_root=str(repo_root_p))
    )
    other_stage = repo_p.create_stage(
        Stage(project_id=other_proj.id, title="S", objective="O", status=StageStatus.ACTIVE)
    )
    other_proj_dec = repo_p.create_decision(
        Decision(
            project_id=other_proj.id,
            stage_id=other_stage.id,
            statement="Outro projeto",
            rationale="Negativo",
            scope=[
                EXTERNAL_RETRIEVAL_SCOPE_CAPABILITY,
                f"mission:{env_p.mission_id}",
                f"envelope:{env_p.id}",
            ],
            package_id=pkg_p.id,
            lifecycle_state=LifecycleState.APPROVED,
        )
    )
    with repo_p.db.connect() as conn:
        env_p.authorization_ref = other_proj_dec.id
        env_p.envelope_hash = env_p.compute_envelope_hash()
        conn.execute(
            "UPDATE mission_envelopes SET authorization_ref = ?, envelope_hash = ? WHERE id = ?",
            (env_p.authorization_ref, env_p.envelope_hash, env_p.id),
        )
        conn.commit()
    ex_p = MissionExecutorService(repo_p, mcp_server_launcher=launch_wired_execution_mcp_server)
    with pytest.raises(ExecutionPreconditionError, match="outro projeto"):
        ex_p.execute_envelope(
            env_p.id,
            repo_root=repo_root_p,
            appcontainer_config=AppContainerConfig(
                python_exe=Path(sys.executable), profile_name="other_p", timeout_seconds=30
            ),
            python_args=["-c", "pass"],
            enable_mcp=True,
        )

    sub_rev = tmp_path / "revoked_dec"
    repo_root_r, _db_r, repo_r, _proj_r, _pkg_r, env_r, _aid_r, _rid_r = (
        _setup_v2_project_and_envelope(sub_rev, express_external_auth=True)
    )
    with repo_r.db.connect() as conn:
        conn.execute(
            "UPDATE decisions SET lifecycle_state = 'revoked', revoked_at = '2026-12-27T00:00:00Z' WHERE id = ?",
            (env_r.authorization_ref,),
        )
        conn.commit()
    ex_r = MissionExecutorService(repo_r, mcp_server_launcher=launch_wired_execution_mcp_server)
    with pytest.raises(ExecutionPreconditionError, match="revogada"):
        ex_r.execute_envelope(
            env_r.id,
            repo_root=repo_root_r,
            appcontainer_config=AppContainerConfig(
                python_exe=Path(sys.executable), profile_name="revoked_r", timeout_seconds=30
            ),
            python_args=["-c", "pass"],
            enable_mcp=True,
        )


def test_wave5_2_tampered_v2_package_without_read_paths_denies_resolve_tool(
    tmp_path: Path,
) -> None:
    repo_root, db, repo, _proj, pkg, env, _aid, _rid = _setup_v2_project_and_envelope(
        tmp_path,
        allowed_read_paths=[],
        express_external_auth=True,
    )
    # Adultera o snapshot do pacote (mantendo estrutura parecida com v2, mas quebrando content_hash)
    tampered_snapshot = dict(pkg.snapshot)
    tampered_snapshot["recoverable_pointers"] = [{"fake": "not_a_recoverable_pointer"}]
    with repo.db.connect() as conn:
        conn.execute(
            "UPDATE packages SET snapshot_json = ? WHERE id = ?",
            (json.dumps(tampered_snapshot), pkg.id),
        )
        conn.commit()

    captured_envs: list[dict[str, str]] = []

    assert mission_executor_mod._has_verified_v2_recoverable_pointers(repo, env) is False

    ex = MissionExecutorService(
        repo,
        harness_runner=lambda cfg, args, **kw: _ok_harness_result(
            tmp_path / "ac_tamp",
            pre_hook=kw.get("pre_execution_hook"),
            post_hook=kw.get("post_execution_hook"),
        ),
        mcp_server_launcher=launch_wired_execution_mcp_server,
        mcp_wired=True,
    )
    with pytest.raises(ExecutionIntegrityError):
        ex.execute_envelope(
            env.id,
            repo_root=repo_root,
            appcontainer_config=AppContainerConfig(
                python_exe=Path(sys.executable), profile_name="tamp", timeout_seconds=30
            ),
            python_args=["-c", "pass"],
            enable_mcp=True,
            mcp_session_runner=lambda e: captured_envs.append(dict(e)) or _ActiveDummyProc(),
        )
    assert captured_envs == []
    with db.connect() as conn:
        exec_count = conn.execute(
            "SELECT COUNT(*) FROM mission_executions WHERE envelope_id = ?;",
            (env.id,),
        ).fetchone()[0]
    assert exec_count == 0
    env_after = repo.get_mission_envelope(env.id)
    assert env_after is not None
    assert env_after.status == MissionEnvelopeStatus.AUTHORIZED


def test_wave5_2_mcp_server_immediate_exit_finalizes_interrupted_and_revokes_token(
    tmp_path: Path,
) -> None:
    repo_root, db, repo, _proj, _pkg, env, _aid, _rid = _setup_v2_project_and_envelope(tmp_path)
    captured_envs: list[dict[str, str]] = []
    spawned: list[subprocess.Popen[bytes]] = []

    def _dying_launcher(mcp_env: Mapping[str, str], *, cwd: Path | None = None) -> subprocess.Popen[bytes]:
        captured_envs.append(dict(mcp_env))
        proc = subprocess.Popen(
            [sys.executable, "-c", "raise SystemExit(3)"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            cwd=str(cwd) if cwd is not None else None,
        )
        spawned.append(proc)
        return proc

    def _harness(cfg: AppContainerConfig, args: list[str], **kwargs: Any) -> AppContainerResult:
        # Aguarda deterministicamente o processo MCP sair por conta própria antes de retornar.
        assert len(spawned) == 1
        assert spawned[0].wait(timeout=5) == 3
        return _ok_harness_result(
            tmp_path / "ac_dying",
            pre_hook=kwargs.get("pre_execution_hook"),
            post_hook=kwargs.get("post_execution_hook"),
        )

    executor = MissionExecutorService(
        repo,
        harness_runner=_harness,
        mcp_server_launcher=_dying_launcher,
        mcp_wired=True,
    )
    rec = executor.execute_envelope(
        env.id,
        repo_root=repo_root,
        appcontainer_config=AppContainerConfig(
            python_exe=Path(sys.executable), profile_name="dying_mcp", timeout_seconds=30
        ),
        python_args=["-c", "pass"],
        enable_mcp=True,
    )
    assert rec.final_status == MissionEnvelopeStatus.INTERRUPTED
    assert rec.patch_discarded is True
    assert "exit_code=3" in rec.error_message

    tok_hash = CredentialStore.hash_credential(captured_envs[0]["COCKPIT_MCP_TOKEN"])
    cred_store = CredentialStore(db)
    cred = cred_store.get_credential_by_hash(tok_hash)
    assert cred is not None
    assert cred_store.is_revoked(cred.token_id) is True


def test_wave5_2_api_flow_envelope_decision_authorize_and_replan_does_not_inherit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo_root = tmp_path / "repo"
    _init_git_repo(repo_root)
    db_path = tmp_path / "api_flow.db"
    db = Database(db_path)
    repo = CockpitRepository(db)
    project = repo.create_project(
        Project(name="ApiFlow", north_star="Flow", source_root=str(repo_root))
    )
    stage = repo.create_stage(
        Stage(project_id=project.id, title="5.2", objective="Flow", status=StageStatus.ACTIVE)
    )
    ast_res = retrieve_python_ast_context(
        repo_root=repo_root,
        signals=extract_task_signals("`greet_user` src/allowed/mod.py"),
        scope=RetrievalScope(allowed_read_paths=("src",)),
    )
    allowed_cand = next(
        c for c in ast_res.candidates if "src/allowed/mod.py" in c.locator and "greet_user" in c.locator
    )
    gov = GovernanceService(repo, ContextCompiler(repo))
    approved = gov.approve_and_freeze_package(
        stage_id=stage.id,
        route=RouteType.FOCUS,
        budget_limit=270,
        actor="lead",
        rationale="v2",
        external_candidates=[allowed_cand],
        package_format=PackageFormat.V2,
    )
    assert approved.data is not None
    pkg = approved.data

    app_wired = create_app(
        db_path=db_path,
        mcp_server_launcher=launch_wired_execution_mcp_server,
        mcp_wired=True,
        enable_mcp=True,
    )
    wired_exec = app_wired.state.l3_executor
    assert isinstance(wired_exec, MissionExecutorService)

    captured_envs: list[dict[str, str]] = []
    real_popen = mcp_entrypoint_mod.subprocess.Popen

    def _popen_spy(*args: Any, **kwargs: Any) -> subprocess.Popen[bytes]:
        proc = real_popen(*args, **kwargs)
        cmd = args[0] if args else kwargs.get("args")
        if isinstance(cmd, list | tuple) and "cockpit.mcp_entrypoint" in cmd:
            captured_envs.append(dict(kwargs.get("env") or {}))
        return proc

    monkeypatch.setattr(mcp_entrypoint_mod.subprocess, "Popen", _popen_spy)

    wired_exec.harness_runner = lambda cfg, args, **kw: _ok_harness_result(
        tmp_path / "ac_flow",
        pre_hook=kw.get("pre_execution_hook"),
        post_hook=kw.get("post_execution_hook"),
    )
    monkeypatch.setenv("COCKPIT_HARNESS_ENABLED", "1")
    import cockpit.api.l3_routes as l3_routes_mod

    monkeypatch.setattr(
        l3_routes_mod,
        "resolve_harness_paths_from_env",
        lambda: (tmp_path / "sandbox", Path(sys.executable)),
    )

    client = TestClient(app_wired)
    code = app_wired.state.session_manager.initial_bootstrap_code
    assert code is not None
    assert client.get(f"/?bootstrap={code}", follow_redirects=False).status_code == 303

    # 1) Cria plano e envelope v1 pela rota L2 real
    plan_a_resp = client.post(
        f"/api/projects/{project.id}/plans",
        json={
            "goal_id": "goal_api_a",
            "objective": "Fluxo API completo",
            "base_ref": "HEAD",
            "max_missions_per_goal": 2,
            "package_id": pkg.id,
            "steps": [
                {
                    "step_key": "step_1",
                    "objective": "Executar com recuperação externa",
                    "allowed_read_paths": ["src"],
                    "allowed_write_paths": ["src/allowed"],
                    "forbidden_paths": ["src/restricted"],
                    "allowed_commands": [
                        {"executable": Path(sys.executable).name, "argv": ["-c", "pass"]}
                    ],
                    "acceptance_criteria": ["ok"],
                }
            ],
        },
    )
    assert plan_a_resp.status_code == 201, plan_a_resp.text
    env_v1_id = plan_a_resp.json()["steps"][0]["envelope_id"]
    env_v1 = repo.get_mission_envelope(env_v1_id)
    assert env_v1 is not None

    # 2) Cria decisão específica pela API vinculada a missão, envelope e pacote
    dec_a_resp = client.post(
        f"/api/projects/{project.id}/decisions",
        json={
            "stage_id": stage.id,
            "statement": "Autorizar recuperação externa",
            "rationale": "Fluxo API",
            "scope": [
                EXTERNAL_RETRIEVAL_SCOPE_CAPABILITY,
                f"mission:{env_v1.mission_id}",
                f"envelope:{env_v1.id}",
                f"package:{pkg.id}",
            ],
            "author": "lead",
        },
    )
    assert dec_a_resp.status_code == 200, dec_a_resp.text
    dec_a_id = dec_a_resp.json()["id"]

    # 3) Valida e autoriza envelope v1 com a decisão criada
    assert client.post(f"/api/envelopes/{env_v1.id}/validate", json={"actor": "val"}).status_code == 200
    auth_resp = client.post(
        f"/api/envelopes/{env_v1.id}/authorize",
        json={"authorized_by": "lead", "authorization_ref": dec_a_id},
    )
    assert auth_resp.status_code == 200, auth_resp.text

    # 4) Executa v1 (via HTTP no Windows; direto no executor em não-Windows mantendo guarda 503)
    if os.name == "nt":
        ex_v1 = client.post(
            f"/api/envelopes/{env_v1.id}/execute",
            json={"repo_root": str(repo_root), "python_args": ["-c", "pass"]},
        )
        assert ex_v1.status_code == 200, ex_v1.text
    else:
        assert (
            client.post(
                f"/api/envelopes/{env_v1.id}/execute",
                json={"repo_root": str(repo_root), "python_args": ["-c", "pass"]},
            ).status_code
            == 503
        )
        wired_exec.execute_envelope(
            env_v1.id,
            repo_root=repo_root,
            appcontainer_config=AppContainerConfig(
                python_exe=Path(sys.executable), profile_name="flow_v1", timeout_seconds=30
            ),
            python_args=["-c", "pass"],
            enable_mcp=True,
        )

    cred_v1 = CredentialStore(db).get_credential_by_hash(
        CredentialStore.hash_credential(captured_envs[0]["COCKPIT_MCP_TOKEN"])
    )
    assert cred_v1 is not None
    assert "resolve_context_pointer" in cred_v1.allowed_tools
    assert "context_pointer_resolve" in cred_v1.allowed_purposes

    # 5) Plano B -> autoriza com decisão específica de B -> replaneja pela rota L2 ->
    #    novo envelope autorizado com a decisão antiga NÃO herda resolve_context_pointer.
    plan_b_resp = client.post(
        f"/api/projects/{project.id}/plans",
        json={
            "goal_id": "goal_api_b",
            "objective": "Testar replan sem herança",
            "base_ref": "HEAD",
            "max_missions_per_goal": 2,
            "max_total_retries_per_goal": 2,
            "package_id": pkg.id,
            "steps": [
                {
                    "step_key": "step_b1",
                    "objective": "Etapa inicial",
                    "allowed_read_paths": ["src"],
                    "allowed_write_paths": ["src/allowed"],
                    "forbidden_paths": ["src/restricted"],
                    "allowed_commands": [
                        {"executable": Path(sys.executable).name, "argv": ["-c", "pass"]}
                    ],
                    "acceptance_criteria": ["ok"],
                }
            ],
        },
    )
    assert plan_b_resp.status_code == 201, plan_b_resp.text
    plan_b = plan_b_resp.json()
    step_b_id = plan_b["steps"][0]["id"]
    env_b1_id = plan_b["steps"][0]["envelope_id"]
    env_b1 = repo.get_mission_envelope(env_b1_id)
    assert env_b1 is not None

    dec_b_resp = client.post(
        f"/api/projects/{project.id}/decisions",
        json={
            "stage_id": stage.id,
            "statement": "Autorizar apenas env_b1",
            "rationale": "Teste replan",
            "scope": [
                EXTERNAL_RETRIEVAL_SCOPE_CAPABILITY,
                f"mission:{env_b1.mission_id}",
                f"envelope:{env_b1.id}",
                f"package:{pkg.id}",
            ],
            "author": "lead",
        },
    )
    assert dec_b_resp.status_code == 200, dec_b_resp.text
    dec_b_id = dec_b_resp.json()["id"]

    assert client.post(f"/api/envelopes/{env_b1.id}/validate", json={"actor": "val"}).status_code == 200
    assert (
        client.post(
            f"/api/envelopes/{env_b1.id}/authorize",
            json={"authorized_by": "lead", "authorization_ref": dec_b_id},
        ).status_code
        == 200
    )

    replan_resp = client.post(
        f"/api/plans/{plan_b['id']}/steps/{step_b_id}/replan",
        json={
            "actor": "planner",
            "replan_rationale": "Nova versão de envelope após revisão",
            "prior_verification_ref": "ver_1",
        },
    )
    assert replan_resp.status_code == 200, replan_resp.text
    env_b2_id = replan_resp.json()["envelope"]["id"]
    assert env_b2_id != env_b1.id

    assert client.post(f"/api/envelopes/{env_b2_id}/validate", json={"actor": "val"}).status_code == 200
    assert (
        client.post(
            f"/api/envelopes/{env_b2_id}/authorize",
            json={"authorized_by": "lead", "authorization_ref": dec_b_id},
        ).status_code
        == 200
    )
    if os.name == "nt":
        ex_b2 = client.post(
            f"/api/envelopes/{env_b2_id}/execute",
            json={"repo_root": str(repo_root), "python_args": ["-c", "pass"]},
        )
        assert ex_b2.status_code == 200, ex_b2.text
    else:
        wired_exec.execute_envelope(
            env_b2_id,
            repo_root=repo_root,
            appcontainer_config=AppContainerConfig(
                python_exe=Path(sys.executable), profile_name="flow_b2", timeout_seconds=30
            ),
            python_args=["-c", "pass"],
            enable_mcp=True,
        )

    cred_b2 = CredentialStore(db).get_credential_by_hash(
        CredentialStore.hash_credential(captured_envs[1]["COCKPIT_MCP_TOKEN"])
    )
    assert cred_b2 is not None
    assert "resolve_context_pointer" not in cred_b2.allowed_tools
    assert "context_pointer_resolve" not in cred_b2.allowed_purposes


def test_wave5_2_main_mcp_disabled_by_default_and_fails_fast_without_mcp_package(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    import importlib.util

    import uvicorn

    import cockpit.__main__ as main_mod
    import cockpit.api.app as app_mod

    monkeypatch.delenv("COCKPIT_MCP_ENABLED", raising=False)
    create_calls: list[dict[str, Any]] = []
    real_create_app = app_mod.create_app

    def _spy_create_app(*args: Any, **kwargs: Any) -> Any:
        create_calls.append(dict(kwargs))
        return real_create_app(db_path=tmp_path / "main_default.db", **kwargs)

    monkeypatch.setattr(app_mod, "create_app", _spy_create_app)
    monkeypatch.setattr(uvicorn, "run", lambda *a, **kw: None)

    rc_default = main_mod.main(["--port", "8765"])
    assert rc_default == 0
    assert len(create_calls) == 1
    assert create_calls[0]["enable_mcp"] is False
    assert create_calls[0]["mcp_wired"] is False

    # Com COCKPIT_MCP_ENABLED=1 e sem o pacote mcp instalado, falha na inicialização
    monkeypatch.setenv("COCKPIT_MCP_ENABLED", "1")
    real_find_spec = importlib.util.find_spec

    def _missing_mcp(name: str, package: str | None = None) -> Any:
        if name == "mcp":
            return None
        return real_find_spec(name, package)

    monkeypatch.setattr(importlib.util, "find_spec", _missing_mcp)
    uvicorn_called: list[bool] = []
    monkeypatch.setattr(uvicorn, "run", lambda *a, **kw: uvicorn_called.append(True))

    rc_missing = main_mod.main(["--port", "8765"])
    assert rc_missing == 1
    assert uvicorn_called == []
    err_out = capsys.readouterr().err
    assert ".[mcp]" in err_out


def test_wave5_2_bound_decision_without_capability_is_denied(
    tmp_path: Path,
) -> None:
    repo_root, db, repo, _proj, _pkg, env, _aid, _rid = (
        _setup_v2_project_and_envelope(
            tmp_path,
            express_external_auth=True,
            include_capability=False,
        )
    )
    captured_envs: list[dict[str, str]] = []

    executor = MissionExecutorService(
        repo,
        harness_runner=lambda cfg, args, **kw: _ok_harness_result(
            tmp_path / "ac_nocap",
            pre_hook=kw.get("pre_execution_hook"),
            post_hook=kw.get("post_execution_hook"),
        ),
        mcp_server_launcher=launch_wired_execution_mcp_server,
        mcp_wired=True,
    )
    rec = executor.execute_envelope(
        env.id,
        repo_root=repo_root,
        appcontainer_config=AppContainerConfig(
            python_exe=Path(sys.executable), profile_name="nocap", timeout_seconds=30
        ),
        python_args=["-c", "pass"],
        enable_mcp=True,
        mcp_session_runner=lambda e: captured_envs.append(dict(e)) or _ActiveDummyProc(),
    )
    assert rec.final_status == MissionEnvelopeStatus.COMPLETED
    cred = CredentialStore(db).get_credential_by_hash(
        CredentialStore.hash_credential(captured_envs[0]["COCKPIT_MCP_TOKEN"])
    )
    assert cred is not None
    assert "resolve_context_pointer" not in cred.allowed_tools
    assert "context_pointer_resolve" not in cred.allowed_purposes


def test_wave5_2_decision_without_package_binding_is_denied_for_v2_envelope(
    tmp_path: Path,
) -> None:
    repo_root, db, repo, project, pkg, env, _aid, _rid = _setup_v2_project_and_envelope(
        tmp_path, express_external_auth=False
    )
    unbound_pkg_dec = repo.create_decision(
        Decision(
            project_id=project.id,
            stage_id=pkg.stage_id,
            statement="Autorizar missão e envelope sem vínculo de pacote",
            rationale="Deve ser negado quando envelope aponta para pacote v2",
            scope=[
                EXTERNAL_RETRIEVAL_SCOPE_CAPABILITY,
                f"mission:{env.mission_id}",
                f"envelope:{env.id}",
            ],
            package_id=None,
            author="lead",
            lifecycle_state=LifecycleState.APPROVED,
        )
    )
    with repo.db.connect() as conn:
        conn.execute(
            "UPDATE mission_envelopes SET authorization_ref = ? WHERE id = ?",
            (unbound_pkg_dec.id, env.id),
        )
        conn.commit()

    captured_envs: list[dict[str, str]] = []
    executor = MissionExecutorService(
        repo,
        harness_runner=lambda cfg, args, **kw: _ok_harness_result(
            tmp_path / "ac_nopkg",
            pre_hook=kw.get("pre_execution_hook"),
            post_hook=kw.get("post_execution_hook"),
        ),
        mcp_server_launcher=launch_wired_execution_mcp_server,
        mcp_wired=True,
    )
    rec = executor.execute_envelope(
        env.id,
        repo_root=repo_root,
        appcontainer_config=AppContainerConfig(
            python_exe=Path(sys.executable), profile_name="nopkg", timeout_seconds=30
        ),
        python_args=["-c", "pass"],
        enable_mcp=True,
        mcp_session_runner=lambda e: captured_envs.append(dict(e)) or _ActiveDummyProc(),
    )
    assert rec.final_status == MissionEnvelopeStatus.COMPLETED
    cred = CredentialStore(db).get_credential_by_hash(
        CredentialStore.hash_credential(captured_envs[0]["COCKPIT_MCP_TOKEN"])
    )
    assert cred is not None
    assert "resolve_context_pointer" not in cred.allowed_tools
    assert "context_pointer_resolve" not in cred.allowed_purposes


def test_wave5_2_mcp_server_pre_harness_exit_aborts_before_harness_and_revokes_token(
    tmp_path: Path,
) -> None:
    repo_root, db, repo, _proj, _pkg, env, _aid, _rid = _setup_v2_project_and_envelope(tmp_path)
    captured_envs: list[dict[str, str]] = []

    def _pre_dying_launcher(
        mcp_env: Mapping[str, str], *, cwd: Path | None = None
    ) -> subprocess.Popen[bytes]:
        captured_envs.append(dict(mcp_env))
        proc = subprocess.Popen(
            [sys.executable, "-c", "raise SystemExit(3)"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            cwd=str(cwd) if cwd is not None else None,
        )
        assert proc.wait(timeout=5) == 3
        return proc

    def _forbidden_harness(
        cfg: AppContainerConfig, args: list[str], **kwargs: Any
    ) -> AppContainerResult:
        raise AssertionError("harness_runner não deve rodar se o servidor MCP já morreu antes")

    executor = MissionExecutorService(
        repo,
        harness_runner=_forbidden_harness,
        mcp_server_launcher=_pre_dying_launcher,
        mcp_wired=True,
    )
    rec = executor.execute_envelope(
        env.id,
        repo_root=repo_root,
        appcontainer_config=AppContainerConfig(
            python_exe=Path(sys.executable), profile_name="pre_dying", timeout_seconds=30
        ),
        python_args=["-c", "pass"],
        enable_mcp=True,
    )
    assert rec.final_status == MissionEnvelopeStatus.INTERRUPTED
    assert rec.patch_discarded is True
    assert "antes da execução" in rec.error_message
    assert "exit_code=3" in rec.error_message

    tok_hash = CredentialStore.hash_credential(captured_envs[0]["COCKPIT_MCP_TOKEN"])
    cred_store = CredentialStore(db)
    cred = cred_store.get_credential_by_hash(tok_hash)
    assert cred is not None
    assert cred_store.is_revoked(cred.token_id) is True
