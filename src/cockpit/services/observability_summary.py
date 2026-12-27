"""Calculador puro de indicadores de observabilidade (Etapa 6.4D)."""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Sequence

from pydantic import BaseModel, ConfigDict, Field

from cockpit.domain.enums import IntegrationStatus, MissionEnvelopeStatus
from cockpit.domain.models import MissionExecutionRecord, WorkspaceIntegrationRecord
from cockpit.services.egress_governance import EgressDecision
from cockpit.services.observability_correlation import (
    AttemptOutcomeStatus,
    DurationSource,
    ExecutionCorrelationClass,
    MetricSource,
    ProposalAttemptRecord,
    RunSkillUsageRecord,
    SkillUsageSource,
    classify_execution_correlation,
)


class SkillUsageSummaryItem(BaseModel):
    """Agregação versionada de uso de skill a partir de ``run_skill_usages``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    skill_id: str
    skill_name: str
    skill_commit_sha: str
    skill_content_hash: str
    usage_source: SkillUsageSource
    count: int


class ObservabilitySummary(BaseModel):
    """Resumo determinístico de observabilidade operacional (sem I/O)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    project_id: str

    # Propostas
    attempts_total: int = 0
    attempts_attempt_1_total: int = 0
    attempts_attempt_1_eligible: int = 0
    attempts_attempt_1_valid: int = 0
    attempts_attempt_1_policy_blocked: int = 0
    proposal_first_pass_rate: float | None = None

    # Execuções (consolidadas + por linhagem)
    exec_completed_total: int = 0
    exec_interrupted_total: int = 0
    exec_dispatched_total: int = 0
    execution_success_rate: float | None = None
    exec_correlated_count: int = 0
    exec_uncorrelated_direct_count: int = 0
    exec_legacy_pre_020_count: int = 0
    execution_success_rate_correlated: float | None = None
    execution_success_rate_uncorrelated_direct: float | None = None
    execution_success_rate_legacy_pre_020: float | None = None

    # Integrações
    int_applied_total: int = 0
    int_rejected_total: int = 0
    int_apply_failed_total: int = 0
    int_drift_blocked_total: int = 0
    int_outcome_unknown_total: int = 0
    int_applying_total: int = 0
    int_held_total: int = 0
    integration_success_rate: float | None = None
    integration_human_rejection_rate: float | None = None

    # Latência
    latency_measured_count: int = 0
    latency_unavailable_count: int = 0
    latency_p50_ms: int | None = None
    latency_p95_ms: int | None = None
    latency_avg_ms: float | None = None

    # Egresso 6.3
    egress_allowed_count: int = 0
    egress_denied_count: int = 0
    blocked_pre_egress_count: int = 0
    egress_orphan_post_egress_count: int = 0

    # Telemetria NDJSON (4 categorias distintas)
    ndjson_no_external_call_count: int = 0
    ndjson_adapter_error_count: int = 0
    ndjson_invalid_or_multistep_count: int = 0
    ndjson_clean_exec_reported_count: int = 0
    ndjson_clean_exec_unavailable_count: int = 0

    # Tokens e custo (PROVIDER_REPORTED apenas)
    tokens_in_total: int | None = None
    tokens_out_total: int | None = None
    tokens_reasoning_total: int | None = None
    tokens_cache_read_total: int | None = None
    tokens_cache_write_total: int | None = None
    tokens_in_reported_count: int = 0
    tokens_out_reported_count: int = 0
    tokens_reasoning_reported_count: int = 0
    tokens_cache_read_reported_count: int = 0
    tokens_cache_write_reported_count: int = 0
    tokens_in_avg: float | None = None
    tokens_out_avg: float | None = None
    tokens_reasoning_avg: float | None = None
    tokens_cache_read_avg: float | None = None
    tokens_cache_write_avg: float | None = None
    tokens_reported_count: int = 0
    tokens_unavailable_count: int = 0
    cost_usd_total: float | None = None
    cost_reported_count: int = 0
    cost_unavailable_count: int = 0

    # Skills
    skill_usage_count: int = 0
    skill_usages: list[SkillUsageSummaryItem] = Field(default_factory=list)


def _safe_rate(numerator: int, denominator: int) -> float | None:
    if denominator <= 0:
        return None
    return numerator / denominator


def _nearest_rank(sorted_vals: list[int], percentile: float) -> int:
    idx = math.ceil(percentile * len(sorted_vals)) - 1
    return sorted_vals[max(0, idx)]


def _sum_optional_ints(values: Sequence[int | None]) -> int | None:
    present = [v for v in values if v is not None]
    if not present:
        return None
    return sum(present)


def _subfield_stats(values: Sequence[int | None]) -> tuple[int, int | None, float | None]:
    present = [v for v in values if v is not None]
    if not present:
        return 0, None, None
    total = sum(present)
    count = len(present)
    return count, total, total / count


def _sum_optional_floats(values: Sequence[float | None]) -> float | None:
    present = [v for v in values if v is not None]
    if not present:
        return None
    return sum(present)


def compute_observability_summary(
    *,
    project_id: str,
    attempts: Sequence[ProposalAttemptRecord],
    egress_decisions: Sequence[EgressDecision],
    executions: Sequence[MissionExecutionRecord],
    integrations: Sequence[WorkspaceIntegrationRecord],
    skill_usages: Sequence[RunSkillUsageRecord],
) -> ObservabilitySummary:
    """Calcula ``ObservabilitySummary`` de forma pura e determinística."""
    for group_name, records in (
        ("attempts", attempts),
        ("executions", executions),
        ("integrations", integrations),
    ):
        for rec in records:
            if rec.project_id != project_id:
                raise ValueError(
                    f"Registro em {group_name} pertence a outro projeto "
                    f"({rec.project_id!r} != {project_id!r})."
                )

    # 1. Propostas (attempt_number == 1 com unicidade fail-closed)
    seen_attempt_1_keys: set[tuple[str, str]] = set()
    attempt_1_total = 0
    attempt_1_eligible = 0
    attempt_1_valid = 0
    attempt_1_policy_blocked = 0

    policy_block_outcomes = {
        AttemptOutcomeStatus.BLOCKED_PRE_EGRESS,
        AttemptOutcomeStatus.EGRESS_DENIED,
    }
    for att in attempts:
        if att.attempt_number != 1:
            continue
        key = (att.envelope_id, att.trace_id)
        if key in seen_attempt_1_keys:
            raise ValueError(
                f"Duplicata inconsistente em attempt_number == 1 para (envelope_id, trace_id)={key!r}."
            )
        seen_attempt_1_keys.add(key)
        attempt_1_total += 1
        if att.outcome_status in policy_block_outcomes:
            attempt_1_policy_blocked += 1
        else:
            attempt_1_eligible += 1
            if att.outcome_status == AttemptOutcomeStatus.PROPOSAL_VALID:
                attempt_1_valid += 1

    # 2. Execuções por linhagem + consolidado (exclui transitório DISPATCHED das taxas)
    lineage_counts: dict[ExecutionCorrelationClass, dict[str, int]] = {
        ExecutionCorrelationClass.CORRELATED: {"completed": 0, "interrupted": 0, "total": 0},
        ExecutionCorrelationClass.UNCORRELATED_DIRECT: {"completed": 0, "interrupted": 0, "total": 0},
        ExecutionCorrelationClass.LEGACY_PRE_020: {"completed": 0, "interrupted": 0, "total": 0},
    }
    exec_completed = 0
    exec_interrupted = 0
    exec_dispatched = 0

    for exe in executions:
        lineage = classify_execution_correlation(exe)
        lineage_counts[lineage]["total"] += 1
        if exe.final_status == MissionEnvelopeStatus.COMPLETED:
            exec_completed += 1
            lineage_counts[lineage]["completed"] += 1
        elif exe.final_status == MissionEnvelopeStatus.INTERRUPTED:
            exec_interrupted += 1
            lineage_counts[lineage]["interrupted"] += 1
        elif exe.final_status == MissionEnvelopeStatus.DISPATCHED:
            exec_dispatched += 1

    # 3. Integrações (técnico vs. rejeição humana)
    int_counts = Counter(item.status for item in integrations)
    int_applied = int_counts[IntegrationStatus.APPLIED]
    int_rejected = int_counts[IntegrationStatus.REJECTED]
    int_apply_failed = int_counts[IntegrationStatus.APPLY_FAILED]
    int_drift_blocked = int_counts[IntegrationStatus.DRIFT_BLOCKED]
    int_outcome_unknown = int_counts[IntegrationStatus.OUTCOME_UNKNOWN]
    int_applying = int_counts[IntegrationStatus.APPLYING]
    int_held = int_counts[IntegrationStatus.HELD]

    tech_denom = int_applied + int_apply_failed + int_drift_blocked + int_outcome_unknown
    human_denom = int_applied + int_rejected + int_apply_failed + int_drift_blocked + int_outcome_unknown

    # 4. Latência (MEASURED apenas, validação defensiva fail-closed)
    measured_latencies: list[int] = []
    latency_unavailable = 0
    for att in attempts:
        if att.duration_source == DurationSource.MEASURED:
            dur = att.duration_ms
            if not isinstance(dur, int) or isinstance(dur, bool) or dur < 0:
                raise ValueError(
                    f"duration_ms inválido para duration_source=MEASURED em {att.attempt_id!r}: {dur!r}."
                )
            measured_latencies.append(dur)
        else:
            latency_unavailable += 1

    measured_latencies.sort()
    latency_measured_count = len(measured_latencies)
    latency_p50 = _nearest_rank(measured_latencies, 0.50) if measured_latencies else None
    latency_p95 = _nearest_rank(measured_latencies, 0.95) if measured_latencies else None
    latency_avg = (
        sum(measured_latencies) / latency_measured_count if latency_measured_count > 0 else None
    )

    # 5. Egresso 6.3 e órfãos pós-egresso (isolamento por project_id e deduplicação por execution_ref)
    egress_allowed = sum(1 for dec in egress_decisions if dec.allowed)
    egress_denied = sum(1 for dec in egress_decisions if not dec.allowed)
    blocked_pre_egress = sum(
        1 for att in attempts if att.outcome_status == AttemptOutcomeStatus.BLOCKED_PRE_EGRESS
    )
    valid_attempt_pairs = {
        (att.envelope_id, att.attempt_id)
        for att in attempts
        if att.project_id == project_id
    }
    orphan_refs = {
        dec.execution_ref
        for dec in egress_decisions
        if dec.allowed
        and dec.execution_ref is not None
        and bool(dec.execution_ref.strip())
        and (dec.envelope_id, dec.execution_ref) not in valid_attempt_pairs
    }

    # 6. Telemetria NDJSON (4 categorias) e somas PROVIDER_REPORTED
    ndjson_no_external = 0
    ndjson_adapter_err = 0
    ndjson_invalid_or_multistep = 0
    ndjson_clean_reported = 0
    ndjson_clean_unavailable = 0

    tokens_reported_attempts: list[ProposalAttemptRecord] = []
    tokens_unavailable_count = 0
    cost_reported_attempts: list[ProposalAttemptRecord] = []
    cost_unavailable_count = 0

    for att in attempts:
        if att.outcome_status in policy_block_outcomes or att.adapter_name is None:
            ndjson_no_external += 1
        elif att.outcome_status == AttemptOutcomeStatus.ADAPTER_ERROR:
            ndjson_adapter_err += 1
        elif att.outcome_status == AttemptOutcomeStatus.INVALID_OUTPUT or att.ndjson_step_count > 1:
            ndjson_invalid_or_multistep += 1
        else:
            if att.tokens_source == MetricSource.PROVIDER_REPORTED:
                ndjson_clean_reported += 1
            elif att.tokens_source == MetricSource.UNAVAILABLE:
                ndjson_clean_unavailable += 1

        if att.tokens_source == MetricSource.PROVIDER_REPORTED:
            tokens_reported_attempts.append(att)
        elif att.tokens_source == MetricSource.UNAVAILABLE:
            tokens_unavailable_count += 1

        if att.cost_source == MetricSource.PROVIDER_REPORTED:
            cost_reported_attempts.append(att)
        elif att.cost_source == MetricSource.UNAVAILABLE:
            cost_unavailable_count += 1

    # 7. Skills versionadas
    skill_counter: Counter[tuple[str, str, str, str, SkillUsageSource]] = Counter()
    for usage in skill_usages:
        skill_counter[
            (
                usage.skill_id,
                usage.skill_name,
                usage.skill_commit_sha,
                usage.skill_content_hash,
                usage.usage_source,
            )
        ] += 1
    skill_items = [
        SkillUsageSummaryItem(
            skill_id=sk_id,
            skill_name=sk_name,
            skill_commit_sha=sk_sha,
            skill_content_hash=sk_hash,
            usage_source=sk_src,
            count=cnt,
        )
        for (sk_id, sk_name, sk_sha, sk_hash, sk_src), cnt in sorted(
            skill_counter.items(),
            key=lambda item: (item[0][0], item[0][2], item[0][3], item[0][4].value),
        )
    ]

    t_in_cnt, t_in_tot, t_in_avg = _subfield_stats(
        [a.tokens_in for a in tokens_reported_attempts]
    )
    t_out_cnt, t_out_tot, t_out_avg = _subfield_stats(
        [a.tokens_out for a in tokens_reported_attempts]
    )
    t_reas_cnt, t_reas_tot, t_reas_avg = _subfield_stats(
        [a.tokens_reasoning for a in tokens_reported_attempts]
    )
    t_cr_cnt, t_cr_tot, t_cr_avg = _subfield_stats(
        [a.tokens_cache_read for a in tokens_reported_attempts]
    )
    t_cw_cnt, t_cw_tot, t_cw_avg = _subfield_stats(
        [a.tokens_cache_write for a in tokens_reported_attempts]
    )

    corr = lineage_counts[ExecutionCorrelationClass.CORRELATED]
    uncorr = lineage_counts[ExecutionCorrelationClass.UNCORRELATED_DIRECT]
    legacy = lineage_counts[ExecutionCorrelationClass.LEGACY_PRE_020]

    return ObservabilitySummary(
        project_id=project_id,
        attempts_total=len(attempts),
        attempts_attempt_1_total=attempt_1_total,
        attempts_attempt_1_eligible=attempt_1_eligible,
        attempts_attempt_1_valid=attempt_1_valid,
        attempts_attempt_1_policy_blocked=attempt_1_policy_blocked,
        proposal_first_pass_rate=_safe_rate(attempt_1_valid, attempt_1_eligible),
        exec_completed_total=exec_completed,
        exec_interrupted_total=exec_interrupted,
        exec_dispatched_total=exec_dispatched,
        execution_success_rate=_safe_rate(exec_completed, exec_completed + exec_interrupted),
        exec_correlated_count=corr["total"],
        exec_uncorrelated_direct_count=uncorr["total"],
        exec_legacy_pre_020_count=legacy["total"],
        execution_success_rate_correlated=_safe_rate(
            corr["completed"], corr["completed"] + corr["interrupted"]
        ),
        execution_success_rate_uncorrelated_direct=_safe_rate(
            uncorr["completed"], uncorr["completed"] + uncorr["interrupted"]
        ),
        execution_success_rate_legacy_pre_020=_safe_rate(
            legacy["completed"], legacy["completed"] + legacy["interrupted"]
        ),
        int_applied_total=int_applied,
        int_rejected_total=int_rejected,
        int_apply_failed_total=int_apply_failed,
        int_drift_blocked_total=int_drift_blocked,
        int_outcome_unknown_total=int_outcome_unknown,
        int_applying_total=int_applying,
        int_held_total=int_held,
        integration_success_rate=_safe_rate(int_applied, tech_denom),
        integration_human_rejection_rate=_safe_rate(int_rejected, human_denom),
        latency_measured_count=latency_measured_count,
        latency_unavailable_count=latency_unavailable,
        latency_p50_ms=latency_p50,
        latency_p95_ms=latency_p95,
        latency_avg_ms=latency_avg,
        egress_allowed_count=egress_allowed,
        egress_denied_count=egress_denied,
        blocked_pre_egress_count=blocked_pre_egress,
        egress_orphan_post_egress_count=len(orphan_refs),
        ndjson_no_external_call_count=ndjson_no_external,
        ndjson_adapter_error_count=ndjson_adapter_err,
        ndjson_invalid_or_multistep_count=ndjson_invalid_or_multistep,
        ndjson_clean_exec_reported_count=ndjson_clean_reported,
        ndjson_clean_exec_unavailable_count=ndjson_clean_unavailable,
        tokens_in_total=t_in_tot,
        tokens_out_total=t_out_tot,
        tokens_reasoning_total=t_reas_tot,
        tokens_cache_read_total=t_cr_tot,
        tokens_cache_write_total=t_cw_tot,
        tokens_in_reported_count=t_in_cnt,
        tokens_out_reported_count=t_out_cnt,
        tokens_reasoning_reported_count=t_reas_cnt,
        tokens_cache_read_reported_count=t_cr_cnt,
        tokens_cache_write_reported_count=t_cw_cnt,
        tokens_in_avg=t_in_avg,
        tokens_out_avg=t_out_avg,
        tokens_reasoning_avg=t_reas_avg,
        tokens_cache_read_avg=t_cr_avg,
        tokens_cache_write_avg=t_cw_avg,
        tokens_reported_count=len(tokens_reported_attempts),
        tokens_unavailable_count=tokens_unavailable_count,
        cost_usd_total=_sum_optional_floats([a.cost_usd for a in cost_reported_attempts]),
        cost_reported_count=len(cost_reported_attempts),
        cost_unavailable_count=cost_unavailable_count,
        skill_usage_count=len(skill_usages),
        skill_usages=skill_items,
    )
