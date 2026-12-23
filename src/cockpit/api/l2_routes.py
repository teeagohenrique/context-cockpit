"""Rotas FastAPI para a Fase 2 (Memória de Engenharia, Planejamento Controlado e Envelopes)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from cockpit.api.session_auth import LocalSessionManager
from cockpit.domain.enums import (
    EngineeringMemoryType,
    MemoryReviewState,
    MemoryValidityStatus,
)
from cockpit.domain.models import CommandSpec, PlannedStepSpec
from cockpit.repositories.store import (
    CockpitRepository,
    ConcurrentModificationError,
    GoalBudgetExhaustedError,
    MissingEvidenceReferenceError,
)
from cockpit.services.engineering_memory import (
    EngineeringMemoryService,
    MemoryIntegrityError,
    MemoryNotFoundError,
    MemoryStateError,
    MemoryValidationError,
)
from cockpit.services.mission_envelope import (
    EnvelopeIntegrityError,
    EnvelopeNotFoundError,
    EnvelopeStateError,
    EnvelopeValidationError,
    MissionEnvelopeService,
)
from cockpit.services.planner import (
    ControlledPlannerService,
    PlanningBudgetError,
    PlanningIntegrityError,
    PlanningValidationError,
)


class RecordMemoryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    memory_type: EngineeringMemoryType
    title: str
    summary: str
    origin_kind: str
    origin_ref: str
    author: str
    mission_id: str | None = None
    envelope_id: str | None = None
    context_text: str = ""
    cause_text: str = ""
    fix_text: str = ""
    applicability_scope: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    evidence_ids: list[str] = Field(default_factory=list)
    transient_env_failure: bool = False


class ReviewMemoryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    approved: bool
    reviewed_by: str
    review_rationale: str


class MemoryTransitionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    actor: str
    rationale: str


class SupersedeMemoryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    project_id: str
    actor: str
    rationale: str
    title: str | None = None
    summary: str | None = None
    context_text: str | None = None
    cause_text: str | None = None
    fix_text: str | None = None
    applicability_scope: list[str] | None = None
    tags: list[str] | None = None
    evidence_ids: list[str] | None = None
    transient_env_failure: bool | None = None
    mission_id: str | None = None
    envelope_id: str | None = None


class CreatePlanRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    goal_id: str
    objective: str
    base_ref: str
    steps: list[PlannedStepSpec]
    max_missions_per_goal: int
    max_total_retries_per_goal: int = 0
    actor: str = "planner"
    package_id: str | None = None
    decision_ids: list[str] = Field(default_factory=list)
    requires_clarification: bool = False


class ValidateEnvelopeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    actor: str = "validator"


class ReplanStepRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    actor: str
    replan_rationale: str
    prior_verification_ref: str | None = None
    objective: str | None = None
    allowed_write_paths: list[str] | None = None
    acceptance_criteria: list[str] | None = None
    allowed_commands: list[CommandSpec] | None = None


def create_l2_router(
    repo: CockpitRepository,
    *,
    session_manager: LocalSessionManager,
) -> APIRouter:
    """Cria APIRouter dedicado à Fase 2, delegando estritamente aos serviços existentes."""
    router = APIRouter()
    memory_svc = EngineeringMemoryService(repo)
    planner_svc = ControlledPlannerService(repo)
    envelope_svc = MissionEnvelopeService(repo)

    def _require_project(project_id: str) -> None:
        if repo.get_project(project_id) is None:
            raise HTTPException(status_code=404, detail="Projeto não encontrado.")

    @router.get("/api/projects/{project_id}/memories", dependencies=[Depends(session_manager.require_session)])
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

    @router.post(
        "/api/projects/{project_id}/memories",
        status_code=201,
        dependencies=[Depends(session_manager.require_session)],
    )
    def record_project_memory(
        project_id: str,
        body: RecordMemoryRequest,
    ) -> dict[str, Any]:
        _require_project(project_id)
        try:
            entry = memory_svc.record_memory(
                project_id=project_id,
                memory_type=body.memory_type,
                title=body.title,
                summary=body.summary,
                origin_kind=body.origin_kind,
                origin_ref=body.origin_ref,
                author=body.author,
                mission_id=body.mission_id,
                envelope_id=body.envelope_id,
                context_text=body.context_text,
                cause_text=body.cause_text,
                fix_text=body.fix_text,
                applicability_scope=body.applicability_scope,
                tags=body.tags,
                evidence_ids=body.evidence_ids,
                transient_env_failure=body.transient_env_failure,
            )
        except (MemoryValidationError, ValueError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return entry.model_dump()

    @router.get("/api/memories/{memory_id}/events", dependencies=[Depends(session_manager.require_session)])
    def list_memory_events(memory_id: str) -> list[dict[str, Any]]:
        if repo.get_engineering_memory(memory_id) is None:
            raise HTTPException(status_code=404, detail="Memória de engenharia não encontrada.")
        return [ev.model_dump() for ev in repo.list_engineering_memory_events(memory_id)]

    @router.post(
        "/api/memories/{memory_id}/review",
        dependencies=[Depends(session_manager.require_session)],
    )
    def review_memory(memory_id: str, body: ReviewMemoryRequest) -> dict[str, Any]:
        try:
            entry = memory_svc.review_memory(
                memory_id,
                approved=body.approved,
                reviewed_by=body.reviewed_by,
                review_rationale=body.review_rationale,
            )
        except MemoryNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except (
            MemoryStateError,
            MemoryIntegrityError,
            ConcurrentModificationError,
            MissingEvidenceReferenceError,
        ) as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except MemoryValidationError as exc:
            status = 409 if "evidence_ids" in str(exc) else 422
            raise HTTPException(status_code=status, detail=str(exc)) from exc
        return entry.model_dump()

    @router.post(
        "/api/memories/{memory_id}/stale",
        dependencies=[Depends(session_manager.require_session)],
    )
    def mark_memory_stale(memory_id: str, body: MemoryTransitionRequest) -> dict[str, Any]:
        try:
            entry = memory_svc.mark_stale(
                memory_id,
                actor=body.actor,
                rationale=body.rationale,
            )
        except MemoryNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except (MemoryStateError, MemoryIntegrityError, ConcurrentModificationError) as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except MemoryValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return entry.model_dump()

    @router.post(
        "/api/memories/{memory_id}/retire",
        dependencies=[Depends(session_manager.require_session)],
    )
    def retire_memory(memory_id: str, body: MemoryTransitionRequest) -> dict[str, Any]:
        try:
            entry = memory_svc.retire_memory(
                memory_id,
                actor=body.actor,
                rationale=body.rationale,
            )
        except MemoryNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except (MemoryStateError, MemoryIntegrityError, ConcurrentModificationError) as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except MemoryValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return entry.model_dump()

    @router.post(
        "/api/memories/{memory_id}/supersede",
        status_code=201,
        dependencies=[Depends(session_manager.require_session)],
    )
    def supersede_memory(memory_id: str, body: SupersedeMemoryRequest) -> dict[str, Any]:
        try:
            entry = memory_svc.supersede_memory(
                memory_id,
                project_id=body.project_id,
                actor=body.actor,
                rationale=body.rationale,
                title=body.title,
                summary=body.summary,
                context_text=body.context_text,
                cause_text=body.cause_text,
                fix_text=body.fix_text,
                applicability_scope=body.applicability_scope,
                tags=body.tags,
                evidence_ids=body.evidence_ids,
                transient_env_failure=body.transient_env_failure,
                mission_id=body.mission_id,
                envelope_id=body.envelope_id,
            )
        except MemoryNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except (MemoryStateError, MemoryIntegrityError, ConcurrentModificationError) as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except (MemoryValidationError, ValueError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return entry.model_dump()

    @router.get("/api/projects/{project_id}/plans", dependencies=[Depends(session_manager.require_session)])
    def list_project_plans(project_id: str) -> list[dict[str, Any]]:
        _require_project(project_id)
        return [plan.model_dump() for plan in repo.list_goal_plans(project_id)]

    @router.post(
        "/api/projects/{project_id}/plans",
        status_code=201,
        dependencies=[Depends(session_manager.require_session)],
    )
    def create_project_plan(project_id: str, body: CreatePlanRequest) -> dict[str, Any]:
        _require_project(project_id)
        try:
            plan = planner_svc.create_plan(
                project_id=project_id,
                goal_id=body.goal_id,
                objective=body.objective,
                base_ref=body.base_ref,
                steps=body.steps,
                max_missions_per_goal=body.max_missions_per_goal,
                max_total_retries_per_goal=body.max_total_retries_per_goal,
                actor=body.actor,
                package_id=body.package_id,
                decision_ids=body.decision_ids,
                requires_clarification=body.requires_clarification,
            )
        except (
            PlanningBudgetError,
            PlanningIntegrityError,
            GoalBudgetExhaustedError,
            ConcurrentModificationError,
        ) as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except (PlanningValidationError, ValueError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return plan.model_dump()

    @router.post(
        "/api/plans/{plan_id}/steps/{step_id}/replan",
        dependencies=[Depends(session_manager.require_session)],
    )
    def replan_goal_step(
        plan_id: str,
        step_id: str,
        body: ReplanStepRequest,
    ) -> dict[str, Any]:
        plan = repo.get_goal_plan(plan_id)
        if plan is None:
            raise HTTPException(status_code=404, detail="GoalPlan não encontrado.")
        if not any(step.id == step_id for step in plan.steps):
            raise HTTPException(status_code=404, detail="Etapa não encontrada neste plano.")
        try:
            updated_plan, new_envelope = planner_svc.replan_step(
                plan_id,
                step_id,
                actor=body.actor,
                replan_rationale=body.replan_rationale,
                prior_verification_ref=body.prior_verification_ref,
                objective=body.objective,
                allowed_write_paths=body.allowed_write_paths,
                acceptance_criteria=body.acceptance_criteria,
                allowed_commands=body.allowed_commands,
            )
        except (
            PlanningBudgetError,
            PlanningIntegrityError,
            GoalBudgetExhaustedError,
            ConcurrentModificationError,
        ) as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except (PlanningValidationError, ValueError) as exc:
            status = 409 if "status atual" in str(exc) else 422
            raise HTTPException(status_code=status, detail=str(exc)) from exc
        return {
            "plan": updated_plan.model_dump(),
            "envelope": new_envelope.model_dump(),
        }

    @router.get("/api/projects/{project_id}/envelopes", dependencies=[Depends(session_manager.require_session)])
    def list_project_envelopes(
        project_id: str,
        mission_id: str | None = None,
    ) -> list[dict[str, Any]]:
        _require_project(project_id)
        return [
            env.model_dump()
            for env in repo.list_mission_envelopes(project_id, mission_id=mission_id)
        ]

    @router.get("/api/envelopes/{envelope_id}/transitions", dependencies=[Depends(session_manager.require_session)])
    def list_envelope_transitions(envelope_id: str) -> list[dict[str, Any]]:
        if repo.get_mission_envelope(envelope_id) is None:
            raise HTTPException(status_code=404, detail="MissionEnvelope não encontrado.")
        return [
            tr.model_dump()
            for tr in repo.list_mission_envelope_transitions(envelope_id)
        ]

    @router.post(
        "/api/envelopes/{envelope_id}/validate",
        dependencies=[Depends(session_manager.require_session)],
    )
    def validate_envelope(
        envelope_id: str,
        body: ValidateEnvelopeRequest | None = None,
    ) -> dict[str, Any]:
        actor = body.actor if body is not None else "validator"
        try:
            envelope = envelope_svc.validate_envelope(envelope_id, actor=actor)
        except EnvelopeNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except (EnvelopeStateError, EnvelopeIntegrityError, ConcurrentModificationError) as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except EnvelopeValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return envelope.model_dump()

    return router
