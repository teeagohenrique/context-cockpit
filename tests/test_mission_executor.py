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
from cockpit.services.egress_governance import EgressMode, EgressPolicy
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
            capability_count=0,
            token_capability_count=0,
            token_is_app_container=True,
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
    allowed_read_paths: Sequence[str] = (".",),
    allowed_write_paths: Sequence[str] = ("src",),
    forbidden_paths: Sequence[str] = ("README.md",),
    allowed_commands: Sequence[CommandSpec] | None = None,
    retry_budget: int = 0,
    stop_conditions: Sequence[str] = (),
    execution_policy_id: str | None = "local_only",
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

    default_cmds = (
        list(allowed_commands)
        if allowed_commands is not None
        else [
            CommandSpec(executable="python.exe", argv=["-c", "pass"]),
            CommandSpec(executable="python.exe", argv=["-m", "pytest"]),
        ]
    )
    env_svc = MissionEnvelopeService(repo)
    env = env_svc.create_envelope(
        project_id=project.id,
        goal_id="goal_3b",
        base_ref="HEAD",
        objective="Atualizar src/app.py",
        allowed_read_paths=list(allowed_read_paths),
        allowed_write_paths=list(allowed_write_paths),
        forbidden_paths=list(forbidden_paths),
        allowed_commands=default_cmds,
        retry_budget=retry_budget,
        stop_conditions=list(stop_conditions),
        execution_policy_id=execution_policy_id,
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
        allowed_read_paths=["."],
        allowed_write_paths=["src"],
        allowed_commands=[CommandSpec(executable="python.exe", argv=["-c", "pass"])],
        execution_policy_id="local_only",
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


def test_m3_executor_propagates_egress_policy_to_materialize(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """M3 (executor): MissionExecutorService propaga egress_policy=LOCAL_ONLY ao materializador."""
    _db, repo, repo_root, _pid, env_id = _seed_authorized_envelope(tmp_path)
    seen_modes: list[EgressMode | None] = []

    import cockpit.services.mission_executor as exec_mod

    real_materialize = exec_mod.materialize_isolated_workspace

    def _spy_materialize(*args, **kwargs):
        pol = kwargs.get("egress_policy")
        seen_modes.append(pol.mode if pol is not None else None)
        return real_materialize(*args, **kwargs)

    monkeypatch.setattr(exec_mod, "materialize_isolated_workspace", _spy_materialize)
    svc = MissionExecutorService(repo, harness_runner=_fake_harness_runner(tmp_path))
    rec = svc.execute_envelope(
        env_id,
        repo_root=repo_root,
        appcontainer_config=_base_config(tmp_path),
        python_args=["-c", "pass"],
    )
    assert rec.final_status == MissionEnvelopeStatus.COMPLETED
    assert seen_modes == [EgressMode.LOCAL_ONLY]


@pytest.mark.parametrize(
    ("allowed_commands", "python_args", "should_succeed"),
    [
        ([], ["-c", "pass"], False),
        ([CommandSpec(executable="python.exe", argv=["-c", "pass"])], ["-c", "pass", "--extra"], False),
        ([CommandSpec(executable="python.exe", argv=["-m", "pytest"])], ["-c", "print(1)"], False),
        ([CommandSpec(executable="python.exe", argv=["-c", "pass"], timeout_seconds=4.0)], ["-c", "pass"], True),
    ],
)
def test_m6_execute_envelope_enforces_exact_allowed_commands_and_timeout(
    tmp_path: Path,
    allowed_commands: list[CommandSpec],
    python_args: list[str],
    should_succeed: bool,
) -> None:
    """M6: python_args exige correspondência exata com allowed_commands; timeout é limitado ao CommandSpec."""
    _db, repo, repo_root, _pid, env_id = _seed_authorized_envelope(
        tmp_path, allowed_commands=allowed_commands
    )
    observed_timeouts: list[float] = []
    inner_runner = _fake_harness_runner(tmp_path)

    def _capturing_runner(config: AppContainerConfig, args: Sequence[str], **kwargs):
        observed_timeouts.append(config.timeout_seconds)
        return inner_runner(config, args, **kwargs)

    svc = MissionExecutorService(repo, harness_runner=_capturing_runner)
    if should_succeed:
        rec = svc.execute_envelope(
            env_id,
            repo_root=repo_root,
            appcontainer_config=_base_config(tmp_path),
            python_args=python_args,
        )
        assert rec.final_status == MissionEnvelopeStatus.COMPLETED
        assert observed_timeouts == [4.0]
    else:
        with pytest.raises(ExecutionPreconditionError):
            svc.execute_envelope(
                env_id,
                repo_root=repo_root,
                appcontainer_config=_base_config(tmp_path),
                python_args=python_args,
            )
        assert observed_timeouts == []


@pytest.mark.parametrize(
    "bad_check",
    [
        CommandSpec(executable="python.exe", argv=["-m", "unittest"]),
        CommandSpec(executable="cmd.exe", argv=["/c", "echo", "hi"]),
        CommandSpec(executable="python.exe", argv=["-m", "pytest"], env_profile="host_full"),
        CommandSpec(executable="python.exe", argv=["-m", "pytest"], cwd_rel="src"),
        CommandSpec(executable="python.exe", argv=["-m", "pytest"], timeout_seconds=99.0),
    ],
)
def test_m7_execute_envelope_rejects_unmatched_check_commands_fail_closed(
    tmp_path: Path, bad_check: CommandSpec
) -> None:
    """M7: check_commands exige correspondência exata com allowed_commands (executável, argv, cwd_rel='.', env_profile, timeout)."""
    _db, repo, repo_root, _pid, env_id = _seed_authorized_envelope(
        tmp_path,
        allowed_commands=[
            CommandSpec(executable="python.exe", argv=["-c", "pass"]),
            CommandSpec(executable="python.exe", argv=["-m", "pytest"], timeout_seconds=10.0),
        ],
    )
    called = False

    def _forbidden_runner(*args, **kwargs):
        nonlocal called
        called = True
        raise AssertionError("harness_runner não deveria executar com check_command inválido")

    svc = MissionExecutorService(repo, harness_runner=_forbidden_runner)
    with pytest.raises(ExecutionPreconditionError):
        svc.execute_envelope(
            env_id,
            repo_root=repo_root,
            appcontainer_config=_base_config(tmp_path),
            python_args=["-c", "pass"],
            check_commands=[bad_check],
        )
    assert called is False


def test_m8_and_m9_reject_unsupported_retry_budget_and_stop_conditions(tmp_path: Path) -> None:
    """M8 & M9: retry_budget fora de {0, 1} e stop_conditions não vazias falham fechado antes do dispatch."""
    _db1, repo1, repo_root1, _pid1, env_retry = _seed_authorized_envelope(
        tmp_path / "retry2", retry_budget=2
    )
    called = False

    def _forbidden_runner(*args, **kwargs):
        nonlocal called
        called = True
        raise AssertionError("harness_runner não deveria executar")

    svc1 = MissionExecutorService(repo1, harness_runner=_forbidden_runner)
    with pytest.raises(ExecutionPreconditionError, match="retry_budget"):
        svc1.execute_envelope(
            env_retry,
            repo_root=repo_root1,
            appcontainer_config=_base_config(tmp_path),
            python_args=["-c", "pass"],
        )

    _db2, repo2, repo_root2, _pid2, env_stop = _seed_authorized_envelope(
        tmp_path / "stop1", stop_conditions=["max_cost_1usd"]
    )
    svc2 = MissionExecutorService(repo2, harness_runner=_forbidden_runner)
    with pytest.raises(ExecutionPreconditionError, match="stop_conditions"):
        svc2.execute_envelope(
            env_stop,
            repo_root=repo_root2,
            appcontainer_config=_base_config(tmp_path),
            python_args=["-c", "pass"],
        )
    assert called is False


def test_m10_flow2_rejects_cloud_allowlisted_and_accepts_local_only(tmp_path: Path) -> None:
    """M10: vínculo fail-closed entre política persistida da missão e egress_policy no Fluxo 2."""
    called = False

    def _forbidden_runner(*args, **kwargs):
        nonlocal called
        called = True
        raise AssertionError("harness_runner não deveria executar em falha de egresso")

    # 1. LOCAL_ONLY autorizado no mandato + argumento egress_policy omitido -> aceito
    _db1, repo1, repo_root1, _pid1, env_local = _seed_authorized_envelope(
        tmp_path / "m10_1", execution_policy_id="local_only"
    )
    svc1 = MissionExecutorService(repo1, harness_runner=_fake_harness_runner(tmp_path / "r1"))
    rec1 = svc1.execute_envelope(
        env_local,
        repo_root=repo_root1,
        appcontainer_config=_base_config(tmp_path),
        python_args=["-c", "pass"],
    )
    assert rec1.final_status == MissionEnvelopeStatus.COMPLETED

    # 2. CLOUD_ALLOWLISTED exigido pelo mandato + argumento omitido -> rejeitado (sem downgrade)
    _db2, repo2, repo_root2, _pid2, env_cloud = _seed_authorized_envelope(
        tmp_path / "m10_2", execution_policy_id="cloud_allowlisted"
    )
    svc2 = MissionExecutorService(repo2, harness_runner=_forbidden_runner)
    with pytest.raises(ExecutionPreconditionError, match="cloud_allowlisted"):
        svc2.execute_envelope(
            env_cloud,
            repo_root=repo_root2,
            appcontainer_config=_base_config(tmp_path),
            python_args=["-c", "pass"],
        )

    # 3. CLOUD_ALLOWLISTED exigido pelo mandato + argumento LOCAL_ONLY -> rejeitado
    with pytest.raises(ExecutionPreconditionError, match="cloud_allowlisted"):
        svc2.execute_envelope(
            env_cloud,
            repo_root=repo_root2,
            appcontainer_config=_base_config(tmp_path),
            python_args=["-c", "pass"],
            egress_policy=EgressPolicy(mode=EgressMode.LOCAL_ONLY),
        )

    # 4. LOCAL_ONLY exigido pelo mandato + argumento CLOUD_ALLOWLISTED -> rejeitado
    _db4, repo4, repo_root4, _pid4, env_local4 = _seed_authorized_envelope(
        tmp_path / "m10_4", execution_policy_id="local_only"
    )
    svc4 = MissionExecutorService(repo4, harness_runner=_forbidden_runner)
    with pytest.raises(ExecutionPreconditionError, match="Divergência|cloud_allowlisted"):
        svc4.execute_envelope(
            env_local4,
            repo_root=repo_root4,
            appcontainer_config=_base_config(tmp_path),
            python_args=["-c", "pass"],
            egress_policy=EgressPolicy(mode=EgressMode.CLOUD_ALLOWLISTED),
        )

    # 5a. Ausência completa de política persistida -> rejeitado mesmo com egress_policy=LOCAL_ONLY
    _db_none, repo_none, repo_root_none, _pid_none, env_none = _seed_authorized_envelope(
        tmp_path / "m10_none", execution_policy_id=None
    )
    svc_none = MissionExecutorService(repo_none, harness_runner=_forbidden_runner)
    with pytest.raises(ExecutionPreconditionError, match="ausente"):
        svc_none.execute_envelope(
            env_none,
            repo_root=repo_root_none,
            appcontainer_config=_base_config(tmp_path),
            python_args=["-c", "pass"],
        )
    with pytest.raises(ExecutionPreconditionError, match="ausente"):
        svc_none.execute_envelope(
            env_none,
            repo_root=repo_root_none,
            appcontainer_config=_base_config(tmp_path),
            python_args=["-c", "pass"],
            egress_policy=EgressPolicy(mode=EgressMode.LOCAL_ONLY),
        )

    # 5b. Política desconhecida -> rejeitado fail-closed
    _db5, repo5, repo_root5, _pid5, env_unk = _seed_authorized_envelope(
        tmp_path / "m10_5", execution_policy_id="unknown_policy"
    )
    svc5 = MissionExecutorService(repo5, harness_runner=_forbidden_runner)
    with pytest.raises(ExecutionPreconditionError, match="execution_policy_id"):
        svc5.execute_envelope(
            env_unk,
            repo_root=repo_root5,
            appcontainer_config=_base_config(tmp_path),
            python_args=["-c", "pass"],
        )

    # 5c. Inconsistência entre execution_policy_id=local_only e EgressAuthorization vigente -> rejeitado
    db6, repo6, repo_root6, _pid6, env_inconsistent = _seed_authorized_envelope(
        tmp_path / "m10_6", execution_policy_id="local_only"
    )
    with db6.transaction() as conn:
        conn.execute(
            """
            INSERT INTO egress_authorizations (
                authorization_ref, envelope_id, package_hash,
                provider, model, endpoint, purpose, operation,
                human_confirmation_evidence, expires_at, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
            """,
            (
                "auth_cloud_1",
                env_inconsistent,
                "sha256:" + ("a" * 64),
                "openai",
                "gpt-4.1",
                "https://api.openai.com/v1",
                "code_proposal",
                "propose",
                "human_ok",
                "2099-01-01T00:00:00+00:00",
                "2026-12-22T00:00:00+00:00",
            ),
        )
    svc6 = MissionExecutorService(repo6, harness_runner=_forbidden_runner)
    with pytest.raises(ExecutionPreconditionError, match="Inconsistência"):
        svc6.execute_envelope(
            env_inconsistent,
            repo_root=repo_root6,
            appcontainer_config=_base_config(tmp_path),
            python_args=["-c", "pass"],
        )
    assert called is False

    # 5d. Registro histórico expirado em egress_authorizations e decisão negada (allowed=0) não invalidam LOCAL_ONLY vigente
    db7, repo7, repo_root7, _pid7, env_hist = _seed_authorized_envelope(
        tmp_path / "m10_7", execution_policy_id="local_only"
    )
    with db7.transaction() as conn:
        conn.execute(
            """
            INSERT INTO egress_authorizations (
                authorization_ref, envelope_id, package_hash,
                provider, model, endpoint, purpose, operation,
                human_confirmation_evidence, expires_at, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
            """,
            (
                "auth_cloud_expired",
                env_hist,
                "sha256:" + ("b" * 64),
                "openai",
                "gpt-4.1",
                "https://api.openai.com/v1",
                "code_proposal",
                "propose",
                "human_ok",
                "2020-01-01T00:00:00+00:00",
                "2020-01-01T00:00:00+00:00",
            ),
        )
        conn.execute(
            """
            INSERT INTO egress_decisions (
                decision_id, envelope_id, authorization_ref,
                package_hash, expected_package_hash, mode,
                provider, model, endpoint, purpose, operation,
                authenticated_principal, allowed, reason_code,
                excluded_paths_json, secret_findings_count, execution_ref, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
            """,
            (
                "egd_denied_hist",
                env_hist,
                None,
                "sha256:" + ("c" * 64),
                None,
                "cloud_allowlisted",
                "openai",
                "gpt-4.1",
                "https://api.openai.com/v1",
                "code_proposal",
                "propose",
                "human",
                0,
                "cloud_denied_hist",
                "[]",
                0,
                None,
                "2020-01-01T00:00:00+00:00",
            ),
        )
    svc7 = MissionExecutorService(repo7, harness_runner=_fake_harness_runner(tmp_path / "r7"))
    rec7 = svc7.execute_envelope(
        env_hist,
        repo_root=repo_root7,
        appcontainer_config=_base_config(tmp_path),
        python_args=["-c", "pass"],
    )
    assert rec7.final_status == MissionEnvelopeStatus.COMPLETED

    # 5e. EgressAuthorization sem human_confirmation_evidence, já consumida, ou de outro envelope
    #     não é tratada como autorização cloud vigente para este envelope
    db8, repo8, repo_root8, _pid8, env_other = _seed_authorized_envelope(
        tmp_path / "m10_8", execution_policy_id="local_only"
    )
    with db8.transaction() as conn:
        # Sem human_confirmation_evidence
        conn.execute(
            """
            INSERT INTO egress_authorizations (
                authorization_ref, envelope_id, package_hash,
                provider, model, endpoint, purpose, operation,
                human_confirmation_evidence, expires_at, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
            """,
            (
                "auth_no_ev",
                env_other,
                "sha256:" + ("d" * 64),
                "openai",
                "gpt-4.1",
                "https://api.openai.com/v1",
                "code_proposal",
                "propose",
                "",
                "2099-01-01T00:00:00+00:00",
                "2026-12-22T00:00:00+00:00",
            ),
        )
        # Já consumida (seal_verified_consumed)
        conn.execute(
            """
            INSERT INTO egress_authorizations (
                authorization_ref, envelope_id, package_hash,
                provider, model, endpoint, purpose, operation,
                human_confirmation_evidence, expires_at, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
            """,
            (
                "auth_consumed",
                env_other,
                "sha256:" + ("e" * 64),
                "openai",
                "gpt-4.1",
                "https://api.openai.com/v1",
                "code_proposal",
                "propose",
                "human_ok",
                "2099-01-01T00:00:00+00:00",
                "2026-12-22T00:00:00+00:00",
            ),
        )
        conn.execute(
            """
            INSERT INTO egress_decisions (
                decision_id, envelope_id, authorization_ref,
                package_hash, expected_package_hash, mode,
                provider, model, endpoint, purpose, operation,
                authenticated_principal, allowed, reason_code,
                excluded_paths_json, secret_findings_count, execution_ref, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
            """,
            (
                "egd_consumed",
                env_other,
                "auth_consumed",
                "sha256:" + ("e" * 64),
                "sha256:" + ("e" * 64),
                "cloud_allowlisted",
                "openai",
                "gpt-4.1",
                "https://api.openai.com/v1",
                "code_proposal",
                "propose",
                "human",
                1,
                "seal_verified_consumed",
                "[]",
                0,
                None,
                "2026-12-22T00:00:00+00:00",
            ),
        )
        # Vinculada a outro envelope
        conn.execute(
            """
            INSERT INTO egress_authorizations (
                authorization_ref, envelope_id, package_hash,
                provider, model, endpoint, purpose, operation,
                human_confirmation_evidence, expires_at, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
            """,
            (
                "auth_other_env",
                "env_foreign_999",
                "sha256:" + ("f" * 64),
                "openai",
                "gpt-4.1",
                "https://api.openai.com/v1",
                "code_proposal",
                "propose",
                "human_ok",
                "2099-01-01T00:00:00+00:00",
                "2026-12-22T00:00:00+00:00",
            ),
        )
    svc8 = MissionExecutorService(repo8, harness_runner=_fake_harness_runner(tmp_path / "r8"))
    rec8 = svc8.execute_envelope(
        env_other,
        repo_root=repo_root8,
        appcontainer_config=_base_config(tmp_path),
        python_args=["-c", "pass"],
    )
    assert rec8.final_status == MissionEnvelopeStatus.COMPLETED


def test_m6_m7_reject_different_python_paths_sharing_basename(tmp_path: Path) -> None:
    """M6/M7: caminhos com separador/drive (mesmo basename python.exe) são rejeitados; múltiplos timeouts no mesmo argv casam corretamente."""
    rogue_python = r"C:\evil\python.exe"
    posix_rogue = "/tmp/python"
    called = False

    def _forbidden_runner(*args, **kwargs):
        nonlocal called
        called = True
        raise AssertionError("harness_runner não deveria executar para caminho de python.exe divergente")

    # 1. Comando principal declarado com caminho contendo separador/drive -> rejeitado
    _db1, repo1, repo_root1, _pid1, env1 = _seed_authorized_envelope(
        tmp_path / "exe1",
        allowed_commands=[CommandSpec(executable=rogue_python, argv=["-c", "pass"])],
    )
    svc1 = MissionExecutorService(repo1, harness_runner=_forbidden_runner)
    with pytest.raises(ExecutionPreconditionError, match="allowed_commands"):
        svc1.execute_envelope(
            env1,
            repo_root=repo_root1,
            appcontainer_config=_base_config(tmp_path),
            python_args=["-c", "pass"],
        )

    # 2. Check command com caminho diferente compartilhando basename python.exe / /tmp/python -> rejeitado
    _db2, repo2, repo_root2, _pid2, env2 = _seed_authorized_envelope(
        tmp_path / "exe2",
        allowed_commands=[
            CommandSpec(executable="python.exe", argv=["-c", "pass"]),
            CommandSpec(executable="python.exe", argv=["-m", "pytest"]),
        ],
    )
    svc2 = MissionExecutorService(repo2, harness_runner=_forbidden_runner)
    for bad_exe in (rogue_python, posix_rogue):
        with pytest.raises(ExecutionPreconditionError, match="não suportado"):
            svc2.execute_envelope(
                env2,
                repo_root=repo_root2,
                appcontainer_config=_base_config(tmp_path),
                python_args=["-c", "pass"],
                check_commands=[CommandSpec(executable=bad_exe, argv=["-m", "pytest"])],
            )
    assert called is False

    # 3. Dois CommandSpecs com mesmo argv e timeouts diferentes (10.0 e 30.0):
    #    timeout_seconds=20.0 casa com o segundo; timeout_seconds=40.0 falha após percorrer todos.
    _db3, repo3, repo_root3, _pid3, env3 = _seed_authorized_envelope(
        tmp_path / "exe3",
        allowed_commands=[
            CommandSpec(executable="python.exe", argv=["-c", "pass"]),
            CommandSpec(executable="python.exe", argv=["-m", "pytest"], timeout_seconds=10.0),
            CommandSpec(executable="python.exe", argv=["-m", "pytest"], timeout_seconds=30.0),
        ],
    )
    svc3 = MissionExecutorService(
        repo3,
        harness_runner=_fake_harness_runner(tmp_path / "r3"),
        check_runner=lambda ws, cmd, cfg: CheckCommandResult(
            executable=cmd.executable,
            argv=list(cmd.argv),
            exit_code=0,
            stdout="ok",
            stderr="",
            passed=True,
        ),
    )
    rec3 = svc3.execute_envelope(
        env3,
        repo_root=repo_root3,
        appcontainer_config=_base_config(tmp_path),
        python_args=["-c", "pass"],
        check_commands=[CommandSpec(executable="python.exe", argv=["-m", "pytest"], timeout_seconds=20.0)],
    )
    assert rec3.final_status == MissionEnvelopeStatus.COMPLETED

    with pytest.raises(ExecutionPreconditionError, match="timeout_seconds"):
        _db4, repo4, repo_root4, _pid4, env4 = _seed_authorized_envelope(
            tmp_path / "exe4",
            allowed_commands=[
                CommandSpec(executable="python.exe", argv=["-c", "pass"]),
                CommandSpec(executable="python.exe", argv=["-m", "pytest"], timeout_seconds=10.0),
                CommandSpec(executable="python.exe", argv=["-m", "pytest"], timeout_seconds=30.0),
            ],
        )
        svc4 = MissionExecutorService(repo4, harness_runner=_forbidden_runner)
        svc4.execute_envelope(
            env4,
            repo_root=repo_root4,
            appcontainer_config=_base_config(tmp_path),
            python_args=["-c", "pass"],
            check_commands=[CommandSpec(executable="python.exe", argv=["-m", "pytest"], timeout_seconds=40.0)],
        )

    # 4. Divergência de nome ('python' vs runtime 'python.exe') e resolução ambígua por PATH (python_exe relativo)
    _db5, repo5, repo_root5, _pid5, env5 = _seed_authorized_envelope(
        tmp_path / "exe5",
        allowed_commands=[CommandSpec(executable="python", argv=["-c", "pass"])],
    )
    svc5 = MissionExecutorService(repo5, harness_runner=_forbidden_runner)
    with pytest.raises(ExecutionPreconditionError, match="allowed_commands"):
        svc5.execute_envelope(
            env5,
            repo_root=repo_root5,
            appcontainer_config=_base_config(tmp_path),  # runtime_python_exe.name == 'python.exe'
            python_args=["-c", "pass"],
        )

    _db6, repo6, repo_root6, _pid6, env6 = _seed_authorized_envelope(tmp_path / "exe6")
    svc6 = MissionExecutorService(repo6, harness_runner=_forbidden_runner)
    with pytest.raises(ExecutionPreconditionError, match="não suportado"):
        svc6.execute_envelope(
            env6,
            repo_root=repo_root6,
            appcontainer_config=AppContainerConfig(
                python_exe=Path("python.exe"),
                sandbox_root=tmp_path / "sandbox",
            ),
            python_args=["-c", "pass"],
        )
    assert called is False


def test_reconcile_hardening_active_guard_invalid_timestamp_and_concurrency_order(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import threading

    from cockpit.access.credentials import CredentialStore
    from cockpit.access.models import AccessPurpose, GrantScope
    from cockpit.domain.models import MissionExecutionRecord

    # 1. Execução ativa em outra instância MissionExecutorService(repo) sobre o mesmo DB é protegida
    _db1, repo1, repo_root1, project_id1, env_id1 = _seed_authorized_envelope(tmp_path / "active_cross")
    entered = threading.Event()
    release = threading.Event()
    exec_errors: list[BaseException] = []

    def _blocking_runner(cfg, python_args, *, working_subdir="repo", pre_execution_hook=None, post_execution_hook=None):
        entered.set()
        release.wait(timeout=5.0)
        return _fake_harness_runner(tmp_path / "active_cross")(
            cfg,
            python_args,
            working_subdir=working_subdir,
            pre_execution_hook=pre_execution_hook,
            post_execution_hook=post_execution_hook,
        )

    svc_worker = MissionExecutorService(repo1, harness_runner=_blocking_runner)
    svc_reconciler = MissionExecutorService(repo1)

    t = threading.Thread(
        target=lambda: _run_capture(
            exec_errors,
            lambda: svc_worker.execute_envelope(
                env_id1,
                repo_root=repo_root1,
                appcontainer_config=_base_config(tmp_path / "active_cross"),
                python_args=["-c", "pass"],
            ),
        )
    )
    t.start()
    assert entered.wait(timeout=5.0)
    try:
        # Mesmo com min_age_seconds=0, a outra instância enxerga a execução ativa e não a interrompe
        assert svc_reconciler.reconcile_abandoned_executions(project_id=project_id1, min_age_seconds=0) == []
    finally:
        release.set()
        t.join(timeout=5.0)
    assert exec_errors == []
    assert repo1.get_mission_envelope(env_id1).status == MissionEnvelopeStatus.COMPLETED  # type: ignore[union-attr]

    # 2. started_at inválido com min_age_seconds=60 é pulado de forma fail-safe
    _db2, repo2, _rr2, project_id2, env_id2 = _seed_authorized_envelope(tmp_path / "bad_ts")
    env2 = repo2.get_mission_envelope(env_id2)
    assert env2 is not None
    bad_rec = repo2.create_mission_execution(
        MissionExecutionRecord(
            project_id=project_id2,
            mission_id=env2.mission_id,
            envelope_id=env_id2,
            base_commit_sha="deadbeef",
            final_status=MissionEnvelopeStatus.DISPATCHED,
            started_at="not-an-iso-timestamp",
        )
    )
    svc2 = MissionExecutorService(repo2)
    assert svc2.reconcile_abandoned_executions(project_id=project_id2, min_age_seconds=60) == []
    still_dispatched = repo2.get_mission_execution(bad_rec.id)
    assert still_dispatched is not None and still_dispatched.final_status == MissionEnvelopeStatus.DISPATCHED

    # 3. Concorrência no ramo sem envelope DISPATCHED + ordem (DB antes de revogar credenciais)
    db3, repo3, _rr3, project_id3, env_id3 = _seed_authorized_envelope(tmp_path / "concurrent_else")
    env3 = repo3.get_mission_envelope(env_id3)
    assert env3 is not None
    # Envelope já em COMPLETED (ramo else de reconcile)
    svc3 = MissionExecutorService(repo3)
    svc3.envelope_svc.transition_status(
        env_id3,
        MissionEnvelopeStatus.DISPATCHED,
        actor="executor",
        decision_ref="auth",
        reason="dispatch",
    )
    svc3.envelope_svc.transition_status(
        env_id3,
        MissionEnvelopeStatus.COMPLETED,
        actor="executor",
        decision_ref="auth",
        reason="completed",
    )
    rec_race = repo3.create_mission_execution(
        MissionExecutionRecord(
            project_id=project_id3,
            mission_id=env3.mission_id,
            envelope_id=env_id3,
            base_commit_sha="deadbeef",
            final_status=MissionEnvelopeStatus.DISPATCHED,
            started_at="2020-01-01T00:00:00+00:00",
        )
    )
    rec_second = repo3.create_mission_execution(
        MissionExecutionRecord(
            project_id=project_id3,
            mission_id=env3.mission_id,
            envelope_id=env_id3,
            base_commit_sha="deadbeef",
            final_status=MissionEnvelopeStatus.DISPATCHED,
            started_at="2020-01-02T00:00:00+00:00",
        )
    )

    cred_store = CredentialStore(db3)
    for eid in (rec_race.id, rec_second.id):
        cred_store.issue_credential(
            raw_token=CredentialStore.generate_opaque_token(),
            client_id_institutional=f"mcp_exec:{eid}",
            allowed_purposes=[p.value for p in AccessPurpose],
            allowed_projects=[project_id3],
            allowed_tools=["get_project_brief"],
            expires_at="2099-01-01T00:00:00+00:00",
            grant_scope=GrantScope.EXECUTION_BOUND,
            mission_id=env3.mission_id,
            envelope_id=env_id3,
            execution_id=eid,
        )

    revoked_calls: list[str] = []
    orig_revoke = CredentialStore.revoke_execution_bound_credentials
    orig_mark = repo3.mark_mission_execution_interrupted_if_dispatched

    def _spy_revoke(self_cs, execution_id, *, revoked_by, rationale):
        revoked_calls.append(execution_id)
        return orig_revoke(self_cs, execution_id, revoked_by=revoked_by, rationale=rationale)

    def _race_mark(rec_arg):
        if rec_arg.id == rec_race.id:
            # Simula outra thread finalizando rec_race para COMPLETED imediatamente antes do UPDATE
            with db3.immediate_transaction() as conn:
                conn.execute(
                    "UPDATE mission_executions SET final_status = ? WHERE id = ?",
                    (MissionEnvelopeStatus.COMPLETED.value, rec_race.id),
                )
        return orig_mark(rec_arg)

    monkeypatch.setattr(CredentialStore, "revoke_execution_bound_credentials", _spy_revoke)
    monkeypatch.setattr(repo3, "mark_mission_execution_interrupted_if_dispatched", _race_mark)

    reconciled3 = svc3.reconcile_abandoned_executions(project_id=project_id3)
    # rec_race sofreu ConcurrentModificationError, não foi sobrescrito e NÃO teve credenciais revogadas;
    # o lote continuou e reconciliou rec_second normalmente.
    assert [r.id for r in reconciled3] == [rec_second.id]
    assert revoked_calls == [rec_second.id]
    race_final = repo3.get_mission_execution(rec_race.id)
    assert race_final is not None and race_final.final_status == MissionEnvelopeStatus.COMPLETED


def _run_capture(errors: list[BaseException], fn) -> None:
    try:
        fn()
    except BaseException as exc:  # noqa: BLE001
        errors.append(exc)


def test_execute_envelope_cleanup_exception_still_runs_fallback_and_discards_active(
    tmp_path: Path,
) -> None:
    from cockpit.services.mission_executor import _ACTIVE_EXECUTIONS, _db_identity_key

    db, repo, repo_root, project_id, env_id = _seed_authorized_envelope(tmp_path / "cleanup_exc")

    class _ExplodingPollProcess:
        def poll(self):
            raise RuntimeError("poll exploded during cleanup")

    def _runner_that_aborts(cfg, python_args, *, working_subdir="repo", pre_execution_hook=None, post_execution_hook=None):
        raise KeyboardInterrupt("simulated abort before finalize")

    svc = MissionExecutorService(repo, harness_runner=_runner_that_aborts)
    with pytest.raises(RuntimeError, match="poll exploded during cleanup"):
        svc.execute_envelope(
            env_id,
            repo_root=repo_root,
            appcontainer_config=_base_config(tmp_path / "cleanup_exc"),
            python_args=["-c", "pass"],
            mcp_session_runner=lambda _env: _ExplodingPollProcess(),
        )

    env_after = repo.get_mission_envelope(env_id)
    assert env_after is not None and env_after.status == MissionEnvelopeStatus.INTERRUPTED
    execs = repo.list_mission_executions(project_id)
    assert len(execs) == 1
    assert execs[0].final_status == MissionEnvelopeStatus.INTERRUPTED
    assert execs[0].primary_cleanup_status == "failed"
    assert "poll exploded during cleanup" in execs[0].error_message

    db_key = _db_identity_key(db)
    assert (db_key, execs[0].id) not in _ACTIVE_EXECUTIONS


@pytest.mark.parametrize("exit_code", [0, 1])
def test_retry_budget_1_single_execution_terminal_and_blocks_rerun(
    tmp_path: Path, exit_code: int
) -> None:
    """retry_budget=1 executa uma única vez (COMPLETED ou INTERRUPTED) e bloqueia reexecução."""
    _db, repo, repo_root, project_id, env_id = _seed_authorized_envelope(
        tmp_path / f"rb1_{exit_code}", retry_budget=1
    )
    base_runner = _fake_harness_runner(tmp_path / f"rb1_{exit_code}" / "ws", exit_code=exit_code)
    calls: list[list[str]] = []

    def _runner(
        cfg: AppContainerConfig,
        python_args: Sequence[str],
        *,
        working_subdir: str | None = None,
        pre_execution_hook=None,
        post_execution_hook=None,
    ) -> AppContainerResult:
        calls.append(list(python_args))
        return base_runner(
            cfg,
            python_args,
            working_subdir=working_subdir,
            pre_execution_hook=pre_execution_hook,
            post_execution_hook=post_execution_hook,
        )

    svc = MissionExecutorService(repo, harness_runner=_runner)
    rec = svc.execute_envelope(
        env_id,
        repo_root=repo_root,
        appcontainer_config=_base_config(tmp_path / f"rb1_{exit_code}"),
        python_args=["-c", "pass"],
    )
    expected_status = (
        MissionEnvelopeStatus.COMPLETED if exit_code == 0 else MissionEnvelopeStatus.INTERRUPTED
    )
    assert rec.final_status == expected_status
    assert len(calls) == 1
    env_after = repo.get_mission_envelope(env_id)
    assert env_after is not None and env_after.status == expected_status

    with pytest.raises(ExecutionPreconditionError, match="AUTHORIZED"):
        svc.execute_envelope(
            env_id,
            repo_root=repo_root,
            appcontainer_config=_base_config(tmp_path / f"rb1_{exit_code}"),
            python_args=["-c", "pass"],
        )
    assert len(calls) == 1
    assert len(repo.list_mission_executions(project_id)) == 1


@pytest.mark.parametrize("exit_code", [0, 1])
def test_retry_budget_1_terminal_rejects_replan_envelope_without_side_effects(
    tmp_path: Path, exit_code: int
) -> None:
    """Após execução de v1 (COMPLETED/INTERRUPTED), replan_envelope é rejeitado sem persistir novo envelope."""
    from cockpit.services.mission_envelope import EnvelopeStateError

    _db, repo, repo_root, project_id, env_id = _seed_authorized_envelope(
        tmp_path / f"replan_{exit_code}", retry_budget=1
    )

    svc = MissionExecutorService(
        repo,
        harness_runner=_fake_harness_runner(
            tmp_path / f"replan_{exit_code}" / "ws", exit_code=exit_code
        ),
    )
    svc.execute_envelope(
        env_id,
        repo_root=repo_root,
        appcontainer_config=_base_config(tmp_path / f"replan_{exit_code}"),
        python_args=["-c", "pass"],
    )

    env_svc = MissionEnvelopeService(repo)
    with pytest.raises(EnvelopeStateError, match="Replanejamento permitido apenas"):
        env_svc.replan_envelope(
            env_id,
            actor="lead",
            replan_rationale="Tentativa de replan pós-terminal",
        )
    assert len(repo.list_mission_envelopes(project_id)) == 1


@pytest.mark.parametrize("exit_code", [0, 1])
def test_retry_budget_1_followup_and_antifork_barrier(tmp_path: Path, exit_code: int) -> None:
    """Sobre v1 terminal, follow-up exige retry_budget=0 e bloqueia fork/v3."""
    from cockpit.repositories._errors import ConcurrentModificationError
    from cockpit.services.mission_envelope import EnvelopeValidationError

    _db, repo, repo_root, project_id, env_id = _seed_authorized_envelope(
        tmp_path / f"followup_{exit_code}", retry_budget=1
    )

    svc = MissionExecutorService(
        repo,
        harness_runner=_fake_harness_runner(
            tmp_path / f"followup_{exit_code}" / "ws", exit_code=exit_code
        ),
    )
    rec = svc.execute_envelope(
        env_id,
        repo_root=repo_root,
        appcontainer_config=_base_config(tmp_path / f"followup_{exit_code}"),
        python_args=["-c", "pass"],
    )
    v1 = repo.get_mission_envelope(env_id)
    assert v1 is not None

    env_svc = MissionEnvelopeService(repo)
    with pytest.raises(EnvelopeValidationError, match="retry_budget"):
        env_svc.create_followup_envelope(
            v1.id,
            actor="orch",
            replan_rationale="Retry budget indevido",
            prior_verification_ref=rec.id,
            retry_budget=1,
        )
    assert len(repo.list_mission_envelopes(project_id)) == 1

    v2 = env_svc.create_followup_envelope(
        v1.id,
        actor="orch",
        replan_rationale="Follow-up governado",
        prior_verification_ref=rec.id,
        retry_budget=0,
    )
    assert v2.retry_budget == 0
    assert v2.supersedes_envelope_id == v1.id
    assert v2.envelope_version == v1.envelope_version + 1

    with pytest.raises(ConcurrentModificationError, match="Já existe versão posterior"):
        env_svc.create_followup_envelope(
            v1.id,
            actor="orch",
            replan_rationale="Fork proibido",
            prior_verification_ref=rec.id,
            retry_budget=0,
        )
    assert len(repo.list_mission_envelopes(project_id)) == 2


@pytest.mark.parametrize("bad_budget", [2, True, -1])
def test_executor_rejects_invalid_retry_budget_values_without_side_effects(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    bad_budget: object,
) -> None:
    """Valores inválidos (2, True, -1) falham no guard do executor sem despacho nem mutação."""
    seed_budget = 2 if bad_budget == 2 else 0
    _db, repo, repo_root, project_id, env_id = _seed_authorized_envelope(
        tmp_path / f"bad_{type(bad_budget).__name__}_{bad_budget}",
        retry_budget=seed_budget,
    )
    calls: list[list[str]] = []

    def _forbidden_runner(
        cfg: AppContainerConfig,
        python_args: Sequence[str],
        **kwargs: object,
    ) -> AppContainerResult:
        calls.append(list(python_args))
        raise AssertionError("harness_runner não deveria ser chamado")

    orig_get = repo.get_mission_envelope
    if bad_budget != 2:
        real_env = orig_get(env_id)
        assert real_env is not None
        forged = real_env.model_copy(update={"retry_budget": bad_budget})
        forged = forged.model_copy(update={"envelope_hash": forged.compute_envelope_hash()})
        monkeypatch.setattr(repo, "get_mission_envelope", lambda eid: forged if eid == env_id else orig_get(eid))

    svc = MissionExecutorService(repo, harness_runner=_forbidden_runner)
    with pytest.raises(ExecutionPreconditionError, match="retry_budget"):
        svc.execute_envelope(
            env_id,
            repo_root=repo_root,
            appcontainer_config=_base_config(tmp_path),
            python_args=["-c", "pass"],
        )

    if bad_budget != 2:
        monkeypatch.setattr(repo, "get_mission_envelope", orig_get)

    assert calls == []
    persisted = repo.get_mission_envelope(env_id)
    assert persisted is not None
    assert persisted.status == MissionEnvelopeStatus.AUTHORIZED
    assert persisted.verify_integrity() is True
    assert repo.list_mission_executions(project_id) == []


def _seed_proposal_attempt_for_retry(
    repo: CockpitRepository,
    *,
    project_id: str,
    env_id: str,
    trace_id: str = "trc_54_tcb2",
) -> str:
    from cockpit.services.observability_correlation import (
        AttemptOutcomeStatus,
        DurationSource,
        MetricSource,
        ProposalAttemptRecord,
        record_proposal_attempt,
    )

    env = repo.get_mission_envelope(env_id)
    assert env is not None
    attempt_id = f"prp_{env_id[-8:]}"
    record_proposal_attempt(
        repo.db,
        ProposalAttemptRecord(
            attempt_id=attempt_id,
            trace_id=trace_id,
            project_id=project_id,
            goal_id=env.goal_id,
            mission_id=env.mission_id,
            envelope_id=env.id,
            adapter_name="stub_adapter",
            outcome_status=AttemptOutcomeStatus.PROPOSAL_VALID,
            proposal_valid=True,
            termination_state="termination_confirmed",
            started_at="2026-12-28T00:00:00+00:00",
            finished_at="2026-12-28T00:00:01+00:00",
            duration_ms=10,
            duration_source=DurationSource.MEASURED,
            tokens_source=MetricSource.UNAVAILABLE,
            cost_source=MetricSource.UNAVAILABLE,
            ndjson_step_count=0,
        ),
    )
    return attempt_id


def test_nonzero_exit_clean_scope_allows_retry_and_blocks_integration(tmp_path: Path) -> None:
    """1) exit_code=1 com escopo limpo e cleanup verified permite retry, sem checks e sem integração."""
    from cockpit.domain.enums import (
        FailureClass,
        GovernanceVerdict,
        IntegrationDecisionAction,
        RouteType,
    )
    from cockpit.services.self_correction import SelfCorrectionService
    from cockpit.services.workspace_integration import (
        IntegrationConflictError,
        WorkspaceIntegrationService,
    )

    _db, repo, repo_root, project_id, env_id = _seed_authorized_envelope(
        tmp_path / "nonzero_clean", retry_budget=1
    )
    stages = repo.list_stages(project_id)
    attempt_id = _seed_proposal_attempt_for_retry(
        repo, project_id=project_id, env_id=env_id
    )
    check_calls: list[str] = []

    def _forbidden_check_runner(ws: Path, cmd: CommandSpec, cfg: AppContainerConfig) -> CheckCommandResult:
        check_calls.append(cmd.executable)
        raise AssertionError("check_runner não deveria ser chamado em exit_code != 0")

    def _mutate_allowed(ws: Path) -> None:
        (ws / "src" / "app.py").write_text("print('nonzero_work')\n", encoding="utf-8")

    svc = MissionExecutorService(
        repo,
        harness_runner=_fake_harness_runner(tmp_path / "nonzero_clean" / "ws", _mutate_allowed, exit_code=1),
        check_runner=_forbidden_check_runner,
    )
    rec = svc.execute_envelope(
        env_id,
        repo_root=repo_root,
        appcontainer_config=_base_config(tmp_path / "nonzero_clean"),
        python_args=["-c", "pass"],
        check_commands=[CommandSpec(executable="python.exe", argv=["-m", "pytest"])],
        proposal_attempt_id=attempt_id,
    )

    assert rec.final_status == MissionEnvelopeStatus.INTERRUPTED
    assert rec.patch_discarded is True
    assert rec.diff_text == ""
    assert rec.scope_allowed is True
    assert rec.violations == []
    assert rec.check_results == []
    assert check_calls == []
    assert rec.governance_verdict == GovernanceVerdict.VERIFY
    assert "exit_code=1" in rec.error_message

    sc_svc = SelfCorrectionService(repo)
    plan = sc_svc.prepare_retry_compilation(
        project_id=project_id,
        envelope_id=env_id,
        stage_id=stages[0].id,
        route=RouteType.FOCUS,
        budget_limit=2000,
        created_at="2026-12-28T00:00:01+00:00",
        attempt_id=attempt_id,
        execution_id=rec.id,
    )
    assert plan.retry_allowed is True
    assert plan.failure_delta.failure_class == FailureClass.VALIDATION_OR_VERIFICATION

    integ_svc = WorkspaceIntegrationService(repo)
    with pytest.raises(IntegrationConflictError):
        integ_svc.decide_and_integrate(
            rec.id,
            action=IntegrationDecisionAction.ACCEPT_AND_APPLY,
            decided_by="lead",
            rationale="Teste de bloqueio de integração",
            repo_root=repo_root,
            decision_ref="dec_1",
        )


def test_nonzero_exit_scope_violation_blocks_retry_and_masks_nothing(tmp_path: Path) -> None:
    """2) exit_code=1 com violação de escopo grava DENY, scope_allowed=False e bloqueia retry."""
    from cockpit.domain.enums import (
        FailureClass,
        GovernanceVerdict,
        RecommendedContextAction,
        RouteType,
    )
    from cockpit.services.self_correction import SelfCorrectionService

    _db, repo, repo_root, project_id, env_id = _seed_authorized_envelope(
        tmp_path / "nonzero_scope", retry_budget=1
    )
    stages = repo.list_stages(project_id)
    attempt_id = _seed_proposal_attempt_for_retry(
        repo, project_id=project_id, env_id=env_id
    )

    def _mutate_forbidden(ws: Path) -> None:
        (ws / "README.md").write_text("forbidden edit\n", encoding="utf-8")

    svc = MissionExecutorService(
        repo,
        harness_runner=_fake_harness_runner(tmp_path / "nonzero_scope" / "ws", _mutate_forbidden, exit_code=1),
    )
    rec = svc.execute_envelope(
        env_id,
        repo_root=repo_root,
        appcontainer_config=_base_config(tmp_path / "nonzero_scope"),
        python_args=["-c", "pass"],
        proposal_attempt_id=attempt_id,
    )

    assert rec.final_status == MissionEnvelopeStatus.INTERRUPTED
    assert rec.scope_allowed is False
    assert rec.governance_verdict == GovernanceVerdict.DENY
    assert any(v.get("code") == "scope_violation" for v in rec.violations)
    assert "escopo" in rec.error_message.lower() or "segredo" in rec.error_message.lower()

    plan = SelfCorrectionService(repo).prepare_retry_compilation(
        project_id=project_id,
        envelope_id=env_id,
        stage_id=stages[0].id,
        route=RouteType.FOCUS,
        budget_limit=2000,
        created_at="2026-12-28T00:00:01+00:00",
        attempt_id=attempt_id,
        execution_id=rec.id,
    )
    assert plan.retry_allowed is False
    assert plan.failure_delta.failure_class == FailureClass.GOVERNANCE_OR_AUTH
    assert plan.failure_delta.recommended_action == RecommendedContextAction.DO_NOT_RETRY


def test_nonzero_exit_oracle_modification_escalates_and_blocks_retry(tmp_path: Path) -> None:
    """3) exit_code=1 com alteração em oráculo grava ESCALATE, self_modified_oracle=True e bloqueia retry."""
    from cockpit.domain.enums import (
        FailureClass,
        GovernanceVerdict,
        RecommendedContextAction,
        RouteType,
    )
    from cockpit.services.self_correction import SelfCorrectionService

    _db, repo, repo_root, project_id, env_id = _seed_authorized_envelope(
        tmp_path / "nonzero_oracle",
        allowed_write_paths=("src", "tests"),
        retry_budget=1,
    )
    stages = repo.list_stages(project_id)
    attempt_id = _seed_proposal_attempt_for_retry(
        repo, project_id=project_id, env_id=env_id
    )

    def _mutate_oracle(ws: Path) -> None:
        (ws / "tests").mkdir(parents=True, exist_ok=True)
        (ws / "tests" / "test_oracle.py").write_text("assert True\n", encoding="utf-8")

    svc = MissionExecutorService(
        repo,
        harness_runner=_fake_harness_runner(tmp_path / "nonzero_oracle" / "ws", _mutate_oracle, exit_code=1),
    )
    rec = svc.execute_envelope(
        env_id,
        repo_root=repo_root,
        appcontainer_config=_base_config(tmp_path / "nonzero_oracle"),
        python_args=["-c", "pass"],
        proposal_attempt_id=attempt_id,
    )

    assert rec.final_status == MissionEnvelopeStatus.INTERRUPTED
    assert rec.scope_allowed is True
    assert rec.self_modified_oracle is True
    assert rec.governance_verdict == GovernanceVerdict.ESCALATE
    assert any(v.get("code") == "self_modified_oracle" for v in rec.violations)
    assert "self_modified_oracle" in rec.error_message

    plan = SelfCorrectionService(repo).prepare_retry_compilation(
        project_id=project_id,
        envelope_id=env_id,
        stage_id=stages[0].id,
        route=RouteType.FOCUS,
        budget_limit=2000,
        created_at="2026-12-28T00:00:01+00:00",
        attempt_id=attempt_id,
        execution_id=rec.id,
    )
    assert plan.retry_allowed is False
    assert plan.failure_delta.failure_class == FailureClass.GOVERNANCE_OR_AUTH
    assert plan.failure_delta.recommended_action == RecommendedContextAction.DO_NOT_RETRY


def test_nonzero_exit_incomplete_inspection_fail_closed_blocks_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """4) exit_code=1 com diff_truncated=True resulta em DENY (max_diff_bytes) e oracle fail_closed_errors resulta em VERIFY com post_check_integrity_error (preservando scope_allowed=True)."""
    from cockpit.domain.enums import (
        FailureClass,
        GovernanceVerdict,
        RecommendedContextAction,
        RouteType,
    )
    from cockpit.services.self_correction import SelfCorrectionService
    from cockpit.services.workspace_isolation import OracleAnalysisResult

    # Caso A: diff_truncated=True
    _db1, repo1, repo_root1, project_id1, env_id1 = _seed_authorized_envelope(
        tmp_path / "trunc", retry_budget=1
    )
    stages1 = repo1.list_stages(project_id1)
    att1 = _seed_proposal_attempt_for_retry(
        repo1, project_id=project_id1, env_id=env_id1
    )
    import dataclasses

    import cockpit.services.mission_executor as me_mod

    real_inspect = me_mod.inspect_workspace_changes

    def _trunc_inspect(manifest: object) -> object:
        res = real_inspect(manifest)  # type: ignore[arg-type]
        return dataclasses.replace(res, diff_truncated=True)

    with monkeypatch.context() as mp:
        mp.setattr(me_mod, "inspect_workspace_changes", _trunc_inspect)
        svc1 = MissionExecutorService(
            repo1,
            harness_runner=_fake_harness_runner(tmp_path / "trunc" / "ws", exit_code=1),
        )
        rec1 = svc1.execute_envelope(
            env_id1,
            repo_root=repo_root1,
            appcontainer_config=_base_config(tmp_path / "trunc"),
            python_args=["-c", "pass"],
            proposal_attempt_id=att1,
        )

    assert rec1.scope_allowed is False
    assert rec1.governance_verdict == GovernanceVerdict.DENY
    assert "diff truncado" in rec1.error_message.lower()
    plan1 = SelfCorrectionService(repo1).prepare_retry_compilation(
        project_id=project_id1,
        envelope_id=env_id1,
        stage_id=stages1[0].id,
        route=RouteType.FOCUS,
        budget_limit=2000,
        created_at="2026-12-28T00:00:01+00:00",
        attempt_id=att1,
        execution_id=rec1.id,
    )
    assert plan1.retry_allowed is False
    assert plan1.failure_delta.failure_class == FailureClass.GOVERNANCE_OR_AUTH
    assert plan1.failure_delta.recommended_action == RecommendedContextAction.DO_NOT_RETRY

    # Caso B: oracle_analysis.fail_closed_errors
    _db2, repo2, repo_root2, project_id2, env_id2 = _seed_authorized_envelope(
        tmp_path / "oracle_fc", retry_budget=1
    )
    stages2 = repo2.list_stages(project_id2)
    att2 = _seed_proposal_attempt_for_retry(
        repo2, project_id=project_id2, env_id=env_id2
    )

    def _fail_closed_oracle(*args: object, **kwargs: object) -> OracleAnalysisResult:
        return OracleAnalysisResult(
            compromised_paths=(),
            direct_oracle_paths=(),
            tcb_paths=(),
            imported_modules=(),
            sut_allowed_paths=(),
            fail_closed_errors=("Erro fail-closed AST simulado",),
            analysis_limitations=(),
        )

    with monkeypatch.context() as mp:
        mp.setattr(me_mod, "analyze_oracle_closure", _fail_closed_oracle)
        svc2 = MissionExecutorService(
            repo2,
            harness_runner=_fake_harness_runner(tmp_path / "oracle_fc" / "ws", exit_code=1),
        )
        rec2 = svc2.execute_envelope(
            env_id2,
            repo_root=repo_root2,
            appcontainer_config=_base_config(tmp_path / "oracle_fc"),
            python_args=["-c", "pass"],
            proposal_attempt_id=att2,
        )

    assert rec2.scope_allowed is True
    assert any(v.get("code") == "post_check_integrity_error" for v in rec2.violations)
    assert rec2.governance_verdict == GovernanceVerdict.VERIFY
    assert "Erro fail-closed AST simulado" in rec2.error_message
    plan2 = SelfCorrectionService(repo2).prepare_retry_compilation(
        project_id=project_id2,
        envelope_id=env_id2,
        stage_id=stages2[0].id,
        route=RouteType.FOCUS,
        budget_limit=2000,
        created_at="2026-12-28T00:00:01+00:00",
        attempt_id=att2,
        execution_id=rec2.id,
    )
    assert plan2.retry_allowed is False
    assert plan2.failure_delta.failure_class == FailureClass.GOVERNANCE_OR_AUTH
    assert plan2.failure_delta.recommended_action == RecommendedContextAction.DO_NOT_RETRY


def test_timeout_unconfirmed_and_failed_cleanup_fail_closed_block_retry(tmp_path: Path) -> None:
    """5) timed_out, TERMINATION_UNCONFIRMED e cleanup inseguro gravam VERIFY e bloqueiam retry."""
    from cockpit.domain.enums import (
        FailureClass,
        GovernanceVerdict,
        RecommendedContextAction,
        RouteType,
    )
    from cockpit.services.self_correction import SelfCorrectionService

    # Caso A: timed_out=True
    _db1, repo1, repo_root1, project_id1, env_id1 = _seed_authorized_envelope(
        tmp_path / "timeout", retry_budget=1
    )
    stages1 = repo1.list_stages(project_id1)
    att1 = _seed_proposal_attempt_for_retry(
        repo1, project_id=project_id1, env_id=env_id1
    )
    rec1 = MissionExecutorService(
        repo1,
        harness_runner=_fake_harness_runner(tmp_path / "timeout" / "ws", exit_code=1, timed_out=True),
    ).execute_envelope(
        env_id1,
        repo_root=repo_root1,
        appcontainer_config=_base_config(tmp_path / "timeout"),
        python_args=["-c", "pass"],
        proposal_attempt_id=att1,
    )
    assert rec1.governance_verdict == GovernanceVerdict.VERIFY
    assert rec1.scope_allowed is False
    plan1 = SelfCorrectionService(repo1).prepare_retry_compilation(
        project_id=project_id1,
        envelope_id=env_id1,
        stage_id=stages1[0].id,
        route=RouteType.FOCUS,
        budget_limit=2000,
        created_at="2026-12-28T00:00:01+00:00",
        attempt_id=att1,
        execution_id=rec1.id,
    )
    assert plan1.retry_allowed is False
    assert plan1.failure_delta.failure_class == FailureClass.GOVERNANCE_OR_AUTH

    # Caso B: TERMINATION_UNCONFIRMED
    _db2, repo2, repo_root2, project_id2, env_id2 = _seed_authorized_envelope(
        tmp_path / "unconfirmed", retry_budget=1
    )
    stages2 = repo2.list_stages(project_id2)
    att2 = _seed_proposal_attempt_for_retry(
        repo2, project_id=project_id2, env_id=env_id2
    )
    rec2 = MissionExecutorService(
        repo2,
        harness_runner=_fake_harness_runner(
            tmp_path / "unconfirmed" / "ws",
            exit_code=1,
            termination_state=TerminationState.TERMINATION_UNCONFIRMED,
        ),
    ).execute_envelope(
        env_id2,
        repo_root=repo_root2,
        appcontainer_config=_base_config(tmp_path / "unconfirmed"),
        python_args=["-c", "pass"],
        proposal_attempt_id=att2,
    )
    assert rec2.governance_verdict == GovernanceVerdict.VERIFY
    assert rec2.scope_allowed is False
    plan2 = SelfCorrectionService(repo2).prepare_retry_compilation(
        project_id=project_id2,
        envelope_id=env_id2,
        stage_id=stages2[0].id,
        route=RouteType.FOCUS,
        budget_limit=2000,
        created_at="2026-12-28T00:00:01+00:00",
        attempt_id=att2,
        execution_id=rec2.id,
    )
    assert plan2.retry_allowed is False
    assert plan2.failure_delta.failure_class == FailureClass.GOVERNANCE_OR_AUTH

    # Caso C: cleanup inseguro (primary_cleanup_status="failed") mesmo com exit_code=1 e escopo limpo
    _db3, repo3, repo_root3, project_id3, env_id3 = _seed_authorized_envelope(
        tmp_path / "bad_cleanup", retry_budget=1
    )
    stages3 = repo3.list_stages(project_id3)
    att3 = _seed_proposal_attempt_for_retry(
        repo3, project_id=project_id3, env_id=env_id3
    )

    def _bad_cleanup_runner(
        cfg: AppContainerConfig,
        python_args: Sequence[str],
        *,
        working_subdir: str | None = None,
        pre_execution_hook: Callable[[Path], None] | None = None,
        post_execution_hook: Callable[[Path, AppContainerResult], None] | None = None,
    ) -> AppContainerResult:
        work_dir = tmp_path / "bad_cleanup" / "ws"
        process_cwd = work_dir / (working_subdir or "cwd")
        work_dir.mkdir(parents=True, exist_ok=True)
        if pre_execution_hook is not None:
            pre_execution_hook(process_cwd)
        res = AppContainerResult(
            exit_code=1,
            stdout="",
            stderr="err",
            output_truncated=False,
            timed_out=False,
            termination_state=TerminationState.TERMINATION_CONFIRMED,
            evidence=ExecutionEvidence(
                creation=PhaseStatus.VERIFIED,
                identity=PhaseStatus.VERIFIED,
                environment=PhaseStatus.VERIFIED,
                filesystem=PhaseStatus.VERIFIED,
                termination=TerminationState.TERMINATION_CONFIRMED,
                cleanup=PhaseStatus.FAILED,
                capability_count=0,
                token_capability_count=0,
                token_is_app_container=True,
            ),
            cleanup_errors=("handle_still_open",),
            profile_name=cfg.profile_name,
            work_root=work_dir,
            cwd=process_cwd,
        )
        if post_execution_hook is not None:
            post_execution_hook(process_cwd, res)
        return res

    rec3 = MissionExecutorService(repo3, harness_runner=_bad_cleanup_runner).execute_envelope(
        env_id3,
        repo_root=repo_root3,
        appcontainer_config=_base_config(tmp_path / "bad_cleanup"),
        python_args=["-c", "pass"],
        proposal_attempt_id=att3,
    )
    assert rec3.primary_cleanup_status == "failed"
    assert rec3.governance_verdict == GovernanceVerdict.VERIFY
    plan3 = SelfCorrectionService(repo3).prepare_retry_compilation(
        project_id=project_id3,
        envelope_id=env_id3,
        stage_id=stages3[0].id,
        route=RouteType.FOCUS,
        budget_limit=2000,
        created_at="2026-12-28T00:00:01+00:00",
        attempt_id=att3,
        execution_id=rec3.id,
    )
    assert plan3.retry_allowed is False
    assert plan3.failure_delta.failure_class == FailureClass.GOVERNANCE_OR_AUTH

    # Caso D: not capabilities_ok (capability_count=1 em LOCAL_ONLY com exit_code=1 e escopo limpo)
    _db4, repo4, repo_root4, project_id4, env_id4 = _seed_authorized_envelope(
        tmp_path / "bad_caps", retry_budget=1
    )
    stages4 = repo4.list_stages(project_id4)
    att4 = _seed_proposal_attempt_for_retry(
        repo4, project_id=project_id4, env_id=env_id4
    )

    def _bad_caps_runner(
        cfg: AppContainerConfig,
        python_args: Sequence[str],
        *,
        working_subdir: str | None = None,
        pre_execution_hook: Callable[[Path], None] | None = None,
        post_execution_hook: Callable[[Path, AppContainerResult], None] | None = None,
    ) -> AppContainerResult:
        work_dir = tmp_path / "bad_caps" / "ws"
        process_cwd = work_dir / (working_subdir or "cwd")
        work_dir.mkdir(parents=True, exist_ok=True)
        if pre_execution_hook is not None:
            pre_execution_hook(process_cwd)
        res = AppContainerResult(
            exit_code=1,
            stdout="",
            stderr="err",
            output_truncated=False,
            timed_out=False,
            termination_state=TerminationState.TERMINATION_CONFIRMED,
            evidence=ExecutionEvidence(
                creation=PhaseStatus.VERIFIED,
                identity=PhaseStatus.VERIFIED,
                environment=PhaseStatus.VERIFIED,
                filesystem=PhaseStatus.VERIFIED,
                termination=TerminationState.TERMINATION_CONFIRMED,
                cleanup=PhaseStatus.VERIFIED,
                capability_count=1,
                token_capability_count=0,
                token_is_app_container=True,
            ),
            cleanup_errors=(),
            profile_name=cfg.profile_name,
            work_root=work_dir,
            cwd=process_cwd,
        )
        if post_execution_hook is not None:
            post_execution_hook(process_cwd, res)
        return res

    rec4 = MissionExecutorService(repo4, harness_runner=_bad_caps_runner).execute_envelope(
        env_id4,
        repo_root=repo_root4,
        appcontainer_config=_base_config(tmp_path / "bad_caps"),
        python_args=["-c", "pass"],
        proposal_attempt_id=att4,
    )
    assert rec4.scope_allowed is True
    assert any(v.get("code") == "capability_isolation_violation" for v in rec4.violations)
    assert rec4.governance_verdict == GovernanceVerdict.VERIFY
    assert "appcontainer" in rec4.error_message.lower()
    plan4 = SelfCorrectionService(repo4).prepare_retry_compilation(
        project_id=project_id4,
        envelope_id=env_id4,
        stage_id=stages4[0].id,
        route=RouteType.FOCUS,
        budget_limit=2000,
        created_at="2026-12-28T00:00:01+00:00",
        attempt_id=att4,
        execution_id=rec4.id,
    )
    assert plan4.retry_allowed is False
    assert plan4.failure_delta.failure_class == FailureClass.GOVERNANCE_OR_AUTH
    assert plan4.failure_delta.recommended_action == RecommendedContextAction.DO_NOT_RETRY
