"""Rotas FastAPI para Projetos, Etapas, Itens de Contexto, Decisões, Evidências e Candidatos."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import JSONResponse

from cockpit.api.schemas import (
    CandidateDismissRequest,
    CandidatePromoteRequest,
    ContextItemCreateRequest,
    DecisionCreateRequest,
    ItemRetireRequest,
    ItemStateUpdateRequest,
    ProjectCreateRequest,
    ProjectSourceRootRequest,
    StageCreateRequest,
)
from cockpit.api.session_auth import LocalSessionManager
from cockpit.domain.enums import CandidateStatus
from cockpit.domain.models import ContextItem, Decision, Project, Stage
from cockpit.repositories.store import CockpitRepository
from cockpit.services.governance import GovernanceService


def create_projects_router(
    repo: CockpitRepository,
    gov: GovernanceService,
    *,
    session_manager: LocalSessionManager,
) -> APIRouter:
    """Cria APIRouter dedicado a Projetos, Etapas, Itens, Decisões, Evidências e Candidatos."""
    router = APIRouter()

    # --- Projects & Stages ---

    @router.get("/api/projects", dependencies=[Depends(session_manager.require_session)])
    def list_projects() -> list[dict[str, Any]]:
        return [p.model_dump() for p in repo.list_projects()]

    @router.post("/api/projects", dependencies=[Depends(session_manager.require_session)])
    def create_project(body: ProjectCreateRequest) -> dict[str, Any]:
        res = gov.register_project(
            Project(name=body.name, north_star=body.north_star, description=body.description)
        )
        if res.status.value == "invalid_input":
            raise HTTPException(status_code=422, detail=res.message)
        assert res.data is not None
        return res.data.model_dump()

    @router.get("/api/projects/{project_id}/stages", dependencies=[Depends(session_manager.require_session)])
    def list_stages(project_id: str) -> list[dict[str, Any]]:
        if not repo.get_project(project_id):
            raise HTTPException(status_code=404, detail="Projeto não encontrado.")
        return [s.model_dump() for s in repo.list_stages(project_id)]

    @router.post(
        "/api/projects/{project_id}/stages",
        dependencies=[Depends(session_manager.require_session)],
    )
    def create_stage(project_id: str, body: StageCreateRequest) -> dict[str, Any]:
        res = gov.register_stage(
            Stage(
                project_id=project_id,
                parent_stage_id=body.parent_stage_id,
                title=body.title,
                objective=body.objective,
                scope=body.scope,
                done_criteria=body.done_criteria,
            )
        )
        if res.status.value == "not_found":
            raise HTTPException(status_code=404, detail=res.message)
        if res.status.value == "invalid_input":
            raise HTTPException(status_code=422, detail=res.message)
        assert res.data is not None
        return res.data.model_dump()

    # --- Context Items, Decisions, Evidence & Metrics ---

    @router.get("/api/projects/{project_id}/items", dependencies=[Depends(session_manager.require_session)])
    def list_items(project_id: str) -> list[dict[str, Any]]:
        return [i.model_dump() for i in repo.list_context_items(project_id)]

    @router.post(
        "/api/projects/{project_id}/items",
        dependencies=[Depends(session_manager.require_session)],
    )
    def create_item(project_id: str, body: ContextItemCreateRequest) -> dict[str, Any]:
        res = gov.register_context_item(
            ContextItem(
                project_id=project_id,
                stage_id=body.stage_id,
                item_type=body.item_type,
                title=body.title,
                payload=body.payload,
                scope=body.scope,
                lifecycle_state=body.lifecycle_state,
                verification_state=body.verification_state,
                mandatory=body.mandatory,
                author=body.author,
            )
        )
        return res.model_dump()

    @router.patch(
        "/api/items/{item_id}/state",
        dependencies=[Depends(session_manager.require_session)],
    )
    def update_item_state(item_id: str, body: ItemStateUpdateRequest) -> dict[str, Any]:
        res = gov.update_context_item_state(
            item_id,
            lifecycle_state=body.lifecycle_state,
            verification_state=body.verification_state,
        )
        if res.status.value == "not_found":
            raise HTTPException(status_code=404, detail=res.message)
        if res.status.value == "conflict":
            raise HTTPException(status_code=409, detail=res.message)
        assert res.data is not None
        return res.data.model_dump()

    @router.post(
        "/api/items/{item_id}/confirm-evidence",
        dependencies=[Depends(session_manager.require_session)],
    )
    def confirm_item_evidence(item_id: str) -> Any:
        res = gov.confirm_item_evidence_revalidation(item_id, actor="human")
        if res.status.value == "not_found":
            raise HTTPException(status_code=404, detail=res.message)
        if res.status.value == "conflict":
            return JSONResponse(status_code=409, content=res.model_dump())
        return res.model_dump()

    @router.post(
        "/api/items/{item_id}/retire",
        dependencies=[Depends(session_manager.require_session)],
    )
    def retire_item(item_id: str, body: ItemRetireRequest) -> dict[str, Any]:
        res = gov.retire_context_item(
            item_id,
            rationale=body.rationale,
            actor=body.actor,
            stage_id=body.stage_id,
        )
        if res.status.value == "not_found":
            raise HTTPException(status_code=404, detail=res.message)
        if res.status.value == "conflict":
            raise HTTPException(status_code=409, detail=res.message)
        if res.status.value == "invalid_input":
            raise HTTPException(status_code=422, detail=res.message)
        return res.model_dump()

    @router.get("/api/projects/{project_id}/decisions", dependencies=[Depends(session_manager.require_session)])
    def list_decisions(project_id: str) -> list[dict[str, Any]]:
        return [d.model_dump() for d in repo.list_decisions(project_id)]

    @router.post(
        "/api/projects/{project_id}/decisions",
        dependencies=[Depends(session_manager.require_session)],
    )
    def create_decision(project_id: str, body: DecisionCreateRequest) -> dict[str, Any]:
        res = gov.register_decision(
            Decision(
                project_id=project_id,
                stage_id=body.stage_id,
                statement=body.statement,
                rationale=body.rationale,
                scope=body.scope,
                mandatory=body.mandatory,
                author=body.author,
            )
        )
        if res.status.value == "not_found":
            raise HTTPException(status_code=404, detail=res.message)
        if res.status.value == "invalid_input":
            raise HTTPException(status_code=422, detail=res.message)
        assert res.data is not None
        return res.data.model_dump()

    @router.get("/api/projects/{project_id}/evidence", dependencies=[Depends(session_manager.require_session)])
    def list_evidence(project_id: str) -> list[dict[str, Any]]:
        return [e.model_dump() for e in repo.list_evidence(project_id)]

    @router.post(
        "/api/projects/{project_id}/verify-sources",
        dependencies=[Depends(session_manager.require_session)],
    )
    def verify_sources(project_id: str) -> dict[str, Any]:
        return gov.verify_local_sources(project_id).model_dump()

    @router.get("/api/projects/{project_id}/metrics", dependencies=[Depends(session_manager.require_session)])
    def get_project_metrics(project_id: str) -> dict[str, Any]:
        res = gov.get_project_metrics(project_id)
        if res.status.value == "not_found":
            raise HTTPException(status_code=404, detail=res.message)
        return res.model_dump()

    # --- Marco 4A: Bootstrap Determinístico e Revisão Humana (ADR-013/014) ---

    @router.patch(
        "/api/projects/{project_id}/source-root",
        dependencies=[Depends(session_manager.require_session)],
    )
    def set_project_source_root(
        project_id: str, body: ProjectSourceRootRequest
    ) -> dict[str, Any]:
        res = gov.set_project_source_root(project_id, body.source_root)
        if res.status.value == "not_found":
            raise HTTPException(status_code=404, detail=res.message)
        if res.status.value == "invalid_input":
            raise HTTPException(status_code=422, detail=res.message)
        assert res.data is not None
        return res.data.model_dump()

    @router.post(
        "/api/projects/{project_id}/candidates/scan",
        dependencies=[Depends(session_manager.require_session)],
    )
    def scan_project_candidates(project_id: str) -> dict[str, Any]:
        res = gov.scan_registered_project_manifests(project_id)
        if res.status.value == "not_found":
            raise HTTPException(status_code=404, detail=res.message)
        if res.status.value == "invalid_input":
            raise HTTPException(status_code=422, detail=res.message)
        return res.model_dump()

    @router.get("/api/projects/{project_id}/candidates", dependencies=[Depends(session_manager.require_session)])
    def list_project_candidates(
        project_id: str,
        stage_id: Annotated[str | None, Query()] = None,
        status: Annotated[CandidateStatus, Query()] = CandidateStatus.SUGGESTED,
        limit: Annotated[int, Query(ge=1, le=5)] = 5,
    ) -> dict[str, Any]:
        res = gov.list_candidates_for_review(
            project_id, stage_id=stage_id, status=status, limit=limit
        )
        if res.status.value == "not_found":
            raise HTTPException(status_code=404, detail=res.message)
        return res.model_dump()

    @router.post(
        "/api/candidates/{candidate_id}/promote",
        dependencies=[Depends(session_manager.require_session)],
    )
    def promote_candidate(
        candidate_id: str, body: CandidatePromoteRequest
    ) -> dict[str, Any]:
        res = gov.promote_candidate(
            candidate_id,
            stage_id=body.stage_id,
            title=body.title,
            payload=body.payload,
            scope=body.scope,
            mandatory=body.mandatory,
            author=body.author,
            review_duration_seconds=body.review_duration_seconds,
        )
        if res.status.value == "not_found":
            raise HTTPException(status_code=404, detail=res.message)
        if res.status.value == "conflict":
            raise HTTPException(status_code=409, detail=res.message)
        if res.status.value == "invalid_input":
            raise HTTPException(status_code=422, detail=res.message)
        return res.model_dump()

    @router.post(
        "/api/candidates/{candidate_id}/dismiss",
        dependencies=[Depends(session_manager.require_session)],
    )
    def dismiss_candidate(
        candidate_id: str, body: CandidateDismissRequest | None = None
    ) -> dict[str, Any]:
        res = gov.dismiss_candidate(
            candidate_id,
            review_duration_seconds=body.review_duration_seconds if body else None,
        )
        if res.status.value == "not_found":
            raise HTTPException(status_code=404, detail=res.message)
        if res.status.value == "conflict":
            raise HTTPException(status_code=409, detail=res.message)
        return res.model_dump()

    return router
