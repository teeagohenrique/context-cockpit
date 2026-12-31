"""Testes da Etapa 2 (ADR-018): validação de caminho, Git O1(a) e leitura segura."""

from __future__ import annotations

import hashlib
import os
import subprocess
from pathlib import Path

import pytest

from cockpit.ingestion.skill_resources import (
    MAX_RESOURCE_BYTES,
    MAX_SELECTED_RESOURCES_PER_SKILL,
    GitOriginError,
    IntegrityMismatchError,
    InvalidResourcePathError,
    ResourceTooLargeError,
    SecretSuspectedError,
    UnsafeFileHandleError,
    _git_read_blobs_batch,
    _git_tree_entries,
    _git_tree_entry,
    _resolve_git_context,
    check_case_collisions,
    discover_skill_resources,
    load_verified_skill_resource,
    validate_resource_path,
)


def _git(repo: Path, *args: str) -> str:
    res = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    return res.stdout.strip()


def _init_skill_repo(tmp_path: Path, *, files: dict[str, bytes] | None = None) -> tuple[Path, str]:
    repo = tmp_path / "proj"
    repo.mkdir()
    _git(repo, "init")
    _git(repo, "config", "core.autocrlf", "false")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test User")

    skill_dir = repo / "skills" / "auth"
    (skill_dir / "references").mkdir(parents=True)
    (skill_dir / "SKILL.md").write_bytes(b"# Auth Skill\nInstrucoes base.\n")
    (skill_dir / "references" / "checklist.md").write_bytes(
        b"# Checklist\n- Validar token\n"
    )
    if files:
        for rel, data in files.items():
            target = skill_dir / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)

    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "initial skill commit")
    commit_sha = _git(repo, "rev-parse", "HEAD")
    return repo, commit_sha


# --- Validação estrita de resource_path --------------------------------------------------


@pytest.mark.parametrize(
    "bad_path",
    [
        "",
        "/etc/passwd",
        "C:/secret.txt",
        "\\\\server\\share\\file.md",
        "references\\checklist.md",
        "../outside.md",
        "references/../../outside.md",
        "./checklist.md",
        "references/./checklist.md",
        "references//checklist.md",
        "references/checklist.md/",
        "bad\x00name.md",
        "cafe\u0301.md",  # NFD (fora de NFC)
        ".git/config",
        "__pycache__/mod.cpython-311.pyc",
        "scripts/helper.pyc",
    ],
)
def test_validate_resource_path_rejects_unsafe_or_non_canonical_paths(bad_path: str) -> None:
    with pytest.raises(InvalidResourcePathError):
        validate_resource_path(bad_path)


def test_validate_resource_path_accepts_canonical_nfc_relative_path() -> None:
    assert validate_resource_path("references/café.md") == "references/café.md"


def test_check_case_collisions_rejects_ambiguous_names() -> None:
    with pytest.raises(InvalidResourcePathError):
        check_case_collisions(["references/Checklist.md", "references/checklist.md"])


# --- Resolução Git O1(a) e fail-closed --------------------------------------------------


def test_load_resource_fails_closed_without_git_repo(tmp_path: Path) -> None:
    skill_dir = tmp_path / "no_git" / "skills" / "auth"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text("# Skill\n", encoding="utf-8")
    (skill_dir / "checklist.md").write_text("ok\n", encoding="utf-8")

    with pytest.raises(GitOriginError):
        load_verified_skill_resource(
            source_root=tmp_path / "no_git",
            skill_path="skills/auth/SKILL.md",
            resource_path="checklist.md",
            commit_sha="deadbeef",
        )


def test_load_resource_fails_closed_on_missing_commit(tmp_path: Path) -> None:
    repo, _ = _init_skill_repo(tmp_path)
    with pytest.raises(GitOriginError):
        load_verified_skill_resource(
            source_root=repo,
            skill_path="skills/auth/SKILL.md",
            resource_path="references/checklist.md",
            commit_sha="0000000000000000000000000000000000000000",
        )


def test_load_resource_succeeds_with_single_memory_buffer_and_exact_hash(tmp_path: Path) -> None:
    repo, commit_sha = _init_skill_repo(tmp_path)
    expected_bytes = (repo / "skills" / "auth" / "references" / "checklist.md").read_bytes()
    expected_hash = f"sha256:{hashlib.sha256(expected_bytes).hexdigest()}"

    loaded = load_verified_skill_resource(
        source_root=repo,
        skill_path="skills/auth/SKILL.md",
        resource_path="references/checklist.md",
        commit_sha=commit_sha,
    )

    assert loaded.resource_path == "references/checklist.md"
    assert loaded.raw_bytes == expected_bytes
    assert loaded.content_hash == expected_hash
    assert loaded.text == expected_bytes.decode("utf-8")
    assert loaded.repo_commit_sha == commit_sha
    assert loaded.skill_tree_oid
    assert loaded.blob_git_oid


# --- Integridade, tamanho, UTF-8, segredos e reparse points/symlinks --------------------


def test_load_resource_rejects_local_modification_mismatch(tmp_path: Path) -> None:
    repo, commit_sha = _init_skill_repo(tmp_path)
    (repo / "skills" / "auth" / "references" / "checklist.md").write_text(
        "# Checklist modificado localmente\n", encoding="utf-8"
    )

    with pytest.raises(IntegrityMismatchError):
        load_verified_skill_resource(
            source_root=repo,
            skill_path="skills/auth/SKILL.md",
            resource_path="references/checklist.md",
            commit_sha=commit_sha,
        )


def test_load_resource_rejects_when_skill_md_modified_locally(tmp_path: Path) -> None:
    repo, commit_sha = _init_skill_repo(tmp_path)
    (repo / "skills" / "auth" / "SKILL.md").write_text(
        "# Auth Skill\nInstrução alterada localmente sem commit.\n", encoding="utf-8"
    )

    with pytest.raises(IntegrityMismatchError):
        load_verified_skill_resource(
            source_root=repo,
            skill_path="skills/auth/SKILL.md",
            resource_path="references/checklist.md",
            commit_sha=commit_sha,
        )


def test_load_resource_rejects_file_above_max_resource_bytes(tmp_path: Path) -> None:
    oversized = b"A" * (MAX_RESOURCE_BYTES + 1)
    repo, commit_sha = _init_skill_repo(tmp_path, files={"big.txt": oversized})

    with pytest.raises(ResourceTooLargeError):
        load_verified_skill_resource(
            source_root=repo,
            skill_path="skills/auth/SKILL.md",
            resource_path="big.txt",
            commit_sha=commit_sha,
        )


def test_load_resource_rejects_binary_non_utf8(tmp_path: Path) -> None:
    repo, commit_sha = _init_skill_repo(tmp_path, files={"bin.dat": b"\xff\xfe\x00\x01"})

    with pytest.raises(IntegrityMismatchError):
        load_verified_skill_resource(
            source_root=repo,
            skill_path="skills/auth/SKILL.md",
            resource_path="bin.dat",
            commit_sha=commit_sha,
        )


def test_load_resource_rejects_suspected_secret_in_memory(tmp_path: Path) -> None:
    secret_content = b"OPENAI_KEY = sk-abcdefghijklmnopqrstuvwxyz123456\n"
    repo, commit_sha = _init_skill_repo(tmp_path, files={"env.md": secret_content})

    with pytest.raises(SecretSuspectedError) as exc_info:
        load_verified_skill_resource(
            source_root=repo,
            skill_path="skills/auth/SKILL.md",
            resource_path="env.md",
            commit_sha=commit_sha,
        )
    assert "sk-" not in str(exc_info.value)


def test_load_resource_rejects_versioned_git_symlink_mode_120000(tmp_path: Path) -> None:
    repo, _ = _init_skill_repo(tmp_path)
    blob_oid = _git(repo, "hash-object", "-w", "--stdin")
    # Cria entrada symlink (modo 120000) diretamente no índice Git
    res = subprocess.run(
        ["git", "-C", str(repo), "update-index", "--add", "--cacheinfo", "120000", blob_oid, "skills/auth/link.md"],
        capture_output=True,
        text=True,
        check=True,
    )
    assert res.returncode == 0
    _git(repo, "commit", "-m", "add git symlink 120000")
    commit_sha = _git(repo, "rev-parse", "HEAD")

    with pytest.raises(UnsafeFileHandleError):
        load_verified_skill_resource(
            source_root=repo,
            skill_path="skills/auth/SKILL.md",
            resource_path="link.md",
            commit_sha=commit_sha,
        )


def test_load_resource_rejects_junction_or_symlink_in_path(tmp_path: Path) -> None:
    repo, commit_sha = _init_skill_repo(tmp_path)
    outside = tmp_path / "outside_dir"
    outside.mkdir()
    (outside / "checklist.md").write_bytes(b"# Checklist\n- Validar token\n")

    refs_dir = repo / "skills" / "auth" / "references"
    (refs_dir / "checklist.md").unlink()
    refs_dir.rmdir()

    try:
        if os.name == "nt":
            subprocess.run(
                ["cmd", "/c", "mklink", "/J", str(refs_dir), str(outside)],
                check=True,
                capture_output=True,
            )
        else:
            os.symlink(outside, refs_dir)
    except (OSError, subprocess.CalledProcessError) as exc:
        pytest.skip(f"Ambiente sem permissão para criar junction/symlink: {exc}")

    with pytest.raises(UnsafeFileHandleError):
        load_verified_skill_resource(
            source_root=repo,
            skill_path="skills/auth/SKILL.md",
            resource_path="references/checklist.md",
            commit_sha=commit_sha,
        )


def test_windows_reparse_point_attribute_0x0400_is_rejected_deterministically(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if os.name != "nt":
        pytest.skip("Teste específico de Win32 FILE_ATTRIBUTE_REPARSE_POINT.")

    import ctypes

    from cockpit.ingestion.skill_resources import _read_windows_secure

    target_dir = tmp_path / "root" / "sub"
    target_dir.mkdir(parents=True)
    target_file = target_dir / "doc.md"
    target_file.write_bytes(b"conteudo\n")

    class _FakeGetInfo:
        def __init__(self, real_fn):
            self._real_fn = real_fn
            self.argtypes = None
            self.restype = None

        def __call__(self, handle, info_ptr):
            self._real_fn.argtypes = self.argtypes
            self._real_fn.restype = self.restype
            ok = self._real_fn(handle, info_ptr)
            if ok:
                # Simula FILE_ATTRIBUTE_REPARSE_POINT (0x0400) no handle aberto
                info_ptr._obj.dwFileAttributes |= 0x0400
            return ok

    class FakeKernel32:
        def __init__(self, real_k32):
            self.CreateFileW = real_k32.CreateFileW
            self.GetFileInformationByHandle = _FakeGetInfo(real_k32.GetFileInformationByHandle)
            self.GetFileType = real_k32.GetFileType
            self.GetFinalPathNameByHandleW = real_k32.GetFinalPathNameByHandleW
            self.CloseHandle = real_k32.CloseHandle

    real_windll = ctypes.WinDLL

    def fake_windll(name: str, **kwargs):
        real_k32 = real_windll(name, **kwargs)
        if name.lower() == "kernel32":
            return FakeKernel32(real_k32)
        return real_k32

    monkeypatch.setattr(ctypes, "WinDLL", fake_windll)

    with pytest.raises(UnsafeFileHandleError, match="reparse point"):
        _read_windows_secure(tmp_path / "root", ["sub", "doc.md"], 65_536)


def test_discover_skill_resources_lists_all_items_beyond_selection_limit(tmp_path: Path) -> None:
    extra_files = {f"references/item_{i}.md": f"item {i}\n".encode() for i in range(7)}
    repo, commit_sha = _init_skill_repo(tmp_path, files=extra_files)

    discovered = discover_skill_resources(
        source_root=repo,
        skill_path="skills/auth/SKILL.md",
        commit_sha=commit_sha,
    )

    paths = [d.resource_path for d in discovered]
    assert len(discovered) > MAX_SELECTED_RESOURCES_PER_SKILL
    assert len(discovered) == 8  # checklist.md + 7 item_*.md (exclui SKILL.md)
    assert "SKILL.md" not in paths
    assert "references/checklist.md" in paths


def test_git_tree_entry_treats_resource_path_as_literal_path(tmp_path: Path) -> None:
    repo, commit_sha = _init_skill_repo(tmp_path)

    with pytest.raises(GitOriginError, match="Caminho ausente|não corresponde"):
        _git_tree_entry(
            repo,
            commit_sha,
            "skills/auth/references/checklist*.md",
        )


def test_git_subprocess_counts_are_consolidated_without_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, commit_sha = _init_skill_repo(tmp_path)
    real_run = subprocess.run
    call_count = 0

    def _counting_run(*args: object, **kwargs: object) -> subprocess.CompletedProcess:
        nonlocal call_count
        call_count += 1
        return real_run(*args, **kwargs)  # type: ignore[arg-type]

    with monkeypatch.context() as mp:
        mp.setattr(subprocess, "run", _counting_run)

        call_count = 0
        _resolve_git_context(repo, commit_sha)
        assert call_count == 1

        call_count = 0
        discover_skill_resources(
            source_root=repo,
            skill_path="skills/auth/SKILL.md",
            commit_sha=commit_sha,
        )
        assert call_count == 2

        call_count = 0
        load_verified_skill_resource(
            source_root=repo,
            skill_path="skills/auth/SKILL.md",
            resource_path="references/checklist.md",
            commit_sha=commit_sha,
        )
        assert call_count == 3


@pytest.mark.parametrize("bad_ref", ["--all", "HEAD\n--version", "HEAD foo"])
def test_malicious_commit_sha_is_rejected_fail_closed(tmp_path: Path, bad_ref: str) -> None:
    repo, _ = _init_skill_repo(tmp_path)
    with pytest.raises(GitOriginError, match="commit_sha inválido para verificação N3"):
        _resolve_git_context(repo, bad_ref)


def test_git_read_blobs_batch_preserves_crlf_identical_blobs_and_rejects_missing_oid(
    tmp_path: Path,
) -> None:
    identical_crlf = b"linha 1\r\nlinha 2\r\n"
    repo, commit_sha = _init_skill_repo(
        tmp_path,
        files={"references/dup.md": identical_crlf},
    )
    (repo / "skills" / "auth" / "SKILL.md").write_bytes(identical_crlf)
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "identical crlf")
    commit_sha = _git(repo, "rev-parse", "HEAD")

    entries = _git_tree_entries(
        repo,
        commit_sha,
        ["skills/auth/SKILL.md", "skills/auth/references/dup.md"],
    )
    skill_oid = entries["skills/auth/SKILL.md"][1]
    dup_oid = entries["skills/auth/references/dup.md"][1]
    assert skill_oid == dup_oid

    blobs = _git_read_blobs_batch(repo, [skill_oid, dup_oid])
    assert blobs == {skill_oid: identical_crlf}

    with pytest.raises(GitOriginError, match="Objeto blob Git indisponível ou corrompido"):
        _git_read_blobs_batch(repo, ["0" * 40])


def test_git_tree_entries_rejects_git_symlink_120000_with_precedence(tmp_path: Path) -> None:
    repo, _ = _init_skill_repo(tmp_path)
    blob_oid = _git(repo, "hash-object", "-w", "--stdin")
    subprocess.run(
        ["git", "-C", str(repo), "update-index", "--add", "--cacheinfo", "120000", blob_oid, "skills/auth/link.md"],
        capture_output=True,
        text=True,
        check=True,
    )
    _git(repo, "commit", "-m", "add symlink")
    commit_sha = _git(repo, "rev-parse", "HEAD")

    with pytest.raises(UnsafeFileHandleError, match="link.md"):
        _git_tree_entries(
            repo,
            commit_sha,
            ["skills/auth/SKILL.md", "skills/auth/link.md"],
        )

    subprocess.run(
        ["git", "-C", str(repo), "update-index", "--add", "--cacheinfo", "120000", blob_oid, "skills/auth/SKILL.md"],
        capture_output=True,
        text=True,
        check=True,
    )
    _git(repo, "commit", "-m", "replace SKILL.md with symlink")
    commit_sha_skill = _git(repo, "rev-parse", "HEAD")

    with pytest.raises(UnsafeFileHandleError, match="SKILL.md"):
        _git_tree_entries(
            repo,
            commit_sha_skill,
            ["skills/auth/SKILL.md", "skills/auth/link.md"],
        )


def test_nested_source_root_with_root_distractor_skill_dir_rel_non_dot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init")
    _git(repo, "config", "core.autocrlf", "false")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test User")

    # Árvore homônima na raiz (distrator)
    (repo / "skills" / "auth" / "references").mkdir(parents=True)
    (repo / "skills" / "auth" / "SKILL.md").write_bytes(b"root-skill")
    (repo / "skills" / "auth" / "references" / "checklist.md").write_bytes(b"root-checklist")

    # Árvore alvo aninhada em repo/projects/app
    nested_root = repo / "projects" / "app"
    (nested_root / "skills" / "auth" / "references").mkdir(parents=True)
    (nested_root / "skills" / "auth" / "SKILL.md").write_bytes(b"nested-skill")
    (nested_root / "skills" / "auth" / "references" / "checklist.md").write_bytes(
        b"nested-checklist"
    )

    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "nested vs root distractor")
    commit_sha = _git(repo, "rev-parse", "HEAD")

    expected_nested_tree = _git(repo, "rev-parse", f"{commit_sha}:projects/app/skills/auth")
    root_distractor_tree = _git(repo, "rev-parse", f"{commit_sha}:skills/auth")
    assert expected_nested_tree != root_distractor_tree

    real_run = subprocess.run
    call_count = 0

    def _counting_run(*args: object, **kwargs: object) -> subprocess.CompletedProcess:
        nonlocal call_count
        call_count += 1
        return real_run(*args, **kwargs)  # type: ignore[arg-type]

    with monkeypatch.context() as mp:
        mp.setattr(subprocess, "run", _counting_run)

        call_count = 0
        discovered = discover_skill_resources(
            source_root=nested_root,
            skill_path="skills/auth/SKILL.md",
            commit_sha=commit_sha,
        )
        assert call_count == 2
        assert [d.resource_path for d in discovered] == ["references/checklist.md"]
        assert discovered[0].skill_tree_oid == expected_nested_tree
        assert discovered[0].skill_tree_oid != root_distractor_tree

        call_count = 0
        loaded = load_verified_skill_resource(
            source_root=nested_root,
            skill_path="skills/auth/SKILL.md",
            resource_path="references/checklist.md",
            commit_sha=commit_sha,
        )
        assert call_count == 3
        assert loaded.skill_tree_oid == expected_nested_tree
        assert loaded.skill_tree_oid != root_distractor_tree
        assert loaded.text == "nested-checklist"


def test_nested_source_root_with_root_distractor_skill_dir_rel_dot(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init")
    _git(repo, "config", "core.autocrlf", "false")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test User")

    # Distrator na raiz do repo
    (repo / "references").mkdir(parents=True)
    (repo / "SKILL.md").write_bytes(b"repo-root-skill")
    (repo / "references" / "guide.md").write_bytes(b"repo-root-guide")

    # Alvo real aninhado em repo/projects/app (skill_dir_rel == ".")
    nested_root = repo / "projects" / "app"
    (nested_root / "references").mkdir(parents=True)
    (nested_root / "SKILL.md").write_bytes(b"nested-root-skill")
    (nested_root / "references" / "guide.md").write_bytes(b"nested-root-guide")

    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "nested dot skill_dir_rel")
    commit_sha = _git(repo, "rev-parse", "HEAD")

    expected_nested_tree = _git(repo, "rev-parse", f"{commit_sha}:projects/app")
    discovered = discover_skill_resources(
        source_root=nested_root,
        skill_path="SKILL.md",
        commit_sha=commit_sha,
    )
    assert [d.resource_path for d in discovered] == ["references/guide.md"]
    assert discovered[0].skill_tree_oid == expected_nested_tree

    loaded = load_verified_skill_resource(
        source_root=nested_root,
        skill_path="SKILL.md",
        resource_path="references/guide.md",
        commit_sha=commit_sha,
    )
    assert loaded.skill_tree_oid == expected_nested_tree
    assert loaded.text == "nested-root-guide"
