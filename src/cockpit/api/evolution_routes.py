"""Rotas FastAPI para Evolução — Snapshots e Comparação Determinística (Etapa 4B)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field, field_validator

from cockpit.api.session_auth import LocalSessionManager
from cockpit.domain.enums import RecommendationDecisionType
from cockpit.repositories.store import CockpitRepository
from cockpit.services.evolution_snapshots import (
    EvolutionSnapshotService,
    SnapshotIntegrityError,
    SnapshotNotFoundError,
    SnapshotScopeError,
    SnapshotValidationError,
)
from cockpit.services.observability_summary import compute_observability_summary
from cockpit.services.operational_signals import (
    OperationalSignalService,
    SignalConflictError,
    SignalNotFoundError,
    SignalValidationError,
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


class RecommendationDecisionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: RecommendationDecisionType
    actor: str = Field(min_length=1)
    rationale: str = Field(min_length=1)
    modifications: dict[str, Any] = Field(default_factory=dict)

    @field_validator("actor", "rationale")
    @classmethod
    def _reject_blank_or_nul_fields(cls, value: str) -> str:
        if "\x00" in value or not value.strip():
            raise ValueError("Campo obrigatório não pode ser vazio nem conter NUL.")
        return value


def create_evolution_router(
    repo: CockpitRepository,
    *,
    session_manager: LocalSessionManager,
) -> APIRouter:
    """Cria APIRouter dedicado à Etapa 4B (Evolution Snapshots) e Etapa 4C (Signals)."""
    router = APIRouter()
    snapshot_svc = EvolutionSnapshotService(repo)
    signal_svc = OperationalSignalService(repo)

    @router.get("/api/projects/{project_id}/evolution-snapshots", dependencies=[Depends(session_manager.require_session)])
    def list_evolution_snapshots(project_id: str) -> list[dict[str, Any]]:
        try:
            snaps = snapshot_svc.list_snapshots(project_id)
        except SnapshotNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return [s.model_dump() for s in snaps]

    @router.post(
        "/api/projects/{project_id}/evolution-snapshots",
        status_code=201,
        dependencies=[Depends(session_manager.require_session)],
    )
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

    @router.get(
        "/api/projects/{project_id}/evolution-snapshots/compare",
        dependencies=[Depends(session_manager.require_session)],
    )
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

    @router.get("/api/projects/{project_id}/signals", dependencies=[Depends(session_manager.require_session)])
    def get_project_signals(project_id: str) -> dict[str, Any]:
        try:
            report = signal_svc.analyze_project(project_id)
        except SignalNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return report.model_dump()

    @router.post(
        "/api/projects/{project_id}/recommendations/{recommendation_key}/decide",
        dependencies=[Depends(session_manager.require_session)],
    )
    def decide_project_recommendation(
        project_id: str,
        recommendation_key: str,
        body: RecommendationDecisionRequest,
    ) -> dict[str, Any]:
        try:
            rec_dec = signal_svc.decide_recommendation(
                project_id,
                recommendation_key,
                decision=body.decision,
                actor=body.actor,
                rationale=body.rationale,
                modifications=body.modifications,
            )
        except SignalNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except SignalConflictError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except SignalValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return rec_dec.model_dump()

    @router.get("/api/projects/{project_id}/observability", dependencies=[Depends(session_manager.require_session)])
    def get_project_observability(project_id: str) -> dict[str, Any]:
        if repo.get_project(project_id) is None:
            raise HTTPException(
                status_code=404,
                detail=f"Projeto {project_id!r} não encontrado.",
            )
        summary = compute_observability_summary(
            project_id=project_id,
            attempts=repo.list_proposal_attempts(project_id),
            egress_decisions=repo.list_egress_decisions(project_id),
            executions=repo.list_mission_executions(project_id),
            integrations=repo.list_workspace_integrations(project_id),
            skill_usages=repo.list_run_skill_usages(project_id),
        )
        return summary.model_dump()

    return router
