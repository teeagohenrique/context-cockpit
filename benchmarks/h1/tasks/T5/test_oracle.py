from __future__ import annotations

import pytest

from cockpit.domain.models import PlannedStepSpec
from cockpit.services.compiler import estimate_plan_steps_token_footprint
from cockpit.services.planner import PlanningValidationError, compute_dag_execution_waves


def test_t5_dag_waves_and_step_token_footprint() -> None:
    steps = [
        PlannedStepSpec(
            step_key="b_step",
            objective="Do B",
            allowed_write_paths=["src/b.py"],
            acceptance_criteria=["B passes"],
            depends_on=[],
        ),
        PlannedStepSpec(
            step_key="a_step",
            objective="Do A",
            allowed_write_paths=["src/a.py"],
            acceptance_criteria=["A passes"],
            depends_on=[],
        ),
        PlannedStepSpec(
            step_key="c_step",
            objective="Do C",
            allowed_write_paths=["src/c.py"],
            acceptance_criteria=["C passes"],
            depends_on=["a_step", "b_step"],
        ),
    ]
    waves = compute_dag_execution_waves(steps)
    assert waves == [["a_step", "b_step"], ["c_step"]]

    cyclic = [
        PlannedStepSpec(step_key="x", objective="X", depends_on=["y"]),
        PlannedStepSpec(step_key="y", objective="Y", depends_on=["x"]),
    ]
    with pytest.raises(PlanningValidationError):
        compute_dag_execution_waves(cyclic)

    footprint = estimate_plan_steps_token_footprint(steps)
    assert footprint["step_count"] == 3
    assert set(footprint["per_step"].keys()) == {"a_step", "b_step", "c_step"}
    assert footprint["estimated_tokens"] == sum(footprint["per_step"].values())
    assert footprint["estimated_tokens"] > 0
