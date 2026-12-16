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
    v1 = svc.create_envelope(
        project_id=project_id,
        goal_id="g1",
        base_ref="HEAD",
        objective="V1",
        allowed_write_paths=["src/v1.py"],
        acceptance_criteria=["c1"],
    )
    svc.validate_envelope(v1.id)
    svc.authorize_envelope(v1.id, authorized_by="policy:auto", authorization_ref="pol_1")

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
    svc.authorize_envelope(env.id, authorized_by="policy:auto", authorization_ref="pol_1")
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
    db, _, svc, project_id = _setup_service(tmp_path)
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
        svc.authorize_envelope(env.id, authorized_by="human", authorization_ref="dec_1")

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
        assert int(check.execute("PRAGMA user_version;").fetchone()[0]) == 11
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
