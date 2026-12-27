"""Recuperador estrutural AST Python read-only e validador de âncoras (fora da TCB)."""

from __future__ import annotations

import ast
import fnmatch
import os
import subprocess
from collections import deque
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, field_validator

from cockpit.domain.enums import ExternalCandidateType, ValidityState
from cockpit.domain.models import ExternalContextCandidate
from cockpit.domain.security import compute_content_hash, detect_secrets
from cockpit.export.renderer import CharDiv4Estimator, TokenEstimator
from cockpit.retrieval.task_signals import TaskSignals
from cockpit.services.mission_envelope import (
    EnvelopeValidationError,
    normalize_workspace_relpath,
    paths_overlap,
)
from cockpit.services.repo_root_guard import (
    FileSizeLimitExceededError,
    RepoRootValidationError,
    is_symlink_or_reparse_point,
    read_regular_file_secure,
    validate_trusted_source_root,
)
from cockpit.services.workspace_isolation import is_within_path

_SENSITIVE_DIR_SEGMENTS: frozenset[str] = frozenset(
    {".git", "node_modules", ".venv", "venv", "__pycache__"}
)
_SENSITIVE_FILE_PATTERNS: tuple[str, ...] = (
    ".env",
    ".env.*",
    "*.pem",
    "*.key",
    "*.p12",
    "*.pfx",
    "*.db",
    "*.sqlite",
    "*.sqlite3",
)


def _require_int_ge(value: Any, field_name: str, minimum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise ValueError(f"{field_name} deve ser inteiro >= {minimum} (bool não permitido).")
    return value


class RetrievalLimits(BaseModel):
    """Limites duros fail-closed para inspeção AST e emissão de candidatos."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    max_files: int = 8
    max_file_bytes: int = 131_072
    max_symbols: int = 16
    max_import_depth: int = 1
    max_total_tokens: int = 2400

    @field_validator("max_files", "max_file_bytes", "max_symbols", "max_total_tokens", mode="before")
    @classmethod
    def _validate_positive_int(cls, v: Any, info: Any) -> int:
        return _require_int_ge(v, info.field_name, 1)

    @field_validator("max_import_depth", mode="before")
    @classmethod
    def _validate_nonneg_int(cls, v: Any) -> int:
        return _require_int_ge(v, "max_import_depth", 0)


class RetrievalScope(BaseModel):
    """Escopo normalizado de leitura permitida e caminhos proibidos."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    allowed_read_paths: tuple[str, ...] = ()
    forbidden_paths: tuple[str, ...] = ()

    @field_validator("allowed_read_paths", "forbidden_paths", mode="before")
    @classmethod
    def _validate_relpaths(cls, v: Any, info: Any) -> tuple[str, ...]:
        if isinstance(v, (str, bytes)) or not isinstance(v, (tuple, list)):
            raise ValueError(f"{info.field_name} deve ser sequência de caminhos relativos.")
        return tuple(normalize_workspace_relpath(item) for item in v)


class SkippedEntry(BaseModel):
    """Registro de caminho ou candidato descartado com motivo explícito."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    locator: str
    reason_code: str
    detail: str


class RetrievalReport(BaseModel):
    """Resultado completo e auditável da recuperação AST externa."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    candidates: tuple[ExternalContextCandidate, ...] = ()
    skipped: tuple[SkippedEntry, ...] = ()
    commit_sha: str | None = None
    files_inspected: int = 0


def resolve_head_commit_sha(repo_root: Path) -> str | None:
    """Resolve HEAD do repositório Git de forma controlada; retorna None se indisponível."""
    try:
        validated_root = validate_trusted_source_root(repo_root)
    except (RepoRootValidationError, OSError, ValueError):
        return None

    try:
        proc = subprocess.run(
            ["git", "-C", str(validated_root), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=5,
            check=False,
        )
    except (FileNotFoundError, OSError, subprocess.SubprocessError):
        return None

    if proc.returncode != 0:
        return None
    sha = proc.stdout.strip()
    return sha or None


def _is_sensitive_relpath(rel_path: str) -> bool:
    parts = rel_path.split("/")
    for part in parts:
        folded = part.rstrip(" .").casefold()
        if (
            not folded
            or folded in _SENSITIVE_DIR_SEGMENTS
            or folded == ".env"
            or folded.startswith(".env.")
        ):
            return True
    filename = parts[-1].rstrip(" .").casefold()
    return any(fnmatch.fnmatch(filename, pat) for pat in _SENSITIVE_FILE_PATTERNS)


def _is_case_insensitive_fs() -> bool:
    """Indica se o sistema de arquivos atual é case-insensitive (Windows)."""
    return os.name == "nt"


def _dedup_key(rel_path: str) -> str:
    """Normaliza chave de deduplicação respeitando semântica case-insensitive no Windows."""
    return rel_path.casefold() if _is_case_insensitive_fs() else rel_path


def _check_lexical_scope(rel_path: str, scope: RetrievalScope) -> SkippedEntry | None:
    """Valida regras lexicais e de escopo antes de qualquer consulta ao filesystem."""
    if rel_path == ".":
        return SkippedEntry(
            locator=rel_path, reason_code="SKIPPED_INVALID_PATH", detail="Raiz '.' não é arquivo."
        )

    if _is_sensitive_relpath(rel_path):
        return SkippedEntry(
            locator=rel_path,
            reason_code="SKIPPED_SENSITIVE_FILE",
            detail="Caminho sensível ou diretório reservado bloqueado.",
        )

    if any(paths_overlap(rel_path, forb) for forb in scope.forbidden_paths):
        return SkippedEntry(
            locator=rel_path,
            reason_code="SKIPPED_FORBIDDEN_PATH",
            detail="Caminho bloqueado por forbidden_paths.",
        )

    if not scope.allowed_read_paths or not any(
        is_within_path(rel_path, allowed) for allowed in scope.allowed_read_paths
    ):
        return SkippedEntry(
            locator=rel_path,
            reason_code="SKIPPED_OUTSIDE_ALLOWED_READ",
            detail="Caminho fora de allowed_read_paths.",
        )

    return None


def _check_scope_and_read_file(
    validated_root: Path,
    raw_path: str,
    *,
    scope: RetrievalScope,
    max_file_bytes: int,
) -> tuple[str | None, str | None, SkippedEntry | None]:
    """Aplica normalização, sensibilidade, forbidden_paths, allowed_read_paths e leitura segura."""
    try:
        rel_path = normalize_workspace_relpath(raw_path)
    except EnvelopeValidationError as exc:
        return None, None, SkippedEntry(
            locator=str(raw_path), reason_code="SKIPPED_INVALID_PATH", detail=str(exc)
        )

    lexical_err = _check_lexical_scope(rel_path, scope)
    if lexical_err is not None:
        return rel_path, None, lexical_err

    # Checagem explícita de symlink/junction/reparse nos segmentos antes da abertura segura
    cur = validated_root
    for part in rel_path.split("/"):
        cur = cur / part
        if is_symlink_or_reparse_point(cur):
            return rel_path, None, SkippedEntry(
                locator=rel_path,
                reason_code="SKIPPED_SYMLINK_OR_REPARSE",
                detail="Symlink, junction ou reparse point bloqueado.",
            )
    if not os.path.lexists(cur):
        return rel_path, None, SkippedEntry(
            locator=rel_path,
            reason_code="SKIPPED_NOT_FOUND",
            detail="Arquivo inexistente no repositório.",
        )

    try:
        raw_bytes = read_regular_file_secure(validated_root, rel_path, max_bytes=max_file_bytes)
    except FileSizeLimitExceededError as exc:
        return rel_path, None, SkippedEntry(
            locator=rel_path, reason_code="SKIPPED_FILE_TOO_LARGE", detail=str(exc)
        )
    except RepoRootValidationError as exc:
        cause = exc.__cause__
        msg = str(exc).lower()
        if isinstance(cause, FileNotFoundError) or "inexistente" in msg or "cannot find" in msg:
            return rel_path, None, SkippedEntry(
                locator=rel_path, reason_code="SKIPPED_NOT_FOUND", detail=str(exc)
            )
        if "symlink" in msg or "reparse" in msg or "escap" in msg:
            return rel_path, None, SkippedEntry(
                locator=rel_path, reason_code="SKIPPED_SYMLINK_OR_REPARSE", detail=str(exc)
            )
        return rel_path, None, SkippedEntry(
            locator=rel_path, reason_code="SKIPPED_READ_ERROR", detail=str(exc)
        )
    except OSError as exc:
        return rel_path, None, SkippedEntry(
            locator=rel_path, reason_code="SKIPPED_NOT_FOUND", detail=str(exc)
        )

    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        return rel_path, None, SkippedEntry(
            locator=rel_path, reason_code="SKIPPED_PARSE_ERROR", detail=str(exc)
        )
    return rel_path, text, None


def _module_to_candidate_relpaths(
    validated_root: Path,
    current_rel: str,
    level: int,
    mod_name: str | None,
    names: Sequence[str],
    *,
    scope: RetrievalScope,
) -> list[str]:
    """Resolve possíveis caminhos .py locais dentro do escopo autorizado sem importar código."""
    candidates: list[str] = []
    if level > 0:
        pkg_parts = current_rel.split("/")[:-level]
        base_prefix = "/".join(pkg_parts)
        rel_mod = mod_name.replace(".", "/") if mod_name else ""
        target_base = f"{base_prefix}/{rel_mod}".strip("/")
        if target_base:
            candidates.extend([f"{target_base}.py", f"{target_base}/__init__.py"])
        for nm in names:
            if nm != "*":
                sub = f"{target_base}/{nm}".strip("/")
                candidates.extend([f"{sub}.py", f"{sub}/__init__.py"])
    elif mod_name:
        mod_path = mod_name.replace(".", "/")
        for prefix in ("", "src"):
            full = f"{prefix}/{mod_path}".strip("/")
            candidates.extend([f"{full}.py", f"{full}/__init__.py"])

    existing: list[str] = []
    for rel in candidates:
        try:
            norm = normalize_workspace_relpath(rel)
        except EnvelopeValidationError:
            continue
        if _check_lexical_scope(norm, scope) is not None:
            continue
        cur = validated_root
        blocked_link = False
        for part in norm.split("/"):
            cur = cur / part
            if is_symlink_or_reparse_point(cur):
                blocked_link = True
                break
        if not blocked_link and os.path.lexists(cur):
            existing.append(norm)
    return existing


def _extract_ast_excerpts(
    tree: ast.Module,
    lines: list[str],
    target_symbols: set[str],
    *,
    is_explicit_file: bool,
) -> list[tuple[str, int, int, str, ExternalCandidateType, tuple[str, ...]]]:
    """Extrai definições completas ClassDef/FunctionDef/AsyncFunctionDef por linha."""
    matched: list[tuple[str, int, int, str, ExternalCandidateType, tuple[str, ...]]] = []
    top_level_fallback: list[tuple[str, int, int, str, ExternalCandidateType, tuple[str, ...]]] = []

    for node in ast.walk(tree):
        if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            start = getattr(node, "lineno", None)
            end = getattr(node, "end_lineno", None)
            if start is None or end is None or start < 1 or end < start:
                continue
            excerpt = "\n".join(lines[start - 1 : end])
            if not excerpt.strip():
                continue
            if node.name in target_symbols:
                matched.append(
                    (
                        node.name,
                        start,
                        end,
                        excerpt,
                        ExternalCandidateType.CODE_SYMBOL,
                        ("ast_symbol_match",),
                    )
                )
            elif is_explicit_file and node in tree.body:
                top_level_fallback.append(
                    (
                        node.name,
                        start,
                        end,
                        excerpt,
                        ExternalCandidateType.CODE_EXCERPT,
                        ("explicit_file_top_level",),
                    )
                )

    results = matched if matched else top_level_fallback
    results.sort(key=lambda item: (item[1], item[0]))
    return results


def retrieve_python_ast_context(
    *,
    repo_root: Path,
    signals: TaskSignals,
    scope: RetrievalScope | None = None,
    limits: RetrievalLimits | None = None,
    estimator: TokenEstimator | None = None,
) -> RetrievalReport:
    """Recupera trechos Python via AST read-only sob guardas estritos e limites fail-closed."""
    active_scope = scope or RetrievalScope()
    active_limits = limits or RetrievalLimits()
    active_estimator = estimator or CharDiv4Estimator()

    try:
        validated_root = validate_trusted_source_root(repo_root)
    except (RepoRootValidationError, OSError, ValueError) as exc:
        return RetrievalReport(
            skipped=(
                SkippedEntry(
                    locator=str(repo_root),
                    reason_code="SKIPPED_INVALID_ROOT",
                    detail=str(exc),
                ),
            )
        )

    commit_sha = resolve_head_commit_sha(validated_root)
    validity = ValidityState.CURRENT if commit_sha else ValidityState.UNKNOWN

    seed_paths: list[str] = list(signals.explicit_paths)
    for mod in signals.module_names:
        seed_paths.extend(
            _module_to_candidate_relpaths(validated_root, "", 0, mod, (), scope=active_scope)
        )

    # Se nenhum caminho explícito foi citado, mas há allowed_read_paths explícitos com .py
    for allowed in active_scope.allowed_read_paths:
        if allowed.endswith(".py") and allowed not in seed_paths:
            seed_paths.append(allowed)

    queue: deque[tuple[str, int, bool]] = deque()
    enqueued: set[str] = set()
    explicit_keys = {_dedup_key(p) for p in signals.explicit_paths}
    for p in seed_paths:
        key = _dedup_key(p)
        if key not in enqueued:
            enqueued.add(key)
            queue.append((p, 0, key in explicit_keys))

    target_symbols = set(signals.symbol_names)
    candidates: list[ExternalContextCandidate] = []
    skipped: list[SkippedEntry] = []
    files_inspected = 0
    total_tokens = 0

    while queue:
        raw_path, depth, is_explicit = queue.popleft()
        if files_inspected >= active_limits.max_files:
            skipped.append(
                SkippedEntry(
                    locator=raw_path,
                    reason_code="SKIPPED_FILE_LIMIT",
                    detail=f"Limite max_files={active_limits.max_files} atingido.",
                )
            )
            continue

        rel_path, text, err = _check_scope_and_read_file(
            validated_root,
            raw_path,
            scope=active_scope,
            max_file_bytes=active_limits.max_file_bytes,
        )
        if err is not None:
            skipped.append(err)
            continue
        assert rel_path is not None and text is not None
        files_inspected += 1

        try:
            tree = ast.parse(text, filename=rel_path)
        except SyntaxError as exc:
            skipped.append(
                SkippedEntry(
                    locator=rel_path,
                    reason_code="SKIPPED_PARSE_ERROR",
                    detail=f"SyntaxError na linha {exc.lineno}: {exc.msg}",
                )
            )
            continue

        lines = text.splitlines()
        file_hash = compute_content_hash(text)
        excerpts = _extract_ast_excerpts(
            tree, lines, target_symbols, is_explicit_file=is_explicit
        )

        for sym_name, start, end, excerpt, cand_type, rel_signals in excerpts:
            if len(candidates) >= active_limits.max_symbols:
                skipped.append(
                    SkippedEntry(
                        locator=f"{rel_path}:{start}-{end}#{sym_name}",
                        reason_code="SKIPPED_SYMBOL_LIMIT",
                        detail=f"Limite max_symbols={active_limits.max_symbols} atingido.",
                    )
                )
                break

            if detect_secrets(excerpt, f"retrieval.{rel_path}"):
                skipped.append(
                    SkippedEntry(
                        locator=f"{rel_path}:{start}-{end}#{sym_name}",
                        reason_code="SKIPPED_SECRET_DETECTED",
                        detail="Possível segredo detectado no trecho extraído.",
                    )
                )
                continue

            est_tokens = active_estimator.count(excerpt)
            if total_tokens + est_tokens > active_limits.max_total_tokens:
                skipped.append(
                    SkippedEntry(
                        locator=f"{rel_path}:{start}-{end}#{sym_name}",
                        reason_code="SKIPPED_TOKEN_LIMIT",
                        detail=f"Limite max_total_tokens={active_limits.max_total_tokens} excedido.",
                    )
                )
                continue

            locator = f"{rel_path}:{start}-{end}#{sym_name}"
            content_hash = compute_content_hash(excerpt)
            cand_id = f"ast:{compute_content_hash(locator)[7:19]}"
            candidates.append(
                ExternalContextCandidate(
                    candidate_id=cand_id,
                    entity_type=cand_type,
                    locator=locator,
                    origin="ast_retriever",
                    content=excerpt,
                    estimated_tokens=est_tokens,
                    content_hash=content_hash,
                    untrusted=True,
                    commit_sha=commit_sha,
                    file_hash=file_hash,
                    validity_state=validity,
                    relevance_signals=rel_signals,
                )
            )
            total_tokens += est_tokens

        if depth < active_limits.max_import_depth:
            imported_paths: list[str] = []
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        imported_paths.extend(
                            _module_to_candidate_relpaths(
                                validated_root,
                                rel_path,
                                0,
                                alias.name,
                                (),
                                scope=active_scope,
                            )
                        )
                elif isinstance(node, ast.ImportFrom):
                    imported_paths.extend(
                        _module_to_candidate_relpaths(
                            validated_root,
                            rel_path,
                            node.level,
                            node.module,
                            [a.name for a in node.names],
                            scope=active_scope,
                        )
                    )
            for imp_rel in sorted(set(imported_paths)):
                imp_key = _dedup_key(imp_rel)
                if imp_key not in enqueued:
                    enqueued.add(imp_key)
                    queue.append((imp_rel, depth + 1, False))

    return RetrievalReport(
        candidates=tuple(candidates),
        skipped=tuple(skipped),
        commit_sha=commit_sha,
        files_inspected=files_inspected,
    )


def _extract_relpath_from_locator(locator: str) -> str:
    head = locator.split("#", 1)[0]
    return head.split(":", 1)[0]


def evaluate_validity_state(
    candidate: ExternalContextCandidate,
    *,
    repo_root: Path,
    current_commit_sha: str | None = None,
    scope: RetrievalScope | None = None,
    max_file_bytes: int = 131_072,
) -> ValidityState:
    """Reavalia a validade (CURRENT | STALE | UNKNOWN) de um candidato externo."""
    active_scope = scope or RetrievalScope()
    try:
        validated_root = validate_trusted_source_root(repo_root)
    except (RepoRootValidationError, OSError, ValueError):
        return ValidityState.UNKNOWN

    raw_rel = _extract_relpath_from_locator(candidate.locator)
    _rel, text, err = _check_scope_and_read_file(
        validated_root,
        raw_rel,
        scope=active_scope,
        max_file_bytes=max_file_bytes,
    )
    if err is not None:
        if err.reason_code == "SKIPPED_NOT_FOUND":
            return ValidityState.STALE
        return ValidityState.UNKNOWN

    assert text is not None
    current_file_hash = compute_content_hash(text)
    if candidate.file_hash is not None and current_file_hash != candidate.file_hash:
        return ValidityState.STALE

    resolved_commit = (
        current_commit_sha
        if current_commit_sha is not None
        else resolve_head_commit_sha(validated_root)
    )
    if (
        candidate.commit_sha is not None
        and resolved_commit is not None
        and candidate.commit_sha != resolved_commit
    ):
        return ValidityState.STALE

    if (
        candidate.file_hash is not None
        and current_file_hash == candidate.file_hash
        and candidate.commit_sha is not None
        and resolved_commit is not None
        and candidate.commit_sha == resolved_commit
    ):
        return ValidityState.CURRENT

    return ValidityState.UNKNOWN
