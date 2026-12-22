"""Serviço de retroalimentação Execução/Integração -> EngineeringMemory Candidata (Etapa 4A)."""

from __future__ import annotations

from collections.abc import Sequence

from pydantic import BaseModel, ConfigDict, Field

from cockpit.domain.enums import (
    EngineeringMemoryType,
    IntegrationStatus,
    MemoryValidityStatus,
    MissionEnvelopeStatus,
)
from cockpit.domain.models import (
    EngineeringMemoryEntry,
    MissionEnvelope,
    MissionExecutionRecord,
    WorkspaceIntegrationRecord,
    validate_and_split_execution_violations,
)
from cockpit.domain.security import compute_content_hash, redact_secrets
from cockpit.repositories.store import CockpitRepository
from cockpit.services.engineering_memory import (
    EngineeringMemoryService,
    MemoryValidationError,
)
from cockpit.services.mission_envelope import EnvelopeValidationError, normalize_workspace_relpath


class OperationalFeedbackError(ValueError):
    """Erro base para retroalimentação operacional."""


class FeedbackNotFoundError(OperationalFeedbackError):
    """Execução ou envelope não encontrado."""


class FeedbackDuplicateError(OperationalFeedbackError):
    """Candidato equivalente já registrado no mesmo projeto."""


class FeedbackValidationError(OperationalFeedbackError):
    """Payload ou conteúdo inválido (ex.: segredo detectado ou escopo inválido)."""


class FeedbackDraft(BaseModel):
    """Rascunho determinístico e somente-leitura derivado de uma execução/integração."""

    model_config = ConfigDict(extra="forbid")

    execution_id: str
    project_id: str
    mission_id: str
    envelope_id: str
    memory_type: EngineeringMemoryType
    title: str
    summary: str
    origin_kind: str = "mission_execution"
    origin_ref: str
    applicability_scope: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    evidence_ids: list[str] = Field(default_factory=list)
    transient_env_failure: bool = False
    execution_status: str
    integration_status: str | None = None


def _semantic_fingerprint(
    *,
    project_id: str,
    memory_type: EngineeringMemoryType,
    title: str,
    summary: str,
    origin_kind: str,
    origin_ref: str,
    applicability_scope: Sequence[str],
    evidence_ids: Sequence[str],
    transient_env_failure: bool,
) -> str:
    return compute_content_hash(
        {
            "project_id": project_id,
            "memory_type": memory_type.value,
            "title": title.strip(),
            "summary": summary.strip(),
            "origin_kind": origin_kind,
            "origin_ref": origin_ref,
            "applicability_scope": list(applicability_scope),
            "evidence_ids": list(evidence_ids),
            "transient_env_failure": transient_env_failure,
        }
    )


def _derive_scope(envelope: MissionEnvelope | None) -> list[str]:
    if envelope is None:
        return []
    scopes: list[str] = []
    seen: set[str] = set()
    for raw in envelope.allowed_write_paths:
        try:
            norm = normalize_workspace_relpath(raw)
        except EnvelopeValidationError:
            continue
        if norm == ".git" or norm.startswith(".git/"):
            continue
        key = norm.casefold()
        if key not in seen:
            seen.add(key)
            scopes.append(norm)
    return scopes


def _is_transient_failure(execution: MissionExecutionRecord) -> bool:
    if execution.timed_out:
        return True
    return (
        execution.final_status == MissionEnvelopeStatus.INTERRUPTED
        and execution.termination_state != "termination_confirmed"
    )


def _suggest_memory_type(
    execution: MissionExecutionRecord,
    integration: WorkspaceIntegrationRecord | None,
    *,
    transient_env_failure: bool,
) -> EngineeringMemoryType:
    has_real_evidence = bool(execution.evidence_ids)
    if not has_real_evidence:
        return (
            EngineeringMemoryType.HYPOTHESIS
            if transient_env_failure
            else EngineeringMemoryType.RECOMMENDATION
        )

    if execution.final_status == MissionEnvelopeStatus.COMPLETED and not transient_env_failure:
        if integration is not None and integration.status in {
            IntegrationStatus.REJECTED,
            IntegrationStatus.DRIFT_BLOCKED,
            IntegrationStatus.APPLY_FAILED,
            IntegrationStatus.OUTCOME_UNKNOWN,
        }:
            return EngineeringMemoryType.LESSON_LEARNED
        return EngineeringMemoryType.LESSON_LEARNED

    return EngineeringMemoryType.EXECUTION_FAILURE


class OperationalFeedbackService:
    """Conecta resultados de execução/integração à Memória de Engenharia como CANDIDATE."""

    def __init__(self, repo: CockpitRepository) -> None:
        self.repo = repo
        self.memory_svc = EngineeringMemoryService(repo)

    def build_feedback_draft(self, execution_id: str) -> FeedbackDraft:
        """Gera rascunho determinístico (somente leitura) a partir de execução e integração."""
        execution = self.repo.get_mission_execution(execution_id)
        if execution is None:
            raise FeedbackNotFoundError(f"Execução {execution_id!r} não encontrada.")

        envelope = self.repo.get_mission_envelope(execution.envelope_id)
        integration = self.repo.get_workspace_integration_by_execution(execution.id)
        transient = _is_transient_failure(execution)
        suggested_type = _suggest_memory_type(
            execution, integration, transient_env_failure=transient
        )
        scopes = _derive_scope(envelope)

        objective = envelope.objective if envelope is not None else execution.mission_id
        int_label = integration.status.value if integration is not None else "none"
        raw_title = (
            f"[{execution.final_status.value}/{int_label}] {objective[:80]}"
        )

        details: list[str] = [
            f"Execução {execution.id} (missão {execution.mission_id}, base {execution.base_commit_sha[:12]}): "
            f"status={execution.final_status.value}, termination={execution.termination_state}, "
            f"exit_code={execution.exit_code}, scope_allowed={execution.scope_allowed}."
        ]
        if integration is not None:
            details.append(
                f"Integração: status={integration.status.value} ({integration.rationale})."
            )
        if execution.violations:
            try:
                validated_violations, oracle_paths = validate_and_split_execution_violations(
                    execution.violations
                )
            except ValueError as exc:
                raise FeedbackValidationError(str(exc)) from exc

            scope_paths: list[str] = []
            seen_scope: set[str] = set()
            for v in validated_violations:
                if v.get("code") == "self_modified_oracle":
                    continue
                rel = v.get("rel_path")
                if isinstance(rel, str) and rel.strip():
                    clean_rel = rel.strip()
                    if clean_rel not in seen_scope:
                        seen_scope.add(clean_rel)
                        scope_paths.append(clean_rel)
            if scope_paths:
                details.append(f"Violações de escopo: {', '.join(scope_paths[:5])}.")
            if oracle_paths:
                details.append(
                    f"Oráculo de verificação modificado (ESCALATE): {', '.join(oracle_paths[:5])}."
                )
        if execution.error_message:
            details.append(f"Erro observado: {execution.error_message}")

        tags = ["operational_feedback", execution.final_status.value]
        if integration is not None:
            tags.append(integration.status.value)

        return FeedbackDraft(
            execution_id=execution.id,
            project_id=execution.project_id,
            mission_id=execution.mission_id,
            envelope_id=execution.envelope_id,
            memory_type=suggested_type,
            title=redact_secrets(raw_title),
            summary=redact_secrets(" ".join(details)),
            origin_kind="mission_execution",
            origin_ref=execution.id,
            applicability_scope=scopes,
            tags=tags,
            evidence_ids=list(execution.evidence_ids),
            transient_env_failure=transient,
            execution_status=execution.final_status.value,
            integration_status=integration.status.value if integration is not None else None,
        )

    def record_feedback_candidate(
        self,
        execution_id: str,
        *,
        author: str,
        memory_type: EngineeringMemoryType | None = None,
        title: str | None = None,
        summary: str | None = None,
        applicability_scope: Sequence[str] | None = None,
        tags: Sequence[str] | None = None,
    ) -> EngineeringMemoryEntry:
        """Registra aprendizado operacional sempre em ``CANDIDATE`` + ``UNREVIEWED`` via 2B."""
        draft = self.build_feedback_draft(execution_id)

        resolved_type = memory_type if memory_type is not None else draft.memory_type
        resolved_title = title if title is not None else draft.title
        resolved_summary = summary if summary is not None else draft.summary
        resolved_scope = (
            list(applicability_scope)
            if applicability_scope is not None
            else list(draft.applicability_scope)
        )
        resolved_tags = list(tags) if tags is not None else list(draft.tags)

        try:
            norm_scope = [normalize_workspace_relpath(s) for s in resolved_scope]
        except EnvelopeValidationError as exc:
            raise FeedbackValidationError(str(exc)) from exc

        fp = _semantic_fingerprint(
            project_id=draft.project_id,
            memory_type=resolved_type,
            title=resolved_title,
            summary=resolved_summary,
            origin_kind=draft.origin_kind,
            origin_ref=draft.origin_ref,
            applicability_scope=norm_scope,
            evidence_ids=draft.evidence_ids,
            transient_env_failure=draft.transient_env_failure,
        )
        for existing in self.repo.list_engineering_memories(draft.project_id):
            if existing.validity_status in {
                MemoryValidityStatus.RETIRED,
                MemoryValidityStatus.SUPERSEDED,
            }:
                continue
            existing_fp = _semantic_fingerprint(
                project_id=existing.project_id,
                memory_type=existing.memory_type,
                title=existing.title,
                summary=existing.summary,
                origin_kind=existing.origin_kind,
                origin_ref=existing.origin_ref,
                applicability_scope=existing.applicability_scope,
                evidence_ids=existing.evidence_ids,
                transient_env_failure=existing.transient_env_failure,
            )
            if existing_fp == fp:
                raise FeedbackDuplicateError(
                    f"Candidato de aprendizado equivalente já registrado ({existing.id})."
                )

        try:
            return self.memory_svc.record_memory(
                project_id=draft.project_id,
                memory_type=resolved_type,
                title=resolved_title,
                summary=resolved_summary,
                origin_kind=draft.origin_kind,
                origin_ref=draft.origin_ref,
                author=author,
                mission_id=draft.mission_id,
                envelope_id=draft.envelope_id,
                applicability_scope=norm_scope,
                tags=resolved_tags,
                evidence_ids=draft.evidence_ids,
                transient_env_failure=draft.transient_env_failure,
            )
        except (MemoryValidationError, ValueError) as exc:
            raise FeedbackValidationError(str(exc)) from exc
