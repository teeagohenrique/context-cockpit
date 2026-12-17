"""Windows AppContainer path derivation and handle-based anti-TOCTOU validation.

Design decisions (validated in the AppContainer spike):
- Derive ``ac_rel = relpath(ac_folder_path, host_localappdata)`` from
  ``userenv.GetAppContainerFolderPath`` (freed via ``CoTaskMemFree``), then
  pre-create ``<sb_localappdata>\\<ac_rel>`` and ``<sb_localappdata>\\<ac_rel>\\Temp``
  inside ``cwd`` so the isolated process has writable AppContainer/Temp storage
  without ever touching host ``LOCALAPPDATA``.
- Create ``work_root`` exclusively via ``os.mkdir`` (never ``exist_ok=True``)
  and reject reparse points (``FILE_ATTRIBUTE_REPARSE_POINT``) on relevant
  components.
- Validate path containment in-process via open OS handles (``CreateFileW`` with
  ``FILE_FLAG_BACKUP_SEMANTICS`` + ``GetFinalPathNameByHandleW``) rather than
  relying solely on ``os.path.realpath``, while acknowledging that handle
  checks are paired with restrictive ACLs to minimize TOCTOU windows.
"""

from __future__ import annotations

import ctypes
import ntpath
import os
from ctypes import wintypes
from pathlib import Path

_FILE_SHARE_ALL = 0x00000001 | 0x00000002 | 0x00000004
_OPEN_EXISTING = 3
_FILE_FLAG_BACKUP_SEMANTICS = 0x02000000
_VOLUME_NAME_DOS = 0x0
_INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
FILE_ATTRIBUTE_REPARSE_POINT = 0x0400
_INVALID_FILE_ATTRIBUTES = 0xFFFFFFFF


class PathContainmentError(RuntimeError):
    """Raised when a path fails AppContainer containment or anti-TOCTOU checks."""


def is_reparse_point_attr(file_attributes: int) -> bool:
    """Return True if ``file_attributes`` has ``FILE_ATTRIBUTE_REPARSE_POINT`` set."""
    return bool(file_attributes & FILE_ATTRIBUTE_REPARSE_POINT)


def normalize_win_extended_path(path: str) -> str:
    """Strip Windows ``\\\\?\\`` or ``\\\\?\\UNC\\`` extended prefixes and normalize."""
    cleaned = path.strip()
    if cleaned.startswith("\\\\?\\UNC\\"):
        cleaned = "\\\\" + cleaned[8:]
    elif cleaned.startswith("\\\\?\\"):
        cleaned = cleaned[4:]
    return ntpath.normpath(cleaned)


def is_path_within_root(target_path: str, root_path: str, *, allow_equal: bool = True) -> bool:
    """Return True if ``target_path`` is contained within ``root_path`` (Windows semantics)."""
    norm_target = ntpath.normcase(normalize_win_extended_path(target_path))
    norm_root = ntpath.normcase(normalize_win_extended_path(root_path))
    try:
        common = ntpath.commonpath([norm_target, norm_root])
    except ValueError:
        return False
    if common != norm_root:
        return False
    return allow_equal or norm_target != norm_root


def derive_ac_rel(ac_folder_path: str, host_localappdata: str) -> str:
    """Derive ``ac_rel`` ensuring ``ac_folder_path`` is strictly inside ``host_localappdata``."""
    norm_ac = normalize_win_extended_path(ac_folder_path)
    norm_host = normalize_win_extended_path(host_localappdata)
    if not is_path_within_root(norm_ac, norm_host, allow_equal=False):
        raise PathContainmentError(
            f"AppContainer folder {ac_folder_path!r} is not strictly inside host LOCALAPPDATA {host_localappdata!r}"
        )
    rel = ntpath.relpath(norm_ac, norm_host)
    if not rel or rel == "." or rel.startswith("..") or ntpath.isabs(rel):
        raise PathContainmentError(f"Unsafe derived AppContainer relative path: {rel!r}")
    return rel


def get_appcontainer_folder_relpath(appcontainer_sid_str: str, host_localappdata: str) -> str:
    """Query ``userenv.GetAppContainerFolderPath`` and derive ``ac_rel``."""
    if os.name != "nt":
        raise PathContainmentError("GetAppContainerFolderPath is only supported on Windows")

    userenv = ctypes.WinDLL("userenv", use_last_error=True)
    ole32 = ctypes.WinDLL("ole32", use_last_error=True)

    p_folder = wintypes.LPWSTR()
    hr = userenv.GetAppContainerFolderPath(appcontainer_sid_str, ctypes.byref(p_folder))
    if hr != 0 or not p_folder.value:
        raise PathContainmentError(
            f"GetAppContainerFolderPath failed for {appcontainer_sid_str}: hr=0x{hr & 0xFFFFFFFF:08x}"
        )
    try:
        ac_folder_path = p_folder.value
    finally:
        ole32.CoTaskMemFree(p_folder)

    return derive_ac_rel(ac_folder_path, host_localappdata)


def assert_not_reparse_point(path: str | Path) -> None:
    """Verify via ``GetFileAttributesW`` that ``path`` is not a reparse point."""
    if os.name != "nt":
        raise PathContainmentError("GetFileAttributesW is only supported on Windows")
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    attrs = kernel32.GetFileAttributesW(str(path))
    if attrs == _INVALID_FILE_ATTRIBUTES:
        raise PathContainmentError(
            f"GetFileAttributesW failed for {path}: winerr={ctypes.get_last_error()}"
        )
    if is_reparse_point_attr(attrs):
        raise PathContainmentError(f"Reparse point rejected at {path}")


def get_final_path_by_handle(path: str | Path) -> str:
    """Open ``path`` and resolve its canonical path via ``GetFinalPathNameByHandleW``."""
    if os.name != "nt":
        raise PathContainmentError("GetFinalPathNameByHandleW is only supported on Windows")

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateFileW.restype = wintypes.HANDLE

    handle = kernel32.CreateFileW(
        str(path),
        0,
        _FILE_SHARE_ALL,
        None,
        _OPEN_EXISTING,
        _FILE_FLAG_BACKUP_SEMANTICS,
        None,
    )
    if handle is None or handle == _INVALID_HANDLE_VALUE:
        raise PathContainmentError(
            f"CreateFileW failed for {path}: winerr={ctypes.get_last_error()}"
        )

    try:
        required = kernel32.GetFinalPathNameByHandleW(handle, None, 0, _VOLUME_NAME_DOS)
        if required == 0:
            raise PathContainmentError(
                f"GetFinalPathNameByHandleW failed for {path}: winerr={ctypes.get_last_error()}"
            )
        buf = ctypes.create_unicode_buffer(required + 1)
        written = kernel32.GetFinalPathNameByHandleW(handle, buf, required + 1, _VOLUME_NAME_DOS)
        if written == 0:
            raise PathContainmentError(
                f"GetFinalPathNameByHandleW read failed for {path}: winerr={ctypes.get_last_error()}"
            )
        return normalize_win_extended_path(buf.value)
    finally:
        kernel32.CloseHandle(handle)


def validate_handle_containment(target: str | Path, root: str | Path, *, allow_equal: bool = True) -> str:
    """Verify via open OS handles and attributes that ``target`` resolves inside ``root``."""
    assert_not_reparse_point(root)
    assert_not_reparse_point(target)
    final_root = get_final_path_by_handle(root)
    final_target = get_final_path_by_handle(target)
    if not is_path_within_root(final_target, final_root, allow_equal=allow_equal):
        raise PathContainmentError(
            f"Anti-TOCTOU containment violation: {final_target!r} escaped root {final_root!r}"
        )
    return final_target


def create_unique_work_root(sandbox_root: Path, run_id: str) -> Path:
    """Create a fresh ``work_root`` exclusively via ``os.mkdir`` (no ``exist_ok``)."""
    work_root = sandbox_root / f"run_{run_id}"
    os.mkdir(work_root)
    validate_handle_containment(work_root, sandbox_root, allow_equal=False)
    return work_root


def prepare_appcontainer_localappdata_dirs(
    cwd: Path,
    sb_localappdata: Path,
    ac_rel: str,
) -> tuple[Path, Path]:
    """Pre-create ``<sb_localappdata>\\<ac_rel>`` and ``Temp`` inside ``cwd`` and verify via handles."""
    if not is_path_within_root(str(sb_localappdata), str(cwd), allow_equal=False):
        raise PathContainmentError(
            f"sb_localappdata {sb_localappdata} must be strictly inside cwd {cwd}"
        )

    ac_dir = sb_localappdata / ac_rel
    ac_temp_dir = ac_dir / "Temp"
    ac_temp_dir.mkdir(parents=True, exist_ok=True)

    validate_handle_containment(sb_localappdata, cwd, allow_equal=False)
    validate_handle_containment(ac_dir, sb_localappdata, allow_equal=False)
    validate_handle_containment(ac_temp_dir, ac_dir, allow_equal=False)
    return ac_dir, ac_temp_dir
