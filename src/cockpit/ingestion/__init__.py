"""Módulo de ingestão estritamente read-only do Marco 4A (ADR-013 e ADR-014)."""

from __future__ import annotations

import importlib
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from cockpit.ingestion.manifest_scanner import ScanReport, scan_project_manifests

__all__ = ["ScanReport", "scan_project_manifests"]

_EXPORT_MAP: dict[str, str] = {
    "ScanReport": "cockpit.ingestion.manifest_scanner",
    "scan_project_manifests": "cockpit.ingestion.manifest_scanner",
}


def __getattr__(name: str) -> Any:
    module_name = _EXPORT_MAP.get(name)
    if module_name is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module = importlib.import_module(module_name)
    value = getattr(module, name)
    globals()[name] = value
    return value
