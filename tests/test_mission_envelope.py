"""Testes unitários e de persistência SQLite para MissionEnvelope (Entrega 2A)."""

from __future__ import annotations

import math
import sqlite3
from pathlib import Path

import pytest

from cockpit.domain.enums import MissionEnvelopeStatus
from cockpit.domain.models import CommandSpec, Decision, MissionEnvelope, Project
from cockpit.repositories.database import Database
from cockpit.repositories.store import CockpitRepository
from cockpit.services.mission_envelope import (
    EnvelopeIntegrityError,
    EnvelopeStateError,
    EnvelopeValidationError,
    MissionEnvelopeService,
    normalize_workspace_relpath,
    paths_overlap,
)


def _setup_service(tmp_path: Path) -> tuple[Database, CockpitRepository, MissionEnvelopeService, str]:
    db = Database(tmp_path / "cockpit.db")
    repo = CockpitRepository(db)
    project = repo.create_project(
        Project(name="CockpitTest", north_star="Governed execution")
    )
    return db, repo, MissionEnvelopeService(repo), project.id


def test_create_envelope_always_starts_in_draft_and_records_transition(tmp_path: Path) -> None:
    _, repo, svc, project_id = _setup_service(tmp_path)
    env = svc.create_envelope(
        project_id=project_id,
        goal_id="goal_1",
        base_ref="HEAD",
        objective="Implementar parser seguro",
        allowed_read_paths=["src/cockpit"],
        allowed_write_paths=["src/cockpit/parser.py"],
        acceptance_criteria=["pytest -q passa"],
    )
    assert env.status == MissionEnvelopeStatus.DRAFT
    assert env.envelope_version == 1
    assert env.authorized_by is None
    assert env.authorization_ref is None
    assert env.verify_integrity() is True

    transitions = repo.list_mission_envelope_transitions(env.id)
    assert len(transitions) == 1
    assert transitions[0].from_status is None
    assert transitions[0].to_status == MissionEnvelopeStatus.DRAFT


def test_model_forbids_simulated_authorized_without_traceable_actor() -> None:
    with pytest.raises(ValueError):
        MissionEnvelope(
            goal_id="goal_1",
            project_id="prj_1",
            base_ref="HEAD",
            objective="Test",
            status=MissionEnvelopeStatus.AUTHORIZED,
        )


def test_validate_envelope_transitions_to_validated_without_authorizing(tmp_path: Path) -> None:
    _, _, svc, project_id = _setup_service(tmp_path)
    env = svc.create_envelope(
        project_id=project_id,
        goal_id="goal_1",
        base_ref="abc123",
        objective="Validar sem autorizar",
        allowed_write_paths=["src\\cockpit\\mod.py"],
        acceptance_criteria=["Cobertura >= 90%"],
    )
    validated = svc.validate_envelope(env.id)
    assert validated.status == MissionEnvelopeStatus.VALIDATED
    assert validated.authorized_by is None
    assert validated.authorized_at is None
    assert validated.allowed_write_paths == ["src/cockpit/mod.py"]


@pytest.mark.parametrize(
    "bad_path",
    [
        "",
        "   ",
        "../outside.py",
        "src/../../etc/passwd",
        r"C:\Windows\System32\cmd.exe",
        "C:relative.py",
        r"\\server\share\file.py",
        "/etc/passwd",
        "src/\x00evil.py",
        "foo:ads",
        "dir/file.txt:Zone.Identifier",
    ],
)
def test_path_normalizer_rejects_escapes_and_non_relative_paths(bad_path: str) -> None:
    with pytest.raises(EnvelopeValidationError):
        normalize_workspace_relpath(bad_path)


def test_validate_rejects_write_forbidden_overlap_git_write_and_empty_criteria(
    tmp_path: Path,
) -> None:
    _, _, svc, project_id = _setup_service(tmp_path)

    # .git em allowed_write_paths bloqueado
    with pytest.raises(EnvelopeValidationError):
        svc.create_envelope(
            project_id=project_id,
            goal_id="g1",
            base_ref="HEAD",
            objective="Tocar .git",
            allowed_write_paths=[".git/hooks"],
            acceptance_criteria=["ok"],
        )

    # Sobreposição hierárquica case-insensitive allowed_write_paths x forbidden_paths
    assert paths_overlap("SRC/Cockpit/Api", "src/cockpit") is True
    assert paths_overlap("src/cockpit", "src/cockpit2") is False

    env_conflict = svc.create_envelope(
        project_id=project_id,
        goal_id="g1",
        base_ref="HEAD",
        objective="Conflito",
        allowed_write_paths=["SRC/Cockpit/API/app.py"],
        forbidden_paths=["src/cockpit"],
        acceptance_criteria=["ok"],
    )
    with pytest.raises(EnvelopeValidationError):
        svc.validate_envelope(env_conflict.id)

    # acceptance_criteria vazio recusado na validação
    env_no_criteria = svc.create_envelope(
        project_id=project_id,
        goal_id="g1",
        base_ref="HEAD",
        objective="Sem critério",
        allowed_write_paths=["src/cockpit/x.py"],
        acceptance_criteria=[],
    )
    with pytest.raises(EnvelopeValidationError):
        svc.validate_envelope(env_no_criteria.id)


def test_command_spec_rejects_nul_and_non_finite_timeout() -> None:
    with pytest.raises(ValueError):
        CommandSpec(executable="python\x00.exe")
    with pytest.raises(ValueError):
        CommandSpec(executable="python.exe", argv=["-c", "a\x00b"])
    with pytest.raises(ValueError):
        CommandSpec(executable="python.exe", timeout_seconds=math.inf)
    with pytest.raises(ValueError):
        CommandSpec(executable="python.exe", timeout_seconds=math.nan)


def test_authorize_requires_validated_and_traceable_decision_and_enforces_immutability(
    tmp_path: Path,
) -> None:
    _, repo, svc, project_id = _setup_service(tmp_path)
    dec = repo.create_decision(
        Decision(
            id="dec_123",
            project_id=project_id,
            statement="Autorizar missão",
            rationale="Escopo validado",
        )
    )
    env = svc.create_envelope(
        project_id=project_id,
        goal_id="g1",
        base_ref="HEAD",
        objective="Fluxo completo",
        allowed_write_paths=["src/a.py"],
        acceptance_criteria=["passa"],
    )

    # Não pode autorizar direto de DRAFT
    with pytest.raises(EnvelopeStateError):
        svc.authorize_envelope(env.id, authorized_by="human", authorization_ref="dec_1")

    svc.validate_envelope(env.id)

    # Mutação direta bloqueada a partir de VALIDATED
    with pytest.raises(EnvelopeStateError):
        svc.update_draft(env.id, objective="Alterar silenciosamente")

    # Autorização sem ator/referência recusada
    with pytest.raises(EnvelopeValidationError):
        svc.authorize_envelope(env.id, authorized_by="   ", authorization_ref="dec_1")
    with pytest.raises(EnvelopeValidationError):
        svc.authorize_envelope(env.id, authorized_by="human", authorization_ref="  ")

    auth = svc.authorize_envelope(
        env.id, authorized_by="human:thms", authorization_ref=dec.id
    )
    assert auth.status == MissionEnvelopeStatus.AUTHORIZED
    assert auth.authorized_by == "human:thms"
    assert auth.authorization_ref == dec.id

    # Mutação direta bloqueada após AUTHORIZED
    with pytest.raises(EnvelopeStateError):
        svc.update_draft(env.id, allowed_write_paths=["src/b.py"])


def test_replan_atomic_supersession_and_version_increment(tmp_path: Path) -> None:
    _, repo, svc, project_id = _setup_service(tmp_path)
    dec = repo.create_decision(
        Decision(
            project_id=project_id,
            statement="Autorizar V1",
            rationale="Escopo validado",
        )
    )
    v1 = svc.create_envelope(
        project_id=project_id,
        goal_id="g1",
        base_ref="HEAD",
        objective="V1",
        allowed_write_paths=["src/v1.py"],
        acceptance_criteria=["c1"],
    )
    svc.validate_envelope(v1.id)
    svc.authorize_envelope(v1.id, authorized_by="policy:auto", authorization_ref=dec.id)

    with pytest.raises(EnvelopeValidationError):
        svc.replan_envelope(v1.id, actor="planner", replan_rationale="   ")

    v2 = svc.replan_envelope(
        v1.id,
        actor="planner",
        replan_rationale="Escopo ampliado após verificação",
        prior_verification_ref="ver_99",
        allowed_write_paths=["src/v1.py", "src/v2.py"],
    )
    assert v2.envelope_version == 2
    assert v2.mission_id == v1.mission_id
    assert v2.supersedes_envelope_id == v1.id
    assert v2.status == MissionEnvelopeStatus.DRAFT
    assert v2.replan_rationale == "Escopo ampliado após verificação"

    v1_reloaded = repo.get_mission_envelope(v1.id)
    assert v1_reloaded is not None
    assert v1_reloaded.status == MissionEnvelopeStatus.SUPERSEDED

    # Replanejar de SUPERSEDED falha
    with pytest.raises(EnvelopeStateError):
        svc.replan_envelope(v1.id, actor="planner", replan_rationale="repetir")


def test_transition_matrix_terminal_states_and_append_only_ledger(tmp_path: Path) -> None:
    db, repo, svc, project_id = _setup_service(tmp_path)
    dec = repo.create_decision(
        Decision(
            project_id=project_id,
            statement="Autorizar transições",
            rationale="Escopo validado",
        )
    )
    env = svc.create_envelope(
        project_id=project_id,
        goal_id="g1",
        base_ref="HEAD",
        objective="Transições",
        allowed_write_paths=["src/x.py"],
        acceptance_criteria=["ok"],
    )

    # DRAFT -> DISPATCHED recusado
    with pytest.raises(EnvelopeStateError):
        svc.transition_status(
            env.id, MissionEnvelopeStatus.DISPATCHED, actor="cockpit", reason="skip"
        )

    svc.validate_envelope(env.id)
    svc.authorize_envelope(env.id, authorized_by="policy:auto", authorization_ref=dec.id)
    svc.transition_status(
        env.id, MissionEnvelopeStatus.DISPATCHED, actor="cockpit", reason="dispatch"
    )

    # DISPATCHED -> SUPERSEDED direto recusado
    with pytest.raises(EnvelopeStateError):
        svc.transition_status(
            env.id, MissionEnvelopeStatus.SUPERSEDED, actor="cockpit", reason="bad"
        )

    done = svc.transition_status(
        env.id, MissionEnvelopeStatus.COMPLETED, actor="cockpit", reason="verified"
    )
    assert done.status == MissionEnvelopeStatus.COMPLETED

    # Estado terminal não transita
    with pytest.raises(EnvelopeStateError):
        svc.transition_status(
            env.id, MissionEnvelopeStatus.INTERRUPTED, actor="cockpit", reason="late"
        )

    # Ledger de transições é append-only (triggers bloqueiam UPDATE e DELETE)
    transitions = repo.list_mission_envelope_transitions(env.id)
    assert [t.to_status for t in transitions] == [
        MissionEnvelopeStatus.DRAFT,
        MissionEnvelopeStatus.VALIDATED,
        MissionEnvelopeStatus.AUTHORIZED,
        MissionEnvelopeStatus.DISPATCHED,
        MissionEnvelopeStatus.COMPLETED,
    ]
    with db.transaction() as conn, pytest.raises(sqlite3.DatabaseError, match="append_only_violation"):
        conn.execute("UPDATE mission_envelope_transitions SET reason = 'tamper'")
    with db.transaction() as conn, pytest.raises(sqlite3.DatabaseError, match="append_only_violation"):
        conn.execute("DELETE FROM mission_envelope_transitions")


def test_envelope_hash_detects_tampering_and_fk_enforced(tmp_path: Path) -> None:
    db, repo, svc, project_id = _setup_service(tmp_path)
    dec = repo.create_decision(
        Decision(
            project_id=project_id,
            statement="Autorizar integridade",
            rationale="Escopo validado",
        )
    )
    env = svc.create_envelope(
        project_id=project_id,
        goal_id="g1",
        base_ref="HEAD",
        objective="Original",
        allowed_write_paths=["src/x.py"],
        acceptance_criteria=["ok"],
    )
    svc.validate_envelope(env.id)
    assert svc.get_envelope_verified(env.id).id == env.id

    # Adulteração direta no SQLite deve ser detectada
    with db.transaction() as conn:
        conn.execute(
            "UPDATE mission_envelopes SET contract_json = replace(contract_json, 'Original', 'Tampered') WHERE id = ?",
            (env.id,),
        )
    with pytest.raises(EnvelopeIntegrityError):
        svc.get_envelope_verified(env.id)
    with pytest.raises(EnvelopeIntegrityError):
        svc.authorize_envelope(env.id, authorized_by="human", authorization_ref=dec.id)

    # FK para project_id inexistente
    with pytest.raises(sqlite3.IntegrityError):
        svc.create_envelope(
            project_id="prj_inexistente",
            goal_id="g1",
            base_ref="HEAD",
            objective="Orphan",
            allowed_write_paths=["src/x.py"],
            acceptance_criteria=["ok"],
        )


def test_migration_011_upgrades_from_user_version_10(tmp_path: Path) -> None:
    db_file = tmp_path / "v10.db"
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
            PRAGMA user_version = 10;
            """
        )
        conn.commit()
    finally:
        conn.close()

    db = Database(db_file)
    with db.transaction() as check:
        assert int(check.execute("PRAGMA user_version;").fetchone()[0]) == 23
        tables = {
            r[0]
            for r in check.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
        }
        assert "mission_envelopes" in tables
        assert "mission_envelope_transitions" in tables


@pytest.mark.parametrize(
    "bad_budget",
    [
        {"timeout": True},
        {"timeout": -1},
        {"timeout": -0.1},
        {"timeout": math.nan},
        {"timeout": math.inf},
        {"timeout": "10s"},
        {"": 1},
        {"a\x00b": 1},
    ],
)
def test_resource_budget_rejects_invalid_keys_and_values(
    bad_budget: dict[str, object],
) -> None:
    with pytest.raises(ValueError):
        MissionEnvelope(
            goal_id="g1",
            project_id="prj_1",
            base_ref="HEAD",
            objective="Test budget",
            resource_budget=bad_budget,
        )


def test_resource_budget_accepts_finite_non_negative_numbers() -> None:
    env = MissionEnvelope(
        goal_id="g1",
        project_id="prj_1",
        base_ref="HEAD",
        objective="Test budget",
        resource_budget={"max_seconds": 30, "cpu_quota": 1.5, "zero_ok": 0},
    )
    assert env.resource_budget["max_seconds"] == 30


def test_authorize_rejects_missing_or_cross_project_decision(tmp_path: Path) -> None:
    _, repo, svc, project_id = _setup_service(tmp_path)
    other_project = repo.create_project(Project(name="Other", north_star="Isolation"))
    other_dec = repo.create_decision(
        Decision(
            id="dec_other",
            project_id=other_project.id,
            statement="Outro projeto",
            rationale="Não pertence ao projeto alvo",
        )
    )

    env = svc.create_envelope(
        project_id=project_id,
        goal_id="g1",
        base_ref="HEAD",
        objective="Checar decisão",
        allowed_write_paths=["src/x.py"],
        acceptance_criteria=["ok"],
    )
    svc.validate_envelope(env.id)

    with pytest.raises(EnvelopeValidationError):
        svc.authorize_envelope(env.id, authorized_by="human", authorization_ref="dec_missing")

    with pytest.raises(EnvelopeValidationError):
        svc.authorize_envelope(env.id, authorized_by="human", authorization_ref=other_dec.id)


def test_authorize_enforces_typed_mandate_decisions_without_free_string_fallback(
    tmp_path: Path,
) -> None:
    from cockpit.domain.enums import LifecycleState
    from cockpit.services.mission_envelope import (
        MandateDecisionErrorCode,
        MandateDecisionValidationError,
    )

    _, repo, svc, project_id = _setup_service(tmp_path)
    other_project = repo.create_project(Project(name="Other2", north_star="Isolation"))
    dec_ok = repo.create_decision(
        Decision(project_id=project_id, statement="OK", rationale="R")
    )
    dec_in_review = repo.create_decision(
        Decision(
            project_id=project_id,
            statement="Em revisão",
            rationale="R",
            lifecycle_state=LifecycleState.IN_REVIEW,
        )
    )
    dec_revoked = repo.create_decision(
        Decision(
            project_id=project_id,
            statement="Revogada",
            rationale="R",
            lifecycle_state=LifecycleState.REVOKED,
            revoked_at="2026-12-21T00:00:00+00:00",
            revocation_rationale="Motivo",
        )
    )
    dec_superseded = repo.create_decision(
        Decision(
            project_id=project_id,
            statement="Substituída",
            rationale="R",
            lifecycle_state=LifecycleState.SUPERSEDED,
        )
    )
    dec_other = repo.create_decision(
        Decision(project_id=other_project.id, statement="Outro", rationale="R")
    )

    env = svc.create_envelope(
        project_id=project_id,
        goal_id="g1",
        base_ref="HEAD",
        objective="Checar fallback",
        allowed_write_paths=["src/x.py"],
        acceptance_criteria=["ok"],
    )
    svc.validate_envelope(env.id)

    for bad_ref, expected_code in (
        ("dec_missing", MandateDecisionErrorCode.NOT_FOUND),
        ("ref_missing", MandateDecisionErrorCode.NOT_FOUND),
        ("approved", MandateDecisionErrorCode.NOT_FOUND),
        ("pol_1", MandateDecisionErrorCode.NOT_FOUND),
        (dec_in_review.id, MandateDecisionErrorCode.NOT_APPROVED),
        (dec_revoked.id, MandateDecisionErrorCode.REVOKED),
        (dec_superseded.id, MandateDecisionErrorCode.SUPERSEDED),
        (dec_other.id, MandateDecisionErrorCode.PROJECT_MISMATCH),
    ):
        with pytest.raises(MandateDecisionValidationError) as exc_info:
            svc.authorize_envelope(env.id, authorized_by="human", authorization_ref=bad_ref)
        assert exc_info.value.code == expected_code

    # decision_ids inválidos (inexistente, outro projeto, não aprovada) também bloqueiam autorização
    for bad_dids, expected_code in (
        (["dec_missing"], MandateDecisionErrorCode.NOT_FOUND),
        ([dec_other.id], MandateDecisionErrorCode.PROJECT_MISMATCH),
        ([dec_in_review.id], MandateDecisionErrorCode.NOT_APPROVED),
        ([dec_revoked.id], MandateDecisionErrorCode.REVOKED),
        ([dec_superseded.id], MandateDecisionErrorCode.SUPERSEDED),
    ):
        env_bad = svc.create_envelope(
            project_id=project_id,
            goal_id="g1",
            base_ref="HEAD",
            objective="Bad decision_ids",
            decision_ids=bad_dids,
            allowed_write_paths=["src/x.py"],
            acceptance_criteria=["ok"],
        )
        svc.validate_envelope(env_bad.id)
        with pytest.raises(MandateDecisionValidationError) as exc_info:
            svc.authorize_envelope(env_bad.id, authorized_by="human", authorization_ref=dec_ok.id)
        assert exc_info.value.code == expected_code

    # decision_ids=[] continua válido com authorization_ref válida
    authed = svc.authorize_envelope(env.id, authorized_by="human", authorization_ref=dec_ok.id)
    assert authed.status == MissionEnvelopeStatus.AUTHORIZED


def test_authorize_rejects_approved_decision_with_revocation_or_supersession_metadata_and_storage_fail_closed(
    tmp_path: Path,
) -> None:
    from cockpit.domain.enums import LifecycleState
    from cockpit.services.mission_envelope import (
        MandateDecisionErrorCode,
        MandateDecisionValidationError,
    )

    db, repo, svc, project_id = _setup_service(tmp_path)
    dec_rev_at = repo.create_decision(
        Decision(
            project_id=project_id,
            statement="APPROVED com revoked_at",
            rationale="R",
        )
    )
    dec_rev_rat = repo.create_decision(
        Decision(
            project_id=project_id,
            statement="APPROVED com revocation_rationale",
            rationale="R",
        )
    )
    with db.transaction() as conn:
        conn.execute(
            "UPDATE decisions SET revoked_at = ? WHERE id = ?",
            ("2026-12-21T00:00:00+00:00", dec_rev_at.id),
        )
        conn.execute(
            "UPDATE decisions SET revocation_rationale = ? WHERE id = ?",
            ("Revogada silenciosamente", dec_rev_rat.id),
        )
    dec_old = repo.create_decision(
        Decision(project_id=project_id, statement="Antiga", rationale="R")
    )
    dec_successor = repo.create_decision(
        Decision(
            project_id=project_id,
            statement="Sucessora",
            rationale="R",
            supersedes_id=dec_old.id,
        )
    )

    env1 = svc.create_envelope(
        project_id=project_id,
        goal_id="g1",
        base_ref="HEAD",
        objective="Metadados",
        allowed_write_paths=["src/x.py"],
        acceptance_criteria=["ok"],
    )
    svc.validate_envelope(env1.id)

    for bad_dec, expected_code in (
        (dec_rev_at.id, MandateDecisionErrorCode.REVOKED),
        (dec_rev_rat.id, MandateDecisionErrorCode.REVOKED),
        (dec_old.id, MandateDecisionErrorCode.SUPERSEDED),
    ):
        with pytest.raises(MandateDecisionValidationError) as exc_info:
            svc.authorize_envelope(env1.id, authorized_by="human", authorization_ref=bad_dec)
        assert exc_info.value.code == expected_code

    # Falha operacional de armazenamento durante autorização propaga fail-closed sem autorizar
    orig_get_decision = repo.get_decision

    def _failing_get_decision(*args, **kwargs):
        raise sqlite3.OperationalError("simulated auth storage error")

    repo.get_decision = _failing_get_decision  # type: ignore[method-assign]
    try:
        with pytest.raises(sqlite3.OperationalError, match="simulated auth storage error"):
            svc.authorize_envelope(env1.id, authorized_by="human", authorization_ref=dec_successor.id)
    finally:
        repo.get_decision = orig_get_decision  # type: ignore[method-assign]

    still_validated = repo.get_mission_envelope(env1.id)
    assert still_validated is not None
    assert still_validated.status == MissionEnvelopeStatus.VALIDATED

    # Decisão sucessora (supersedes_id apontando para antiga, sem sucessora própria) continua válida
    authed = svc.authorize_envelope(
        env1.id, authorized_by="human", authorization_ref=dec_successor.id
    )
    assert authed.status == MissionEnvelopeStatus.AUTHORIZED

    # Sucessora em IN_REVIEW ou REVOKED apontando para dec_active NÃO a marca como SUPERSEDED
    dec_active = repo.create_decision(
        Decision(project_id=project_id, statement="Ativa", rationale="R")
    )
    repo.create_decision(
        Decision(
            project_id=project_id,
            statement="Rascunho de substituição",
            rationale="R",
            lifecycle_state=LifecycleState.IN_REVIEW,
            supersedes_id=dec_active.id,
        )
    )
    repo.create_decision(
        Decision(
            project_id=project_id,
            statement="Substituição revogada",
            rationale="R",
            lifecycle_state=LifecycleState.REVOKED,
            supersedes_id=dec_active.id,
        )
    )
    env2 = svc.create_envelope(
        project_id=project_id,
        goal_id="g2",
        base_ref="HEAD",
        objective="Não invalidar por sucessora em IN_REVIEW/REVOKED",
        allowed_write_paths=["src/x.py"],
        acceptance_criteria=["ok"],
    )
    svc.validate_envelope(env2.id)
    authed2 = svc.authorize_envelope(
        env2.id, authorized_by="human", authorization_ref=dec_active.id
    )
    assert authed2.status == MissionEnvelopeStatus.AUTHORIZED


def test_supersedes_chain_revoked_successor_self_ref_and_cross_project(tmp_path: Path) -> None:
    from cockpit.services.mission_envelope import (
        MandateDecisionErrorCode,
        MandateDecisionValidationError,
    )

    db, repo, svc, project_id = _setup_service(tmp_path)
    other_project = repo.create_project(Project(name="OtherSup", north_star="Isolation"))

    # C. Cadeia de sucessão dec_1 -> dec_2 -> dec_3
    dec_1 = repo.create_decision(
        Decision(project_id=project_id, statement="D1", rationale="R")
    )
    dec_2 = repo.create_decision(
        Decision(
            project_id=project_id,
            statement="D2",
            rationale="R",
            supersedes_id=dec_1.id,
        )
    )
    dec_3 = repo.create_decision(
        Decision(
            project_id=project_id,
            statement="D3",
            rationale="R",
            supersedes_id=dec_2.id,
        )
    )
    # Mesmo se dec_2 já estiver marcada como SUPERSEDED, dec_1 continua substituída
    with db.transaction() as conn:
        conn.execute(
            "UPDATE decisions SET lifecycle_state = 'superseded' WHERE id = ?",
            (dec_2.id,),
        )

    env_chain = svc.create_envelope(
        project_id=project_id,
        goal_id="g_chain",
        base_ref="HEAD",
        objective="Testar cadeia de sucessão",
        allowed_write_paths=["src/x.py"],
        acceptance_criteria=["ok"],
    )
    svc.validate_envelope(env_chain.id)

    for superseded_id in (dec_1.id, dec_2.id):
        with pytest.raises(MandateDecisionValidationError) as exc_info:
            svc.authorize_envelope(
                env_chain.id, authorized_by="human", authorization_ref=superseded_id
            )
        assert exc_info.value.code == MandateDecisionErrorCode.SUPERSEDED

    authed_chain = svc.authorize_envelope(
        env_chain.id, authorized_by="human", authorization_ref=dec_3.id
    )
    assert authed_chain.status == MissionEnvelopeStatus.AUTHORIZED

    # D. Sucessora APPROVED com metadados de revogação (revoked_at ou revocation_rationale)
    dec_base_1 = repo.create_decision(
        Decision(project_id=project_id, statement="Base 1", rationale="R")
    )
    dec_sup_rev_at = repo.create_decision(
        Decision(
            project_id=project_id,
            statement="Sucessora com revoked_at",
            rationale="R",
            supersedes_id=dec_base_1.id,
        )
    )
    dec_base_2 = repo.create_decision(
        Decision(project_id=project_id, statement="Base 2", rationale="R")
    )
    dec_sup_rev_rat = repo.create_decision(
        Decision(
            project_id=project_id,
            statement="Sucessora com revocation_rationale",
            rationale="R",
            supersedes_id=dec_base_2.id,
        )
    )
    with db.transaction() as conn:
        conn.execute(
            "UPDATE decisions SET revoked_at = ? WHERE id = ?",
            ("2026-12-21T00:00:00+00:00", dec_sup_rev_at.id),
        )
        conn.execute(
            "UPDATE decisions SET revocation_rationale = ? WHERE id = ?",
            ("Revogada com lifecycle APPROVED", dec_sup_rev_rat.id),
        )

    for base_dec, bad_sup in (
        (dec_base_1.id, dec_sup_rev_at.id),
        (dec_base_2.id, dec_sup_rev_rat.id),
    ):
        env_d = svc.create_envelope(
            project_id=project_id,
            goal_id="g_rev_sup",
            base_ref="HEAD",
            objective="Sucessora com metadados de revogação",
            allowed_write_paths=["src/x.py"],
            acceptance_criteria=["ok"],
        )
        svc.validate_envelope(env_d.id)
        with pytest.raises(MandateDecisionValidationError) as exc_info:
            svc.authorize_envelope(env_d.id, authorized_by="human", authorization_ref=bad_sup)
        assert exc_info.value.code == MandateDecisionErrorCode.REVOKED

        authed_base = svc.authorize_envelope(
            env_d.id, authorized_by="human", authorization_ref=base_dec
        )
        assert authed_base.status == MissionEnvelopeStatus.AUTHORIZED

    # E1. Autorreferência em supersedes_id é rejeitada com INVALID_REF e preserva status VALIDATED
    dec_self = repo.create_decision(
        Decision(project_id=project_id, statement="Autorreferente", rationale="R")
    )
    with db.transaction() as conn:
        conn.execute(
            "UPDATE decisions SET supersedes_id = ? WHERE id = ?",
            (dec_self.id, dec_self.id),
        )
    env_self = svc.create_envelope(
        project_id=project_id,
        goal_id="g_self",
        base_ref="HEAD",
        objective="Autorreferência",
        allowed_write_paths=["src/x.py"],
        acceptance_criteria=["ok"],
    )
    svc.validate_envelope(env_self.id)
    with pytest.raises(MandateDecisionValidationError) as exc_self:
        svc.authorize_envelope(
            env_self.id, authorized_by="human", authorization_ref=dec_self.id
        )
    assert exc_self.value.code == MandateDecisionErrorCode.INVALID_REF
    env_self_after = repo.get_mission_envelope(env_self.id)
    assert env_self_after is not None
    assert env_self_after.status == MissionEnvelopeStatus.VALIDATED

    # E2. Sucessora pertencente a outro projeto não invalida decisão local nem autoriza cruzado
    dec_local = repo.create_decision(
        Decision(project_id=project_id, statement="Local", rationale="R")
    )
    dec_foreign_sup = repo.create_decision(
        Decision(
            project_id=other_project.id,
            statement="Sucessora estrangeira",
            rationale="R",
            supersedes_id=dec_local.id,
        )
    )
    env_cross = svc.create_envelope(
        project_id=project_id,
        goal_id="g_cross",
        base_ref="HEAD",
        objective="Isolamento entre projetos",
        allowed_write_paths=["src/x.py"],
        acceptance_criteria=["ok"],
    )
    svc.validate_envelope(env_cross.id)
    with pytest.raises(MandateDecisionValidationError) as exc_info:
        svc.authorize_envelope(
            env_cross.id, authorized_by="human", authorization_ref=dec_foreign_sup.id
        )
    assert exc_info.value.code == MandateDecisionErrorCode.PROJECT_MISMATCH
    assert (
        svc.authorize_envelope(
            env_cross.id, authorized_by="human", authorization_ref=dec_local.id
        ).status
        == MissionEnvelopeStatus.AUTHORIZED
    )


@pytest.mark.parametrize(
    "bad_glob",
    ["src/*.py", "src/?.py", "src/[a-z].py"],
)
def test_m1_rejects_globs_in_literal_mandate_paths(tmp_path: Path, bad_glob: str) -> None:
    """M1: rejeita globs (*, ?, [) em allowed_read_paths, allowed_write_paths, forbidden_paths e cwd_rel."""
    db = Database(tmp_path / "m1.db")
    repo = CockpitRepository(db)
    project = repo.create_project(Project(name="M1", north_star="Glob reject"))
    svc = MissionEnvelopeService(repo)

    with pytest.raises(EnvelopeValidationError, match="glob"):
        svc.create_envelope(
            project_id=project.id,
            goal_id="g_m1",
            base_ref="HEAD",
            objective="Glob em read",
            allowed_read_paths=[bad_glob],
            allowed_write_paths=["src/app.py"],
            acceptance_criteria=["ok"],
        )

    with pytest.raises(EnvelopeValidationError, match="glob"):
        svc.create_envelope(
            project_id=project.id,
            goal_id="g_m1",
            base_ref="HEAD",
            objective="Glob em write",
            allowed_write_paths=[bad_glob],
            acceptance_criteria=["ok"],
        )

    with pytest.raises(EnvelopeValidationError, match="glob"):
        svc.create_envelope(
            project_id=project.id,
            goal_id="g_m1",
            base_ref="HEAD",
            objective="Glob em forbidden",
            allowed_write_paths=["src/app.py"],
            forbidden_paths=[bad_glob],
            acceptance_criteria=["ok"],
        )

    with pytest.raises(EnvelopeValidationError, match="glob"):
        svc.create_envelope(
            project_id=project.id,
            goal_id="g_m1",
            base_ref="HEAD",
            objective="Glob em cwd_rel",
            allowed_write_paths=["src/app.py"],
            allowed_commands=[CommandSpec(executable="python.exe", argv=["-c", "pass"], cwd_rel=bad_glob)],
            acceptance_criteria=["ok"],
        )
