"""Testes unitários para contenção de ``repo_root``, symlinks e Windows reparse points."""

from __future__ import annotations

import os
import stat
from pathlib import Path
from types import SimpleNamespace

import pytest

from cockpit.services import repo_root_guard
from cockpit.services.repo_root_guard import (
    FileSizeLimitExceededError,
    RepoRootValidationError,
    _normalize_windows_final_path,
    canonicalize_source_root_for_registration,
    read_regular_file_secure,
    resolve_contained_path,
    resolve_trusted_repo_root,
    validate_trusted_source_root,
)


def test_resolve_trusted_repo_root_accepts_root_and_subdir(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    sub = root / "src" / "pkg"
    sub.mkdir(parents=True)

    assert resolve_trusted_repo_root(str(root), str(root)) == root.resolve()
    assert resolve_trusted_repo_root(str(root), str(sub)) == sub.resolve()


def test_validate_trusted_source_root_and_resolve_contained_path(tmp_path: Path) -> None:
    root = tmp_path / "root_ok"
    sub = root / "pkg"
    sub.mkdir(parents=True)
    f = sub / "pyproject.toml"
    f.write_text("[project]\nname='x'\n", encoding="utf-8")

    assert validate_trusted_source_root(str(root)) == root.resolve()
    assert resolve_contained_path(root, "pkg/pyproject.toml") == f.resolve()
    assert resolve_contained_path(root, "pkg") == sub.resolve()

    with pytest.raises(RepoRootValidationError):
        validate_trusted_source_root("")
    with pytest.raises(RepoRootValidationError):
        validate_trusted_source_root(f"{root}\x00bad")
    with pytest.raises(RepoRootValidationError):
        validate_trusted_source_root(str(f))
    with pytest.raises(RepoRootValidationError):
        resolve_contained_path(root, "../outside")
    with pytest.raises(RepoRootValidationError):
        resolve_contained_path(root, str(f))


def test_resolve_trusted_repo_root_blocks_post_registration_root_symlink(tmp_path: Path) -> None:
    real_dir = tmp_path / "real_dir"
    real_dir.mkdir()
    replaced_root = tmp_path / "replaced_root"
    try:
        replaced_root.symlink_to(real_dir, target_is_directory=True)
    except OSError as exc:
        pytest.skip(f"Criação de symlink indisponível neste ambiente: {exc}")

    with pytest.raises(RepoRootValidationError, match="symlink|reparse"):
        resolve_trusted_repo_root(str(replaced_root), str(replaced_root))


def test_resolve_contained_path_rejects_internal_link_pointing_inside_root(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    real_sub = root / "real_sub"
    real_sub.mkdir(parents=True)
    real_file = real_sub / "a.txt"
    real_file.write_text("ok", encoding="utf-8")
    internal_link = root / "alias_sub"

    created = False
    if os.name == "nt":
        try:
            import _winapi

            _winapi.CreateJunction(str(real_sub.resolve()), str(internal_link))
            created = True
        except OSError:
            created = False
    if not created:
        try:
            internal_link.symlink_to(real_sub, target_is_directory=True)
            created = True
        except OSError as exc:
            pytest.skip(f"Link/junction indisponível neste ambiente: {exc}")

    with pytest.raises(RepoRootValidationError, match="symlink|reparse"):
        resolve_contained_path(root, "alias_sub/a.txt")


def test_registration_allows_os_ancestor_link_while_revalidation_blocks_chain_link(
    tmp_path: Path,
) -> None:
    physical_base = tmp_path / "physical_base"
    project_dir = physical_base / "project"
    project_dir.mkdir(parents=True)
    (project_dir / "README.md").write_text("ok", encoding="utf-8")

    ancestor_link = tmp_path / "ancestor_link"
    created = False
    if os.name == "nt":
        try:
            import _winapi

            _winapi.CreateJunction(str(physical_base.resolve()), str(ancestor_link))
            created = True
        except OSError:
            created = False
    if not created:
        try:
            ancestor_link.symlink_to(physical_base, target_is_directory=True)
            created = True
        except OSError as exc:
            pytest.skip(f"Links/junctions indisponíveis neste ambiente: {exc}")

    # Registro inicial canonicaliza o ancestral legítimo para o destino físico
    registered = canonicalize_source_root_for_registration(ancestor_link / "project")
    assert registered == project_dir.resolve()

    # Revalidação estrita rejeita caminho cujo ancestral contém link/junction
    with pytest.raises(RepoRootValidationError, match="cadeia|symlink|reparse"):
        validate_trusted_source_root(ancestor_link / "project")
    with pytest.raises(RepoRootValidationError, match="cadeia|symlink|reparse"):
        resolve_trusted_repo_root(str(ancestor_link / "project"), str(ancestor_link / "project"))
    with pytest.raises(RepoRootValidationError, match="cadeia|symlink|reparse"):
        resolve_contained_path(ancestor_link / "project", "README.md")


def test_read_regular_file_secure_enforces_max_bytes_and_validates_segments(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    sub = root / "sub"
    sub.mkdir(parents=True)
    target = sub / "data.txt"
    target.write_bytes(b"0123456789")

    assert read_regular_file_secure(root, "sub/data.txt", max_bytes=10) == b"0123456789"
    assert read_regular_file_secure(root, Path("sub/data.txt"), max_bytes=10) == b"0123456789"
    assert read_regular_file_secure(root, ["sub", "data.txt"], max_bytes=10) == b"0123456789"
    assert resolve_contained_path(root, Path("sub/data.txt")) == target.resolve()

    with pytest.raises(FileSizeLimitExceededError):
        read_regular_file_secure(root, "sub/data.txt", max_bytes=9)

    for bad_limit in (0, -1, True):
        with pytest.raises(RepoRootValidationError):
            read_regular_file_secure(root, "sub/data.txt", max_bytes=bad_limit)  # type: ignore[arg-type]

    for bad_segments in (
        ["sub/dir", "data.txt"],
        ["sub\\dir", "data.txt"],
        ["C:", "data.txt"],
        ["sub", "data.txt:stream"],
        ["sub", ".", "data.txt"],
        ["sub", "", "data.txt"],
        ["sub", "..", "data.txt"],
        ["sub", "data\x00.txt"],
        "sub/./data.txt",
        "sub//data.txt",
        "sub/data.txt:stream",
        "C:\\data.txt",
        "/etc/passwd",
        Path("../outside.txt"),
        Path("/etc/passwd"),
        Path("D:data.txt"),
    ):
        with pytest.raises(RepoRootValidationError):
            read_regular_file_secure(root, bad_segments, max_bytes=64)

    for bad_contained in (
        "sub/./data.txt",
        "sub//data.txt",
        "sub/data.txt:stream",
        "D:data.txt",
        Path("../outside.txt"),
        Path("/etc/passwd"),
        Path("D:data.txt"),
    ):
        with pytest.raises(RepoRootValidationError):
            resolve_contained_path(root, bad_contained)

    sibling = tmp_path / "repo-antigo"
    sibling.mkdir()
    with pytest.raises(RepoRootValidationError):
        resolve_trusted_repo_root(str(root), str(sibling))


def test_normalize_windows_final_path_handles_unc_and_drive_paths() -> None:
    assert _normalize_windows_final_path(r"\\?\C:\repo\a.txt") == r"C:\repo\a.txt"
    assert (
        _normalize_windows_final_path(r"\\?\UNC\server\share\repo\a.txt")
        == r"\\server\share\repo\a.txt"
    )
    assert _normalize_windows_final_path(r"C:\repo\a.txt") == r"C:\repo\a.txt"


def test_read_windows_secure_allows_shared_open_file_and_closes_fd_on_fdopen_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if os.name != "nt":
        pytest.skip("Teste específico de compartilhamento e CRT fd no Windows.")

    root = tmp_path / "repo"
    root.mkdir()
    target = root / "shared.txt"
    target.write_bytes(b"shared-content")

    # Mantém arquivo aberto por outro handle/processo Python enquanto lê com segurança
    with open(target, "r+b"):
        assert read_regular_file_secure(root, "shared.txt", max_bytes=128) == b"shared-content"

    closed_fds: list[int] = []
    orig_close = os.close

    def _spy_close(fd: int) -> None:
        closed_fds.append(fd)
        orig_close(fd)

    def _fail_fdopen(*args: object, **kwargs: object) -> object:
        raise OSError("fdopen failed")

    monkeypatch.setattr(repo_root_guard.os, "fdopen", _fail_fdopen)
    monkeypatch.setattr(repo_root_guard.os, "close", _spy_close)
    with pytest.raises(OSError, match="fdopen failed"):
        read_regular_file_secure(root, "shared.txt", max_bytes=128)
    assert len(closed_fds) == 1


def test_read_posix_secure_rejects_fifo_without_blocking(tmp_path: Path) -> None:
    if os.name == "nt" or not hasattr(os, "mkfifo"):
        pytest.skip("Teste específico de FIFO POSIX.")

    root = tmp_path / "repo"
    root.mkdir()
    fifo_path = root / "pipe.fifo"
    os.mkfifo(fifo_path)

    with pytest.raises(RepoRootValidationError, match="regular"):
        read_regular_file_secure(root, "pipe.fifo", max_bytes=64)


def test_resolve_trusted_repo_root_rejects_sibling_prefix_traversal_and_missing(
    tmp_path: Path,
) -> None:
    root = tmp_path / "repo"
    sibling = tmp_path / "repo_evil"
    root.mkdir()
    sibling.mkdir()

    with pytest.raises(RepoRootValidationError, match="fora da source_root"):
        resolve_trusted_repo_root(str(root), str(sibling))

    with pytest.raises(RepoRootValidationError, match="fora da source_root"):
        resolve_trusted_repo_root(str(root), str(root / ".." / "repo_evil"))

    with pytest.raises(RepoRootValidationError, match="inexistente"):
        resolve_trusted_repo_root(str(root), str(root / "missing_subdir"))


def test_resolve_trusted_repo_root_rejects_symlink(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "repo"
    target = root / "src"
    target.mkdir(parents=True)
    link = root / "src_link"

    try:
        os.symlink(target, link, target_is_directory=True)
    except OSError:
        link.mkdir()
        orig_is_symlink = Path.is_symlink
        monkeypatch.setattr(
            Path,
            "is_symlink",
            lambda self: True if self.name == "src_link" else orig_is_symlink(self),
        )

    with pytest.raises(RepoRootValidationError, match="symlink|reparse"):
        resolve_trusted_repo_root(str(root), str(link))


@pytest.mark.parametrize("points_inside", [True, False])
def test_resolve_trusted_repo_root_rejects_windows_junction_and_reparse_point(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, points_inside: bool
) -> None:
    root = tmp_path / "repo"
    inside_target = root / "real_dir"
    outside_target = tmp_path / "outside_dir"
    inside_target.mkdir(parents=True)
    outside_target.mkdir(parents=True)

    target = inside_target if points_inside else outside_target
    junction = root / "junc_dir"

    created_real_junction = False
    if os.name == "nt":
        try:
            import _winapi

            _winapi.CreateJunction(str(target.resolve()), str(junction))
            created_real_junction = True
        except OSError:
            created_real_junction = False

    if not created_real_junction:
        # Simula junction/reparse point onde Path.is_symlink() é False, mas FILE_ATTRIBUTE_REPARSE_POINT está ativo
        junction.mkdir(exist_ok=True)
        monkeypatch.setattr(repo_root_guard.sys, "platform", "win32")
        orig_is_symlink = Path.is_symlink
        orig_is_junction = getattr(Path, "is_junction", None)
        orig_lstat = os.lstat

        monkeypatch.setattr(
            Path,
            "is_symlink",
            lambda self: False if self.name == "junc_dir" else orig_is_symlink(self),
        )
        if orig_is_junction is not None:
            monkeypatch.setattr(
                Path,
                "is_junction",
                lambda self: False if self.name == "junc_dir" else orig_is_junction(self),
            )

        reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
        monkeypatch.setattr(
            repo_root_guard,
            "os",
            SimpleNamespace(
                name="nt",
                sep=os.sep,
                path=os.path,
                lstat=lambda p: (
                    SimpleNamespace(st_file_attributes=reparse_flag)
                    if Path(p).name == "junc_dir"
                    else orig_lstat(p)
                ),
            ),
        )

    with pytest.raises(RepoRootValidationError):
        resolve_trusted_repo_root(str(root), str(junction))


def test_resolve_trusted_repo_root_preserves_posix_behavior(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "repo"
    sub = root / "sub"
    sub.mkdir(parents=True)

    monkeypatch.setattr(repo_root_guard.sys, "platform", "linux")
    monkeypatch.setattr(
        repo_root_guard,
        "os",
        SimpleNamespace(name="posix", sep=os.sep, path=os.path, lstat=os.lstat),
    )

    assert resolve_trusted_repo_root(str(root), str(sub)) == sub.resolve()


@pytest.mark.skipif(os.name != "nt", reason="Comparação case-insensitive específica de Windows")
def test_resolve_trusted_repo_root_accepts_windows_case_differences(tmp_path: Path) -> None:
    root = tmp_path / "Projetos" / "Repo"
    sub = root / "SubDir"
    sibling = tmp_path / "Projetos" / "Repo-Antigo"
    sub.mkdir(parents=True)
    sibling.mkdir(parents=True)
    target_file = sub / "Config.toml"
    target_file.write_text("ok = true\n", encoding="utf-8")

    assert resolve_trusted_repo_root(str(root), str(root).swapcase()) == root.resolve()
    assert resolve_trusted_repo_root(str(root), str(sub).swapcase()) == sub.resolve()
    assert resolve_contained_path(str(root).swapcase(), "subdir/config.toml") == target_file.resolve()

    with pytest.raises(RepoRootValidationError, match="fora da source_root"):
        resolve_trusted_repo_root(str(root), str(sibling).swapcase())
