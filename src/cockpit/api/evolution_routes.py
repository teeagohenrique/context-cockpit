"""Rotas FastAPI para Evolução — Snapshots e Comparação Determinística (Etapa 4B)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field, field_validator

from cockpit.repositories.store import CockpitRepository
from cockpit.services.evolution_snapshots import (
    EvolutionSnapshotService,
    SnapshotIntegrityError,
    SnapshotNotFoundError,
    SnapshotScopeError,
    SnapshotValidationError,
)


class CaptureEvolutionSnapshotRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    actor: str = Field(min_length=1)
    label: str = ""
    notes: str = ""

    @field_validator("actor")
    @classmethod
    def _reject_blank_or_nul_actor(cls, value: str) -> str:
        if "\x00" in value or not value.strip():
            raise ValueError("actor não pode ser vazio nem conter NUL.")
        return value

    @field_validator("label", "notes")
    @classmethod
    def _reject_nul_text(cls, value: str) -> str:
        if "\x00" in value:
            raise ValueError("Campo de texto não pode conter byte NUL.")
        return value


def create_evolution_router(repo: CockpitRepository) -> APIRouter:
    """Cria APIRouter dedicado à Etapa 4B (Evolution Snapshots)."""
    router = APIRouter()
    snapshot_svc = EvolutionSnapshotService(repo)

    @router.get("/api/projects/{project_id}/evolution-snapshots")
    def list_evolution_snapshots(project_id: str) -> list[dict[str, Any]]:
        try:
            snaps = snapshot_svc.list_snapshots(project_id)
        except SnapshotNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return [s.model_dump() for s in snaps]

    @router.post("/api/projects/{project_id}/evolution-snapshots", status_code=201)
    def capture_evolution_snapshot(
        project_id: str,
        body: CaptureEvolutionSnapshotRequest,
    ) -> dict[str, Any]:
        try:
            snap = snapshot_svc.capture_snapshot(
                project_id,
                actor=body.actor,
                label=body.label,
                notes=body.notes,
            )
        except SnapshotNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except SnapshotValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return snap.model_dump()

    @router.get("/api/projects/{project_id}/evolution-snapshots/compare")
    def compare_evolution_snapshots(
        project_id: str,
        from_id: str = Query(..., min_length=1),
        to_id: str = Query(..., min_length=1),
    ) -> dict[str, Any]:
        try:
            comp = snapshot_svc.compare_snapshots(project_id, from_id, to_id)
        except SnapshotNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except (SnapshotScopeError, SnapshotIntegrityError) as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except SnapshotValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return comp.model_dump()

    return router
