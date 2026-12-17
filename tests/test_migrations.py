"""Testes de regressão para inicialização e migrações incrementais SQLite (v3 -> v8)."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from cockpit.repositories.database import Database


def test_fresh_database_initializes_at_v7_and_is_idempotent(tmp_path: Path) -> None:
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

    assert version == 16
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
        "skill_resource_authorizations",
        "skill_resource_revocations",
    } <= tables

    # Reabrir o banco já em v9 deve ser idempotente
    db_reopened = Database(db_file)
    with db_reopened.transaction() as conn:
        assert int(conn.execute("PRAGMA user_version;").fetchone()[0]) == 16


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

    # Abrir via Database deve rodar 004, 005, 006, 007, 008 e 009 até user_version = 9
    db = Database(db_file)
    with db.transaction() as conn:
        assert int(conn.execute("PRAGMA user_version;").fetchone()[0]) == 16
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


def test_migration_failure_rolls_back_atomically(tmp_path: Path) -> None:
    db_file = tmp_path / "rollback_mig.db"
    migs_dir = tmp_path / "migs"
    migs_dir.mkdir()

    raw = sqlite3.connect(db_file)
    raw.executescript(
        """
        CREATE TABLE items (id TEXT PRIMARY KEY, name TEXT NOT NULL);
        PRAGMA user_version = 1;
        """
    )
    raw.commit()
    raw.close()

    # Migração 002 válida + Migração 003 que altera schema e falha no meio
    (migs_dir / "002_valid.sql").write_text(
        """
        ALTER TABLE items ADD COLUMN tag TEXT DEFAULT '';
        PRAGMA user_version = 2;
        """,
        encoding="utf-8",
    )
    (migs_dir / "003_broken.sql").write_text(
        """
        CREATE TABLE partial_table (id TEXT PRIMARY KEY);
        ALTER TABLE items ADD COLUMN partial_col TEXT DEFAULT '';
        INSERT INTO non_existent_table VALUES (1);
        PRAGMA user_version = 3;
        """,
        encoding="utf-8",
    )

    with pytest.raises(sqlite3.Error):
        Database(db_file, migrations_dir=migs_dir)

    # Verifica que 002 foi preservada, mas TODA a 003 sofreu rollback (sem tabela/coluna parcial)
    check = sqlite3.connect(db_file)
    try:
        version = int(check.execute("PRAGMA user_version;").fetchone()[0])
        assert version == 2
        tables = {
            r[0] for r in check.execute("SELECT name FROM sqlite_master WHERE type = 'table';")
        }
        assert "partial_table" not in tables
        cols = {r[1] for r in check.execute("PRAGMA table_info(items);")}
        assert "tag" in cols
        assert "partial_col" not in cols
    finally:
        check.close()
