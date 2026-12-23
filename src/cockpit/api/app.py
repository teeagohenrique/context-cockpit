"""API FastAPI local expondo o núcleo determinístico do Cockpit de Contexto."""

from __future__ import annotations

import asyncio
import concurrent.futures
import os
import threading
import time
from collections.abc import Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from cockpit import __version__
from cockpit.api.evolution_routes import create_evolution_router
from cockpit.api.l2_routes import create_l2_router
from cockpit.api.l3_routes import create_l3_router
from cockpit.api.session_auth import SESSION_COOKIE_NAME, LocalSessionManager
from cockpit.config import resolve_db_path
from cockpit.domain.enums import (
    CandidateStatus,
    ContextItemType,
    ContextSufficiency,
    LifecycleState,
    OutcomeResult,
    ResourceAuthorizationState,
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
    Skill,
    SkillResourceAuthorization,
    SkillResourceRevocation,
    Stage,
)
from cockpit.export.renderer import CharDiv4Estimator, format_skill_resource_block
from cockpit.harness import (
    AclPolicyError,
    AppContainerConfig,
    AppContainerExecutionError,
    EnvContractError,
    PathContainmentError,
    resolve_harness_paths_from_env,
    run_python_in_appcontainer,
)
from cockpit.ingestion.skill_resources import (
    MAX_RESOURCE_BYTES,
    MAX_SELECTED_RESOURCES_PER_SKILL,
    GitOriginError,
    IntegrityMismatchError,
    InvalidResourcePathError,
    ResourceTooLargeError,
    SecretSuspectedError,
    UnsafeFileHandleError,
    UnsupportedPlatformError,
    _resolve_git_context,
    discover_skill_resources,
    load_verified_skill_resource,
    validate_resource_path,
)
from cockpit.repositories.database import Database
from cockpit.repositories.store import CockpitRepository
from cockpit.services.compiler import ContextCompiler
from cockpit.services.governance import GovernanceService
from cockpit.services.skill_resource_governance import (
    DecisionNotRevocableError,
    ForbiddenResourceOverrideError,
    ResourceNotFoundError,
    SkillResourceGovernanceService,
)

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


class ResourceSelectionInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    resource_path: str = Field(min_length=1)
    priority: int = Field(default=0, ge=0)
    observed_commit_sha: str | None = None

    @field_validator("resource_path")
    @classmethod
    def _canonical_path(cls, value: str) -> str:
        try:
            return validate_resource_path(value)
        except InvalidResourcePathError as exc:
            raise ValueError(str(exc)) from exc


class SkillResourceCatalogItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    resource_path: str
    size_bytes: int
    estimated_tokens: int | None = None
    origin_type: Literal["O1(a)"] = "O1(a)"
    observed_commit_sha: str
    skill_tree_oid: str
    blob_git_oid: str
    content_hash: str | None = None
    effective_state: ResourceAuthorizationState
    latest_decision_id: str | None = None
    authorized_skill_commit_sha: str | None = None
    preview: str | None = None
    preview_truncated: bool = False
    preview_status: Literal["ok", "blocked_secret", "blocked_size", "blocked_integrity"]
    error_code: str | None = None
    status_note: str = ""


class SkillResourceCatalogResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    project_id: str
    skill_id: str
    skill_name: str
    observed_commit_sha: str
    max_resource_bytes: int = MAX_RESOURCE_BYTES
    max_selected_per_skill: int = MAX_SELECTED_RESOURCES_PER_SKILL
    resources: list[SkillResourceCatalogItem]


class SkillResourceAuthorizeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    resource_path: str = Field(min_length=1)
    state: Literal[
        ResourceAuthorizationState.PENDING,
        ResourceAuthorizationState.AUTHORIZED,
        ResourceAuthorizationState.DENIED,
    ]
    rationale: str = ""
    decided_by: str = "human"

    @model_validator(mode="after")
    def _validate_request(self) -> SkillResourceAuthorizeRequest:
        try:
            validate_resource_path(self.resource_path)
        except InvalidResourcePathError as exc:
            raise ValueError(str(exc)) from exc
        if self.state == ResourceAuthorizationState.DENIED and not self.rationale.strip():
            raise ValueError("Justificativa obrigatória ao negar um recurso N3.")
        return self


class SkillResourceRevokeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision_id: str = Field(min_length=1)
    rationale: str = Field(min_length=1)
    revoked_by: str = "human"

    @field_validator("rationale")
    @classmethod
    def _non_blank_rationale(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Justificativa não pode ser vazia na revogação.")
        return value


class SkillResourceRevokeResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    revocation: SkillResourceRevocation
    effective_state: Literal[ResourceAuthorizationState.REVOKED] = ResourceAuthorizationState.REVOKED


class CompileRequest(BaseModel):
    budget_limit: int = Field(default=1200, ge=50)
    target_harness: str | None = None
    optional_overrides: dict[str, SelectionDecision] = Field(default_factory=dict)
    resource_selections: dict[str, list[ResourceSelectionInput]] = Field(default_factory=dict)
    resource_overrides: dict[str, dict[str, SelectionDecision]] = Field(default_factory=dict)


class ApproveRequest(BaseModel):
    route: RouteType
    budget_limit: int = Field(ge=50)
    rationale: str = Field(min_length=1)
    actor: str = "human"
    target_harness: str | None = None
    optional_overrides: dict[str, SelectionDecision] = Field(default_factory=dict)
    resource_selections: dict[str, list[ResourceSelectionInput]] = Field(default_factory=dict)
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


class HarnessExecutePythonRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: str = Field(..., min_length=1, max_length=16384)

    @field_validator("code")
    @classmethod
    def reject_nul_bytes(cls, value: str) -> str:
        if "\x00" in value:
            raise ValueError("code must not contain NUL bytes")
        return value


_BOOTSTRAP_EXPIRED_HTML = """<!DOCTYPE html>
<html lang="pt-BR">
<head>
  <meta charset="utf-8" />
  <title>Sessão expirada — Context Cockpit</title>
</head>
<body>
  <main>
    <h1>Link de acesso expirado ou já utilizado</h1>
    <p>O código de bootstrap é válido por 300 segundos e pode ser utilizado apenas uma vez.</p>
    <p>Para acessar novamente o Control Plane, abra a nova URL de bootstrap exibida no terminal do Cockpit.</p>
  </main>
</body>
</html>
"""


def create_app(
    db_path: str | Path | None = None,
    *,
    port: int | None = None,
    session_secret: str | None = None,
    bootstrap_code: str | None = None,
    bootstrap_ttl_seconds: float = 300.0,
    session_ttl_seconds: float = 3600.0,
    clock: Callable[[], float] = time.monotonic,
) -> FastAPI:
    resolved_db = resolve_db_path(db_path)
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
    harness_semaphore = threading.BoundedSemaphore(2)
    harness_executor = concurrent.futures.ThreadPoolExecutor(
        max_workers=2,
        thread_name_prefix="cockpit-harness",
    )
    harness_acquire_timeout_seconds = 0.5
    harness_acquire_poll_seconds = 0.05
    harness_shutting_down = False

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        nonlocal harness_shutting_down
        try:
            yield
        finally:
            harness_shutting_down = True
            harness_executor.shutdown(wait=False, cancel_futures=True)

    app = FastAPI(
        title="Cockpit de Contexto — API Local",
        version=__version__,
        description="API local-first (127.0.0.1) para o núcleo determinístico do Cockpit de Contexto.",
        lifespan=lifespan,
    )
    session_manager = LocalSessionManager(
        session_secret=session_secret,
        bootstrap_code=bootstrap_code,
        bootstrap_ttl_seconds=bootstrap_ttl_seconds,
        session_ttl_seconds=session_ttl_seconds,
        clock=clock,
    )
    app.state.session_manager = session_manager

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
    async def reject_cross_origin_api_requests(request: Request, call_next: Any) -> Any:
        if request.method in {"POST", "PUT", "PATCH", "DELETE"} or request.url.path.startswith(
            "/api/"
        ):
            origin = request.headers.get("origin")
            if origin and origin not in allowed_origins_set:
                return JSONResponse(
                    status_code=403,
                    content={
                        "detail": "Origem não permitida para operações na API local."
                    },
                )
            sec_fetch_site = request.headers.get("sec-fetch-site", "").strip().lower()
            if sec_fetch_site == "cross-site":
                return JSONResponse(
                    status_code=403,
                    content={
                        "detail": "Requisição cross-site bloqueada pela proteção CSRF local."
                    },
                )
        return await call_next(request)

    @app.get("/api/health")
    def health() -> dict[str, str]:
        return {"status": "ok", "version": __version__}

    # --- Projects & Stages ---

    @app.get("/api/projects", dependencies=[Depends(session_manager.require_session)])
    def list_projects() -> list[dict[str, Any]]:
        return [p.model_dump() for p in repo.list_projects()]

    @app.post("/api/projects", dependencies=[Depends(session_manager.require_session)])
    def create_project(body: ProjectCreateRequest) -> dict[str, Any]:
        res = gov.register_project(
            Project(name=body.name, north_star=body.north_star, description=body.description)
        )
        if res.status.value == "invalid_input":
            raise HTTPException(status_code=422, detail=res.message)
        assert res.data is not None
        return res.data.model_dump()

    @app.get("/api/projects/{project_id}/stages", dependencies=[Depends(session_manager.require_session)])
    def list_stages(project_id: str) -> list[dict[str, Any]]:
        if not repo.get_project(project_id):
            raise HTTPException(status_code=404, detail="Projeto não encontrado.")
        return [s.model_dump() for s in repo.list_stages(project_id)]

    @app.post(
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

    # --- Context Items, Decisions, Evidence & Skills ---

    @app.get("/api/projects/{project_id}/items", dependencies=[Depends(session_manager.require_session)])
    def list_items(project_id: str) -> list[dict[str, Any]]:
        return [i.model_dump() for i in repo.list_context_items(project_id)]

    @app.post(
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

    @app.patch(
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

    @app.post(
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

    @app.post(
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

    @app.get("/api/projects/{project_id}/decisions", dependencies=[Depends(session_manager.require_session)])
    def list_decisions(project_id: str) -> list[dict[str, Any]]:
        return [d.model_dump() for d in repo.list_decisions(project_id)]

    @app.post(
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

    @app.get("/api/projects/{project_id}/evidence", dependencies=[Depends(session_manager.require_session)])
    def list_evidence(project_id: str) -> list[dict[str, Any]]:
        return [e.model_dump() for e in repo.list_evidence(project_id)]

    @app.post(
        "/api/projects/{project_id}/verify-sources",
        dependencies=[Depends(session_manager.require_session)],
    )
    def verify_sources(project_id: str) -> dict[str, Any]:
        return gov.verify_local_sources(project_id).model_dump()

    @app.get("/api/projects/{project_id}/metrics", dependencies=[Depends(session_manager.require_session)])
    def get_project_metrics(project_id: str) -> dict[str, Any]:
        res = gov.get_project_metrics(project_id)
        if res.status.value == "not_found":
            raise HTTPException(status_code=404, detail=res.message)
        return res.model_dump()

    @app.get("/api/projects/{project_id}/skills", dependencies=[Depends(session_manager.require_session)])
    def list_project_skills(project_id: str) -> list[dict[str, Any]]:
        all_skills = repo.list_skills()
        enabled_ids = {s.id for s in repo.list_enabled_skills_for_project(project_id)}
        return [{**s.model_dump(), "enabled": s.id in enabled_ids} for s in all_skills]

    @app.post(
        "/api/projects/{project_id}/skills/{skill_id}/toggle",
        dependencies=[Depends(session_manager.require_session)],
    )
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

    def _require_project_skill_context(project_id: str, skill_id: str) -> tuple[Project, Skill]:
        project = repo.get_project(project_id)
        skill = repo.get_skill(skill_id)
        if not project or not skill or not repo.has_project_skill(project_id, skill_id):
            raise HTTPException(
                status_code=404,
                detail={"error_code": "resource_not_found", "message": "Recurso, projeto ou skill não encontrado."},
            )
        if not project.source_root:
            raise HTTPException(
                status_code=422,
                detail={"error_code": "origin_not_verifiable", "message": "Origem Git verificável indisponível para o projeto/commit."},
            )
        return project, skill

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

    @app.get(
        "/api/projects/{project_id}/skills/{skill_id}/resources",
        dependencies=[Depends(session_manager.require_session)],
    )
    def list_skill_resources(
        project_id: str,
        skill_id: str,
        commit_sha: str | None = Query(default=None),
    ) -> dict[str, Any]:
        project, skill = _require_project_skill_context(project_id, skill_id)
        root_path = Path(project.source_root or "")
        try:
            _, observed_commit = _resolve_git_context(root_path, commit_sha or "HEAD")
            discovered = discover_skill_resources(
                source_root=root_path,
                skill_path=skill.skill_path,
                commit_sha=observed_commit,
            )
        except (GitOriginError, InvalidResourcePathError) as exc:
            raise HTTPException(
                status_code=422,
                detail={"error_code": "origin_not_verifiable", "message": "Origem Git verificável indisponível para o projeto/commit."},
            ) from exc

        res_gov = SkillResourceGovernanceService(repo)
        estimator = CharDiv4Estimator()
        items: list[SkillResourceCatalogItem] = []

        for entry in discovered:
            content_hash: str | None = None
            est_tokens: int | None = None
            preview: str | None = None
            preview_truncated = False
            preview_status: Literal["ok", "blocked_secret", "blocked_size", "blocked_integrity"] = "ok"
            error_code: str | None = None
            status_note = ""

            try:
                loaded = load_verified_skill_resource(
                    source_root=root_path,
                    skill_path=skill.skill_path,
                    resource_path=entry.resource_path,
                    commit_sha=observed_commit,
                    check_secrets=False,
                )
                content_hash = loaded.content_hash
                try:
                    loaded_checked = load_verified_skill_resource(
                        source_root=root_path,
                        skill_path=skill.skill_path,
                        resource_path=entry.resource_path,
                        commit_sha=observed_commit,
                        check_secrets=True,
                    )
                    est_tokens = estimator.count(
                        format_skill_resource_block(
                            skill.name,
                            {
                                "path": loaded_checked.resource_path,
                                "sha256": loaded_checked.content_hash,
                                "content": loaded_checked.text,
                            },
                        )
                    )
                    preview_truncated = len(loaded_checked.text) > 400
                    preview = loaded_checked.text[:400]
                except SecretSuspectedError:
                    preview_status = "blocked_secret"
                    error_code = "secret_suspected"
                    status_note = "Prévia bloqueada: possível segredo detectado no recurso."
            except ResourceTooLargeError:
                preview_status = "blocked_size"
                error_code = "resource_too_large"
                status_note = "Recurso excede o limite de 65536 bytes."
            except (
                IntegrityMismatchError,
                UnsafeFileHandleError,
                InvalidResourcePathError,
                GitOriginError,
                UnsupportedPlatformError,
            ):
                preview_status = "blocked_integrity"
                error_code = "integrity_or_handle_error"
                status_note = "Falha na validação de integridade ou leitura segura do recurso."

            effective_state, latest_id, auth_commit = res_gov.derive_effective_state(
                project_id=project_id,
                skill_id=skill_id,
                resource_path=entry.resource_path,
                content_hash=content_hash,
            )
            items.append(
                SkillResourceCatalogItem(
                    resource_path=entry.resource_path,
                    size_bytes=entry.size_bytes,
                    estimated_tokens=est_tokens,
                    observed_commit_sha=observed_commit,
                    skill_tree_oid=entry.skill_tree_oid,
                    blob_git_oid=entry.blob_git_oid,
                    content_hash=content_hash,
                    effective_state=effective_state,
                    latest_decision_id=latest_id,
                    authorized_skill_commit_sha=auth_commit,
                    preview=preview,
                    preview_truncated=preview_truncated,
                    preview_status=preview_status,
                    error_code=error_code,
                    status_note=status_note,
                )
            )

        return SkillResourceCatalogResponse(
            project_id=project_id,
            skill_id=skill_id,
            skill_name=skill.name,
            observed_commit_sha=observed_commit,
            resources=items,
        ).model_dump()

    @app.post(
        "/api/projects/{project_id}/skills/{skill_id}/resources/authorize",
        status_code=201,
        dependencies=[Depends(session_manager.require_session)],
    )
    def authorize_skill_resource(
        project_id: str,
        skill_id: str,
        body: SkillResourceAuthorizeRequest,
        request: Request,
    ) -> dict[str, Any]:
        audit = request.state.session_ctx.to_audit_dict(body.decided_by)
        project, skill = _require_project_skill_context(project_id, skill_id)
        root_path = Path(project.source_root or "")
        try:
            _, resolved_commit = _resolve_git_context(root_path, "HEAD")
            loaded = load_verified_skill_resource(
                source_root=root_path,
                skill_path=skill.skill_path,
                resource_path=body.resource_path,
                commit_sha=resolved_commit,
                check_secrets=(body.state == ResourceAuthorizationState.AUTHORIZED),
            )
        except SecretSuspectedError as exc:
            raise HTTPException(
                status_code=422,
                detail={"error_code": "secret_suspected", "message": "Autorização bloqueada: possível segredo detectado no recurso."},
            ) from exc
        except ResourceTooLargeError as exc:
            raise HTTPException(
                status_code=422,
                detail={"error_code": "resource_too_large", "message": "Recurso excede o limite de 65536 bytes."},
            ) from exc
        except GitOriginError as exc:
            raise HTTPException(
                status_code=422,
                detail={"error_code": "origin_not_verifiable", "message": "Origem Git verificável indisponível para o projeto/commit."},
            ) from exc
        except (
            IntegrityMismatchError,
            UnsafeFileHandleError,
            InvalidResourcePathError,
            UnsupportedPlatformError,
        ) as exc:
            raise HTTPException(
                status_code=422,
                detail={"error_code": "integrity_or_handle_error", "message": "Falha na validação de integridade ou leitura segura do recurso."},
            ) from exc

        res_gov = SkillResourceGovernanceService(repo)
        try:
            saved = res_gov.record_authorization(
                SkillResourceAuthorization(
                    project_id=project_id,
                    skill_id=skill_id,
                    resource_path=loaded.resource_path,
                    authorized_skill_commit_sha=loaded.repo_commit_sha,
                    content_hash=loaded.content_hash,
                    state=body.state,
                    decided_by=body.decided_by,
                    rationale=body.rationale,
                    declared_actor=audit["declared_actor"],
                    authenticated_principal=audit["authenticated_principal"],
                    auth_mechanism=audit["auth_mechanism"],
                    human_confirmation_evidence=audit["human_confirmation_evidence"],
                )
            )
        except ForbiddenResourceOverrideError as exc:
            raise HTTPException(
                status_code=422,
                detail={"error_code": "integrity_or_handle_error", "message": "Falha na validação de integridade ou leitura segura do recurso."},
            ) from exc
        return saved.model_dump()

    @app.post(
        "/api/projects/{project_id}/skills/{skill_id}/resources/revoke",
        status_code=201,
        dependencies=[Depends(session_manager.require_session)],
    )
    def revoke_skill_resource(
        project_id: str,
        skill_id: str,
        body: SkillResourceRevokeRequest,
    ) -> dict[str, Any]:
        _require_project_skill_context(project_id, skill_id)
        res_gov = SkillResourceGovernanceService(repo)
        try:
            saved = res_gov.revoke_active_authorization(
                project_id=project_id,
                skill_id=skill_id,
                revocation=SkillResourceRevocation(
                    decision_id=body.decision_id,
                    revoked_by=body.revoked_by,
                    rationale=body.rationale,
                ),
            )
        except ResourceNotFoundError as exc:
            raise HTTPException(
                status_code=404,
                detail={"error_code": "resource_not_found", "message": "Recurso, projeto ou skill não encontrado."},
            ) from exc
        except DecisionNotRevocableError as exc:
            raise HTTPException(
                status_code=409,
                detail={"error_code": "decision_not_revocable", "message": "Somente a última autorização vigente pode ser revogada."},
            ) from exc
        return SkillResourceRevokeResponse(revocation=saved).model_dump()

    # --- Mapa Vivo de Contexto (Cytoscape.js) ---

    @app.get("/api/stages/{stage_id}/graph", dependencies=[Depends(session_manager.require_session)])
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

    @app.post(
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

    @app.post("/api/stages/{stage_id}/approve", dependencies=[Depends(session_manager.require_session)])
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

    @app.get("/api/stages/{stage_id}/packages", dependencies=[Depends(session_manager.require_session)])
    def list_stage_packages(stage_id: str) -> list[dict[str, Any]]:
        return [p.model_dump() for p in repo.list_packages_for_stage(stage_id)]

    @app.get("/api/packages/diff", dependencies=[Depends(session_manager.require_session)])
    def diff_packages(
        previous_id: str = Query(..., min_length=1),
        current_id: str = Query(..., min_length=1),
    ) -> dict[str, Any]:
        return gov.diff_packages(previous_id, current_id).model_dump()

    @app.get("/api/packages/{package_id}", dependencies=[Depends(session_manager.require_session)])
    def get_package(package_id: str) -> dict[str, Any]:
        pkg = repo.get_package(package_id)
        if not pkg:
            raise HTTPException(status_code=404, detail="Pacote não encontrado.")
        items = [i.model_dump() for i in repo.list_package_items(package_id)]
        return {**pkg.model_dump(), "items": items}

    @app.get("/api/packages/{package_id}/outcomes", dependencies=[Depends(session_manager.require_session)])
    def list_outcomes(package_id: str) -> list[dict[str, Any]]:
        return [o.model_dump() for o in repo.list_outcomes(package_id)]

    @app.patch(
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

    @app.post(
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

    # --- Marco 4A: Bootstrap Determinístico e Revisão Humana (ADR-013/014) ---

    @app.patch(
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

    @app.post(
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

    @app.get("/api/projects/{project_id}/candidates", dependencies=[Depends(session_manager.require_session)])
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

    @app.post(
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

    @app.post(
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

    @app.post(
        "/api/harness/execute-python",
        dependencies=[Depends(session_manager.require_session)],
    )
    async def execute_python_in_harness(body: HarnessExecutePythonRequest) -> dict[str, Any]:
        harness_enabled = (
            os.environ.get("COCKPIT_HARNESS_ENABLED", "").strip().lower() in {"1", "true"}
        )
        if not harness_enabled:
            raise HTTPException(
                status_code=503,
                detail="AppContainer harness is disabled",
            )

        if os.name != "nt":
            raise HTTPException(
                status_code=503,
                detail="AppContainer harness unavailable on this platform",
            )

        sandbox_root, python_exe = resolve_harness_paths_from_env()
        if python_exe is None:
            raise HTTPException(
                status_code=503,
                detail="AppContainer harness runtime is not configured",
            )

        if harness_shutting_down:
            raise HTTPException(
                status_code=503,
                detail="AppContainer harness is shutting down",
            )

        deadline = time.monotonic() + harness_acquire_timeout_seconds
        acquired = harness_semaphore.acquire(blocking=False)
        while not acquired and time.monotonic() < deadline:
            await asyncio.sleep(harness_acquire_poll_seconds)
            acquired = harness_semaphore.acquire(blocking=False)

        if not acquired:
            raise HTTPException(
                status_code=429,
                detail="Harness execution concurrency limit reached; retry shortly",
            )

        slot_lock = threading.Lock()
        released = False

        def release_once() -> None:
            nonlocal released
            with slot_lock:
                if released:
                    return
                released = True
            harness_semaphore.release()

        def _on_done(fut: concurrent.futures.Future[Any]) -> None:
            try:
                if not fut.cancelled():
                    fut.exception()
            finally:
                release_once()

        scheduled = False
        try:
            if harness_shutting_down:
                raise RuntimeError("Harness executor is shutting down")

            cfg = AppContainerConfig(
                python_exe=python_exe,
                sandbox_root=sandbox_root,
                timeout_seconds=10.0,
                max_output_bytes=262144,
                active_process_limit=8,
                job_memory_limit_bytes=256 * 1024 * 1024,
            )

            cf_future = harness_executor.submit(
                run_python_in_appcontainer, cfg, ["-c", body.code]
            )
            cf_future.add_done_callback(_on_done)
            scheduled = True
            res = await asyncio.wrap_future(cf_future)
        except (
            AclPolicyError,
            PathContainmentError,
            EnvContractError,
            AppContainerExecutionError,
            OSError,
            RuntimeError,
        ) as exc:
            if not scheduled:
                release_once()
            raise HTTPException(
                status_code=503,
                detail="AppContainer harness unavailable or failed policy verification",
            ) from exc
        except BaseException:
            if not scheduled:
                release_once()
            raise

        return {
            "succeeded": res.succeeded,
            "exit_code": res.exit_code,
            "stdout": res.stdout,
            "stderr": res.stderr,
            "output_truncated": res.output_truncated,
            "timed_out": res.timed_out,
            "termination_state": res.termination_state.value,
            "evidence": {
                "creation": res.evidence.creation.value,
                "identity": res.evidence.identity.value,
                "environment": res.evidence.environment.value,
                "filesystem": res.evidence.filesystem.value,
                "network": res.evidence.network.value,
                "termination": res.evidence.termination.value,
                "cleanup": res.evidence.cleanup.value,
            },
            "has_cleanup_errors": bool(res.cleanup_errors),
            "cleanup_errors_count": len(res.cleanup_errors),
        }

    app.include_router(create_l2_router(repo, session_manager=session_manager))
    app.include_router(
        create_l3_router(
            repo,
            harness_semaphore=harness_semaphore,
            harness_executor=harness_executor,
            is_shutting_down=lambda: harness_shutting_down,
            harness_acquire_timeout_seconds=harness_acquire_timeout_seconds,
            harness_acquire_poll_seconds=harness_acquire_poll_seconds,
            session_manager=session_manager,
        )
    )
    app.include_router(create_evolution_router(repo, session_manager=session_manager))

    @app.post("/api/session/logout", dependencies=[Depends(session_manager.require_session)])
    def logout_session(request: Request) -> JSONResponse:
        session_ctx = request.state.session_ctx
        session_manager.revoke_session(session_ctx.session_id)
        resp = JSONResponse(
            status_code=200,
            content={"status": "logged_out"},
            headers={"Cache-Control": "no-store"},
        )
        resp.delete_cookie(key=SESSION_COOKIE_NAME, path="/")
        return resp

    @app.get("/")
    def root_bootstrap(request: Request, bootstrap: str | None = None) -> Any:
        if bootstrap is not None:
            origin = request.headers.get("origin")
            sec_fetch_site = request.headers.get("sec-fetch-site", "").strip().lower()
            if (origin and origin not in allowed_origins_set) or sec_fetch_site == "cross-site":
                raise HTTPException(
                    status_code=403,
                    detail="Navegação suspeita de origem externa bloqueada no bootstrap.",
                )
            cookie_val = session_manager.consume_bootstrap(bootstrap)
            if cookie_val is None:
                accept_header = request.headers.get("accept", "").lower()
                if "text/html" in accept_header:
                    return HTMLResponse(
                        content=_BOOTSTRAP_EXPIRED_HTML,
                        status_code=401,
                        headers={
                            "Cache-Control": "no-store",
                            "Referrer-Policy": "no-referrer",
                        },
                    )
                raise HTTPException(
                    status_code=401,
                    detail="Código de bootstrap inválido, expirado ou já utilizado.",
                )
            resp = RedirectResponse(
                url="/",
                status_code=303,
                headers={
                    "Cache-Control": "no-store",
                    "Referrer-Policy": "no-referrer",
                },
            )
            resp.set_cookie(
                key=SESSION_COOKIE_NAME,
                value=cookie_val,
                httponly=True,
                samesite="strict",
                path="/",
            )
            return resp
        index_file = FRONTEND_DIST_DIR / "index.html"
        if index_file.is_file():
            return FileResponse(index_file)
        return {"status": "ok"}

    if FRONTEND_DIST_DIR.exists():
        app.mount("/", StaticFiles(directory=str(FRONTEND_DIST_DIR), html=True), name="frontend")

    return app


_LAZY_APP: FastAPI | None = None
_LAZY_APP_LOCK = threading.Lock()


def __getattr__(name: str) -> Any:
    """Inicializa ``app`` sob demanda para evitar abertura do banco no import."""
    global _LAZY_APP
    if name == "app":
        with _LAZY_APP_LOCK:
            if _LAZY_APP is None:
                _LAZY_APP = create_app()
            return _LAZY_APP
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
