"""Contratos neutros do Gateway de agentes externos (modo ``proposal_only``)."""

from __future__ import annotations

import re
from enum import StrEnum
from pathlib import Path
from typing import Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field, field_validator

from cockpit.domain.security import compute_content_hash

_MODEL_RE = re.compile(r"^[A-Za-z0-9._:/@#\-]+$")


class AgentProposalStatus(StrEnum):
    PROPOSAL_READY = "proposal_ready"
    AGENT_FAILED = "agent_failed"
    TIMED_OUT = "timed_out"
    CANCELLED = "cancelled"
    INVALID_OUTPUT = "invalid_output"
    TERMINATION_UNCONFIRMED = "termination_unconfirmed"
    SECRET_BLOCKED = "secret_blocked"
    PROJECT_MUTATION_DETECTED = "project_mutation_detected"


class AgentProposalRequest(BaseModel):
    """Contrato de entrada imutável para solicitação de proposta a agente externo."""

    model_config = ConfigDict(extra="forbid")

    project_id: str = Field(min_length=1)
    mission_id: str | None = None
    envelope_id: str | None = None
    compiled_context: str = Field(min_length=1)
    objective: str = Field(min_length=1)
    allowed_write_paths: list[str] = Field(default_factory=list)
    forbidden_paths: list[str] = Field(default_factory=list)
    decision_refs: list[str] = Field(default_factory=list)
    memory_refs: list[str] = Field(default_factory=list)
    model: str = Field(min_length=1)
    provider: str = ""
    endpoint: str = ""
    purpose: str = "code_proposal"
    operation: str = "propose"
    authorization_ref: str = ""
    expected_package_hash: str = ""
    egress_mode: Literal["local_only", "cloud_allowlisted"] | None = None
    timeout_seconds: int = Field(default=60, ge=1, le=300)
    max_output_bytes: int = Field(default=262_144, ge=1024, le=4_194_304)
    repo_root: Path | None = None

    @field_validator("project_id", "compiled_context", "objective")
    @classmethod
    def _reject_blank_or_nul(cls, value: str) -> str:
        if "\x00" in value or not value.strip():
            raise ValueError("Campo obrigatório não pode ser vazio nem conter NUL.")
        return value

    @field_validator("model")
    @classmethod
    def _validate_model(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned or cleaned.startswith("-") or not _MODEL_RE.fullmatch(cleaned):
            raise ValueError(
                "model inválido: deve corresponder a ^[A-Za-z0-9._:/@#\\-]+$ sem prefixo '-'."
            )
        return cleaned


class AgentProposalResult(BaseModel):
    """Contrato de saída não-executável retornado pelo adaptador externo."""

    model_config = ConfigDict(extra="forbid")

    execution_kind: Literal["proposal_only"] = "proposal_only"
    mission_completed: Literal[False] = False
    patch_integrated: Literal[False] = False
    observable_repo_integrity_verified: bool

    status: AgentProposalStatus
    termination_state: Literal[
        "termination_confirmed", "termination_unconfirmed", "not_started"
    ]
    exit_code: int | None = None

    proposal_kind: Literal["draft_plan", "patch_proposal", "none"] = "none"
    proposed_plan: dict[str, Any] | None = None
    proposed_patch_summary: str | None = None
    proposed_files: list[str] = Field(default_factory=list)

    sanitized_stdout: str = ""
    sanitized_stderr: str = ""
    output_truncated: bool = False
    cleanup_verified: bool = True
    cleanup_error: str = ""

    adapter_name: str
    cli_version: str = ""
    model: str
    request_hash: str
    output_hash: str = ""
    started_at: str
    finished_at: str

    tokens_in: int | None = None
    tokens_out: int | None = None
    tokens_reasoning: int | None = None
    tokens_cache_read: int | None = None
    tokens_cache_write: int | None = None
    tokens_source: Literal["PROVIDER_REPORTED", "ESTIMATED", "MANUAL", "UNAVAILABLE"] = "UNAVAILABLE"
    cost_usd: float | None = None
    cost_source: Literal["PROVIDER_REPORTED", "ESTIMATED", "MANUAL", "UNAVAILABLE"] = "UNAVAILABLE"
    ndjson_step_count: int = 0
    stop_reason: str | None = None


def compute_proposal_request_hash(request: AgentProposalRequest) -> str:
    """Calcula o hash canônico de ``AgentProposalRequest`` (incluindo ``repo_root``)."""
    return compute_content_hash(request.model_dump(mode="json"))


class ExternalAgentAdapter(Protocol):
    """Protocolo desacoplado e reutilizável para adaptadores de agentes externos."""

    adapter_name: str

    def generate_proposal(self, request: AgentProposalRequest) -> AgentProposalResult: ...


__all__ = [
    "AgentProposalRequest",
    "AgentProposalResult",
    "AgentProposalStatus",
    "ExternalAgentAdapter",
    "compute_proposal_request_hash",
]
