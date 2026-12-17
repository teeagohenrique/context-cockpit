"""Pure unit tests for the Windows AppContainer harness contract.

Covers only pure logic (UTF-16LE serialization, PATH sanitization, ACL mask
normalization/policy, fail-closed sandbox root checks, bounded pipe truncation,
ac_rel derivation, host-profile rejection, and Contrato 3 evidence states).
No Win32 AppContainer profiles, ACL mutations, or child processes are run.
"""

from __future__ import annotations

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
    AppContainerConfig,
    AppContainerResult,
    ExecutionEvidence,
    PhaseStatus,
    TerminationState,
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
