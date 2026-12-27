"""Resolvedor determinístico de RecoverablePointer externo (fora da TCB)."""

from __future__ import annotations

import ast
import os
import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, field_validator

from cockpit.domain.enums import PointerResolutionStatus, ValidityState
from cockpit.domain.models import RecoverablePointer
from cockpit.domain.security import compute_content_hash, detect_secrets
from cockpit.domain.text_guards import neutralize_reserved_untrusted_tags, neutralize_untrusted_tag
from cockpit.export.renderer import CharDiv4Estimator, TokenEstimator
from cockpit.retrieval.ast_retriever import (
    RetrievalScope,
    _check_lexical_scope,
    resolve_head_commit_sha,
)
from cockpit.services.mission_envelope import EnvelopeValidationError, normalize_workspace_relpath
from cockpit.services.repo_root_guard import (
    FileSizeLimitExceededError,
    RepoRootValidationError,
    is_symlink_or_reparse_point,
    read_regular_file_secure,
    validate_trusted_source_root,
)

DEFAULT_POINTER_MAX_BYTES = 32_768
HARD_MAX_POINTER_BYTES = 131_072
DEFAULT_POINTER_MAX_TOKENS = 1_200
HARD_MAX_POINTER_TOKENS = 4_800
DEFAULT_BATCH_MAX_POINTERS = 16

_LOCATOR_RE = re.compile(r"^(?P<path>.+?):(?P<start>\d+)-(?P<end>\d+)(?:#(?P<symbol>.+))?$")


def _require_bounded_int(value: Any, field_name: str, minimum: int, maximum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum or value > maximum:
        raise ValueError(
            f"{field_name} deve ser inteiro entre {minimum} e {maximum} (bool não permitido)."
        )
    return value


class PointerResolutionLimits(BaseModel):
    """Limites duros fail-closed para resolução unitária ou em lote de ponteiros."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    max_bytes: int = DEFAULT_POINTER_MAX_BYTES
    max_tokens: int = DEFAULT_POINTER_MAX_TOKENS
    max_file_bytes: int = HARD_MAX_POINTER_BYTES
    max_batch_pointers: int = DEFAULT_BATCH_MAX_POINTERS

    @field_validator("max_bytes", mode="before")
    @classmethod
    def _validate_max_bytes(cls, v: Any) -> int:
        return _require_bounded_int(v, "max_bytes", 1, HARD_MAX_POINTER_BYTES)

    @field_validator("max_tokens", mode="before")
    @classmethod
    def _validate_max_tokens(cls, v: Any) -> int:
        return _require_bounded_int(v, "max_tokens", 1, HARD_MAX_POINTER_TOKENS)

    @field_validator("max_file_bytes", mode="before")
    @classmethod
    def _validate_max_file_bytes(cls, v: Any) -> int:
        return _require_bounded_int(v, "max_file_bytes", 1, HARD_MAX_POINTER_BYTES)

    @field_validator("max_batch_pointers", mode="before")
    @classmethod
    def _validate_max_batch(cls, v: Any) -> int:
        return _require_bounded_int(v, "max_batch_pointers", 1, 64)


class PointerResolutionResult(BaseModel):
    """Resultado imutável e não confiável da resolução de um RecoverablePointer."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    status: PointerResolutionStatus
    entity_type: str
    entity_id: str
    locator: str
    validity_state: ValidityState
    content: str | None = None
    content_hash: str | None = None
    file_hash: str | None = None
    expected_content_hash: str | None = None
    expected_file_hash: str | None = None
    expected_commit_sha: str | None = None
    observed_commit_sha: str | None = None
    estimated_tokens: int = 0
    untrusted: Literal[True] = True
    untrusted_content_not_authority: Literal[True] = True
    detail: str = ""


class BatchPointerResolutionResult(BaseModel):
    """Resultado determinístico de resolução em lote sob orçamento cumulativo."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    results: tuple[PointerResolutionResult, ...]
    total_bytes: int
    total_tokens: int
    stopped_by_budget: bool


def _parse_external_locator(raw_locator: str) -> tuple[str, int, int, str | None]:
    cleaned = raw_locator[len("external://") :] if raw_locator.startswith("external://") else raw_locator
    match = _LOCATOR_RE.match(cleaned.strip())
    if match is None:
        raise ValueError(f"Locator externo inválido: {raw_locator!r}")
    rel_raw = match.group("path")
    start = int(match.group("start"))
    end = int(match.group("end"))
    symbol = match.group("symbol")
    if start < 1 or end < start:
        raise ValueError(f"Intervalo de linhas inválido em {raw_locator!r}")
    if symbol is not None and not symbol.strip():
        raise ValueError(f"Símbolo vazio em {raw_locator!r}")
    rel_path = normalize_workspace_relpath(rel_raw)
    if rel_path == ".":
        raise ValueError("Raiz '.' não é arquivo válido.")
    return rel_path, start, end, symbol.strip() if symbol is not None else None


def _find_ast_symbol_ranges(tree: ast.Module, symbol: str) -> list[tuple[int, int]]:
    matches: list[tuple[int, int]] = []
    if "." in symbol:
        cls_name, method_name = symbol.split(".", 1)
        if not cls_name or not method_name or "." in method_name:
            return []
        for node in ast.walk(tree):
            if isinstance(node, ast.ClassDef) and node.name == cls_name:
                for child in node.body:
                    if (
                        isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef))
                        and child.name == method_name
                    ):
                        start = getattr(child, "lineno", None)
                        end = getattr(child, "end_lineno", None)
                        if start is not None and end is not None:
                            matches.append((start, end))
        return matches

    for node in ast.walk(tree):
        if (
            isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
            and node.name == symbol
        ):
            start = getattr(node, "lineno", None)
            end = getattr(node, "end_lineno", None)
            if start is not None and end is not None:
                matches.append((start, end))
    return matches


def _denied_result(
    pointer: RecoverablePointer,
    *,
    status: PointerResolutionStatus = PointerResolutionStatus.DENIED_OR_NOT_FOUND,
    validity_state: ValidityState = ValidityState.UNKNOWN,
    detail: str = "",
    file_hash: str | None = None,
    content_hash: str | None = None,
    observed_commit_sha: str | None = None,
) -> PointerResolutionResult:
    return PointerResolutionResult(
        status=status,
        entity_type=pointer.entity_type,
        entity_id=pointer.entity_id,
        locator=pointer.locator,
        validity_state=validity_state,
        content=None,
        content_hash=content_hash,
        file_hash=file_hash,
        expected_content_hash=pointer.expected_content_hash,
        expected_file_hash=pointer.expected_file_hash,
        expected_commit_sha=pointer.expected_commit_sha,
        observed_commit_sha=observed_commit_sha,
        estimated_tokens=0,
        detail=detail,
    )


def resolve_external_pointer(
    pointer: RecoverablePointer,
    *,
    source_root: Path,
    scope: RetrievalScope,
    limits: PointerResolutionLimits | None = None,
    estimator: TokenEstimator | None = None,
) -> PointerResolutionResult:
    """Resolve um RecoverablePointer externo (AST/arquivo) sob escopo e revalidação estrita."""
    active_limits = limits or PointerResolutionLimits()
    active_estimator = estimator or CharDiv4Estimator()

    if pointer.entity_type != "external_evidence":
        return _denied_result(pointer, detail="Tipo de ponteiro não é external_evidence.")

    try:
        validated_root = validate_trusted_source_root(source_root)
    except (RepoRootValidationError, OSError, ValueError) as exc:
        return _denied_result(pointer, detail=f"source_root inválido: {exc}")

    try:
        rel_path, start, end, symbol = _parse_external_locator(pointer.locator)
    except (EnvelopeValidationError, ValueError) as exc:
        return _denied_result(pointer, detail=str(exc))

    lexical_err = _check_lexical_scope(rel_path, scope)
    if lexical_err is not None:
        return _denied_result(pointer, detail=lexical_err.detail)

    cur = validated_root
    for part in rel_path.split("/"):
        cur = cur / part
        if is_symlink_or_reparse_point(cur):
            return _denied_result(pointer, detail="Symlink, junction ou reparse point bloqueado.")
    if not os.path.lexists(cur):
        if pointer.expected_file_hash or pointer.expected_content_hash:
            return _denied_result(
                pointer,
                status=PointerResolutionStatus.RESOLVED_STALE,
                validity_state=ValidityState.STALE,
                detail="Arquivo removido após compilação.",
            )
        return _denied_result(pointer, detail="Arquivo inexistente no workspace.")

    try:
        raw_bytes = read_regular_file_secure(
            validated_root, rel_path, max_bytes=active_limits.max_file_bytes
        )
    except FileSizeLimitExceededError as exc:
        return _denied_result(
            pointer, status=PointerResolutionStatus.LIMIT_EXCEEDED, detail=str(exc)
        )
    except (RepoRootValidationError, OSError) as exc:
        return _denied_result(pointer, detail=str(exc))

    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        return _denied_result(pointer, detail=f"Conteúdo não UTF-8: {exc}")

    observed_file_hash = compute_content_hash(text)
    observed_commit_sha = resolve_head_commit_sha(validated_root)

    if pointer.expected_file_hash is not None and observed_file_hash != pointer.expected_file_hash:
        return _denied_result(
            pointer,
            status=PointerResolutionStatus.RESOLVED_STALE,
            validity_state=ValidityState.STALE,
            file_hash=observed_file_hash,
            observed_commit_sha=observed_commit_sha,
            detail="file_hash divergente do esperado.",
        )

    if (
        pointer.expected_commit_sha is not None
        and observed_commit_sha is not None
        and observed_commit_sha != pointer.expected_commit_sha
    ):
        return _denied_result(
            pointer,
            status=PointerResolutionStatus.RESOLVED_STALE,
            validity_state=ValidityState.STALE,
            file_hash=observed_file_hash,
            observed_commit_sha=observed_commit_sha,
            detail="commit_sha divergente do esperado.",
        )

    lines = text.splitlines()
    if end > len(lines):
        if pointer.expected_file_hash or pointer.expected_content_hash:
            return _denied_result(
                pointer,
                status=PointerResolutionStatus.RESOLVED_STALE,
                validity_state=ValidityState.STALE,
                file_hash=observed_file_hash,
                observed_commit_sha=observed_commit_sha,
                detail="Intervalo de linhas fora do arquivo atual.",
            )
        return _denied_result(pointer, detail="Intervalo de linhas fora dos limites do arquivo.")

    try:
        tree = ast.parse(text, filename=rel_path)
    except SyntaxError as exc:
        return _denied_result(pointer, detail=f"SyntaxError na linha {exc.lineno}: {exc.msg}")

    if symbol is not None:
        ranges = _find_ast_symbol_ranges(tree, symbol)
        exact_matches = [r for r in ranges if r == (start, end)]
        if len(exact_matches) != 1 and len(ranges) != 1:
            if pointer.expected_file_hash or pointer.expected_content_hash:
                return _denied_result(
                    pointer,
                    status=PointerResolutionStatus.RESOLVED_STALE,
                    validity_state=ValidityState.STALE,
                    file_hash=observed_file_hash,
                    observed_commit_sha=observed_commit_sha,
                    detail="Símbolo AST ausente ou ambíguo após alteração.",
                )
            return _denied_result(pointer, detail="Símbolo AST ausente ou ambíguo.")
        if len(ranges) == 1 and ranges[0] != (start, end):
            return _denied_result(
                pointer,
                status=PointerResolutionStatus.RESOLVED_STALE,
                validity_state=ValidityState.STALE,
                file_hash=observed_file_hash,
                observed_commit_sha=observed_commit_sha,
                detail="Intervalo de linhas do símbolo AST deslocado.",
            )

    excerpt = "\n".join(lines[start - 1 : end])
    if not excerpt.strip():
        return _denied_result(pointer, detail="Trecho extraído vazio.")

    observed_content_hash = compute_content_hash(excerpt)
    if (
        pointer.expected_content_hash is not None
        and observed_content_hash != pointer.expected_content_hash
    ):
        return _denied_result(
            pointer,
            status=PointerResolutionStatus.RESOLVED_STALE,
            validity_state=ValidityState.STALE,
            file_hash=observed_file_hash,
            content_hash=observed_content_hash,
            observed_commit_sha=observed_commit_sha,
            detail="content_hash divergente do esperado.",
        )

    if detect_secrets(excerpt, f"pointer_resolver.{rel_path}"):
        return _denied_result(
            pointer,
            status=PointerResolutionStatus.SECRET_BLOCKED,
            validity_state=ValidityState.UNKNOWN,
            file_hash=observed_file_hash,
            content_hash=observed_content_hash,
            observed_commit_sha=observed_commit_sha,
            detail="Segredo detectado no trecho recuperado.",
        )

    safe_excerpt = neutralize_untrusted_tag(
        neutralize_reserved_untrusted_tags(excerpt) or "", "untrusted_code_evidence"
    )
    byte_size = len(safe_excerpt.encode("utf-8"))
    est_tokens = active_estimator.count(safe_excerpt)
    if byte_size > active_limits.max_bytes or est_tokens > active_limits.max_tokens:
        return _denied_result(
            pointer,
            status=PointerResolutionStatus.LIMIT_EXCEEDED,
            validity_state=ValidityState.UNKNOWN,
            file_hash=observed_file_hash,
            content_hash=observed_content_hash,
            observed_commit_sha=observed_commit_sha,
            detail="Trecho excede limite de bytes ou tokens.",
        )

    all_expected_present = (
        pointer.expected_file_hash is not None
        and pointer.expected_content_hash is not None
        and pointer.expected_commit_sha is not None
        and observed_commit_sha is not None
    )
    if all_expected_present:
        status = PointerResolutionStatus.RESOLVED_CURRENT
        validity = ValidityState.CURRENT
    else:
        status = PointerResolutionStatus.RESOLVED_UNKNOWN
        validity = ValidityState.UNKNOWN

    return PointerResolutionResult(
        status=status,
        entity_type=pointer.entity_type,
        entity_id=pointer.entity_id,
        locator=pointer.locator,
        validity_state=validity,
        content=safe_excerpt,
        content_hash=observed_content_hash,
        file_hash=observed_file_hash,
        expected_content_hash=pointer.expected_content_hash,
        expected_file_hash=pointer.expected_file_hash,
        expected_commit_sha=pointer.expected_commit_sha,
        observed_commit_sha=observed_commit_sha,
        estimated_tokens=est_tokens,
    )


def resolve_external_pointers_batch(
    pointers: Sequence[RecoverablePointer],
    *,
    source_root: Path,
    scope: RetrievalScope,
    limits: PointerResolutionLimits | None = None,
    estimator: TokenEstimator | None = None,
) -> BatchPointerResolutionResult:
    """Resolve lote de ponteiros externos em ordem determinística sob orçamento cumulativo."""
    active_limits = limits or PointerResolutionLimits()
    active_estimator = estimator or CharDiv4Estimator()

    ordered = sorted(pointers, key=lambda p: (p.entity_id, p.locator))
    results: list[PointerResolutionResult] = []
    total_bytes = 0
    total_tokens = 0
    stopped_by_budget = False

    for ptr in ordered[: active_limits.max_batch_pointers]:
        if stopped_by_budget or total_bytes >= active_limits.max_bytes or total_tokens >= active_limits.max_tokens:
            stopped_by_budget = True
            results.append(
                _denied_result(
                    ptr,
                    status=PointerResolutionStatus.LIMIT_EXCEEDED,
                    detail="Orçamento cumulativo do lote esgotado.",
                )
            )
            continue

        remaining_bytes = active_limits.max_bytes - total_bytes
        remaining_tokens = active_limits.max_tokens - total_tokens
        item_limits = PointerResolutionLimits(
            max_bytes=remaining_bytes,
            max_tokens=remaining_tokens,
            max_file_bytes=active_limits.max_file_bytes,
            max_batch_pointers=active_limits.max_batch_pointers,
        )
        res = resolve_external_pointer(
            ptr,
            source_root=source_root,
            scope=scope,
            limits=item_limits,
            estimator=active_estimator,
        )
        if res.status == PointerResolutionStatus.LIMIT_EXCEEDED:
            stopped_by_budget = True
        elif res.content is not None:
            total_bytes += len(res.content.encode("utf-8"))
            total_tokens += res.estimated_tokens
        results.append(res)

    return BatchPointerResolutionResult(
        results=tuple(results),
        total_bytes=total_bytes,
        total_tokens=total_tokens,
        stopped_by_budget=stopped_by_budget,
    )


def resolve_external_pointer_for_access(
    *,
    pointer: RecoverablePointer | Mapping[str, Any],
    source_root: Path | str,
    allowed_read_paths: Sequence[str],
    forbidden_paths: Sequence[str] = (),
    max_bytes: int | None = None,
    max_tokens: int | None = None,
) -> PointerResolutionResult:
    """Adaptador stateless entre GovernedAccessLayer._read_context_pointer e resolve_external_pointer."""
    if isinstance(pointer, RecoverablePointer):
        validated_pointer = pointer
    elif isinstance(pointer, Mapping):
        validated_pointer = RecoverablePointer.model_validate(pointer)
    else:
        raise TypeError("pointer deve ser RecoverablePointer ou Mapping.")

    if isinstance(source_root, Path):
        resolved_root = source_root
    elif isinstance(source_root, str) and source_root.strip():
        resolved_root = Path(source_root)
    else:
        raise ValueError("source_root deve ser Path ou string não vazia.")

    scope = RetrievalScope(
        allowed_read_paths=tuple(allowed_read_paths),
        forbidden_paths=tuple(forbidden_paths),
    )

    limits_kwargs: dict[str, int] = {}
    if max_bytes is not None:
        if isinstance(max_bytes, bool) or not isinstance(max_bytes, int):
            raise ValueError("max_bytes deve ser inteiro (bool não permitido).")
        limits_kwargs["max_bytes"] = max_bytes
    if max_tokens is not None:
        if isinstance(max_tokens, bool) or not isinstance(max_tokens, int):
            raise ValueError("max_tokens deve ser inteiro (bool não permitido).")
        limits_kwargs["max_tokens"] = max_tokens

    limits = PointerResolutionLimits(**limits_kwargs) if limits_kwargs else None
    return resolve_external_pointer(
        validated_pointer,
        source_root=resolved_root,
        scope=scope,
        limits=limits,
    )
