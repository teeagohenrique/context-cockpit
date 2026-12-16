"""Windows DACL inspection, normalization, and AppContainer ACL policy.

Design decisions (validated in the AppContainer spike):
- Production sandbox root (``C:\\ProgramData\\CockpitSandbox``) is verified
  **fail-closed** at runtime (provisioning is an external deploy
  prerequisite, avoiding runtime auto-setup TOCTOU). It must live outside host
  ``USERPROFILE`` and ``LOCALAPPDATA``, must not be a reparse point, must have a
  trusted owner (``SYSTEM`` or ``Administrators``), must carry a protected DACL
  (``SE_DACL_PROTECTED``), and must grant zero write/create/append/delete
  permissions to ``BUILTIN\\Users``, ``Everyone``, or ``Authenticated Users``.
- Per-execution ACLs grant ``work_root:(RX)`` (``flags=0``) and
  ``cwd:(OI)(CI)M`` (``flags=3``) to the AppContainer SID, verified via DACL
  readback (``GetNamedSecurityInfoW`` / ``GetAce``).
- The Python runtime directory is inspected in read-only mode; ``ALL
  APPLICATION PACKAGES:(RX)`` is accepted as the documented ``v6c`` runtime
  configuration rather than granted automatically, recursive ``icacls`` is
  never run on the runtime, and host ``USERPROFILE`` / ``LOCALAPPDATA`` are
  never granted ``RX``.
"""

from __future__ import annotations

import ctypes
import ntpath
import os
from collections.abc import Sequence
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path

# Access mask constants (WinNT.h)
DELETE = 0x00010000
READ_CONTROL = 0x00020000
WRITE_DAC = 0x00040000
WRITE_OWNER = 0x00080000
SYNCHRONIZE = 0x00100000
STANDARD_RIGHTS_READ = READ_CONTROL
STANDARD_RIGHTS_REQUIRED = 0x000F0000

FILE_READ_DATA = 0x0001
FILE_WRITE_DATA = 0x0002
FILE_APPEND_DATA = 0x0004
FILE_READ_EA = 0x0008
FILE_WRITE_EA = 0x0010
FILE_EXECUTE = 0x0020
FILE_DELETE_CHILD = 0x0040
FILE_READ_ATTRIBUTES = 0x0080
FILE_WRITE_ATTRIBUTES = 0x0100

GENERIC_ALL = 0x10000000
GENERIC_EXECUTE = 0x20000000
GENERIC_WRITE = 0x40000000
GENERIC_READ = 0x80000000

FILE_GENERIC_READ = (
    STANDARD_RIGHTS_READ
    | FILE_READ_DATA
    | FILE_READ_ATTRIBUTES
    | FILE_READ_EA
    | SYNCHRONIZE
)  # 0x00120089
FILE_GENERIC_WRITE = (
    STANDARD_RIGHTS_READ
    | FILE_WRITE_DATA
    | FILE_WRITE_ATTRIBUTES
    | FILE_WRITE_EA
    | FILE_APPEND_DATA
    | SYNCHRONIZE
)  # 0x00120116
FILE_GENERIC_EXECUTE = (
    STANDARD_RIGHTS_READ | FILE_READ_ATTRIBUTES | FILE_EXECUTE | SYNCHRONIZE
)  # 0x001200A0
FILE_ALL_ACCESS = STANDARD_RIGHTS_REQUIRED | SYNCHRONIZE | 0x01FF  # 0x001F01FF

FILE_RX_MASK = FILE_GENERIC_READ | FILE_GENERIC_EXECUTE  # 0x001200A9
FILE_MODIFY_MASK = FILE_GENERIC_READ | FILE_GENERIC_WRITE | FILE_GENERIC_EXECUTE | DELETE  # 0x001301BF

WRITE_OR_MUTATE_BITS = (
    FILE_WRITE_DATA
    | FILE_APPEND_DATA
    | FILE_WRITE_EA
    | FILE_WRITE_ATTRIBUTES
    | FILE_DELETE_CHILD
    | DELETE
    | WRITE_DAC
    | WRITE_OWNER
)

# ACE types, flags, and file attributes
ACCESS_ALLOWED_ACE_TYPE = 0
ACCESS_DENIED_ACE_TYPE = 1
OBJECT_INHERIT_ACE = 0x1
CONTAINER_INHERIT_ACE = 0x2
NO_INHERITANCE = 0x0
OI_CI_FLAGS = OBJECT_INHERIT_ACE | CONTAINER_INHERIT_ACE  # 3
FILE_ATTRIBUTE_REPARSE_POINT = 0x0400
INVALID_FILE_ATTRIBUTES = 0xFFFFFFFF

# Well-known SIDs
SID_SYSTEM = "S-1-5-18"
SID_ADMINISTRATORS = "S-1-5-32-544"
SID_USERS = "S-1-5-32-545"
SID_EVERYONE = "S-1-1-0"
SID_AUTHENTICATED_USERS = "S-1-5-11"
SID_ALL_APP_PACKAGES = "S-1-15-2-1"

TRUSTED_OWNER_SIDS = frozenset({SID_SYSTEM, SID_ADMINISTRATORS})
_UNPRIVILEGED_WRITE_CHECK_SIDS = frozenset({SID_USERS, SID_EVERYONE, SID_AUTHENTICATED_USERS})


class AclPolicyError(RuntimeError):
    """Raised when a DACL fails security policy validation or Win32 ACL calls."""


@dataclass(frozen=True)
class AceEntry:
    """Normalized representation of a single DACL ACE."""

    sid_str: str
    ace_type: int
    ace_flags: int
    mask: int

    @property
    def normalized_mask(self) -> int:
        """Return the access mask with generic bits mapped to file-specific bits."""
        return normalize_file_mask(self.mask)


@dataclass(frozen=True)
class SecuritySnapshot:
    """Readback snapshot of a path's owner, reparse state, and DACL ACEs."""

    owner_sid: str
    dacl_protected: bool
    is_reparse_point: bool
    aces: tuple[AceEntry, ...]


@dataclass(frozen=True)
class AclPolicyResult:
    """Outcome of a pure DACL policy evaluation."""

    allowed: bool
    reasons: tuple[str, ...] = ()


def normalize_file_mask(mask: int) -> int:
    """Map Windows generic access bits to specific file access rights."""
    resolved = mask & ~(GENERIC_READ | GENERIC_WRITE | GENERIC_EXECUTE | GENERIC_ALL)
    if mask & GENERIC_ALL:
        resolved |= FILE_ALL_ACCESS
    if mask & GENERIC_READ:
        resolved |= FILE_GENERIC_READ
    if mask & GENERIC_WRITE:
        resolved |= FILE_GENERIC_WRITE
    if mask & GENERIC_EXECUTE:
        resolved |= FILE_GENERIC_EXECUTE
    return resolved


def has_required_mask(actual_mask: int, required_mask: int) -> bool:
    """Return True if ``actual_mask`` (normalized) covers all bits in ``required_mask``."""
    return (normalize_file_mask(actual_mask) & required_mask) == required_mask


def has_any_write_bit(actual_mask: int) -> bool:
    """Return True if ``actual_mask`` (normalized) includes any write/delete/ACL bit."""
    return bool(normalize_file_mask(actual_mask) & WRITE_OR_MUTATE_BITS)


def validate_sandbox_root_aces(
    aces: Sequence[AceEntry],
    *,
    dacl_protected: bool,
    is_reparse_point: bool = False,
    owner_sid: str | None = None,
    trusted_owners: frozenset[str] = TRUSTED_OWNER_SIDS,
) -> AclPolicyResult:
    """Fail-closed validation of sandbox root owner, reparse state, and DACL."""
    reasons: list[str] = []
    if is_reparse_point:
        reasons.append("Sandbox root must not be a reparse point (junction/symlink)")
    if not dacl_protected:
        reasons.append(
            "Sandbox root DACL must be protected (SE_DACL_PROTECTED) against ProgramData inheritance"
        )
    if owner_sid is not None and owner_sid not in trusted_owners:
        reasons.append(f"Sandbox root owner {owner_sid} is not in trusted owners {sorted(trusted_owners)}")

    for ace in aces:
        if ace.ace_type != ACCESS_ALLOWED_ACE_TYPE:
            continue
        if ace.sid_str in _UNPRIVILEGED_WRITE_CHECK_SIDS and has_any_write_bit(ace.mask):
            reasons.append(
                f"Unprivileged SID {ace.sid_str} has write/create/delete mask 0x{ace.mask:08x}"
            )

    return AclPolicyResult(allowed=not reasons, reasons=tuple(reasons))


def validate_work_root_aces(aces: Sequence[AceEntry], target_sid: str) -> AclPolicyResult:
    """Validate ``work_root:(RX)`` (``flags=0``) for ``target_sid``."""
    reasons: list[str] = []
    matched = False
    for ace in aces:
        if ace.ace_type != ACCESS_ALLOWED_ACE_TYPE or ace.sid_str != target_sid:
            continue
        if ace.ace_flags != NO_INHERITANCE:
            reasons.append(f"work_root ACE for {target_sid} must have flags=0, got {ace.ace_flags}")
            continue
        if has_any_write_bit(ace.mask):
            reasons.append(f"work_root ACE for {target_sid} must not grant write bits: 0x{ace.mask:08x}")
            continue
        if has_required_mask(ace.mask, FILE_RX_MASK):
            matched = True

    if not matched and not reasons:
        reasons.append(f"Missing non-inheriting RX ACE for {target_sid} on work_root")

    return AclPolicyResult(allowed=matched and not reasons, reasons=tuple(reasons))


def validate_cwd_aces(aces: Sequence[AceEntry], target_sid: str) -> AclPolicyResult:
    """Validate ``cwd:(OI)(CI)M`` (``flags=3``) for ``target_sid``."""
    reasons: list[str] = []
    matched = False
    for ace in aces:
        if ace.ace_type != ACCESS_ALLOWED_ACE_TYPE or ace.sid_str != target_sid:
            continue
        if (ace.ace_flags & OI_CI_FLAGS) != OI_CI_FLAGS:
            reasons.append(
                f"cwd ACE for {target_sid} must include (OI)(CI) flags=3, got {ace.ace_flags}"
            )
            continue
        if has_required_mask(ace.mask, FILE_MODIFY_MASK):
            matched = True
        else:
            reasons.append(
                f"cwd ACE for {target_sid} lacks Modify (0x{FILE_MODIFY_MASK:08x}), got 0x{ace.mask:08x}"
            )

    if not matched and not reasons:
        reasons.append(f"Missing (OI)(CI)M ACE for {target_sid} on cwd")

    return AclPolicyResult(allowed=matched and not reasons, reasons=tuple(reasons))


def validate_python_runtime_aces(
    aces: Sequence[AceEntry],
    *,
    required_read_sid: str | None = SID_ALL_APP_PACKAGES,
) -> AclPolicyResult:
    """Validate read-only runtime policy without granting broad write permissions.

    ``required_read_sid`` defaults to ``ALL APPLICATION PACKAGES`` (``S-1-15-2-1``)
    as documented for the ``v6c`` runtime configuration, and can be overridden by
    explicit runtime policy.
    """
    reasons: list[str] = []
    has_required_rx = required_read_sid is None
    for ace in aces:
        if ace.ace_type != ACCESS_ALLOWED_ACE_TYPE:
            continue
        if required_read_sid and ace.sid_str == required_read_sid:
            if has_any_write_bit(ace.mask):
                reasons.append(
                    f"Python runtime grants write bits to {required_read_sid}: 0x{ace.mask:08x}"
                )
            elif has_required_mask(ace.mask, FILE_RX_MASK):
                has_required_rx = True
        elif ace.sid_str in _UNPRIVILEGED_WRITE_CHECK_SIDS and has_any_write_bit(ace.mask):
            reasons.append(
                f"Python runtime grants write bits to unprivileged SID {ace.sid_str}: 0x{ace.mask:08x}"
            )

    if not has_required_rx:
        reasons.append(f"Python runtime missing read-only RX ACE for {required_read_sid}")

    return AclPolicyResult(allowed=has_required_rx and not reasons, reasons=tuple(reasons))


def assert_outside_user_profile(path: Path) -> None:
    """Reject paths inside host ``USERPROFILE`` or ``LOCALAPPDATA``."""
    resolved = ntpath.normcase(ntpath.normpath(os.path.abspath(str(path))))
    for env_name in ("USERPROFILE", "LOCALAPPDATA"):
        raw = os.environ.get(env_name)
        if not raw:
            continue
        base = ntpath.normcase(ntpath.normpath(os.path.abspath(raw)))
        try:
            common = ntpath.commonpath([resolved, base])
        except ValueError:
            continue
        if common == base:
            raise AclPolicyError(
                f"Path {path} must be outside host {env_name} ({raw})"
            )


# ---------------------------------------------------------------------------
# Win32 DACL readback and mutation (advapi32 / kernel32)
# ---------------------------------------------------------------------------

_SE_FILE_OBJECT = 1
_OWNER_SECURITY_INFORMATION = 0x00000001
_DACL_SECURITY_INFORMATION = 0x00000004
_SE_DACL_PROTECTED = 0x1000
_ACL_SIZE_INFORMATION = 2
_GRANT_ACCESS = 1
_TRUSTEE_IS_SID = 0
_TRUSTEE_IS_UNKNOWN = 0


class _ACE_HEADER(ctypes.Structure):
    _fields_ = [
        ("AceType", wintypes.BYTE),
        ("AceFlags", wintypes.BYTE),
        ("AceSize", wintypes.WORD),
    ]


class _ACL_SIZE_INFO(ctypes.Structure):
    _fields_ = [
        ("AceCount", wintypes.DWORD),
        ("AclBytesInUse", wintypes.DWORD),
        ("AclBytesFree", wintypes.DWORD),
    ]


class _TRUSTEE_W(ctypes.Structure):
    _fields_ = [
        ("pMultipleTrustee", ctypes.c_void_p),
        ("MultipleTrusteeOperation", wintypes.DWORD),
        ("TrusteeForm", wintypes.DWORD),
        ("TrusteeType", wintypes.DWORD),
        ("ptstrName", ctypes.c_void_p),
    ]


class _EXPLICIT_ACCESS_W(ctypes.Structure):
    _fields_ = [
        ("grfAccessPermissions", wintypes.DWORD),
        ("grfAccessMode", wintypes.DWORD),
        ("grfInheritance", wintypes.DWORD),
        ("Trustee", _TRUSTEE_W),
    ]


def _get_win32_libs():
    if os.name != "nt":
        raise AclPolicyError("Win32 ACL operations are only supported on Windows")
    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    return advapi32, kernel32


def _sid_ptr_to_str(advapi32: ctypes.WinDLL, kernel32: ctypes.WinDLL, p_sid: ctypes.c_void_p) -> str:
    p_sid_str = wintypes.LPWSTR()
    if not advapi32.ConvertSidToStringSidW(p_sid, ctypes.byref(p_sid_str)):
        raise AclPolicyError(f"ConvertSidToStringSidW failed: winerr={ctypes.get_last_error()}")
    try:
        return p_sid_str.value or ""
    finally:
        kernel32.LocalFree(p_sid_str)


def read_security_snapshot(path: str | Path) -> SecuritySnapshot:
    """Read owner SID, reparse attribute, DACL protection, and ACEs for ``path``."""
    advapi32, kernel32 = _get_win32_libs()

    attrs = kernel32.GetFileAttributesW(str(path))
    if attrs == INVALID_FILE_ATTRIBUTES:
        raise AclPolicyError(
            f"GetFileAttributesW failed for {path}: winerr={ctypes.get_last_error()}"
        )
    is_reparse = bool(attrs & FILE_ATTRIBUTE_REPARSE_POINT)

    p_owner = ctypes.c_void_p()
    p_dacl = ctypes.c_void_p()
    p_sd = ctypes.c_void_p()
    err = advapi32.GetNamedSecurityInfoW(
        str(path),
        _SE_FILE_OBJECT,
        _OWNER_SECURITY_INFORMATION | _DACL_SECURITY_INFORMATION,
        ctypes.byref(p_owner),
        None,
        ctypes.byref(p_dacl),
        None,
        ctypes.byref(p_sd),
    )
    if err != 0:
        raise AclPolicyError(f"GetNamedSecurityInfoW failed for {path}: winerr={err}")

    try:
        owner_sid = _sid_ptr_to_str(advapi32, kernel32, p_owner) if p_owner.value else ""
        control = wintypes.WORD()
        revision = wintypes.DWORD()
        if not advapi32.GetSecurityDescriptorControl(
            p_sd, ctypes.byref(control), ctypes.byref(revision)
        ):
            raise AclPolicyError(
                f"GetSecurityDescriptorControl failed: winerr={ctypes.get_last_error()}"
            )
        dacl_protected = bool(control.value & _SE_DACL_PROTECTED)

        if not p_dacl.value:
            return SecuritySnapshot(
                owner_sid=owner_sid,
                dacl_protected=dacl_protected,
                is_reparse_point=is_reparse,
                aces=(),
            )

        acl_info = _ACL_SIZE_INFO()
        if not advapi32.GetAclInformation(
            p_dacl,
            ctypes.byref(acl_info),
            ctypes.sizeof(acl_info),
            _ACL_SIZE_INFORMATION,
        ):
            raise AclPolicyError(
                f"GetAclInformation failed: winerr={ctypes.get_last_error()}"
            )

        aces: list[AceEntry] = []
        for idx in range(acl_info.AceCount):
            p_ace = ctypes.c_void_p()
            if not advapi32.GetAce(p_dacl, idx, ctypes.byref(p_ace)):
                raise AclPolicyError(
                    f"GetAce({idx}) failed: winerr={ctypes.get_last_error()}"
                )
            header = _ACE_HEADER.from_address(p_ace.value)
            if header.AceType not in (ACCESS_ALLOWED_ACE_TYPE, ACCESS_DENIED_ACE_TYPE):
                continue
            mask = wintypes.DWORD.from_address(p_ace.value + ctypes.sizeof(_ACE_HEADER)).value
            p_sid = ctypes.c_void_p(
                p_ace.value + ctypes.sizeof(_ACE_HEADER) + ctypes.sizeof(wintypes.DWORD)
            )
            aces.append(
                AceEntry(
                    sid_str=_sid_ptr_to_str(advapi32, kernel32, p_sid),
                    ace_type=header.AceType,
                    ace_flags=header.AceFlags,
                    mask=mask,
                )
            )

        return SecuritySnapshot(
            owner_sid=owner_sid,
            dacl_protected=dacl_protected,
            is_reparse_point=is_reparse,
            aces=tuple(aces),
        )
    finally:
        if p_sd.value:
            kernel32.LocalFree(p_sd)


def read_dacl_aces(path: str | Path) -> tuple[bool, list[AceEntry]]:
    """Read the DACL of ``path`` ACE-by-ACE using ``GetNamedSecurityInfoW`` + ``GetAce``."""
    snap = read_security_snapshot(path)
    return snap.dacl_protected, list(snap.aces)


def _grant_sid_ace(
    path: Path,
    sid_str: str,
    access_mask: int,
    inheritance_flags: int,
) -> None:
    """Grant ``access_mask`` to ``sid_str`` on ``path`` via ``SetEntriesInAclW``."""
    advapi32, kernel32 = _get_win32_libs()

    p_sid = ctypes.c_void_p()
    if not advapi32.ConvertStringSidToSidW(sid_str, ctypes.byref(p_sid)):
        raise AclPolicyError(
            f"ConvertStringSidToSidW({sid_str}) failed: winerr={ctypes.get_last_error()}"
        )

    p_old_dacl = ctypes.c_void_p()
    p_sd = ctypes.c_void_p()
    p_new_dacl = ctypes.c_void_p()
    try:
        err = advapi32.GetNamedSecurityInfoW(
            str(path),
            _SE_FILE_OBJECT,
            _DACL_SECURITY_INFORMATION,
            None,
            None,
            ctypes.byref(p_old_dacl),
            None,
            ctypes.byref(p_sd),
        )
        if err != 0:
            raise AclPolicyError(f"GetNamedSecurityInfoW failed: winerr={err}")

        ea = _EXPLICIT_ACCESS_W()
        ea.grfAccessPermissions = access_mask
        ea.grfAccessMode = _GRANT_ACCESS
        ea.grfInheritance = inheritance_flags
        ea.Trustee.pMultipleTrustee = None
        ea.Trustee.MultipleTrusteeOperation = 0
        ea.Trustee.TrusteeForm = _TRUSTEE_IS_SID
        ea.Trustee.TrusteeType = _TRUSTEE_IS_UNKNOWN
        ea.Trustee.ptstrName = p_sid.value

        err = advapi32.SetEntriesInAclW(
            1,
            ctypes.byref(ea),
            p_old_dacl,
            ctypes.byref(p_new_dacl),
        )
        if err != 0:
            raise AclPolicyError(f"SetEntriesInAclW failed: winerr={err}")

        err = advapi32.SetNamedSecurityInfoW(
            str(path),
            _SE_FILE_OBJECT,
            _DACL_SECURITY_INFORMATION,
            None,
            None,
            p_new_dacl,
            None,
        )
        if err != 0:
            raise AclPolicyError(f"SetNamedSecurityInfoW failed for {path}: winerr={err}")
    finally:
        if p_new_dacl.value:
            kernel32.LocalFree(p_new_dacl)
        if p_sd.value:
            kernel32.LocalFree(p_sd)
        if p_sid.value:
            kernel32.LocalFree(p_sid)


def verify_sandbox_root(
    sandbox_root: Path,
    *,
    trusted_owners: frozenset[str] = TRUSTED_OWNER_SIDS,
) -> SecuritySnapshot:
    """Fail-closed verification of the pre-provisioned sandbox root.

    Does not auto-create or auto-repair ``sandbox_root`` at runtime; missing
    directories, reparse points, untrusted owners, or permissive DACLs abort
    execution immediately.
    """
    assert_outside_user_profile(sandbox_root)
    if not sandbox_root.is_dir():
        raise AclPolicyError(
            f"Sandbox root {sandbox_root} does not exist (must be pre-provisioned by deploy)"
        )

    snap = read_security_snapshot(sandbox_root)
    result = validate_sandbox_root_aces(
        snap.aces,
        dacl_protected=snap.dacl_protected,
        is_reparse_point=snap.is_reparse_point,
        owner_sid=snap.owner_sid,
        trusted_owners=trusted_owners,
    )
    if not result.allowed:
        raise AclPolicyError(
            f"Sandbox root ACL verification failed for {sandbox_root}: {'; '.join(result.reasons)}"
        )
    return snap


def inspect_python_runtime_acl(
    python_exe: Path,
    *,
    required_read_sid: str | None = SID_ALL_APP_PACKAGES,
) -> AclPolicyResult:
    """Inspect the Python runtime directory DACL in read-only mode."""
    assert_outside_user_profile(python_exe)
    runtime_dir = python_exe.parent
    snap = read_security_snapshot(runtime_dir)
    if snap.is_reparse_point:
        raise AclPolicyError(f"Python runtime directory {runtime_dir} must not be a reparse point")
    result = validate_python_runtime_aces(snap.aces, required_read_sid=required_read_sid)
    if not result.allowed:
        raise AclPolicyError(
            f"Python runtime ACL validation failed for {runtime_dir}: {'; '.join(result.reasons)}"
        )
    return result


def apply_execution_acls(work_root: Path, cwd: Path, appcontainer_sid_str: str) -> None:
    """Apply and readback-verify ``work_root:(RX)`` (flags=0) and ``cwd:(OI)(CI)M`` (flags=3)."""
    _grant_sid_ace(work_root, appcontainer_sid_str, FILE_RX_MASK, NO_INHERITANCE)
    _grant_sid_ace(cwd, appcontainer_sid_str, FILE_MODIFY_MASK, OI_CI_FLAGS)

    _, work_aces = read_dacl_aces(work_root)
    work_res = validate_work_root_aces(work_aces, appcontainer_sid_str)
    if not work_res.allowed:
        raise AclPolicyError(
            f"work_root ACL readback failed: {'; '.join(work_res.reasons)}"
        )

    _, cwd_aces = read_dacl_aces(cwd)
    cwd_res = validate_cwd_aces(cwd_aces, appcontainer_sid_str)
    if not cwd_res.allowed:
        raise AclPolicyError(
            f"cwd ACL readback failed: {'; '.join(cwd_res.reasons)}"
        )
