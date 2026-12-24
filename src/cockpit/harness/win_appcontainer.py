"""Windows AppContainer + Job Object isolated process runner.

Design decisions (validated in the AppContainer spike):
- Launches ``python.exe -I`` (``lpApplicationName = python_exe``) inside a
  0-capability AppContainer profile via ``STARTUPINFOEXW``
  (``PROC_THREAD_ATTRIBUTE_SECURITY_CAPABILITIES``).
- Fails closed if sandbox root verification, Python runtime ACL inspection,
  profile identity, environment serialization, or handle containment fails.
- Creates the process suspended (``CREATE_NO_WINDOW | CREATE_SUSPENDED |
  EXTENDED_STARTUPINFO_PRESENT | CREATE_UNICODE_ENVIRONMENT``) with an explicit
  ``python_appcontainer_v1`` UTF-16LE environment block, assigns it to a Job
  Object with ``JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`` (and optional justified
  process/memory limits) *before* ``ResumeThread``.
- Drains stdout/stderr pipes with a hard ``max_output_bytes`` cap (setting
  ``output_truncated`` without OOM) and ``is_alive()`` checks.
- On ``WAIT_OBJECT_0``: reads ``GetExitCodeProcess`` and closes ``pi.hThread``
  and ``pi.hProcess`` *before* polling ``ActiveProcesses == 0``. On
  ``WAIT_TIMEOUT`` or error: terminates the job/process and waits for exit
  before closing handles.
- Preserves explicit per-phase states (creation, identity, environment,
  filesystem, network, termination, cleanup) so ``termination_unconfirmed`` is
  never promoted to success by subsequent cleanup, and network isolation is
  never claimed globally from a single probe.
"""

from __future__ import annotations

import ctypes
import os
import shutil
import stat
import subprocess
import sys
import threading
import time
import uuid
from collections.abc import Callable, Sequence
from ctypes import wintypes
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from cockpit.harness.env_contract import build_minimal_env_block
from cockpit.harness.win_acl import (
    SID_ALL_APP_PACKAGES,
    apply_execution_acls,
    inspect_python_runtime_acl,
    verify_sandbox_root,
)
from cockpit.harness.win_paths import (
    create_unique_work_root,
    get_appcontainer_folder_relpath,
    prepare_appcontainer_localappdata_dirs,
    validate_handle_containment,
)

DEFAULT_SANDBOX_ROOT = Path(r"C:\ProgramData\CockpitSandbox")
ENV_SANDBOX_ROOT = "COCKPIT_SANDBOX_ROOT"
ENV_PYTHON_EXE = "COCKPIT_PYTHON_EXE"

# Process creation & Job Object constants
CREATE_SUSPENDED = 0x00000004
CREATE_UNICODE_ENVIRONMENT = 0x00000400
EXTENDED_STARTUPINFO_PRESENT = 0x00080000
CREATE_NO_WINDOW = 0x08000000

STARTF_USESTDHANDLES = 0x00000100
HANDLE_FLAG_INHERIT = 0x00000001

PROC_THREAD_ATTRIBUTE_HANDLE_LIST = 0x00020002
PROC_THREAD_ATTRIBUTE_SECURITY_CAPABILITIES = 0x00020009

JOB_OBJECT_LIMIT_ACTIVE_PROCESS = 0x00000008
JOB_OBJECT_LIMIT_PROCESS_MEMORY = 0x00000100
JOB_OBJECT_LIMIT_JOB_MEMORY = 0x00000200
JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000

JobObjectBasicAccountingInformation = 1
JobObjectExtendedLimitInformation = 9

WAIT_OBJECT_0 = 0x00000000
WAIT_TIMEOUT = 0x00000102
_TERMINATE_WAIT_MS = 3000

TOKEN_QUERY = 0x0008
TokenIsAppContainer = 29
TokenCapabilities = 30
ERROR_INSUFFICIENT_BUFFER = 122


class TerminationState(StrEnum):
    """Contrato 3 termination proof states."""

    TERMINATION_CONFIRMED = "termination_confirmed"
    TERMINATION_UNCONFIRMED = "termination_unconfirmed"


class PhaseStatus(StrEnum):
    """Explicit verification state for each harness execution phase."""

    PENDING = "pending"
    VERIFIED = "verified"
    FAILED = "failed"
    UNCONFIRMED = "unconfirmed"
    NOT_APPLICABLE = "not_applicable"


class AppContainerExecutionError(RuntimeError):
    """Raised when AppContainer setup or Win32 process launch fails."""


@dataclass(frozen=True)
class ExecutionEvidence:
    """Per-phase evidence states preserved in ``AppContainerResult``."""

    creation: PhaseStatus = PhaseStatus.PENDING
    identity: PhaseStatus = PhaseStatus.PENDING
    environment: PhaseStatus = PhaseStatus.PENDING
    filesystem: PhaseStatus = PhaseStatus.PENDING
    network: PhaseStatus = PhaseStatus.NOT_APPLICABLE
    termination: TerminationState = TerminationState.TERMINATION_UNCONFIRMED
    cleanup: PhaseStatus = PhaseStatus.PENDING
    capability_count: int | None = None
    token_capability_count: int | None = None
    token_is_app_container: bool | None = None


@dataclass(frozen=True)
class AppContainerConfig:
    """Configuration for a single isolated AppContainer Python execution.

    ``active_process_limit`` defaults to ``None`` (relying on
    ``JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`` as validated in spike v6c); if set,
    it must be ``>= 4`` to accommodate ``python.exe``, ``conhost``, and runtime
    helper processes.
    """

    python_exe: Path
    sandbox_root: Path = DEFAULT_SANDBOX_ROOT
    profile_name: str | None = None
    display_name: str = "CockpitSandboxRunner"
    description: str = "Cockpit isolated AppContainer execution profile"
    timeout_seconds: float = 30.0
    max_output_bytes: int = 1024 * 1024
    active_process_limit: int | None = None
    process_memory_limit_bytes: int | None = None
    job_memory_limit_bytes: int | None = None
    required_runtime_read_sid: str | None = SID_ALL_APP_PACKAGES
    use_host_localappdata_for_env: bool = False
    poll_interval_seconds: float = 0.05
    poll_timeout_seconds: float = 5.0

    def __post_init__(self) -> None:
        if self.max_output_bytes <= 0:
            raise ValueError("max_output_bytes must be positive")
        if self.active_process_limit is not None and self.active_process_limit < 4:
            raise ValueError(
                "active_process_limit must be >= 4 (python.exe + conhost + runtime helpers) or None"
            )


@dataclass(frozen=True)
class AppContainerResult:
    """Result of an isolated AppContainer execution."""

    exit_code: int | None
    stdout: str
    stderr: str
    output_truncated: bool
    timed_out: bool
    termination_state: TerminationState
    evidence: ExecutionEvidence
    cleanup_errors: tuple[str, ...]
    profile_name: str
    work_root: Path
    cwd: Path

    @property
    def termination_confirmed(self) -> bool:
        """Return True iff Contrato 3 process-tree termination is confirmed."""
        return self.termination_state == TerminationState.TERMINATION_CONFIRMED

    @property
    def capability_count(self) -> int | None:
        """Return configured ``SECURITY_CAPABILITIES.CapabilityCount`` from ``ExecutionEvidence``."""
        return self.evidence.capability_count

    @property
    def token_capability_count(self) -> int | None:
        """Return inspected ``TOKEN_GROUPS.GroupCount`` from ``ExecutionEvidence``."""
        return self.evidence.token_capability_count

    @property
    def token_is_app_container(self) -> bool | None:
        """Return inspected ``TokenIsAppContainer`` identity from ``ExecutionEvidence``."""
        return self.evidence.token_is_app_container

    @property
    def succeeded(self) -> bool:
        """Return True only when all phases and termination are confirmed and exit_code == 0."""
        return (
            self.termination_confirmed
            and not self.timed_out
            and self.exit_code == 0
            and self.evidence.creation == PhaseStatus.VERIFIED
            and self.evidence.identity == PhaseStatus.VERIFIED
            and self.evidence.environment == PhaseStatus.VERIFIED
            and self.evidence.filesystem == PhaseStatus.VERIFIED
            and self.evidence.cleanup == PhaseStatus.VERIFIED
            and self.evidence.capability_count in (None, 0)
            and self.evidence.token_capability_count in (None, 0)
            and not self.cleanup_errors
        )


def resolve_env_localappdata(
    host_localappdata: str,
    sb_localappdata: Path,
    *,
    use_host_localappdata_for_env: bool = False,
) -> str:
    """Return the ``LOCALAPPDATA`` value for the child environment block.

    Defaults to ``sb_localappdata`` (``<cwd>\\_sb_localappdata``) so AppContainer
    rewrites child paths inside the sandbox rather than leaking host profile.
    """
    return host_localappdata if use_host_localappdata_for_env else str(sb_localappdata)


def resolve_harness_paths_from_env(
    *,
    default_python_exe: Path | None = None,
) -> tuple[Path, Path | None]:
    """Resolve ``sandbox_root`` and optional ``python_exe`` from environment overrides."""
    raw_root = (os.environ.get(ENV_SANDBOX_ROOT) or "").strip()
    sandbox_root = Path(raw_root) if raw_root else DEFAULT_SANDBOX_ROOT
    raw_py = (os.environ.get(ENV_PYTHON_EXE) or "").strip()
    python_exe = Path(raw_py) if raw_py else default_python_exe
    return sandbox_root, python_exe


def append_bounded_chunk(
    chunks: list[bytes],
    total_bytes: int,
    chunk: bytes,
    max_bytes: int,
) -> tuple[int, bool]:
    """Append ``chunk`` up to ``max_bytes``, returning ``(new_total, truncated)``."""
    if max_bytes <= 0:
        return total_bytes, bool(chunk)
    remaining = max_bytes - total_bytes
    if remaining <= 0:
        return total_bytes, bool(chunk)
    if len(chunk) > remaining:
        chunks.append(chunk[:remaining])
        return max_bytes, True
    chunks.append(chunk)
    return total_bytes + len(chunk), False


class _SECURITY_ATTRIBUTES(ctypes.Structure):
    _fields_ = [
        ("nLength", wintypes.DWORD),
        ("lpSecurityDescriptor", ctypes.c_void_p),
        ("bInheritHandle", wintypes.BOOL),
    ]


class _SECURITY_CAPABILITIES(ctypes.Structure):
    _fields_ = [
        ("AppContainerSid", ctypes.c_void_p),
        ("Capabilities", ctypes.c_void_p),
        ("CapabilityCount", wintypes.DWORD),
        ("Reserved", wintypes.DWORD),
    ]


class _SID_AND_ATTRIBUTES(ctypes.Structure):
    _fields_ = [
        ("Sid", ctypes.c_void_p),
        ("Attributes", wintypes.DWORD),
    ]


class _TOKEN_GROUPS(ctypes.Structure):
    _fields_ = [
        ("GroupCount", wintypes.DWORD),
        ("Groups", _SID_AND_ATTRIBUTES * 1),
    ]


class _STARTUPINFOW(ctypes.Structure):
    _fields_ = [
        ("cb", wintypes.DWORD),
        ("lpReserved", wintypes.LPWSTR),
        ("lpDesktop", wintypes.LPWSTR),
        ("lpTitle", wintypes.LPWSTR),
        ("dwX", wintypes.DWORD),
        ("dwY", wintypes.DWORD),
        ("dwXSize", wintypes.DWORD),
        ("dwYSize", wintypes.DWORD),
        ("dwXCountChars", wintypes.DWORD),
        ("dwYCountChars", wintypes.DWORD),
        ("dwFillAttribute", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("wShowWindow", wintypes.WORD),
        ("cbReserved2", wintypes.WORD),
        ("lpReserved2", ctypes.POINTER(wintypes.BYTE)),
        ("hStdInput", wintypes.HANDLE),
        ("hStdOutput", wintypes.HANDLE),
        ("hStdError", wintypes.HANDLE),
    ]


class _STARTUPINFOEXW(ctypes.Structure):
    _fields_ = [
        ("StartupInfo", _STARTUPINFOW),
        ("lpAttributeList", ctypes.c_void_p),
    ]


class _PROCESS_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("hProcess", wintypes.HANDLE),
        ("hThread", wintypes.HANDLE),
        ("dwProcessId", wintypes.DWORD),
        ("dwThreadId", wintypes.DWORD),
    ]


class _JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", wintypes.LARGE_INTEGER),
        ("PerJobUserTimeLimit", wintypes.LARGE_INTEGER),
        ("LimitFlags", wintypes.DWORD),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", wintypes.DWORD),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", wintypes.DWORD),
        ("SchedulingClass", wintypes.DWORD),
    ]


class _IO_COUNTERS(ctypes.Structure):
    _fields_ = [
        ("ReadOperationCount", ctypes.c_uint64),
        ("WriteOperationCount", ctypes.c_uint64),
        ("OtherOperationCount", ctypes.c_uint64),
        ("ReadTransferCount", ctypes.c_uint64),
        ("WriteTransferCount", ctypes.c_uint64),
        ("OtherTransferCount", ctypes.c_uint64),
    ]


class _JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", _JOBOBJECT_BASIC_LIMIT_INFORMATION),
        ("IoInfo", _IO_COUNTERS),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


class _JOBOBJECT_BASIC_ACCOUNTING_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("TotalUserTime", wintypes.LARGE_INTEGER),
        ("TotalKernelTime", wintypes.LARGE_INTEGER),
        ("ThisPeriodTotalUserTime", wintypes.LARGE_INTEGER),
        ("ThisPeriodTotalKernelTime", wintypes.LARGE_INTEGER),
        ("TotalPageFaultCount", wintypes.DWORD),
        ("TotalProcesses", wintypes.DWORD),
        ("ActiveProcesses", wintypes.DWORD),
        ("TotalTerminatedProcesses", wintypes.DWORD),
    ]


def _read_pipe_bounded(
    kernel32: ctypes.WinDLL,
    pipe_handle: int,
    chunks: list[bytes],
    max_bytes: int,
    state: dict[str, int | bool],
) -> None:
    """Drain an anonymous pipe up to ``max_bytes`` without OOM."""
    buf = ctypes.create_string_buffer(4096)
    bytes_read = wintypes.DWORD()
    total = 0
    truncated = False
    while True:
        ok = kernel32.ReadFile(pipe_handle, buf, len(buf), ctypes.byref(bytes_read), None)
        if not ok or bytes_read.value == 0:
            break
        total, chunk_trunc = append_bounded_chunk(
            chunks, total, buf.raw[: bytes_read.value], max_bytes
        )
        if chunk_trunc:
            truncated = True
    state["total"] = total
    state["truncated"] = truncated


def _close_handle_safe(kernel32: ctypes.WinDLL, handle: int | None) -> None:
    if handle:
        kernel32.CloseHandle(handle)


def _create_inheritable_pipe(kernel32: ctypes.WinDLL) -> tuple[int, int]:
    """Create a pipe whose write end is inheritable and read end is non-inheritable."""
    sa = _SECURITY_ATTRIBUTES()
    sa.nLength = ctypes.sizeof(_SECURITY_ATTRIBUTES)
    sa.lpSecurityDescriptor = None
    sa.bInheritHandle = True

    read_h = wintypes.HANDLE()
    write_h = wintypes.HANDLE()
    if not kernel32.CreatePipe(ctypes.byref(read_h), ctypes.byref(write_h), ctypes.byref(sa), 0):
        raise AppContainerExecutionError(f"CreatePipe failed: winerr={ctypes.get_last_error()}")

    if not kernel32.SetHandleInformation(read_h, HANDLE_FLAG_INHERIT, 0):
        _close_handle_safe(kernel32, read_h.value)
        _close_handle_safe(kernel32, write_h.value)
        raise AppContainerExecutionError(
            f"SetHandleInformation failed: winerr={ctypes.get_last_error()}"
        )

    return int(read_h.value), int(write_h.value)


_TRANSIENT_CLEANUP_WINERRORS = frozenset({5, 32, 33, 145})
_NON_CHMOD_WINERRORS = frozenset({32, 33, 145})
_CLEANUP_BACKOFF_DELAYS: tuple[float, ...] = (0.05, 0.1, 0.2, 0.4, 0.8)
_CLEANUP_MAX_WAIT_SECONDS = 2.5
_JOB_DRAIN_CLEANUP_TIMEOUT_SECONDS = 1.0
_JOB_DRAIN_CLEANUP_INTERVAL_SECONDS = 0.05
_FILE_ATTRIBUTE_REPARSE_POINT = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x0400)


def _is_reparse_point_no_follow(path: str | Path) -> bool:
    """Return True if ``path`` is a symlink, junction, or Win32 reparse point."""
    raw = os.fspath(path)
    if os.path.islink(raw):
        return True
    isjunction_fn = getattr(os.path, "isjunction", None)
    if callable(isjunction_fn) and isjunction_fn(raw):
        return True
    try:
        st = os.lstat(raw)
    except OSError:
        return True
    attrs = getattr(st, "st_file_attributes", 0)
    return bool(attrs & _FILE_ATTRIBUTE_REPARSE_POINT)


def _verify_contained_regular_or_dir_no_follow(work_root: Path, target: str | Path) -> int | None:
    """Verify ``target`` is strictly inside ``work_root`` without traversing reparse points.

    Returns ``st_mode`` from a single leaf ``os.lstat`` on success, or ``None`` if rejected.
    Note: On Windows, ``os.chmod`` lacks ``dir_fd``/``follow_symlinks=False``, so a
    residual TOCTOU window exists if an external/un-drained process mutates the path
    between this check and ``os.chmod``; Job Object drain runs prior to cleanup to
    minimize this window.
    """
    root_abs = os.path.abspath(os.fspath(work_root))
    target_abs = os.path.abspath(os.fspath(target))
    root_norm = os.path.normcase(root_abs)
    target_norm = os.path.normcase(target_abs)
    try:
        if os.path.commonpath([root_norm, target_norm]) != root_norm:
            return None
    except ValueError:
        return None
    if target_norm == root_norm:
        return None
    if _is_reparse_point_no_follow(root_abs):
        return None

    rel = os.path.relpath(target_abs, root_abs)
    parts = Path(rel).parts
    if not parts or any(part in ("", ".", "..") for part in parts):
        return None

    cur = Path(root_abs)
    for part in parts[:-1]:
        cur = cur / part
        if _is_reparse_point_no_follow(cur):
            return None

    # Leaf check in a single lstat + islink/isjunction verification
    if os.path.islink(target_abs):
        return None
    isjunction_fn = getattr(os.path, "isjunction", None)
    if callable(isjunction_fn) and isjunction_fn(target_abs):
        return None
    try:
        st = os.lstat(target_abs)
    except OSError:
        return None
    if getattr(st, "st_file_attributes", 0) & _FILE_ATTRIBUTE_REPARSE_POINT:
        return None
    if stat.S_ISREG(st.st_mode) or stat.S_ISDIR(st.st_mode):
        return st.st_mode
    return None


def _make_safe_readonly_onexc(work_root: Path) -> Callable[[Callable[..., object], str, BaseException], None]:
    """Create a ``shutil.rmtree(..., onexc=...)`` handler for read-only entries inside ``work_root``."""

    def _onexc(func: Callable[..., object], path: str, exc: BaseException) -> None:
        if not isinstance(exc, PermissionError):
            raise exc
        if getattr(exc, "winerror", None) in _NON_CHMOD_WINERRORS:
            raise exc
        st_mode = _verify_contained_regular_or_dir_no_follow(work_root, path)
        if st_mode is None:
            raise exc
        try:
            os.chmod(path, st_mode | stat.S_IWUSR)
        except OSError:
            raise exc from None
        func(path)

    return _onexc


def _rmtree_with_retry(
    work_root: Path,
    *,
    delays: Sequence[float] = _CLEANUP_BACKOFF_DELAYS,
    max_wait_seconds: float = _CLEANUP_MAX_WAIT_SECONDS,
    sleep_fn: Callable[[float], None] = time.sleep,
    monotonic_fn: Callable[[], float] = time.monotonic,
    rmtree_fn: Callable[..., None] = shutil.rmtree,
) -> None:
    """Remove ``work_root`` with bounded retry/backoff on transient Win32 sharing/lock errors."""
    if not work_root.exists() and not os.path.lexists(work_root):
        return

    onexc_handler = _make_safe_readonly_onexc(work_root)
    if rmtree_fn is shutil.rmtree and sys.version_info < (3, 12):
        rmtree_kwargs: dict[str, object] = {
            "onerror": lambda func, path, exc_info: onexc_handler(func, path, exc_info[1])
        }
    else:
        rmtree_kwargs = {"onexc": onexc_handler}
    start = monotonic_fn()
    max_attempts = len(delays) + 1

    for attempt in range(max_attempts):
        try:
            rmtree_fn(work_root, **rmtree_kwargs)
            return
        except FileNotFoundError:
            return
        except OSError as exc:
            winerr = getattr(exc, "winerror", None)
            if winerr not in _TRANSIENT_CLEANUP_WINERRORS or attempt >= len(delays):
                raise
            elapsed = monotonic_fn() - start
            remaining = max_wait_seconds - elapsed
            if remaining <= 0:
                raise
            delay = min(delays[attempt], remaining)
            if delay > 0:
                sleep_fn(delay)


def _inspect_process_token_capability_count(
    advapi32: ctypes.WinDLL,
    kernel32: ctypes.WinDLL,
    h_process: int,
) -> int:
    """Open the suspended child's token and return ``TOKEN_GROUPS.GroupCount``."""
    h_token = wintypes.HANDLE()
    if not advapi32.OpenProcessToken(h_process, TOKEN_QUERY, ctypes.byref(h_token)):
        raise AppContainerExecutionError(
            f"OpenProcessToken failed: winerr={ctypes.get_last_error()}"
        )
    token_handle = int(h_token.value or 0)
    if not token_handle:
        raise AppContainerExecutionError("OpenProcessToken returned null handle")
    try:
        ret_len = wintypes.DWORD(0)
        advapi32.GetTokenInformation(
            token_handle,
            TokenCapabilities,
            None,
            0,
            ctypes.byref(ret_len),
        )
        last_err = ctypes.get_last_error()
        if ret_len.value < ctypes.sizeof(wintypes.DWORD):
            raise AppContainerExecutionError(
                f"GetTokenInformation(TokenCapabilities) size probe failed: "
                f"winerr={last_err}, ret_len={ret_len.value}"
            )
        buf = ctypes.create_string_buffer(ret_len.value)
        actual_len = wintypes.DWORD(0)
        if not advapi32.GetTokenInformation(
            token_handle,
            TokenCapabilities,
            buf,
            ret_len.value,
            ctypes.byref(actual_len),
        ):
            raise AppContainerExecutionError(
                f"GetTokenInformation(TokenCapabilities) failed: winerr={ctypes.get_last_error()}"
            )
        if actual_len.value < ctypes.sizeof(wintypes.DWORD):
            raise AppContainerExecutionError(
                f"GetTokenInformation(TokenCapabilities) returned truncated buffer: "
                f"{actual_len.value}"
            )
        if len(buf) >= ctypes.sizeof(_TOKEN_GROUPS):
            return int(_TOKEN_GROUPS.from_buffer(buf).GroupCount)
        return int(wintypes.DWORD.from_buffer(buf).value)
    finally:
        _close_handle_safe(kernel32, token_handle)


def _inspect_process_token_is_app_container(
    advapi32: ctypes.WinDLL,
    kernel32: ctypes.WinDLL,
    h_process: int,
) -> bool:
    """Open the suspended child's token and return its ``TokenIsAppContainer`` identity.

    Enforces the Win32 probe contract: the size probe must return FALSE with
    ``LastError == ERROR_INSUFFICIENT_BUFFER`` and an exact DWORD
    ``ReturnLength``. The effective read must return TRUE with an exact DWORD
    ``ReturnLength`` and a DWORD value of exactly 1. Returns ``True`` only when
    every condition is satisfied.
    """
    h_token = wintypes.HANDLE()
    if not advapi32.OpenProcessToken(h_process, TOKEN_QUERY, ctypes.byref(h_token)):
        raise AppContainerExecutionError(
            f"OpenProcessToken failed: winerr={ctypes.get_last_error()}"
        )
    token_handle = int(h_token.value or 0)
    if not token_handle:
        raise AppContainerExecutionError("OpenProcessToken returned null handle")
    try:
        ret_len = wintypes.DWORD(0)
        probe_ok = advapi32.GetTokenInformation(
            token_handle,
            TokenIsAppContainer,
            None,
            0,
            ctypes.byref(ret_len),
        )
        last_err = ctypes.get_last_error()
        if (
            probe_ok
            or last_err != ERROR_INSUFFICIENT_BUFFER
            or ret_len.value != ctypes.sizeof(wintypes.DWORD)
        ):
            raise AppContainerExecutionError(
                "GetTokenInformation(TokenIsAppContainer) size probe failed: "
                f"ok={probe_ok}, winerr={last_err}, ret_len={ret_len.value}, "
                f"expected_winerr={ERROR_INSUFFICIENT_BUFFER}, "
                f"expected_ret_len={ctypes.sizeof(wintypes.DWORD)}"
            )
        buf = ctypes.create_string_buffer(ret_len.value)
        actual_len = wintypes.DWORD(0)
        if not advapi32.GetTokenInformation(
            token_handle,
            TokenIsAppContainer,
            buf,
            ret_len.value,
            ctypes.byref(actual_len),
        ):
            raise AppContainerExecutionError(
                f"GetTokenInformation(TokenIsAppContainer) failed: winerr={ctypes.get_last_error()}"
            )
        if actual_len.value != ctypes.sizeof(wintypes.DWORD):
            raise AppContainerExecutionError(
                f"GetTokenInformation(TokenIsAppContainer) returned unexpected length: "
                f"actual_len={actual_len.value}, "
                f"expected={ctypes.sizeof(wintypes.DWORD)}"
            )
        app_container_value = int(wintypes.DWORD.from_buffer(buf).value)
        if app_container_value != 1:
            raise AppContainerExecutionError(
                f"GetTokenInformation(TokenIsAppContainer) returned unexpected value: "
                f"value={app_container_value}, expected=1"
            )
        return True
    finally:
        _close_handle_safe(kernel32, token_handle)


def _poll_job_drained(
    kernel32: ctypes.WinDLL,
    h_job: int,
    *,
    poll_interval_seconds: float,
    poll_timeout_seconds: float,
) -> bool:
    """Poll ``ActiveProcesses == 0`` on ``h_job`` until drained or timeout."""
    deadline = time.monotonic() + poll_timeout_seconds
    info = _JOBOBJECT_BASIC_ACCOUNTING_INFORMATION()
    ret_len = wintypes.DWORD()
    while True:
        ok = kernel32.QueryInformationJobObject(
            h_job,
            JobObjectBasicAccountingInformation,
            ctypes.byref(info),
            ctypes.sizeof(info),
            ctypes.byref(ret_len),
        )
        if not ok:
            return False
        if info.ActiveProcesses == 0:
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(poll_interval_seconds)


def run_python_in_appcontainer(
    config: AppContainerConfig,
    python_args: Sequence[str],
    *,
    working_subdir: str | None = None,
    pre_execution_hook: Callable[[Path], None] | None = None,
    post_execution_hook: Callable[[Path, AppContainerResult], None] | None = None,
) -> AppContainerResult:
    """Execute ``python.exe -I <python_args>`` inside a 0-capability AppContainer."""
    if os.name != "nt":
        raise AppContainerExecutionError("AppContainer runner is only supported on Windows")
    if working_subdir is not None and (
        not working_subdir
        or working_subdir in {".", "..", "_sb_localappdata"}
        or "/" in working_subdir
        or "\\" in working_subdir
        or ":" in working_subdir
        or "\x00" in working_subdir
        or Path(working_subdir).is_absolute()
    ):
        raise AppContainerExecutionError(f"Invalid working_subdir: {working_subdir!r}")

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    userenv = ctypes.WinDLL("userenv", use_last_error=True)

    # 1. Fail-closed verification of pre-provisioned sandbox root & Python runtime ACL.
    verify_sandbox_root(config.sandbox_root)
    inspect_python_runtime_acl(
        config.python_exe,
        required_read_sid=config.required_runtime_read_sid,
    )

    run_id = uuid.uuid4().hex[:12]
    profile_name = config.profile_name or f"cockpit.ac.{run_id}"
    work_root = create_unique_work_root(config.sandbox_root, run_id)
    cwd = work_root / "cwd"
    sb_localappdata = cwd / "_sb_localappdata"
    os.mkdir(cwd)
    os.mkdir(sb_localappdata)
    validate_handle_containment(cwd, work_root, allow_equal=False)
    process_cwd = cwd / working_subdir if working_subdir is not None else cwd

    host_localappdata = os.environ.get("LOCALAPPDATA", "")
    if not host_localappdata:
        raise AppContainerExecutionError("Host LOCALAPPDATA environment variable is required")

    ac_sid = ctypes.c_void_p()
    h_job: int | None = None
    attr_buf: ctypes.Array[ctypes.c_char] | None = None
    attr_initialized = False
    stdout_read: int | None = None
    stdout_write: int | None = None
    stderr_read: int | None = None
    stderr_write: int | None = None
    h_process: int | None = None
    h_thread: int | None = None
    process_started = False
    job_drained = False
    pipes_drained = False
    post_term_drain_attempted = False
    cleanup_errors: list[str] = []

    exit_code: int | None = None
    stdout_text = ""
    stderr_text = ""
    output_truncated = False
    timed_out = False
    termination_state = TerminationState.TERMINATION_UNCONFIRMED

    creation_status = PhaseStatus.PENDING
    identity_status = PhaseStatus.PENDING
    env_status = PhaseStatus.PENDING
    fs_status = PhaseStatus.PENDING
    cleanup_status = PhaseStatus.PENDING

    configured_cap_count: int | None = None
    token_cap_count: int | None = None
    token_is_app_container_value: bool | None = None
    try:
        # 2. Create 0-capability AppContainer profile.
        hr = userenv.CreateAppContainerProfile(
            profile_name,
            config.display_name,
            config.description,
            None,
            0,
            ctypes.byref(ac_sid),
        )
        if hr != 0 or not ac_sid.value:
            identity_status = PhaseStatus.FAILED
            raise AppContainerExecutionError(
                f"CreateAppContainerProfile failed: hr=0x{hr & 0xFFFFFFFF:08x}"
            )

        p_sid_str = wintypes.LPWSTR()
        if not advapi32.ConvertSidToStringSidW(ac_sid, ctypes.byref(p_sid_str)):
            identity_status = PhaseStatus.FAILED
            raise AppContainerExecutionError(
                f"ConvertSidToStringSidW failed: winerr={ctypes.get_last_error()}"
            )
        try:
            ac_sid_str = p_sid_str.value or ""
        finally:
            kernel32.LocalFree(p_sid_str)
        identity_status = PhaseStatus.VERIFIED

        # 3. Apply work_root:(RX) flags=0, cwd:(OI)(CI)M flags=3, and pre-create AC dirs.
        apply_execution_acls(work_root, cwd, ac_sid_str)
        ac_rel = get_appcontainer_folder_relpath(ac_sid_str, host_localappdata)
        _, ac_temp_dir = prepare_appcontainer_localappdata_dirs(cwd, sb_localappdata, ac_rel)
        fs_status = PhaseStatus.VERIFIED

        if pre_execution_hook is not None:
            pre_execution_hook(process_cwd)
        if working_subdir is not None:
            if not process_cwd.exists():
                os.mkdir(process_cwd)
            validate_handle_containment(process_cwd, cwd, allow_equal=False)

        # 4. Build minimal 10-key UTF-16LE environment block (python_appcontainer_v1).
        system_root = os.environ.get("SYSTEMROOT", r"C:\Windows")
        proc_arch = os.environ.get("PROCESSOR_ARCHITECTURE", "AMD64")
        env_localappdata = resolve_env_localappdata(
            host_localappdata,
            sb_localappdata,
            use_host_localappdata_for_env=config.use_host_localappdata_for_env,
        )
        _, env_bytes = build_minimal_env_block(
            localappdata=env_localappdata,
            sandbox_temp=str(ac_temp_dir),
            system_root=system_root,
            processor_architecture=proc_arch,
            python_runtime_dir=str(config.python_exe.parent),
        )
        env_buf = ctypes.create_string_buffer(env_bytes, len(env_bytes))
        env_status = PhaseStatus.VERIFIED

        # 5. Create Job Object with KILL_ON_JOB_CLOSE (+ optional justified limits).
        h_job_raw = kernel32.CreateJobObjectW(None, None)
        if not h_job_raw:
            raise AppContainerExecutionError(
                f"CreateJobObjectW failed: winerr={ctypes.get_last_error()}"
            )
        h_job = int(h_job_raw)

        limits = _JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
        limit_flags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if config.active_process_limit is not None:
            limit_flags |= JOB_OBJECT_LIMIT_ACTIVE_PROCESS
            limits.BasicLimitInformation.ActiveProcessLimit = config.active_process_limit
        if config.process_memory_limit_bytes is not None:
            limit_flags |= JOB_OBJECT_LIMIT_PROCESS_MEMORY
            limits.ProcessMemoryLimit = config.process_memory_limit_bytes
        if config.job_memory_limit_bytes is not None:
            limit_flags |= JOB_OBJECT_LIMIT_JOB_MEMORY
            limits.JobMemoryLimit = config.job_memory_limit_bytes
        limits.BasicLimitInformation.LimitFlags = limit_flags

        if not kernel32.SetInformationJobObject(
            h_job,
            JobObjectExtendedLimitInformation,
            ctypes.byref(limits),
            ctypes.sizeof(limits),
        ):
            raise AppContainerExecutionError(
                f"SetInformationJobObject failed: winerr={ctypes.get_last_error()}"
            )

        # 6. Prepare pipes and STARTUPINFOEXW with 0-capability SECURITY_CAPABILITIES
        #    and explicit HANDLE_LIST (worker does not inherit stdin or parent handles).
        stdout_read, stdout_write = _create_inheritable_pipe(kernel32)
        stderr_read, stderr_write = _create_inheritable_pipe(kernel32)

        attr_size = ctypes.c_size_t(0)
        kernel32.InitializeProcThreadAttributeList(None, 2, 0, ctypes.byref(attr_size))
        attr_buf = ctypes.create_string_buffer(attr_size.value)
        if not kernel32.InitializeProcThreadAttributeList(
            attr_buf, 2, 0, ctypes.byref(attr_size)
        ):
            raise AppContainerExecutionError(
                f"InitializeProcThreadAttributeList failed: winerr={ctypes.get_last_error()}"
            )
        attr_initialized = True

        sec_caps = _SECURITY_CAPABILITIES()
        sec_caps.AppContainerSid = ac_sid.value
        sec_caps.Capabilities = None
        sec_caps.CapabilityCount = 0
        sec_caps.Reserved = 0

        if not kernel32.UpdateProcThreadAttribute(
            attr_buf,
            0,
            PROC_THREAD_ATTRIBUTE_SECURITY_CAPABILITIES,
            ctypes.byref(sec_caps),
            ctypes.sizeof(sec_caps),
            None,
            None,
        ):
            raise AppContainerExecutionError(
                f"UpdateProcThreadAttribute(SECURITY_CAPABILITIES) failed: winerr={ctypes.get_last_error()}"
            )

        handle_list = (wintypes.HANDLE * 2)(stdout_write, stderr_write)
        if not kernel32.UpdateProcThreadAttribute(
            attr_buf,
            0,
            PROC_THREAD_ATTRIBUTE_HANDLE_LIST,
            ctypes.byref(handle_list),
            ctypes.sizeof(handle_list),
            None,
            None,
        ):
            raise AppContainerExecutionError(
                f"UpdateProcThreadAttribute(HANDLE_LIST) failed: winerr={ctypes.get_last_error()}"
            )

        si = _STARTUPINFOEXW()
        si.StartupInfo.cb = ctypes.sizeof(_STARTUPINFOEXW)
        si.StartupInfo.dwFlags = STARTF_USESTDHANDLES
        si.StartupInfo.hStdInput = None
        si.StartupInfo.hStdOutput = stdout_write
        si.StartupInfo.hStdError = stderr_write
        si.lpAttributeList = ctypes.cast(attr_buf, ctypes.c_void_p).value

        pi = _PROCESS_INFORMATION()
        cmd_line = subprocess.list2cmdline([str(config.python_exe), "-I", *python_args])
        creation_flags = (
            CREATE_NO_WINDOW
            | CREATE_SUSPENDED
            | EXTENDED_STARTUPINFO_PRESENT
            | CREATE_UNICODE_ENVIRONMENT
        )

        ok = kernel32.CreateProcessW(
            str(config.python_exe),
            cmd_line,
            None,
            None,
            True,
            creation_flags,
            env_buf,
            str(process_cwd),
            ctypes.byref(si),
            ctypes.byref(pi),
        )
        if not ok:
            creation_status = PhaseStatus.FAILED
            raise AppContainerExecutionError(
                f"CreateProcessW failed: winerr={ctypes.get_last_error()}"
            )

        h_process = int(pi.hProcess)
        h_thread = int(pi.hThread)
        process_started = True

        _close_handle_safe(kernel32, stdout_write)
        stdout_write = None
        _close_handle_safe(kernel32, stderr_write)
        stderr_write = None

        # 7. Assign to Job Object BEFORE ResumeThread.
        if not kernel32.AssignProcessToJobObject(h_job, h_process):
            kernel32.TerminateProcess(h_process, 1)
            kernel32.WaitForSingleObject(h_process, _TERMINATE_WAIT_MS)
            creation_status = PhaseStatus.FAILED
            raise AppContainerExecutionError(
                f"AssignProcessToJobObject failed: winerr={ctypes.get_last_error()}"
            )
        creation_status = PhaseStatus.VERIFIED

        # 7b. Verify configured and real kernel token capabilities while suspended.
        configured_cap_count = int(sec_caps.CapabilityCount)
        if configured_cap_count != 0 or sec_caps.Capabilities is not None:
            if not kernel32.TerminateJobObject(h_job, 1):
                kernel32.TerminateProcess(h_process, 1)
            kernel32.WaitForSingleObject(h_process, _TERMINATE_WAIT_MS)
            identity_status = PhaseStatus.FAILED
            raise AppContainerExecutionError(
                f"LOCAL_ONLY requires 0 capabilities; configured={configured_cap_count}"
            )
        try:
            token_cap_count = _inspect_process_token_capability_count(
                advapi32, kernel32, h_process
            )
        except Exception:
            if not kernel32.TerminateJobObject(h_job, 1):
                kernel32.TerminateProcess(h_process, 1)
            kernel32.WaitForSingleObject(h_process, _TERMINATE_WAIT_MS)
            identity_status = PhaseStatus.FAILED
            raise
        if token_cap_count != 0:
            if not kernel32.TerminateJobObject(h_job, 1):
                kernel32.TerminateProcess(h_process, 1)
            kernel32.WaitForSingleObject(h_process, _TERMINATE_WAIT_MS)
            identity_status = PhaseStatus.FAILED
            raise AppContainerExecutionError(
                f"LOCAL_ONLY AppContainer token has non-zero capabilities: {token_cap_count}"
            )

        try:
            token_is_app_container_value = _inspect_process_token_is_app_container(
                advapi32, kernel32, h_process
            )
        except Exception:
            if not kernel32.TerminateJobObject(h_job, 1):
                kernel32.TerminateProcess(h_process, 1)
            kernel32.WaitForSingleObject(h_process, _TERMINATE_WAIT_MS)
            identity_status = PhaseStatus.FAILED
            raise
        if not token_is_app_container_value:
            if not kernel32.TerminateJobObject(h_job, 1):
                kernel32.TerminateProcess(h_process, 1)
            kernel32.WaitForSingleObject(h_process, _TERMINATE_WAIT_MS)
            identity_status = PhaseStatus.FAILED
            raise AppContainerExecutionError(
                "LOCAL_ONLY AppContainer token identity not confirmed: TokenIsAppContainer != 1"
            )

        stdout_chunks: list[bytes] = []
        stderr_chunks: list[bytes] = []
        out_state: dict[str, int | bool] = {"total": 0, "truncated": False}
        err_state: dict[str, int | bool] = {"total": 0, "truncated": False}
        t_out = threading.Thread(
            target=_read_pipe_bounded,
            args=(kernel32, stdout_read, stdout_chunks, config.max_output_bytes, out_state),
            daemon=True,
        )
        t_err = threading.Thread(
            target=_read_pipe_bounded,
            args=(kernel32, stderr_read, stderr_chunks, config.max_output_bytes, err_state),
            daemon=True,
        )
        t_out.start()
        t_err.start()

        if kernel32.ResumeThread(h_thread) == 0xFFFFFFFF:
            kernel32.TerminateJobObject(h_job, 1)
            kernel32.WaitForSingleObject(h_process, _TERMINATE_WAIT_MS)
            raise AppContainerExecutionError(
                f"ResumeThread failed: winerr={ctypes.get_last_error()}"
            )

        timeout_ms = int(config.timeout_seconds * 1000)
        wait_res = kernel32.WaitForSingleObject(h_process, timeout_ms)
        timed_out = wait_res != WAIT_OBJECT_0
        if timed_out:
            if not kernel32.TerminateJobObject(h_job, 1):
                kernel32.TerminateProcess(h_process, 1)
            kernel32.WaitForSingleObject(h_process, _TERMINATE_WAIT_MS)

        exit_code_dw = wintypes.DWORD()
        if kernel32.GetExitCodeProcess(h_process, ctypes.byref(exit_code_dw)):
            exit_code = int(exit_code_dw.value)

        # 8. Drain bounded pipes with is_alive() check.
        t_out.join(timeout=2.0)
        t_err.join(timeout=2.0)
        if t_out.is_alive() or t_err.is_alive():
            _close_handle_safe(kernel32, stdout_read)
            stdout_read = None
            _close_handle_safe(kernel32, stderr_read)
            stderr_read = None
            t_out.join(timeout=1.0)
            t_err.join(timeout=1.0)
        pipes_drained = not (t_out.is_alive() or t_err.is_alive())

        # 9. Close pi.hThread and pi.hProcess BEFORE polling ActiveProcesses == 0.
        _close_handle_safe(kernel32, h_thread)
        h_thread = None
        _close_handle_safe(kernel32, h_process)
        h_process = None

        try:
            job_drained = bool(
                _poll_job_drained(
                    kernel32,
                    h_job,
                    poll_interval_seconds=config.poll_interval_seconds,
                    poll_timeout_seconds=config.poll_timeout_seconds,
                )
            )
        except Exception as exc:  # noqa: BLE001
            cleanup_errors.append(f"poll_job_drained error: {exc}")
            job_drained = False

        if not job_drained:
            kernel32.TerminateJobObject(h_job, 1)
            post_term_drain_attempted = True
            try:
                job_drained = bool(
                    _poll_job_drained(
                        kernel32,
                        h_job,
                        poll_interval_seconds=_JOB_DRAIN_CLEANUP_INTERVAL_SECONDS,
                        poll_timeout_seconds=_JOB_DRAIN_CLEANUP_TIMEOUT_SECONDS,
                    )
                )
            except Exception as exc:  # noqa: BLE001
                cleanup_errors.append(f"post_terminate poll_job_drained error: {exc}")
                job_drained = False

        termination_state = (
            TerminationState.TERMINATION_CONFIRMED
            if (job_drained and pipes_drained)
            else TerminationState.TERMINATION_UNCONFIRMED
        )
        stdout_text = b"".join(stdout_chunks).decode("utf-8", errors="replace")
        stderr_text = b"".join(stderr_chunks).decode("utf-8", errors="replace")
        output_truncated = bool(out_state["truncated"] or err_state["truncated"])

        if post_execution_hook is not None:
            intermediate_result = AppContainerResult(
                exit_code=exit_code,
                stdout=stdout_text,
                stderr=stderr_text,
                output_truncated=output_truncated,
                timed_out=timed_out,
                termination_state=termination_state,
                evidence=ExecutionEvidence(
                    creation=creation_status,
                    identity=identity_status,
                    environment=env_status,
                    filesystem=fs_status,
                    network=PhaseStatus.NOT_APPLICABLE,
                    termination=termination_state,
                    cleanup=PhaseStatus.PENDING,
                    capability_count=configured_cap_count,
                    token_capability_count=token_cap_count,
                    token_is_app_container=token_is_app_container_value,
                ),
                cleanup_errors=(),
                profile_name=profile_name,
                work_root=work_root,
                cwd=process_cwd,
            )
            post_execution_hook(process_cwd, intermediate_result)
    finally:
        _close_handle_safe(kernel32, h_thread)
        _close_handle_safe(kernel32, h_process)
        _close_handle_safe(kernel32, stdout_write)
        _close_handle_safe(kernel32, stderr_write)
        _close_handle_safe(kernel32, stdout_read)
        _close_handle_safe(kernel32, stderr_read)
        if h_job is not None and process_started and not job_drained and not post_term_drain_attempted:
            post_term_drain_attempted = True
            try:
                if not kernel32.TerminateJobObject(h_job, 1):
                    cleanup_errors.append(
                        f"TerminateJobObject failed in cleanup: winerr={ctypes.get_last_error()}"
                    )
            except Exception as exc:  # noqa: BLE001
                cleanup_errors.append(f"TerminateJobObject error in cleanup: {exc}")
            try:
                job_drained = bool(
                    _poll_job_drained(
                        kernel32,
                        h_job,
                        poll_interval_seconds=_JOB_DRAIN_CLEANUP_INTERVAL_SECONDS,
                        poll_timeout_seconds=_JOB_DRAIN_CLEANUP_TIMEOUT_SECONDS,
                    )
                )
            except Exception as exc:  # noqa: BLE001
                cleanup_errors.append(f"poll_job_drained error in cleanup: {exc}")
                job_drained = False
            termination_state = (
                TerminationState.TERMINATION_CONFIRMED
                if (job_drained and pipes_drained)
                else TerminationState.TERMINATION_UNCONFIRMED
            )
        _close_handle_safe(kernel32, h_job)

        if attr_initialized and attr_buf is not None:
            kernel32.DeleteProcThreadAttributeList(attr_buf)
        if ac_sid.value:
            advapi32.FreeSid(ac_sid)

        try:
            del_hr = userenv.DeleteAppContainerProfile(profile_name)
            if del_hr != 0:
                cleanup_errors.append(
                    f"DeleteAppContainerProfile({profile_name}) hr=0x{del_hr & 0xFFFFFFFF:08x}"
                )
        except Exception as exc:  # noqa: BLE001
            cleanup_errors.append(f"DeleteAppContainerProfile error: {exc}")

        cleanup_allowed = (not process_started) or (
            termination_state == TerminationState.TERMINATION_CONFIRMED
        )
        if work_root.exists() or os.path.lexists(work_root):
            if not cleanup_allowed:
                cleanup_errors.append(
                    f"skipped rmtree({work_root}): termination unconfirmed"
                )
            else:
                try:
                    _rmtree_with_retry(work_root)
                except OSError as exc:
                    cleanup_errors.append(f"rmtree({work_root}) error: {exc}")

        cleanup_status = PhaseStatus.FAILED if cleanup_errors else PhaseStatus.VERIFIED

    return AppContainerResult(
        exit_code=exit_code,
        stdout=stdout_text,
        stderr=stderr_text,
        output_truncated=output_truncated,
        timed_out=timed_out,
        termination_state=termination_state,
        evidence=ExecutionEvidence(
            creation=creation_status,
            identity=identity_status,
            environment=env_status,
            filesystem=fs_status,
            network=PhaseStatus.NOT_APPLICABLE,
            termination=termination_state,
            cleanup=cleanup_status,
            capability_count=configured_cap_count,
            token_capability_count=token_cap_count,
            token_is_app_container=token_is_app_container_value,
        ),
        cleanup_errors=tuple(cleanup_errors),
        profile_name=profile_name,
        work_root=work_root,
        cwd=process_cwd,
    )
