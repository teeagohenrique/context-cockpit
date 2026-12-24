"""Conexão, transações, inicialização e runner de migrações SQLite via PRAGMA user_version."""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

DEFAULT_SCHEMA_PATH = Path(__file__).resolve().parents[3] / "database" / "schema.sql"
DEFAULT_MIGRATIONS_DIR = Path(__file__).resolve().parents[3] / "database" / "migrations"
EXPECTED_USER_VERSION = 23
_MIGRATION_FILE_RE = re.compile(r"^(\d+)_.*\.sql$")


class Database:
    """Gerencia conexões SQLite locais com foreign keys, transações e migrações incrementais."""

    def __init__(
        self,
        db_path: str | Path,
        schema_path: Path | None = None,
        migrations_dir: Path | None = None,
    ) -> None:
        self.db_path = Path(db_path)
        self.schema_path = schema_path or DEFAULT_SCHEMA_PATH
        self.migrations_dir = migrations_dir or DEFAULT_MIGRATIONS_DIR
        self._ensure_initialized()

    def connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=10.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        conn.execute("PRAGMA busy_timeout = 5000;")
        return conn

    def _ensure_initialized(self) -> None:
        if str(self.db_path) != ":memory:":
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = self.connect()
        # isolation_level=None permite controle transacional explícito (BEGIN IMMEDIATE / COMMIT / ROLLBACK)
        # sem interferência do commit implícito de executescript().
        conn.isolation_level = None
        try:
            current_version = int(conn.execute("PRAGMA user_version;").fetchone()[0])
            if current_version == 0:
                schema_sql = self.schema_path.read_text(encoding="utf-8")
                self._run_atomic_script(conn, schema_sql)
                return

            if not self.migrations_dir.exists():
                return

            pending: list[tuple[int, Path]] = []
            for path in self.migrations_dir.iterdir():
                match = _MIGRATION_FILE_RE.match(path.name)
                if match:
                    ver = int(match.group(1))
                    if ver > current_version:
                        pending.append((ver, path))

            for ver, mig_path in sorted(pending, key=lambda pair: pair[0]):
                sql = mig_path.read_text(encoding="utf-8")
                if ver == 23 and mig_path.name == "023_mcp_mission_scoped_grants.sql":
                    cred_cols = {
                        r[1]
                        for r in conn.execute(
                            "PRAGMA table_info(mcp_client_credentials);"
                        ).fetchall()
                    }
                    audit_cols = {
                        r[1]
                        for r in conn.execute("PRAGMA table_info(mcp_audit_events);").fetchall()
                    }
                    if (
                        cred_cols
                        and audit_cols
                        and {"grant_scope", "mission_id", "envelope_id", "execution_id"} <= cred_cols
                        and {"mission_id", "envelope_id", "execution_id"} <= audit_cols
                    ):
                        sql = "PRAGMA user_version = 23;"
                if ver == 22 and mig_path.name == "022_primary_cleanup_status.sql":
                    me_cols = {
                        r[1]
                        for r in conn.execute("PRAGMA table_info(mission_executions);").fetchall()
                    }
                    if "primary_cleanup_status" in me_cols:
                        sql = "PRAGMA user_version = 22;"
                if ver == 20:
                    me_cols = {
                        r[1]
                        for r in conn.execute("PRAGMA table_info(mission_executions);").fetchall()
                    }
                    if "proposal_attempt_id" in me_cols:
                        sql = re.sub(
                            r"ALTER\s+TABLE\s+mission_executions\s+ADD\s+COLUMN\s+proposal_attempt_id\b[^;]*;",
                            "",
                            sql,
                            flags=re.IGNORECASE | re.DOTALL,
                        )
                    if "trace_id" in me_cols:
                        sql = re.sub(
                            r"ALTER\s+TABLE\s+mission_executions\s+ADD\s+COLUMN\s+trace_id\b[^;]*;",
                            "",
                            sql,
                            flags=re.IGNORECASE | re.DOTALL,
                        )
                if ver == 18:
                    audit_tables = (
                        "mission_envelope_transitions",
                        "mission_executions",
                        "workspace_integration_events",
                        "skill_resource_authorizations",
                        "packages",
                    )
                    audit_cols = (
                        "declared_actor",
                        "authenticated_principal",
                        "auth_mechanism",
                        "human_confirmation_evidence",
                    )
                    stmts: list[str] = []
                    for tbl in audit_tables:
                        cols = {r[1] for r in conn.execute(f"PRAGMA table_info({tbl});").fetchall()}
                        if not cols:
                            continue
                        for col in audit_cols:
                            if col not in cols:
                                stmts.append(f"ALTER TABLE {tbl} ADD COLUMN {col} TEXT;")
                    stmts.append("PRAGMA user_version = 18;")
                    sql = "\n".join(stmts)
                if ver == 8:
                    cols = {r[1] for r in conn.execute("PRAGMA table_info(evidence);").fetchall()}
                    if "notes" in cols:
                        sql = sql.replace(
                            "PRAGMA user_version = 8;",
                            """
UPDATE evidence
SET
    selector = CASE
        WHEN EXISTS (
            SELECT 1 FROM discovered_candidates dc
            WHERE dc.evidence_id = evidence.id
              AND (evidence.notes = 'Trecho extraído: ' || dc.excerpt OR evidence.notes LIKE '%Trecho original: ' || dc.excerpt)
              AND dc.excerpt LIKE 'requires-python = %'
        ) THEN 'pyproject.requires-python'
        WHEN EXISTS (
            SELECT 1 FROM discovered_candidates dc
            WHERE dc.evidence_id = evidence.id
              AND (evidence.notes = 'Trecho extraído: ' || dc.excerpt OR evidence.notes LIKE '%Trecho original: ' || dc.excerpt)
              AND dc.excerpt LIKE 'dependencies = %'
        ) THEN 'pyproject.dependencies'
        WHEN EXISTS (
            SELECT 1 FROM discovered_candidates dc
            WHERE dc.evidence_id = evidence.id
              AND (evidence.notes = 'Trecho extraído: ' || dc.excerpt OR evidence.notes LIKE '%Trecho original: ' || dc.excerpt)
              AND dc.title LIKE 'Configuração de testes e lint Python%'
        ) THEN 'pyproject.quality'
        WHEN EXISTS (
            SELECT 1 FROM discovered_candidates dc
            WHERE dc.evidence_id = evidence.id
              AND (evidence.notes = 'Trecho extraído: ' || dc.excerpt OR evidence.notes LIKE '%Trecho original: ' || dc.excerpt)
              AND dc.title LIKE 'Comandos de teste e build%'
        ) THEN 'package.scripts'
        WHEN EXISTS (
            SELECT 1 FROM discovered_candidates dc
            WHERE dc.evidence_id = evidence.id
              AND (evidence.notes = 'Trecho extraído: ' || dc.excerpt OR evidence.notes LIKE '%Trecho original: ' || dc.excerpt)
              AND dc.title LIKE 'Dependências principais JS/TS%'
        ) THEN 'package.dependencies'
        ELSE NULL
    END,
    excerpt_hash = (
        SELECT dc.excerpt_hash FROM discovered_candidates dc
        WHERE dc.evidence_id = evidence.id
          AND (evidence.notes = 'Trecho extraído: ' || dc.excerpt OR evidence.notes LIKE '%Trecho original: ' || dc.excerpt)
        LIMIT 1
    )
WHERE EXISTS (
    SELECT 1 FROM discovered_candidates dc
    WHERE dc.evidence_id = evidence.id
      AND (evidence.notes = 'Trecho extraído: ' || dc.excerpt OR evidence.notes LIKE '%Trecho original: ' || dc.excerpt)
);
UPDATE evidence SET excerpt_hash = NULL WHERE selector IS NULL;
PRAGMA user_version = 8;
""",
                        )
                self._run_atomic_script(conn, sql)
        finally:
            conn.close()

    @staticmethod
    def _run_atomic_script(conn: sqlite3.Connection, sql: str) -> None:
        """Executa um script SQL de migração/schema de forma estritamente atômica."""
        stripped = sql.strip()
        if not stripped:
            return
        # Remove comentários iniciais para checar se o script já controla BEGIN/COMMIT
        non_comment_lines = [
            line.strip()
            for line in stripped.splitlines()
            if line.strip() and not line.strip().startswith("--")
        ]
        starts_with_begin = bool(
            non_comment_lines and non_comment_lines[0].upper().startswith("BEGIN")
        )
        script = stripped if starts_with_begin else f"BEGIN IMMEDIATE;\n{stripped}\nCOMMIT;"
        try:
            conn.executescript(script)
        except Exception:
            if conn.in_transaction:
                conn.execute("ROLLBACK;")
            raise

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        conn = self.connect()
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    @contextmanager
    def immediate_transaction(self) -> Iterator[sqlite3.Connection]:
        """Transação SQLite iniciada com BEGIN IMMEDIATE para serializar escritas concorrentes."""
        conn = self.connect()
        conn.isolation_level = None
        try:
            conn.execute("BEGIN IMMEDIATE;")
            yield conn
            conn.execute("COMMIT;")
        except Exception:
            if conn.in_transaction:
                conn.execute("ROLLBACK;")
            raise
        finally:
            conn.close()
