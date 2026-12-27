"""Entidades Pydantic v2 do domínio e envelopes de retorno estruturados."""

from __future__ import annotations

import math
import ntpath
import posixpath
import re
from datetime import UTC, datetime
from typing import Any, Generic, Literal, TypeVar
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from cockpit.domain.enums import (
    BlockingCode,
    CandidateStatus,
    ContextItemType,
    ContextRelationType,
    ContextSufficiency,
    EngineeringMemoryType,
    EvidenceRelationType,
    EvidenceSourceType,
    ExternalCandidateType,
    FailureClass,
    GoalPlanStatus,
    GovernanceVerdict,
    IncludedLevel,
    IntegrationStatus,
    LifecycleState,
    MemoryReviewState,
    MemoryValidityStatus,
    MissionEnvelopeStatus,
    OutcomeResult,
    PackageStatus,
    PlanningVerdict,
    PrecisionType,
    ReasonCode,
    RecommendationActionKind,
    RecommendationDecisionType,
    RecommendedContextAction,
    ResourceAuthorizationState,
    RouteType,
    SelectionDecision,
    ServiceStatus,
    SignalCategory,
    SignalConfidence,
    SignalSeverity,
    StageStatus,
    ValidityState,
    VerificationState,
)
from cockpit.domain.security import compute_content_hash

T = TypeVar("T")


def utc_now_iso() -> str:
    return datetime.now(UTC).isoformat()


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid4().hex[:12]}"


class Project(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(default_factory=lambda: new_id("prj"))
    name: str = Field(min_length=1)
    north_star: str = Field(min_length=1)
    description: str = ""
    source_root: str | None = None
    created_at: str = Field(default_factory=utc_now_iso)
    updated_at: str = Field(default_factory=utc_now_iso)


class Stage(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(default_factory=lambda: new_id("stg"))
    project_id: str = Field(min_length=1)
    parent_stage_id: str | None = None
    title: str = Field(min_length=1)
    objective: str = Field(min_length=1)
    scope: list[str] = Field(default_factory=list)
    done_criteria: list[str] = Field(default_factory=list)
    status: StageStatus = StageStatus.ACTIVE
    created_at: str = Field(default_factory=utc_now_iso)
    updated_at: str = Field(default_factory=utc_now_iso)


class ContextItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(default_factory=lambda: new_id("ctx"))
    project_id: str = Field(min_length=1)
    stage_id: str | None = None
    item_type: ContextItemType
    title: str = Field(min_length=1)
    payload: dict[str, Any]
    scope: list[str] = Field(default_factory=list)
    lifecycle_state: LifecycleState = LifecycleState.CAPTURED
    verification_state: VerificationState = VerificationState.UNVERIFIED
    mandatory: bool = False
    author: str = "human"
    version: int = Field(default=1, ge=1)
    supersedes_id: str | None = None
    content_hash: str = ""
    created_at: str = Field(default_factory=utc_now_iso)
    updated_at: str = Field(default_factory=utc_now_iso)

    @model_validator(mode="after")
    def _ensure_content_hash(self) -> ContextItem:
        if not self.content_hash:
            self.content_hash = compute_content_hash(self.payload)
        return self


class Decision(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(default_factory=lambda: new_id("dec"))
    project_id: str = Field(min_length=1)
    stage_id: str | None = None
    statement: str = Field(min_length=1)
    rationale: str = Field(min_length=1)
    scope: list[str] = Field(default_factory=list)
    author: str = "human"
    lifecycle_state: LifecycleState = LifecycleState.APPROVED
    verification_state: VerificationState = VerificationState.NOT_APPLICABLE
    mandatory: bool = False
    approved_at: str = Field(default_factory=utc_now_iso)
    supersedes_id: str | None = None
    package_id: str | None = None
    revocation_rationale: str | None = None
    revoked_at: str | None = None


class Evidence(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(default_factory=lambda: new_id("evd"))
    project_id: str = Field(min_length=1)
    source_type: EvidenceSourceType
    locator: str = Field(min_length=1)
    source_root: str | None = None
    commit_sha: str | None = None
    content_hash: str | None = None
    observed_at: str = Field(default_factory=utc_now_iso)
    verification_method: str = "manual_inspection"
    notes: str = ""
    selector: str | None = None
    excerpt_hash: str | None = None
    revalidated_by: str | None = None
    revalidated_at: str | None = None
    previous_content_hash: str | None = None


class ContextItemEvidence(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(default_factory=lambda: new_id("cie"))
    evidence_id: str = Field(min_length=1)
    context_item_id: str | None = None
    decision_id: str | None = None
    relation_type: EvidenceRelationType
    created_at: str = Field(default_factory=utc_now_iso)

    @model_validator(mode="after")
    def _exactly_one_target(self) -> ContextItemEvidence:
        has_item = self.context_item_id is not None
        has_dec = self.decision_id is not None
        if has_item == has_dec:
            raise ValueError("Informe exatamente um entre context_item_id e decision_id.")
        return self


class ContextRelation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(default_factory=lambda: new_id("rel"))
    project_id: str = Field(min_length=1)
    from_entity_type: Literal["context_item", "decision"]
    from_entity_id: str = Field(min_length=1)
    to_entity_type: Literal["context_item", "decision"]
    to_entity_id: str = Field(min_length=1)
    relation_type: ContextRelationType
    created_by: str = "human"
    created_at: str = Field(default_factory=utc_now_iso)

    @model_validator(mode="after")
    def _no_self_loop(self) -> ContextRelation:
        if (
            self.from_entity_type == self.to_entity_type
            and self.from_entity_id == self.to_entity_id
        ):
            raise ValueError("Auto-relação não permitida.")
        return self


class Skill(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(default_factory=lambda: new_id("skl"))
    name: str = Field(min_length=1)
    description: str = Field(min_length=1, max_length=1024)
    body_markdown: str = Field(min_length=1)
    resources: list[dict[str, Any]] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    compatible_harnesses: list[str] = Field(default_factory=list)
    repo_url: str = Field(min_length=1)
    skill_path: str = Field(min_length=1)
    commit_sha: str = Field(min_length=1)
    license: str = Field(min_length=1)
    content_hash: str = ""
    permissions_declared: list[str] = Field(default_factory=list)
    review_state: LifecycleState = LifecycleState.IN_REVIEW
    risk_notes: str = ""
    reviewed_by: str | None = None
    reviewed_at: str | None = None

    @field_validator("name")
    @classmethod
    def _validate_kebab_case(cls, value: str) -> str:
        if (
            not value
            or value.startswith("-")
            or value.endswith("-")
            or "--" in value
            or not all(ch.islower() or ch.isdigit() or ch == "-" for ch in value)
        ):
            raise ValueError("Nome da skill deve usar kebab-case estrito em minúsculas (a-z, 0-9 e '-').")
        return value

    @model_validator(mode="after")
    def _ensure_hash(self) -> Skill:
        if not self.content_hash:
            self.content_hash = compute_content_hash(
                {
                    "name": self.name,
                    "description": self.description,
                    "body_markdown": self.body_markdown,
                    "resources": self.resources,
                }
            )
        return self


class ProjectSkill(BaseModel):
    model_config = ConfigDict(extra="forbid")

    project_id: str = Field(min_length=1)
    skill_id: str = Field(min_length=1)
    enabled: bool = False
    approved_by: str = "human"
    approved_at: str = Field(default_factory=utc_now_iso)


class PackageItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(default_factory=lambda: new_id("pki"))
    package_id: str = ""
    entity_type: Literal["context_item", "decision", "skill"]
    entity_id: str = Field(min_length=1)
    decision: SelectionDecision
    included_level: IncludedLevel | None = None
    reason_code: ReasonCode
    reason_text: str = Field(min_length=1)
    estimated_tokens: int = Field(default=0, ge=0)


class Package(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(default_factory=lambda: new_id("pkg"))
    stage_id: str = Field(min_length=1)
    version: int = Field(default=1, ge=1)
    route: RouteType
    schema_version: str = "1.0"
    compiler_version: str = "0.1.0"
    budget_limit: int = Field(ge=1)
    fixed_tokens: int = Field(ge=0)
    required_tokens: int = Field(ge=0)
    estimated_tokens: int = Field(ge=0)
    estimator: str = Field(min_length=1)
    precision: PrecisionType = PrecisionType.ESTIMATED
    status: PackageStatus = PackageStatus.DRAFT
    snapshot: dict[str, Any] = Field(default_factory=dict)
    markdown_render: str = ""
    content_hash: str = ""
    approved_by: str | None = None
    approved_at: str | None = None
    approval_rationale: str | None = None
    overrides: list[dict[str, Any]] = Field(default_factory=list)
    declared_actor: str | None = None
    authenticated_principal: str | None = None
    auth_mechanism: str | None = None
    human_confirmation_evidence: str | None = None
    created_at: str = Field(default_factory=utc_now_iso)


class Outcome(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(default_factory=lambda: new_id("out"))
    package_id: str = Field(min_length=1)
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
    recorded_at: str = Field(default_factory=utc_now_iso)

    @model_validator(mode="after")
    def _require_measurement_source_for_actual_tokens(self) -> Outcome:
        if self.actual_tokens is not None and not (self.measurement_source or "").strip():
            raise ValueError(
                "Informe measurement_source sempre que registrar actual_tokens."
            )
        return self


class CompilationCandidate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    entity_type: Literal["context_item", "decision", "skill", "external_evidence"]
    entity_id: str
    title: str
    decision: SelectionDecision
    included_level: IncludedLevel | None = None
    reason_code: ReasonCode
    reason_text: str
    estimated_tokens: int = 0
    origin: str = ""
    metadata: dict[str, Any] = Field(default_factory=dict)


class BlockingReason(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: BlockingCode
    entity_type: str | None = None
    entity_id: str | None = None
    message: str


class CompiledRouteResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    route: RouteType
    status: ServiceStatus
    can_approve: bool = False
    budget_limit: int
    fixed_tokens: int
    required_tokens: int
    available_tokens: int
    estimated_tokens: int
    estimator: str
    precision: PrecisionType
    candidates: list[CompilationCandidate] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    blocking_reasons: list[str] = Field(default_factory=list)
    blockers: list[BlockingReason] = Field(default_factory=list)
    snapshot: dict[str, Any] = Field(default_factory=dict)
    markdown_render: str = ""
    content_hash: str = ""
    compilation_fingerprint: str = ""
    recoverable_pointers: list[RecoverablePointer] = Field(default_factory=list)


class PackageDiff(BaseModel):
    model_config = ConfigDict(extra="forbid")

    previous_package_id: str
    current_package_id: str
    added: list[str] = Field(default_factory=list)
    removed: list[str] = Field(default_factory=list)
    changed_hash: list[str] = Field(default_factory=list)
    level_changed: list[dict[str, str]] = Field(default_factory=list)


class ServiceResult(BaseModel, Generic[T]):
    """Envelope estruturado de retorno de todos os serviços do núcleo."""

    model_config = ConfigDict(extra="forbid")

    status: ServiceStatus
    message: str
    data: T | None = None
    details: dict[str, Any] = Field(default_factory=dict)


class DiscoveredCandidate(BaseModel):
    """Candidato descoberto no Inventário Estrutural (separado de context_items — ADR-013/014)."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(default_factory=lambda: new_id("cnd"))
    project_id: str = Field(min_length=1)
    source_root: str = Field(min_length=1)
    relative_path: str = Field(min_length=1)
    source_hash: str = Field(min_length=1)
    excerpt: str = ""
    excerpt_hash: str = ""
    candidate_type: ContextItemType = ContextItemType.HARD_FACT
    title: str = Field(min_length=1)
    payload: dict[str, Any]
    scope: list[str] = Field(default_factory=list)
    status: CandidateStatus = CandidateStatus.SUGGESTED
    was_edited: bool = False
    payload_edited: bool = False
    review_duration_seconds: float | None = Field(default=None, ge=0)
    promoted_item_id: str | None = None
    evidence_id: str | None = None
    discovered_at: str = Field(default_factory=utc_now_iso)
    updated_at: str = Field(default_factory=utc_now_iso)


class SkillResourceAuthorization(BaseModel):
    """Decisão humana append-only de autorização de um recurso N3 (ADR-018)."""

    model_config = ConfigDict(extra="forbid")

    seq: int | None = None
    id: str = Field(default_factory=lambda: new_id("sra"))
    project_id: str = Field(min_length=1)
    skill_id: str = Field(min_length=1)
    resource_path: str = Field(min_length=1)
    authorized_skill_commit_sha: str = Field(min_length=1)
    content_hash: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    state: ResourceAuthorizationState
    decided_by: str = "human"
    decided_at: str = Field(default_factory=utc_now_iso)
    rationale: str = ""
    declared_actor: str | None = None
    authenticated_principal: str | None = None
    auth_mechanism: str | None = None
    human_confirmation_evidence: str | None = None

    @model_validator(mode="after")
    def _validate_policy(self) -> SkillResourceAuthorization:
        from cockpit.ingestion.skill_resources import validate_resource_path

        validate_resource_path(self.resource_path)
        if self.state == ResourceAuthorizationState.REVOKED:
            raise ValueError("Revogação deve ser registrada via SkillResourceRevocation.")
        if self.state == ResourceAuthorizationState.DENIED and not self.rationale.strip():
            raise ValueError("Justificativa (rationale) é obrigatória ao negar um recurso N3.")
        return self


class SkillResourceRevocation(BaseModel):
    """Registro append-only de revogação vinculado a um decision_id específico."""

    model_config = ConfigDict(extra="forbid")

    seq: int | None = None
    id: str = Field(default_factory=lambda: new_id("srr"))
    decision_id: str = Field(min_length=1)
    revoked_by: str = "human"
    revoked_at: str = Field(default_factory=utc_now_iso)
    rationale: str = Field(min_length=1)

    @field_validator("rationale")
    @classmethod
    def _validate_non_blank_rationale(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Justificativa (rationale) não pode ser vazia na revogação.")
        return value


class CommandSpec(BaseModel):
    """Especificação declarativa de comando autorizado (sem execução na Entrega 2A)."""

    model_config = ConfigDict(extra="forbid")

    executable: str = Field(min_length=1)
    argv: list[str] = Field(default_factory=list)
    cwd_rel: str = Field(default=".", min_length=1)
    env_profile: str = Field(default="python_appcontainer_v1", min_length=1)
    timeout_seconds: float = Field(default=10.0, gt=0)

    @field_validator("executable", "env_profile")
    @classmethod
    def _reject_nul_and_blank(cls, value: str) -> str:
        if "\x00" in value:
            raise ValueError("Campo de CommandSpec não pode conter byte NUL (\\x00).")
        if not value.strip():
            raise ValueError("Campo de CommandSpec não pode ser vazio.")
        return value

    @field_validator("argv")
    @classmethod
    def _reject_nul_in_argv(cls, value: list[str]) -> list[str]:
        for arg in value:
            if "\x00" in arg:
                raise ValueError("Argumento em CommandSpec.argv não pode conter byte NUL (\\x00).")
        return value

    @field_validator("timeout_seconds")
    @classmethod
    def _require_finite_timeout(cls, value: float) -> float:
        if not math.isfinite(value) or value <= 0:
            raise ValueError("timeout_seconds deve ser finito e positivo.")
        return value


class MissionEnvelope(BaseModel):
    """Contrato formal, versionado e verificável de uma missão de engenharia (Contrato 2)."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(default_factory=lambda: new_id("env"))
    mission_id: str = Field(default_factory=lambda: new_id("msn"))
    envelope_version: int = Field(default=1, ge=1)
    supersedes_envelope_id: str | None = None
    goal_id: str = Field(min_length=1)
    project_id: str = Field(min_length=1)
    base_ref: str = Field(min_length=1)
    objective: str = Field(min_length=1)

    package_id: str | None = None
    context_hash: str = ""
    decision_ids: list[str] = Field(default_factory=list)
    check_rule_refs: list[str] = Field(default_factory=list)
    assumptions: list[str] = Field(default_factory=list)
    planning_verdict: PlanningVerdict = PlanningVerdict.VALID
    knowledge_refs: list[str] = Field(default_factory=list)

    allowed_read_paths: list[str] = Field(default_factory=list)
    allowed_write_paths: list[str] = Field(default_factory=list)
    forbidden_paths: list[str] = Field(default_factory=list)
    allowed_commands: list[CommandSpec] = Field(default_factory=list)
    resource_budget: dict[str, Any] = Field(default_factory=dict)
    retry_budget: int = Field(default=0, ge=0)

    acceptance_criteria: list[str] = Field(default_factory=list)
    required_checks: list[str] = Field(default_factory=list)
    expected_evidence: list[str] = Field(default_factory=list)
    stop_conditions: list[str] = Field(default_factory=list)
    execution_policy_id: str | None = None

    replan_rationale: str | None = None
    prior_verification_ref: str | None = None
    retry_context_sha256: str | None = None

    status: MissionEnvelopeStatus = MissionEnvelopeStatus.DRAFT
    authorized_by: str | None = None
    authorized_at: str | None = None
    authorization_ref: str | None = None
    envelope_hash: str = ""
    created_at: str = Field(default_factory=utc_now_iso)
    updated_at: str = Field(default_factory=utc_now_iso)

    @field_validator("retry_context_sha256", mode="before")
    @classmethod
    def _validate_retry_context_sha256(cls, value: Any) -> str | None:
        if value is None:
            return None
        if type(value) is not str or not re.fullmatch(r"[0-9a-f]{64}", value):
            raise ValueError(
                "retry_context_sha256 deve ser SHA-256 hex minúsculo de 64 caracteres ou None."
            )
        return value

    @field_validator("resource_budget")
    @classmethod
    def _validate_resource_budget(cls, value: dict[str, Any]) -> dict[str, Any]:
        for key, item in value.items():
            if not isinstance(key, str) or not key.strip() or "\x00" in key:
                raise ValueError("Chaves de resource_budget devem ser strings não vazias sem NUL.")
            if isinstance(item, bool) or not isinstance(item, int | float):
                raise ValueError(
                    f"Valor de resource_budget[{key!r}] deve ser int ou float (não bool)."
                )
            if not math.isfinite(item) or item < 0:
                raise ValueError(
                    f"Valor de resource_budget[{key!r}] deve ser finito e >= 0."
                )
        return value

    @model_validator(mode="after")
    def _validate_authorization_fields(self) -> MissionEnvelope:
        if self.status in {
            MissionEnvelopeStatus.AUTHORIZED,
            MissionEnvelopeStatus.DISPATCHED,
            MissionEnvelopeStatus.COMPLETED,
        }:
            if not (self.authorized_by or "").strip():
                raise ValueError("Envelope autorizado exige authorized_by não vazio.")
            if not (self.authorization_ref or "").strip():
                raise ValueError("Envelope autorizado exige authorization_ref rastreável.")
        return self

    def contract_payload(self) -> dict[str, Any]:
        """Retorna apenas os campos contratuais imutáveis para hash canônico."""
        payload: dict[str, Any] = {
            "id": self.id,
            "mission_id": self.mission_id,
            "envelope_version": self.envelope_version,
            "supersedes_envelope_id": self.supersedes_envelope_id,
            "goal_id": self.goal_id,
            "project_id": self.project_id,
            "base_ref": self.base_ref,
            "objective": self.objective,
            "package_id": self.package_id,
            "context_hash": self.context_hash,
            "decision_ids": list(self.decision_ids),
            "check_rule_refs": list(self.check_rule_refs),
            "assumptions": list(self.assumptions),
            "planning_verdict": self.planning_verdict.value,
            "knowledge_refs": list(self.knowledge_refs),
            "allowed_read_paths": list(self.allowed_read_paths),
            "allowed_write_paths": list(self.allowed_write_paths),
            "forbidden_paths": list(self.forbidden_paths),
            "allowed_commands": [cmd.model_dump() for cmd in self.allowed_commands],
            "resource_budget": self.resource_budget,
            "retry_budget": self.retry_budget,
            "acceptance_criteria": list(self.acceptance_criteria),
            "required_checks": list(self.required_checks),
            "expected_evidence": list(self.expected_evidence),
            "stop_conditions": list(self.stop_conditions),
            "execution_policy_id": self.execution_policy_id,
            "replan_rationale": self.replan_rationale,
            "prior_verification_ref": self.prior_verification_ref,
        }
        if self.retry_context_sha256 is not None:
            payload["retry_context_sha256"] = self.retry_context_sha256
        return payload

    def compute_envelope_hash(self) -> str:
        """Calcula SHA-256 canônico (sort_keys=True) sobre os campos contratuais."""
        return compute_content_hash(self.contract_payload())

    def verify_integrity(self) -> bool:
        """Verifica se ``envelope_hash`` confere com o conteúdo contratual atual."""
        if not self.envelope_hash:
            return False
        return self.envelope_hash == self.compute_envelope_hash()


class MissionEnvelopeTransition(BaseModel):
    """Registro append-only de transição de estado de um MissionEnvelope."""

    model_config = ConfigDict(extra="forbid")

    seq: int | None = None
    id: str = Field(default_factory=lambda: new_id("met"))
    envelope_id: str = Field(min_length=1)
    from_status: MissionEnvelopeStatus | None = None
    to_status: MissionEnvelopeStatus
    actor: str = Field(min_length=1)
    decision_ref: str | None = None
    reason: str = Field(min_length=1)
    recorded_at: str = Field(default_factory=utc_now_iso)
    declared_actor: str | None = None
    authenticated_principal: str | None = None
    auth_mechanism: str | None = None
    human_confirmation_evidence: str | None = None


class EngineeringMemoryEntry(BaseModel):
    """Registro governado e versionado de Memória de Engenharia (Entrega 2B)."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(default_factory=lambda: new_id("mem"))
    project_id: str = Field(min_length=1)
    memory_type: EngineeringMemoryType
    title: str = Field(min_length=1)
    summary: str = Field(min_length=1)
    origin_kind: str = Field(min_length=1)
    origin_ref: str = Field(min_length=1)
    author: str = Field(min_length=1)
    mission_id: str | None = None
    envelope_id: str | None = None

    context_text: str = ""
    cause_text: str = ""
    fix_text: str = ""
    applicability_scope: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)

    evidence_ids: list[str] = Field(default_factory=list)
    transient_env_failure: bool = False

    validity_status: MemoryValidityStatus = MemoryValidityStatus.CANDIDATE
    review_state: MemoryReviewState = MemoryReviewState.UNREVIEWED
    reviewed_by: str | None = None
    reviewed_at: str | None = None
    review_rationale: str | None = None

    supersedes_memory_id: str | None = None
    version: int = Field(default=1, ge=1)
    content_hash: str = ""
    created_at: str = Field(default_factory=utc_now_iso)
    updated_at: str = Field(default_factory=utc_now_iso)

    @field_validator("title", "summary", "origin_kind", "origin_ref", "author")
    @classmethod
    def _reject_blank_or_nul(cls, value: str) -> str:
        if "\x00" in value or not value.strip():
            raise ValueError("Campo obrigatório não pode ser vazio nem conter NUL.")
        return value

    @field_validator("tags")
    @classmethod
    def _validate_tags(cls, value: list[str]) -> list[str]:
        cleaned: list[str] = []
        seen: set[str] = set()
        for raw in value:
            if "\x00" in raw or not raw.strip():
                raise ValueError("Tags não podem ser vazias nem conter byte NUL (\\x00).")
            norm = raw.strip()
            key = norm.lower()
            if key not in seen:
                seen.add(key)
                cleaned.append(norm)
        return cleaned

    @model_validator(mode="after")
    def _validate_governance_invariants(self) -> EngineeringMemoryEntry:
        if self.validity_status == MemoryValidityStatus.ACTIVE:
            if self.transient_env_failure:
                raise ValueError("Falha transitória de ambiente não pode ser promovida a ACTIVE.")
            if self.review_state != MemoryReviewState.APPROVED:
                raise ValueError("Memória ACTIVE exige review_state == APPROVED.")
            if not (self.reviewed_by or "").strip() or not (self.review_rationale or "").strip():
                raise ValueError("Memória ACTIVE exige reviewed_by e review_rationale.")
        return self

    def content_payload(self) -> dict[str, Any]:
        """Retorna apenas os campos canônicos de conteúdo e proveniência para hash."""
        return {
            "id": self.id,
            "project_id": self.project_id,
            "memory_type": self.memory_type.value,
            "title": self.title,
            "summary": self.summary,
            "origin_kind": self.origin_kind,
            "origin_ref": self.origin_ref,
            "author": self.author,
            "mission_id": self.mission_id,
            "envelope_id": self.envelope_id,
            "context_text": self.context_text,
            "cause_text": self.cause_text,
            "fix_text": self.fix_text,
            "applicability_scope": list(self.applicability_scope),
            "tags": list(self.tags),
            "evidence_ids": list(self.evidence_ids),
            "transient_env_failure": self.transient_env_failure,
            "supersedes_memory_id": self.supersedes_memory_id,
            "version": self.version,
        }

    def compute_memory_hash(self) -> str:
        """Calcula SHA-256 canônico (sort_keys=True) sobre conteúdo e proveniência."""
        return compute_content_hash(self.content_payload())

    def verify_integrity(self) -> bool:
        """Verifica se ``content_hash`` confere com o conteúdo e proveniência atuais."""
        if not self.content_hash:
            return False
        return self.content_hash == self.compute_memory_hash()


class EngineeringMemoryEvent(BaseModel):
    """Registro append-only de eventos de ciclo de vida da Memória de Engenharia."""

    model_config = ConfigDict(extra="forbid")

    seq: int | None = None
    id: str = Field(default_factory=lambda: new_id("eme"))
    memory_id: str = Field(min_length=1)
    event_type: str = Field(min_length=1)
    from_validity: MemoryValidityStatus | None = None
    to_validity: MemoryValidityStatus
    from_review: MemoryReviewState | None = None
    to_review: MemoryReviewState
    actor: str = Field(min_length=1)
    rationale: str = Field(min_length=1)
    recorded_at: str = Field(default_factory=utc_now_iso)


class GoalBudget(BaseModel):
    """Orçamento global não-reiniciável de um GoalPlan (Contrato 2)."""

    model_config = ConfigDict(extra="forbid")

    max_missions_per_goal: int = Field(ge=1)
    max_total_retries_per_goal: int = Field(default=0, ge=0)
    missions_created_count: int = Field(default=0, ge=0)
    retries_used_count: int = Field(default=0, ge=0)


class PlannedStepSpec(BaseModel):
    """Especificação declarativa de entrada para uma etapa planejada."""

    model_config = ConfigDict(extra="forbid")

    step_key: str = Field(min_length=1)
    objective: str = Field(min_length=1)
    allowed_read_paths: list[str] = Field(default_factory=list)
    allowed_write_paths: list[str] = Field(default_factory=list)
    forbidden_paths: list[str] = Field(default_factory=list)
    allowed_commands: list[CommandSpec] = Field(default_factory=list)
    acceptance_criteria: list[str] = Field(default_factory=list)
    required_checks: list[str] = Field(default_factory=list)
    expected_evidence: list[str] = Field(default_factory=list)
    stop_conditions: list[str] = Field(default_factory=list)
    depends_on: list[str] = Field(default_factory=list)
    retry_budget: int = Field(default=0, ge=0)


class GoalPlanStep(BaseModel):
    """Etapa persistida de um GoalPlan vinculada a um MissionEnvelope."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(default_factory=lambda: new_id("gps"))
    plan_id: str = ""
    step_order: int = Field(ge=0)
    step_key: str = Field(min_length=1)
    mission_id: str = Field(min_length=1)
    envelope_id: str = Field(min_length=1)
    depends_on_mission_ids: list[str] = Field(default_factory=list)
    status: str = "draft"


class GoalPlan(BaseModel):
    """Plano controlado de missões encadeadas com GoalBudget persistente."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(default_factory=lambda: new_id("pln"))
    project_id: str = Field(min_length=1)
    goal_id: str = Field(min_length=1)
    objective: str = Field(min_length=1)
    package_id: str | None = None
    planning_verdict: PlanningVerdict
    verdict_reason: str = ""
    budget: GoalBudget
    status: GoalPlanStatus = GoalPlanStatus.PLANNED
    steps: list[GoalPlanStep] = Field(default_factory=list)
    created_at: str = Field(default_factory=utc_now_iso)
    updated_at: str = Field(default_factory=utc_now_iso)


class MissionExecutionRecord(BaseModel):
    """Registro persistente do ciclo de vida e verificação de uma execução de missão (Entrega 3B)."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(default_factory=lambda: new_id("exe"))
    project_id: str = Field(min_length=1)
    mission_id: str = Field(min_length=1)
    envelope_id: str = Field(min_length=1)
    base_commit_sha: str = Field(min_length=1)
    result_state_hash: str = ""
    termination_state: str = "termination_unconfirmed"
    exit_code: int | None = None
    stdout: str = ""
    stderr: str = ""
    output_truncated: bool = False
    timed_out: bool = False
    scope_allowed: bool = False
    patch_discarded: bool = True
    diff_text: str = ""
    violations: list[dict[str, Any]] = Field(default_factory=list)
    check_results: list[dict[str, Any]] = Field(default_factory=list)
    evidence_ids: list[str] = Field(default_factory=list)
    final_status: MissionEnvelopeStatus = MissionEnvelopeStatus.DISPATCHED
    error_message: str = ""
    started_at: str = Field(default_factory=utc_now_iso)
    finished_at: str | None = None
    declared_actor: str | None = None
    authenticated_principal: str | None = None
    auth_mechanism: str | None = None
    human_confirmation_evidence: str | None = None
    proposal_attempt_id: str | None = None
    trace_id: str | None = None
    primary_cleanup_status: Literal["verified", "failed"] | None = None
    self_modified_oracle: bool = False
    governance_verdict: GovernanceVerdict | None = None

    @model_validator(mode="after")
    def _validate_governance_verdict(self) -> MissionExecutionRecord:
        _validated, oracle_paths = validate_and_split_execution_violations(self.violations)
        if self.self_modified_oracle and not oracle_paths:
            raise ValueError(
                "self_modified_oracle=True exige ao menos uma entrada reservada code='self_modified_oracle' em violations."
            )
        if not self.self_modified_oracle and oracle_paths:
            raise ValueError(
                "violations contém entrada reservada code='self_modified_oracle' com self_modified_oracle=False."
            )

        if self.final_status == MissionEnvelopeStatus.DISPATCHED:
            if self.self_modified_oracle:
                raise ValueError("Execução DISPATCHED não pode ter self_modified_oracle=True.")
            if self.governance_verdict is not None:
                raise ValueError("Execução DISPATCHED não pode ter governance_verdict definido.")
            return self

        if self.final_status == MissionEnvelopeStatus.COMPLETED:
            if self.self_modified_oracle:
                raise ValueError("Execução COMPLETED não pode ter self_modified_oracle=True.")
            if self.primary_cleanup_status == "failed":
                raise ValueError("Execução COMPLETED não pode ter primary_cleanup_status='failed'.")
            if self.governance_verdict is None:
                self.governance_verdict = GovernanceVerdict.ALLOW
            elif self.governance_verdict != GovernanceVerdict.ALLOW:
                raise ValueError(
                    f"Execução COMPLETED exige governance_verdict=ALLOW, recebeu {self.governance_verdict.value!r}."
                )
            return self

        if self.final_status == MissionEnvelopeStatus.INTERRUPTED:
            if self.self_modified_oracle:
                if not self.patch_discarded:
                    raise ValueError(
                        "Execução com self_modified_oracle=True exige patch_discarded=True."
                    )
                if self.governance_verdict is None:
                    self.governance_verdict = GovernanceVerdict.ESCALATE
                elif self.governance_verdict != GovernanceVerdict.ESCALATE:
                    raise ValueError(
                        "Execução com self_modified_oracle=True exige governance_verdict=ESCALATE."
                    )
                return self

            if self.governance_verdict == GovernanceVerdict.ALLOW:
                raise ValueError("Execução INTERRUPTED não pode ter governance_verdict=ALLOW.")
            if self.governance_verdict == GovernanceVerdict.ESCALATE:
                raise ValueError(
                    "governance_verdict=ESCALATE exige self_modified_oracle=True."
                )
            if self.governance_verdict is None:
                self.governance_verdict = classify_interrupted_verdict(
                    termination_state=self.termination_state,
                    timed_out=self.timed_out,
                    scope_allowed=self.scope_allowed,
                    violations=self.violations,
                    check_results=self.check_results,
                    result_state_hash=self.result_state_hash,
                    error_message=self.error_message,
                    primary_cleanup_status=self.primary_cleanup_status,
                )
            return self

        if self.self_modified_oracle or self.governance_verdict is not None:
            raise ValueError(
                f"Status {self.final_status.value!r} incompatível com self_modified_oracle/governance_verdict."
            )
        return self


_ORACLE_DRIVE_RE = re.compile(r"^[A-Za-z]:")


def _validate_oracle_relpath(rel_path: Any) -> str:
    """Valida caminho relativo normalizado para o marcador reservado ``self_modified_oracle``."""
    if not isinstance(rel_path, str) or not rel_path.strip() or "\x00" in rel_path:
        raise ValueError(f"Registro reservado self_modified_oracle com rel_path inválido: {rel_path!r}")
    cleaned = rel_path.strip()
    if (
        cleaned.startswith(("/", "\\"))
        or ":" in cleaned
        or ntpath.isabs(cleaned)
        or _ORACLE_DRIVE_RE.match(cleaned)
    ):
        raise ValueError(
            f"Registro reservado self_modified_oracle exige caminho relativo (sem raiz/drive): {rel_path!r}"
        )
    parts = cleaned.replace("\\", "/").split("/")
    if any(p in ("", ".", "..") for p in parts):
        raise ValueError(
            f"Registro reservado self_modified_oracle com caminho não normalizado ou travessia: {rel_path!r}"
        )
    normalized = posixpath.normpath("/".join(parts))
    if normalized != cleaned or normalized.startswith(".."):
        raise ValueError(
            f"Registro reservado self_modified_oracle com caminho não normalizado: {rel_path!r}"
        )
    return normalized


def validate_and_split_execution_violations(
    raw_violations: Any,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Valida ``violations`` e extrai caminhos ordenados e únicos de ``self_modified_oracle``."""
    if not isinstance(raw_violations, list):
        raise ValueError("violations deve ser uma lista.")

    validated: list[dict[str, Any]] = []
    oracle_paths: list[str] = []
    seen_oracle: set[str] = set()
    for item in raw_violations:
        if not isinstance(item, dict):
            raise ValueError("Cada entrada de violations deve ser um objeto dict.")
        if item.get("code") == "self_modified_oracle":
            rel_path = _validate_oracle_relpath(item.get("rel_path"))
            reason = item.get("reason")
            if not isinstance(reason, str) or not reason.strip():
                raise ValueError(
                    f"Registro reservado self_modified_oracle sem reason válido: {item!r}"
                )
            key = rel_path.casefold()
            if key in seen_oracle:
                raise ValueError(
                    f"Registro reservado self_modified_oracle duplicado (case-insensitive): {rel_path!r}"
                )
            seen_oracle.add(key)
            oracle_paths.append(rel_path)
        validated.append(item)

    if oracle_paths != sorted(oracle_paths):
        raise ValueError("Registros reservados self_modified_oracle devem estar ordenados.")
    return validated, oracle_paths


def classify_interrupted_verdict(
    *,
    termination_state: str,
    timed_out: bool,
    scope_allowed: bool,
    violations: list[dict[str, Any]],
    check_results: list[dict[str, Any]],
    result_state_hash: str,
    error_message: str,
    primary_cleanup_status: str | None = None,
) -> GovernanceVerdict:
    """Reconstrói deterministicamente ``DENY`` vs ``VERIFY`` para execução ``INTERRUPTED`` sem oráculo."""
    if primary_cleanup_status == "failed" or timed_out or termination_state != "termination_confirmed":
        return GovernanceVerdict.VERIFY

    structured_scope = [
        v
        for v in violations
        if v.get("code") in {"scope_violation", "secret_detected"}
        and isinstance(v.get("rel_path"), str)
        and v["rel_path"].strip()
        and isinstance(v.get("reason"), str)
        and v["reason"].strip()
    ]
    if structured_scope and not scope_allowed:
        return GovernanceVerdict.DENY

    if check_results:
        has_valid_failed_check = False
        for chk in check_results:
            in_hash = chk.get("input_snapshot_hash")
            post_hash = chk.get("post_check_snapshot_hash")
            chk_term = chk.get("termination_state")
            chk_cleanup = chk.get("cleanup_status")
            chk_err = chk.get("integrity_error")
            chk_timed_out = chk.get("timed_out")
            chk_exit = chk.get("exit_code")
            chk_passed = chk.get("passed")
            if (
                chk_err is not None
                or chk_timed_out is True
                or not isinstance(in_hash, str)
                or not in_hash
                or not result_state_hash
                or in_hash != result_state_hash
                or post_hash != in_hash
                or chk_term != "termination_confirmed"
                or chk_cleanup != "verified"
            ):
                return GovernanceVerdict.VERIFY
            if chk_passed is False and chk_exit is not None and chk_exit != 0:
                has_valid_failed_check = True
        if has_valid_failed_check:
            return GovernanceVerdict.DENY

    return GovernanceVerdict.VERIFY


class WorkspaceIntegrationRecord(BaseModel):
    """Estado governado da integração de um patch isolado no repositório principal (L3-3)."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(default_factory=lambda: new_id("wsi"))
    execution_id: str = Field(min_length=1)
    project_id: str = Field(min_length=1)
    envelope_id: str = Field(min_length=1)
    status: IntegrationStatus
    patch_hash: str = Field(min_length=1)
    expected_base_commit_sha: str = Field(min_length=1)
    observed_head_sha: str = ""
    target_paths: list[str] = Field(default_factory=list)
    decided_by: str = Field(min_length=1)
    decision_ref: str | None = None
    rationale: str = Field(min_length=1)
    error_message: str = ""
    created_at: str = Field(default_factory=utc_now_iso)
    updated_at: str = Field(default_factory=utc_now_iso)


class WorkspaceIntegrationEvent(BaseModel):
    """Registro append-only de decisão ou transição na integração de workspace."""

    model_config = ConfigDict(extra="forbid")

    seq: int | None = None
    id: str = Field(default_factory=lambda: new_id("wie"))
    integration_id: str = Field(min_length=1)
    execution_id: str = Field(min_length=1)
    action: str = Field(min_length=1)
    from_status: IntegrationStatus | None = None
    to_status: IntegrationStatus
    actor: str = Field(min_length=1)
    decision_ref: str | None = None
    rationale: str = Field(min_length=1)
    observed_head_sha: str = ""
    recorded_at: str = Field(default_factory=utc_now_iso)
    declared_actor: str | None = None
    authenticated_principal: str | None = None
    auth_mechanism: str | None = None
    human_confirmation_evidence: str | None = None


class EvolutionSnapshot(BaseModel):
    """Snapshot imutável e versionado do estado de governança e execução do projeto (Etapa 4B)."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(default_factory=lambda: new_id("evs"))
    project_id: str = Field(min_length=1)
    version: int = Field(ge=1)
    label: str = ""
    notes: str = ""
    actor: str = Field(min_length=1)
    captured_at: str = Field(default_factory=utc_now_iso)
    snapshot_hash: str = ""
    metrics: dict[str, int] = Field(default_factory=dict)
    state: dict[str, list[dict[str, Any]]] = Field(default_factory=dict)

    def canonical_payload(self) -> dict[str, Any]:
        return {
            "project_id": self.project_id,
            "version": self.version,
            "label": self.label,
            "notes": self.notes,
            "metrics": self.metrics,
            "state": self.state,
        }

    def compute_snapshot_hash(self) -> str:
        return compute_content_hash(self.canonical_payload())

    def verify_integrity(self) -> bool:
        if not self.snapshot_hash:
            return False
        return self.snapshot_hash == self.compute_snapshot_hash()


class EvolutionComparison(BaseModel):
    """Comparação determinística e semântica entre dois snapshots de um mesmo projeto."""

    model_config = ConfigDict(extra="forbid")

    project_id: str
    from_snapshot_id: str
    to_snapshot_id: str
    from_version: int
    to_version: int
    summary_deltas: dict[str, int] = Field(default_factory=dict)
    uncomparable_metric_keys: list[str] = Field(default_factory=list)
    dimensions: dict[str, dict[str, list[Any]]] = Field(default_factory=dict)
    improvements: list[str] = Field(default_factory=list)
    regressions: list[str] = Field(default_factory=list)


class OperationalSignal(BaseModel):
    """Sinal operacional determinístico derivado dos ledgers do projeto (Etapa 4C)."""

    model_config = ConfigDict(extra="forbid")

    signal_id: str = Field(min_length=1)
    signal_code: str = Field(min_length=1)
    category: SignalCategory
    severity: SignalSeverity
    title: str = Field(min_length=1)
    explanation: str = Field(min_length=1)
    frequency: int = Field(ge=0)
    recurrence: int = Field(ge=0)
    impact: str = Field(min_length=1)
    confidence: SignalConfidence
    related_ids: list[str] = Field(default_factory=list)


class OperationalRecommendation(BaseModel):
    """Recomendação governada não-executável vinculada a um sinal operacional."""

    model_config = ConfigDict(extra="forbid")

    recommendation_key: str = Field(min_length=1)
    signal_id: str = Field(min_length=1)
    signal_code: str = Field(min_length=1)
    action_kind: RecommendationActionKind
    proposed_title: str = Field(min_length=1)
    proposed_objective: str = Field(min_length=1)
    proposed_steps: list[dict[str, Any]] = Field(default_factory=list)
    target_area: str = Field(min_length=1)
    related_ids: list[str] = Field(default_factory=list)
    current_decision: RecommendationDecisionType | None = None
    decided_by: str | None = None
    decision_rationale: str | None = None
    created_plan_id: str | None = None
    decided_at: str | None = None


class RecommendationDecisionRecord(BaseModel):
    """Registro append-only de decisão humana sobre recomendação operacional (Etapa 4C)."""

    model_config = ConfigDict(extra="forbid")

    seq: int | None = None
    id: str = Field(default_factory=lambda: new_id("ord"))
    project_id: str = Field(min_length=1)
    recommendation_key: str = Field(min_length=1)
    action_kind: RecommendationActionKind
    decision: RecommendationDecisionType
    actor: str = Field(min_length=1)
    rationale: str = Field(min_length=1)
    modifications: dict[str, Any] = Field(default_factory=dict)
    created_plan_id: str | None = None
    related_ids: list[str] = Field(default_factory=list)
    recorded_at: str = Field(default_factory=utc_now_iso)


class ProjectSignalsReport(BaseModel):
    """Relatório determinístico de cobertura, sinais e recomendações governadas do projeto."""

    model_config = ConfigDict(extra="forbid")

    project_id: str = Field(min_length=1)
    coverage: dict[str, int] = Field(default_factory=dict)
    signals: list[OperationalSignal] = Field(default_factory=list)
    recommendations: list[OperationalRecommendation] = Field(default_factory=list)
    decision_history: list[RecommendationDecisionRecord] = Field(default_factory=list)


def _require_non_empty_str(value: Any, field_name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field_name} deve ser uma string não vazia.")
    return value


def _require_non_negative_int(value: Any, field_name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{field_name} deve ser um inteiro >= 0 (bool não é permitido).")
    return value


class ExternalContextCandidate(BaseModel):
    """Candidato externo estruturado e não confiável para entrada no ContextCompiler (AUD-004)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    candidate_id: str
    entity_type: ExternalCandidateType
    locator: str
    origin: str
    content: str
    estimated_tokens: int
    content_hash: str
    untrusted: Literal[True] = True
    commit_sha: str | None = None
    file_hash: str | None = None
    validity_state: ValidityState = ValidityState.UNKNOWN
    relevance_signals: tuple[str, ...] = ()

    @field_validator("untrusted", mode="before")
    @classmethod
    def _validate_untrusted(cls, v: Any) -> Literal[True]:
        if v is not True:
            raise ValueError("ExternalContextCandidate exige untrusted=True.")
        return True

    @field_validator("estimated_tokens", mode="before")
    @classmethod
    def _validate_estimated_tokens(cls, v: Any) -> int:
        return _require_non_negative_int(v, "estimated_tokens")

    @field_validator("candidate_id", "locator", "origin", "content", "content_hash", mode="before")
    @classmethod
    def _validate_required_non_empty(cls, v: Any, info: Any) -> str:
        return _require_non_empty_str(v, info.field_name)

    @field_validator("commit_sha", "file_hash", mode="before")
    @classmethod
    def _validate_optional_non_empty(cls, v: Any, info: Any) -> str | None:
        if v is None:
            return None
        return _require_non_empty_str(v, info.field_name)

    @field_validator("relevance_signals", mode="before")
    @classmethod
    def _validate_relevance_signals(cls, v: Any) -> tuple[str, ...]:
        if isinstance(v, (str, bytes)) or not isinstance(v, (tuple, list)):
            raise ValueError("relevance_signals deve ser uma tupla ou lista de strings não vazias.")
        return tuple(_require_non_empty_str(item, "relevance_signals[]") for item in v)

    @model_validator(mode="after")
    def _validate_content_hash_integrity(self) -> ExternalContextCandidate:
        expected = compute_content_hash(self.content)
        if self.content_hash != expected:
            raise ValueError("content_hash deve corresponder a compute_content_hash(content).")
        return self

    def fingerprint_payload(self) -> dict[str, Any]:
        """Retorna representação determinística para assinatura em compilation_fingerprint."""
        return {
            "candidate_id": self.candidate_id,
            "entity_type": self.entity_type.value,
            "locator": self.locator,
            "origin": self.origin,
            "content_hash": self.content_hash,
            "file_hash": self.file_hash,
            "commit_sha": self.commit_sha,
            "validity_state": self.validity_state.value,
            "estimated_tokens": self.estimated_tokens,
            "untrusted": self.untrusted,
            "relevance_signals": list(self.relevance_signals),
        }


class RecoverablePointer(BaseModel):
    """Ponteiro compacto de item omitido para recuperação governada sob demanda (AUD-004)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    entity_type: str
    entity_id: str
    locator: str
    reason_code: str
    estimated_tokens: int
    retrieval_ref: str
    validity_state: ValidityState = ValidityState.UNKNOWN
    expected_content_hash: str | None = None
    expected_file_hash: str | None = None
    expected_commit_sha: str | None = None

    @field_validator("estimated_tokens", mode="before")
    @classmethod
    def _validate_estimated_tokens(cls, v: Any) -> int:
        return _require_non_negative_int(v, "estimated_tokens")

    @field_validator(
        "entity_type", "entity_id", "locator", "reason_code", "retrieval_ref", mode="before"
    )
    @classmethod
    def _validate_required_non_empty(cls, v: Any, info: Any) -> str:
        return _require_non_empty_str(v, info.field_name)

    @field_validator(
        "expected_content_hash", "expected_file_hash", "expected_commit_sha", mode="before"
    )
    @classmethod
    def _validate_optional_non_empty(cls, v: Any, info: Any) -> str | None:
        if v is None:
            return None
        val = _require_non_empty_str(v, info.field_name)
        if info.field_name in ("expected_content_hash", "expected_file_hash") and not val.startswith(
            "sha256:"
        ):
            raise ValueError(f"{info.field_name} deve iniciar com 'sha256:'.")
        return val

    def to_dict(self) -> dict[str, Any]:
        """Retorna representação determinística serializável do ponteiro recuperável."""
        data: dict[str, Any] = {
            "entity_type": self.entity_type,
            "entity_id": self.entity_id,
            "locator": self.locator,
            "reason_code": self.reason_code,
            "estimated_tokens": self.estimated_tokens,
            "retrieval_ref": self.retrieval_ref,
            "validity_state": self.validity_state.value,
        }
        if self.expected_content_hash is not None:
            data["expected_content_hash"] = self.expected_content_hash
        if self.expected_file_hash is not None:
            data["expected_file_hash"] = self.expected_file_hash
        if self.expected_commit_sha is not None:
            data["expected_commit_sha"] = self.expected_commit_sha
        return data


def compute_institutional_pointer_hash(entity_type: str, entity: Any) -> str:
    """Calcula hash canônico determinístico de entidade institucional para validação de ponteiro."""
    if entity_type == "context_item":
        payload: dict[str, Any] = {
            "entity_type": "context_item",
            "id": entity.id,
            "project_id": entity.project_id,
            "title": entity.title,
            "payload": entity.payload,
            "content_hash": entity.content_hash,
            "lifecycle_state": entity.lifecycle_state.value,
            "verification_state": entity.verification_state.value,
            "version": entity.version,
        }
    elif entity_type == "decision":
        payload = {
            "entity_type": "decision",
            "id": entity.id,
            "project_id": entity.project_id,
            "statement": entity.statement,
            "rationale": entity.rationale,
            "scope": list(entity.scope),
            "lifecycle_state": entity.lifecycle_state.value,
            "verification_state": entity.verification_state.value,
            "approved_at": entity.approved_at,
        }
    elif entity_type == "skill":
        payload = {
            "entity_type": "skill",
            "id": entity.id,
            "name": entity.name,
            "description": entity.description,
            "body_markdown": entity.body_markdown,
            "review_state": entity.review_state.value,
            "commit_sha": entity.commit_sha,
            "reviewed_at": entity.reviewed_at,
        }
    else:
        raise ValueError(f"entity_type institucional não suportado: {entity_type!r}")
    return compute_content_hash(payload)


class FailureDeltaRecord(BaseModel):
    """Diagnóstico estruturado, imutável e determinístico de falha por tentativa (Fatia 4.3b)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: Literal["1.0"] = "1.0"
    attempt_id: str
    mission_id: str
    envelope_id: str
    package_id: str | None = None
    compilation_fingerprint: str | None = None
    base_commit_sha: str | None = None
    failure_class: FailureClass
    failure_code: str | None = None
    evidence_refs: tuple[str, ...] = ()
    observed_signals: tuple[str, ...] = ()
    recommended_pointer_ids: tuple[str, ...] = ()
    recommended_action: RecommendedContextAction
    provenance: str
    created_at: str

    @field_validator("attempt_id", "mission_id", "envelope_id", "provenance", "created_at", mode="before")
    @classmethod
    def _validate_required_non_empty(cls, v: Any, info: Any) -> str:
        cleaned = _require_non_empty_str(v, info.field_name)
        if info.field_name in {"attempt_id", "mission_id", "envelope_id"} and (
            "\r" in cleaned or "\n" in cleaned
        ):
            raise ValueError(f"{info.field_name} não pode conter quebras de linha.")
        return cleaned

    @field_validator(
        "package_id", "compilation_fingerprint", "base_commit_sha", "failure_code", mode="before"
    )
    @classmethod
    def _validate_optional_non_empty(cls, v: Any, info: Any) -> str | None:
        if v is None:
            return None
        cleaned = _require_non_empty_str(v, info.field_name)
        if info.field_name in {"package_id", "compilation_fingerprint", "base_commit_sha"} and (
            "\r" in cleaned or "\n" in cleaned
        ):
            raise ValueError(f"{info.field_name} não pode conter quebras de linha.")
        return cleaned

    @field_validator(
        "evidence_refs", "observed_signals", "recommended_pointer_ids", mode="before"
    )
    @classmethod
    def _validate_str_tuple(cls, v: Any, info: Any) -> tuple[str, ...]:
        if isinstance(v, (str, bytes)) or not isinstance(v, (tuple, list)):
            raise ValueError(f"{info.field_name} deve ser tupla ou lista de strings não vazias.")
        return tuple(_require_non_empty_str(item, f"{info.field_name}[]") for item in v)

    def to_dict(self) -> dict[str, Any]:
        """Retorna representação determinística serializável do delta de falha."""
        return {
            "schema_version": self.schema_version,
            "attempt_id": self.attempt_id,
            "mission_id": self.mission_id,
            "envelope_id": self.envelope_id,
            "package_id": self.package_id,
            "compilation_fingerprint": self.compilation_fingerprint,
            "base_commit_sha": self.base_commit_sha,
            "failure_class": self.failure_class.value,
            "failure_code": self.failure_code,
            "evidence_refs": list(self.evidence_refs),
            "observed_signals": list(self.observed_signals),
            "recommended_pointer_ids": list(self.recommended_pointer_ids),
            "recommended_action": self.recommended_action.value,
            "provenance": self.provenance,
            "created_at": self.created_at,
        }
