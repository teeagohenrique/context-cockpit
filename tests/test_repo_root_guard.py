"""Testes unitários para contenção de ``repo_root``, symlinks e Windows reparse points."""

from __future__ import annotations

import os
import stat
from pathlib import Path
from types import SimpleNamespace

import pytest

from cockpit.services import repo_root_guard
from cockpit.services.repo_root_guard import (
    RepoRootValidationError,
    resolve_trusted_repo_root,
)


def test_resolve_trusted_repo_root_accepts_root_and_subdir(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    sub = root / "src" / "pkg"
    sub.mkdir(parents=True)

    assert resolve_trusted_repo_root(str(root), str(root)) == root.resolve()
    assert resolve_trusted_repo_root(str(root), str(sub)) == sub.resolve()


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
