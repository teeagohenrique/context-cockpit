"""Modelos Pydantic da API local do Cockpit de Contexto."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

import cockpit.services  # noqa: F401  # preserve services->ingestion init order
from cockpit.domain.enums import (
    ContextItemType,
    ContextSufficiency,
    LifecycleState,
    OutcomeResult,
    ResourceAuthorizationState,
    RouteType,
    SelectionDecision,
    VerificationState,
)
from cockpit.domain.models import SkillResourceRevocation
from cockpit.ingestion.skill_resources import (
    MAX_RESOURCE_BYTES,
    MAX_SELECTED_RESOURCES_PER_SKILL,
    InvalidResourcePathError,
    validate_resource_path,
)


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
