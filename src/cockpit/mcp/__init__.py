"""Adaptador MCP stdio como porta de entrada fina da Governed Access Layer (GA).

Este pacote implementa o servidor MCP local via stdio. Não contém lógica de
domínio institucional: toda autenticação, autorização e decisão de divulgação
são delegadas exclusivamente à Governed Access Layer.
"""

from cockpit.mcp.server import create_mcp_server, main

__all__ = ["create_mcp_server", "main"]
