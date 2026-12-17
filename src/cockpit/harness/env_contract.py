"""Minimal environment block contract for Windows AppContainer execution.

Design decisions (validated in the AppContainer spike):
- The 10-key set (``ComSpec``, ``LOCALAPPDATA``, ``OS``, ``PATH``, ``PATHEXT``,
  ``PROCESSOR_ARCHITECTURE``, ``SystemRoot``, ``TEMP``, ``TMP``, ``WINDIR``) is
  captured as an explicit, versioned profile (``PYTHON_APPCONTAINER_V1``) for
  ``python.exe -I`` rather than assumed universal for all future executables.
- Never pass ``lpEnvironment=NULL`` or use ``CreateEnvironmentBlock``: both leak
  host secrets, ``USERPROFILE``, ``PYTHON*``, ``VIRTUAL_ENV``, and hidden
  ``=X:`` drive-current-directory variables into the sandbox.
- ``LOCALAPPDATA`` defaults to the sandbox directory ``<cwd>\\_sb_localappdata``
  (matching spike v6c ``points_to_host_profile: false``,
  ``inside_sandbox: true``) so AppContainer rewrites child paths inside the
  sandbox using the pre-created ``ac_rel`` directories, never leaking host
  ``%LOCALAPPDATA%``.
- Serialize as UTF-16LE sorted by strict ASCII ``kv[0].upper()`` with an exact
  double-NUL terminator (``\\0\\0``) as required by ``CreateProcessW`` with
  ``CREATE_UNICODE_ENVIRONMENT``.
- Normalize ``PATH`` entries as absolute paths against an explicit allowlist,
  rejecting empty segments (``;;``) and relative entries.
"""

from __future__ import annotations

import ntpath
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

ALLOWED_ENV_KEYS: tuple[str, ...] = (
    "ComSpec",
    "LOCALAPPDATA",
    "OS",
    "PATH",
    "PATHEXT",
    "PROCESSOR_ARCHITECTURE",
    "SystemRoot",
    "TEMP",
    "TMP",
    "WINDIR",
)

_FORBIDDEN_KEY_PREFIXES: tuple[str, ...] = ("=", "PYTHON", "VIRTUAL_ENV")


class EnvContractError(ValueError):
    """Raised when an environment block violates the active EnvProfile contract."""


@dataclass(frozen=True)
class EnvProfile:
    """Explicit, versioned environment key contract for a harness target."""

    name: str
    allowed_keys: tuple[str, ...]
    forbidden_prefixes: tuple[str, ...] = _FORBIDDEN_KEY_PREFIXES

    @property
    def keys_by_upper(self) -> dict[str, str]:
        """Return uppercase-to-canonical key lookup."""
        return {k.upper(): k for k in self.allowed_keys}


PYTHON_APPCONTAINER_V1 = EnvProfile(
    name="python_appcontainer_v1",
    allowed_keys=ALLOWED_ENV_KEYS,
)


@dataclass(frozen=True)
class MinimalEnvSpec:
    """Validated 10-key environment specification for ``python_appcontainer_v1``."""

    comspec: str
    localappdata: str
    os_name: str
    path: str
    pathext: str
    processor_architecture: str
    system_root: str
    temp: str
    tmp: str
    windir: str

    def to_mapping(self) -> dict[str, str]:
        """Return the canonical 10-key dictionary."""
        return {
            "ComSpec": self.comspec,
            "LOCALAPPDATA": self.localappdata,
            "OS": self.os_name,
            "PATH": self.path,
            "PATHEXT": self.pathext,
            "PROCESSOR_ARCHITECTURE": self.processor_architecture,
            "SystemRoot": self.system_root,
            "TEMP": self.temp,
            "TMP": self.tmp,
            "WINDIR": self.windir,
        }


def build_default_path_allowlist(
    system_root: str,
    python_runtime_dir: str | None = None,
) -> tuple[str, ...]:
    """Build the explicit read-only directory allowlist for ``PATH``."""
    norm_root = ntpath.normpath(system_root.strip())
    entries = [
        ntpath.join(norm_root, "System32"),
        norm_root,
        ntpath.join(norm_root, "System32", "Wbem"),
        ntpath.join(norm_root, "System32", "WindowsPowerShell", "v1.0"),
    ]
    if python_runtime_dir:
        norm_py = ntpath.normpath(python_runtime_dir.strip())
        if norm_py:
            entries.append(norm_py)
    return tuple(entries)


def sanitize_path(
    raw_path: str,
    allowed_dirs: Sequence[str],
    *,
    reject_empty_segments: bool = True,
) -> str:
    """Normalize ``PATH`` as absolute entries and keep only ``allowed_dirs``.

    Rejects embedded NUL bytes, empty segments (``;;``) when
    ``reject_empty_segments=True``, and relative allowlist entries.
    """
    if "\x00" in raw_path:
        raise EnvContractError("PATH contains embedded NUL byte")

    allowed_norm: set[str] = set()
    for entry in allowed_dirs:
        cleaned = entry.strip().strip('"')
        if cleaned:
            normalized = ntpath.normpath(cleaned)
            if not ntpath.isabs(normalized):
                raise EnvContractError(f"Allowlist PATH entry must be absolute: {entry!r}")
            allowed_norm.add(ntpath.normcase(normalized))

    kept: list[str] = []
    seen: set[str] = set()
    for raw_entry in raw_path.split(";"):
        cleaned = raw_entry.strip().strip('"')
        if not cleaned:
            if reject_empty_segments:
                raise EnvContractError("PATH contains empty segment (e.g. ';;' or trailing ';')")
            continue
        normalized = ntpath.normpath(cleaned)
        if not ntpath.isabs(normalized):
            continue
        key = ntpath.normcase(normalized)
        if key in allowed_norm and key not in seen:
            seen.add(key)
            kept.append(normalized)

    return ";".join(kept)


def validate_env_mapping(
    env: Mapping[str, str],
    *,
    profile: EnvProfile = PYTHON_APPCONTAINER_V1,
) -> dict[str, str]:
    """Validate that ``env`` matches ``profile`` with safe keys and values."""
    if not isinstance(env, Mapping):
        raise EnvContractError("Environment must be a mapping")

    keys_by_upper = profile.keys_by_upper
    canonical: dict[str, str] = {}
    for raw_key, raw_val in env.items():
        if not isinstance(raw_key, str) or not isinstance(raw_val, str):
            raise EnvContractError("Environment keys and values must be strings")
        if not raw_key.isascii():
            raise EnvContractError(f"Environment key must be strict ASCII: {raw_key!r}")
        if "\x00" in raw_key or "\x00" in raw_val:
            raise EnvContractError(f"Embedded NUL byte in environment entry: {raw_key!r}")
        if "=" in raw_key:
            raise EnvContractError(f"Invalid '=' in environment key: {raw_key!r}")

        upper_key = raw_key.upper()
        for prefix in profile.forbidden_prefixes:
            if upper_key.startswith(prefix):
                raise EnvContractError(f"Forbidden environment key: {raw_key!r}")

        expected_key = keys_by_upper.get(upper_key)
        if expected_key is None:
            raise EnvContractError(
                f"Unexpected environment key outside profile {profile.name!r}: {raw_key!r}"
            )
        if expected_key in canonical:
            raise EnvContractError(f"Duplicate environment key (case-insensitive): {raw_key!r}")

        canonical[expected_key] = raw_val

    missing = [k for k in profile.allowed_keys if k not in canonical]
    if missing:
        raise EnvContractError(f"Missing required environment keys for {profile.name!r}: {missing}")

    return canonical


def serialize_env_utf16le(
    env: Mapping[str, str],
    *,
    profile: EnvProfile = PYTHON_APPCONTAINER_V1,
) -> bytes:
    """Validate and serialize ``env`` to a Win32 UTF-16LE environment block.

    Entries are sorted by strict ASCII ``kv[0].upper()`` and terminated with an
    exact double-NUL (``\\0\\0`` in UTF-16LE, i.e., 4 zero bytes).
    """
    canonical = validate_env_mapping(env, profile=profile)
    sorted_items = sorted(canonical.items(), key=lambda kv: kv[0].upper())
    payload = "\x00".join(f"{k}={v}" for k, v in sorted_items) + "\x00\x00"
    encoded = payload.encode("utf-16-le")

    if len(encoded) % 2 != 0:
        raise EnvContractError("Encoded UTF-16LE environment block has odd byte length")
    if not encoded.endswith(b"\x00\x00\x00\x00"):
        raise EnvContractError("Encoded environment block missing double-NUL terminator")
    if encoded.endswith(b"\x00\x00\x00\x00\x00\x00"):
        raise EnvContractError("Encoded environment block has extra trailing NUL")

    return encoded


def build_minimal_env_block(
    *,
    localappdata: str,
    sandbox_temp: str,
    system_root: str = r"C:\Windows",
    processor_architecture: str = "AMD64",
    raw_path: str | None = None,
    allowed_path_dirs: Sequence[str] | None = None,
    python_runtime_dir: str | None = None,
    comspec: str | None = None,
    pathext: str = ".COM;.EXE;.BAT;.CMD",
) -> tuple[dict[str, str], bytes]:
    """Construct and serialize the ``python_appcontainer_v1`` environment."""
    norm_sysroot = ntpath.normpath(system_root)
    allowlist = (
        tuple(allowed_path_dirs)
        if allowed_path_dirs is not None
        else build_default_path_allowlist(norm_sysroot, python_runtime_dir=python_runtime_dir)
    )
    source_path = ";".join(allowlist) if raw_path is None else raw_path
    sanitized_path = sanitize_path(source_path, allowlist, reject_empty_segments=True)
    if not sanitized_path:
        raise EnvContractError("Sanitized PATH is empty after allowlist filtering")

    resolved_comspec = comspec or ntpath.join(norm_sysroot, "System32", "cmd.exe")
    spec = MinimalEnvSpec(
        comspec=resolved_comspec,
        localappdata=ntpath.normpath(localappdata),
        os_name="Windows_NT",
        path=sanitized_path,
        pathext=pathext,
        processor_architecture=processor_architecture,
        system_root=norm_sysroot,
        temp=ntpath.normpath(sandbox_temp),
        tmp=ntpath.normpath(sandbox_temp),
        windir=norm_sysroot,
    )
    mapping = spec.to_mapping()
    return mapping, serialize_env_utf16le(mapping, profile=PYTHON_APPCONTAINER_V1)
