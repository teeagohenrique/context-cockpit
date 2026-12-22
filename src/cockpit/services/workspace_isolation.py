"""Isolamento de workspace Git sem .git gravável, coleta segura de diff e enforcement de escopo (Entrega 3A).

Separa estritamente três responsabilidades:
1. Materialização (``materialize_isolated_workspace``): exporta snapshot limpo
   via ``git archive`` de um commit confiável para um diretório novo sem ``.git``.
2. Inspeção (``inspect_workspace_changes``): varre a árvore pós-execução
   rejeitando symlinks/junctions/reparse points antes de ler, obtém conteúdo
   base diretamente do ``base_commit_sha`` no repositório de referência e gera
   ``unified_diff`` determinístico + ``result_state_hash``.
3. Enforcement (``enforce_envelope_scope``): valida todas as alterações contra
   ``MissionEnvelope`` (``is_within_path`` unidirecional para
   ``allowed_write_paths``, ``paths_overlap`` bidirecional para
   ``forbidden_paths`` e ``.git``, mais ``detect_secrets``), descartando
   integralmente o patch em caso de qualquer violação.
"""

from __future__ import annotations

import ctypes
import difflib
import hashlib
import io
import os
import shutil
import stat
import subprocess
import tarfile
from collections.abc import Sequence
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from cockpit.domain.enums import MissionEnvelopeStatus
from cockpit.domain.models import MissionEnvelope
from cockpit.domain.security import SecretFinding, compute_content_hash, detect_secrets
from cockpit.services.egress_governance import (
    EgressMode,
    EgressPolicy,
    PathClassification,
    classify_path,
)
from cockpit.services.mission_envelope import (
    EnvelopeValidationError,
    normalize_workspace_relpath,
    paths_overlap,
)

DEFAULT_MAX_FILES = 5000
DEFAULT_MAX_FILE_BYTES = 5 * 1024 * 1024
DEFAULT_MAX_TOTAL_BYTES = 64 * 1024 * 1024
DEFAULT_MAX_DIFF_BYTES = 2 * 1024 * 1024
DEFAULT_GIT_TIMEOUT_SECONDS = 30.0

TRUSTED_CHECK_PATHS: tuple[str, ...] = (
    "tests",
    "conftest.py",
    "pyproject.toml",
    "pytest.ini",
    "setup.cfg",
    "ruff.toml",
    ".ruff.toml",
    "mypy.ini",
    ".mypy.ini",
    "requirements-ci.txt",
    "requirements-ci.in",
    "scripts",
    ".github/workflows",
)

TRUSTED_CHECK_FILENAMES: tuple[str, ...] = (
    "conftest.py",
    "sitecustomize.py",
    "usercustomize.py",
    "pytest.ini",
    "pyproject.toml",
    "ruff.toml",
    ".ruff.toml",
)

_TRUSTED_FILENAMES_CASEFOLD: frozenset[str] = frozenset(
    name.casefold() for name in TRUSTED_CHECK_FILENAMES
)
_RESERVED_WORKSPACE_DIRS: frozenset[str] = frozenset({".git", "_sb_localappdata"})

_FILE_ATTRIBUTE_DIRECTORY = 0x0010
_FILE_ATTRIBUTE_REPARSE_POINT = 0x0400
_INVALID_FILE_ATTRIBUTES = 0xFFFFFFFF
_FILE_SHARE_READ_ONLY = 0x00000001
_OPEN_EXISTING = 3
_FILE_FLAG_OPEN_REPARSE_POINT = 0x00200000
_FILE_TYPE_DISK = 0x0001
_INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value


class _BY_HANDLE_FILE_INFORMATION(ctypes.Structure):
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


class WorkspaceIsolationError(RuntimeError):
    """Erro base para operações de workspace isolado."""


class WorkspaceMaterializationError(WorkspaceIsolationError):
    """Falha ou violação durante a materialização do snapshot."""


class WorkspaceContainmentViolation(WorkspaceIsolationError):
    """Violação de contenção (symlink, junction, reparse point ou .git)."""


class ScopeEnforcementError(WorkspaceIsolationError):
    """Falha de pré-condição do MissionEnvelope no enforcement."""


@dataclass(frozen=True)
class FileManifestEntry:
    """Metadados imutáveis de um arquivo do snapshot base."""

    rel_path: str
    size: int
    sha256: str


@dataclass(frozen=True)
class WorkspaceManifest:
    """Manifesto verificável do workspace materializado a partir de ``base_commit_sha``."""

    repo_root: str
    base_commit_sha: str
    workspace_dir: str
    files: dict[str, FileManifestEntry]
    manifest_hash: str
    project_id: str | None = None
    mission_id: str | None = None
    envelope_id: str | None = None
    excluded_paths: tuple[str, ...] = ()


@dataclass(frozen=True)
class WorkspaceDiffResult:
    """Resultado determinístico da inspeção pós-execução no processo pai."""

    base_commit_sha: str
    created_files: tuple[str, ...]
    modified_files: tuple[str, ...]
    deleted_files: tuple[str, ...]
    unified_diff: str
    diff_truncated: bool
    result_state_hash: str
    changed_text_blobs: dict[str, str]
    project_id: str | None = None
    mission_id: str | None = None
    envelope_id: str | None = None
    excluded_paths: tuple[str, ...] = ()


@dataclass(frozen=True)
class ScopeViolation:
    """Violação individual detectada durante o enforcement do MissionEnvelope."""

    rel_path: str
    reason: str


@dataclass(frozen=True)
class ScopeEnforcementResult:
    """Resultado final do enforcement fail-closed sobre o diff coletado."""

    allowed: bool
    violations: tuple[ScopeViolation, ...]
    secret_findings: tuple[SecretFinding, ...]
    unified_diff: str
    patch_discarded: bool
    diff_truncated: bool
    created_files: tuple[str, ...]
    modified_files: tuple[str, ...]
    deleted_files: tuple[str, ...]
    result_state_hash: str


@dataclass(frozen=True)
class VerificationSnapshot:
    """Snapshot físico pré-hasheado entregue ao segundo AppContainer de verificação."""

    source_hash: str
    dest_hash: str
    file_count: int


def detect_self_modified_oracle(changed_paths: Sequence[str]) -> list[str]:
    """Detecta alterações em caminhos confiáveis de verificação (``added ∪ modified ∪ deleted``).

    Limitação epistemológica: detecta apenas alterações diretas nos caminhos classificados
    (``TRUSTED_CHECK_PATHS`` e ``TRUSTED_CHECK_FILENAMES``). Não comprova independência
    epistêmica total caso código de produção, fixtures indiretas ou dependências alterem o
    comportamento dos checks sem tocar esses caminhos.
    """
    normalized = sorted({normalize_workspace_relpath(raw) for raw in changed_paths})
    matched_by_casefold: dict[str, str] = {}
    for norm in normalized:
        if norm == ".":
            continue
        basename = norm.rsplit("/", 1)[-1].casefold()
        if basename in _TRUSTED_FILENAMES_CASEFOLD or any(
            is_within_path(norm, trusted) for trusted in TRUSTED_CHECK_PATHS
        ):
            key = norm.casefold()
            if key not in matched_by_casefold:
                matched_by_casefold[key] = norm
    return sorted(matched_by_casefold.values())


def is_within_path(changed_path: str, allowed_path: str) -> bool:
    """Retorna True se ``changed_path`` é igual ou descendente de ``allowed_path`` (casefold)."""
    norm_changed = normalize_workspace_relpath(changed_path).casefold()
    norm_allowed = normalize_workspace_relpath(allowed_path).casefold()
    if norm_allowed == ".":
        return True
    return norm_changed == norm_allowed or norm_changed.startswith(norm_allowed + "/")


def _validate_base_ref(base_ref: str) -> str:
    if not isinstance(base_ref, str) or not base_ref.strip():
        raise WorkspaceMaterializationError("base_ref não pode ser vazio.")
    cleaned = base_ref.strip()
    if cleaned.startswith("-"):
        raise WorkspaceMaterializationError(f"base_ref inválido (prefixo '-'): {base_ref!r}")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in cleaned):
        raise WorkspaceMaterializationError("base_ref não pode conter NUL ou caracteres de controle.")
    return cleaned


def _run_git_cmd(
    repo_root: Path,
    args: list[str],
    *,
    timeout_seconds: float = DEFAULT_GIT_TIMEOUT_SECONDS,
) -> bytes:
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo_root), *args],
            capture_output=True,
            shell=False,
            timeout=timeout_seconds,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise WorkspaceIsolationError(f"Falha ao executar git {args!r}: {exc}") from exc

    if proc.returncode != 0:
        stderr_msg = proc.stderr.decode("utf-8", errors="replace").strip()
        raise WorkspaceIsolationError(
            f"Comando git {args!r} falhou (exit={proc.returncode}): {stderr_msg}"
        )
    return proc.stdout


def _assert_not_link_or_reparse(path: Path) -> None:
    if os.path.islink(path):
        raise WorkspaceContainmentViolation(f"Symlink rejeitado em {path}")
    if os.name == "nt":
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        attrs = kernel32.GetFileAttributesW(str(path))
        if attrs == _INVALID_FILE_ATTRIBUTES:
            raise WorkspaceContainmentViolation(
                f"GetFileAttributesW falhou em {path}: winerr={ctypes.get_last_error()}"
            )
        if attrs & _FILE_ATTRIBUTE_REPARSE_POINT:
            raise WorkspaceContainmentViolation(f"Reparse point/junction rejeitado em {path}")


def _read_regular_file_no_follow(path: Path, max_bytes: int) -> bytes:
    """Lê arquivo regular sem seguir symlinks/reparse points."""
    _assert_not_link_or_reparse(path)

    if os.name == "nt":
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateFileW.restype = wintypes.HANDLE
        handle = kernel32.CreateFileW(
            str(path),
            0x80000000,  # GENERIC_READ
            _FILE_SHARE_READ_ONLY,
            None,
            _OPEN_EXISTING,
            _FILE_FLAG_OPEN_REPARSE_POINT,
            None,
        )
        if handle is None or handle == _INVALID_HANDLE_VALUE:
            raise WorkspaceContainmentViolation(
                f"CreateFileW falhou em {path}: winerr={ctypes.get_last_error()}"
            )
        try:
            if kernel32.GetFileType(handle) != _FILE_TYPE_DISK:
                raise WorkspaceContainmentViolation(
                    f"Handle aberto não é arquivo em disco: {path}"
                )
            info = _BY_HANDLE_FILE_INFORMATION()
            if not kernel32.GetFileInformationByHandle(handle, ctypes.byref(info)):
                raise WorkspaceContainmentViolation(
                    f"GetFileInformationByHandle falhou em {path}: winerr={ctypes.get_last_error()}"
                )
            if info.dwFileAttributes & (_FILE_ATTRIBUTE_REPARSE_POINT | _FILE_ATTRIBUTE_DIRECTORY):
                raise WorkspaceContainmentViolation(
                    f"Handle aberto aponta para reparse point ou diretório: {path}"
                )
            if info.nNumberOfLinks > 1:
                raise WorkspaceContainmentViolation(
                    f"Hardlink rejeitado no workspace (nNumberOfLinks={info.nNumberOfLinks}): {path}"
                )
            chunks: list[bytes] = []
            total = 0
            buf = ctypes.create_string_buffer(65536)
            bytes_read = wintypes.DWORD()
            while True:
                ok = kernel32.ReadFile(handle, buf, len(buf), ctypes.byref(bytes_read), None)
                if not ok:
                    raise WorkspaceIsolationError(
                        f"ReadFile falhou em {path}: winerr={ctypes.get_last_error()}"
                    )
                if bytes_read.value == 0:
                    break
                total += bytes_read.value
                if total > max_bytes:
                    raise WorkspaceIsolationError(
                        f"Arquivo {path} excede limite max_file_bytes={max_bytes}"
                    )
                chunks.append(buf.raw[: bytes_read.value])
            return b"".join(chunks)
        finally:
            kernel32.CloseHandle(handle)

    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise WorkspaceContainmentViolation(f"Arquivo não regular rejeitado: {path}")
        if st.st_nlink > 1:
            raise WorkspaceContainmentViolation(
                f"Hardlink rejeitado no workspace (st_nlink={st.st_nlink}): {path}"
            )
        if st.st_size > max_bytes:
            raise WorkspaceIsolationError(f"Arquivo {path} excede max_file_bytes={max_bytes}")
        data = os.read(fd, max_bytes + 1)
        if len(data) > max_bytes:
            raise WorkspaceIsolationError(f"Arquivo {path} excede max_file_bytes={max_bytes}")
        return data
    finally:
        os.close(fd)


def _decode_for_secret_scan(content: bytes, rel_path: str) -> str:
    """Decodifica bytes estritamente (UTF-8 ou UTF-16 com BOM); falha fechado em binário."""
    if content.startswith((b"\xff\xfe", b"\xfe\xff")):
        try:
            return content.decode("utf-16")
        except UnicodeDecodeError as exc:
            raise WorkspaceMaterializationError(
                f"Conteúdo UTF-16 inválido bloqueado na inspeção de segredos: {rel_path!r}"
            ) from exc

    if _is_binary_bytes(content):
        raise WorkspaceMaterializationError(
            f"Conteúdo binário ou não inspecionável bloqueado na inspeção de segredos: {rel_path!r}"
        )

    try:
        return content.decode("utf-8", errors="strict")
    except UnicodeDecodeError as exc:
        raise WorkspaceMaterializationError(
            f"Codificação não suportada bloqueada na inspeção de segredos: {rel_path!r}"
        ) from exc


def _cleanup_workspace_dir(workspace_dir: Path) -> None:
    """Remove ``workspace_dir`` tratando arquivos somente leitura; nunca silencia falhas."""
    if not workspace_dir.exists():
        return

    def _on_exc(func: Any, path: str, exc: BaseException) -> None:
        if isinstance(exc, PermissionError):
            os.chmod(path, stat.S_IWRITE)
            func(path)
            return
        raise exc

    shutil.rmtree(workspace_dir, onexc=_on_exc)
    if workspace_dir.exists():
        raise OSError(f"Diretório temporário permaneceu após tentativa de remoção: {workspace_dir}")


def _assert_envelope_ready_for_workspace(envelope: MissionEnvelope) -> None:
    if envelope.status not in {
        MissionEnvelopeStatus.AUTHORIZED,
        MissionEnvelopeStatus.DISPATCHED,
    }:
        raise ScopeEnforcementError(
            f"MissionEnvelope {envelope.id} em status {envelope.status.value!r} não autorizado para workspace."
        )
    if not envelope.verify_integrity():
        raise ScopeEnforcementError(
            f"Falha de integridade: envelope_hash de {envelope.id} diverge do conteúdo."
        )


def materialize_isolated_workspace(
    repo_root: Path,
    base_ref: str,
    workspace_dir: Path,
    *,
    envelope: MissionEnvelope | None = None,
    egress_policy: EgressPolicy | None = None,
    inspect_secrets: bool = False,
    secret_scanner: Any = detect_secrets,
    max_files: int = DEFAULT_MAX_FILES,
    max_file_bytes: int = DEFAULT_MAX_FILE_BYTES,
    max_total_bytes: int = DEFAULT_MAX_TOTAL_BYTES,
    git_timeout_seconds: float = DEFAULT_GIT_TIMEOUT_SECONDS,
) -> WorkspaceManifest:
    """Exporta snapshot limpo de ``base_ref`` via ``git archive`` para ``workspace_dir`` sem ``.git``.

    Exclui fisicamente ``forbidden_paths`` (sempre) e ``restricted_paths`` (quando
    ``egress_policy.mode == CLOUD_ALLOWLISTED``) antes da extração em disco, e
    executa inspeção fail-closed de segredos quando habilitada.
    """
    if envelope is not None:
        _assert_envelope_ready_for_workspace(envelope)

    if not repo_root.is_dir():
        raise WorkspaceMaterializationError(f"Repositório de referência inexistente: {repo_root}")
    if workspace_dir.exists():
        raise WorkspaceMaterializationError(
            f"Diretório de destino já existe (deve ser novo): {workspace_dir}"
        )

    cleaned_ref = _validate_base_ref(base_ref)
    try:
        commit_bytes = _run_git_cmd(
            repo_root,
            ["rev-parse", "--verify", f"{cleaned_ref}^{{commit}}"],
            timeout_seconds=git_timeout_seconds,
        )
    except WorkspaceIsolationError as exc:
        raise WorkspaceMaterializationError(str(exc)) from exc
    commit_sha = commit_bytes.decode("utf-8", errors="strict").strip()

    try:
        archive_bytes = _run_git_cmd(
            repo_root,
            ["archive", "--format=tar", commit_sha],
            timeout_seconds=git_timeout_seconds,
        )
    except WorkspaceIsolationError as exc:
        raise WorkspaceMaterializationError(str(exc)) from exc

    workspace_dir.parent.mkdir(parents=True, exist_ok=True)
    _assert_not_link_or_reparse(workspace_dir.parent)
    os.mkdir(workspace_dir)
    _assert_not_link_or_reparse(workspace_dir)

    manifest_files: dict[str, FileManifestEntry] = {}
    excluded_paths: list[str] = []
    seen_casefold: set[str] = set()
    total_bytes = 0

    forbidden_rules: tuple[str, ...] = tuple(
        list(envelope.forbidden_paths if envelope is not None else ())
        + list(egress_policy.forbidden_paths if egress_policy is not None else ())
    )
    restricted_rules: tuple[str, ...] = (
        tuple(egress_policy.restricted_paths) if egress_policy is not None else ()
    )
    exclude_restricted = (
        egress_policy is not None and egress_policy.mode == EgressMode.CLOUD_ALLOWLISTED
    )
    should_scan_secrets = inspect_secrets or exclude_restricted

    try:
        with tarfile.open(fileobj=io.BytesIO(archive_bytes), mode="r:") as tf:
            for member in tf.getmembers():
                raw_name = member.name
                if raw_name in ("", ".", "./"):
                    continue
                if member.issym() or member.islnk():
                    raise WorkspaceMaterializationError(
                        f"Link simbólico/hardlink rejeitado no snapshot: {raw_name!r}"
                    )
                if not (member.isreg() or member.isdir()):
                    raise WorkspaceMaterializationError(
                        f"Entrada especial não permitida no snapshot: {raw_name!r}"
                    )

                try:
                    norm_rel = normalize_workspace_relpath(raw_name)
                except EnvelopeValidationError as exc:
                    raise WorkspaceMaterializationError(str(exc)) from exc

                if norm_rel == ".":
                    continue

                lowered = norm_rel.casefold()
                if lowered == ".git" or lowered.startswith(".git/"):
                    raise WorkspaceMaterializationError(
                        f"Entrada '.git' proibida no workspace isolado: {raw_name!r}"
                    )
                if lowered in seen_casefold:
                    raise WorkspaceMaterializationError(
                        f"Colisão case-insensitive de caminho no snapshot: {norm_rel!r}"
                    )
                seen_casefold.add(lowered)

                classification = classify_path(
                    norm_rel,
                    forbidden_paths=forbidden_rules,
                    restricted_paths=restricted_rules,
                )
                if classification == PathClassification.FORBIDDEN or (
                    exclude_restricted
                    and classification == PathClassification.LOCAL_ONLY_RESTRICTED
                ):
                    if not member.isdir():
                        excluded_paths.append(norm_rel)
                    continue

                if envelope is not None:
                    if member.isdir():
                        if not any(
                            is_within_path(norm_rel, r) or is_within_path(r, norm_rel)
                            for r in envelope.allowed_read_paths
                        ):
                            continue
                    elif not any(
                        is_within_path(norm_rel, r) for r in envelope.allowed_read_paths
                    ):
                        continue

                dest_path = workspace_dir.joinpath(*norm_rel.split("/"))
                if member.isdir():
                    dest_path.mkdir(parents=True, exist_ok=True)
                    _assert_not_link_or_reparse(dest_path)
                    continue

                if len(manifest_files) >= max_files:
                    raise WorkspaceMaterializationError(
                        f"Snapshot excede limite max_files={max_files}."
                    )
                if member.size > max_file_bytes:
                    raise WorkspaceMaterializationError(
                        f"Arquivo {norm_rel!r} excede max_file_bytes={max_file_bytes}."
                    )
                total_bytes += member.size
                if total_bytes > max_total_bytes:
                    raise WorkspaceMaterializationError(
                        f"Snapshot excede max_total_bytes={max_total_bytes}."
                    )

                extracted = tf.extractfile(member)
                if extracted is None:
                    raise WorkspaceMaterializationError(f"Falha ao extrair {norm_rel!r}")
                content = extracted.read()
                if len(content) != member.size:
                    raise WorkspaceMaterializationError(
                        f"Tamanho divergente ao extrair {norm_rel!r}."
                    )

                if should_scan_secrets:
                    text = _decode_for_secret_scan(content, norm_rel)
                    try:
                        findings = secret_scanner(text, f"workspace_file:{norm_rel}")
                    except Exception as exc:
                        raise WorkspaceMaterializationError(
                            f"Falha na inspeção de segredos durante materialização de {norm_rel!r}."
                        ) from exc
                    if findings:
                        raise WorkspaceMaterializationError(
                            f"Segredo detectado durante materialização de {norm_rel!r} ({findings[0].rule_name})."
                        )

                dest_path.parent.mkdir(parents=True, exist_ok=True)
                _assert_not_link_or_reparse(dest_path.parent)
                dest_path.write_bytes(content)

                digest = hashlib.sha256(content).hexdigest()
                manifest_files[norm_rel] = FileManifestEntry(
                    rel_path=norm_rel,
                    size=len(content),
                    sha256=digest,
                )

        manifest_project_id = envelope.project_id if envelope is not None else None
        manifest_mission_id = envelope.mission_id if envelope is not None else None
        manifest_envelope_id = envelope.id if envelope is not None else None
        excluded_sorted = tuple(sorted(set(excluded_paths)))

        manifest_hash = _compute_manifest_hash(
            base_commit_sha=commit_sha,
            files=manifest_files,
            project_id=manifest_project_id,
            mission_id=manifest_mission_id,
            envelope_id=manifest_envelope_id,
            excluded_paths=excluded_sorted,
        )
    except Exception as orig_exc:
        try:
            _cleanup_workspace_dir(workspace_dir)
        except Exception as cleanup_exc:
            raise WorkspaceMaterializationError(
                f"{orig_exc} [cleanup_failed: {type(cleanup_exc).__name__}: {cleanup_exc}]"
            ) from orig_exc
        raise

    return WorkspaceManifest(
        repo_root=str(repo_root),
        base_commit_sha=commit_sha,
        workspace_dir=str(workspace_dir),
        files=manifest_files,
        manifest_hash=manifest_hash,
        project_id=manifest_project_id,
        mission_id=manifest_mission_id,
        envelope_id=manifest_envelope_id,
        excluded_paths=excluded_sorted,
    )


def _compute_manifest_hash(
    *,
    base_commit_sha: str,
    files: dict[str, FileManifestEntry],
    project_id: str | None,
    mission_id: str | None,
    envelope_id: str | None,
    excluded_paths: tuple[str, ...] = (),
) -> str:
    payload: dict[str, Any] = {
        "base_commit_sha": base_commit_sha,
        "project_id": project_id,
        "mission_id": mission_id,
        "envelope_id": envelope_id,
        "files": {
            k: {"size": v.size, "sha256": v.sha256}
            for k, v in sorted(files.items())
        },
    }
    if excluded_paths:
        payload["excluded_paths"] = list(excluded_paths)
    return compute_content_hash(payload)


def verify_manifest_integrity(manifest: WorkspaceManifest) -> bool:
    """Verifica se ``manifest.manifest_hash`` confere com o conteúdo do manifesto."""
    if not manifest.manifest_hash:
        return False
    expected = _compute_manifest_hash(
        base_commit_sha=manifest.base_commit_sha,
        files=manifest.files,
        project_id=manifest.project_id,
        mission_id=manifest.mission_id,
        envelope_id=manifest.envelope_id,
        excluded_paths=manifest.excluded_paths,
    )
    return manifest.manifest_hash == expected


def compute_workspace_state_hash(files: dict[str, bytes]) -> str:
    """Calcula hash canônico determinístico do conjunto de arquivos regulares do workspace.

    Diretórios vazios não são representados no hash de estado (semântica preservada de
    ``inspect_workspace_changes``).
    """
    return compute_content_hash(
        {
            rel: hashlib.sha256(data).hexdigest()
            for rel, data in sorted(files.items())
        }
    )


def _is_reserved_component(norm_rel: str) -> bool:
    return any(part.casefold() in _RESERVED_WORKSPACE_DIRS for part in norm_rel.split("/"))


def _collect_workspace_files(
    workspace_dir: Path,
    *,
    max_file_bytes: int = DEFAULT_MAX_FILE_BYTES,
) -> dict[str, bytes]:
    _assert_not_link_or_reparse(workspace_dir)
    if not workspace_dir.is_dir():
        raise WorkspaceContainmentViolation(f"Workspace ausente ou inválido: {workspace_dir}")

    current_files: dict[str, bytes] = {}
    seen_casefold: set[str] = set()

    for root, dirs, files in os.walk(workspace_dir, topdown=True, followlinks=False):
        root_path = Path(root)
        _assert_not_link_or_reparse(root_path)

        for dname in dirs:
            dpath = root_path / dname
            _assert_not_link_or_reparse(dpath)
            rel_dir = dpath.relative_to(workspace_dir).as_posix()
            norm_dir = normalize_workspace_relpath(rel_dir)
            if _is_reserved_component(norm_dir):
                raise WorkspaceContainmentViolation(
                    f"Diretório reservado não permitido no workspace: {rel_dir!r}"
                )

        for fname in files:
            fpath = root_path / fname
            rel_file = fpath.relative_to(workspace_dir).as_posix()
            try:
                norm_rel = normalize_workspace_relpath(rel_file)
            except EnvelopeValidationError as exc:
                raise WorkspaceContainmentViolation(str(exc)) from exc

            if _is_reserved_component(norm_rel):
                raise WorkspaceContainmentViolation(
                    f"Arquivo reservado não permitido no workspace: {norm_rel!r}"
                )
            lowered = norm_rel.casefold()
            if lowered in seen_casefold:
                raise WorkspaceContainmentViolation(
                    f"Colisão case-insensitive no workspace: {norm_rel!r}"
                )
            seen_casefold.add(lowered)
            current_files[norm_rel] = _read_regular_file_no_follow(fpath, max_file_bytes)

    return current_files


def _write_regular_file_exclusive(dest_path: Path, data: bytes) -> None:
    """Cria e grava arquivo regular exclusivamente sem seguir links ou sobrescrever."""
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    if hasattr(os, "O_BINARY"):
        flags |= os.O_BINARY
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    fd = os.open(dest_path, flags, 0o644)
    try:
        view = memoryview(data)
        written = 0
        while written < len(data):
            n = os.write(fd, view[written:])
            if n <= 0:
                raise WorkspaceMaterializationError(
                    f"Falha ao gravar arquivo de snapshot: {dest_path}"
                )
            written += n
    finally:
        os.close(fd)


def materialize_verification_snapshot(
    source_dir: Path,
    dest_dir: Path,
    *,
    expected_state_hash: str | None = None,
    max_files: int = DEFAULT_MAX_FILES,
    max_file_bytes: int = DEFAULT_MAX_FILE_BYTES,
    max_total_bytes: int = DEFAULT_MAX_TOTAL_BYTES,
) -> VerificationSnapshot:
    """Materializa cópia física pré-hasheada e verificada de ``source_dir`` para ``dest_dir``."""
    if expected_state_hash is not None and not expected_state_hash.strip():
        raise WorkspaceMaterializationError("expected_state_hash não pode ser vazio.")

    source_files = _collect_workspace_files(source_dir, max_file_bytes=max_file_bytes)
    if len(source_files) > max_files:
        raise WorkspaceMaterializationError(f"Snapshot excede limite max_files={max_files}.")
    if sum(len(b) for b in source_files.values()) > max_total_bytes:
        raise WorkspaceMaterializationError(
            f"Snapshot excede max_total_bytes={max_total_bytes}."
        )

    source_hash = compute_workspace_state_hash(source_files)
    if expected_state_hash is not None and source_hash != expected_state_hash:
        raise WorkspaceMaterializationError(
            f"Divergência de hash do snapshot antes da materialização: "
            f"esperado={expected_state_hash}, observado={source_hash}."
        )

    dest_parent = dest_dir.parent
    if not dest_parent.exists():
        raise WorkspaceMaterializationError(
            f"Diretório pai do destino não existe: {dest_parent}"
        )
    _assert_not_link_or_reparse(dest_parent)

    if dest_dir.exists() or os.path.lexists(dest_dir):
        _assert_not_link_or_reparse(dest_dir)
        if not dest_dir.is_dir():
            raise WorkspaceMaterializationError(
                f"Destino de verificação não é diretório: {dest_dir}"
            )
        if any(dest_dir.iterdir()):
            raise WorkspaceMaterializationError(
                f"Diretório de verificação deve estar vazio antes da cópia: {dest_dir}"
            )
    else:
        os.mkdir(dest_dir)
        _assert_not_link_or_reparse(dest_dir)

    for rel_path, content in sorted(source_files.items()):
        parts = rel_path.split("/")
        cur = dest_dir
        for part in parts[:-1]:
            cur = cur / part
            if cur.exists() or os.path.lexists(cur):
                _assert_not_link_or_reparse(cur)
                if not cur.is_dir():
                    raise WorkspaceContainmentViolation(
                        f"Componente pai não é diretório em {cur}"
                    )
            else:
                os.mkdir(cur)
                _assert_not_link_or_reparse(cur)
        target_file = cur / parts[-1]
        if target_file.exists() or os.path.lexists(target_file):
            raise WorkspaceMaterializationError(
                f"Arquivo de destino já existe (sobrescrita proibida): {target_file}"
            )
        _write_regular_file_exclusive(target_file, content)

    dest_files = _collect_workspace_files(dest_dir, max_file_bytes=max_file_bytes)
    dest_hash = compute_workspace_state_hash(dest_files)
    if dest_hash != source_hash:
        raise WorkspaceMaterializationError(
            f"Divergência de hash após materialização do snapshot: "
            f"origem={source_hash}, destino={dest_hash}."
        )
    if expected_state_hash is not None and dest_hash != expected_state_hash:
        raise WorkspaceMaterializationError(
            f"Divergência de hash do destino contra expected_state_hash: "
            f"esperado={expected_state_hash}, destino={dest_hash}."
        )

    return VerificationSnapshot(
        source_hash=source_hash,
        dest_hash=dest_hash,
        file_count=len(dest_files),
    )


def hash_verification_workspace(
    workspace_dir: Path,
    *,
    max_file_bytes: int = DEFAULT_MAX_FILE_BYTES,
) -> str:
    """Recalcula o hash canônico de ``workspace_dir`` sem seguir links ou ignorar arquivos."""
    files = _collect_workspace_files(workspace_dir, max_file_bytes=max_file_bytes)
    return compute_workspace_state_hash(files)


def verify_workspace_bytes_integrity(manifest: WorkspaceManifest) -> bool:
    """Revalida os bytes efetivos no disco contra ``manifest`` antes do consumo.

    Limites explícitos:
    - Esta verificação reduz, mas NÃO elimina, a janela TOCTOU entre a checagem e
      a leitura/uso posterior no disco, nem isola o workspace contra outros processos
      sob o mesmo usuário do sistema operacional.
    - No Micro-commit 3, o consumidor deve revalidar imediatamente antes do despacho.
    """
    if not verify_manifest_integrity(manifest):
        return False
    ws_dir = Path(manifest.workspace_dir)
    try:
        actual_files = _collect_workspace_files(ws_dir)
    except WorkspaceIsolationError:
        return False

    if set(actual_files.keys()) != set(manifest.files.keys()):
        return False

    for rel, entry in manifest.files.items():
        actual_bytes = actual_files[rel]
        if len(actual_bytes) != entry.size:
            return False
        if hashlib.sha256(actual_bytes).hexdigest() != entry.sha256:
            return False
    return True


def _is_binary_bytes(data: bytes) -> bool:
    if b"\x00" in data:
        return True
    try:
        data.decode("utf-8")
        return False
    except UnicodeDecodeError:
        return True


def _read_base_blob_from_git(
    repo_root: Path,
    base_commit_sha: str,
    rel_path: str,
    *,
    timeout_seconds: float,
) -> bytes:
    return _run_git_cmd(
        repo_root,
        ["show", f"{base_commit_sha}:{rel_path}"],
        timeout_seconds=timeout_seconds,
    )


def inspect_workspace_changes(
    manifest: WorkspaceManifest,
    *,
    max_file_bytes: int = DEFAULT_MAX_FILE_BYTES,
    max_diff_bytes: int = DEFAULT_MAX_DIFF_BYTES,
    git_timeout_seconds: float = DEFAULT_GIT_TIMEOUT_SECONDS,
) -> WorkspaceDiffResult:
    """Inspeciona ``workspace_dir`` sem seguir links e gera diff determinístico."""
    if not verify_manifest_integrity(manifest):
        raise WorkspaceMaterializationError(
            "Falha de integridade: manifest_hash diverge dos metadados do workspace."
        )

    workspace_dir = Path(manifest.workspace_dir)
    repo_root = Path(manifest.repo_root)

    _assert_not_link_or_reparse(workspace_dir)
    if not workspace_dir.is_dir():
        raise WorkspaceContainmentViolation(f"Workspace ausente ou inválido: {workspace_dir}")

    current_files: dict[str, bytes] = {}
    seen_casefold: set[str] = set()

    for root, dirs, files in os.walk(workspace_dir, topdown=True, followlinks=False):
        root_path = Path(root)
        _assert_not_link_or_reparse(root_path)

        for dname in dirs:
            dpath = root_path / dname
            _assert_not_link_or_reparse(dpath)
            rel_dir = dpath.relative_to(workspace_dir).as_posix()
            norm_dir = normalize_workspace_relpath(rel_dir)
            if _is_reserved_component(norm_dir):
                raise WorkspaceContainmentViolation(
                    f"Diretório reservado não permitido no workspace: {rel_dir!r}"
                )

        for fname in files:
            fpath = root_path / fname
            rel_file = fpath.relative_to(workspace_dir).as_posix()
            try:
                norm_rel = normalize_workspace_relpath(rel_file)
            except EnvelopeValidationError as exc:
                raise WorkspaceContainmentViolation(str(exc)) from exc

            if _is_reserved_component(norm_rel):
                raise WorkspaceContainmentViolation(
                    f"Arquivo reservado não permitido no workspace: {norm_rel!r}"
                )
            lowered = norm_rel.casefold()
            if lowered in seen_casefold:
                raise WorkspaceContainmentViolation(
                    f"Colisão case-insensitive pós-execução: {norm_rel!r}"
                )
            seen_casefold.add(lowered)
            current_files[norm_rel] = _read_regular_file_no_follow(fpath, max_file_bytes)

    base_keys = set(manifest.files.keys())
    curr_keys = set(current_files.keys())

    created = sorted(curr_keys - base_keys)
    deleted = sorted(base_keys - curr_keys)
    modified = sorted(
        k
        for k in (base_keys & curr_keys)
        if hashlib.sha256(current_files[k]).hexdigest() != manifest.files[k].sha256
    )

    diff_chunks: list[str] = []
    changed_text_blobs: dict[str, str] = {}

    for rel in sorted([*created, *modified, *deleted]):
        if rel in created:
            old_bytes = b""
            new_bytes = current_files[rel]
            old_label = "/dev/null"
            new_label = f"b/{rel}"
        elif rel in deleted:
            old_bytes = _read_base_blob_from_git(
                repo_root,
                manifest.base_commit_sha,
                rel,
                timeout_seconds=git_timeout_seconds,
            )
            new_bytes = b""
            old_label = f"a/{rel}"
            new_label = "/dev/null"
        else:
            old_bytes = _read_base_blob_from_git(
                repo_root,
                manifest.base_commit_sha,
                rel,
                timeout_seconds=git_timeout_seconds,
            )
            new_bytes = current_files[rel]
            old_label = f"a/{rel}"
            new_label = f"b/{rel}"

        if (rel in created or rel in modified) and not _is_binary_bytes(new_bytes):
            changed_text_blobs[rel] = new_bytes.decode("utf-8")

        if _is_binary_bytes(old_bytes) or _is_binary_bytes(new_bytes):
            diff_chunks.append(f"Binary files {old_label} and {new_label} differ\n")
            continue

        old_lines = old_bytes.decode("utf-8").splitlines(keepends=True)
        new_lines = new_bytes.decode("utf-8").splitlines(keepends=True)
        patch = "".join(
            difflib.unified_diff(old_lines, new_lines, fromfile=old_label, tofile=new_label)
        )
        if patch:
            diff_chunks.append(patch)

    full_diff = "".join(diff_chunks)
    diff_bytes = full_diff.encode("utf-8")
    diff_truncated = False
    if len(diff_bytes) > max_diff_bytes:
        diff_truncated = True
        full_diff = diff_bytes[:max_diff_bytes].decode("utf-8", errors="ignore")

    result_state_hash = compute_workspace_state_hash(current_files)

    return WorkspaceDiffResult(
        base_commit_sha=manifest.base_commit_sha,
        created_files=tuple(created),
        modified_files=tuple(modified),
        deleted_files=tuple(deleted),
        unified_diff=full_diff,
        diff_truncated=diff_truncated,
        result_state_hash=result_state_hash,
        changed_text_blobs=changed_text_blobs,
        project_id=manifest.project_id,
        mission_id=manifest.mission_id,
        envelope_id=manifest.envelope_id,
    )


def enforce_envelope_scope(
    envelope: MissionEnvelope,
    diff_result: WorkspaceDiffResult,
) -> ScopeEnforcementResult:
    """Valida todas as alterações contra ``MissionEnvelope`` e descarta patch em violações."""
    _assert_envelope_ready_for_workspace(envelope)

    if diff_result.project_id is not None and diff_result.project_id != envelope.project_id:
        raise ScopeEnforcementError(
            f"Diff vinculado a outro projeto ({diff_result.project_id!r} != {envelope.project_id!r})."
        )
    if diff_result.mission_id is not None and diff_result.mission_id != envelope.mission_id:
        raise ScopeEnforcementError(
            f"Diff vinculado a outra missão ({diff_result.mission_id!r} != {envelope.mission_id!r})."
        )
    if diff_result.envelope_id is not None and diff_result.envelope_id != envelope.id:
        raise ScopeEnforcementError(
            f"Diff vinculado a outro envelope ({diff_result.envelope_id!r} != {envelope.id!r})."
        )

    violations: list[ScopeViolation] = []
    if diff_result.diff_truncated:
        violations.append(
            ScopeViolation(
                rel_path="*",
                reason="Diff excedeu max_diff_bytes e foi truncado; patch parcial rejeitado fail-closed.",
            )
        )

    all_changed = sorted(
        {*diff_result.created_files, *diff_result.modified_files, *diff_result.deleted_files}
    )

    for rel in all_changed:
        try:
            norm_rel = normalize_workspace_relpath(rel)
        except EnvelopeValidationError as exc:
            violations.append(ScopeViolation(rel_path=rel, reason=str(exc)))
            continue

        lowered = norm_rel.casefold()
        if lowered == ".git" or lowered.startswith(".git/"):
            violations.append(
                ScopeViolation(rel_path=norm_rel, reason="Alteração em '.git' é proibida.")
            )
            continue

        if any(paths_overlap(norm_rel, f_path) for f_path in envelope.forbidden_paths):
            violations.append(
                ScopeViolation(
                    rel_path=norm_rel,
                    reason="Caminho colide com forbidden_paths do MissionEnvelope.",
                )
            )
            continue

        if not envelope.allowed_write_paths or not any(
            is_within_path(norm_rel, allowed) for allowed in envelope.allowed_write_paths
        ):
            violations.append(
                ScopeViolation(
                    rel_path=norm_rel,
                    reason="Caminho fora de allowed_write_paths do MissionEnvelope.",
                )
            )

    secret_findings: list[SecretFinding] = []
    for rel, text in sorted(diff_result.changed_text_blobs.items()):
        secret_findings.extend(detect_secrets(text, field_path=f"file:{rel}"))

    has_violation = bool(violations or secret_findings)
    return ScopeEnforcementResult(
        allowed=not has_violation,
        violations=tuple(violations),
        secret_findings=tuple(secret_findings),
        unified_diff="" if has_violation else diff_result.unified_diff,
        patch_discarded=has_violation,
        diff_truncated=diff_result.diff_truncated,
        created_files=diff_result.created_files,
        modified_files=diff_result.modified_files,
        deleted_files=diff_result.deleted_files,
        result_state_hash=diff_result.result_state_hash,
    )
