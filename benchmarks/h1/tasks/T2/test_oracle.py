from __future__ import annotations

import pytest

from cockpit.services.observability_correlation import (
    AttemptOutcomeStatus,
    MetricSource,
    ProposalAttemptRecord,
    compute_effective_input_tokens,
)
from cockpit.services.observability_summary import compute_observability_summary


def test_t2_effective_input_tokens_and_cache_hit_ratio() -> None:
    assert compute_effective_input_tokens(None, 500, 100) is None
    assert compute_effective_input_tokens(100, 900, 50) == 150
    with pytest.raises(ValueError):
        compute_effective_input_tokens(-1, 0, 0)

    attempts = [
        ProposalAttemptRecord(
            attempt_id="att_1",
            trace_id="trc_1",
            project_id="prj_1",
            mission_id="mis_1",
            envelope_id="env_1",
            attempt_number=1,
            outcome_status=AttemptOutcomeStatus.PROPOSAL_VALID,
            proposal_valid=True,
            tokens_source=MetricSource.PROVIDER_REPORTED,
            tokens_in=100,
            tokens_out=20,
            tokens_cache_read=300,
            tokens_cache_write=50,
            cost_source=MetricSource.PROVIDER_REPORTED,
            cost_usd=0.01,
        ),
        ProposalAttemptRecord(
            attempt_id="att_2",
            trace_id="trc_2",
            project_id="prj_1",
            mission_id="mis_1",
            envelope_id="env_1",
            attempt_number=1,
            outcome_status=AttemptOutcomeStatus.ADAPTER_ERROR,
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
    assert summary.tokens_effective_input_total == 150
    assert summary.cache_hit_ratio == pytest.approx(300 / 400)
    dumped = summary.model_dump()
    assert "tokens_effective_input_total" in dumped
    assert "cache_hit_ratio" in dumped
