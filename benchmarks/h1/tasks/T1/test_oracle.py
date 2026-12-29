from __future__ import annotations

import copy

from cockpit.domain.enums import RouteType
from cockpit.domain.models import Project, Stage
from cockpit.export.renderer import (
    CharDiv4Estimator,
    build_canonical_snapshot,
    compute_snapshot_section_token_breakdown,
    render_token_breakdown_markdown,
)


def test_t1_snapshot_section_token_breakdown_and_markdown() -> None:
    project = Project(id="prj_1", name="Demo", north_star="Safety")
    stage = Stage(id="stg_1", project_id="prj_1", title="S1", objective="Obj", scope=["src/"])
    snapshot, sha_before = build_canonical_snapshot(
        project=project,
        stage=stage,
        route=RouteType.FOCUS,
        budget_limit=4000,
        estimated_tokens=100,
        estimator=CharDiv4Estimator(),
        included_items=[],
        included_decisions=[],
        included_skills=[],
        candidates=[],
    )
    snap_copy = copy.deepcopy(snapshot)
    breakdown = compute_snapshot_section_token_breakdown(snapshot)
    assert snapshot == snap_copy
    expected_keys = [
        "constraints",
        "acceptance_criteria",
        "hard_facts",
        "narrative_summary",
        "decisions",
        "skills",
        "total",
    ]
    assert list(breakdown.keys()) == expected_keys
    assert breakdown["total"] == sum(breakdown[k] for k in expected_keys[:-1])
    assert all(isinstance(v, int) and v > 0 for v in breakdown.values())

    md = render_token_breakdown_markdown(breakdown)
    assert "| Section | Estimated Tokens |" in md
    positions = [md.index(k) for k in expected_keys]
    assert positions == sorted(positions)
    assert sha_before.startswith("sha256:")
