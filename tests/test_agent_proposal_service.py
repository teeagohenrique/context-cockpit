"""Testes determinísticos do AgentProposalService e rota /propose (Commit 4)."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from cockpit.api.app import create_app
from cockpit.domain.enums import LifecycleState, MissionEnvelopeStatus, StageStatus
from cockpit.domain.models import Decision, Project, Stage
from cockpit.domain.security import compute_content_hash
from cockpit.repositories.database import Database
from cockpit.repositories.store import CockpitRepository, ConcurrentModificationError
from cockpit.services.agent_gateway import (
    AgentProposalRequest,
    AgentProposalResult,
    AgentProposalStatus,
)
from cockpit.services.agent_proposal import (
    AgentProposalService,
    AuthorizedEffectKind,
    ResolutionKind,
)
from cockpit.services.mission_envelope import (
    EnvelopeStateError,
    MissionEnvelopeService,
)


class FakeExternalAgentAdapter:
    adapter_name = "fake_agent"

    def __init__(self, handler=None) -> None:
        self.handler = handler
        self.calls: list[AgentProposalRequest] = []

    def generate_proposal(self, request: AgentProposalRequest) -> AgentProposalResult:
        self.calls.append(request)
        if self.handler is not None:
            return self.handler(request)
        req_hash = compute_content_hash(request.model_dump(mode="json"))
        stdout = '{"ok": true}'
        return AgentProposalResult(
            observable_repo_integrity_verified=True,
            status=AgentProposalStatus.PROPOSAL_READY,
            termination_state="termination_confirmed",
            exit_code=0,
            proposal_kind="draft_plan",
            proposed_plan={"steps": ["Editar src/app.py"]},
            proposed_files=["src/app.py"],
            sanitized_stdout=stdout,
            adapter_name=self.adapter_name,
            model=request.model,
            request_hash=req_hash,
            output_hash=compute_content_hash(stdout),
            started_at="2026-12-17T00:00:00+00:00",
            finished_at="2026-12-17T00:00:01+00:00",
        )


def _seed_proposal_env(tmp_path: Path, *, authorize: bool = False) -> dict[str, object]:
    db_path = tmp_path / "proposal.db"
    repo = CockpitRepository(Database(db_path))
    project = repo.create_project(Project(name="Prop", north_star="Autonomia segura"))
    stage = repo.create_stage(
        Stage(project_id=project.id, title="S1", objective="Testar proposta", scope=["python"], status=StageStatus.ACTIVE)
    )
    decision = repo.create_decision(
        Decision(
            project_id=project.id,
            stage_id=stage.id,
            statement="Decisão aprovada",
            rationale="Base",
            lifecycle_state=LifecycleState.APPROVED,
        )
    )
    env_svc = MissionEnvelopeService(repo)
    env = env_svc.create_envelope(
        project_id=project.id,
        goal_id="g1",
        base_ref="HEAD",
        objective="Implementar feature segura",
        decision_ids=[decision.id],
        allowed_write_paths=["src/app.py"],
        forbidden_paths=[".env", "secrets/"],
        acceptance_criteria=["pytest passa"],
    )
    env_val = env_svc.validate_envelope(env.id, actor="planner")
    if authorize:
        env_val = env_svc.authorize_envelope(
            env_val.id, authorized_by="thiago", authorization_ref=decision.id
        )
    return {
        "db_path": db_path,
        "repo": repo,
        "envelope": env_val,
        "env_svc": env_svc,
        "decision_id": decision.id,
    }


def test_valid_proposal_on_validated_and_authorized_envelopes(tmp_path: Path) -> None:
    fx1 = _seed_proposal_env(tmp_path / "v", authorize=False)
    repo1: CockpitRepository = fx1["repo"]
    env1 = fx1["envelope"]
    adapter1 = FakeExternalAgentAdapter()
    svc1 = AgentProposalService(repo1, adapter1, allow_unverified_test_adapter=True)

    res1 = svc1.generate_and_evaluate_proposal(env1.id, model="ollama/qwen2.5-coder:3b")
    assert res1.proposal_valid is True
    assert res1.resolution_kind == ResolutionKind.CONTINUE_AUTONOMOUSLY
    assert res1.intervention_required is False
    assert res1.execution_authorized is False
    assert res1.mission_completed is False
    assert res1.patch_integrated is False
    assert res1.next_authorized_effect.effect_kind == AuthorizedEffectKind.AWAIT_EXECUTION_AUTHORIZATION
    assert res1.evidence_id is not None
    assert "verified_automatically" in res1.human_summary
    assert "not_automatically_verified" in res1.human_summary
    assert "human_decision_required" in res1.human_summary
    assert "next_authorized_effect" in res1.human_summary
    assert repo1.get_mission_envelope(env1.id).status == MissionEnvelopeStatus.VALIDATED

    ev = next(e for e in repo1.list_evidence(env1.project_id) if e.id == res1.evidence_id)
    assert ev is not None
    notes = json.loads(ev.notes)
    assert notes["request_hash"] == res1.request_hash
    assert notes["context_hash"] == res1.context_hash
    assert notes["output_hash"] == res1.output_hash

    # Envelope AUTHORIZED -> READY_FOR_FLOW_2_EXECUTION mas ainda sem execução/integração
    fx2 = _seed_proposal_env(tmp_path / "a", authorize=True)
    res2 = AgentProposalService(
        fx2["repo"], FakeExternalAgentAdapter(), allow_unverified_test_adapter=True
    ).generate_and_evaluate_proposal(
        fx2["envelope"].id, model="ollama/qwen2.5-coder:3b"
    )
    assert res2.proposal_valid is True
    assert res2.next_authorized_effect.effect_kind == AuthorizedEffectKind.READY_FOR_FLOW_2_EXECUTION
    assert res2.mission_completed is False
    assert res2.patch_integrated is False
    assert fx2["repo"].get_mission_envelope(fx2["envelope"].id).status == MissionEnvelopeStatus.AUTHORIZED


def test_rejects_draft_and_incompatible_envelope_states(tmp_path: Path) -> None:
    db_path = tmp_path / "draft.db"
    repo = CockpitRepository(Database(db_path))
    project = repo.create_project(Project(name="Draft", north_star="NS"))
    env = MissionEnvelopeService(repo).create_envelope(
        project_id=project.id, goal_id="g", base_ref="HEAD", objective="Obj"
    )
    adapter = FakeExternalAgentAdapter()
    svc = AgentProposalService(repo, adapter, allow_unverified_test_adapter=True)

    with pytest.raises(EnvelopeStateError):
        svc.generate_and_evaluate_proposal(env.id, model="ollama/qwen2.5-coder:3b")
    assert adapter.calls == []


@pytest.mark.parametrize(
    "bad_files",
    [
        [".env"],
        ["secrets/key.txt"],
        ["src/other.py"],
        ["../outside.py"],
    ],
)
def test_blocks_forbidden_out_of_scope_and_traversal_paths(
    tmp_path: Path, bad_files: list[str]
) -> None:
    fx = _seed_proposal_env(tmp_path)
    env = fx["envelope"]

    def _handler(req: AgentProposalRequest) -> AgentProposalResult:
        stdout = '{"ok": true}'
        return AgentProposalResult(
            observable_repo_integrity_verified=True,
            status=AgentProposalStatus.PROPOSAL_READY,
            termination_state="termination_confirmed",
            exit_code=0,
            proposal_kind="draft_plan",
            proposed_plan={"steps": ["bad"]},
            proposed_files=bad_files,
            sanitized_stdout=stdout,
            adapter_name="fake",
            model=req.model,
            request_hash=compute_content_hash(req.model_dump(mode="json")),
            output_hash=compute_content_hash(stdout),
            started_at="2026-12-17T00:00:00+00:00",
            finished_at="2026-12-17T00:00:01+00:00",
        )

    res = AgentProposalService(
        fx["repo"], FakeExternalAgentAdapter(_handler), allow_unverified_test_adapter=True
    ).generate_and_evaluate_proposal(
        env.id, model="ollama/qwen2.5-coder:3b"
    )
    assert res.proposal_valid is False
    assert res.resolution_kind == ResolutionKind.BLOCK_EFFECT
    assert res.intervention_required is False
    assert res.policy_exceptions


def test_detects_symlink_in_repo_root(tmp_path: Path) -> None:
    fx = _seed_proposal_env(tmp_path)
    ws = tmp_path / "ws"
    (ws / "src").mkdir(parents=True)
    (ws / "src" / "app.py").write_text("print(1)\n", encoding="utf-8")

    with patch("cockpit.services.agent_proposal._is_symlink_or_reparse", return_value=True):
        res = AgentProposalService(
            fx["repo"], FakeExternalAgentAdapter(), allow_unverified_test_adapter=True
        ).generate_and_evaluate_proposal(
            fx["envelope"].id, model="ollama/qwen2.5-coder:3b", repo_root=ws
        )
    assert res.proposal_valid is False
    assert res.resolution_kind == ResolutionKind.BLOCK_EFFECT
    assert any("Symlink" in e for e in res.policy_exceptions)


def test_failure_classifications_invalid_json_truncated_timeout_and_hashes(tmp_path: Path) -> None:
    fx = _seed_proposal_env(tmp_path)
    env = fx["envelope"]
    repo: CockpitRepository = fx["repo"]

    # Invalid output / missing fields -> RETRY_AUTONOMOUSLY, intervention_required=False
    def _invalid(req: AgentProposalRequest) -> AgentProposalResult:
        return AgentProposalResult(
            observable_repo_integrity_verified=True,
            status=AgentProposalStatus.INVALID_OUTPUT,
            termination_state="termination_confirmed",
            exit_code=0,
            sanitized_stdout="not-json",
            adapter_name="fake",
            model=req.model,
            request_hash=compute_content_hash(req.model_dump(mode="json")),
            output_hash=compute_content_hash("not-json"),
            started_at="2026-12-17T00:00:00+00:00",
            finished_at="2026-12-17T00:00:01+00:00",
        )

    r_inv = AgentProposalService(
        repo, FakeExternalAgentAdapter(_invalid), allow_unverified_test_adapter=True
    ).generate_and_evaluate_proposal(
        env.id, model="ollama/qwen2.5-coder:3b"
    )
    assert r_inv.proposal_valid is False
    assert r_inv.resolution_kind == ResolutionKind.RETRY_AUTONOMOUSLY
    assert r_inv.retryable_technical_error is True
    assert r_inv.intervention_required is False

    # Truncated output
    def _trunc(req: AgentProposalRequest) -> AgentProposalResult:
        return AgentProposalResult(
            observable_repo_integrity_verified=True,
            status=AgentProposalStatus.PROPOSAL_READY,
            termination_state="termination_confirmed",
            exit_code=0,
            proposal_kind="draft_plan",
            proposed_plan={"steps": ["a"]},
            output_truncated=True,
            sanitized_stdout="partial",
            adapter_name="fake",
            model=req.model,
            request_hash=compute_content_hash(req.model_dump(mode="json")),
            output_hash=compute_content_hash("partial"),
            started_at="2026-12-17T00:00:00+00:00",
            finished_at="2026-12-17T00:00:01+00:00",
        )

    r_trunc = AgentProposalService(
        repo, FakeExternalAgentAdapter(_trunc), allow_unverified_test_adapter=True
    ).generate_and_evaluate_proposal(
        env.id, model="ollama/qwen2.5-coder:3b"
    )
    assert r_trunc.proposal_valid is False
    assert r_trunc.resolution_kind == ResolutionKind.RETRY_AUTONOMOUSLY

    # Timeout raised by adapter
    def _timeout(_req: AgentProposalRequest) -> AgentProposalResult:
        raise TimeoutError("timed out")

    r_to = AgentProposalService(
        repo, FakeExternalAgentAdapter(_timeout), allow_unverified_test_adapter=True
    ).generate_and_evaluate_proposal(
        env.id, model="ollama/qwen2.5-coder:3b"
    )
    assert r_to.proposal_valid is False
    assert r_to.resolution_kind == ResolutionKind.RETRY_AUTONOMOUSLY
    assert r_to.intervention_required is False

    # Output hash divergence
    def _bad_hash(req: AgentProposalRequest) -> AgentProposalResult:
        return AgentProposalResult(
            observable_repo_integrity_verified=True,
            status=AgentProposalStatus.PROPOSAL_READY,
            termination_state="termination_confirmed",
            exit_code=0,
            proposal_kind="draft_plan",
            proposed_plan={"steps": ["a"]},
            sanitized_stdout='{"ok": true}',
            adapter_name="fake",
            model=req.model,
            request_hash="sha256:" + "0" * 64,
            output_hash="sha256:" + "1" * 64,
            started_at="2026-12-17T00:00:00+00:00",
            finished_at="2026-12-17T00:00:01+00:00",
        )

    r_hash = AgentProposalService(
        repo, FakeExternalAgentAdapter(_bad_hash), allow_unverified_test_adapter=True
    ).generate_and_evaluate_proposal(
        env.id, model="ollama/qwen2.5-coder:3b"
    )
    assert r_hash.proposal_valid is False
    assert r_hash.resolution_kind == ResolutionKind.BLOCK_EFFECT


def test_resolution_kinds_human_decision_and_stop_mission(tmp_path: Path) -> None:
    fx = _seed_proposal_env(tmp_path)
    svc = AgentProposalService(fx["repo"], FakeExternalAgentAdapter(), allow_unverified_test_adapter=True)

    r_hum = svc.generate_and_evaluate_proposal(
        fx["envelope"].id,
        model="ollama/qwen2.5-coder:3b",
        human_decision_requested="Necessária ampliação de escopo.",
    )
    assert r_hum.resolution_kind == ResolutionKind.REQUEST_HUMAN_DECISION
    assert r_hum.intervention_required is True
    assert r_hum.execution_authorized is False

    r_stop = svc.generate_and_evaluate_proposal(
        fx["envelope"].id,
        model="ollama/qwen2.5-coder:3b",
        mission_unrecoverable_reason="Pré-requisito ausente.",
    )
    assert r_stop.resolution_kind == ResolutionKind.STOP_MISSION
    assert r_stop.intervention_required is False


def test_concurrent_envelope_change_during_adapter_call_raises_conflict(tmp_path: Path) -> None:
    fx = _seed_proposal_env(tmp_path)
    repo: CockpitRepository = fx["repo"]
    env = fx["envelope"]
    env_svc: MissionEnvelopeService = fx["env_svc"]

    def _mutate_during_call(req: AgentProposalRequest) -> AgentProposalResult:
        env_svc.authorize_envelope(
            env.id,
            authorized_by="operator",
            authorization_ref=str(fx["decision_id"]),
        )
        stdout = '{"ok": true}'
        return AgentProposalResult(
            observable_repo_integrity_verified=True,
            status=AgentProposalStatus.PROPOSAL_READY,
            termination_state="termination_confirmed",
            exit_code=0,
            proposal_kind="draft_plan",
            proposed_plan={"steps": ["a"]},
            sanitized_stdout=stdout,
            adapter_name="fake",
            model=req.model,
            request_hash=compute_content_hash(req.model_dump(mode="json")),
            output_hash=compute_content_hash(stdout),
            started_at="2026-12-17T00:00:00+00:00",
            finished_at="2026-12-17T00:00:01+00:00",
        )

    with pytest.raises(ConcurrentModificationError):
        AgentProposalService(
            repo, FakeExternalAgentAdapter(_mutate_during_call), allow_unverified_test_adapter=True
        ).generate_and_evaluate_proposal(
            env.id, model="ollama/qwen2.5-coder:3b"
        )


def test_http_propose_route_requires_session_and_preserves_proposal_only(tmp_path: Path) -> None:
    fx = _seed_proposal_env(tmp_path)
    app = create_app(fx["db_path"], session_secret="s", bootstrap_code="b-prop")
    app.state.agent_adapter = FakeExternalAgentAdapter()
    app.state.allow_unverified_test_adapter = True
    env = fx["envelope"]

    with TestClient(app) as client:
        unauth = client.post(
            f"/api/envelopes/{env.id}/propose",
            json={"model": "ollama/qwen2.5-coder:3b"},
        )
        assert unauth.status_code == 401

        assert client.get("/?bootstrap=b-prop", follow_redirects=False).status_code == 303
        res = client.post(
            f"/api/envelopes/{env.id}/propose",
            json={"model": "ollama/qwen2.5-coder:3b"},
        )
        assert res.status_code == 200
        body = res.json()
        assert body["execution_kind"] == "proposal_only"
        assert body["mission_completed"] is False
        assert body["patch_integrated"] is False
        assert body["execution_authorized"] is False
        assert body["evidence_id"] is not None
        assert fx["repo"].get_mission_envelope(env.id).status == MissionEnvelopeStatus.VALIDATED
