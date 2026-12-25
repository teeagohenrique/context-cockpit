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

import ast
import ctypes
import difflib
import hashlib
import io
import os
import shutil
import stat
import subprocess
import tarfile
from collections import deque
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
TCB_VERSION = "2026-12-24.v2"
TRUSTED_TCB_PATHS: tuple[str, ...] = (
    "src/cockpit/harness",
    "src/cockpit/access",
    "src/cockpit/mcp",
    "src/cockpit/repositories",
    "src/cockpit/api",
    "src/cockpit/domain/security.py",
    "src/cockpit/domain/text_guards.py",
    "src/cockpit/services/mission_executor.py",
    "src/cockpit/services/mission_envelope.py",
    "src/cockpit/services/workspace_isolation.py",
    "src/cockpit/services/workspace_integration.py",
    "src/cockpit/services/egress_governance.py",
    "src/cockpit/services/egress_proxy.py",
    "src/cockpit/services/opencode_adapter.py",
    "src/cockpit/services/agent_gateway.py",
    "src/cockpit/services/agent_proposal.py",
    "src/cockpit/services/compiler.py",
    "src/cockpit/services/compiler_estimation.py",
    "src/cockpit/services/compiler_selection.py",
    "src/cockpit/services/governance.py",
    "src/cockpit/services/repo_root_guard.py",
    "src/cockpit/services/skill_resource_governance.py",
    "database/migrations",
    "database/schema.sql",
)
_ORACLE_SCAN_SKIP_DIRS: frozenset[str] = frozenset(
    {".git", "_sb_localappdata", "__pycache__", ".venv", "venv", "node_modules"}
)
_MAX_ORACLE_IMPORT_DEPTH = 32
_MAX_ORACLE_IMPORT_MODULES = 2000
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


@dataclass(frozen=True)
class OracleImportedModule:
    """Módulo local alcançado transitivamente a partir de raízes do oráculo."""

    rel_path: str
    roots: tuple[str, ...]
    classification: str


@dataclass(frozen=True)
class OracleAnalysisResult:
    """Resultado completo do fechamento transitivo AST do oráculo e TCB."""

    compromised_paths: tuple[str, ...]
    direct_oracle_paths: tuple[str, ...]
    tcb_paths: tuple[str, ...]
    imported_modules: tuple[OracleImportedModule, ...]
    sut_allowed_paths: tuple[str, ...]
    fail_closed_errors: tuple[str, ...]
    analysis_limitations: tuple[str, ...]
    tcb_version: str = TCB_VERSION

    @property
    def blocked(self) -> bool:
        """Retorna True se houver comprometimento de oráculo/TCB ou erro fail-closed."""
        return bool(self.compromised_paths or self.fail_closed_errors)


class _OracleFailClosedError(RuntimeError):
    """Erro de integridade ou resolução ambígua durante análise AST do oráculo."""


def _is_direct_oracle_path(norm_path: str) -> bool:
    if norm_path == ".":
        return False
    basename = norm_path.rsplit("/", 1)[-1].casefold()
    return basename in _TRUSTED_FILENAMES_CASEFOLD or any(
        is_within_path(norm_path, trusted) for trusted in TRUSTED_CHECK_PATHS
    )


def _is_tcb_path(norm_path: str) -> bool:
    if norm_path == ".":
        return False
    return any(is_within_path(norm_path, tcb) for tcb in TRUSTED_TCB_PATHS)


def _is_within_allowed_paths(
    norm_path: str, allowed_paths: Sequence[str] | None
) -> bool:
    if not allowed_paths:
        return False
    for allowed in allowed_paths:
        try:
            if is_within_path(norm_path, allowed):
                return True
        except EnvelopeValidationError:
            continue
    return False


def _is_reparse_point_win32(path: str | Path) -> bool:
    if not os.path.lexists(path):
        return False
    try:
        _assert_not_link_or_reparse(Path(path))
        return False
    except WorkspaceContainmentViolation:
        return True


def _ensure_safe_workspace_subpath(
    workspace_root: Path,
    rel_path: str,
    *,
    resolved_root: Path | None = None,
) -> Path:
    root_res = resolved_root or workspace_root.resolve(strict=True)
    cur = workspace_root
    if os.path.islink(cur) or _is_reparse_point_win32(cur):
        raise _OracleFailClosedError(f"Workspace root é symlink/reparse point: {cur}")
    for part in rel_path.split("/"):
        if not part or part in {".", ".."}:
            raise _OracleFailClosedError(f"Segmento inválido em caminho: {rel_path!r}")
        cur = cur / part
        if os.path.islink(cur) or _is_reparse_point_win32(cur):
            raise _OracleFailClosedError(
                f"Symlink ou reparse point detectado na resolução do oráculo: {rel_path}"
            )
    resolved = cur.resolve(strict=True)
    if not resolved.is_relative_to(root_res):
        raise _OracleFailClosedError(
            f"Caminho escapa do workspace após resolução: {rel_path}"
        )
    return cur


def _extract_string_literals(node: ast.AST) -> list[str] | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return [node.value]
    if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
        out: list[str] = []
        for elt in node.elts:
            if not (isinstance(elt, ast.Constant) and isinstance(elt.value, str)):
                return None
            out.append(elt.value)
        return out
    return None


def _extract_static_imports_and_limitations(
    source: str, rel_path: str
) -> tuple[list[tuple[int, str | None, list[str]]], list[str], list[str]]:
    tree = ast.parse(source, filename=rel_path)
    imports: list[tuple[int, str | None, list[str]]] = []
    pytest_plugins: list[str] = []
    limitations: list[str] = []
    import_module_aliases: set[str] = set()
    importlib_aliases: set[str] = {"importlib"}

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imports.append((0, alias.name, []))
                if alias.name == "importlib":
                    importlib_aliases.add(alias.asname or "importlib")
        elif isinstance(node, ast.ImportFrom):
            names = [a.name for a in node.names if a.name != "*"]
            imports.append((node.level, node.module, names))
            if node.level == 0 and node.module == "importlib":
                for alias in node.names:
                    if alias.name == "import_module":
                        import_module_aliases.add(alias.asname or "import_module")
        elif isinstance(node, ast.Call):
            func = node.func
            if isinstance(func, ast.Name):
                if func.id == "__import__":
                    if node.args and isinstance(node.args[0], ast.Constant) and isinstance(
                        node.args[0].value, str
                    ):
                        imports.append((0, node.args[0].value, []))
                    else:
                        limitations.append(
                            f"{rel_path}:{node.lineno}: __import__ dinâmico não literal"
                        )
                elif func.id in import_module_aliases:
                    if node.args and isinstance(node.args[0], ast.Constant) and isinstance(
                        node.args[0].value, str
                    ):
                        imports.append((0, node.args[0].value, []))
                    else:
                        limitations.append(
                            f"{rel_path}:{node.lineno}: import_module dinâmico não literal"
                        )
                elif func.id in {"exec", "eval"}:
                    limitations.append(f"{rel_path}:{node.lineno}: chamada {func.id}()")
            elif (
                isinstance(func, ast.Attribute)
                and isinstance(func.value, ast.Name)
                and func.value.id in importlib_aliases
                and func.attr == "import_module"
            ):
                if (
                    node.args
                    and isinstance(node.args[0], ast.Constant)
                    and isinstance(node.args[0].value, str)
                ):
                    imports.append((0, node.args[0].value, []))
                else:
                    limitations.append(
                        f"{rel_path}:{node.lineno}: importlib.import_module dinâmico não literal"
                    )
        elif (
            isinstance(node, ast.Attribute)
            and isinstance(node.value, ast.Name)
            and node.value.id == "sys"
            and node.attr == "meta_path"
        ):
            limitations.append(f"{rel_path}:{node.lineno}: referência a sys.meta_path")

    for stmt in tree.body:
        target_names: list[str] = []
        value_node: ast.AST | None = None
        if isinstance(stmt, ast.Assign):
            for tgt in stmt.targets:
                if isinstance(tgt, ast.Name):
                    target_names.append(tgt.id)
            value_node = stmt.value
        elif isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
            target_names.append(stmt.target.id)
            value_node = stmt.value
        if "pytest_plugins" in target_names and value_node is not None:
            lits = _extract_string_literals(value_node)
            if lits is not None:
                pytest_plugins.extend(lits)
            else:
                limitations.append(
                    f"{rel_path}:{stmt.lineno}: pytest_plugins dinâmico não literal"
                )

    return imports, pytest_plugins, limitations


def _resolve_dotted_module_in_roots(
    workspace_root: Path,
    resolved_root: Path,
    dotted_name: str,
    search_roots: tuple[tuple[str, Path], ...],
) -> list[str]:
    clean = dotted_name.strip()
    if not clean:
        return []
    parts = clean.split(".")
    if any(not p or p in {".", ".."} or "/" in p or "\\" in p or "\x00" in p for p in parts):
        raise _OracleFailClosedError(f"Nome de módulo inválido: {dotted_name!r}")

    matched_files: list[str] = []
    package_inits: list[str] = []

    for root_prefix, root_dir in search_roots:
        # Verificar __init__.py dos pacotes ancestrais
        for i in range(1, len(parts)):
            init_rel_parts = parts[:i] + ["__init__.py"]
            rel = "/".join(([root_prefix] if root_prefix else []) + init_rel_parts)
            cand = root_dir.joinpath(*init_rel_parts)
            if os.path.islink(cand) or _is_reparse_point_win32(cand) or cand.exists():
                _ensure_safe_workspace_subpath(workspace_root, rel, resolved_root=resolved_root)
                if cand.is_file():
                    package_inits.append(rel)

        mod_rel = "/".join(([root_prefix] if root_prefix else []) + parts[:-1] + [f"{parts[-1]}.py"])
        pkg_rel = "/".join(([root_prefix] if root_prefix else []) + parts + ["__init__.py"])
        mod_cand = root_dir.joinpath(*parts[:-1], f"{parts[-1]}.py")
        pkg_cand = root_dir.joinpath(*parts, "__init__.py")

        mod_exists = os.path.islink(mod_cand) or _is_reparse_point_win32(mod_cand) or mod_cand.exists()
        pkg_exists = os.path.islink(pkg_cand) or _is_reparse_point_win32(pkg_cand) or pkg_cand.exists()

        if mod_exists:
            _ensure_safe_workspace_subpath(workspace_root, mod_rel, resolved_root=resolved_root)
        if pkg_exists:
            _ensure_safe_workspace_subpath(workspace_root, pkg_rel, resolved_root=resolved_root)

        mod_is_file = mod_exists and mod_cand.is_file()
        pkg_is_file = pkg_exists and pkg_cand.is_file()
        if mod_is_file and pkg_is_file:
            raise _OracleFailClosedError(
                f"Resolução local ambígua para módulo {dotted_name!r}: {mod_rel} e {pkg_rel}"
            )
        if mod_is_file:
            matched_files.append(mod_rel)
        elif pkg_is_file:
            matched_files.append(pkg_rel)

    if len(matched_files) > 1:
        raise _OracleFailClosedError(
            f"Resolução local ambígua para módulo {dotted_name!r} em múltiplas raízes: {matched_files}"
        )
    if not matched_files:
        return []
    return list(dict.fromkeys([*package_inits, *matched_files]))


def _resolve_import_targets(
    workspace_root: Path,
    resolved_root: Path,
    importer_rel: str,
    level: int,
    module_name: str | None,
    imported_names: list[str],
    search_roots: tuple[tuple[str, Path], ...],
) -> list[str]:
    targets: list[str] = []
    if level > 0:
        # Determina pacote do arquivo importador relativo à sua raiz de busca
        rel_parts = importer_rel.split("/")
        base_root_prefix = ""
        pkg_rel_parts = rel_parts[:-1]
        if rel_parts[0] == "src" and any(rp == "src" for rp, _ in search_roots):
            base_root_prefix = "src"
            pkg_rel_parts = rel_parts[1:-1]
        up_steps = level - 1
        if up_steps > len(pkg_rel_parts):
            raise _OracleFailClosedError(
                f"Import relativo escapa do workspace em {importer_rel} (level={level})"
            )
        anchor_parts = pkg_rel_parts[: len(pkg_rel_parts) - up_steps]
        if module_name:
            anchor_parts = [*anchor_parts, *module_name.split(".")]
        scoped_roots = tuple((rp, rd) for rp, rd in search_roots if rp == base_root_prefix)
        if anchor_parts:
            base_dotted = ".".join(anchor_parts)
            targets.extend(
                _resolve_dotted_module_in_roots(
                    workspace_root, resolved_root, base_dotted, scoped_roots
                )
            )
            for name in imported_names:
                targets.extend(
                    _resolve_dotted_module_in_roots(
                        workspace_root, resolved_root, f"{base_dotted}.{name}", scoped_roots
                    )
                )
        else:
            for name in imported_names:
                targets.extend(
                    _resolve_dotted_module_in_roots(
                        workspace_root, resolved_root, name, scoped_roots
                    )
                )
        return list(dict.fromkeys(targets))

    if module_name:
        targets.extend(
            _resolve_dotted_module_in_roots(
                workspace_root, resolved_root, module_name, search_roots
            )
        )
        for name in imported_names:
            targets.extend(
                _resolve_dotted_module_in_roots(
                    workspace_root, resolved_root, f"{module_name}.{name}", search_roots
                )
            )
    return list(dict.fromkeys(targets))


def _discover_oracle_roots(
    workspace_root: Path, resolved_root: Path
) -> tuple[list[str], list[str]]:
    roots: list[str] = []
    errors: list[str] = []
    stack: list[tuple[Path, str]] = [(workspace_root, "")]
    while stack:
        cur_dir, rel_dir = stack.pop()
        try:
            entries = sorted(os.scandir(cur_dir), key=lambda e: e.name)
        except OSError as exc:
            errors.append(f"Erro ao listar diretório {rel_dir or '.'}: {exc}")
            continue
        for entry in entries:
            if entry.name in _ORACLE_SCAN_SKIP_DIRS:
                continue
            rel = f"{rel_dir}/{entry.name}" if rel_dir else entry.name
            is_link_or_reparse = entry.is_symlink() or _is_reparse_point_win32(entry.path)
            if is_link_or_reparse:
                if _is_direct_oracle_path(rel):
                    errors.append(f"Symlink/reparse point em raiz do oráculo: {rel}")
                continue
            if entry.is_dir(follow_symlinks=False):
                stack.append((Path(entry.path), rel))
            elif (
                entry.is_file(follow_symlinks=False)
                and entry.name.endswith(".py")
                and _is_direct_oracle_path(rel)
            ):
                    try:
                        _ensure_safe_workspace_subpath(
                            workspace_root, rel, resolved_root=resolved_root
                        )
                        roots.append(rel)
                    except _OracleFailClosedError as exc:
                        errors.append(str(exc))
    return sorted(set(roots)), errors


def analyze_oracle_closure(
    changed_paths: Sequence[str],
    *,
    workspace_root: Path | None = None,
    allowed_paths: Sequence[str] | None = None,
    max_depth: int = _MAX_ORACLE_IMPORT_DEPTH,
    max_modules: int = _MAX_ORACLE_IMPORT_MODULES,
) -> OracleAnalysisResult:
    """Executa detecção de alteração direta, TCB e fechamento transitivo AST do oráculo."""
    fail_closed_errors: list[str] = []
    normalized_changed: list[str] = []
    for raw in changed_paths:
        try:
            norm = normalize_workspace_relpath(raw)
            if norm != ".":
                normalized_changed.append(norm)
        except EnvelopeValidationError as exc:
            fail_closed_errors.append(f"Caminho inválido em changed_paths ({raw!r}): {exc}")

    normalized_changed = sorted(set(normalized_changed))
    direct_oracle_changed: set[str] = set()
    tcb_changed: set[str] = set()
    for norm in normalized_changed:
        if _is_direct_oracle_path(norm):
            direct_oracle_changed.add(norm)
        elif _is_tcb_path(norm):
            tcb_changed.add(norm)

    imported_reachability: dict[str, set[str]] = {}
    limitations: list[str] = []

    if workspace_root is not None:
        try:
            resolved_root = workspace_root.resolve(strict=True)
        except OSError as exc:
            fail_closed_errors.append(f"Falha ao resolver workspace_root: {exc}")
            resolved_root = None

        if resolved_root is not None:
            search_roots_list: list[tuple[str, Path]] = [("", workspace_root)]
            src_dir = workspace_root / "src"
            if src_dir.is_dir() and not os.path.islink(src_dir) and not _is_reparse_point_win32(src_dir):
                search_roots_list.append(("src", src_dir))
            search_roots = tuple(search_roots_list)

            roots, root_errors = _discover_oracle_roots(workspace_root, resolved_root)
            fail_closed_errors.extend(root_errors)

            queue: deque[tuple[str, str, int]] = deque((r, r, 0) for r in roots)
            parsed_cache: dict[str, tuple[list[str], list[str]]] = {}
            visited_pairs: set[tuple[str, str]] = set()
            visited_modules: set[str] = set()

            while queue:
                mod_rel, root_rel, depth = queue.popleft()
                if depth > max_depth:
                    fail_closed_errors.append(
                        f"Profundidade máxima de imports do oráculo excedida ({max_depth}) em {mod_rel}"
                    )
                    break
                if (mod_rel, root_rel) in visited_pairs:
                    continue
                visited_pairs.add((mod_rel, root_rel))
                visited_modules.add(mod_rel)
                if len(visited_modules) > max_modules:
                    fail_closed_errors.append(
                        f"Quantidade máxima de módulos do oráculo excedida ({max_modules})"
                    )
                    break
                imported_reachability.setdefault(mod_rel, set()).add(root_rel)

                if mod_rel not in parsed_cache:
                    try:
                        safe_path = _ensure_safe_workspace_subpath(
                            workspace_root, mod_rel, resolved_root=resolved_root
                        )
                        source_text = safe_path.read_text(encoding="utf-8-sig")
                        static_imports, plugin_refs, mod_limits = (
                            _extract_static_imports_and_limitations(source_text, mod_rel)
                        )
                        limitations.extend(mod_limits)
                        neighbors: list[str] = []
                        for level, mod_name, names in static_imports:
                            neighbors.extend(
                                _resolve_import_targets(
                                    workspace_root,
                                    resolved_root,
                                    mod_rel,
                                    level,
                                    mod_name,
                                    names,
                                    search_roots,
                                )
                            )
                        for plugin_mod in plugin_refs:
                            neighbors.extend(
                                _resolve_dotted_module_in_roots(
                                    workspace_root, resolved_root, plugin_mod, search_roots
                                )
                            )
                        parsed_cache[mod_rel] = (list(dict.fromkeys(neighbors)), mod_limits)
                    except (
                        SyntaxError,
                        UnicodeDecodeError,
                        OSError,
                        _OracleFailClosedError,
                    ) as exc:
                        fail_closed_errors.append(
                            f"Falha fail-closed ao analisar {mod_rel}: {type(exc).__name__}: {exc}"
                        )
                        parsed_cache[mod_rel] = ([], [])

                for nxt in parsed_cache[mod_rel][0]:
                    if (nxt, root_rel) not in visited_pairs:
                        queue.append((nxt, root_rel, depth + 1))

    imported_modules: list[OracleImportedModule] = []
    sut_allowed_paths: list[str] = []
    transitive_blocked: set[str] = set()

    for norm in normalized_changed:
        if norm in direct_oracle_changed:
            classification = "direct_oracle"
        elif norm in tcb_changed:
            classification = "tcb"
        elif norm in imported_reachability:
            if _is_within_allowed_paths(norm, allowed_paths):
                classification = "sut_allowed"
                sut_allowed_paths.append(norm)
            else:
                classification = "outside_allowed_paths"
                transitive_blocked.add(norm)
        else:
            continue

        imported_modules.append(
            OracleImportedModule(
                rel_path=norm,
                roots=tuple(sorted(imported_reachability.get(norm, ()))),
                classification=classification,
            )
        )

    all_compromised_raw = direct_oracle_changed | tcb_changed | transitive_blocked
    matched_by_casefold: dict[str, str] = {}
    for norm in sorted(all_compromised_raw):
        key = norm.casefold()
        if key not in matched_by_casefold:
            matched_by_casefold[key] = norm

    return OracleAnalysisResult(
        compromised_paths=tuple(sorted(matched_by_casefold.values())),
        direct_oracle_paths=tuple(sorted(direct_oracle_changed)),
        tcb_paths=tuple(sorted(tcb_changed)),
        imported_modules=tuple(imported_modules),
        sut_allowed_paths=tuple(sorted(set(sut_allowed_paths))),
        fail_closed_errors=tuple(dict.fromkeys(fail_closed_errors)),
        analysis_limitations=tuple(dict.fromkeys(limitations)),
    )


def detect_self_modified_oracle(
    changed_paths: Sequence[str],
    *,
    workspace_root: Path | None = None,
    allowed_paths: Sequence[str] | None = None,
) -> list[str]:
    """Detecta alterações no oráculo direto, na TCB ou em módulos importados fora do SUT autorizado."""
    analysis = analyze_oracle_closure(
        changed_paths,
        workspace_root=workspace_root,
        allowed_paths=allowed_paths,
    )
    return list(analysis.compromised_paths)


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
