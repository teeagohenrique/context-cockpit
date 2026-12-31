"""Validação de caminhos, resolução Git O1(a) e leitura segura de recursos N3 (ADR-018)."""

from __future__ import annotations

import hashlib
import os
import re
import subprocess
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from cockpit.domain.security import detect_secrets
from cockpit.services.repo_root_guard import (
    FileSizeLimitExceededError,
    RepoRootValidationError,
    validate_trusted_source_root,
)
from cockpit.services.repo_root_guard import (
    UnsupportedPlatformError as GuardUnsupportedPlatformError,
)
from cockpit.services.repo_root_guard import (
    _read_windows_secure as _guard_read_windows_secure,
)
from cockpit.services.repo_root_guard import (
    read_regular_file_secure as _guard_read_regular_file_secure,
)

MAX_RESOURCE_BYTES = 65_536
MAX_SELECTED_RESOURCES_PER_SKILL = 5

_IGNORED_NAMES: frozenset[str] = frozenset({".git", "__pycache__"})
_IGNORED_SUFFIXES: tuple[str, ...] = (".pyc",)
_DRIVE_OR_UNC_RE = re.compile(r"^(?:[A-Za-z]:|\\\\)")
_REGULAR_GIT_MODES: frozenset[str] = frozenset({"100644", "100755"})
_GIT_OID_RE = re.compile(r"^[0-9a-f]{40}(?:[0-9a-f]{24})?$")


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


def _validate_commit_ref(commit_sha: str) -> str:
    """Valida referência Git de entrada contra valores vazios, controle ou injeção de opção."""
    if not isinstance(commit_sha, str) or not commit_sha:
        raise GitOriginError("commit_sha obrigatório para verificação N3.")
    if (
        commit_sha.startswith("-")
        or any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in commit_sha)
    ):
        raise GitOriginError("commit_sha inválido para verificação N3.")
    return commit_sha


def _run_git(
    repo_dir: Path,
    *args: str,
    binary: bool = False,
    input_data: bytes | str | None = None,
) -> subprocess.CompletedProcess:
    env = os.environ.copy()
    env["GIT_LITERAL_PATHSPECS"] = "1"
    return subprocess.run(
        ["git", "-C", str(repo_dir), *args],
        input=input_data,
        capture_output=True,
        text=not binary,
        encoding=None if binary else "utf-8",
        check=False,
        env=env,
    )


def _resolve_git_context(source_root: Path, commit_sha: str) -> tuple[Path, str]:
    """Valida que source_root pertence a um repositório Git com commit_sha verificável."""
    clean_ref = _validate_commit_ref(commit_sha)
    try:
        validated_root = validate_trusted_source_root(source_root)
    except (RepoRootValidationError, OSError, ValueError) as exc:
        raise GitOriginError("source_root inexistente ou inválido.") from exc

    res = _run_git(validated_root, "rev-parse", "--show-toplevel", f"{clean_ref}^{{commit}}")
    if res.returncode != 0:
        raise GitOriginError(f"Repositório Git ou commit inválido para verificação N3: {clean_ref}")
    lines = [ln.strip() for ln in res.stdout.splitlines() if ln.strip()]
    if len(lines) != 2 or not _GIT_OID_RE.fullmatch(lines[1]):
        raise GitOriginError(f"Commit Git não encontrado localmente: {clean_ref}")
    repo_root = Path(lines[0]).resolve()
    return repo_root, lines[1]


def _resolve_git_context_and_tree(
    source_root: Path,
    commit_sha: str,
    skill_dir_rel: str,
) -> tuple[Path, Path, str, str, str]:
    """Resolve repo_root, commit_sha e OID da árvore da skill com o mínimo de subprocessos."""
    clean_ref = _validate_commit_ref(commit_sha)
    try:
        validated_root = validate_trusted_source_root(source_root)
    except (RepoRootValidationError, OSError, ValueError) as exc:
        raise GitOriginError("source_root inexistente ou inválido.") from exc

    if skill_dir_rel != ".":
        res = _run_git(
            validated_root,
            "rev-parse",
            "--show-toplevel",
            f"{clean_ref}^{{commit}}",
            f"{clean_ref}^{{commit}}:./{skill_dir_rel}",
        )
        if res.returncode != 0:
            raise GitOriginError(
                f"Repositório, commit ou árvore Git da skill não encontrada: {skill_dir_rel}"
            )
        lines = [ln.strip() for ln in res.stdout.splitlines() if ln.strip()]
        if (
            len(lines) != 3
            or not _GIT_OID_RE.fullmatch(lines[1])
            or not _GIT_OID_RE.fullmatch(lines[2])
        ):
            raise GitOriginError(
                f"Resposta Git inválida ao resolver commit e árvore da skill: {skill_dir_rel}"
            )
        repo_root = Path(lines[0]).resolve()
        root_resolved = source_root.resolve()
        try:
            root_rel_to_repo = root_resolved.relative_to(repo_root).as_posix()
        except ValueError as exc:
            raise GitOriginError("source_root fora do repositório Git resolvido.") from exc
        return repo_root, root_resolved, root_rel_to_repo, lines[1], lines[2]

    repo_root, resolved_commit = _resolve_git_context(source_root, clean_ref)
    root_resolved = source_root.resolve()
    try:
        root_rel_to_repo = root_resolved.relative_to(repo_root).as_posix()
    except ValueError as exc:
        raise GitOriginError("source_root fora do repositório Git resolvido.") from exc
    tree_spec = (
        f"{resolved_commit}:"
        if root_rel_to_repo == "."
        else f"{resolved_commit}:{root_rel_to_repo}"
    )
    tree_cmd = _run_git(repo_root, "rev-parse", tree_spec)
    tree_oid = tree_cmd.stdout.strip()
    if tree_cmd.returncode != 0 or not _GIT_OID_RE.fullmatch(tree_oid):
        raise GitOriginError(f"Árvore Git da skill não encontrada: {root_rel_to_repo}")
    return repo_root, root_resolved, root_rel_to_repo, resolved_commit, tree_oid


def _git_tree_entries(
    repo_root: Path,
    commit_sha: str,
    repo_rel_paths: Sequence[str],
) -> dict[str, tuple[str, str]]:
    """Retorna {repo_rel_path: (mode, blob_oid)} via único ls-tree -z, validando na ordem."""
    unique_paths = list(dict.fromkeys(repo_rel_paths))
    if not unique_paths:
        return {}

    ls = _run_git(repo_root, "ls-tree", "-z", commit_sha, "--", *unique_paths)
    if ls.returncode != 0 or not ls.stdout:
        raise GitOriginError(
            f"Caminho ausente na árvore Git autorizada: {unique_paths[0]}"
        )

    parsed: dict[str, tuple[str, str, str]] = {}
    for entry in ls.stdout.split("\x00"):
        if not entry:
            continue
        meta, sep, returned_path = entry.partition("\t")
        if not sep:
            raise GitOriginError("Entrada Git inválida em ls-tree.")
        parts = meta.split()
        if len(parts) < 3:
            raise GitOriginError(f"Metadados Git inválidos para: {returned_path}")
        if returned_path in parsed:
            raise GitOriginError(f"Entrada Git duplicada para: {returned_path}")
        parsed[returned_path] = (parts[0], parts[1], parts[2])

    result: dict[str, tuple[str, str]] = {}
    for req_path in repo_rel_paths:
        if req_path not in parsed:
            raise GitOriginError(f"Caminho ausente na árvore Git autorizada: {req_path}")
        mode, obj_type, oid = parsed[req_path]
        if obj_type != "blob" or mode not in _REGULAR_GIT_MODES:
            raise UnsafeFileHandleError(
                f"Modo Git não regular rejeitado em N3 ({mode}/{obj_type}): {req_path}"
            )
        result[req_path] = (mode, oid)
    return result


def _git_tree_entry(repo_root: Path, commit_sha: str, repo_rel_path: str) -> tuple[str, str]:
    """Retorna (mode, blob_oid) para repo_rel_path no commit, exigindo arquivo regular."""
    return _git_tree_entries(repo_root, commit_sha, [repo_rel_path])[repo_rel_path]


def _git_read_blobs_batch(repo_root: Path, blob_oids: Sequence[str]) -> dict[str, bytes]:
    """Lê múltiplos objetos blob Git em lote via cat-file --batch (parser binário estrito)."""
    unique_oids = list(dict.fromkeys(blob_oids))
    if not unique_oids:
        return {}
    for oid in unique_oids:
        if not _GIT_OID_RE.fullmatch(oid):
            raise GitOriginError(f"OID Git inválido: {oid}")

    batch_input = ("\n".join(unique_oids) + "\n").encode("ascii")
    cat = _run_git(repo_root, "cat-file", "--batch", binary=True, input_data=batch_input)
    if cat.returncode != 0:
        raise GitOriginError("Falha ao ler objetos blob Git em lote.")

    buf = cat.stdout
    total = len(buf)
    pos = 0
    blobs: dict[str, bytes] = {}

    for expected_oid in unique_oids:
        nl = buf.find(b"\n", pos)
        if nl == -1:
            raise GitOriginError(f"Objeto blob Git indisponível ou truncado: {expected_oid}")
        try:
            hdr = buf[pos:nl].decode("ascii", errors="strict")
        except UnicodeDecodeError as exc:
            raise GitOriginError(f"Cabeçalho Git inválido para blob: {expected_oid}") from exc
        pos = nl + 1

        hdr_parts = hdr.split()
        if len(hdr_parts) != 3 or hdr_parts[0] != expected_oid or hdr_parts[1] != "blob":
            raise GitOriginError(f"Objeto blob Git indisponível ou corrompido: {expected_oid}")
        try:
            size = int(hdr_parts[2])
        except ValueError as exc:
            raise GitOriginError(f"Tamanho inválido para blob Git: {expected_oid}") from exc
        if size < 0 or pos + size >= total:
            raise GitOriginError(f"Conteúdo truncado para blob Git: {expected_oid}")

        blob_bytes = buf[pos : pos + size]
        pos += size
        if buf[pos : pos + 1] != b"\n":
            raise GitOriginError(f"Delimitador ausente após blob Git: {expected_oid}")
        pos += 1
        blobs[expected_oid] = blob_bytes

    if pos != total:
        raise GitOriginError("Bytes inesperados após leitura em lote de blobs Git.")
    return blobs


def _git_read_blob(repo_root: Path, blob_oid: str) -> bytes:
    return _git_read_blobs_batch(repo_root, [blob_oid])[blob_oid]


def _read_windows_secure(root: Path, rel_segments: list[str], max_bytes: int) -> bytes:
    """Wrapper compatível para leitura segura Win32 com conversão para UnsafeFileHandleError."""
    try:
        return _guard_read_windows_secure(root, rel_segments, max_bytes)
    except RepoRootValidationError as exc:
        raise UnsafeFileHandleError(str(exc)) from exc


def _read_regular_file_secure(root: Path, rel_segments: list[str], max_bytes: int) -> bytes:
    """Lê no máximo max_bytes bytes sem seguir symlinks ou reparse points."""
    try:
        return _guard_read_regular_file_secure(root, rel_segments, max_bytes=max_bytes)
    except FileSizeLimitExceededError as exc:
        raise ResourceTooLargeError(str(exc)) from exc
    except GuardUnsupportedPlatformError as exc:
        raise UnsupportedPlatformError(str(exc)) from exc
    except (RepoRootValidationError, OSError, ValueError) as exc:
        raise UnsafeFileHandleError(str(exc)) from exc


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

    repo_root, root_resolved, root_rel_to_repo, resolved_commit, skill_tree_oid = (
        _resolve_git_context_and_tree(source_root, commit_sha, skill_dir_rel)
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

    entries = _git_tree_entries(
        repo_root,
        resolved_commit,
        [repo_skill_md, repo_resource_path],
    )
    _, skill_md_oid = entries[repo_skill_md]
    _, blob_git_oid = entries[repo_resource_path]

    blobs = _git_read_blobs_batch(repo_root, [skill_md_oid, blob_git_oid])
    skill_md_blob = blobs[skill_md_oid]
    blob_bytes = blobs[blob_git_oid]

    # Garante que SKILL.md em disco corresponde ao blob Git do commit observado
    skill_md_disk = _read_regular_file_secure(
        root_resolved, clean_skill_path.split("/"), MAX_RESOURCE_BYTES
    )
    if skill_md_disk != skill_md_blob:
        raise IntegrityMismatchError("SKILL.md em disco diverge do commit Git verificado.")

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

    repo_root, _root_resolved, root_rel_to_repo, resolved_commit, skill_tree_oid = (
        _resolve_git_context_and_tree(source_root, commit_sha, skill_dir_rel)
    )
    repo_skill_dir = (
        skill_dir_rel
        if root_rel_to_repo == "."
        else f"{root_rel_to_repo}/{skill_dir_rel}"
    )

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
