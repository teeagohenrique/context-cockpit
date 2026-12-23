"""Proteção global de isolamento dos bancos operacionais e de playground durante sessões pytest."""

from __future__ import annotations

import hashlib
import os
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any

_REPO_ROOT = Path(__file__).resolve().parent.parent
_PROTECTED_OPERATIONAL_DB = _REPO_ROOT / "data" / "cockpit.db"
_PROTECTED_PLAYGROUND_DB = _REPO_ROOT / "data" / "cockpit-playground.db"
_PROTECTED_DBS: tuple[tuple[str, Path], ...] = (
    ("data/cockpit.db", _PROTECTED_OPERATIONAL_DB),
    ("data/cockpit-playground.db", _PROTECTED_PLAYGROUND_DB),
)

_INITIAL_DB_STATES: dict[str, dict[str, Any]] | None = None
_CREATED_TEMP_DIR: Path | None = None


def _canon(path: Path) -> str:
    return os.path.normcase(os.path.realpath(os.path.abspath(os.fspath(path))))


def _is_protected_repo_db(candidate: Path) -> bool:
    cand_key = _canon(candidate)
    return any(cand_key == _canon(db_path) for _, db_path in _PROTECTED_DBS)


def _snapshot_db(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {"exists": False, "size": None, "mtime_ns": None, "sha256": None}
    st = path.stat()
    return {
        "exists": True,
        "size": st.st_size,
        "mtime_ns": st.st_mtime_ns,
        "sha256": hashlib.sha256(path.read_bytes()).hexdigest().upper(),
    }


def _ensure_temp_dir() -> Path:
    global _CREATED_TEMP_DIR
    if _CREATED_TEMP_DIR is None:
        _CREATED_TEMP_DIR = Path(tempfile.mkdtemp(prefix="cockpit_pytest_db_"))
    return _CREATED_TEMP_DIR


def pytest_configure(config: Any) -> None:
    """Captura estado inicial dos bancos protegidos e redireciona env vars antes da coleta."""
    del config
    global _INITIAL_DB_STATES

    _INITIAL_DB_STATES = {
        label: _snapshot_db(db_path) for label, db_path in _PROTECTED_DBS
    }

    current_cockpit_db = os.environ.get("COCKPIT_DB_PATH", "").strip()
    if not current_cockpit_db or _is_protected_repo_db(Path(current_cockpit_db)):
        os.environ["COCKPIT_DB_PATH"] = str(_ensure_temp_dir() / "cockpit_pytest.db")

    current_playground_db = os.environ.get("PLAYGROUND_DB_PATH", "").strip()
    if not current_playground_db or _is_protected_repo_db(Path(current_playground_db)):
        os.environ["PLAYGROUND_DB_PATH"] = str(
            _ensure_temp_dir() / "cockpit_playground_pytest.db"
        )


def pytest_sessionfinish(session: Any, exitstatus: int) -> None:
    """Verifica integridade inalterada dos bancos protegidos e limpa apenas temp próprio."""
    del exitstatus
    try:
        if _INITIAL_DB_STATES is not None:
            for label, db_path in _PROTECTED_DBS:
                initial_state = _INITIAL_DB_STATES[label]
                final_state = _snapshot_db(db_path)
                if final_state != initial_state:
                    session.exitstatus = 1
                    print(
                        f"\n[PYTEST-DB-GUARD ERROR] O banco protegido {label} foi alterado "
                        f"durante a sessão pytest!\n"
                        f"  Inicial: {initial_state}\n"
                        f"  Final:   {final_state}",
                        file=sys.stderr,
                    )
    finally:
        if _CREATED_TEMP_DIR is not None and _CREATED_TEMP_DIR.exists():
            shutil.rmtree(_CREATED_TEMP_DIR, ignore_errors=True)
