"""API FastAPI local expondo o núcleo determinístico do Cockpit de Contexto."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Annotated, Any

from fastapi import FastAPI, Header, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from cockpit import __version__
from cockpit.domain.enums import (
    CandidateStatus,
    ContextItemType,
    ContextSufficiency,
    LifecycleState,
    OutcomeResult,
    RouteType,
    SelectionDecision,
    VerificationState,
)
from cockpit.domain.models import (
    ContextItem,
    Decision,
    Outcome,
    Project,
    ProjectSkill,
    Stage,
)
from cockpit.repositories.database import Database
from cockpit.repositories.store import CockpitRepository
from cockpit.services.compiler import ContextCompiler
from cockpit.services.governance import GovernanceService

DEFAULT_DB_PATH = Path(__file__).resolve().parents[3] / "data" / "cockpit.db"
FRONTEND_DIST_DIR = Path(__file__).resolve().parents[3] / "frontend" / "dist"


class ProjectCreateRequest(BaseModel):
    name: str = Field(min_length=1)
    north_star: str = Field(min_length=1)
    description: str = ""


class StageCreateRequest(BaseModel):
    title: str = Field(min_length=1)
    objective: str = Field(min_length=1)
    scope: list[str] = Field(default_factory=list)
    done_criteria: list[str] = Field(default_factory=list)
    parent_stage_id: str | None = None


class ContextItemCreateRequest(BaseModel):
    stage_id: str | None = None
    item_type: ContextItemType
    title: str = Field(min_length=1)
    payload: dict[str, Any]
    scope: list[str] = Field(default_factory=list)
    lifecycle_state: LifecycleState = LifecycleState.CAPTURED
    verification_state: VerificationState = VerificationState.UNVERIFIED
    mandatory: bool = False
    author: str = "human"


class ItemStateUpdateRequest(BaseModel):
    lifecycle_state: LifecycleState | None = None
    verification_state: VerificationState | None = None


class DecisionCreateRequest(BaseModel):
    stage_id: str | None = None
    statement: str = Field(min_length=1)
    rationale: str = Field(min_length=1)
    scope: list[str] = Field(default_factory=list)
    mandatory: bool = False
    author: str = "human"


class SkillToggleRequest(BaseModel):
    enabled: bool
    approved_by: str = "human"


class CompileRequest(BaseModel):
    budget_limit: int = Field(default=1200, ge=50)
    target_harness: str | None = None
    optional_overrides: dict[str, SelectionDecision] = Field(default_factory=dict)
    resource_selections: dict[str, list[dict[str, Any]]] = Field(default_factory=dict)
    resource_overrides: dict[str, dict[str, SelectionDecision]] = Field(default_factory=dict)


class ApproveRequest(BaseModel):
    route: RouteType
    budget_limit: int = Field(ge=50)
    rationale: str = Field(min_length=1)
    actor: str = "human"
    target_harness: str | None = None
    optional_overrides: dict[str, SelectionDecision] = Field(default_factory=dict)
    resource_selections: dict[str, list[dict[str, Any]]] = Field(default_factory=dict)
    resource_overrides: dict[str, dict[str, SelectionDecision]] = Field(default_factory=dict)
    expected_compilation_fingerprint: str = Field(min_length=1)
    idempotency_key: str | None = None


class OutcomeCreateRequest(BaseModel):
    harness: str = Field(min_length=1)
    result: OutcomeResult
    tests_summary: str = ""
    actual_tokens: int | None = Field(default=None, ge=0)
    measurement_source: str | None = None
    prep_time_minutes: float | None = Field(default=None, ge=0)
    task_label: str = ""
    alternative_route_note: str = ""
    context_sufficiency: ContextSufficiency = ContextSufficiency.NOT_ASSESSED
    missing_context_categories: list[str] = Field(default_factory=list)
    missing_context: str = ""
    unnecessary_context: str = ""
    rework_notes: str = ""


class DecisionRevokeRequest(BaseModel):
    rationale: str = Field(min_length=1)


class ItemRetireRequest(BaseModel):
    rationale: str = Field(min_length=1)
    actor: str = "human"
    stage_id: str | None = None


class ProjectSourceRootRequest(BaseModel):
    source_root: str = Field(min_length=1)


class CandidatePromoteRequest(BaseModel):
    stage_id: str | None = None
    title: str | None = None
    payload: dict[str, Any] | None = None
    scope: list[str] | None = None
    mandatory: bool = False
    author: str = "human"
    review_duration_seconds: float | None = Field(default=None, ge=0)


class CandidateDismissRequest(BaseModel):
    review_duration_seconds: float | None = Field(default=None, ge=0)


def create_app(db_path: str | Path | None = None, *, port: int | None = None) -> FastAPI:
    resolved_db = Path(db_path or os.environ.get("COCKPIT_DB_PATH", str(DEFAULT_DB_PATH)))
    resolved_port = port if port is not None else int(os.environ.get("COCKPIT_PORT", "8000"))
    allowed_ports = {5173, 8000, resolved_port}
    allowed_origins = [
        f"http://{host}:{p}"
        for host in ("127.0.0.1", "localhost", "[::1]")
        for p in sorted(allowed_ports)
    ]
    allowed_origins_set = set(allowed_origins)
    db = Database(resolved_db)
    repo = CockpitRepository(db)
    compiler = ContextCompiler(repo)
    gov = GovernanceService(repo, compiler)

    app = FastAPI(
        title="Cockpit de Contexto — API Local",
        version=__version__,
        description="API local-first (127.0.0.1) para o núcleo determinístico do Cockpit de Contexto.",
    )

    app.add_middleware(
        TrustedHostMiddleware,
        allowed_hosts=["127.0.0.1", "localhost", "testserver"],
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=allowed_origins,
        allow_credentials=False,
        allow_methods=["GET", "POST", "PATCH", "OPTIONS"],
        allow_headers=["Content-Type", "Idempotency-Key"],
    )

    @app.middleware("http")
    async def reject_cross_origin_writes(request: Request, call_next: Any) -> Any:
        if request.method in {"POST", "PUT", "PATCH", "DELETE"}:
            origin = request.headers.get("origin")
            if origin and origin not in allowed_origins_set:
                return JSONResponse(
                    status_code=403,
                    content={
                        "detail": "Origem não permitida para operações de escrita na API local."
                    },
                )
        return await call_next(request)

    @app.get("/api/health")
    def health() -> dict[str, str]:
        return {"status": "ok", "version": __version__, "db_path": str(resolved_db)}

    # --- Projects & Stages ---

    @app.get("/api/projects")
    def list_projects() -> list[dict[str, Any]]:
        return [p.model_dump() for p in repo.list_projects()]

    @app.post("/api/projects")
    def create_project(body: ProjectCreateRequest) -> dict[str, Any]:
        res = gov.register_project(
            Project(name=body.name, north_star=body.north_star, description=body.description)
        )
        if res.status.value == "invalid_input":
            raise HTTPException(status_code=422, detail=res.message)
        assert res.data is not None
        return res.data.model_dump()

    @app.get("/api/projects/{project_id}/stages")
    def list_stages(project_id: str) -> list[dict[str, Any]]:
        if not repo.get_project(project_id):
            raise HTTPException(status_code=404, detail="Projeto não encontrado.")
        return [s.model_dump() for s in repo.list_stages(project_id)]

    @app.post("/api/projects/{project_id}/stages")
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

    # --- Context Items, Decisions, Evidence & Skills ---

    @app.get("/api/projects/{project_id}/items")
    def list_items(project_id: str) -> list[dict[str, Any]]:
        return [i.model_dump() for i in repo.list_context_items(project_id)]

    @app.post("/api/projects/{project_id}/items")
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

    @app.patch("/api/items/{item_id}/state")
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

    @app.post("/api/items/{item_id}/confirm-evidence")
    def confirm_item_evidence(item_id: str) -> Any:
        res = gov.confirm_item_evidence_revalidation(item_id, actor="human")
        if res.status.value == "not_found":
            raise HTTPException(status_code=404, detail=res.message)
        if res.status.value == "conflict":
            return JSONResponse(status_code=409, content=res.model_dump())
        return res.model_dump()

    @app.post("/api/items/{item_id}/retire")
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

    @app.get("/api/projects/{project_id}/decisions")
    def list_decisions(project_id: str) -> list[dict[str, Any]]:
        return [d.model_dump() for d in repo.list_decisions(project_id)]

    @app.post("/api/projects/{project_id}/decisions")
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

    @app.get("/api/projects/{project_id}/evidence")
    def list_evidence(project_id: str) -> list[dict[str, Any]]:
        return [e.model_dump() for e in repo.list_evidence(project_id)]

    @app.post("/api/projects/{project_id}/verify-sources")
    def verify_sources(project_id: str) -> dict[str, Any]:
        return gov.verify_local_sources(project_id).model_dump()

    @app.get("/api/projects/{project_id}/metrics")
    def get_project_metrics(project_id: str) -> dict[str, Any]:
        res = gov.get_project_metrics(project_id)
        if res.status.value == "not_found":
            raise HTTPException(status_code=404, detail=res.message)
        return res.model_dump()

    @app.get("/api/projects/{project_id}/skills")
    def list_project_skills(project_id: str) -> list[dict[str, Any]]:
        all_skills = repo.list_skills()
        enabled_ids = {s.id for s in repo.list_enabled_skills_for_project(project_id)}
        return [{**s.model_dump(), "enabled": s.id in enabled_ids} for s in all_skills]

    @app.post("/api/projects/{project_id}/skills/{skill_id}/toggle")
    def toggle_project_skill(
        project_id: str, skill_id: str, body: SkillToggleRequest
    ) -> dict[str, Any]:
        if not repo.get_skill(skill_id):
            raise HTTPException(status_code=404, detail="Skill não encontrada.")
        ps = repo.set_project_skill(
            ProjectSkill(
                project_id=project_id,
                skill_id=skill_id,
                enabled=body.enabled,
                approved_by=body.approved_by,
            )
        )
        return ps.model_dump()

    # --- Mapa Vivo de Contexto (Cytoscape.js) ---

    @app.get("/api/stages/{stage_id}/graph")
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
                    "verificationState": "verified" if ev.content_hash else "supported",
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

    @app.post("/api/stages/{stage_id}/compile")
    def compile_stage(stage_id: str, body: CompileRequest) -> dict[str, Any]:
        routes = compiler.compile_both_routes(
            stage_id,
            body.budget_limit,
            target_harness=body.target_harness,
            optional_overrides=body.optional_overrides,
            resource_selections=body.resource_selections,
            resource_overrides=body.resource_overrides,
        )
        return {
            "focus": routes[RouteType.FOCUS].model_dump(),
            "coverage": routes[RouteType.COVERAGE].model_dump(),
        }

    @app.post("/api/stages/{stage_id}/approve")
    def approve_stage(
        stage_id: str,
        body: ApproveRequest,
        idempotency_key_header: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
    ) -> Any:
        effective_key = (idempotency_key_header or body.idempotency_key or "").strip()
        if not effective_key:
            raise HTTPException(
                status_code=422,
                detail="Idempotency-Key (header ou campo idempotency_key) é obrigatório na aprovação.",
            )
        res = gov.approve_and_freeze_package(
            stage_id=stage_id,
            route=body.route,
            budget_limit=body.budget_limit,
            rationale=body.rationale,
            actor=body.actor,
            target_harness=body.target_harness,
            optional_overrides=body.optional_overrides,
            resource_selections=body.resource_selections,
            resource_overrides=body.resource_overrides,
            expected_compilation_fingerprint=body.expected_compilation_fingerprint,
            idempotency_key=effective_key,
        )
        if res.status.value in ("conflict", "stale_source"):
            return JSONResponse(status_code=409, content=res.model_dump())
        return res.model_dump()

    @app.get("/api/stages/{stage_id}/packages")
    def list_stage_packages(stage_id: str) -> list[dict[str, Any]]:
        return [p.model_dump() for p in repo.list_packages_for_stage(stage_id)]

    @app.get("/api/packages/diff")
    def diff_packages(
        previous_id: str = Query(..., min_length=1),
        current_id: str = Query(..., min_length=1),
    ) -> dict[str, Any]:
        return gov.diff_packages(previous_id, current_id).model_dump()

    @app.get("/api/packages/{package_id}")
    def get_package(package_id: str) -> dict[str, Any]:
        pkg = repo.get_package(package_id)
        if not pkg:
            raise HTTPException(status_code=404, detail="Pacote não encontrado.")
        items = [i.model_dump() for i in repo.list_package_items(package_id)]
        return {**pkg.model_dump(), "items": items}

    @app.get("/api/packages/{package_id}/outcomes")
    def list_outcomes(package_id: str) -> list[dict[str, Any]]:
        return [o.model_dump() for o in repo.list_outcomes(package_id)]

    @app.patch("/api/decisions/{decision_id}/revoke")
    def revoke_decision(decision_id: str, body: DecisionRevokeRequest) -> dict[str, Any]:
        res = gov.revoke_decision(decision_id, body.rationale)
        if res.status.value == "not_found":
            raise HTTPException(status_code=404, detail=res.message)
        if res.status.value == "invalid_input":
            raise HTTPException(status_code=422, detail=res.message)
        return res.model_dump()

    @app.post("/api/packages/{package_id}/outcomes")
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

    # --- Marco 4A: Bootstrap Determinístico e Revisão Humana (ADR-013/014) ---

    @app.patch("/api/projects/{project_id}/source-root")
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

    @app.post("/api/projects/{project_id}/candidates/scan")
    def scan_project_candidates(project_id: str) -> dict[str, Any]:
        res = gov.scan_registered_project_manifests(project_id)
        if res.status.value == "not_found":
            raise HTTPException(status_code=404, detail=res.message)
        if res.status.value == "invalid_input":
            raise HTTPException(status_code=422, detail=res.message)
        return res.model_dump()

    @app.get("/api/projects/{project_id}/candidates")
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

    @app.post("/api/candidates/{candidate_id}/promote")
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

    @app.post("/api/candidates/{candidate_id}/dismiss")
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

    if FRONTEND_DIST_DIR.exists():
        app.mount("/", StaticFiles(directory=str(FRONTEND_DIST_DIR), html=True), name="frontend")

    return app


app = create_app()
