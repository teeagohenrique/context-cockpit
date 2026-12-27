"""Unit tests for the pure Stage 6.4D observability summary calculator."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from cockpit.domain.enums import IntegrationStatus, MissionEnvelopeStatus
from cockpit.domain.models import MissionExecutionRecord, WorkspaceIntegrationRecord
from cockpit.services.egress_governance import EgressDecision, EgressMode
from cockpit.services.observability_correlation import (
    AttemptOutcomeStatus,
    DurationSource,
    MetricSource,
    ProposalAttemptRecord,
    RunSkillUsageRecord,
    SkillUsageSource,
)
from cockpit.services.observability_summary import compute_observability_summary


def _attempt(
    attempt_id: str,
    *,
    project_id: str = "prj_1",
    envelope_id: str = "env_1",
    trace_id: str = "trc_1",
    attempt_number: int = 1,
    outcome_status: AttemptOutcomeStatus = AttemptOutcomeStatus.PROPOSAL_VALID,
    adapter_name: str | None = "opencode",
    duration_ms: int | None = 100,
    duration_source: DurationSource = DurationSource.MEASURED,
    tokens_in: int | None = None,
    tokens_out: int | None = None,
    tokens_reasoning: int | None = None,
    tokens_cache_read: int | None = None,
    tokens_cache_write: int | None = None,
    tokens_source: MetricSource = MetricSource.UNAVAILABLE,
    cost_usd: float | None = None,
    cost_source: MetricSource = MetricSource.UNAVAILABLE,
    ndjson_step_count: int = 1,
) -> ProposalAttemptRecord:
    proposal_valid = (
        True
        if outcome_status == AttemptOutcomeStatus.PROPOSAL_VALID
        else (False if outcome_status == AttemptOutcomeStatus.PROPOSAL_INVALID else None)
    )
    return ProposalAttemptRecord(
        attempt_id=attempt_id,
        trace_id=trace_id,
        project_id=project_id,
        mission_id="msn_1",
        envelope_id=envelope_id,
        attempt_number=attempt_number,
        adapter_name=adapter_name,
        outcome_status=outcome_status,
        proposal_valid=proposal_valid,
        duration_ms=duration_ms if duration_source == DurationSource.MEASURED else None,
        duration_source=duration_source,
        tokens_in=tokens_in,
        tokens_out=tokens_out,
        tokens_reasoning=tokens_reasoning,
        tokens_cache_read=tokens_cache_read,
        tokens_cache_write=tokens_cache_write,
        tokens_source=tokens_source,
        cost_usd=cost_usd,
        cost_source=cost_source,
        ndjson_step_count=ndjson_step_count,
    )


def _egress(
    decision_id: str,
    *,
    envelope_id: str = "env_1",
    allowed: bool = True,
    execution_ref: str | None = "prp_1",
) -> EgressDecision:
    return EgressDecision(
        decision_id=decision_id,
        envelope_id=envelope_id,
        package_hash="sha256:abc",
        mode=EgressMode.CLOUD_ALLOWLISTED,
        provider="google",
        model="gemini-2.5-pro",
        endpoint="https://generativelanguage.googleapis.com",
        purpose="proposal",
        operation="propose",
        allowed=allowed,
        reason_code="ok" if allowed else "denied_by_policy",
        execution_ref=execution_ref,
        created_at="2026-12-18T15:00:00Z",
    )


def _execution(
    exec_id: str,
    *,
    final_status: MissionEnvelopeStatus,
    proposal_attempt_id: str | None = None,
    trace_id: str | None = None,
) -> MissionExecutionRecord:
    return MissionExecutionRecord(
        id=exec_id,
        project_id="prj_1",
        mission_id="msn_1",
        envelope_id="env_1",
        base_commit_sha="a" * 40,
        final_status=final_status,
        proposal_attempt_id=proposal_attempt_id,
        trace_id=trace_id,
    )


def _integration(int_id: str, status: IntegrationStatus) -> WorkspaceIntegrationRecord:
    return WorkspaceIntegrationRecord(
        id=int_id,
        project_id="prj_1",
        execution_id="exe_1",
        envelope_id="env_1",
        status=status,
        patch_hash="sha256:patch",
        expected_base_commit_sha="a" * 40,
        observed_head_sha="a" * 40,
        decided_by="human",
        rationale="test integration",
    )


def test_empty_project_summary() -> None:
    summary = compute_observability_summary(
        project_id="prj_empty",
        attempts=[],
        egress_decisions=[],
        executions=[],
        integrations=[],
        skill_usages=[],
    )
    assert summary.project_id == "prj_empty"
    assert summary.attempts_total == 0
    assert summary.proposal_first_pass_rate is None
    assert summary.execution_success_rate is None
    assert summary.integration_success_rate is None
    assert summary.integration_human_rejection_rate is None
    assert summary.latency_p50_ms is None
    assert summary.latency_p95_ms is None
    assert summary.latency_avg_ms is None
    assert summary.tokens_in_total is None
    assert summary.cost_usd_total is None
    assert summary.skill_usages == []


def test_proposal_first_pass_rate_excludes_policy_blocks_and_rejects_duplicates() -> None:
    attempts = [
        _attempt("prp_1", trace_id="t1", outcome_status=AttemptOutcomeStatus.PROPOSAL_VALID),
        _attempt("prp_2", trace_id="t2", outcome_status=AttemptOutcomeStatus.PROPOSAL_INVALID),
        _attempt("prp_3", trace_id="t3", outcome_status=AttemptOutcomeStatus.BLOCKED_PRE_EGRESS),
        _attempt("prp_4", trace_id="t4", outcome_status=AttemptOutcomeStatus.EGRESS_DENIED),
        _attempt(
            "prp_5",
            trace_id="t2",
            attempt_number=2,
            outcome_status=AttemptOutcomeStatus.PROPOSAL_VALID,
        ),
    ]
    summary = compute_observability_summary(
        project_id="prj_1",
        attempts=attempts,
        egress_decisions=[],
        executions=[],
        integrations=[],
        skill_usages=[],
    )
    assert summary.attempts_attempt_1_total == 4
    assert summary.attempts_attempt_1_eligible == 2
    assert summary.attempts_attempt_1_valid == 1
    assert summary.attempts_attempt_1_policy_blocked == 2
    assert summary.proposal_first_pass_rate == pytest.approx(0.5)

    dup_attempts = [
        _attempt("prp_a", trace_id="t1", attempt_number=1),
        _attempt("prp_b", trace_id="t1", attempt_number=1),
    ]
    with pytest.raises(ValueError, match="Duplicata"):
        compute_observability_summary(
            project_id="prj_1",
            attempts=dup_attempts,
            egress_decisions=[],
            executions=[],
            integrations=[],
            skill_usages=[],
        )


def test_execution_lineages_and_integration_rates_are_separated() -> None:
    executions = [
        _execution("e1", final_status=MissionEnvelopeStatus.COMPLETED, proposal_attempt_id="p1", trace_id="t1"),
        _execution("e2", final_status=MissionEnvelopeStatus.INTERRUPTED, proposal_attempt_id="p2", trace_id="t2"),
        _execution("e3", final_status=MissionEnvelopeStatus.COMPLETED, trace_id="t3"),
        _execution("e4", final_status=MissionEnvelopeStatus.INTERRUPTED),
        _execution("e5", final_status=MissionEnvelopeStatus.DISPATCHED, proposal_attempt_id="p5", trace_id="t5"),
    ]
    integrations = [
        _integration("i1", IntegrationStatus.APPLIED),
        _integration("i2", IntegrationStatus.APPLY_FAILED),
        _integration("i3", IntegrationStatus.REJECTED),
        _integration("i4", IntegrationStatus.REJECTED),
        _integration("i5", IntegrationStatus.APPLYING),
        _integration("i6", IntegrationStatus.HELD),
    ]
    summary = compute_observability_summary(
        project_id="prj_1",
        attempts=[],
        egress_decisions=[],
        executions=executions,
        integrations=integrations,
        skill_usages=[],
    )
    assert summary.exec_completed_total == 2
    assert summary.exec_interrupted_total == 2
    assert summary.exec_dispatched_total == 1
    assert summary.execution_success_rate == pytest.approx(0.5)
    assert summary.execution_success_rate_correlated == pytest.approx(0.5)
    assert summary.execution_success_rate_uncorrelated_direct == pytest.approx(1.0)
    assert summary.execution_success_rate_legacy_pre_020 == pytest.approx(0.0)

    # Technical integration rate excludes REJECTED, APPLYING, HELD -> 1 / (1 + 1) = 0.5
    assert summary.integration_success_rate == pytest.approx(0.5)
    # Human rejection rate includes REJECTED -> 2 / (1 + 2 + 1) = 0.5
    assert summary.integration_human_rejection_rate == pytest.approx(0.5)


def test_latency_nearest_rank_and_fail_closed_validation() -> None:
    attempts = [
        _attempt(f"prp_{i}", trace_id=f"t{i}", duration_ms=val)
        for i, val in enumerate([10, 20, 30, 40, 100], start=1)
    ]
    attempts.append(
        _attempt(
            "prp_u",
            trace_id="tu",
            duration_source=DurationSource.UNAVAILABLE,
            duration_ms=None,
        )
    )
    summary = compute_observability_summary(
        project_id="prj_1",
        attempts=attempts,
        egress_decisions=[],
        executions=[],
        integrations=[],
        skill_usages=[],
    )
    assert summary.latency_measured_count == 5
    assert summary.latency_unavailable_count == 1
    assert summary.latency_p50_ms == 30
    assert summary.latency_p95_ms == 100
    assert summary.latency_avg_ms == pytest.approx(40.0)

    bad_att = SimpleNamespace(
        attempt_id="prp_bad",
        trace_id="tbad",
        project_id="prj_1",
        envelope_id="env_1",
        attempt_number=1,
        outcome_status=AttemptOutcomeStatus.PROPOSAL_VALID,
        adapter_name="opencode",
        duration_source=DurationSource.MEASURED,
        duration_ms=True,
        tokens_source=MetricSource.UNAVAILABLE,
        cost_source=MetricSource.UNAVAILABLE,
        ndjson_step_count=1,
    )
    with pytest.raises(ValueError, match="duration_ms inválido"):
        compute_observability_summary(
            project_id="prj_1",
            attempts=[bad_att],  # type: ignore[list-item]
            egress_decisions=[],
            executions=[],
            integrations=[],
            skill_usages=[],
        )


def test_egress_orphan_deduplication_and_envelope_isolation() -> None:
    attempts = [
        _attempt("prp_valid", project_id="prj_1", envelope_id="env_1", trace_id="t1"),
        _attempt("prp_env2", project_id="prj_1", envelope_id="env_2", trace_id="t2"),
    ]
    decisions = [
        # Valid 2-gate correlation
        _egress("ed_1", envelope_id="env_1", allowed=True, execution_ref="prp_valid"),
        _egress("ed_2", envelope_id="env_1", allowed=True, execution_ref="prp_valid"),
        # 2-gate orphan with same execution_ref -> counts as 1 orphan
        _egress("ed_3", envelope_id="env_1", allowed=True, execution_ref="prp_orphan"),
        _egress("ed_4", envelope_id="env_1", allowed=True, execution_ref="prp_orphan"),
        # Null/blank execution_ref -> never orphan
        _egress("ed_5", envelope_id="env_1", allowed=True, execution_ref=None),
        _egress("ed_6", envelope_id="env_1", allowed=True, execution_ref="  "),
        # Attempt from env_2 referenced by env_1 egress -> orphan (cross-envelope mismatch)
        _egress("ed_7", envelope_id="env_1", allowed=True, execution_ref="prp_env2"),
        # Denied egress -> not orphan
        _egress("ed_8", envelope_id="env_1", allowed=False, execution_ref="prp_denied"),
    ]
    summary = compute_observability_summary(
        project_id="prj_1",
        attempts=attempts,
        egress_decisions=decisions,
        executions=[],
        integrations=[],
        skill_usages=[],
    )
    assert summary.egress_allowed_count == 7
    assert summary.egress_denied_count == 1
    assert summary.egress_orphan_post_egress_count == 2


def test_divergent_project_id_rejected_fail_closed() -> None:
    with pytest.raises(ValueError, match="outro projeto"):
        compute_observability_summary(
            project_id="prj_1",
            attempts=[_attempt("prp_other", project_id="prj_2")],
            egress_decisions=[],
            executions=[],
            integrations=[],
            skill_usages=[],
        )

    other_exec = MissionExecutionRecord(
        id="exe_other",
        project_id="prj_2",
        mission_id="msn_1",
        envelope_id="env_1",
        base_commit_sha="a" * 40,
        final_status=MissionEnvelopeStatus.COMPLETED,
    )
    with pytest.raises(ValueError, match="outro projeto"):
        compute_observability_summary(
            project_id="prj_1",
            attempts=[],
            egress_decisions=[],
            executions=[other_exec],
            integrations=[],
            skill_usages=[],
        )


def test_ndjson_categories_tokens_cost_and_skills() -> None:
    attempts = [
        _attempt(
            "p1",
            trace_id="t1",
            tokens_in=10,
            tokens_out=5,
            tokens_source=MetricSource.PROVIDER_REPORTED,
            cost_usd=0.0,
            cost_source=MetricSource.PROVIDER_REPORTED,
        ),
        _attempt(
            "p2",
            trace_id="t2",
            tokens_in=20,
            tokens_source=MetricSource.PROVIDER_REPORTED,
            cost_usd=0.02,
            cost_source=MetricSource.ESTIMATED,
        ),
        _attempt("p3", trace_id="t3", tokens_source=MetricSource.UNAVAILABLE),
        _attempt(
            "p4",
            trace_id="t4",
            outcome_status=AttemptOutcomeStatus.PROPOSAL_VALID,
            ndjson_step_count=2,
            tokens_source=MetricSource.UNAVAILABLE,
        ),
        _attempt(
            "p5",
            trace_id="t5",
            outcome_status=AttemptOutcomeStatus.ADAPTER_ERROR,
        ),
        _attempt(
            "p6",
            trace_id="t6",
            outcome_status=AttemptOutcomeStatus.BLOCKED_PRE_EGRESS,
            adapter_name=None,
        ),
    ]
    skills = [
        RunSkillUsageRecord(
            id="rsu_1",
            trace_id="t1",
            envelope_id="env_1",
            attempt_id="p1",
            skill_id="sk_1",
            skill_name="security",
            skill_commit_sha="1" * 40,
            skill_content_hash="sha256:1",
            usage_source=SkillUsageSource.EXPLICIT_REQUEST,
        ),
        RunSkillUsageRecord(
            id="rsu_2",
            trace_id="t2",
            envelope_id="env_1",
            attempt_id="p2",
            skill_id="sk_1",
            skill_name="security",
            skill_commit_sha="1" * 40,
            skill_content_hash="sha256:1",
            usage_source=SkillUsageSource.EXPLICIT_REQUEST,
        ),
    ]
    summary = compute_observability_summary(
        project_id="prj_1",
        attempts=attempts,
        egress_decisions=[],
        executions=[],
        integrations=[],
        skill_usages=skills,
    )
    assert summary.ndjson_no_external_call_count == 1
    assert summary.ndjson_adapter_error_count == 1
    assert summary.ndjson_invalid_or_multistep_count == 1
    assert summary.ndjson_clean_exec_reported_count == 2
    assert summary.ndjson_clean_exec_unavailable_count == 1
    assert summary.tokens_in_total == 30
    assert summary.tokens_out_total == 5
    assert summary.tokens_reasoning_total is None
    assert summary.tokens_cache_read_total is None
    assert summary.tokens_cache_write_total is None
    assert summary.cost_usd_total == 0.0
    assert summary.cost_reported_count == 1
    assert summary.skill_usage_count == 2
    assert len(summary.skill_usages) == 1
    assert summary.skill_usages[0].count == 2


def test_partial_token_subfields_expose_per_subfield_coverage_and_averages() -> None:
    attempts = [
        _attempt(
            "s1",
            trace_id="t1",
            tokens_in=100,
            tokens_out=20,
            tokens_reasoning=None,
            tokens_cache_read=40,
            tokens_cache_write=None,
            tokens_source=MetricSource.PROVIDER_REPORTED,
            cost_usd=0.0,
            cost_source=MetricSource.PROVIDER_REPORTED,
        ),
        _attempt(
            "s2",
            trace_id="t2",
            tokens_in=200,
            tokens_out=40,
            tokens_reasoning=10,
            tokens_cache_read=None,
            tokens_cache_write=None,
            tokens_source=MetricSource.PROVIDER_REPORTED,
            cost_usd=0.0,
            cost_source=MetricSource.PROVIDER_REPORTED,
        ),
        _attempt(
            "s3",
            trace_id="t3",
            tokens_source=MetricSource.UNAVAILABLE,
        ),
    ]
    summary = compute_observability_summary(
        project_id="prj_1",
        attempts=attempts,
        egress_decisions=[],
        executions=[],
        integrations=[],
        skill_usages=[],
    )
    assert summary.tokens_reported_count == 2
    assert summary.tokens_unavailable_count == 1
    assert summary.tokens_in_reported_count == 2
    assert summary.tokens_out_reported_count == 2
    assert summary.tokens_reasoning_reported_count == 1
    assert summary.tokens_cache_read_reported_count == 1
    assert summary.tokens_cache_write_reported_count == 0
    assert summary.tokens_in_avg == 150.0
    assert summary.tokens_out_avg == 30.0
    assert summary.tokens_reasoning_avg == 10.0
    assert summary.tokens_cache_read_avg == 40.0
    assert summary.tokens_cache_write_avg is None
    assert summary.tokens_cache_write_total is None
    assert summary.cost_usd_total == 0.0
    assert summary.cost_reported_count == 2
