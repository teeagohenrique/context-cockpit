"""Composition root externo (fora da TCB) para iniciar o servidor MCP com resolver externo."""

from __future__ import annotations

import subprocess
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from cockpit.mcp.server import create_mcp_server
from cockpit.mcp.server import main as mcp_server_main
from cockpit.retrieval.pointer_resolver import resolve_external_pointer_for_access
from cockpit.services.mission_executor import (
    _build_safe_mcp_pythonpath,
    sanitize_non_mcp_env,
)


def launch_wired_execution_mcp_server(
    mcp_env: Mapping[str, str],
    *,
    cwd: Path | None = None,
) -> subprocess.Popen[bytes]:
    """Inicia o subprocesso MCP externo (fora da TCB) com resolução externa conectada."""
    child_env = sanitize_non_mcp_env()
    child_env.update({str(k): str(v) for k, v in mcp_env.items()})
    src_dir = Path(__file__).resolve().parents[1]
    child_env["PYTHONPATH"] = _build_safe_mcp_pythonpath(
        src_dir,
        child_env.get("PYTHONPATH", ""),
        cwd=cwd,
    )
    return subprocess.Popen(
        [sys.executable, "-P", "-m", "cockpit.mcp_entrypoint"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=child_env,
        cwd=str(cwd) if cwd is not None else None,
    )


def create_wired_mcp_server() -> Any:
    """Instancia o servidor MCP com o adaptador governado de ponteiros externos."""
    return create_mcp_server(external_pointer_resolver=resolve_external_pointer_for_access)


def main() -> None:
    """Inicia o servidor MCP stdio com resolução externa conectada via DI."""
    mcp_server_main(external_pointer_resolver=resolve_external_pointer_for_access)


if __name__ == "__main__":  # pragma: no cover
    main()
