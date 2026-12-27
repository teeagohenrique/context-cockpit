"""Composition root externo (fora da TCB) para iniciar o servidor MCP com resolver externo."""

from __future__ import annotations

from typing import Any

from cockpit.mcp.server import create_mcp_server
from cockpit.mcp.server import main as mcp_server_main
from cockpit.retrieval.pointer_resolver import resolve_external_pointer_for_access


def create_wired_mcp_server() -> Any:
    """Instancia o servidor MCP com o adaptador governado de ponteiros externos."""
    return create_mcp_server(external_pointer_resolver=resolve_external_pointer_for_access)


def main() -> None:
    """Inicia o servidor MCP stdio com resolução externa conectada via DI."""
    mcp_server_main(external_pointer_resolver=resolve_external_pointer_for_access)


if __name__ == "__main__":  # pragma: no cover
    main()
