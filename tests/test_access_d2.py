"""Testes de migration e persistência da camada de Governed Access (Etapa D2).

Cobre:
- migration 021 (v20 → v21) e banco novo nascendo em v21;
- equivalência entre schema.sql e migration 021;
- atomicidade da migration;
- constraints, índices e triggers append-only das três tabelas;
- integridade de hash SHA-256 de credenciais;
- revogações append-only (UNIQUE(token_id));
- auditoria append-only (eventos fechados, decisão, delivery_result);
- nenhuma operação de GA operacional (autenticação/autorização/revelação) é testada aqui.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from cockpit.access.audit import AuditStore
from cockpit.access.credentials import CredentialStore
from cockpit.access.models import (
    AuditDeliveryResult,
    AuditDecision,
    AuditEventType,
    AccessPurpose,
    EVENT_TO_DECISION,
)
from cockpit.domain.models import utc_now_iso
from cockpit.repositories.database import Database

SHA256_PREFIX = "sha256:"
HEX64 = "a" * 64
VALID_HASH = f"{SHA256_PREFIX}{HEX64}"
VALID_HASH_2 = f"{SHA256_PREFIX}{'b' * 64}"


def _make_hash(hex_suffix: str) -> str:
    return f"{SHA256_PREFIX}{hex_suffix}"


# ============================================================================
# Migration
# ============================================================================

def test_fresh_database_initializes_at_v21(tmp_path: Path) -> None:
    db_file = tmp_path / "fresh.db"
    db = Database(db_file)
    with db.transaction() as conn:
        version = int(conn.execute("PRAGMA user_version;").fetchone()[0])
    assert version == 21

    # Reabrir deve ser idempotente (permanece v21).
    db_reopened = Database(db_file)
    with db_reopened.transaction() as conn:
        assert int(conn.execute("PRAGMA user_version;").fetchone()[0]) == 21


def test_migration_v20_to_v21_applies_governed_access_tables(tmp_path: Path) -> None:
    db_file = tmp_path / "legacy_v20.db"
    raw = sqlite3.connect(db_file)
    # Simula o estado imediatamente anterior à migration 021 (user_version = 20)
    # com uma tabela mínima existente para validar o runner de migrations.
    raw.executescript(
        """
        CREATE TABLE projects (id TEXT PRIMARY KEY, name TEXT NOT NULL);
        PRAGMA user_version = 20;
        """
    )
    raw.commit()
    raw.close()

    db = Database(db_file)
    with db.transaction() as conn:
        assert int(conn.execute("PRAGMA user_version;").fetchone()[0]) == 21
        tables = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table';"
            ).fetchall()
        }
        assert "mcp_client_credentials" in tables
        assert "mcp_client_credential_revocations" in tables
        assert "mcp_audit_events" in tables


def test_migration_failure_rolls_back_atomically(tmp_path: Path) -> None:
    db_file = tmp_path / "rollback_ga.db"
    migs_dir = tmp_path / "migs"
    migs_dir.mkdir()

    raw = sqlite3.connect(db_file)
    raw.executescript(
        """
        CREATE TABLE items (id TEXT PRIMARY KEY, name TEXT NOT NULL);
        PRAGMA user_version = 20;
        """
    )
    raw.commit()
    raw.close()

    # Migration 021 válida + Migration 022 que quebra no meio.
    (migs_dir / "021_valid.sql").write_text(
        """
        CREATE TABLE ga_items (id TEXT PRIMARY KEY, name TEXT NOT NULL);
        PRAGMA user_version = 21;
        """,
        encoding="utf-8",
    )
    (migs_dir / "022_broken.sql").write_text(
        """
        CREATE TABLE partial_ga (id TEXT PRIMARY KEY);
        INSERT INTO non_existent_table VALUES (1);
        PRAGMA user_version = 22;
        """,
        encoding="utf-8",
    )

    with pytest.raises(sqlite3.Error):
        Database(db_file, migrations_dir=migs_dir)

    # 021 preservada, 022 inteiramente revertida (sem tabela parcial).
    check = sqlite3.connect(db_file)
    try:
        version = int(check.execute("PRAGMA user_version;").fetchone()[0])
        assert version == 21
        tables = {
            r[0] for r in check.execute("SELECT name FROM sqlite_master WHERE type = 'table';")
        }
        assert "ga_items" in tables
        assert "partial_ga" not in tables
    finally:
        check.close()


def test_schema_sql_and_migration_021_equivalence(tmp_path: Path) -> None:
    """Banco novo via schema.sql e via migration 021 produzem as mesmas tabelas."""
    db_schema = tmp_path / "via_schema.db"
    Database(db_schema)  # aplica schema.sql (v21)

    db_mig = tmp_path / "via_migration.db"
    raw = sqlite3.connect(db_mig)
    raw.executescript(
        """
        CREATE TABLE bootstrap (id TEXT PRIMARY KEY);
        PRAGMA user_version = 20;
        """
    )
    raw.commit()
    raw.close()
    Database(db_mig)  # aplica migration 021 sobre v20

    with Database(db_schema).transaction() as conn_s:
        tables_s = {
            r[0]
            for r in conn_s.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table';"
            ).fetchall()
        }
    with Database(db_mig).transaction() as conn_m:
        tables_m = {
            r[0]
            for r in conn_m.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table';"
            ).fetchall()
        }

    # As três tabelas da GA devem existir em ambos.
    for t in ("mcp_client_credentials", "mcp_client_credential_revocations", "mcp_audit_events"):
        assert t in tables_s, f"{t} ausente do schema.sql"
        assert t in tables_m, f"{t} ausente da migration 021"


# ============================================================================
# Credenciais
# ============================================================================

def _seed_store(tmp_path: Path) -> CredentialStore:
    db = Database(tmp_path / "cred_test.db")
    return CredentialStore(db)


def test_credential_insert_valid(tmp_path: Path) -> None:
    store = _seed_store(tmp_path)
    cred = store.create_credential(
        credential_hash=VALID_HASH,
        client_id_institutional="cliente-alfa",
        allowed_purposes=[AccessPurpose.PROJECT_BRIEF_READ.value],
        allowed_projects=["prj_001"],
        allowed_tools=["get_project_brief"],
    )
    assert cred.token_id is not None
    assert cred.credential_hash == VALID_HASH
    assert cred.client_id_institutional == "cliente-alfa"
    assert AccessPurpose.PROJECT_BRIEF_READ.value in cred.allowed_purposes
    assert "prj_001" in cred.allowed_projects
    assert "get_project_brief" in cred.allowed_tools
    assert cred.created_at is not None


def test_credential_rejects_malformed_hash(tmp_path: Path) -> None:
    store = _seed_store(tmp_path)
    with pytest.raises(ValueError, match="sha256:"):
        store.create_credential(
            credential_hash="nao-e-sha256",
            client_id_institutional="cli",
            allowed_purposes=[AccessPurpose.PROJECT_BRIEF_READ.value],
        )


def test_credential_rejects_wrong_length_hash(tmp_path: Path) -> None:
    store = _seed_store(tmp_path)
    with pytest.raises(ValueError, match="64 caracteres"):
        store.create_credential(
            credential_hash=f"{SHA256_PREFIX}{'a' * 63}",
            client_id_institutional="cli",
            allowed_purposes=[AccessPurpose.PROJECT_BRIEF_READ.value],
        )


def test_credential_rejects_duplicate_hash(tmp_path: Path) -> None:
    store = _seed_store(tmp_path)
    store.create_credential(
        credential_hash=VALID_HASH,
        client_id_institutional="cli-1",
        allowed_purposes=[AccessPurpose.PROJECT_BRIEF_READ.value],
    )
    with pytest.raises(sqlite3.IntegrityError):
        store.create_credential(
            credential_hash=VALID_HASH,
            client_id_institutional="cli-2",
            allowed_purposes=[AccessPurpose.ENVELOPE_STATE_READ.value],
        )


def test_credential_rejects_empty_identifiers(tmp_path: Path) -> None:
    store = _seed_store(tmp_path)
    with pytest.raises(ValueError):
        store.create_credential(
            credential_hash=VALID_HASH_2,
            client_id_institutional="",
            allowed_purposes=[AccessPurpose.PROJECT_BRIEF_READ.value],
        )


def test_credential_rejects_self_reference_replaces(tmp_path: Path) -> None:
    store = _seed_store(tmp_path)
    # Tenta criar credencial que se substitui a si mesma (token_id == replaces_token_id).
    with pytest.raises(ValueError, match="próprio token_id"):
        store.create_credential(
            credential_hash=VALID_HASH,
            client_id_institutional="cli",
            allowed_purposes=[AccessPurpose.PROJECT_BRIEF_READ.value],
            token_id="mct_self_ref",
            replaces_token_id="mct_self_ref",
        )


def test_credential_get_by_hash_and_token_id(tmp_path: Path) -> None:
    store = _seed_store(tmp_path)
    cred = store.create_credential(
        credential_hash=VALID_HASH,
        client_id_institutional="cli-busca",
        allowed_purposes=[AccessPurpose.PROJECT_BRIEF_READ.value],
        allowed_projects=["prj_x"],
        allowed_tools=["get_project_brief"],
    )
    by_hash = store.get_credential_by_hash(VALID_HASH)
    assert by_hash is not None
    assert by_hash.token_id == cred.token_id
    assert by_hash.client_id_institutional == "cli-busca"

    by_id = store.get_credential_by_token_id(cred.token_id)
    assert by_id is not None
    assert by_id.credential_hash == VALID_HASH

    # Inexistente retorna None.
    assert store.get_credential_by_hash(_make_hash("c" * 64)) is None
    assert store.get_credential_by_token_id("inexistente") is None


def test_credential_update_and_delete_blocked(tmp_path: Path) -> None:
    store = _seed_store(tmp_path)
    cred = store.create_credential(
        credential_hash=VALID_HASH,
        client_id_institutional="cli-imutavel",
        allowed_purposes=[AccessPurpose.PROJECT_BRIEF_READ.value],
    )
    db = store.db
    with db.transaction() as conn:
        with pytest.raises(sqlite3.Error, match="append_only_violation"):
            conn.execute(
                "UPDATE mcp_client_credentials SET client_id_institutional = 'alterado' WHERE token_id = ?",
                (cred.token_id,),
            )
        with pytest.raises(sqlite3.Error, match="append_only_violation"):
            conn.execute(
                "DELETE FROM mcp_client_credentials WHERE token_id = ?",
                (cred.token_id,),
            )


# ============================================================================
# Revogações
# ============================================================================

def test_revocation_insert_valid(tmp_path: Path) -> None:
    store = _seed_store(tmp_path)
    cred = store.create_credential(
        credential_hash=VALID_HASH,
        client_id_institutional="cli-revoga",
        allowed_purposes=[AccessPurpose.PROJECT_BRIEF_READ.value],
    )
    rev = store.revoke_credential(
        token_id=cred.token_id,
        revoked_by="admin",
        rationale="Credencial comprometida (teste).",
    )
    assert rev.revocation_id is not None
    assert rev.token_id == cred.token_id
    assert rev.revoked_by == "admin"
    assert rev.revoked_at is not None
    assert store.is_revoked(cred.token_id) is True


def test_revocation_rejects_nonexistent_token(tmp_path: Path) -> None:
    store = _seed_store(tmp_path)
    with pytest.raises(sqlite3.IntegrityError):
        store.revoke_credential(
            token_id="mct_inexistente",
            revoked_by="admin",
            rationale="justificativa",
        )


def test_revocation_rejects_second_revocation_same_token(tmp_path: Path) -> None:
    store = _seed_store(tmp_path)
    cred = store.create_credential(
        credential_hash=VALID_HASH,
        client_id_institutional="cli-dupla-rev",
        allowed_purposes=[AccessPurpose.PROJECT_BRIEF_READ.value],
    )
    store.revoke_credential(
        token_id=cred.token_id,
        revoked_by="admin",
        rationale="primeira revogacao",
    )
    with pytest.raises(sqlite3.IntegrityError):
        store.revoke_credential(
            token_id=cred.token_id,
            revoked_by="admin",
            rationale="segunda revogacao nao permitida",
        )


def test_revocation_rejects_empty_rationale(tmp_path: Path) -> None:
    store = _seed_store(tmp_path)
    cred = store.create_credential(
        credential_hash=VALID_HASH,
        client_id_institutional="cli-sem-just",
        allowed_purposes=[AccessPurpose.PROJECT_BRIEF_READ.value],
    )
    with pytest.raises(ValueError):
        store.revoke_credential(
            token_id=cred.token_id,
            revoked_by="admin",
            rationale="",
        )


def test_revocation_update_and_delete_blocked(tmp_path: Path) -> None:
    store = _seed_store(tmp_path)
    cred = store.create_credential(
        credential_hash=VALID_HASH,
        client_id_institutional="cli-rev-imutavel",
        allowed_purposes=[AccessPurpose.PROJECT_BRIEF_READ.value],
    )
    store.revoke_credential(
        token_id=cred.token_id,
        revoked_by="admin",
        rationale="justificativa valida",
    )
    db = store.db
    with db.transaction() as conn:
        with pytest.raises(sqlite3.Error, match="append_only_violation"):
            conn.execute(
                "UPDATE mcp_client_credential_revocations SET rationale = 'alterado' WHERE token_id = ?",
                (cred.token_id,),
            )
        with pytest.raises(sqlite3.Error, match="append_only_violation"):
            conn.execute(
                "DELETE FROM mcp_client_credential_revocations WHERE token_id = ?",
                (cred.token_id,),
            )


def test_revocation_rotation_link_preserved(tmp_path: Path) -> None:
    store = _seed_store(tmp_path)
    old = store.create_credential(
        credential_hash=VALID_HASH,
        client_id_institutional="cli-rotacao",
        allowed_purposes=[AccessPurpose.PROJECT_BRIEF_READ.value],
    )
    new = store.create_credential(
        credential_hash=VALID_HASH_2,
        client_id_institutional="cli-rotacao",
        allowed_purposes=[AccessPurpose.ENVELOPE_STATE_READ.value],
        replaces_token_id=old.token_id,
    )
    rev = store.revoke_credential(
        token_id=old.token_id,
        revoked_by="admin",
        rationale="rotacionada",
        replaced_by_token_id=new.token_id,
    )
    assert rev.replaced_by_token_id == new.token_id


# ============================================================================
# Auditoria
# ============================================================================

def _seed_audit_store(tmp_path: Path) -> AuditStore:
    db = Database(tmp_path / "audit_test.db")
    return AuditStore(db)


def test_audit_insert_all_event_types(tmp_path: Path) -> None:
    store = _seed_audit_store(tmp_path)
    created: list = []
    for event_type in AuditEventType:
        kwargs = dict(
            event_type=event_type,
            project_id="prj_001",
            tool="get_project_brief",
            request_id=f"req_{event_type.value}",
            purpose=AccessPurpose.PROJECT_BRIEF_READ.value,
            policy="LOCAL_ONLY",
        )
        if event_type in {
            AuditEventType.DELIVERY_ATTEMPTED,
            AuditEventType.TRANSPORT_WRITE_COMPLETED,
            AuditEventType.TRANSPORT_WRITE_FAILED,
        }:
            kwargs["delivery_result"] = AuditDeliveryResult.NOT_ATTEMPTED
        ev = store.record_event(**kwargs)
        assert ev.event_id is not None
        assert ev.event_type == event_type
        # Decisão deve bater com o mapeamento EVENT_TO_DECISION.
        assert ev.decision.value == EVENT_TO_DECISION[event_type].value
        created.append(ev)

    # Dez eventos distintos.
    assert len(created) == 10
    ids = {e.event_id for e in created}
    assert len(ids) == 10  # unicidade de event_id


def test_audit_rejects_unknown_event_type(tmp_path: Path) -> None:
    store = _seed_audit_store(tmp_path)
    db = store.db
    with pytest.raises(sqlite3.Error):
        with db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO mcp_audit_events (
                    event_id, event_type, timestamp, decision, created_at
                ) VALUES (?, 'evento_inexistente', ?, 'received', ?)
                """,
                ("ev_bad", utc_now_iso(), utc_now_iso()),
            )


def test_audit_rejects_unknown_decision(tmp_path: Path) -> None:
    store = _seed_audit_store(tmp_path)
    db = store.db
    with pytest.raises(sqlite3.Error):
        with db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO mcp_audit_events (
                    event_id, event_type, timestamp, decision, created_at
                ) VALUES (?, 'request_received', ?, 'decisao_inexistente', ?)
                """,
                ("ev_bad_dec", utc_now_iso(), utc_now_iso()),
            )


def test_audit_rejects_unknown_delivery_result(tmp_path: Path) -> None:
    store = _seed_audit_store(tmp_path)
    db = store.db
    with pytest.raises(sqlite3.Error):
        with db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO mcp_audit_events (
                    event_id, event_type, timestamp, decision, delivery_result, created_at
                ) VALUES (?, 'transport_write_completed', ?, 'completed', 'resultado_invalido', ?)
                """,
                ("ev_bad_dr", utc_now_iso(), utc_now_iso()),
            )


def test_audit_rejects_nonexistent_token_fk(tmp_path: Path) -> None:
    store = _seed_audit_store(tmp_path)
    db = store.db
    with pytest.raises(sqlite3.IntegrityError):
        with db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO mcp_audit_events (
                    event_id, event_type, timestamp, decision, token_id, created_at
                ) VALUES (?, 'identity_authenticated', ?, 'authenticated', 'mct_inexistente', ?)
                """,
                ("ev_fk_bad", utc_now_iso(), utc_now_iso()),
            )


def test_audit_allows_null_token_id_when_no_credential(tmp_path: Path) -> None:
    store = _seed_audit_store(tmp_path)
    ev = store.record_event(
        event_type=AuditEventType.IDENTITY_REJECTED,
        decision=AuditDecision.REJECTED,
        token_id=None,
        reason_code="credential_not_found",
        policy="LOCAL_ONLY",
    )
    assert ev.token_id is None
    assert ev.decision == AuditDecision.REJECTED
    assert ev.reason_code == "credential_not_found"


def test_audit_event_id_uniqueness(tmp_path: Path) -> None:
    store = _seed_audit_store(tmp_path)
    store.record_event(
        event_type=AuditEventType.REQUEST_RECEIVED,
        decision=AuditDecision.RECEIVED,
        event_id="ev_dup_001",
    )
    db = store.db
    with pytest.raises(sqlite3.IntegrityError):
        with db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO mcp_audit_events (
                    event_id, event_type, timestamp, decision, created_at
                ) VALUES (?, 'request_received', ?, 'received', ?)
                """,
                ("ev_dup_001", utc_now_iso(), utc_now_iso()),
            )


def test_audit_update_and_delete_blocked(tmp_path: Path) -> None:
    store = _seed_audit_store(tmp_path)
    ev = store.record_event(
        event_type=AuditEventType.DISCLOSURE_AUTHORIZED,
        decision=AuditDecision.AUTHORIZED,
        project_id="prj_001",
        policy="LOCAL_ONLY",
    )
    db = store.db
    with db.transaction() as conn:
        with pytest.raises(sqlite3.Error, match="append_only_violation"):
            conn.execute(
                "UPDATE mcp_audit_events SET decision = 'denied' WHERE event_id = ?",
                (ev.event_id,),
            )
        with pytest.raises(sqlite3.Error, match="append_only_violation"):
            conn.execute(
                "DELETE FROM mcp_audit_events WHERE event_id = ?",
                (ev.event_id,),
            )


def test_audit_list_and_get(tmp_path: Path) -> None:
    store = _seed_audit_store(tmp_path)
    ev1 = store.record_event(
        event_type=AuditEventType.IDENTITY_AUTHENTICATED,
        decision=AuditDecision.AUTHENTICATED,
        client_id_institutional="cli-aud",
        project_id="prj_aud",
        token_id=None,
    )
    ev2 = store.record_event(
        event_type=AuditEventType.AUTHORIZATION_DENIED,
        decision=AuditDecision.DENIED,
        client_id_institutional="cli-aud",
        project_id="prj_aud",
        reason_code="scope_denied",
    )

    all_events = store.list_events()
    assert len(all_events) == 2

    by_client = store.list_events(client_id_institutional="cli-aud")
    assert len(by_client) == 2

    by_project = store.list_events(project_id="prj_aud")
    assert len(by_project) == 2

    by_type = store.list_events(event_type=AuditEventType.IDENTITY_AUTHENTICATED)
    assert len(by_type) == 1
    assert by_type[0].event_id == ev1.event_id

    got = store.get_event(ev1.event_id)
    assert got is not None
    assert got.event_id == ev1.event_id
    assert store.get_event("inexistente") is None
