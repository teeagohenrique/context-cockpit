"""Adaptador experimental OpenCode em modo estritamente ``proposal_only`` (Etapa 5B.2)."""

from __future__ import annotations

import contextlib
import ctypes
import ctypes.wintypes as wintypes
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field, field_validator

from cockpit.domain.models import utc_now_iso
from cockpit.domain.security import compute_content_hash, detect_secrets, redact_secrets

_MODEL_RE = re.compile(r"^[A-Za-z0-9._:/@#\-]+$")
_CODE_FENCE_RE = re.compile(r"^```(?:json)?[ \t]*\r?\n(.*?)\r?\n```$", re.DOTALL | re.IGNORECASE)

_SAFE_ENV_KEYS = (
    "ComSpec",
    "OS",
    "PATH",
    "PATHEXT",
    "PROCESSOR_ARCHITECTURE",
    "SystemRoot",
    "WINDIR",
)


class OpenCodeAdapterError(RuntimeError):
    """Erro base do adaptador OpenCode."""


class OpenCodeDisabledError(OpenCodeAdapterError):
    """Adaptador desabilitado por ausência de opt-in explícito ``COCKPIT_OPENCODE_ENABLED=1``."""


class OpenCodeBinaryNotFoundError(OpenCodeAdapterError):
    """Executável ``opencode`` não encontrado."""


class AgentProposalStatus(StrEnum):
    PROPOSAL_READY = "proposal_ready"
    AGENT_FAILED = "agent_failed"
    TIMED_OUT = "timed_out"
    CANCELLED = "cancelled"
    INVALID_OUTPUT = "invalid_output"
    TERMINATION_UNCONFIRMED = "termination_unconfirmed"
    SECRET_BLOCKED = "secret_blocked"
    PROJECT_MUTATION_DETECTED = "project_mutation_detected"


class AgentProposalRequest(BaseModel):
    """Contrato de entrada imutável para solicitação de proposta a agente externo."""

    model_config = ConfigDict(extra="forbid")

    project_id: str = Field(min_length=1)
    mission_id: str | None = None
    envelope_id: str | None = None
    compiled_context: str = Field(min_length=1)
    objective: str = Field(min_length=1)
    allowed_write_paths: list[str] = Field(default_factory=list)
    forbidden_paths: list[str] = Field(default_factory=list)
    decision_refs: list[str] = Field(default_factory=list)
    memory_refs: list[str] = Field(default_factory=list)
    model: str = Field(min_length=1)
    timeout_seconds: int = Field(default=60, ge=1, le=300)
    max_output_bytes: int = Field(default=262_144, ge=1024, le=4_194_304)
    repo_root: Path | None = None

    @field_validator("project_id", "compiled_context", "objective")
    @classmethod
    def _reject_blank_or_nul(cls, value: str) -> str:
        if "\x00" in value or not value.strip():
            raise ValueError("Campo obrigatório não pode ser vazio nem conter NUL.")
        return value

    @field_validator("model")
    @classmethod
    def _validate_model(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned or cleaned.startswith("-") or not _MODEL_RE.fullmatch(cleaned):
            raise ValueError(
                "model inválido: deve corresponder a ^[A-Za-z0-9._:/@#\\-]+$ sem prefixo '-'."
            )
        return cleaned


class AgentProposalResult(BaseModel):
    """Contrato de saída não-executável retornado pelo adaptador externo."""

    model_config = ConfigDict(extra="forbid")

    execution_kind: Literal["proposal_only"] = "proposal_only"
    mission_completed: Literal[False] = False
    patch_integrated: Literal[False] = False
    observable_repo_integrity_verified: bool

    status: AgentProposalStatus
    termination_state: Literal[
        "termination_confirmed", "termination_unconfirmed", "not_started"
    ]
    exit_code: int | None = None

    proposal_kind: Literal["draft_plan", "patch_proposal", "none"] = "none"
    proposed_plan: dict[str, Any] | None = None
    proposed_patch_summary: str | None = None
    proposed_files: list[str] = Field(default_factory=list)

    sanitized_stdout: str = ""
    sanitized_stderr: str = ""
    output_truncated: bool = False
    cleanup_verified: bool = True
    cleanup_error: str = ""

    adapter_name: str
    cli_version: str = ""
    model: str
    request_hash: str
    output_hash: str = ""
    started_at: str
    finished_at: str


class ExternalAgentAdapter(Protocol):
    """Protocolo desacoplado e reutilizável para adaptadores de agentes externos."""

    adapter_name: str

    def generate_proposal(self, request: AgentProposalRequest) -> AgentProposalResult: ...


@dataclass(frozen=True)
class OpenCodeInvocation:
    cmd: list[str]
    cwd: Path
    env: dict[str, str]
    timeout_seconds: int
    max_output_bytes: int
    context_file: Path
    opencode_config_path: Path


@dataclass(frozen=True)
class OpenCodeRawProcessResult:
    exit_code: int | None
    stdout_bytes: bytes
    stderr_bytes: bytes
    output_truncated: bool
    timed_out: bool = False
    cancelled: bool = False
    termination_state: Literal[
        "termination_confirmed", "termination_unconfirmed", "not_started"
    ] = "termination_confirmed"
    cli_version: str = ""


RunnerFn = Callable[[OpenCodeInvocation], OpenCodeRawProcessResult]


@dataclass(frozen=True)
class _GitObservableSnapshot:
    head_sha: str
    status_porcelain: str
    diff_hash: str


def _capture_git_snapshot(repo_root: Path) -> _GitObservableSnapshot:
    head = subprocess.check_output(
        ["git", "-C", str(repo_root), "rev-parse", "HEAD"],
        text=True,
        stderr=subprocess.PIPE,
    ).strip()
    status = subprocess.check_output(
        ["git", "-C", str(repo_root), "status", "--porcelain", "-uall"],
        text=True,
        stderr=subprocess.PIPE,
    )
    diff_bytes = subprocess.check_output(
        ["git", "-C", str(repo_root), "diff", "HEAD"],
        stderr=subprocess.PIPE,
    )
    diff_hash = f"sha256:{hashlib.sha256(diff_bytes).hexdigest()}"
    return _GitObservableSnapshot(
        head_sha=head,
        status_porcelain=status,
        diff_hash=diff_hash,
    )


def _rmtree_force(
    path: Path,
    *,
    max_attempts: int = 10,
) -> tuple[bool, str]:
    """Remove diretório efêmero com retry progressivo para locks transitórios Win32."""
    if not path.exists():
        return True, ""

    last_exc: BaseException | None = None
    for attempt in range(max_attempts):
        try:
            shutil.rmtree(
                path,
                onexc=lambda func, p, _exc: (os.chmod(p, stat.S_IWRITE), func(p)),
            )
            return True, ""
        except OSError as exc:
            last_exc = exc
            winerr = getattr(exc, "winerror", None)
            if not isinstance(exc, PermissionError) and winerr not in {5, 32, 145}:
                break
            if attempt + 1 < max_attempts:
                time.sleep(min(0.05 * (attempt + 1), 0.2))

    if not path.exists():
        return True, ""
    err_msg = redact_secrets(f"{type(last_exc).__name__}: {last_exc}") if last_exc else "cleanup_failed"
    return False, err_msg


def _build_minimal_env(
    host_env: Mapping[str, str],
    xdg_root: Path,
) -> dict[str, str]:
    env: dict[str, str] = {}
    for key in _SAFE_ENV_KEYS:
        val = host_env.get(key)
        if val is not None:
            env[key] = val

    env["USERPROFILE"] = str(xdg_root)
    env["HOME"] = str(xdg_root)
    env["LOCALAPPDATA"] = str(xdg_root / "localappdata")
    env["XDG_DATA_HOME"] = str(xdg_root / "data")
    env["XDG_CONFIG_HOME"] = str(xdg_root / "config")
    env["XDG_CACHE_HOME"] = str(xdg_root / "cache")
    env["XDG_STATE_HOME"] = str(xdg_root / "state")
    env["TEMP"] = str(xdg_root / "tmp")
    env["TMP"] = str(xdg_root / "tmp")
    return env


def _build_restrictive_opencode_config(model: str) -> dict[str, Any]:
    deny_all = {
        "*": "deny",
        "bash": "deny",
        "write": "deny",
        "edit": "deny",
        "read": "deny",
        "browser": "deny",
        "webfetch": "deny",
        "question": "deny",
    }
    return {
        "$schema": "https://opencode.ai/config.json",
        "default_agent": "cockpit_proposal_only",
        "permission": dict(deny_all),
        "agent": {
            "cockpit_proposal_only": {
                "description": "Cockpit least-privilege proposal-only profile (no tools)",
                "mode": "primary",
                "model": model,
                "permission": dict(deny_all),
            }
        },
    }


def _read_stream_capped(stream: Any, limit: int, out_buf: bytearray, truncated_flag: list[bool]) -> None:
    if stream is None:
        return
    try:
        while True:
            chunk = stream.read(4096)
            if not chunk:
                break
            remaining = limit - len(out_buf)
            if remaining > 0:
                out_buf.extend(chunk[:remaining])
            if len(chunk) > remaining:
                truncated_flag[0] = True
    finally:
        with contextlib.suppress(OSError):
            stream.close()


# --- Win32 Job Object + CREATE_SUSPENDED runner (sem importar cockpit.harness) ---

_CREATE_SUSPENDED = 0x00000004
_CREATE_NO_WINDOW = 0x08000000
_JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
_JOB_OBJECT_BASIC_ACCOUNTING_INFORMATION = 1
_JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
_PROCESS_ALL_ACCESS = 0x001F0FFF
_THREAD_SUSPEND_RESUME = 0x0002
_JOB_GRACE_WAIT_SECONDS = 0.15
_JOB_POLL_INTERVAL_SECONDS = 0.05
_JOB_TERMINATE_TIMEOUT_SECONDS = 2.0


class _JOBOBJECT_BASIC_ACCOUNTING_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("TotalUserTime", ctypes.c_int64),
        ("TotalKernelTime", ctypes.c_int64),
        ("ThisPeriodTotalUserTime", ctypes.c_int64),
        ("ThisPeriodTotalKernelTime", ctypes.c_int64),
        ("TotalPageFaultCount", wintypes.DWORD),
        ("TotalProcesses", wintypes.DWORD),
        ("ActiveProcesses", wintypes.DWORD),
        ("TotalTerminatedProcesses", wintypes.DWORD),
    ]


def _confirm_or_terminate_job_object(
    kernel32: Any,
    job: Any,
    *,
    timed_out: bool,
    grace_seconds: float = _JOB_GRACE_WAIT_SECONDS,
    poll_interval: float = _JOB_POLL_INTERVAL_SECONDS,
    terminate_timeout_seconds: float = _JOB_TERMINATE_TIMEOUT_SECONDS,
) -> Literal["termination_confirmed", "termination_unconfirmed"]:
    """Confirma encerramento da árvore no Job Object ou força TerminateJobObject com polling."""

    def _query_active() -> int | None:
        acct = _JOBOBJECT_BASIC_ACCOUNTING_INFORMATION()
        ok = kernel32.QueryInformationJobObject(
            job,
            _JOB_OBJECT_BASIC_ACCOUNTING_INFORMATION,
            ctypes.byref(acct),
            ctypes.sizeof(acct),
            None,
        )
        if not ok:
            return None
        return int(acct.ActiveProcesses)

    if not timed_out:
        active = _query_active()
        if active is None:
            return "termination_unconfirmed"
        if active == 0:
            return "termination_confirmed"

        # Espera graciosa curta e limitada para descendentes encerrarem naturalmente
        grace_deadline = time.monotonic() + grace_seconds
        while active is not None and active > 0:
            remaining = grace_deadline - time.monotonic()
            if remaining <= 0:
                break
            time.sleep(min(poll_interval, remaining))
            active = _query_active()

        if active is None:
            return "termination_unconfirmed"
        if active == 0:
            return "termination_confirmed"

        # Descendentes ainda ativos: encerramento explícito da árvore do Job Object
        kernel32.TerminateJobObject(job, 0)

    # Polling limitado pós-TerminateJobObject para confirmar ActiveProcesses == 0
    term_deadline = time.monotonic() + terminate_timeout_seconds
    while True:
        active = _query_active()
        if active == 0:
            return "termination_confirmed"
        if active is None:
            return "termination_unconfirmed"
        remaining = term_deadline - time.monotonic()
        if remaining <= 0:
            return "termination_unconfirmed"
        time.sleep(min(poll_interval, remaining))


def _default_subprocess_runner(invocation: OpenCodeInvocation) -> OpenCodeRawProcessResult:
    if sys.platform != "win32":
        return _posix_subprocess_runner(invocation)

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    class _IO_COUNTERS(ctypes.Structure):
        _fields_ = [
            ("ReadOperationCount", ctypes.c_uint64),
            ("WriteOperationCount", ctypes.c_uint64),
            ("OtherOperationCount", ctypes.c_uint64),
            ("ReadTransferCount", ctypes.c_uint64),
            ("WriteTransferCount", ctypes.c_uint64),
            ("OtherTransferCount", ctypes.c_uint64),
        ]

    class _JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_int64),
            ("PerJobUserTimeLimit", ctypes.c_int64),
            ("LimitFlags", wintypes.DWORD),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", wintypes.DWORD),
            ("SchedulingClass", wintypes.DWORD),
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

    job = kernel32.CreateJobObjectW(None, None)
    if not job:
        raise OpenCodeAdapterError("Falha ao criar Win32 Job Object para OpenCode.")

    info = _JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
    info.BasicLimitInformation.LimitFlags = _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    if not kernel32.SetInformationJobObject(
        job,
        _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
        ctypes.byref(info),
        ctypes.sizeof(info),
    ):
        kernel32.CloseHandle(job)
        raise OpenCodeAdapterError("Falha ao configurar KILL_ON_JOB_CLOSE no Job Object.")

    proc: subprocess.Popen[bytes] | None = None
    proc_handle = None
    timed_out = False
    termination_state: Literal["termination_confirmed", "termination_unconfirmed"] = (
        "termination_confirmed"
    )
    stdout_buf = bytearray()
    stderr_buf = bytearray()
    truncated = [False]

    try:
        proc = subprocess.Popen(
            invocation.cmd,
            cwd=str(invocation.cwd),
            env=invocation.env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            shell=False,
            creationflags=_CREATE_SUSPENDED | _CREATE_NO_WINDOW,
        )
        proc_handle = kernel32.OpenProcess(_PROCESS_ALL_ACCESS, False, proc.pid)
        if not proc_handle:
            raise OpenCodeAdapterError("Falha ao abrir handle do processo OpenCode.")
        if not kernel32.AssignProcessToJobObject(job, proc_handle):
            raise OpenCodeAdapterError("Falha ao anexar OpenCode ao Job Object.")

        # Resume primary thread via Toolhelp32Snapshot
        _TH32CS_SNAPTHREAD = 0x00000004

        class _THREADENTRY32(ctypes.Structure):
            _fields_ = [
                ("dwSize", wintypes.DWORD),
                ("cntUsage", wintypes.DWORD),
                ("th32ThreadID", wintypes.DWORD),
                ("th32OwnerProcessID", wintypes.DWORD),
                ("tpBasePri", ctypes.c_long),
                ("tpDeltaPri", ctypes.c_long),
                ("dwFlags", wintypes.DWORD),
            ]

        snap = kernel32.CreateToolhelp32Snapshot(_TH32CS_SNAPTHREAD, 0)
        if snap == wintypes.HANDLE(-1).value:
            raise OpenCodeAdapterError("Falha ao enumerar thread inicial do OpenCode.")
        try:
            te = _THREADENTRY32()
            te.dwSize = ctypes.sizeof(_THREADENTRY32)
            resumed = False
            if kernel32.Thread32First(snap, ctypes.byref(te)):
                while True:
                    if te.th32OwnerProcessID == proc.pid:
                        th = kernel32.OpenThread(_THREAD_SUSPEND_RESUME, False, te.th32ThreadID)
                        if th:
                            kernel32.ResumeThread(th)
                            kernel32.CloseHandle(th)
                            resumed = True
                    if not kernel32.Thread32Next(snap, ctypes.byref(te)):
                        break
            if not resumed:
                raise OpenCodeAdapterError("Não foi possível retomar a thread do OpenCode.")
        finally:
            kernel32.CloseHandle(snap)

        t_out = threading.Thread(
            target=_read_stream_capped,
            args=(proc.stdout, invocation.max_output_bytes, stdout_buf, truncated),
            daemon=True,
        )
        t_err = threading.Thread(
            target=_read_stream_capped,
            args=(proc.stderr, invocation.max_output_bytes, stderr_buf, truncated),
            daemon=True,
        )
        t_out.start()
        t_err.start()

        try:
            exit_code: int | None = proc.wait(timeout=invocation.timeout_seconds)
        except subprocess.TimeoutExpired:
            timed_out = True
            exit_code = None
            if not kernel32.TerminateJobObject(job, 1):
                termination_state = "termination_unconfirmed"
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                termination_state = "termination_unconfirmed"

        if proc_handle:
            kernel32.CloseHandle(proc_handle)
            proc_handle = None

        termination_state = _confirm_or_terminate_job_object(
            kernel32,
            job,
            timed_out=timed_out,
        )

        t_out.join(timeout=2)
        t_err.join(timeout=2)
        return OpenCodeRawProcessResult(
            exit_code=exit_code,
            stdout_bytes=bytes(stdout_buf),
            stderr_bytes=bytes(stderr_buf),
            output_truncated=truncated[0],
            timed_out=timed_out,
            termination_state=termination_state,
        )
    finally:
        if proc is not None and proc.poll() is None:
            kernel32.TerminateJobObject(job, 1)
        if proc_handle:
            kernel32.CloseHandle(proc_handle)
        kernel32.CloseHandle(job)


def _posix_subprocess_runner(invocation: OpenCodeInvocation) -> OpenCodeRawProcessResult:
    proc = subprocess.Popen(
        invocation.cmd,
        cwd=str(invocation.cwd),
        env=invocation.env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        shell=False,
    )
    stdout_buf = bytearray()
    stderr_buf = bytearray()
    truncated = [False]
    t_out = threading.Thread(
        target=_read_stream_capped,
        args=(proc.stdout, invocation.max_output_bytes, stdout_buf, truncated),
        daemon=True,
    )
    t_err = threading.Thread(
        target=_read_stream_capped,
        args=(proc.stderr, invocation.max_output_bytes, stderr_buf, truncated),
        daemon=True,
    )
    t_out.start()
    t_err.start()
    timed_out = False
    termination_state: Literal["termination_confirmed", "termination_unconfirmed"] = (
        "termination_confirmed"
    )
    try:
        exit_code: int | None = proc.wait(timeout=invocation.timeout_seconds)
    except subprocess.TimeoutExpired:
        timed_out = True
        exit_code = None
        proc.kill()
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            termination_state = "termination_unconfirmed"
    t_out.join(timeout=2)
    t_err.join(timeout=2)
    return OpenCodeRawProcessResult(
        exit_code=exit_code,
        stdout_bytes=bytes(stdout_buf),
        stderr_bytes=bytes(stderr_buf),
        output_truncated=truncated[0],
        timed_out=timed_out,
        termination_state=termination_state,
    )


def _validate_proposal_dict(
    parsed: Any,
) -> tuple[
    Literal["draft_plan", "patch_proposal", "none"],
    dict[str, Any] | None,
    str | None,
    list[str],
] | None:
    if not isinstance(parsed, dict):
        return None

    proposal_kind = parsed.get("proposal_kind")
    if proposal_kind not in {"draft_plan", "patch_proposal"}:
        return None

    proposed_plan = parsed.get("proposed_plan")
    if proposed_plan is not None and not isinstance(proposed_plan, dict):
        return None

    patch_summary = parsed.get("proposed_patch_summary")
    if patch_summary is not None and not isinstance(patch_summary, str):
        return None

    raw_files = parsed.get("proposed_files") or []
    if not isinstance(raw_files, list) or not all(isinstance(f, str) for f in raw_files):
        return None

    if proposal_kind == "draft_plan" and proposed_plan is None:
        return None
    if proposal_kind == "patch_proposal" and not (patch_summary and patch_summary.strip()):
        return None

    return proposal_kind, proposed_plan, patch_summary, list(raw_files)


def _strip_single_code_fence(text: str) -> str:
    stripped = text.strip()
    match = _CODE_FENCE_RE.match(stripped)
    if match:
        return match.group(1).strip()
    return stripped


def _extract_ndjson_proposal_text(lines: list[str]) -> str | None:
    text_chunks: list[str] = []
    for line in lines:
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            return None
        if not isinstance(event, dict):
            return None
        event_type = event.get("type")
        if event_type == "error":
            return None
        if event_type == "text":
            part = event.get("part")
            if isinstance(part, dict) and isinstance(part.get("text"), str):
                text_chunks.append(part["text"])
    if not text_chunks:
        return None
    return _strip_single_code_fence("".join(text_chunks))


def _parse_opencode_proposal(
    raw_stdout: str,
) -> tuple[
    Literal["draft_plan", "patch_proposal", "none"],
    dict[str, Any] | None,
    str | None,
    list[str],
] | None:
    stripped = raw_stdout.strip()
    if not stripped:
        return None

    try:
        parsed = json.loads(stripped)
    except json.JSONDecodeError:
        lines = [line.strip() for line in stripped.splitlines() if line.strip()]
        if len(lines) <= 1:
            return None
        candidate = _extract_ndjson_proposal_text(lines)
        if not candidate:
            return None
        try:
            parsed = json.loads(candidate)
        except json.JSONDecodeError:
            return None
        return _validate_proposal_dict(parsed)

    validated = _validate_proposal_dict(parsed)
    if validated is not None:
        return validated

    # Suporte também a NDJSON de uma única linha (ex.: evento único type=="text")
    if isinstance(parsed, dict) and parsed.get("type") == "text":
        candidate = _extract_ndjson_proposal_text([stripped])
        if not candidate:
            return None
        try:
            inner = json.loads(candidate)
        except json.JSONDecodeError:
            return None
        return _validate_proposal_dict(inner)

    return None


class OpenCodeAdapter:
    """Adaptador experimental OpenCode em modo estrito ``proposal_only``."""

    adapter_name = "opencode_proposal_only"

    def __init__(
        self,
        *,
        opencode_exe: str | None = None,
        runner: RunnerFn | None = None,
        env_source: Mapping[str, str] | None = None,
    ) -> None:
        self._opencode_exe = opencode_exe
        self._runner = runner or _default_subprocess_runner
        self._env_source = env_source

    def _get_env_source(self) -> Mapping[str, str]:
        return os.environ if self._env_source is None else self._env_source

    def _ensure_enabled(self) -> None:
        flag = self._get_env_source().get("COCKPIT_OPENCODE_ENABLED", "").strip().lower()
        if flag not in {"1", "true"}:
            raise OpenCodeDisabledError(
                "Adaptador OpenCode desabilitado: defina COCKPIT_OPENCODE_ENABLED=1."
            )

    def _resolve_exe(self) -> str:
        if self._opencode_exe:
            return self._opencode_exe
        found = shutil.which("opencode")
        if not found:
            raise OpenCodeBinaryNotFoundError("Executável 'opencode' não encontrado no PATH.")
        return found

    def generate_proposal(self, request: AgentProposalRequest) -> AgentProposalResult:
        self._ensure_enabled()
        started_at = utc_now_iso()
        request_hash = compute_content_hash(
            request.model_dump(mode="json", exclude={"repo_root"})
        )

        # 1. Bloqueio de segredos na entrada antes de qualquer subprocesso
        in_findings = detect_secrets(
            {"compiled_context": request.compiled_context, "objective": request.objective},
            field_path="opencode_request",
        )
        if in_findings:
            return AgentProposalResult(
                observable_repo_integrity_verified=False,
                status=AgentProposalStatus.SECRET_BLOCKED,
                termination_state="not_started",
                exit_code=None,
                adapter_name=self.adapter_name,
                model=request.model,
                request_hash=request_hash,
                started_at=started_at,
                finished_at=utc_now_iso(),
            )

        # 2. Snapshot Git observável pré-execução (quando repo_root informado)
        pre_snap: _GitObservableSnapshot | None = None
        if request.repo_root is not None:
            pre_snap = _capture_git_snapshot(request.repo_root)

        exe = self._resolve_exe()
        sandbox_tmp = Path(tempfile.mkdtemp(prefix="cockpit_oc_"))
        work_dir = sandbox_tmp / "_oc_work"
        xdg_dir = sandbox_tmp / "_oc_xdg"

        cleanup_verified = True
        cleanup_error = ""
        try:
            work_dir.mkdir(parents=True, exist_ok=True)
            for sub in ("data", "config/opencode", "cache", "state", "tmp", "localappdata"):
                (xdg_dir / sub).mkdir(parents=True, exist_ok=True)

            config_path = xdg_dir / "config" / "opencode" / "opencode.json"
            config_path.write_text(
                json.dumps(_build_restrictive_opencode_config(request.model), indent=2),
                encoding="utf-8",
            )

            context_file = work_dir / "context_bundle.md"
            context_file.write_text(request.compiled_context, encoding="utf-8")
            os.chmod(context_file, 0o444)

            prompt = (
                f"Objetivo: {request.objective}\n"
                "Responda exclusivamente com JSON válido contendo proposal_kind "
                "('draft_plan' ou 'patch_proposal'), proposed_plan, proposed_patch_summary "
                "e proposed_files. Não execute alterações no projeto."
            )

            cmd = [
                exe,
                "run",
                "--standalone",
                "--format",
                "json",
                "--archived",
                "--agent",
                "cockpit_proposal_only",
                "--model",
                request.model,
                "--file",
                str(context_file),
                "--",
                prompt,
            ]
            invocation = OpenCodeInvocation(
                cmd=cmd,
                cwd=work_dir,
                env=_build_minimal_env(self._get_env_source(), xdg_dir),
                timeout_seconds=request.timeout_seconds,
                max_output_bytes=request.max_output_bytes,
                context_file=context_file,
                opencode_config_path=config_path,
            )
            raw_res = self._runner(invocation)
        finally:
            if sys.exc_info()[0] is not None:
                with contextlib.suppress(OSError):
                    _rmtree_force(sandbox_tmp, max_attempts=3)
            else:
                cleanup_verified, cleanup_error = _rmtree_force(sandbox_tmp)

        finished_at = utc_now_iso()
        raw_stdout = raw_res.stdout_bytes.decode("utf-8", errors="replace")
        raw_stderr = raw_res.stderr_bytes.decode("utf-8", errors="replace")
        sanitized_stdout = redact_secrets(raw_stdout)
        sanitized_stderr = redact_secrets(raw_stderr)

        def _make_result(
            *,
            status: AgentProposalStatus,
            integrity: bool,
            termination: Literal[
                "termination_confirmed", "termination_unconfirmed", "not_started"
            ] = raw_res.termination_state,
            exit_code: int | None = raw_res.exit_code,
            proposal_kind: Literal["draft_plan", "patch_proposal", "none"] = "none",
            proposed_plan: dict[str, Any] | None = None,
            proposed_patch_summary: str | None = None,
            proposed_files: list[str] | None = None,
            output_hash: str = "",
        ) -> AgentProposalResult:
            return AgentProposalResult(
                observable_repo_integrity_verified=integrity,
                status=status,
                termination_state=termination,
                exit_code=exit_code,
                proposal_kind=proposal_kind,
                proposed_plan=proposed_plan,
                proposed_patch_summary=proposed_patch_summary,
                proposed_files=proposed_files or [],
                sanitized_stdout=sanitized_stdout,
                sanitized_stderr=sanitized_stderr,
                output_truncated=raw_res.output_truncated,
                cleanup_verified=cleanup_verified,
                cleanup_error=cleanup_error,
                adapter_name=self.adapter_name,
                cli_version=raw_res.cli_version,
                model=request.model,
                request_hash=request_hash,
                output_hash=output_hash,
                started_at=started_at,
                finished_at=finished_at,
            )

        # 3. Snapshot Git observável pós-execução e verificação de término (fail-closed)
        raw_output_hash = compute_content_hash(raw_stdout) if raw_stdout else ""
        integrity_verified = False
        if request.repo_root is not None and pre_snap is not None:
            post_snap = _capture_git_snapshot(request.repo_root)
            if post_snap != pre_snap:
                return _make_result(
                    status=AgentProposalStatus.PROJECT_MUTATION_DETECTED,
                    integrity=False,
                    output_hash=raw_output_hash,
                )
            integrity_verified = True

        if raw_res.termination_state != "termination_confirmed":
            return _make_result(
                status=AgentProposalStatus.TERMINATION_UNCONFIRMED,
                integrity=integrity_verified,
                termination="termination_unconfirmed",
                output_hash=raw_output_hash,
            )

        # 4. Bloqueio de segredos na saída bruta antes de aceitar qualquer proposta
        out_findings = detect_secrets(
            {"stdout": raw_stdout, "stderr": raw_stderr},
            field_path="opencode_output",
        )
        if out_findings:
            return _make_result(
                status=AgentProposalStatus.SECRET_BLOCKED,
                integrity=integrity_verified,
            )

        if raw_res.cancelled:
            return _make_result(
                status=AgentProposalStatus.CANCELLED,
                integrity=integrity_verified,
            )

        if raw_res.timed_out:
            return _make_result(
                status=AgentProposalStatus.TIMED_OUT,
                integrity=integrity_verified,
            )

        if raw_res.exit_code != 0:
            return _make_result(
                status=AgentProposalStatus.AGENT_FAILED,
                integrity=integrity_verified,
            )

        parsed = _parse_opencode_proposal(raw_stdout)
        if parsed is None:
            return _make_result(
                status=AgentProposalStatus.INVALID_OUTPUT,
                integrity=integrity_verified,
            )

        proposal_kind, proposed_plan, proposed_patch_summary, proposed_files = parsed
        output_hash = compute_content_hash(raw_stdout)
        return _make_result(
            status=AgentProposalStatus.PROPOSAL_READY,
            integrity=integrity_verified,
            exit_code=0,
            proposal_kind=proposal_kind,
            proposed_plan=proposed_plan,
            proposed_patch_summary=proposed_patch_summary,
            proposed_files=proposed_files,
            output_hash=output_hash,
        )
