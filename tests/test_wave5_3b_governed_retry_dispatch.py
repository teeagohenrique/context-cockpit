"""Testes da Onda 5.3b-2 — Despacho governado de retry (100% fora da TCB)."""

from __future__ import annotations

import ast
import dataclasses
import hashlib
import json
import subprocess
import threading
from pathlib import Path
from typing import Any

import pytest

from cockpit.domain.enums import (
    ExternalCandidateType,
    FailureClass,
    LifecycleState,
    MissionEnvelopeStatus,
    PackageFormat,
    RecommendedContextAction,
    RouteType,
    SelectionDecision,
    ServiceStatus,
    StageStatus,
    ValidityState,
)
from cockpit.domain.models import (
    CommandSpec,
    Decision,
    ExternalContextCandidate,
    MissionEnvelope,
    MissionEnvelopeTransition,
    MissionExecutionRecord,
    Package,
    Project,
    Stage,
)
from cockpit.domain.security import compute_content_hash
from cockpit.repositories.database import Database
from cockpit.repositories.store import CockpitRepository
from cockpit.services.agent_gateway import (
    AgentProposalRequest,
    AgentProposalResult,
    AgentProposalStatus,
)
from cockpit.services.agent_proposal import AgentProposalService, EgressBlockedError
from cockpit.services.compiler import ContextCompiler
from cockpit.services.governance import GovernanceService
from cockpit.services.mission_envelope import MissionEnvelopeService
from cockpit.services.observability_correlation import (
    AttemptOutcomeStatus,
    DurationSource,
    MetricSource,
    ProposalAttemptRecord,
    record_proposal_attempt,
)
from cockpit.services.self_correction import (
    RetryCompilationPlan,
    RetryGovernanceError,
    SelfCorrectionService,
    _assert_same_db_identity,
    render_retry_context,
)
from cockpit.services.workspace_isolation import TRUSTED_TCB_PATHS


def _init_git_repo(repo_root: Path) -> str:
    repo_root.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init"], cwd=repo_root, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "ci@cockpit.local"], cwd=repo_root, check=True)
    subprocess.run(["git", "config", "user.name", "Cockpit CI"], cwd=repo_root, check=True)
    (repo_root / "src").mkdir(parents=True, exist_ok=True)
    (repo_root / "src" / "app.py").write_bytes(
        b"def compute_total(x: int) -> int:\n    return x + 1\n"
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


def _create_approved_v2_package(
    repo: CockpitRepository,
    *,
    project: Project,
    stage: Stage,
    repo_root: Path,
    base_sha: str,
) -> Package:
    src_file = repo_root / "src" / "app.py"
    file_text = src_file.read_bytes().decode("utf-8")
    excerpt = "\n".join(file_text.splitlines()[0:2])
    cand = ExternalContextCandidate(
        candidate_id="ext_app_compute_total",
        entity_type=ExternalCandidateType.CODE_SYMBOL,
        locator="src/app.py:1-2",
        origin="ast_retriever",
        content=excerpt,
        estimated_tokens=16,
        content_hash=compute_content_hash(excerpt),
        commit_sha=base_sha,
        file_hash=compute_content_hash(file_text),
        validity_state=ValidityState.CURRENT,
    )
    gov = GovernanceService(repo)
    res = gov.approve_and_freeze_package(
        stage_id=stage.id,
        route=RouteType.FOCUS,
        budget_limit=800,
        rationale="Aprovação real v2 R5",
        actor="lead",
        external_candidates=(cand,),
        package_format=PackageFormat.V2,
    )
    assert res.status == ServiceStatus.OK and res.data is not None, res.message
    return res.data


def _seed_env(
    tmp_path: Path,
    *,
    with_v2_package: bool = True,
) -> tuple[
    Path,
    Path,
    Database,
    CockpitRepository,
    Project,
    Stage,
    Decision,
    Package | None,
    str,
]:
    repo_root = tmp_path / "repo"
    base_sha = _init_git_repo(repo_root)
    db_path = tmp_path / "wave5_3b2.db"
    db = Database(db_path)
    repo = CockpitRepository(db)

    project = repo.create_project(
        Project(name="Wave53b2", north_star="Despacho governado", source_root=str(repo_root))
    )
    stage = repo.create_stage(
        Stage(
            project_id=project.id,
            title="5.3b-2",
            objective="Despacho governado de retry fora da TCB",
            status=StageStatus.ACTIVE,
        )
    )
    dec = repo.create_decision(
        Decision(
            project_id=project.id,
            stage_id=stage.id,
            statement="Autorizar execução e retry governado",
            rationale="Mandato validado",
            author="lead",
            lifecycle_state=LifecycleState.APPROVED,
        )
    )
    pkg = (
        _create_approved_v2_package(
            repo, project=project, stage=stage, repo_root=repo_root, base_sha=base_sha
        )
        if with_v2_package
        else None
    )
    return repo_root, db_path, db, repo, project, stage, dec, pkg, base_sha


def _build_authorized_env(
    repo: CockpitRepository,
    *,
    project: Project,
    dec: Decision,
    base_sha: str,
    pkg: Package | None = None,
    mission_id: str | None = None,
    retry_budget: int = 1,
) -> MissionEnvelope:
    svc = MissionEnvelopeService(repo)
    env = svc.create_envelope(
        project_id=project.id,
        goal_id="goal_53b2",
        mission_id=mission_id,
        base_ref=base_sha,
        objective="Corrigir compute_total",
        package_id=pkg.id if pkg is not None else None,
        context_hash=pkg.content_hash if pkg is not None else "",
        decision_ids=[dec.id],
        allowed_read_paths=["src"],
        allowed_write_paths=["src"],
        allowed_commands=[CommandSpec(executable="python", argv=["-c", "pass"])],
        acceptance_criteria=["Testes passam"],
        execution_policy_id="local_only",
        retry_budget=retry_budget,
    )
    env = svc.validate_envelope(env.id, actor="validator")
    return svc.authorize_envelope(
        env.id,
        authorized_by="lead",
        authorization_ref=dec.id,
        reason="Autorizado para teste",
    )


class _StubProposalAdapter:
    adapter_name = "stub_53b2_adapter"

    def __init__(
        self,
        *,
        on_call: Any = None,
        raise_exc: Exception | None = None,
    ) -> None:
        self.calls: list[AgentProposalRequest] = []
        self._lock = threading.Lock()
        self._on_call = on_call
        self._raise_exc = raise_exc

    def generate_proposal(self, request: AgentProposalRequest) -> AgentProposalResult:
        with self._lock:
            self.calls.append(request)
        if self._on_call is not None:
            self._on_call(request)
        if self._raise_exc is not None:
            raise self._raise_exc
        return AgentProposalResult(
            observable_repo_integrity_verified=True,
            status=AgentProposalStatus.PROPOSAL_READY,
            termination_state="termination_confirmed",
            exit_code=0,
            proposal_kind="patch_proposal",
            proposed_plan={"steps": ["apply fix"]},
            proposed_patch_summary="Ajusta compute_total",
            proposed_files=["src/app.py"],
            adapter_name=self.adapter_name,
            model=request.model,
            request_hash=compute_content_hash(request.model_dump(mode="json")),
            output_hash="b" * 64,
            started_at="2026-12-27T19:00:00+00:00",
            finished_at="2026-12-27T19:00:01+00:00",
        )


def _setup_failed_source_and_plan(
    tmp_path: Path,
    *,
    with_v2_package: bool = True,
    evidence_refs: tuple[str, ...] = (),
    provenance: str | None = None,
    current_commit_sha: str | None = None,
) -> tuple[
    Path,
    Path,
    Database,
    CockpitRepository,
    Project,
    Stage,
    Decision,
    Package | None,
    str,
    MissionEnvelope,
    ProposalAttemptRecord,
    RetryCompilationPlan,
]:
    repo_root, db_path, db, repo, project, stage, dec, pkg, base_sha = _seed_env(
        tmp_path, with_v2_package=with_v2_package
    )
    env_svc = MissionEnvelopeService(repo)
    env1 = _build_authorized_env(
        repo, project=project, dec=dec, base_sha=base_sha, pkg=pkg, retry_budget=1
    )

    failing_prop_svc = AgentProposalService(
        repo,
        _StubProposalAdapter(raise_exc=RuntimeError("adapter_boom")),
        allow_unverified_test_adapter=True,
    )
    res_fail = failing_prop_svc.generate_and_evaluate_proposal(
        env1.id, model="local-model"
    )
    assert res_fail.proposal_valid is False

    env1 = env_svc.transition_status(
        env1.id, MissionEnvelopeStatus.DISPATCHED, actor="exec", reason="Disparado"
    )
    env1 = env_svc.transition_status(
        env1.id, MissionEnvelopeStatus.INTERRUPTED, actor="exec", reason="Falha na tentativa"
    )

    attempts = repo.list_proposal_attempts(project.id, envelope_id=env1.id)
    assert len(attempts) == 1
    attempt = attempts[0]
    assert attempt.outcome_status == AttemptOutcomeStatus.ADAPTER_ERROR

    sc_svc = SelfCorrectionService(repo)
    plan = sc_svc.prepare_retry_compilation(
        project_id=project.id,
        envelope_id=env1.id,
        stage_id=stage.id,
        route=RouteType.FOCUS,
        budget_limit=2000,
        created_at=attempt.finished_at or attempt.started_at,
        attempt_id=attempt.attempt_id,
        current_commit_sha=current_commit_sha,
        evidence_refs=evidence_refs,
        provenance=provenance,
    )
    assert plan.retry_allowed is True
    return (
        repo_root,
        db_path,
        db,
        repo,
        project,
        stage,
        dec,
        pkg,
        base_sha,
        env1,
        attempt,
        plan,
    )


def test_render_retry_context_fail_closed_matrix(tmp_path: Path) -> None:
    _r, _dbp, _db, _repo, _prj, _stg, _dec, _pkg, _sha, _env1, _att, plan = (
        _setup_failed_source_and_plan(tmp_path)
    )
    assert plan.compiled_route is not None
    assert plan.delta_candidate is not None

    with pytest.raises(RetryGovernanceError, match="RetryCompilationPlan"):
        render_retry_context("not-a-plan")  # type: ignore[arg-type]

    with pytest.raises(RetryGovernanceError, match="retry_allowed"):
        render_retry_context(dataclasses.replace(plan, retry_allowed=False))

    with pytest.raises(RetryGovernanceError, match="blocked_reason"):
        render_retry_context(dataclasses.replace(plan, blocked_reason="motivo"))

    with pytest.raises(RetryGovernanceError, match="compiled_route e delta_candidate"):
        render_retry_context(dataclasses.replace(plan, compiled_route=None))

    with pytest.raises(RetryGovernanceError, match="compiled_route e delta_candidate"):
        render_retry_context(dataclasses.replace(plan, delta_candidate=None))

    from cockpit.domain.enums import BlockingCode
    from cockpit.domain.models import BlockingReason

    blocked_route = plan.compiled_route.model_copy(
        update={
            "blockers": [
                BlockingReason(code=BlockingCode.OVER_BUDGET, message="Estouro")
            ]
        }
    )
    with pytest.raises(RetryGovernanceError, match="blockers"):
        render_retry_context(dataclasses.replace(plan, compiled_route=blocked_route))

    gov_delta = plan.failure_delta.model_copy(
        update={"failure_class": FailureClass.GOVERNANCE_OR_AUTH}
    )
    with pytest.raises(RetryGovernanceError, match="GOVERNANCE_OR_AUTH"):
        render_retry_context(dataclasses.replace(plan, failure_delta=gov_delta))

    dnr_delta = plan.failure_delta.model_copy(
        update={"recommended_action": RecommendedContextAction.DO_NOT_RETRY}
    )
    with pytest.raises(RetryGovernanceError, match="DO_NOT_RETRY"):
        render_retry_context(dataclasses.replace(plan, failure_delta=dnr_delta))

    human_delta = plan.failure_delta.model_copy(
        update={"recommended_action": RecommendedContextAction.REQUEST_HUMAN_INTERVENTION}
    )
    with pytest.raises(RetryGovernanceError, match="REQUEST_HUMAN_INTERVENTION"):
        render_retry_context(dataclasses.replace(plan, failure_delta=human_delta))

    stale_cand = plan.delta_candidate.model_copy(
        update={"validity_state": ValidityState.STALE}
    )
    with pytest.raises(RetryGovernanceError, match="STALE"):
        render_retry_context(dataclasses.replace(plan, delta_candidate=stale_cand))

    bad_hash_cand = ExternalContextCandidate.model_construct(
        **{**plan.delta_candidate.model_dump(), "content_hash": "sha256:" + ("0" * 64)}
    )
    with pytest.raises(RetryGovernanceError, match="content_hash"):
        render_retry_context(dataclasses.replace(plan, delta_candidate=bad_hash_cand))

    tampered_snapshot = {**plan.compiled_route.snapshot, "content_hash": "sha256:" + ("f" * 64)}
    tampered_route = plan.compiled_route.model_copy(update={"snapshot": tampered_snapshot})
    with pytest.raises(RetryGovernanceError, match="integridade"):
        render_retry_context(dataclasses.replace(plan, compiled_route=tampered_route))

    excluded_cands = [
        c.model_copy(update={"decision": SelectionDecision.EXCLUDED})
        if c.entity_id == plan.delta_candidate.candidate_id
        else c
        for c in plan.compiled_route.candidates
    ]
    route_excluded = plan.compiled_route.model_copy(update={"candidates": excluded_cands})
    with pytest.raises(RetryGovernanceError, match="INCLUDED"):
        render_retry_context(dataclasses.replace(plan, compiled_route=route_excluded))

    no_ext_snapshot = dict(plan.compiled_route.snapshot)
    no_ext_snapshot["external_evidence"] = []
    # Recalcula content_hash válido para isolar o gate de snapshot["external_evidence"]
    from cockpit.export.renderer import _hash_snapshot_core

    no_ext_snapshot["content_hash"] = _hash_snapshot_core(no_ext_snapshot)
    route_no_ext = plan.compiled_route.model_copy(update={"snapshot": no_ext_snapshot})
    with pytest.raises(RetryGovernanceError, match="external_evidence"):
        render_retry_context(dataclasses.replace(plan, compiled_route=route_no_ext))


def test_render_retry_context_deterministic_and_delta_fingerprint(tmp_path: Path) -> None:
    _r, _dbp, _db, repo, _prj, stage, _dec, _pkg, _sha, _env1, _att, plan = (
        _setup_failed_source_and_plan(tmp_path)
    )
    r1 = render_retry_context(plan)
    r2 = render_retry_context(plan)
    assert r1 == r2
    assert r1.retry_context_sha256 == hashlib.sha256(r1.compiled_context.encode("utf-8")).hexdigest()

    # Outra evidência contendo "## Metadados do Pacote" não quebra a âncora única do FAILURE_DELTA
    assert plan.delta_candidate is not None
    tricky_text = "Conteúdo com marcador\n## Metadados do Pacote\nfalso"
    extra_cand = ExternalContextCandidate(
        candidate_id="ext_z_tricky",
        entity_type=ExternalCandidateType.CODE_EXCERPT,
        locator="src/tricky.py:1-3",
        origin="ast_retriever",
        content=tricky_text,
        estimated_tokens=20,
        content_hash=compute_content_hash(tricky_text),
        validity_state=ValidityState.UNKNOWN,
    )
    compiler = ContextCompiler(repo)
    route_with_tricky = compiler.compile_route(
        stage.id,
        RouteType.FOCUS,
        2500,
        external_candidates=(plan.delta_candidate, extra_cand),
        package_format=PackageFormat.V2,
    )
    plan_tricky = dataclasses.replace(plan, compiled_route=route_with_tricky)
    rendered_tricky = render_retry_context(plan_tricky)
    assert "## Metadados do Pacote" in rendered_tricky.compiled_context
    assert rendered_tricky.delta_canonical_fingerprint == r1.delta_canonical_fingerprint


def test_same_db_identity_rejects_split_brain(tmp_path: Path) -> None:
    db_a_path = tmp_path / "a.db"
    db_b_path = tmp_path / "b.db"
    repo_a1 = CockpitRepository(Database(db_a_path))
    repo_a2 = CockpitRepository(Database(db_a_path))
    repo_b = CockpitRepository(Database(db_b_path))

    _assert_same_db_identity(repo_a1, repo_a2)

    with pytest.raises(RetryGovernanceError, match="split-brain"):
        _assert_same_db_identity(repo_a1, repo_b)

    mem_1 = CockpitRepository(Database(":memory:"))
    mem_2 = CockpitRepository(Database(":memory:"))
    _assert_same_db_identity(mem_1, mem_1)
    with pytest.raises(RetryGovernanceError, match="split-brain"):
        _assert_same_db_identity(mem_1, mem_2)


def test_full_governed_retry_lifecycle_end_to_end(tmp_path: Path) -> None:
    _r, _dbp, _db, repo, project, _stg, dec, pkg, _sha, env1, attempt, plan = (
        _setup_failed_source_and_plan(tmp_path, with_v2_package=True)
    )
    assert pkg is not None
    items_before = repo.list_package_items(pkg.id)

    sc_svc = SelfCorrectionService(repo)
    prep = sc_svc.prepare_retry_followup_envelope(
        project_id=project.id,
        source_envelope_id=env1.id,
        plan=plan,
        actor="self_correction",
        replan_rationale="Retry após erro técnico",
        prior_verification_ref=attempt.attempt_id,
    )
    v2 = prep.followup_envelope
    assert v2.status == MissionEnvelopeStatus.DRAFT
    assert v2.retry_budget == 0
    assert v2.retry_context_sha256 == prep.rendered_context.retry_context_sha256
    assert v2.supersedes_envelope_id == env1.id

    env1_reloaded = repo.get_mission_envelope(env1.id)
    assert env1_reloaded == env1
    assert repo.list_package_items(pkg.id) == items_before
    assert not any(
        item.entity_type == "failure_delta" or item.entity_id.startswith("fdelta:")
        for item in repo.list_package_items(pkg.id)
    )

    adapter = _StubProposalAdapter()
    prop_svc = AgentProposalService(repo, adapter, allow_unverified_test_adapter=True)

    # Bloqueio em DRAFT
    with pytest.raises(RetryGovernanceError, match="AUTHORIZED"):
        sc_svc.dispatch_authorized_retry_proposal(
            project_id=project.id,
            followup_envelope_id=v2.id,
            rendered_context=prep.rendered_context,
            proposal_service=prop_svc,
            model="local-model",
        )
    assert adapter.calls == []

    # Bloqueio em VALIDATED
    env_svc = MissionEnvelopeService(repo)
    v2 = env_svc.validate_envelope(v2.id, actor="validator")
    with pytest.raises(RetryGovernanceError, match="AUTHORIZED"):
        sc_svc.dispatch_authorized_retry_proposal(
            project_id=project.id,
            followup_envelope_id=v2.id,
            rendered_context=prep.rendered_context,
            proposal_service=prop_svc,
            model="local-model",
        )
    assert adapter.calls == []

    # Autorização humana explícita -> despacho bem-sucedido
    v2 = env_svc.authorize_envelope(v2.id, authorized_by="lead", authorization_ref=dec.id)
    dispatch_res = sc_svc.dispatch_authorized_retry_proposal(
        project_id=project.id,
        followup_envelope_id=v2.id,
        rendered_context=prep.rendered_context,
        proposal_service=prop_svc,
        model="local-model",
    )
    assert len(adapter.calls) == 1
    assert adapter.calls[0].compiled_context == prep.rendered_context.compiled_context
    assert dispatch_res.retry_context_sha256 == prep.rendered_context.retry_context_sha256
    assert dispatch_res.proposal_valid is True
    assert dispatch_res.execution_authorized is False
    assert dispatch_res.task_succeeded is False

    # 2º despacho no mesmo follow-up é bloqueado
    with pytest.raises(RetryGovernanceError, match="uso único"):
        sc_svc.dispatch_authorized_retry_proposal(
            project_id=project.id,
            followup_envelope_id=v2.id,
            rendered_context=prep.rendered_context,
            proposal_service=prop_svc,
            model="local-model",
        )
    assert len(adapter.calls) == 1

    # Levar v2 a INTERRUPTED com execução falha -> v3 a partir de v2 bloqueado (retry_budget=0)
    v2 = env_svc.transition_status(
        v2.id, MissionEnvelopeStatus.DISPATCHED, actor="exec", reason="Disparado"
    )
    v2 = env_svc.transition_status(
        v2.id, MissionEnvelopeStatus.INTERRUPTED, actor="exec", reason="Falhou v2"
    )
    v2_attempts = repo.list_proposal_attempts(project.id, envelope_id=v2.id)
    repo.create_mission_execution(
        MissionExecutionRecord(
            project_id=project.id,
            mission_id=v2.mission_id,
            envelope_id=v2.id,
            proposal_attempt_id=v2_attempts[0].attempt_id,
            base_commit_sha=v2.base_ref,
            termination_state="termination_confirmed",
            scope_allowed=True,
            exit_code=1,
            final_status=MissionEnvelopeStatus.INTERRUPTED,
            started_at="2099-01-01T00:05:00+00:00",
            finished_at="2099-01-01T00:05:05+00:00",
        )
    )
    plan_v3 = sc_svc.prepare_retry_compilation(
        project_id=project.id,
        envelope_id=v2.id,
        stage_id=pkg.stage_id,
        route=RouteType.FOCUS,
        budget_limit=2000,
        created_at=v2_attempts[0].finished_at or v2_attempts[0].started_at,
        attempt_id=v2_attempts[0].attempt_id,
    )
    with pytest.raises(RetryGovernanceError, match="retry_budget >= 1"):
        sc_svc.prepare_retry_followup_envelope(
            project_id=project.id,
            source_envelope_id=v2.id,
            plan=plan_v3,
            actor="self_correction",
            replan_rationale="Tentar v3",
            prior_verification_ref=v2_attempts[0].attempt_id,
        )


def test_created_at_contract(tmp_path: Path) -> None:
    _r, _dbp, _db, repo, project, stage, _dec, _pkg, _sha, env1, attempt, _plan = (
        _setup_failed_source_and_plan(tmp_path)
    )
    sc_svc = SelfCorrectionService(repo)
    divergent_plan = sc_svc.prepare_retry_compilation(
        project_id=project.id,
        envelope_id=env1.id,
        stage_id=stage.id,
        route=RouteType.FOCUS,
        budget_limit=2000,
        created_at="2026-12-27T23:59:59+00:00",
        attempt_id=attempt.attempt_id,
    )
    assert divergent_plan.retry_allowed is True
    with pytest.raises(RetryGovernanceError, match="Divergência de identidade"):
        sc_svc.prepare_retry_followup_envelope(
            project_id=project.id,
            source_envelope_id=env1.id,
            plan=divergent_plan,
            actor="self_correction",
            replan_rationale="created_at divergente",
            prior_verification_ref=attempt.attempt_id,
        )


def test_live_anti_toctou_b1_and_b2_block_prepare_and_dispatch(tmp_path: Path) -> None:
    # Cenário B1: tentativa mais nova na missão
    _r, _dbp, db, repo, project, _stg, dec, _pkg, _sha, env1, attempt, plan = (
        _setup_failed_source_and_plan(tmp_path / "b1")
    )
    sc_svc = SelfCorrectionService(repo)
    prep = sc_svc.prepare_retry_followup_envelope(
        project_id=project.id,
        source_envelope_id=env1.id,
        plan=plan,
        actor="self_correction",
        replan_rationale="Retry B1",
        prior_verification_ref=attempt.attempt_id,
    )
    env_svc = MissionEnvelopeService(repo)
    v2 = env_svc.authorize_envelope(
        env_svc.validate_envelope(prep.followup_envelope.id, actor="val").id,
        authorized_by="lead",
        authorization_ref=dec.id,
    )

    # Inserir tentativa mais nova na missão (em env1) após preparação
    record_proposal_attempt(
        db,
        ProposalAttemptRecord(
            attempt_id="prp_newer_b1",
            trace_id="trc_newer_b1",
            project_id=project.id,
            goal_id=env1.goal_id,
            mission_id=env1.mission_id,
            envelope_id=env1.id,
            adapter_name="stub",
            outcome_status=AttemptOutcomeStatus.ADAPTER_ERROR,
            proposal_valid=None,
            error_code="agent_failed",
            started_at="2099-01-01T00:00:00+00:00",
            finished_at="2099-01-01T00:00:01+00:00",
            duration_ms=10,
            duration_source=DurationSource.MEASURED,
            tokens_source=MetricSource.UNAVAILABLE,
            cost_source=MetricSource.UNAVAILABLE,
            ndjson_step_count=0,
        ),
    )

    with pytest.raises(RetryGovernanceError, match="B1 anti-TOCTOU"):
        sc_svc.prepare_retry_followup_envelope(
            project_id=project.id,
            source_envelope_id=env1.id,
            plan=plan,
            actor="self_correction",
            replan_rationale="Retry B1 bloqueado",
            prior_verification_ref=attempt.attempt_id,
        )

    adapter_b1 = _StubProposalAdapter()
    prop_svc_b1 = AgentProposalService(repo, adapter_b1, allow_unverified_test_adapter=True)
    with pytest.raises(RetryGovernanceError, match="B1 anti-TOCTOU"):
        sc_svc.dispatch_authorized_retry_proposal(
            project_id=project.id,
            followup_envelope_id=v2.id,
            rendered_context=prep.rendered_context,
            proposal_service=prop_svc_b1,
            model="local-model",
        )
    assert adapter_b1.calls == []

    # Cenário B2: tentativa mais antiga com EGRESS_DENIED
    _r2, _dbp2, db2, repo2, project2, _stg2, dec2, _pkg2, _sha2, env2_src, attempt2, plan2 = (
        _setup_failed_source_and_plan(tmp_path / "b2")
    )
    sc_svc2 = SelfCorrectionService(repo2)
    prep2 = sc_svc2.prepare_retry_followup_envelope(
        project_id=project2.id,
        source_envelope_id=env2_src.id,
        plan=plan2,
        actor="self_correction",
        replan_rationale="Retry B2",
        prior_verification_ref=attempt2.attempt_id,
    )
    env_svc2 = MissionEnvelopeService(repo2)
    v2_b2 = env_svc2.authorize_envelope(
        env_svc2.validate_envelope(prep2.followup_envelope.id, actor="val").id,
        authorized_by="lead",
        authorization_ref=dec2.id,
    )

    record_proposal_attempt(
        db2,
        ProposalAttemptRecord(
            attempt_id="prp_older_egress_denied",
            trace_id="trc_older_egress",
            project_id=project2.id,
            goal_id=env2_src.goal_id,
            mission_id=env2_src.mission_id,
            envelope_id=env2_src.id,
            adapter_name="stub",
            outcome_status=AttemptOutcomeStatus.EGRESS_DENIED,
            proposal_valid=None,
            error_code="local_only_blocks_external_egress",
            started_at="2000-01-01T00:00:00+00:00",
            finished_at="2000-01-01T00:00:01+00:00",
            duration_ms=10,
            duration_source=DurationSource.MEASURED,
            tokens_source=MetricSource.UNAVAILABLE,
            cost_source=MetricSource.UNAVAILABLE,
            ndjson_step_count=0,
        ),
    )

    with pytest.raises(RetryGovernanceError, match="B2 anti-TOCTOU"):
        sc_svc2.prepare_retry_followup_envelope(
            project_id=project2.id,
            source_envelope_id=env2_src.id,
            plan=plan2,
            actor="self_correction",
            replan_rationale="Retry B2 bloqueado",
            prior_verification_ref=attempt2.attempt_id,
        )

    adapter_b2 = _StubProposalAdapter()
    prop_svc_b2 = AgentProposalService(repo2, adapter_b2, allow_unverified_test_adapter=True)
    with pytest.raises(RetryGovernanceError, match="B2 anti-TOCTOU"):
        sc_svc2.dispatch_authorized_retry_proposal(
            project_id=project2.id,
            followup_envelope_id=v2_b2.id,
            rendered_context=prep2.rendered_context,
            proposal_service=prop_svc_b2,
            model="local-model",
        )
    assert adapter_b2.calls == []


def test_failure_delta_identity_drift_same_class_and_action_rejected(tmp_path: Path) -> None:
    # Caso 1: drift após o plano (antes do prepare)
    _r1, _dbp1, _db1, repo1, prj1, _stg1, _dec1, _pkg1, sha1, env1, att1, plan1 = (
        _setup_failed_source_and_plan(tmp_path / "drift_prepare")
    )
    repo1.create_mission_execution(
        MissionExecutionRecord(
            project_id=prj1.id,
            mission_id=env1.mission_id,
            envelope_id=env1.id,
            proposal_attempt_id=att1.attempt_id,
            base_commit_sha=sha1,
            termination_state="termination_confirmed",
            scope_allowed=True,
            exit_code=None,
            final_status=MissionEnvelopeStatus.INTERRUPTED,
            started_at="2099-01-01T00:02:00+00:00",
            finished_at="2099-01-01T00:02:05+00:00",
        )
    )
    sc_svc1 = SelfCorrectionService(repo1)
    with pytest.raises(RetryGovernanceError, match="Divergência de identidade"):
        sc_svc1.prepare_retry_followup_envelope(
            project_id=prj1.id,
            source_envelope_id=env1.id,
            plan=plan1,
            actor="self_correction",
            replan_rationale="Drift prepare",
            prior_verification_ref=att1.attempt_id,
        )

    # Caso 2: drift após autorizar v2 (no dispatch)
    _r2, _dbp2, _db2, repo2, prj2, _stg2, dec2, _pkg2, sha2, env2, att2, plan2 = (
        _setup_failed_source_and_plan(tmp_path / "drift_dispatch")
    )
    sc_svc2 = SelfCorrectionService(repo2)
    prep2 = sc_svc2.prepare_retry_followup_envelope(
        project_id=prj2.id,
        source_envelope_id=env2.id,
        plan=plan2,
        actor="self_correction",
        replan_rationale="Drift dispatch",
        prior_verification_ref=att2.attempt_id,
    )
    env_svc2 = MissionEnvelopeService(repo2)
    v2 = env_svc2.authorize_envelope(
        env_svc2.validate_envelope(prep2.followup_envelope.id, actor="val").id,
        authorized_by="lead",
        authorization_ref=dec2.id,
    )
    repo2.create_mission_execution(
        MissionExecutionRecord(
            project_id=prj2.id,
            mission_id=env2.mission_id,
            envelope_id=env2.id,
            proposal_attempt_id=att2.attempt_id,
            base_commit_sha=sha2,
            termination_state="termination_confirmed",
            scope_allowed=True,
            exit_code=None,
            final_status=MissionEnvelopeStatus.INTERRUPTED,
            started_at="2099-01-01T00:02:00+00:00",
            finished_at="2099-01-01T00:02:05+00:00",
        )
    )
    adapter2 = _StubProposalAdapter()
    prop_svc2 = AgentProposalService(repo2, adapter2, allow_unverified_test_adapter=True)
    with pytest.raises(RetryGovernanceError, match="Divergência de identidade"):
        sc_svc2.dispatch_authorized_retry_proposal(
            project_id=prj2.id,
            followup_envelope_id=v2.id,
            rendered_context=prep2.rendered_context,
            proposal_service=prop_svc2,
            model="local-model",
        )
    assert adapter2.calls == []


def test_forged_rendered_context_metadata_rejected(tmp_path: Path) -> None:
    _r, _dbp, _db, repo, project, stage, dec, _pkg, sha, env1, att1, plan_old = (
        _setup_failed_source_and_plan(tmp_path)
    )
    sc_svc = SelfCorrectionService(repo)
    old_rendered = render_retry_context(plan_old)

    # Muda o estado vivo (adiciona execução) para gerar novo delta_candidate com mesmo class/action
    repo.create_mission_execution(
        MissionExecutionRecord(
            project_id=project.id,
            mission_id=env1.mission_id,
            envelope_id=env1.id,
            proposal_attempt_id=att1.attempt_id,
            base_commit_sha=sha,
            termination_state="termination_confirmed",
            scope_allowed=True,
            exit_code=None,
            final_status=MissionEnvelopeStatus.INTERRUPTED,
            started_at="2099-01-01T00:02:00+00:00",
            finished_at="2099-01-01T00:02:05+00:00",
        )
    )
    plan_new = sc_svc.prepare_retry_compilation(
        project_id=project.id,
        envelope_id=env1.id,
        stage_id=stage.id,
        route=RouteType.FOCUS,
        budget_limit=2000,
        created_at=att1.finished_at or att1.started_at,
        attempt_id=att1.attempt_id,
    )
    new_rendered = render_retry_context(plan_new)

    # Forja metadados delta_* do estado novo mantendo compiled_context antigo
    forged_rendered = dataclasses.replace(
        old_rendered,
        delta_candidate_id=new_rendered.delta_candidate_id,
        delta_content_hash=new_rendered.delta_content_hash,
        delta_canonical_fingerprint=new_rendered.delta_canonical_fingerprint,
        delta_content=new_rendered.delta_content,
    )

    env_svc = MissionEnvelopeService(repo)
    v2 = env_svc.create_followup_envelope(
        env1.id,
        actor="orch",
        replan_rationale="Forjado",
        prior_verification_ref=att1.attempt_id,
        retry_context_sha256=forged_rendered.retry_context_sha256,
        retry_budget=0,
    )
    v2 = env_svc.authorize_envelope(
        env_svc.validate_envelope(v2.id, actor="val").id,
        authorized_by="lead",
        authorization_ref=dec.id,
    )

    adapter = _StubProposalAdapter()
    prop_svc = AgentProposalService(repo, adapter, allow_unverified_test_adapter=True)
    with pytest.raises(RetryGovernanceError, match="Âncora única"):
        sc_svc.dispatch_authorized_retry_proposal(
            project_id=project.id,
            followup_envelope_id=v2.id,
            rendered_context=forged_rendered,
            proposal_service=prop_svc,
            model="local-model",
        )
    assert adapter.calls == []


def test_commit_and_ephemeral_drift_rejected(tmp_path: Path) -> None:
    _r, _dbp, _db, repo, project, _stg, _dec, _pkg, base_sha, env1, att1, plan = (
        _setup_failed_source_and_plan(tmp_path / "commit_drift")
    )
    sc_svc = SelfCorrectionService(repo)

    # SHA atual diferente do base -> STALE
    with pytest.raises(RetryGovernanceError, match="STALE"):
        sc_svc.prepare_retry_followup_envelope(
            project_id=project.id,
            source_envelope_id=env1.id,
            plan=plan,
            actor="self_correction",
            replan_rationale="Commit mudou",
            prior_verification_ref=att1.attempt_id,
            current_commit_sha="9" * 40,
        )

    # Mesmo SHA e None não divergem (F2)
    prep_same_sha = sc_svc.prepare_retry_followup_envelope(
        project_id=project.id,
        source_envelope_id=env1.id,
        plan=plan,
        actor="self_correction",
        replan_rationale="Mesmo SHA",
        prior_verification_ref=att1.attempt_id,
        current_commit_sha=base_sha,
    )
    assert prep_same_sha.rendered_context.delta_candidate_id == render_retry_context(plan).delta_candidate_id

    # Entradas efêmeras (evidence_refs / provenance) no plano divergem na revalidação
    _r2, _dbp2, _db2, repo2, prj2, _stg2, _dec2, _pkg2, _sha2, env2, att2, plan_eph = (
        _setup_failed_source_and_plan(
            tmp_path / "ephemeral_drift",
            evidence_refs=("ev_extra_1",),
            provenance="custom_prov",
        )
    )
    sc_svc2 = SelfCorrectionService(repo2)
    with pytest.raises(RetryGovernanceError, match="Divergência de identidade"):
        sc_svc2.prepare_retry_followup_envelope(
            project_id=prj2.id,
            source_envelope_id=env2.id,
            plan=plan_eph,
            actor="self_correction",
            replan_rationale="Efêmero diverge",
            prior_verification_ref=att2.attempt_id,
        )


def test_tampered_bytes_cross_envelope_newer_version_package_drift_and_split_brain(
    tmp_path: Path,
) -> None:
    _r, _dbp, db, repo, project, _stg, dec, pkg, base_sha, env1, att1, plan = (
        _setup_failed_source_and_plan(tmp_path / "main_case", with_v2_package=True)
    )
    assert pkg is not None
    sc_svc = SelfCorrectionService(repo)
    prep = sc_svc.prepare_retry_followup_envelope(
        project_id=project.id,
        source_envelope_id=env1.id,
        plan=plan,
        actor="self_correction",
        replan_rationale="Baseline",
        prior_verification_ref=att1.attempt_id,
    )
    env_svc = MissionEnvelopeService(repo)
    v2 = env_svc.authorize_envelope(
        env_svc.validate_envelope(prep.followup_envelope.id, actor="val").id,
        authorized_by="lead",
        authorization_ref=dec.id,
    )

    adapter = _StubProposalAdapter()
    prop_svc = AgentProposalService(repo, adapter, allow_unverified_test_adapter=True)

    # 1. 1 byte alterado em compiled_context
    tampered_ctx = dataclasses.replace(
        prep.rendered_context,
        compiled_context=prep.rendered_context.compiled_context + " ",
    )
    with pytest.raises(RetryGovernanceError, match="SHA-256 recalculado"):
        sc_svc.dispatch_authorized_retry_proposal(
            project_id=project.id,
            followup_envelope_id=v2.id,
            rendered_context=tampered_ctx,
            proposal_service=prop_svc,
            model="local-model",
        )
    assert adapter.calls == []

    # 2. Split-brain de banco diferente
    other_repo = CockpitRepository(Database(tmp_path / "other.db"))
    other_prop_svc = AgentProposalService(other_repo, adapter, allow_unverified_test_adapter=True)
    with pytest.raises(RetryGovernanceError, match="split-brain"):
        sc_svc.dispatch_authorized_retry_proposal(
            project_id=project.id,
            followup_envelope_id=v2.id,
            rendered_context=prep.rendered_context,
            proposal_service=other_prop_svc,
            model="local-model",
        )
    assert adapter.calls == []

    # 3. Outro envelope / outra missão
    other_env = _build_authorized_env(
        repo, project=project, dec=dec, base_sha=base_sha, pkg=pkg, retry_budget=1
    )
    with pytest.raises(RetryGovernanceError, match="retry_context_sha256"):
        sc_svc.dispatch_authorized_retry_proposal(
            project_id=project.id,
            followup_envelope_id=other_env.id,
            rendered_context=prep.rendered_context,
            proposal_service=prop_svc,
            model="local-model",
        )
    assert adapter.calls == []

    # 4. Versão mais nova na mesma missão (envelope_version=9 via repo.create_mission_envelope)
    newer_env = MissionEnvelope(
        mission_id=v2.mission_id,
        envelope_version=9,
        supersedes_envelope_id=v2.id,
        goal_id=v2.goal_id,
        project_id=v2.project_id,
        base_ref=v2.base_ref,
        objective="Versão posterior",
        package_id=v2.package_id,
        context_hash=v2.context_hash,
        decision_ids=list(v2.decision_ids),
        allowed_read_paths=list(v2.allowed_read_paths),
        allowed_write_paths=list(v2.allowed_write_paths),
        acceptance_criteria=list(v2.acceptance_criteria),
        status=MissionEnvelopeStatus.DRAFT,
    )
    newer_env = newer_env.model_copy(update={"envelope_hash": newer_env.compute_envelope_hash()})
    repo.create_mission_envelope(
        newer_env,
        MissionEnvelopeTransition(
            envelope_id=newer_env.id,
            from_status=None,
            to_status=MissionEnvelopeStatus.DRAFT,
            actor="test",
            reason="v9",
        ),
    )
    with pytest.raises(RetryGovernanceError, match="versão posterior"):
        sc_svc.dispatch_authorized_retry_proposal(
            project_id=project.id,
            followup_envelope_id=v2.id,
            rendered_context=prep.rendered_context,
            proposal_service=prop_svc,
            model="local-model",
        )
    assert adapter.calls == []

    # 5. Pacote adulterado em outra instância isolada
    _r2, _dbp2, db2, repo2, prj2, _stg2, dec2, pkg2, _sha2, env2, att2, plan2 = (
        _setup_failed_source_and_plan(tmp_path / "pkg_tamper", with_v2_package=True)
    )
    assert pkg2 is not None
    sc_svc2 = SelfCorrectionService(repo2)
    prep2 = sc_svc2.prepare_retry_followup_envelope(
        project_id=prj2.id,
        source_envelope_id=env2.id,
        plan=plan2,
        actor="self_correction",
        replan_rationale="Tamper pkg",
        prior_verification_ref=att2.attempt_id,
    )
    env_svc2 = MissionEnvelopeService(repo2)
    v2_pkg = env_svc2.authorize_envelope(
        env_svc2.validate_envelope(prep2.followup_envelope.id, actor="val").id,
        authorized_by="lead",
        authorization_ref=dec2.id,
    )
    with db2.immediate_transaction() as conn:
        tampered_snap = dict(pkg2.snapshot)
        tampered_snap["content_hash"] = "sha256:" + ("0" * 64)
        conn.execute(
            "UPDATE packages SET snapshot_json = ? WHERE id = ?",
            (json.dumps(tampered_snap, sort_keys=True), pkg2.id),
        )
    adapter_pkg = _StubProposalAdapter()
    prop_svc_pkg = AgentProposalService(repo2, adapter_pkg, allow_unverified_test_adapter=True)
    with pytest.raises(RetryGovernanceError, match="Pacote v2"):
        sc_svc2.dispatch_authorized_retry_proposal(
            project_id=prj2.id,
            followup_envelope_id=v2_pkg.id,
            rendered_context=prep2.rendered_context,
            proposal_service=prop_svc_pkg,
            model="local-model",
        )
    assert adapter_pkg.calls == []


def test_egress_policy_local_only_propagates_and_consumes_retry_envelope(tmp_path: Path) -> None:
    _r, _dbp, _db, repo, project, _stg, dec, _pkg, _sha, env1, att1, plan = (
        _setup_failed_source_and_plan(tmp_path)
    )
    sc_svc = SelfCorrectionService(repo)
    prep = sc_svc.prepare_retry_followup_envelope(
        project_id=project.id,
        source_envelope_id=env1.id,
        plan=plan,
        actor="self_correction",
        replan_rationale="Teste LOCAL_ONLY",
        prior_verification_ref=att1.attempt_id,
    )
    env_svc = MissionEnvelopeService(repo)
    v2 = env_svc.authorize_envelope(
        env_svc.validate_envelope(prep.followup_envelope.id, actor="val").id,
        authorized_by="lead",
        authorization_ref=dec.id,
    )

    adapter = _StubProposalAdapter()
    # allow_unverified_test_adapter=False -> padrão EgressMode.LOCAL_ONLY
    prop_svc = AgentProposalService(repo, adapter, allow_unverified_test_adapter=False)
    with pytest.raises(EgressBlockedError, match="local_only_blocks_external_egress"):
        sc_svc.dispatch_authorized_retry_proposal(
            project_id=project.id,
            followup_envelope_id=v2.id,
            rendered_context=prep.rendered_context,
            proposal_service=prop_svc,
            model="local-model",
        )
    assert adapter.calls == []

    attempts_v2 = repo.list_proposal_attempts(project.id, envelope_id=v2.id)
    assert len(attempts_v2) == 1
    assert attempts_v2[0].outcome_status == AttemptOutcomeStatus.EGRESS_DENIED

    # Reuso bloqueado após consumo por EGRESS_DENIED
    with pytest.raises(RetryGovernanceError, match="uso único"):
        sc_svc.dispatch_authorized_retry_proposal(
            project_id=project.id,
            followup_envelope_id=v2.id,
            rendered_context=prep.rendered_context,
            proposal_service=prop_svc,
            model="local-model",
        )
    assert adapter.calls == []


def test_tcb_boundary_and_package_items_clean() -> None:
    repo_root = Path(__file__).resolve().parent.parent
    for rel in TRUSTED_TCB_PATHS:
        target = repo_root / rel
        py_files = (
            [target]
            if target.is_file() and target.suffix == ".py"
            else sorted(target.rglob("*.py"))
        )
        for py_file in py_files:
            if not py_file.exists():
                continue
            source = py_file.read_text(encoding="utf-8")
            tree = ast.parse(source, filename=str(py_file))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        assert "self_correction" not in alias.name, (
                            f"Import proibido de self_correction na TCB: {py_file}"
                        )
                elif isinstance(node, ast.ImportFrom):
                    mod = node.module or ""
                    assert "self_correction" not in mod, (
                        f"ImportFrom proibido de self_correction na TCB: {py_file}"
                    )
                elif isinstance(node, ast.Call):
                    func_name = ""
                    if isinstance(node.func, ast.Name):
                        func_name = node.func.id
                    elif isinstance(node.func, ast.Attribute):
                        func_name = node.func.attr
                    if func_name in ("import_module", "__import__") and node.args:
                        first_arg = node.args[0]
                        if isinstance(first_arg, ast.Constant) and isinstance(first_arg.value, str):
                            assert "self_correction" not in first_arg.value, (
                                f"Import dinâmico proibido de self_correction na TCB: {py_file}"
                            )

    services_init = (repo_root / "src" / "cockpit" / "services" / "__init__.py").read_text(
        encoding="utf-8"
    )
    assert "self_correction" not in services_init
