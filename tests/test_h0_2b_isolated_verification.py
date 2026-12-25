"""Testes da H0.2b (O1-O6): snapshot pré-hasheado, 2º AppContainer, oráculo e vereditos."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from cockpit.api.app import create_app
from cockpit.domain.enums import (
    GovernanceVerdict,
    LifecycleState,
    MissionEnvelopeStatus,
    StageStatus,
)
from cockpit.domain.models import CommandSpec, Decision, MissionExecutionRecord, Project, Stage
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
    CheckCommandResult,
    MissionExecutorService,
    _default_isolated_check_runner,
)
from cockpit.services.operational_feedback import OperationalFeedbackService
from cockpit.services.workspace_integration import (
    IntegrationConflictError,
    WorkspaceIntegrationService,
)
from cockpit.services.workspace_isolation import (
    WorkspaceContainmentViolation,
    WorkspaceMaterializationError,
    compute_workspace_state_hash,
    detect_self_modified_oracle,
    hash_verification_workspace,
    materialize_verification_snapshot,
)


def _init_git_repo(repo_dir: Path) -> str:
    repo_dir.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init"], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "ci@cockpit.local"], cwd=repo_dir, check=True)
    subprocess.run(["git", "config", "user.name", "Cockpit CI"], cwd=repo_dir, check=True)
    (repo_dir / "src").mkdir(exist_ok=True)
    (repo_dir / "src" / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    (repo_dir / "tests").mkdir(exist_ok=True)
    (repo_dir / "tests" / "test_app.py").write_text("def test_ok():\n    assert True\n", encoding="utf-8")
    (repo_dir / "pyproject.toml").write_text("[project]\nname='demo'\n", encoding="utf-8")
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


def _seed_env(
    tmp_path: Path,
    *,
    allowed_write_paths: Sequence[str] = ("src",),
    allowed_commands: Sequence[CommandSpec] | None = None,
) -> tuple[Database, CockpitRepository, Path, str, str]:
    db = Database(tmp_path / "h02b.db")
    repo = CockpitRepository(db)
    repo_root = tmp_path / "repo"
    _init_git_repo(repo_root)

    project = repo.create_project(
        Project(name="H0.2b", north_star="Verificação independente", source_root=str(repo_root))
    )
    stage = repo.create_stage(
        Stage(project_id=project.id, title="S", objective="O", status=StageStatus.ACTIVE)
    )
    dec = repo.create_decision(
        Decision(
            project_id=project.id,
            stage_id=stage.id,
            statement="Autorizar",
            rationale="Mandato",
            author="lead",
            lifecycle_state=LifecycleState.APPROVED,
        )
    )
    env_svc = MissionEnvelopeService(repo)
    cmds = (
        list(allowed_commands)
        if allowed_commands is not None
        else [
            CommandSpec(executable="python.exe", argv=["-c", "pass"]),
            CommandSpec(executable="python.exe", argv=["-c", "import src.app; assert src.app.VALUE == 2"]),
        ]
    )
    env = env_svc.create_envelope(
        project_id=project.id,
        goal_id="goal_h02b",
        base_ref="HEAD",
        objective="Executar e verificar",
        allowed_read_paths=["."],
        allowed_write_paths=list(allowed_write_paths),
        forbidden_paths=[".env"],
        allowed_commands=cmds,
        execution_policy_id="local_only",
        acceptance_criteria=["check ok"],
        decision_ids=[dec.id],
    )
    env = env_svc.validate_envelope(env.id, actor="validator")
    env = env_svc.authorize_envelope(
        env.id,
        authorized_by="lead",
        authorization_ref=dec.id,
        reason="ok",
    )
    return db, repo, repo_root, project.id, env.id


def _make_ac_result(
    *,
    cwd: Path,
    exit_code: int | None = 0,
    stdout: str = "",
    stderr: str = "",
    timed_out: bool = False,
    termination_state: TerminationState = TerminationState.TERMINATION_CONFIRMED,
    cleanup: PhaseStatus = PhaseStatus.VERIFIED,
    profile_name: str = "cockpit.ac.stub",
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
            cleanup=cleanup,
            capability_count=0,
            token_capability_count=0,
            token_is_app_container=True,
        ),
        cleanup_errors=() if cleanup == PhaseStatus.VERIFIED else ("cleanup failed",),
        profile_name=profile_name,
        work_root=cwd.parent,
        cwd=cwd,
    )


def _fake_primary_runner(
    tmp_path: Path,
    mutate_fn: Callable[[Path], None],
    *,
    final_cleanup: PhaseStatus = PhaseStatus.VERIFIED,
    observed_hook_cleanups: list[PhaseStatus] | None = None,
) -> Callable[..., AppContainerResult]:
    def _runner(
        config: AppContainerConfig,
        python_args: Sequence[str],
        *,
        working_subdir: str | None = None,
        pre_execution_hook: Callable[[Path], None] | None = None,
        post_execution_hook: Callable[[Path, AppContainerResult], None] | None = None,
    ) -> AppContainerResult:
        wd = tmp_path / "ac1" / "cwd" / (working_subdir or "repo")
        wd.parent.mkdir(parents=True, exist_ok=True)
        if pre_execution_hook is not None:
            pre_execution_hook(wd)
        mutate_fn(wd)
        intermediate_res = _make_ac_result(
            cwd=wd,
            cleanup=PhaseStatus.PENDING,
            profile_name="cockpit.ac.primary",
        )
        if observed_hook_cleanups is not None:
            observed_hook_cleanups.append(intermediate_res.evidence.cleanup)
        if post_execution_hook is not None:
            post_execution_hook(wd, intermediate_res)
        return _make_ac_result(
            cwd=wd,
            cleanup=final_cleanup,
            profile_name="cockpit.ac.primary",
        )

    return _runner


# --- Grupo 1: Snapshot entregue ao segundo AppContainer ---


def test_group1_snapshot_delivered_to_second_appcontainer_with_matching_hashes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, repo, repo_root, _pid, env_id = _seed_env(tmp_path)
    cfg = _base_config(tmp_path)
    observed_ac2_files: dict[str, str] = {}

    def _mutate(ws: Path) -> None:
        (ws / "src" / "app.py").write_text("VALUE = 2\n", encoding="utf-8")
        (ws / "src" / "new_mod.py").write_text("X = 42\n", encoding="utf-8")

    def _stub_ac2(
        config: AppContainerConfig,
        python_args: Sequence[str],
        *,
        working_subdir: str | None = None,
        pre_execution_hook: Callable[[Path], None] | None = None,
        post_execution_hook: Callable[[Path, AppContainerResult], None] | None = None,
    ) -> AppContainerResult:
        assert "-B" in python_args
        wd = tmp_path / "ac2" / "cwd" / (working_subdir or "repo")
        wd.parent.mkdir(parents=True, exist_ok=True)
        if pre_execution_hook is not None:
            pre_execution_hook(wd)
        observed_ac2_files["app.py"] = (wd / "src" / "app.py").read_text(encoding="utf-8")
        observed_ac2_files["new_mod.py"] = (wd / "src" / "new_mod.py").read_text(encoding="utf-8")
        res = _make_ac_result(cwd=wd, stdout="check ok", profile_name="cockpit.ac.verifier")
        if post_execution_hook is not None:
            post_execution_hook(wd, res)
        return res

    monkeypatch.setattr("cockpit.services.mission_executor.run_python_in_appcontainer", _stub_ac2)
    svc = MissionExecutorService(repo, harness_runner=_fake_primary_runner(tmp_path, _mutate))
    rec = svc.execute_envelope(
        env_id,
        repo_root=repo_root,
        appcontainer_config=cfg,
        python_args=["-c", "pass"],
        check_commands=[CommandSpec(executable=cfg.python_exe.name, argv=["-c", "import src.app; assert src.app.VALUE == 2"])],
    )
    assert rec.final_status == MissionEnvelopeStatus.COMPLETED
    assert rec.governance_verdict == GovernanceVerdict.ALLOW
    assert observed_ac2_files == {"app.py": "VALUE = 2\n", "new_mod.py": "X = 42\n"}
    chk = rec.check_results[0]
    assert chk["passed"] is True
    assert chk["input_snapshot_hash"] == rec.result_state_hash
    assert chk["post_check_snapshot_hash"] == rec.result_state_hash


# --- Grupo 2: Divergência de hash e mutação pós-check ---


def test_group2_hash_divergence_and_post_check_mutations_fail_to_verify(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 2a. expected_state_hash divergente impede criação do processo (CreateProcessW)
    src = tmp_path / "src_ws"
    src.mkdir()
    (src / "a.py").write_text("x = 1\n", encoding="utf-8")
    with pytest.raises(WorkspaceMaterializationError, match="Divergência de hash"):
        materialize_verification_snapshot(src, tmp_path / "dst_ws", expected_state_hash="sha256:wrong")

    # 2b, 2c, 2d: alteração, criação e remoção durante o check no 2º AppContainer
    for mode in ("modify", "create", "delete"):
        sub = tmp_path / f"mut_{mode}"
        _, repo, repo_root, _pid, env_id = _seed_env(sub)
        cfg = _base_config(sub)

        def _mutate_primary(ws: Path) -> None:
            (ws / "src" / "app.py").write_text("VALUE = 2\n", encoding="utf-8")

        def _stub_mutating_ac2(
            config: AppContainerConfig,
            python_args: Sequence[str],
            *,
            working_subdir: str | None = None,
            pre_execution_hook: Callable[[Path], None] | None = None,
            post_execution_hook: Callable[[Path, AppContainerResult], None] | None = None,
            _sub: Path = sub,
            _mode: str = mode,
        ) -> AppContainerResult:
            wd = _sub / "ac2" / "cwd" / (working_subdir or "repo")
            wd.parent.mkdir(parents=True, exist_ok=True)
            if pre_execution_hook is not None:
                pre_execution_hook(wd)
            if _mode == "modify":
                (wd / "src" / "app.py").write_text("VALUE = 999\n", encoding="utf-8")
            elif _mode == "create":
                (wd / "src" / "extra.py").write_text("evil = 1\n", encoding="utf-8")
            else:
                (wd / "src" / "app.py").unlink()
            res = _make_ac_result(cwd=wd)
            if post_execution_hook is not None:
                post_execution_hook(wd, res)
            return res

        monkeypatch.setattr("cockpit.services.mission_executor.run_python_in_appcontainer", _stub_mutating_ac2)
        svc = MissionExecutorService(repo, harness_runner=_fake_primary_runner(sub, _mutate_primary))
        rec = svc.execute_envelope(
            env_id,
            repo_root=repo_root,
            appcontainer_config=cfg,
            python_args=["-c", "pass"],
            check_commands=[CommandSpec(executable=cfg.python_exe.name, argv=["-c", "pass"])],
        )
        assert rec.final_status == MissionEnvelopeStatus.INTERRUPTED, mode
        assert rec.governance_verdict == GovernanceVerdict.VERIFY, mode
        assert rec.patch_discarded is True, mode
        assert rec.check_results[0]["passed"] is False, mode


# --- Grupo 3: Links, hardlinks, reservados e destino populado ---


def test_group3_rejects_links_hardlinks_reserved_dirs_and_nonempty_dest(tmp_path: Path) -> None:
    src = tmp_path / "src"
    src.mkdir()
    (src / "a.py").write_text("a = 1\n", encoding="utf-8")

    # Destino já populado
    populated = tmp_path / "populated"
    populated.mkdir()
    (populated / "old.txt").write_text("old", encoding="utf-8")
    with pytest.raises(WorkspaceMaterializationError, match="vazio"):
        materialize_verification_snapshot(src, populated)

    # _sb_localappdata proibido
    sb_src = tmp_path / "sb_src"
    sb_src.mkdir()
    (sb_src / "_sb_localappdata").mkdir()
    (sb_src / "_sb_localappdata" / "x.txt").write_text("x", encoding="utf-8")
    with pytest.raises(WorkspaceContainmentViolation, match="reservado"):
        hash_verification_workspace(sb_src)

    # .git proibido
    git_src = tmp_path / "git_src"
    git_src.mkdir()
    (git_src / ".git").mkdir()
    with pytest.raises(WorkspaceContainmentViolation, match="reservado"):
        hash_verification_workspace(git_src)

    # Hardlink na origem
    hl_src = tmp_path / "hl_src"
    hl_src.mkdir()
    (hl_src / "orig.py").write_text("1\n", encoding="utf-8")
    try:
        os.link(hl_src / "orig.py", hl_src / "link.py")
    except OSError as exc:
        if isinstance(exc, PermissionError) or getattr(exc, "winerror", None) == 5:
            pytest.skip(f"os.link denied: {exc}")
        raise
    with pytest.raises(WorkspaceContainmentViolation, match="Hardlink"):
        materialize_verification_snapshot(hl_src, tmp_path / "hl_dst")


@pytest.mark.skipif(os.name != "nt", reason="Windows-only NTFS junction test")
def test_group3_windows_junction_rejected_in_verification_workspace(tmp_path: Path) -> None:
    target = tmp_path / "outside"
    target.mkdir()
    (target / "secret.txt").write_text("secret", encoding="utf-8")
    ws = tmp_path / "ws_junc"
    ws.mkdir()
    junc = ws / "escape"
    proc = subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(junc), str(target)],
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        pytest.skip(f"mklink /J unavailable: {proc.stderr}")
    with pytest.raises(WorkspaceContainmentViolation, match="Reparse point/junction"):
        hash_verification_workspace(ws)


# --- Grupo 4: Timeout, terminação, cleanup e contrato de comando ---


def test_group4_timeout_unconfirmed_cleanup_and_command_contracts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    src = tmp_path / "ws"
    src.mkdir()
    (src / "a.py").write_text("1\n", encoding="utf-8")
    expected_hash = hash_verification_workspace(src)
    cfg = _base_config(tmp_path)
    cmd = CommandSpec(executable=cfg.python_exe.name, argv=["-c", "pass"])

    # cwd_rel != "."
    bad_cwd = CommandSpec(executable=cfg.python_exe.name, argv=["-c", "pass"], cwd_rel="sub")
    res_cwd = _default_isolated_check_runner(src, bad_cwd, cfg, expected_state_hash=expected_hash)
    assert res_cwd.passed is False
    assert res_cwd.integrity_error is not None

    cases = [
        {"timed_out": True, "exit_code": 0},
        {"termination_state": TerminationState.TERMINATION_UNCONFIRMED, "exit_code": 0},
        {"cleanup": PhaseStatus.FAILED, "exit_code": 0},
    ]
    for idx, kwargs in enumerate(cases):
        def _stub(
            config: AppContainerConfig,
            python_args: Sequence[str],
            *,
            working_subdir: str | None = None,
            pre_execution_hook: Callable[[Path], None] | None = None,
            post_execution_hook: Callable[[Path, AppContainerResult], None] | None = None,
            _kw: dict[str, object] = kwargs,
            _idx: int = idx,
        ) -> AppContainerResult:
            wd = tmp_path / f"g4_{_idx}" / "cwd" / "repo"
            wd.parent.mkdir(parents=True, exist_ok=True)
            if pre_execution_hook is not None:
                pre_execution_hook(wd)
            res = _make_ac_result(cwd=wd, **_kw)  # type: ignore[arg-type]
            if post_execution_hook is not None:
                post_execution_hook(wd, res)
            return res

        monkeypatch.setattr("cockpit.services.mission_executor.run_python_in_appcontainer", _stub)
        chk = _default_isolated_check_runner(src, cmd, cfg, expected_state_hash=expected_hash)
        assert chk.passed is False, kwargs


# --- Grupo 5: Oráculo comprometido ---


def test_group5_self_modified_oracle_short_circuits_checks_and_escalates(tmp_path: Path) -> None:
    oracle_paths = [
        "tests/test_app.py",
        "Tests/test_x.py",
        "pyproject.toml",
        "src/conftest.py",
        "src/sitecustomize.py",
    ]
    assert detect_self_modified_oracle(oracle_paths) == sorted(oracle_paths)
    assert detect_self_modified_oracle(["src/app.py"]) == []

    for idx, target_rel in enumerate(["tests/test_app.py", "pyproject.toml", "src/conftest.py", "src/sitecustomize.py"]):
        for cmds_empty in (False, True):
            sub = tmp_path / f"ora_{idx}_{cmds_empty}"
            _, repo, repo_root, _pid, env_id = _seed_env(
                sub,
                allowed_write_paths=("src", "tests", "pyproject.toml"),
            )
            cfg = _base_config(sub)
            check_called = False

            def _mutate(ws: Path, _rel: str = target_rel) -> None:
                p = ws / _rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text("# compromised\n", encoding="utf-8")

            def _never_check(ws: Path, cmd: CommandSpec, _cfg: AppContainerConfig) -> CheckCommandResult:
                nonlocal check_called
                check_called = True
                return CheckCommandResult(cmd.executable, list(cmd.argv), 0, "", "", True)

            svc = MissionExecutorService(
                repo,
                harness_runner=_fake_primary_runner(sub, _mutate),
                check_runner=_never_check,
            )
            cmds = [] if cmds_empty else [CommandSpec(executable=cfg.python_exe.name, argv=["-c", "pass"])]
            rec = svc.execute_envelope(
                env_id,
                repo_root=repo_root,
                appcontainer_config=cfg,
                python_args=["-c", "pass"],
                check_commands=cmds,
            )
            assert check_called is False
            assert rec.self_modified_oracle is True
            assert rec.governance_verdict == GovernanceVerdict.ESCALATE
            assert rec.final_status == MissionEnvelopeStatus.INTERRUPTED
            assert rec.patch_discarded is True
            assert rec.evidence_ids == []
            assert any(v.get("code") == "self_modified_oracle" and v.get("rel_path") == target_rel for v in rec.violations)


# --- Grupo 6: Persistência, API e integração ---


def test_group6_persistence_roundtrip_legacy_contradictory_and_integration_block(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db, repo, repo_root, project_id, env_id = _seed_env(
        tmp_path, allowed_write_paths=("src", "tests")
    )

    # 6.1 Round-trip ESCALATE via SQLite
    cfg = _base_config(tmp_path)
    svc = MissionExecutorService(
        repo,
        harness_runner=_fake_primary_runner(
            tmp_path,
            lambda ws: (ws / "tests" / "test_app.py").write_text("assert True\n", encoding="utf-8"),
        ),
    )
    esc_rec = svc.execute_envelope(
        env_id,
        repo_root=repo_root,
        appcontainer_config=cfg,
        python_args=["-c", "pass"],
    )
    loaded_esc = repo.get_mission_execution(esc_rec.id)
    assert loaded_esc is not None
    assert loaded_esc.self_modified_oracle is True
    assert loaded_esc.governance_verdict == GovernanceVerdict.ESCALATE
    assert loaded_esc.final_status == MissionEnvelopeStatus.INTERRUPTED

    # Integração bloqueada para ESCALATE
    int_svc = WorkspaceIntegrationService(repo)
    with pytest.raises(IntegrationConflictError):
        int_svc.decide_and_integrate(
            esc_rec.id,
            action="accept_and_apply",  # type: ignore[arg-type]
            decided_by="lead",
            rationale="tentativa",
            repo_root=repo_root,
        )

    # 6.2 Round-trip DENY (check reprovado com snapshot íntegro) e VERIFY (cleanup falho)
    deny_rec = MissionExecutionRecord(
        project_id=project_id,
        mission_id="msn_d",
        envelope_id=env_id,
        base_commit_sha="a" * 40,
        result_state_hash="sha256:abc",
        termination_state="termination_confirmed",
        exit_code=0,
        scope_allowed=True,
        patch_discarded=True,
        check_results=[
            {
                "executable": "python.exe",
                "argv": ["-c", "pass"],
                "exit_code": 1,
                "stdout": "",
                "stderr": "fail",
                "passed": False,
                "input_snapshot_hash": "sha256:abc",
                "post_check_snapshot_hash": "sha256:abc",
                "termination_state": "termination_confirmed",
                "cleanup_status": "verified",
                "integrity_error": None,
            }
        ],
        final_status=MissionEnvelopeStatus.INTERRUPTED,
        governance_verdict=GovernanceVerdict.DENY,
    )
    repo.create_mission_execution(deny_rec)
    loaded_deny = repo.get_mission_execution(deny_rec.id)
    assert loaded_deny is not None and loaded_deny.governance_verdict == GovernanceVerdict.DENY

    verify_rec = MissionExecutionRecord(
        project_id=project_id,
        mission_id="msn_v",
        envelope_id=env_id,
        base_commit_sha="a" * 40,
        termination_state="termination_unconfirmed",
        final_status=MissionEnvelopeStatus.INTERRUPTED,
    )
    assert verify_rec.governance_verdict == GovernanceVerdict.VERIFY
    repo.create_mission_execution(verify_rec)
    loaded_verify = repo.get_mission_execution(verify_rec.id)
    assert loaded_verify is not None and loaded_verify.governance_verdict == GovernanceVerdict.VERIFY

    # 6.3 Registro legado INTERRUPTED sem evidência -> VERIFY; COMPLETED sem marcador -> ALLOW
    with db.transaction() as conn:
        conn.execute(
            """
            INSERT INTO mission_executions (
                id, project_id, mission_id, envelope_id, base_commit_sha,
                termination_state, final_status, started_at, violations_json, check_results_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            ("exe_legacy_int", project_id, "msn_l1", env_id, "a" * 40, "termination_confirmed", "interrupted", "2026-01-01T00:00:00+00:00", "[]", "[]"),
        )
        conn.execute(
            """
            INSERT INTO mission_executions (
                id, project_id, mission_id, envelope_id, base_commit_sha,
                termination_state, final_status, started_at, violations_json, check_results_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            ("exe_legacy_ok", project_id, "msn_l2", env_id, "a" * 40, "termination_confirmed", "completed", "2026-01-01T00:00:00+00:00", "[]", "[]"),
        )
        conn.execute(
            """
            INSERT INTO mission_executions (
                id, project_id, mission_id, envelope_id, base_commit_sha,
                termination_state, final_status, started_at, violations_json, check_results_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "exe_bad_oracle",
                project_id,
                "msn_bad",
                env_id,
                "a" * 40,
                "termination_confirmed",
                "interrupted",
                "2026-01-01T00:00:00+00:00",
                json.dumps([{"code": "self_modified_oracle", "rel_path": "", "reason": "x"}]),
                "[]",
            ),
        )

    leg_int = repo.get_mission_execution("exe_legacy_int")
    assert leg_int is not None and leg_int.governance_verdict == GovernanceVerdict.VERIFY
    leg_ok = repo.get_mission_execution("exe_legacy_ok")
    assert leg_ok is not None and leg_ok.governance_verdict == GovernanceVerdict.ALLOW
    with pytest.raises(ValueError, match="rel_path inválido"):
        repo.get_mission_execution("exe_bad_oracle")

    # 6.4 HTTP POST /api/envelopes/{id}/execute retornando ESCALATE estruturado
    _db_api, repo_api, repo_root_api, _pid_api, env_api = _seed_env(
        tmp_path / "api_esc", allowed_write_paths=("src", "tests")
    )
    monkeypatch.setenv("COCKPIT_HARNESS_ENABLED", "1")
    monkeypatch.setattr("cockpit.api.l3_routes.os", SimpleNamespace(name="nt", environ=os.environ))
    monkeypatch.setenv("COCKPIT_PYTHON_EXE", str(tmp_path / "api_esc" / "python.exe"))
    monkeypatch.setenv("COCKPIT_SANDBOX_ROOT", str(tmp_path / "api_esc" / "sandbox"))
    app = create_app(str(tmp_path / "api_esc" / "h02b.db"))
    app.state.l3_executor = MissionExecutorService(
        repo_api,
        harness_runner=_fake_primary_runner(
            tmp_path / "api_esc",
            lambda ws: (ws / "tests" / "test_app.py").write_text("assert False\n", encoding="utf-8"),
        ),
    )
    with TestClient(app) as client:
        code = app.state.session_manager.initial_bootstrap_code
        assert code is not None
        assert client.get(f"/?bootstrap={code}", follow_redirects=False).status_code == 303
        res = client.post(
            f"/api/envelopes/{env_api}/execute",
            json={"repo_root": str(repo_root_api), "python_args": ["-c", "pass"]},
        )
        assert res.status_code == 200
        body = res.json()
        assert body["final_status"] == "interrupted"
        assert body["self_modified_oracle"] is True
        assert body["governance_verdict"] == "escalate"


# --- Grupo 7: Bytecode (-B) ---


def test_group7_python_check_with_dash_b_does_not_create_pycache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    src = tmp_path / "src_ws"
    (src / "pkg").mkdir(parents=True)
    (src / "pkg" / "mod.py").write_text("VAL = 7\n", encoding="utf-8")
    expected = hash_verification_workspace(src)

    cfg = _base_config(tmp_path)
    cmd = CommandSpec(
        executable="python.exe",
        argv=["-c", "import sys; sys.path.insert(0, '.'); import pkg.mod; assert pkg.mod.VAL == 7"],
    )

    def _real_subprocess_stub(
        config: AppContainerConfig,
        python_args: Sequence[str],
        *,
        working_subdir: str | None = None,
        pre_execution_hook: Callable[[Path], None] | None = None,
        post_execution_hook: Callable[[Path, AppContainerResult], None] | None = None,
    ) -> AppContainerResult:
        wd = tmp_path / "ac2_py" / "cwd" / (working_subdir or "repo")
        wd.parent.mkdir(parents=True, exist_ok=True)
        if pre_execution_hook is not None:
            pre_execution_hook(wd)
        proc = subprocess.run(
            [sys.executable, "-I", *python_args],
            cwd=wd,
            capture_output=True,
            text=True,
            check=False,
        )
        res = _make_ac_result(
            cwd=wd,
            exit_code=proc.returncode,
            stdout=proc.stdout,
            stderr=proc.stderr,
        )
        if post_execution_hook is not None:
            post_execution_hook(wd, res)
        return res

    monkeypatch.setattr("cockpit.services.mission_executor.run_python_in_appcontainer", _real_subprocess_stub)
    chk = _default_isolated_check_runner(src, cmd, cfg, expected_state_hash=expected)
    assert chk.passed is True
    assert chk.input_snapshot_hash == expected
    assert chk.post_check_snapshot_hash == expected
    assert not (tmp_path / "ac2_py" / "cwd" / "repo" / "pkg" / "__pycache__").exists()
    assert MissionExecutorService._executable_matches_runtime("python", tmp_path / "python") is True
    assert MissionExecutorService._executable_matches_runtime("python.exe", tmp_path / "python.exe") is True
    assert MissionExecutorService._executable_matches_runtime("python3.12", tmp_path / "python3.12") is False
    assert MissionExecutorService._executable_matches_runtime("python3.12", tmp_path / "python") is False
    assert MissionExecutorService._executable_matches_runtime("python.exe", tmp_path / "python") is False


# --- Grupo 8: OperationalFeedbackService (violação vs oráculo) ---


def test_group8_operational_feedback_distinguishes_scope_and_oracle_violations(
    tmp_path: Path,
) -> None:
    db, repo, _repo_root, project_id, env_id = _seed_env(tmp_path)
    fb_svc = OperationalFeedbackService(repo)

    cases = [
        (
            "exe_fb_scope",
            [{"code": "scope_violation", "rel_path": "README.md", "reason": "fora de allowed_write_paths"}],
            False,
            GovernanceVerdict.DENY,
            True,
            False,
        ),
        (
            "exe_fb_oracle",
            [{"code": "self_modified_oracle", "rel_path": "tests/test_app.py", "reason": "alterado"}],
            True,
            GovernanceVerdict.ESCALATE,
            False,
            True,
        ),
        (
            "exe_fb_both",
            [
                {"code": "scope_violation", "rel_path": "README.md", "reason": "escopo"},
                {"code": "self_modified_oracle", "rel_path": "tests/test_app.py", "reason": "oráculo"},
            ],
            True,
            GovernanceVerdict.ESCALATE,
            True,
            True,
        ),
        (
            "exe_fb_legacy",
            [{"rel_path": "docs/x.md", "reason": "legado sem code"}],
            False,
            GovernanceVerdict.VERIFY,
            True,
            False,
        ),
        (
            "exe_fb_none",
            [],
            False,
            GovernanceVerdict.VERIFY,
            False,
            False,
        ),
    ]
    for exe_id, viols, has_oracle, verdict, expect_scope, expect_oracle in cases:
        rec = MissionExecutionRecord(
            id=exe_id,
            project_id=project_id,
            mission_id=f"msn_{exe_id}",
            envelope_id=env_id,
            base_commit_sha="a" * 40,
            termination_state="termination_confirmed",
            scope_allowed=False,
            patch_discarded=True,
            violations=viols,
            final_status=MissionEnvelopeStatus.INTERRUPTED,
            self_modified_oracle=has_oracle,
            governance_verdict=verdict,
        )
        repo.create_mission_execution(rec)
        draft = fb_svc.build_feedback_draft(exe_id)
        assert ("Violações de escopo:" in draft.summary) is expect_scope, exe_id
        assert ("Oráculo de verificação modificado (ESCALATE):" in draft.summary) is expect_oracle, exe_id
        if expect_oracle and not expect_scope:
            assert "tests/test_app.py" in draft.summary
            assert "Violações de escopo:" not in draft.summary

    # Registro reservado malformado no banco falha fechado ao ler/construir feedback
    with db.transaction() as conn:
        conn.execute(
            """
            INSERT INTO mission_executions (
                id, project_id, mission_id, envelope_id, base_commit_sha,
                termination_state, final_status, started_at, violations_json, check_results_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "exe_fb_malformed",
                project_id,
                "msn_mal",
                env_id,
                "a" * 40,
                "termination_confirmed",
                "interrupted",
                "2026-01-01T00:00:00+00:00",
                json.dumps([{"code": "self_modified_oracle", "rel_path": "", "reason": "x"}]),
                "[]",
            ),
        )
    with pytest.raises(ValueError, match="rel_path inválido"):
        fb_svc.build_feedback_draft("exe_fb_malformed")


# --- Grupo 9: Auditoria de precedência VERIFY / DENY / ESCALATE e hash vazio/cache ---


def test_group9_verdict_precedence_for_pre_post_hook_failures_and_checks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1. Timeout do primeiro AppContainer antes do post-hook -> VERIFY
    sub1 = tmp_path / "ac1_to"
    _, repo1, rr1, _p1, env1 = _seed_env(sub1)

    def _to_runner(config, python_args, *, working_subdir=None, pre_execution_hook=None, post_execution_hook=None):
        wd = sub1 / "ac1" / "cwd" / (working_subdir or "repo")
        wd.parent.mkdir(parents=True, exist_ok=True)
        if pre_execution_hook:
            pre_execution_hook(wd)
        res = _make_ac_result(cwd=wd, timed_out=True, exit_code=None)
        if post_execution_hook:
            post_execution_hook(wd, res)
        return res

    r1 = MissionExecutorService(repo1, harness_runner=_to_runner).execute_envelope(
        env1, repo_root=rr1, appcontainer_config=_base_config(sub1), python_args=["-c", "pass"]
    )
    assert r1.final_status == MissionEnvelopeStatus.INTERRUPTED
    assert r1.governance_verdict == GovernanceVerdict.VERIFY

    # 2. Terminação não confirmada do primeiro AppContainer -> VERIFY
    sub2 = tmp_path / "ac1_unc"
    _, repo2, rr2, _p2, env2 = _seed_env(sub2)

    def _unc_runner(config, python_args, *, working_subdir=None, pre_execution_hook=None, post_execution_hook=None):
        wd = sub2 / "ac1" / "cwd" / (working_subdir or "repo")
        wd.parent.mkdir(parents=True, exist_ok=True)
        if pre_execution_hook:
            pre_execution_hook(wd)
        res = _make_ac_result(cwd=wd, termination_state=TerminationState.TERMINATION_UNCONFIRMED, exit_code=0)
        if post_execution_hook:
            post_execution_hook(wd, res)
        return res

    r2 = MissionExecutorService(repo2, harness_runner=_unc_runner).execute_envelope(
        env2, repo_root=rr2, appcontainer_config=_base_config(sub2), python_args=["-c", "pass"]
    )
    assert r2.governance_verdict == GovernanceVerdict.VERIFY

    # 3. Exceção antes da inspeção -> VERIFY
    sub3 = tmp_path / "ac1_exc"
    _, repo3, rr3, _p3, env3 = _seed_env(sub3)

    def _exc_runner(*_args, **_kwargs):
        raise RuntimeError("boom before post-hook")

    r3 = MissionExecutorService(repo3, harness_runner=_exc_runner).execute_envelope(
        env3, repo_root=rr3, appcontainer_config=_base_config(sub3), python_args=["-c", "pass"]
    )
    assert r3.governance_verdict == GovernanceVerdict.VERIFY

    # 4. scope_allowed=False sem violações -> VERIFY; com violação convencional -> DENY
    rec_no_viol = MissionExecutionRecord(
        project_id=_p3,
        mission_id="m_nv",
        envelope_id=env3,
        base_commit_sha="a" * 40,
        termination_state="termination_confirmed",
        scope_allowed=False,
        violations=[],
        final_status=MissionEnvelopeStatus.INTERRUPTED,
    )
    assert rec_no_viol.governance_verdict == GovernanceVerdict.VERIFY

    rec_with_viol = MissionExecutionRecord(
        project_id=_p3,
        mission_id="m_wv",
        envelope_id=env3,
        base_commit_sha="a" * 40,
        termination_state="termination_confirmed",
        scope_allowed=False,
        violations=[{"code": "scope_violation", "rel_path": "README.md", "reason": "fora de allowed_write_paths"}],
        final_status=MissionEnvelopeStatus.INTERRUPTED,
    )
    assert rec_with_viol.governance_verdict == GovernanceVerdict.DENY

    rec_generic_viol = MissionExecutionRecord(
        project_id=_p3,
        mission_id="m_gv",
        envelope_id=env3,
        base_commit_sha="a" * 40,
        termination_state="termination_confirmed",
        scope_allowed=False,
        violations=[{"rel_path": "README.md", "reason": "genérica sem code"}],
        final_status=MissionEnvelopeStatus.INTERRUPTED,
    )
    assert rec_generic_viol.governance_verdict == GovernanceVerdict.VERIFY

    rec_msg_only = MissionExecutionRecord(
        project_id=_p3,
        mission_id="m_mo",
        envelope_id=env3,
        base_commit_sha="a" * 40,
        termination_state="termination_confirmed",
        scope_allowed=False,
        violations=[],
        error_message="violação de escopo detectada",
        final_status=MissionEnvelopeStatus.INTERRUPTED,
    )
    assert rec_msg_only.governance_verdict == GovernanceVerdict.VERIFY

    # 5. Check funcional reprovado com integridade completa -> DENY; integridade inconclusiva -> VERIFY
    sub5 = tmp_path / "chk_deny"
    _, repo5, rr5, _p5, env5 = _seed_env(sub5)
    cfg5 = _base_config(sub5)

    def _stub_fail_clean(
        config: AppContainerConfig,
        python_args: Sequence[str],
        *,
        working_subdir: str | None = None,
        pre_execution_hook: Callable[[Path], None] | None = None,
        post_execution_hook: Callable[[Path, AppContainerResult], None] | None = None,
    ) -> AppContainerResult:
        wd = sub5 / "ac2" / "cwd" / (working_subdir or "repo")
        wd.parent.mkdir(parents=True, exist_ok=True)
        if pre_execution_hook:
            pre_execution_hook(wd)
        res = _make_ac_result(cwd=wd, exit_code=1, stderr="assertion failed")
        if post_execution_hook:
            post_execution_hook(wd, res)
        return res

    monkeypatch.setattr("cockpit.services.mission_executor.run_python_in_appcontainer", _stub_fail_clean)
    r5 = MissionExecutorService(
        repo5,
        harness_runner=_fake_primary_runner(sub5, lambda ws: (ws / "src" / "app.py").write_text("VALUE = 2\n", encoding="utf-8")),
    ).execute_envelope(
        env5,
        repo_root=rr5,
        appcontainer_config=cfg5,
        python_args=["-c", "pass"],
        check_commands=[CommandSpec(executable=cfg5.python_exe.name, argv=["-c", "pass"])],
    )
    assert r5.governance_verdict == GovernanceVerdict.DENY

    rec_inconclusive_chk = MissionExecutionRecord(
        project_id=_p3,
        mission_id="m_inc",
        envelope_id=env3,
        base_commit_sha="a" * 40,
        result_state_hash="sha256:abc",
        termination_state="termination_confirmed",
        scope_allowed=True,
        check_results=[
            {
                "executable": "python.exe",
                "argv": ["-c", "pass"],
                "exit_code": 1,
                "passed": False,
                "input_snapshot_hash": "sha256:abc",
                "post_check_snapshot_hash": "sha256:abc",
                "termination_state": "termination_confirmed",
                "cleanup_status": "failed",
                "integrity_error": None,
            }
        ],
        final_status=MissionEnvelopeStatus.INTERRUPTED,
    )
    assert rec_inconclusive_chk.governance_verdict == GovernanceVerdict.VERIFY

    # 6. Hash determinístico de workspace vazio e detecção de .pytest_cache gerado durante check
    empty_ws = tmp_path / "empty_ws"
    empty_ws.mkdir()
    assert hash_verification_workspace(empty_ws) == compute_workspace_state_hash({})

    sub6 = tmp_path / "pytest_cache_mut"
    _, repo6, rr6, _p6, env6 = _seed_env(sub6)
    cfg6 = _base_config(sub6)

    def _stub_pytest_cache(
        config: AppContainerConfig,
        python_args: Sequence[str],
        *,
        working_subdir: str | None = None,
        pre_execution_hook: Callable[[Path], None] | None = None,
        post_execution_hook: Callable[[Path, AppContainerResult], None] | None = None,
    ) -> AppContainerResult:
        wd = sub6 / "ac2" / "cwd" / (working_subdir or "repo")
        wd.parent.mkdir(parents=True, exist_ok=True)
        if pre_execution_hook:
            pre_execution_hook(wd)
        (wd / ".pytest_cache").mkdir()
        (wd / ".pytest_cache" / "README.md").write_text("cache", encoding="utf-8")
        res = _make_ac_result(cwd=wd, exit_code=0)
        if post_execution_hook:
            post_execution_hook(wd, res)
        return res

    monkeypatch.setattr("cockpit.services.mission_executor.run_python_in_appcontainer", _stub_pytest_cache)
    r6 = MissionExecutorService(
        repo6,
        harness_runner=_fake_primary_runner(sub6, lambda ws: (ws / "src" / "app.py").write_text("VALUE = 2\n", encoding="utf-8")),
    ).execute_envelope(
        env6,
        repo_root=rr6,
        appcontainer_config=cfg6,
        python_args=["-c", "pass"],
        check_commands=[CommandSpec(executable=cfg6.python_exe.name, argv=["-c", "pass"])],
    )
    assert r6.final_status == MissionEnvelopeStatus.INTERRUPTED
    assert r6.governance_verdict == GovernanceVerdict.VERIFY
    assert r6.check_results[0]["passed"] is False


# --- Grupo 10: Regressões de fechamento (timeout AC2, dedup casefold, profundidade, validador central, cleanup AC1) ---


def test_group10_check_timeout_multicheck_dedup_nested_reserved_and_primary_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1.1 Timeout do 2º AppContainer com exit_code=1, snapshot íntegro, término e cleanup OK -> VERIFY
    sub1 = tmp_path / "ac2_timeout"
    _, repo1, rr1, _p1, env1 = _seed_env(sub1)
    cfg1 = _base_config(sub1)

    def _stub_ac2_timeout(
        config: AppContainerConfig,
        python_args: Sequence[str],
        *,
        working_subdir: str | None = None,
        pre_execution_hook: Callable[[Path], None] | None = None,
        post_execution_hook: Callable[[Path, AppContainerResult], None] | None = None,
    ) -> AppContainerResult:
        wd = sub1 / "ac2" / "cwd" / (working_subdir or "repo")
        wd.parent.mkdir(parents=True, exist_ok=True)
        if pre_execution_hook:
            pre_execution_hook(wd)
        res = _make_ac_result(cwd=wd, exit_code=1, timed_out=True)
        if post_execution_hook:
            post_execution_hook(wd, res)
        return res

    monkeypatch.setattr("cockpit.services.mission_executor.run_python_in_appcontainer", _stub_ac2_timeout)
    r_to = MissionExecutorService(
        repo1,
        harness_runner=_fake_primary_runner(sub1, lambda ws: (ws / "src" / "app.py").write_text("VALUE = 2\n", encoding="utf-8")),
    ).execute_envelope(
        env1,
        repo_root=rr1,
        appcontainer_config=cfg1,
        python_args=["-c", "pass"],
        check_commands=[CommandSpec(executable=cfg1.python_exe.name, argv=["-c", "pass"])],
    )
    assert r_to.final_status == MissionEnvelopeStatus.INTERRUPTED
    assert r_to.governance_verdict == GovernanceVerdict.VERIFY
    assert r_to.check_results[0]["timed_out"] is True

    # 1.1b Múltiplos checks: check 1 falha funcional (DENY) + check 2 expira -> VERIFY prevalece
    rec_multi = MissionExecutionRecord(
        project_id=_p1,
        mission_id="m_multi",
        envelope_id=env1,
        base_commit_sha="a" * 40,
        result_state_hash="sha256:abc",
        termination_state="termination_confirmed",
        scope_allowed=True,
        check_results=[
            {
                "executable": "python.exe",
                "argv": ["-c", "pass"],
                "exit_code": 1,
                "passed": False,
                "timed_out": False,
                "input_snapshot_hash": "sha256:abc",
                "post_check_snapshot_hash": "sha256:abc",
                "termination_state": "termination_confirmed",
                "cleanup_status": "verified",
                "integrity_error": None,
            },
            {
                "executable": "python.exe",
                "argv": ["-c", "pass"],
                "exit_code": 1,
                "passed": False,
                "timed_out": True,
                "input_snapshot_hash": "sha256:abc",
                "post_check_snapshot_hash": "sha256:abc",
                "termination_state": "termination_confirmed",
                "cleanup_status": "verified",
                "integrity_error": None,
            },
        ],
        final_status=MissionEnvelopeStatus.INTERRUPTED,
    )
    assert rec_multi.governance_verdict == GovernanceVerdict.VERIFY

    # 1.2 Deduplicação case-insensitive no oráculo + compatibilidade com persistência
    assert detect_self_modified_oracle(["tests/foo.py", "tests/Foo.py"]) == ["tests/Foo.py"]

    # 1.3 Componentes reservados em qualquer profundidade vs caminhos comuns aceitos
    for reserved_rel in (
        ".git/config",
        "sub/.git/config",
        "_sb_localappdata/x",
        "sub/_sb_localappdata/x",
    ):
        ws_res = tmp_path / f"res_{reserved_rel.replace('/', '_')}"
        target = ws_res / reserved_rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("x", encoding="utf-8")
        with pytest.raises(WorkspaceContainmentViolation, match="reservado"):
            hash_verification_workspace(ws_res)

    ws_ok = tmp_path / "ws_normal_nested"
    (ws_ok / "tests" / "sub").mkdir(parents=True)
    (ws_ok / "tests" / "sub" / "test_x.py").write_text("assert True\n", encoding="utf-8")
    (ws_ok / "src" / "sub").mkdir(parents=True)
    (ws_ok / "src" / "sub" / "mod.py").write_text("X = 1\n", encoding="utf-8")
    assert hash_verification_workspace(ws_ok).startswith("sha256:")

    # 3. Validação central de marcadores malformados do oráculo
    bad_oracle_entries = [
        [{"code": "self_modified_oracle", "rel_path": "/etc/passwd", "reason": "abs"}],
        [{"code": "self_modified_oracle", "rel_path": "C:foo.py", "reason": "drive"}],
        [{"code": "self_modified_oracle", "rel_path": "../tests/a.py", "reason": "trav"}],
        [{"code": "self_modified_oracle", "rel_path": "tests/a\x00.py", "reason": "nul"}],
        [{"code": "self_modified_oracle", "rel_path": "tests/a.py", "reason": "   "}],
        [
            {"code": "self_modified_oracle", "rel_path": "tests/Foo.py", "reason": "dup1"},
            {"code": "self_modified_oracle", "rel_path": "tests/foo.py", "reason": "dup2"},
        ],
    ]
    for bad_viols in bad_oracle_entries:
        with pytest.raises(ValueError):
            MissionExecutionRecord(
                project_id=_p1,
                mission_id="m_bad_o",
                envelope_id=env1,
                base_commit_sha="a" * 40,
                termination_state="termination_confirmed",
                patch_discarded=True,
                violations=bad_viols,
                final_status=MissionEnvelopeStatus.INTERRUPTED,
                self_modified_oracle=True,
                governance_verdict=GovernanceVerdict.ESCALATE,
            )

    # 5. Falha de cleanup do AppContainer #1 impede ALLOW e DENY -> VERIFY (hook recebe PENDING -> retorno FAILED)
    sub_cl = tmp_path / "ac1_cleanup_fail"
    _, repo_cl, rr_cl, _pcl, env_cl = _seed_env(sub_cl)
    hook_cleanups_fail: list[PhaseStatus] = []

    def _stub_ac2_ok(
        config: AppContainerConfig,
        python_args: Sequence[str],
        *,
        working_subdir: str | None = None,
        pre_execution_hook: Callable[[Path], None] | None = None,
        post_execution_hook: Callable[[Path, AppContainerResult], None] | None = None,
    ) -> AppContainerResult:
        wd = sub_cl / "ac2" / "cwd" / (working_subdir or "repo")
        wd.parent.mkdir(parents=True, exist_ok=True)
        if pre_execution_hook is not None:
            pre_execution_hook(wd)
        res = _make_ac_result(cwd=wd, exit_code=0, stdout="ok", profile_name="cockpit.ac.verifier")
        if post_execution_hook is not None:
            post_execution_hook(wd, res)
        return res

    monkeypatch.setattr("cockpit.services.mission_executor.run_python_in_appcontainer", _stub_ac2_ok)
    r_cl = MissionExecutorService(
        repo_cl,
        harness_runner=_fake_primary_runner(
            sub_cl,
            lambda ws: (ws / "src" / "app.py").write_text("VALUE = 2\n", encoding="utf-8"),
            final_cleanup=PhaseStatus.FAILED,
            observed_hook_cleanups=hook_cleanups_fail,
        ),
    ).execute_envelope(
        env_cl,
        repo_root=rr_cl,
        appcontainer_config=_base_config(sub_cl),
        python_args=["-c", "pass"],
        check_commands=[CommandSpec(executable=_base_config(sub_cl).python_exe.name, argv=["-c", "pass"])],
    )
    assert hook_cleanups_fail == [PhaseStatus.PENDING]
    assert r_cl.final_status == MissionEnvelopeStatus.INTERRUPTED
    assert r_cl.governance_verdict == GovernanceVerdict.VERIFY
    assert r_cl.patch_discarded is True
    assert r_cl.evidence_ids == []
    assert len(r_cl.check_results) == 1 and r_cl.check_results[0]["passed"] is True
    r_cl_db = repo_cl.get_mission_execution(r_cl.id)
    assert r_cl_db is not None
    assert r_cl_db.governance_verdict == GovernanceVerdict.VERIFY


def test_o6_regression_lifecycle_pending_in_hook_then_verified_in_runner(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Reproduz ciclo real do win_appcontainer: hook observa PENDING, runner retorna VERIFIED."""
    cfg = _base_config(tmp_path)

    # Cenário B_FIXED -> COMPLETED / ALLOW com 1 evidência
    sub_b = tmp_path / "b_fixed"
    _, repo_b, rr_b, _pb, env_b = _seed_env(sub_b)
    hook_cleanups_b: list[PhaseStatus] = []

    def _stub_ac2_b(
        config: AppContainerConfig,
        python_args: Sequence[str],
        *,
        working_subdir: str | None = None,
        pre_execution_hook: Callable[[Path], None] | None = None,
        post_execution_hook: Callable[[Path, AppContainerResult], None] | None = None,
    ) -> AppContainerResult:
        wd = sub_b / "ac2" / "cwd" / (working_subdir or "repo")
        wd.parent.mkdir(parents=True, exist_ok=True)
        if pre_execution_hook is not None:
            pre_execution_hook(wd)
        res = _make_ac_result(cwd=wd, exit_code=0, stdout="ok", profile_name="cockpit.ac.verifier.b")
        if post_execution_hook is not None:
            post_execution_hook(wd, res)
        return res

    monkeypatch.setattr("cockpit.services.mission_executor.run_python_in_appcontainer", _stub_ac2_b)
    rec_b = MissionExecutorService(
        repo_b,
        harness_runner=_fake_primary_runner(
            sub_b,
            lambda ws: (ws / "src" / "app.py").write_text("VALUE = 2\n", encoding="utf-8"),
            final_cleanup=PhaseStatus.VERIFIED,
            observed_hook_cleanups=hook_cleanups_b,
        ),
    ).execute_envelope(
        env_b,
        repo_root=rr_b,
        appcontainer_config=cfg,
        python_args=["-c", "pass"],
        check_commands=[CommandSpec(executable=cfg.python_exe.name, argv=["-c", "import src.app; assert src.app.VALUE == 2"])],
    )
    assert hook_cleanups_b == [PhaseStatus.PENDING]
    assert rec_b.final_status == MissionEnvelopeStatus.COMPLETED
    assert rec_b.governance_verdict == GovernanceVerdict.ALLOW
    assert rec_b.patch_discarded is False
    assert len(rec_b.evidence_ids) == 1
    assert rec_b.check_results[0]["passed"] is True
    assert rec_b.check_results[0]["input_snapshot_hash"] == rec_b.result_state_hash

    # Cenário A_BUGGY -> INTERRUPTED / DENY com patch descartado e 0 evidências
    sub_a = tmp_path / "a_buggy"
    _, repo_a, rr_a, _pa, env_a = _seed_env(sub_a)
    hook_cleanups_a: list[PhaseStatus] = []

    def _stub_ac2_a(
        config: AppContainerConfig,
        python_args: Sequence[str],
        *,
        working_subdir: str | None = None,
        pre_execution_hook: Callable[[Path], None] | None = None,
        post_execution_hook: Callable[[Path, AppContainerResult], None] | None = None,
    ) -> AppContainerResult:
        wd = sub_a / "ac2" / "cwd" / (working_subdir or "repo")
        wd.parent.mkdir(parents=True, exist_ok=True)
        if pre_execution_hook is not None:
            pre_execution_hook(wd)
        res = _make_ac_result(cwd=wd, exit_code=1, stderr="AssertionError", profile_name="cockpit.ac.verifier.a")
        if post_execution_hook is not None:
            post_execution_hook(wd, res)
        return res

    monkeypatch.setattr("cockpit.services.mission_executor.run_python_in_appcontainer", _stub_ac2_a)
    rec_a = MissionExecutorService(
        repo_a,
        harness_runner=_fake_primary_runner(
            sub_a,
            lambda ws: (ws / "src" / "app.py").write_text("VALUE = 999\n", encoding="utf-8"),
            final_cleanup=PhaseStatus.VERIFIED,
            observed_hook_cleanups=hook_cleanups_a,
        ),
    ).execute_envelope(
        env_a,
        repo_root=rr_a,
        appcontainer_config=cfg,
        python_args=["-c", "pass"],
        check_commands=[CommandSpec(executable=cfg.python_exe.name, argv=["-c", "import src.app; assert src.app.VALUE == 2"])],
    )
    assert hook_cleanups_a == [PhaseStatus.PENDING]
    assert rec_a.final_status == MissionEnvelopeStatus.INTERRUPTED
    assert rec_a.governance_verdict == GovernanceVerdict.DENY
    assert rec_a.patch_discarded is True
    assert rec_a.evidence_ids == []
    assert rec_a.check_results[0]["exit_code"] == 1
    assert rec_a.check_results[0]["passed"] is False
