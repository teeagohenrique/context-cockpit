"""Entidades Pydantic v2 do domínio e envelopes de retorno estruturados."""

from __future__ import annotations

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
    EvidenceRelationType,
    EvidenceSourceType,
    IncludedLevel,
    LifecycleState,
    OutcomeResult,
    PackageStatus,
    PrecisionType,
    ReasonCode,
    ResourceAuthorizationState,
    RouteType,
    SelectionDecision,
    ServiceStatus,
    StageStatus,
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

    entity_type: Literal["context_item", "decision", "skill"]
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
