"""Rotas FastAPI para L3 (Autorização de MissionEnvelope e Execução Governada)."""

from __future__ import annotations

import asyncio
import concurrent.futures
import os
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, Body, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, field_validator

from cockpit.api.session_auth import LocalSessionManager
from cockpit.domain.enums import (
    EngineeringMemoryType,
    IntegrationDecisionAction,
)
from cockpit.domain.models import CommandSpec
from cockpit.harness import (
    AclPolicyError,
    AppContainerConfig,
    AppContainerExecutionError,
    EnvContractError,
    PathContainmentError,
    resolve_harness_paths_from_env,
)
from cockpit.repositories.store import CockpitRepository, ConcurrentModificationError
from cockpit.services.agent_proposal import (
    AgentProposalService,
    EgressBlockedError,
)
from cockpit.services.egress_governance import EgressMode, EgressPolicy
from cockpit.services.mission_envelope import (
    EnvelopeIntegrityError,
    EnvelopeNotFoundError,
    EnvelopeStateError,
    EnvelopeValidationError,
    MandateDecisionErrorCode,
    MandateDecisionValidationError,
    MissionEnvelopeService,
)
from cockpit.services.mission_executor import (
    ExecutionIntegrityError,
    ExecutionPreconditionError,
    MissionExecutorService,
)
from cockpit.services.observability_correlation import ObservabilityCorrelationError
from cockpit.services.operational_feedback import (
    FeedbackDuplicateError,
    FeedbackNotFoundError,
    FeedbackValidationError,
    OperationalFeedbackService,
)
from cockpit.services.repo_root_guard import (
    RepoRootValidationError,
    resolve_trusted_repo_root,
)
from cockpit.services.workspace_integration import (
    IntegrationConflictError,
    IntegrationDriftError,
    IntegrationNotFoundError,
    IntegrationValidationError,
    WorkspaceIntegrationError,
    WorkspaceIntegrationService,
)
from cockpit.services.workspace_isolation import WorkspaceIsolationError


class AuthorizeEnvelopeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    authorized_by: str = Field(min_length=1)
    authorization_ref: str = Field(min_length=1)
    rationale: str = Field(default="Autorização explícita de execução.", min_length=1)

    @field_validator("authorized_by", "authorization_ref", "rationale")
    @classmethod
    def _reject_blank_or_nul(cls, value: str) -> str:
        if "\x00" in value or not value.strip():
            raise ValueError("Campo obrigatório não pode ser vazio nem conter NUL.")
        return value


class ProposeEnvelopeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    model: str = Field(min_length=1)
    compiled_context: str | None = None
    repo_root: str | None = None
    timeout_seconds: int = Field(default=60, ge=1, le=300)
    provider: str = ""
    endpoint: str = ""
    purpose: str = "code_proposal"
    operation: str = "propose"
    authorization_ref: str = ""
    expected_package_hash: str = ""
    materialize_workspace: bool = False
    trace_id: str | None = None


class ExecuteEnvelopeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    repo_root: str = Field(min_length=1)
    python_args: list[str] = Field(min_length=1)
    actor: str = Field(default="executor", min_length=1)
    check_commands: list[CommandSpec] = Field(default_factory=list)
    proposal_attempt_id: str | None = None
    trace_id: str | None = None

    @field_validator("repo_root", "actor")
    @classmethod
    def _reject_nul_and_blank(cls, value: str) -> str:
        if "\x00" in value or not value.strip():
            raise ValueError("Campo não pode ser vazio nem conter byte NUL.")
        return value

    @field_validator("python_args")
    @classmethod
    def _reject_nul_in_args(cls, args: list[str]) -> list[str]:
        for arg in args:
            if "\x00" in arg:
                raise ValueError("python_args não pode conter byte NUL.")
        return args


class IntegrateExecutionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: IntegrationDecisionAction
    decided_by: str = Field(min_length=1)
    rationale: str = Field(min_length=1)
    repo_root: str | None = None
    decision_ref: str | None = None

    @field_validator("decided_by", "rationale")
    @classmethod
    def _reject_blank_or_nul(cls, value: str) -> str:
        if "\x00" in value or not value.strip():
            raise ValueError("Campo obrigatório não pode ser vazio nem conter NUL.")
        return value

    @field_validator("repo_root", "decision_ref")
    @classmethod
    def _reject_nul_optional(cls, value: str | None) -> str | None:
        if value is not None and "\x00" in value:
            raise ValueError("Campo não pode conter byte NUL.")
        return value


class ReconcileIntegrationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    repo_root: str | None = None
    actor: str = Field(default="reconciler", min_length=1)
    rationale: str = Field(
        default="Reconciliação após falha/interrupção na aplicação.", min_length=1
    )

    @field_validator("actor", "rationale")
    @classmethod
    def _reject_blank_or_nul(cls, value: str) -> str:
        if "\x00" in value or not value.strip():
            raise ValueError("Campo obrigatório não pode ser vazio nem conter NUL.")
        return value

    @field_validator("repo_root")
    @classmethod
    def _reject_nul_repo_root(cls, value: str | None) -> str | None:
        if value is not None and "\x00" in value:
            raise ValueError("repo_root não pode conter byte NUL.")
        return value


class ReconcileProjectExecutionsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    min_age_seconds: int = Field(default=60, ge=0)
    exclude_execution_ids: list[str] = Field(default_factory=list)

    @field_validator("exclude_execution_ids")
    @classmethod
    def _reject_blank_or_nul_ids(cls, values: list[str]) -> list[str]:
        for value in values:
            if "\x00" in value or not value.strip():
                raise ValueError("exclude_execution_ids não pode conter vazio nem byte NUL.")
        return values


class RecordFeedbackRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    author: str = Field(min_length=1)
    memory_type: EngineeringMemoryType | None = None
    title: str | None = None
    summary: str | None = None
    applicability_scope: list[str] | None = None
    tags: list[str] | None = None

    @field_validator("author")
    @classmethod
    def _reject_blank_or_nul(cls, value: str) -> str:
        if "\x00" in value or not value.strip():
            raise ValueError("author não pode ser vazio nem conter NUL.")
        return value


def create_l3_router(
    repo: CockpitRepository,
    *,
    harness_semaphore: threading.BoundedSemaphore,
    harness_executor: concurrent.futures.ThreadPoolExecutor,
    is_shutting_down: Callable[[], bool],
    harness_acquire_timeout_seconds: float = 0.5,
    harness_acquire_poll_seconds: float = 0.05,
    session_manager: LocalSessionManager,
    default_enable_mcp: bool = False,
) -> APIRouter:
    """Cria APIRouter dedicado à L3 (autorização, execução e reconciliação)."""
    router = APIRouter()
    envelope_svc = MissionEnvelopeService(repo)
    default_executor_svc = MissionExecutorService(repo)
    integration_svc = WorkspaceIntegrationService(repo)
    feedback_svc = OperationalFeedbackService(repo)

    def _get_executor(request: Request) -> MissionExecutorService:
        custom = getattr(request.app.state, "l3_executor", None)
        return custom if custom is not None else default_executor_svc

    def _require_project(project_id: str) -> None:
        if repo.get_project(project_id) is None:
            raise HTTPException(status_code=404, detail="Projeto não encontrado.")

    def _resolve_trusted_repo_root(project_id: str, raw_repo_root: str) -> Path:
        """Valida e resolve repo_root contra a source_root confiável do projeto."""
        project = repo.get_project(project_id)
        trusted_source_root = project.source_root if project is not None else None
        try:
            return resolve_trusted_repo_root(trusted_source_root, raw_repo_root)
        except RepoRootValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.post(
        "/api/envelopes/{envelope_id}/propose",
        dependencies=[Depends(session_manager.require_session)],
    )
    def propose_envelope(
        envelope_id: str,
        body: ProposeEnvelopeRequest,
        request: Request,
    ) -> dict[str, Any]:
        adapter = getattr(request.app.state, "agent_adapter", None)
        if adapter is None:
            raise HTTPException(
                status_code=503,
                detail="Nenhum ExternalAgentAdapter configurado na aplicação.",
            )
        envelope = repo.get_mission_envelope(envelope_id)
        if envelope is None:
            raise HTTPException(status_code=404, detail="MissionEnvelope não encontrado.")
        repo_path = (
            _resolve_trusted_repo_root(envelope.project_id, body.repo_root)
            if body.repo_root
            else None
        )
        active_policy = getattr(request.app.state, "egress_policy", None)
        allow_test_adapter = bool(
            getattr(request.app.state, "allow_unverified_test_adapter", False)
        )
        if active_policy is None and not allow_test_adapter:
            active_policy = EgressPolicy(mode=EgressMode.LOCAL_ONLY)
        session_ctx = getattr(request.state, "session_ctx", None)
        principal = session_ctx.authenticated_principal if session_ctx is not None else ""

        svc = AgentProposalService(
            repo,
            adapter,
            egress_policy=active_policy,
            allow_unverified_test_adapter=allow_test_adapter,
        )
        try:
            res = svc.generate_and_evaluate_proposal(
                envelope_id,
                model=body.model,
                compiled_context=body.compiled_context,
                repo_root=repo_path,
                timeout_seconds=body.timeout_seconds,
                provider=body.provider,
                endpoint=body.endpoint,
                purpose=body.purpose,
                operation=body.operation,
                authorization_ref=body.authorization_ref,
                expected_package_hash=body.expected_package_hash,
                authenticated_principal=principal,
                materialize_workspace=body.materialize_workspace,
                trace_id=body.trace_id,
            )
        except EgressBlockedError as exc:
            status_code = (
                409
                if exc.reason_code
                in {
                    "egress_package_hash_mismatch",
                    "egress_authorization_already_consumed",
                    "egress_authorization_expired",
                }
                else 403
            )
            raise HTTPException(status_code=status_code, detail=str(exc)) from exc
        except EnvelopeNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except (EnvelopeStateError, EnvelopeIntegrityError, ConcurrentModificationError) as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ObservabilityCorrelationError as exc:
            raise HTTPException(
                status_code=500,
                detail="Erro interno ao persistir registro da tentativa.",
            ) from exc
        except (EnvelopeValidationError, ValueError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return res.model_dump(mode="json")

    @router.post(
        "/api/envelopes/{envelope_id}/authorize",
        dependencies=[Depends(session_manager.require_session)],
    )
    def authorize_envelope(
        envelope_id: str,
        body: AuthorizeEnvelopeRequest,
        request: Request,
    ) -> dict[str, Any]:
        session_ctx = request.state.session_ctx
        try:
            env = envelope_svc.authorize_envelope(
                envelope_id,
                authorized_by=body.authorized_by,
                authorization_ref=body.authorization_ref,
                reason=body.rationale,
                auth_audit=session_ctx.to_audit_dict(body.authorized_by),
            )
        except EnvelopeNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except (EnvelopeStateError, EnvelopeIntegrityError, ConcurrentModificationError) as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except EnvelopeValidationError as exc:
            if isinstance(exc, MandateDecisionValidationError):
                status = (
                    409
                    if exc.code
                    in {
                        MandateDecisionErrorCode.NOT_APPROVED,
                        MandateDecisionErrorCode.REVOKED,
                        MandateDecisionErrorCode.SUPERSEDED,
                    }
                    else 422
                )
            else:
                msg = str(exc)
                status = 409 if "Decisão autorizadora" in msg else 422
            raise HTTPException(status_code=status, detail=str(exc)) from exc
        return env.model_dump()

    @router.get("/api/projects/{project_id}/executions", dependencies=[Depends(session_manager.require_session)])
    def list_project_executions(
        project_id: str,
        mission_id: str | None = None,
        envelope_id: str | None = None,
    ) -> list[dict[str, Any]]:
        _require_project(project_id)
        rows = repo.list_mission_executions(project_id, envelope_id=envelope_id)
        if mission_id is not None:
            rows = [r for r in rows if r.mission_id == mission_id]
        return [r.model_dump() for r in rows]

    @router.get("/api/executions/{execution_id}", dependencies=[Depends(session_manager.require_session)])
    def get_execution(execution_id: str) -> dict[str, Any]:
        rec = repo.get_mission_execution(execution_id)
        if rec is None:
            raise HTTPException(status_code=404, detail="Execução não encontrada.")
        return rec.model_dump()

    @router.post(
        "/api/projects/{project_id}/executions/reconcile",
        dependencies=[Depends(session_manager.require_session)],
    )
    def reconcile_project_executions(
        project_id: str,
        request: Request,
        body: Annotated[ReconcileProjectExecutionsRequest | None, Body()] = None,
    ) -> list[dict[str, Any]]:
        _require_project(project_id)
        params = body or ReconcileProjectExecutionsRequest()
        exec_svc = _get_executor(request)
        reconciled = exec_svc.reconcile_abandoned_executions(
            project_id=project_id,
            min_age_seconds=params.min_age_seconds,
            exclude_execution_ids=params.exclude_execution_ids,
        )
        return [r.model_dump() for r in reconciled]

    @router.post(
        "/api/envelopes/{envelope_id}/execute",
        dependencies=[Depends(session_manager.require_session)],
    )
    async def execute_envelope(
        envelope_id: str,
        body: ExecuteEnvelopeRequest,
        request: Request,
    ) -> dict[str, Any]:
        session_ctx = request.state.session_ctx
        harness_enabled = (
            os.environ.get("COCKPIT_HARNESS_ENABLED", "").strip().lower() in {"1", "true"}
        )
        if not harness_enabled:
            raise HTTPException(status_code=503, detail="AppContainer harness is disabled")

        if os.name != "nt":
            raise HTTPException(
                status_code=503, detail="AppContainer harness unavailable on this platform"
            )

        sandbox_root, python_exe = resolve_harness_paths_from_env()
        if python_exe is None:
            raise HTTPException(
                status_code=503, detail="AppContainer harness runtime is not configured"
            )

        if is_shutting_down():
            raise HTTPException(status_code=503, detail="AppContainer harness is shutting down")

        envelope = repo.get_mission_envelope(envelope_id)
        if envelope is None:
            raise HTTPException(status_code=404, detail="MissionEnvelope não encontrado.")

        repo_path = _resolve_trusted_repo_root(envelope.project_id, body.repo_root)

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

        exec_svc = _get_executor(request)
        cfg = AppContainerConfig(
            python_exe=python_exe,
            sandbox_root=sandbox_root,
            timeout_seconds=30.0,
            max_output_bytes=262144,
            active_process_limit=8,
            job_memory_limit_bytes=512 * 1024 * 1024,
        )

        scheduled = False
        try:
            if is_shutting_down():
                raise RuntimeError("Harness executor is shutting down")

            cf_future = harness_executor.submit(
                exec_svc.execute_envelope,
                envelope_id,
                repo_root=repo_path,
                appcontainer_config=cfg,
                python_args=body.python_args,
                actor=body.actor,
                check_commands=body.check_commands,
                auth_audit=session_ctx.to_audit_dict(body.actor),
                proposal_attempt_id=body.proposal_attempt_id,
                trace_id=body.trace_id,
                enable_mcp=default_enable_mcp,
            )
            cf_future.add_done_callback(_on_done)
            scheduled = True
            rec = await asyncio.wrap_future(cf_future)
        except (
            ExecutionPreconditionError,
            ExecutionIntegrityError,
            EnvelopeStateError,
            EnvelopeIntegrityError,
            ConcurrentModificationError,
        ) as exc:
            if not scheduled:
                release_once()
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except (WorkspaceIsolationError, ValueError) as exc:
            if not scheduled:
                release_once()
            raise HTTPException(status_code=422, detail=str(exc)) from exc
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

        return rec.model_dump()

    @router.get("/api/executions/{execution_id}/integration", dependencies=[Depends(session_manager.require_session)])
    def get_execution_integration(execution_id: str) -> dict[str, Any]:
        try:
            rec, events = integration_svc.get_integration_state(execution_id)
        except IntegrationNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return {
            "integration": rec.model_dump() if rec is not None else None,
            "events": [ev.model_dump() for ev in events],
        }

    @router.post(
        "/api/executions/{execution_id}/integrate",
        dependencies=[Depends(session_manager.require_session)],
    )
    def integrate_execution(
        execution_id: str,
        body: IntegrateExecutionRequest,
        request: Request,
    ) -> dict[str, Any]:
        session_ctx = request.state.session_ctx
        repo_path: Path | None = None
        if body.repo_root:
            execution = repo.get_mission_execution(execution_id)
            if execution is None:
                raise HTTPException(status_code=404, detail="Execução não encontrada.")
            envelope = repo.get_mission_envelope(execution.envelope_id)
            if envelope is None:
                raise HTTPException(status_code=404, detail="MissionEnvelope não encontrado.")
            repo_path = _resolve_trusted_repo_root(envelope.project_id, body.repo_root)
        try:
            rec, events = integration_svc.decide_and_integrate(
                execution_id,
                action=body.action,
                decided_by=body.decided_by,
                rationale=body.rationale,
                repo_root=repo_path,
                decision_ref=body.decision_ref,
                auth_audit=session_ctx.to_audit_dict(body.decided_by),
            )
        except IntegrationNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except (IntegrationConflictError, IntegrationDriftError) as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except IntegrationValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except WorkspaceIntegrationError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return {
            "integration": rec.model_dump(),
            "events": [ev.model_dump() for ev in events],
        }

    @router.post(
        "/api/executions/{execution_id}/integration/reconcile",
        dependencies=[Depends(session_manager.require_session)],
    )
    def reconcile_execution_integration(
        execution_id: str,
        body: ReconcileIntegrationRequest | None = None,
    ) -> dict[str, Any]:
        repo_path: Path | None = None
        if body is not None and body.repo_root is not None:
            current = repo.get_workspace_integration_by_execution(execution_id)
            if current is None:
                raise HTTPException(
                    status_code=404,
                    detail=f"Integração não encontrada para execução {execution_id!r}.",
                )
            repo_path = _resolve_trusted_repo_root(current.project_id, body.repo_root)
        actor = body.actor if body is not None else "reconciler"
        rationale = (
            body.rationale
            if body is not None
            else "Reconciliação após falha/interrupção na aplicação."
        )
        try:
            rec, events = integration_svc.reconcile_integration(
                execution_id,
                actor=actor,
                rationale=rationale,
                repo_root=repo_path,
            )
        except IntegrationNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except IntegrationValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except IntegrationConflictError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return {
            "integration": rec.model_dump(),
            "events": [ev.model_dump() for ev in events],
        }

    @router.get("/api/executions/{execution_id}/feedback-draft", dependencies=[Depends(session_manager.require_session)])
    def get_execution_feedback_draft(execution_id: str) -> dict[str, Any]:
        try:
            draft = feedback_svc.build_feedback_draft(execution_id)
        except FeedbackNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return draft.model_dump()

    @router.post(
        "/api/executions/{execution_id}/feedback",
        status_code=201,
        dependencies=[Depends(session_manager.require_session)],
    )
    def record_execution_feedback(
        execution_id: str,
        body: RecordFeedbackRequest,
    ) -> dict[str, Any]:
        try:
            entry = feedback_svc.record_feedback_candidate(
                execution_id,
                author=body.author,
                memory_type=body.memory_type,
                title=body.title,
                summary=body.summary,
                applicability_scope=body.applicability_scope,
                tags=body.tags,
            )
        except FeedbackNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except FeedbackDuplicateError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except FeedbackValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return entry.model_dump()

    return router
