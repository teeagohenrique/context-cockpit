"""Testes da Onda 5.3a — Decisão de retry, Passagem 6B e Barreira R3 (fora da TCB)."""

from __future__ import annotations

import ast
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

import cockpit.services.self_correction as sc_mod
from cockpit.domain.enums import (
    BlockingCode,
    ContextItemType,
    ExternalCandidateType,
    FailureClass,
    GovernanceVerdict,
    LifecycleState,
    MissionEnvelopeStatus,
    PackageFormat,
    PackageStatus,
    ReasonCode,
    RecommendedContextAction,
    RouteType,
    SelectionDecision,
    StageStatus,
    ValidityState,
)
from cockpit.domain.models import (
    CommandSpec,
    CompilationCandidate,
    ContextItem,
    Decision,
    ExternalContextCandidate,
    MissionExecutionRecord,
    Package,
    Project,
    Skill,
    Stage,
)
from cockpit.domain.security import compute_content_hash
from cockpit.repositories.database import Database
from cockpit.repositories.store import CockpitRepository
from cockpit.retrieval.ast_retriever import RetrievalScope, retrieve_python_ast_context
from cockpit.retrieval.task_signals import extract_task_signals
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
    SelfCorrectionService,
    prune_external_candidates,
)
from cockpit.services.workspace_isolation import TRUSTED_TCB_PATHS


def _init_git_repo(repo_root: Path) -> str:
    repo_root.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init"], cwd=repo_root, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "ci@cockpit.local"], cwd=repo_root, check=True)
    subprocess.run(["git", "config", "user.name", "Cockpit CI"], cwd=repo_root, check=True)
    (repo_root / "src").mkdir(parents=True, exist_ok=True)
    (repo_root / "src" / "app.py").write_text(
        "def compute_total(x: int) -> int:\n    return x + 1\n",
        encoding="utf-8",
    )
    (repo_root / "src" / "helper.py").write_text(
        "def helper_fn() -> str:\n    return 'helper_ok'\n",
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


def _setup_approved_v2_env(
    tmp_path: Path,
    *,
    budget_limit: int = 260,
) -> tuple[
    Path,
    Database,
    CockpitRepository,
    Project,
    Stage,
    Package,
    Any,
    str,
    list[ExternalContextCandidate],
]:
    repo_root = tmp_path / "repo"
    base_sha = _init_git_repo(repo_root)
    db = Database(tmp_path / "wave5_3.db")
    repo = CockpitRepository(db)

    project = repo.create_project(
        Project(name="Wave53", north_star="Autocorreção governada", source_root=str(repo_root))
    )
    stage = repo.create_stage(
        Stage(
            project_id=project.id,
            title="5.3",
            objective="Retry com FailureDelta",
            status=StageStatus.ACTIVE,
        )
    )
    dec = repo.create_decision(
        Decision(
            project_id=project.id,
            stage_id=stage.id,
            statement="Usar fluxo governado v2",
            rationale="Base de mandato",
            author="lead",
            lifecycle_state=LifecycleState.APPROVED,
        )
    )

    ast_res = retrieve_python_ast_context(
        repo_root=repo_root,
        signals=extract_task_signals("`compute_total` `helper_fn` src/app.py src/helper.py"),
        scope=RetrievalScope(allowed_read_paths=("src",)),
    )
    cands = list(ast_res.candidates)
    assert len(cands) >= 2

    compiler = ContextCompiler(repo)
    gov = GovernanceService(repo, compiler)
    approved = gov.approve_and_freeze_package(
        stage_id=stage.id,
        route=RouteType.FOCUS,
        budget_limit=budget_limit,
        actor="lead",
        rationale="Pacote v2 real",
        external_candidates=cands,
        package_format=PackageFormat.V2,
    )
    assert approved.data is not None
    pkg = approved.data

    env_svc = MissionEnvelopeService(repo)
    env = env_svc.create_envelope(
        project_id=project.id,
        goal_id="goal_5_3",
        mission_id="msn_5_3",
        base_ref=base_sha,
        objective="Corrigir falha de verificação",
        package_id=pkg.id,
        context_hash=pkg.content_hash,
        decision_ids=[dec.id],
        allowed_read_paths=["src"],
        allowed_write_paths=["src"],
        forbidden_paths=[],
        allowed_commands=[CommandSpec(executable=Path(sys.executable).name, argv=["-c", "pass"])],
        acceptance_criteria=["pytest pass"],
        execution_policy_id="local_only",
    )
    env = env_svc.validate_envelope(env.id, actor="val")
    env = env_svc.authorize_envelope(env.id, authorized_by="lead", authorization_ref=dec.id)
    return repo_root, db, repo, project, stage, pkg, env, base_sha, cands


def _record_attempt(
    db: Database,
    *,
    project_id: str,
    mission_id: str,
    envelope_id: str,
    attempt_id: str,
    trace_id: str = "trc_53",
    outcome_status: AttemptOutcomeStatus = AttemptOutcomeStatus.PROPOSAL_VALID,
    proposal_valid: bool | None = True,
    exit_code: int | None = 0,
    termination_state: str = "termination_confirmed",
    error_code: str | None = None,
    sanitized_error: str | None = None,
    started_at: str = "2026-12-27T10:00:00+00:00",
    finished_at: str = "2026-12-27T10:00:05+00:00",
) -> ProposalAttemptRecord:
    return record_proposal_attempt(
        db,
        ProposalAttemptRecord(
            attempt_id=attempt_id,
            trace_id=trace_id,
            project_id=project_id,
            mission_id=mission_id,
            envelope_id=envelope_id,
            outcome_status=outcome_status,
            proposal_valid=proposal_valid,
            exit_code=exit_code,
            termination_state=termination_state,
            error_code=error_code,
            sanitized_error=sanitized_error,
            started_at=started_at,
            finished_at=finished_at,
            duration_ms=100,
            duration_source=DurationSource.MEASURED,
            tokens_source=MetricSource.UNAVAILABLE,
            cost_source=MetricSource.UNAVAILABLE,
        ),
    )


def _persist_execution(
    repo: CockpitRepository,
    *,
    exec_id: str,
    project_id: str,
    mission_id: str,
    envelope_id: str,
    base_commit_sha: str,
    proposal_attempt_id: str | None = None,
    final_status: MissionEnvelopeStatus = MissionEnvelopeStatus.INTERRUPTED,
    exit_code: int | None = 1,
    timed_out: bool = False,
    termination_state: str = "termination_confirmed",
    scope_allowed: bool = True,
    patch_discarded: bool = True,
    stderr: str = "",
    error_message: str = "",
    check_results: list[dict[str, Any]] | None = None,
    governance_verdict: GovernanceVerdict = GovernanceVerdict.VERIFY,
    started_at: str = "2026-12-27T10:00:06+00:00",
) -> MissionExecutionRecord:
    rec = MissionExecutionRecord(
        id=exec_id,
        project_id=project_id,
        mission_id=mission_id,
        envelope_id=envelope_id,
        base_commit_sha=base_commit_sha,
        termination_state=termination_state,
        exit_code=exit_code,
        stderr=stderr,
        timed_out=timed_out,
        scope_allowed=scope_allowed,
        patch_discarded=patch_discarded,
        check_results=check_results or [],
        final_status=final_status,
        error_message=error_message,
        started_at=started_at,
        finished_at=started_at,
        proposal_attempt_id=proposal_attempt_id,
        governance_verdict=governance_verdict,
    )
    with repo.db.immediate_transaction() as conn:
        conn.execute(
            """
            INSERT INTO mission_executions (
                id, project_id, mission_id, envelope_id, base_commit_sha,
                result_state_hash, termination_state, exit_code, stdout, stderr,
                output_truncated, timed_out, scope_allowed, patch_discarded, diff_text,
                violations_json, check_results_json, evidence_ids_json, final_status,
                error_message, started_at, finished_at, proposal_attempt_id
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
            """,
            (
                rec.id,
                rec.project_id,
                rec.mission_id,
                rec.envelope_id,
                rec.base_commit_sha,
                rec.result_state_hash,
                rec.termination_state,
                rec.exit_code,
                rec.stdout,
                rec.stderr,
                0,
                1 if rec.timed_out else 0,
                1 if rec.scope_allowed else 0,
                1 if rec.patch_discarded else 0,
                rec.diff_text,
                json.dumps(rec.violations),
                json.dumps(rec.check_results),
                json.dumps(rec.evidence_ids),
                rec.final_status.value,
                rec.error_message,
                rec.started_at,
                rec.finished_at,
                rec.proposal_attempt_id,
            ),
        )
    loaded = repo.get_mission_execution(exec_id)
    assert loaded is not None
    return loaded


def _make_ext_cand(
    cid: str,
    *,
    entity_type: ExternalCandidateType = ExternalCandidateType.CODE_SYMBOL,
    locator: str | None = None,
    origin: str = "ast_retriever",
    content: str | None = None,
    estimated_tokens: int = 20,
    validity_state: ValidityState = ValidityState.CURRENT,
    relevance_signals: tuple[str, ...] = ("symbol:fn",),
) -> ExternalContextCandidate:
    body = content or f"def {cid}():\n    return '{cid}'\n"
    return ExternalContextCandidate(
        candidate_id=cid,
        entity_type=entity_type,
        locator=locator or f"src/{cid}.py:1-2#{cid}",
        origin=origin,
        content=body,
        estimated_tokens=estimated_tokens,
        content_hash=compute_content_hash(body),
        validity_state=validity_state,
        relevance_signals=relevance_signals,
    )


def test_real_retry_after_check_failure_retains_failure_delta_and_preserves_frozen_package(
    tmp_path: Path,
) -> None:
    _repo_root, db, repo, project, stage, pkg, env, base_sha, _cands = _setup_approved_v2_env(
        tmp_path
    )
    items_before = repo.list_package_items(pkg.id)
    snap_before = json.loads(json.dumps(pkg.snapshot))
    hash_before = pkg.content_hash

    att = _record_attempt(
        db,
        project_id=project.id,
        mission_id=env.mission_id,
        envelope_id=env.id,
        attempt_id="prp_fail_check",
    )
    _persist_execution(
        repo,
        exec_id="exe_fail_check",
        project_id=project.id,
        mission_id=env.mission_id,
        envelope_id=env.id,
        base_commit_sha=base_sha,
        proposal_attempt_id=att.attempt_id,
        exit_code=1,
        check_results=[{"executable": "pytest", "exit_code": 1, "passed": False}],
        stderr="AssertionError: expected 2 got 3",
    )

    svc = SelfCorrectionService(repo)
    plan = svc.prepare_retry_compilation(
        project_id=project.id,
        envelope_id=env.id,
        stage_id=stage.id,
        route=RouteType.FOCUS,
        budget_limit=2000,
        created_at="2026-12-27T10:01:00+00:00",
        current_commit_sha=base_sha,
    )

    assert plan.retry_allowed is True
    assert plan.blocked_reason is None
    assert plan.failure_delta.failure_class == FailureClass.VALIDATION_OR_VERIFICATION
    assert plan.delta_candidate is not None
    assert plan.delta_candidate.entity_type == ExternalCandidateType.FAILURE_DELTA
    assert plan.compiled_route is not None
    assert any(
        c.entity_type == "external_evidence"
        and c.entity_id == plan.delta_candidate.candidate_id
        and c.decision == SelectionDecision.INCLUDED
        for c in plan.compiled_route.candidates
    )
    assert all(
        ptr.entity_id != plan.delta_candidate.candidate_id
        for ptr in plan.compiled_route.recoverable_pointers
    )

    # Invariante R5: pacote congelado permanece intocado e approve_and_freeze_package rejeita FAILURE_DELTA
    pkg_after = repo.get_package(pkg.id)
    assert pkg_after is not None
    assert repo.list_package_items(pkg.id) == items_before
    assert pkg_after.snapshot == snap_before
    assert pkg_after.content_hash == hash_before
    assert all(it.entity_type != "failure_delta" for it in items_before)

    gov = GovernanceService(repo, ContextCompiler(repo))
    with pytest.raises(ValueError, match="entity_type não permitido"):
        gov.approve_and_freeze_package(
            stage_id=stage.id,
            route=RouteType.FOCUS,
            budget_limit=2000,
            actor="lead",
            rationale="Tentativa indevida",
            external_candidates=[plan.delta_candidate],
            package_format=PackageFormat.V2,
        )


def test_a2_successful_attempt_and_execution_raise_value_error(tmp_path: Path) -> None:
    _repo_root, db, repo, project, stage, _pkg, env, base_sha, _cands = _setup_approved_v2_env(
        tmp_path
    )
    att = _record_attempt(
        db,
        project_id=project.id,
        mission_id=env.mission_id,
        envelope_id=env.id,
        attempt_id="prp_ok",
        outcome_status=AttemptOutcomeStatus.PROPOSAL_VALID,
        proposal_valid=True,
        exit_code=0,
        termination_state="termination_confirmed",
    )
    _persist_execution(
        repo,
        exec_id="exe_ok",
        project_id=project.id,
        mission_id=env.mission_id,
        envelope_id=env.id,
        base_commit_sha=base_sha,
        proposal_attempt_id=att.attempt_id,
        final_status=MissionEnvelopeStatus.COMPLETED,
        exit_code=0,
        timed_out=False,
        termination_state="termination_confirmed",
        scope_allowed=True,
        patch_discarded=False,
        check_results=[{"executable": "pytest", "exit_code": 0, "passed": True}],
        governance_verdict=GovernanceVerdict.ALLOW,
    )

    svc = SelfCorrectionService(repo)
    with pytest.raises(ValueError, match="falha comprovada"):
        svc.derive_failure_delta_for_envelope(
            project_id=project.id,
            envelope_id=env.id,
            created_at="2026-12-27T10:02:00+00:00",
        )
    with pytest.raises(ValueError, match="falha comprovada"):
        svc.prepare_retry_compilation(
            project_id=project.id,
            envelope_id=env.id,
            stage_id=stage.id,
            route=RouteType.FOCUS,
            budget_limit=2000,
            created_at="2026-12-27T10:02:00+00:00",
        )


def test_a3_reconstructs_mission_loop_history_across_envelopes_without_caller_prior_deltas(
    tmp_path: Path,
) -> None:
    _repo_root, db, repo, project, stage, pkg, env1, base_sha, _cands = _setup_approved_v2_env(
        tmp_path
    )
    env_svc = MissionEnvelopeService(repo)
    env2 = env_svc.replan_envelope(
        env1.id,
        actor="planner",
        replan_rationale="Retry 1",
        prior_verification_ref="ver_1",
    )
    env2 = env_svc.validate_envelope(env2.id, actor="val")
    env2 = env_svc.authorize_envelope(
        env2.id, authorized_by="lead", authorization_ref=env1.authorization_ref
    )

    _record_attempt(
        db,
        project_id=project.id,
        mission_id=env1.mission_id,
        envelope_id=env1.id,
        attempt_id="prp_loop_1",
        outcome_status=AttemptOutcomeStatus.ADAPTER_ERROR,
        proposal_valid=None,
        exit_code=1,
        sanitized_error="connection reset",
        started_at="2026-12-27T09:00:00+00:00",
        finished_at="2026-12-27T09:00:05+00:00",
    )
    _record_attempt(
        db,
        project_id=project.id,
        mission_id=env2.mission_id,
        envelope_id=env2.id,
        attempt_id="prp_loop_2",
        outcome_status=AttemptOutcomeStatus.ADAPTER_ERROR,
        proposal_valid=None,
        exit_code=1,
        sanitized_error="connection reset again",
        started_at="2026-12-27T09:05:00+00:00",
        finished_at="2026-12-27T09:05:05+00:00",
    )

    svc = SelfCorrectionService(repo)
    # Sem prior_deltas do chamador: reconstrução automática bloqueia após falha repetida
    plan = svc.prepare_retry_compilation(
        project_id=project.id,
        envelope_id=env2.id,
        stage_id=stage.id,
        route=RouteType.FOCUS,
        budget_limit=2000,
        created_at="2026-12-27T09:06:00+00:00",
        attempt_id="prp_loop_2",
        prior_deltas=(),
        current_commit_sha=base_sha,
    )
    assert plan.retry_allowed is False
    assert plan.compiled_route is None
    assert plan.failure_delta.recommended_action == RecommendedContextAction.REQUEST_HUMAN_INTERVENTION

    # Terceira falha na mesma chave -> DO_NOT_RETRY
    _record_attempt(
        db,
        project_id=project.id,
        mission_id=env2.mission_id,
        envelope_id=env2.id,
        attempt_id="prp_loop_3",
        outcome_status=AttemptOutcomeStatus.ADAPTER_ERROR,
        proposal_valid=None,
        exit_code=1,
        sanitized_error="connection reset third",
        started_at="2026-12-27T09:10:00+00:00",
        finished_at="2026-12-27T09:10:05+00:00",
    )
    plan3 = svc.prepare_retry_compilation(
        project_id=project.id,
        envelope_id=env2.id,
        stage_id=stage.id,
        route=RouteType.FOCUS,
        budget_limit=2000,
        created_at="2026-12-27T09:11:00+00:00",
        attempt_id="prp_loop_3",
        prior_deltas=(),
    )
    assert plan3.retry_allowed is False
    assert plan3.failure_delta.recommended_action == RecommendedContextAction.DO_NOT_RETRY

    # prior_deltas explícito apenas acrescenta aos reconstruídos
    extra_delta = svc.derive_failure_delta_for_envelope(
        project_id=project.id,
        envelope_id=env1.id,
        created_at="2026-12-27T09:01:00+00:00",
        attempt_id="prp_loop_1",
    ).model_copy(update={"attempt_id": "prp_external_extra"})
    delta_with_extra = svc.derive_failure_delta_for_envelope(
        project_id=project.id,
        envelope_id=env2.id,
        created_at="2026-12-27T09:06:00+00:00",
        attempt_id="prp_loop_2",
        prior_deltas=(extra_delta,),
    )
    assert delta_with_extra.recommended_action == RecommendedContextAction.DO_NOT_RETRY
    assert pkg.id == env2.package_id


def test_a4_execution_attempt_binding_explicit_rejects_and_auto_ignores_mismatch(
    tmp_path: Path,
) -> None:
    _repo_root, db, repo, project, _stage, _pkg, env, base_sha, _cands = _setup_approved_v2_env(
        tmp_path
    )
    att1 = _record_attempt(
        db,
        project_id=project.id,
        mission_id=env.mission_id,
        envelope_id=env.id,
        attempt_id="prp_a4_1",
        started_at="2026-12-27T10:00:00+00:00",
    )
    att2 = _record_attempt(
        db,
        project_id=project.id,
        mission_id=env.mission_id,
        envelope_id=env.id,
        attempt_id="prp_a4_2",
        started_at="2026-12-27T10:05:00+00:00",
    )
    ex_other = _persist_execution(
        repo,
        exec_id="exe_for_att1",
        project_id=project.id,
        mission_id=env.mission_id,
        envelope_id=env.id,
        base_commit_sha=base_sha,
        proposal_attempt_id=att1.attempt_id,
        timed_out=True,
        started_at="2026-12-27T10:10:00+00:00",
    )

    svc = SelfCorrectionService(repo)
    with pytest.raises(ValueError, match="vinculada à tentativa"):
        svc.derive_failure_delta_for_envelope(
            project_id=project.id,
            envelope_id=env.id,
            created_at="2026-12-27T10:11:00+00:00",
            attempt_id=att2.attempt_id,
            execution_id=ex_other.id,
        )

    # Seleção automática para att2 ignora ex_other (vinculada a att1), portanto att2 sem falha falha em A2
    with pytest.raises(ValueError, match="falha comprovada"):
        svc.derive_failure_delta_for_envelope(
            project_id=project.id,
            envelope_id=env.id,
            created_at="2026-12-27T10:11:00+00:00",
            attempt_id=att2.attempt_id,
        )

    # Execução compatível para att2 é selecionada automaticamente mesmo sendo mais antiga que ex_other
    _persist_execution(
        repo,
        exec_id="exe_for_att2",
        project_id=project.id,
        mission_id=env.mission_id,
        envelope_id=env.id,
        base_commit_sha=base_sha,
        proposal_attempt_id=att2.attempt_id,
        exit_code=2,
        check_results=[{"executable": "pytest", "exit_code": 2, "passed": False}],
        started_at="2026-12-27T10:06:00+00:00",
    )
    delta = svc.derive_failure_delta_for_envelope(
        project_id=project.id,
        envelope_id=env.id,
        created_at="2026-12-27T10:12:00+00:00",
        attempt_id=att2.attempt_id,
    )
    assert delta.failure_class == FailureClass.VALIDATION_OR_VERIFICATION
    assert delta.provenance == f"attempt:{att2.attempt_id};execution:exe_for_att2"


def test_a5_mismatched_stage_id_against_bound_package_raises_value_error(tmp_path: Path) -> None:
    _repo_root, db, repo, project, _stage, _pkg, env, base_sha, _cands = _setup_approved_v2_env(
        tmp_path
    )
    other_stage = repo.create_stage(
        Stage(
            project_id=project.id,
            title="Outra etapa",
            objective="Divergente",
            status=StageStatus.ACTIVE,
        )
    )
    att = _record_attempt(
        db,
        project_id=project.id,
        mission_id=env.mission_id,
        envelope_id=env.id,
        attempt_id="prp_a5",
    )
    _persist_execution(
        repo,
        exec_id="exe_a5",
        project_id=project.id,
        mission_id=env.mission_id,
        envelope_id=env.id,
        base_commit_sha=base_sha,
        proposal_attempt_id=att.attempt_id,
        exit_code=1,
    )

    svc = SelfCorrectionService(repo)
    with pytest.raises(ValueError, match="bound_pkg.stage_id"):
        svc.prepare_retry_compilation(
            project_id=project.id,
            envelope_id=env.id,
            stage_id=other_stage.id,
            route=RouteType.FOCUS,
            budget_limit=2000,
            created_at="2026-12-27T10:15:00+00:00",
        )


def test_a6_post_compilation_gates_pruning_over_budget_and_stale_delta(tmp_path: Path) -> None:
    _repo_root, db, repo, project, stage, _pkg, env, base_sha, _cands = _setup_approved_v2_env(
        tmp_path
    )
    att = _record_attempt(
        db,
        project_id=project.id,
        mission_id=env.mission_id,
        envelope_id=env.id,
        attempt_id="prp_a6",
        outcome_status=AttemptOutcomeStatus.INVALID_OUTPUT,
        proposal_valid=None,
        exit_code=1,
        sanitized_error="pytest failed",
    )
    _persist_execution(
        repo,
        exec_id="exe_a6",
        project_id=project.id,
        mission_id=env.mission_id,
        envelope_id=env.id,
        base_commit_sha=base_sha,
        proposal_attempt_id=att.attempt_id,
        exit_code=1,
        check_results=[{"executable": "pytest", "exit_code": 1, "passed": False}],
    )
    svc = SelfCorrectionService(repo)

    # 1) Poda R3 corta extras excedentes e retry_allowed=True
    extra_1 = _make_ext_cand("c_keep", estimated_tokens=20, validity_state=ValidityState.CURRENT)
    extra_2 = _make_ext_cand("c_prune", estimated_tokens=200, validity_state=ValidityState.UNKNOWN)
    plan_ok = svc.prepare_retry_compilation(
        project_id=project.id,
        envelope_id=env.id,
        stage_id=stage.id,
        route=RouteType.FOCUS,
        budget_limit=2500,
        created_at="2026-12-27T10:20:00+00:00",
        current_commit_sha=base_sha,
        prunable_external_candidates=[extra_1, extra_2],
        external_candidates_token_budget=50,
    )
    assert plan_ok.retry_allowed is True
    assert plan_ok.prune_result is not None
    assert plan_ok.prune_result.pruned_ids == ("c_prune",)
    assert plan_ok.delta_candidate is not None

    # 2) OVER_BUDGET: Passagem 6B retém FAILURE_DELTA integralmente sem RecoverablePointer, mas retry_allowed=False
    plan_over = svc.prepare_retry_compilation(
        project_id=project.id,
        envelope_id=env.id,
        stage_id=stage.id,
        route=RouteType.FOCUS,
        budget_limit=10,
        created_at="2026-12-27T10:21:00+00:00",
        current_commit_sha=base_sha,
    )
    assert plan_over.retry_allowed is False
    assert plan_over.compiled_route is not None
    assert any(b.code == BlockingCode.OVER_BUDGET for b in plan_over.compiled_route.blockers)
    assert plan_over.delta_candidate is not None
    assert any(
        c.entity_type == "external_evidence"
        and c.entity_id == plan_over.delta_candidate.candidate_id
        and c.decision == SelectionDecision.INCLUDED
        for c in plan_over.compiled_route.candidates
    )
    assert all(
        ptr.entity_id != plan_over.delta_candidate.candidate_id
        for ptr in plan_over.compiled_route.recoverable_pointers
    )

    # 3) STALE: current_commit_sha != base_commit_sha -> excluído na 6B, retry_allowed=False preservando compiled_route
    plan_stale = svc.prepare_retry_compilation(
        project_id=project.id,
        envelope_id=env.id,
        stage_id=stage.id,
        route=RouteType.FOCUS,
        budget_limit=2500,
        created_at="2026-12-27T10:22:00+00:00",
        current_commit_sha="deadbeef" * 5,
    )
    assert plan_stale.retry_allowed is False
    assert plan_stale.delta_candidate is not None
    assert plan_stale.delta_candidate.validity_state == ValidityState.STALE
    assert plan_stale.compiled_route is not None
    assert any(
        c.entity_id == plan_stale.delta_candidate.candidate_id
        and c.decision == SelectionDecision.EXCLUDED
        and c.reason_code == ReasonCode.EXCLUDED_INTEGRITY_MISMATCH
        for c in plan_stale.compiled_route.candidates
    )


def test_context_missing_with_windows_repo_root_normalization_matches_v2_pointer(
    tmp_path: Path,
) -> None:
    repo_root, db, repo, project, _stage, pkg, env, base_sha, _cands = _setup_approved_v2_env(
        tmp_path, budget_limit=270
    )
    # Atualiza source_root para testar normalização com estilo Windows e recuperar ponteiro omitido
    raw_ptrs = pkg.snapshot.get("recoverable_pointers") or []
    assert len(raw_ptrs) >= 1
    omitted_loc = raw_ptrs[0]["locator"].split("#", 1)[0].split(":", 1)[0]
    win_repo = str(repo_root).replace("/", "\\")
    win_loc = omitted_loc.replace("/", "\\")
    win_style_err = f'File "{win_repo}\\{win_loc}", line 1: NameError'

    att = _record_attempt(
        db,
        project_id=project.id,
        mission_id=env.mission_id,
        envelope_id=env.id,
        attempt_id="prp_ctx_miss",
        outcome_status=AttemptOutcomeStatus.PROPOSAL_VALID,
        proposal_valid=True,
    )
    _persist_execution(
        repo,
        exec_id="exe_ctx_miss",
        project_id=project.id,
        mission_id=env.mission_id,
        envelope_id=env.id,
        base_commit_sha=base_sha,
        proposal_attempt_id=att.attempt_id,
        exit_code=1,
        stderr=win_style_err,
        check_results=[{"executable": "pytest", "exit_code": 1, "passed": False}],
    )

    svc = SelfCorrectionService(repo)
    delta = svc.derive_failure_delta_for_envelope(
        project_id=project.id,
        envelope_id=env.id,
        created_at="2026-12-27T10:25:00+00:00",
    )
    assert delta.failure_class == FailureClass.CONTEXT_MISSING
    assert delta.recommended_action == RecommendedContextAction.RESOLVE_POINTER
    assert raw_ptrs[0]["entity_id"] in delta.recommended_pointer_ids


def test_governance_or_auth_stops_retry_before_compilation(tmp_path: Path) -> None:
    _repo_root, db, repo, project, stage, _pkg, env, base_sha, _cands = _setup_approved_v2_env(
        tmp_path
    )
    _record_attempt(
        db,
        project_id=project.id,
        mission_id=env.mission_id,
        envelope_id=env.id,
        attempt_id="prp_gov",
        outcome_status=AttemptOutcomeStatus.PROPOSAL_INVALID,
        proposal_valid=False,
        termination_state="termination_unconfirmed",
    )
    svc = SelfCorrectionService(repo)
    plan = svc.prepare_retry_compilation(
        project_id=project.id,
        envelope_id=env.id,
        stage_id=stage.id,
        route=RouteType.FOCUS,
        budget_limit=2000,
        created_at="2026-12-27T10:30:00+00:00",
        current_commit_sha=base_sha,
    )
    assert plan.retry_allowed is False
    assert plan.compiled_route is None
    assert plan.failure_delta.failure_class == FailureClass.GOVERNANCE_OR_AUTH
    assert plan.failure_delta.recommended_action == RecommendedContextAction.REQUEST_HUMAN_INTERVENTION


def test_cross_project_and_tampered_v2_snapshot_fail_closed(tmp_path: Path) -> None:
    _repo_root, db, repo, project, stage, pkg, env, base_sha, _cands = _setup_approved_v2_env(
        tmp_path
    )
    other_proj = repo.create_project(Project(name="Other", north_star="Other"))
    other_stage = repo.create_stage(
        Stage(project_id=other_proj.id, title="O", objective="O", status=StageStatus.ACTIVE)
    )
    _record_attempt(
        db,
        project_id=project.id,
        mission_id=env.mission_id,
        envelope_id=env.id,
        attempt_id="prp_sec",
        outcome_status=AttemptOutcomeStatus.ADAPTER_ERROR,
        proposal_valid=None,
        exit_code=1,
    )

    svc = SelfCorrectionService(repo)
    with pytest.raises(ValueError):
        svc.prepare_retry_compilation(
            project_id=other_proj.id,
            envelope_id=env.id,
            stage_id=other_stage.id,
            route=RouteType.FOCUS,
            budget_limit=2000,
            created_at="2026-12-27T10:35:00+00:00",
        )
    with pytest.raises(ValueError):
        svc.prepare_retry_compilation(
            project_id=project.id,
            envelope_id=env.id,
            stage_id=other_stage.id,
            route=RouteType.FOCUS,
            budget_limit=2000,
            created_at="2026-12-27T10:35:00+00:00",
            current_commit_sha=base_sha,
        )

    # Adultera snapshot do pacote congelado -> falha fechada
    tampered = dict(pkg.snapshot)
    tampered["budget_limit"] = 999999
    with repo.db.connect() as conn:
        conn.execute(
            "UPDATE packages SET snapshot_json = ? WHERE id = ?",
            (json.dumps(tampered), pkg.id),
        )
        conn.commit()
    with pytest.raises(ValueError, match="integridade"):
        svc.derive_failure_delta_for_envelope(
            project_id=project.id,
            envelope_id=env.id,
            created_at="2026-12-27T10:36:00+00:00",
        )


def test_r3_barrier_deterministic_pruning_protected_blocks_and_non_substitution(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 1) Poda determinística: STALE fora, CURRENT antes de UNKNOWN, ordem relativa preservada
    c_stale = _make_ext_cand("c_stale", estimated_tokens=10, validity_state=ValidityState.STALE)
    c_unk1 = _make_ext_cand("c_unk1", estimated_tokens=30, validity_state=ValidityState.UNKNOWN)
    c_cur1 = _make_ext_cand("c_cur1", estimated_tokens=30, validity_state=ValidityState.CURRENT)
    c_cur2 = _make_ext_cand("c_cur2", estimated_tokens=30, validity_state=ValidityState.CURRENT)

    res = prune_external_candidates([c_stale, c_unk1, c_cur1, c_cur2], max_tokens=60)
    assert [c.candidate_id for c in res.kept] == ["c_cur1", "c_cur2"]
    assert res.kept_tokens == 60
    assert res.pruned_ids == ("c_stale", "c_unk1")
    assert res.pruned_tokens == 40

    # 2) Itens protegidos e spoofados devem levantar ValueError antes de qualquer descarte
    protected_items: list[Any] = [
        ContextItem(
            project_id="prj_1",
            item_type=ContextItemType.ACCEPTANCE_CRITERION,
            title="Mandatory",
            payload={"text": "x"},
            mandatory=True,
        ),
        ContextItem(
            project_id="prj_1",
            item_type=ContextItemType.CONSTRAINT,
            title="Constraint",
            payload={"text": "x"},
        ),
        ContextItem(
            project_id="prj_1",
            item_type=ContextItemType.HARD_FACT,
            title="Fact",
            payload={"text": "x"},
        ),
        ContextItem(
            project_id="prj_1",
            item_type=ContextItemType.NARRATIVE_SUMMARY,
            title="Inst",
            payload={"text": "x"},
        ),
        Decision(
            project_id="prj_1",
            stage_id="stg_1",
            statement="D",
            rationale="R",
            author="a",
        ),
        Skill(
            name="skl",
            description="d",
            repo_url="https://example.local/repo",
            skill_path="skills/skl",
            license="MIT",
            body_markdown="b",
            commit_sha="a" * 40,
            content_hash=compute_content_hash("b"),
        ),
        CompilationCandidate(
            entity_type="context_item",
            entity_id="ci_1",
            title="t",
            decision=SelectionDecision.INCLUDED,
            reason_code=ReasonCode.DIRECTLY_RELEVANT,
            reason_text="ok",
            estimated_tokens=10,
        ),
        _make_ext_cand(
            "fd_real",
            entity_type=ExternalCandidateType.FAILURE_DELTA,
            locator="failure_delta:prp_1",
            origin="failure_delta",
        ),
        _make_ext_cand("sp_origin", origin="failure_delta"),
        _make_ext_cand("sp_loc", locator="failure_delta:prp_2"),
        _make_ext_cand("fdelta:abc"),
        _make_ext_cand("sp_sig", relevance_signals=("failure_class:UNKNOWN",)),
    ]
    for bad in protected_items:
        with pytest.raises(ValueError):
            prune_external_candidates([c_cur1, bad], max_tokens=10)

    # 3) Prova da invariante de não-substituição: _prune_validated_tuple recebe apenas a tupla retornada por validate_prunable_candidates
    controlled = (_make_ext_cand("only_from_validator", estimated_tokens=15),)
    seen_validated: list[tuple[ExternalContextCandidate, ...]] = []
    orig_helper = sc_mod._prune_validated_tuple

    def _spy_prune(
        validated: tuple[ExternalContextCandidate, ...], *, max_tokens: int
    ) -> Any:
        seen_validated.append(validated)
        return orig_helper(validated, max_tokens=max_tokens)

    monkeypatch.setattr(sc_mod, "validate_prunable_candidates", lambda _c: controlled)
    monkeypatch.setattr(sc_mod, "_prune_validated_tuple", _spy_prune)
    r_ctrl = sc_mod.prune_external_candidates([c_cur1, c_cur2], max_tokens=100)
    assert seen_validated == [controlled]
    assert r_ctrl.kept == controlled
    monkeypatch.undo()

    # 4) Integração no orquestrador: item protegido em prunable_external_candidates bloqueia antes de compilar
    _repo_root, db, repo, project, stage, _pkg, env, base_sha, _cands = _setup_approved_v2_env(
        tmp_path
    )
    _record_attempt(
        db,
        project_id=project.id,
        mission_id=env.mission_id,
        envelope_id=env.id,
        attempt_id="prp_r3_orch",
        outcome_status=AttemptOutcomeStatus.ADAPTER_ERROR,
        proposal_valid=None,
        exit_code=1,
    )
    svc = SelfCorrectionService(repo)
    with pytest.raises(ValueError):
        svc.prepare_retry_compilation(
            project_id=project.id,
            envelope_id=env.id,
            stage_id=stage.id,
            route=RouteType.FOCUS,
            budget_limit=2000,
            created_at="2026-12-27T10:40:00+00:00",
            current_commit_sha=base_sha,
            prunable_external_candidates=[
                Decision(
                    project_id=project.id,
                    stage_id=stage.id,
                    statement="Protegida",
                    rationale="R3",
                    author="a",
                )
            ],
        )


def test_tcb_isolation_and_zero_ad_hoc_sql() -> None:
    repo_root = Path(__file__).resolve().parents[1]
    sc_rel = "src/cockpit/services/self_correction.py"
    assert sc_rel not in TRUSTED_TCB_PATHS

    sc_src = (repo_root / sc_rel).read_text(encoding="utf-8")
    tree = ast.parse(sc_src, filename=sc_rel)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert alias.name != "sqlite3"
        elif isinstance(node, ast.ImportFrom):
            assert node.module != "sqlite3"
        elif isinstance(node, ast.Attribute):
            assert node.attr != "_conn"

    forbidden_prefixes = (
        "cockpit.services.self_correction",
        "cockpit.services.failure_delta",
        "cockpit.retrieval",
        "cockpit.mcp_entrypoint",
    )
    for tcb_entry in TRUSTED_TCB_PATHS:
        target = repo_root / tcb_entry
        if not target.exists():
            continue
        py_files = (
            [target]
            if target.is_file() and target.suffix == ".py"
            else (sorted(target.rglob("*.py")) if target.is_dir() else [])
        )
        for pyf in py_files:
            mod_tree = ast.parse(pyf.read_text(encoding="utf-8-sig"), filename=str(pyf))
            for node in ast.walk(mod_tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        assert not alias.name.startswith(forbidden_prefixes), (
                            f"TCB {pyf} importa {alias.name}"
                        )
                elif isinstance(node, ast.ImportFrom) and node.module:
                    assert not node.module.startswith(forbidden_prefixes), (
                        f"TCB {pyf} importa {node.module}"
                    )


def test_c1_unlinked_execution_belongs_to_at_most_one_attempt_no_false_loop(
    tmp_path: Path,
) -> None:
    _repo_root, db, repo, project, stage, _pkg, env, base_sha, _cands = _setup_approved_v2_env(
        tmp_path
    )
    att1 = _record_attempt(
        db,
        project_id=project.id,
        mission_id=env.mission_id,
        envelope_id=env.id,
        attempt_id="prp_c1_1",
        started_at="2026-12-27T10:00:00+00:00",
        finished_at="2026-12-27T10:00:05+00:00",
    )
    att2 = _record_attempt(
        db,
        project_id=project.id,
        mission_id=env.mission_id,
        envelope_id=env.id,
        attempt_id="prp_c1_2",
        started_at="2026-12-27T10:05:00+00:00",
        finished_at="2026-12-27T10:05:05+00:00",
    )
    att3 = _record_attempt(
        db,
        project_id=project.id,
        mission_id=env.mission_id,
        envelope_id=env.id,
        attempt_id="prp_c1_3",
        started_at="2026-12-27T10:10:00+00:00",
        finished_at="2026-12-27T10:10:05+00:00",
    )
    ex_unlinked = _persist_execution(
        repo,
        exec_id="exe_c1_unlinked",
        project_id=project.id,
        mission_id=env.mission_id,
        envelope_id=env.id,
        base_commit_sha=base_sha,
        proposal_attempt_id=None,
        exit_code=1,
        check_results=[{"executable": "pytest", "exit_code": 1, "passed": False}],
        started_at="2026-12-27T10:11:00+00:00",
    )

    svc = SelfCorrectionService(repo)
    # Tentativas não atribuídas (att1 e att2) NÃO herdam a falha nem aceitam execution_id explícito
    for other_att in (att1, att2):
        with pytest.raises(ValueError, match="falha comprovada"):
            svc.derive_failure_delta_for_envelope(
                project_id=project.id,
                envelope_id=env.id,
                created_at="2026-12-27T10:12:00+00:00",
                attempt_id=other_att.attempt_id,
            )
        with pytest.raises(ValueError, match="não pertence à tentativa"):
            svc.derive_failure_delta_for_envelope(
                project_id=project.id,
                envelope_id=env.id,
                created_at="2026-12-27T10:12:00+00:00",
                attempt_id=other_att.attempt_id,
                execution_id=ex_unlinked.id,
            )

    # Apenas att3 (mais recente com started_at <= execution.started_at) recebe a falha -> 1 falha, sem loop
    plan = svc.prepare_retry_compilation(
        project_id=project.id,
        envelope_id=env.id,
        stage_id=stage.id,
        route=RouteType.FOCUS,
        budget_limit=2000,
        created_at="2026-12-27T10:12:00+00:00",
        attempt_id=att3.attempt_id,
        current_commit_sha=base_sha,
    )
    assert plan.retry_allowed is True
    assert plan.failure_delta.failure_class == FailureClass.VALIDATION_OR_VERIFICATION
    assert plan.failure_delta.recommended_action == RecommendedContextAction.INSPECT_EVIDENCE


def test_c2_non_hex_base_ref_becomes_none_and_does_not_produce_stale(tmp_path: Path) -> None:
    repo_root = tmp_path / "repo_c2"
    _init_git_repo(repo_root)
    db = Database(tmp_path / "c2.db")
    repo = CockpitRepository(db)
    project = repo.create_project(
        Project(name="C2", north_star="Hex check", source_root=str(repo_root))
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
        goal_id="g_c2",
        mission_id="msn_c2",
        base_ref="feature/x",
        objective="Testar base_ref não hexadecimal",
        decision_ids=[dec.id],
        allowed_read_paths=["src"],
        allowed_write_paths=["src"],
        allowed_commands=[CommandSpec(executable=Path(sys.executable).name, argv=["-c", "pass"])],
        acceptance_criteria=["ok"],
        execution_policy_id="local_only",
    )
    env = env_svc.validate_envelope(env.id, actor="val")
    env = env_svc.authorize_envelope(env.id, authorized_by="lead", authorization_ref=dec.id)

    _record_attempt(
        db,
        project_id=project.id,
        mission_id=env.mission_id,
        envelope_id=env.id,
        attempt_id="prp_c2",
        outcome_status=AttemptOutcomeStatus.ADAPTER_ERROR,
        proposal_valid=None,
        exit_code=1,
        sanitized_error="transient error",
    )

    svc = SelfCorrectionService(repo)
    plan = svc.prepare_retry_compilation(
        project_id=project.id,
        envelope_id=env.id,
        stage_id=stage.id,
        route=RouteType.FOCUS,
        budget_limit=2000,
        created_at="2026-12-27T10:15:00+00:00",
        current_commit_sha="a" * 40,
    )
    assert plan.failure_delta.base_commit_sha is None
    assert plan.delta_candidate is not None
    assert plan.delta_candidate.validity_state == ValidityState.UNKNOWN
    assert plan.retry_allowed is True


def test_c3_empty_context_hash_with_package_id_raises_value_error(tmp_path: Path) -> None:
    _repo_root, db, repo, project, stage, pkg, _env, base_sha, _cands = _setup_approved_v2_env(
        tmp_path
    )
    dec = repo.list_decisions(project.id)[0]
    env_svc = MissionEnvelopeService(repo)
    env_empty_hash = env_svc.create_envelope(
        project_id=project.id,
        goal_id="goal_c3",
        mission_id="msn_c3",
        base_ref=base_sha,
        objective="Envelope com package_id mas context_hash vazio",
        package_id=pkg.id,
        context_hash="",
        decision_ids=[dec.id],
        allowed_read_paths=["src"],
        allowed_write_paths=["src"],
        allowed_commands=[CommandSpec(executable=Path(sys.executable).name, argv=["-c", "pass"])],
        acceptance_criteria=["ok"],
        execution_policy_id="local_only",
    )
    env_empty_hash = env_svc.validate_envelope(env_empty_hash.id, actor="val")
    env_empty_hash = env_svc.authorize_envelope(
        env_empty_hash.id, authorized_by="lead", authorization_ref=dec.id
    )

    _record_attempt(
        db,
        project_id=project.id,
        mission_id=env_empty_hash.mission_id,
        envelope_id=env_empty_hash.id,
        attempt_id="prp_c3",
        outcome_status=AttemptOutcomeStatus.ADAPTER_ERROR,
        proposal_valid=None,
        exit_code=1,
    )

    svc = SelfCorrectionService(repo)
    with pytest.raises(ValueError, match="context_hash"):
        svc.derive_failure_delta_for_envelope(
            project_id=project.id,
            envelope_id=env_empty_hash.id,
            created_at="2026-12-27T10:20:00+00:00",
        )
    with pytest.raises(ValueError, match="context_hash"):
        svc.prepare_retry_compilation(
            project_id=project.id,
            envelope_id=env_empty_hash.id,
            stage_id=stage.id,
            route=RouteType.FOCUS,
            budget_limit=2000,
            created_at="2026-12-27T10:20:00+00:00",
        )


def test_b1_older_mission_attempt_cannot_bypass_loop_even_across_envelopes(
    tmp_path: Path,
) -> None:
    _repo_root, db, repo, project, stage, _pkg, env1, base_sha, _cands = _setup_approved_v2_env(
        tmp_path
    )
    env_svc = MissionEnvelopeService(repo)
    env2 = env_svc.replan_envelope(
        env1.id,
        actor="planner",
        replan_rationale="Replan B1",
        prior_verification_ref="ver_b1",
    )
    env2 = env_svc.validate_envelope(env2.id, actor="val")
    env2 = env_svc.authorize_envelope(
        env2.id, authorized_by="lead", authorization_ref=env1.authorization_ref
    )

    attempts = []
    for idx in range(1, 6):
        target_env = env1 if idx <= 2 else env2
        attempts.append(
            _record_attempt(
                db,
                project_id=project.id,
                mission_id=env1.mission_id,
                envelope_id=target_env.id,
                attempt_id=f"prp_b1_{idx}",
                outcome_status=AttemptOutcomeStatus.ADAPTER_ERROR,
                proposal_valid=None,
                exit_code=1,
                sanitized_error=f"adapter fail {idx}",
                started_at=f"2026-12-27T11:0{idx}:00+00:00",
                finished_at=f"2026-12-27T11:0{idx}:05+00:00",
            )
        )

    svc = SelfCorrectionService(repo)
    latest_plan = svc.prepare_retry_compilation(
        project_id=project.id,
        envelope_id=env2.id,
        stage_id=stage.id,
        route=RouteType.FOCUS,
        budget_limit=2000,
        created_at="2026-12-27T11:10:00+00:00",
        current_commit_sha=base_sha,
    )
    assert latest_plan.retry_allowed is False
    assert latest_plan.failure_delta.recommended_action == RecommendedContextAction.DO_NOT_RETRY

    # Tentar com attempt_id da 1ª tentativa (em env1) não pode contornar o loop
    old_plan = svc.prepare_retry_compilation(
        project_id=project.id,
        envelope_id=env1.id,
        stage_id=stage.id,
        route=RouteType.FOCUS,
        budget_limit=2000,
        created_at="2026-12-27T11:11:00+00:00",
        attempt_id=attempts[0].attempt_id,
        current_commit_sha=base_sha,
    )
    assert old_plan.retry_allowed is False
    assert old_plan.compiled_route is None


def test_b2_prior_governance_or_do_not_retry_keeps_retry_blocked_after_replan(
    tmp_path: Path,
) -> None:
    _repo_root, db, repo, project, stage, _pkg, env1, base_sha, _cands = _setup_approved_v2_env(
        tmp_path
    )
    att1 = _record_attempt(
        db,
        project_id=project.id,
        mission_id=env1.mission_id,
        envelope_id=env1.id,
        attempt_id="prp_b2_1",
        outcome_status=AttemptOutcomeStatus.PROPOSAL_VALID,
        proposal_valid=True,
        started_at="2026-12-27T12:00:00+00:00",
        finished_at="2026-12-27T12:00:05+00:00",
    )
    _persist_execution(
        repo,
        exec_id="exe_b2_1",
        project_id=project.id,
        mission_id=env1.mission_id,
        envelope_id=env1.id,
        base_commit_sha=base_sha,
        proposal_attempt_id=att1.attempt_id,
        final_status=MissionEnvelopeStatus.INTERRUPTED,
        exit_code=1,
        scope_allowed=False,
        governance_verdict=GovernanceVerdict.DENY,
        started_at="2026-12-27T12:00:06+00:00",
    )

    env_svc = MissionEnvelopeService(repo)
    env2 = env_svc.replan_envelope(
        env1.id,
        actor="planner",
        replan_rationale="Replan após scope_allowed=False",
        prior_verification_ref="ver_b2",
    )
    env2 = env_svc.validate_envelope(env2.id, actor="val")
    env2 = env_svc.authorize_envelope(
        env2.id, authorized_by="lead", authorization_ref=env1.authorization_ref
    )
    _record_attempt(
        db,
        project_id=project.id,
        mission_id=env2.mission_id,
        envelope_id=env2.id,
        attempt_id="prp_b2_2",
        outcome_status=AttemptOutcomeStatus.ADAPTER_ERROR,
        proposal_valid=None,
        exit_code=1,
        sanitized_error="transient error",
        started_at="2026-12-27T12:05:00+00:00",
        finished_at="2026-12-27T12:05:05+00:00",
    )

    svc = SelfCorrectionService(repo)
    plan2 = svc.prepare_retry_compilation(
        project_id=project.id,
        envelope_id=env2.id,
        stage_id=stage.id,
        route=RouteType.FOCUS,
        budget_limit=2000,
        created_at="2026-12-27T12:06:00+00:00",
        attempt_id="prp_b2_2",
        current_commit_sha=base_sha,
    )
    assert plan2.retry_allowed is False
    assert plan2.compiled_route is None


def test_b3_stale_entity_ids_never_unblocks_otherwise_blocked_retry(tmp_path: Path) -> None:
    _repo_root, db, repo, project, stage, _pkg, env, base_sha, _cands = _setup_approved_v2_env(
        tmp_path
    )
    _record_attempt(
        db,
        project_id=project.id,
        mission_id=env.mission_id,
        envelope_id=env.id,
        attempt_id="prp_b3_1",
        outcome_status=AttemptOutcomeStatus.PROPOSAL_INVALID,
        proposal_valid=False,
        exit_code=1,
        started_at="2026-12-27T13:00:00+00:00",
        finished_at="2026-12-27T13:00:05+00:00",
    )
    _record_attempt(
        db,
        project_id=project.id,
        mission_id=env.mission_id,
        envelope_id=env.id,
        attempt_id="prp_b3_2",
        outcome_status=AttemptOutcomeStatus.PROPOSAL_INVALID,
        proposal_valid=False,
        exit_code=1,
        started_at="2026-12-27T13:05:00+00:00",
        finished_at="2026-12-27T13:05:05+00:00",
    )

    svc = SelfCorrectionService(repo)
    blocked_plan = svc.prepare_retry_compilation(
        project_id=project.id,
        envelope_id=env.id,
        stage_id=stage.id,
        route=RouteType.FOCUS,
        budget_limit=2000,
        created_at="2026-12-27T13:06:00+00:00",
        current_commit_sha=base_sha,
    )
    assert blocked_plan.retry_allowed is False
    assert blocked_plan.compiled_route is None

    # Informar stale_entity_ids nunca pode liberar o retry que seria bloqueado sem ele
    plan_with_stale = svc.prepare_retry_compilation(
        project_id=project.id,
        envelope_id=env.id,
        stage_id=stage.id,
        route=RouteType.FOCUS,
        budget_limit=2000,
        created_at="2026-12-27T13:06:00+00:00",
        stale_entity_ids=("ent_x",),
        current_commit_sha=base_sha,
    )
    assert plan_with_stale.retry_allowed is False
    assert plan_with_stale.compiled_route is None


def test_b4_has_proven_failure_individual_signals(tmp_path: Path) -> None:
    from types import SimpleNamespace

    from cockpit.services.self_correction import _has_proven_failure

    clean_attempt = ProposalAttemptRecord(
        attempt_id="prp_b4_clean",
        trace_id="trc_b4",
        project_id="prj_1",
        mission_id="msn_1",
        envelope_id="env_1",
        outcome_status=AttemptOutcomeStatus.PROPOSAL_VALID,
        proposal_valid=True,
        exit_code=0,
        termination_state="termination_confirmed",
        duration_ms=10,
        duration_source=DurationSource.MEASURED,
    )

    def _clean_exec(**overrides: Any) -> Any:
        base: dict[str, Any] = {
            "exit_code": 0,
            "timed_out": False,
            "check_results": [],
            "final_status": MissionEnvelopeStatus.COMPLETED,
            "termination_state": "termination_confirmed",
            "self_modified_oracle": False,
            "scope_allowed": True,
            "violations": [],
            "governance_verdict": GovernanceVerdict.ALLOW,
        }
        base.update(overrides)
        return SimpleNamespace(**base)

    assert _has_proven_failure(clean_attempt, _clean_exec(), ()) is False
    assert _has_proven_failure(clean_attempt, _clean_exec(), ("   ",)) is False
    assert _has_proven_failure(clean_attempt, _clean_exec(), ("forbidden_path",)) is True
    assert _has_proven_failure(clean_attempt, _clean_exec(timed_out=True), ()) is True
    assert (
        _has_proven_failure(
            clean_attempt, _clean_exec(final_status=MissionEnvelopeStatus.INTERRUPTED), ()
        )
        is True
    )
    assert (
        _has_proven_failure(
            clean_attempt, _clean_exec(termination_state="termination_unconfirmed"), ()
        )
        is True
    )
    assert _has_proven_failure(clean_attempt, _clean_exec(self_modified_oracle=True), ()) is True
    assert _has_proven_failure(clean_attempt, _clean_exec(scope_allowed=False), ()) is True
    assert (
        _has_proven_failure(clean_attempt, _clean_exec(violations=[{"code": "v"}]), ()) is True
    )
    assert (
        _has_proven_failure(
            clean_attempt, _clean_exec(governance_verdict=GovernanceVerdict.ESCALATE), ()
        )
        is True
    )
    assert (
        _has_proven_failure(
            clean_attempt, _clean_exec(governance_verdict=GovernanceVerdict.DENY), ()
        )
        is True
    )


def test_b4_unlinked_execution_owner_filters_mission_and_envelope() -> None:
    from types import SimpleNamespace

    from cockpit.services.self_correction import _resolve_unlinked_execution_owner

    att = ProposalAttemptRecord(
        attempt_id="prp_own",
        trace_id="trc_own",
        project_id="prj_1",
        mission_id="msn_1",
        envelope_id="env_1",
        outcome_status=AttemptOutcomeStatus.PROPOSAL_VALID,
        proposal_valid=True,
        started_at="2026-12-27T10:00:00+00:00",
        finished_at="2026-12-27T10:00:05+00:00",
        duration_ms=10,
        duration_source=DurationSource.MEASURED,
    )
    ex_diff_msn = SimpleNamespace(
        mission_id="msn_other",
        envelope_id="env_1",
        started_at="2026-12-27T10:01:00+00:00",
    )
    ex_diff_env = SimpleNamespace(
        mission_id="msn_1",
        envelope_id="env_other",
        started_at="2026-12-27T10:01:00+00:00",
    )
    assert _resolve_unlinked_execution_owner(ex_diff_msn, [att]) is None
    assert _resolve_unlinked_execution_owner(ex_diff_env, [att]) is None


def test_b4_explicit_execution_checks_project_mission_envelope(tmp_path: Path) -> None:
    _repo_root, db, repo, project, stage, _pkg, env, base_sha, _cands = _setup_approved_v2_env(
        tmp_path
    )
    att = _record_attempt(
        db,
        project_id=project.id,
        mission_id=env.mission_id,
        envelope_id=env.id,
        attempt_id="prp_b4_exp",
        outcome_status=AttemptOutcomeStatus.ADAPTER_ERROR,
        proposal_valid=None,
        exit_code=1,
    )

    other_proj = repo.create_project(Project(name="OtherB4", north_star="Other"))
    other_stage = repo.create_stage(
        Stage(project_id=other_proj.id, title="S", objective="O", status=StageStatus.ACTIVE)
    )
    other_dec = repo.create_decision(
        Decision(
            project_id=other_proj.id,
            stage_id=other_stage.id,
            statement="OK",
            rationale="OK",
            author="lead",
            lifecycle_state=LifecycleState.APPROVED,
        )
    )
    env_svc = MissionEnvelopeService(repo)
    env_other_proj = env_svc.create_envelope(
        project_id=other_proj.id,
        goal_id="g_op",
        mission_id="msn_other_proj_b4",
        base_ref=base_sha,
        objective="Outro projeto",
        decision_ids=[other_dec.id],
        allowed_read_paths=["src"],
        allowed_write_paths=["src"],
        allowed_commands=[CommandSpec(executable=Path(sys.executable).name, argv=["-c", "pass"])],
        acceptance_criteria=["ok"],
        execution_policy_id="local_only",
    )
    env_other_proj = env_svc.validate_envelope(env_other_proj.id, actor="val")
    env_other_proj = env_svc.authorize_envelope(
        env_other_proj.id, authorized_by="lead", authorization_ref=other_dec.id
    )
    ex_other_proj = _persist_execution(
        repo,
        exec_id="exe_other_proj",
        project_id=other_proj.id,
        mission_id=env_other_proj.mission_id,
        envelope_id=env_other_proj.id,
        base_commit_sha=base_sha,
        proposal_attempt_id=att.attempt_id,
    )

    dec1 = repo.list_decisions(project.id)[0]
    env_other_msn = env_svc.create_envelope(
        project_id=project.id,
        goal_id="g_om",
        mission_id="msn_other_b4",
        base_ref=base_sha,
        objective="Outra missão",
        decision_ids=[dec1.id],
        allowed_read_paths=["src"],
        allowed_write_paths=["src"],
        allowed_commands=[CommandSpec(executable=Path(sys.executable).name, argv=["-c", "pass"])],
        acceptance_criteria=["ok"],
        execution_policy_id="local_only",
    )
    env_other_msn = env_svc.validate_envelope(env_other_msn.id, actor="val")
    env_other_msn = env_svc.authorize_envelope(
        env_other_msn.id, authorized_by="lead", authorization_ref=dec1.id
    )
    ex_other_msn = _persist_execution(
        repo,
        exec_id="exe_other_msn",
        project_id=project.id,
        mission_id=env_other_msn.mission_id,
        envelope_id=env_other_msn.id,
        base_commit_sha=base_sha,
        proposal_attempt_id=att.attempt_id,
    )

    env_other_env = env_svc.replan_envelope(
        env.id,
        actor="planner",
        replan_rationale="Outro envelope na mesma missão",
        prior_verification_ref="ver_oe",
    )
    env_other_env = env_svc.validate_envelope(env_other_env.id, actor="val")
    env_other_env = env_svc.authorize_envelope(
        env_other_env.id, authorized_by="lead", authorization_ref=dec1.id
    )
    ex_other_env = _persist_execution(
        repo,
        exec_id="exe_other_env",
        project_id=project.id,
        mission_id=env.mission_id,
        envelope_id=env_other_env.id,
        base_commit_sha=base_sha,
        proposal_attempt_id=att.attempt_id,
    )

    from cockpit.services.self_correction import _select_execution_for_attempt

    svc = SelfCorrectionService(repo)
    for bad_exec in (ex_other_proj, ex_other_msn, ex_other_env):
        with pytest.raises(ValueError):
            _select_execution_for_attempt(
                repo,
                project_id=project.id,
                envelope=env,
                attempt=att,
                envelope_attempts=[att],
                execution_id=bad_exec.id,
            )
        with pytest.raises(ValueError):
            svc.derive_failure_delta_for_envelope(
                project_id=project.id,
                envelope_id=env.id,
                created_at="2026-12-27T14:00:00+00:00",
                attempt_id=att.attempt_id,
                execution_id=bad_exec.id,
            )


def test_b4_derive_checks_envelope_project_and_prepare_checks_stage_project(
    tmp_path: Path,
) -> None:
    _repo_root, db, repo, project, stage, _pkg, env, base_sha, _cands = _setup_approved_v2_env(
        tmp_path
    )
    other_proj = repo.create_project(Project(name="P2", north_star="P2"))
    other_stage = repo.create_stage(
        Stage(project_id=other_proj.id, title="S2", objective="O2", status=StageStatus.ACTIVE)
    )
    other_dec = repo.create_decision(
        Decision(
            project_id=other_proj.id,
            stage_id=other_stage.id,
            statement="OK",
            rationale="OK",
            author="lead",
            lifecycle_state=LifecycleState.APPROVED,
        )
    )
    env_svc = MissionEnvelopeService(repo)
    env_p2 = env_svc.create_envelope(
        project_id=other_proj.id,
        goal_id="g_p2",
        mission_id="msn_p2",
        base_ref=base_sha,
        objective="P2",
        decision_ids=[other_dec.id],
        allowed_read_paths=["src"],
        allowed_write_paths=["src"],
        allowed_commands=[CommandSpec(executable=Path(sys.executable).name, argv=["-c", "pass"])],
        acceptance_criteria=["ok"],
        execution_policy_id="local_only",
    )
    env_p2 = env_svc.validate_envelope(env_p2.id, actor="val")
    env_p2 = env_svc.authorize_envelope(
        env_p2.id, authorized_by="lead", authorization_ref=other_dec.id
    )
    _record_attempt(
        db,
        project_id=other_proj.id,
        mission_id=env_p2.mission_id,
        envelope_id=env_p2.id,
        attempt_id="prp_p2",
        outcome_status=AttemptOutcomeStatus.ADAPTER_ERROR,
        proposal_valid=None,
        exit_code=1,
    )

    dec1 = repo.list_decisions(project.id)[0]
    env_p1_no_pkg = env_svc.create_envelope(
        project_id=project.id,
        goal_id="g_p1_nopkg",
        mission_id="msn_p1_nopkg",
        base_ref=base_sha,
        objective="P1 sem pacote",
        decision_ids=[dec1.id],
        allowed_read_paths=["src"],
        allowed_write_paths=["src"],
        allowed_commands=[CommandSpec(executable=Path(sys.executable).name, argv=["-c", "pass"])],
        acceptance_criteria=["ok"],
        execution_policy_id="local_only",
    )
    env_p1_no_pkg = env_svc.validate_envelope(env_p1_no_pkg.id, actor="val")
    env_p1_no_pkg = env_svc.authorize_envelope(
        env_p1_no_pkg.id, authorized_by="lead", authorization_ref=dec1.id
    )
    _record_attempt(
        db,
        project_id=other_proj.id,
        mission_id=env_p1_no_pkg.mission_id,
        envelope_id=env_p1_no_pkg.id,
        attempt_id="prp_p1_in_p2",
        outcome_status=AttemptOutcomeStatus.ADAPTER_ERROR,
        proposal_valid=None,
        exit_code=1,
    )

    svc = SelfCorrectionService(repo)
    with pytest.raises(ValueError):
        svc.derive_failure_delta_for_envelope(
            project_id=other_proj.id,
            envelope_id=env_p1_no_pkg.id,
            created_at="2026-12-27T14:05:00+00:00",
        )
    with pytest.raises(ValueError):
        svc.prepare_retry_compilation(
            project_id=other_proj.id,
            envelope_id=env_p2.id,
            stage_id=stage.id,
            route=RouteType.FOCUS,
            budget_limit=2000,
            created_at="2026-12-27T14:05:00+00:00",
        )


def test_b4_package_requires_approved_status_and_same_project(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _repo_root, db, repo, project, _stage, pkg, env_dp, base_sha, _cands = _setup_approved_v2_env(
        tmp_path
    )
    env_svc = MissionEnvelopeService(repo)

    # 1) Pacote em status != APPROVED -> ValueError
    _record_attempt(
        db,
        project_id=project.id,
        mission_id=env_dp.mission_id,
        envelope_id=env_dp.id,
        attempt_id="prp_dp",
        outcome_status=AttemptOutcomeStatus.ADAPTER_ERROR,
        proposal_valid=None,
        exit_code=1,
    )
    svc = SelfCorrectionService(repo)
    orig_get_pkg = repo.get_package_for_project
    monkeypatch.setattr(
        repo,
        "get_package_for_project",
        lambda _p, _id: pkg.model_copy(update={"status": PackageStatus.DRAFT}),
    )
    with pytest.raises(ValueError, match="APPROVED"):
        svc.derive_failure_delta_for_envelope(
            project_id=project.id,
            envelope_id=env_dp.id,
            created_at="2026-12-27T14:10:00+00:00",
        )
    monkeypatch.setattr(repo, "get_package_for_project", orig_get_pkg)

    # 2) Pacote APPROVED de outro projeto -> ValueError
    other_proj = repo.create_project(Project(name="OtherPkg", north_star="OtherPkg"))
    other_stage = repo.create_stage(
        Stage(project_id=other_proj.id, title="S", objective="O", status=StageStatus.ACTIVE)
    )
    other_dec = repo.create_decision(
        Decision(
            project_id=other_proj.id,
            stage_id=other_stage.id,
            statement="OK",
            rationale="OK",
            author="lead",
            lifecycle_state=LifecycleState.APPROVED,
        )
    )
    env_cross_pkg = env_svc.create_envelope(
        project_id=other_proj.id,
        goal_id="g_cp",
        mission_id="msn_cp",
        base_ref=base_sha,
        objective="Pacote de outro projeto",
        package_id=pkg.id,
        context_hash=pkg.content_hash,
        decision_ids=[other_dec.id],
        allowed_read_paths=["src"],
        allowed_write_paths=["src"],
        allowed_commands=[CommandSpec(executable=Path(sys.executable).name, argv=["-c", "pass"])],
        acceptance_criteria=["ok"],
        execution_policy_id="local_only",
    )
    env_cross_pkg = env_svc.validate_envelope(env_cross_pkg.id, actor="val")
    env_cross_pkg = env_svc.authorize_envelope(
        env_cross_pkg.id, authorized_by="lead", authorization_ref=other_dec.id
    )
    _record_attempt(
        db,
        project_id=other_proj.id,
        mission_id=env_cross_pkg.mission_id,
        envelope_id=env_cross_pkg.id,
        attempt_id="prp_cp",
        outcome_status=AttemptOutcomeStatus.ADAPTER_ERROR,
        proposal_valid=None,
        exit_code=1,
    )
    with pytest.raises(ValueError, match="não encontrado no projeto"):
        svc.derive_failure_delta_for_envelope(
            project_id=other_proj.id,
            envelope_id=env_cross_pkg.id,
            created_at="2026-12-27T14:11:00+00:00",
        )


def test_b4_history_reconstruction_filters_mission_excludes_future_and_requires_proven_failure(
    tmp_path: Path,
) -> None:
    _repo_root, db, repo, project, stage, _pkg, env1, base_sha, _cands = _setup_approved_v2_env(
        tmp_path
    )
    dec = repo.list_decisions(project.id)[0]
    env_svc = MissionEnvelopeService(repo)
    env_other_msn = env_svc.create_envelope(
        project_id=project.id,
        goal_id="g_om_hist",
        mission_id="msn_other_hist",
        base_ref=base_sha,
        objective="Outra missão no mesmo projeto",
        decision_ids=[dec.id],
        allowed_read_paths=["src"],
        allowed_write_paths=["src"],
        allowed_commands=[CommandSpec(executable=Path(sys.executable).name, argv=["-c", "pass"])],
        acceptance_criteria=["ok"],
        execution_policy_id="local_only",
    )
    env_other_msn = env_svc.validate_envelope(env_other_msn.id, actor="val")
    env_other_msn = env_svc.authorize_envelope(
        env_other_msn.id, authorized_by="lead", authorization_ref=dec.id
    )

    # 3 falhas em outra missão do mesmo projeto não podem contaminar env1
    for i in range(1, 4):
        _record_attempt(
            db,
            project_id=project.id,
            mission_id=env_other_msn.mission_id,
            envelope_id=env_other_msn.id,
            attempt_id=f"prp_other_msn_{i}",
            outcome_status=AttemptOutcomeStatus.ADAPTER_ERROR,
            proposal_valid=None,
            exit_code=1,
            started_at=f"2026-12-27T08:0{i}:00+00:00",
            finished_at=f"2026-12-27T08:0{i}:05+00:00",
        )

    # Discriminação individual da Camada 1 (att.mission_id == mission_id):
    # 4 falhas com mission_id divergente apontando para envelope_id=env1.id
    for i in range(1, 5):
        _record_attempt(
            db,
            project_id=project.id,
            mission_id=env_other_msn.mission_id,
            envelope_id=env1.id,
            attempt_id=f"prp_mismatch_c1_{i}",
            outcome_status=AttemptOutcomeStatus.ADAPTER_ERROR,
            proposal_valid=None,
            exit_code=1,
            started_at=f"2026-12-27T08:1{i}:00+00:00",
            finished_at=f"2026-12-27T08:1{i}:05+00:00",
        )

    # Discriminação individual da Camada 2 (prev_env.mission_id == mission_id):
    # 4 falhas com mission_id=env1.mission_id apontando para envelope_id=env_other_msn.id
    for i in range(1, 5):
        _record_attempt(
            db,
            project_id=project.id,
            mission_id=env1.mission_id,
            envelope_id=env_other_msn.id,
            attempt_id=f"prp_mismatch_c2_{i}",
            outcome_status=AttemptOutcomeStatus.ADAPTER_ERROR,
            proposal_valid=None,
            exit_code=1,
            started_at=f"2026-12-27T08:2{i}:00+00:00",
            finished_at=f"2026-12-27T08:2{i}:05+00:00",
        )

    # 4 tentativas bem-sucedidas em env1 não podem contar como falhas prévias
    for i in range(1, 5):
        ok_att = _record_attempt(
            db,
            project_id=project.id,
            mission_id=env1.mission_id,
            envelope_id=env1.id,
            attempt_id=f"prp_hist_ok_{i}",
            outcome_status=AttemptOutcomeStatus.PROPOSAL_VALID,
            proposal_valid=True,
            exit_code=0,
            started_at=f"2026-12-27T09:0{i}:00+00:00",
            finished_at=f"2026-12-27T09:0{i}:05+00:00",
        )
        _persist_execution(
            repo,
            exec_id=f"exe_hist_ok_{i}",
            project_id=project.id,
            mission_id=env1.mission_id,
            envelope_id=env1.id,
            base_commit_sha=base_sha,
            proposal_attempt_id=ok_att.attempt_id,
            final_status=MissionEnvelopeStatus.COMPLETED,
            exit_code=0,
            scope_allowed=True,
            patch_discarded=False,
            governance_verdict=GovernanceVerdict.ALLOW,
            started_at=f"2026-12-27T09:0{i}:06+00:00",
        )

    # 5ª tentativa falha em env1 -> 1ª falha real (retry_allowed=True)
    _record_attempt(
        db,
        project_id=project.id,
        mission_id=env1.mission_id,
        envelope_id=env1.id,
        attempt_id="prp_hist_fail_5",
        outcome_status=AttemptOutcomeStatus.ADAPTER_ERROR,
        proposal_valid=None,
        exit_code=1,
        started_at="2026-12-27T09:10:00+00:00",
        finished_at="2026-12-27T09:10:05+00:00",
    )

    svc = SelfCorrectionService(repo)
    plan5 = svc.prepare_retry_compilation(
        project_id=project.id,
        envelope_id=env1.id,
        stage_id=stage.id,
        route=RouteType.FOCUS,
        budget_limit=2000,
        created_at="2026-12-27T09:11:00+00:00",
        current_commit_sha=base_sha,
    )
    assert plan5.retry_allowed is True
    assert plan5.failure_delta.recommended_action == RecommendedContextAction.PRESERVE_AND_INVESTIGATE

    # Tentativa futura (6ª) não pode afetar derivação da 5ª tentativa
    _record_attempt(
        db,
        project_id=project.id,
        mission_id=env1.mission_id,
        envelope_id=env1.id,
        attempt_id="prp_hist_fail_6",
        outcome_status=AttemptOutcomeStatus.ADAPTER_ERROR,
        proposal_valid=None,
        exit_code=1,
        started_at="2026-12-27T09:20:00+00:00",
        finished_at="2026-12-27T09:20:05+00:00",
    )
    delta5 = svc.derive_failure_delta_for_envelope(
        project_id=project.id,
        envelope_id=env1.id,
        created_at="2026-12-27T09:25:00+00:00",
        attempt_id="prp_hist_fail_5",
    )
    assert delta5.recommended_action == RecommendedContextAction.PRESERVE_AND_INVESTIGATE
