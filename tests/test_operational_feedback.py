"""Testes unitários para Etapa 4A (OperationalFeedbackService -> EngineeringMemory Candidata)."""

from __future__ import annotations

import shutil
import subprocess
from collections.abc import Callable, Sequence
from pathlib import Path

import pytest

from cockpit.domain.enums import (
    EngineeringMemoryType,
    IntegrationDecisionAction,
    LifecycleState,
    MemoryReviewState,
    MemoryValidityStatus,
    StageStatus,
)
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
from cockpit.services.engineering_memory import EngineeringMemoryService, MemoryStateError
from cockpit.services.mission_envelope import MissionEnvelopeService
from cockpit.services.mission_executor import MissionExecutorService
from cockpit.services.operational_feedback import (
    FeedbackDuplicateError,
    FeedbackNotFoundError,
    FeedbackValidationError,
    OperationalFeedbackService,
)
from cockpit.services.workspace_integration import WorkspaceIntegrationService


def _init_git_repo(repo_dir: Path) -> None:
    repo_dir.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init"], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "ci@cockpit.local"], cwd=repo_dir, check=True)
    subprocess.run(["git", "config", "user.name", "Cockpit CI"], cwd=repo_dir, check=True)
    (repo_dir / "src").mkdir(exist_ok=True)
    (repo_dir / "src" / "app.py").write_text("print('base')\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo_dir, check=True, capture_output=True)


def _seed_execution(
    tmp_path: Path,
    *,
    timed_out: bool = False,
    exit_code: int = 0,
    termination_state: TerminationState = TerminationState.TERMINATION_CONFIRMED,
) -> tuple[CockpitRepository, Path, str]:
    db = Database(tmp_path / "fb.db")
    repo = CockpitRepository(db)
    project = repo.create_project(Project(name="Feedback 4A", north_star="Aprender com execuções"))
    stage = repo.create_stage(
        Stage(
            project_id=project.id,
            title="Etapa 4A",
            objective="Feedback",
            status=StageStatus.ACTIVE,
        )
    )
    dec = repo.create_decision(
        Decision(
            project_id=project.id,
            stage_id=stage.id,
            statement="Autorizar",
            rationale="OK",
            author="lead",
            lifecycle_state=LifecycleState.APPROVED,
        )
    )
    repo_root = tmp_path / "repo"
    _init_git_repo(repo_root)

    env_svc = MissionEnvelopeService(repo)
    env = env_svc.create_envelope(
        project_id=project.id,
        goal_id="goal_4a",
        base_ref="HEAD",
        objective="Atualizar src/app.py",
        allowed_read_paths=["."],
        allowed_write_paths=["src"],
        allowed_commands=[CommandSpec(executable="python.exe", argv=["-c", "pass"])],
        execution_policy_id="local_only",
        acceptance_criteria=["pytest pass"],
    )
    env = env_svc.validate_envelope(env.id, actor="validator")
    env = env_svc.authorize_envelope(env.id, authorized_by="lead", authorization_ref=dec.id)

    def _runner(
        config: AppContainerConfig,
        python_args: Sequence[str],
        *,
        working_subdir: str | None = None,
        pre_execution_hook: Callable[[Path], None] | None = None,
        post_execution_hook: Callable[[Path, AppContainerResult], None] | None = None,
    ) -> AppContainerResult:
        work_dir = tmp_path / "sb"
        if work_dir.exists():
            shutil.rmtree(work_dir)
        process_cwd = work_dir / (working_subdir or "cwd")
        work_dir.mkdir(parents=True, exist_ok=True)
        try:
            if pre_execution_hook is not None:
                pre_execution_hook(process_cwd)
            (process_cwd / "src" / "app.py").write_text("print('ok')\n", encoding="utf-8")
            res = AppContainerResult(
                exit_code=exit_code,
                stdout="OK",
                stderr="",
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
                profile_name="cockpit.ac.4a",
                work_root=work_dir,
                cwd=process_cwd,
            )
            if post_execution_hook is not None:
                post_execution_hook(process_cwd, res)
            return res
        finally:
            if work_dir.exists():
                shutil.rmtree(work_dir, ignore_errors=True)

    exec_svc = MissionExecutorService(repo, harness_runner=_runner)
    rec = exec_svc.execute_envelope(
        env.id,
        repo_root=repo_root,
        appcontainer_config=AppContainerConfig(
            python_exe=tmp_path / "python.exe",
            sandbox_root=tmp_path / "sandbox",
        ),
        python_args=["-c", "pass"],
    )
    return repo, repo_root, rec.id


def test_build_draft_and_record_candidate_from_completed_applied_execution(
    tmp_path: Path,
) -> None:
    repo, repo_root, exec_id = _seed_execution(tmp_path)
    int_svc = WorkspaceIntegrationService(repo)
    int_svc.decide_and_integrate(
        exec_id,
        action=IntegrationDecisionAction.ACCEPT_AND_APPLY,
        decided_by="lead",
        rationale="Aplicado",
        repo_root=repo_root,
    )

    fb_svc = OperationalFeedbackService(repo)
    draft = fb_svc.build_feedback_draft(exec_id)
    assert draft.memory_type == EngineeringMemoryType.LESSON_LEARNED
    assert len(draft.evidence_ids) == 1
    assert draft.applicability_scope == ["src"]
    assert draft.transient_env_failure is False
    assert draft.integration_status == "applied"

    mem = fb_svc.record_feedback_candidate(exec_id, author="lead")
    assert mem.validity_status == MemoryValidityStatus.CANDIDATE
    assert mem.review_state == MemoryReviewState.UNREVIEWED
    assert mem.evidence_ids == draft.evidence_ids
    assert mem.origin_kind == "mission_execution"
    assert mem.origin_ref == exec_id

    # Duplicidade bloqueada
    with pytest.raises(FeedbackDuplicateError):
        fb_svc.record_feedback_candidate(exec_id, author="lead")


def test_interrupted_timeout_execution_suggests_non_factual_and_blocks_active_promotion(
    tmp_path: Path,
) -> None:
    repo, _repo_root, exec_id = _seed_execution(
        tmp_path,
        timed_out=True,
        exit_code=1,
        termination_state=TerminationState.TERMINATION_UNCONFIRMED,
    )
    fb_svc = OperationalFeedbackService(repo)
    draft = fb_svc.build_feedback_draft(exec_id)
    assert draft.evidence_ids == []
    assert draft.transient_env_failure is True
    assert draft.memory_type == EngineeringMemoryType.HYPOTHESIS

    mem = fb_svc.record_feedback_candidate(exec_id, author="dev")
    assert mem.validity_status == MemoryValidityStatus.CANDIDATE
    assert mem.transient_env_failure is True

    # Garante que transient_env_failure=True continua barrado de ACTIVE na revisão 2B
    mem_svc = EngineeringMemoryService(repo)
    with pytest.raises(MemoryStateError, match="transient_env_failure=True"):
        mem_svc.review_memory(
            mem.id,
            approved=True,
            reviewed_by="lead",
            review_rationale="Tentativa de promoção",
        )


def test_feedback_not_found_and_secret_rejection_without_leak(tmp_path: Path) -> None:
    repo, _repo_root, exec_id = _seed_execution(tmp_path)
    fb_svc = OperationalFeedbackService(repo)

    with pytest.raises(FeedbackNotFoundError):
        fb_svc.build_feedback_draft("exe_missing")

    secret = "ghp_1234567890abcdefghijklmnopqrstuvwx99"
    with pytest.raises(FeedbackValidationError) as exc_info:
        fb_svc.record_feedback_candidate(
            exec_id,
            author="dev",
            summary=f"Token usado: {secret}",
        )
    assert secret not in str(exc_info.value)
