"""Serviços de compilação determinística e governança de contexto."""

from __future__ import annotations

import importlib
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from cockpit.services.compiler import ContextCompiler
    from cockpit.services.governance import GovernanceService

__all__ = ["ContextCompiler", "GovernanceService"]

_EXPORT_MAP: dict[str, str] = {
    "ContextCompiler": "cockpit.services.compiler",
    "GovernanceService": "cockpit.services.governance",
}


def __getattr__(name: str) -> Any:
    module_name = _EXPORT_MAP.get(name)
    if module_name is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module = importlib.import_module(module_name)
    value = getattr(module, name)
    globals()[name] = value
    return value
