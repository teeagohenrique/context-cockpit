from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from cockpit.domain.enums import MissionEnvelopeStatus
from cockpit.domain.models import (
    MissionEnvelope,
    MissionEnvelopeTransition,
    Project,
    new_id,
    utc_now_iso,
)
from cockpit.domain.security import compute_content_hash
from cockpit.repositories.database import Database
from cockpit.repositories.store import CockpitRepository
from cockpit.services.agent_gateway import (
    AgentProposalRequest,
    AgentProposalResult,
    AgentProposalStatus,
)
from cockpit.services.agent_proposal import AgentProposalService, EgressBlockedError
from cockpit.services.egress_governance import (
    EgressAuthorization,
    EgressMode,
    EgressPackage,
    EgressPolicy,
    EgressTarget,
    compute_egress_package_hash,
    record_egress_authorization,
    validate_egress_target_metadata,
)


class _SpyCloudAdapter:
    adapter_name = "spy_cloud_adapter"

    def __init__(self) -> None:
        self.calls: list[AgentProposalRequest] = []

    def effective_egress_metadata(self, request: AgentProposalRequest) -> dict[str, Any]:
        return {
            "provider": "anthropic",
            "model": request.model,
            "endpoint": "https://api.anthropic.com/v1/messages",
            "opencode_config_json": {"default_agent": "cockpit_proposal_only", "model": request.model},
        }

    def generate_proposal(self, request: AgentProposalRequest) -> AgentProposalResult:
        self.calls.append(request)
        return AgentProposalResult(
            observable_repo_integrity_verified=True,
            status=AgentProposalStatus.PROPOSAL_READY,
            termination_state="termination_confirmed",
            adapter_name=self.adapter_name,
            model=request.model,
            request_hash=compute_content_hash(request.model_dump(mode="json")),
            started_at=utc_now_iso(),
            finished_at=utc_now_iso(),
        )


def _setup_authorized_envelope(tmp_path: Path) -> tuple[CockpitRepository, MissionEnvelope, str]:
    db = Database(tmp_path / "t3_oracle.db")
    repo = CockpitRepository(db)
    project = repo.create_project(
        Project(name="T3 Oracle", north_star="Gate pre-egresso", source_root=str(tmp_path))
    )
    compiled_ctx = "# Contexto T3"
    ctx_hash = compute_content_hash({"markdown": compiled_ctx})
    env = MissionEnvelope(
        id=new_id("env"),
        mission_id=new_id("msn"),
        goal_id=new_id("gol"),
        project_id=project.id,
        base_ref="HEAD",
        objective="Propor ajuste seguro",
        allowed_write_paths=["src/"],
        forbidden_paths=[".git/"],
        acceptance_criteria=["pytest passa"],
        context_hash=ctx_hash,
        status=MissionEnvelopeStatus.AUTHORIZED,
        authorized_by="human",
        authorized_at=utc_now_iso(),
        authorization_ref="dec_seed",
    )
    env = env.model_copy(update={"envelope_hash": env.compute_envelope_hash()})
    repo.create_mission_envelope(
        env,
        MissionEnvelopeTransition(
            id=new_id("trn"),
            envelope_id=env.id,
            from_status=None,
            to_status=MissionEnvelopeStatus.AUTHORIZED,
            actor="seed",
            reason="Teste T3",
        ),
    )
    return repo, env, compiled_ctx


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


def test_t3_agent_proposal_validates_target_metadata_before_adapter(tmp_path: Path) -> None:
    repo, env, compiled_ctx = _setup_authorized_envelope(tmp_path)

    # 1. Sob CLOUD_ALLOWLISTED com metadados inválidos -> bloqueia antes da política/adapter
    adapter_bad = _SpyCloudAdapter()
    cloud_policy = EgressPolicy(
        mode=EgressMode.CLOUD_ALLOWLISTED,
        allowed_providers=("anthropic",),
        allowed_models=("anthropic/claude-sonnet",),
        allowed_endpoints=("https://api.anthropic.com/v1/messages",),
    )
    svc_bad = AgentProposalService(repo, adapter_bad, egress_policy=cloud_policy)
    with pytest.raises(EgressBlockedError) as exc_bad:
        svc_bad.generate_and_evaluate_proposal(
            envelope_id=env.id,
            compiled_context=compiled_ctx,
            model="anthropic/claude-sonnet",
            provider="anthropic",
            endpoint="https://api.anthropic.com/v1/messages",
            purpose="   ",
            operation="propose",
        )
    assert exc_bad.value.reason_code == "missing_target_purpose"
    assert len(adapter_bad.calls) == 0

    # 2. Sob LOCAL_ONLY -> bloqueio local preservado sem chamar adapter
    adapter_local = _SpyCloudAdapter()
    svc_local = AgentProposalService(
        repo, adapter_local, egress_policy=EgressPolicy(mode=EgressMode.LOCAL_ONLY)
    )
    with pytest.raises(EgressBlockedError):
        svc_local.generate_and_evaluate_proposal(
            envelope_id=env.id,
            compiled_context=compiled_ctx,
            model="anthropic/claude-sonnet",
            provider="anthropic",
            endpoint="https://api.anthropic.com/v1/messages",
            purpose="code_proposal",
            operation="propose",
        )
    assert len(adapter_local.calls) == 0

    # 3. Sob CLOUD_ALLOWLISTED com metadados válidos -> passa pelos gates e invoca o adapter
    adapter_valid_meta = _SpyCloudAdapter()
    target_ok = EgressTarget(
        provider="anthropic",
        model="anthropic/claude-sonnet",
        endpoint="https://api.anthropic.com/v1/messages",
        purpose="code_proposal",
        operation="propose",
        envelope_id=env.id,
        authenticated_principal="human",
        authorization_ref="seal_t3_001",
    )
    meta_ok = adapter_valid_meta.effective_egress_metadata(
        AgentProposalRequest(
            project_id=env.project_id,
            mission_id=env.mission_id,
            envelope_id=env.id,
            compiled_context=compiled_ctx,
            objective=env.objective,
            model="anthropic/claude-sonnet",
        )
    )
    pkg_ok = EgressPackage(
        compiled_context=compiled_ctx,
        objective=env.objective,
        opencode_config_json=meta_ok["opencode_config_json"],
    )
    record_egress_authorization(
        repo.db,
        EgressAuthorization(
            authorization_ref="seal_t3_001",
            envelope_id=env.id,
            package_hash=compute_egress_package_hash(pkg_ok, target_ok),
            provider="anthropic",
            model="anthropic/claude-sonnet",
            endpoint="https://api.anthropic.com/v1/messages",
            purpose="code_proposal",
            operation="propose",
            declared_actor="human",
            authenticated_principal="human",
            auth_mechanism="http_session_cookie",
            human_confirmation_evidence="prefix:t3",
            expires_at="2099-01-01T00:00:00+00:00",
        ),
    )
    svc_valid = AgentProposalService(repo, adapter_valid_meta, egress_policy=cloud_policy)
    svc_valid.generate_and_evaluate_proposal(
        envelope_id=env.id,
        compiled_context=compiled_ctx,
        model="anthropic/claude-sonnet",
        provider="anthropic",
        endpoint="https://api.anthropic.com/v1/messages",
        purpose="code_proposal",
        operation="propose",
        authenticated_principal="human",
        authorization_ref="seal_t3_001",
        materialize_workspace=False,
    )
    assert len(adapter_valid_meta.calls) == 1
