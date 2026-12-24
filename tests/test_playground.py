"""Testes da Entrega 2: resolução centralizada de banco e CLI Playground (Modelo C)."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from cockpit.config import DEFAULT_DB_PATH, PLAYGROUND_DB_PATH, resolve_db_path
from cockpit.domain.enums import LifecycleState
from cockpit.domain.models import Project, Skill
from cockpit.repositories.database import Database
from cockpit.repositories.store import CockpitRepository
from cockpit.services.governance import GovernanceService
from session_test_helpers import authenticate_client_via_bootstrap

_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from scripts import playground  # noqa: E402


def _make_playground_env(tmp_path: Path) -> tuple[Path, Path]:
    official = tmp_path / "data" / "cockpit.db"
    pg = tmp_path / "data" / "cockpit-playground.db"
    return official, pg


# --- 1 a 4: Resolução centralizada e precedência ---


def test_resolve_db_path_defaults_to_official_without_env() -> None:
    assert resolve_db_path(env={}) == DEFAULT_DB_PATH
    assert resolve_db_path(env={"COCKPIT_ENV": ""}) == DEFAULT_DB_PATH


def test_resolve_db_path_playground_without_cockpit_db_path() -> None:
    assert resolve_db_path(env={"COCKPIT_ENV": "playground"}) == PLAYGROUND_DB_PATH


def test_resolve_db_path_rejects_unknown_cockpit_env() -> None:
    with pytest.raises(ValueError, match="COCKPIT_ENV"):
        resolve_db_path(env={"COCKPIT_ENV": "staging"})


def test_resolve_db_path_precedence_and_conflicts(tmp_path: Path) -> None:
    explicit = tmp_path / "explicit.db"
    other = tmp_path / "other.db"

    # db_path explícito vence COCKPIT_DB_PATH e COCKPIT_ENV
    assert (
        resolve_db_path(
            explicit,
            env={"COCKPIT_DB_PATH": str(other), "COCKPIT_ENV": "playground"},
        )
        == explicit
    )
    # COCKPIT_DB_PATH vence COCKPIT_ENV=playground (mesmo apontando para oficial ou outro)
    assert (
        resolve_db_path(
            env={"COCKPIT_DB_PATH": str(DEFAULT_DB_PATH), "COCKPIT_ENV": "playground"}
        )
        == DEFAULT_DB_PATH
    )
    assert (
        resolve_db_path(
            env={"COCKPIT_DB_PATH": str(other), "COCKPIT_ENV": "playground"}
        )
        == other
    )


def test_create_app_uses_playground_when_cockpit_env_is_playground(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from cockpit.api.app import create_app

    pg = tmp_path / "cockpit-playground.db"
    monkeypatch.setattr("cockpit.config.PLAYGROUND_DB_PATH", pg)
    monkeypatch.setenv("COCKPIT_ENV", "playground")
    monkeypatch.delenv("COCKPIT_DB_PATH", raising=False)

    client = TestClient(create_app())
    res = client.get("/api/health")
    assert res.status_code == 200
    assert "db_path" not in res.json()
    assert pg.exists()


# --- 5 a 7: Segurança do CLI (Política B) antes de instanciar Database ---


@pytest.mark.parametrize("command", ["seed", "reset"])
def test_cli_rejects_conflicting_cockpit_db_path_before_database_init(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], command: str
) -> None:
    official, pg = _make_playground_env(tmp_path)
    other = tmp_path / "other.db"

    for bad_target in (official, other):
        with (
            patch("scripts.playground.DEFAULT_DB_PATH", official),
            patch("scripts.playground.PLAYGROUND_DB_PATH", pg),
            patch("scripts.playground.Database") as mock_db,
        ):
            code = playground.main([command], env={"COCKPIT_DB_PATH": str(bad_target)})

        assert code != 0
        mock_db.assert_not_called()
        assert not official.exists()
        assert not other.exists()
        assert not pg.exists()
        err = capsys.readouterr().err
        assert err.strip()


@pytest.mark.parametrize("command", ["seed", "reset"])
def test_cli_rejects_explicit_non_playground_target_and_equivalent_official_paths(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], command: str
) -> None:
    official, pg = _make_playground_env(tmp_path)
    official.parent.mkdir(parents=True, exist_ok=True)
    official.touch()

    # Caminho relativo e variação de casing no Windows para o banco oficial
    rel_official = Path(os.path.relpath(official, Path.cwd()))
    upper_official = Path(str(official).upper())

    for bad in (tmp_path / "temp.db", official, rel_official, upper_official):
        with (
            patch("scripts.playground.DEFAULT_DB_PATH", official),
            patch("scripts.playground.PLAYGROUND_DB_PATH", pg),
            patch("scripts.playground.Database") as mock_db,
        ):
            code = playground.main([command, "--db-path", str(bad)], env={})

        assert code != 0
        mock_db.assert_not_called()
        assert capsys.readouterr().err.strip()


def test_cli_rejects_symlink_pointing_to_official_db(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    official, pg = _make_playground_env(tmp_path)
    official.parent.mkdir(parents=True, exist_ok=True)
    official.touch()

    link_path = tmp_path / "link-to-official.db"
    try:
        os.symlink(official, link_path)
    except OSError:
        pytest.skip("Criação de symlink requer privilégio no ambiente Windows atual.")

    official, pg = _make_playground_env(tmp_path)
    with (
        patch("scripts.playground.DEFAULT_DB_PATH", official),
        patch("scripts.playground.PLAYGROUND_DB_PATH", pg),
        patch("scripts.playground.Database") as mock_db,
    ):
        code = playground.main(["reset"], env={"COCKPIT_DB_PATH": str(link_path)})

    assert code != 0
    mock_db.assert_not_called()
    assert capsys.readouterr().err.strip()


@pytest.mark.parametrize("command", ["seed", "reset"])
def test_cli_rejects_symlink_or_reparse_point_on_playground_target(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], command: str
) -> None:
    official, pg = _make_playground_env(tmp_path)

    official, pg = _make_playground_env(tmp_path)
    with (
        patch("scripts.playground.DEFAULT_DB_PATH", official),
        patch("scripts.playground.PLAYGROUND_DB_PATH", pg),
        patch("scripts.playground._is_symlink_or_reparse", side_effect=lambda p: p == pg),
        patch("scripts.playground.Database") as mock_db,
    ):
        code = playground.main([command], env={})

    assert code != 0
    mock_db.assert_not_called()
    assert "symlink" in capsys.readouterr().err.lower()


def test_cli_accepts_cockpit_db_path_equivalent_to_playground(tmp_path: Path) -> None:
    official, pg = _make_playground_env(tmp_path)
    pg_variant = Path(str(pg).replace("cockpit-playground.db", "./cockpit-playground.db"))

    official, pg = _make_playground_env(tmp_path)
    with (
        patch("scripts.playground.DEFAULT_DB_PATH", official),
        patch("scripts.playground.PLAYGROUND_DB_PATH", pg),
    ):
        code = playground.main(["seed"], env={"COCKPIT_DB_PATH": str(pg_variant)})

    assert code == 0
    assert pg.exists()
    assert not official.exists()


# --- 8 a 11: Sentinela, Seed (Modelo C) e Preservação de Dados Manuais ---


def test_official_sentinel_remains_intact_after_seed_and_reset(tmp_path: Path) -> None:
    official, pg = _make_playground_env(tmp_path)
    official_db = Database(official)
    official_gov = GovernanceService(CockpitRepository(official_db))
    sentinel = official_gov.register_project(
        Project(id="prj_sentinel", name="Oficial Real", north_star="Preservar sempre")
    ).data
    assert sentinel is not None

    official, pg = _make_playground_env(tmp_path)
    with (
        patch("scripts.playground.DEFAULT_DB_PATH", official),
        patch("scripts.playground.PLAYGROUND_DB_PATH", pg),
    ):
        assert playground.main(["seed"], env={}) == 0
        assert playground.main(["reset"], env={}) == 0

    reloaded = CockpitRepository(Database(official)).list_projects()
    assert [p.id for p in reloaded] == ["prj_sentinel"]
    assert reloaded[0].name == "Oficial Real"


def test_seed_is_idempotent_and_preserves_post_seed_manual_data(tmp_path: Path) -> None:
    official, pg = _make_playground_env(tmp_path)

    # Skill global pré-existente não deve bloquear a seed
    db = Database(pg)
    repo = CockpitRepository(db)
    repo.create_skill(
        Skill(
            name="global-unused-skill",
            description="Skill global",
            body_markdown="# Skill",
            repo_url="https://example.com/repo",
            skill_path="skills/global/SKILL.md",
            commit_sha="a" * 40,
            license="MIT",
            content_hash="sha256:" + "0" * 64,
        )
    )

    official, pg = _make_playground_env(tmp_path)
    with (
        patch("scripts.playground.DEFAULT_DB_PATH", official),
        patch("scripts.playground.PLAYGROUND_DB_PATH", pg),
    ):
        assert playground.main(["seed"], env={}) == 0

        # Usuário cria projeto manual após a seed
        gov = GovernanceService(repo)
        gov.register_project(
            Project(id="prj_manual", name="Manual", north_star="Projeto do usuário")
        )

        # Reexecução da seed reconhece cenário e preserva projeto manual sem duplicar
        assert playground.main(["seed"], env={}) == 0

    projects = repo.list_projects()
    assert len(projects) == 2
    assert {p.id for p in projects} == {playground.SEED_PROJECT_ID, "prj_manual"}
    assert len(repo.list_stages(playground.SEED_PROJECT_ID)) == 1
    assert len(repo.list_context_items(playground.SEED_PROJECT_ID)) == 3
    assert len(repo.list_decisions(playground.SEED_PROJECT_ID)) == 1
    assert len(repo.list_relations(playground.SEED_PROJECT_ID)) == 1


def test_seed_refuses_preexisting_project_partial_or_divergent_state(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    official, pg = _make_playground_env(tmp_path)

    # Caso 1: projeto pré-existente antes da primeira seed
    gov = GovernanceService(CockpitRepository(Database(pg)))
    gov.register_project(Project(id="prj_user", name="Prévio", north_star="Não apagar"))
    official, pg = _make_playground_env(tmp_path)
    with (
        patch("scripts.playground.DEFAULT_DB_PATH", official),
        patch("scripts.playground.PLAYGROUND_DB_PATH", pg),
    ):
        assert playground.main(["seed"], env={}) != 0
    assert capsys.readouterr().err.strip()

    # Caso 2: alteração manual em registro reservado da seed gera conflito sem sobrescrever
    pg.unlink()
    official, pg = _make_playground_env(tmp_path)
    with (
        patch("scripts.playground.DEFAULT_DB_PATH", official),
        patch("scripts.playground.PLAYGROUND_DB_PATH", pg),
    ):
        assert playground.main(["seed"], env={}) == 0
        gov2 = GovernanceService(CockpitRepository(Database(pg)))
        gov2.update_context_item_state(
            playground.SEED_FACT_ID, lifecycle_state=LifecycleState.REVOKED
        )
        code = playground.main(["seed"], env={})

    assert code != 0
    assert capsys.readouterr().err.strip()
    fact = CockpitRepository(Database(pg)).get_context_item(playground.SEED_FACT_ID)
    assert fact is not None
    assert fact.lifecycle_state == LifecycleState.REVOKED

    # Caso 3: cenário parcial (apenas projeto da seed sem etapa/itens)
    pg.unlink()
    gov3 = GovernanceService(CockpitRepository(Database(pg)))
    gov3.register_project(
        Project(
            id=playground.SEED_PROJECT_ID,
            name="Parcial",
            north_star="Incompleto",
        )
    )
    official, pg = _make_playground_env(tmp_path)
    with (
        patch("scripts.playground.DEFAULT_DB_PATH", official),
        patch("scripts.playground.PLAYGROUND_DB_PATH", pg),
    ):
        code_partial = playground.main(["seed"], env={})
    assert code_partial != 0
    assert capsys.readouterr().err.strip()

    # Caso 4: alteração em campo secundário (description do projeto) também é detectada
    pg.unlink()
    official, pg = _make_playground_env(tmp_path)
    with (
        patch("scripts.playground.DEFAULT_DB_PATH", official),
        patch("scripts.playground.PLAYGROUND_DB_PATH", pg),
    ):
        assert playground.main(["seed"], env={}) == 0
        with Database(pg).transaction() as conn:
            conn.execute(
                "UPDATE projects SET description = ? WHERE id = ?",
                ("Alterado manualmente", playground.SEED_PROJECT_ID),
            )
        code_desc = playground.main(["seed"], env={})
    assert code_desc != 0
    assert playground.SEED_PROJECT_ID in capsys.readouterr().err


# --- 12 e 13: Reset, WAL/SHM e Falha Parcial ---


def test_reset_removes_db_wal_shm_and_recreates_schema_v10(tmp_path: Path) -> None:
    official, pg = _make_playground_env(tmp_path)
    with (
        patch("scripts.playground.DEFAULT_DB_PATH", official),
        patch("scripts.playground.PLAYGROUND_DB_PATH", pg),
    ):
        assert playground.main(["seed"], env={}) == 0
        wal = Path(f"{pg}-wal")
        shm = Path(f"{pg}-shm")
        wal.write_text("stale-wal", encoding="utf-8")
        shm.write_text("stale-shm", encoding="utf-8")

        assert playground.main(["reset"], env={}) == 0

    assert pg.exists()
    assert not wal.exists()
    assert not shm.exists()
    db = Database(pg)
    with db.transaction() as conn:
        ver = conn.execute("PRAGMA user_version;").fetchone()[0]
    assert ver == 23
    assert CockpitRepository(db).list_projects() == []


def test_reset_aborts_on_partial_removal_failure_without_recreating_db(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    official, pg = _make_playground_env(tmp_path)
    Database(pg)
    wal = Path(f"{pg}-wal")
    wal.write_text("locked", encoding="utf-8")

    orig_unlink = Path.unlink

    def fail_on_db(self: Path, missing_ok: bool = False) -> None:
        if self == pg:
            raise PermissionError("Arquivo em uso pelo servidor.")
        orig_unlink(self, missing_ok=missing_ok)

    official, pg = _make_playground_env(tmp_path)
    with (
        patch("scripts.playground.DEFAULT_DB_PATH", official),
        patch("scripts.playground.PLAYGROUND_DB_PATH", pg),
        patch("scripts.playground.Database") as mock_db,
        patch.object(Path, "unlink", fail_on_db),
    ):
        code = playground.main(["reset"], env={})

    assert code != 0
    mock_db.assert_not_called()
    err = capsys.readouterr().err
    assert str(pg) in err


# --- 14: Importação sem efeito colateral ---


def test_importing_config_and_playground_does_not_create_official_db(tmp_path: Path) -> None:
    repo_root = Path(__file__).resolve().parents[1]
    env = {
        **os.environ,
        "PYTHONPATH": f"{repo_root / 'src'}{os.pathsep}{repo_root}",
        "COCKPIT_DB_PATH": str(tmp_path / "should_not_exist.db"),
    }
    proc = subprocess.run(
        [sys.executable, "-c", "import cockpit.config; import scripts.playground"],
        cwd=str(repo_root),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert not (tmp_path / "should_not_exist.db").exists()


# --- 15: Testes integrados da API com o cenário da seed ---


def test_api_endpoints_work_with_seeded_playground_scenario(tmp_path: Path) -> None:
    from cockpit.api.app import create_app
    official, pg = _make_playground_env(tmp_path)
    with (
        patch("scripts.playground.DEFAULT_DB_PATH", official),
        patch("scripts.playground.PLAYGROUND_DB_PATH", pg),
    ):
        assert playground.main(["seed"], env={}) == 0

    app = create_app(pg)
    client = authenticate_client_via_bootstrap(TestClient(app), app)

    projects_res = client.get("/api/projects")
    assert projects_res.status_code == 200
    projects = projects_res.json()
    assert len(projects) == 1
    assert projects[0]["id"] == playground.SEED_PROJECT_ID

    graph_res = client.get(f"/api/stages/{playground.SEED_STAGE_ID}/graph")
    assert graph_res.status_code == 200
    graph_data = graph_res.json()
    assert graph_data["status"] == "ok"
    assert any(edge["relationType"] == "depends_on" for edge in graph_data["edges"])

    compile_res = client.post(
        f"/api/stages/{playground.SEED_STAGE_ID}/compile",
        json={"budget_limit": 1200},
    )
    assert compile_res.status_code == 200
    compiled = compile_res.json()
    for route_key in ("focus", "coverage"):
        assert compiled[route_key]["status"] == "ok"
        assert compiled[route_key]["can_approve"] is True
        assert compiled[route_key]["blocking_reasons"] == []
