"""Rotas FastAPI somente-leitura para consulta da Fase 2 (Memória, Planejamento e Envelopes)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException

from cockpit.domain.enums import (
    EngineeringMemoryType,
    MemoryReviewState,
    MemoryValidityStatus,
)
from cockpit.repositories.store import CockpitRepository
from cockpit.services.engineering_memory import (
    EngineeringMemoryService,
    MemoryValidationError,
)


def create_l2_router(repo: CockpitRepository) -> APIRouter:
    """Cria APIRouter dedicado às consultas L2, delegando aos serviços/repositório."""
    router = APIRouter()
    memory_svc = EngineeringMemoryService(repo)

    def _require_project(project_id: str) -> None:
        if repo.get_project(project_id) is None:
            raise HTTPException(status_code=404, detail="Projeto não encontrado.")

    @router.get("/api/projects/{project_id}/memories")
    def list_project_memories(
        project_id: str,
        memory_type: EngineeringMemoryType | None = None,
        validity_status: MemoryValidityStatus | None = None,
        review_state: MemoryReviewState | None = None,
        tag: str | None = None,
        scope_prefix: str | None = None,
        envelope_id: str | None = None,
        include_historical: bool = False,
    ) -> list[dict[str, Any]]:
        _require_project(project_id)
        try:
            entries = memory_svc.query_memories(
                project_id,
                memory_type=memory_type,
                validity_status=validity_status,
                review_state=review_state,
                tag=tag,
                scope_prefix=scope_prefix,
                envelope_id=envelope_id,
                include_historical=include_historical,
            )
        except MemoryValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return [entry.model_dump() for entry in entries]

    @router.get("/api/memories/{memory_id}/events")
    def list_memory_events(memory_id: str) -> list[dict[str, Any]]:
        if repo.get_engineering_memory(memory_id) is None:
            raise HTTPException(status_code=404, detail="Memória de engenharia não encontrada.")
        return [ev.model_dump() for ev in repo.list_engineering_memory_events(memory_id)]

    @router.get("/api/projects/{project_id}/plans")
    def list_project_plans(project_id: str) -> list[dict[str, Any]]:
        _require_project(project_id)
        return [plan.model_dump() for plan in repo.list_goal_plans(project_id)]

    @router.get("/api/projects/{project_id}/envelopes")
    def list_project_envelopes(
        project_id: str,
        mission_id: str | None = None,
    ) -> list[dict[str, Any]]:
        _require_project(project_id)
        return [
            env.model_dump()
            for env in repo.list_mission_envelopes(project_id, mission_id=mission_id)
        ]

    @router.get("/api/envelopes/{envelope_id}/transitions")
    def list_envelope_transitions(envelope_id: str) -> list[dict[str, Any]]:
        if repo.get_mission_envelope(envelope_id) is None:
            raise HTTPException(status_code=404, detail="MissionEnvelope não encontrado.")
        return [
            tr.model_dump()
            for tr in repo.list_mission_envelope_transitions(envelope_id)
        ]

    return router
