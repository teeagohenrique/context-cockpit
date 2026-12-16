"""Testes unitários e de persistência SQLite para Memória de Engenharia (Entrega 2B)."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from cockpit.domain.enums import (
    EngineeringMemoryType,
    EvidenceSourceType,
    MemoryReviewState,
    MemoryValidityStatus,
)
from cockpit.domain.models import Evidence, Project
from cockpit.repositories.database import Database
from cockpit.repositories.store import CockpitRepository
from cockpit.services.engineering_memory import (
    FACTUAL_MEMORY_TYPES,
    EngineeringMemoryService,
    MemoryIntegrityError,
    MemoryStateError,
    MemoryValidationError,
)
from cockpit.services.mission_envelope import MissionEnvelopeService


def _setup(tmp_path: Path) -> tuple[Database, CockpitRepository, EngineeringMemoryService, str, str]:
    db = Database(tmp_path / "cockpit.db")
    repo = CockpitRepository(db)
    project = repo.create_project(Project(name="MemoryProj", north_star="Retain lessons"))
    ev = repo.create_evidence(
        Evidence(
            project_id=project.id,
            source_type=EvidenceSourceType.TEST_RUN,
            locator="pytest::test_sample",
            notes="passed",
        )
    )
    return db, repo, EngineeringMemoryService(repo), project.id, ev.id


def test_record_memory_always_starts_candidate_and_unreviewed(tmp_path: Path) -> None:
    _, repo, svc, project_id, ev_id = _setup(tmp_path)
    entry = svc.record_memory(
        project_id=project_id,
        memory_type=EngineeringMemoryType.LESSON_LEARNED,
        title="Fechar handles antes de polling",
        summary="CloseHandle(hProcess) antes de QueryInformationJobObject.",
        origin_kind="mission_outcome",
        origin_ref="run_001",
        author="agent:analyst",
        context_text="Windows Job Object",
        cause_text="Handle aberto atrasa drenagem",
        fix_text="Fechar hThread/hProcess antes",
        applicability_scope=["src\\cockpit\\harness"],
        tags=["windows", "appcontainer"],
        evidence_ids=[ev_id],
    )
    assert entry.validity_status == MemoryValidityStatus.CANDIDATE
    assert entry.review_state == MemoryReviewState.UNREVIEWED
    assert entry.applicability_scope == ["src/cockpit/harness"]
    assert entry.verify_integrity() is True

    events = repo.list_engineering_memory_events(entry.id)
    assert len(events) == 1
    assert events[0].event_type == "recorded"
    assert events[0].to_validity == MemoryValidityStatus.CANDIDATE
    assert events[0].to_review == MemoryReviewState.UNREVIEWED


def test_review_memory_requires_human_and_separates_hypothesis_from_fact(tmp_path: Path) -> None:
    _, _, svc, project_id, _ = _setup(tmp_path)
    hyp = svc.record_memory(
        project_id=project_id,
        memory_type=EngineeringMemoryType.HYPOTHESIS,
        title="Possível gargalo de I/O",
        summary="SQLite WAL pode reduzir contenção.",
        origin_kind="human_note",
        origin_ref="note_1",
        author="human:thms",
    )

    with pytest.raises(MemoryValidationError):
        svc.review_memory(hyp.id, approved=True, reviewed_by="   ", review_rationale="ok")
    with pytest.raises(MemoryValidationError):
        svc.review_memory(hyp.id, approved=True, reviewed_by="human:thms", review_rationale=" ")

    approved_hyp = svc.review_memory(
        hyp.id,
        approved=True,
        reviewed_by="human:thms",
        review_rationale="Hipótese plausível para investigação.",
    )
    assert approved_hyp.validity_status == MemoryValidityStatus.ACTIVE
    assert approved_hyp.review_state == MemoryReviewState.APPROVED
    # Aprovação humana não transforma hipótese em fato comprovado
    assert approved_hyp.memory_type == EngineeringMemoryType.HYPOTHESIS

    # review_memory aceito apenas em CANDIDATE + UNREVIEWED
    with pytest.raises(MemoryStateError):
        svc.review_memory(
            hyp.id,
            approved=False,
            reviewed_by="human:thms",
            review_rationale="Re-revisão direta proibida",
        )


def test_transient_env_failure_cannot_be_activated_even_with_evidence(tmp_path: Path) -> None:
    _, _, svc, project_id, ev_id = _setup(tmp_path)
    entry = svc.record_memory(
        project_id=project_id,
        memory_type=EngineeringMemoryType.EXECUTION_FAILURE,
        title="Timeout de rede transitório",
        summary="Falha momentânea de DNS.",
        origin_kind="execution_failure",
        origin_ref="run_dns_1",
        author="harness",
        evidence_ids=[ev_id],
        transient_env_failure=True,
    )
    with pytest.raises(MemoryStateError):
        svc.review_memory(
            entry.id,
            approved=True,
            reviewed_by="human:thms",
            review_rationale="Tentativa de promover falha transitória",
        )

    rejected = svc.review_memory(
        entry.id,
        approved=False,
        reviewed_by="human:thms",
        review_rationale="Manter fora do conhecimento permanente",
    )
    assert rejected.validity_status == MemoryValidityStatus.RETIRED
    assert rejected.review_state == MemoryReviewState.REJECTED


@pytest.mark.parametrize("factual_type", sorted(FACTUAL_MEMORY_TYPES, key=lambda t: t.value))
def test_factual_memory_types_require_evidence_for_activation(
    tmp_path: Path, factual_type: EngineeringMemoryType
) -> None:
    _, _, svc, project_id, _ = _setup(tmp_path)
    entry = svc.record_memory(
        project_id=project_id,
        memory_type=factual_type,
        title="Sem evidência",
        summary="Resumo factual sem evidência.",
        origin_kind="verification",
        origin_ref="ver_1",
        author="agent",
        evidence_ids=[],
    )
    with pytest.raises(MemoryValidationError):
        svc.review_memory(
            entry.id,
            approved=True,
            reviewed_by="human:thms",
            review_rationale="Aprovar sem evidência",
        )


def test_cross_project_evidence_envelope_and_mission_mismatch_rejected(tmp_path: Path) -> None:
    _, repo, svc, project_id, ev_id = _setup(tmp_path)
    other_project = repo.create_project(Project(name="OtherProj", north_star="Isolate"))
    other_ev = repo.create_evidence(
        Evidence(
            project_id=other_project.id,
            source_type=EvidenceSourceType.TEST_RUN,
            locator="pytest::other",
            notes="ok",
        )
    )
    env_svc = MissionEnvelopeService(repo)
    env_p1 = env_svc.create_envelope(
        project_id=project_id,
        goal_id="g1",
        mission_id="msn_alpha",
        base_ref="HEAD",
        objective="Obj",
        acceptance_criteria=["ok"],
    )
    env_p2 = env_svc.create_envelope(
        project_id=other_project.id,
        goal_id="g2",
        mission_id="msn_beta",
        base_ref="HEAD",
        objective="Obj2",
        acceptance_criteria=["ok"],
    )

    # Evidência de outro projeto
    with pytest.raises(MemoryValidationError):
        svc.record_memory(
            project_id=project_id,
            memory_type=EngineeringMemoryType.VERIFIED_FACT,
            title="Cross ev",
            summary="Desc",
            origin_kind="verification",
            origin_ref="v1",
            author="human",
            evidence_ids=[other_ev.id],
        )

    # Envelope de outro projeto
    with pytest.raises(MemoryValidationError):
        svc.record_memory(
            project_id=project_id,
            memory_type=EngineeringMemoryType.VERIFIED_FACT,
            title="Cross env",
            summary="Desc",
            origin_kind="verification",
            origin_ref="v1",
            author="human",
            envelope_id=env_p2.id,
            evidence_ids=[ev_id],
        )

    # envelope_id e mission_id divergentes
    with pytest.raises(MemoryValidationError):
        svc.record_memory(
            project_id=project_id,
            memory_type=EngineeringMemoryType.VERIFIED_FACT,
            title="Mismatch mission",
            summary="Desc",
            origin_kind="verification",
            origin_ref="v1",
            author="human",
            mission_id="msn_outra",
            envelope_id=env_p1.id,
            evidence_ids=[ev_id],
        )


def test_scope_tags_and_secret_detection(tmp_path: Path) -> None:
    _, _, svc, project_id, _ = _setup(tmp_path)

    for bad_scope in ("../outside", r"C:\abs", "foo:ads", "src/\x00bad"):
        with pytest.raises(MemoryValidationError):
            svc.record_memory(
                project_id=project_id,
                memory_type=EngineeringMemoryType.RECOMMENDATION,
                title="Scope ruim",
                summary="Desc",
                origin_kind="human_note",
                origin_ref="n1",
                author="human",
                applicability_scope=[bad_scope],
            )

    with pytest.raises(ValueError):
        svc.record_memory(
            project_id=project_id,
            memory_type=EngineeringMemoryType.RECOMMENDATION,
            title="Tag NUL",
            summary="Desc",
            origin_kind="human_note",
            origin_ref="n1",
            author="human",
            tags=["ok", "bad\x00tag"],
        )

    with pytest.raises(MemoryValidationError):
        svc.record_memory(
            project_id=project_id,
            memory_type=EngineeringMemoryType.RECOMMENDATION,
            title="Segredo",
            summary="Usar token ghp_123456789012345678901234567890123456",
            origin_kind="human_note",
            origin_ref="n1",
            author="human",
        )


def test_supersede_atomic_stale_retire_append_only_and_hash_tamper(tmp_path: Path) -> None:
    db, repo, svc, project_id, ev_id = _setup(tmp_path)
    other_project = repo.create_project(Project(name="Other", north_star="X"))

    v1 = svc.record_memory(
        project_id=project_id,
        memory_type=EngineeringMemoryType.LESSON_LEARNED,
        title="Lição V1",
        summary="Resumo V1",
        origin_kind="mission_outcome",
        origin_ref="run_1",
        author="agent",
        applicability_scope=["src/cockpit/harness"],
        tags=["harness", "win32"],
        evidence_ids=[ev_id],
    )
    v1_active = svc.review_memory(
        v1.id,
        approved=True,
        reviewed_by="human:thms",
        review_rationale="Confirmado em smoke test",
    )
    assert v1_active.validity_status == MemoryValidityStatus.ACTIVE

    # Supersessão cross-project recusada
    with pytest.raises(MemoryValidationError):
        svc.supersede_memory(
            v1.id,
            project_id=other_project.id,
            actor="human",
            rationale="cross project",
        )

    # Supersessão atômica gera v2 em CANDIDATE + UNREVIEWED sem herdar aprovação
    v2 = svc.supersede_memory(
        v1.id,
        project_id=project_id,
        actor="human:thms",
        rationale="Refinamento de limites",
        summary="Resumo V2 refinado",
    )
    assert v2.version == 2
    assert v2.supersedes_memory_id == v1.id
    assert v2.validity_status == MemoryValidityStatus.CANDIDATE
    assert v2.review_state == MemoryReviewState.UNREVIEWED
    assert v2.reviewed_by is None

    v1_after = repo.get_engineering_memory(v1.id)
    assert v1_after is not None
    assert v1_after.validity_status == MemoryValidityStatus.SUPERSEDED

    # Não pode supersedir já SUPERSEDED
    with pytest.raises(MemoryStateError):
        svc.supersede_memory(v1.id, project_id=project_id, actor="human", rationale="de novo")

    # Aprova v2, marca STALE e depois RETIRED
    svc.review_memory(v2.id, approved=True, reviewed_by="human:thms", review_rationale="OK v2")
    stale_v2 = svc.mark_stale(v2.id, actor="human:thms", rationale="API mudou")
    assert stale_v2.validity_status == MemoryValidityStatus.STALE

    with pytest.raises(MemoryStateError):
        svc.mark_stale(v2.id, actor="human:thms", rationale="já stale")

    retired_v2 = svc.retire_memory(v2.id, actor="human:thms", rationale="Substituída por outra arquitetura")
    assert retired_v2.validity_status == MemoryValidityStatus.RETIRED

    # Ledger append-only protegido por triggers
    with db.transaction() as conn, pytest.raises(sqlite3.DatabaseError, match="append_only_violation"):
        conn.execute("UPDATE engineering_memory_events SET rationale = 'tamper'")
    with db.transaction() as conn, pytest.raises(sqlite3.DatabaseError, match="append_only_violation"):
        conn.execute("DELETE FROM engineering_memory_events")

    # Detecção de adulteração no SQLite
    v3 = svc.record_memory(
        project_id=project_id,
        memory_type=EngineeringMemoryType.RECOMMENDATION,
        title="Original",
        summary="Seguro",
        origin_kind="human_note",
        origin_ref="n_tamper",
        author="human",
    )
    with db.transaction() as conn:
        conn.execute(
            "UPDATE engineering_memory SET summary = 'Adulterado' WHERE id = ?",
            (v3.id,),
        )
    with pytest.raises(MemoryIntegrityError):
        svc.review_memory(v3.id, approved=True, reviewed_by="human", review_rationale="ok")


def test_query_memories_filters_and_excludes_historical_by_default(tmp_path: Path) -> None:
    _, repo, svc, project_id, ev_id = _setup(tmp_path)
    env_svc = MissionEnvelopeService(repo)
    env = env_svc.create_envelope(
        project_id=project_id,
        goal_id="g1",
        mission_id="msn_1",
        base_ref="HEAD",
        objective="Obj",
        acceptance_criteria=["ok"],
    )

    m_active = svc.record_memory(
        project_id=project_id,
        memory_type=EngineeringMemoryType.LESSON_LEARNED,
        title="Ativa",
        summary="Lição ativa",
        origin_kind="mission_outcome",
        origin_ref="r1",
        author="human",
        mission_id="msn_1",
        envelope_id=env.id,
        applicability_scope=["src/cockpit/harness"],
        tags=["Win32", "ACL"],
        evidence_ids=[ev_id],
    )
    svc.review_memory(m_active.id, approved=True, reviewed_by="human", review_rationale="ok")

    m_stale = svc.record_memory(
        project_id=project_id,
        memory_type=EngineeringMemoryType.LESSON_LEARNED,
        title="Obsoleta",
        summary="Lição obsoleta",
        origin_kind="mission_outcome",
        origin_ref="r2",
        author="human",
        applicability_scope=["src/cockpit/api"],
        tags=["Win32"],
        evidence_ids=[ev_id],
    )
    svc.review_memory(m_stale.id, approved=True, reviewed_by="human", review_rationale="ok")
    svc.mark_stale(m_stale.id, actor="human", rationale="obsoleta")

    # Por padrão exclui STALE/SUPERSEDED/RETIRED
    current = svc.query_memories(
        project_id,
        memory_type=EngineeringMemoryType.LESSON_LEARNED,
        tag="win32",
        scope_prefix="src/cockpit/harness/win_acl.py",
        envelope_id=env.id,
    )
    assert [m.id for m in current] == [m_active.id]

    # include_historical=True retorna também a obsoleta quando sem filtro de envelope/escopo restritivo
    all_win32 = svc.query_memories(project_id, tag="win32", include_historical=True)
    assert {m.id for m in all_win32} == {m_active.id, m_stale.id}


def test_migration_012_upgrades_from_user_version_11(tmp_path: Path) -> None:
    db_file = tmp_path / "v11.db"
    conn = sqlite3.connect(db_file)
    try:
        conn.executescript(
            """
            CREATE TABLE projects (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                north_star TEXT NOT NULL,
                description TEXT NOT NULL DEFAULT '',
                source_root TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE mission_envelopes (
                id TEXT PRIMARY KEY
            );
            PRAGMA user_version = 11;
            """
        )
        conn.commit()
    finally:
        conn.close()

    db = Database(db_file)
    with db.transaction() as check:
        assert int(check.execute("PRAGMA user_version;").fetchone()[0]) == 14
        tables = {
            r[0]
            for r in check.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
        }
        assert "engineering_memory" in tables
        assert "engineering_memory_events" in tables


def test_review_memory_revalidates_evidence_existence_and_project_atomically(
    tmp_path: Path,
) -> None:
    db, repo, svc, project_id, ev_id = _setup(tmp_path)
    other_project = repo.create_project(Project(name="Other", north_star="Isolate"))

    # 1. Evidência removida antes da aprovação
    mem_deleted_ev = svc.record_memory(
        project_id=project_id,
        memory_type=EngineeringMemoryType.VERIFIED_FACT,
        title="Fato com evidência removida",
        summary="Resumo",
        origin_kind="verification",
        origin_ref="v_del",
        author="agent",
        evidence_ids=[ev_id],
    )
    with db.transaction() as conn:
        conn.execute("DELETE FROM evidence WHERE id = ?", (ev_id,))

    with pytest.raises(MemoryValidationError):
        svc.review_memory(
            mem_deleted_ev.id,
            approved=True,
            reviewed_by="human:thms",
            review_rationale="Tentar aprovar sem evidência no banco",
        )
    reloaded = repo.get_engineering_memory(mem_deleted_ev.id)
    assert reloaded is not None
    assert reloaded.validity_status == MemoryValidityStatus.CANDIDATE
    assert reloaded.review_state == MemoryReviewState.UNREVIEWED
    assert len(repo.list_engineering_memory_events(mem_deleted_ev.id)) == 1

    # 2. Evidência pertencente a outro projeto no momento da revisão
    ev_other = repo.create_evidence(
        Evidence(
            project_id=project_id,
            source_type=EvidenceSourceType.TEST_RUN,
            locator="pytest::moved",
            notes="ok",
        )
    )
    mem_moved_ev = svc.record_memory(
        project_id=project_id,
        memory_type=EngineeringMemoryType.LESSON_LEARNED,
        title="Fato com evidência movida",
        summary="Resumo",
        origin_kind="verification",
        origin_ref="v_moved",
        author="agent",
        evidence_ids=[ev_other.id],
    )
    with db.transaction() as conn:
        conn.execute(
            "UPDATE evidence SET project_id = ? WHERE id = ?",
            (other_project.id, ev_other.id),
        )

    with pytest.raises(MemoryValidationError):
        svc.review_memory(
            mem_moved_ev.id,
            approved=True,
            reviewed_by="human:thms",
            review_rationale="Tentar aprovar evidência de outro projeto",
        )
    reloaded_moved = repo.get_engineering_memory(mem_moved_ev.id)
    assert reloaded_moved is not None
    assert reloaded_moved.validity_status == MemoryValidityStatus.CANDIDATE
    assert reloaded_moved.review_state == MemoryReviewState.UNREVIEWED
