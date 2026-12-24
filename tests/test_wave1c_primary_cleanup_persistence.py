"""Testes da Onda 1C (AUD-005): migration SQLite v22 e persistência de primary_cleanup_status."""

from __future__ import annotations

import re
import shutil
import sqlite3
import subprocess
from collections.abc import Callable, Sequence
from pathlib import Path

import pytest

from cockpit.domain.enums import (
    GovernanceVerdict,
    LifecycleState,
    MissionEnvelopeStatus,
    StageStatus,
)
from cockpit.domain.models import (
    CommandSpec,
    Decision,
    MissionEnvelope,
    MissionEnvelopeTransition,
    MissionExecutionRecord,
    Project,
    Stage,
    classify_interrupted_verdict,
    utc_now_iso,
)
from cockpit.harness.win_appcontainer import (
    AppContainerConfig,
    AppContainerResult,
    ExecutionEvidence,
    PhaseStatus,
    TerminationState,
)
from cockpit.repositories.database import DEFAULT_MIGRATIONS_DIR, DEFAULT_SCHEMA_PATH, Database
from cockpit.repositories.store import CockpitRepository
from cockpit.services.mission_envelope import MissionEnvelopeService
from cockpit.services.mission_executor import MissionExecutorService


def _copy_migrations_up_to(dest_dir: Path, max_version: int) -> None:
    dest_dir.mkdir(parents=True, exist_ok=True)
    for mig in sorted(DEFAULT_MIGRATIONS_DIR.glob("*.sql")):
        prefix = mig.name.split("_", 1)[0]
        if prefix.isdigit() and int(prefix) <= max_version:
            shutil.copy2(mig, dest_dir / mig.name)


def _write_v21_schema(dest_path: Path) -> Path:
    schema_text = DEFAULT_SCHEMA_PATH.read_text(encoding="utf-8")
    schema_v21 = re.sub(
        r"PRAGMA user_version = \d+;",
        "PRAGMA user_version = 21;",
        schema_text.replace(
            "    trace_id TEXT NULL,\n"
            "    primary_cleanup_status TEXT NULL\n"
            "        CHECK (primary_cleanup_status IS NULL OR primary_cleanup_status IN ('verified', 'failed'))\n",
            "    trace_id TEXT NULL\n",
        ),
    )
    assert "primary_cleanup_status" not in schema_v21
    assert "PRAGMA user_version = 21;" in schema_v21
    dest_path.write_text(schema_v21, encoding="utf-8")
    return dest_path


def _seed_project_and_envelope(repo: CockpitRepository) -> tuple[str, MissionEnvelope]:
    project = repo.create_project(Project(name="Wave 1C", north_star="Testar v22"))
    stage = repo.create_stage(
        Stage(
            project_id=project.id,
            title="Etapa 1C",
            objective="Testar primary_cleanup_status",
            status=StageStatus.ACTIVE,
        )
    )
    decision = repo.create_decision(
        Decision(
            project_id=project.id,
            stage_id=stage.id,
            statement="Aprovação",
            rationale="Teste",
            author="lead",
            lifecycle_state=LifecycleState.APPROVED,
        )
    )
    env_svc = MissionEnvelopeService(repo)
    env = env_svc.create_envelope(
        project_id=project.id,
        goal_id="goal_1c",
        base_ref="HEAD",
        objective="Atualizar src/app.py",
        allowed_read_paths=["."],
        allowed_write_paths=["src"],
        forbidden_paths=["README.md"],
        allowed_commands=[CommandSpec(executable="python.exe", argv=["-c", "pass"])],
        retry_budget=0,
        stop_conditions=[],
        execution_policy_id="local_only",
        acceptance_criteria=["pytest pass"],
        resource_budget={},
    )
    env = env_svc.validate_envelope(env.id, actor="validator")
    env = env_svc.authorize_envelope(
        env.id,
        authorized_by="lead",
        authorization_ref=decision.id,
    )
    return project.id, env


def _claim_and_finalize(
    repo: CockpitRepository,
    *,
    project_id: str,
    env: MissionEnvelope,
    primary_cleanup_status: str,
    verdict: GovernanceVerdict,
    error_message: str,
) -> MissionExecutionRecord:
    now = utc_now_iso()
    dispatch_transition = MissionEnvelopeTransition(
        envelope_id=env.id,
        from_status=MissionEnvelopeStatus.AUTHORIZED,
        to_status=MissionEnvelopeStatus.DISPATCHED,
        actor="tester",
        decision_ref=env.authorization_ref,
        reason="dispatch",
        recorded_at=now,
    )
    initial_rec = MissionExecutionRecord(
        mission_id=env.mission_id,
        envelope_id=env.id,
        project_id=project_id,
        base_commit_sha="deadbeef",
        termination_state=TerminationState.TERMINATION_UNCONFIRMED.value,
        final_status=MissionEnvelopeStatus.DISPATCHED,
        started_at=now,
    )
    _, claimed = repo.claim_mission_execution_atomic(
        env.id,
        expected_envelope_hash=env.envelope_hash,
        transition=dispatch_transition,
        record=initial_rec,
    )
    interrupt_transition = MissionEnvelopeTransition(
        envelope_id=env.id,
        from_status=MissionEnvelopeStatus.DISPATCHED,
        to_status=MissionEnvelopeStatus.INTERRUPTED,
        actor="tester",
        decision_ref=env.authorization_ref,
        reason=error_message,
        recorded_at=now,
    )
    finalized_rec = claimed.model_copy(
        update={
            "final_status": MissionEnvelopeStatus.INTERRUPTED,
            "scope_allowed": False,
            "patch_discarded": True,
            "termination_state": TerminationState.TERMINATION_CONFIRMED.value,
            "violations": [{"code": "scope_violation", "rel_path": "README.md", "reason": "forbidden_path"}],
            "primary_cleanup_status": primary_cleanup_status,
            "error_message": error_message,
            "finished_at": now,
            "governance_verdict": verdict,
        }
    )
    return repo.finalize_mission_execution_atomic(
        finalized_rec,
        transition=interrupt_transition,
    )


def test_v21_to_v22_migration_and_idempotency(tmp_path: Path) -> None:
    migs_v21 = tmp_path / "migs_v21"
    _copy_migrations_up_to(migs_v21, 21)
    schema_v21 = _write_v21_schema(tmp_path / "schema_v21.sql")

    db_path = tmp_path / "upgrade.db"
    db_v21 = Database(db_path, schema_path=schema_v21, migrations_dir=migs_v21)
    repo_v21 = CockpitRepository(db_v21)
    project_id, env = _seed_project_and_envelope(repo_v21)

    with sqlite3.connect(db_path) as conn:
        assert conn.execute("PRAGMA user_version;").fetchone()[0] == 21
        conn.execute(
            """
            INSERT INTO mission_executions (
                id, mission_id, envelope_id, project_id, base_commit_sha,
                termination_state, final_status, scope_allowed, patch_discarded,
                violations_json, started_at
            ) VALUES (
                'exec_v21', 'goal_1c', ?, ?, 'deadbeef',
                'termination_confirmed', 'interrupted', 0, 1,
                '[{"code": "scope_violation", "rel_path": "README.md", "reason": "forbidden_path"}]', '2026-01-01T00:00:00Z'
            );
            """,
            (env.id, project_id),
        )
        conn.commit()

    # Aplica migration 022/023 real
    db_v23 = Database(db_path)
    with db_v23.transaction() as conn:
        assert conn.execute("PRAGMA user_version;").fetchone()[0] == 23
        cols = {
            row["name"]
            for row in conn.execute("PRAGMA table_info(mission_executions);").fetchall()
        }
        assert "primary_cleanup_status" in cols

    # Reabertura deve ser idempotente
    db_reopened = Database(db_path)
    with db_reopened.transaction() as conn:
        assert conn.execute("PRAGMA user_version;").fetchone()[0] == 23

    # Linha legada v21 continua legível com primary_cleanup_status=None e veredito DENY
    repo_v22 = CockpitRepository(db_reopened)
    legacy = repo_v22.get_mission_execution("exec_v21")
    assert legacy is not None
    assert legacy.primary_cleanup_status is None
    assert legacy.governance_verdict == GovernanceVerdict.DENY

    # CHECK constraint rejeita valores fora de ('verified', 'failed', NULL)
    with sqlite3.connect(db_path) as conn, pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            """
            INSERT INTO mission_executions (
                id, mission_id, envelope_id, project_id, base_commit_sha,
                termination_state, final_status, started_at, primary_cleanup_status
            ) VALUES (
                'exec_bad', 'goal_1c', ?, ?, 'deadbeef',
                'termination_confirmed', 'interrupted', '2026-01-01T00:00:00Z', 'unknown'
            );
            """,
            (env.id, project_id),
        )


def test_v22_migration_rollback_on_failure(tmp_path: Path) -> None:
    migs_broken = tmp_path / "migs_broken"
    _copy_migrations_up_to(migs_broken, 21)
    schema_v21 = _write_v21_schema(tmp_path / "schema_v21.sql")

    db_path = tmp_path / "rollback.db"
    Database(db_path, schema_path=schema_v21, migrations_dir=migs_broken)

    (migs_broken / "022_broken.sql").write_text(
        """
        ALTER TABLE mission_executions ADD COLUMN primary_cleanup_status TEXT NULL;
        SELECT * FROM tabela_que_nao_existe_para_forcar_rollback;
        PRAGMA user_version = 22;
        """,
        encoding="utf-8",
    )

    with pytest.raises(sqlite3.Error):
        Database(db_path, schema_path=schema_v21, migrations_dir=migs_broken)

    with sqlite3.connect(db_path) as conn:
        assert conn.execute("PRAGMA user_version;").fetchone()[0] == 21
        cols = {
            row[1] for row in conn.execute("PRAGMA table_info(mission_executions);").fetchall()
        }
        assert "primary_cleanup_status" not in cols


def test_legacy_null_primary_cleanup_status_backward_compatible_reload(tmp_path: Path) -> None:
    db = Database(tmp_path / "legacy_null.db")
    repo = CockpitRepository(db)
    project_id, env = _seed_project_and_envelope(repo)

    with db.transaction() as conn:
        conn.execute(
            """
            INSERT INTO mission_executions (
                id, mission_id, envelope_id, project_id, base_commit_sha,
                termination_state, final_status, scope_allowed, patch_discarded,
                violations_json, started_at, primary_cleanup_status
            ) VALUES
                (
                    'exec_null_deny', 'goal_1c', ?, ?, 'abc',
                    'termination_confirmed', 'interrupted', 0, 1,
                    '[{"code": "scope_violation", "rel_path": "README.md", "reason": "forbidden_path"}]', '2026-01-01T00:00:00Z', NULL
                ),
                (
                    'exec_null_verify', 'goal_1c', ?, ?, 'abc',
                    'termination_confirmed', 'interrupted', 1, 0,
                    '[]', '2026-01-01T00:00:00Z', NULL
                );
            """,
            (env.id, project_id, env.id, project_id),
        )

    rec_deny = repo.get_mission_execution("exec_null_deny")
    rec_verify = repo.get_mission_execution("exec_null_verify")
    assert rec_deny is not None and rec_deny.primary_cleanup_status is None
    assert rec_deny.governance_verdict == GovernanceVerdict.DENY
    assert rec_verify is not None and rec_verify.primary_cleanup_status is None
    assert rec_verify.governance_verdict == GovernanceVerdict.VERIFY


def test_interrupted_primary_cleanup_failed_with_scope_violation_reconstructs_verify_after_reload(
    tmp_path: Path,
) -> None:
    db = Database(tmp_path / "verify_reload.db")
    repo = CockpitRepository(db)
    project_id, env = _seed_project_and_envelope(repo)

    finalized = _claim_and_finalize(
        repo,
        project_id=project_id,
        env=env,
        primary_cleanup_status="failed",
        verdict=GovernanceVerdict.VERIFY,
        error_message="cleanup failed alongside scope violation",
    )
    assert finalized.primary_cleanup_status == "failed"
    assert finalized.governance_verdict == GovernanceVerdict.VERIFY

    reloaded = CockpitRepository(Database(db.db_path)).get_mission_execution(finalized.id)
    assert reloaded is not None
    assert reloaded.primary_cleanup_status == "failed"
    assert reloaded.scope_allowed is False
    assert reloaded.governance_verdict == GovernanceVerdict.VERIFY


def test_interrupted_primary_cleanup_verified_with_scope_violation_reconstructs_deny_after_reload(
    tmp_path: Path,
) -> None:
    db = Database(tmp_path / "deny_reload.db")
    repo = CockpitRepository(db)
    project_id, env = _seed_project_and_envelope(repo)

    finalized = _claim_and_finalize(
        repo,
        project_id=project_id,
        env=env,
        primary_cleanup_status="verified",
        verdict=GovernanceVerdict.DENY,
        error_message="scope violation only",
    )
    assert finalized.primary_cleanup_status == "verified"
    assert finalized.governance_verdict == GovernanceVerdict.DENY

    reloaded = CockpitRepository(Database(db.db_path)).get_mission_execution(finalized.id)
    assert reloaded is not None
    assert reloaded.primary_cleanup_status == "verified"
    assert reloaded.governance_verdict == GovernanceVerdict.DENY


def test_mission_execution_record_rejects_completed_with_failed_primary_cleanup() -> None:
    with pytest.raises(ValueError, match="primary_cleanup_status"):
        MissionExecutionRecord(
            mission_id="goal_1c",
            envelope_id="env_1c",
            project_id="prj_1c",
            base_commit_sha="deadbeef",
            termination_state=TerminationState.TERMINATION_CONFIRMED.value,
            final_status=MissionEnvelopeStatus.COMPLETED,
            primary_cleanup_status="failed",
        )

    assert (
        classify_interrupted_verdict(
            termination_state=TerminationState.TERMINATION_CONFIRMED.value,
            timed_out=False,
            scope_allowed=False,
            violations=[{"code": "scope_violation", "rel_path": "README.md", "reason": "forbidden_path"}],
            check_results=[],
            result_state_hash="hash",
            error_message="scope violation",
            primary_cleanup_status="failed",
        )
        == GovernanceVerdict.VERIFY
    )


def test_mission_executor_persists_primary_cleanup_failed_and_reloads_verify(
    tmp_path: Path,
) -> None:
    repo_root = tmp_path / "repo"
    repo_root.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init"], cwd=repo_root, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "ci@cockpit.local"], cwd=repo_root, check=True)
    subprocess.run(["git", "config", "user.name", "Cockpit CI"], cwd=repo_root, check=True)
    (repo_root / "src").mkdir(exist_ok=True)
    (repo_root / "src" / "app.py").write_text("print('base')\n", encoding="utf-8")
    (repo_root / "README.md").write_text("# Demo\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo_root, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo_root, check=True, capture_output=True)

    db_path = tmp_path / "executor_1c.db"
    db = Database(db_path)
    repo = CockpitRepository(db)
    _, env = _seed_project_and_envelope(repo)

    def _failing_cleanup_harness(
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
        if pre_execution_hook is not None:
            pre_execution_hook(process_cwd)
        # Viola README.md (forbidden_paths) para gerar scope_allowed=False
        (process_cwd / "README.md").write_text("forbidden edit\n", encoding="utf-8")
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
                cleanup=PhaseStatus.FAILED,
            ),
            cleanup_errors=("failed to remove work_root",),
            profile_name="cockpit.ac.test",
            work_root=work_dir,
            cwd=process_cwd,
        )
        if post_execution_hook is not None:
            post_execution_hook(process_cwd, res)
        return res

    svc = MissionExecutorService(
        repo,
        harness_runner=_failing_cleanup_harness,
    )
    rec = svc.execute_envelope(
        env.id,
        repo_root=repo_root,
        appcontainer_config=AppContainerConfig(
            python_exe=tmp_path / "python.exe",
            sandbox_root=tmp_path / "sandbox",
            timeout_seconds=15.0,
            active_process_limit=6,
            job_memory_limit_bytes=256 * 1024 * 1024,
        ),
        python_args=["-c", "pass"],
    )

    assert rec.final_status == MissionEnvelopeStatus.INTERRUPTED
    assert rec.scope_allowed is False
    assert rec.primary_cleanup_status == "failed"
    assert rec.governance_verdict == GovernanceVerdict.VERIFY

    reloaded = CockpitRepository(Database(db_path)).get_mission_execution(rec.id)
    assert reloaded is not None
    assert reloaded.primary_cleanup_status == "failed"
    assert reloaded.scope_allowed is False
    assert reloaded.governance_verdict == GovernanceVerdict.VERIFY


def test_v22_migration_fails_closed_when_mission_executions_missing(tmp_path: Path) -> None:
    db_path = tmp_path / "missing_me_v21.db"
    raw = sqlite3.connect(db_path)
    raw.executescript(
        """
        CREATE TABLE projects (id TEXT PRIMARY KEY);
        PRAGMA user_version = 21;
        """
    )
    raw.commit()
    raw.close()

    with pytest.raises(sqlite3.OperationalError, match="mission_executions"):
        Database(db_path)

    with sqlite3.connect(db_path) as conn:
        assert conn.in_transaction is False
        assert conn.execute("PRAGMA user_version;").fetchone()[0] == 21
        tables = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table';"
            ).fetchall()
        }
        assert tables == {"projects"}


def test_import_cockpit_api_app_is_lazy_and_preserves_uvicorn_entrypoint(tmp_path: Path) -> None:
    import os
    import sys

    src_root = Path(__file__).resolve().parent.parent / "src"
    (tmp_path / "data").mkdir(parents=True, exist_ok=True)

    base_env = {
        k: v
        for k, v in os.environ.items()
        if k not in {"COCKPIT_DB_PATH", "COCKPIT_ENV"}
    }
    base_env["PYTHONPATH"] = str(src_root)

    # 1. Import de create_app não inicializa app nem cria data/cockpit.db
    proc_lazy = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import cockpit.api.app as mod; "
                "from cockpit.api.app import create_app; "
                "assert callable(create_app); "
                "assert mod._LAZY_APP is None"
            ),
        ],
        cwd=tmp_path,
        env=base_env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc_lazy.returncode == 0, proc_lazy.stderr
    assert not (tmp_path / "data" / "cockpit.db").exists()

    # 2. Import explícito de app inicializa FastAPI usando COCKPIT_DB_PATH isolado
    explicit_db = tmp_path / "explicit_app.db"
    env_explicit = dict(base_env, COCKPIT_DB_PATH=str(explicit_db))
    proc_app = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "from fastapi import FastAPI; "
                "from cockpit.api.app import app; "
                "assert isinstance(app, FastAPI)"
            ),
        ],
        cwd=tmp_path,
        env=env_explicit,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc_app.returncode == 0, proc_app.stderr
    assert explicit_db.exists()

    # 3. Entrypoint uvicorn cockpit.api.app:app resolve normalmente
    uvicorn_db = tmp_path / "uvicorn_app.db"
    env_uvicorn = dict(base_env, COCKPIT_DB_PATH=str(uvicorn_db))
    proc_uvicorn = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "from fastapi import FastAPI; "
                "from uvicorn.importer import import_from_string; "
                "resolved = import_from_string('cockpit.api.app:app'); "
                "assert isinstance(resolved, FastAPI)"
            ),
        ],
        cwd=tmp_path,
        env=env_uvicorn,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc_uvicorn.returncode == 0, proc_uvicorn.stderr
    assert uvicorn_db.exists()
