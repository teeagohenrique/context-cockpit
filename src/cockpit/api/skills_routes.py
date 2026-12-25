"""Rotas FastAPI para Skills e Recursos N3 de Skills."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from cockpit.api.schemas import (
    SkillResourceAuthorizeRequest,
    SkillResourceCatalogItem,
    SkillResourceCatalogResponse,
    SkillResourceRevokeRequest,
    SkillResourceRevokeResponse,
    SkillToggleRequest,
)
from cockpit.api.session_auth import LocalSessionManager
from cockpit.domain.enums import ResourceAuthorizationState
from cockpit.domain.models import (
    Project,
    ProjectSkill,
    Skill,
    SkillResourceAuthorization,
    SkillResourceRevocation,
)
from cockpit.export.renderer import CharDiv4Estimator, format_skill_resource_block
from cockpit.ingestion.skill_resources import (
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
)
from cockpit.repositories.store import CockpitRepository
from cockpit.services.skill_resource_governance import (
    DecisionNotRevocableError,
    ForbiddenResourceOverrideError,
    ResourceNotFoundError,
    SkillResourceGovernanceService,
)


def create_skills_router(
    repo: CockpitRepository,
    *,
    session_manager: LocalSessionManager,
) -> APIRouter:
    """Cria APIRouter dedicado a Skills do projeto e Recursos N3."""
    router = APIRouter()

    @router.get("/api/projects/{project_id}/skills", dependencies=[Depends(session_manager.require_session)])
    def list_project_skills(project_id: str) -> list[dict[str, Any]]:
        all_skills = repo.list_skills()
        enabled_ids = {s.id for s in repo.list_enabled_skills_for_project(project_id)}
        return [{**s.model_dump(), "enabled": s.id in enabled_ids} for s in all_skills]

    @router.post(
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

    @router.get(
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

    @router.post(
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

    @router.post(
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

    return router
