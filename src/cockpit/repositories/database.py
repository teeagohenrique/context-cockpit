"""Conexão, transações, inicialização e runner de migrações SQLite via PRAGMA user_version."""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

DEFAULT_SCHEMA_PATH = Path(__file__).resolve().parents[3] / "database" / "schema.sql"
DEFAULT_MIGRATIONS_DIR = Path(__file__).resolve().parents[3] / "database" / "migrations"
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
        with self.transaction() as conn:
            current_version = int(conn.execute("PRAGMA user_version;").fetchone()[0])
            if current_version == 0:
                schema_sql = self.schema_path.read_text(encoding="utf-8")
                conn.executescript(schema_sql)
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

            for _, mig_path in sorted(pending, key=lambda pair: pair[0]):
                conn.executescript(mig_path.read_text(encoding="utf-8"))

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
