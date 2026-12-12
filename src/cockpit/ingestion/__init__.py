"""Módulo de ingestão estritamente read-only do Marco 4A (ADR-013 e ADR-014)."""

from cockpit.ingestion.manifest_scanner import ScanReport, scan_project_manifests

__all__ = ["ScanReport", "scan_project_manifests"]
