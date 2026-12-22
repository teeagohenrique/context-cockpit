"""Testes unitários puros para Entrega 3B (MissionExecutorService + Workspace + Harness)."""

from __future__ import annotations

import shutil
import sqlite3
import subprocess
from collections.abc import Callable, Sequence
from pathlib import Path

import pytest

from cockpit.domain.enums import LifecycleState, MissionEnvelopeStatus, StageStatus
from cockpit.domain.models import CommandSpec, Decision, Project, Stage
from cockpit.harness.win_appcontainer import (
    AppContainerConfig,
    AppContainerResult,
    ExecutionEvidence,
    PhaseStatus,
    TerminationState,
)
from cockpit.repositories.database import Database
from cockpit.repositories.store import CockpitRepository
from cockpit.services.mission_envelope import MissionEnvelopeService
from cockpit.services.mission_executor import (
    MAX_ACTIVE_PROCESS_LIMIT,
    MAX_JOB_MEMORY_BYTES,
    MAX_OUTPUT_BYTES,
    MAX_TIMEOUT_SECONDS,
    CheckCommandResult,
    ExecutionIntegrityError,
    ExecutionPreconditionError,
    MissionExecutorService,
    build_clamped_appcontainer_config,
)


def _init_git_repo(repo_dir: Path) -> str:
    repo_dir.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init"], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "ci@cockpit.local"], cwd=repo_dir, check=True)
    subprocess.run(["git", "config", "user.name", "Cockpit CI"], cwd=repo_dir, check=True)
    (repo_dir / "src").mkdir(exist_ok=True)
    (repo_dir / "src" / "app.py").write_text("print('base')\n", encoding="utf-8")
    (repo_dir / "README.md").write_text("# Demo\n", encoding="utf-8")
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


def _make_ac_result(
    *,
    exit_code: int | None = 0,
    stdout: str = "OK\n",
    stderr: str = "",
    timed_out: bool = False,
    termination_state: TerminationState = TerminationState.TERMINATION_CONFIRMED,
    cwd: Path | None = None,
) -> AppContainerResult:
    return AppContainerResult(
        exit_code=exit_code,
        stdout=stdout,
        stderr=stderr,
        output_truncated=False,
        timed_out=timed_out,
        termination_state=termination_state,
        evidence=ExecutionEvidence(
            creation=PhaseStatus.VERIFIED,
            identity=PhaseStatus.VERIFIED,
            environment=PhaseStatus.VERIFIED,
            filesystem=PhaseStatus.VERIFIED,
            network=PhaseStatus.NOT_APPLICABLE,
            termination=termination_state,
            cleanup=PhaseStatus.VERIFIED,
        ),
        cleanup_errors=(),
        profile_name="cockpit.ac.test",
        work_root=cwd.parent if cwd else Path("C:/work"),
        cwd=cwd or Path("C:/work/cwd/repo"),
    )


def _seed_authorized_envelope(
    tmp_path: Path,
    *,
    authorize: bool = True,
    decision_state: LifecycleState = LifecycleState.APPROVED,
    allowed_write_paths: Sequence[str] = ("src",),
    forbidden_paths: Sequence[str] = ("README.md",),
    resource_budget: dict[str, int | float] | None = None,
) -> tuple[Database, CockpitRepository, Path, str, str]:
    db = Database(tmp_path / "exec.db")
    repo = CockpitRepository(db)
    project = repo.create_project(Project(name="Exec 3B", north_star="Executar isolado"))
    stage = repo.create_stage(
        Stage(
            project_id=project.id,
            title="Etapa 3B",
            objective="Testar executor",
            status=StageStatus.ACTIVE,
        )
    )
    decision = repo.create_decision(
        Decision(
            project_id=project.id,
            stage_id=stage.id,
            statement="Aprovação da missão",
            rationale="Escopo validado",
            author="lead",
            lifecycle_state=decision_state,
        )
    )
    repo_root = tmp_path / "main_repo"
    _init_git_repo(repo_root)

    env_svc = MissionEnvelopeService(repo)
    env = env_svc.create_envelope(
        project_id=project.id,
        goal_id="goal_3b",
        base_ref="HEAD",
        objective="Atualizar src/app.py",
        allowed_write_paths=list(allowed_write_paths),
        forbidden_paths=list(forbidden_paths),
        acceptance_criteria=["pytest pass"],
        resource_budget=resource_budget or {},
    )
    env = env_svc.validate_envelope(env.id, actor="validator")
    if authorize:
        env = env_svc.authorize_envelope(
            env.id,
            authorized_by="lead",
            authorization_ref=decision.id,
        )
    return db, repo, repo_root, project.id, env.id


def _fake_harness_runner(
    tmp_path: Path,
    mutate_fn: Callable[[Path], None] | None = None,
    *,
    exit_code: int | None = 0,
    stdout: str = "OK\n",
    stderr: str = "",
    timed_out: bool = False,
    termination_state: TerminationState = TerminationState.TERMINATION_CONFIRMED,
    raise_exc: Exception | None = None,
):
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
            if raise_exc is not None:
                raise raise_exc
            if mutate_fn is not None:
                mutate_fn(process_cwd)
            res = _make_ac_result(
                exit_code=exit_code,
                stdout=stdout,
                stderr=stderr,
                timed_out=timed_out,
                termination_state=termination_state,
                cwd=process_cwd,
            )
            if post_execution_hook is not None:
                post_execution_hook(process_cwd, res)
            return res
        finally:
            if work_dir.exists():
                shutil.rmtree(work_dir, ignore_errors=True)

    return _runner


def test_execute_envelope_happy_path_persists_evidence_and_leaves_main_repo_untouched(
    tmp_path: Path,
) -> None:
    db, repo, repo_root, project_id, env_id = _seed_authorized_envelope(tmp_path)
    original_content = (repo_root / "src" / "app.py").read_text(encoding="utf-8")

    def _mutate(ws: Path) -> None:
        (ws / "src" / "app.py").write_text("print('updated_in_sandbox')\n", encoding="utf-8")

    check_calls: list[str] = []

    def _check_runner(ws: Path, cmd: CommandSpec, _cfg: AppContainerConfig) -> CheckCommandResult:
        check_calls.append(cmd.executable)
        assert (ws / "src" / "app.py").exists()
        return CheckCommandResult(
            executable=cmd.executable,
            argv=list(cmd.argv),
            exit_code=0,
            stdout="1 passed",
            stderr="",
            passed=True,
        )

    svc = MissionExecutorService(
        repo,
        harness_runner=_fake_harness_runner(tmp_path, _mutate),
        check_runner=_check_runner,
    )
    rec = svc.execute_envelope(
        env_id,
        repo_root=repo_root,
        appcontainer_config=_base_config(tmp_path),
        python_args=["-c", "pass"],
        check_commands=[CommandSpec(executable="python.exe", argv=["-m", "pytest"])],
    )

    assert rec.final_status == MissionEnvelopeStatus.COMPLETED
    assert rec.scope_allowed is True
    assert rec.patch_discarded is False
    assert "updated_in_sandbox" in rec.diff_text
    assert rec.result_state_hash.startswith("sha256:")
    assert len(rec.evidence_ids) == 1
    assert check_calls == ["python.exe"]
    assert rec.check_results[0]["result_state_hash"] == rec.result_state_hash

    # Repositório principal permanece 100% intacto
    assert (repo_root / "src" / "app.py").read_text(encoding="utf-8") == original_content

    # Envelope transitou para COMPLETED e Evidence existe no SQLite
    updated_env = repo.get_mission_envelope(env_id)
    assert updated_env is not None and updated_env.status == MissionEnvelopeStatus.COMPLETED
    evidences = repo.list_evidence(project_id)
    assert any(e.id == rec.evidence_ids[0] and e.content_hash == rec.result_state_hash for e in evidences)


def test_execute_envelope_rejects_invalid_preconditions_and_concurrent_dispatch(
    tmp_path: Path,
) -> None:
    db, repo, repo_root, _project_id, env_id = _seed_authorized_envelope(tmp_path, authorize=False)
    svc = MissionExecutorService(repo, harness_runner=_fake_harness_runner(tmp_path))

    # Não autorizado (VALIDATED) -> recusado
    with pytest.raises(ExecutionPreconditionError, match="AUTHORIZED"):
        svc.execute_envelope(
            env_id,
            repo_root=repo_root,
            appcontainer_config=_base_config(tmp_path),
            python_args=["-c", "pass"],
        )

    # Adulteração de envelope_hash -> ExecutionIntegrityError
    _, repo2, repo_root2, _prj2, env_id2 = _seed_authorized_envelope(tmp_path / "t2")
    with repo2.db.transaction() as conn:
        conn.execute(
            "UPDATE mission_envelopes SET envelope_hash = 'sha256:tampered' WHERE id = ?",
            (env_id2,),
        )
    svc2 = MissionExecutorService(repo2, harness_runner=_fake_harness_runner(tmp_path / "t2"))
    with pytest.raises(ExecutionIntegrityError):
        svc2.execute_envelope(
            env_id2,
            repo_root=repo_root2,
            appcontainer_config=_base_config(tmp_path / "t2"),
            python_args=["-c", "pass"],
        )

    # Decisão não APPROVED -> ExecutionPreconditionError
    db3, repo3, repo_root3, _prj3, env_id3 = _seed_authorized_envelope(tmp_path / "t3")
    env3 = repo3.get_mission_envelope(env_id3)
    assert env3 is not None and env3.authorization_ref is not None
    with db3.transaction() as conn:
        conn.execute(
            "UPDATE decisions SET lifecycle_state = 'in_review' WHERE id = ?",
            (env3.authorization_ref,),
        )
    svc3 = MissionExecutorService(repo3, harness_runner=_fake_harness_runner(tmp_path / "t3"))
    with pytest.raises(ExecutionPreconditionError, match="APPROVED"):
        svc3.execute_envelope(
            env_id3,
            repo_root=repo_root3,
            appcontainer_config=_base_config(tmp_path / "t3"),
            python_args=["-c", "pass"],
        )


def test_execute_envelope_interrupts_on_termination_unconfirmed_timeout_nonzero_and_exception(
    tmp_path: Path,
) -> None:
    cases = [
        ("unconfirmed", {"termination_state": TerminationState.TERMINATION_UNCONFIRMED}),
        ("timeout", {"timed_out": True}),
        ("nonzero", {"exit_code": 2}),
        ("exception", {"raise_exc": RuntimeError("Win32 crash")}),
    ]
    for idx, (label, kwargs) in enumerate(cases):
        sub = tmp_path / f"case_{idx}_{label}"
        _, repo, repo_root, _prj, env_id = _seed_authorized_envelope(sub)
        check_called = False

        def _check(_ws: Path, _cmd: CommandSpec, _cfg: AppContainerConfig) -> CheckCommandResult:
            nonlocal check_called
            check_called = True
            return CheckCommandResult("c", [], 0, "", "", True)

        svc = MissionExecutorService(
            repo,
            harness_runner=_fake_harness_runner(sub, **kwargs),
            check_runner=_check,
        )
        rec = svc.execute_envelope(
            env_id,
            repo_root=repo_root,
            appcontainer_config=_base_config(sub),
            python_args=["-c", "pass"],
            check_commands=[CommandSpec(executable="python.exe", argv=["-c", "pass"])],
        )
        assert rec.final_status == MissionEnvelopeStatus.INTERRUPTED, label
        assert rec.patch_discarded is True, label
        assert rec.diff_text == "", label
        assert check_called is False, label
        env = repo.get_mission_envelope(env_id)
        assert env is not None and env.status == MissionEnvelopeStatus.INTERRUPTED, label


def test_execute_envelope_discards_scope_violation_secret_in_diff_and_redacts_stdio(
    tmp_path: Path,
) -> None:
    # 1. Violação de forbidden_paths + sanitização de segredo em stdout/stderr
    sub1 = tmp_path / "scope_violation"
    _, repo1, repo_root1, _prj1, env_id1 = _seed_authorized_envelope(sub1)
    secret_token = "ghp_1234567890abcdefghijklmnopqrstuvwx99"

    def _mutate_forbidden(ws: Path) -> None:
        (ws / "README.md").write_text("fora do escopo\n", encoding="utf-8")

    svc1 = MissionExecutorService(
        repo1,
        harness_runner=_fake_harness_runner(
            sub1,
            _mutate_forbidden,
            stdout=f"token={secret_token}",
            stderr=f"err={secret_token}",
        ),
    )
    rec1 = svc1.execute_envelope(
        env_id1,
        repo_root=repo_root1,
        appcontainer_config=_base_config(sub1),
        python_args=["-c", "pass"],
    )
    assert rec1.final_status == MissionEnvelopeStatus.INTERRUPTED
    assert rec1.patch_discarded is True
    assert rec1.diff_text == ""
    assert secret_token not in rec1.stdout
    assert secret_token not in rec1.stderr
    assert "[REDACTED:github_pat]" in rec1.stdout

    # 2. Segredo no diff -> descartado no SQLite (diff_text == "")
    sub2 = tmp_path / "secret_diff"
    db2, repo2, repo_root2, _prj2, env_id2 = _seed_authorized_envelope(sub2)

    def _mutate_secret(ws: Path) -> None:
        (ws / "src" / "app.py").write_text(f"TOKEN = '{secret_token}'\n", encoding="utf-8")

    svc2 = MissionExecutorService(repo2, harness_runner=_fake_harness_runner(sub2, _mutate_secret))
    rec2 = svc2.execute_envelope(
        env_id2,
        repo_root=repo_root2,
        appcontainer_config=_base_config(sub2),
        python_args=["-c", "pass"],
    )
    assert rec2.final_status == MissionEnvelopeStatus.INTERRUPTED
    assert rec2.patch_discarded is True
    assert rec2.diff_text == ""
    with sqlite3.connect(db2.db_path) as conn:
        row = conn.execute(
            "SELECT diff_text FROM mission_executions WHERE id = ?", (rec2.id,)
        ).fetchone()
        assert row is not None and row[0] == ""


def test_execute_envelope_interrupts_on_check_failure_and_unexpected_mutation_during_check(
    tmp_path: Path,
) -> None:
    sub = tmp_path / "check_mut"
    _, repo, repo_root, _prj, env_id = _seed_authorized_envelope(sub)

    def _mutate(ws: Path) -> None:
        (ws / "src" / "app.py").write_text("print('v1')\n", encoding="utf-8")

    def _mutating_check(ws: Path, cmd: CommandSpec, _cfg: AppContainerConfig) -> CheckCommandResult:
        (ws / "src" / "app.py").write_text("print('mutated_during_check')\n", encoding="utf-8")
        return CheckCommandResult(cmd.executable, list(cmd.argv), 0, "ok", "", True)

    svc = MissionExecutorService(
        repo,
        harness_runner=_fake_harness_runner(sub, _mutate),
        check_runner=_mutating_check,
    )
    rec = svc.execute_envelope(
        env_id,
        repo_root=repo_root,
        appcontainer_config=_base_config(sub),
        python_args=["-c", "pass"],
        check_commands=[CommandSpec(executable="python.exe", argv=["-c", "pass"])],
    )
    assert rec.final_status == MissionEnvelopeStatus.INTERRUPTED
    assert rec.patch_discarded is True
    assert "modificado indevidamente" in rec.error_message


def test_reconcile_abandoned_executions_and_resource_budget_clamp(tmp_path: Path) -> None:
    _, repo, repo_root, project_id, env_id = _seed_authorized_envelope(tmp_path)
    svc = MissionExecutorService(repo, harness_runner=_fake_harness_runner(tmp_path))

    # Simula crash abrupto após claim DISPATCHED
    svc.envelope_svc.transition_status(
        env_id,
        MissionEnvelopeStatus.DISPATCHED,
        actor="executor",
        decision_ref="auth",
        reason="dispatch antes de crash",
    )
    abandoned_rec = repo.create_mission_execution(
        svc.repo.list_mission_executions(project_id)[0]
        if svc.repo.list_mission_executions(project_id)
        else __import__("cockpit.domain.models", fromlist=["MissionExecutionRecord"]).MissionExecutionRecord(
            project_id=project_id,
            mission_id=repo.get_mission_envelope(env_id).mission_id,  # type: ignore[union-attr]
            envelope_id=env_id,
            base_commit_sha="deadbeef",
            final_status=MissionEnvelopeStatus.DISPATCHED,
        )
    )
    reconciled = svc.reconcile_abandoned_executions(project_id=project_id)
    assert len(reconciled) == 1
    assert reconciled[0].id == abandoned_rec.id
    assert reconciled[0].final_status == MissionEnvelopeStatus.INTERRUPTED
    assert repo.get_mission_envelope(env_id).status == MissionEnvelopeStatus.INTERRUPTED  # type: ignore[union-attr]

    # Idempotência: segunda reconciliação não altera mais nada e nunca promove a COMPLETED
    assert svc.reconcile_abandoned_executions(project_id=project_id) == []
    assert repo.get_mission_envelope(env_id).status == MissionEnvelopeStatus.INTERRUPTED  # type: ignore[union-attr]

    # active_process_limit < 4 falha fechado (nunca amplia silenciosamente para 4)
    with pytest.raises(ExecutionPreconditionError, match="mínimo técnico"):
        build_clamped_appcontainer_config(_base_config(tmp_path), {"active_process_limit": 2})

    # Clamp de resource_budget (limites superiores)
    clamped = build_clamped_appcontainer_config(
        _base_config(tmp_path),
        {
            "timeout_seconds": 99999,
            "job_memory_limit_bytes": 99 * 1024 * 1024 * 1024,
            "active_process_limit": 999,
            "max_output_bytes": 50 * 1024 * 1024,
        },
    )
    assert clamped.timeout_seconds == MAX_TIMEOUT_SECONDS
    assert clamped.job_memory_limit_bytes == MAX_JOB_MEMORY_BYTES
    assert clamped.active_process_limit == MAX_ACTIVE_PROCESS_LIMIT
    assert clamped.max_output_bytes == MAX_OUTPUT_BYTES


def test_rejects_unsupported_check_executable_and_preserves_atomic_rollback(
    tmp_path: Path,
) -> None:
    db, repo, repo_root, project_id, env_id = _seed_authorized_envelope(
        tmp_path, resource_budget={"active_process_limit": 6}
    )
    svc = MissionExecutorService(repo, harness_runner=_fake_harness_runner(tmp_path))

    # Check com executável não suportado falha fechado antes de reivindicar DISPATCHED
    with pytest.raises(ExecutionPreconditionError, match="não suportado"):
        svc.execute_envelope(
            env_id,
            repo_root=repo_root,
            appcontainer_config=_base_config(tmp_path),
            python_args=["-c", "pass"],
            check_commands=[CommandSpec(executable="powershell.exe", argv=["-Command", "ls"])],
        )
    assert repo.get_mission_envelope(env_id).status == MissionEnvelopeStatus.AUTHORIZED  # type: ignore[union-attr]

    # Simula falha na transação de finalização -> rollback integral (sem Evidence órfã)
    def _mutate(ws: Path) -> None:
        (ws / "src" / "app.py").write_text("print('atomic')\n", encoding="utf-8")

    orig_finalize = repo.finalize_mission_execution_atomic

    def _failing_finalize(*args, **kwargs):
        raise sqlite3.OperationalError("simulated disk error")

    repo.finalize_mission_execution_atomic = _failing_finalize  # type: ignore[method-assign]
    try:
        # O except/finally interno também chama finalize_mission_execution_atomic e propaga
        with pytest.raises(sqlite3.OperationalError):
            svc.execute_envelope(
                env_id,
                repo_root=repo_root,
                appcontainer_config=_base_config(tmp_path),
                python_args=["-c", "pass"],
            )
    finally:
        repo.finalize_mission_execution_atomic = orig_finalize  # type: ignore[method-assign]

    assert repo.list_evidence(project_id) == []
    assert repo.get_mission_envelope(env_id).status == MissionEnvelopeStatus.DISPATCHED  # type: ignore[union-attr]
    # Reconciliação recupera o estado preso para INTERRUPTED
    reconciled = svc.reconcile_abandoned_executions(project_id=project_id)
    assert len(reconciled) == 1
    assert repo.get_mission_envelope(env_id).status == MissionEnvelopeStatus.INTERRUPTED  # type: ignore[union-attr]


def test_execute_envelope_revalidates_mandate_decisions_and_storage_fail_closed(
    tmp_path: Path,
) -> None:
    from cockpit.domain.models import Decision
    from cockpit.services.mission_executor import ExecutionPreconditionError

    # 1. Revogação de authorization_ref após autorização e antes do dispatch
    db1, repo1, repo_root1, project_id1, env_id1 = _seed_authorized_envelope(
        tmp_path / "revoked_auth"
    )
    env1 = repo1.get_mission_envelope(env_id1)
    assert env1 is not None and env1.authorization_ref is not None
    with db1.transaction() as conn:
        conn.execute(
            "UPDATE decisions SET lifecycle_state = 'revoked', revoked_at = '2026-12-21T00:00:00+00:00', revocation_rationale = 'Revogada' WHERE id = ?",
            (env1.authorization_ref,),
        )
    svc1 = MissionExecutorService(repo1, harness_runner=_fake_harness_runner(tmp_path / "r1"))
    with pytest.raises(ExecutionPreconditionError, match="revogada"):
        svc1.execute_envelope(
            env_id1,
            repo_root=repo_root1,
            appcontainer_config=_base_config(tmp_path),
            python_args=["-c", "pass"],
        )

    # 2. Substituição (SUPERSEDED) de authorization_ref após autorização e antes do dispatch
    db2, repo2, repo_root2, _pid2, env_id2 = _seed_authorized_envelope(
        tmp_path / "superseded_auth"
    )
    env2 = repo2.get_mission_envelope(env_id2)
    assert env2 is not None and env2.authorization_ref is not None
    with db2.transaction() as conn:
        conn.execute(
            "UPDATE decisions SET lifecycle_state = 'superseded' WHERE id = ?",
            (env2.authorization_ref,),
        )
    svc2 = MissionExecutorService(repo2, harness_runner=_fake_harness_runner(tmp_path / "r2"))
    with pytest.raises(ExecutionPreconditionError, match="substituída"):
        svc2.execute_envelope(
            env_id2,
            repo_root=repo_root2,
            appcontainer_config=_base_config(tmp_path),
            python_args=["-c", "pass"],
        )

    # 3. decision_ids revogada após autorização e antes do dispatch
    db3, repo3, repo_root3, project_id3, env_id3_base = _seed_authorized_envelope(
        tmp_path / "revoked_did"
    )
    env3_base = repo3.get_mission_envelope(env_id3_base)
    assert env3_base is not None and env3_base.authorization_ref is not None
    extra_dec = repo3.create_decision(
        Decision(project_id=project_id3, statement="Premissa extra", rationale="OK")
    )
    env_svc3 = MissionEnvelopeService(repo3)
    env3 = env_svc3.create_envelope(
        project_id=project_id3,
        goal_id="g_did",
        base_ref="HEAD",
        objective="Com decision_ids",
        decision_ids=[extra_dec.id],
        allowed_write_paths=["src"],
        acceptance_criteria=["ok"],
    )
    env3 = env_svc3.validate_envelope(env3.id)
    env3 = env_svc3.authorize_envelope(
        env3.id, authorized_by="lead", authorization_ref=env3_base.authorization_ref
    )
    with db3.transaction() as conn:
        conn.execute(
            "UPDATE decisions SET lifecycle_state = 'revoked' WHERE id = ?",
            (extra_dec.id,),
        )
    svc3 = MissionExecutorService(repo3, harness_runner=_fake_harness_runner(tmp_path / "r3"))
    with pytest.raises(ExecutionPreconditionError, match="revogada"):
        svc3.execute_envelope(
            env3.id,
            repo_root=repo_root3,
            appcontainer_config=_base_config(tmp_path),
            python_args=["-c", "pass"],
        )

    # 4. Falha operacional de repositório durante revalidação propaga fail-closed (sem mascarar)
    _db4, repo4, repo_root4, _pid4, env_id4 = _seed_authorized_envelope(
        tmp_path / "db_fail"
    )

    def _failing_get_decision(*args, **kwargs):
        raise sqlite3.OperationalError("simulated storage failure")

    repo4.get_decision = _failing_get_decision  # type: ignore[method-assign]
    svc4 = MissionExecutorService(repo4, harness_runner=_fake_harness_runner(tmp_path / "r4"))
    with pytest.raises(sqlite3.OperationalError, match="simulated storage failure"):
        svc4.execute_envelope(
            env_id4,
            repo_root=repo_root4,
            appcontainer_config=_base_config(tmp_path),
            python_args=["-c", "pass"],
        )
