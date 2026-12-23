from __future__ import annotations

from unittest.mock import MagicMock

from cockpit.ingestion.skill_resources import (
    MAX_RESOURCE_BYTES,
    DiscoveredSkillResource,
    summarize_discovered_resources,
)
from cockpit.services.skill_resource_governance import SkillResourceGovernanceService


def test_t4_summarize_discovered_resources_deterministic() -> None:
    resources = [
        DiscoveredSkillResource("references/guide.MD", "oid1", 120, "sha1", "tree1"),
        DiscoveredSkillResource("scripts/check.py", "oid2", MAX_RESOURCE_BYTES + 1, "sha1", "tree1"),
        DiscoveredSkillResource("README", "oid3", 30, "sha1", "tree1"),
    ]
    summary = summarize_discovered_resources(resources)
    assert summary == {
        "total_count": 3,
        "total_bytes": 120 + MAX_RESOURCE_BYTES + 1 + 30,
        "oversized_count": 1,
        "extensions": {"(none)": 1, ".md": 1, ".py": 1},
    }
    assert list(summary["extensions"].keys()) == ["(none)", ".md", ".py"]

    svc = SkillResourceGovernanceService(MagicMock())
    assert svc.build_resource_summary(resources) == summary
