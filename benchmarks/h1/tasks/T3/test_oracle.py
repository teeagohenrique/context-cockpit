from __future__ import annotations

import pytest
from pydantic import ValidationError

from cockpit.services.agent_gateway import AgentProposalRequest
from cockpit.services.egress_governance import (
    EgressMode,
    EgressTarget,
    validate_egress_target_metadata,
)


def test_t3_egress_target_metadata_fail_closed() -> None:
    ok_local = validate_egress_target_metadata(
        EgressTarget(purpose="", operation=""),
        EgressMode.LOCAL_ONLY,
    )
    assert ok_local == (True, None)

    assert validate_egress_target_metadata(
        EgressTarget(purpose="  ", operation="propose"),
        EgressMode.CLOUD_ALLOWLISTED,
    ) == (False, "missing_target_purpose")

    assert validate_egress_target_metadata(
        EgressTarget(purpose="code_proposal", operation=""),
        EgressMode.CLOUD_ALLOWLISTED,
    ) == (False, "missing_target_operation")

    assert validate_egress_target_metadata(
        EgressTarget(purpose="ok\x00bad", operation="propose"),
        EgressMode.CLOUD_ALLOWLISTED,
    ) == (False, "invalid_target_metadata")

    assert validate_egress_target_metadata(
        EgressTarget(purpose="code_proposal", operation="propose"),
        EgressMode.CLOUD_ALLOWLISTED,
    ) == (True, None)

    with pytest.raises(ValidationError):
        AgentProposalRequest(
            project_id="prj_1",
            compiled_context="ctx",
            objective="obj",
            model="google/gemini-3.8-flash",
            purpose="bad\x00purpose",
        )
