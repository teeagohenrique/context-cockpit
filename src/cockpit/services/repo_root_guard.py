"""Validação canônica e contenção de ``repo_root`` contra ``project.source_root``."""

from __future__ import annotations

import os
import stat
import sys
from pathlib import Path


class RepoRootValidationError(ValueError):
    """Erro determinístico quando ``repo_root`` viola contenção ou usa symlinks."""


def is_symlink_or_reparse_point(path: Path) -> bool:
    """Detecta symlinks (POSIX/Windows) e junctions/reparse points no Windows."""
    if path.is_symlink():
        return True
    if sys.platform == "win32" or os.name == "nt":
        is_junction = getattr(path, "is_junction", None)
        if callable(is_junction) and is_junction():
            return True
        try:
            st = os.lstat(path)
        except FileNotFoundError:
            return False
        reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
        if getattr(st, "st_file_attributes", 0) & reparse_flag:
            return True
    return False


_is_symlink_or_reparse_point = is_symlink_or_reparse_point


def resolve_trusted_repo_root(
    trusted_source_root: str | None,
    raw_repo_root: str,
) -> Path:
    """Resolve ``raw_repo_root`` garantindo contenção estrita em ``trusted_source_root``."""
    if "\x00" in raw_repo_root or not raw_repo_root.strip():
        raise RepoRootValidationError("repo_root inválido.")

    if not trusted_source_root:
        raise RepoRootValidationError(
            "Projeto sem source_root confiável configurada para validar repo_root."
        )

    trusted_root_str = os.path.normpath(os.path.realpath(trusted_source_root))
    trusted_root = Path(trusted_root_str)
    if not trusted_root.is_dir():
        raise RepoRootValidationError("source_root do projeto é inválida ou inexistente.")

    trusted_prefix = (
        trusted_root_str if trusted_root_str.endswith(os.sep) else trusted_root_str + os.sep
    )

    candidate_real = os.path.normpath(os.path.realpath(raw_repo_root))

    # Rejeita symlinks/reparse points no caminho informado pelo cliente
    try:
        trusted_abs = os.path.normpath(os.path.abspath(trusted_source_root))
        trusted_abs_prefix = (
            trusted_abs if trusted_abs.endswith(os.sep) else trusted_abs + os.sep
        )
        candidate_abs = os.path.normpath(os.path.abspath(raw_repo_root))
        if candidate_abs != trusted_abs and not candidate_abs.startswith(trusted_abs_prefix):
            raise RepoRootValidationError("repo_root fora da source_root autorizada do projeto.")

        rel_from_abs = Path(os.path.relpath(candidate_abs, trusted_abs))
        cur_str = trusted_root_str
        if _is_symlink_or_reparse_point(Path(cur_str)):
            raise RepoRootValidationError("source_root não pode ser symlink ou reparse point.")
        for part in rel_from_abs.parts:
            if part in ("", "."):
                continue
            next_str = os.path.normpath(os.path.join(cur_str, part))
            if not next_str.startswith(trusted_prefix):
                raise RepoRootValidationError(
                    "repo_root fora da source_root autorizada do projeto."
                )
            if _is_symlink_or_reparse_point(Path(next_str)):
                raise RepoRootValidationError(
                    "repo_root não pode conter symlinks ou reparse points."
                )
            cur_str = next_str
    except RepoRootValidationError:
        raise
    except (OSError, ValueError) as exc:
        raise RepoRootValidationError("repo_root inválido ou inacessível.") from exc

    if candidate_real == trusted_root_str:
        return trusted_root

    if not candidate_real.startswith(trusted_prefix):
        raise RepoRootValidationError("repo_root fora da source_root autorizada do projeto.")

    resolved_path = Path(candidate_real)
    if not resolved_path.is_dir():
        raise RepoRootValidationError("repo_root inválido ou inexistente no host.")
    return resolved_path
