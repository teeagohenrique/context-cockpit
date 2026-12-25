"""Testes HTTP para as rotas L3 (Autorização e Execução Governada de MissionEnvelope)."""

from __future__ import annotations

import os
import shutil
import subprocess
from collections.abc import Callable, Sequence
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
from cockpit.repositories.database import Database
from cockpit.repositories.store import CockpitRepository
from cockpit.services.mission_envelope import MissionEnvelopeService
from cockpit.services.mission_executor import MissionExecutorService


def _init_git_repo(repo_dir: Path) -> None:
    repo_dir.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init"], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "ci@cockpit.local"], cwd=repo_dir, check=True)
    subprocess.run(["git", "config", "user.name", "Cockpit CI"], cwd=repo_dir, check=True)
    (repo_dir / "src").mkdir(exist_ok=True)
    (repo_dir / "src" / "app.py").write_text("print('base')\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo_dir, check=True, capture_output=True)


def _seed_l3_fixture(tmp_path: Path) -> dict[str, str]:
    db_path = tmp_path / "l3.db"
    db = Database(db_path)
    repo = CockpitRepository(db)

    project = repo.create_project(Project(name="L3 API", north_star="Execução governada"))
    other_project = repo.create_project(Project(name="Other", north_star="Outro"))
    stage = repo.create_stage(
        Stage(
            project_id=project.id,
            title="Etapa L3",
            objective="Testar API L3",
            status=StageStatus.ACTIVE,
        )
    )
    other_stage = repo.create_stage(
        Stage(
            project_id=other_project.id,
            title="Other Stage",
            objective="Outro",
            status=StageStatus.ACTIVE,
        )
    )

    dec_ok = repo.create_decision(
        Decision(
            project_id=project.id,
            stage_id=stage.id,
            statement="Autorizar L3",
            rationale="Aprovado",
            author="lead",
            lifecycle_state=LifecycleState.APPROVED,
        )
    )
    dec_revoked = repo.create_decision(
        Decision(
            project_id=project.id,
            stage_id=stage.id,
            statement="Revogada",
            rationale="Revogada",
            author="lead",
            lifecycle_state=LifecycleState.REVOKED,
        )
    )
    dec_other = repo.create_decision(
        Decision(
            project_id=other_project.id,
            stage_id=other_stage.id,
            statement="Outro projeto",
            rationale="Outro",
            author="lead",
            lifecycle_state=LifecycleState.APPROVED,
        )
    )

    env_svc = MissionEnvelopeService(repo)
    env_draft = env_svc.create_envelope(
        project_id=project.id,
        goal_id="goal_l3",
        base_ref="HEAD",
        objective="Envelope em DRAFT",
        allowed_read_paths=["."],
        allowed_write_paths=["src"],
        allowed_commands=[CommandSpec(executable="python.exe", argv=["-c", "pass"])],
        execution_policy_id="local_only",
        acceptance_criteria=["pytest pass"],
    )
    env_val = env_svc.create_envelope(
        project_id=project.id,
        goal_id="goal_l3",
        base_ref="HEAD",
        objective="Atualizar src/app.py",
        allowed_read_paths=["."],
        allowed_write_paths=["src"],
        allowed_commands=[CommandSpec(executable="python.exe", argv=["-c", "pass"])],
        execution_policy_id="local_only",
        acceptance_criteria=["pytest pass"],
    )
    env_val = env_svc.validate_envelope(env_val.id, actor="validator")

    repo_root = tmp_path / "repo"
    _init_git_repo(repo_root)
    repo.update_project_source_root(project.id, str(repo_root))

    return {
        "db_path": str(db_path),
        "repo_root": str(repo_root),
        "project_id": project.id,
        "dec_ok_id": dec_ok.id,
        "dec_revoked_id": dec_revoked.id,
        "dec_other_id": dec_other.id,
        "env_draft_id": env_draft.id,
        "env_val_id": env_val.id,
        "env_val_mission_id": env_val.mission_id,
    }


def _fake_runner(tmp_path: Path):
    def _runner(
        config: AppContainerConfig,
        python_args: Sequence[str],
        *,
        working_subdir: str | None = None,
        pre_execution_hook: Callable[[Path], None] | None = None,
        post_execution_hook: Callable[[Path, AppContainerResult], None] | None = None,
    ) -> AppContainerResult:
        work_dir = tmp_path / "sandbox_work"
        if work_dir.exists():
            shutil.rmtree(work_dir)
        process_cwd = work_dir / (working_subdir or "cwd")
        work_dir.mkdir(parents=True, exist_ok=True)
        try:
            if pre_execution_hook is not None:
                pre_execution_hook(process_cwd)
            (process_cwd / "src" / "app.py").write_text(
                "print('executed_via_l3')\n", encoding="utf-8"
            )
            res = AppContainerResult(
                exit_code=0,
                stdout="L3_OK\n",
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
                profile_name="cockpit.ac.l3",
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


def _auth_client(app: object) -> TestClient:
    client = TestClient(app)
    code = app.state.session_manager.initial_bootstrap_code
    assert code is not None
    resp = client.get(f"/?bootstrap={code}", follow_redirects=False)
    assert resp.status_code == 303
    return client


def test_l3_authorize_happy_path_and_negative_cases(tmp_path: Path) -> None:
    ids = _seed_l3_fixture(tmp_path)

    with _auth_client(create_app(ids["db_path"])) as client:
        # 422 extra="forbid"
        assert (
            client.post(
                f"/api/envelopes/{ids['env_val_id']}/authorize",
                json={
                    "authorized_by": "lead",
                    "authorization_ref": ids["dec_ok_id"],
                    "extra_field": "bad",
                },
            ).status_code
            == 422
        )

        # 404 envelope inexistente
        assert (
            client.post(
                "/api/envelopes/env_missing/authorize",
                json={"authorized_by": "lead", "authorization_ref": ids["dec_ok_id"]},
            ).status_code
            == 404
        )

        # 409 envelope em DRAFT
        assert (
            client.post(
                f"/api/envelopes/{ids['env_draft_id']}/authorize",
                json={"authorized_by": "lead", "authorization_ref": ids["dec_ok_id"]},
            ).status_code
            == 409
        )

        # 409 dec_ revogada
        assert (
            client.post(
                f"/api/envelopes/{ids['env_val_id']}/authorize",
                json={"authorized_by": "lead", "authorization_ref": ids["dec_revoked_id"]},
            ).status_code
            == 409
        )

        # 422 dec_ de outro projeto
        assert (
            client.post(
                f"/api/envelopes/{ids['env_val_id']}/authorize",
                json={"authorized_by": "lead", "authorization_ref": ids["dec_other_id"]},
            ).status_code
            == 422
        )

        # 200 fluxo feliz VALIDATED -> AUTHORIZED
        ok = client.post(
            f"/api/envelopes/{ids['env_val_id']}/authorize",
            json={
                "authorized_by": "lead",
                "authorization_ref": ids["dec_ok_id"],
                "rationale": "Aprovado para execução.",
            },
        )
        assert ok.status_code == 200
        assert ok.json()["status"] == MissionEnvelopeStatus.AUTHORIZED.value


def test_l3_execute_disabled_503_happy_path_and_failures(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ids = _seed_l3_fixture(tmp_path)
    monkeypatch.delenv("COCKPIT_HARNESS_ENABLED", raising=False)

    app = create_app(ids["db_path"])
    with _auth_client(app) as client:
        # 503 quando COCKPIT_HARNESS_ENABLED está desligado
        res_off = client.post(
            f"/api/envelopes/{ids['env_val_id']}/execute",
            json={"repo_root": ids["repo_root"], "python_args": ["-c", "pass"]},
        )
        assert res_off.status_code == 503

        # Liga o gate + configura paths de ambiente + injeta executor determinístico
        monkeypatch.setenv("COCKPIT_HARNESS_ENABLED", "1")
        monkeypatch.setattr("cockpit.api.l3_routes.os", SimpleNamespace(name="nt", environ=os.environ))
        monkeypatch.setenv("COCKPIT_PYTHON_EXE", str(tmp_path / "python.exe"))
        monkeypatch.setenv("COCKPIT_SANDBOX_ROOT", str(tmp_path / "sandbox"))
        repo = CockpitRepository(Database(ids["db_path"]))
        app.state.l3_executor = MissionExecutorService(
            repo, harness_runner=_fake_runner(tmp_path)
        )

        # 404 envelope inexistente
        assert (
            client.post(
                "/api/envelopes/env_missing/execute",
                json={"repo_root": ids["repo_root"], "python_args": ["-c", "pass"]},
            ).status_code
            == 404
        )

        # 422 repo_root inexistente
        assert (
            client.post(
                f"/api/envelopes/{ids['env_val_id']}/execute",
                json={"repo_root": str(tmp_path / "missing_repo"), "python_args": ["-c", "pass"]},
            ).status_code
            == 422
        )

        # 409 envelope ainda não AUTHORIZED (está em VALIDATED)
        assert (
            client.post(
                f"/api/envelopes/{ids['env_val_id']}/execute",
                json={"repo_root": ids["repo_root"], "python_args": ["-c", "pass"]},
            ).status_code
            == 409
        )

        # Autoriza e executa com sucesso -> COMPLETED
        assert (
            client.post(
                f"/api/envelopes/{ids['env_val_id']}/authorize",
                json={"authorized_by": "lead", "authorization_ref": ids["dec_ok_id"]},
            ).status_code
            == 200
        )
        exec_res = client.post(
            f"/api/envelopes/{ids['env_val_id']}/execute",
            json={"repo_root": ids["repo_root"], "python_args": ["-c", "pass"]},
        )
        assert exec_res.status_code == 200
        rec = exec_res.json()
        assert rec["final_status"] == MissionEnvelopeStatus.COMPLETED.value
        assert rec["scope_allowed"] is True
        assert rec["patch_discarded"] is False
        assert "executed_via_l3" in rec["diff_text"]
        assert len(rec["evidence_ids"]) == 1

        # Repositório principal intacto
        assert (Path(ids["repo_root"]) / "src" / "app.py").read_text(encoding="utf-8") == "print('base')\n"


def test_l3_execute_returns_503_on_non_windows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ids = _seed_l3_fixture(tmp_path)
    monkeypatch.setenv("COCKPIT_HARNESS_ENABLED", "1")
    monkeypatch.setenv("COCKPIT_PYTHON_EXE", str(tmp_path / "python.exe"))
    monkeypatch.setenv("COCKPIT_SANDBOX_ROOT", str(tmp_path / "sandbox"))
    monkeypatch.setattr("cockpit.api.l3_routes.os", SimpleNamespace(name="posix", environ=os.environ))

    with _auth_client(create_app(ids["db_path"])) as client:
        res = client.post(
            f"/api/envelopes/{ids['env_val_id']}/execute",
            json={"repo_root": ids["repo_root"], "python_args": ["-c", "pass"]},
        )
        assert res.status_code == 503
        assert "unavailable on this platform" in res.json()["detail"]


def test_l3_list_get_and_reconcile_executions(tmp_path: Path) -> None:
    ids = _seed_l3_fixture(tmp_path)
    repo = CockpitRepository(Database(ids["db_path"]))
    abandoned = repo.create_mission_execution(
        MissionExecutionRecord(
            project_id=ids["project_id"],
            mission_id=ids["env_val_mission_id"],
            envelope_id=ids["env_val_id"],
            base_commit_sha="deadbeef",
            final_status=MissionEnvelopeStatus.DISPATCHED,
        )
    )

    with _auth_client(create_app(ids["db_path"])) as client:
        # 404 para IDs inexistentes
        assert client.get("/api/projects/prj_missing/executions").status_code == 404
        assert client.get("/api/executions/exe_missing").status_code == 404
        assert client.post("/api/projects/prj_missing/executions/reconcile").status_code == 404

        # Listagem com filtros e detalhe
        list_res = client.get(
            f"/api/projects/{ids['project_id']}/executions",
            params={"mission_id": ids["env_val_mission_id"], "envelope_id": ids["env_val_id"]},
        )
        assert list_res.status_code == 200
        assert [r["id"] for r in list_res.json()] == [abandoned.id]

        det_res = client.get(f"/api/executions/{abandoned.id}")
        assert det_res.status_code == 200
        assert det_res.json()["final_status"] == MissionEnvelopeStatus.DISPATCHED.value

        # Sem body (default min_age_seconds=60): protege execução recém-criada em DISPATCHED
        rec_default = client.post(f"/api/projects/{ids['project_id']}/executions/reconcile")
        assert rec_default.status_code == 200
        assert rec_default.json() == []

        # Com exclude_execution_ids e min_age_seconds=0: exclui execução explicitamente
        rec_excluded = client.post(
            f"/api/projects/{ids['project_id']}/executions/reconcile",
            json={"min_age_seconds": 0, "exclude_execution_ids": [abandoned.id]},
        )
        assert rec_excluded.status_code == 200
        assert rec_excluded.json() == []

        # Reconcile explícito com min_age_seconds=0 -> INTERRUPTED
        rec_res = client.post(
            f"/api/projects/{ids['project_id']}/executions/reconcile",
            json={"min_age_seconds": 0},
        )
        assert rec_res.status_code == 200
        assert len(rec_res.json()) == 1
        assert rec_res.json()[0]["final_status"] == MissionEnvelopeStatus.INTERRUPTED.value


def test_l3_workspace_integration_routes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ids = _seed_l3_fixture(tmp_path)
    monkeypatch.setenv("COCKPIT_HARNESS_ENABLED", "1")
    monkeypatch.setattr("cockpit.api.l3_routes.os", SimpleNamespace(name="nt", environ=os.environ))
    monkeypatch.setenv("COCKPIT_PYTHON_EXE", str(tmp_path / "python.exe"))
    monkeypatch.setenv("COCKPIT_SANDBOX_ROOT", str(tmp_path / "sandbox"))

    app = create_app(ids["db_path"])
    repo = CockpitRepository(Database(ids["db_path"]))
    app.state.l3_executor = MissionExecutorService(repo, harness_runner=_fake_runner(tmp_path))

    with _auth_client(app) as client:
        assert (
            client.post(
                f"/api/envelopes/{ids['env_val_id']}/authorize",
                json={"authorized_by": "lead", "authorization_ref": ids["dec_ok_id"]},
            ).status_code
            == 200
        )
        exec_res = client.post(
            f"/api/envelopes/{ids['env_val_id']}/execute",
            json={"repo_root": ids["repo_root"], "python_args": ["-c", "pass"]},
        )
        assert exec_res.status_code == 200
        exec_id = exec_res.json()["id"]

        # GET inicial (sem decisão ainda)
        get0 = client.get(f"/api/executions/{exec_id}/integration")
        assert get0.status_code == 200
        assert get0.json() == {"integration": None, "events": []}

        # 404 para execução inexistente e 422 extra="forbid"
        assert client.get("/api/executions/exe_missing/integration").status_code == 404
        assert (
            client.post(
                f"/api/executions/{exec_id}/integrate",
                json={
                    "action": "hold_for_review",
                    "decided_by": "lead",
                    "rationale": "ok",
                    "diff_text": "forbidden",
                },
            ).status_code
            == 422
        )

        # Hold -> HELD, depois Accept & Apply -> APPLIED
        hold_res = client.post(
            f"/api/executions/{exec_id}/integrate",
            json={
                "action": "hold_for_review",
                "decided_by": "lead",
                "rationale": "Analisando diff.",
            },
        )
        assert hold_res.status_code == 200
        assert hold_res.json()["integration"]["status"] == "held"

        apply_res = client.post(
            f"/api/executions/{exec_id}/integrate",
            json={
                "action": "accept_and_apply",
                "decided_by": "lead",
                "rationale": "Aplicar na working tree.",
                "repo_root": ids["repo_root"],
            },
        )
        assert apply_res.status_code == 200
        assert apply_res.json()["integration"]["status"] == "applied"
        assert len(apply_res.json()["events"]) == 3
        assert (Path(ids["repo_root"]) / "src" / "app.py").read_text(encoding="utf-8") == (
            "print('executed_via_l3')\n"
        )

        # Reaplicação -> 409
        dup_res = client.post(
            f"/api/executions/{exec_id}/integrate",
            json={
                "action": "accept_and_apply",
                "decided_by": "lead",
                "rationale": "Duplicado",
                "repo_root": ids["repo_root"],
            },
        )
        assert dup_res.status_code == 409

        # Etapa 4A: GET /feedback-draft e POST /feedback
        assert client.get("/api/executions/exe_missing/feedback-draft").status_code == 404
        draft_res = client.get(f"/api/executions/{exec_id}/feedback-draft")
        assert draft_res.status_code == 200
        assert draft_res.json()["execution_id"] == exec_id
        assert len(draft_res.json()["evidence_ids"]) == 1

        # 422 extra="forbid" e segredo bloqueado sem vazamento
        assert (
            client.post(
                f"/api/executions/{exec_id}/feedback",
                json={"author": "lead", "extra": "bad"},
            ).status_code
            == 422
        )
        secret = "ghp_1234567890abcdefghijklmnopqrstuvwx99"
        sec_res = client.post(
            f"/api/executions/{exec_id}/feedback",
            json={"author": "lead", "summary": f"leak {secret}"},
        )
        assert sec_res.status_code == 422
        assert secret not in sec_res.text

        # 201 cria memória CANDIDATE + UNREVIEWED e 409 em duplicidade
        fb_res = client.post(
            f"/api/executions/{exec_id}/feedback",
            json={"author": "lead"},
        )
        assert fb_res.status_code == 201
        assert fb_res.json()["validity_status"] == "candidate"
        assert fb_res.json()["review_state"] == "unreviewed"

        dup_fb = client.post(
            f"/api/executions/{exec_id}/feedback",
            json={"author": "lead"},
        )
        assert dup_fb.status_code == 409


def test_l3_repo_root_validation_rejects_escape_outside_root_and_symlinks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from cockpit.services.agent_gateway import AgentProposalResult, AgentProposalStatus

    ids = _seed_l3_fixture(tmp_path)
    outside_dir = tmp_path / "outside_repo"
    _init_git_repo(outside_dir)
    repo_path = Path(ids["repo_root"])
    valid_subdir = repo_path / "src"

    monkeypatch.setenv("COCKPIT_HARNESS_ENABLED", "1")
    monkeypatch.setattr("cockpit.api.l3_routes.os", SimpleNamespace(name="nt", environ=os.environ))
    monkeypatch.setenv("COCKPIT_PYTHON_EXE", str(tmp_path / "python.exe"))
    monkeypatch.setenv("COCKPIT_SANDBOX_ROOT", str(tmp_path / "sandbox"))

    app = create_app(ids["db_path"])
    repo = CockpitRepository(Database(ids["db_path"]))
    app.state.l3_executor = MissionExecutorService(repo, harness_runner=_fake_runner(tmp_path))

    class _FakeAdapter:
        def propose(self, req):
            return AgentProposalResult(
                status=AgentProposalStatus.PROPOSAL_READY,
                proposal_kind="draft_plan",
                proposed_plan={"steps": ["ok"]},
                sanitized_stdout="ok",
                adapter_name="fake",
                model=req.model,
                request_hash="sha256:req",
                output_hash="sha256:out",
                started_at="2026-12-17T00:00:00+00:00",
                finished_at="2026-12-17T00:00:01+00:00",
            )

    app.state.agent_adapter = _FakeAdapter()
    app.state.allow_unverified_test_adapter = True

    with _auth_client(app) as client:
        # Caminho válido dentro de project.source_root (subdiretório real) é aceito em /propose
        prop_ok = client.post(
            f"/api/envelopes/{ids['env_val_id']}/propose",
            json={"model": "ollama/qwen2.5-coder:3b", "repo_root": str(valid_subdir)},
        )
        assert prop_ok.status_code == 200

        # Autoriza e executa no repo_root válido para obter execution_id
        assert (
            client.post(
                f"/api/envelopes/{ids['env_val_id']}/authorize",
                json={"authorized_by": "lead", "authorization_ref": ids["dec_ok_id"]},
            ).status_code
            == 200
        )
        exec_res = client.post(
            f"/api/envelopes/{ids['env_val_id']}/execute",
            json={"repo_root": ids["repo_root"], "python_args": ["-c", "pass"]},
        )
        assert exec_res.status_code == 200
        exec_id = exec_res.json()["id"]

        # Traversal (..) e caminho fora da raiz são rejeitados com 422 em /propose, /execute e /integrate
        traversal_path = str(repo_path / ".." / "outside_repo")
        for bad_path in (traversal_path, str(outside_dir)):
            assert (
                client.post(
                    f"/api/envelopes/{ids['env_val_id']}/propose",
                    json={"model": "ollama/qwen2.5-coder:3b", "repo_root": bad_path},
                ).status_code
                == 422
            )
            assert (
                client.post(
                    f"/api/envelopes/{ids['env_val_id']}/execute",
                    json={"repo_root": bad_path, "python_args": ["-c", "pass"]},
                ).status_code
                == 422
            )
            assert (
                client.post(
                    f"/api/executions/{exec_id}/integrate",
                    json={
                        "action": "accept_and_apply",
                        "decided_by": "lead",
                        "rationale": "Teste fora da raiz",
                        "repo_root": bad_path,
                    },
                ).status_code
                == 422
            )

        # Symlink (real se o SO permitir, ou simulado via is_symlink no Windows sem privilégio)
        link_path = repo_path / "src_link"
        created_real_symlink = False
        try:
            os.symlink(valid_subdir, link_path, target_is_directory=True)
            created_real_symlink = True
        except OSError:
            link_path.mkdir(exist_ok=True)
            orig_is_symlink = Path.is_symlink
            monkeypatch.setattr(
                Path,
                "is_symlink",
                lambda self: True if self.name == "src_link" else orig_is_symlink(self),
            )

        assert (
            client.post(
                f"/api/envelopes/{ids['env_val_id']}/propose",
                json={"model": "ollama/qwen2.5-coder:3b", "repo_root": str(link_path)},
            ).status_code
            == 422
        )
        assert (
            client.post(
                f"/api/envelopes/{ids['env_val_id']}/execute",
                json={"repo_root": str(link_path), "python_args": ["-c", "pass"]},
            ).status_code
            == 422
        )
        assert (
            client.post(
                f"/api/executions/{exec_id}/integrate",
                json={
                    "action": "accept_and_apply",
                    "decided_by": "lead",
                    "rationale": "Teste symlink",
                    "repo_root": str(link_path),
                },
            ).status_code
            == 422
        )
        if not created_real_symlink:
            monkeypatch.undo()

        # Projeto sem source_root configurada falha fechado (422)
        with repo.db.connect() as conn:
            conn.execute(
                "UPDATE projects SET source_root = NULL WHERE id = ?",
                (ids["project_id"],),
            )
            conn.commit()
        assert (
            client.post(
                f"/api/envelopes/{ids['env_val_id']}/propose",
                json={"model": "ollama/qwen2.5-coder:3b", "repo_root": ids["repo_root"]},
            ).status_code
            == 422
        )


def test_l3_reconcile_rejects_untrusted_repo_root_without_side_effects(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import cockpit.services.workspace_integration as wi_mod
    from cockpit.services.workspace_integration import WorkspaceIntegrationService

    ids = _seed_l3_fixture(tmp_path / "http_reconcile_guard")
    outside_dir = tmp_path / "outside_repo_http"
    _init_git_repo(outside_dir)
    repo_path = Path(ids["repo_root"])
    missing_dir = repo_path / "does_not_exist"
    traversal_path = str(repo_path / ".." / "outside_repo_http")

    monkeypatch.setenv("COCKPIT_HARNESS_ENABLED", "1")
    monkeypatch.setattr("cockpit.api.l3_routes.os", SimpleNamespace(name="nt", environ=os.environ))
    monkeypatch.setenv("COCKPIT_PYTHON_EXE", str(tmp_path / "python.exe"))
    monkeypatch.setenv("COCKPIT_SANDBOX_ROOT", str(tmp_path / "sandbox"))

    app = create_app(ids["db_path"])
    repo = CockpitRepository(Database(ids["db_path"]))
    app.state.l3_executor = MissionExecutorService(repo, harness_runner=_fake_runner(tmp_path))

    with _auth_client(app) as client:
        assert (
            client.post(
                f"/api/envelopes/{ids['env_val_id']}/authorize",
                json={"authorized_by": "lead", "authorization_ref": ids["dec_ok_id"]},
            ).status_code
            == 200
        )
        exec_res = client.post(
            f"/api/envelopes/{ids['env_val_id']}/execute",
            json={"repo_root": ids["repo_root"], "python_args": ["-c", "pass"]},
        )
        assert exec_res.status_code == 200
        exec_id = exec_res.json()["id"]

        assert (
            client.post(
                f"/api/executions/{exec_id}/integrate",
                json={
                    "action": "hold_for_review",
                    "decided_by": "lead",
                    "rationale": "Hold inicial",
                },
            ).status_code
            == 200
        )
        with repo.db.transaction() as conn:
            conn.execute(
                "UPDATE workspace_integrations SET status = 'applying' WHERE execution_id = ?",
                (exec_id,),
            )

        # Integração inexistente -> 404
        assert (
            client.post(
                "/api/executions/exe_missing/integration/reconcile",
                json={"repo_root": ids["repo_root"]},
            ).status_code
            == 404
        )

        # Symlink apontando para fora de source_root
        link_path = repo_path / "escape_http_link"
        created_real_symlink = False
        try:
            os.symlink(outside_dir, link_path, target_is_directory=True)
            created_real_symlink = True
        except OSError:
            link_path.mkdir(exist_ok=True)
            orig_is_symlink = Path.is_symlink
            monkeypatch.setattr(
                Path,
                "is_symlink",
                lambda self: True if self.name == "escape_http_link" else orig_is_symlink(self),
            )

        def _forbid_git(*args, **kwargs):
            raise AssertionError(f"_run_git não deveria ser chamado: {args}")

        def _forbid_svc_reconcile(*args, **kwargs):
            raise AssertionError("reconcile_integration não deveria ser chamado pela rota")

        monkeypatch.setattr(wi_mod, "_run_git", _forbid_git)
        monkeypatch.setattr(
            WorkspaceIntegrationService, "reconcile_integration", _forbid_svc_reconcile
        )

        before_rec = repo.get_workspace_integration_by_execution(exec_id)
        before_events = repo.list_workspace_integration_events(exec_id)
        assert before_rec is not None
        assert before_rec.status.value == "applying"

        for bad_path in (
            str(missing_dir),
            str(outside_dir),
            traversal_path,
            str(link_path),
            "",
            "   ",
        ):
            res = client.post(
                f"/api/executions/{exec_id}/integration/reconcile",
                json={"repo_root": bad_path},
            )
            assert res.status_code == 422

            after_rec = repo.get_workspace_integration_by_execution(exec_id)
            after_events = repo.list_workspace_integration_events(exec_id)
            assert after_rec is not None
            assert after_rec.model_dump() == before_rec.model_dump()
            assert len(after_events) == len(before_events)

        if not created_real_symlink:
            monkeypatch.undo()
            monkeypatch.setattr(wi_mod, "_run_git", _forbid_git)
            monkeypatch.setattr(
                WorkspaceIntegrationService, "reconcile_integration", _forbid_svc_reconcile
            )

        # source_root=None com raiz informada -> 422 sem serviço e sem mutação
        with repo.db.transaction() as conn:
            conn.execute(
                "UPDATE projects SET source_root = NULL WHERE id = ?",
                (ids["project_id"],),
            )
        res_null_src = client.post(
            f"/api/executions/{exec_id}/integration/reconcile",
            json={"repo_root": ids["repo_root"]},
        )
        assert res_null_src.status_code == 422
        after_rec_null = repo.get_workspace_integration_by_execution(exec_id)
        after_events_null = repo.list_workspace_integration_events(exec_id)
        assert after_rec_null is not None
        assert after_rec_null.model_dump() == before_rec.model_dump()
        assert len(after_events_null) == len(before_events)


def test_l3_reconcile_preserves_valid_and_null_repo_root_behaviors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _setup_applying_exec(sub: Path):
        ids = _seed_l3_fixture(sub)
        monkeypatch.setenv("COCKPIT_HARNESS_ENABLED", "1")
        monkeypatch.setattr("cockpit.api.l3_routes.os", SimpleNamespace(name="nt", environ=os.environ))
        monkeypatch.setenv("COCKPIT_PYTHON_EXE", str(sub / "python.exe"))
        monkeypatch.setenv("COCKPIT_SANDBOX_ROOT", str(sub / "sandbox"))
        app = create_app(ids["db_path"])
        repo = CockpitRepository(Database(ids["db_path"]))
        app.state.l3_executor = MissionExecutorService(repo, harness_runner=_fake_runner(sub))
        return ids, app, repo

    # 1. Raiz válida dentro de source_root com working tree limpa -> held
    ids1, app1, repo1 = _setup_applying_exec(tmp_path / "valid_clean")
    with _auth_client(app1) as c1:
        assert (
            c1.post(
                f"/api/envelopes/{ids1['env_val_id']}/authorize",
                json={"authorized_by": "lead", "authorization_ref": ids1["dec_ok_id"]},
            ).status_code
            == 200
        )
        exec_id1 = c1.post(
            f"/api/envelopes/{ids1['env_val_id']}/execute",
            json={"repo_root": ids1["repo_root"], "python_args": ["-c", "pass"]},
        ).json()["id"]
        c1.post(
            f"/api/executions/{exec_id1}/integrate",
            json={"action": "hold_for_review", "decided_by": "lead", "rationale": "Hold"},
        )
        with repo1.db.transaction() as conn:
            conn.execute(
                "UPDATE workspace_integrations SET status = 'applying' WHERE execution_id = ?",
                (exec_id1,),
            )
        r_clean = c1.post(
            f"/api/executions/{exec_id1}/integration/reconcile",
            json={"repo_root": ids1["repo_root"]},
        )
        assert r_clean.status_code == 200
        assert r_clean.json()["integration"]["status"] == "held"

    # 2. Raiz válida com HEAD divergente -> outcome_unknown
    ids2, app2, repo2 = _setup_applying_exec(tmp_path / "valid_diverged")
    with _auth_client(app2) as c2:
        c2.post(
            f"/api/envelopes/{ids2['env_val_id']}/authorize",
            json={"authorized_by": "lead", "authorization_ref": ids2["dec_ok_id"]},
        )
        exec_id2 = c2.post(
            f"/api/envelopes/{ids2['env_val_id']}/execute",
            json={"repo_root": ids2["repo_root"], "python_args": ["-c", "pass"]},
        ).json()["id"]
        c2.post(
            f"/api/executions/{exec_id2}/integrate",
            json={"action": "hold_for_review", "decided_by": "lead", "rationale": "Hold"},
        )
        (Path(ids2["repo_root"]) / "README.md").write_text("# Diverged\n", encoding="utf-8")
        subprocess.run(["git", "add", "README.md"], cwd=ids2["repo_root"], check=True, capture_output=True)
        subprocess.run(["git", "commit", "-m", "diverge"], cwd=ids2["repo_root"], check=True, capture_output=True)
        with repo2.db.transaction() as conn:
            conn.execute(
                "UPDATE workspace_integrations SET status = 'applying' WHERE execution_id = ?",
                (exec_id2,),
            )
        r_div = c2.post(
            f"/api/executions/{exec_id2}/integration/reconcile",
            json={"repo_root": ids2["repo_root"]},
        )
        assert r_div.status_code == 200
        assert r_div.json()["integration"]["status"] == "outcome_unknown"

    # 3. repo_root omitido (sem body) e repo_root=null -> outcome_unknown
    for idx, payload in enumerate((None, {"repo_root": None})):
        ids_n, app_n, repo_n = _setup_applying_exec(tmp_path / f"null_case_{idx}")
        with _auth_client(app_n) as c_n:
            c_n.post(
                f"/api/envelopes/{ids_n['env_val_id']}/authorize",
                json={"authorized_by": "lead", "authorization_ref": ids_n["dec_ok_id"]},
            )
            exec_id_n = c_n.post(
                f"/api/envelopes/{ids_n['env_val_id']}/execute",
                json={"repo_root": ids_n["repo_root"], "python_args": ["-c", "pass"]},
            ).json()["id"]
            c_n.post(
                f"/api/executions/{exec_id_n}/integrate",
                json={"action": "hold_for_review", "decided_by": "lead", "rationale": "Hold"},
            )
            with repo_n.db.transaction() as conn:
                conn.execute(
                    "UPDATE workspace_integrations SET status = 'applying' WHERE execution_id = ?",
                    (exec_id_n,),
                )
            r_null = (
                c_n.post(f"/api/executions/{exec_id_n}/integration/reconcile")
                if payload is None
                else c_n.post(f"/api/executions/{exec_id_n}/integration/reconcile", json=payload)
            )
            assert r_null.status_code == 200
            assert r_null.json()["integration"]["status"] == "outcome_unknown"


def test_l3_authorize_rejects_free_strings_and_integrate_blocks_post_dispatch_revocation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import cockpit.services.workspace_integration as wi_mod

    ids = _seed_l3_fixture(tmp_path / "mandate_http")
    monkeypatch.setenv("COCKPIT_HARNESS_ENABLED", "1")
    monkeypatch.setattr("cockpit.api.l3_routes.os", SimpleNamespace(name="nt", environ=os.environ))
    monkeypatch.setenv("COCKPIT_PYTHON_EXE", str(tmp_path / "python.exe"))
    monkeypatch.setenv("COCKPIT_SANDBOX_ROOT", str(tmp_path / "sandbox"))

    app = create_app(ids["db_path"])
    repo = CockpitRepository(Database(ids["db_path"]))
    app.state.l3_executor = MissionExecutorService(repo, harness_runner=_fake_runner(tmp_path))

    with _auth_client(app) as client:
        from cockpit.domain.enums import LifecycleState
        from cockpit.domain.models import Decision

        dec_in_review = repo.create_decision(
            Decision(
                project_id=ids["project_id"],
                statement="Em revisão",
                rationale="R",
                lifecycle_state=LifecycleState.IN_REVIEW,
            )
        )
        dec_superseded = repo.create_decision(
            Decision(
                project_id=ids["project_id"],
                statement="Substituída",
                rationale="R",
                lifecycle_state=LifecycleState.SUPERSEDED,
            )
        )

        # Strings livres / inexistentes / outro projeto -> 422
        for bad_ref in ("approved", "pol_1", "dec_missing", "ref_missing", ids["dec_other_id"]):
            res_bad = client.post(
                f"/api/envelopes/{ids['env_val_id']}/authorize",
                json={"authorized_by": "lead", "authorization_ref": bad_ref},
            )
            assert res_bad.status_code == 422

        # Decisão não aprovada, revogada ou substituída -> 409
        for conflict_ref in (dec_in_review.id, ids["dec_revoked_id"], dec_superseded.id):
            res_conflict = client.post(
                f"/api/envelopes/{ids['env_val_id']}/authorize",
                json={"authorized_by": "lead", "authorization_ref": conflict_ref},
            )
            assert res_conflict.status_code == 409

        # Autoriza e executa com decisão válida
        assert (
            client.post(
                f"/api/envelopes/{ids['env_val_id']}/authorize",
                json={"authorized_by": "lead", "authorization_ref": ids["dec_ok_id"]},
            ).status_code
            == 200
        )
        exec_id = client.post(
            f"/api/envelopes/{ids['env_val_id']}/execute",
            json={"repo_root": ids["repo_root"], "python_args": ["-c", "pass"]},
        ).json()["id"]

        # Revoga a decisão após o dispatch
        with repo.db.transaction() as conn:
            conn.execute(
                "UPDATE decisions SET lifecycle_state = 'revoked', revoked_at = '2026-12-21T00:00:00+00:00', revocation_rationale = 'Revogada' WHERE id = ?",
                (ids["dec_ok_id"],),
            )

        def _forbid_git(*args, **kwargs):
            raise AssertionError(f"_run_git não deveria ser chamado após revogação: {args}")

        monkeypatch.setattr(wi_mod, "_run_git", _forbid_git)

        # accept_and_apply bloqueado com 409 sem Git
        res_apply = client.post(
            f"/api/executions/{exec_id}/integrate",
            json={
                "action": "accept_and_apply",
                "decided_by": "lead",
                "rationale": "Tentar aplicar",
                "repo_root": ids["repo_root"],
            },
        )
        assert res_apply.status_code == 409

        # hold_for_review e reject_and_discard continuam 200
        assert (
            client.post(
                f"/api/executions/{exec_id}/integrate",
                json={
                    "action": "hold_for_review",
                    "decided_by": "lead",
                    "rationale": "Reter",
                },
            ).status_code
            == 200
        )
        assert (
            client.post(
                f"/api/executions/{exec_id}/integrate",
                json={
                    "action": "reject_and_discard",
                    "decided_by": "lead",
                    "rationale": "Descartar",
                },
            ).status_code
            == 200
        )


def test_l3_http_rejects_blank_authorization_ref_and_fails_closed_on_sqlite_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import sqlite3

    import cockpit.services.workspace_integration as wi_mod

    ids = _seed_l3_fixture(tmp_path / "mandate_http_gaps")
    monkeypatch.setenv("COCKPIT_HARNESS_ENABLED", "1")
    monkeypatch.setattr("cockpit.api.l3_routes.os", SimpleNamespace(name="nt", environ=os.environ))
    monkeypatch.setenv("COCKPIT_PYTHON_EXE", str(tmp_path / "python.exe"))
    monkeypatch.setenv("COCKPIT_SANDBOX_ROOT", str(tmp_path / "sandbox"))

    app = create_app(ids["db_path"])
    repo = CockpitRepository(Database(ids["db_path"]))
    app.state.l3_executor = MissionExecutorService(repo, harness_runner=_fake_runner(tmp_path))

    def _forbid_git(*args, **kwargs):
        raise AssertionError(f"_run_git não deveria ser chamado: {args}")

    monkeypatch.setattr(wi_mod, "_run_git", _forbid_git)

    client = TestClient(app, raise_server_exceptions=False)
    code = app.state.session_manager.initial_bootstrap_code
    assert code is not None
    assert client.get(f"/?bootstrap={code}", follow_redirects=False).status_code == 303

    # A. Entradas vazias / whitespace na fronteira HTTP -> 422 sem mutação
    for blank_ref in ("", "   "):
        res_blank = client.post(
            f"/api/envelopes/{ids['env_val_id']}/authorize",
            json={"authorized_by": "lead", "authorization_ref": blank_ref},
        )
        assert res_blank.status_code == 422
        env_after = repo.get_mission_envelope(ids["env_val_id"])
        assert env_after is not None
        assert env_after.status == MissionEnvelopeStatus.VALIDATED
        assert env_after.authorization_ref is None

    # B1. sqlite3.OperationalError na rota HTTP de autorização -> 500 fail-closed sem autorizar
    def _failing_get_decision(self, decision_id: str):
        raise sqlite3.OperationalError("simulated http auth sqlite error")

    with monkeypatch.context() as m:
        m.setattr(CockpitRepository, "get_decision", _failing_get_decision)
        res_auth_err = client.post(
            f"/api/envelopes/{ids['env_val_id']}/authorize",
            json={"authorized_by": "lead", "authorization_ref": ids["dec_ok_id"]},
        )
        assert res_auth_err.status_code == 500

    env_still_val = repo.get_mission_envelope(ids["env_val_id"])
    assert env_still_val is not None
    assert env_still_val.status == MissionEnvelopeStatus.VALIDATED
    assert env_still_val.authorization_ref is None

    # Autoriza e executa normalmente para testar falha SQLite na integração HTTP
    assert (
        client.post(
            f"/api/envelopes/{ids['env_val_id']}/authorize",
            json={"authorized_by": "lead", "authorization_ref": ids["dec_ok_id"]},
        ).status_code
        == 200
    )
    exec_res = client.post(
        f"/api/envelopes/{ids['env_val_id']}/execute",
        json={"repo_root": ids["repo_root"], "python_args": ["-c", "pass"]},
    )
    assert exec_res.status_code == 200
    exec_id = exec_res.json()["id"]

    # B2. sqlite3.OperationalError na rota HTTP de integração (accept_and_apply) -> 500 fail-closed, sem Git/patch
    with monkeypatch.context() as m:
        m.setattr(CockpitRepository, "get_decision", _failing_get_decision)
        res_int_err = client.post(
            f"/api/executions/{exec_id}/integrate",
            json={
                "action": "accept_and_apply",
                "decided_by": "lead",
                "rationale": "Tentar aplicar com falha SQLite",
                "repo_root": ids["repo_root"],
            },
        )
        assert res_int_err.status_code == 500

    assert (Path(ids["repo_root"]) / "src" / "app.py").read_text(encoding="utf-8") == "print('base')\n"
    st_res = client.get(f"/api/executions/{exec_id}/integration")
    assert st_res.status_code == 200
    assert st_res.json() == {"integration": None, "events": []}


def test_m6_http_execute_rejects_unauthorized_python_args_with_409(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """M6 (HTTP): POST /execute com python_args fora de allowed_commands retorna 409 sem acionar harness_runner."""
    ids = _seed_l3_fixture(tmp_path)
    monkeypatch.setenv("COCKPIT_HARNESS_ENABLED", "1")
    monkeypatch.setattr("cockpit.api.l3_routes.os", SimpleNamespace(name="nt", environ=os.environ))
    monkeypatch.setenv("COCKPIT_PYTHON_EXE", str(tmp_path / "python.exe"))
    monkeypatch.setenv("COCKPIT_SANDBOX_ROOT", str(tmp_path / "sandbox"))

    called = False

    def _forbidden_runner(*args, **kwargs):
        nonlocal called
        called = True
        raise AssertionError("harness_runner não deveria ser chamado para comando não autorizado")

    app = create_app(ids["db_path"])
    repo = CockpitRepository(Database(ids["db_path"]))
    app.state.l3_executor = MissionExecutorService(repo, harness_runner=_forbidden_runner)
    with _auth_client(app) as client:
        assert (
            client.post(
                f"/api/envelopes/{ids['env_val_id']}/authorize",
                json={"authorized_by": "lead", "authorization_ref": ids["dec_ok_id"]},
            ).status_code
            == 200
        )
        res = client.post(
            f"/api/envelopes/{ids['env_val_id']}/execute",
            json={"repo_root": ids["repo_root"], "python_args": ["-c", "print(1)"]},
        )
        assert res.status_code == 409
        assert "allowed_commands" in res.json()["detail"]
    assert called is False


def test_api_plan_validate_authorize_execute_end_to_end_with_governed_egress_policy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Fluxo normal da API (POST /plans -> /validate -> /authorize -> /execute) estabelece execution_policy_id='local_only'."""
    db_path = tmp_path / "e2e_l3.db"
    db = Database(db_path)
    repo = CockpitRepository(db)
    project = repo.create_project(Project(name="E2E L3", north_star="API governed egress"))
    stage = repo.create_stage(
        Stage(project_id=project.id, title="S1", objective="E2E", status=StageStatus.ACTIVE)
    )
    decision = repo.create_decision(
        Decision(
            project_id=project.id,
            stage_id=stage.id,
            statement="Aprovar E2E",
            rationale="Governança",
            author="lead",
            lifecycle_state=LifecycleState.APPROVED,
        )
    )
    repo_root = tmp_path / "repo"
    _init_git_repo(repo_root)
    repo.update_project_source_root(project.id, str(repo_root))

    monkeypatch.setenv("COCKPIT_HARNESS_ENABLED", "1")
    monkeypatch.setattr("cockpit.api.l3_routes.os", SimpleNamespace(name="nt", environ=os.environ))
    monkeypatch.setenv("COCKPIT_PYTHON_EXE", str(tmp_path / "python.exe"))
    monkeypatch.setenv("COCKPIT_SANDBOX_ROOT", str(tmp_path / "sandbox"))

    def _runner(config, python_args, *, working_subdir=None, pre_execution_hook=None, post_execution_hook=None):
        wd = tmp_path / "sb_e2e" / "cwd" / (working_subdir or "repo")
        if pre_execution_hook:
            pre_execution_hook(wd)
        (wd / "src" / "app.py").write_text("print('e2e')\n", encoding="utf-8")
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
            profile_name="cockpit.ac.e2e",
            work_root=tmp_path / "sb_e2e",
            cwd=wd,
        )
        if post_execution_hook:
            post_execution_hook(wd, res)
        return res

    app = create_app(str(db_path))
    app.state.l3_executor = MissionExecutorService(repo, harness_runner=_runner)
    with _auth_client(app) as client:
        plan_res = client.post(
            f"/api/projects/{project.id}/plans",
            json={
                "goal_id": "goal_e2e",
                "objective": "Planejar e executar via API",
                "base_ref": "HEAD",
                "max_missions_per_goal": 2,
                "decision_ids": [decision.id],
                "steps": [
                    {
                        "step_key": "step_1",
                        "objective": "Atualizar src/app.py",
                        "allowed_read_paths": ["."],
                        "allowed_write_paths": ["src"],
                        "allowed_commands": [
                            {"executable": "python.exe", "argv": ["-c", "pass"]}
                        ],
                        "acceptance_criteria": ["pass"],
                    }
                ],
            },
        )
        assert plan_res.status_code == 201
        env_id = plan_res.json()["steps"][0]["envelope_id"]

        created_env = repo.get_mission_envelope(env_id)
        assert created_env is not None
        assert created_env.execution_policy_id == "local_only"

        assert (
            client.post(
                f"/api/envelopes/{env_id}/validate",
                json={"actor": "validator"},
            ).status_code
            == 200
        )
        assert (
            client.post(
                f"/api/envelopes/{env_id}/authorize",
                json={"authorized_by": "lead", "authorization_ref": decision.id},
            ).status_code
            == 200
        )
        exec_res = client.post(
            f"/api/envelopes/{env_id}/execute",
            json={"repo_root": str(repo_root), "python_args": ["-c", "pass"]},
        )
        assert exec_res.status_code == 200
        assert exec_res.json()["final_status"] == MissionEnvelopeStatus.COMPLETED.value
