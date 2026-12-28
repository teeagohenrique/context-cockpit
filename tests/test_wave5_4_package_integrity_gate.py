"""Testes de integridade obrigatória do pacote vinculado na execução primária e anti-TOCTOU (Onda 5.4-TCB-4)."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from cockpit.access.credentials import CredentialStore
from cockpit.access.governed_access import GovernedAccessLayer
from cockpit.access.models import GrantScope
from cockpit.domain.enums import (
    LifecycleState,
    MissionEnvelopeStatus,
    PackageFormat,
    RouteType,
    ServiceStatus,
    StageStatus,
)
from cockpit.domain.models import CommandSpec, Decision, Project, Stage
from cockpit.export.renderer import _hash_snapshot_core
from cockpit.harness.win_appcontainer import (
    AppContainerConfig,
    AppContainerResult,
    ExecutionEvidence,
    PhaseStatus,
    TerminationState,
)
from cockpit.mcp_entrypoint import launch_wired_execution_mcp_server
from cockpit.repositories.database import Database
from cockpit.repositories.store import CockpitRepository
from cockpit.retrieval.ast_retriever import RetrievalScope, retrieve_python_ast_context
from cockpit.retrieval.pointer_resolver import resolve_external_pointer_for_access
from cockpit.retrieval.task_signals import extract_task_signals
from cockpit.services.compiler import ContextCompiler
from cockpit.services.governance import GovernanceService
from cockpit.services.mission_envelope import MissionEnvelopeService
from cockpit.services.mission_executor import (
    EXTERNAL_RETRIEVAL_SCOPE_CAPABILITY,
    ExecutionIntegrityError,
    MissionExecutorService,
)


class _ActiveDummyProc:
    """Stub determinístico de processo MCP ativo até ``terminate()``."""

    stdin = None
    stdout = None
    stderr = None

    def __init__(self) -> None:
        self._rc: int | None = None

    def poll(self) -> int | None:
        return self._rc

    def terminate(self) -> None:
        self._rc = 0

    def wait(self, timeout: float | None = None) -> int:
        if self._rc is None:
            self._rc = 0
        return self._rc


def _init_git_repo(repo_root: Path) -> str:
    repo_root.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init"], cwd=repo_root, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "ci@cockpit.local"], cwd=repo_root, check=True)
    subprocess.run(["git", "config", "user.name", "Cockpit CI"], cwd=repo_root, check=True)
    (repo_root / "src" / "allowed").mkdir(parents=True, exist_ok=True)
    (repo_root / "src" / "allowed" / "mod.py").write_text(
        "def greet_user(name: str) -> str:\n    return f'hello_{name}'\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "add", "."], cwd=repo_root, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo_root, check=True, capture_output=True)
    return (
        subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=repo_root,
            check=True,
            capture_output=True,
            text=True,
        )
        .stdout.strip()
    )


def _ok_harness(work_root: Path, calls: list[list[str]]):
    def _runner(cfg: AppContainerConfig, py_args: list[str], **kwargs: Any) -> AppContainerResult:
        calls.append(list(py_args))
        work_root.mkdir(parents=True, exist_ok=True)
        ws_repo = work_root / "repo"
        pre_hook = kwargs.get("pre_execution_hook")
        post_hook = kwargs.get("post_execution_hook")
        if pre_hook is not None:
            pre_hook(ws_repo)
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
                termination=TerminationState.TERMINATION_CONFIRMED,
                cleanup=PhaseStatus.VERIFIED,
                capability_count=0,
                token_capability_count=0,
                token_is_app_container=True,
            ),
            cleanup_errors=(),
            profile_name=cfg.profile_name,
            work_root=work_root,
            cwd=ws_repo,
        )
        if post_hook is not None:
            post_hook(ws_repo, res)
        return res

    return _runner


def _seed_v2_authorized(
    tmp_path: Path,
    *,
    with_package: bool = True,
    context_hash_override: str | None = None,
) -> dict[str, Any]:
    repo_root = tmp_path / "repo"
    base_sha = _init_git_repo(repo_root)
    db = Database(tmp_path / "tcb4.db")
    repo = CockpitRepository(db)
    project = repo.create_project(
        Project(name="TCB4", north_star="Integridade do pacote", source_root=str(repo_root))
    )
    stage = repo.create_stage(
        Stage(
            project_id=project.id,
            title="S1",
            objective="Testar pacote na execução primária",
            status=StageStatus.ACTIVE,
        )
    )
    dec = repo.create_decision(
        Decision(
            project_id=project.id,
            stage_id=stage.id,
            statement="Autorizar execução",
            rationale="Mandato validado",
            author="lead",
            lifecycle_state=LifecycleState.APPROVED,
        )
    )

    pkg = None
    allowed_id = None
    if with_package:
        ast_res = retrieve_python_ast_context(
            repo_root=repo_root,
            signals=extract_task_signals("`greet_user` src/allowed/mod.py"),
            scope=RetrievalScope(allowed_read_paths=("src",)),
        )
        allowed_cand = next(
            c for c in ast_res.candidates if "src/allowed/mod.py" in c.locator
        )
        allowed_id = allowed_cand.candidate_id
        gov = GovernanceService(repo, ContextCompiler(repo))
        approved = gov.approve_and_freeze_package(
            stage_id=stage.id,
            route=RouteType.FOCUS,
            budget_limit=270,
            actor="lead",
            rationale="Pacote v2 íntegro",
            external_candidates=[allowed_cand],
            package_format=PackageFormat.V2,
        )
        assert approved.status == ServiceStatus.OK and approved.data is not None
        pkg = approved.data

    cmd_argv = ["-c", "print('ok')"]
    env_svc = MissionEnvelopeService(repo)
    ctx_hash = (
        context_hash_override
        if context_hash_override is not None
        else (pkg.content_hash if pkg is not None else "")
    )
    env = env_svc.create_envelope(
        project_id=project.id,
        goal_id="goal_tcb4",
        base_ref=base_sha,
        objective="Executar comando autorizado",
        package_id=pkg.id if pkg is not None else None,
        context_hash=ctx_hash,
        decision_ids=[dec.id],
        allowed_read_paths=["src"],
        allowed_write_paths=["src/allowed"],
        forbidden_paths=["src/restricted"],
        allowed_commands=[CommandSpec(executable=Path(sys.executable).name, argv=cmd_argv)],
        acceptance_criteria=["ok"],
        execution_policy_id="local_only",
    )
    ext_dec = repo.create_decision(
        Decision(
            project_id=project.id,
            stage_id=stage.id,
            statement="Autorizar MCP",
            rationale="ADR-021",
            scope=[
                EXTERNAL_RETRIEVAL_SCOPE_CAPABILITY,
                f"mission:{env.mission_id}",
                f"envelope:{env.id}",
            ],
            package_id=pkg.id if pkg is not None else None,
            author="lead",
            lifecycle_state=LifecycleState.APPROVED,
        )
    )
    env = env_svc.validate_envelope(env.id, actor="validator")
    env = env_svc.authorize_envelope(env.id, authorized_by="lead", authorization_ref=ext_dec.id)
    return {
        "repo_root": repo_root,
        "db": db,
        "repo": repo,
        "project": project,
        "stage": stage,
        "pkg": pkg,
        "env": env,
        "allowed_id": allowed_id,
    }


def _assert_no_execution_side_effects(
    db: Database,
    repo: CockpitRepository,
    env_id: str,
    harness_calls: list[list[str]],
    mcp_spawn_calls: list[dict[str, str]],
) -> None:
    assert len(harness_calls) == 0
    assert len(mcp_spawn_calls) == 0
    with db.connect() as conn:
        exec_count = conn.execute(
            "SELECT COUNT(*) FROM mission_executions WHERE envelope_id = ?;",
            (env_id,),
        ).fetchone()[0]
        disp_count = conn.execute(
            "SELECT COUNT(*) FROM mission_envelope_transitions WHERE envelope_id = ? AND to_status = 'dispatched';",
            (env_id,),
        ).fetchone()[0]
    assert exec_count == 0
    assert disp_count == 0
    reloaded = repo.get_mission_envelope(env_id)
    assert reloaded is not None
    assert reloaded.status == MissionEnvelopeStatus.AUTHORIZED


def test_tampered_package_snapshot_rejected_even_with_allowed_read_paths(tmp_path: Path) -> None:
    fx = _seed_v2_authorized(tmp_path)
    db: Database = fx["db"]
    repo: CockpitRepository = fx["repo"]
    pkg = fx["pkg"]
    env = fx["env"]

    # Adultera snapshot_json sem recompor content_hash
    with db.immediate_transaction() as conn:
        raw = conn.execute(
            "SELECT snapshot_json FROM packages WHERE id = ?;", (pkg.id,)
        ).fetchone()["snapshot_json"]
        snap = json.loads(raw)
        snap["objective_override"] = "tampered_content"
        conn.execute(
            "UPDATE packages SET snapshot_json = ? WHERE id = ?;",
            (json.dumps(snap, sort_keys=True, ensure_ascii=False), pkg.id),
        )

    harness_calls: list[list[str]] = []
    mcp_calls: list[dict[str, str]] = []
    exec_svc = MissionExecutorService(
        repo,
        harness_runner=_ok_harness(tmp_path / "ac", harness_calls),
        mcp_server_launcher=lambda env_map, cwd=None: mcp_calls.append(dict(env_map)),
        mcp_wired=True,
    )
    with pytest.raises(ExecutionIntegrityError, match="Snapshot do pacote vinculado"):
        exec_svc.execute_envelope(
            env.id,
            repo_root=fx["repo_root"],
            appcontainer_config=AppContainerConfig(
                python_exe=Path(sys.executable), profile_name="tcb4_tamper", timeout_seconds=30
            ),
            python_args=["-c", "print('ok')"],
            enable_mcp=True,
        )
    _assert_no_execution_side_effects(db, repo, env.id, harness_calls, mcp_calls)


def test_self_consistent_forged_package_hash_divergent_from_envelope_rejected_by_executor_and_mcp(
    tmp_path: Path,
) -> None:
    fx = _seed_v2_authorized(tmp_path)
    db: Database = fx["db"]
    repo: CockpitRepository = fx["repo"]
    pkg = fx["pkg"]
    env = fx["env"]

    with db.immediate_transaction() as conn:
        raw = conn.execute(
            "SELECT snapshot_json FROM packages WHERE id = ?;", (pkg.id,)
        ).fetchone()["snapshot_json"]
        snap = json.loads(raw)
        snap["forged_marker"] = "self_consistent_forgery"
        forged_hash = _hash_snapshot_core(snap)
        snap["content_hash"] = forged_hash
        conn.execute(
            "UPDATE packages SET snapshot_json = ?, content_hash = ? WHERE id = ?;",
            (json.dumps(snap, sort_keys=True, ensure_ascii=False), forged_hash, pkg.id),
        )

    harness_calls: list[list[str]] = []
    mcp_calls: list[dict[str, str]] = []
    exec_svc = MissionExecutorService(
        repo,
        harness_runner=_ok_harness(tmp_path / "ac", harness_calls),
        mcp_server_launcher=lambda env_map, cwd=None: mcp_calls.append(dict(env_map)),
        mcp_wired=True,
    )
    with pytest.raises(ExecutionIntegrityError, match="envelope.context_hash"):
        exec_svc.execute_envelope(
            env.id,
            repo_root=fx["repo_root"],
            appcontainer_config=AppContainerConfig(
                python_exe=Path(sys.executable), profile_name="tcb4_forged", timeout_seconds=30
            ),
            python_args=["-c", "print('ok')"],
            enable_mcp=True,
        )
    _assert_no_execution_side_effects(db, repo, env.id, harness_calls, mcp_calls)

    # Parte 2: negação no GovernedAccessLayer sob credencial real GrantScope.EXECUTION_BOUND
    fx_live = _seed_v2_authorized(tmp_path / "live_mcp_forge")
    db_live: Database = fx_live["db"]
    repo_live: CockpitRepository = fx_live["repo"]
    project_live = fx_live["project"]
    pkg_live = fx_live["pkg"]
    env_live = fx_live["env"]

    captured_envs: list[dict[str, str]] = []
    captured_token_ids: list[str] = []
    probe_ran = False
    base_harness = _ok_harness(tmp_path / "live_mcp_forge" / "ac", [])

    def _probing_harness(cfg: AppContainerConfig, py_args: list[str], **kwargs: Any) -> AppContainerResult:
        nonlocal probe_ran
        assert len(captured_envs) == 1
        raw_token = captured_envs[0]["COCKPIT_MCP_TOKEN"]
        cred_store = CredentialStore(db_live)
        cred = cred_store.get_credential_by_hash(CredentialStore.hash_credential(raw_token))
        assert cred is not None
        assert cred.grant_scope == GrantScope.EXECUTION_BOUND
        assert cred.mission_id == env_live.mission_id
        assert cred.envelope_id == env_live.id
        assert isinstance(cred.execution_id, str) and cred.execution_id.strip() != ""
        captured_token_ids.append(cred.token_id)

        ga = GovernedAccessLayer(
            repo_live,
            db_live,
            cred_store,
            external_pointer_resolver=resolve_external_pointer_for_access,
        )
        decision_before = ga.resolve_context_pointer(
            raw_token=raw_token,
            project_id=project_live.id,
            package_id=pkg_live.id,
            entity_id=str(fx_live["allowed_id"]),
            request_id="req_tcb4_before",
            envelope_id=env_live.id,
        )
        assert decision_before.allowed is True

        # Injeta forja auto-consistente pós-claim no SQLite temporário
        with db_live.immediate_transaction() as conn:
            raw_snap = conn.execute(
                "SELECT snapshot_json FROM packages WHERE id = ?;", (pkg_live.id,)
            ).fetchone()["snapshot_json"]
            forged_snap = json.loads(raw_snap)
            forged_snap["forged_marker"] = "post_claim_self_consistent_forgery"
            forged_hash_live = _hash_snapshot_core(forged_snap)
            forged_snap["content_hash"] = forged_hash_live
            conn.execute(
                "UPDATE packages SET snapshot_json = ?, content_hash = ? WHERE id = ?;",
                (json.dumps(forged_snap, sort_keys=True, ensure_ascii=False), forged_hash_live, pkg_live.id),
            )

        decision_after = ga.resolve_context_pointer(
            raw_token=raw_token,
            project_id=project_live.id,
            package_id=pkg_live.id,
            entity_id=str(fx_live["allowed_id"]),
            request_id="req_tcb4_after",
            envelope_id=env_live.id,
        )
        assert decision_after.allowed is False
        assert decision_after.reason_code == "denied_or_not_found"
        probe_ran = True
        return base_harness(cfg, py_args, **kwargs)

    exec_live = MissionExecutorService(
        repo_live,
        harness_runner=_probing_harness,
        mcp_server_launcher=launch_wired_execution_mcp_server,
        mcp_wired=True,
    )
    rec_live = exec_live.execute_envelope(
        env_live.id,
        repo_root=fx_live["repo_root"],
        appcontainer_config=AppContainerConfig(
            python_exe=Path(sys.executable), profile_name="tcb4_live_probe", timeout_seconds=30
        ),
        python_args=["-c", "print('ok')"],
        enable_mcp=True,
        mcp_session_runner=lambda e: captured_envs.append(dict(e)) or _ActiveDummyProc(),
    )
    assert rec_live.final_status in (
        MissionEnvelopeStatus.COMPLETED,
        MissionEnvelopeStatus.INTERRUPTED,
    )
    assert probe_ran is True
    assert len(captured_token_ids) == 1
    assert CredentialStore(db_live).is_revoked(captured_token_ids[0]) is True


def test_non_approved_missing_or_cross_project_package_rejected_no_side_effects(
    tmp_path: Path,
) -> None:
    # 1. Status não-APPROVED (DRAFT)
    fx1 = _seed_v2_authorized(tmp_path / "draft")
    with fx1["db"].immediate_transaction() as conn:
        conn.execute("UPDATE packages SET status = 'draft' WHERE id = ?;", (fx1["pkg"].id,))
    hc1: list[list[str]] = []
    mc1: list[dict[str, str]] = []
    ex1 = MissionExecutorService(
        fx1["repo"],
        harness_runner=_ok_harness(tmp_path / "draft" / "ac", hc1),
        mcp_server_launcher=lambda e, cwd=None: mc1.append(dict(e)),
    )
    with pytest.raises(ExecutionIntegrityError, match="APPROVED"):
        ex1.execute_envelope(
            fx1["env"].id,
            repo_root=fx1["repo_root"],
            appcontainer_config=AppContainerConfig(
                python_exe=Path(sys.executable), profile_name="tcb4_draft", timeout_seconds=30
            ),
            python_args=["-c", "print('ok')"],
        )
    _assert_no_execution_side_effects(fx1["db"], fx1["repo"], fx1["env"].id, hc1, mc1)

    # 2. Pacote inexistente
    fx2 = _seed_v2_authorized(tmp_path / "missing")
    with fx2["db"].immediate_transaction() as conn:
        conn.execute("DELETE FROM package_items WHERE package_id = ?;", (fx2["pkg"].id,))
        conn.execute("DELETE FROM packages WHERE id = ?;", (fx2["pkg"].id,))
    hc2: list[list[str]] = []
    mc2: list[dict[str, str]] = []
    ex2 = MissionExecutorService(
        fx2["repo"],
        harness_runner=_ok_harness(tmp_path / "missing" / "ac", hc2),
        mcp_server_launcher=lambda e, cwd=None: mc2.append(dict(e)),
    )
    with pytest.raises(ExecutionIntegrityError, match="não encontrado"):
        ex2.execute_envelope(
            fx2["env"].id,
            repo_root=fx2["repo_root"],
            appcontainer_config=AppContainerConfig(
                python_exe=Path(sys.executable), profile_name="tcb4_miss", timeout_seconds=30
            ),
            python_args=["-c", "print('ok')"],
        )
    _assert_no_execution_side_effects(fx2["db"], fx2["repo"], fx2["env"].id, hc2, mc2)

    # 3. Pacote pertencente a outro projeto
    fx3 = _seed_v2_authorized(tmp_path / "cross")
    other_proj = fx3["repo"].create_project(
        Project(name="Other", north_star="Other", source_root=str(fx3["repo_root"]))
    )
    other_stage = fx3["repo"].create_stage(
        Stage(project_id=other_proj.id, title="S_other", objective="Other", status=StageStatus.ACTIVE)
    )
    with fx3["db"].immediate_transaction() as conn:
        conn.execute("UPDATE packages SET stage_id = ? WHERE id = ?;", (other_stage.id, fx3["pkg"].id))
    hc3: list[list[str]] = []
    mc3: list[dict[str, str]] = []
    ex3 = MissionExecutorService(
        fx3["repo"],
        harness_runner=_ok_harness(tmp_path / "cross" / "ac", hc3),
        mcp_server_launcher=lambda e, cwd=None: mc3.append(dict(e)),
    )
    with pytest.raises(ExecutionIntegrityError, match="não encontrado no projeto"):
        ex3.execute_envelope(
            fx3["env"].id,
            repo_root=fx3["repo_root"],
            appcontainer_config=AppContainerConfig(
                python_exe=Path(sys.executable), profile_name="tcb4_cross", timeout_seconds=30
            ),
            python_args=["-c", "print('ok')"],
        )
    _assert_no_execution_side_effects(fx3["db"], fx3["repo"], fx3["env"].id, hc3, mc3)


def test_envelope_with_package_id_and_empty_context_hash_or_whitespace_pkg_id_rejected(
    tmp_path: Path,
) -> None:
    fx1 = _seed_v2_authorized(tmp_path / "empty_hash", context_hash_override="")
    hc1: list[list[str]] = []
    mc1: list[dict[str, str]] = []
    ex1 = MissionExecutorService(
        fx1["repo"],
        harness_runner=_ok_harness(tmp_path / "empty_hash" / "ac", hc1),
        mcp_server_launcher=lambda e, cwd=None: mc1.append(dict(e)),
    )
    with pytest.raises(ExecutionIntegrityError, match="envelope.context_hash"):
        ex1.execute_envelope(
            fx1["env"].id,
            repo_root=fx1["repo_root"],
            appcontainer_config=AppContainerConfig(
                python_exe=Path(sys.executable), profile_name="tcb4_eh", timeout_seconds=30
            ),
            python_args=["-c", "print('ok')"],
        )
    _assert_no_execution_side_effects(fx1["db"], fx1["repo"], fx1["env"].id, hc1, mc1)

    fx2 = _seed_v2_authorized(tmp_path / "ws_pkg", with_package=False)
    env2 = fx2["env"]
    env2.package_id = "   "
    env2.envelope_hash = env2.compute_envelope_hash()
    with fx2["db"].immediate_transaction() as conn:
        row = conn.execute(
            "SELECT contract_json FROM mission_envelopes WHERE id = ?;", (env2.id,)
        ).fetchone()
        data = json.loads(row["contract_json"])
        data["package_id"] = "   "
        conn.execute(
            "UPDATE mission_envelopes SET contract_json = ?, envelope_hash = ? WHERE id = ?;",
            (json.dumps(data, sort_keys=True, ensure_ascii=False), env2.envelope_hash, env2.id),
        )
    hc2: list[list[str]] = []
    mc2: list[dict[str, str]] = []
    ex2 = MissionExecutorService(
        fx2["repo"],
        harness_runner=_ok_harness(tmp_path / "ws_pkg" / "ac", hc2),
        mcp_server_launcher=lambda e, cwd=None: mc2.append(dict(e)),
    )
    with pytest.raises(ExecutionIntegrityError, match="apenas espaços"):
        ex2.execute_envelope(
            env2.id,
            repo_root=fx2["repo_root"],
            appcontainer_config=AppContainerConfig(
                python_exe=Path(sys.executable), profile_name="tcb4_ws", timeout_seconds=30
            ),
            python_args=["-c", "print('ok')"],
        )
    _assert_no_execution_side_effects(fx2["db"], fx2["repo"], env2.id, hc2, mc2)


def test_atomic_claim_anti_toctou_rolls_back_and_keeps_active_executions_clean(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fx = _seed_v2_authorized(tmp_path)
    db: Database = fx["db"]
    repo: CockpitRepository = fx["repo"]
    pkg = fx["pkg"]
    env = fx["env"]

    with db.connect() as conn:
        original_snapshot_json = conn.execute(
            "SELECT snapshot_json FROM packages WHERE id = ?;", (pkg.id,)
        ).fetchone()["snapshot_json"]

    orig_claim = repo.claim_mission_execution_atomic
    harness_calls: list[list[str]] = []
    mcp_calls: list[dict[str, str]] = []

    def _tamper_right_before_claim(*args: Any, **kwargs: Any) -> Any:
        snap = json.loads(original_snapshot_json)
        snap["toctou"] = "tampered_between_precheck_and_claim"
        with db.immediate_transaction() as conn:
            conn.execute(
                "UPDATE packages SET snapshot_json = ? WHERE id = ?;",
                (json.dumps(snap, sort_keys=True, ensure_ascii=False), pkg.id),
            )
        return orig_claim(*args, **kwargs)

    exec_svc = MissionExecutorService(
        repo,
        harness_runner=_ok_harness(tmp_path / "ac", harness_calls),
        mcp_server_launcher=lambda e, cwd=None: mcp_calls.append(dict(e)),
    )

    with monkeypatch.context() as mp:
        mp.setattr(repo, "claim_mission_execution_atomic", _tamper_right_before_claim)
        with pytest.raises(ExecutionIntegrityError, match="integridade"):
            exec_svc.execute_envelope(
                env.id,
                repo_root=fx["repo_root"],
                appcontainer_config=AppContainerConfig(
                    python_exe=Path(sys.executable), profile_name="tcb4_toctou", timeout_seconds=30
                ),
                python_args=["-c", "print('ok')"],
            )

    _assert_no_execution_side_effects(db, repo, env.id, harness_calls, mcp_calls)

    # Restaura snapshot original e valida que _ACTIVE_EXECUTIONS ficou limpo e o mesmo envelope executa
    with db.immediate_transaction() as conn:
        conn.execute(
            "UPDATE packages SET snapshot_json = ? WHERE id = ?;",
            (original_snapshot_json, pkg.id),
        )
    rec = exec_svc.execute_envelope(
        env.id,
        repo_root=fx["repo_root"],
        appcontainer_config=AppContainerConfig(
            python_exe=Path(sys.executable), profile_name="tcb4_ok_after", timeout_seconds=30
        ),
        python_args=["-c", "print('ok')"],
    )
    assert rec.final_status == MissionEnvelopeStatus.COMPLETED
    assert len(harness_calls) == 1


def test_positive_controls_valid_v2_package_and_legitimate_packageless_envelope_complete(
    tmp_path: Path,
) -> None:
    fx_v2 = _seed_v2_authorized(tmp_path / "pos_v2", with_package=True)
    hc_v2: list[list[str]] = []
    ex_v2 = MissionExecutorService(
        fx_v2["repo"],
        harness_runner=_ok_harness(tmp_path / "pos_v2" / "ac", hc_v2),
    )
    rec_v2 = ex_v2.execute_envelope(
        fx_v2["env"].id,
        repo_root=fx_v2["repo_root"],
        appcontainer_config=AppContainerConfig(
            python_exe=Path(sys.executable), profile_name="tcb4_pos_v2", timeout_seconds=30
        ),
        python_args=["-c", "print('ok')"],
    )
    assert rec_v2.final_status == MissionEnvelopeStatus.COMPLETED

    fx_no_pkg = _seed_v2_authorized(tmp_path / "pos_no_pkg", with_package=False)
    hc_no: list[list[str]] = []
    ex_no = MissionExecutorService(
        fx_no_pkg["repo"],
        harness_runner=_ok_harness(tmp_path / "pos_no_pkg" / "ac", hc_no),
    )
    rec_no = ex_no.execute_envelope(
        fx_no_pkg["env"].id,
        repo_root=fx_no_pkg["repo_root"],
        appcontainer_config=AppContainerConfig(
            python_exe=Path(sys.executable), profile_name="tcb4_pos_no", timeout_seconds=30
        ),
        python_args=["-c", "print('ok')"],
    )
    assert rec_no.final_status == MissionEnvelopeStatus.COMPLETED
