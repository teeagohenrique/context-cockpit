"""Testes unitários para L3 Etapa 3 (WorkspaceIntegrationService + Migration 015)."""

from __future__ import annotations

import shutil
import sqlite3
import subprocess
from collections.abc import Callable, Sequence
from pathlib import Path

import pytest

from cockpit.domain.enums import (
    IntegrationDecisionAction,
    IntegrationStatus,
    LifecycleState,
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
from cockpit.services.mission_envelope import MissionEnvelopeService
from cockpit.services.mission_executor import MissionExecutorService
from cockpit.services.workspace_integration import (
    IntegrationConflictError,
    IntegrationDriftError,
    IntegrationValidationError,
    WorkspaceIntegrationService,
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


def _seed_completed_execution(tmp_path: Path) -> tuple[Database, CockpitRepository, Path, str, str]:
    db = Database(tmp_path / "int.db")
    repo = CockpitRepository(db)
    repo_root = tmp_path / "main_repo"
    head_sha = _init_git_repo(repo_root)
    project = repo.create_project(
        Project(
            name="Integration",
            north_star="Governed patch apply",
            source_root=str(repo_root),
        )
    )
    stage = repo.create_stage(
        Stage(
            project_id=project.id,
            title="Etapa 3C",
            objective="Testar integração",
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

    env_svc = MissionEnvelopeService(repo)
    env = env_svc.create_envelope(
        project_id=project.id,
        goal_id="goal_3c",
        base_ref="HEAD",
        objective="Atualizar src/app.py",
        allowed_read_paths=["."],
        allowed_write_paths=["src"],
        forbidden_paths=["README.md"],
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
        work_dir = tmp_path / "sb_run"
        if work_dir.exists():
            shutil.rmtree(work_dir)
        process_cwd = work_dir / (working_subdir or "cwd")
        work_dir.mkdir(parents=True, exist_ok=True)
        try:
            if pre_execution_hook is not None:
                pre_execution_hook(process_cwd)
            (process_cwd / "src" / "app.py").write_text(
                "print('integrated_patch')\n", encoding="utf-8"
            )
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
                profile_name="cockpit.ac.3c",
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
    return db, repo, repo_root, rec.id, head_sha


def test_accept_and_apply_preserves_unrelated_changes_and_enforces_idempotency(
    tmp_path: Path,
) -> None:
    db, repo, repo_root, exec_id, head_sha = _seed_completed_execution(tmp_path)
    # Alteração local não relacionada em README.md deve ser preservada!
    (repo_root / "README.md").write_text("# Demo\nLocal edit preserved\n", encoding="utf-8")

    svc = WorkspaceIntegrationService(repo)
    rec, events = svc.decide_and_integrate(
        exec_id,
        action=IntegrationDecisionAction.ACCEPT_AND_APPLY,
        decided_by="lead",
        rationale="Patch revisado e aprovado para working tree.",
        repo_root=repo_root,
    )
    assert rec.status == IntegrationStatus.APPLIED
    assert rec.observed_head_sha == head_sha
    assert [e.to_status for e in events] == [
        IntegrationStatus.APPLYING,
        IntegrationStatus.APPLIED,
    ]
    assert (repo_root / "src" / "app.py").read_text(encoding="utf-8") == "print('integrated_patch')\n"
    assert "Local edit preserved" in (repo_root / "README.md").read_text(encoding="utf-8")

    # Nenhum commit automático foi criado
    current_head = subprocess.check_output(
        ["git", "rev-parse", "HEAD"], cwd=repo_root, text=True
    ).strip()
    assert current_head == head_sha

    # Idempotência: segunda tentativa falha com IntegrationConflictError
    with pytest.raises(IntegrationConflictError):
        svc.decide_and_integrate(
            exec_id,
            action=IntegrationDecisionAction.ACCEPT_AND_APPLY,
            decided_by="lead",
            rationale="Duplicado",
            repo_root=repo_root,
        )

    # Ledger é estritamente append-only (triggers bloqueiam UPDATE/DELETE)
    with sqlite3.connect(db.db_path) as conn:
        with pytest.raises(sqlite3.DatabaseError, match="append_only_violation"):
            conn.execute("UPDATE workspace_integration_events SET rationale = 'hack'")
        with pytest.raises(sqlite3.DatabaseError, match="append_only_violation"):
            conn.execute("DELETE FROM workspace_integration_events")


def test_hold_then_reject_preserves_immutable_event_history(tmp_path: Path) -> None:
    _db, repo, _repo_root, exec_id, _sha = _seed_completed_execution(tmp_path)
    svc = WorkspaceIntegrationService(repo)

    held, events1 = svc.decide_and_integrate(
        exec_id,
        action=IntegrationDecisionAction.HOLD_FOR_REVIEW,
        decided_by="lead",
        rationale="Aguardando revisão de par.",
    )
    assert held.status == IntegrationStatus.HELD
    assert len(events1) == 1

    rejected, events2 = svc.decide_and_integrate(
        exec_id,
        action=IntegrationDecisionAction.REJECT_AND_DISCARD,
        decided_by="lead",
        rationale="Abordagem descartada após revisão.",
    )
    assert rejected.status == IntegrationStatus.REJECTED
    assert [e.to_status for e in events2] == [
        IntegrationStatus.HELD,
        IntegrationStatus.REJECTED,
    ]


def test_drift_blocks_on_head_change_and_dirty_target_file(tmp_path: Path) -> None:
    # 1. Deriva de HEAD -> DRIFT_BLOCKED
    sub1 = tmp_path / "head_drift"
    _db1, repo1, repo_root1, exec_id1, _sha1 = _seed_completed_execution(sub1)
    (repo_root1 / "README.md").write_text("# New commit\n", encoding="utf-8")
    subprocess.run(["git", "add", "README.md"], cwd=repo_root1, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "drift"], cwd=repo_root1, check=True, capture_output=True)

    svc1 = WorkspaceIntegrationService(repo1)
    with pytest.raises(IntegrationDriftError, match="Deriva detectada"):
        svc1.decide_and_integrate(
            exec_id1,
            action=IntegrationDecisionAction.ACCEPT_AND_APPLY,
            decided_by="lead",
            rationale="Tentar aplicar após commit externo",
            repo_root=repo_root1,
        )
    rec1, _ = svc1.get_integration_state(exec_id1)
    assert rec1 is not None and rec1.status == IntegrationStatus.DRIFT_BLOCKED
    assert (repo_root1 / "src" / "app.py").read_text(encoding="utf-8") == "print('base')\n"

    # 2. Arquivo-alvo modificado localmente -> DRIFT_BLOCKED
    sub2 = tmp_path / "dirty_target"
    _db2, repo2, repo_root2, exec_id2, _sha2 = _seed_completed_execution(sub2)
    (repo_root2 / "src" / "app.py").write_text("print('local_dirty')\n", encoding="utf-8")

    svc2 = WorkspaceIntegrationService(repo2)
    with pytest.raises(IntegrationDriftError, match="modificações locais"):
        svc2.decide_and_integrate(
            exec_id2,
            action=IntegrationDecisionAction.ACCEPT_AND_APPLY,
            decided_by="lead",
            rationale="Tentar sobrescrever arquivo-alvo sujo",
            repo_root=repo_root2,
        )
    assert (repo_root2 / "src" / "app.py").read_text(encoding="utf-8") == "print('local_dirty')\n"


def test_rejects_malicious_patch_paths_secrets_and_reconciles_failed_apply(
    tmp_path: Path,
) -> None:
    db, repo, repo_root, exec_id, _sha = _seed_completed_execution(tmp_path)
    svc = WorkspaceIntegrationService(repo)

    # 1. Caminho malicioso no diff_text (..)
    with db.transaction() as conn:
        conn.execute(
            """
            UPDATE mission_executions
            SET diff_text = '--- a/../evil.py\n+++ b/../evil.py\n@@ -1 +1 @@\n+x'
            WHERE id = ?
            """,
            (exec_id,),
        )
    with pytest.raises(IntegrationValidationError, match="Caminho inválido"):
        svc.decide_and_integrate(
            exec_id,
            action=IntegrationDecisionAction.ACCEPT_AND_APPLY,
            decided_by="lead",
            rationale="Path traversal",
            repo_root=repo_root,
        )

    # 2. Segredo no diff_text -> bloqueado
    with db.transaction() as conn:
        conn.execute(
            """
            UPDATE mission_executions
            SET diff_text = '--- a/src/app.py\n+++ b/src/app.py\n@@ -1 +1 @@\n+ghp_1234567890abcdefghijklmnopqrstuvwx99'
            WHERE id = ?
            """,
            (exec_id,),
        )
    with pytest.raises(IntegrationValidationError, match="segredo"):
        svc.decide_and_integrate(
            exec_id,
            action=IntegrationDecisionAction.ACCEPT_AND_APPLY,
            decided_by="lead",
            rationale="Secret in diff",
            repo_root=repo_root,
        )

    # 3. Reconciliação de estado APPLYING preso -> DRIFT_BLOCKED
    sub3 = tmp_path / "reconcile"
    db3, repo3, _repo3, exec_id3, _sha3 = _seed_completed_execution(sub3)
    svc3 = WorkspaceIntegrationService(repo3)
    svc3.decide_and_integrate(
        exec_id3,
        action=IntegrationDecisionAction.HOLD_FOR_REVIEW,
        decided_by="lead",
        rationale="Hold inicial",
    )
    with db3.transaction() as conn:
        conn.execute(
            "UPDATE workspace_integrations SET status = 'applying' WHERE execution_id = ?",
            (exec_id3,),
        )
    reconciled, evs = svc3.reconcile_integration(exec_id3, actor="ops")
    assert reconciled.status == IntegrationStatus.OUTCOME_UNKNOWN
    assert evs[-1].action == "reconciled"
    # Reaplicação após OUTCOME_UNKNOWN é permanentemente bloqueada
    with pytest.raises(IntegrationConflictError):
        svc3.decide_and_integrate(
            exec_id3,
            action=IntegrationDecisionAction.ACCEPT_AND_APPLY,
            decided_by="lead",
            rationale="Tentar reaplicar após resultado incerto",
            repo_root=_repo3,
        )

    # 4. Symlink mode 120000 e rename no diff -> IntegrationValidationError
    with db.transaction() as conn:
        conn.execute(
            """
            UPDATE mission_executions
            SET diff_text = 'diff --git a/src/app.py b/src/app.py\nnew file mode 120000\n--- /dev/null\n+++ b/src/app.py\n@@ -0,0 +1 @@\n+/etc/passwd'
            WHERE id = ?
            """,
            (exec_id,),
        )
    with pytest.raises(IntegrationValidationError, match="Modo de arquivo não autorizado"):
        svc.decide_and_integrate(
            exec_id,
            action=IntegrationDecisionAction.ACCEPT_AND_APPLY,
            decided_by="lead",
            rationale="Symlink mode",
            repo_root=repo_root,
        )

    with db.transaction() as conn:
        conn.execute(
            """
            UPDATE mission_executions
            SET diff_text = 'diff --git a/src/a.py b/src/b.py\nrename from src/a.py\nrename to src/b.py'
            WHERE id = ?
            """,
            (exec_id,),
        )
    with pytest.raises(IntegrationValidationError, match="rename/copy"):
        svc.decide_and_integrate(
            exec_id,
            action=IntegrationDecisionAction.ACCEPT_AND_APPLY,
            decided_by="lead",
            rationale="Rename",
            repo_root=repo_root,
        )


def test_rejects_subdirectory_repo_root_and_tampered_envelope(tmp_path: Path) -> None:
    db, repo, repo_root, exec_id, _sha = _seed_completed_execution(tmp_path)
    svc = WorkspaceIntegrationService(repo)

    # Subdiretório não coincide com git rev-parse --show-toplevel
    with pytest.raises(IntegrationValidationError, match="coincidir com a raiz Git"):
        svc.decide_and_integrate(
            exec_id,
            action=IntegrationDecisionAction.ACCEPT_AND_APPLY,
            decided_by="lead",
            rationale="Subdir",
            repo_root=repo_root / "src",
        )

    # Envelope adulterado -> IntegrationValidationError
    with db.transaction() as conn:
        conn.execute("UPDATE mission_envelopes SET envelope_hash = 'sha256:tampered'")
    with pytest.raises(IntegrationValidationError, match="integridade"):
        svc.decide_and_integrate(
            exec_id,
            action=IntegrationDecisionAction.HOLD_FOR_REVIEW,
            decided_by="lead",
            rationale="Check integrity",
        )


def test_interrupted_apply_recovery_partial_failure_and_decision_transitions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1. Processo encerrado imediatamente ANTES de git apply (repo limpo -> reconciliação prova não aplicado -> HELD -> aceita aplicar)
    sub1 = tmp_path / "before_apply"
    db1, repo1, repo_root1, exec_id1, _sha1 = _seed_completed_execution(sub1)
    svc1 = WorkspaceIntegrationService(repo1)
    svc1.decide_and_integrate(
        exec_id1,
        action=IntegrationDecisionAction.HOLD_FOR_REVIEW,
        decided_by="lead",
        rationale="Hold",
    )
    with db1.transaction() as conn:
        conn.execute(
            "UPDATE workspace_integrations SET status = 'applying' WHERE execution_id = ?",
            (exec_id1,),
        )
    rec1, _ = svc1.reconcile_integration(exec_id1, repo_root=repo_root1)
    assert rec1.status == IntegrationStatus.HELD
    applied1, _ = svc1.decide_and_integrate(
        exec_id1,
        action=IntegrationDecisionAction.ACCEPT_AND_APPLY,
        decided_by="lead",
        rationale="Aplicar após prova de que não foi aplicado",
        repo_root=repo_root1,
    )
    assert applied1.status == IntegrationStatus.APPLIED

    # 2. Processo encerrado imediatamente DEPOIS de git apply, antes da finalização SQLite -> OUTCOME_UNKNOWN e bloqueio de reaplicação
    sub2 = tmp_path / "after_apply"
    db2, repo2, repo_root2, exec_id2, _sha2 = _seed_completed_execution(sub2)
    svc2 = WorkspaceIntegrationService(repo2)
    svc2.decide_and_integrate(
        exec_id2,
        action=IntegrationDecisionAction.HOLD_FOR_REVIEW,
        decided_by="lead",
        rationale="Hold",
    )
    (repo_root2 / "src" / "app.py").write_text("print('integrated_patch')\n", encoding="utf-8")
    with db2.transaction() as conn:
        conn.execute(
            "UPDATE workspace_integrations SET status = 'applying' WHERE execution_id = ?",
            (exec_id2,),
        )
    rec2, _ = svc2.reconcile_integration(exec_id2, repo_root=repo_root2)
    assert rec2.status == IntegrationStatus.OUTCOME_UNKNOWN
    with pytest.raises(IntegrationConflictError):
        svc2.decide_and_integrate(
            exec_id2,
            action=IntegrationDecisionAction.ACCEPT_AND_APPLY,
            decided_by="lead",
            rationale="Não pode reaplicar",
            repo_root=repo_root2,
        )

    # 3. Falha parcial/erro inesperado no git apply -> APPLY_FAILED (bloqueado contra reaplicação direta)
    sub3 = tmp_path / "apply_failed"
    _db3, repo3, repo_root3, exec_id3, _sha3 = _seed_completed_execution(sub3)
    svc3 = WorkspaceIntegrationService(repo3)
    import cockpit.services.workspace_integration as wi_mod

    orig_run_git = wi_mod._run_git

    def _fail_on_apply(r: Path, args: list[str], **kwargs):
        if args == ["apply", "-"]:
            return subprocess.CompletedProcess(args, 1, b"", b"partial write failure")
        return orig_run_git(r, args, **kwargs)

    monkeypatch.setattr(wi_mod, "_run_git", _fail_on_apply)
    with pytest.raises(wi_mod.WorkspaceIntegrationError, match="git apply falhou"):
        svc3.decide_and_integrate(
            exec_id3,
            action=IntegrationDecisionAction.ACCEPT_AND_APPLY,
            decided_by="lead",
            rationale="Aplicar",
            repo_root=repo_root3,
        )
    st3, _ = svc3.get_integration_state(exec_id3)
    assert st3 is not None and st3.status == IntegrationStatus.APPLY_FAILED

    # 4. Rejeição seguida de tentativa de aceitação -> IntegrationConflictError
    sub4 = tmp_path / "reject_then_apply"
    _db4, repo4, repo_root4, exec_id4, _sha4 = _seed_completed_execution(sub4)
    svc4 = WorkspaceIntegrationService(repo4)
    rej, _ = svc4.decide_and_integrate(
        exec_id4,
        action=IntegrationDecisionAction.REJECT_AND_DISCARD,
        decided_by="lead",
        rationale="Rejeitado",
    )
    assert rej.status == IntegrationStatus.REJECTED
    with pytest.raises(IntegrationConflictError):
        svc4.decide_and_integrate(
            exec_id4,
            action=IntegrationDecisionAction.ACCEPT_AND_APPLY,
            decided_by="lead",
            rationale="Tentar aceitar após rejeição",
            repo_root=repo_root4,
        )
    with pytest.raises(IntegrationConflictError):
        svc4.decide_and_integrate(
            exec_id4,
            action=IntegrationDecisionAction.HOLD_FOR_REVIEW,
            decided_by="lead",
            rationale="Hold após rejeição",
        )
    with pytest.raises(IntegrationConflictError):
        svc1.decide_and_integrate(
            exec_id1,
            action=IntegrationDecisionAction.HOLD_FOR_REVIEW,
            decided_by="lead",
            rationale="Hold após APPLIED",
        )


def test_reconcile_integration_rejects_untrusted_repo_root_without_side_effects(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import os

    import cockpit.services.workspace_integration as wi_mod

    db, repo, repo_root, exec_id, _sha = _seed_completed_execution(tmp_path / "svc_guard")
    svc = WorkspaceIntegrationService(repo)
    svc.decide_and_integrate(
        exec_id,
        action=IntegrationDecisionAction.HOLD_FOR_REVIEW,
        decided_by="lead",
        rationale="Hold inicial",
    )
    with db.transaction() as conn:
        conn.execute(
            "UPDATE workspace_integrations SET status = 'apply_failed' WHERE execution_id = ?",
            (exec_id,),
        )

    outside_repo = tmp_path / "outside_repo"
    _init_git_repo(outside_repo)
    missing_dir = repo_root / "missing_subdir"
    traversal_dir = repo_root / ".." / "outside_repo"

    symlink_outside = repo_root / "escape_link"
    created_symlink = False
    try:
        os.symlink(outside_repo, symlink_outside, target_is_directory=True)
        created_symlink = True
    except OSError:
        symlink_outside.mkdir(exist_ok=True)
        orig_is_symlink = Path.is_symlink
        monkeypatch.setattr(
            Path,
            "is_symlink",
            lambda self: True if self.name == "escape_link" else orig_is_symlink(self),
        )

    def _forbid_git(*args, **kwargs):
        raise AssertionError(f"_run_git não deveria ser chamado para raiz inválida: {args}")

    monkeypatch.setattr(wi_mod, "_run_git", _forbid_git)

    before_rec, before_events = svc.get_integration_state(exec_id)
    assert before_rec is not None
    assert before_rec.status == IntegrationStatus.APPLY_FAILED

    invalid_inputs: list[object] = [
        missing_dir,
        outside_repo,
        traversal_dir,
        symlink_outside,
        "",
        "   ",
    ]
    for bad_root in invalid_inputs:
        with pytest.raises(IntegrationValidationError):
            svc.reconcile_integration(exec_id, repo_root=bad_root)  # type: ignore[arg-type]

        after_rec, after_events = svc.get_integration_state(exec_id)
        assert after_rec is not None
        assert after_rec.model_dump() == before_rec.model_dump()
        assert after_rec.status == IntegrationStatus.APPLY_FAILED
        assert len(after_events) == len(before_events)

    if not created_symlink:
        monkeypatch.undo()
        monkeypatch.setattr(wi_mod, "_run_git", _forbid_git)

    # source_root=None com repo_root informado deve rejeitar sem Git nem mutação
    with db.transaction() as conn:
        conn.execute("UPDATE projects SET source_root = NULL WHERE id = ?", (before_rec.project_id,))
    with pytest.raises(IntegrationValidationError):
        svc.reconcile_integration(exec_id, repo_root=repo_root)
    after_rec_null, after_events_null = svc.get_integration_state(exec_id)
    assert after_rec_null is not None
    assert after_rec_null.model_dump() == before_rec.model_dump()
    assert len(after_events_null) == len(before_events)


def test_reconcile_integration_preserves_valid_and_none_behaviors(tmp_path: Path) -> None:
    # 0. Raiz válida dentro de source_root com working tree limpa -> HELD
    db0, repo0, repo_root0, exec_id0, _sha0 = _seed_completed_execution(tmp_path / "valid_clean")
    svc0 = WorkspaceIntegrationService(repo0)
    svc0.decide_and_integrate(
        exec_id0,
        action=IntegrationDecisionAction.HOLD_FOR_REVIEW,
        decided_by="lead",
        rationale="Hold",
    )
    with db0.transaction() as conn:
        conn.execute(
            "UPDATE workspace_integrations SET status = 'applying' WHERE execution_id = ?",
            (exec_id0,),
        )
    rec0, _ = svc0.reconcile_integration(exec_id0, repo_root=repo_root0)
    assert rec0.status == IntegrationStatus.HELD

    # 1. Raiz válida com HEAD divergente -> OUTCOME_UNKNOWN
    db1, repo1, repo_root1, exec_id1, _sha1 = _seed_completed_execution(tmp_path / "divergent_head")
    svc1 = WorkspaceIntegrationService(repo1)
    svc1.decide_and_integrate(
        exec_id1,
        action=IntegrationDecisionAction.HOLD_FOR_REVIEW,
        decided_by="lead",
        rationale="Hold",
    )
    (repo_root1 / "README.md").write_text("# Diverged\n", encoding="utf-8")
    subprocess.run(["git", "add", "README.md"], cwd=repo_root1, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "diverge"], cwd=repo_root1, check=True, capture_output=True)
    with db1.transaction() as conn:
        conn.execute(
            "UPDATE workspace_integrations SET status = 'applying' WHERE execution_id = ?",
            (exec_id1,),
        )
    rec1, _ = svc1.reconcile_integration(exec_id1, repo_root=repo_root1)
    assert rec1.status == IntegrationStatus.OUTCOME_UNKNOWN

    # 2. repo_root=None -> OUTCOME_UNKNOWN sem inspeção local
    db2, repo2, _repo_root2, exec_id2, _sha2 = _seed_completed_execution(tmp_path / "none_root")
    svc2 = WorkspaceIntegrationService(repo2)
    svc2.decide_and_integrate(
        exec_id2,
        action=IntegrationDecisionAction.HOLD_FOR_REVIEW,
        decided_by="lead",
        rationale="Hold",
    )
    with db2.transaction() as conn:
        conn.execute(
            "UPDATE workspace_integrations SET status = 'apply_failed' WHERE execution_id = ?",
            (exec_id2,),
        )
    rec2, _ = svc2.reconcile_integration(exec_id2, repo_root=None)
    assert rec2.status == IntegrationStatus.OUTCOME_UNKNOWN


def test_post_dispatch_mandate_invalidation_blocks_apply_without_git_and_preserves_reject_hold(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import cockpit.services.workspace_integration as wi_mod

    def _forbid_git(*args, **kwargs):
        raise AssertionError(f"_run_git não deveria ser chamado após revogação: {args}")

    # 1. authorization_ref revogada após dispatch -> ACCEPT_AND_APPLY bloqueado sem Git; HOLD e REJECT funcionam
    db1, repo1, repo_root1, exec_id1, _sha1 = _seed_completed_execution(tmp_path / "post_dispatch_rev")
    svc1 = WorkspaceIntegrationService(repo1)
    ex1 = repo1.get_mission_execution(exec_id1)
    assert ex1 is not None
    env1 = repo1.get_mission_envelope(ex1.envelope_id)
    assert env1 is not None and env1.authorization_ref is not None

    with db1.transaction() as conn:
        conn.execute(
            "UPDATE decisions SET lifecycle_state = 'revoked', revoked_at = '2026-12-21T00:00:00+00:00', revocation_rationale = 'Revogada pós-dispatch' WHERE id = ?",
            (env1.authorization_ref,),
        )

    monkeypatch.setattr(wi_mod, "_run_git", _forbid_git)
    with pytest.raises(IntegrationConflictError, match="revogada"):
        svc1.decide_and_integrate(
            exec_id1,
            action=IntegrationDecisionAction.ACCEPT_AND_APPLY,
            decided_by="lead",
            rationale="Tentar aplicar com mandato revogado",
            repo_root=repo_root1,
        )
    assert (repo_root1 / "src" / "app.py").read_text(encoding="utf-8") == "print('base')\n"

    # HOLD_FOR_REVIEW e REJECT_AND_DISCARD continuam operacionais sem decision_ref inválido
    held, _ = svc1.decide_and_integrate(
        exec_id1,
        action=IntegrationDecisionAction.HOLD_FOR_REVIEW,
        decided_by="lead",
        rationale="Reter após revogação",
    )
    assert held.status == IntegrationStatus.HELD

    # decision_ref inválido mesmo em REJECT/HOLD deve ser rejeitado
    with pytest.raises(IntegrationValidationError, match="não encontrada"):
        svc1.decide_and_integrate(
            exec_id1,
            action=IntegrationDecisionAction.REJECT_AND_DISCARD,
            decided_by="lead",
            rationale="Rejeitar com ref livre",
            decision_ref="free_string",
        )

    rejected, _ = svc1.decide_and_integrate(
        exec_id1,
        action=IntegrationDecisionAction.REJECT_AND_DISCARD,
        decided_by="lead",
        rationale="Rejeitar com mandato revogado",
    )
    assert rejected.status == IntegrationStatus.REJECTED

    # 2. decision_ids substituída (SUPERSEDED) após dispatch -> ACCEPT_AND_APPLY bloqueado sem Git
    db2 = Database(tmp_path / "post_dispatch_sup.db")
    repo2 = CockpitRepository(db2)
    repo_root2 = tmp_path / "repo_sup"
    _init_git_repo(repo_root2)
    proj2 = repo2.create_project(
        Project(name="P2", north_star="N", source_root=str(repo_root2))
    )
    dec_auth2 = repo2.create_decision(
        Decision(project_id=proj2.id, statement="Auth", rationale="OK")
    )
    dec_extra2 = repo2.create_decision(
        Decision(project_id=proj2.id, statement="Extra", rationale="OK")
    )
    env_svc2 = MissionEnvelopeService(repo2)
    env2 = env_svc2.create_envelope(
        project_id=proj2.id,
        goal_id="g2",
        base_ref="HEAD",
        objective="Atualizar src/app.py",
        decision_ids=[dec_extra2.id],
        allowed_read_paths=["."],
        allowed_write_paths=["src"],
        allowed_commands=[CommandSpec(executable="python.exe", argv=["-c", "pass"])],
        execution_policy_id="local_only",
        acceptance_criteria=["ok"],
    )
    env2 = env_svc2.validate_envelope(env2.id)
    env2 = env_svc2.authorize_envelope(env2.id, authorized_by="lead", authorization_ref=dec_auth2.id)

    def _runner2(config, python_args, *, working_subdir=None, pre_execution_hook=None, post_execution_hook=None):
        wd = tmp_path / "sb_sup" / "cwd" / (working_subdir or "repo")
        if pre_execution_hook:
            pre_execution_hook(wd)
        (wd / "src" / "app.py").write_text("print('sup')\n", encoding="utf-8")
        res = AppContainerResult(
            exit_code=0,
            stdout="ok",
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
            profile_name="ac_sup",
            work_root=tmp_path / "sb_sup",
            cwd=wd,
        )
        if post_execution_hook:
            post_execution_hook(wd, res)
        return res

    exec_svc2 = MissionExecutorService(repo2, harness_runner=_runner2)
    ex2 = exec_svc2.execute_envelope(
        env2.id,
        repo_root=repo_root2,
        appcontainer_config=AppContainerConfig(
            python_exe=tmp_path / "python.exe",
            sandbox_root=tmp_path / "sb_sup_root",
        ),
        python_args=["-c", "pass"],
    )
    with db2.transaction() as conn:
        conn.execute(
            "UPDATE decisions SET lifecycle_state = 'superseded' WHERE id = ?",
            (dec_extra2.id,),
        )
    svc2 = WorkspaceIntegrationService(repo2)
    with pytest.raises(IntegrationConflictError, match="substituída"):
        svc2.decide_and_integrate(
            ex2.id,
            action=IntegrationDecisionAction.ACCEPT_AND_APPLY,
            decided_by="lead",
            rationale="Tentar aplicar após substituição",
            repo_root=repo_root2,
        )
    assert (repo_root2 / "src" / "app.py").read_text(encoding="utf-8") == "print('base')\n"

    # 3. Falha operacional de armazenamento na pré-integração propaga fail-closed sem Git nem mutação
    _db3, repo3, repo_root3, exec_id3, _sha3 = _seed_completed_execution(tmp_path / "int_db_fail")
    svc3 = WorkspaceIntegrationService(repo3)
    monkeypatch.setattr(wi_mod, "_run_git", _forbid_git)

    def _failing_get_decision(*args, **kwargs):
        raise sqlite3.OperationalError("simulated integration storage error")

    repo3.get_decision = _failing_get_decision  # type: ignore[method-assign]
    with pytest.raises(sqlite3.OperationalError, match="simulated integration storage error"):
        svc3.decide_and_integrate(
            exec_id3,
            action=IntegrationDecisionAction.ACCEPT_AND_APPLY,
            decided_by="lead",
            rationale="Tentar aplicar com falha de DB",
            repo_root=repo_root3,
        )
    assert (repo_root3 / "src" / "app.py").read_text(encoding="utf-8") == "print('base')\n"
    st3, ev3 = svc3.get_integration_state(exec_id3)
    assert st3 is None
    assert ev3 == []
