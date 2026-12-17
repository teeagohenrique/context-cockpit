"""Governança de autorização append-only, V2 e bloqueio de override para recursos N3."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from cockpit.domain.enums import (
    ReasonCode,
    ResourceAuthorizationState,
    SelectionDecision,
)
from cockpit.domain.models import (
    Project,
    Skill,
    SkillResourceAuthorization,
    SkillResourceRevocation,
)
from cockpit.ingestion.skill_resources import (
    GitOriginError,
    IntegrityMismatchError,
    InvalidResourcePathError,
    ResourceTooLargeError,
    SecretSuspectedError,
    UnsafeFileHandleError,
    UnsupportedPlatformError,
    ValidatedSkillResource,
    load_verified_skill_resource,
)
from cockpit.repositories.store import CockpitRepository

_FORBIDDEN_OVERRIDE_REASONS: frozenset[ReasonCode] = frozenset(
    {
        ReasonCode.EXCLUDED_NOT_AUTHORIZED,
        ReasonCode.EXCLUDED_INTEGRITY_MISMATCH,
        ReasonCode.EXCLUDED_SECRET_SUSPECTED,
    }
)


class ForbiddenResourceOverrideError(ValueError):
    """Bloqueio rígido de backend contra override humano em estado proibido."""


class ResourceNotFoundError(LookupError):
    """Projeto, skill, vínculo ou decisão inexistente."""


class DecisionNotRevocableError(ValueError):
    """Decisão não corresponde à última autorização vigente."""


@dataclass(frozen=True)
class ResourceGovernanceVerdict:
    """Resultado da avaliação de governança e integridade de um recurso N3."""

    eligible: bool
    reason_code: ReasonCode
    reason_text: str
    decision_id: str | None = None
    authorized_skill_commit_sha: str | None = None
    observed_skill_commit_sha: str | None = None
    validated_resource: ValidatedSkillResource | None = None


class SkillResourceGovernanceService:
    """Orquestra decisões append-only, reutilização V2 e travas de segurança N3."""

    def __init__(self, repo: CockpitRepository) -> None:
        self.repo = repo

    def record_authorization(
        self, auth: SkillResourceAuthorization
    ) -> SkillResourceAuthorization:
        project = self.repo.get_project(auth.project_id)
        skill = self.repo.get_skill(auth.skill_id)
        if project is None:
            raise InvalidResourcePathError("Projeto da autorização não encontrado.")
        if skill is None:
            raise InvalidResourcePathError("Skill da autorização não encontrada.")
        if not project.source_root:
            raise GitOriginError("Projeto sem source_root para verificar o commit autorizado.")
        try:
            loaded = load_verified_skill_resource(
                source_root=Path(project.source_root),
                skill_path=skill.skill_path,
                resource_path=auth.resource_path,
                commit_sha=auth.authorized_skill_commit_sha,
                check_secrets=False,
            )
        except (
            IntegrityMismatchError,
            ResourceTooLargeError,
            UnsafeFileHandleError,
            InvalidResourcePathError,
            GitOriginError,
            UnsupportedPlatformError,
            SecretSuspectedError,
        ) as exc:
            raise ForbiddenResourceOverrideError(
                f"Não foi possível verificar a proveniência da autorização: {exc}"
            ) from exc
        if loaded.content_hash != auth.content_hash:
            raise ForbiddenResourceOverrideError(
                "O content_hash da autorização não corresponde ao conteúdo do commit autorizado."
            )
        return self.repo.record_skill_resource_authorization(auth)

    def record_revocation(
        self, revocation: SkillResourceRevocation
    ) -> SkillResourceRevocation:
        return self.repo.record_skill_resource_revocation(revocation)

    def revoke_active_authorization(
        self,
        *,
        project_id: str,
        skill_id: str,
        revocation: SkillResourceRevocation,
    ) -> SkillResourceRevocation:
        """Revoga atomicamente apenas a última autorização vigente da identidade V2."""
        status, saved = self.repo.revoke_latest_skill_resource_authorization_atomic(
            project_id=project_id,
            skill_id=skill_id,
            revocation=revocation,
        )
        if status == "not_found":
            raise ResourceNotFoundError("Recurso, projeto ou decisão não encontrada.")
        if status == "conflict" or saved is None:
            raise DecisionNotRevocableError(
                "Somente a última autorização vigente pode ser revogada."
            )
        return saved

    def derive_effective_state(
        self,
        *,
        project_id: str,
        skill_id: str,
        resource_path: str,
        content_hash: str | None,
    ) -> tuple[ResourceAuthorizationState, str | None, str | None]:
        """Deriva effective_state pela última decisão (seq) e revogação vinculada."""
        if not content_hash:
            return ResourceAuthorizationState.NOT_REVIEWED, None, None
        latest = self.repo.get_latest_skill_resource_authorization(
            project_id, skill_id, resource_path, content_hash
        )
        if latest is None:
            return ResourceAuthorizationState.NOT_REVIEWED, None, None
        if latest.state == ResourceAuthorizationState.PENDING:
            return ResourceAuthorizationState.PENDING, latest.id, latest.authorized_skill_commit_sha
        if latest.state == ResourceAuthorizationState.DENIED:
            return ResourceAuthorizationState.DENIED, latest.id, latest.authorized_skill_commit_sha
        if self.repo.is_skill_resource_decision_revoked(latest.id):
            return ResourceAuthorizationState.REVOKED, latest.id, latest.authorized_skill_commit_sha
        return ResourceAuthorizationState.AUTHORIZED, latest.id, latest.authorized_skill_commit_sha

    def get_active_authorization(
        self,
        *,
        project_id: str,
        skill_id: str,
        resource_path: str,
        content_hash: str,
    ) -> SkillResourceAuthorization | None:
        """Aplica regra de vigência: apenas a decisão mais recente por seq; se revogada, não reativa anterior."""
        latest = self.repo.get_latest_skill_resource_authorization(
            project_id, skill_id, resource_path, content_hash
        )
        if latest is None or latest.state != ResourceAuthorizationState.AUTHORIZED:
            return None
        if self.repo.is_skill_resource_decision_revoked(latest.id):
            return None
        return latest

    def is_authorized_for_identity(
        self,
        *,
        project_id: str,
        skill_id: str,
        resource_path: str,
        content_hash: str,
    ) -> bool:
        return (
            self.get_active_authorization(
                project_id=project_id,
                skill_id=skill_id,
                resource_path=resource_path,
                content_hash=content_hash,
            )
            is not None
        )

    def evaluate_inline_resources_for_n3(self, skill: Skill) -> ResourceGovernanceVerdict:
        """Decisão 2b: entradas inline em Skill.resources são rejeitadas em N3 na 1ª entrega."""
        if skill.resources:
            return ResourceGovernanceVerdict(
                eligible=False,
                reason_code=ReasonCode.EXCLUDED_NOT_AUTHORIZED,
                reason_text="Recursos inline de Skill.resources são rejeitados em N3 na 1ª entrega.",
            )
        return ResourceGovernanceVerdict(
            eligible=False,
            reason_code=ReasonCode.EXCLUDED_NOT_AUTHORIZED,
            reason_text="Skill sem recursos verificáveis.",
        )

    def evaluate_candidate(
        self,
        *,
        project: Project,
        skill: Skill,
        resource_path: str,
        observed_commit_sha: str,
    ) -> ResourceGovernanceVerdict:
        """Valida integridade via O1(a) e verifica elegibilidade V2 append-only."""
        if not project.source_root:
            return ResourceGovernanceVerdict(
                eligible=False,
                reason_code=ReasonCode.EXCLUDED_NOT_AUTHORIZED,
                reason_text="Projeto sem source_root configurada para resolução O1(a).",
            )
        try:
            loaded = load_verified_skill_resource(
                source_root=Path(project.source_root),
                skill_path=skill.skill_path,
                resource_path=resource_path,
                commit_sha=observed_commit_sha,
            )
        except SecretSuspectedError as exc:
            return ResourceGovernanceVerdict(
                eligible=False,
                reason_code=ReasonCode.EXCLUDED_SECRET_SUSPECTED,
                reason_text=str(exc),
                observed_skill_commit_sha=observed_commit_sha,
            )
        except (
            IntegrityMismatchError,
            ResourceTooLargeError,
            UnsafeFileHandleError,
            InvalidResourcePathError,
            GitOriginError,
            UnsupportedPlatformError,
        ) as exc:
            return ResourceGovernanceVerdict(
                eligible=False,
                reason_code=ReasonCode.EXCLUDED_INTEGRITY_MISMATCH,
                reason_text=str(exc),
                observed_skill_commit_sha=observed_commit_sha,
            )

        active_auth = self.get_active_authorization(
            project_id=project.id,
            skill_id=skill.id,
            resource_path=loaded.resource_path,
            content_hash=loaded.content_hash,
        )
        if active_auth is None:
            return ResourceGovernanceVerdict(
                eligible=False,
                reason_code=ReasonCode.EXCLUDED_NOT_AUTHORIZED,
                reason_text="Recurso sem autorização humana vigente para esta identidade.",
                observed_skill_commit_sha=loaded.repo_commit_sha,
            )

        return ResourceGovernanceVerdict(
            eligible=True,
            reason_code=ReasonCode.RESOURCE_INCLUDED,
            reason_text="Recurso autorizado e validado em memória (V2).",
            decision_id=active_auth.id,
            authorized_skill_commit_sha=active_auth.authorized_skill_commit_sha,
            observed_skill_commit_sha=loaded.repo_commit_sha,
            validated_resource=loaded,
        )

    def validate_resource_override(
        self,
        *,
        decision: SelectionDecision,
        current_reason_code: ReasonCode,
    ) -> None:
        """Trava obrigatória no backend contra override humano em estados proibidos."""
        if decision == SelectionDecision.INCLUDED and current_reason_code in _FORBIDDEN_OVERRIDE_REASONS:
            raise ForbiddenResourceOverrideError(
                f"Override humano proibido para recurso com motivo '{current_reason_code.value}'."
            )
