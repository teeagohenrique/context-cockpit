"""Camada externa governada e read-only de recuperação AST (fora da TCB)."""

from cockpit.retrieval.ast_retriever import (
    RetrievalLimits,
    RetrievalReport,
    RetrievalScope,
    SkippedEntry,
    evaluate_validity_state,
    resolve_head_commit_sha,
    retrieve_python_ast_context,
)
from cockpit.retrieval.pointer_resolver import (
    BatchPointerResolutionResult,
    PointerResolutionLimits,
    PointerResolutionResult,
    resolve_external_pointer,
    resolve_external_pointers_batch,
)
from cockpit.retrieval.task_signals import TaskSignals, extract_task_signals

__all__ = [
    "BatchPointerResolutionResult",
    "PointerResolutionLimits",
    "PointerResolutionResult",
    "RetrievalLimits",
    "RetrievalReport",
    "RetrievalScope",
    "SkippedEntry",
    "TaskSignals",
    "evaluate_validity_state",
    "extract_task_signals",
    "resolve_external_pointer",
    "resolve_external_pointers_batch",
    "resolve_head_commit_sha",
    "retrieve_python_ast_context",
]
