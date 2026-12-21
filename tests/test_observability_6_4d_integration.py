"""Integration tests for Stage 6.4D (repository, signals, snapshots, HTTP routes)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from cockpit.api.app import create_app
from cockpit.domain.enums import (
    IntegrationStatus,
    MissionEnvelopeStatus,
    PlanningVerdict,
    SignalCategory,
    SignalConfidence,
    SignalSeverity,
)
from cockpit.domain.models import (
    EvolutionSnapshot,
    MissionEnvelope,
    MissionEnvelopeTransition,
    Project,
    Skill,
)
from cockpit.repositories.database import DEFAULT_MIGRATIONS_DIR, Database
from cockpit.repositories.store import CockpitRepository
from cockpit.services.egress_governance import (
    EgressDecision,
    EgressMode,
    _insert_egress_decision,
)
from cockpit.services.evolution_snapshots import (
    EvolutionSnapshotService,
    SnapshotIntegrityError,
)
from cockpit.services.observability_correlation import (
    AttemptOutcomeStatus,
    DurationSource,
    MetricSource,
    ProposalAttemptRecord,
    RunSkillUsageRecord,
    SkillUsageSource,
    record_proposal_attempt,
    record_run_skill_usage,
)
from cockpit.services.operational_signals import OperationalSignalService
from session_test_helpers import authenticate_client_via_bootstrap


def _setup_repo(tmp_path: Path) -> tuple[Database, CockpitRepository]:
    db = Database(tmp_path / "cockpit.db", migrations_dir=DEFAULT_MIGRATIONS_DIR)
    return db, CockpitRepository(db)


def _seed_project_and_envelope(
    repo: CockpitRepository,
    *,
    project_id: str = "prj_1",
    envelope_id: str = "env_1",
) -> None:
    repo.create_project(
        Project(
            id=project_id,
            name=f"Project {project_id}",
            north_star="Determinismo e observabilidade",
            source_root=str(Path(".")),
        )
    )
    repo.create_mission_envelope(
        MissionEnvelope(
            id=envelope_id,
            project_id=project_id,
            goal_id=f"goal_{envelope_id}",
            mission_id=f"msn_{envelope_id}",
            objective="Executar missão",
            base_ref="HEAD",
            status=MissionEnvelopeStatus.AUTHORIZED,
            authorized_by="tester",
            authorization_ref=f"auth_{envelope_id}",
            planning_verdict=PlanningVerdict.VALID,
        ),
        MissionEnvelopeTransition(
            envelope_id=envelope_id,
            from_status=None,
            to_status=MissionEnvelopeStatus.AUTHORIZED,
            actor="tester",
            decision_ref=f"auth_{envelope_id}",
            reason="seed",
        ),
    )


def _insert_egress_row(db: Database, decision: EgressDecision) -> None:
    with db.immediate_transaction() as conn:
        _insert_egress_decision(conn, decision)


def test_repository_readonly_queries_and_project_isolation(tmp_path: Path) -> None:
    db, repo = _setup_repo(tmp_path)
    _seed_project_and_envelope(repo, project_id="prj_1", envelope_id="env_1")
    repo.create_mission_envelope(
        MissionEnvelope(
            id="env_1b",
            project_id="prj_1",
            goal_id="goal_env_1b",
            mission_id="msn_env_1b",
            objective="Segundo envelope no mesmo projeto",
            base_ref="HEAD",
            status=MissionEnvelopeStatus.AUTHORIZED,
            authorized_by="tester",
            authorization_ref="auth_env_1b",
            planning_verdict=PlanningVerdict.VALID,
        ),
        MissionEnvelopeTransition(
            envelope_id="env_1b",
            from_status=None,
            to_status=MissionEnvelopeStatus.AUTHORIZED,
            actor="tester",
            decision_ref="auth_env_1b",
            reason="seed env_1b",
        ),
    )
    _seed_project_and_envelope(repo, project_id="prj_2", envelope_id="env_2")

    assert repo.list_proposal_attempts("prj_1") == []
    assert repo.list_egress_decisions("prj_1") == []
    assert repo.list_run_skill_usages("prj_1") == []

    repo.create_skill(
        Skill(
            id="sk_1",
            name="observability",
            description="Observability skill",
            body_markdown="# Observability",
            repo_url="https://github.com/example/skills",
            skill_path="skills/observability",
            commit_sha="a" * 40,
            content_hash="sha256:skill",
            license="MIT",
        )
    )
    att1 = record_proposal_attempt(
        db,
        ProposalAttemptRecord(
            attempt_id="prp_1",
            trace_id="trc_1",
            project_id="prj_1",
            mission_id="msn_env_1",
            envelope_id="env_1",
            outcome_status=AttemptOutcomeStatus.PROPOSAL_VALID,
            proposal_valid=True,
            adapter_name="opencode",
            duration_ms=120,
            duration_source=DurationSource.MEASURED,
            sanitized_error="secret-should-not-leak-in-snapshot",
        ),
    )
    record_proposal_attempt(
        db,
        ProposalAttemptRecord(
            attempt_id="prp_1b",
            trace_id="trc_1b",
            project_id="prj_1",
            mission_id="msn_env_1b",
            envelope_id="env_1b",
            outcome_status=AttemptOutcomeStatus.PROPOSAL_INVALID,
            proposal_valid=False,
            adapter_name="opencode",
        ),
    )
    record_proposal_attempt(
        db,
        ProposalAttemptRecord(
            attempt_id="prp_2",
            trace_id="trc_2",
            project_id="prj_2",
            mission_id="msn_env_2",
            envelope_id="env_2",
            outcome_status=AttemptOutcomeStatus.PROPOSAL_INVALID,
            proposal_valid=False,
            adapter_name="opencode",
        ),
    )
    _insert_egress_row(
        db,
        EgressDecision(
            decision_id="ed_1",
            envelope_id="env_1",
            package_hash="sha256:pkg1",
            mode=EgressMode.CLOUD_ALLOWLISTED,
            provider="google",
            model="gemini-2.5-pro",
            endpoint="https://generativelanguage.googleapis.com",
            purpose="proposal",
            operation="propose",
            authenticated_principal="user@example.com",
            allowed=True,
            reason_code="ok",
            execution_ref=att1.attempt_id,
            created_at="2026-12-18T15:00:00Z",
        ),
    )
    _insert_egress_row(
        db,
        EgressDecision(
            decision_id="ed_1b",
            envelope_id="env_1b",
            package_hash="sha256:pkg1b",
            mode=EgressMode.CLOUD_ALLOWLISTED,
            provider="google",
            model="gemini-2.5-pro",
            endpoint="https://generativelanguage.googleapis.com",
            purpose="proposal",
            operation="propose",
            allowed=False,
            reason_code="denied_test",
            execution_ref="prp_1b",
            created_at="2026-12-18T15:00:30Z",
        ),
    )
    _insert_egress_row(
        db,
        EgressDecision(
            decision_id="ed_2",
            envelope_id="env_2",
            package_hash="sha256:pkg2",
            mode=EgressMode.LOCAL_ONLY,
            provider="google",
            model="gemini-2.5-pro",
            endpoint="https://generativelanguage.googleapis.com",
            purpose="proposal",
            operation="propose",
            allowed=False,
            reason_code="local_only_mode",
            execution_ref="prp_2",
            created_at="2026-12-18T15:01:00Z",
        ),
    )
    record_run_skill_usage(
        db,
        RunSkillUsageRecord(
            id="rsu_1",
            trace_id="trc_1",
            envelope_id="env_1",
            attempt_id="prp_1",
            skill_id="sk_1",
            skill_name="observability",
            skill_commit_sha="a" * 40,
            skill_content_hash="sha256:skill",
            usage_source=SkillUsageSource.EXPLICIT_REQUEST,
        ),
    )

    record_run_skill_usage(
        db,
        RunSkillUsageRecord(
            id="rsu_1b",
            trace_id="trc_1b",
            envelope_id="env_1b",
            attempt_id="prp_1b",
            skill_id="sk_1",
            skill_name="observability",
            skill_commit_sha="a" * 40,
            skill_content_hash="sha256:skill",
            usage_source=SkillUsageSource.PACKAGE_RESOLVED,
        ),
    )

    p1_attempts = repo.list_proposal_attempts("prj_1")
    assert {a.attempt_id for a in p1_attempts} == {"prp_1", "prp_1b"}
    assert [a.attempt_id for a in repo.list_proposal_attempts("prj_1", envelope_id="env_1")] == ["prp_1"]
    assert [a.attempt_id for a in repo.list_proposal_attempts("prj_1", envelope_id="env_1b")] == ["prp_1b"]
    assert repo.list_proposal_attempts("prj_1", envelope_id="env_missing") == []

    p1_egress = repo.list_egress_decisions("prj_1")
    assert {d.decision_id for d in p1_egress} == {"ed_1", "ed_1b"}
    assert [d.decision_id for d in repo.list_egress_decisions("prj_1", envelope_id="env_1")] == ["ed_1"]
    assert p1_egress[0].reason_code in {"ok", "denied_test"}

    p1_skills = repo.list_run_skill_usages("prj_1")
    assert {s.id for s in p1_skills} == {"rsu_1", "rsu_1b"}
    assert [s.id for s in repo.list_run_skill_usages("prj_1", envelope_id="env_1b")] == ["rsu_1b"]


def test_operational_signals_rules_and_thresholds(tmp_path: Path) -> None:
    db, repo = _setup_repo(tmp_path)
    _seed_project_and_envelope(repo, project_id="prj_empty", envelope_id="env_empty")
    sig_svc = OperationalSignalService(repo)

    empty_report = sig_svc.analyze_project("prj_empty")
    assert [s.signal_code for s in empty_report.signals] == ["no_work_needed"]
    assert empty_report.coverage["proposal_attempts_evaluated"] == 0

    _seed_project_and_envelope(repo, project_id="prj_1", envelope_id="env_1")
    # Egress denied, blocked pre-egress, and human-rejected integration must NOT trigger signals
    record_proposal_attempt(
        db,
        ProposalAttemptRecord(
            attempt_id="prp_blk",
            trace_id="trc_blk",
            project_id="prj_1",
            mission_id="msn_env_1",
            envelope_id="env_1",
            outcome_status=AttemptOutcomeStatus.BLOCKED_PRE_EGRESS,
        ),
    )
    _insert_egress_row(
        db,
        EgressDecision(
            decision_id="ed_denied",
            envelope_id="env_1",
            package_hash="sha256:pkg",
            mode=EgressMode.LOCAL_ONLY,
            provider="google",
            model="gemini-2.5-pro",
            endpoint="https://generativelanguage.googleapis.com",
            purpose="proposal",
            operation="propose",
            allowed=False,
            reason_code="local_only_mode",
            execution_ref="prp_blk",
            created_at="2026-12-18T15:00:00Z",
        ),
    )
    with db.immediate_transaction() as conn:
        conn.execute(
            """
            INSERT INTO mission_executions (
                id, project_id, mission_id, envelope_id, base_commit_sha,
                termination_state, scope_allowed, patch_discarded, timed_out,
                final_status, started_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "exe_1",
                "prj_1",
                "msn_env_1",
                "env_1",
                "a" * 40,
                "termination_confirmed",
                1,
                0,
                0,
                MissionEnvelopeStatus.COMPLETED.value,
                "2026-12-18T15:00:00Z",
            ),
        )
        conn.execute(
            """
            INSERT INTO workspace_integrations (
                id, project_id, execution_id, envelope_id, status,
                patch_hash, expected_base_commit_sha, observed_head_sha,
                decided_by, rationale, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "int_1",
                "prj_1",
                "exe_1",
                "env_1",
                IntegrationStatus.REJECTED.value,
                "sha256:patch",
                "a" * 40,
                "a" * 40,
                "human",
                "rejeitado pelo revisor",
                "2026-12-18T15:00:00Z",
                "2026-12-18T15:00:00Z",
            ),
        )
    # 2 eligible attempts (< 3): must NOT trigger low_proposal_first_pass_rate or ndjson_unavailable
    for idx in range(2):
        record_proposal_attempt(
            db,
            ProposalAttemptRecord(
                attempt_id=f"prp_low_{idx}",
                trace_id=f"trc_low_{idx}",
                project_id="prj_1",
                mission_id="msn_env_1",
                envelope_id="env_1",
                outcome_status=AttemptOutcomeStatus.PROPOSAL_INVALID,
                proposal_valid=False,
                adapter_name="opencode",
                tokens_source=MetricSource.UNAVAILABLE,
                ndjson_step_count=1,
            ),
        )
    report_under_threshold = sig_svc.analyze_project("prj_1")
    assert [s.signal_code for s in report_under_threshold.signals] == ["no_work_needed"]

    # Add 3rd eligible attempt + multistep attempt (excluded from clean NDJSON sample) + orphan egress
    record_proposal_attempt(
        db,
        ProposalAttemptRecord(
            attempt_id="prp_low_2",
            trace_id="trc_low_2",
            project_id="prj_1",
            mission_id="msn_env_1",
            envelope_id="env_1",
            outcome_status=AttemptOutcomeStatus.PROPOSAL_INVALID,
            proposal_valid=False,
            adapter_name="opencode",
            tokens_source=MetricSource.UNAVAILABLE,
            ndjson_step_count=1,
        ),
    )
    record_proposal_attempt(
        db,
        ProposalAttemptRecord(
            attempt_id="prp_multi",
            trace_id="trc_multi",
            project_id="prj_1",
            mission_id="msn_env_1",
            envelope_id="env_1",
            outcome_status=AttemptOutcomeStatus.PROPOSAL_VALID,
            proposal_valid=True,
            adapter_name="opencode",
            tokens_source=MetricSource.UNAVAILABLE,
            ndjson_step_count=2,
        ),
    )
    _insert_egress_row(
        db,
        EgressDecision(
            decision_id="ed_orphan_1",
            envelope_id="env_1",
            package_hash="sha256:pkg",
            mode=EgressMode.CLOUD_ALLOWLISTED,
            provider="google",
            model="gemini-2.5-pro",
            endpoint="https://generativelanguage.googleapis.com",
            purpose="proposal",
            operation="propose",
            allowed=True,
            reason_code="ok",
            execution_ref="prp_missing",
            created_at="2026-12-18T15:02:00Z",
        ),
    )

    report = sig_svc.analyze_project("prj_1")
    by_code = {s.signal_code: s for s in report.signals}
    assert "egress_orphan_post_egress_detected" in by_code
    assert by_code["egress_orphan_post_egress_detected"].category == SignalCategory.REQUIRED_WORK
    assert by_code["egress_orphan_post_egress_detected"].severity == SignalSeverity.HIGH
    assert "low_proposal_first_pass_rate" in by_code
    assert by_code["low_proposal_first_pass_rate"].confidence == SignalConfidence.HEURISTIC
    assert "ndjson_telemetry_unavailable_high" in by_code
    assert by_code["ndjson_telemetry_unavailable_high"].frequency == 3


def test_snapshots_privacy_legacy_comparison_and_malformed_rejection(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db, repo = _setup_repo(tmp_path)
    _seed_project_and_envelope(repo, project_id="prj_1", envelope_id="env_1")

    record_proposal_attempt(
        db,
        ProposalAttemptRecord(
            attempt_id="prp_1",
            trace_id="trc_1",
            project_id="prj_1",
            mission_id="msn_env_1",
            envelope_id="env_1",
            outcome_status=AttemptOutcomeStatus.PROPOSAL_VALID,
            proposal_valid=True,
            adapter_name="opencode",
            sanitized_error="PRIVATE_ERROR_MUST_NOT_APPEAR",
        ),
    )
    _insert_egress_row(
        db,
        EgressDecision(
            decision_id="ed_1",
            envelope_id="env_1",
            package_hash="sha256:pkg",
            mode=EgressMode.CLOUD_ALLOWLISTED,
            provider="google",
            model="gemini-2.5-pro",
            endpoint="https://secret.endpoint.invalid/v1",
            purpose="proposal",
            operation="propose",
            authenticated_principal="secret-principal@corp",
            allowed=True,
            reason_code="ok",
            execution_ref="prp_1",
            created_at="2026-12-18T15:00:00Z",
        ),
    )

    # Insert a legacy 016-style snapshot (version 1) without 6.4D metrics or state keys
    legacy_snap = EvolutionSnapshot(
        id="evs_legacy_1",
        project_id="prj_1",
        version=1,
        actor="legacy",
        metrics={"decisions_total": 0, "envelopes_total": 1},
        state={"decisions": [], "mission_envelopes": []},
    )
    legacy_snap = legacy_snap.model_copy(update={"snapshot_hash": legacy_snap.compute_snapshot_hash()})
    with db.immediate_transaction() as conn:
        repo._insert_evolution_snapshot_row(conn, legacy_snap)  # noqa: SLF001

    snap_svc = EvolutionSnapshotService(repo)
    assert snap_svc.verify_snapshot("evs_legacy_1").id == "evs_legacy_1"

    new_snap = snap_svc.capture_snapshot("prj_1", actor="tester", label="v2")
    raw_state_json = json.dumps(new_snap.state)
    assert "PRIVATE_ERROR_MUST_NOT_APPEAR" not in raw_state_json
    assert "secret.endpoint.invalid" not in raw_state_json
    assert "secret-principal@corp" not in raw_state_json
    assert "proposal_attempts" in new_snap.state
    assert "egress_decisions" in new_snap.state
    assert "run_skill_usages" in new_snap.state

    comp = snap_svc.compare_snapshots("prj_1", "evs_legacy_1", new_snap.id)
    assert "attempts_total" in comp.uncomparable_metric_keys
    assert "attempts_total" not in comp.summary_deltas
    assert "proposal_attempts" not in comp.dimensions
    assert "decisions" in comp.dimensions

    # Simulate malformed metrics (None/bool) bypassing Pydantic -> SnapshotIntegrityError
    bad_snap = EvolutionSnapshot.model_construct(
        id="evs_bad",
        project_id="prj_1",
        version=3,
        label="",
        notes="",
        actor="tester",
        captured_at=new_snap.captured_at,
        snapshot_hash="",
        metrics={"decisions_total": None},
        state={"decisions": []},
    )
    bad_snap = bad_snap.model_copy(update={"snapshot_hash": bad_snap.compute_snapshot_hash()})
    monkeypatch.setattr(
        repo,
        "get_evolution_snapshot",
        lambda sid: bad_snap if sid == "evs_bad" else EvolutionSnapshotService(repo).repo.get_evolution_snapshot(sid),
    )
    orig_get = CockpitRepository.get_evolution_snapshot
    monkeypatch.setattr(
        repo,
        "get_evolution_snapshot",
        lambda sid: bad_snap if sid == "evs_bad" else orig_get(repo, sid),
    )
    with pytest.raises(SnapshotIntegrityError, match="Métrica inválida"):
        snap_svc.compare_snapshots("prj_1", "evs_legacy_1", "evs_bad")


    # Persisted bool (true) in SQLite metrics_json must raise SnapshotIntegrityError before lax coercion
    with db.immediate_transaction() as conn:
        conn.execute(
            """
            INSERT INTO evolution_snapshots (
                id, project_id, version, label, notes, actor,
                captured_at, snapshot_hash, metrics_json, state_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "evs_bool",
                "prj_1",
                4,
                "",
                "",
                "tester",
                new_snap.captured_at,
                "sha256:bool",
                '{"decisions_total": true}',
                '{"decisions": []}',
            ),
        )
    with pytest.raises(SnapshotIntegrityError, match="metrics_json inválido"):
        snap_svc.verify_snapshot("evs_bool")
    with pytest.raises(SnapshotIntegrityError, match="metrics_json inválido"):
        snap_svc.compare_snapshots("prj_1", "evs_legacy_1", "evs_bool")


def test_http_observability_route_and_existing_routes_compatibility(tmp_path: Path) -> None:
    db, repo = _setup_repo(tmp_path)
    _seed_project_and_envelope(repo, project_id="prj_1", envelope_id="env_1")
    app = create_app(db_path=tmp_path / "cockpit.db")
    client = authenticate_client_via_bootstrap(TestClient(app), app)

    res_missing = client.get("/api/projects/prj_missing/observability")
    assert res_missing.status_code == 404

    res_obs = client.get("/api/projects/prj_1/observability")
    assert res_obs.status_code == 200
    body = res_obs.json()
    assert body["project_id"] == "prj_1"
    assert body["attempts_total"] == 0
    assert body["proposal_first_pass_rate"] is None

    res_sig = client.get("/api/projects/prj_1/signals")
    assert res_sig.status_code == 200
    assert res_sig.json()["signals"][0]["signal_code"] == "no_work_needed"

    res_snap = client.post(
        "/api/projects/prj_1/evolution-snapshots",
        json={"actor": "tester", "label": "baseline"},
    )
    assert res_snap.status_code == 201
    res_snap2 = client.post(
        "/api/projects/prj_1/evolution-snapshots",
        json={"actor": "tester", "label": "v2"},
    )
    assert res_snap2.status_code == 201
    res_list = client.get("/api/projects/prj_1/evolution-snapshots")
    assert res_list.status_code == 200
    assert len(res_list.json()) == 2
    res_comp = client.get(
        "/api/projects/prj_1/evolution-snapshots/compare",
        params={"from_id": res_snap.json()["id"], "to_id": res_snap2.json()["id"]},
    )
    assert res_comp.status_code == 200
    assert res_comp.json()["uncomparable_metric_keys"] == []

    # Populate data and verify GET /observability with real attempts, egress, skills and NDJSON
    repo.create_skill(
        Skill(
            id="sk_http",
            name="http-obs",
            description="HTTP obs skill",
            body_markdown="# HTTP",
            repo_url="https://github.com/example/skills",
            skill_path="skills/http-obs",
            commit_sha="b" * 40,
            content_hash="sha256:http-skill",
            license="MIT",
        )
    )
    record_proposal_attempt(
        db,
        ProposalAttemptRecord(
            attempt_id="prp_http_1",
            trace_id="trc_http_1",
            project_id="prj_1",
            mission_id="msn_env_1",
            envelope_id="env_1",
            outcome_status=AttemptOutcomeStatus.PROPOSAL_VALID,
            proposal_valid=True,
            adapter_name="opencode",
            duration_ms=85,
            duration_source=DurationSource.MEASURED,
            tokens_in=150,
            tokens_out=40,
            tokens_source=MetricSource.PROVIDER_REPORTED,
            cost_usd=0.01,
            cost_source=MetricSource.PROVIDER_REPORTED,
            ndjson_step_count=1,
        ),
    )
    record_proposal_attempt(
        db,
        ProposalAttemptRecord(
            attempt_id="prp_http_2",
            trace_id="trc_http_2",
            project_id="prj_1",
            mission_id="msn_env_1",
            envelope_id="env_1",
            outcome_status=AttemptOutcomeStatus.PROPOSAL_INVALID,
            proposal_valid=False,
            adapter_name="opencode",
            duration_ms=115,
            duration_source=DurationSource.MEASURED,
            tokens_source=MetricSource.UNAVAILABLE,
            ndjson_step_count=1,
        ),
    )
    _insert_egress_row(
        db,
        EgressDecision(
            decision_id="ed_http_1",
            envelope_id="env_1",
            package_hash="sha256:pkg",
            mode=EgressMode.CLOUD_ALLOWLISTED,
            provider="google",
            model="gemini-2.5-pro",
            endpoint="https://generativelanguage.googleapis.com",
            purpose="proposal",
            operation="propose",
            allowed=True,
            reason_code="ok",
            execution_ref="prp_http_1",
            created_at="2026-12-18T15:10:00Z",
        ),
    )
    record_run_skill_usage(
        db,
        RunSkillUsageRecord(
            id="rsu_http_1",
            trace_id="trc_http_1",
            envelope_id="env_1",
            attempt_id="prp_http_1",
            skill_id="sk_http",
            skill_name="http-obs",
            skill_commit_sha="b" * 40,
            skill_content_hash="sha256:http-skill",
            usage_source=SkillUsageSource.EXPLICIT_REQUEST,
        ),
    )
    res_pop = client.get("/api/projects/prj_1/observability")
    assert res_pop.status_code == 200
    pop = res_pop.json()
    assert pop["attempts_total"] == 2
    assert pop["proposal_first_pass_rate"] == pytest.approx(0.5)
    assert pop["egress_allowed_count"] == 1
    assert pop["egress_orphan_post_egress_count"] == 0
    assert pop["ndjson_clean_exec_reported_count"] == 1
    assert pop["ndjson_clean_exec_unavailable_count"] == 1
    assert pop["tokens_in_total"] == 150
    assert pop["tokens_out_total"] == 40
    assert pop["cost_usd_total"] == pytest.approx(0.01)
    assert pop["latency_p50_ms"] == 85
    assert pop["latency_p95_ms"] == 115
    assert pop["skill_usage_count"] == 1
    assert pop["skill_usages"][0]["skill_id"] == "sk_http"
