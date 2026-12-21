"""Testes unitários e de API para validação de ``set_project_source_root`` (PR3 CodeQL)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from cockpit.api.app import create_app
from cockpit.domain.enums import ServiceStatus
from cockpit.domain.models import Project
from cockpit.repositories.database import Database
from cockpit.repositories.store import CockpitRepository
from cockpit.services.governance import GovernanceService
from session_test_helpers import authenticate_client_via_bootstrap


def _make_gov_and_project(tmp_path: Path) -> tuple[GovernanceService, str]:
    db = Database(tmp_path / "gov_sr.db")
    repo = CockpitRepository(db)
    gov = GovernanceService(repo)
    prj = repo.create_project(Project(name="Proj SR", north_star="North star"))
    return gov, prj.id


def test_set_project_source_root_accepts_valid_directory(tmp_path: Path) -> None:
    gov, project_id = _make_gov_and_project(tmp_path)
    workspace = tmp_path / "workspace"
    workspace.mkdir()

    res = gov.set_project_source_root(project_id, str(workspace))

    assert res.status == ServiceStatus.OK
    assert res.data is not None
    assert res.data.source_root == str(workspace.resolve())


def test_set_project_source_root_rejects_blank_and_missing_and_file(tmp_path: Path) -> None:
    gov, project_id = _make_gov_and_project(tmp_path)

    blank_res = gov.set_project_source_root(project_id, "   ")
    assert blank_res.status == ServiceStatus.INVALID_INPUT

    missing_res = gov.set_project_source_root(project_id, str(tmp_path / "does_not_exist"))
    assert missing_res.status == ServiceStatus.INVALID_INPUT
    assert "não encontrado" in missing_res.message.lower()

    file_path = tmp_path / "not_a_dir.txt"
    file_path.write_text("hello", encoding="utf-8")
    file_res = gov.set_project_source_root(project_id, str(file_path))
    assert file_res.status == ServiceStatus.INVALID_INPUT
    assert "não é um diretório" in file_res.message.lower()


def test_set_project_source_root_rejects_nul_byte_and_api_returns_422(tmp_path: Path) -> None:
    gov, project_id = _make_gov_and_project(tmp_path)

    res = gov.set_project_source_root(project_id, f"{tmp_path}\x00evil")
    assert res.status == ServiceStatus.INVALID_INPUT
    assert "nul" in res.message.lower()

    app = create_app(tmp_path / "api_sr.db", session_secret="sec", bootstrap_code="boot")
    with TestClient(app) as client:
        authenticate_client_via_bootstrap(client, app)
        prj_resp = client.post("/api/projects", json={"name": "P", "north_star": "N"})
        assert prj_resp.status_code == 200
        pid = prj_resp.json()["id"]

        patch_resp = client.patch(
            f"/api/projects/{pid}/source-root",
            json={"source_root": f"{tmp_path}\x00evil"},
        )
        assert patch_resp.status_code == 422


def test_set_project_source_root_rejects_symlink_when_supported(tmp_path: Path) -> None:
    gov, project_id = _make_gov_and_project(tmp_path)
    target = tmp_path / "real_target"
    target.mkdir()
    link = tmp_path / "symlink_dir"

    try:
        link.symlink_to(target, target_is_directory=True)
    except OSError as exc:
        pytest.skip(f"Criação de symlink indisponível neste ambiente: {exc}")

    res = gov.set_project_source_root(project_id, str(link))
    assert res.status == ServiceStatus.INVALID_INPUT
    assert "symlink" in res.message.lower()


def test_set_project_source_root_rejects_windows_junction_when_supported(tmp_path: Path) -> None:
    if os.name != "nt":
        pytest.skip("Teste específico para NTFS junction no Windows.")

    import _winapi

    gov, project_id = _make_gov_and_project(tmp_path)
    target = tmp_path / "real_target"
    target.mkdir()
    junction = tmp_path / "junction_dir"

    try:
        _winapi.CreateJunction(str(target.resolve()), str(junction))
    except OSError as exc:
        pytest.skip(f"Criação de junction NTFS indisponível neste ambiente: {exc}")

    res = gov.set_project_source_root(project_id, str(junction))
    assert res.status == ServiceStatus.INVALID_INPUT
    assert "reparse point" in res.message.lower() or "symlink" in res.message.lower()


def test_set_project_source_root_handles_permission_error_and_value_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gov, project_id = _make_gov_and_project(tmp_path)
    workspace = tmp_path / "ws_err"
    workspace.mkdir()

    def _raise_perm(self: Path, strict: bool = False) -> Path:
        raise PermissionError("access denied")

    monkeypatch.setattr(Path, "resolve", _raise_perm)
    perm_res = gov.set_project_source_root(project_id, str(workspace))
    assert perm_res.status == ServiceStatus.INVALID_INPUT
    assert "permissão" in perm_res.message.lower()

    def _raise_val(self: Path, strict: bool = False) -> Path:
        raise ValueError("bad path")

    monkeypatch.setattr(Path, "resolve", _raise_val)
    val_res = gov.set_project_source_root(project_id, str(workspace))
    assert val_res.status == ServiceStatus.INVALID_INPUT
    assert "inválido" in val_res.message.lower()
