"""Testes unitários e de API para validação de ``set_project_source_root`` (PR3 CodeQL)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from cockpit.api.app import create_app
from cockpit.domain.enums import EvidenceSourceType, ServiceStatus
from cockpit.domain.models import Evidence, Project
from cockpit.ingestion.manifest_scanner import MAX_MANIFEST_BYTES, scan_project_manifests
from cockpit.ingestion.skill_resources import GitOriginError, _resolve_git_context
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


def test_downstream_consumers_block_replaced_root_and_internal_junction(tmp_path: Path) -> None:
    real_dir = tmp_path / "real_repo"
    sub_dir = real_dir / "pkg"
    sub_dir.mkdir(parents=True)
    real_manifest = sub_dir / "pyproject.toml"
    real_manifest.write_text('[project]\nname = "x"\nrequires-python = ">=3.11"\n', encoding="utf-8")

    alias_dir = real_dir / "alias_pkg"
    replaced_root = tmp_path / "replaced_root"

    created = False
    if os.name == "nt":
        try:
            import _winapi

            _winapi.CreateJunction(str(sub_dir.resolve()), str(alias_dir))
            _winapi.CreateJunction(str(real_dir.resolve()), str(replaced_root))
            created = True
        except OSError:
            created = False
    if not created:
        try:
            alias_dir.symlink_to(sub_dir, target_is_directory=True)
            replaced_root.symlink_to(real_dir, target_is_directory=True)
            created = True
        except OSError as exc:
            pytest.skip(f"Links/junctions indisponíveis neste ambiente: {exc}")

    # 1. scan_project_manifests bloqueia root substituída e pula alias_pkg interno
    report = scan_project_manifests("prj_1", real_dir)
    assert any("alias_pkg" in item for item in report.skipped_files)
    assert all("alias_pkg" not in c.relative_path for c in report.candidates)

    with pytest.raises(ValueError):
        scan_project_manifests("prj_1", replaced_root)

    # 2. _resolve_local_evidence_path bloqueia root substituída e locator com link interno
    gov, project_id = _make_gov_and_project(tmp_path)
    ev_replaced = Evidence(
        project_id=project_id,
        source_type=EvidenceSourceType.LOCAL_FILE,
        locator="pkg/pyproject.toml",
        source_root=str(replaced_root),
    )
    assert gov._resolve_local_evidence_path(ev_replaced) is None

    ev_internal_link = Evidence(
        project_id=project_id,
        source_type=EvidenceSourceType.LOCAL_FILE,
        locator="alias_pkg/pyproject.toml",
        source_root=str(real_dir),
    )
    assert gov._resolve_local_evidence_path(ev_internal_link) is None

    # 3. _resolve_git_context bloqueia source_root substituída por symlink/junction
    with pytest.raises(GitOriginError):
        _resolve_git_context(replaced_root, "HEAD")

    # 4. Registro inicial aceita ancestral com link do SO e persiste caminho físico,
    #    mas revalidação downstream bloqueia se o caminho salvo tiver ancestral linkado
    gov2, pid2 = _make_gov_and_project(tmp_path)
    nested_proj = real_dir / "nested"
    nested_proj.mkdir()
    reg_res = gov2.set_project_source_root(pid2, str(replaced_root / "nested"))
    assert reg_res.status == ServiceStatus.OK
    assert reg_res.data is not None
    assert reg_res.data.source_root == str(nested_proj.resolve())

    # Simula substituição de ancestral após o registro em Evidence/manifest_scanner
    ev_ancestor = Evidence(
        project_id=pid2,
        source_type=EvidenceSourceType.LOCAL_FILE,
        locator="pyproject.toml",
        source_root=str(replaced_root / "nested"),
    )
    assert gov2._resolve_local_evidence_path(ev_ancestor) is None
    with pytest.raises(ValueError):
        scan_project_manifests(pid2, replaced_root / "nested")


def test_scan_project_manifests_skips_oversized_manifest_without_aborting_scan(
    tmp_path: Path,
) -> None:
    root = tmp_path / "repo_limit"
    root.mkdir()
    (root / "pyproject.toml").write_text(
        '[project]\nname = "ok"\nrequires-python = ">=3.11"\n',
        encoding="utf-8",
    )
    oversized_pkg = '{"name": "big", "scripts": {"test": "' + ("x" * (MAX_MANIFEST_BYTES + 32)) + '"}}'
    (root / "package.json").write_text(oversized_pkg, encoding="utf-8")

    report = scan_project_manifests("prj_limit", root)
    assert len(report.candidates) >= 1
    assert any(c.relative_path == "pyproject.toml" for c in report.candidates)
    assert any("package.json" in item for item in report.skipped_files)
