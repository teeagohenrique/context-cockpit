"""Tests for Stage 6.4A — Observability correlation schema 020 and /execute handoff."""

from __future__ import annotations

import math
import os
import shutil
import sqlite3
import subprocess
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from cockpit.api.app import create_app
from cockpit.domain.enums import LifecycleState, MissionEnvelopeStatus, StageStatus
from cockpit.domain.models import CommandSpec, Decision, MissionExecutionRecord, Project, Stage
from cockpit.harness.win_appcontainer import (
    AppContainerConfig,
    AppContainerResult,
    ExecutionEvidence,
    PhaseStatus,
    TerminationState,
)
from cockpit.repositories.database import DEFAULT_MIGRATIONS_DIR, Database
from cockpit.repositories.store import CockpitRepository
from cockpit.services.mission_envelope import MissionEnvelopeService
from cockpit.services.mission_executor import (
    ExecutionPreconditionError,
    MissionExecutorService,
)
from cockpit.services.observability_correlation import (
    AttemptOutcomeStatus,
    DurationSource,
    ExecutionCorrelationClass,
    MetricSource,
    ObservabilityCorrelationError,
    ProposalAttemptRecord,
    RunSkillUsageRecord,
    SkillUsageSource,
    classify_execution_correlation,
    record_proposal_attempt,
    record_run_skill_usage,
)

SCHEMA_SQL_PATH = Path(__file__).resolve().parent.parent / "database" / "schema.sql"


def _init_git_repo(repo_dir: Path) -> str:
    repo_dir.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init"], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "ci@cockpit.local"], cwd=repo_dir, check=True)
    subprocess.run(["git", "config", "user.name", "Cockpit CI"], cwd=repo_dir, check=True)
    (repo_dir / "src").mkdir(exist_ok=True)
    (repo_dir / "src" / "app.py").write_text("print('base')\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo_dir, check=True, capture_output=True)
    return subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo_dir, text=True).strip()


def _base_config(tmp_path: Path) -> AppContainerConfig:
    return AppContainerConfig(
        python_exe=tmp_path / "python.exe",
        sandbox_root=tmp_path / "sandbox",
        timeout_seconds=15.0,
        active_process_limit=6,
        job_memory_limit_bytes=256 * 1024 * 1024,
    )


def _fake_harness_runner(tmp_path: Path):
    def _runner(
        config: AppContainerConfig,
        python_args: Sequence[str],
        *,
        working_subdir: str | None = None,
        pre_execution_hook: Callable[[Path], None] | None = None,
        post_execution_hook: Callable[[Path, AppContainerResult], None] | None = None,
    ) -> AppContainerResult:
        work_dir = tmp_path / "sandbox_run"
        if work_dir.exists():
            shutil.rmtree(work_dir)
        process_cwd = work_dir / (working_subdir or "cwd")
        work_dir.mkdir(parents=True, exist_ok=True)
        try:
            if pre_execution_hook is not None:
                pre_execution_hook(process_cwd)
            (process_cwd / "src" / "app.py").write_text("print('updated')\n", encoding="utf-8")
            res = AppContainerResult(
                exit_code=0,
                stdout="OK\n",
                stderr="",
                output_truncated=False,
                timed_out=False,
                termination_state=TerminationState.TERMINATION_CONFIRMED,
                evidence=ExecutionEvidence(
                    creation=PhaseStatus.VERIFIED,
                    identity=PhaseStatus.VERIFIED,
                    environment=PhaseStatus.VERIFIED,
                    filesystem=PhaseStatus.VERIFIED,
                    network=PhaseStatus.NOT_APPLICABLE,
                    termination=TerminationState.TERMINATION_CONFIRMED,
                    cleanup=PhaseStatus.VERIFIED,
                    capability_count=0,
                    token_capability_count=0,
                    token_is_app_container=True,
                ),
                cleanup_errors=(),
                profile_name="cockpit.ac.test",
                work_root=work_dir,
                cwd=process_cwd,
            )
            if post_execution_hook is not None:
                post_execution_hook(process_cwd, res)
            return res
        finally:
            if work_dir.exists():
                shutil.rmtree(work_dir, ignore_errors=True)

    return _runner


def _seed_authorized_envelope(
    tmp_path: Path,
    *,
    db_name: str = "obs.db",
) -> dict[str, object]:
    db_path = tmp_path / db_name
    db = Database(db_path, migrations_dir=DEFAULT_MIGRATIONS_DIR)
    repo = CockpitRepository(db)
    repo_dir = tmp_path / "repo"
    if not (repo_dir / ".git").exists():
        _init_git_repo(repo_dir)

    project = repo.create_project(Project(name="Obs", north_star="Correlação 6.4A"))
    repo.update_project_source_root(project.id, str(repo_dir))
    stage = repo.create_stage(
        Stage(
            project_id=project.id,
            title="Etapa 6.4A",
            objective="Testar correlação",
            status=StageStatus.ACTIVE,
        )
    )
    decision = repo.create_decision(
        Decision(
            project_id=project.id,
            stage_id=stage.id,
            statement="Autorizar execução",
            rationale="Teste 6.4A",
            author="lead",
            lifecycle_state=LifecycleState.APPROVED,
        )
    )
    env_service = MissionEnvelopeService(repo)
    envelope = env_service.create_envelope(
        project_id=project.id,
        goal_id="goal_64a",
        base_ref="HEAD",
        objective="Executar verificação segura",
        allowed_read_paths=["."],
        allowed_write_paths=["src"],
        forbidden_paths=[".env"],
        allowed_commands=[CommandSpec(executable="python.exe", argv=["-c", "pass"])],
        execution_policy_id="local_only",
        acceptance_criteria=["pytest pass"],
    )
    envelope = env_service.validate_envelope(envelope.id, actor="validator")
    auth_envelope = env_service.authorize_envelope(
        envelope.id,
        authorized_by="sovereign",
        authorization_ref=decision.id,
    )
    assert auth_envelope.status == MissionEnvelopeStatus.AUTHORIZED
    return {
        "db_path": db_path,
        "db": db,
        "repo": repo,
        "repo_dir": repo_dir,
        "project": project,
        "stage": stage,
        "decision": decision,
        "envelope": auth_envelope,
        "env_service": env_service,
    }


def _create_extra_authorized_envelope(
    seeded: dict[str, object],
    *,
    objective: str = "Outro envelope",
):
    env_service: MissionEnvelopeService = seeded["env_service"]  # type: ignore[assignment]
    project = seeded["project"]
    decision = seeded["decision"]
    env = env_service.create_envelope(
        project_id=project.id,  # type: ignore[attr-defined]
        goal_id="goal_64a",
        base_ref="HEAD",
        objective=objective,
        allowed_read_paths=["."],
        allowed_write_paths=["src"],
        forbidden_paths=[".env"],
        allowed_commands=[CommandSpec(executable="python.exe", argv=["-c", "pass"])],
        execution_policy_id="local_only",
        acceptance_criteria=["pytest pass"],
    )
    env = env_service.validate_envelope(env.id, actor="validator")
    return env_service.authorize_envelope(
        env.id,
        authorized_by="sovereign",
        authorization_ref=decision.id,  # type: ignore[attr-defined]
    )


def _insert_egress_decision(
    db: Database,
    *,
    decision_id: str,
    envelope_id: str,
    execution_ref: str,
    reason_code: str,
    allowed: int = 1,
) -> None:
    with db.transaction() as conn:
        conn.execute(
            """
            INSERT INTO egress_decisions (
                decision_id, mode, provider, model, endpoint, purpose, operation,
                envelope_id, execution_ref, authenticated_principal, authorization_ref,
                package_hash, allowed, reason_code, excluded_paths_json,
                secret_findings_count, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, datetime('now'))
            """,
            (
                decision_id,
                "cloud_allowlisted",
                "anthropic",
                "claude-sonnet-4-5",
                "https://api.anthropic.com/v1/messages",
                "code_proposal",
                "propose",
                envelope_id,
                execution_ref,
                "local_operator",
                f"auth_{decision_id}",
                "a" * 64,
                allowed,
                reason_code,
                "[]",
                0,
            ),
        )


def _insert_skill(
    db: Database,
    *,
    skill_id: str = "skl_1",
    name: str = "safe-refactor",
    commit_sha: str = "1111111111111111111111111111111111111111",
    content_hash: str = "2222222222222222222222222222222222222222222222222222222222222222",
) -> None:
    with db.transaction() as conn:
        conn.execute(
            """
            INSERT INTO skills (
                id, name, description, body_markdown, repo_url,
                skill_path, commit_sha, license, content_hash
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                skill_id,
                name,
                "Refatoração segura",
                "# Safe Refactor",
                "https://github.com/example/skills",
                "skills/safe-refactor/SKILL.md",
                commit_sha,
                "MIT",
                content_hash,
            ),
        )


def _auth_client(app: object) -> TestClient:
    client = TestClient(app)  # type: ignore[arg-type]
    code = app.state.session_manager.initial_bootstrap_code  # type: ignore[attr-defined]
    assert code is not None
    resp = client.get(f"/?bootstrap={code}", follow_redirects=False)
    assert resp.status_code == 303
    return client


def test_migration_19_to_20_and_fresh_schema_and_legacy_classification(tmp_path: Path) -> None:
    fresh_path = tmp_path / "fresh.db"
    conn = sqlite3.connect(fresh_path)
    conn.executescript(SCHEMA_SQL_PATH.read_text(encoding="utf-8"))
    version_fresh = conn.execute("PRAGMA user_version;").fetchone()[0]
    tables_fresh = {
        r[0]
        for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table';").fetchall()
    }
    cols_exec = {
        r[1] for r in conn.execute("PRAGMA table_info(mission_executions);").fetchall()
    }
    conn.close()
    assert version_fresh == 23
    assert {"proposal_attempts", "run_skill_usages"} <= tables_fresh
    assert {"proposal_attempt_id", "trace_id"} <= cols_exec

    up_path = tmp_path / "upgrade19.db"
    c19 = sqlite3.connect(up_path)
    c19.executescript(
        """
        CREATE TABLE mission_envelopes (id TEXT PRIMARY KEY);
        CREATE TABLE egress_decisions (id TEXT PRIMARY KEY, envelope_id TEXT, reason_code TEXT);
        CREATE TABLE skills (id TEXT PRIMARY KEY);
        CREATE TABLE mission_executions (
            id TEXT PRIMARY KEY,
            mission_id TEXT NOT NULL,
            envelope_id TEXT NOT NULL,
            project_id TEXT NOT NULL,
            base_commit_sha TEXT NOT NULL,
            final_status TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT (datetime('now'))
        );
        INSERT INTO mission_envelopes (id) VALUES ('env_leg');
        INSERT INTO mission_executions (
            id, mission_id, envelope_id, project_id, base_commit_sha, final_status
        ) VALUES ('exec_leg', 'mis_leg', 'env_leg', 'prj_1', 'abc123', 'completed');
        PRAGMA user_version = 19;
        """
    )
    c19.close()

    db = Database(up_path, migrations_dir=DEFAULT_MIGRATIONS_DIR)
    with db.connect() as c20:
        assert c20.execute("PRAGMA user_version;").fetchone()[0] == 23
        row = c20.execute(
            "SELECT id, proposal_attempt_id, trace_id FROM mission_executions WHERE id = 'exec_leg';"
        ).fetchone()
    assert row["proposal_attempt_id"] is None
    assert row["trace_id"] is None

    legacy_rec = MissionExecutionRecord(
        id="exec_leg",
        mission_id="mis_leg",
        envelope_id="env_leg",
        project_id="prj_1",
        base_commit_sha="abc123",
        final_status=MissionEnvelopeStatus.COMPLETED,
        proposal_attempt_id=None,
        trace_id=None,
    )
    assert classify_execution_correlation(legacy_rec) == ExecutionCorrelationClass.LEGACY_PRE_020


def test_append_only_triggers_block_update_and_delete(tmp_path: Path) -> None:
    seeded = _seed_authorized_envelope(tmp_path)
    db: Database = seeded["db"]  # type: ignore[assignment]
    env = seeded["envelope"]
    _insert_skill(db, skill_id="skl_ao")

    attempt = record_proposal_attempt(
        db,
        ProposalAttemptRecord(
            trace_id="trc_ao",
            envelope_id=env.id,  # type: ignore[attr-defined]
            project_id=env.project_id,  # type: ignore[attr-defined]
            mission_id=env.mission_id,  # type: ignore[attr-defined]
            outcome_status=AttemptOutcomeStatus.PROPOSAL_VALID,
            proposal_valid=1,
            duration_ms=10,
            duration_source=DurationSource.MEASURED,
        ),
    )
    usage = record_run_skill_usage(
        db,
        RunSkillUsageRecord(
            trace_id="trc_ao",
            envelope_id=env.id,  # type: ignore[attr-defined]
            attempt_id=attempt.attempt_id,
            skill_id="skl_ao",
            skill_name="safe-refactor",
            skill_commit_sha="1" * 40,
            skill_content_hash="2" * 64,
            usage_source=SkillUsageSource.EXPLICIT_REQUEST,
        ),
    )

    with db.connect() as conn:
        with pytest.raises(sqlite3.IntegrityError, match="append_only_violation"):
            conn.execute(
                "UPDATE proposal_attempts SET outcome_status = 'adapter_error' WHERE attempt_id = ?;",
                (attempt.attempt_id,),
            )
        with pytest.raises(sqlite3.IntegrityError, match="append_only_violation"):
            conn.execute(
                "DELETE FROM proposal_attempts WHERE attempt_id = ?;",
                (attempt.attempt_id,),
            )
        with pytest.raises(sqlite3.IntegrityError, match="append_only_violation"):
            conn.execute(
                "UPDATE run_skill_usages SET skill_name = 'hacked' WHERE id = ?;",
                (usage.id,),
            )
        with pytest.raises(sqlite3.IntegrityError, match="append_only_violation"):
            conn.execute(
                "DELETE FROM run_skill_usages WHERE id = ?;",
                (usage.id,),
            )


def test_checks_proposal_valid_duration_and_metrics_fail_closed(tmp_path: Path) -> None:
    seeded = _seed_authorized_envelope(tmp_path)
    db: Database = seeded["db"]  # type: ignore[assignment]
    env = seeded["envelope"]

    for valid_val, status in (
        (None, AttemptOutcomeStatus.BLOCKED_PRE_EGRESS),
        (0, AttemptOutcomeStatus.PROPOSAL_INVALID),
        (1, AttemptOutcomeStatus.PROPOSAL_VALID),
    ):
        rec = record_proposal_attempt(
            db,
            ProposalAttemptRecord(
                trace_id="trc_chk",
                envelope_id=env.id,  # type: ignore[attr-defined]
                project_id=env.project_id,  # type: ignore[attr-defined]
                mission_id=env.mission_id,  # type: ignore[attr-defined]
                outcome_status=status,
                proposal_valid=valid_val,
                duration_ms=None,
                duration_source=DurationSource.UNAVAILABLE,
            ),
        )
        assert rec.proposal_valid == valid_val

    with pytest.raises(ValueError):
        ProposalAttemptRecord(
            trace_id="trc_bad",
            envelope_id=env.id,  # type: ignore[attr-defined]
            project_id=env.project_id,  # type: ignore[attr-defined]
            mission_id=env.mission_id,  # type: ignore[attr-defined]
            outcome_status=AttemptOutcomeStatus.PROPOSAL_VALID,
            proposal_valid=2,
        )

    with pytest.raises(ValueError):
        ProposalAttemptRecord(
            trace_id="trc_bad_dur",
            envelope_id=env.id,  # type: ignore[attr-defined]
            project_id=env.project_id,  # type: ignore[attr-defined]
            mission_id=env.mission_id,  # type: ignore[attr-defined]
            outcome_status=AttemptOutcomeStatus.ADAPTER_ERROR,
            duration_ms=None,
            duration_source=DurationSource.MEASURED,
        )

    with pytest.raises(ValueError):
        ProposalAttemptRecord(
            trace_id="trc_bad_tok",
            envelope_id=env.id,  # type: ignore[attr-defined]
            project_id=env.project_id,  # type: ignore[attr-defined]
            mission_id=env.mission_id,  # type: ignore[attr-defined]
            outcome_status=AttemptOutcomeStatus.PROPOSAL_VALID,
            proposal_valid=1,
            tokens_in=10,
            tokens_source=MetricSource.UNAVAILABLE,
        )

    with pytest.raises(ValueError):
        ProposalAttemptRecord(
            trace_id="trc_neg_tok",
            envelope_id=env.id,  # type: ignore[attr-defined]
            project_id=env.project_id,  # type: ignore[attr-defined]
            mission_id=env.mission_id,  # type: ignore[attr-defined]
            outcome_status=AttemptOutcomeStatus.PROPOSAL_VALID,
            proposal_valid=1,
            tokens_in=-1,
            tokens_source=MetricSource.PROVIDER_REPORTED,
        )

    with pytest.raises(ValueError):
        ProposalAttemptRecord(
            trace_id="trc_nan_cost",
            envelope_id=env.id,  # type: ignore[attr-defined]
            project_id=env.project_id,  # type: ignore[attr-defined]
            mission_id=env.mission_id,  # type: ignore[attr-defined]
            outcome_status=AttemptOutcomeStatus.PROPOSAL_VALID,
            proposal_valid=1,
            cost_usd=math.nan,
            cost_source=MetricSource.PROVIDER_REPORTED,
        )

    with db.connect() as conn, pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            """
            INSERT INTO proposal_attempts (
                attempt_id, trace_id, envelope_id, attempt_number,
                project_id, mission_id, outcome_status, proposal_valid,
                duration_ms, duration_source
            ) VALUES ('prp_sql_bad', 'trc_1', ?, 99, ?, ?, 'proposal_valid', 2, NULL, 'unavailable')
            """,
            (env.id, env.project_id, env.mission_id),  # type: ignore[attr-defined]
        )


def test_attempt_number_sequential_and_concurrent_allocation(tmp_path: Path) -> None:
    seeded = _seed_authorized_envelope(tmp_path)
    db: Database = seeded["db"]  # type: ignore[assignment]
    env = seeded["envelope"]

    first = record_proposal_attempt(
        db,
        ProposalAttemptRecord(
            trace_id="trc_seq",
            envelope_id=env.id,  # type: ignore[attr-defined]
            project_id=env.project_id,  # type: ignore[attr-defined]
            mission_id=env.mission_id,  # type: ignore[attr-defined]
            outcome_status=AttemptOutcomeStatus.ADAPTER_ERROR,
        ),
    )
    second = record_proposal_attempt(
        db,
        ProposalAttemptRecord(
            trace_id="trc_seq",
            envelope_id=env.id,  # type: ignore[attr-defined]
            project_id=env.project_id,  # type: ignore[attr-defined]
            mission_id=env.mission_id,  # type: ignore[attr-defined]
            outcome_status=AttemptOutcomeStatus.PROPOSAL_VALID,
            proposal_valid=1,
        ),
    )
    assert (first.attempt_number, second.attempt_number) == (1, 2)

    def _worker(_idx: int) -> int:
        rec = record_proposal_attempt(
            db,
            ProposalAttemptRecord(
                trace_id="trc_seq",
                envelope_id=env.id,  # type: ignore[attr-defined]
                project_id=env.project_id,  # type: ignore[attr-defined]
                mission_id=env.mission_id,  # type: ignore[attr-defined]
                outcome_status=AttemptOutcomeStatus.PROPOSAL_VALID,
                proposal_valid=1,
            ),
        )
        return rec.attempt_number  # type: ignore[return-value]

    with ThreadPoolExecutor(max_workers=6) as pool:
        numbers = list(pool.map(_worker, range(6)))

    assert sorted(numbers) == [3, 4, 5, 6, 7, 8]


def test_egress_decision_link_validation(tmp_path: Path) -> None:
    seeded = _seed_authorized_envelope(tmp_path)
    db: Database = seeded["db"]  # type: ignore[assignment]
    env = seeded["envelope"]
    other_env = _create_extra_authorized_envelope(seeded, objective="Outro envelope")

    _insert_egress_decision(
        db,
        decision_id="ed_policy_1",
        envelope_id=env.id,  # type: ignore[attr-defined]
        execution_ref="prp_ed_ok",
        reason_code="policy_allowed",
    )
    _insert_egress_decision(
        db,
        decision_id="ed_sealed_1",
        envelope_id=env.id,  # type: ignore[attr-defined]
        execution_ref="prp_ed_ok",
        reason_code="seal_verified_consumed",
    )
    _insert_egress_decision(
        db,
        decision_id="ed_other_env",
        envelope_id=other_env.id,
        execution_ref="prp_ed_other",
        reason_code="policy_allowed",
    )

    with pytest.raises(ObservabilityCorrelationError, match="inexistente"):
        record_proposal_attempt(
            db,
            ProposalAttemptRecord(
                attempt_id="prp_ed_missing",
                trace_id="trc_ed1",
                envelope_id=env.id,  # type: ignore[attr-defined]
                project_id=env.project_id,  # type: ignore[attr-defined]
                mission_id=env.mission_id,  # type: ignore[attr-defined]
                outcome_status=AttemptOutcomeStatus.PROPOSAL_VALID,
                proposal_valid=1,
                policy_egress_decision_id="ed_missing",
            ),
        )

    with pytest.raises(ObservabilityCorrelationError, match="diverge"):
        record_proposal_attempt(
            db,
            ProposalAttemptRecord(
                attempt_id="prp_ed_other",
                trace_id="trc_ed2",
                envelope_id=env.id,  # type: ignore[attr-defined]
                project_id=env.project_id,  # type: ignore[attr-defined]
                mission_id=env.mission_id,  # type: ignore[attr-defined]
                outcome_status=AttemptOutcomeStatus.PROPOSAL_VALID,
                proposal_valid=1,
                policy_egress_decision_id="ed_other_env",
            ),
        )

    with pytest.raises(ValueError, match="policy_egress_decision_id"):
        record_proposal_attempt(
            db,
            ProposalAttemptRecord(
                attempt_id="prp_ed_ok",
                trace_id="trc_ed3",
                envelope_id=env.id,  # type: ignore[attr-defined]
                project_id=env.project_id,  # type: ignore[attr-defined]
                mission_id=env.mission_id,  # type: ignore[attr-defined]
                outcome_status=AttemptOutcomeStatus.PROPOSAL_VALID,
                proposal_valid=1,
                sealed_egress_decision_id="ed_sealed_1",
            ),
        )

    ok = record_proposal_attempt(
        db,
        ProposalAttemptRecord(
            attempt_id="prp_ed_ok",
            trace_id="trc_ed_ok",
            envelope_id=env.id,  # type: ignore[attr-defined]
            project_id=env.project_id,  # type: ignore[attr-defined]
            mission_id=env.mission_id,  # type: ignore[attr-defined]
            outcome_status=AttemptOutcomeStatus.PROPOSAL_VALID,
            proposal_valid=1,
            policy_egress_decision_id="ed_policy_1",
            sealed_egress_decision_id="ed_sealed_1",
        ),
    )
    assert ok.policy_egress_decision_id == "ed_policy_1"
    assert ok.sealed_egress_decision_id == "ed_sealed_1"

    with pytest.raises(ObservabilityCorrelationError, match="diverge"):
        record_proposal_attempt(
            db,
            ProposalAttemptRecord(
                attempt_id="prp_ed_dup",
                trace_id="trc_ed_dup",
                envelope_id=env.id,  # type: ignore[attr-defined]
                project_id=env.project_id,  # type: ignore[attr-defined]
                mission_id=env.mission_id,  # type: ignore[attr-defined]
                outcome_status=AttemptOutcomeStatus.PROPOSAL_VALID,
                proposal_valid=1,
                policy_egress_decision_id="ed_policy_1",
            ),
        )


def test_run_skill_usages_snapshot_consistency_and_partial_unique_indexes(tmp_path: Path) -> None:
    seeded = _seed_authorized_envelope(tmp_path)
    db: Database = seeded["db"]  # type: ignore[assignment]
    env = seeded["envelope"]
    _insert_skill(db, skill_id="skl_1", name="orig-name", commit_sha="a" * 40, content_hash="b" * 64)

    attempt = record_proposal_attempt(
        db,
        ProposalAttemptRecord(
            trace_id="trc_rsu",
            envelope_id=env.id,  # type: ignore[attr-defined]
            project_id=env.project_id,  # type: ignore[attr-defined]
            mission_id=env.mission_id,  # type: ignore[attr-defined]
            outcome_status=AttemptOutcomeStatus.PROPOSAL_VALID,
            proposal_valid=1,
        ),
    )

    usage = record_run_skill_usage(
        db,
        RunSkillUsageRecord(
            trace_id="trc_rsu",
            envelope_id=env.id,  # type: ignore[attr-defined]
            attempt_id=attempt.attempt_id,
            skill_id="skl_1",
            skill_name="orig-name",
            skill_commit_sha="a" * 40,
            skill_content_hash="b" * 64,
            usage_source=SkillUsageSource.EXPLICIT_REQUEST,
        ),
    )

    with db.transaction() as conn:
        conn.execute(
            "UPDATE skills SET name = 'new-name', commit_sha = ? WHERE id = 'skl_1';",
            ("c" * 40,),
        )

    with db.connect() as conn:
        snap = conn.execute(
            "SELECT skill_name, skill_commit_sha, skill_content_hash FROM run_skill_usages WHERE id = ?;",
            (usage.id,),
        ).fetchone()
    assert (snap["skill_name"], snap["skill_commit_sha"], snap["skill_content_hash"]) == (
        "orig-name",
        "a" * 40,
        "b" * 64,
    )

    with pytest.raises(ValueError, match="trace_id"):
        record_run_skill_usage(
            db,
            RunSkillUsageRecord(
                trace_id="trc_wrong",
                envelope_id=env.id,  # type: ignore[attr-defined]
                attempt_id=attempt.attempt_id,
                skill_id="skl_1",
                skill_name="orig-name",
                skill_commit_sha="a" * 40,
                skill_content_hash="b" * 64,
                usage_source=SkillUsageSource.EXPLICIT_REQUEST,
            ),
        )

    with pytest.raises(sqlite3.IntegrityError):
        record_run_skill_usage(
            db,
            RunSkillUsageRecord(
                trace_id="trc_rsu",
                envelope_id=env.id,  # type: ignore[attr-defined]
                attempt_id=attempt.attempt_id,
                skill_id="skl_1",
                skill_name="orig-name",
                skill_commit_sha="a" * 40,
                skill_content_hash="b" * 64,
                usage_source=SkillUsageSource.EXPLICIT_REQUEST,
            ),
        )

    executor = MissionExecutorService(
        seeded["repo"],  # type: ignore[arg-type]
        harness_runner=_fake_harness_runner(tmp_path),
    )
    exec_rec = executor.execute_envelope(
        env.id,  # type: ignore[attr-defined]
        repo_root=seeded["repo_dir"],  # type: ignore[arg-type]
        appcontainer_config=_base_config(tmp_path),
        python_args=["-c", "pass"],
        trace_id="trc_exec_only",
    )
    assert exec_rec.final_status == MissionEnvelopeStatus.COMPLETED

    record_run_skill_usage(
        db,
        RunSkillUsageRecord(
            trace_id="trc_exec_only",
            envelope_id=env.id,  # type: ignore[attr-defined]
            execution_id=exec_rec.id,
            skill_id="skl_1",
            skill_name="orig-name",
            skill_commit_sha="a" * 40,
            skill_content_hash="b" * 64,
            usage_source=SkillUsageSource.PACKAGE_RESOLVED,
        ),
    )
    with pytest.raises(sqlite3.IntegrityError):
        record_run_skill_usage(
            db,
            RunSkillUsageRecord(
                trace_id="trc_exec_only",
                envelope_id=env.id,  # type: ignore[attr-defined]
                execution_id=exec_rec.id,
                skill_id="skl_1",
                skill_name="orig-name",
                skill_commit_sha="a" * 40,
                skill_content_hash="b" * 64,
                usage_source=SkillUsageSource.PACKAGE_RESOLVED,
            ),
        )


def test_execute_handoff_service_and_http_validation_and_retrocompatibility(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seeded = _seed_authorized_envelope(tmp_path)
    db: Database = seeded["db"]  # type: ignore[assignment]
    repo: CockpitRepository = seeded["repo"]  # type: ignore[assignment]
    repo_dir: Path = seeded["repo_dir"]  # type: ignore[assignment]
    env = seeded["envelope"]

    valid_attempt = record_proposal_attempt(
        db,
        ProposalAttemptRecord(
            trace_id="trc_valid_1",
            envelope_id=env.id,  # type: ignore[attr-defined]
            project_id=env.project_id,  # type: ignore[attr-defined]
            mission_id=env.mission_id,  # type: ignore[attr-defined]
            outcome_status=AttemptOutcomeStatus.PROPOSAL_VALID,
            proposal_valid=1,
        ),
    )
    invalid_attempt = record_proposal_attempt(
        db,
        ProposalAttemptRecord(
            trace_id="trc_invalid_1",
            envelope_id=env.id,  # type: ignore[attr-defined]
            project_id=env.project_id,  # type: ignore[attr-defined]
            mission_id=env.mission_id,  # type: ignore[attr-defined]
            outcome_status=AttemptOutcomeStatus.PROPOSAL_INVALID,
            proposal_valid=0,
        ),
    )

    executor = MissionExecutorService(
        repo,
        harness_runner=_fake_harness_runner(tmp_path),
    )

    with pytest.raises(ExecutionPreconditionError, match="proposal_valid=1"):
        executor.execute_envelope(
            env.id,  # type: ignore[attr-defined]
            repo_root=repo_dir,
            appcontainer_config=_base_config(tmp_path),
            python_args=["-c", "pass"],
            proposal_attempt_id=invalid_attempt.attempt_id,
        )
    assert repo.list_mission_executions(project_id=env.project_id) == []  # type: ignore[attr-defined]

    with pytest.raises(ExecutionPreconditionError, match="trace_id"):
        executor.execute_envelope(
            env.id,  # type: ignore[attr-defined]
            repo_root=repo_dir,
            appcontainer_config=_base_config(tmp_path),
            python_args=["-c", "pass"],
            proposal_attempt_id=valid_attempt.attempt_id,
            trace_id="trc_mismatch",
        )
    assert repo.list_mission_executions(project_id=env.project_id) == []  # type: ignore[attr-defined]

    other_env = _create_extra_authorized_envelope(seeded, objective="Outro")
    with pytest.raises(ExecutionPreconditionError, match="envelope"):
        executor.execute_envelope(
            other_env.id,
            repo_root=repo_dir,
            appcontainer_config=_base_config(tmp_path),
            python_args=["-c", "pass"],
            proposal_attempt_id=valid_attempt.attempt_id,
        )
    assert repo.list_mission_executions(project_id=env.project_id) == []  # type: ignore[attr-defined]

    correlated = executor.execute_envelope(
        env.id,  # type: ignore[attr-defined]
        repo_root=repo_dir,
        appcontainer_config=_base_config(tmp_path),
        python_args=["-c", "pass"],
        proposal_attempt_id=valid_attempt.attempt_id,
    )
    assert correlated.final_status == MissionEnvelopeStatus.COMPLETED
    assert correlated.proposal_attempt_id == valid_attempt.attempt_id
    assert correlated.trace_id == "trc_valid_1"
    assert classify_execution_correlation(correlated) == ExecutionCorrelationClass.CORRELATED

    direct_with_trace = executor.execute_envelope(
        other_env.id,
        repo_root=repo_dir,
        appcontainer_config=_base_config(tmp_path),
        python_args=["-c", "pass"],
        trace_id="trc_direct_only",
    )
    assert direct_with_trace.proposal_attempt_id is None
    assert direct_with_trace.trace_id == "trc_direct_only"
    assert (
        classify_execution_correlation(direct_with_trace)
        == ExecutionCorrelationClass.UNCORRELATED_DIRECT
    )

    monkeypatch.setenv("COCKPIT_HARNESS_ENABLED", "1")
    monkeypatch.setattr("cockpit.api.l3_routes.os", SimpleNamespace(name="nt", environ=os.environ))
    monkeypatch.setenv("COCKPIT_PYTHON_EXE", str(tmp_path / "python.exe"))
    monkeypatch.setenv("COCKPIT_SANDBOX_ROOT", str(tmp_path / "sandbox"))

    app = create_app(db_path=str(seeded["db_path"]))
    app.state.l3_executor = executor
    client = _auth_client(app)

    env3 = _create_extra_authorized_envelope(seeded, objective="HTTP handoff")
    bad_http_attempt = record_proposal_attempt(
        db,
        ProposalAttemptRecord(
            trace_id="trc_http_bad",
            envelope_id=env3.id,
            project_id=env.project_id,  # type: ignore[attr-defined]
            mission_id=env.mission_id,  # type: ignore[attr-defined]
            outcome_status=AttemptOutcomeStatus.PROPOSAL_INVALID,
            proposal_valid=0,
        ),
    )
    resp_bad = client.post(
        f"/api/envelopes/{env3.id}/execute",
        json={
            "repo_root": str(repo_dir),
            "python_args": ["-c", "pass"],
            "proposal_attempt_id": bad_http_attempt.attempt_id,
        },
    )
    assert resp_bad.status_code == 409

    ok_http_attempt = record_proposal_attempt(
        db,
        ProposalAttemptRecord(
            trace_id="trc_http_ok",
            envelope_id=env3.id,
            project_id=env.project_id,  # type: ignore[attr-defined]
            mission_id=env.mission_id,  # type: ignore[attr-defined]
            outcome_status=AttemptOutcomeStatus.PROPOSAL_VALID,
            proposal_valid=1,
        ),
    )
    resp_ok = client.post(
        f"/api/envelopes/{env3.id}/execute",
        json={
            "repo_root": str(repo_dir),
            "python_args": ["-c", "pass"],
            "proposal_attempt_id": ok_http_attempt.attempt_id,
        },
    )
    assert resp_ok.status_code == 200
    payload = resp_ok.json()
    assert payload["final_status"] == MissionEnvelopeStatus.COMPLETED.value
    assert payload["proposal_attempt_id"] == ok_http_attempt.attempt_id
    assert payload["trace_id"] == "trc_http_ok"
