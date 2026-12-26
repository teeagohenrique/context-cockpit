"""Extração determinística de sinais de tarefa para recuperação externa (AUD-004 / Fatia 4.2c)."""

from __future__ import annotations

import re
from collections.abc import Sequence

from pydantic import BaseModel, ConfigDict

from cockpit.services.mission_envelope import EnvelopeValidationError, normalize_workspace_relpath

_TRACEBACK_FILE_RE = re.compile(r'File "([^"]+)",\s*line\s+\d+(?:,\s*in\s+([A-Za-z_][A-Za-z0-9_]*))?')
_PY_PATH_RE = re.compile(r"(?<![A-Za-z0-9_./\\-])([A-Za-z0-9_./\\-]+\.py)\b")
_BACKTICK_IDENT_RE = re.compile(r"`([A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*)`")
_DOTTED_IDENT_RE = re.compile(r"\b([A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)+)\b")


class TaskSignals(BaseModel):
    """Sinais estruturais determinísticos extraídos da descrição e escopo da missão."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    explicit_paths: tuple[str, ...] = ()
    symbol_names: tuple[str, ...] = ()
    module_names: tuple[str, ...] = ()


def _try_normalize_py_path(raw: str, out: set[str]) -> None:
    try:
        norm = normalize_workspace_relpath(raw)
    except EnvelopeValidationError:
        return
    if norm == "." or not norm.endswith(".py"):
        return
    out.add(norm)


def extract_task_signals(
    objective: str,
    *,
    allowed_read_paths: Sequence[str] = (),
    allowed_write_paths: Sequence[str] = (),
    acceptance_criteria: Sequence[str] = (),
    error_text: str | None = None,
) -> TaskSignals:
    """Extrai caminhos .py, símbolos e módulos de forma determinística (sem stopwords/Jaccard)."""
    texts: list[str] = [objective, *acceptance_criteria]
    if error_text:
        texts.append(error_text)

    explicit_paths: set[str] = set()
    symbol_names: set[str] = set()
    module_names: set[str] = set()

    for raw in (*allowed_read_paths, *allowed_write_paths):
        _try_normalize_py_path(raw, explicit_paths)

    for text in texts:
        for file_match, func_name in _TRACEBACK_FILE_RE.findall(text):
            _try_normalize_py_path(file_match, explicit_paths)
            if func_name and func_name != "<module>":
                symbol_names.add(func_name)

        for path_match in _PY_PATH_RE.findall(text):
            _try_normalize_py_path(path_match, explicit_paths)

        for bt_ident in _BACKTICK_IDENT_RE.findall(text):
            if "." in bt_ident:
                if not bt_ident.endswith(".py"):
                    module_names.add(bt_ident)
                parts = bt_ident.split(".")
                symbol_names.add(parts[-1])
                if len(parts) == 2 and parts[0][:1].isupper():
                    symbol_names.add(parts[0])
            else:
                symbol_names.add(bt_ident)

        for dotted in _DOTTED_IDENT_RE.findall(text):
            if dotted.endswith(".py"):
                continue
            module_names.add(dotted)
            parts = dotted.split(".")
            symbol_names.add(parts[-1])
            if len(parts) == 2 and parts[0][:1].isupper():
                symbol_names.add(parts[0])

    return TaskSignals(
        explicit_paths=tuple(sorted(explicit_paths)),
        symbol_names=tuple(sorted(symbol_names)),
        module_names=tuple(sorted(module_names)),
    )
