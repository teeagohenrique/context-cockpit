"""Adaptador experimental OpenCode em modo estritamente ``proposal_only`` (Etapa 5B.2)."""

from __future__ import annotations

import contextlib
import ctypes
import ctypes.wintypes as wintypes
import hashlib
import json
import math
import os
import re
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from cockpit.domain.models import utc_now_iso
from cockpit.domain.security import (
    build_contextual_secrets,
    compute_content_hash,
    detect_secrets,
    redact_secrets,
)
from cockpit.services.agent_gateway import (
    AgentProposalRequest,
    AgentProposalResult,
    AgentProposalStatus,
    compute_proposal_request_hash,
)
from cockpit.services.agent_gateway import (
    ExternalAgentAdapter as ExternalAgentAdapter,
)
from cockpit.services.egress_proxy import (
    LocalCredentialEgressProxy,
    normalize_model_for_provider,
)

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

_PROVIDER_ENV_ALLOWLIST: dict[str, tuple[str, ...]] = {
    "google": ("GOOGLE_GENERATIVE_AI_API_KEY", "GEMINI_API_KEY"),
    "groq": ("GROQ_API_KEY",),
    "openai": ("OPENAI_API_KEY",),
    "anthropic": ("ANTHROPIC_API_KEY",),
    "openrouter": ("OPENROUTER_API_KEY",),
}


class OpenCodeAdapterError(RuntimeError):
    """Erro base do adaptador OpenCode."""


class OpenCodeDisabledError(OpenCodeAdapterError):
    """Adaptador desabilitado por ausência de opt-in explícito ``COCKPIT_OPENCODE_ENABLED=1``."""


class OpenCodeBinaryNotFoundError(OpenCodeAdapterError):
    """Executável ``opencode`` não encontrado."""


class OpenCodeEgressUnverifiedError(OpenCodeAdapterError):
    """Bloqueia despacho quando ``OpenCodeAdapter`` está sem ``egress_verifier`` em produção."""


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
    stream_readers_finished: bool = False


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
    upper_lookup = {k.upper(): v for k, v in host_env.items()}
    for key in _SAFE_ENV_KEYS:
        val = host_env.get(key)
        if val is None:
            val = upper_lookup.get(key.upper())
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
    from cockpit.services.mission_executor import sanitize_non_mcp_env

    return sanitize_non_mcp_env(env)


def _extract_model_provider(model: str) -> str:
    if "/" not in model:
        return ""
    return model.split("/", 1)[0].strip().lower()


def _resolve_host_auth_paths(
    host_env: Mapping[str, str],
    host_auth_path: Path | None,
) -> tuple[Path, ...]:
    if host_auth_path is not None:
        return (host_auth_path,)
    candidates: list[Path] = []
    xdg_data = host_env.get("XDG_DATA_HOME", "").strip()
    if xdg_data:
        candidates.append(Path(xdg_data) / "opencode" / "auth.json")
    for home_key in ("USERPROFILE", "HOME"):
        home_val = host_env.get(home_key, "").strip()
        if home_val:
            candidates.append(Path(home_val) / ".local" / "share" / "opencode" / "auth.json")
    local_app_data = host_env.get("LOCALAPPDATA", "").strip()
    if local_app_data:
        candidates.append(Path(local_app_data) / "opencode" / "auth.json")
    return tuple(dict.fromkeys(candidates))


def _validate_provider_credential_format(raw_credential: str, *, provider: str) -> str:
    """Valida formato higiênico da credencial sem vazar o valor em mensagens de erro."""
    if not isinstance(raw_credential, str) or not raw_credential.strip():
        raise OpenCodeAdapterError("Credencial real do provedor ausente ou vazia sob cloud_allowlisted.")
    if raw_credential != raw_credential.strip():
        raise OpenCodeAdapterError(
            f"Credencial do provedor {provider!r} inválida: contém espaços ou quebras de linha nas bordas."
        )
    if raw_credential[0] in ("'", '"') or raw_credential[-1] in ("'", '"'):
        raise OpenCodeAdapterError(
            f"Credencial do provedor {provider!r} inválida: contém aspas delimitadoras."
        )
    if not all(0x21 <= ord(ch) <= 0x7E for ch in raw_credential):
        raise OpenCodeAdapterError(
            f"Credencial do provedor {provider!r} inválida: exige caracteres ASCII imprimíveis sem espaços internos ou caracteres de controle."
        )
    return raw_credential


def _resolve_trusted_provider_credential(
    *,
    host_env: Mapping[str, str],
    model: str,
    egress_mode: str | None,
    scoped_env: Mapping[str, str] | None = None,
    host_auth_path: Path | None = None,
) -> str | None:
    """Resolve credencial do provedor apenas no processo confiável sob ``cloud_allowlisted``.

    Precedência: ``scoped_env``/``host_env`` > ``opencode.db`` ativo > ``auth.json`` legado.
    """
    if egress_mode != "cloud_allowlisted":
        return None
    provider = _extract_model_provider(model)
    allowed_keys = _PROVIDER_ENV_ALLOWLIST.get(provider)
    if not allowed_keys:
        return None

    cred_source = host_env if scoped_env is None else scoped_env
    source_label = "host_env" if scoped_env is None else "scoped_env"
    for key in allowed_keys:
        if key in cred_source:
            val = cred_source[key]
            if not isinstance(val, str) or not val.strip():
                raise OpenCodeAdapterError(
                    f"Credencial do provedor {provider!r} em {source_label} está vazia ou inválida."
                )
            return val

    auth_candidates = _resolve_host_auth_paths(host_env, host_auth_path)
    db_candidates = tuple(dict.fromkeys(c.parent / "opencode.db" for c in auth_candidates))
    for db_path in db_candidates:
        if not db_path.is_file() or db_path.is_symlink():
            continue
        try:
            with contextlib.closing(
                sqlite3.connect(f"{db_path.resolve().as_uri()}?mode=ro", uri=True)
            ) as conn:
                row = conn.execute(
                    "SELECT value FROM credential WHERE integration_id = ? AND active = 1 ORDER BY time_updated DESC LIMIT 1;",
                    (provider,),
                ).fetchone()
        except sqlite3.OperationalError as exc:
            if "no such table" in str(exc).lower():
                continue
            raise OpenCodeAdapterError(
                f"Falha ao consultar opencode.db para o provedor {provider!r}."
            ) from exc
        except sqlite3.DatabaseError as exc:
            raise OpenCodeAdapterError(
                f"Banco opencode.db inválido ou corrompido para o provedor {provider!r}."
            ) from exc
        except sqlite3.Error as exc:
            raise OpenCodeAdapterError(
                f"Erro ao acessar opencode.db para o provedor {provider!r}."
            ) from exc
        if not row:
            continue
        raw_val = row[0]
        if not isinstance(raw_val, str) or not raw_val.strip():
            raise OpenCodeAdapterError(
                f"Credencial ativa do provedor {provider!r} em opencode.db está vazia ou em formato inválido."
            )
        stripped = raw_val.strip()
        try:
            parsed = json.loads(stripped)
        except json.JSONDecodeError as exc:
            if stripped[0] in ("{", "[", '"'):
                raise OpenCodeAdapterError(
                    f"Credencial ativa do provedor {provider!r} em opencode.db contém JSON inválido."
                ) from exc
            return raw_val
        if not isinstance(parsed, dict):
            raise OpenCodeAdapterError(
                f"Credencial ativa do provedor {provider!r} em opencode.db deve ser objeto JSON com campo 'key'."
            )
        cand = parsed.get("key")
        if not isinstance(cand, str) or not cand.strip():
            raise OpenCodeAdapterError(
                f"Credencial ativa do provedor {provider!r} em opencode.db não possui campo 'key' string não vazia."
            )
        return cand

    for candidate in auth_candidates:
        if not candidate.is_file() or candidate.is_symlink():
            continue
        try:
            raw = json.loads(candidate.read_text(encoding="utf-8"))
        except OSError:
            continue
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise OpenCodeAdapterError(
                f"Arquivo auth.json inválido ou ilegível para o provedor {provider!r}."
            ) from exc
        if isinstance(raw, dict) and provider in raw and raw[provider] is not None:
            entry = raw[provider]
            if isinstance(entry, str) and entry.strip():
                return entry
            if isinstance(entry, dict):
                for field in ("key", "apiKey", "token"):
                    cand = entry.get(field)
                    if isinstance(cand, str) and cand.strip():
                        return cand

    return None


def _build_restrictive_opencode_config(
    model: str,
    *,
    proxy_provider: str | None = None,
    proxy_base_url: str | None = None,
    proxy_placeholder: str | None = None,
    proxy_model_id: str | None = None,
) -> dict[str, Any]:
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
    cfg: dict[str, Any] = {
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
    if proxy_provider and proxy_base_url and proxy_placeholder and proxy_model_id:
        cfg["provider"] = {
            proxy_provider: {
                "options": {
                    "baseURL": proxy_base_url,
                    "apiKey": proxy_placeholder,
                },
                "models": {
                    proxy_model_id: {"name": proxy_model_id},
                },
            }
        }
    return cfg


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


_CLI_VERSION_CACHE: dict[tuple[str, int, int], str] = {}
_ALL_PROVIDER_ENV_KEYS = frozenset(
    k for keys in _PROVIDER_ENV_ALLOWLIST.values() for k in keys
)


def _detect_opencode_cli_version(exe: str, env: Mapping[str, str]) -> str:
    """Detecta a versão da CLI OpenCode com cache por (caminho, mtime_ns, tamanho)."""
    if not exe:
        return ""
    resolved_str = shutil.which(exe, path=env.get("PATH")) or exe
    resolved_path = Path(resolved_str)
    cache_key: tuple[str, int, int] | None = None
    try:
        real_path = resolved_path.resolve()
        if real_path.is_file():
            st = real_path.stat()
            cache_key = (str(real_path), st.st_mtime_ns, st.st_size)
            if cache_key in _CLI_VERSION_CACHE:
                return _CLI_VERSION_CACHE[cache_key]
    except OSError:
        cache_key = None

    ver_env = {
        k: v
        for k, v in env.items()
        if k.upper() not in _ALL_PROVIDER_ENV_KEYS
    }
    try:
        proc = subprocess.run(
            [exe, "--version"],
            env=ver_env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
            creationflags=_CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
    except (OSError, subprocess.SubprocessError):
        return ""

    if proc.returncode != 0:
        return ""
    version_line = ""
    for raw_line in (proc.stdout or "").splitlines():
        cleaned = "".join(ch for ch in raw_line if 0x20 <= ord(ch) <= 0x7E).strip()
        if cleaned:
            version_line = cleaned[:120]
            break
    if version_line and cache_key is not None:
        _CLI_VERSION_CACHE[cache_key] = version_line
    return version_line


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
        readers_finished = (not t_out.is_alive()) and (not t_err.is_alive())
        return OpenCodeRawProcessResult(
            exit_code=exit_code,
            stdout_bytes=bytes(stdout_buf),
            stderr_bytes=bytes(stderr_buf),
            output_truncated=truncated[0],
            timed_out=timed_out,
            termination_state=termination_state,
            cli_version=_detect_opencode_cli_version(
                invocation.cmd[0] if invocation.cmd else "",
                invocation.env,
            ),
            stream_readers_finished=readers_finished,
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
    readers_finished = (not t_out.is_alive()) and (not t_err.is_alive())
    return OpenCodeRawProcessResult(
        exit_code=exit_code,
        stdout_bytes=bytes(stdout_buf),
        stderr_bytes=bytes(stderr_buf),
        output_truncated=truncated[0],
        timed_out=timed_out,
        termination_state=termination_state,
        cli_version=_detect_opencode_cli_version(
            invocation.cmd[0] if invocation.cmd else "",
            invocation.env,
        ),
        stream_readers_finished=readers_finished,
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


@dataclass(frozen=True)
class NdjsonMetricsResult:
    """Métricas extraídas deterministicamente de eventos NDJSON ``step_finish``."""

    tokens_in: int | None = None
    tokens_out: int | None = None
    tokens_reasoning: int | None = None
    tokens_cache_read: int | None = None
    tokens_cache_write: int | None = None
    tokens_source: Literal["PROVIDER_REPORTED", "ESTIMATED", "MANUAL", "UNAVAILABLE"] = "UNAVAILABLE"
    cost_usd: float | None = None
    cost_source: Literal["PROVIDER_REPORTED", "ESTIMATED", "MANUAL", "UNAVAILABLE"] = "UNAVAILABLE"
    ndjson_step_count: int = 0
    stop_reason: str | None = None


def _parse_nonneg_int(val: Any) -> tuple[bool, int | None]:
    if val is None:
        return True, None
    if isinstance(val, bool) or not isinstance(val, int) or val < 0:
        return False, None
    return True, val


def _extract_tokens_block(
    part: dict[str, Any],
) -> tuple[int | None, int | None, int | None, int | None, int | None, Literal["PROVIDER_REPORTED", "UNAVAILABLE"]]:
    raw_tokens = part.get("tokens")
    if not isinstance(raw_tokens, dict):
        return None, None, None, None, None, "UNAVAILABLE"

    ok_in, t_in = _parse_nonneg_int(raw_tokens.get("input"))
    ok_out, t_out = _parse_nonneg_int(raw_tokens.get("output"))
    ok_reas, t_reas = _parse_nonneg_int(raw_tokens.get("reasoning"))
    if not (ok_in and ok_out and ok_reas):
        return None, None, None, None, None, "UNAVAILABLE"

    raw_cache = raw_tokens.get("cache")
    if raw_cache is None:
        t_cr, t_cw = None, None
    elif isinstance(raw_cache, dict):
        ok_cr, t_cr = _parse_nonneg_int(raw_cache.get("read"))
        ok_cw, t_cw = _parse_nonneg_int(raw_cache.get("write"))
        if not (ok_cr and ok_cw):
            return None, None, None, None, None, "UNAVAILABLE"
    else:
        return None, None, None, None, None, "UNAVAILABLE"

    if all(v is None for v in (t_in, t_out, t_reas, t_cr, t_cw)):
        return None, None, None, None, None, "UNAVAILABLE"
    return t_in, t_out, t_reas, t_cr, t_cw, "PROVIDER_REPORTED"


def parse_opencode_ndjson_metrics(
    raw_stdout: str,
    *,
    stream_complete: bool,
    extra_secrets: Sequence[str] = (),
) -> NdjsonMetricsResult:
    """Extrai métricas reais de ``step_finish`` em NDJSON de forma estritamente fail-closed."""
    lines = [line.strip() for line in raw_stdout.splitlines() if line.strip()]
    if not lines:
        return NdjsonMetricsResult()

    corrupted = False
    session_conflict = False
    part_conflict = False
    expected_session_id: str | None = None
    seen_parts: dict[str, tuple[str | None, dict[str, Any]]] = {}
    step_parts: list[dict[str, Any]] = []
    steps_without_id = 0

    for line in lines:
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            corrupted = True
            continue
        if not isinstance(event, dict):
            corrupted = True
            continue

        top_sid = event.get("sessionID")
        part = event.get("part")
        part_sid = part.get("sessionID") if isinstance(part, dict) else None

        for sid in (top_sid, part_sid):
            if isinstance(sid, str) and sid.strip():
                if expected_session_id is None:
                    expected_session_id = sid
                elif sid != expected_session_id:
                    session_conflict = True

        if event.get("type") != "step_finish":
            continue
        if not isinstance(part, dict):
            corrupted = True
            continue

        raw_pid = part.get("id")
        part_id = raw_pid.strip() if isinstance(raw_pid, str) and raw_pid.strip() else None
        raw_mid = part.get("messageID")
        msg_id = raw_mid.strip() if isinstance(raw_mid, str) and raw_mid.strip() else None

        if part_id is not None:
            if part_id in seen_parts:
                prev_mid, prev_part = seen_parts[part_id]
                if prev_mid != msg_id or prev_part != part:
                    part_conflict = True
                continue
            seen_parts[part_id] = (msg_id, part)
            step_parts.append(part)
        else:
            steps_without_id += 1
            step_parts.append(part)

    step_count = len(step_parts)
    if (
        stream_complete is not True
        or corrupted
        or session_conflict
        or part_conflict
        or steps_without_id > 1
        or step_count != 1
    ):
        return NdjsonMetricsResult(ndjson_step_count=step_count)

    part0 = step_parts[0]
    t_in, t_out, t_reas, t_cr, t_cw, tokens_src = _extract_tokens_block(part0)

    raw_cost = part0.get("cost")
    if (
        raw_cost is not None
        and not isinstance(raw_cost, bool)
        and isinstance(raw_cost, (int, float))
        and math.isfinite(raw_cost)
        and raw_cost >= 0
    ):
        cost_usd: float | None = float(raw_cost)
        cost_src: Literal["PROVIDER_REPORTED", "UNAVAILABLE"] = "PROVIDER_REPORTED"
    else:
        cost_usd = None
        cost_src = "UNAVAILABLE"

    raw_reason = part0.get("reason")
    stop_reason = (
        redact_secrets(raw_reason.strip(), extra_secrets=extra_secrets)[:128]
        if isinstance(raw_reason, str) and raw_reason.strip()
        else None
    )

    return NdjsonMetricsResult(
        tokens_in=t_in,
        tokens_out=t_out,
        tokens_reasoning=t_reas,
        tokens_cache_read=t_cr,
        tokens_cache_write=t_cw,
        tokens_source=tokens_src,
        cost_usd=cost_usd,
        cost_source=cost_src,
        ndjson_step_count=step_count,
        stop_reason=stop_reason,
    )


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
        provider: str = "",
        endpoint: str = "",
        egress_verifier: Callable[[AgentProposalRequest, dict[str, Any]], None] | None = None,
        scoped_env: Mapping[str, str] | None = None,
        host_auth_path: Path | None = None,
        allow_loopback_http_for_test: bool = False,
    ) -> None:
        self._opencode_exe = opencode_exe
        self._runner = runner or _default_subprocess_runner
        self._env_source = env_source
        self._provider = provider.strip()
        self._endpoint = endpoint.strip()
        self._egress_verifier = egress_verifier
        self._scoped_env = scoped_env
        self._host_auth_path = host_auth_path
        self._allow_loopback_http_for_test = allow_loopback_http_for_test

    def effective_egress_metadata(self, request: AgentProposalRequest) -> dict[str, Any]:
        """Retorna destino e configuração efetivos que serão usados por ``opencode run``."""
        return {
            "provider": self._provider or request.provider.strip(),
            "model": request.model.strip(),
            "endpoint": self._endpoint or request.endpoint.strip(),
            "opencode_config_json": _build_restrictive_opencode_config(request.model),
        }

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
        request_hash = compute_proposal_request_hash(request)

        # 0. Bloqueio de divergência entre destino configurado e efetivo + verificador pré-egresso
        config_dict = _build_restrictive_opencode_config(request.model)
        if (
            (self._provider and request.provider.strip() and request.provider.strip() != self._provider)
            or (
                self._endpoint
                and request.endpoint.strip()
                and request.endpoint.strip() != self._endpoint
            )
        ):
            raise OpenCodeAdapterError("Divergência entre destino solicitado e destino efetivo do adaptador.")
        if self._egress_verifier is None:
            raise OpenCodeEgressUnverifiedError(
                "OpenCodeAdapter exige egress_verifier explícito antes de qualquer chamada externa."
            )
        self._egress_verifier(request, config_dict)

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
        host_env = self._get_env_source()
        proxy: LocalCredentialEgressProxy | None = None
        contextual_secrets: tuple[str, ...] = ()

        if request.egress_mode == "cloud_allowlisted":
            prov = _extract_model_provider(request.model) or (
                self._provider.lower() or request.provider.strip().lower()
            )
            real_credential = _resolve_trusted_provider_credential(
                host_env=host_env,
                model=request.model,
                egress_mode=request.egress_mode,
                scoped_env=self._scoped_env,
                host_auth_path=self._host_auth_path,
            )
            if not real_credential:
                raise OpenCodeAdapterError(
                    "Credencial real do provedor ausente ou provedor não suportado sob cloud_allowlisted."
                )
            real_credential = _validate_provider_credential_format(real_credential, provider=prov)
            upstream_base = self._endpoint or request.endpoint.strip() or None
            proxy = LocalCredentialEgressProxy(
                provider=prov,
                authorized_models=(request.model,),
                real_credential=real_credential,
                upstream_base_url=upstream_base,
                allow_loopback_http_for_test=self._allow_loopback_http_for_test,
            )

        sandbox_tmp = Path(tempfile.mkdtemp(prefix="cockpit_oc_"))
        work_dir = sandbox_tmp / "_oc_work"
        xdg_dir = sandbox_tmp / "_oc_xdg"

        cleanup_verified = True
        cleanup_error = ""
        try:
            work_dir.mkdir(parents=True, exist_ok=True)
            for sub in ("data", "config/opencode", "cache", "state", "tmp", "localappdata"):
                (xdg_dir / sub).mkdir(parents=True, exist_ok=True)

            if proxy is not None:
                proxy_base_url = proxy.start()
                contextual_secrets = build_contextual_secrets(
                    real_credential,
                    proxy.placeholder_token,
                )
                norm_model = normalize_model_for_provider(proxy.provider, request.model)
                opencode_cfg = _build_restrictive_opencode_config(
                    request.model,
                    proxy_provider=proxy.provider,
                    proxy_base_url=proxy_base_url,
                    proxy_placeholder=proxy.placeholder_token,
                    proxy_model_id=norm_model,
                )
            else:
                opencode_cfg = _build_restrictive_opencode_config(request.model)

            config_path = xdg_dir / "config" / "opencode" / "opencode.json"
            config_path.write_text(json.dumps(opencode_cfg, indent=2), encoding="utf-8")

            context_file = work_dir / "context_bundle.md"
            context_file.write_text(request.compiled_context, encoding="utf-8")
            os.chmod(context_file, 0o444)

            prompt = (
                f"Objetivo: {request.objective}\n"
                "Responda exclusivamente com JSON válido (sem texto extra nem markdown), "
                "contendo:\n"
                '- "proposal_kind": string obrigatória, exatamente "draft_plan" ou "patch_proposal";\n'
                '- "proposed_plan": objeto JSON ({...}), por exemplo {"steps": ["..."]} '
                '(obrigatório quando "proposal_kind" for "draft_plan"; nunca uma lista);\n'
                '- "proposed_patch_summary": string de texto '
                '(obrigatória e não vazia quando "proposal_kind" for "patch_proposal");\n'
                '- "proposed_files": lista JSON de strings com caminhos relativos, '
                'por exemplo ["src/a.py"] (nunca lista de objetos).\n'
                "Não execute alterações no projeto."
            )

            cmd = [
                exe,
                "run",
                "--standalone",
                "--format",
                "json",
                "--archived",
                "--title",
                "cockpit-proposal",
                "--agent",
                "cockpit_proposal_only",
                "--model",
                request.model,
                "--file",
                str(context_file),
                "--",
                prompt,
            ]
            minimal_env = _build_minimal_env(host_env, xdg_dir)
            invocation = OpenCodeInvocation(
                cmd=cmd,
                cwd=work_dir,
                env=minimal_env,
                timeout_seconds=request.timeout_seconds,
                max_output_bytes=request.max_output_bytes,
                context_file=context_file,
                opencode_config_path=config_path,
            )
            raw_res = self._runner(invocation)
        finally:
            if proxy is not None:
                proxy_closed = proxy.close()
                if not proxy_closed:
                    cleanup_verified = False
                    cleanup_error = "proxy_thread_not_terminated"
            if sys.exc_info()[0] is not None:
                with contextlib.suppress(OSError):
                    _rmtree_force(sandbox_tmp, max_attempts=3)
            else:
                fs_cleaned, fs_err = _rmtree_force(sandbox_tmp)
                if not fs_cleaned:
                    cleanup_verified = False
                    cleanup_error = redact_secrets(
                        fs_err or cleanup_error,
                        extra_secrets=contextual_secrets,
                    )

        finished_at = utc_now_iso()
        raw_stdout = raw_res.stdout_bytes.decode("utf-8", errors="replace")
        raw_stderr = raw_res.stderr_bytes.decode("utf-8", errors="replace")
        sanitized_stdout = redact_secrets(raw_stdout, extra_secrets=contextual_secrets)
        sanitized_stderr = redact_secrets(raw_stderr, extra_secrets=contextual_secrets)
        stream_complete = (
            raw_res.output_truncated is False
            and raw_res.timed_out is False
            and raw_res.cancelled is False
            and raw_res.termination_state == "termination_confirmed"
            and raw_res.exit_code == 0
            and raw_res.stream_readers_finished is True
        )
        ndjson_metrics = parse_opencode_ndjson_metrics(
            raw_stdout,
            stream_complete=stream_complete,
            extra_secrets=contextual_secrets,
        )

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
                tokens_in=ndjson_metrics.tokens_in,
                tokens_out=ndjson_metrics.tokens_out,
                tokens_reasoning=ndjson_metrics.tokens_reasoning,
                tokens_cache_read=ndjson_metrics.tokens_cache_read,
                tokens_cache_write=ndjson_metrics.tokens_cache_write,
                tokens_source=ndjson_metrics.tokens_source,
                cost_usd=ndjson_metrics.cost_usd,
                cost_source=ndjson_metrics.cost_source,
                ndjson_step_count=ndjson_metrics.ndjson_step_count,
                stop_reason=(
                    None
                    if status == AgentProposalStatus.SECRET_BLOCKED
                    else ndjson_metrics.stop_reason
                ),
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

        # 4. Bloqueio de segredos (estáticos ou contextuais) na saída bruta antes de aceitar qualquer proposta
        out_findings = detect_secrets(
            {"stdout": raw_stdout, "stderr": raw_stderr},
            field_path="opencode_output",
        )
        contextual_leaked = any(
            sec in raw_stdout or sec in raw_stderr for sec in contextual_secrets
        )
        if out_findings or contextual_leaked:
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

        if not raw_res.stream_readers_finished:
            return _make_result(
                status=AgentProposalStatus.INVALID_OUTPUT,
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
