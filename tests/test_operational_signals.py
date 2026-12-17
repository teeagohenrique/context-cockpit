"""Testes unitários da Etapa 4C — Sinais Operacionais e Recomendações Governadas."""

from __future__ import annotations

import concurrent.futures
import sqlite3
import threading
from pathlib import Path

import pytest

from cockpit.domain.enums import (
    EngineeringMemoryType,
    IntegrationStatus,
    LifecycleState,
    MemoryReviewState,
    MemoryValidityStatus,
    MissionEnvelopeStatus,
    PlanningVerdict,
    RecommendationActionKind,
    RecommendationDecisionType,
    SignalCategory,
)
from cockpit.domain.models import (
    Decision,
    EngineeringMemoryEntry,
    EngineeringMemoryEvent,
    MissionEnvelope,
    MissionEnvelopeTransition,
    MissionExecutionRecord,
    Project,
)
from cockpit.repositories.database import Database
from cockpit.repositories.store import CockpitRepository
from cockpit.services.evolution_snapshots import EvolutionSnapshotService
from cockpit.services.operational_signals import (
    OperationalSignalService,
    SignalConflictError,
    SignalNotFoundError,
    SignalValidationError,
)


def _setup_repo(tmp_path: Path) -> tuple[CockpitRepository, str]:
    db = Database(tmp_path / "signals.db")
    repo = CockpitRepository(db)
    project = Project(name="Projeto 4C", north_star="Autonomia governada")
    repo.create_project(project)
    return repo, project.id


def _mem_event(mem: EngineeringMemoryEntry) -> EngineeringMemoryEvent:
    return EngineeringMemoryEvent(
        memory_id=mem.id,
        event_type="recorded",
        to_validity=mem.validity_status,
        to_review=mem.review_state,
        actor=mem.author,
        rationale="test_setup",
    )


def _seed_envelope(repo: CockpitRepository, pid: str, msn_id: str = "msn_1") -> MissionEnvelope:
    env = MissionEnvelope(
        project_id=pid,
        mission_id=msn_id,
        goal_id="goal_1",
        base_ref="HEAD",
        objective="Executar tarefa",
        status=MissionEnvelopeStatus.AUTHORIZED,
        planning_verdict=PlanningVerdict.VALID,
        authorized_by="lead",
        authorized_at="2026-12-16T10:00:00+00:00",
        authorization_ref="dec_1",
    )
    repo.create_mission_envelope(
        env,
        MissionEnvelopeTransition(
            envelope_id=env.id,
            to_status=MissionEnvelopeStatus.AUTHORIZED,
            actor="lead",
            reason="test_setup",
        ),
    )
    return env


def test_no_work_needed_when_clean_and_deterministic(tmp_path: Path) -> None:
    repo, pid = _setup_repo(tmp_path)
    svc = OperationalSignalService(repo)

    r1 = svc.analyze_project(pid)
    r2 = svc.analyze_project(pid)
    assert r1.model_dump() == r2.model_dump()
    assert len(r1.signals) == 1
    assert r1.signals[0].category == SignalCategory.NO_WORK_NEEDED
    assert r1.recommendations == []
    assert r1.coverage["decisions_evaluated"] == 0


def test_signals_cover_all_categories_regressions_and_new_evidence_changes_key(
    tmp_path: Path,
) -> None:
    repo, pid = _setup_repo(tmp_path)
    svc = OperationalSignalService(repo)
    snap_svc = EvolutionSnapshotService(repo)

    env = _seed_envelope(repo, pid)

    # 1. Execução falha com saída bruta (nunca pode vazar no relatório)
    exe1 = MissionExecutionRecord(
        id="exe_fail_1",
        project_id=pid,
        mission_id="msn_1",
        envelope_id=env.id,
        base_commit_sha="abc123",
        final_status=MissionEnvelopeStatus.INTERRUPTED,
        termination_state="termination_confirmed",
        scope_allowed=False,
        patch_discarded=True,
        timed_out=True,
        stdout="RAW_STDOUT_SECRET_LEAK",
        stderr="RAW_STDERR_SECRET_LEAK",
        diff_text="RAW_DIFF_SECRET_LEAK",
    )
    repo.create_mission_execution(exe1)

    # 2. Integração bloqueada
    with repo.db.transaction() as conn:
        conn.execute(
            """
            INSERT INTO workspace_integrations (
                id, project_id, execution_id, envelope_id, status,
                patch_hash, expected_base_commit_sha, observed_head_sha,
                decided_by, rationale, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "wi_blocked_1",
                pid,
                exe1.id,
                env.id,
                IntegrationStatus.OUTCOME_UNKNOWN.value,
                "sha256:p1",
                "abc123",
                "abc123",
                "lead",
                "interrupted",
                exe1.started_at,
                exe1.started_at,
            ),
        )

    # 3. Decisão pendente e decisão que será revogada entre snapshots
    dec_pending = Decision(
        project_id=pid,
        statement="Decisão pendente",
        rationale="Avaliar",
        lifecycle_state=LifecycleState.CAPTURED,
    )
    dec_rev = Decision(
        project_id=pid,
        statement="Decisão revogada depois",
        rationale="R",
        lifecycle_state=LifecycleState.APPROVED,
    )
    repo.create_decision(dec_pending)
    repo.create_decision(dec_rev)

    # 4. Memória STALE e Memória CANDIDATE
    mem_stale = EngineeringMemoryEntry(
        project_id=pid,
        memory_type=EngineeringMemoryType.VERIFIED_FACT,
        title="Fato antigo",
        summary="Stale",
        origin_kind="test",
        origin_ref="r1",
        author="lead",
        validity_status=MemoryValidityStatus.STALE,
        review_state=MemoryReviewState.APPROVED,
        reviewed_by="lead",
        review_rationale="ok",
    )
    mem_cand = EngineeringMemoryEntry(
        project_id=pid,
        memory_type=EngineeringMemoryType.HYPOTHESIS,
        title="Hipótese",
        summary="Pendente",
        origin_kind="test",
        origin_ref="r2",
        author="lead",
        validity_status=MemoryValidityStatus.CANDIDATE,
        review_state=MemoryReviewState.UNREVIEWED,
    )
    repo.create_engineering_memory(mem_stale, _mem_event(mem_stale))
    repo.create_engineering_memory(mem_cand, _mem_event(mem_cand))

    # 5. Dois snapshots com regressão (dec_rev revogada)
    snap_svc.capture_snapshot(pid, actor="lead", label="s1")
    with repo.db.transaction() as conn:
        conn.execute(
            "UPDATE decisions SET lifecycle_state = ? WHERE id = ?",
            (LifecycleState.REVOKED.value, dec_rev.id),
        )
    snap_svc.capture_snapshot(pid, actor="lead", label="s2")

    report = svc.analyze_project(pid)
    categories = {sig.category for sig in report.signals}
    assert SignalCategory.REQUIRED_WORK in categories
    assert SignalCategory.STALE_KNOWLEDGE in categories
    assert SignalCategory.RECOMMENDED_WORK in categories
    assert SignalCategory.MONITORED_RISK in categories

    serialized = str(report.model_dump())
    assert "RAW_STDOUT_SECRET_LEAK" not in serialized
    assert "RAW_STDERR_SECRET_LEAK" not in serialized
    assert "RAW_DIFF_SECRET_LEAK" not in serialized

    # Nova evidência altera recommendation_key
    exec_rec_before = next(
        r
        for r in report.recommendations
        if r.action_kind == RecommendationActionKind.CREATE_DRAFT_PLAN
    )
    exe2 = MissionExecutionRecord(
        id="exe_fail_2",
        project_id=pid,
        mission_id="msn_1",
        envelope_id=env.id,
        base_commit_sha="abc123",
        final_status=MissionEnvelopeStatus.INTERRUPTED,
        termination_state="termination_confirmed",
        scope_allowed=False,
        patch_discarded=True,
    )
    repo.create_mission_execution(exe2)
    report2 = svc.analyze_project(pid)
    exec_rec_after = next(
        r
        for r in report2.recommendations
        if r.action_kind == RecommendationActionKind.CREATE_DRAFT_PLAN
    )
    assert exec_rec_after.recommendation_key != exec_rec_before.recommendation_key


def test_accept_and_modify_create_draft_plan_and_enforce_terminal_locks(tmp_path: Path) -> None:
    repo, pid = _setup_repo(tmp_path)
    svc = OperationalSignalService(repo)
    env = _seed_envelope(repo, pid)

    repo.create_mission_execution(
        MissionExecutionRecord(
            id="exe_fail_draft",
            project_id=pid,
            mission_id="msn_1",
            envelope_id=env.id,
            base_commit_sha="abc123",
            final_status=MissionEnvelopeStatus.INTERRUPTED,
            termination_state="termination_confirmed",
            scope_allowed=False,
            patch_discarded=True,
        )
    )

    report = svc.analyze_project(pid)
    plan_rec = next(
        r
        for r in report.recommendations
        if r.action_kind == RecommendationActionKind.CREATE_DRAFT_PLAN
    )

    # Defer primeiro -> depois modified_and_accepted
    d_defer = svc.decide_recommendation(
        pid,
        plan_rec.recommendation_key,
        decision=RecommendationDecisionType.DEFERRED,
        actor="lead",
        rationale="Aguardar próxima janela",
    )
    assert d_defer.created_plan_id is None

    d_acc = svc.decide_recommendation(
        pid,
        plan_rec.recommendation_key,
        decision=RecommendationDecisionType.MODIFIED_AND_ACCEPTED,
        actor="lead",
        rationale="Gerar plano corretivo em DRAFT",
        modifications={"objective": "Objetivo ajustado pelo humano"},
    )
    assert d_acc.created_plan_id is not None

    plan = repo.get_goal_plan(d_acc.created_plan_id)
    assert plan is not None
    assert plan.objective == "Objetivo ajustado pelo humano"
    for step in plan.steps:
        step_env = repo.get_mission_envelope(step.envelope_id)
        assert step_env is not None
        assert step_env.status == MissionEnvelopeStatus.DRAFT

    # Dupla aceitação bloqueada (409 / SignalConflictError)
    with pytest.raises(SignalConflictError):
        svc.decide_recommendation(
            pid,
            plan_rec.recommendation_key,
            decision=RecommendationDecisionType.ACCEPTED,
            actor="lead",
            rationale="Tentativa duplicada",
        )

    # Triggers append-only bloqueiam UPDATE/DELETE
    with repo.db.transaction() as conn:
        with pytest.raises(sqlite3.DatabaseError, match="append_only_violation"):
            conn.execute(
                "UPDATE operational_recommendation_decisions SET rationale = 'x' WHERE id = ?",
                (d_acc.id,),
            )
        with pytest.raises(sqlite3.DatabaseError, match="append_only_violation"):
            conn.execute(
                "DELETE FROM operational_recommendation_decisions WHERE id = ?",
                (d_acc.id,),
            )


def test_reject_blocks_redecision_and_secrets_are_blocked_and_project_isolated(
    tmp_path: Path,
) -> None:
    repo, pid1 = _setup_repo(tmp_path)
    p2 = Project(name="Projeto 2", north_star="Isolamento")
    repo.create_project(p2)
    svc = OperationalSignalService(repo)

    dec = Decision(
        project_id=pid1,
        statement="Pendente",
        rationale="R",
        lifecycle_state=LifecycleState.CAPTURED,
    )
    repo.create_decision(dec)

    report1 = svc.analyze_project(pid1)
    rec = report1.recommendations[0]

    secret_tok = "ghp_1234567890abcdefghijklmnopqrstuvwxyz1234"
    for kwargs in (
        {"actor": f"bot {secret_tok}", "rationale": "ok", "modifications": {}},
        {"actor": "lead", "rationale": f"tok {secret_tok}", "modifications": {}},
        {"actor": "lead", "rationale": "ok", "modifications": {"objective": f"k {secret_tok}"}},
    ):
        with pytest.raises(SignalValidationError) as exc_info:
            svc.decide_recommendation(
                pid1,
                rec.recommendation_key,
                decision=RecommendationDecisionType.REJECTED,
                **kwargs,
            )
        assert secret_tok not in str(exc_info.value)

    # Isolamento de projeto
    with pytest.raises(SignalNotFoundError):
        svc.decide_recommendation(
            p2.id,
            rec.recommendation_key,
            decision=RecommendationDecisionType.REJECTED,
            actor="lead",
            rationale="Outro projeto",
        )

    # Rejeição bloqueia nova decisão
    svc.decide_recommendation(
        pid1,
        rec.recommendation_key,
        decision=RecommendationDecisionType.REJECTED,
        actor="lead",
        rationale="Não aplicável agora",
    )
    with pytest.raises(SignalConflictError):
        svc.decide_recommendation(
            pid1,
            rec.recommendation_key,
            decision=RecommendationDecisionType.ACCEPTED,
            actor="lead",
            rationale="Reabrir",
        )


def test_rollback_when_decision_or_envelope_persistence_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, pid = _setup_repo(tmp_path)
    svc = OperationalSignalService(repo)
    env = _seed_envelope(repo, pid)

    repo.create_mission_execution(
        MissionExecutionRecord(
            id="exe_rb_1",
            project_id=pid,
            mission_id="msn_1",
            envelope_id=env.id,
            base_commit_sha="abc123",
            final_status=MissionEnvelopeStatus.INTERRUPTED,
            termination_state="termination_confirmed",
            scope_allowed=False,
            patch_discarded=True,
        )
    )

    plan_rec = next(
        r
        for r in svc.analyze_project(pid).recommendations
        if r.action_kind == RecommendationActionKind.CREATE_DRAFT_PLAN
    )

    # 1) Falha durante a persistência da decisão após inserção lógica do plano
    with monkeypatch.context() as m:
        def _fail_decision(*_args, **_kwargs):
            raise sqlite3.IntegrityError("simulated_decision_failure")

        m.setattr(repo, "_insert_recommendation_decision_in_tx", _fail_decision)
        with pytest.raises(SignalConflictError):
            svc.decide_recommendation(
                pid,
                plan_rec.recommendation_key,
                decision=RecommendationDecisionType.ACCEPTED,
                actor="lead",
                rationale="Deve sofrer rollback integral",
            )

    assert repo.list_goal_plans(pid) == []
    assert len(repo.list_mission_envelopes(pid)) == 1  # apenas env inicial do setup
    assert repo.list_recommendation_decisions(pid) == []

    # 2) Falha durante a criação do envelope
    with monkeypatch.context() as m:
        def _fail_envelope(*_args, **_kwargs):
            raise sqlite3.IntegrityError("simulated_envelope_failure")

        m.setattr(repo, "_insert_mission_envelope_in_tx", _fail_envelope)
        with pytest.raises(SignalConflictError):
            svc.decide_recommendation(
                pid,
                plan_rec.recommendation_key,
                decision=RecommendationDecisionType.ACCEPTED,
                actor="lead",
                rationale="Rollback em falha de envelope",
            )

    assert repo.list_goal_plans(pid) == []
    assert len(repo.list_mission_envelopes(pid)) == 1
    assert repo.list_recommendation_decisions(pid) == []


def test_concurrent_accept_recommendation_creates_only_one_plan_and_one_decision(
    tmp_path: Path,
) -> None:
    repo, pid = _setup_repo(tmp_path)
    svc = OperationalSignalService(repo)
    env = _seed_envelope(repo, pid)

    repo.create_mission_execution(
        MissionExecutionRecord(
            id="exe_conc_1",
            project_id=pid,
            mission_id="msn_1",
            envelope_id=env.id,
            base_commit_sha="abc123",
            final_status=MissionEnvelopeStatus.INTERRUPTED,
            termination_state="termination_confirmed",
            scope_allowed=False,
            patch_discarded=True,
        )
    )

    plan_rec = next(
        r
        for r in svc.analyze_project(pid).recommendations
        if r.action_kind == RecommendationActionKind.CREATE_DRAFT_PLAN
    )

    barrier = threading.Barrier(2)

    def _worker(idx: int):
        barrier.wait(timeout=5.0)
        return svc.decide_recommendation(
            pid,
            plan_rec.recommendation_key,
            decision=RecommendationDecisionType.ACCEPTED,
            actor=f"lead_{idx}",
            rationale=f"Aceite concorrente {idx}",
        )

    successes = []
    conflicts = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        futs = [pool.submit(_worker, 1), pool.submit(_worker, 2)]
        for fut in futs:
            try:
                successes.append(fut.result(timeout=10.0))
            except SignalConflictError as exc:
                conflicts.append(exc)

    assert len(successes) == 1
    assert len(conflicts) == 1
    assert len(repo.list_goal_plans(pid)) == 1
    assert len(repo.list_mission_envelopes(pid)) == 2  # 1 do setup + 1 DRAFT do plano criado
    assert len(repo.list_recommendation_decisions(pid)) == 1
