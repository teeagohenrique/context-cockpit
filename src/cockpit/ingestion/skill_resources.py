"""Validação de caminhos, resolução Git O1(a) e leitura segura de recursos N3 (ADR-018)."""

from __future__ import annotations

import contextlib
import hashlib
import os
import re
import stat
import subprocess
import sys
import unicodedata
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from cockpit.domain.security import detect_secrets

MAX_RESOURCE_BYTES = 65_536
MAX_SELECTED_RESOURCES_PER_SKILL = 5

_IGNORED_NAMES: frozenset[str] = frozenset({".git", "__pycache__"})
_IGNORED_SUFFIXES: tuple[str, ...] = (".pyc",)
_DRIVE_OR_UNC_RE = re.compile(r"^(?:[A-Za-z]:|\\\\)")
_REGULAR_GIT_MODES: frozenset[str] = frozenset({"100644", "100755"})


class SkillResourceError(Exception):
    """Erro base da validação e leitura segura de recursos N3."""


class InvalidResourcePathError(SkillResourceError):
    """Caminho fora do contrato canônico (UTF-8, NFC, relativo, sem travessia)."""


class GitOriginError(SkillResourceError):
    """Repositório Git ou commit de referência ausente ou não verificável (fail-closed)."""


class UnsafeFileHandleError(SkillResourceError):
    """Symlink, reparse point, escape de raiz ou tipo de arquivo inseguro."""


class UnsupportedPlatformError(SkillResourceError):
    """Plataforma sem mecanismo verificável de abertura segura (fail-closed)."""


class ResourceTooLargeError(SkillResourceError):
    """Arquivo excede MAX_RESOURCE_BYTES."""


class IntegrityMismatchError(SkillResourceError):
    """Conteúdo local diverge do blob Git, é binário ou SKILL.md foi modificado."""


class SecretSuspectedError(SkillResourceError):
    """Possível segredo detectado por detect_secrets() no buffer em memória."""


@dataclass(frozen=True)
class DiscoveredSkillResource:
    """Metadado de recurso descoberto na árvore Git da skill (sem limite de seleção)."""

    resource_path: str
    blob_git_oid: str
    size_bytes: int
    repo_commit_sha: str
    skill_tree_oid: str


@dataclass(frozen=True)
class ValidatedSkillResource:
    """Recurso N3 validado em memória a partir de leitura única sem TOCTOU."""

    resource_path: str
    blob_git_oid: str
    content_hash: str
    raw_bytes: bytes
    text: str
    repo_commit_sha: str
    skill_tree_oid: str


def validate_resource_path(resource_path: str) -> str:
    """Valida caminho relativo canônico em UTF-8/NFC, rejeitando ambiguidades."""
    if not isinstance(resource_path, str) or not resource_path:
        raise InvalidResourcePathError("resource_path não pode ser vazio.")
    if "\x00" in resource_path or "\\" in resource_path:
        raise InvalidResourcePathError("resource_path contém caractere NUL ou separador inválido.")
    if resource_path.startswith("/") or _DRIVE_OR_UNC_RE.match(resource_path):
        raise InvalidResourcePathError("resource_path deve ser relativo.")
    try:
        resource_path.encode("utf-8", errors="strict")
    except UnicodeEncodeError as exc:
        raise InvalidResourcePathError("resource_path inválido em UTF-8.") from exc
    if unicodedata.normalize("NFC", resource_path) != resource_path:
        raise InvalidResourcePathError("resource_path deve estar em forma canônica NFC.")

    segments = resource_path.split("/")
    for seg in segments:
        if seg in ("", ".", ".."):
            raise InvalidResourcePathError(f"Segmento inválido em resource_path: {seg!r}")
        if seg in _IGNORED_NAMES:
            raise InvalidResourcePathError(f"Diretório/artefato ignorado não permitido: {seg!r}")
    if resource_path.endswith(_IGNORED_SUFFIXES):
        raise InvalidResourcePathError("Arquivos .pyc não são permitidos como recursos N3.")
    return resource_path


def check_case_collisions(paths: list[str]) -> None:
    """Rejeita colisões de caixa (case-folding) entre caminhos canônicos."""
    seen: dict[str, str] = {}
    for path in paths:
        canonical = validate_resource_path(path)
        folded = canonical.casefold()
        prev = seen.get(folded)
        if prev is not None and prev != canonical:
            raise InvalidResourcePathError(
                f"Colisão de caixa detectada entre {prev!r} e {canonical!r}."
            )
        seen[folded] = canonical


def _run_git(repo_dir: Path, *args: str, binary: bool = False) -> subprocess.CompletedProcess:
    env = os.environ.copy()
    env["GIT_LITERAL_PATHSPECS"] = "1"
    return subprocess.run(
        ["git", "-C", str(repo_dir), *args],
        capture_output=True,
        text=not binary,
        encoding=None if binary else "utf-8",
        check=False,
        env=env,
    )


def _resolve_git_context(source_root: Path, commit_sha: str) -> tuple[Path, str]:
    """Valida que source_root pertence a um repositório Git com commit_sha verificável."""
    if not commit_sha or not commit_sha.strip():
        raise GitOriginError("commit_sha obrigatório para verificação N3.")
    if not source_root.exists() or not source_root.is_dir():
        raise GitOriginError("source_root inexistente ou inválido.")

    top = _run_git(source_root, "rev-parse", "--show-toplevel")
    if top.returncode != 0 or not top.stdout.strip():
        raise GitOriginError("source_root não pertence a um repositório Git verificável.")
    repo_root = Path(top.stdout.strip()).resolve()

    verify = _run_git(repo_root, "rev-parse", "--verify", f"{commit_sha}^{{commit}}")
    if verify.returncode != 0 or not verify.stdout.strip():
        raise GitOriginError(f"Commit Git não encontrado localmente: {commit_sha}")
    return repo_root, verify.stdout.strip()


def _git_tree_entry(repo_root: Path, commit_sha: str, repo_rel_path: str) -> tuple[str, str]:
    """Retorna (mode, blob_oid) para repo_rel_path no commit, exigindo arquivo regular."""
    ls = _run_git(repo_root, "ls-tree", "-z", commit_sha, "--", repo_rel_path)
    if ls.returncode != 0 or not ls.stdout:
        raise GitOriginError(f"Caminho ausente na árvore Git autorizada: {repo_rel_path}")
    entry = ls.stdout.split("\x00")[0]
    if not entry:
        raise GitOriginError(f"Entrada Git inválida para: {repo_rel_path}")
    meta, _, returned_path = entry.partition("\t")
    parts = meta.split()
    if len(parts) < 3:
        raise GitOriginError(f"Metadados Git inválidos para: {repo_rel_path}")
    mode, obj_type, oid = parts[0], parts[1], parts[2]
    if obj_type != "blob" or mode not in _REGULAR_GIT_MODES:
        raise UnsafeFileHandleError(
            f"Modo Git não regular rejeitado em N3 ({mode}/{obj_type}): {repo_rel_path}"
        )
    if returned_path != repo_rel_path:
        raise GitOriginError(
            f"Caminho Git não corresponde exatamente ao solicitado: {repo_rel_path}"
        )
    return mode, oid


def _git_read_blob(repo_root: Path, blob_oid: str) -> bytes:
    cat = _run_git(repo_root, "cat-file", "blob", blob_oid, binary=True)
    if cat.returncode != 0:
        raise GitOriginError(f"Objeto blob Git indisponível ou corrompido: {blob_oid}")
    return cat.stdout


def _read_regular_file_secure(root: Path, rel_segments: list[str], max_bytes: int) -> bytes:
    """Lê no máximo max_bytes + 1 bytes sem seguir symlinks ou reparse points."""
    if sys.platform == "win32":
        return _read_windows_secure(root, rel_segments, max_bytes)
    if hasattr(os, "O_NOFOLLOW") and hasattr(os, "O_DIRECTORY"):
        return _read_posix_secure(root, rel_segments, max_bytes)
    raise UnsupportedPlatformError(f"Plataforma sem abertura segura comprovada: {sys.platform}")


def _assert_safe_posix_segment(seg: str) -> str:
    if not seg or seg in {".", ".."} or "/" in seg or "\\" in seg or "\x00" in seg:
        raise UnsafeFileHandleError(f"Segmento de caminho inválido: {seg!r}")
    return seg


def _read_posix_secure(root: Path, rel_segments: list[str], max_bytes: int) -> bytes:
    dir_flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY
    cur_fd = os.open(root, dir_flags)
    try:
        for seg in rel_segments[:-1]:
            safe_seg = _assert_safe_posix_segment(seg)
            next_fd = os.open(safe_seg, dir_flags, dir_fd=cur_fd)
            os.close(cur_fd)
            cur_fd = next_fd
        safe_leaf = _assert_safe_posix_segment(rel_segments[-1])
        file_fd = os.open(safe_leaf, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=cur_fd)
    except OSError as exc:
        raise UnsafeFileHandleError(f"Falha ao abrir caminho seguro: {exc}") from exc
    finally:
        os.close(cur_fd)

    try:
        st = os.fstat(file_fd)
        if not stat.S_ISREG(st.st_mode):
            raise UnsafeFileHandleError("Objeto aberto não é um arquivo regular.")
        with os.fdopen(file_fd, "rb", closefd=True) as stream:
            return stream.read(max_bytes + 1)
    except Exception:
        with contextlib.suppress(OSError):
            os.close(file_fd)
        raise


def _read_windows_secure(root: Path, rel_segments: list[str], max_bytes: int) -> bytes:
    import ctypes
    import msvcrt
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    GENERIC_READ = 0x80000000
    FILE_SHARE_READ = 0x00000001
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
            FILE_SHARE_READ,
            None,
            OPEN_EXISTING,
            flags,
            None,
        )
        if handle == INVALID_HANDLE_VALUE:
            err = ctypes.get_last_error()
            raise UnsafeFileHandleError(f"Erro ao abrir handle seguro ({err}): {path}")
        return handle

    def _assert_not_reparse(handle: int, *, expect_dir: bool) -> None:
        info = BY_HANDLE_FILE_INFORMATION()
        if not kernel32.GetFileInformationByHandle(handle, ctypes.byref(info)):
            raise UnsafeFileHandleError("Falha ao consultar atributos do handle aberto.")
        attrs = info.dwFileAttributes
        if attrs & FILE_ATTRIBUTE_REPARSE_POINT:
            raise UnsafeFileHandleError("Symlink, junction ou reparse point rejeitado.")
        is_dir = bool(attrs & FILE_ATTRIBUTE_DIRECTORY)
        if expect_dir and not is_dir:
            raise UnsafeFileHandleError("Segmento intermediário não é diretório.")
        if not expect_dir and is_dir:
            raise UnsafeFileHandleError("Alvo esperado como arquivo regular é diretório.")

    # Verifica cada diretório intermediário sem seguir reparse points
    cur_path = root.resolve()
    for seg in rel_segments[:-1]:
        cur_path = cur_path / seg
        h_dir = _open_handle(cur_path, is_dir=True)
        try:
            _assert_not_reparse(h_dir, expect_dir=True)
        finally:
            kernel32.CloseHandle(h_dir)

    target_path = cur_path / rel_segments[-1]
    h_file = _open_handle(target_path, is_dir=False)
    fd_wrapped = False
    try:
        if kernel32.GetFileType(h_file) != FILE_TYPE_DISK:
            raise UnsafeFileHandleError("Objeto aberto não é arquivo de disco.")
        _assert_not_reparse(h_file, expect_dir=False)

        buf = ctypes.create_unicode_buffer(32768)
        nchars = kernel32.GetFinalPathNameByHandleW(h_file, buf, len(buf), 0)
        if nchars == 0 or nchars >= len(buf):
            raise UnsafeFileHandleError("Falha ao resolver caminho final do handle.")
        final_str = buf.value
        if final_str.startswith("\\\\?\\"):
            final_str = final_str[4:]
        resolved_root = str(root.resolve())
        if not Path(final_str).is_relative_to(Path(resolved_root)):
            raise UnsafeFileHandleError("Handle aberto escapou de source_root.")

        fd = msvcrt.open_osfhandle(h_file, os.O_RDONLY)
        fd_wrapped = True
        with os.fdopen(fd, "rb", closefd=True) as stream:
            return stream.read(max_bytes + 1)
    finally:
        if not fd_wrapped:
            kernel32.CloseHandle(h_file)


def load_verified_skill_resource(
    *,
    source_root: Path,
    skill_path: str,
    resource_path: str,
    commit_sha: str,
    check_secrets: bool = True,
) -> ValidatedSkillResource:
    """Resolve, valida e lê recurso N3 via O1(a) com leitura única em memória."""
    clean_skill_path = validate_resource_path(skill_path)
    clean_resource_path = validate_resource_path(resource_path)

    skill_posix = PurePosixPath(clean_skill_path)
    if skill_posix.name != "SKILL.md":
        raise InvalidResourcePathError("skill_path deve apontar para o arquivo SKILL.md.")
    skill_dir_rel = skill_posix.parent.as_posix()
    full_rel_posix = (
        clean_resource_path if skill_dir_rel == "." else f"{skill_dir_rel}/{clean_resource_path}"
    )

    repo_root, resolved_commit = _resolve_git_context(source_root, commit_sha)
    root_resolved = source_root.resolve()
    root_rel_to_repo = root_resolved.relative_to(repo_root).as_posix()
    repo_skill_dir = (
        skill_dir_rel
        if root_rel_to_repo == "."
        else f"{root_rel_to_repo}/{skill_dir_rel}"
    )
    repo_skill_md = (
        clean_skill_path
        if root_rel_to_repo == "."
        else f"{root_rel_to_repo}/{clean_skill_path}"
    )
    repo_resource_path = (
        full_rel_posix
        if root_rel_to_repo == "."
        else f"{root_rel_to_repo}/{full_rel_posix}"
    )

    tree_cmd = _run_git(repo_root, "rev-parse", f"{resolved_commit}:{repo_skill_dir}")
    if tree_cmd.returncode != 0 or not tree_cmd.stdout.strip():
        raise GitOriginError(f"Árvore Git da skill não encontrada: {repo_skill_dir}")
    skill_tree_oid = tree_cmd.stdout.strip()

    # Garante que SKILL.md em disco corresponde ao blob Git do commit observado
    _, skill_md_oid = _git_tree_entry(repo_root, resolved_commit, repo_skill_md)
    skill_md_blob = _git_read_blob(repo_root, skill_md_oid)
    skill_md_disk = _read_regular_file_secure(
        root_resolved, clean_skill_path.split("/"), MAX_RESOURCE_BYTES
    )
    if skill_md_disk != skill_md_blob:
        raise IntegrityMismatchError("SKILL.md em disco diverge do commit Git verificado.")

    _, blob_git_oid = _git_tree_entry(repo_root, resolved_commit, repo_resource_path)
    blob_bytes = _git_read_blob(repo_root, blob_git_oid)

    raw_bytes = _read_regular_file_secure(
        root_resolved, full_rel_posix.split("/"), MAX_RESOURCE_BYTES
    )
    if len(raw_bytes) > MAX_RESOURCE_BYTES:
        raise ResourceTooLargeError(
            f"Recurso excede MAX_RESOURCE_BYTES ({MAX_RESOURCE_BYTES}): {clean_resource_path}"
        )
    if raw_bytes != blob_bytes:
        raise IntegrityMismatchError(
            f"Conteúdo em disco diverge do blob Git para: {clean_resource_path}"
        )

    try:
        text = raw_bytes.decode("utf-8", errors="strict")
    except UnicodeDecodeError as exc:
        raise IntegrityMismatchError(
            f"Recurso binário ou UTF-8 inválido rejeitado: {clean_resource_path}"
        ) from exc

    findings = detect_secrets(text, clean_resource_path) if check_secrets else []
    if findings:
        rules = ", ".join(sorted({f.rule_name for f in findings}))
        raise SecretSuspectedError(
            f"Possível segredo detectado em {clean_resource_path} (regras: {rules})."
        )

    content_hash = f"sha256:{hashlib.sha256(raw_bytes).hexdigest()}"
    return ValidatedSkillResource(
        resource_path=clean_resource_path,
        blob_git_oid=blob_git_oid,
        content_hash=content_hash,
        raw_bytes=raw_bytes,
        text=text,
        repo_commit_sha=resolved_commit,
        skill_tree_oid=skill_tree_oid,
    )


def discover_skill_resources(
    *,
    source_root: Path,
    skill_path: str,
    commit_sha: str,
) -> list[DiscoveredSkillResource]:
    """Lista todos os recursos regulares elegíveis em skill_dir (sem truncar em 5)."""
    clean_skill_path = validate_resource_path(skill_path)
    skill_posix = PurePosixPath(clean_skill_path)
    if skill_posix.name != "SKILL.md":
        raise InvalidResourcePathError("skill_path deve apontar para o arquivo SKILL.md.")
    skill_dir_rel = skill_posix.parent.as_posix()

    repo_root, resolved_commit = _resolve_git_context(source_root, commit_sha)
    root_resolved = source_root.resolve()
    root_rel_to_repo = root_resolved.relative_to(repo_root).as_posix()
    repo_skill_dir = (
        skill_dir_rel
        if root_rel_to_repo == "."
        else f"{root_rel_to_repo}/{skill_dir_rel}"
    )

    tree_cmd = _run_git(repo_root, "rev-parse", f"{resolved_commit}:{repo_skill_dir}")
    if tree_cmd.returncode != 0 or not tree_cmd.stdout.strip():
        raise GitOriginError(f"Árvore Git da skill não encontrada: {repo_skill_dir}")
    skill_tree_oid = tree_cmd.stdout.strip()

    ls = _run_git(repo_root, "ls-tree", "-r", "-z", "-l", skill_tree_oid)
    if ls.returncode != 0:
        raise GitOriginError(f"Falha ao listar árvore Git da skill: {repo_skill_dir}")

    discovered: list[DiscoveredSkillResource] = []
    paths_for_collision: list[str] = []
    for raw_entry in ls.stdout.split("\x00"):
        if not raw_entry:
            continue
        meta, _, rel_path = raw_entry.partition("\t")
        if rel_path == "SKILL.md":
            continue
        segs = rel_path.split("/")
        if any(seg in _IGNORED_NAMES for seg in segs) or rel_path.endswith(_IGNORED_SUFFIXES):
            continue
        parts = meta.split()
        if len(parts) < 4:
            continue
        mode, obj_type, oid, size_str = parts[0], parts[1], parts[2], parts[3]
        if obj_type != "blob" or mode not in _REGULAR_GIT_MODES:
            continue
        canonical = validate_resource_path(rel_path)
        paths_for_collision.append(canonical)
        discovered.append(
            DiscoveredSkillResource(
                resource_path=canonical,
                blob_git_oid=oid,
                size_bytes=int(size_str),
                repo_commit_sha=resolved_commit,
                skill_tree_oid=skill_tree_oid,
            )
        )

    check_case_collisions(paths_for_collision)
    return discovered
