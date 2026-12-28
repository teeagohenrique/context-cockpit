"""Suíte discriminativa da Onda 5.4A — Demo Vertical Ponta a Ponta (100% fora da TCB)."""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

import cockpit.mcp_entrypoint as mcp_entrypoint_mod
from cockpit.access.credentials import CredentialStore, GrantScope
from cockpit.domain.enums import (
    FailureClass,
    LifecycleState,
    MissionEnvelopeStatus,
    PackageFormat,
    RecommendedContextAction,
    RouteType,
    ServiceStatus,
    StageStatus,
)
from cockpit.domain.models import (
    CommandSpec,
    Decision,
    MissionEnvelope,
    Package,
    Project,
    Stage,
)
from cockpit.domain.security import compute_content_hash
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
from cockpit.services.agent_gateway import (
    AgentProposalRequest,
    AgentProposalResult,
    AgentProposalStatus,
)
from cockpit.services.agent_proposal import AgentProposalService, EgressBlockedError
from cockpit.services.compiler import ContextCompiler
from cockpit.services.egress_governance import (
    EgressAuthorization,
    EgressMode,
    EgressPackage,
    EgressPolicy,
    EgressTarget,
    compute_egress_package_hash,
    record_egress_authorization,
)
from cockpit.services.governance import GovernanceService
from cockpit.services.mission_envelope import MissionEnvelopeService
from cockpit.services.mission_executor import (
    EXTERNAL_RETRIEVAL_SCOPE_CAPABILITY,
    ExecutionIntegrityError,
    ExecutionPreconditionError,
    MissionExecutorService,
)
from cockpit.services.observability_correlation import (
    AttemptOutcomeStatus,
    DurationSource,
    MetricSource,
    ProposalAttemptRecord,
    record_proposal_attempt,
)
from cockpit.services.self_correction import RetryGovernanceError, SelfCorrectionService
from cockpit.services.workspace_isolation import TCB_VERSION


def _init_git_repo(repo_root: Path) -> str:
    repo_root.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init"], cwd=repo_root, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "ci@cockpit.local"], cwd=repo_root, check=True)
    subprocess.run(["git", "config", "user.name", "Cockpit CI"], cwd=repo_root, check=True)
    (repo_root / "src" / "allowed").mkdir(parents=True, exist_ok=True)
    (repo_root / "src" / "restricted").mkdir(parents=True, exist_ok=True)
    (repo_root / "src" / "allowed" / "mod.py").write_text(
        "def greet_user(name: str) -> str:\n    return f'hello_{name}'\n",
        encoding="utf-8",
    )
    (repo_root / "src" / "restricted" / "hidden.py").write_text(
        "def secret_helper() -> str:\n    return 'restricted_val'\n",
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


class _StubProposalAdapter:
    adapter_name = "stub_wave5_4_opencode"

    def __init__(
        self,
        *,
        provider: str = "anthropic",
        endpoint: str = "https://api.anthropic.com/v1/messages",
        model: str = "claude-sonnet-4-5",
    ) -> None:
        self.calls: list[AgentProposalRequest] = []
        self._lock = threading.Lock()
        self._provider = provider
        self._endpoint = endpoint
        self._model = model

    def effective_egress_metadata(self, request: AgentProposalRequest) -> dict[str, Any]:
        return {
            "provider": self._provider,
            "model": request.model or self._model,
            "endpoint": self._endpoint,
            "opencode_config_json": '{"permission":{"*":"deny"}}',
        }

    def generate_proposal(self, request: AgentProposalRequest) -> AgentProposalResult:
        with self._lock:
            self.calls.append(request)
        return AgentProposalResult(
            observable_repo_integrity_verified=True,
            status=AgentProposalStatus.PROPOSAL_READY,
            termination_state="termination_confirmed",
            exit_code=0,
            proposal_kind="patch_proposal",
            proposed_plan={"steps": ["run_exact_command"]},
            proposed_patch_summary="Proposta governada Wave 5.4",
            proposed_files=["src/allowed/mod.py"],
            adapter_name=self.adapter_name,
            model=request.model,
            request_hash=compute_content_hash(request.model_dump(mode="json")),
            output_hash=compute_content_hash("proposal_out_wave5_4"),
            started_at="2026-12-27T20:00:00+00:00",
            finished_at="2026-12-27T20:00:01+00:00",
        )


class _FakeAppContainerHarness:
    def __init__(
        self,
        work_root: Path,
        *,
        exit_code: int = 0,
        termination_state: TerminationState = TerminationState.TERMINATION_CONFIRMED,
        on_before_post: Callable[[], None] | None = None,
    ) -> None:
        self.work_root = work_root
        self.exit_code = exit_code
        self.termination_state = termination_state
        self.on_before_post = on_before_post
        self.calls: list[list[str]] = []

    def __call__(
        self,
        cfg: AppContainerConfig,
        python_args: list[str],
        **kwargs: Any,
    ) -> AppContainerResult:
        self.calls.append(list(python_args))
        self.work_root.mkdir(parents=True, exist_ok=True)
        repo_dir = self.work_root / "repo"
        pre_hook = kwargs.get("pre_execution_hook")
        post_hook = kwargs.get("post_execution_hook")
        if pre_hook is not None:
            pre_hook(repo_dir)
        if self.on_before_post is not None:
            self.on_before_post()
        res = AppContainerResult(
            exit_code=self.exit_code,
            stdout="ok" if self.exit_code == 0 else "failed",
            stderr="",
            output_truncated=False,
            timed_out=False,
            termination_state=self.termination_state,
            evidence=ExecutionEvidence(
                creation=PhaseStatus.VERIFIED,
                identity=PhaseStatus.VERIFIED,
                environment=PhaseStatus.VERIFIED,
                filesystem=PhaseStatus.VERIFIED,
                termination=self.termination_state,
                cleanup=PhaseStatus.VERIFIED,
                capability_count=0,
                token_capability_count=0,
                token_is_app_container=True,
            ),
            cleanup_errors=(),
            profile_name=cfg.profile_name,
            work_root=self.work_root,
            cwd=repo_dir,
        )
        if post_hook is not None:
            post_hook(repo_dir, res)
        return res


@dataclass(frozen=True)
class _SideEffectSnapshot:
    harness_calls: int
    db_tables: dict[str, list[tuple[Any, ...]]]
    workspace_files: dict[str, str]


def _snapshot_db_tables(db: Database) -> dict[str, list[tuple[Any, ...]]]:
    tables = (
        "mission_executions",
        "mission_envelopes",
        "egress_decisions",
        "proposal_attempts",
        "evidence",
    )
    out: dict[str, list[tuple[Any, ...]]] = {}
    with db.connect() as conn:
        for tbl in tables:
            rows = conn.execute(f"SELECT * FROM {tbl};").fetchall()  # noqa: S608
            out[tbl] = [tuple(r) for r in rows]
    return out


def _snapshot_workspace(repo_root: Path) -> dict[str, str]:
    files: dict[str, str] = {}
    for p in sorted(repo_root.rglob("*")):
        if p.is_file():
            rel = p.relative_to(repo_root).as_posix()
            files[rel] = hashlib.sha256(p.read_bytes()).hexdigest()
    return files


def _capture_snapshot(
    db: Database,
    repo_root: Path,
    harness: _FakeAppContainerHarness,
) -> _SideEffectSnapshot:
    return _SideEffectSnapshot(
        harness_calls=len(harness.calls),
        db_tables=_snapshot_db_tables(db),
        workspace_files=_snapshot_workspace(repo_root),
    )


def _assert_no_side_effects(
    before: _SideEffectSnapshot,
    db: Database,
    repo_root: Path,
    harness: _FakeAppContainerHarness,
) -> None:
    after = _capture_snapshot(db, repo_root, harness)
    assert after.harness_calls == before.harness_calls == 0
    assert after.db_tables == before.db_tables
    assert after.workspace_files == before.workspace_files


def _seed_vertical_context(
    tmp_path: Path,
    *,
    python_argv: list[str] | None = None,
    retry_budget: int = 0,
    express_external_auth: bool = False,
) -> tuple[
    Path,
    Database,
    CockpitRepository,
    Project,
    Stage,
    Decision,
    Package,
    MissionEnvelope,
    str,
    str,
]:
    repo_root = tmp_path / "repo"
    base_sha = _init_git_repo(repo_root)
    db = Database(tmp_path / "wave5_4.db")
    repo = CockpitRepository(db)

    project = repo.create_project(
        Project(name="Wave54", north_star="Demo vertical governada", source_root=str(repo_root))
    )
    stage = repo.create_stage(
        Stage(
            project_id=project.id,
            title="5.4",
            objective="Demo vertical ponta a ponta",
            status=StageStatus.ACTIVE,
        )
    )
    dec = repo.create_decision(
        Decision(
            project_id=project.id,
            stage_id=stage.id,
            statement="Autorizar mandato da demo vertical",
            rationale="Mandato validado",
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

    gov = GovernanceService(repo, ContextCompiler(repo))
    approved = gov.approve_and_freeze_package(
        stage_id=stage.id,
        route=RouteType.FOCUS,
        budget_limit=270,
        actor="lead",
        rationale="Pacote v2 real",
        external_candidates=[allowed_cand, restricted_cand],
        package_format=PackageFormat.V2,
    )
    assert approved.status == ServiceStatus.OK and approved.data is not None
    pkg = approved.data

    cmd_argv = ["-c", "print('exact_ok')"] if python_argv is None else list(python_argv)
    env_svc = MissionEnvelopeService(repo)
    env = env_svc.create_envelope(
        project_id=project.id,
        goal_id="goal_5_4",
        base_ref=base_sha,
        objective="Executar demo vertical governada",
        package_id=pkg.id,
        context_hash=pkg.content_hash,
        decision_ids=[dec.id],
        allowed_read_paths=["src"],
        allowed_write_paths=["src/allowed"],
        forbidden_paths=["src/restricted"],
        allowed_commands=[CommandSpec(executable=Path(sys.executable).name, argv=cmd_argv)],
        acceptance_criteria=["Oráculo independente passa"],
        execution_policy_id="local_only",
        retry_budget=retry_budget,
    )
    auth_ref = dec.id
    if express_external_auth:
        ext_dec = repo.create_decision(
            Decision(
                project_id=project.id,
                stage_id=stage.id,
                statement="Autorizar recuperação externa via MCP",
                rationale="Autorização explícita ADR-021",
                scope=[
                    EXTERNAL_RETRIEVAL_SCOPE_CAPABILITY,
                    f"mission:{env.mission_id}",
                    f"envelope:{env.id}",
                ],
                package_id=pkg.id,
                author="lead",
                lifecycle_state=LifecycleState.APPROVED,
            )
        )
        auth_ref = ext_dec.id

    env = env_svc.validate_envelope(env.id, actor="validator")
    env = env_svc.authorize_envelope(env.id, authorized_by="lead", authorization_ref=auth_ref)
    return (
        repo_root,
        db,
        repo,
        project,
        stage,
        dec,
        pkg,
        env,
        allowed_cand.candidate_id,
        restricted_cand.candidate_id,
    )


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
                "clientInfo": {"name": "wave5_4_test", "version": "1.0"},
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


def test_t1_python_args_exact_match_and_proposal_only_bridge(tmp_path: Path) -> None:
    repo_root, _db, repo, _prj, _stg, _dec, _pkg, env, _aid, _rid = _seed_vertical_context(
        tmp_path
    )
    adapter = _StubProposalAdapter()
    prop_svc = AgentProposalService(repo, adapter, allow_unverified_test_adapter=True)
    prop_res = prop_svc.generate_and_evaluate_proposal(
        env.id, model="claude-sonnet-4-5", trace_id="trc_wave54_t1"
    )
    assert prop_res.proposal_valid is True
    assert prop_res.execution_kind == "proposal_only"
    assert prop_res.mission_completed is False
    assert prop_res.patch_integrated is False
    assert prop_res.execution_authorized is False

    harness = _FakeAppContainerHarness(tmp_path / "ac_ws")
    exec_svc = MissionExecutorService(repo, harness_runner=harness)
    exec_rec = exec_svc.execute_envelope(
        env.id,
        repo_root=repo_root,
        appcontainer_config=AppContainerConfig(
            python_exe=Path(sys.executable), profile_name="wave5_4_t1", timeout_seconds=30
        ),
        python_args=["-c", "print('exact_ok')"],
        proposal_attempt_id=prop_res.attempt_id,
        trace_id=prop_res.trace_id,
    )
    assert len(harness.calls) == 1
    assert exec_rec.final_status == MissionEnvelopeStatus.COMPLETED
    assert exec_rec.envelope_id == env.id
    assert exec_rec.proposal_attempt_id == prop_res.attempt_id
    assert exec_rec.trace_id == prop_res.trace_id
    assert exec_rec.scope_allowed is True


def test_t2_modified_python_args_after_authorization_rejected_no_side_effects(
    tmp_path: Path,
) -> None:
    repo_root, db, repo, _prj, _stg, _dec, _pkg, env, _aid, _rid = _seed_vertical_context(tmp_path)
    prop_svc = AgentProposalService(
        repo, _StubProposalAdapter(), allow_unverified_test_adapter=True
    )
    prop_res = prop_svc.generate_and_evaluate_proposal(env.id, model="claude-sonnet-4-5")
    assert prop_res.proposal_valid is True

    harness = _FakeAppContainerHarness(tmp_path / "ac_ws")
    exec_svc = MissionExecutorService(repo, harness_runner=harness)
    before = _capture_snapshot(db, repo_root, harness)

    with pytest.raises(ExecutionPreconditionError, match="allowed_commands"):
        exec_svc.execute_envelope(
            env.id,
            repo_root=repo_root,
            appcontainer_config=AppContainerConfig(
                python_exe=Path(sys.executable), profile_name="wave5_4_t2", timeout_seconds=30
            ),
            python_args=["-c", "print('tampered')"],
            proposal_attempt_id=prop_res.attempt_id,
        )
    _assert_no_side_effects(before, db, repo_root, harness)


def test_t3_command_absent_from_allowed_commands_rejected_no_side_effects(
    tmp_path: Path,
) -> None:
    repo_root, db, repo, _prj, _stg, _dec, _pkg, env, _aid, _rid = _seed_vertical_context(tmp_path)
    prop_svc = AgentProposalService(
        repo, _StubProposalAdapter(), allow_unverified_test_adapter=True
    )
    prop_res = prop_svc.generate_and_evaluate_proposal(env.id, model="claude-sonnet-4-5")

    harness = _FakeAppContainerHarness(tmp_path / "ac_ws")
    exec_svc = MissionExecutorService(repo, harness_runner=harness)
    before = _capture_snapshot(db, repo_root, harness)

    with pytest.raises(ExecutionPreconditionError, match="allowed_commands"):
        exec_svc.execute_envelope(
            env.id,
            repo_root=repo_root,
            appcontainer_config=AppContainerConfig(
                python_exe=Path(sys.executable), profile_name="wave5_4_t3", timeout_seconds=30
            ),
            python_args=["-m", "http.server"],
            proposal_attempt_id=prop_res.attempt_id,
        )
    _assert_no_side_effects(before, db, repo_root, harness)


def test_t4_hostile_contract_json_tamper_rejected_no_side_effects(tmp_path: Path) -> None:
    repo_root, db, repo, _prj, _stg, _dec, _pkg, env, _aid, _rid = _seed_vertical_context(tmp_path)
    prop_svc = AgentProposalService(
        repo, _StubProposalAdapter(), allow_unverified_test_adapter=True
    )
    prop_res = prop_svc.generate_and_evaluate_proposal(env.id, model="claude-sonnet-4-5")

    # Simula adulteração hostil direta de contract_json no SQLite sem recompor envelope_hash
    with db.immediate_transaction() as conn:
        row = conn.execute(
            "SELECT contract_json FROM mission_envelopes WHERE id = ?;", (env.id,)
        ).fetchone()
        data = json.loads(row["contract_json"])
        data["allowed_commands"].append(
            {
                "executable": Path(sys.executable).name,
                "argv": ["-c", "print('injected')"],
                "cwd_rel": ".",
                "env_profile": "python_appcontainer_v1",
                "timeout_seconds": 30.0,
            }
        )
        conn.execute(
            "UPDATE mission_envelopes SET contract_json = ? WHERE id = ?;",
            (json.dumps(data, sort_keys=True, ensure_ascii=False), env.id),
        )

    harness = _FakeAppContainerHarness(tmp_path / "ac_ws")
    exec_svc = MissionExecutorService(repo, harness_runner=harness)
    before = _capture_snapshot(db, repo_root, harness)

    with pytest.raises(ExecutionIntegrityError, match="envelope_hash"):
        exec_svc.execute_envelope(
            env.id,
            repo_root=repo_root,
            appcontainer_config=AppContainerConfig(
                python_exe=Path(sys.executable), profile_name="wave5_4_t4", timeout_seconds=30
            ),
            python_args=["-c", "print('injected')"],
            proposal_attempt_id=prop_res.attempt_id,
        )
    _assert_no_side_effects(before, db, repo_root, harness)


def test_t5_invalid_or_cross_envelope_proposal_attempt_rejected_no_side_effects(
    tmp_path: Path,
) -> None:
    repo_root, db, repo, project, _stg, dec, pkg, env1, _aid, _rid = _seed_vertical_context(
        tmp_path
    )
    # Tentativa inválida em env1
    invalid_attempt = record_proposal_attempt(
        db,
        ProposalAttemptRecord(
            attempt_id="prp_invalid_t5",
            trace_id="trc_invalid_t5",
            project_id=project.id,
            goal_id=env1.goal_id,
            mission_id=env1.mission_id,
            envelope_id=env1.id,
            adapter_name="stub",
            outcome_status=AttemptOutcomeStatus.PROPOSAL_INVALID,
            proposal_valid=False,
            error_code="policy_violation",
            started_at="2026-12-27T20:00:00+00:00",
            finished_at="2026-12-27T20:00:01+00:00",
            duration_ms=10,
            duration_source=DurationSource.MEASURED,
            tokens_source=MetricSource.UNAVAILABLE,
            cost_source=MetricSource.UNAVAILABLE,
            ndjson_step_count=0,
        ),
    )

    # Tentativa válida pertencente a outro envelope (env2)
    env_svc = MissionEnvelopeService(repo)
    env2 = env_svc.create_envelope(
        project_id=project.id,
        goal_id="goal_5_4_other",
        base_ref=env1.base_ref,
        objective="Outro envelope",
        package_id=pkg.id,
        context_hash=pkg.content_hash,
        decision_ids=[dec.id],
        allowed_read_paths=["src"],
        allowed_write_paths=["src/allowed"],
        forbidden_paths=["src/restricted"],
        allowed_commands=[CommandSpec(executable=Path(sys.executable).name, argv=["-c", "print('exact_ok')"])],
        acceptance_criteria=["ok"],
        execution_policy_id="local_only",
    )
    env2 = env_svc.authorize_envelope(
        env_svc.validate_envelope(env2.id, actor="val").id,
        authorized_by="lead",
        authorization_ref=dec.id,
    )
    prop_svc = AgentProposalService(
        repo, _StubProposalAdapter(), allow_unverified_test_adapter=True
    )
    other_valid = prop_svc.generate_and_evaluate_proposal(env2.id, model="claude-sonnet-4-5")
    assert other_valid.proposal_valid is True

    harness = _FakeAppContainerHarness(tmp_path / "ac_ws")
    exec_svc = MissionExecutorService(repo, harness_runner=harness)
    before = _capture_snapshot(db, repo_root, harness)

    with pytest.raises(ExecutionPreconditionError, match="proposal_valid=1"):
        exec_svc.execute_envelope(
            env1.id,
            repo_root=repo_root,
            appcontainer_config=AppContainerConfig(
                python_exe=Path(sys.executable), profile_name="wave5_4_t5a", timeout_seconds=30
            ),
            python_args=["-c", "print('exact_ok')"],
            proposal_attempt_id=invalid_attempt.attempt_id,
        )
    _assert_no_side_effects(before, db, repo_root, harness)

    with pytest.raises(ExecutionPreconditionError, match="outro envelope"):
        exec_svc.execute_envelope(
            env1.id,
            repo_root=repo_root,
            appcontainer_config=AppContainerConfig(
                python_exe=Path(sys.executable), profile_name="wave5_4_t5b", timeout_seconds=30
            ),
            python_args=["-c", "print('exact_ok')"],
            proposal_attempt_id=other_valid.attempt_id,
        )
    _assert_no_side_effects(before, db, repo_root, harness)


def test_t6_egress_lifecycle_per_phase_same_envelope(tmp_path: Path) -> None:
    repo_root, db, repo, project, _stg, _dec, _pkg, env, _aid, _rid = _seed_vertical_context(
        tmp_path
    )
    adapter = _StubProposalAdapter()
    cloud_policy = EgressPolicy(
        mode=EgressMode.CLOUD_ALLOWLISTED,
        allowed_providers=("anthropic",),
        allowed_models=("claude-sonnet-4-5",),
        allowed_endpoints=("https://api.anthropic.com/v1/messages",),
        restricted_paths=("src/restricted",),
        forbidden_paths=("secrets.env",),
        max_egress_bytes=32768,
    )

    prop_svc = AgentProposalService(repo, adapter, allow_unverified_test_adapter=False)
    compiled_ctx = prop_svc._build_compiled_context(env, None)
    auth_ref = "seal_wave54_t6"
    principal = "lead@cockpit"

    meta = adapter.effective_egress_metadata(
        AgentProposalRequest(
            project_id=project.id,
            mission_id=env.mission_id,
            envelope_id=env.id,
            compiled_context=compiled_ctx,
            objective=env.objective,
            model="claude-sonnet-4-5",
        )
    )
    pkg_hash = compute_egress_package_hash(
        EgressPackage(
            compiled_context=compiled_ctx,
            objective=env.objective,
            opencode_config_json=meta["opencode_config_json"],
        ),
        EgressTarget(
            provider="anthropic",
            model="claude-sonnet-4-5",
            endpoint="https://api.anthropic.com/v1/messages",
            purpose="code_proposal",
            operation="propose",
            envelope_id=env.id,
            authenticated_principal=principal,
            authorization_ref=auth_ref,
        ),
    )
    record_egress_authorization(
        db,
        EgressAuthorization(
            authorization_ref=auth_ref,
            envelope_id=env.id,
            package_hash=pkg_hash,
            provider="anthropic",
            model="claude-sonnet-4-5",
            endpoint="https://api.anthropic.com/v1/messages",
            purpose="code_proposal",
            operation="propose",
            declared_actor="lead",
            authenticated_principal=principal,
            auth_mechanism="http_session_cookie",
            human_confirmation_evidence="confirm:wave54_t6",
            expires_at="2099-01-01T00:00:00+00:00",
        ),
    )

    harness = _FakeAppContainerHarness(tmp_path / "ac_ws")
    exec_svc = MissionExecutorService(repo, harness_runner=harness)

    # Estado 1: autorização cloud vigente (não consumida) bloqueia Fluxo 2 em local_only
    with pytest.raises(ExecutionPreconditionError, match="Inconsistência"):
        exec_svc.execute_envelope(
            env.id,
            repo_root=repo_root,
            appcontainer_config=AppContainerConfig(
                python_exe=Path(sys.executable), profile_name="wave5_4_t6_e1", timeout_seconds=30
            ),
            python_args=["-c", "print('exact_ok')"],
        )
    assert len(harness.calls) == 0
    assert repo.list_mission_executions(project.id, envelope_id=env.id) == []

    # Estado 2 (Fluxo 1): consome legitimamente a autorização cloud
    prop_res = prop_svc.generate_and_evaluate_proposal(
        env.id,
        model="claude-sonnet-4-5",
        egress_policy=cloud_policy,
        provider="anthropic",
        endpoint="https://api.anthropic.com/v1/messages",
        authorization_ref=auth_ref,
        expected_package_hash=pkg_hash,
        authenticated_principal=principal,
        trace_id="trc_wave54_t6",
    )
    assert prop_res.proposal_valid is True
    assert len(adapter.calls) == 1
    decisions = repo.list_egress_decisions(project.id, envelope_id=env.id)
    assert any(d.allowed and d.reason_code == "seal_verified_consumed" for d in decisions)

    # Estado 3: tentativa de reuso da mesma autorização consumida falha fechado sem chamar adaptador
    with pytest.raises(EgressBlockedError, match="egress_authorization_already_consumed"):
        prop_svc.generate_and_evaluate_proposal(
            env.id,
            model="claude-sonnet-4-5",
            egress_policy=cloud_policy,
            provider="anthropic",
            endpoint="https://api.anthropic.com/v1/messages",
            authorization_ref=auth_ref,
            expected_package_hash=pkg_hash,
            authenticated_principal=principal,
            trace_id="trc_wave54_t6_reuse",
        )
    assert len(adapter.calls) == 1

    # Estado 2 (Fluxo 2): no MESMO envelope, após consumo no Fluxo 1, local_only desbloqueia e conclui
    exec_rec = exec_svc.execute_envelope(
        env.id,
        repo_root=repo_root,
        appcontainer_config=AppContainerConfig(
            python_exe=Path(sys.executable), profile_name="wave5_4_t6_e2", timeout_seconds=30
        ),
        python_args=["-c", "print('exact_ok')"],
        proposal_attempt_id=prop_res.attempt_id,
        trace_id=prop_res.trace_id,
    )
    assert len(harness.calls) == 1
    assert exec_rec.final_status == MissionEnvelopeStatus.COMPLETED
    assert exec_rec.envelope_id == env.id
    assert exec_rec.trace_id == prop_res.trace_id
    assert exec_rec.proposal_attempt_id == prop_res.attempt_id


def test_t7_real_mcp_server_execution_bound_and_zero_tcb_boundary(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert TCB_VERSION == "2026-12-24.v2"
    (
        repo_root,
        db,
        repo,
        project,
        _stg,
        _dec,
        pkg,
        env,
        allowed_id,
        restricted_id,
    ) = _seed_vertical_context(tmp_path, express_external_auth=True)

    prop_svc = AgentProposalService(
        repo, _StubProposalAdapter(), allow_unverified_test_adapter=True
    )
    prop_res = prop_svc.generate_and_evaluate_proposal(
        env.id, model="claude-sonnet-4-5", trace_id="trc_wave54_t7"
    )
    assert prop_res.proposal_valid is True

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

    def _talk_to_real_mcp() -> None:
        assert len(spawned) == 1
        proc, mcp_env = spawned[0]
        assert mcp_env.get("COCKPIT_MCP_REQUIRE_EXECUTION_BOUND") == "1"

        cred_store = CredentialStore(db)
        tok_hash = CredentialStore.hash_credential(mcp_env["COCKPIT_MCP_TOKEN"])
        live_cred = cred_store.get_credential_by_hash(tok_hash)
        assert live_cred is not None
        assert live_cred.grant_scope == GrantScope.EXECUTION_BOUND
        assert live_cred.envelope_id == env.id
        assert live_cred.execution_id is not None

        mcp_outcomes["allowed"] = _mcp_stdio_call_resolve_pointer(
            proc,
            project_id=project.id,
            package_id=pkg.id,
            entity_id=allowed_id,
            envelope_id=env.id,
            request_id="req_54_allowed",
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
                                "request_id": "req_54_forbidden",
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

    harness = _FakeAppContainerHarness(tmp_path / "ac_ws", on_before_post=_talk_to_real_mcp)
    exec_svc = MissionExecutorService(
        repo,
        harness_runner=harness,
        mcp_server_launcher=launch_wired_execution_mcp_server,
        mcp_wired=True,
    )
    exec_rec = exec_svc.execute_envelope(
        env.id,
        repo_root=repo_root,
        appcontainer_config=AppContainerConfig(
            python_exe=Path(sys.executable), profile_name="wave5_4_t7", timeout_seconds=30
        ),
        python_args=["-c", "print('exact_ok')"],
        proposal_attempt_id=prop_res.attempt_id,
        trace_id=prop_res.trace_id,
        enable_mcp=True,
    )
    assert exec_rec.final_status == MissionEnvelopeStatus.COMPLETED
    assert mcp_outcomes["allowed"]["allowed"] is True
    assert mcp_outcomes["allowed"]["data"]["untrusted"] is True
    assert mcp_outcomes["forbidden"]["allowed"] is False

    proc, mcp_env = spawned[0]
    assert proc.poll() is not None
    cred_store = CredentialStore(db)
    tok_hash = CredentialStore.hash_credential(mcp_env["COCKPIT_MCP_TOKEN"])
    cred = cred_store.get_credential_by_hash(tok_hash)
    assert cred is not None
    assert cred.execution_id == exec_rec.id
    assert cred_store.is_revoked(cred.token_id) is True

    monkeypatch.setattr(mcp_entrypoint_mod.subprocess, "Popen", real_popen)


def test_t8_termination_unconfirmed_blocks_automatic_retry_and_followup(tmp_path: Path) -> None:
    repo_root, _db, repo, project, stage, _dec, _pkg, env, _aid, _rid = _seed_vertical_context(
        tmp_path, retry_budget=0
    )
    prop_svc = AgentProposalService(
        repo, _StubProposalAdapter(), allow_unverified_test_adapter=True
    )
    prop_res = prop_svc.generate_and_evaluate_proposal(
        env.id, model="claude-sonnet-4-5", trace_id="trc_wave54_t8"
    )

    harness = _FakeAppContainerHarness(
        tmp_path / "ac_ws",
        exit_code=0,
        termination_state=TerminationState.TERMINATION_UNCONFIRMED,
    )
    exec_svc = MissionExecutorService(repo, harness_runner=harness)
    exec_rec = exec_svc.execute_envelope(
        env.id,
        repo_root=repo_root,
        appcontainer_config=AppContainerConfig(
            python_exe=Path(sys.executable), profile_name="wave5_4_t8", timeout_seconds=30
        ),
        python_args=["-c", "print('exact_ok')"],
        proposal_attempt_id=prop_res.attempt_id,
        trace_id=prop_res.trace_id,
    )
    assert exec_rec.final_status == MissionEnvelopeStatus.INTERRUPTED
    assert exec_rec.termination_state == "termination_unconfirmed"

    attempts = repo.list_proposal_attempts(project.id, envelope_id=env.id)
    assert len(attempts) == 1
    attempt = attempts[0]

    sc_svc = SelfCorrectionService(repo)
    delta = sc_svc.derive_failure_delta_for_envelope(
        project_id=project.id,
        envelope_id=env.id,
        created_at=attempt.finished_at or attempt.started_at,
        attempt_id=attempt.attempt_id,
        execution_id=exec_rec.id,
    )
    assert delta.failure_class == FailureClass.GOVERNANCE_OR_AUTH
    assert delta.recommended_action == RecommendedContextAction.DO_NOT_RETRY

    plan = sc_svc.prepare_retry_compilation(
        project_id=project.id,
        envelope_id=env.id,
        stage_id=stage.id,
        route=RouteType.FOCUS,
        budget_limit=2000,
        created_at=attempt.finished_at or attempt.started_at,
        attempt_id=attempt.attempt_id,
        execution_id=exec_rec.id,
    )
    assert plan.retry_allowed is False

    with pytest.raises(RetryGovernanceError, match="retry_allowed"):
        sc_svc.prepare_retry_followup_envelope(
            project_id=project.id,
            source_envelope_id=env.id,
            plan=plan,
            actor="self_correction",
            replan_rationale="Nao deve criar v2",
            prior_verification_ref=exec_rec.id,
        )
    envelopes = repo.list_mission_envelopes(project.id, mission_id=env.mission_id)
    assert len(envelopes) == 1


def test_t9_recoverable_failure_and_governed_retry_v2_proposal_only(tmp_path: Path) -> None:
    repo_root, _db, repo, project, stage, dec, _pkg, env1, _aid, _rid = _seed_vertical_context(
        tmp_path, retry_budget=1
    )
    adapter = _StubProposalAdapter()
    prop_svc = AgentProposalService(repo, adapter, allow_unverified_test_adapter=True)
    prop1 = prop_svc.generate_and_evaluate_proposal(
        env1.id, model="claude-sonnet-4-5", trace_id="trc_wave54_t9"
    )
    assert prop1.proposal_valid is True

    harness = _FakeAppContainerHarness(
        tmp_path / "ac_ws",
        exit_code=1,
        termination_state=TerminationState.TERMINATION_CONFIRMED,
    )
    exec_svc = MissionExecutorService(repo, harness_runner=harness)
    exec_rec = exec_svc.execute_envelope(
        env1.id,
        repo_root=repo_root,
        appcontainer_config=AppContainerConfig(
            python_exe=Path(sys.executable), profile_name="wave5_4_t9", timeout_seconds=30
        ),
        python_args=["-c", "print('exact_ok')"],
        proposal_attempt_id=prop1.attempt_id,
        trace_id=prop1.trace_id,
    )
    assert exec_rec.final_status == MissionEnvelopeStatus.INTERRUPTED

    attempts = repo.list_proposal_attempts(project.id, envelope_id=env1.id)
    attempt = attempts[0]

    sc_svc = SelfCorrectionService(repo)
    plan = sc_svc.prepare_retry_compilation(
        project_id=project.id,
        envelope_id=env1.id,
        stage_id=stage.id,
        route=RouteType.FOCUS,
        budget_limit=2000,
        created_at=attempt.finished_at or attempt.started_at,
        attempt_id=attempt.attempt_id,
        execution_id=exec_rec.id,
    )
    assert plan.retry_allowed is True

    prep = sc_svc.prepare_retry_followup_envelope(
        project_id=project.id,
        source_envelope_id=env1.id,
        plan=plan,
        actor="self_correction",
        replan_rationale="Retry v2 apos falha funcional",
        prior_verification_ref=exec_rec.id,
    )
    v2 = prep.followup_envelope
    assert v2.status == MissionEnvelopeStatus.DRAFT
    assert v2.retry_budget == 0
    assert v2.supersedes_envelope_id == env1.id

    env_svc = MissionEnvelopeService(repo)
    v2 = env_svc.validate_envelope(v2.id, actor="validator")
    v2 = env_svc.authorize_envelope(v2.id, authorized_by="lead", authorization_ref=dec.id)

    dispatch_res = sc_svc.dispatch_authorized_retry_proposal(
        project_id=project.id,
        followup_envelope_id=v2.id,
        rendered_context=prep.rendered_context,
        proposal_service=prop_svc,
        model="claude-sonnet-4-5",
        trace_id=prop1.trace_id,
    )
    assert dispatch_res.proposal_valid is True
    assert dispatch_res.execution_authorized is False
    assert dispatch_res.task_succeeded is False
    assert dispatch_res.proposal_result.trace_id == prop1.trace_id
    assert dispatch_res.proposal_result.execution_kind == "proposal_only"
