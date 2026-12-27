"""Testes da Etapa 6.4C — Parser NDJSON fail-closed e transporte para proposal_attempts."""

from __future__ import annotations

import json
import sqlite3
import subprocess
from pathlib import Path

import pytest

from cockpit.domain.enums import LifecycleState, StageStatus
from cockpit.domain.models import Decision, Project, Stage
from cockpit.repositories.database import Database
from cockpit.repositories.store import CockpitRepository
from cockpit.services.agent_gateway import AgentProposalRequest, AgentProposalStatus
from cockpit.services.agent_proposal import AgentProposalService
from cockpit.services.mission_envelope import MissionEnvelopeService
from cockpit.services.opencode_adapter import (
    OpenCodeAdapter,
    OpenCodeRawProcessResult,
    parse_opencode_ndjson_metrics,
)


def _step_finish_line(
    *,
    part_id: str | None = "prt_1",
    message_id: str | None = "msg_1",
    session_id: str | None = "ses_1",
    reason: str | None = "stop",
    cost: object = 0,
    tokens: object = None,
    include_cost: bool = True,
    include_tokens: bool = True,
) -> str:
    part: dict[str, object] = {"type": "step-finish"}
    if part_id is not None:
        part["id"] = part_id
    if message_id is not None:
        part["messageID"] = message_id
    if session_id is not None:
        part["sessionID"] = session_id
    if reason is not None:
        part["reason"] = reason
    if include_cost:
        part["cost"] = cost
    if include_tokens:
        part["tokens"] = (
            tokens
            if tokens is not None
            else {"input": 100, "output": 20, "reasoning": 0, "cache": {"read": 4, "write": 0}}
        )
    ev: dict[str, object] = {"type": "step_finish", "part": part}
    if session_id is not None:
        ev["sessionID"] = session_id
    return json.dumps(ev)


def test_single_step_finish_zero_cost_and_partial_tokens() -> None:
    stream = "\n".join(
        [
            json.dumps({"type": "step_start", "sessionID": "ses_1", "part": {"type": "step-start"}}),
            _step_finish_line(
                cost=0,
                tokens={"input": 747, "output": 72},
            ),
        ]
    )
    res = parse_opencode_ndjson_metrics(stream, stream_complete=True)
    assert res.ndjson_step_count == 1
    assert res.tokens_in == 747
    assert res.tokens_out == 72
    assert res.tokens_reasoning is None
    assert res.tokens_cache_read is None
    assert res.tokens_cache_write is None
    assert res.tokens_source == "PROVIDER_REPORTED"
    assert res.cost_usd == 0.0
    assert res.cost_source == "PROVIDER_REPORTED"
    assert res.stop_reason == "stop"


def test_tokens_and_cost_sources_are_independent() -> None:
    only_tokens = _step_finish_line(include_cost=False, tokens={"input": 50, "output": 10})
    r1 = parse_opencode_ndjson_metrics(only_tokens, stream_complete=True)
    assert r1.tokens_source == "PROVIDER_REPORTED"
    assert r1.tokens_in == 50
    assert r1.cost_usd is None
    assert r1.cost_source == "UNAVAILABLE"

    only_cost = _step_finish_line(cost=0.0125, include_tokens=False)
    r2 = parse_opencode_ndjson_metrics(only_cost, stream_complete=True)
    assert r2.tokens_in is None
    assert r2.tokens_source == "UNAVAILABLE"
    assert r2.cost_usd == 0.0125
    assert r2.cost_source == "PROVIDER_REPORTED"


def test_deduplication_identical_vs_conflicting_part_id() -> None:
    line = _step_finish_line(part_id="prt_dup", cost=0.01, tokens={"input": 10, "output": 5})
    r_same = parse_opencode_ndjson_metrics(f"{line}\n{line}", stream_complete=True)
    assert r_same.ndjson_step_count == 1
    assert r_same.tokens_in == 10
    assert r_same.tokens_source == "PROVIDER_REPORTED"
    assert r_same.cost_usd == 0.01
    assert r_same.cost_source == "PROVIDER_REPORTED"

    line_diff = _step_finish_line(part_id="prt_dup", cost=0.02, tokens={"input": 99, "output": 5})
    r_conflict = parse_opencode_ndjson_metrics(f"{line}\n{line_diff}", stream_complete=True)
    assert r_conflict.ndjson_step_count == 1
    assert r_conflict.tokens_in is None
    assert r_conflict.tokens_source == "UNAVAILABLE"
    assert r_conflict.cost_usd is None
    assert r_conflict.cost_source == "UNAVAILABLE"


def test_missing_part_id_and_session_conflict() -> None:
    one_no_id = _step_finish_line(part_id=None, session_id=None, cost=0.0, tokens={"input": 5, "output": 2})
    r_one = parse_opencode_ndjson_metrics(one_no_id, stream_complete=True)
    assert r_one.ndjson_step_count == 1
    assert r_one.tokens_source == "PROVIDER_REPORTED"

    two_no_id = f"{one_no_id}\n{one_no_id}"
    r_two = parse_opencode_ndjson_metrics(two_no_id, stream_complete=True)
    assert r_two.ndjson_step_count == 2
    assert r_two.tokens_source == "UNAVAILABLE"
    assert r_two.cost_source == "UNAVAILABLE"

    s1 = _step_finish_line(part_id="prt_1", session_id="ses_a")
    s2 = json.dumps({"type": "text", "sessionID": "ses_b", "part": {"type": "text", "text": "hi"}})
    r_sid = parse_opencode_ndjson_metrics(f"{s1}\n{s2}", stream_complete=True)
    assert r_sid.ndjson_step_count == 1
    assert r_sid.tokens_source == "UNAVAILABLE"
    assert r_sid.cost_source == "UNAVAILABLE"


def test_multiple_distinct_steps_preserve_count_and_invalidate_totals() -> None:
    s1 = _step_finish_line(part_id="prt_1", cost=0.01, tokens={"input": 10, "output": 5})
    s2 = _step_finish_line(part_id="prt_2", cost=0.02, tokens={"input": 20, "output": 10})
    r = parse_opencode_ndjson_metrics(f"{s1}\n{s2}", stream_complete=True)
    assert r.ndjson_step_count == 2
    assert r.tokens_in is None
    assert r.tokens_out is None
    assert r.tokens_source == "UNAVAILABLE"
    assert r.cost_usd is None
    assert r.cost_source == "UNAVAILABLE"


def test_fail_closed_on_incomplete_corrupted_and_invalid_numeric_values() -> None:
    valid_line = _step_finish_line(cost=0.05, tokens={"input": 100, "output": 20})
    r_incomplete = parse_opencode_ndjson_metrics(valid_line, stream_complete=False)
    assert r_incomplete.ndjson_step_count == 1
    assert r_incomplete.tokens_source == "UNAVAILABLE"
    assert r_incomplete.cost_source == "UNAVAILABLE"

    r_corrupted = parse_opencode_ndjson_metrics(f"{valid_line}\n{{broken-json", stream_complete=True)
    assert r_corrupted.ndjson_step_count == 1
    assert r_corrupted.tokens_source == "UNAVAILABLE"
    assert r_corrupted.cost_source == "UNAVAILABLE"

    for bad_tokens, bad_cost in (
        ({"input": True, "output": 5}, -0.1),
        ({"input": -1, "output": 5}, True),
        ({"input": "10", "output": 5}, "0.1"),
        ({"input": 10, "output": 5, "cache": "bad"}, float("nan")),
    ):
        bad_line = _step_finish_line(tokens=bad_tokens, cost=bad_cost)
        r_bad = parse_opencode_ndjson_metrics(bad_line, stream_complete=True)
        assert r_bad.ndjson_step_count == 1
        assert r_bad.tokens_in is None
        assert r_bad.tokens_source == "UNAVAILABLE"
        assert r_bad.cost_usd is None
        assert r_bad.cost_source == "UNAVAILABLE"


def test_opencode_adapter_incomplete_termination_and_truncation_fail_closed() -> None:
    ndjson_stdout = "\n".join(
        [
            json.dumps(
                {
                    "type": "text",
                    "sessionID": "ses_1",
                    "part": {
                        "type": "text",
                        "text": json.dumps(
                            {
                                "proposal_kind": "draft_plan",
                                "proposed_plan": {"steps": ["a"]},
                                "proposed_files": ["src/app.py"],
                            }
                        ),
                    },
                }
            ),
            _step_finish_line(cost=0.03, tokens={"input": 120, "output": 30}),
        ]
    )
    req = AgentProposalRequest(
        project_id="prj_1",
        compiled_context="# ctx",
        objective="obj",
        model="claude-sonnet-4-5",
    )

    for truncated, timed_out, term_state in (
        (True, False, "termination_confirmed"),
        (False, False, "termination_unconfirmed"),
        (False, True, "termination_confirmed"),
    ):
        adapter = OpenCodeAdapter(
            egress_verifier=lambda _r, _c: None,
            opencode_exe="opencode",
            env_source={"COCKPIT_OPENCODE_ENABLED": "1"},
            runner=lambda _inv, tr=truncated, to=timed_out, ts=term_state: OpenCodeRawProcessResult(
                exit_code=None if to else 0,
                stdout_bytes=ndjson_stdout.encode("utf-8"),
                stderr_bytes=b"",
                output_truncated=tr,
                timed_out=to,
                termination_state=ts,  # type: ignore[arg-type]
            ),
        )
        res = adapter.generate_proposal(req)
        assert res.ndjson_step_count == 1
        assert res.tokens_source == "UNAVAILABLE"
        assert res.tokens_in is None
        assert res.cost_source == "UNAVAILABLE"
        assert res.cost_usd is None


def test_end_to_end_opencode_to_proposal_attempts_persistence_and_evidence_order(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "stage64c.db"
    db = Database(db_path)
    repo = CockpitRepository(db)
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init"], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "ci@cockpit.local"], cwd=repo_dir, check=True)
    subprocess.run(["git", "config", "user.name", "Cockpit CI"], cwd=repo_dir, check=True)
    (repo_dir / "src").mkdir(exist_ok=True)
    (repo_dir / "src" / "app.py").write_text("print('base')\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo_dir, check=True, capture_output=True)
    project = repo.create_project(Project(name="Stage64C", north_star="Telemetria real"))
    stage = repo.create_stage(
        Stage(
            project_id=project.id,
            title="6.4C",
            objective="Testar NDJSON",
            status=StageStatus.ACTIVE,
        )
    )
    repo.create_decision(
        Decision(
            project_id=project.id,
            stage_id=stage.id,
            statement="Ok",
            rationale="Teste",
            author="lead",
            lifecycle_state=LifecycleState.APPROVED,
        )
    )
    env_svc = MissionEnvelopeService(repo)
    env = env_svc.create_envelope(
        project_id=project.id,
        goal_id="goal_64c",
        base_ref="HEAD",
        objective="Gerar proposta com telemetria",
        allowed_write_paths=["src"],
        acceptance_criteria=["pytest pass"],
    )
    env = env_svc.validate_envelope(env.id, actor="validator")

    ndjson_stdout = "\r\n".join(
        [
            json.dumps(
                {
                    "type": "text",
                    "sessionID": "ses_64c",
                    "part": {
                        "type": "text",
                        "text": json.dumps(
                            {
                                "proposal_kind": "draft_plan",
                                "proposed_plan": {"steps": ["Editar src/app.py"]},
                                "proposed_files": ["src/app.py"],
                            }
                        ),
                    },
                }
            ),
            _step_finish_line(
                part_id="prt_64c",
                session_id="ses_64c",
                reason="stop",
                cost=0.0042,
                tokens={"input": 500, "output": 80, "reasoning": 12, "cache": {"read": 20, "write": 5}},
            ),
        ]
    )

    adapter = OpenCodeAdapter(
        egress_verifier=lambda _r, _c: None,
        opencode_exe="opencode",
        env_source={"COCKPIT_OPENCODE_ENABLED": "1"},
        runner=lambda _inv: OpenCodeRawProcessResult(
            exit_code=0,
            stdout_bytes=ndjson_stdout.encode("utf-8"),
            stderr_bytes=b"",
            output_truncated=False,
            termination_state="termination_confirmed",
            stream_readers_finished=True,
        ),
    )

    svc = AgentProposalService(repo, adapter, allow_unverified_test_adapter=True)
    eval_res = svc.generate_and_evaluate_proposal(
        env.id,
        model="claude-sonnet-4-5",
        repo_root=repo_dir,
        trace_id="trc_64c_e2e",
    )
    assert eval_res.adapter_result is not None
    assert eval_res.adapter_result.status == AgentProposalStatus.PROPOSAL_READY

    with db.connect() as conn:
        conn.row_factory = sqlite3.Row
        row = conn.execute(
            "SELECT * FROM proposal_attempts WHERE attempt_id = ?;",
            (eval_res.attempt_id,),
        ).fetchone()
    assert row is not None
    assert row["ndjson_step_count"] == 1
    assert row["tokens_in"] == 500
    assert row["tokens_out"] == 80
    assert row["tokens_reasoning"] == 12
    assert row["tokens_cache_read"] == 20
    assert row["tokens_cache_write"] == 5
    assert row["tokens_source"] == "PROVIDER_REPORTED"
    assert row["cost_usd"] == 0.0042
    assert row["cost_source"] == "PROVIDER_REPORTED"
    assert row["stop_reason"] == "stop"


def test_stream_complete_rejects_cancelled_nonzero_exit_and_unfinished_readers() -> None:
    ndjson_stdout = "\n".join(
        [
            json.dumps(
                {
                    "type": "text",
                    "sessionID": "ses_1",
                    "part": {
                        "type": "text",
                        "text": json.dumps(
                            {
                                "proposal_kind": "draft_plan",
                                "proposed_plan": {"steps": ["a"]},
                                "proposed_files": ["src/app.py"],
                            }
                        ),
                    },
                }
            ),
            _step_finish_line(cost=0.03, tokens={"input": 120, "output": 30}),
        ]
    )
    req = AgentProposalRequest(
        project_id="prj_1",
        compiled_context="# ctx",
        objective="obj",
        model="claude-sonnet-4-5",
    )

    cases = [
        {"exit_code": 0, "cancelled": True, "timed_out": False, "termination_state": "termination_confirmed", "stream_readers_finished": True},
        {"exit_code": 1, "cancelled": False, "timed_out": False, "termination_state": "termination_confirmed", "stream_readers_finished": True},
        {"exit_code": None, "cancelled": False, "timed_out": True, "termination_state": "termination_confirmed", "stream_readers_finished": True},
        {"exit_code": 0, "cancelled": False, "timed_out": False, "termination_state": "termination_unconfirmed", "stream_readers_finished": True},
        {"exit_code": 0, "cancelled": False, "timed_out": False, "termination_state": "termination_confirmed", "stream_readers_finished": False},
    ]
    for case in cases:
        adapter = OpenCodeAdapter(
            egress_verifier=lambda _r, _c: None,
            opencode_exe="opencode",
            env_source={"COCKPIT_OPENCODE_ENABLED": "1"},
            runner=lambda _inv, c=case: OpenCodeRawProcessResult(
                exit_code=c["exit_code"],  # type: ignore[arg-type]
                stdout_bytes=ndjson_stdout.encode("utf-8"),
                stderr_bytes=b"",
                output_truncated=False,
                timed_out=bool(c["timed_out"]),
                cancelled=bool(c["cancelled"]),
                termination_state=c["termination_state"],  # type: ignore[arg-type]
                stream_readers_finished=bool(c["stream_readers_finished"]),
            ),
        )
        res = adapter.generate_proposal(req)
        assert res.ndjson_step_count == 1
        assert res.tokens_source == "UNAVAILABLE"
        assert res.tokens_in is None
        assert res.cost_source == "UNAVAILABLE"
        assert res.cost_usd is None


def test_stop_reason_redacts_contextual_secrets_and_suppresses_on_secret_blocked(
    tmp_path: Path,
) -> None:
    synth_secret = "ctx_synth_secret_token_9876543210"
    line_with_secret = _step_finish_line(reason=f"leaked:{synth_secret}")
    parsed = parse_opencode_ndjson_metrics(
        line_with_secret,
        stream_complete=True,
        extra_secrets=(synth_secret,),
    )
    assert parsed.stop_reason is not None
    assert synth_secret not in parsed.stop_reason
    assert "[REDACTED" in parsed.stop_reason

    # Fluxo completo com credencial real/contextual no OpenCodeAdapter + AgentProposalService
    db = Database(tmp_path / "stop_reason_secret.db")
    repo = CockpitRepository(db)
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init"], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "ci@cockpit.local"], cwd=repo_dir, check=True)
    subprocess.run(["git", "config", "user.name", "Cockpit CI"], cwd=repo_dir, check=True)
    (repo_dir / "src").mkdir(exist_ok=True)
    (repo_dir / "src" / "app.py").write_text("print('base')\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo_dir, check=True, capture_output=True)

    project = repo.create_project(Project(name="SecStop", north_star="Zero vazamento"))
    stage = repo.create_stage(
        Stage(
            project_id=project.id,
            title="S1",
            objective="Testar stop_reason",
            status=StageStatus.ACTIVE,
        )
    )
    repo.create_decision(
        Decision(
            project_id=project.id,
            stage_id=stage.id,
            statement="Ok",
            rationale="Teste",
            author="lead",
            lifecycle_state=LifecycleState.APPROVED,
        )
    )
    env_svc = MissionEnvelopeService(repo)
    env = env_svc.create_envelope(
        project_id=project.id,
        goal_id="goal_sec",
        base_ref="HEAD",
        objective="Gerar proposta",
        allowed_write_paths=["src"],
        acceptance_criteria=["pytest pass"],
    )
    env = env_svc.validate_envelope(env.id, actor="validator")

    # Segredo sintético padrão (detectado por detect_secrets e/ou contextual)
    synthetic_pat = "ghp_1234567890abcdefghijklmnopqrstuvwxyz1234"
    ndjson_stdout = "\n".join(
        [
            json.dumps(
                {
                    "type": "text",
                    "sessionID": "ses_sec",
                    "part": {
                        "type": "text",
                        "text": json.dumps(
                            {
                                "proposal_kind": "draft_plan",
                                "proposed_plan": {"steps": ["Editar src/app.py"]},
                                "proposed_files": ["src/app.py"],
                            }
                        ),
                    },
                }
            ),
            _step_finish_line(
                part_id="prt_sec",
                session_id="ses_sec",
                reason=f"err_{synthetic_pat}",
                cost=0.001,
                tokens={"input": 100, "output": 20},
            ),
        ]
    )
    adapter = OpenCodeAdapter(
        egress_verifier=lambda _r, _c: None,
        opencode_exe="opencode",
        env_source={"COCKPIT_OPENCODE_ENABLED": "1"},
        runner=lambda _inv: OpenCodeRawProcessResult(
            exit_code=0,
            stdout_bytes=ndjson_stdout.encode("utf-8"),
            stderr_bytes=b"",
            output_truncated=False,
            termination_state="termination_confirmed",
            stream_readers_finished=True,
        ),
    )
    svc = AgentProposalService(repo, adapter, allow_unverified_test_adapter=True)
    eval_res = svc.generate_and_evaluate_proposal(
        env.id,
        model="claude-sonnet-4-5",
        repo_root=repo_dir,
        trace_id="trc_sec_stop",
    )
    assert eval_res.adapter_result is not None
    assert eval_res.adapter_result.status == AgentProposalStatus.SECRET_BLOCKED
    assert eval_res.adapter_result.stop_reason is None
    assert synthetic_pat not in eval_res.adapter_result.model_dump_json()

    persisted = repo.list_proposal_attempts(project.id)
    assert len(persisted) == 1
    assert persisted[0].stop_reason is None
    assert synthetic_pat not in persisted[0].model_dump_json()

    with db.connect() as conn:
        row = conn.execute(
            "SELECT stop_reason, sanitized_error FROM proposal_attempts WHERE attempt_id = ?;",
            (eval_res.attempt_id,),
        ).fetchone()
    assert row is not None
    assert row["stop_reason"] is None
    assert synthetic_pat not in (row["sanitized_error"] or "")


def test_post_validation_rejection_does_not_persist_error_code_proposal_ready(
    tmp_path: Path,
) -> None:
    db = Database(tmp_path / "err_code_post_val.db")
    repo = CockpitRepository(db)
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init"], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "ci@cockpit.local"], cwd=repo_dir, check=True)
    subprocess.run(["git", "config", "user.name", "Cockpit CI"], cwd=repo_dir, check=True)
    (repo_dir / "src").mkdir(exist_ok=True)
    (repo_dir / "src" / "app.py").write_text("print('base')\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo_dir, check=True, capture_output=True)

    project = repo.create_project(Project(name="ErrCode", north_star="Coerência"))
    stage = repo.create_stage(
        Stage(
            project_id=project.id,
            title="E1",
            objective="Testar error_code",
            status=StageStatus.ACTIVE,
        )
    )
    repo.create_decision(
        Decision(
            project_id=project.id,
            stage_id=stage.id,
            statement="Ok",
            rationale="Teste",
            author="lead",
            lifecycle_state=LifecycleState.APPROVED,
        )
    )
    env_svc = MissionEnvelopeService(repo)
    env = env_svc.create_envelope(
        project_id=project.id,
        goal_id="goal_err",
        base_ref="HEAD",
        objective="Gerar proposta",
        allowed_write_paths=["src"],
        acceptance_criteria=["pytest pass"],
    )
    env = env_svc.validate_envelope(env.id, actor="validator")

    # Proposta aponta arquivo fora do escopo permitido ("outside/secret.py")
    ndjson_stdout = "\n".join(
        [
            json.dumps(
                {
                    "type": "text",
                    "sessionID": "ses_err",
                    "part": {
                        "type": "text",
                        "text": json.dumps(
                            {
                                "proposal_kind": "draft_plan",
                                "proposed_plan": {"steps": ["Alterar fora do escopo"]},
                                "proposed_files": ["outside/secret.py"],
                            }
                        ),
                    },
                }
            ),
            _step_finish_line(part_id="prt_err", session_id="ses_err"),
        ]
    )
    adapter = OpenCodeAdapter(
        egress_verifier=lambda _r, _c: None,
        opencode_exe="opencode",
        env_source={"COCKPIT_OPENCODE_ENABLED": "1"},
        runner=lambda _inv: OpenCodeRawProcessResult(
            exit_code=0,
            stdout_bytes=ndjson_stdout.encode("utf-8"),
            stderr_bytes=b"",
            output_truncated=False,
            termination_state="termination_confirmed",
            stream_readers_finished=True,
        ),
    )
    svc = AgentProposalService(repo, adapter, allow_unverified_test_adapter=True)
    eval_res = svc.generate_and_evaluate_proposal(
        env.id,
        model="claude-sonnet-4-5",
        repo_root=repo_dir,
        trace_id="trc_err_post_val",
    )
    assert eval_res.adapter_result is not None
    assert eval_res.adapter_result.status == AgentProposalStatus.PROPOSAL_READY

    with db.connect() as conn:
        row = conn.execute(
            """
            SELECT outcome_status, proposal_valid, error_code, governance_action
            FROM proposal_attempts
            WHERE attempt_id = ?;
            """,
            (eval_res.attempt_id,),
        ).fetchone()
    assert row is not None
    assert row["outcome_status"] == "PROPOSAL_INVALID"
    assert row["proposal_valid"] == 0
    assert row["error_code"] == "policy_violation"
    assert row["error_code"] != "proposal_ready"
    assert row["governance_action"] == "BLOCK_EFFECT"


def test_stream_readers_finished_defaults_false_and_blocks_partial_proposal(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import sys
    import threading

    import cockpit.services.opencode_adapter as mod
    from cockpit.services.opencode_adapter import OpenCodeInvocation

    # 1. Default explícito de OpenCodeRawProcessResult.stream_readers_finished é False
    omitted = OpenCodeRawProcessResult(
        exit_code=0,
        stdout_bytes=b"{}",
        stderr_bytes=b"",
        output_truncated=False,
    )
    assert omitted.stream_readers_finished is False

    # 2. Runner real com leitores encerrados informa True; com leitor vivo informa False
    inv = OpenCodeInvocation(
        cmd=[sys.executable, "-c", "print('ok')"],
        cwd=tmp_path,
        env={},
        timeout_seconds=5,
        max_output_bytes=4096,
        context_file=tmp_path / "ctx.md",
        opencode_config_path=tmp_path / "cfg.json",
    )
    real_res = mod._default_subprocess_runner(inv)
    assert real_res.exit_code == 0
    assert real_res.stream_readers_finished is True

    # Simula leitor stdout ou stderr ainda ativo após join(timeout=2)
    orig_join = threading.Thread.join
    for alive_target_idx in (0, 1):
        created_threads: list[threading.Thread] = []
        orig_init = threading.Thread.__init__

        def _capture_init(
            self,
            *args,
            _orig_init=orig_init,
            _threads=created_threads,
            **kwargs,
        ):
            _orig_init(self, *args, **kwargs)
            _threads.append(self)

        monkeypatch.setattr(threading.Thread, "__init__", _capture_init)
        monkeypatch.setattr(
            threading.Thread,
            "is_alive",
            lambda self, idx=alive_target_idx, _threads=created_threads: (
                len(_threads) > idx and self is _threads[idx]
            ),
        )
        monkeypatch.setattr(threading.Thread, "join", lambda self, timeout=None: orig_join(self, timeout=timeout))
        stuck_res = mod._default_subprocess_runner(inv)
        assert stuck_res.stream_readers_finished is False
        monkeypatch.undo()

    # 3. Proposta JSON válida em stdout com stream_readers_finished=False NÃO pode ser PROPOSAL_READY
    valid_json_stdout = "\n".join(
        [
            json.dumps(
                {
                    "type": "text",
                    "sessionID": "ses_inc",
                    "part": {
                        "type": "text",
                        "text": json.dumps(
                            {
                                "proposal_kind": "draft_plan",
                                "proposed_plan": {"steps": ["Editar src/app.py"]},
                                "proposed_files": ["src/app.py"],
                            }
                        ),
                    },
                }
            ),
            _step_finish_line(part_id="prt_inc", session_id="ses_inc", cost=0.01, tokens={"input": 50, "output": 10}),
        ]
    )

    # Caso A: campo omitido (default False); Caso B: explicitamente False
    for pass_explicit in (False, True):
        adapter = OpenCodeAdapter(
            egress_verifier=lambda _r, _c: None,
            opencode_exe="opencode",
            env_source={"COCKPIT_OPENCODE_ENABLED": "1"},
            runner=lambda _inv, exp=pass_explicit: (
                OpenCodeRawProcessResult(
                    exit_code=0,
                    stdout_bytes=valid_json_stdout.encode("utf-8"),
                    stderr_bytes=b"",
                    output_truncated=False,
                    termination_state="termination_confirmed",
                    stream_readers_finished=False,
                )
                if exp
                else OpenCodeRawProcessResult(
                    exit_code=0,
                    stdout_bytes=valid_json_stdout.encode("utf-8"),
                    stderr_bytes=b"",
                    output_truncated=False,
                    termination_state="termination_confirmed",
                )
            ),
        )
        res = adapter.generate_proposal(
            AgentProposalRequest(
                project_id="prj_1",
                compiled_context="# ctx",
                objective="obj",
                model="claude-sonnet-4-5",
            )
        )
        assert res.status == AgentProposalStatus.INVALID_OUTPUT
        assert res.tokens_source == "UNAVAILABLE"
        assert res.tokens_in is None
        assert res.cost_source == "UNAVAILABLE"
        assert res.cost_usd is None
