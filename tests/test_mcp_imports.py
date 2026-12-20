"""Teste estático AST: fronteira de imports do adaptador MCP.

O adaptador MCP (``src/cockpit/mcp/``) é uma porta de entrada fina da
Governed Access Layer. Não pode acessar SQLite diretamente nem importar
repositórios ou serviços de domínio que contornem a GA.

Regra (sem sobreposição entre listas):
- Proibido, com precedência absoluta: ``sqlite3``, ``cockpit.repositories.*``
  e ``cockpit.services.*``.
- Dentro de ``cockpit``, somente a fronteira pública ``cockpit.access.*`` e o
  próprio pacote ``cockpit.mcp.*`` são permitidos.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
MCP_DIR = ROOT / "src" / "cockpit" / "mcp"
MCP_PACKAGE = "cockpit.mcp"

# Prefixos proibidos (módulo igual ao prefixo ou submódulo dele).
FORBIDDEN_PREFIXES: tuple[str, ...] = (
    "sqlite3",
    "cockpit.repositories",
    "cockpit.services",
)

# Prefixos permitidos dentro de ``cockpit``. Não podem se sobrepor aos proibidos.
PERMITTED_COCKPIT_PREFIXES: tuple[str, ...] = (
    "cockpit.access",
    "cockpit.mcp",
)


def _matches(name: str, prefix: str) -> bool:
    return name == prefix or name.startswith(prefix + ".")


def _qualified_imports(tree: ast.AST, package: str = MCP_PACKAGE) -> list[str]:
    """Nomes totalmente qualificados importados (inclui imports tardios e
    relativos resolvidos a partir de ``package``).

    ``from a.b import c`` produz ``a.b`` e ``a.b.c`` (``c`` pode ser submódulo).
    """
    names: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                base_parts = package.split(".")
                base_parts = base_parts[: len(base_parts) - (node.level - 1)]
                base = ".".join(base_parts)
                module = f"{base}.{node.module}" if node.module else base
            else:
                module = node.module or ""
            names.append(module)
            names.extend(f"{module}.{alias.name}" for alias in node.names)
    return names


def find_violations(source: str, package: str = MCP_PACKAGE) -> list[str]:
    """Retorna as importações que violam a fronteira do adaptador MCP."""
    violations: list[str] = []
    for name in _qualified_imports(ast.parse(source), package):
        if any(_matches(name, p) for p in FORBIDDEN_PREFIXES) or (
            _matches(name, "cockpit")
            and name != "cockpit"
            and not any(_matches(name, p) for p in PERMITTED_COCKPIT_PREFIXES)
        ):
            violations.append(name)
    return sorted(set(violations))


def test_listas_nao_se_sobrepoem() -> None:
    """Nenhum prefixo permitido pode estar contido em um proibido (nem o inverso)."""
    for perm in PERMITTED_COCKPIT_PREFIXES:
        for forb in FORBIDDEN_PREFIXES:
            assert not _matches(perm, forb), f"{perm} sobrepõe proibido {forb}"
            assert not _matches(forb, perm), f"{forb} sobrepõe permitido {perm}"


@pytest.mark.parametrize(
    "source",
    [
        "import sqlite3",
        "import sqlite3 as db",
        "from sqlite3 import Error",
        "from cockpit.repositories.store import CockpitRepository",
        "from cockpit.repositories.store import CockpitRepository as Repo",
        "import cockpit.repositories.store",
        "from cockpit.repositories.database import Database",
        "from cockpit.repositories import database",
        "from cockpit import repositories",
        "from cockpit.services.mission_envelope import MissionEnvelopeService",
        "import cockpit.services.compiler",
        "from cockpit.services import governance",
        "from cockpit import services",
        "from .. import services",
        "from ..repositories import store",
        "from ..services.mission_envelope import MissionEnvelopeService",
        "def f():\n    import sqlite3\n",
        "def f():\n    from cockpit.repositories.store import CockpitRepository\n",
        "from cockpit.domain.models import Project",
    ],
)
def test_importacoes_proibidas_sao_rejeitadas(source: str) -> None:
    """Casos antes vulneráveis (store/database) e variantes devem ser rejeitados."""
    assert find_violations(source), f"Importação proibida não detectada: {source!r}"


@pytest.mark.parametrize(
    "source",
    [
        "from cockpit.access import create_governed_access_layer",
        "from cockpit.access.governed_access import AuditPersistenceError",
        "from cockpit.access.models import AccessPurpose",
        "from cockpit.access.credentials import CredentialAuthenticationError",
        "import json, logging, os\nfrom typing import Any\nimport anyio",
        "from mcp.server.lowlevel import Server",
        "from cockpit.mcp.server import main",
        "from .server import main",
    ],
)
def test_importacoes_permitidas_sao_aceitas(source: str) -> None:
    assert find_violations(source) == []


def test_modulos_do_adaptador_mcp_respeitam_a_fronteira() -> None:
    """Todos os ``.py`` de ``src/cockpit/mcp/`` respeitam a fronteira."""
    arquivos = sorted(MCP_DIR.glob("*.py"))
    assert arquivos, "Nenhum arquivo encontrado em src/cockpit/mcp/."
    assert MCP_DIR / "server.py" in arquivos
    for arquivo in arquivos:
        violacoes = find_violations(arquivo.read_text(encoding="utf-8"))
        assert not violacoes, f"{arquivo.name}: importações proibidas {violacoes}"


def test_servidor_mcp_nao_importa_sqlite3_direto() -> None:
    """O servidor MCP nunca importa sqlite3 (nem tardiamente)."""
    tree = ast.parse((MCP_DIR / "server.py").read_text(encoding="utf-8"))
    assert not any(_matches(n, "sqlite3") for n in _qualified_imports(tree))
