"""Resolução centralizada e segura dos caminhos de banco SQLite do Cockpit."""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_DB_PATH = _REPO_ROOT / "data" / "cockpit.db"
PLAYGROUND_DB_PATH = _REPO_ROOT / "data" / "cockpit-playground.db"


def canonical_path_key(path: str | Path) -> str:
    """Normaliza um caminho para comparação segura entre representações equivalentes."""
    return os.path.normcase(os.path.realpath(os.path.abspath(os.fspath(path))))


def paths_equivalent(a: str | Path, b: str | Path) -> bool:
    """Verifica equivalência canônica (e física via inode/device quando existentes)."""
    if canonical_path_key(a) == canonical_path_key(b):
        return True
    pa, pb = Path(a), Path(b)
    if pa.exists() and pb.exists():
        try:
            sa, sb = os.stat(pa), os.stat(pb)
            return (sa.st_dev, sa.st_ino) == (sb.st_dev, sb.st_ino)
        except OSError:
            return False
    return False


def resolve_db_path(
    db_path: str | Path | None = None,
    *,
    env: Mapping[str, str] | None = None,
) -> Path:
    """Resolve o caminho do SQLite com precedência: db_path > COCKPIT_DB_PATH > COCKPIT_ENV > padrão."""
    if db_path is not None and str(db_path).strip():
        return Path(db_path)

    environ = os.environ if env is None else env
    env_db_path = environ.get("COCKPIT_DB_PATH", "").strip()
    if env_db_path:
        return Path(env_db_path)

    cockpit_env = environ.get("COCKPIT_ENV", "").strip()
    if not cockpit_env:
        return DEFAULT_DB_PATH
    if cockpit_env == "playground":
        return PLAYGROUND_DB_PATH

    raise ValueError(
        f"Valor desconhecido para COCKPIT_ENV: '{cockpit_env}'. "
        "Use 'playground' ou deixe vazio/ausente para o banco padrão."
    )
