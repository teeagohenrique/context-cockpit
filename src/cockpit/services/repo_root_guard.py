"""Validação canônica, contenção e leitura segura de caminhos sob ``project.source_root``."""

from __future__ import annotations

import contextlib
import os
import stat
import sys
from pathlib import Path


class RepoRootValidationError(ValueError):
    """Erro determinístico quando ``source_root`` ou caminho contido viola a fronteira."""


class UnsupportedPlatformError(RepoRootValidationError):
    """Plataforma sem mecanismo seguro comprovado de abertura por handle/fd."""


class FileSizeLimitExceededError(RepoRootValidationError):
    """Arquivo regular excede o limite máximo explícito ``max_bytes``."""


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


def _validate_no_links_in_chain(path: Path) -> None:
    """Percorre cada componente desde a raiz do volume/filesystem rejeitando symlinks e junctions."""
    parts = path.parts
    if not parts:
        raise RepoRootValidationError("source_root inválida.")
    cur = Path(parts[0])
    for part in parts[1:]:
        cur = cur / part
        if is_symlink_or_reparse_point(cur):
            raise RepoRootValidationError(
                "source_root não pode conter symlinks ou reparse points na cadeia de diretórios."
            )


def canonicalize_source_root_for_registration(raw_root: str | Path | None) -> Path:
    """Valida e canonicaliza ``source_root`` no registro inicial, aceitando ancestrais legítimos do SO."""
    if raw_root is None:
        raise RepoRootValidationError("Projeto sem source_root confiável configurada.")
    raw_str = str(raw_root).strip()
    if not raw_str:
        raise RepoRootValidationError("source_root não pode ser vazia.")
    if "\x00" in raw_str:
        raise RepoRootValidationError("source_root contém caractere NUL.")

    candidate = Path(os.path.normpath(raw_str))
    if is_symlink_or_reparse_point(candidate):
        raise RepoRootValidationError("source_root não pode ser symlink ou reparse point.")

    resolved = candidate.resolve(strict=True)
    if is_symlink_or_reparse_point(resolved):
        raise RepoRootValidationError("source_root resolvida não pode ser symlink ou reparse point.")
    if not resolved.is_dir():
        raise RepoRootValidationError("O caminho informado para source_root não é um diretório.")
    return resolved


def validate_trusted_source_root(raw_root: str | Path | None) -> Path:
    """Revalida estritamente a cadeia completa de uma ``source_root`` persistida sem seguir links."""
    if raw_root is None:
        raise RepoRootValidationError("Projeto sem source_root confiável configurada.")
    raw_str = str(raw_root).strip()
    if not raw_str:
        raise RepoRootValidationError("source_root não pode ser vazia.")
    if "\x00" in raw_str:
        raise RepoRootValidationError("source_root contém caractere NUL.")

    candidate = Path(os.path.normpath(os.path.abspath(raw_str)))
    _validate_no_links_in_chain(candidate)

    resolved = candidate.resolve(strict=True)
    if is_symlink_or_reparse_point(resolved):
        raise RepoRootValidationError("source_root resolvida não pode ser symlink ou reparse point.")
    if not resolved.is_dir():
        raise RepoRootValidationError("O caminho informado para source_root não é um diretório.")
    return resolved


def _walk_and_validate_segments(root: Path, candidate_abs_str: str) -> Path:
    """Percorre cada segmento entre ``root`` e ``candidate_abs_str`` rejeitando links e escapes."""
    root_str = os.path.normpath(str(root))
    root_prefix = root_str if root_str.endswith(os.sep) else root_str + os.sep
    root_cmp = os.path.normcase(root_str)
    root_prefix_cmp = os.path.normcase(root_prefix)
    candidate_norm = os.path.normpath(candidate_abs_str)
    candidate_cmp = os.path.normcase(candidate_norm)

    if candidate_cmp != root_cmp and not candidate_cmp.startswith(root_prefix_cmp):
        raise RepoRootValidationError("Caminho fora da source_root autorizada do projeto.")

    rel_from_root = Path(os.path.relpath(candidate_norm, root_str))
    cur_str = root_str
    for part in rel_from_root.parts:
        if part in ("", "."):
            continue
        if part == "..":
            raise RepoRootValidationError("Caminho fora da source_root autorizada do projeto.")
        next_str = os.path.normpath(os.path.join(cur_str, part))
        if not os.path.normcase(next_str).startswith(root_prefix_cmp):
            raise RepoRootValidationError("Caminho fora da source_root autorizada do projeto.")
        if is_symlink_or_reparse_point(Path(next_str)):
            raise RepoRootValidationError(
                "Caminho não pode conter symlinks ou reparse points."
            )
        cur_str = next_str

    resolved = Path(cur_str).resolve(strict=True)
    if not resolved.is_relative_to(root):
        raise RepoRootValidationError("Caminho fora da source_root autorizada do projeto.")
    return resolved


def resolve_contained_path(
    trusted_source_root: str | Path | None,
    relative_path: str | Path,
) -> Path:
    """Resolve ``relative_path`` sob ``trusted_source_root`` bloqueando traversal e links internos."""
    try:
        root = validate_trusted_source_root(trusted_source_root)
    except RepoRootValidationError:
        raise
    except (OSError, ValueError) as exc:
        raise RepoRootValidationError("source_root do projeto é inválida ou inexistente.") from exc

    rel_segments = _validate_segments(relative_path)
    candidate_abs = os.path.normpath(os.path.join(str(root), *rel_segments))
    try:
        return _walk_and_validate_segments(root, candidate_abs)
    except RepoRootValidationError:
        raise
    except (OSError, ValueError) as exc:
        raise RepoRootValidationError("Caminho contido inválido ou inacessível.") from exc


def resolve_trusted_repo_root(
    trusted_source_root: str | None,
    raw_repo_root: str,
) -> Path:
    """Resolve ``raw_repo_root`` garantindo contenção estrita e diretório sob ``trusted_source_root``."""
    if "\x00" in raw_repo_root or not raw_repo_root.strip():
        raise RepoRootValidationError("repo_root inválido.")

    try:
        root = validate_trusted_source_root(trusted_source_root)
    except RepoRootValidationError:
        raise
    except (OSError, ValueError) as exc:
        raise RepoRootValidationError("source_root do projeto é inválida ou inexistente.") from exc

    candidate_abs = os.path.normpath(os.path.abspath(raw_repo_root))
    try:
        resolved_path = _walk_and_validate_segments(root, candidate_abs)
    except RepoRootValidationError:
        raise
    except FileNotFoundError as exc:
        raise RepoRootValidationError("repo_root inválido ou inexistente no host.") from exc
    except (OSError, ValueError) as exc:
        raise RepoRootValidationError("repo_root inválido ou inacessível.") from exc

    if not resolved_path.is_dir():
        raise RepoRootValidationError("repo_root inválido ou inexistente no host.")
    return resolved_path


def _validate_max_bytes(max_bytes: int) -> int:
    if isinstance(max_bytes, bool) or not isinstance(max_bytes, int) or max_bytes <= 0:
        raise RepoRootValidationError("max_bytes deve ser um inteiro positivo.")
    return max_bytes


def _validate_segments(relative_path: str | Path | list[str]) -> list[str]:
    """Valida segmentos de caminho relativo independentemente da plataforma (str, Path ou list[str])."""
    if isinstance(relative_path, list):
        raw_segments = relative_path
    else:
        if relative_path is None:
            raise RepoRootValidationError("Caminho relativo inválido.")
        raw_str = str(relative_path).strip()
        if not raw_str or raw_str.startswith(("/", "\\")) or "\x00" in raw_str or ":" in raw_str:
            raise RepoRootValidationError("Caminho relativo inválido.")
        raw_segments = raw_str.replace("\\", "/").split("/")

    if not raw_segments:
        raise RepoRootValidationError("Segmentos de caminho inválidos para leitura segura.")

    validated: list[str] = []
    for seg in raw_segments:
        if (
            not isinstance(seg, str)
            or not seg
            or seg in {".", ".."}
            or "/" in seg
            or "\\" in seg
            or "\x00" in seg
            or ":" in seg
        ):
            raise RepoRootValidationError(f"Segmento de caminho inválido: {seg!r}")
        validated.append(seg)
    return validated


def _normalize_windows_final_path(final_str: str) -> str:
    """Normaliza prefixos extendidos ``\\\\?\\UNC\\`` e ``\\\\?\\`` de ``GetFinalPathNameByHandleW``."""
    if final_str.startswith("\\\\?\\UNC\\"):
        return "\\\\" + final_str[8:]
    if final_str.startswith("\\\\?\\"):
        return final_str[4:]
    return final_str


def _read_posix_secure(root: Path, rel_segments: list[str], max_bytes: int) -> bytes:
    """Lê no máximo ``max_bytes + 1`` bytes via ``dir_fd``/``O_NOFOLLOW``/``O_NONBLOCK`` e rejeita excedente."""
    dir_flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY
    nonblock_flag = getattr(os, "O_NONBLOCK", 0)
    try:
        cur_fd = os.open(root, dir_flags)
    except OSError as exc:
        raise RepoRootValidationError(f"Falha ao abrir raiz segura: {exc}") from exc
    file_fd: int | None = None
    try:
        for seg in rel_segments[:-1]:
            next_fd = os.open(seg, dir_flags, dir_fd=cur_fd)
            os.close(cur_fd)
            cur_fd = next_fd
        file_fd = os.open(rel_segments[-1], os.O_RDONLY | os.O_NOFOLLOW | nonblock_flag, dir_fd=cur_fd)
    except OSError as exc:
        raise RepoRootValidationError(f"Falha ao abrir caminho seguro: {exc}") from exc
    finally:
        os.close(cur_fd)

    fd_wrapped = False
    try:
        st = os.fstat(file_fd)
        if not stat.S_ISREG(st.st_mode):
            raise RepoRootValidationError("Objeto aberto não é um arquivo regular.")
        with os.fdopen(file_fd, "rb", closefd=True) as stream:
            fd_wrapped = True
            # Lê max_bytes + 1 para detectar excedente sem truncar nem carregar arquivos gigantes.
            data = stream.read(max_bytes + 1)
        if len(data) > max_bytes:
            raise FileSizeLimitExceededError(
                f"Arquivo excede o limite máximo permitido ({max_bytes} bytes)."
            )
        return data
    finally:
        if not fd_wrapped and file_fd is not None:
            with contextlib.suppress(OSError):
                os.close(file_fd)


def _read_windows_secure(root: Path, rel_segments: list[str], max_bytes: int) -> bytes:
    import ctypes
    import msvcrt
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    GENERIC_READ = 0x80000000
    FILE_SHARE_ALL = 0x00000001 | 0x00000002 | 0x00000004
    OPEN_EXISTING = 3
    FILE_ATTRIBUTE_DIRECTORY = 0x00000010
    FILE_ATTRIBUTE_REPARSE_POINT = 0x00000400
    FILE_FLAG_BACKUP_SEMANTICS = 0x02000000
    FILE_FLAG_OPEN_REPARSE_POINT = 0x00200000
    FILE_TYPE_DISK = 0x0001
    INVALID_HANDLE_VALUE = wintypes.HANDLE(-1).value

    class BY_HANDLE_FILE_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("dwFileAttributes", wintypes.DWORD),
            ("ftCreationTime", wintypes.FILETIME),
            ("ftLastAccessTime", wintypes.FILETIME),
            ("ftLastWriteTime", wintypes.FILETIME),
            ("dwVolumeSerialNumber", wintypes.DWORD),
            ("nFileSizeHigh", wintypes.DWORD),
            ("nFileSizeLow", wintypes.DWORD),
            ("nNumberOfLinks", wintypes.DWORD),
            ("nFileIndexHigh", wintypes.DWORD),
            ("nFileIndexLow", wintypes.DWORD),
        ]

    kernel32.CreateFileW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    ]
    kernel32.CreateFileW.restype = wintypes.HANDLE
    kernel32.GetFileInformationByHandle.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(BY_HANDLE_FILE_INFORMATION),
    ]
    kernel32.GetFileInformationByHandle.restype = wintypes.BOOL
    kernel32.GetFileType.argtypes = [wintypes.HANDLE]
    kernel32.GetFileType.restype = wintypes.DWORD
    kernel32.GetFinalPathNameByHandleW.argtypes = [
        wintypes.HANDLE,
        wintypes.LPWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
    ]
    kernel32.GetFinalPathNameByHandleW.restype = wintypes.DWORD
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL

    def _open_handle(path: Path, *, is_dir: bool) -> int:
        flags = FILE_FLAG_OPEN_REPARSE_POINT | (FILE_FLAG_BACKUP_SEMANTICS if is_dir else 0)
        handle = kernel32.CreateFileW(
            str(path),
            GENERIC_READ,
            FILE_SHARE_ALL,
            None,
            OPEN_EXISTING,
            flags,
            None,
        )
        if handle == INVALID_HANDLE_VALUE:
            err = ctypes.get_last_error()
            raise RepoRootValidationError(f"Erro ao abrir handle seguro ({err}): {path}")
        return handle

    def _assert_not_reparse(handle: int, *, expect_dir: bool) -> None:
        info = BY_HANDLE_FILE_INFORMATION()
        if not kernel32.GetFileInformationByHandle(handle, ctypes.byref(info)):
            raise RepoRootValidationError("Falha ao consultar atributos do handle aberto.")
        attrs = info.dwFileAttributes
        if attrs & FILE_ATTRIBUTE_REPARSE_POINT:
            raise RepoRootValidationError("Symlink, junction ou reparse point rejeitado.")
        is_dir = bool(attrs & FILE_ATTRIBUTE_DIRECTORY)
        if expect_dir and not is_dir:
            raise RepoRootValidationError("Segmento intermediário não é diretório.")
        if not expect_dir and is_dir:
            raise RepoRootValidationError("Alvo esperado como arquivo regular é diretório.")

    def _final_path_from_handle(handle: int) -> str:
        buf = ctypes.create_unicode_buffer(32768)
        nchars = kernel32.GetFinalPathNameByHandleW(handle, buf, len(buf), 0)
        if nchars == 0 or nchars >= len(buf):
            raise RepoRootValidationError("Falha ao resolver caminho final do handle.")
        return _normalize_windows_final_path(buf.value)

    root_parts = root.parts
    if not root_parts:
        raise RepoRootValidationError("source_root inválida para abertura por handle.")
    cur_path = Path(root_parts[0])
    resolved_root: str | None = None
    for idx, seg in enumerate(root_parts[1:], start=1):
        cur_path = cur_path / seg
        h_root_part = _open_handle(cur_path, is_dir=True)
        try:
            _assert_not_reparse(h_root_part, expect_dir=True)
            if idx == len(root_parts) - 1:
                resolved_root = _final_path_from_handle(h_root_part)
        finally:
            kernel32.CloseHandle(h_root_part)

    if resolved_root is None:
        h_root = _open_handle(cur_path, is_dir=True)
        try:
            _assert_not_reparse(h_root, expect_dir=True)
            resolved_root = _final_path_from_handle(h_root)
        finally:
            kernel32.CloseHandle(h_root)

    for seg in rel_segments[:-1]:
        cur_path = cur_path / seg
        h_dir = _open_handle(cur_path, is_dir=True)
        try:
            _assert_not_reparse(h_dir, expect_dir=True)
        finally:
            kernel32.CloseHandle(h_dir)

    target_path = cur_path / rel_segments[-1]
    h_file = _open_handle(target_path, is_dir=False)
    fd_transferred = False
    stream_wrapped = False
    crt_fd: int | None = None
    try:
        if kernel32.GetFileType(h_file) != FILE_TYPE_DISK:
            raise RepoRootValidationError("Objeto aberto não é arquivo de disco.")
        _assert_not_reparse(h_file, expect_dir=False)

        final_str = _final_path_from_handle(h_file)
        if not Path(final_str).is_relative_to(Path(resolved_root)):
            raise RepoRootValidationError("Handle aberto escapou de source_root.")

        crt_fd = msvcrt.open_osfhandle(h_file, os.O_RDONLY)
        fd_transferred = True
        with os.fdopen(crt_fd, "rb", closefd=True) as stream:
            stream_wrapped = True
            # Lê max_bytes + 1 para detectar excedente sem truncar nem carregar arquivos gigantes.
            data = stream.read(max_bytes + 1)
        if len(data) > max_bytes:
            raise FileSizeLimitExceededError(
                f"Arquivo excede o limite máximo permitido ({max_bytes} bytes)."
            )
        return data
    finally:
        if fd_transferred and not stream_wrapped and crt_fd is not None:
            with contextlib.suppress(OSError):
                os.close(crt_fd)
        elif not fd_transferred:
            kernel32.CloseHandle(h_file)


def read_regular_file_secure(
    trusted_source_root: str | Path,
    relative_path: str | Path | list[str],
    max_bytes: int,
) -> bytes:
    """Lê bytes de arquivo regular sob ``trusted_source_root`` até ``max_bytes`` via handle/fd seguro."""
    validated_limit = _validate_max_bytes(max_bytes)
    rel_segments = _validate_segments(relative_path)
    root = validate_trusted_source_root(trusted_source_root)

    if sys.platform == "win32":
        return _read_windows_secure(root, rel_segments, validated_limit)
    if hasattr(os, "O_NOFOLLOW") and hasattr(os, "O_DIRECTORY"):
        return _read_posix_secure(root, rel_segments, validated_limit)
    raise UnsupportedPlatformError(f"Plataforma sem abertura segura comprovada: {sys.platform}")
