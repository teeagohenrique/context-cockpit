"""Testes unitários da Etapa 4B — Snapshots de Evolução e Comparação Determinística."""

from __future__ import annotations

import concurrent.futures
import sqlite3
import threading
from pathlib import Path

import pytest

from cockpit.domain.enums import (
    EngineeringMemoryType,
    GoalPlanStatus,
    IntegrationStatus,
    LifecycleState,
    MemoryReviewState,
    MemoryValidityStatus,
    MissionEnvelopeStatus,
    PlanningVerdict,
    VerificationState,
)
from cockpit.domain.models import (
    Decision,
    EngineeringMemoryEntry,
    EngineeringMemoryEvent,
    GoalBudget,
    GoalPlan,
    MissionEnvelope,
    MissionEnvelopeTransition,
    MissionExecutionRecord,
    Project,
    WorkspaceIntegrationRecord,
)
from cockpit.repositories.database import Database
from cockpit.repositories.store import CockpitRepository
from cockpit.services.evolution_snapshots import (
    EvolutionSnapshotService,
    SnapshotIntegrityError,
    SnapshotNotFoundError,
    SnapshotScopeError,
    SnapshotValidationError,
)


def _setup_repo(tmp_path: Path) -> tuple[CockpitRepository, str]:
    db = Database(tmp_path / "snapshots.db")
    repo = CockpitRepository(db)
    project = Project(name="Projeto 4B", north_star="Evolução verificável")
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


def test_capture_deterministic_sequential_versions_and_no_raw_outputs(tmp_path: Path) -> None:
    repo, pid = _setup_repo(tmp_path)
    svc = EvolutionSnapshotService(repo)

    dec = Decision(
        project_id=pid,
        statement="Usar AppContainer sem capabilities",
        rationale="Segurança",
        lifecycle_state=LifecycleState.APPROVED,
        verification_state=VerificationState.VERIFIED,
    )
    repo.create_decision(dec)

    mem = EngineeringMemoryEntry(
        project_id=pid,
        memory_type=EngineeringMemoryType.VERIFIED_FACT,
        title="Fato 1",
        summary="Resumo 1",
        origin_kind="test",
        origin_ref="run_1",
        author="lead",
        validity_status=MemoryValidityStatus.ACTIVE,
        review_state=MemoryReviewState.APPROVED,
        reviewed_by="lead",
        review_rationale="validado",
    )
    repo.create_engineering_memory(mem, _mem_event(mem))

    plan = GoalPlan(
        project_id=pid,
        goal_id="goal_1",
        objective="Objetivo 1",
        planning_verdict=PlanningVerdict.VALID,
        status=GoalPlanStatus.PLANNED,
        budget=GoalBudget(max_missions_per_goal=3, missions_created_count=1),
    )
    with repo.db.transaction() as conn:
        conn.execute(
            """
            INSERT INTO goal_plans (
                id, project_id, goal_id, objective, planning_verdict, verdict_reason,
                max_missions_per_goal, max_total_retries_per_goal,
                missions_created_count, retries_used_count, status,
                created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, '', ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                plan.id,
                pid,
                plan.goal_id,
                plan.objective,
                plan.planning_verdict.value,
                plan.budget.max_missions_per_goal,
                plan.budget.max_total_retries_per_goal,
                plan.budget.missions_created_count,
                plan.budget.retries_used_count,
                plan.status.value,
                plan.created_at,
                plan.updated_at,
            ),
        )

    env = MissionEnvelope(
        project_id=pid,
        mission_id="msn_1",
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

    exe = MissionExecutionRecord(
        id="exe_1",
        project_id=pid,
        mission_id="msn_1",
        envelope_id=env.id,
        base_commit_sha="abc123",
        final_status=MissionEnvelopeStatus.COMPLETED,
        termination_state="termination_confirmed",
        scope_allowed=True,
        patch_discarded=False,
        stdout="RAW_STDOUT_SHOULD_NOT_BE_IN_SNAPSHOT",
        stderr="RAW_STDERR_SHOULD_NOT_BE_IN_SNAPSHOT",
        diff_text="RAW_DIFF_SHOULD_NOT_BE_IN_SNAPSHOT",
    )
    repo.create_mission_execution(exe)

    wi = WorkspaceIntegrationRecord(
        id="wi_1",
        project_id=pid,
        execution_id="exe_1",
        envelope_id=env.id,
        status=IntegrationStatus.APPLIED,
        patch_hash="sha256:patch1",
        expected_base_commit_sha="abc123",
        observed_head_sha="abc123",
        decided_by="lead",
        rationale="test_setup",
    )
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
                wi.id,
                pid,
                wi.execution_id,
                wi.envelope_id,
                wi.status.value,
                wi.patch_hash,
                wi.expected_base_commit_sha,
                wi.observed_head_sha,
                wi.decided_by,
                wi.rationale,
                wi.created_at,
                wi.updated_at,
            ),
        )

    s1 = svc.capture_snapshot(pid, actor="lead", label="Marco 1", notes="Inicial")
    s2 = svc.capture_snapshot(pid, actor="lead", label="Marco 2", notes="Repetido")

    assert s1.version == 1
    assert s2.version == 2
    assert s1.actor == "lead"
    assert s1.notes == "Inicial"
    assert s1.snapshot_hash.startswith("sha256:")
    assert s1.verify_integrity() is True
    assert svc.verify_snapshot(s1.id).id == s1.id

    assert s1.metrics["decisions_approved"] == 1
    assert s1.metrics["memories_active"] == 1
    assert s1.metrics["plans_total"] == 1
    assert s1.metrics["envelopes_authorized"] == 1
    assert s1.metrics["executions_completed"] == 1
    assert s1.metrics["integrations_applied"] == 1

    # Verifica presença de hashes históricos quando disponíveis
    assert s1.state["engineering_memories"][0]["content_hash"] == mem.content_hash or (
        mem.content_hash == "" and s1.state["engineering_memories"][0]["content_hash"] is None
    )
    assert s1.state["mission_envelopes"][0]["envelope_hash"] == (env.envelope_hash or None)
    assert s1.state["workspace_integrations"][0]["patch_hash"] == "sha256:patch1"

    # Nunca armazenar stdout, stderr ou diff_text bruto no state
    serialized = str(s1.state)
    assert "RAW_STDOUT_SHOULD_NOT_BE_IN_SNAPSHOT" not in serialized
    assert "RAW_STDERR_SHOULD_NOT_BE_IN_SNAPSHOT" not in serialized
    assert "RAW_DIFF_SHOULD_NOT_BE_IN_SNAPSHOT" not in serialized


def test_append_only_triggers_block_update_and_delete(tmp_path: Path) -> None:
    repo, pid = _setup_repo(tmp_path)
    svc = EvolutionSnapshotService(repo)
    snap = svc.capture_snapshot(pid, actor="lead", label="Imutavel")

    with repo.db.transaction() as conn:
        with pytest.raises(sqlite3.DatabaseError, match="append_only_violation"):
            conn.execute(
                "UPDATE evolution_snapshots SET label = 'Adulterado' WHERE id = ?",
                (snap.id,),
            )
        with pytest.raises(sqlite3.DatabaseError, match="append_only_violation"):
            conn.execute(
                "DELETE FROM evolution_snapshots WHERE id = ?",
                (snap.id,),
            )


def test_verify_snapshot_detects_tampering(tmp_path: Path) -> None:
    repo, pid = _setup_repo(tmp_path)
    svc = EvolutionSnapshotService(repo)
    snap = svc.capture_snapshot(pid, actor="lead", label="Original")

    # Simula adulteração direta via modelo/hash divergente
    tampered = snap.model_copy(update={"snapshot_hash": "sha256:deadbeef"})
    assert tampered.verify_integrity() is False

    # Verifica que verify_snapshot falha fechado quando o registro retornado tem hash adulterado
    original_get = repo.get_evolution_snapshot
    repo.get_evolution_snapshot = lambda _sid: tampered  # type: ignore[method-assign]
    try:
        with pytest.raises(SnapshotIntegrityError):
            svc.verify_snapshot(snap.id)
    finally:
        repo.get_evolution_snapshot = original_get  # type: ignore[method-assign]


def test_capture_rejects_secrets_in_actor_label_and_notes(tmp_path: Path) -> None:
    repo, pid = _setup_repo(tmp_path)
    svc = EvolutionSnapshotService(repo)
    secret_tok = "ghp_1234567890abcdefghijklmnopqrstuvwxyz1234"

    with pytest.raises(SnapshotValidationError) as exc_actor:
        svc.capture_snapshot(pid, actor=f"bot {secret_tok}", label="ok")
    assert secret_tok not in str(exc_actor.value)

    with pytest.raises(SnapshotValidationError) as exc_label:
        svc.capture_snapshot(pid, actor="lead", label=f"token={secret_tok}")
    assert secret_tok not in str(exc_label.value)

    with pytest.raises(SnapshotValidationError) as exc_notes:
        svc.capture_snapshot(pid, actor="lead", label="ok", notes=f"key={secret_tok}")
    assert secret_tok not in str(exc_notes.value)


def test_concurrent_captures_produce_distinct_sequential_versions(tmp_path: Path) -> None:
    repo, pid = _setup_repo(tmp_path)
    svc = EvolutionSnapshotService(repo)
    barrier = threading.Barrier(2)

    def _worker(idx: int):
        barrier.wait(timeout=5.0)
        return svc.capture_snapshot(pid, actor=f"actor_{idx}", label=f"concurrent_{idx}")

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(_worker, 1)
        f2 = pool.submit(_worker, 2)
        s1 = f1.result(timeout=10.0)
        s2 = f2.result(timeout=10.0)

    assert {s1.version, s2.version} == {1, 2}
    assert s1.id != s2.id
    assert svc.verify_snapshot(s1.id).version == s1.version
    assert svc.verify_snapshot(s2.id).version == s2.version


def test_compare_snapshots_detects_improvements_regressions_and_dimensions(tmp_path: Path) -> None:
    repo, pid = _setup_repo(tmp_path)
    svc = EvolutionSnapshotService(repo)

    dec_ok = Decision(
        project_id=pid,
        statement="Decisão A",
        rationale="R1",
        lifecycle_state=LifecycleState.CAPTURED,
    )
    dec_rev = Decision(
        project_id=pid,
        statement="Decisão B",
        rationale="R2",
        lifecycle_state=LifecycleState.APPROVED,
    )
    repo.create_decision(dec_ok)
    repo.create_decision(dec_rev)

    mem_stale = EngineeringMemoryEntry(
        project_id=pid,
        memory_type=EngineeringMemoryType.VERIFIED_FACT,
        title="Memória B",
        summary="Válida inicialmente",
        origin_kind="test",
        origin_ref="r1",
        author="lead",
        validity_status=MemoryValidityStatus.ACTIVE,
        review_state=MemoryReviewState.APPROVED,
        reviewed_by="lead",
        review_rationale="validado",
    )
    repo.create_engineering_memory(mem_stale, _mem_event(mem_stale))

    s1 = svc.capture_snapshot(pid, actor="lead", label="v1")

    # Evolução: dec_ok aprovada (+), dec_rev revogada (-), mem_stale marcada STALE (-), nova memória ativa (+)
    with repo.db.transaction() as conn:
        conn.execute(
            "UPDATE decisions SET lifecycle_state = ? WHERE id = ?",
            (LifecycleState.APPROVED.value, dec_ok.id),
        )
        conn.execute(
            "UPDATE decisions SET lifecycle_state = ? WHERE id = ?",
            (LifecycleState.REVOKED.value, dec_rev.id),
        )
        conn.execute(
            "UPDATE engineering_memory SET validity_status = ? WHERE id = ?",
            (MemoryValidityStatus.STALE.value, mem_stale.id),
        )

    mem_new = EngineeringMemoryEntry(
        project_id=pid,
        memory_type=EngineeringMemoryType.LESSON_LEARNED,
        title="Nova lição",
        summary="Ativa",
        origin_kind="execution",
        origin_ref="exe_2",
        author="lead",
        validity_status=MemoryValidityStatus.ACTIVE,
        review_state=MemoryReviewState.APPROVED,
        reviewed_by="lead",
        review_rationale="validado",
    )
    repo.create_engineering_memory(mem_new, _mem_event(mem_new))

    s2 = svc.capture_snapshot(pid, actor="lead", label="v2")
    comp = svc.compare_snapshots(pid, s1.id, s2.id)

    assert comp.from_version == 1
    assert comp.to_version == 2
    assert comp.summary_deltas["decisions_revoked"] == 1
    assert comp.summary_deltas["memories_stale_or_retired"] == 1

    assert mem_new.id in comp.dimensions["engineering_memories"]["added"]
    changed_dec_ids = [c["id"] for c in comp.dimensions["decisions"]["changed"]]
    assert dec_ok.id in changed_dec_ids
    assert dec_rev.id in changed_dec_ids

    assert any(dec_ok.id in item for item in comp.improvements)
    assert any(mem_new.id in item for item in comp.improvements)
    assert any(dec_rev.id in item for item in comp.regressions)
    assert any(mem_stale.id in item for item in comp.regressions)


def test_compare_snapshots_blocks_cross_project_and_same_id(tmp_path: Path) -> None:
    repo, pid1 = _setup_repo(tmp_path)
    p2 = Project(name="Outro Projeto", north_star="Isolamento")
    repo.create_project(p2)
    svc = EvolutionSnapshotService(repo)

    s1 = svc.capture_snapshot(pid1, actor="lead", label="P1 v1")
    s2 = svc.capture_snapshot(p2.id, actor="lead", label="P2 v1")

    with pytest.raises(SnapshotScopeError):
        svc.compare_snapshots(pid1, s1.id, s2.id)

    with pytest.raises(SnapshotValidationError):
        svc.compare_snapshots(pid1, s1.id, s1.id)

    with pytest.raises(SnapshotNotFoundError):
        svc.list_snapshots("prj_inexistente")
