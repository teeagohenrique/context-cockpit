"""Testes da Fase 2 da Etapa 6.4B — Correlação e contrato HTTP em /propose."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from cockpit.api.app import create_app
from cockpit.domain.enums import LifecycleState, StageStatus
from cockpit.domain.models import Decision, Project, Stage
from cockpit.domain.security import compute_content_hash
from cockpit.repositories.database import Database
from cockpit.repositories.store import CockpitRepository
from cockpit.services.agent_gateway import (
    AgentProposalRequest,
    AgentProposalResult,
    AgentProposalStatus,
)
from cockpit.services.agent_proposal import AgentProposalService, ResolutionKind
from cockpit.services.mission_envelope import MissionEnvelopeService


class _FakeAdapter:
    adapter_name = "fake_phase2"

    def generate_proposal(self, request: AgentProposalRequest) -> AgentProposalResult:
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
            started_at="2026-12-18T00:00:00+00:00",
            finished_at="2026-12-18T00:00:01+00:00",
        )


def _seed_env(tmp_path: Path) -> dict[str, object]:
    db_path = tmp_path / "phase2.db"
    db = Database(db_path)
    repo = CockpitRepository(db)
    project = repo.create_project(Project(name="Phase2", north_star="Correlação /propose"))
    stage = repo.create_stage(
        Stage(
            project_id=project.id,
            title="Etapa 6.4B",
            objective="Testar correlação Fase 2",
            status=StageStatus.ACTIVE,
        )
    )
    repo.create_decision(
        Decision(
            project_id=project.id,
            stage_id=stage.id,
            statement="Autorizar proposta",
            rationale="Teste Fase 2",
            author="lead",
            lifecycle_state=LifecycleState.APPROVED,
        )
    )
    env_svc = MissionEnvelopeService(repo)
    env = env_svc.create_envelope(
        project_id=project.id,
        goal_id="goal_p2",
        base_ref="HEAD",
        objective="Gerar proposta correlacionada",
        allowed_write_paths=["src"],
        acceptance_criteria=["pytest pass"],
    )
    env = env_svc.validate_envelope(env.id, actor="validator")
    return {"db_path": db_path, "repo": repo, "envelope": env}


def test_trace_id_omitted_and_normalized_and_attempt_number_not_faked(tmp_path: Path) -> None:
    fx = _seed_env(tmp_path)
    svc = AgentProposalService(
        fx["repo"],  # type: ignore[arg-type]
        _FakeAdapter(),
        allow_unverified_test_adapter=True,
    )
    env = fx["envelope"]

    res_omitted = svc.generate_and_evaluate_proposal(
        env.id,  # type: ignore[attr-defined]
        model="claude-sonnet-4-5",
    )
    assert res_omitted.attempt_id.startswith("prp_")
    assert res_omitted.trace_id.startswith("trc_")
    assert res_omitted.attempt_number == 1
    assert res_omitted.proposal_valid is True
    assert res_omitted.resolution_kind == ResolutionKind.CONTINUE_AUTONOMOUSLY

    res_custom = svc.generate_and_evaluate_proposal(
        env.id,  # type: ignore[attr-defined]
        model="claude-sonnet-4-5",
        trace_id="  trc_custom_01  ",
    )
    assert res_custom.trace_id == "trc_custom_01"
    assert res_custom.attempt_number == 1

    max_len_trace = "t" * 128
    res_max = svc.generate_and_evaluate_proposal(
        env.id,  # type: ignore[attr-defined]
        model="claude-sonnet-4-5",
        trace_id=max_len_trace,
    )
    assert res_max.trace_id == max_len_trace

    unicode_trace = "trc_missão_α1"
    res_unicode = svc.generate_and_evaluate_proposal(
        env.id,  # type: ignore[attr-defined]
        model="claude-sonnet-4-5",
        trace_id=unicode_trace,
    )
    assert res_unicode.trace_id == unicode_trace


@pytest.mark.parametrize(
    "bad_trace",
    [
        "",
        "   ",
        "t" * 129,
        "trc\x00nul",
        "trc\nnewline",
        "trc\rreturn",
        "trc\ttab",
        "trc inner space",
        "trc\x80c1",
        "trc\x90midc1",
        "trc\x9fc1end",
    ],
)
def test_invalid_trace_id_rejected_before_attempt_id_generation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, bad_trace: str
) -> None:
    fx = _seed_env(tmp_path)
    svc = AgentProposalService(
        fx["repo"],  # type: ignore[arg-type]
        _FakeAdapter(),
        allow_unverified_test_adapter=True,
    )
    env = fx["envelope"]

    prp_calls: list[str] = []

    def _spy_new_id(prefix: str) -> str:
        if prefix == "prp":
            prp_calls.append(prefix)
        return f"{prefix}_test"

    monkeypatch.setattr("cockpit.services.agent_proposal.new_id", _spy_new_id)

    with pytest.raises(ValueError, match="trace_id"):
        svc.generate_and_evaluate_proposal(
            env.id,  # type: ignore[attr-defined]
            model="claude-sonnet-4-5",
            trace_id=bad_trace,
        )
    assert prp_calls == []


def test_prevalidation_invalid_model_runs_before_attempt_id_generation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fx = _seed_env(tmp_path)
    svc = AgentProposalService(
        fx["repo"],  # type: ignore[arg-type]
        _FakeAdapter(),
        allow_unverified_test_adapter=True,
    )
    env = fx["envelope"]

    prp_calls: list[str] = []

    def _spy_new_id(prefix: str) -> str:
        if prefix == "prp":
            prp_calls.append(prefix)
        return f"{prefix}_test"

    monkeypatch.setattr("cockpit.services.agent_proposal.new_id", _spy_new_id)

    with pytest.raises(ValueError, match="model"):
        svc.generate_and_evaluate_proposal(
            env.id,  # type: ignore[attr-defined]
            model="-invalid-flag-model",
            trace_id="trc_valid_preval",
        )
    assert prp_calls == []


def test_http_propose_trace_id_contract_and_422_on_invalid(tmp_path: Path) -> None:
    fx = _seed_env(tmp_path)
    app = create_app(fx["db_path"], session_secret="s-p2", bootstrap_code="b-p2")  # type: ignore[arg-type]
    app.state.agent_adapter = _FakeAdapter()
    app.state.allow_unverified_test_adapter = True

    client = TestClient(app)
    resp_boot = client.get("/?bootstrap=b-p2", follow_redirects=False)
    assert resp_boot.status_code == 303

    env = fx["envelope"]
    resp_ok = client.post(
        f"/api/envelopes/{env.id}/propose",  # type: ignore[attr-defined]
        json={"model": "claude-sonnet-4-5", "trace_id": "  trc_http_01  "},
    )
    assert resp_ok.status_code == 200
    body = resp_ok.json()
    assert body["attempt_id"].startswith("prp_")
    assert body["trace_id"] == "trc_http_01"
    assert body["attempt_number"] == 1
    assert body["proposal_valid"] is True

    resp_bad = client.post(
        f"/api/envelopes/{env.id}/propose",  # type: ignore[attr-defined]
        json={"model": "claude-sonnet-4-5", "trace_id": "trc bad space"},
    )
    assert resp_bad.status_code == 422
