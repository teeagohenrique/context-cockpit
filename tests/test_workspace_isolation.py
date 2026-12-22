"""Testes unitários puros para Workspace Git Isolado e Enforcement (Entrega 3A)."""

from __future__ import annotations

import io
import os
import subprocess
import tarfile
from pathlib import Path

import pytest

from cockpit.domain.enums import MissionEnvelopeStatus
from cockpit.domain.models import MissionEnvelope
from cockpit.services.egress_governance import EgressMode, EgressPolicy
from cockpit.services.workspace_isolation import (
    ScopeEnforcementError,
    WorkspaceContainmentViolation,
    WorkspaceManifest,
    WorkspaceMaterializationError,
    enforce_envelope_scope,
    inspect_workspace_changes,
    is_within_path,
    materialize_isolated_workspace,
    verify_workspace_bytes_integrity,
)


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    return proc.stdout.strip()


def _init_sample_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "ref_repo"
    repo.mkdir()
    _git(repo, "init")
    _git(repo, "config", "user.email", "test@cockpit.local")
    _git(repo, "config", "user.name", "Cockpit Test")

    (repo / "src" / "pkg").mkdir(parents=True)
    (repo / "src" / "pkg" / "mod.py").write_text("def hello():\n    return 'v1'\n", encoding="utf-8")
    (repo / "src" / "pkg" / "old.py").write_text("x = 1\n", encoding="utf-8")
    (repo / "README.txt").write_text("readme\n", encoding="utf-8")

    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "initial")
    return repo


def _authorized_envelope(
    *,
    allowed_read_paths: list[str] | None = None,
    allowed_write_paths: list[str] | None = None,
    forbidden_paths: list[str] | None = None,
    status: MissionEnvelopeStatus = MissionEnvelopeStatus.AUTHORIZED,
) -> MissionEnvelope:
    env = MissionEnvelope(
        goal_id="g1",
        project_id="prj_1",
        base_ref="HEAD",
        objective="Editar módulo",
        allowed_read_paths=(
            allowed_read_paths if allowed_read_paths is not None else ["."]
        ),
        allowed_write_paths=(
            allowed_write_paths if allowed_write_paths is not None else ["src/pkg"]
        ),
        forbidden_paths=forbidden_paths if forbidden_paths is not None else [],
        acceptance_criteria=["ok"],
        status=status,
        authorized_by="human:thms" if status != MissionEnvelopeStatus.DRAFT else None,
        authorized_at="2026-12-16T00:00:00+00:00"
        if status != MissionEnvelopeStatus.DRAFT
        else None,
        authorization_ref="dec_1" if status != MissionEnvelopeStatus.DRAFT else None,
    )
    return env.model_copy(update={"envelope_hash": env.compute_envelope_hash()})


def test_materialize_creates_clean_snapshot_without_git_and_verifies_manifest(
    tmp_path: Path,
) -> None:
    repo = _init_sample_repo(tmp_path)
    ws = tmp_path / "ws_1"
    env = _authorized_envelope()

    manifest = materialize_isolated_workspace(repo, "HEAD", ws, envelope=env)
    assert ws.is_dir()
    assert not (ws / ".git").exists()
    assert set(manifest.files.keys()) == {"README.txt", "src/pkg/mod.py", "src/pkg/old.py"}
    assert len(manifest.base_commit_sha) == 40
    assert manifest.manifest_hash.startswith("sha256:")

    # Rejeita destino já existente e base_ref perigoso/inexistente
    with pytest.raises(WorkspaceMaterializationError):
        materialize_isolated_workspace(repo, "HEAD", ws)
    with pytest.raises(WorkspaceMaterializationError):
        materialize_isolated_workspace(repo, "--upload-pack=evil", tmp_path / "ws_bad_flag")
    with pytest.raises(WorkspaceMaterializationError):
        materialize_isolated_workspace(repo, "HEAD\x00", tmp_path / "ws_bad_nul")
    with pytest.raises(WorkspaceMaterializationError):
        materialize_isolated_workspace(repo, "nonexistent_ref_xyz", tmp_path / "ws_missing")


def test_materialize_rejects_tar_symlink_traversal_and_case_collision(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _init_sample_repo(tmp_path)

    def _build_tar(members: list[tuple[tarfile.TarInfo, bytes]]) -> bytes:
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:") as tf:
            for info, data in members:
                tf.addfile(info, io.BytesIO(data) if info.isreg() else None)
        return buf.getvalue()

    # 1. Symlink no tar
    sym = tarfile.TarInfo("src/link")
    sym.type = tarfile.SYMTYPE
    sym.linkname = "../secret"
    monkeypatch.setattr(
        "cockpit.services.workspace_isolation._run_git_cmd",
        lambda _r, args, **_kw: b"a" * 40 if args[0] == "rev-parse" else _build_tar([(sym, b"")]),
    )
    with pytest.raises(WorkspaceMaterializationError):
        materialize_isolated_workspace(repo, "HEAD", tmp_path / "ws_sym")

    # 2. Colisão case-insensitive (NTFS)
    f1 = tarfile.TarInfo("src/File.py")
    f1.size = 1
    f2 = tarfile.TarInfo("src/file.py")
    f2.size = 1
    monkeypatch.setattr(
        "cockpit.services.workspace_isolation._run_git_cmd",
        lambda _r, args, **_kw: (
            b"a" * 40 if args[0] == "rev-parse" else _build_tar([(f1, b"1"), (f2, b"2")])
        ),
    )
    with pytest.raises(WorkspaceMaterializationError):
        materialize_isolated_workspace(repo, "HEAD", tmp_path / "ws_case")


def test_inspect_collects_created_modified_deleted_binary_and_truncation(
    tmp_path: Path,
) -> None:
    repo = _init_sample_repo(tmp_path)
    ws = tmp_path / "ws_diff"
    manifest = materialize_isolated_workspace(repo, "HEAD", ws)

    # Criar, modificar, remover e adicionar binário
    (ws / "src" / "pkg" / "new.py").write_text("y = 2\n", encoding="utf-8")
    (ws / "src" / "pkg" / "mod.py").write_text("def hello():\n    return 'v2'\n", encoding="utf-8")
    (ws / "src" / "pkg" / "old.py").unlink()
    (ws / "src" / "pkg" / "blob.bin").write_bytes(b"\x00\x01\x02\xff")

    diff_res = inspect_workspace_changes(manifest)
    assert diff_res.created_files == ("src/pkg/blob.bin", "src/pkg/new.py")
    assert diff_res.modified_files == ("src/pkg/mod.py",)
    assert diff_res.deleted_files == ("src/pkg/old.py",)
    assert "return 'v2'" in diff_res.unified_diff
    assert "Binary files /dev/null and b/src/pkg/blob.bin differ" in diff_res.unified_diff
    assert diff_res.diff_truncated is False
    assert diff_res.result_state_hash.startswith("sha256:")

    # Truncamento por max_diff_bytes
    trunc_res = inspect_workspace_changes(manifest, max_diff_bytes=32)
    assert trunc_res.diff_truncated is True
    assert len(trunc_res.unified_diff.encode("utf-8")) <= 32


def test_inspect_rejects_post_exec_reparse_link_and_dot_git_creation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _init_sample_repo(tmp_path)
    ws_junc = tmp_path / "ws_junc"
    manifest_junc = materialize_isolated_workspace(repo, "HEAD", ws_junc)

    evil_dir = ws_junc / "src" / "evil_junction"
    evil_dir.mkdir()
    real_islink = os.path.islink
    monkeypatch.setattr(
        os.path,
        "islink",
        lambda p: True if Path(p) == evil_dir else real_islink(p),
    )
    with pytest.raises(WorkspaceContainmentViolation):
        inspect_workspace_changes(manifest_junc)
    monkeypatch.undo()

    # Simula reparse point no Windows (FILE_ATTRIBUTE_REPARSE_POINT = 0x0400)
    if os.name == "nt":
        import ctypes

        real_windll = ctypes.WinDLL
        real_k32 = real_windll("kernel32", use_last_error=True)

        class _FakeKernel32:
            @staticmethod
            def GetFileAttributesW(path: str) -> int:
                return 0x0400 if Path(path) == evil_dir else real_k32.GetFileAttributesW(path)

            def __getattr__(self, name: str):
                return getattr(real_k32, name)

        monkeypatch.setattr(
            ctypes,
            "WinDLL",
            lambda name, **kw: _FakeKernel32() if name == "kernel32" else real_windll(name, **kw),
        )
        with pytest.raises(WorkspaceContainmentViolation, match="Reparse point/junction"):
            inspect_workspace_changes(manifest_junc)
        monkeypatch.undo()

    ws_git = tmp_path / "ws_git"
    manifest_git = materialize_isolated_workspace(repo, "HEAD", ws_git)
    (ws_git / ".git").mkdir()
    with pytest.raises(WorkspaceContainmentViolation):
        inspect_workspace_changes(manifest_git)


def test_enforce_scope_unidirectional_forbidden_secrets_and_discard(tmp_path: Path) -> None:
    repo = _init_sample_repo(tmp_path)

    # 1. Alteração válida dentro de allowed_write_paths
    ws_ok = tmp_path / "ws_ok"
    m_ok = materialize_isolated_workspace(repo, "HEAD", ws_ok)
    (ws_ok / "src" / "pkg" / "mod.py").write_text("def hello():\n    return 'v2'\n", encoding="utf-8")
    diff_ok = inspect_workspace_changes(m_ok)

    env_ok = _authorized_envelope(allowed_write_paths=["src/pkg"])
    res_ok = enforce_envelope_scope(env_ok, diff_ok)
    assert res_ok.allowed is True
    assert res_ok.patch_discarded is False
    assert "return 'v2'" in res_ok.unified_diff

    # 2. Unidirecionalidade: allowed=['src/pkg/mod.py'] não autoriza 'src/pkg/other.py'
    assert is_within_path("SRC/PKG/mod.py", "src/pkg") is True
    assert is_within_path("src/pkg", "src/pkg/mod.py") is False

    ws_out = tmp_path / "ws_out"
    m_out = materialize_isolated_workspace(repo, "HEAD", ws_out)
    (ws_out / "src" / "pkg" / "mod.py").write_text("ok = 1\n", encoding="utf-8")
    (ws_out / "src" / "pkg" / "other.py").write_text("rogue = 1\n", encoding="utf-8")
    diff_out = inspect_workspace_changes(m_out)

    env_strict = _authorized_envelope(allowed_write_paths=["src/pkg/mod.py"])
    res_out = enforce_envelope_scope(env_strict, diff_out)
    assert res_out.allowed is False
    assert res_out.patch_discarded is True
    assert res_out.unified_diff == ""
    assert any(v.rel_path == "src/pkg/other.py" for v in res_out.violations)

    # 3. forbidden_paths descarta patch
    env_forbid = _authorized_envelope(
        allowed_write_paths=["src"],
        forbidden_paths=["src/pkg"],
    )
    res_forbid = enforce_envelope_scope(env_forbid, diff_ok)
    assert res_forbid.allowed is False
    assert res_forbid.patch_discarded is True
    assert res_forbid.unified_diff == ""

    # 4. Segredo detectado descarta patch mesmo dentro de allowed_write_paths
    ws_sec = tmp_path / "ws_sec"
    m_sec = materialize_isolated_workspace(repo, "HEAD", ws_sec)
    (ws_sec / "src" / "pkg" / "mod.py").write_text(
        "TOKEN = 'ghp_123456789012345678901234567890123456'\n",
        encoding="utf-8",
    )
    diff_sec = inspect_workspace_changes(m_sec)
    res_sec = enforce_envelope_scope(env_ok, diff_sec)
    assert res_sec.allowed is False
    assert res_sec.patch_discarded is True
    assert res_sec.unified_diff == ""
    assert len(res_sec.secret_findings) == 1

    # 5. Envelope DRAFT ou adulterado é rejeitado
    env_draft = _authorized_envelope(status=MissionEnvelopeStatus.DRAFT)
    with pytest.raises(ScopeEnforcementError):
        enforce_envelope_scope(env_draft, diff_ok)

    env_tampered = env_ok.model_copy(update={"objective": "Tampered"})
    with pytest.raises(ScopeEnforcementError):
        enforce_envelope_scope(env_tampered, diff_ok)


def test_manifest_integrity_cross_mission_and_truncated_diff_rejected(tmp_path: Path) -> None:
    repo = _init_sample_repo(tmp_path)
    env_a = _authorized_envelope(allowed_write_paths=["src/pkg"])
    env_b = _authorized_envelope(allowed_write_paths=["src/pkg"])

    ws = tmp_path / "ws_bound"
    manifest = materialize_isolated_workspace(repo, "HEAD", ws, envelope=env_a)
    assert manifest.envelope_id == env_a.id
    assert manifest.mission_id == env_a.mission_id
    assert manifest.project_id == env_a.project_id

    # 1. Manifesto adulterado falha na inspeção
    bad_manifest = WorkspaceManifest(
        repo_root=manifest.repo_root,
        base_commit_sha="0" * 40,
        workspace_dir=manifest.workspace_dir,
        files=manifest.files,
        manifest_hash=manifest.manifest_hash,
        project_id=manifest.project_id,
        mission_id=manifest.mission_id,
        envelope_id=manifest.envelope_id,
    )
    with pytest.raises(WorkspaceMaterializationError):
        inspect_workspace_changes(bad_manifest)

    # 2. Diff de outro envelope/missão é rejeitado no enforcement
    (ws / "src" / "pkg" / "mod.py").write_text("def hello():\n    return 'v2'\n", encoding="utf-8")
    diff_a = inspect_workspace_changes(manifest)
    with pytest.raises(ScopeEnforcementError):
        enforce_envelope_scope(env_b, diff_a)

    # 3. Diff truncado é rejeitado fail-closed e descartado
    diff_trunc = inspect_workspace_changes(manifest, max_diff_bytes=20)
    assert diff_trunc.diff_truncated is True
    res_trunc = enforce_envelope_scope(env_a, diff_trunc)
    assert res_trunc.allowed is False
    assert res_trunc.patch_discarded is True
    assert res_trunc.diff_truncated is True
    assert res_trunc.unified_diff == ""


def test_materialize_physically_excludes_forbidden_and_cloud_restricted_paths(
    tmp_path: Path,
) -> None:
    repo = _init_sample_repo(tmp_path)
    (repo / "docs").mkdir()
    (repo / "docs" / "internal.md").write_text("interno\n", encoding="utf-8")
    (repo / "secrets.env").write_text("KEY=val\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-m", "add sensitive"], check=True)

    env = _authorized_envelope(
        allowed_write_paths=["src/pkg"],
        forbidden_paths=["secrets.env"],
    )

    # LOCAL_ONLY: exclui forbidden_paths fisicamente, mantém restricted_paths
    ws_local = tmp_path / "ws_local"
    policy_local = EgressPolicy(
        mode=EgressMode.LOCAL_ONLY,
        restricted_paths=("docs/internal.md",),
    )
    m_local = materialize_isolated_workspace(
        repo, "HEAD", ws_local, envelope=env, egress_policy=policy_local
    )
    assert not (ws_local / "secrets.env").exists()
    assert (ws_local / "docs" / "internal.md").exists()
    assert "secrets.env" in m_local.excluded_paths
    assert "docs/internal.md" not in m_local.excluded_paths

    # CLOUD_ALLOWLISTED: exclui forbidden_paths E restricted_paths fisicamente
    ws_cloud = tmp_path / "ws_cloud"
    policy_cloud = EgressPolicy(
        mode=EgressMode.CLOUD_ALLOWLISTED,
        allowed_providers=("anthropic",),
        allowed_models=("claude-sonnet-4-5",),
        allowed_endpoints=("https://api.anthropic.com/v1/messages",),
        restricted_paths=("docs/internal.md",),
    )
    m_cloud = materialize_isolated_workspace(
        repo, "HEAD", ws_cloud, envelope=env, egress_policy=policy_cloud
    )
    assert not (ws_cloud / "secrets.env").exists()
    assert not (ws_cloud / "docs" / "internal.md").exists()
    assert set(m_cloud.excluded_paths) == {"docs/internal.md", "secrets.env"}
    assert verify_workspace_bytes_integrity(m_cloud) is True


def test_materialize_fails_closed_and_cleans_up_on_secret_or_scanner_error(
    tmp_path: Path,
) -> None:
    repo = _init_sample_repo(tmp_path)
    fake_secret = "sk-" + ("Z9y8X7w6V5" * 3)
    (repo / "src" / "pkg" / "leaked.py").write_text(
        f"API_KEY = '{fake_secret}'\n", encoding="utf-8"
    )
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-m", "add secret"], check=True)

    ws = tmp_path / "ws_secret"
    with pytest.raises(WorkspaceMaterializationError, match="Segredo detectado") as exc_info:
        materialize_isolated_workspace(repo, "HEAD", ws, inspect_secrets=True)
    assert fake_secret not in str(exc_info.value)
    assert not ws.exists()

    def broken_scanner(_val: object, _field: str) -> list[object]:
        raise RuntimeError("scanner crashed")

    ws_err = tmp_path / "ws_err"
    with pytest.raises(WorkspaceMaterializationError, match="Falha na inspeção de segredos"):
        materialize_isolated_workspace(
            repo, "HEAD", ws_err, inspect_secrets=True, secret_scanner=broken_scanner
        )
    assert not ws_err.exists()


def test_verify_workspace_bytes_integrity_detects_tampering_and_extra_files(
    tmp_path: Path,
) -> None:
    repo = _init_sample_repo(tmp_path)
    ws = tmp_path / "ws_bytes"
    manifest = materialize_isolated_workspace(repo, "HEAD", ws)
    assert verify_workspace_bytes_integrity(manifest) is True
    mod_file = ws / "src" / "pkg" / "mod.py"
    orig_bytes = mod_file.read_bytes()

    # 1. Mutação de 1 byte no arquivo materializado -> detectada
    mod_file.write_text("def hello():\n    return 'tampered'\n", encoding="utf-8")
    assert verify_workspace_bytes_integrity(manifest) is False

    # 2. Restaura e adiciona arquivo extra não previsto no manifesto -> detectado
    mod_file.write_bytes(orig_bytes)
    assert verify_workspace_bytes_integrity(manifest) is True
    (ws / "extra.txt").write_text("injected", encoding="utf-8")
    assert verify_workspace_bytes_integrity(manifest) is False


def test_materialize_excludes_nested_forbidden_dir_and_updates_manifest_hash(
    tmp_path: Path,
) -> None:
    repo = _init_sample_repo(tmp_path)
    (repo / "vault" / "nested" / "deep").mkdir(parents=True)
    (repo / "vault" / "nested" / "deep" / "key.txt").write_text("secret\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-m", "add nested vault"], check=True)

    env_with_vault = _authorized_envelope(
        allowed_write_paths=["src/pkg"],
        forbidden_paths=["vault"],
    )
    ws1 = tmp_path / "ws_nested"
    m1 = materialize_isolated_workspace(repo, "HEAD", ws1, envelope=env_with_vault)
    assert not (ws1 / "vault").exists()
    assert "vault/nested/deep/key.txt" in m1.excluded_paths

    # Alterar excluded_paths modifica manifest_hash e invalida verify_workspace_bytes_integrity
    tampered_excluded = WorkspaceManifest(
        repo_root=m1.repo_root,
        base_commit_sha=m1.base_commit_sha,
        workspace_dir=m1.workspace_dir,
        files=m1.files,
        manifest_hash=m1.manifest_hash,
        project_id=m1.project_id,
        mission_id=m1.mission_id,
        envelope_id=m1.envelope_id,
        excluded_paths=(),
    )
    assert verify_workspace_bytes_integrity(tampered_excluded) is False


def test_materialize_binary_and_utf16_files_fail_closed(tmp_path: Path) -> None:
    # 1. Binário sob inspect_secrets=True bloqueia fail-closed e limpa o workspace
    bin_base = tmp_path / "bin_repo"
    bin_base.mkdir()
    repo_bin = _init_sample_repo(bin_base)
    (repo_bin / "blob.bin").write_bytes(b"\x00\x01\x02\xff\xfe")
    subprocess.run(["git", "-C", str(repo_bin), "add", "."], check=True)
    subprocess.run(["git", "-C", str(repo_bin), "commit", "-m", "add binary"], check=True)

    ws_bin = tmp_path / "ws_bin"
    with pytest.raises(WorkspaceMaterializationError, match="Conteúdo binário"):
        materialize_isolated_workspace(repo_bin, "HEAD", ws_bin, inspect_secrets=True)
    assert not ws_bin.exists()

    # 2. UTF-16 com segredo é decodificado e bloqueado (não mascarado por replace)
    u16_base = tmp_path / "u16_repo"
    u16_base.mkdir()
    repo_u16 = _init_sample_repo(u16_base)
    fake_secret = "sk-" + ("M1n2O3p4Q5" * 3)
    (repo_u16 / "cfg.txt").write_bytes(f"TOKEN={fake_secret}\n".encode("utf-16"))
    subprocess.run(["git", "-C", str(repo_u16), "add", "."], check=True)
    subprocess.run(["git", "-C", str(repo_u16), "commit", "-m", "add utf16 secret"], check=True)

    ws_u16 = tmp_path / "ws_u16"
    with pytest.raises(WorkspaceMaterializationError, match="Segredo detectado") as exc_info:
        materialize_isolated_workspace(repo_u16, "HEAD", ws_u16, inspect_secrets=True)
    assert fake_secret not in str(exc_info.value)
    assert not ws_u16.exists()

    # 3. UTF-16 limpo é inspecionado e permitido
    u16_ok_base = tmp_path / "u16_ok_repo"
    u16_ok_base.mkdir()
    repo_u16_ok = _init_sample_repo(u16_ok_base)
    (repo_u16_ok / "notes.txt").write_bytes("documentação limpa\n".encode("utf-16"))
    subprocess.run(["git", "-C", str(repo_u16_ok), "add", "."], check=True)
    subprocess.run(["git", "-C", str(repo_u16_ok), "commit", "-m", "add clean utf16"], check=True)

    ws_u16_ok = tmp_path / "ws_u16_ok"
    m_ok = materialize_isolated_workspace(repo_u16_ok, "HEAD", ws_u16_ok, inspect_secrets=True)
    assert verify_workspace_bytes_integrity(m_ok) is True


def test_verify_workspace_bytes_integrity_rejects_injected_junction_or_symlink(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _init_sample_repo(tmp_path)
    outside = tmp_path / "outside_dir"
    outside.mkdir()
    (outside / "host.txt").write_text("host", encoding="utf-8")

    ws = tmp_path / "ws_link"
    manifest = materialize_isolated_workspace(repo, "HEAD", ws)
    assert verify_workspace_bytes_integrity(manifest) is True

    link_path = ws / "linked_dir"
    created_real_link = False
    try:
        if os.name == "nt":
            subprocess.run(
                ["cmd", "/c", "mklink", "/J", str(link_path), str(outside)],
                check=True,
                capture_output=True,
            )
        else:
            os.symlink(outside, link_path)
        created_real_link = True
    except (OSError, subprocess.CalledProcessError):
        link_path.mkdir()
        real_islink = os.path.islink
        monkeypatch.setattr(
            os.path,
            "islink",
            lambda p: True if Path(p) == link_path else real_islink(p),
        )

    assert created_real_link or os.path.islink(link_path)
    assert verify_workspace_bytes_integrity(manifest) is False


@pytest.mark.parametrize(
    ("allowed_read_paths", "expected_files"),
    [
        ([], set()),
        (["src"], {"src/pkg/mod.py", "src/pkg/old.py"}),
        (["."], {"src/pkg/mod.py", "src/pkg/old.py", "README.txt", "secret_sibling.txt"}),
    ],
)
def test_m2_materialize_positive_allowed_read_paths_in_real_filesystem(
    tmp_path: Path,
    allowed_read_paths: list[str],
    expected_files: set[str],
) -> None:
    """M2: allowed_read_paths filtra positivamente o filesystem materializado ([] = 0, ['src'] = só src, ['.'] = tudo)."""
    repo = _init_sample_repo(tmp_path)
    (repo / "secret_sibling.txt").write_text("sibling_secret\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "add sibling")

    ws = tmp_path / "ws_m2"
    env = _authorized_envelope(allowed_read_paths=allowed_read_paths)
    manifest = materialize_isolated_workspace(repo, "HEAD", ws, envelope=env)

    assert set(manifest.files.keys()) == expected_files
    actual_on_disk = {
        p.relative_to(ws).as_posix()
        for p in ws.rglob("*")
        if p.is_file()
    }
    assert actual_on_disk == expected_files
    if allowed_read_paths == ["src"]:
        assert not (ws / "secret_sibling.txt").exists()
        assert not (ws / "README.txt").exists()


def test_m3_precedence_forbidden_over_restricted_over_allowed_read_paths(tmp_path: Path) -> None:
    """M3: forbidden_paths > restricted_paths (CLOUD_ALLOWLISTED) > allowed_read_paths=['.']."""
    repo = _init_sample_repo(tmp_path)
    (repo / "secrets.env").write_text("SECRET=1\n", encoding="utf-8")
    (repo / "docs").mkdir()
    (repo / "docs" / "internal.md").write_text("interno\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "add forbidden and restricted")

    env = _authorized_envelope(allowed_read_paths=["."], forbidden_paths=["secrets.env"])
    cloud_policy = EgressPolicy(
        mode=EgressMode.CLOUD_ALLOWLISTED,
        restricted_paths=("docs",),
    )
    ws = tmp_path / "ws_m3"
    manifest = materialize_isolated_workspace(
        repo,
        "HEAD",
        ws,
        envelope=env,
        egress_policy=cloud_policy,
    )
    assert not (ws / "secrets.env").exists()
    assert not (ws / "docs" / "internal.md").exists()
    assert (ws / "src" / "pkg" / "mod.py").exists()
    assert set(manifest.excluded_paths) == {"docs/internal.md", "secrets.env"}


def test_m4_partial_materialization_diff_no_false_deletes_and_rejects_outside_create(
    tmp_path: Path,
) -> None:
    """M4: arquivo omitido por allowed_read_paths não vira deleção no diff; criação fora de allowed_write_paths descarta patch."""
    repo = _init_sample_repo(tmp_path)
    (repo / "secret_sibling.txt").write_text("sibling\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "add sibling")

    env = _authorized_envelope(
        allowed_read_paths=["src"],
        allowed_write_paths=["src/pkg/mod.py"],
    )
    ws = tmp_path / "ws_m4"
    manifest = materialize_isolated_workspace(repo, "HEAD", ws, envelope=env)
    assert not (ws / "secret_sibling.txt").exists()

    (ws / "src" / "pkg" / "mod.py").write_text("def hello():\n    return 'v2'\n", encoding="utf-8")
    diff_ok = inspect_workspace_changes(manifest)
    assert diff_ok.deleted_files == ()
    assert diff_ok.modified_files == ("src/pkg/mod.py",)
    scope_ok = enforce_envelope_scope(env, diff_ok)
    assert scope_ok.allowed is True
    assert scope_ok.patch_discarded is False

    (ws / "secret_sibling.txt").write_text("forged\n", encoding="utf-8")
    diff_bad = inspect_workspace_changes(manifest)
    scope_bad = enforce_envelope_scope(env, diff_bad)
    assert scope_bad.allowed is False
    assert scope_bad.patch_discarded is True
    assert scope_bad.unified_diff == ""


def test_m5_inspect_and_integrity_reject_real_hardlink_inside_cwd(tmp_path: Path) -> None:
    """M5: hardlink real criado pós-execução (os.link) é rejeitado com WorkspaceContainmentViolation."""
    repo = _init_sample_repo(tmp_path)
    ws = tmp_path / "ws_m5"
    manifest = materialize_isolated_workspace(repo, "HEAD", ws)

    target = ws / "src" / "pkg" / "mod.py"
    hardlink = ws / "src" / "pkg" / "mod_link.py"
    try:
        os.link(target, hardlink)
    except OSError as exc:
        if isinstance(exc, PermissionError) or getattr(exc, "winerror", None) == 5:
            pytest.skip(f"os.link denied by environment: {exc}")
        raise

    with pytest.raises(WorkspaceContainmentViolation, match="Hardlink rejeitado"):
        inspect_workspace_changes(manifest)
    assert verify_workspace_bytes_integrity(manifest) is False
