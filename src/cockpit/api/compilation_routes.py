"""Rotas FastAPI para Mapa de Contexto, Compilação, Aprovação, Pacotes, Diff e Resultados."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from fastapi.responses import JSONResponse

from cockpit.api.schemas import (
    ApproveRequest,
    CompileRequest,
    DecisionRevokeRequest,
    OutcomeCreateRequest,
    ResourceSelectionInput,
)
from cockpit.api.session_auth import LocalSessionManager
from cockpit.domain.enums import RouteType, SelectionDecision
from cockpit.domain.models import Outcome
from cockpit.ingestion.skill_resources import GitOriginError, _resolve_git_context
from cockpit.repositories.store import CockpitRepository
from cockpit.services.compiler import ContextCompiler
from cockpit.services.governance import GovernanceService
from cockpit.services.skill_resource_governance import ForbiddenResourceOverrideError


def create_compilation_router(
    repo: CockpitRepository,
    compiler: ContextCompiler,
    gov: GovernanceService,
    *,
    session_manager: LocalSessionManager,
) -> APIRouter:
    """Cria APIRouter dedicado a Grafo, Compilação, Aprovação, Pacotes e Resultados."""
    router = APIRouter()

    def _validate_stage_resource_commits(
        stage_id: str, selections: dict[str, list[ResourceSelectionInput]]
    ) -> None:
        if not selections:
            return
        stage = repo.get_stage(stage_id)
        if not stage:
            raise HTTPException(
                status_code=404,
                detail={"error_code": "stage_not_found", "message": "Etapa não encontrada."},
            )
        project = repo.get_project(stage.project_id)
        if not project or not project.source_root:
            raise HTTPException(
                status_code=422,
                detail={"error_code": "origin_not_verifiable", "message": "Origem Git verificável indisponível para o projeto/commit."},
            )
        root_path = Path(project.source_root)
        for items in selections.values():
            for item in items:
                if item.observed_commit_sha:
                    try:
                        _resolve_git_context(root_path, item.observed_commit_sha)
                    except GitOriginError as exc:
                        raise HTTPException(
                            status_code=422,
                            detail={"error_code": "origin_not_verifiable", "message": "Origem Git verificável indisponível para o projeto/commit."},
                        ) from exc

    # --- Mapa Vivo de Contexto (Cytoscape.js) ---

    @router.get("/api/stages/{stage_id}/graph", dependencies=[Depends(session_manager.require_session)])
    def get_stage_graph(
        stage_id: str,
        budget_limit: Annotated[int, Query(ge=50)] = 1200,
        route: Annotated[RouteType, Query()] = RouteType.FOCUS,
    ) -> dict[str, Any]:
        stage = repo.get_stage(stage_id)
        if not stage:
            raise HTTPException(status_code=404, detail="Etapa não encontrada.")
        project = repo.get_project(stage.project_id)
        if project is None:
            raise HTTPException(status_code=404, detail="Projeto não encontrado.")

        compiled = compiler.compile_route(stage_id, route, budget_limit)
        cand_map = {c.entity_id: c for c in compiled.candidates}

        items = repo.list_context_items(project.id)
        decisions = repo.list_decisions(project.id)
        evidences = repo.list_evidence(project.id)
        relations = repo.list_relations(project.id)
        enabled_skills = repo.list_enabled_skills_for_project(project.id)

        nodes: list[dict[str, Any]] = [
            {
                "id": stage.id,
                "label": stage.title,
                "nodeType": "stage",
                "lifecycleState": stage.status.value,
                "verificationState": "not_applicable",
                "mandatory": True,
                "selected": True,
                "reasonCode": "required_by_stage",
                "reasonText": "Etapa ativa de desenvolvimento.",
                "estimatedTokens": compiled.fixed_tokens,
                "details": stage.model_dump(),
            }
        ]
        edges: list[dict[str, Any]] = []

        for item in items:
            c = cand_map.get(item.id)
            nodes.append(
                {
                    "id": item.id,
                    "label": item.title,
                    "nodeType": item.item_type.value,
                    "lifecycleState": item.lifecycle_state.value,
                    "verificationState": item.verification_state.value,
                    "mandatory": item.mandatory,
                    "selected": bool(c and c.decision == SelectionDecision.INCLUDED),
                    "includedLevel": c.included_level.value if c and c.included_level else None,
                    "reasonCode": c.reason_code.value if c else "excluded_low_relevance",
                    "reasonText": c.reason_text if c else "Fora da etapa ativa.",
                    "estimatedTokens": c.estimated_tokens if c else 0,
                    "details": item.model_dump(),
                }
            )
            if item.stage_id == stage.id or item.mandatory:
                edges.append(
                    {
                        "id": f"e_{item.id}_{stage.id}",
                        "source": item.id,
                        "target": stage.id,
                        "relationType": "applies_to",
                        "dashed": False,
                    }
                )

        for dec in decisions:
            c = cand_map.get(dec.id)
            short_label = dec.statement[:42] + ("..." if len(dec.statement) > 42 else "")
            nodes.append(
                {
                    "id": dec.id,
                    "label": short_label,
                    "nodeType": "decision",
                    "lifecycleState": dec.lifecycle_state.value,
                    "verificationState": dec.verification_state.value,
                    "mandatory": dec.mandatory,
                    "selected": bool(c and c.decision == SelectionDecision.INCLUDED),
                    "includedLevel": c.included_level.value if c and c.included_level else None,
                    "reasonCode": c.reason_code.value if c else "excluded_low_relevance",
                    "reasonText": c.reason_text if c else "Decisão histórica do projeto.",
                    "estimatedTokens": c.estimated_tokens if c else 0,
                    "details": dec.model_dump(),
                }
            )
            if dec.stage_id == stage.id or (c and c.decision == SelectionDecision.INCLUDED):
                edges.append(
                    {
                        "id": f"e_{dec.id}_{stage.id}",
                        "source": dec.id,
                        "target": stage.id,
                        "relationType": "accepted_as",
                        "dashed": dec.stage_id is None,
                    }
                )

        for skl in enabled_skills:
            c = cand_map.get(skl.id)
            nodes.append(
                {
                    "id": skl.id,
                    "label": skl.name,
                    "nodeType": "skill",
                    "lifecycleState": skl.review_state.value,
                    "verificationState": "verified" if skl.reviewed_by else "unverified",
                    "mandatory": False,
                    "selected": bool(c and c.decision == SelectionDecision.INCLUDED),
                    "includedLevel": c.included_level.value if c and c.included_level else None,
                    "reasonCode": c.reason_code.value if c else "not_approved",
                    "reasonText": c.reason_text if c else "Skill habilitada no projeto.",
                    "estimatedTokens": c.estimated_tokens if c else 0,
                    "details": skl.model_dump(),
                }
            )
            edges.append(
                {
                    "id": f"e_{skl.id}_{stage.id}",
                    "source": skl.id,
                    "target": stage.id,
                    "relationType": "skill_for",
                    "dashed": bool(c and c.included_level and c.included_level.value == "N1"),
                }
            )

        for ev in evidences:
            links = repo.list_evidence_links_for_evidence(ev.id)
            short_loc = Path(ev.locator).name if "/" in ev.locator or "\\" in ev.locator else ev.locator[:30]
            nodes.append(
                {
                    "id": ev.id,
                    "label": f"Ev: {short_loc}",
                    "nodeType": "evidence",
                    "lifecycleState": "captured",
                    "verificationState": "not_applicable",
                    "hashState": "hashed" if ev.content_hash else "unhashed",
                    "mandatory": False,
                    "selected": True,
                    "reasonCode": "supports",
                    "reasonText": f"Fonte ({ev.source_type.value}): {ev.locator}",
                    "estimatedTokens": 0,
                    "details": ev.model_dump(),
                }
            )
            for link in links:
                target_id = link.context_item_id or link.decision_id
                if target_id:
                    edges.append(
                        {
                            "id": f"e_{ev.id}_{target_id}_{link.relation_type.value}",
                            "source": ev.id,
                            "target": target_id,
                            "relationType": link.relation_type.value,
                            "dashed": link.relation_type.value == "contradicts",
                        }
                    )

        for rel in relations:
            edges.append(
                {
                    "id": rel.id,
                    "source": rel.from_entity_id,
                    "target": rel.to_entity_id,
                    "relationType": rel.relation_type.value,
                    "dashed": rel.relation_type.value in ("contradicts", "related_to"),
                }
            )

        return {
            "stage": stage.model_dump(),
            "route": route.value,
            "budgetLimit": budget_limit,
            "estimatedTokens": compiled.estimated_tokens,
            "status": compiled.status.value,
            "warnings": compiled.warnings,
            "blockingReasons": compiled.blocking_reasons,
            "nodes": nodes,
            "edges": edges,
            "stats": {"nodes": len(nodes), "edges": len(edges)},
        }

    # --- Compilação, Aprovação, Pacotes, Diff e Resultados ---

    @router.post(
        "/api/stages/{stage_id}/compile",
        dependencies=[Depends(session_manager.require_session)],
    )
    def compile_stage(stage_id: str, body: CompileRequest) -> dict[str, Any]:
        _validate_stage_resource_commits(stage_id, body.resource_selections)
        raw_selections = {
            k: [item.model_dump() for item in items]
            for k, items in body.resource_selections.items()
        }
        try:
            routes = compiler.compile_both_routes(
                stage_id,
                body.budget_limit,
                target_harness=body.target_harness,
                optional_overrides=body.optional_overrides,
                resource_selections=raw_selections,
                resource_overrides=body.resource_overrides,
            )
        except ForbiddenResourceOverrideError as exc:
            raise HTTPException(
                status_code=403,
                detail={
                    "error_code": "forbidden_resource_override",
                    "message": "Override humano não permitido para recurso N3 não autorizado, com divergência de integridade ou suspeita de segredo.",
                },
            ) from exc
        return {
            "focus": routes[RouteType.FOCUS].model_dump(),
            "coverage": routes[RouteType.COVERAGE].model_dump(),
        }

    @router.post("/api/stages/{stage_id}/approve", dependencies=[Depends(session_manager.require_session)])
    def approve_stage(
        stage_id: str,
        body: ApproveRequest,
        request: Request,
        idempotency_key_header: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
    ) -> Any:
        session_ctx = request.state.session_ctx
        effective_key = (idempotency_key_header or body.idempotency_key or "").strip()
        if not effective_key:
            raise HTTPException(
                status_code=422,
                detail="Idempotency-Key (header ou campo idempotency_key) é obrigatório na aprovação.",
            )
        _validate_stage_resource_commits(stage_id, body.resource_selections)
        raw_selections = {
            k: [item.model_dump() for item in items]
            for k, items in body.resource_selections.items()
        }
        try:
            res = gov.approve_and_freeze_package(
                stage_id=stage_id,
                route=body.route,
                budget_limit=body.budget_limit,
                rationale=body.rationale,
                actor=body.actor,
                target_harness=body.target_harness,
                optional_overrides=body.optional_overrides,
                resource_selections=raw_selections,
                resource_overrides=body.resource_overrides,
                expected_compilation_fingerprint=body.expected_compilation_fingerprint,
                idempotency_key=effective_key,
                auth_audit=session_ctx.to_audit_dict(body.actor),
            )
        except ForbiddenResourceOverrideError as exc:
            raise HTTPException(
                status_code=403,
                detail={
                    "error_code": "forbidden_resource_override",
                    "message": "Override humano não permitido para recurso N3 não autorizado, com divergência de integridade ou suspeita de segredo.",
                },
            ) from exc
        if res.status.value in ("conflict", "stale_source"):
            return JSONResponse(status_code=409, content=res.model_dump())
        return res.model_dump()

    @router.get("/api/stages/{stage_id}/packages", dependencies=[Depends(session_manager.require_session)])
    def list_stage_packages(stage_id: str) -> list[dict[str, Any]]:
        return [p.model_dump() for p in repo.list_packages_for_stage(stage_id)]

    @router.get("/api/packages/diff", dependencies=[Depends(session_manager.require_session)])
    def diff_packages(
        previous_id: str = Query(..., min_length=1),
        current_id: str = Query(..., min_length=1),
    ) -> dict[str, Any]:
        return gov.diff_packages(previous_id, current_id).model_dump()

    @router.get("/api/packages/{package_id}", dependencies=[Depends(session_manager.require_session)])
    def get_package(package_id: str) -> dict[str, Any]:
        pkg = repo.get_package(package_id)
        if not pkg:
            raise HTTPException(status_code=404, detail="Pacote não encontrado.")
        items = [i.model_dump() for i in repo.list_package_items(package_id)]
        return {**pkg.model_dump(), "items": items}

    @router.get("/api/packages/{package_id}/outcomes", dependencies=[Depends(session_manager.require_session)])
    def list_outcomes(package_id: str) -> list[dict[str, Any]]:
        return [o.model_dump() for o in repo.list_outcomes(package_id)]

    @router.patch(
        "/api/decisions/{decision_id}/revoke",
        dependencies=[Depends(session_manager.require_session)],
    )
    def revoke_decision(decision_id: str, body: DecisionRevokeRequest) -> dict[str, Any]:
        res = gov.revoke_decision(decision_id, body.rationale)
        if res.status.value == "not_found":
            raise HTTPException(status_code=404, detail=res.message)
        if res.status.value == "invalid_input":
            raise HTTPException(status_code=422, detail=res.message)
        return res.model_dump()

    @router.post(
        "/api/packages/{package_id}/outcomes",
        dependencies=[Depends(session_manager.require_session)],
    )
    def create_outcome(package_id: str, body: OutcomeCreateRequest) -> dict[str, Any]:
        res = gov.record_outcome(
            Outcome(
                package_id=package_id,
                harness=body.harness,
                result=body.result,
                tests_summary=body.tests_summary,
                actual_tokens=body.actual_tokens,
                measurement_source=body.measurement_source,
                prep_time_minutes=body.prep_time_minutes,
                task_label=body.task_label,
                alternative_route_note=body.alternative_route_note,
                context_sufficiency=body.context_sufficiency,
                missing_context_categories=body.missing_context_categories,
                missing_context=body.missing_context,
                unnecessary_context=body.unnecessary_context,
                rework_notes=body.rework_notes,
            )
        )
        if res.status.value == "invalid_input":
            raise HTTPException(status_code=422, detail=res.message)
        return res.model_dump()

    return router
