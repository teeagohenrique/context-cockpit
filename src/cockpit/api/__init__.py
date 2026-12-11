"""Camada HTTP local (FastAPI) sem regras de negócio (ADR-003)."""

from cockpit.api.app import create_app

__all__ = ["create_app"]
