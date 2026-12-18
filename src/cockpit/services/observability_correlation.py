"""Persistência e invariantes de correlação de observabilidade (Etapa 6.4A)."""

from __future__ import annotations

import math
import sqlite3
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, model_validator

from cockpit.domain.models import MissionExecutionRecord, new_id, utc_now_iso
from cockpit.repositories.database import Database


class ObservabilityCorrelationError(ValueError):
    """Erro base de validação/integridade na camada de observabilidade (Etapa 6.4A)."""


class AttemptOutcomeStatus(StrEnum):
    BLOCKED_PRE_EGRESS = "BLOCKED_PRE_EGRESS"
    EGRESS_DENIED = "EGRESS_DENIED"
    ADAPTER_ERROR = "ADAPTER_ERROR"
    INVALID_OUTPUT = "INVALID_OUTPUT"
    PROPOSAL_INVALID = "PROPOSAL_INVALID"
    PROPOSAL_VALID = "PROPOSAL_VALID"


class DurationSource(StrEnum):
    MEASURED = "MEASURED"
    UNAVAILABLE = "UNAVAILABLE"


class MetricSource(StrEnum):
    PROVIDER_REPORTED = "PROVIDER_REPORTED"
    ESTIMATED = "ESTIMATED"
    MANUAL = "MANUAL"
    UNAVAILABLE = "UNAVAILABLE"


class SkillUsageSource(StrEnum):
    EXPLICIT_REQUEST = "EXPLICIT_REQUEST"
    PACKAGE_RESOLVED = "PACKAGE_RESOLVED"


class ExecutionCorrelationClass(StrEnum):
    CORRELATED = "CORRELATED"
    UNCORRELATED_DIRECT = "UNCORRELATED_DIRECT"
    LEGACY_PRE_020 = "LEGACY_PRE_020"


def classify_execution_correlation(record: MissionExecutionRecord) -> ExecutionCorrelationClass:
    """Classifica um registro de ``mission_executions`` segundo a Etapa 6.4A."""
    if record.proposal_attempt_id is not None:
        return ExecutionCorrelationClass.CORRELATED
    if record.trace_id is not None:
        return ExecutionCorrelationClass.UNCORRELATED_DIRECT
    return ExecutionCorrelationClass.LEGACY_PRE_020


class ProposalAttemptRecord(BaseModel):
    """Registro append-only de uma tentativa de proposta (Etapa 6.4A)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    attempt_id: str = Field(default_factory=lambda: new_id("prp"))
    trace_id: str
    project_id: str
    goal_id: str | None = None
    mission_id: str
    envelope_id: str
    attempt_number: int | None = None
    policy_egress_decision_id: str | None = None
    sealed_egress_decision_id: str | None = None
    authorization_ref: str | None = None
    egress_mode: str | None = None
    adapter_name: str | None = None
    provider: str | None = None
    model: str | None = None
    outcome_status: AttemptOutcomeStatus
    proposal_valid: bool | None = None
    governance_action: str | None = None
    exit_code: int | None = None
    termination_state: str | None = None
    stop_reason: str | None = None
    error_code: str | None = None
    sanitized_error: str | None = None
    started_at: str = Field(default_factory=utc_now_iso)
    finished_at: str = Field(default_factory=utc_now_iso)
    duration_ms: int | None = None
    duration_source: DurationSource = DurationSource.UNAVAILABLE
    tokens_in: int | None = None
    tokens_out: int | None = None
    tokens_reasoning: int | None = None
    tokens_cache_read: int | None = None
    tokens_cache_write: int | None = None
    tokens_source: MetricSource = MetricSource.UNAVAILABLE
    cost_usd: float | None = None
    cost_source: MetricSource = MetricSource.UNAVAILABLE
    ndjson_step_count: int = 0

    @model_validator(mode="after")
    def _validate_invariants(self) -> ProposalAttemptRecord:
        for required_name, val in (
            ("attempt_id", self.attempt_id),
            ("trace_id", self.trace_id),
            ("project_id", self.project_id),
            ("mission_id", self.mission_id),
            ("envelope_id", self.envelope_id),
        ):
            if not isinstance(val, str) or not val.strip() or "\x00" in val:
                raise ValueError(f"{required_name} obrigatório e não pode ser vazio.")

        if self.sealed_egress_decision_id is not None and self.policy_egress_decision_id is None:
            raise ValueError(
                "sealed_egress_decision_id exige policy_egress_decision_id preenchido."
            )
        if (
            self.policy_egress_decision_id is not None
            and self.sealed_egress_decision_id is not None
            and self.policy_egress_decision_id == self.sealed_egress_decision_id
        ):
            raise ValueError(
                "policy_egress_decision_id e sealed_egress_decision_id não podem ser iguais."
            )

        if self.outcome_status == AttemptOutcomeStatus.PROPOSAL_VALID and self.proposal_valid is not True:
            raise ValueError("PROPOSAL_VALID exige proposal_valid=True.")
        if (
            self.outcome_status == AttemptOutcomeStatus.PROPOSAL_INVALID
            and self.proposal_valid is not False
        ):
            raise ValueError("PROPOSAL_INVALID exige proposal_valid=False.")
        if self.outcome_status not in {
            AttemptOutcomeStatus.PROPOSAL_VALID,
            AttemptOutcomeStatus.PROPOSAL_INVALID,
        } and self.proposal_valid is not None:
            raise ValueError("Estados terminais não-proposta exigem proposal_valid=None.")

        if self.duration_source == DurationSource.MEASURED:
            if self.duration_ms is None or self.duration_ms < 0:
                raise ValueError("duration_source=MEASURED exige duration_ms >= 0.")
        elif self.duration_ms is not None:
            raise ValueError("duration_source=UNAVAILABLE exige duration_ms=None.")

        token_vals = (
            self.tokens_in,
            self.tokens_out,
            self.tokens_reasoning,
            self.tokens_cache_read,
            self.tokens_cache_write,
        )
        for tval in token_vals:
            if tval is not None and tval < 0:
                raise ValueError("Contagens de tokens devem ser inteiros não negativos.")
        if self.tokens_source == MetricSource.UNAVAILABLE and any(v is not None for v in token_vals):
            raise ValueError("tokens_source=UNAVAILABLE exige todas as colunas de tokens como None.")

        if self.cost_usd is not None and (not math.isfinite(self.cost_usd) or self.cost_usd < 0):
            raise ValueError("cost_usd deve ser finito e >= 0.")
        if self.cost_source == MetricSource.UNAVAILABLE and self.cost_usd is not None:
            raise ValueError("cost_source=UNAVAILABLE exige cost_usd=None.")

        if self.ndjson_step_count < 0:
            raise ValueError("ndjson_step_count deve ser >= 0.")
        return self


class RunSkillUsageRecord(BaseModel):
    """Registro append-only de associação comprovada de versão de skill (Etapa 6.4A)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str = Field(default_factory=lambda: new_id("rsu"))
    trace_id: str
    envelope_id: str
    attempt_id: str | None = None
    execution_id: str | None = None
    skill_id: str
    skill_name: str
    skill_commit_sha: str
    skill_content_hash: str
    usage_source: SkillUsageSource
    recorded_at: str = Field(default_factory=utc_now_iso)

    @model_validator(mode="after")
    def _validate_links(self) -> RunSkillUsageRecord:
        if not (self.attempt_id or "").strip() and not (self.execution_id or "").strip():
            raise ValueError("Pelo menos um entre attempt_id e execution_id deve ser informado.")
        for fname, val in (
            ("id", self.id),
            ("trace_id", self.trace_id),
            ("envelope_id", self.envelope_id),
            ("skill_id", self.skill_id),
            ("skill_name", self.skill_name),
            ("skill_commit_sha", self.skill_commit_sha),
            ("skill_content_hash", self.skill_content_hash),
        ):
            if not isinstance(val, str) or not val.strip() or "\x00" in val:
                raise ValueError(f"{fname} obrigatório e não pode ser vazio.")
        return self


def _validate_egress_decision_ref(
    conn: sqlite3.Connection,
    *,
    decision_id: str,
    attempt_id: str,
    envelope_id: str,
    gate_label: str,
) -> None:
    row = conn.execute(
        """
        SELECT decision_id, envelope_id, execution_ref
        FROM egress_decisions
        WHERE decision_id = ?;
        """,
        (decision_id,),
    ).fetchone()
    if row is None:
        raise ObservabilityCorrelationError(
            f"{gate_label} inexistente em egress_decisions: {decision_id!r}"
        )
    if row["execution_ref"] != attempt_id or row["envelope_id"] != envelope_id:
        raise ObservabilityCorrelationError(
            f"{gate_label} {decision_id!r} diverge de attempt_id={attempt_id!r} "
            f"ou envelope_id={envelope_id!r}."
        )


def record_proposal_attempt(db: Database, attempt: ProposalAttemptRecord) -> ProposalAttemptRecord:
    """Persiste ``ProposalAttemptRecord`` alocando ``attempt_number`` atomicamente."""
    with db.immediate_transaction() as conn:
        if attempt.policy_egress_decision_id is not None:
            _validate_egress_decision_ref(
                conn,
                decision_id=attempt.policy_egress_decision_id,
                attempt_id=attempt.attempt_id,
                envelope_id=attempt.envelope_id,
                gate_label="policy_egress_decision_id",
            )
        if attempt.sealed_egress_decision_id is not None:
            _validate_egress_decision_ref(
                conn,
                decision_id=attempt.sealed_egress_decision_id,
                attempt_id=attempt.attempt_id,
                envelope_id=attempt.envelope_id,
                gate_label="sealed_egress_decision_id",
            )

        next_num = int(
            conn.execute(
                """
                SELECT COALESCE(MAX(attempt_number), 0) + 1
                FROM proposal_attempts
                WHERE envelope_id = ? AND trace_id = ?;
                """,
                (attempt.envelope_id, attempt.trace_id),
            ).fetchone()[0]
        )
        proposal_valid_sql = (
            1 if attempt.proposal_valid is True else (0 if attempt.proposal_valid is False else None)
        )
        conn.execute(
            """
            INSERT INTO proposal_attempts (
                attempt_id, trace_id, project_id, goal_id, mission_id, envelope_id,
                attempt_number, policy_egress_decision_id, sealed_egress_decision_id,
                authorization_ref, egress_mode, adapter_name, provider, model,
                outcome_status, proposal_valid, governance_action, exit_code,
                termination_state, stop_reason, error_code, sanitized_error,
                started_at, finished_at, duration_ms, duration_source,
                tokens_in, tokens_out, tokens_reasoning, tokens_cache_read,
                tokens_cache_write, tokens_source, cost_usd, cost_source, ndjson_step_count
            ) VALUES (
                ?, ?, ?, ?, ?, ?,
                ?, ?, ?,
                ?, ?, ?, ?, ?,
                ?, ?, ?, ?,
                ?, ?, ?, ?,
                ?, ?, ?, ?,
                ?, ?, ?, ?,
                ?, ?, ?, ?, ?
            );
            """,
            (
                attempt.attempt_id,
                attempt.trace_id,
                attempt.project_id,
                attempt.goal_id,
                attempt.mission_id,
                attempt.envelope_id,
                next_num,
                attempt.policy_egress_decision_id,
                attempt.sealed_egress_decision_id,
                attempt.authorization_ref,
                attempt.egress_mode,
                attempt.adapter_name,
                attempt.provider,
                attempt.model,
                attempt.outcome_status.value,
                proposal_valid_sql,
                attempt.governance_action,
                attempt.exit_code,
                attempt.termination_state,
                attempt.stop_reason,
                attempt.error_code,
                attempt.sanitized_error,
                attempt.started_at,
                attempt.finished_at,
                attempt.duration_ms,
                attempt.duration_source.value,
                attempt.tokens_in,
                attempt.tokens_out,
                attempt.tokens_reasoning,
                attempt.tokens_cache_read,
                attempt.tokens_cache_write,
                attempt.tokens_source.value,
                attempt.cost_usd,
                attempt.cost_source.value,
                attempt.ndjson_step_count,
            ),
        )
    return attempt.model_copy(update={"attempt_number": next_num})


def record_run_skill_usage(db: Database, usage: RunSkillUsageRecord) -> RunSkillUsageRecord:
    """Persiste associação comprovada de versão de skill a uma tentativa e/ou execução."""
    with db.immediate_transaction() as conn:
        skill_row = conn.execute(
            "SELECT id FROM skills WHERE id = ?;",
            (usage.skill_id,),
        ).fetchone()
        if skill_row is None:
            raise ObservabilityCorrelationError(f"Skill inexistente: {usage.skill_id!r}")

        if usage.attempt_id is not None:
            att = conn.execute(
                """
                SELECT envelope_id, trace_id FROM proposal_attempts
                WHERE attempt_id = ?;
                """,
                (usage.attempt_id,),
            ).fetchone()
            if att is None:
                raise ObservabilityCorrelationError(
                    f"attempt_id inexistente em proposal_attempts: {usage.attempt_id!r}"
                )
            if att["envelope_id"] != usage.envelope_id or att["trace_id"] != usage.trace_id:
                raise ObservabilityCorrelationError(
                    "attempt_id diverge de envelope_id ou trace_id informado."
                )

        if usage.execution_id is not None:
            exe = conn.execute(
                """
                SELECT envelope_id, trace_id, proposal_attempt_id
                FROM mission_executions
                WHERE id = ?;
                """,
                (usage.execution_id,),
            ).fetchone()
            if exe is None:
                raise ObservabilityCorrelationError(
                    f"execution_id inexistente em mission_executions: {usage.execution_id!r}"
                )
            if exe["envelope_id"] != usage.envelope_id or exe["trace_id"] != usage.trace_id:
                raise ObservabilityCorrelationError(
                    "execution_id diverge de envelope_id ou trace_id informado."
                )
            if usage.attempt_id is not None and exe["proposal_attempt_id"] != usage.attempt_id:
                raise ObservabilityCorrelationError(
                    "execution_id não está vinculado ao attempt_id informado."
                )

        conn.execute(
            """
            INSERT INTO run_skill_usages (
                id, trace_id, envelope_id, attempt_id, execution_id,
                skill_id, skill_name, skill_commit_sha, skill_content_hash,
                usage_source, recorded_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
            """,
            (
                usage.id,
                usage.trace_id,
                usage.envelope_id,
                usage.attempt_id,
                usage.execution_id,
                usage.skill_id,
                usage.skill_name,
                usage.skill_commit_sha,
                usage.skill_content_hash,
                usage.usage_source.value,
                usage.recorded_at,
            ),
        )
    return usage
