"""Testes da Fase 3 da Etapa 6.4B — Persistência real das tentativas em /propose."""

from __future__ import annotations

import os
import shutil
import sqlite3
import subprocess
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from cockpit.api.app import create_app
from cockpit.api.session_auth import AUTHENTICATED_PRINCIPAL
from cockpit.domain.enums import LifecycleState, StageStatus
from cockpit.domain.models import CommandSpec, Decision, Project, Stage
from cockpit.domain.security import compute_content_hash
from cockpit.harness.win_appcontainer import (
    AppContainerConfig,
    AppContainerResult,
    ExecutionEvidence,
    PhaseStatus,
    TerminationState,
)
from cockpit.repositories.database import Database
from cockpit.repositories.store import CockpitRepository, ConcurrentModificationError
from cockpit.services.agent_gateway import (
    AgentProposalRequest,
    AgentProposalResult,
    AgentProposalStatus,
)
from cockpit.services.agent_proposal import AgentProposalService, EgressBlockedError
from cockpit.services.egress_governance import (
    EgressAuthorization,
    EgressMode,
    EgressPackage,
    EgressPolicy,
    EgressTarget,
    compute_egress_package_hash,
    record_egress_authorization,
)
from cockpit.services.mission_envelope import MissionEnvelopeService
from cockpit.services.mission_executor import MissionExecutorService
from cockpit.services.observability_correlation import ObservabilityCorrelationError


def _init_git_repo(repo_dir: Path) -> None:
    repo_dir.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init"], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "ci@cockpit.local"], cwd=repo_dir, check=True)
    subprocess.run(["git", "config", "user.name", "Cockpit CI"], cwd=repo_dir, check=True)
    (repo_dir / "src").mkdir(exist_ok=True)
    (repo_dir / "src" / "app.py").write_text("print('base')\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo_dir, check=True, capture_output=True)


class _ConfigurableAdapter:
    adapter_name = "configurable_cloud"

    def __init__(
        self,
        *,
        provider: str = "anthropic",
        endpoint: str = "https://api.anthropic.com/v1/messages",
        handler: Callable[[AgentProposalRequest], AgentProposalResult] | None = None,
    ) -> None:
        self.provider = provider
        self.endpoint = endpoint
        self.handler = handler
        self.calls: list[AgentProposalRequest] = []

    def effective_egress_metadata(self, request: AgentProposalRequest) -> dict[str, object]:
        return {
            "provider": self.provider,
            "model": request.model,
            "endpoint": self.endpoint,
            "opencode_config_json": {"default_agent": "cockpit_proposal_only"},
        }

    def generate_proposal(self, request: AgentProposalRequest) -> AgentProposalResult:
        self.calls.append(request)
        if self.handler is not None:
            return self.handler(request)
        req_hash = compute_content_hash(request.model_dump(mode="json"))
        stdout = '{"ok": true}'
        return AgentProposalResult(
            observable_repo_integrity_verified=True,
            status=AgentProposalStatus.PROPOSAL_READY,
            termination_state="termination_confirmed",
            exit_code=0,
            proposal_kind="draft_plan",
            proposed_plan={"steps": ["Editar src/app.py"]},
            proposed_files=["src/app.py"],
            sanitized_stdout=stdout,
            adapter_name=self.adapter_name,
            model=request.model,
            request_hash=req_hash,
            output_hash=compute_content_hash(stdout),
            started_at="2026-12-18T00:00:00+00:00",
            finished_at="2026-12-18T00:00:01+00:00",
        )


def _seed_env(tmp_path: Path, *, authorize: bool = True) -> dict[str, object]:
    db_path = tmp_path / "phase3.db"
    db = Database(db_path)
    repo = CockpitRepository(db)
    repo_dir = tmp_path / "repo"
    _init_git_repo(repo_dir)

    project = repo.create_project(Project(name="Phase3", north_star="Persistência 6.4B"))
    repo.update_project_source_root(project.id, str(repo_dir))
    stage = repo.create_stage(
        Stage(
            project_id=project.id,
            title="Etapa 6.4B",
            objective="Testar persistência",
            status=StageStatus.ACTIVE,
        )
    )
    decision = repo.create_decision(
        Decision(
            project_id=project.id,
            stage_id=stage.id,
            statement="Autorizar",
            rationale="Teste Fase 3",
            author="lead",
            lifecycle_state=LifecycleState.APPROVED,
        )
    )
    env_svc = MissionEnvelopeService(repo)
    env = env_svc.create_envelope(
        project_id=project.id,
        goal_id="goal_p3",
        base_ref="HEAD",
        objective="Corrigir src/app.py",
        allowed_read_paths=["."],
        allowed_write_paths=["src"],
        forbidden_paths=[".env"],
        allowed_commands=[CommandSpec(executable="python.exe", argv=["-c", "pass"])],
        execution_policy_id="local_only",
        acceptance_criteria=["pytest pass"],
    )
    env = env_svc.validate_envelope(env.id, actor="validator")
    if authorize:
        env = env_svc.authorize_envelope(
            env.id, authorized_by="sovereign", authorization_ref=decision.id
        )
    return {
        "db_path": db_path,
        "db": db,
        "repo": repo,
        "repo_dir": repo_dir,
        "env": env,
        "env_svc": env_svc,
        "decision": decision,
    }


def _cloud_policy() -> EgressPolicy:
    return EgressPolicy(
        mode=EgressMode.CLOUD_ALLOWLISTED,
        allowed_providers=("anthropic",),
        allowed_models=("claude-sonnet-4-5",),
        allowed_endpoints=("https://api.anthropic.com/v1/messages",),
        forbidden_paths=(".env",),
        max_egress_bytes=65536,
    )


def _authorize_egress(
    db: Database,
    *,
    env_id: str,
    compiled_context: str,
    objective: str,
    auth_ref: str = "auth_p3_001",
) -> None:
    target = EgressTarget(
        provider="anthropic",
        model="claude-sonnet-4-5",
        endpoint="https://api.anthropic.com/v1/messages",
        purpose="code_proposal",
        operation="propose",
        envelope_id=env_id,
        authenticated_principal=AUTHENTICATED_PRINCIPAL,
        authorization_ref=auth_ref,
    )
    pkg = EgressPackage(
        compiled_context=compiled_context,
        objective=objective,
        opencode_config_json={"default_agent": "cockpit_proposal_only"},
    )
    pkg_hash = compute_egress_package_hash(pkg, target)
    record_egress_authorization(
        db,
        EgressAuthorization(
            authorization_ref=auth_ref,
            envelope_id=env_id,
            package_hash=pkg_hash,
            provider="anthropic",
            model="claude-sonnet-4-5",
            endpoint="https://api.anthropic.com/v1/messages",
            purpose="code_proposal",
            operation="propose",
            authenticated_principal=AUTHENTICATED_PRINCIPAL,
            human_confirmation_evidence="confirmed_by_sovereign",
            expires_at="2099-12-31T23:59:59+00:00",
        ),
    )


def _fetch_attempts(db: Database, envelope_id: str) -> list[sqlite3.Row]:
    with db.connect() as conn:
        return conn.execute(
            "SELECT * FROM proposal_attempts WHERE envelope_id = ? ORDER BY attempt_number ASC;",
            (envelope_id,),
        ).fetchall()


def _fake_harness_runner(tmp_path: Path):
    def _runner(
        config: AppContainerConfig,
        python_args: Sequence[str],
        *,
        working_subdir: str | None = None,
        pre_execution_hook: Callable[[Path], None] | None = None,
        post_execution_hook: Callable[[Path, AppContainerResult], None] | None = None,
    ) -> AppContainerResult:
        work_dir = tmp_path / "sandbox_run"
        if work_dir.exists():
            shutil.rmtree(work_dir)
        process_cwd = work_dir / (working_subdir or "cwd")
        work_dir.mkdir(parents=True, exist_ok=True)
        try:
            if pre_execution_hook is not None:
                pre_execution_hook(process_cwd)
            (process_cwd / "src" / "app.py").write_text("print('executed')\n", encoding="utf-8")
            res = AppContainerResult(
                exit_code=0,
                stdout="OK\n",
                stderr="",
                output_truncated=False,
                timed_out=False,
                termination_state=TerminationState.TERMINATION_CONFIRMED,
                evidence=ExecutionEvidence(
                    creation=PhaseStatus.VERIFIED,
                    identity=PhaseStatus.VERIFIED,
                    environment=PhaseStatus.VERIFIED,
                    filesystem=PhaseStatus.VERIFIED,
                    network=PhaseStatus.NOT_APPLICABLE,
                    termination=TerminationState.TERMINATION_CONFIRMED,
                    cleanup=PhaseStatus.VERIFIED,
                ),
                cleanup_errors=(),
                profile_name="cockpit.ac.test",
                work_root=work_dir,
                cwd=process_cwd,
            )
            if post_execution_hook is not None:
                post_execution_hook(process_cwd, res)
            return res
        finally:
            if work_dir.exists():
                shutil.rmtree(work_dir, ignore_errors=True)

    return _runner


def test_persists_egress_blocks_and_denials_with_real_gate_ids(tmp_path: Path) -> None:
    fx = _seed_env(tmp_path)
    db: Database = fx["db"]  # type: ignore[assignment]
    repo: CockpitRepository = fx["repo"]  # type: ignore[assignment]
    env = fx["envelope"] if "envelope" in fx else fx["env"]
    policy = _cloud_policy()

    # 1. BLOCKED_PRE_EGRESS: effective_target_mismatch (no gate decision created)
    mismatch_adapter = _ConfigurableAdapter(provider="openai")
    svc_mismatch = AgentProposalService(repo, mismatch_adapter, egress_policy=policy)
    with pytest.raises(EgressBlockedError) as exc1:
        svc_mismatch.generate_and_evaluate_proposal(
            env.id,  # type: ignore[attr-defined]
            model="claude-sonnet-4-5",
            provider="anthropic",
            endpoint="https://api.anthropic.com/v1/messages",
            trace_id="trc_blocks",
        )
    assert exc1.value.reason_code == "effective_target_mismatch"
    assert mismatch_adapter.calls == []

    # 2. EGRESS_DENIED: policy denial (policy_dec created, sealed None)
    ok_adapter = _ConfigurableAdapter()
    svc_ok = AgentProposalService(repo, ok_adapter, egress_policy=policy)
    with pytest.raises(EgressBlockedError) as exc2:
        svc_ok.generate_and_evaluate_proposal(
            env.id,  # type: ignore[attr-defined]
            model="claude-sonnet-4-5",
            provider="anthropic",
            endpoint="https://api.anthropic.com/v1/messages",
            trace_id="trc_blocks",
        )
    assert exc2.value.decision is not None
    assert ok_adapter.calls == []

    # 3. EGRESS_DENIED: seal denial after policy allowed (both policy_dec and sealed_dec created)
    with pytest.raises(EgressBlockedError):
        svc_ok.generate_and_evaluate_proposal(
            env.id,  # type: ignore[attr-defined]
            model="claude-sonnet-4-5",
            provider="anthropic",
            endpoint="https://api.anthropic.com/v1/messages",
            compiled_context="Safe context",
            authorization_ref="auth_missing",
            authenticated_principal=AUTHENTICATED_PRINCIPAL,
            trace_id="trc_blocks",
        )

    # 4. BLOCKED_PRE_EGRESS: workspace materialization failure (policy_dec created, sealed None)
    (fx["repo_dir"] / "src" / "app.py").write_text(f"TOKEN = 'ghp_{'a' * 36}'\n", encoding="utf-8")  # type: ignore[operator]
    subprocess.run(["git", "add", "src/app.py"], cwd=fx["repo_dir"], check=True, capture_output=True)  # type: ignore[arg-type]
    subprocess.run(["git", "commit", "-m", "add secret"], cwd=fx["repo_dir"], check=True, capture_output=True)  # type: ignore[arg-type]
    svc_ws = AgentProposalService(
        repo,
        _ConfigurableAdapter(),
        egress_policy=EgressPolicy(
            mode=EgressMode.CLOUD_ALLOWLISTED,
            allowed_providers=("anthropic",),
            allowed_models=("claude-sonnet-4-5",),
            allowed_endpoints=("https://api.anthropic.com/v1/messages",),
            forbidden_paths=(),
            max_egress_bytes=65536,
        ),
    )
    with pytest.raises(EgressBlockedError) as exc4:
        svc_ws.generate_and_evaluate_proposal(
            env.id,  # type: ignore[attr-defined]
            model="claude-sonnet-4-5",
            provider="anthropic",
            endpoint="https://api.anthropic.com/v1/messages",
            authorization_ref="auth_ws",
            authenticated_principal=AUTHENTICATED_PRINCIPAL,
            repo_root=fx["repo_dir"],  # type: ignore[arg-type]
            materialize_workspace=True,
            trace_id="trc_blocks",
        )
    assert exc4.value.reason_code == "workspace_materialization_failed"

    rows = _fetch_attempts(db, env.id)  # type: ignore[attr-defined]
    assert len(rows) == 4
    assert [r["attempt_number"] for r in rows] == [1, 2, 3, 4]
    assert [r["outcome_status"] for r in rows] == [
        "BLOCKED_PRE_EGRESS",
        "EGRESS_DENIED",
        "EGRESS_DENIED",
        "BLOCKED_PRE_EGRESS",
    ]
    assert all(r["proposal_valid"] is None for r in rows)
    assert rows[0]["policy_egress_decision_id"] is None
    assert rows[0]["sealed_egress_decision_id"] is None
    assert rows[1]["policy_egress_decision_id"] is not None
    assert rows[1]["sealed_egress_decision_id"] is None
    assert rows[2]["policy_egress_decision_id"] is not None
    assert rows[2]["sealed_egress_decision_id"] is not None
    assert rows[3]["policy_egress_decision_id"] is not None
    assert rows[3]["sealed_egress_decision_id"] is None
    assert all(r["tokens_source"] == "UNAVAILABLE" and r["cost_source"] == "UNAVAILABLE" for r in rows)
    assert all(r["ndjson_step_count"] == 0 and r["duration_source"] == "MEASURED" for r in rows)


def test_persists_all_post_adapter_outcomes_and_unavailable_metrics(tmp_path: Path) -> None:
    fx = _seed_env(tmp_path)
    db: Database = fx["db"]  # type: ignore[assignment]
    repo: CockpitRepository = fx["repo"]  # type: ignore[assignment]
    env = fx["env"]

    # 1. ADAPTER_ERROR (TimeoutError)
    def _timeout(_req: AgentProposalRequest) -> AgentProposalResult:
        raise TimeoutError("timed out")

    svc_timeout = AgentProposalService(
        repo, _ConfigurableAdapter(handler=_timeout), allow_unverified_test_adapter=True
    )
    r1 = svc_timeout.generate_and_evaluate_proposal(
        env.id, model="claude-sonnet-4-5", trace_id="trc_post"  # type: ignore[attr-defined]
    )

    # 2. INVALID_OUTPUT
    def _invalid_out(req: AgentProposalRequest) -> AgentProposalResult:
        return AgentProposalResult(
            observable_repo_integrity_verified=True,
            status=AgentProposalStatus.INVALID_OUTPUT,
            termination_state="termination_confirmed",
            exit_code=0,
            adapter_name="configurable_cloud",
            model=req.model,
            request_hash=compute_content_hash(req.model_dump(mode="json")),
            started_at="2026-12-18T00:00:00+00:00",
            finished_at="2026-12-18T00:00:01+00:00",
        )

    svc_inv_out = AgentProposalService(
        repo, _ConfigurableAdapter(handler=_invalid_out), allow_unverified_test_adapter=True
    )
    r2 = svc_inv_out.generate_and_evaluate_proposal(
        env.id, model="claude-sonnet-4-5", trace_id="trc_post"  # type: ignore[attr-defined]
    )

    # 3. PROPOSAL_INVALID (forbidden path violation)
    def _bad_path(req: AgentProposalRequest) -> AgentProposalResult:
        stdout = '{"ok": true}'
        return AgentProposalResult(
            observable_repo_integrity_verified=True,
            status=AgentProposalStatus.PROPOSAL_READY,
            termination_state="termination_confirmed",
            exit_code=0,
            proposal_kind="draft_plan",
            proposed_plan={"steps": ["leak"]},
            proposed_files=[".env"],
            sanitized_stdout=stdout,
            adapter_name="configurable_cloud",
            model=req.model,
            request_hash=compute_content_hash(req.model_dump(mode="json")),
            output_hash=compute_content_hash(stdout),
            started_at="2026-12-18T00:00:00+00:00",
            finished_at="2026-12-18T00:00:01+00:00",
        )

    svc_bad_path = AgentProposalService(
        repo, _ConfigurableAdapter(handler=_bad_path), allow_unverified_test_adapter=True
    )
    r3 = svc_bad_path.generate_and_evaluate_proposal(
        env.id, model="claude-sonnet-4-5", trace_id="trc_post"  # type: ignore[attr-defined]
    )

    # 4. PROPOSAL_VALID (with real cloud egress gates)
    _authorize_egress(
        db,
        env_id=env.id,  # type: ignore[attr-defined]
        compiled_context="Safe context",
        objective=env.objective,  # type: ignore[attr-defined]
    )
    svc_valid = AgentProposalService(repo, _ConfigurableAdapter(), egress_policy=_cloud_policy())
    r4 = svc_valid.generate_and_evaluate_proposal(
        env.id,  # type: ignore[attr-defined]
        model="claude-sonnet-4-5",
        provider="anthropic",
        endpoint="https://api.anthropic.com/v1/messages",
        compiled_context="Safe context",
        authorization_ref="auth_p3_001",
        authenticated_principal=AUTHENTICATED_PRINCIPAL,
        trace_id="trc_post",
    )

    assert [r1.attempt_number, r2.attempt_number, r3.attempt_number, r4.attempt_number] == [1, 2, 3, 4]
    assert r4.proposal_valid is True

    rows = _fetch_attempts(db, env.id)  # type: ignore[attr-defined]
    assert [(r["outcome_status"], r["proposal_valid"]) for r in rows] == [
        ("ADAPTER_ERROR", None),
        ("INVALID_OUTPUT", None),
        ("PROPOSAL_INVALID", 0),
        ("PROPOSAL_VALID", 1),
    ]
    assert rows[3]["policy_egress_decision_id"] is not None
    assert rows[3]["sealed_egress_decision_id"] is not None
    for row in rows:
        assert row["tokens_in"] is None
        assert row["tokens_out"] is None
        assert row["tokens_source"] == "UNAVAILABLE"
        assert row["cost_usd"] is None
        assert row["cost_source"] == "UNAVAILABLE"
        assert row["ndjson_step_count"] == 0
        assert row["duration_source"] == "MEASURED"
        assert row["duration_ms"] >= 0


def test_persists_before_concurrent_modification_and_concurrent_allocation(tmp_path: Path) -> None:
    fx = _seed_env(tmp_path)
    db: Database = fx["db"]  # type: ignore[assignment]
    repo: CockpitRepository = fx["repo"]  # type: ignore[assignment]
    env = fx["env"]

    # Concurrent attempt_number allocation across threads sharing trace_id
    def _worker(_idx: int) -> int:
        svc = AgentProposalService(repo, _ConfigurableAdapter(), allow_unverified_test_adapter=True)
        res = svc.generate_and_evaluate_proposal(
            env.id, model="claude-sonnet-4-5", trace_id="trc_conc"  # type: ignore[attr-defined]
        )
        return res.attempt_number

    with ThreadPoolExecutor(max_workers=5) as pool:
        nums = list(pool.map(_worker, range(5)))
    assert sorted(nums) == [1, 2, 3, 4, 5]

    # ConcurrentModificationError still persists the attempt before raising
    def _mutate_envelope(req: AgentProposalRequest) -> AgentProposalResult:
        with db.transaction() as conn:
            conn.execute(
                "UPDATE mission_envelopes SET envelope_hash = 'tampered' WHERE id = ?;",
                (req.envelope_id,),
            )
        return _ConfigurableAdapter().generate_proposal(req)

    svc_conc = AgentProposalService(
        repo, _ConfigurableAdapter(handler=_mutate_envelope), allow_unverified_test_adapter=True
    )
    with pytest.raises(ConcurrentModificationError):
        svc_conc.generate_and_evaluate_proposal(
            env.id, model="claude-sonnet-4-5", trace_id="trc_conc"  # type: ignore[attr-defined]
        )

    rows = _fetch_attempts(db, env.id)  # type: ignore[attr-defined]
    assert [r["attempt_number"] for r in rows] == [1, 2, 3, 4, 5, 6]
    assert rows[-1]["outcome_status"] == "PROPOSAL_VALID"


def test_persistence_failure_propagates_without_adapter_retry_or_http_200(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fx = _seed_env(tmp_path)
    adapter = _ConfigurableAdapter()
    app = create_app(fx["db_path"], session_secret="s-p3", bootstrap_code="b-p3")  # type: ignore[arg-type]
    app.state.agent_adapter = adapter
    app.state.allow_unverified_test_adapter = True

    client = TestClient(app, raise_server_exceptions=False)
    assert client.get("/?bootstrap=b-p3", follow_redirects=False).status_code == 303

    def _boom(*_args: object, **_kwargs: object) -> object:
        raise sqlite3.OperationalError("simulated disk full")

    monkeypatch.setattr("cockpit.services.agent_proposal.record_proposal_attempt", _boom)

    env = fx["env"]
    resp = client.post(
        f"/api/envelopes/{env.id}/propose",  # type: ignore[attr-defined]
        json={"model": "claude-sonnet-4-5", "trace_id": "trc_db_fail"},
    )
    assert resp.status_code == 500
    assert len(adapter.calls) == 1
    assert _fetch_attempts(fx["db"], env.id) == []  # type: ignore[arg-type, attr-defined]


def test_http_propose_to_execute_handoff_end_to_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fx = _seed_env(tmp_path)
    db: Database = fx["db"]  # type: ignore[assignment]
    repo: CockpitRepository = fx["repo"]  # type: ignore[assignment]
    env = fx["env"]

    _authorize_egress(
        db,
        env_id=env.id,  # type: ignore[attr-defined]
        compiled_context="Safe context",
        objective=env.objective,  # type: ignore[attr-defined]
    )

    monkeypatch.setenv("COCKPIT_HARNESS_ENABLED", "1")
    monkeypatch.setattr("cockpit.api.l3_routes.os", SimpleNamespace(name="nt", environ=os.environ))
    monkeypatch.setenv("COCKPIT_PYTHON_EXE", str(tmp_path / "python.exe"))
    monkeypatch.setenv("COCKPIT_SANDBOX_ROOT", str(tmp_path / "sandbox"))

    app = create_app(fx["db_path"], session_secret="s-e2e", bootstrap_code="b-e2e")  # type: ignore[arg-type]
    app.state.agent_adapter = _ConfigurableAdapter()
    app.state.egress_policy = _cloud_policy()
    app.state.l3_executor = MissionExecutorService(repo, harness_runner=_fake_harness_runner(tmp_path))

    client = TestClient(app)
    assert client.get("/?bootstrap=b-e2e", follow_redirects=False).status_code == 303

    propose_resp = client.post(
        f"/api/envelopes/{env.id}/propose",  # type: ignore[attr-defined]
        json={
            "model": "claude-sonnet-4-5",
            "provider": "anthropic",
            "endpoint": "https://api.anthropic.com/v1/messages",
            "compiled_context": "Safe context",
            "authorization_ref": "auth_p3_001",
            "trace_id": "trc_e2e_1",
        },
    )
    assert propose_resp.status_code == 200
    prop = propose_resp.json()
    assert prop["trace_id"] == "trc_e2e_1"
    assert prop["attempt_number"] == 1
    assert prop["proposal_valid"] is True

    exec_resp = client.post(
        f"/api/envelopes/{env.id}/execute",  # type: ignore[attr-defined]
        json={
            "repo_root": str(fx["repo_dir"]),
            "python_args": ["-c", "pass"],
            "proposal_attempt_id": prop["attempt_id"],
            "trace_id": prop["trace_id"],
        },
    )
    assert exec_resp.status_code == 200
    exe = exec_resp.json()
    assert exe["proposal_attempt_id"] == prop["attempt_id"]
    assert exe["trace_id"] == "trc_e2e_1"
    attempts = _fetch_attempts(db, env.id)  # type: ignore[attr-defined]
    assert len(attempts) == 1
    assert attempts[0]["egress_mode"] == "cloud_allowlisted"


def test_adapter_error_precedence_over_output_truncated_and_invalid_output(tmp_path: Path) -> None:
    fx = _seed_env(tmp_path)
    db: Database = fx["db"]  # type: ignore[assignment]
    repo: CockpitRepository = fx["repo"]  # type: ignore[assignment]
    env = fx["env"]

    def _make_truncated_handler(status: AgentProposalStatus, *, with_payload: bool = False):
        def _handler(req: AgentProposalRequest) -> AgentProposalResult:
            stdout = '{"ok": true}'
            return AgentProposalResult(
                observable_repo_integrity_verified=True,
                status=status,
                termination_state="termination_confirmed",
                exit_code=1 if status != AgentProposalStatus.PROPOSAL_READY else 0,
                proposal_kind="draft_plan" if with_payload else "none",
                proposed_plan={"steps": ["a"]} if with_payload else None,
                proposed_files=["src/app.py"] if with_payload else [],
                sanitized_stdout=stdout,
                output_truncated=True,
                adapter_name="configurable_cloud",
                model=req.model,
                request_hash=compute_content_hash(req.model_dump(mode="json")),
                output_hash=compute_content_hash(stdout),
                started_at="2026-12-18T00:00:00+00:00",
                finished_at="2026-12-18T00:00:01+00:00",
            )

        return _handler

    for status in (
        AgentProposalStatus.AGENT_FAILED,
        AgentProposalStatus.TIMED_OUT,
        AgentProposalStatus.PROPOSAL_READY,
    ):
        svc = AgentProposalService(
            repo,
            _ConfigurableAdapter(handler=_make_truncated_handler(status, with_payload=(status == AgentProposalStatus.PROPOSAL_READY))),
            allow_unverified_test_adapter=True,
        )
        res = svc.generate_and_evaluate_proposal(
            env.id,  # type: ignore[attr-defined]
            model="claude-sonnet-4-5",
            trace_id="trc_trunc",
        )
        assert res.proposal_valid is False

    rows = _fetch_attempts(db, env.id)  # type: ignore[attr-defined]
    assert [(r["outcome_status"], r["proposal_valid"]) for r in rows] == [
        ("ADAPTER_ERROR", None),
        ("ADAPTER_ERROR", None),
        ("INVALID_OUTPUT", None),
    ]


def test_observability_correlation_error_returns_http_500_without_leaking_details(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fx = _seed_env(tmp_path)
    adapter = _ConfigurableAdapter()
    app = create_app(fx["db_path"], session_secret="s-500", bootstrap_code="b-500")  # type: ignore[arg-type]
    app.state.agent_adapter = adapter
    app.state.allow_unverified_test_adapter = True

    client = TestClient(app)
    assert client.get("/?bootstrap=b-500", follow_redirects=False).status_code == 303

    def _corr_boom(*_args: object, **_kwargs: object) -> object:
        raise ObservabilityCorrelationError("segredo_interno_tabela_x")

    monkeypatch.setattr("cockpit.services.agent_proposal.record_proposal_attempt", _corr_boom)

    env = fx["env"]
    resp = client.post(
        f"/api/envelopes/{env.id}/propose",  # type: ignore[attr-defined]
        json={"model": "claude-sonnet-4-5", "trace_id": "trc_corr_500"},
    )
    assert resp.status_code == 500
    assert "segredo_interno_tabela_x" not in resp.text
    assert len(adapter.calls) == 1
    assert _fetch_attempts(fx["db"], env.id) == []  # type: ignore[arg-type, attr-defined]


def test_create_evidence_failure_keeps_persisted_attempt_and_does_not_retry_adapter(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fx = _seed_env(tmp_path)
    db: Database = fx["db"]  # type: ignore[assignment]
    adapter = _ConfigurableAdapter()
    app = create_app(fx["db_path"], session_secret="s-ev", bootstrap_code="b-ev")  # type: ignore[arg-type]
    app.state.agent_adapter = adapter
    app.state.allow_unverified_test_adapter = True

    client = TestClient(app, raise_server_exceptions=False)
    assert client.get("/?bootstrap=b-ev", follow_redirects=False).status_code == 303

    def _ev_boom(*_args: object, **_kwargs: object) -> object:
        raise sqlite3.OperationalError("simulated evidence write failure")

    monkeypatch.setattr(CockpitRepository, "create_evidence", _ev_boom)

    env = fx["env"]
    resp = client.post(
        f"/api/envelopes/{env.id}/propose",  # type: ignore[attr-defined]
        json={"model": "claude-sonnet-4-5", "trace_id": "trc_ev_fail"},
    )
    assert resp.status_code == 500
    assert len(adapter.calls) == 1

    rows = _fetch_attempts(db, env.id)  # type: ignore[attr-defined]
    assert len(rows) == 1
    assert rows[0]["outcome_status"] == "PROPOSAL_VALID"
    assert rows[0]["proposal_valid"] == 1
    assert rows[0]["trace_id"] == "trc_ev_fail"
