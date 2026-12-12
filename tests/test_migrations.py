"""Testes de regressão para inicialização e migrações incrementais SQLite (v3 -> v4)."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from cockpit.repositories.database import Database


def test_fresh_database_initializes_at_v4_and_is_idempotent(tmp_path: Path) -> None:
    db_file = tmp_path / "fresh.db"
    db = Database(db_file)

    with db.transaction() as conn:
        version = int(conn.execute("PRAGMA user_version;").fetchone()[0])
        tables = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table';"
            ).fetchall()
        }

    assert version == 7
    assert {
        "projects",
        "stages",
        "context_items",
        "decisions",
        "evidence",
        "context_item_evidence",
        "context_relations",
        "skills",
        "project_skills",
        "packages",
        "package_items",
        "outcomes",
        "approval_idempotency",
        "discovered_candidates",
    } <= tables

    # Reabrir o banco já em v7 deve ser idempotente
    db_reopened = Database(db_file)
    with db_reopened.transaction() as conn:
        assert int(conn.execute("PRAGMA user_version;").fetchone()[0]) == 7


def test_migration_v3_to_v4_preserves_historical_outcomes_as_not_assessed(
    tmp_path: Path,
) -> None:
    db_file = tmp_path / "legacy_v3.db"

    # Cria um banco simulando o estado exato imediatamente anterior à Migration 004 (user_version = 3)
    raw = sqlite3.connect(db_file)
    raw.executescript(
        """
        CREATE TABLE projects (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL
        );
        CREATE TABLE context_items (
            id TEXT PRIMARY KEY,
            title TEXT NOT NULL
        );
        CREATE TABLE evidence (
            id TEXT PRIMARY KEY,
            project_id TEXT NOT NULL,
            source_type TEXT NOT NULL,
            locator TEXT NOT NULL
        );
        CREATE TABLE outcomes (
            id TEXT PRIMARY KEY,
            package_id TEXT NOT NULL,
            harness TEXT NOT NULL,
            result TEXT NOT NULL
        );
        CREATE TABLE decisions (
            id TEXT PRIMARY KEY,
            statement TEXT NOT NULL
        );
        INSERT INTO outcomes (id, package_id, harness, result)
        VALUES ('out_legacy_1', 'pkg_legacy_1', 'antigravity-ide', 'success');
        INSERT INTO decisions (id, statement)
        VALUES ('dec_legacy_1', 'Decisão histórica');
        PRAGMA user_version = 3;
        """
    )
    raw.commit()
    raw.close()

    # Abrir via Database deve rodar 004, 005, 006 e 007 até user_version = 7
    db = Database(db_file)
    with db.transaction() as conn:
        assert int(conn.execute("PRAGMA user_version;").fetchone()[0]) == 7
        row = conn.execute(
            "SELECT context_sufficiency, missing_context_categories FROM outcomes WHERE id = 'out_legacy_1';"
        ).fetchone()
        assert row is not None
        assert row["context_sufficiency"] == "not_assessed"
        assert row["missing_context_categories"] == "[]"

        dec_row = conn.execute(
            "SELECT revocation_rationale, revoked_at FROM decisions WHERE id = 'dec_legacy_1';"
        ).fetchone()
        assert dec_row is not None
        assert dec_row["revocation_rationale"] is None
        assert dec_row["revoked_at"] is None
