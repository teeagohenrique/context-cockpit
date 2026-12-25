"""Pure unit tests for the Windows AppContainer harness contract.

Covers only pure logic (UTF-16LE serialization, PATH sanitization, ACL mask
normalization/policy, fail-closed sandbox root checks, bounded pipe truncation,
ac_rel derivation, host-profile rejection, and Contrato 3 evidence states).
No Win32 AppContainer profiles, ACL mutations, or child processes are run.
"""

from __future__ import annotations

import ntpath
import os
import stat
from pathlib import Path

import pytest

from cockpit.harness.env_contract import (
    ALLOWED_ENV_KEYS,
    PYTHON_APPCONTAINER_V1,
    EnvContractError,
    EnvProfile,
    build_default_path_allowlist,
    build_minimal_env_block,
    sanitize_path,
    serialize_env_utf16le,
)
from cockpit.harness.win_acl import (
    ACCESS_ALLOWED_ACE_TYPE,
    FILE_ALL_ACCESS,
    FILE_APPEND_DATA,
    FILE_MODIFY_MASK,
    FILE_RX_MASK,
    GENERIC_ALL,
    GENERIC_EXECUTE,
    GENERIC_READ,
    GENERIC_WRITE,
    NO_INHERITANCE,
    OI_CI_FLAGS,
    SID_ADMINISTRATORS,
    SID_ALL_APP_PACKAGES,
    SID_AUTHENTICATED_USERS,
    SID_EVERYONE,
    SID_SYSTEM,
    SID_USERS,
    AceEntry,
    AclPolicyError,
    assert_outside_user_profile,
    normalize_file_mask,
    validate_cwd_aces,
    validate_python_runtime_aces,
    validate_sandbox_root_aces,
    validate_work_root_aces,
)
from cockpit.harness.win_appcontainer import (
    _FILE_ATTRIBUTE_REPARSE_POINT,
    AppContainerConfig,
    AppContainerResult,
    ExecutionEvidence,
    PhaseStatus,
    TerminationState,
    _is_reparse_point_no_follow,
    _make_safe_readonly_onexc,
    _poll_job_drained,
    _rmtree_with_retry,
    append_bounded_chunk,
    resolve_env_localappdata,
    resolve_harness_paths_from_env,
)
from cockpit.harness.win_paths import (
    FILE_ATTRIBUTE_REPARSE_POINT,
    PathContainmentError,
    derive_ac_rel,
    is_path_within_root,
    is_reparse_point_attr,
    normalize_win_extended_path,
    prepare_appcontainer_localappdata_dirs,
)


def _sample_env() -> dict[str, str]:
    return {
        "WINDIR": r"C:\Windows",
        "TMP": r"C:\ProgramData\CockpitSandbox\run_1\cwd\LocalAppData\Temp",
        "TEMP": r"C:\ProgramData\CockpitSandbox\run_1\cwd\LocalAppData\Temp",
        "SystemRoot": r"C:\Windows",
        "PROCESSOR_ARCHITECTURE": "AMD64",
        "PATHEXT": ".COM;.EXE;.BAT;.CMD",
        "PATH": r"C:\Windows\System32;C:\Windows",
        "OS": "Windows_NT",
        "LOCALAPPDATA": r"C:\Users\alice\AppData\Local",
        "ComSpec": r"C:\Windows\System32\cmd.exe",
    }


def test_serialize_env_utf16le_sorted_and_double_nul() -> None:
    raw = serialize_env_utf16le(_sample_env(), profile=PYTHON_APPCONTAINER_V1)
    assert len(raw) % 2 == 0
    assert raw.endswith(b"\x00\x00\x00\x00")
    assert not raw.endswith(b"\x00\x00\x00\x00\x00\x00")

    decoded = raw[:-4].decode("utf-16-le")
    entries = decoded.split("\x00")
    keys = [entry.split("=", 1)[0] for entry in entries]
    assert keys == sorted(ALLOWED_ENV_KEYS, key=str.upper)


def test_serialize_env_supports_explicit_versioned_profile() -> None:
    custom_profile = EnvProfile(name="custom_worker_v1", allowed_keys=("OS", "SystemRoot"))
    raw = serialize_env_utf16le(
        {"SystemRoot": r"C:\Windows", "OS": "Windows_NT"},
        profile=custom_profile,
    )
    assert raw[:-4].decode("utf-16-le") == "OS=Windows_NT\x00SystemRoot=C:\\Windows"


@pytest.mark.parametrize(
    ("bad_key", "bad_val"),
    [
        ("=C:", r"C:\Users\alice"),
        ("PYTHONPATH", r"C:\evil"),
        ("PYTHONHOME", r"C:\evil"),
        ("VIRTUAL_ENV", r"C:\venv"),
        ("USERPROFILE", r"C:\Users\alice"),
        ("BAD=KEY", "1"),
        ("ComSpec", "cmd\x00.exe"),
        ("NON_ASCII_Ü", "1"),
    ],
)
def test_serialize_env_rejects_forbidden_or_malformed_keys(bad_key: str, bad_val: str) -> None:
    env = _sample_env()
    env[bad_key] = bad_val
    with pytest.raises(EnvContractError):
        serialize_env_utf16le(env)


def test_serialize_env_rejects_missing_required_key() -> None:
    env = _sample_env()
    del env["TMP"]
    with pytest.raises(EnvContractError):
        serialize_env_utf16le(env)


def test_sanitize_path_filters_normalizes_deduplicates_and_rejects_empty_segments() -> None:
    allowlist = build_default_path_allowlist(
        r"C:\Windows",
        python_runtime_dir=r"C:\Program Files\CockpitRuntime\python314",
    )
    dirty_path = (
        r'"C:\Windows\System32\";'
        r"C:\Users\alice\AppData\Local\Programs\Python;"
        r"c:\windows\system32;"
        r"C:\Program Files\CockpitRuntime\python314\.;"
        r"C:\Temp\rogue"
    )
    cleaned = sanitize_path(dirty_path, allowlist)
    assert cleaned == r"C:\Windows\System32;C:\Program Files\CockpitRuntime\python314"

    with pytest.raises(EnvContractError):
        sanitize_path(r"C:\Windows\System32;;C:\Windows", allowlist)

    with pytest.raises(EnvContractError):
        sanitize_path(r"C:\Windows\System32", [r"relative\bin"])


def test_build_minimal_env_block_produces_10_keys_and_utf16le() -> None:
    mapping, block = build_minimal_env_block(
        localappdata=r"C:\Users\alice\AppData\Local",
        sandbox_temp=r"C:\ProgramData\CockpitSandbox\run_1\cwd\LocalAppData\Temp",
        python_runtime_dir=r"C:\Program Files\CockpitRuntime\python314",
        raw_path=r"C:\Windows\System32;C:\Users\evil\bin;C:\Program Files\CockpitRuntime\python314",
    )
    assert tuple(sorted(mapping)) == tuple(sorted(ALLOWED_ENV_KEYS))
    assert mapping["PATH"] == r"C:\Windows\System32;C:\Program Files\CockpitRuntime\python314"
    assert block.endswith(b"\x00\x00\x00\x00")


def test_normalize_file_mask_maps_generic_bits() -> None:
    assert normalize_file_mask(GENERIC_READ | GENERIC_EXECUTE) == FILE_RX_MASK
    assert normalize_file_mask(GENERIC_ALL) == FILE_ALL_ACCESS
    assert (normalize_file_mask(GENERIC_WRITE) & 0x0002) == 0x0002


def test_validate_sandbox_root_aces_fail_closed() -> None:
    safe_aces = [
        AceEntry(SID_SYSTEM, ACCESS_ALLOWED_ACE_TYPE, OI_CI_FLAGS, FILE_ALL_ACCESS),
        AceEntry(SID_ADMINISTRATORS, ACCESS_ALLOWED_ACE_TYPE, OI_CI_FLAGS, FILE_ALL_ACCESS),
    ]
    assert validate_sandbox_root_aces(
        safe_aces,
        dacl_protected=True,
        is_reparse_point=False,
        owner_sid=SID_ADMINISTRATORS,
    ).allowed

    # Unprotected DACL rejected
    assert not validate_sandbox_root_aces(
        safe_aces, dacl_protected=False, owner_sid=SID_SYSTEM
    ).allowed

    # Reparse point rejected
    assert not validate_sandbox_root_aces(
        safe_aces, dacl_protected=True, is_reparse_point=True, owner_sid=SID_SYSTEM
    ).allowed

    # Untrusted owner rejected
    assert not validate_sandbox_root_aces(
        safe_aces, dacl_protected=True, owner_sid=SID_USERS
    ).allowed

    # Broad group write/append ACEs rejected
    for broad_sid in (SID_USERS, SID_EVERYONE, SID_AUTHENTICATED_USERS):
        permissive = [*safe_aces, AceEntry(broad_sid, ACCESS_ALLOWED_ACE_TYPE, OI_CI_FLAGS, FILE_APPEND_DATA)]
        assert not validate_sandbox_root_aces(
            permissive, dacl_protected=True, owner_sid=SID_SYSTEM
        ).allowed


def test_validate_work_root_and_cwd_aces() -> None:
    ac_sid = "S-1-15-2-100-200-300"
    assert validate_work_root_aces(
        [AceEntry(ac_sid, ACCESS_ALLOWED_ACE_TYPE, NO_INHERITANCE, FILE_RX_MASK)],
        ac_sid,
    ).allowed
    assert not validate_work_root_aces(
        [AceEntry(ac_sid, ACCESS_ALLOWED_ACE_TYPE, OI_CI_FLAGS, FILE_RX_MASK)],
        ac_sid,
    ).allowed
    assert not validate_work_root_aces(
        [AceEntry(ac_sid, ACCESS_ALLOWED_ACE_TYPE, NO_INHERITANCE, FILE_MODIFY_MASK)],
        ac_sid,
    ).allowed

    assert validate_cwd_aces(
        [AceEntry(ac_sid, ACCESS_ALLOWED_ACE_TYPE, OI_CI_FLAGS, FILE_MODIFY_MASK)],
        ac_sid,
    ).allowed
    assert not validate_cwd_aces(
        [AceEntry(ac_sid, ACCESS_ALLOWED_ACE_TYPE, NO_INHERITANCE, FILE_MODIFY_MASK)],
        ac_sid,
    ).allowed


def test_validate_python_runtime_aces() -> None:
    ok_aces = [
        AceEntry(SID_SYSTEM, ACCESS_ALLOWED_ACE_TYPE, OI_CI_FLAGS, FILE_ALL_ACCESS),
        AceEntry(SID_ALL_APP_PACKAGES, ACCESS_ALLOWED_ACE_TYPE, OI_CI_FLAGS, GENERIC_READ | GENERIC_EXECUTE),
    ]
    assert validate_python_runtime_aces(ok_aces).allowed

    bad_aces = [
        AceEntry(SID_ALL_APP_PACKAGES, ACCESS_ALLOWED_ACE_TYPE, OI_CI_FLAGS, FILE_MODIFY_MASK),
    ]
    assert not validate_python_runtime_aces(bad_aces).allowed


def test_assert_outside_user_profile_rejects_host_profile(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("USERPROFILE", r"C:\Users\alice")
    monkeypatch.setenv("LOCALAPPDATA", r"C:\Users\alice\AppData\Local")
    assert_outside_user_profile(Path(r"C:\ProgramData\CockpitSandbox"))
    with pytest.raises(AclPolicyError):
        assert_outside_user_profile(Path(r"C:\Users\alice\AppData\Local\CockpitSandbox"))
    with pytest.raises(AclPolicyError):
        assert_outside_user_profile(Path(r"C:\Users\alice\work_root"))


def test_derive_ac_rel_valid_and_escape_cases() -> None:
    rel = derive_ac_rel(
        r"C:\Users\alice\AppData\Local\Packages\cockpit.ac.123_xyz\AC",
        r"C:\Users\alice\AppData\Local",
    )
    assert rel == r"Packages\cockpit.ac.123_xyz\AC"

    with pytest.raises(PathContainmentError):
        derive_ac_rel(r"C:\Users\alice\AppData\Local", r"C:\Users\alice\AppData\Local")

    with pytest.raises(PathContainmentError):
        derive_ac_rel(r"D:\Other\Packages\AC", r"C:\Users\alice\AppData\Local")


def test_reparse_attr_and_extended_path_containment() -> None:
    assert is_reparse_point_attr(FILE_ATTRIBUTE_REPARSE_POINT | 0x10)
    assert not is_reparse_point_attr(0x10)

    assert normalize_win_extended_path(r"\\?\C:\ProgramData\CockpitSandbox\cwd") == (
        r"C:\ProgramData\CockpitSandbox\cwd"
    )
    assert normalize_win_extended_path(r"\\?\UNC\server\share\dir") == r"\\server\share\dir"

    assert is_path_within_root(
        r"\\?\C:\ProgramData\CockpitSandbox\run_1\cwd\LocalAppData",
        r"C:\ProgramData\CockpitSandbox\run_1\cwd",
        allow_equal=False,
    )
    assert not is_path_within_root(
        r"C:\ProgramData\CockpitSandbox\run_1\cwd2",
        r"C:\ProgramData\CockpitSandbox\run_1\cwd",
    )


def test_prepare_appcontainer_localappdata_dirs_rejects_outside_cwd(tmp_path: Path) -> None:
    cwd = tmp_path / "cwd"
    outside = tmp_path / "outside"
    cwd.mkdir()
    outside.mkdir()
    with pytest.raises(PathContainmentError):
        prepare_appcontainer_localappdata_dirs(cwd, outside, r"Packages\test\AC")


def test_append_bounded_chunk_truncates_at_max_output_bytes() -> None:
    chunks: list[bytes] = []
    total = 0
    total, trunc1 = append_bounded_chunk(chunks, total, b"abcd", 6)
    assert (total, trunc1) == (4, False)
    total, trunc2 = append_bounded_chunk(chunks, total, b"efghij", 6)
    assert (total, trunc2) == (6, True)
    total, trunc3 = append_bounded_chunk(chunks, total, b"klm", 6)
    assert (total, trunc3) == (6, True)
    assert b"".join(chunks) == b"abcdef"


def test_config_validation_and_env_overrides(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(ValueError):
        AppContainerConfig(python_exe=Path(r"C:\Program Files\Python\python.exe"), active_process_limit=1)

    cfg_ok = AppContainerConfig(python_exe=Path(r"C:\Program Files\Python\python.exe"), active_process_limit=4)
    assert cfg_ok.active_process_limit == 4
    assert cfg_ok.use_host_localappdata_for_env is False

    host_lad = r"C:\Users\alice\AppData\Local"
    sb_lad = Path(r"C:\ProgramData\CockpitSandbox\run_1\cwd\_sb_localappdata")
    resolved_lad = resolve_env_localappdata(
        host_lad,
        sb_lad,
        use_host_localappdata_for_env=cfg_ok.use_host_localappdata_for_env,
    )
    assert resolved_lad == str(sb_lad)
    assert resolved_lad != host_lad

    mapping, _ = build_minimal_env_block(
        localappdata=resolved_lad,
        sandbox_temp=str(sb_lad / "Packages" / "cockpit.ac.1" / "AC" / "Temp"),
        python_runtime_dir=r"C:\Program Files\CockpitRuntime\python314",
        raw_path=r"C:\Windows\System32;C:\Program Files\CockpitRuntime\python314",
    )
    assert mapping["LOCALAPPDATA"] == str(sb_lad)
    assert not mapping["LOCALAPPDATA"].lower().startswith(host_lad.lower())

    monkeypatch.setenv("COCKPIT_SANDBOX_ROOT", r"  D:\SandboxRoot  ")
    monkeypatch.setenv("COCKPIT_PYTHON_EXE", r"  D:\Runtime\python.exe  ")
    sb_root, py_exe = resolve_harness_paths_from_env()
    assert sb_root == Path(r"D:\SandboxRoot")
    assert py_exe == Path(r"D:\Runtime\python.exe")

    monkeypatch.setenv("COCKPIT_SANDBOX_ROOT", "   ")
    monkeypatch.setenv("COCKPIT_PYTHON_EXE", "   ")
    sb_root_blank, py_exe_blank = resolve_harness_paths_from_env()
    assert sb_root_blank == Path(r"C:\ProgramData\CockpitSandbox")
    assert py_exe_blank is None


def test_termination_unconfirmed_never_promoted_to_success_by_cleanup() -> None:
    verified_evidence = ExecutionEvidence(
        creation=PhaseStatus.VERIFIED,
        identity=PhaseStatus.VERIFIED,
        environment=PhaseStatus.VERIFIED,
        filesystem=PhaseStatus.VERIFIED,
        network=PhaseStatus.NOT_APPLICABLE,
        termination=TerminationState.TERMINATION_CONFIRMED,
        cleanup=PhaseStatus.VERIFIED,
    )
    ok_res = AppContainerResult(
        exit_code=0,
        stdout="ok",
        stderr="",
        output_truncated=False,
        timed_out=False,
        termination_state=TerminationState.TERMINATION_CONFIRMED,
        evidence=verified_evidence,
        cleanup_errors=(),
        profile_name="cockpit.ac.1",
        work_root=Path(r"C:\ProgramData\CockpitSandbox\run_1"),
        cwd=Path(r"C:\ProgramData\CockpitSandbox\run_1\cwd"),
    )
    assert ok_res.termination_confirmed is True
    assert ok_res.succeeded is True

    unconfirmed_evidence = ExecutionEvidence(
        creation=PhaseStatus.VERIFIED,
        identity=PhaseStatus.VERIFIED,
        environment=PhaseStatus.VERIFIED,
        filesystem=PhaseStatus.VERIFIED,
        network=PhaseStatus.NOT_APPLICABLE,
        termination=TerminationState.TERMINATION_UNCONFIRMED,
        cleanup=PhaseStatus.VERIFIED,
    )
    bad_res = AppContainerResult(
        exit_code=0,
        stdout="",
        stderr="",
        output_truncated=False,
        timed_out=False,
        termination_state=TerminationState.TERMINATION_UNCONFIRMED,
        evidence=unconfirmed_evidence,
        cleanup_errors=(),
        profile_name="cockpit.ac.2",
        work_root=Path(r"C:\ProgramData\CockpitSandbox\run_2"),
        cwd=Path(r"C:\ProgramData\CockpitSandbox\run_2\cwd"),
    )
    assert bad_res.termination_confirmed is False
    assert bad_res.succeeded is False

    cleanup_failed_res = AppContainerResult(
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
            network=PhaseStatus.NOT_APPLICABLE,
            termination=TerminationState.TERMINATION_CONFIRMED,
            cleanup=PhaseStatus.FAILED,
        ),
        cleanup_errors=("DeleteAppContainerProfile failed",),
        profile_name="cockpit.ac.3",
        work_root=Path(r"C:\ProgramData\CockpitSandbox\run_3"),
        cwd=Path(r"C:\ProgramData\CockpitSandbox\run_3\cwd"),
    )
    assert cleanup_failed_res.succeeded is False


class _WinOSError(OSError):
    """Portable OSError subclass carrying a synthetic ``winerror`` attribute."""

    def __init__(self, message: str, *, winerror: int | None = None) -> None:
        super().__init__(message)
        self.winerror = winerror


class _WinPermissionError(PermissionError):
    """Portable PermissionError subclass carrying a synthetic ``winerror`` attribute."""

    def __init__(self, message: str, *, winerror: int | None = None) -> None:
        super().__init__(message)
        self.winerror = winerror


@pytest.mark.parametrize("winerr", [5, 32, 33, 145])
def test_i1_rmtree_with_retry_recovers_from_transient_winerrors(
    tmp_path: Path, winerr: int
) -> None:
    target = tmp_path / f"work_{winerr}"
    target.mkdir()
    attempts = 0
    sleeps: list[float] = []

    def _flaky_rmtree(path: Path, *, onexc=None) -> None:
        nonlocal attempts
        attempts += 1
        if attempts < 3:
            raise _WinOSError(f"transient {winerr}", winerror=winerr)
        path.rmdir()

    _rmtree_with_retry(
        target,
        sleep_fn=sleeps.append,
        rmtree_fn=_flaky_rmtree,
    )
    assert attempts == 3
    assert sleeps == [0.05, 0.1]
    assert not target.exists()


def test_i2_rmtree_with_retry_fails_immediately_on_non_transient_and_succeeds_if_missing(
    tmp_path: Path,
) -> None:
    missing = tmp_path / "does_not_exist"
    called = False

    def _should_not_run(path: Path, *, onexc=None) -> None:
        nonlocal called
        called = True

    _rmtree_with_retry(missing, rmtree_fn=_should_not_run)
    assert called is False

    existing = tmp_path / "non_transient"
    existing.mkdir()
    sleeps: list[float] = []

    def _fatal_rmtree(path: Path, *, onexc=None) -> None:
        raise _WinOSError("non-transient failure", winerror=999)

    with pytest.raises(_WinOSError, match="non-transient failure"):
        _rmtree_with_retry(existing, sleep_fn=sleeps.append, rmtree_fn=_fatal_rmtree)
    assert sleeps == []


def test_i3_rmtree_with_retry_respects_six_attempt_limit_and_propagates_final_error(
    tmp_path: Path,
) -> None:
    target = tmp_path / "exhausted"
    target.mkdir()
    attempts = 0
    sleeps: list[float] = []

    def _always_locked(path: Path, *, onexc=None) -> None:
        nonlocal attempts
        attempts += 1
        raise _WinOSError(f"locked attempt {attempts}", winerror=32)

    with pytest.raises(_WinOSError, match="locked attempt 6"):
        _rmtree_with_retry(target, sleep_fn=sleeps.append, rmtree_fn=_always_locked)

    assert attempts == 6
    assert sleeps == [0.05, 0.1, 0.2, 0.4, 0.8]


def test_i4_readonly_cleanup_removes_regular_file_and_never_chmods_links_or_outside_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import cockpit.harness.win_appcontainer as wa_mod

    work_root = tmp_path / "work_root"
    work_root.mkdir()
    ro_file = work_root / "readonly.txt"
    ro_file.write_text("data", encoding="utf-8")
    os.chmod(ro_file, stat.S_IREAD)

    _rmtree_with_retry(work_root)
    assert not work_root.exists()

    # Garante que symlink, reparse point e caminho externo nunca recebem chmod
    work_root2 = tmp_path / "work_root2"
    work_root2.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_text("keep", encoding="utf-8")
    reparse_dir = work_root2 / "junction_or_reparse"
    reparse_dir.mkdir()

    chmod_calls: list[str] = []
    monkeypatch.setattr(os, "chmod", lambda p, mode: chmod_calls.append(str(p)))

    handler = _make_safe_readonly_onexc(work_root2)

    # 1. Caminho fora de work_root2
    with pytest.raises(PermissionError):
        handler(lambda p: None, str(outside), PermissionError("denied"))

    # 2. Symlink simulado
    symlink_target = work_root2 / "sym_entry"
    symlink_target.write_text("x", encoding="utf-8")
    monkeypatch.setattr(os.path, "islink", lambda p: str(p) == str(symlink_target))
    with pytest.raises(PermissionError):
        handler(lambda p: None, str(symlink_target), PermissionError("denied"))

    # 3. Reparse point / junction na folha via os.path.isjunction
    with monkeypatch.context() as m:
        m.setattr(
            os.path,
            "isjunction",
            lambda p: str(p) == str(reparse_dir),
            raising=False,
        )
        with pytest.raises(PermissionError):
            handler(lambda p: None, str(reparse_dir), PermissionError("denied"))

    # 4. Diretório ancestral reparse point bloqueia chmod em arquivo filho
    orig_reparse = wa_mod._is_reparse_point_no_follow
    monkeypatch.setattr(
        wa_mod,
        "_is_reparse_point_no_follow",
        lambda p: True if str(p) == str(reparse_dir) else orig_reparse(p),
    )
    nested_in_reparse = reparse_dir / "nested.txt"
    nested_in_reparse.write_text("nested", encoding="utf-8")
    with pytest.raises(PermissionError):
        handler(lambda p: None, str(nested_in_reparse), PermissionError("denied"))

    # 5. WinError 32 (sharing violation) em PermissionError nunca aciona chmod
    win32_perm_err = _WinPermissionError("sharing violation", winerror=32)
    regular_file = work_root2 / "regular.txt"
    regular_file.write_text("reg", encoding="utf-8")
    with pytest.raises(PermissionError):
        handler(lambda p: None, str(regular_file), win32_perm_err)

    assert chmod_calls == []


def test_i4b_reparse_point_detection_exercises_isjunction_and_win32_attr(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "entry"
    target.mkdir()

    # 1. Exercita os.path.isjunction quando disponível (ou fallback via setattr)
    with monkeypatch.context() as m:
        m.setattr(os.path, "isjunction", lambda p: str(p) == str(target), raising=False)
        assert _is_reparse_point_no_follow(target) is True

    # 2. Exercita st_file_attributes & FILE_ATTRIBUTE_REPARSE_POINT sem islink/isjunction
    class _FakeStat:
        st_file_attributes = _FILE_ATTRIBUTE_REPARSE_POINT
        st_mode = stat.S_IFDIR

    with monkeypatch.context() as m:
        m.setattr(os.path, "islink", lambda p: False)
        m.setattr(os.path, "isjunction", lambda p: False, raising=False)
        m.setattr(os, "lstat", lambda p: _FakeStat())
        assert _is_reparse_point_no_follow(target) is True


@pytest.mark.skipif(os.name != "nt", reason="Windows-only NTFS junction test")
def test_i4c_real_windows_junction_blocks_chmod(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import _winapi

    create_junction = getattr(_winapi, "CreateJunction", None)
    if not callable(create_junction):
        pytest.skip("_winapi.CreateJunction unavailable")

    outside_dir = tmp_path / "outside_real"
    outside_dir.mkdir()
    outside_secret = outside_dir / "secret.txt"
    outside_secret.write_text("preserve", encoding="utf-8")

    work_root = tmp_path / "work_real_junc"
    work_root.mkdir()
    junc_path = work_root / "junc"

    orig_chmod = os.chmod
    os.chmod(outside_secret, stat.S_IREAD)
    try:
        try:
            create_junction(str(outside_dir), str(junc_path))
        except OSError as exc:
            if isinstance(exc, PermissionError) or getattr(exc, "winerror", None) == 5:
                pytest.skip(f"_winapi.CreateJunction denied by environment: {exc}")
            raise

        assert os.path.isjunction(junc_path) is True
        assert _is_reparse_point_no_follow(junc_path) is True

        chmod_calls: list[str] = []
        monkeypatch.setattr(os, "chmod", lambda p, mode: chmod_calls.append(str(p)))
        handler = _make_safe_readonly_onexc(work_root)
        with pytest.raises(PermissionError):
            handler(lambda p: None, str(junc_path), PermissionError("denied"))
        with pytest.raises(PermissionError):
            handler(
                lambda p: None,
                str(junc_path / "secret.txt"),
                PermissionError("denied"),
            )

        assert chmod_calls == []
        assert outside_secret.read_text(encoding="utf-8") == "preserve"
    finally:
        monkeypatch.undo()
        if outside_secret.exists():
            orig_chmod(outside_secret, stat.S_IWRITE | stat.S_IREAD)
        if os.path.lexists(junc_path):
            junc_path.rmdir()


def test_poll_job_drained_semantics_on_query_failure_timeout_and_drain(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import ctypes

    import cockpit.harness.win_appcontainer as wa_mod

    class _FakeKernel32:
        def __init__(self, responses: list[tuple[int, int]]) -> None:
            self._responses = list(responses)

        def QueryInformationJobObject(
            self, _h_job, _info_class, info_ptr, _size, _ret_len_ptr
        ) -> int:
            ok, active = self._responses.pop(0)
            info_obj = ctypes.cast(
                info_ptr, ctypes.POINTER(wa_mod._JOBOBJECT_BASIC_ACCOUNTING_INFORMATION)
            ).contents
            info_obj.ActiveProcesses = active
            return ok

    # 1. Falha de QueryInformationJobObject retorna False imediatamente sem espera
    assert (
        _poll_job_drained(
            _FakeKernel32([(0, 1)]),  # type: ignore[arg-type]
            123,
            poll_interval_seconds=0.01,
            poll_timeout_seconds=1.0,
        )
        is False
    )

    # 2. Timeout retorna False sem espera indefinida
    ticks = iter([0.0, 0.5, 1.1])
    monkeypatch.setattr(wa_mod.time, "monotonic", lambda: next(ticks))
    monkeypatch.setattr(wa_mod.time, "sleep", lambda _s: None)
    assert (
        _poll_job_drained(
            _FakeKernel32([(1, 2), (1, 1)]),  # type: ignore[arg-type]
            123,
            poll_interval_seconds=0.05,
            poll_timeout_seconds=1.0,
        )
        is False
    )

    # 3. Drenado (ActiveProcesses == 0) retorna True
    ticks2 = iter([0.0, 0.05, 0.1])
    monkeypatch.setattr(wa_mod.time, "monotonic", lambda: next(ticks2))
    assert (
        _poll_job_drained(
            _FakeKernel32([(1, 1), (1, 0)]),  # type: ignore[arg-type]
            123,
            poll_interval_seconds=0.05,
            poll_timeout_seconds=1.0,
        )
        is True
    )


def _setup_portable_runner_stubs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    poll_side_effect,
    create_process_ok: int = 1,
    wait_side_effect=None,
    post_execution_hook_raises: Exception | None = None,
):
    import ctypes
    from types import SimpleNamespace

    import cockpit.harness.win_appcontainer as wa_mod

    sandbox_root = tmp_path / "sb"
    sandbox_root.mkdir(parents=True, exist_ok=True)
    work_root = sandbox_root / "run_1"
    work_root.mkdir(exist_ok=True)
    cwd = work_root / "cwd"
    py_exe = tmp_path / "python.exe"
    py_exe.write_text("", encoding="utf-8")

    events: list[str] = []
    rmtree_calls: list[Path] = []
    last_error_state = {"value": 0}

    class _FakeKernel32:
        def LocalFree(self, _ptr) -> int:
            return 0

        def GetFileAttributesW(self, _path) -> int:
            return 0x10

        def CreateJobObjectW(self, _sa, _name) -> int:
            return 1001

        def SetInformationJobObject(self, _h, _cls, _ptr, _sz) -> int:
            return 1

        def InitializeProcThreadAttributeList(self, buf, _cnt, _res, size_ptr) -> int:
            if buf is None:
                ctypes.cast(size_ptr, ctypes.POINTER(ctypes.c_size_t)).contents.value = 8
                return 0
            return 1

        def UpdateProcThreadAttribute(self, *_args) -> int:
            return 1

        def DeleteProcThreadAttributeList(self, _buf) -> None:
            return None

        def CreateProcessW(self, *_args) -> int:
            if not create_process_ok:
                return 0
            pi_obj = ctypes.cast(
                _args[-1], ctypes.POINTER(wa_mod._PROCESS_INFORMATION)
            ).contents
            pi_obj.hProcess = 2001
            pi_obj.hThread = 2002
            pi_obj.dwProcessId = 3001
            pi_obj.dwThreadId = 3002
            return 1

        def AssignProcessToJobObject(self, _hj, _hp) -> int:
            return 1

        def ResumeThread(self, _ht) -> int:
            return 1

        def WaitForSingleObject(self, _hp, _ms) -> int:
            if wait_side_effect is not None:
                return wait_side_effect()
            return 0

        def GetExitCodeProcess(self, _hp, code_ptr) -> int:
            ctypes.cast(code_ptr, ctypes.POINTER(wa_mod.wintypes.DWORD)).contents.value = 0
            return 1

        def TerminateJobObject(self, _hj, _code) -> int:
            events.append("TerminateJobObject")
            return 1

        def CloseHandle(self, _h) -> int:
            return 1

    class _FakeAdvapi32:
        def ConvertSidToStringSidW(self, _sid, p_str) -> int:
            return 1

        def FreeSid(self, _sid) -> None:
            return None

        def OpenProcessToken(self, _hp, _access, h_token_ptr) -> int:
            ctypes.cast(h_token_ptr, ctypes.POINTER(wa_mod.wintypes.HANDLE)).contents.value = 4001
            return 1

        def GetTokenInformation(self, _ht, _cls, buf, buf_len, ret_len_ptr) -> int:
            if _cls == wa_mod.TokenCapabilities:
                needed = ctypes.sizeof(wa_mod._TOKEN_GROUPS)
                ctypes.cast(ret_len_ptr, ctypes.POINTER(wa_mod.wintypes.DWORD)).contents.value = needed
                if buf is None or buf_len < needed:
                    last_error_state["value"] = wa_mod.ERROR_INSUFFICIENT_BUFFER
                    return 0
                tg = wa_mod._TOKEN_GROUPS()
                tg.GroupCount = 0
                ctypes.memmove(buf, ctypes.byref(tg), needed)
                last_error_state["value"] = 0
                return 1
            if _cls == wa_mod.TokenIsAppContainer:
                needed = ctypes.sizeof(wa_mod.wintypes.DWORD)
                ctypes.cast(ret_len_ptr, ctypes.POINTER(wa_mod.wintypes.DWORD)).contents.value = needed
                if buf is None or buf_len < needed:
                    last_error_state["value"] = wa_mod.ERROR_INSUFFICIENT_BUFFER
                    return 0
                ctypes.memmove(buf, ctypes.byref(wa_mod.wintypes.DWORD(1)), needed)
                last_error_state["value"] = 0
                return 1
            ctypes.cast(ret_len_ptr, ctypes.POINTER(wa_mod.wintypes.DWORD)).contents.value = 0
            last_error_state["value"] = 5
            return 0

    class _FakeUserenv:
        def CreateAppContainerProfile(self, *_args) -> int:
            ctypes.cast(_args[-1], ctypes.POINTER(ctypes.c_void_p)).contents.value = 999
            return 0

        def DeleteAppContainerProfile(self, _name) -> int:
            return 0

    fake_k32 = _FakeKernel32()
    fake_adv = _FakeAdvapi32()
    fake_ue = _FakeUserenv()

    def _fake_windll(name: str, use_last_error: bool = False):
        if name == "kernel32":
            return fake_k32
        if name == "advapi32":
            return fake_adv
        if name == "userenv":
            return fake_ue
        raise AssertionError(f"Unexpected WinDLL: {name}")

    os_proxy = SimpleNamespace(
        name="nt",
        environ={"LOCALAPPDATA": str(tmp_path / "host_lad"), "SYSTEMROOT": r"C:\Windows"},
        mkdir=os.mkdir,
        fspath=os.fspath,
        path=os.path,
        chmod=os.chmod,
        lstat=os.lstat,
        lexists=os.path.lexists,
    )
    monkeypatch.setattr(wa_mod, "os", os_proxy)
    monkeypatch.setattr(wa_mod.ctypes, "WinDLL", _fake_windll, raising=False)
    monkeypatch.setattr(
        wa_mod.ctypes, "get_last_error", lambda: last_error_state["value"], raising=False
    )
    monkeypatch.setattr(wa_mod, "verify_sandbox_root", lambda _p: None)
    monkeypatch.setattr(wa_mod, "inspect_python_runtime_acl", lambda _p, **_kw: None)
    monkeypatch.setattr(wa_mod, "apply_execution_acls", lambda *_a: None)
    monkeypatch.setattr(wa_mod, "get_appcontainer_folder_relpath", lambda _s, _l: "ac_rel")
    monkeypatch.setattr(
        wa_mod,
        "prepare_appcontainer_localappdata_dirs",
        lambda c, s, r: (c, c / "temp"),
    )
    monkeypatch.setattr(wa_mod, "resolve_env_localappdata", lambda *_a, **_kw: str(cwd))
    monkeypatch.setattr(wa_mod, "create_unique_work_root", lambda _r, _id: work_root)
    monkeypatch.setattr(wa_mod, "validate_handle_containment", lambda *_a, **_kw: None)
    monkeypatch.setattr(wa_mod, "_create_inheritable_pipe", lambda _k: (11, 12))
    monkeypatch.setattr(wa_mod, "_read_pipe_bounded", lambda *_a, **_kw: None)

    def _poll_wrapper(*args, **kwargs):
        events.append("poll_job_drained")
        return poll_side_effect()

    orig_rmtree_retry = wa_mod._rmtree_with_retry

    def _rmtree_spy(path: Path, **kwargs) -> None:
        events.append("rmtree_with_retry")
        rmtree_calls.append(path)
        orig_rmtree_retry(path, **kwargs)

    monkeypatch.setattr(wa_mod, "_poll_job_drained", _poll_wrapper)
    monkeypatch.setattr(wa_mod, "_rmtree_with_retry", _rmtree_spy)

    if os.name != "nt":
        orig_build_minimal_env_block = wa_mod.build_minimal_env_block

        def _portable_build_minimal_env_block(*args, **kwargs):
            # Python 3.13+ ntpath.isabs rejects drive-relative \tmp\... from Linux tmp_path.
            py_dir = kwargs.get("python_runtime_dir")
            if isinstance(py_dir, str) and py_dir.startswith("/"):
                kwargs = {**kwargs, "python_runtime_dir": f"C:{ntpath.normpath(py_dir)}"}
            return orig_build_minimal_env_block(*args, **kwargs)

        monkeypatch.setattr(wa_mod, "build_minimal_env_block", _portable_build_minimal_env_block)

    cfg = AppContainerConfig(python_exe=py_exe, sandbox_root=sandbox_root)
    hook = None
    if post_execution_hook_raises is not None:
        def _hook(_cwd, _res):
            raise post_execution_hook_raises
        hook = _hook

    return wa_mod, cfg, work_root, events, rmtree_calls, hook


def test_t1_post_termination_drain_confirmed_allows_cleanup_only_after_confirm(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    polls = iter([False, True])
    wa_mod, cfg, work_root, events, rmtree_calls, _ = _setup_portable_runner_stubs(
        tmp_path, monkeypatch, poll_side_effect=lambda: next(polls)
    )
    res = wa_mod.run_python_in_appcontainer(cfg, ["-c", "pass"])
    assert res.termination_state == TerminationState.TERMINATION_CONFIRMED
    assert res.evidence.cleanup == PhaseStatus.VERIFIED
    assert rmtree_calls == [work_root]
    assert not work_root.exists()
    assert events == [
        "poll_job_drained",
        "TerminateJobObject",
        "poll_job_drained",
        "rmtree_with_retry",
    ]


def test_t2_unconfirmed_termination_blocks_cleanup_and_preserves_work_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    polls = iter([False, False])
    wa_mod, cfg, work_root, events, rmtree_calls, _ = _setup_portable_runner_stubs(
        tmp_path, monkeypatch, poll_side_effect=lambda: next(polls)
    )
    chmod_calls: list[str] = []
    monkeypatch.setattr(os, "chmod", lambda p, m: chmod_calls.append(str(p)))

    res = wa_mod.run_python_in_appcontainer(cfg, ["-c", "pass"])
    assert res.termination_state == TerminationState.TERMINATION_UNCONFIRMED
    assert res.evidence.cleanup == PhaseStatus.FAILED
    assert any("skipped rmtree" in err for err in res.cleanup_errors)
    assert rmtree_calls == []
    assert chmod_calls == []
    assert work_root.exists()
    assert events == ["poll_job_drained", "TerminateJobObject", "poll_job_drained"]


def test_t3_query_information_exception_blocks_cleanup_and_records_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _raise_query() -> bool:
        raise RuntimeError("QueryInformationJobObject synthetic failure")

    wa_mod, cfg, work_root, _events, rmtree_calls, _ = _setup_portable_runner_stubs(
        tmp_path, monkeypatch, poll_side_effect=_raise_query
    )
    res = wa_mod.run_python_in_appcontainer(cfg, ["-c", "pass"])
    assert res.termination_state == TerminationState.TERMINATION_UNCONFIRMED
    assert res.evidence.cleanup == PhaseStatus.FAILED
    assert rmtree_calls == []
    assert work_root.exists()
    assert any("QueryInformationJobObject synthetic failure" in e for e in res.cleanup_errors)
    assert any("skipped rmtree" in e for e in res.cleanup_errors)


def test_t4_finally_exception_path_handles_started_and_not_started_process(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # (a) Exceção antes do fim do try: após WaitForSingleObject (process_started=True)
    def _wait_raises() -> int:
        raise RuntimeError("WaitForSingleObject boom")

    wa_mod1, cfg1, wr1, events1, rmtree1, _ = _setup_portable_runner_stubs(
        tmp_path / "a1",
        monkeypatch,
        poll_side_effect=lambda: False,
        wait_side_effect=_wait_raises,
    )
    with pytest.raises(RuntimeError, match="WaitForSingleObject boom"):
        wa_mod1.run_python_in_appcontainer(cfg1, ["-c", "pass"])
    assert "TerminateJobObject" in events1
    assert "poll_job_drained" in events1
    assert rmtree1 == []
    assert wr1.exists()

    # (a2) Exceção em post_execution_hook após drenagem confirmada -> cleanup autorizado no finally
    polls_a2 = iter([False, True])
    wa_mod2, cfg2, wr2, _events2, rmtree2, hook2 = _setup_portable_runner_stubs(
        tmp_path / "a2",
        monkeypatch,
        poll_side_effect=lambda: next(polls_a2),
        post_execution_hook_raises=RuntimeError("hook boom"),
    )
    assert hook2 is not None
    with pytest.raises(RuntimeError, match="hook boom"):
        wa_mod2.run_python_in_appcontainer(cfg2, ["-c", "pass"], post_execution_hook=hook2)
    assert rmtree2 == [wr2]
    assert not wr2.exists()

    # (b) Falha de setup antes de CreateProcessW iniciar processo (process_started=False) -> limpa work_root
    wa_mod3, cfg3, wr3, _events3, rmtree3, _ = _setup_portable_runner_stubs(
        tmp_path / "b",
        monkeypatch,
        poll_side_effect=lambda: False,
        create_process_ok=0,
    )
    with pytest.raises(wa_mod3.AppContainerExecutionError, match="CreateProcessW failed"):
        wa_mod3.run_python_in_appcontainer(cfg3, ["-c", "pass"])
    assert rmtree3 == [wr3]
    assert not wr3.exists()
