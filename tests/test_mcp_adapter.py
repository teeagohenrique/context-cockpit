"""Testes do adaptador MCP (Etapa F, bloco F1): fundação segura do servidor.

Cobre, com o servidor real em processo (streams em memória do SDK) e uma GA
espiã quando é preciso provar que a GA NÃO foi chamada:

- fonte única de finalidades (``TOOL_PURPOSE_MAP``) e simetria bidirecional;
- dispatch explícito e fail-closed (ferramenta desconhecida não alcança a GA);
- validação estrutural de argumentos antes da GA (campos extras e credenciais);
- ToolAnnotations em ``tools/list``;
- annotations não substituem a autorização real da GA.
"""

from __future__ import annotations

import ast
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import anyio
import pytest
from mcp.client.session import ClientSession
from mcp.server import InitializationOptions
from mcp.shared.memory import create_client_server_memory_streams
from mcp.types import ServerCapabilities

from cockpit.access import create_governed_access_layer
from cockpit.access.governed_access import TOOL_PURPOSE_MAP, GovernedAccessLayer
from cockpit.access.models import AccessPurpose, DisclosureDecision
from cockpit.domain.models import Project
from cockpit.mcp import server as mcp_server

SERVER_PY = Path(mcp_server.__file__)
TOOL_NAMES = (
    "get_project_brief",
    "get_envelope_state",
    "get_governed_knowledge",
    "get_compiled_context",
    "resolve_context_pointer",
)
EXTRA_KEYS = ("extra", "token", "raw_token")

EXPECTED_HINTS = {
    "readOnlyHint": True,
    "destructiveHint": False,
    "idempotentHint": True,
    "openWorldHint": False,
}
EXPECTED_HINTS_BY_TOOL = {
    "get_project_brief": EXPECTED_HINTS,
    "get_envelope_state": EXPECTED_HINTS,
    "get_governed_knowledge": EXPECTED_HINTS,
    "get_compiled_context": {
        "readOnlyHint": True,
        "destructiveHint": False,
        "openWorldHint": False,
    },
    "resolve_context_pointer": {
        "readOnlyHint": True,
        "destructiveHint": False,
        "openWorldHint": False,
    },
}
EXPECTED_TITLES = {
    "get_project_brief": "Resumo do projeto",
    "get_envelope_state": "Estado do envelope de missão",
    "get_governed_knowledge": "Conhecimento institucional governado",
    "get_compiled_context": "Get Compiled Context",
    "resolve_context_pointer": "Resolve Context Pointer",
}


def _valid_args(tool_name: str) -> dict[str, Any]:
    base: dict[str, Any] = {"project_id": "p", "request_id": "r"}
    if tool_name == "get_governed_knowledge":
        base["kind"] = "decisions"
    elif tool_name == "get_compiled_context":
        base["package_id"] = "pkg_1"
    elif tool_name == "resolve_context_pointer":
        base["package_id"] = "pkg_1"
        base["entity_id"] = "ent_1"
    return base


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@asynccontextmanager
async def _connected(ga: Any, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[ClientSession]:
    """Servidor MCP real em processo, com a GA informada, e cliente do SDK."""
    monkeypatch.setenv("COCKPIT_MCP_TOKEN", "token-teste-adaptador")
    monkeypatch.setattr(mcp_server, "_build_ga", lambda: ga)
    server = mcp_server.create_mcp_server()
    options = InitializationOptions(
        server_name=mcp_server.MCP_SERVER_NAME,
        server_version=mcp_server.MCP_SERVER_VERSION,
        capabilities=ServerCapabilities(tools={}),
    )
    async with (
        create_client_server_memory_streams() as (client_streams, server_streams),
        anyio.create_task_group() as tg,
    ):
        tg.start_soon(
            lambda: server.run(
                read_stream=server_streams[0],
                write_stream=server_streams[1],
                initialization_options=options,
                raise_exceptions=False,
            )
        )
        async with ClientSession(*client_streams) as session:
            await session.initialize()
            yield session
        tg.cancel_scope.cancel()


def _payload(result: Any) -> dict[str, Any]:
    return json.loads("".join(c.text for c in result.content if c.type == "text"))


def _spy_ga() -> MagicMock:
    return MagicMock(spec=GovernedAccessLayer)


def _denied() -> DisclosureDecision:
    return DisclosureDecision(allowed=False, reason_code="scope_denied", policy="local_only")


# ---------------------------------------------------------------------------
# F1.1 — fonte única de finalidades
# ---------------------------------------------------------------------------


def test_simetria_bidirecional_entre_ferramentas_mcp_e_mapa_de_finalidades() -> None:
    nomes_mcp = {tool["name"] for tool in mcp_server.MCP_TOOLS}
    assert nomes_mcp == set(TOOL_PURPOSE_MAP)
    assert set(mcp_server._build_tool_handlers(_spy_ga(), "t")) == nomes_mcp


def test_servidor_nao_mantem_mapa_de_finalidades_duplicado() -> None:
    assert not hasattr(mcp_server, "_TOOL_PURPOSE")
    tree = ast.parse(SERVER_PY.read_text(encoding="utf-8"))
    nomes = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}
    assert "_TOOL_PURPOSE" not in nomes
    assert mcp_server.TOOL_PURPOSE_MAP is TOOL_PURPOSE_MAP


def test_mapa_de_finalidades_usa_valores_validos_de_access_purpose() -> None:
    validos = {p.value for p in AccessPurpose}
    assert set(TOOL_PURPOSE_MAP.values()) <= validos


# ---------------------------------------------------------------------------
# F1.2 — dispatch explícito
# ---------------------------------------------------------------------------


def test_cada_ferramenta_e_encaminhada_somente_ao_seu_metodo_da_ga() -> None:
    ga = _spy_ga()
    handlers = mcp_server._build_tool_handlers(ga, "tok")

    handlers["get_project_brief"]({"project_id": "p", "request_id": "r"})
    ga.get_project_brief.assert_called_once_with(raw_token="tok", project_id="p", request_id="r")
    ga.get_envelope_state.assert_not_called()
    ga.get_governed_knowledge.assert_not_called()

    ga.reset_mock()
    handlers["get_envelope_state"](
        {"project_id": "p", "request_id": "r", "envelope_id": "e"}
    )
    ga.get_envelope_state.assert_called_once_with(
        raw_token="tok", project_id="p", envelope_id="e", request_id="r"
    )
    ga.get_project_brief.assert_not_called()
    ga.get_governed_knowledge.assert_not_called()

    ga.reset_mock()
    handlers["get_governed_knowledge"](
        {"project_id": "p", "request_id": "r", "kind": "memories", "limit": 10}
    )
    ga.get_governed_knowledge.assert_called_once_with(
        raw_token="tok", project_id="p", kind="memories", limit=10, request_id="r"
    )
    ga.get_project_brief.assert_not_called()
    ga.get_envelope_state.assert_not_called()
    ga.get_compiled_context.assert_not_called()

    ga.reset_mock()
    handlers["get_compiled_context"](
        {"project_id": "p", "request_id": "r", "package_id": "pkg_1"}
    )
    ga.get_compiled_context.assert_called_once_with(
        raw_token="tok", project_id="p", request_id="r", envelope_id=None, package_id="pkg_1"
    )
    ga.get_project_brief.assert_not_called()
    ga.get_envelope_state.assert_not_called()
    ga.get_governed_knowledge.assert_not_called()


@pytest.mark.anyio
async def test_ferramenta_desconhecida_retorna_tool_not_found_sem_chamar_a_ga(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ga = _spy_ga()
    async with _connected(ga, monkeypatch) as session:
        result = await session.call_tool(
            "ferramenta_inexistente", {"project_id": "p", "request_id": "r"}
        )
    assert result.is_error
    assert _payload(result)["reason_code"] == "tool_not_found"
    assert ga.mock_calls == []


# ---------------------------------------------------------------------------
# F1.3 — validação estrutural antes da GA
# ---------------------------------------------------------------------------


def test_campos_permitidos_derivam_do_schema_publicado() -> None:
    for tool in mcp_server.MCP_TOOLS:
        assert mcp_server._ALLOWED_FIELDS[tool["name"]] == frozenset(
            tool["inputSchema"]["properties"]
        )
        assert tool["inputSchema"]["additionalProperties"] is False


@pytest.mark.anyio
@pytest.mark.parametrize("tool_name", TOOL_NAMES)
@pytest.mark.parametrize("extra_key", EXTRA_KEYS)
async def test_campo_extra_ou_credencial_e_rejeitado_antes_da_ga(
    monkeypatch: pytest.MonkeyPatch, tool_name: str, extra_key: str
) -> None:
    ga = _spy_ga()
    arguments = {**_valid_args(tool_name), extra_key: "fake"}
    async with _connected(ga, monkeypatch) as session:
        result = await session.call_tool(tool_name, arguments)
    assert result.is_error
    payload = _payload(result)
    assert payload["reason_code"] == "invalid_request"
    assert "fake" not in json.dumps(payload)
    assert ga.mock_calls == []


@pytest.mark.anyio
@pytest.mark.parametrize("tool_name", TOOL_NAMES)
async def test_obrigatorios_ausentes_continuam_rejeitados_antes_da_ga(
    monkeypatch: pytest.MonkeyPatch, tool_name: str
) -> None:
    ga = _spy_ga()
    async with _connected(ga, monkeypatch) as session:
        faltando_request = await session.call_tool(tool_name, {"project_id": "p"})
        faltando_projeto = await session.call_tool(tool_name, {"request_id": "r"})
    assert _payload(faltando_request)["reason_code"] == "invalid_request"
    assert _payload(faltando_projeto)["reason_code"] == "invalid_request"
    assert ga.mock_calls == []


@pytest.mark.anyio
async def test_kind_ausente_ou_strings_em_branco_sao_rejeitados_antes_da_ga(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ga = _spy_ga()
    async with _connected(ga, monkeypatch) as session:
        sem_kind = await session.call_tool(
            "get_governed_knowledge", {"project_id": "p", "request_id": "r"}
        )
        espacos = await session.call_tool(
            "get_governed_knowledge",
            {"project_id": "   ", "request_id": "r", "kind": "decisions"},
        )
        kind_vazio = await session.call_tool(
            "get_governed_knowledge",
            {"project_id": "p", "request_id": "r", "kind": "  "},
        )
    for res in (sem_kind, espacos, kind_vazio):
        assert res.is_error
        assert _payload(res)["reason_code"] == "invalid_request"
    assert ga.mock_calls == []


@pytest.mark.anyio
@pytest.mark.parametrize("bad_limit", [True, False, "50", 3.14, ["x"]])
async def test_limit_tipo_invalido_ou_bool_rejeitado_antes_da_ga_sem_ecoar(
    monkeypatch: pytest.MonkeyPatch, bad_limit: Any
) -> None:
    ga = _spy_ga()
    async with _connected(ga, monkeypatch) as session:
        result = await session.call_tool(
            "get_governed_knowledge",
            {"project_id": "p", "request_id": "r", "kind": "decisions", "limit": bad_limit},
        )
    assert result.is_error
    payload = _payload(result)
    assert payload["reason_code"] == "invalid_request"
    if isinstance(bad_limit, str):
        assert bad_limit not in json.dumps(payload)
    assert ga.mock_calls == []


@pytest.mark.anyio
async def test_limit_valido_e_omitido_encaminhados_corretamente_a_ga(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ga = _spy_ga()
    ga.get_governed_knowledge.return_value = _denied()
    async with _connected(ga, monkeypatch) as session:
        await session.call_tool(
            "get_governed_knowledge",
            {"project_id": "p", "request_id": "r1", "kind": "evidence"},
        )
        assert ga.get_governed_knowledge.call_args.kwargs["limit"] is None
        await session.call_tool(
            "get_governed_knowledge",
            {"project_id": "p", "request_id": "r2", "kind": "evidence", "limit": 25},
        )
        assert ga.get_governed_knowledge.call_args.kwargs["limit"] == 25


@pytest.mark.anyio
@pytest.mark.parametrize("out_of_range", [0, -5, 101])
async def test_limit_fora_do_intervalo_rejeitado_pela_ga_real(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, out_of_range: int
) -> None:
    ga = create_governed_access_layer(tmp_path / "f2_range.db")
    project = ga.repo.create_project(Project(name="Range", north_star="Segurança"))
    ga.credentials.issue_credential(
        raw_token="token-teste-adaptador",
        client_id_institutional="cliente_range",
        allowed_purposes=[AccessPurpose.GOVERNED_KNOWLEDGE_READ.value],
        allowed_projects=[project.id],
        allowed_tools=["get_governed_knowledge"],
    )
    async with _connected(ga, monkeypatch) as session:
        result = await session.call_tool(
            "get_governed_knowledge",
            {
                "project_id": project.id,
                "request_id": f"r_{out_of_range}",
                "kind": "decisions",
                "limit": out_of_range,
            },
        )
    assert result.is_error
    payload = _payload(result)
    assert payload["allowed"] is False
    assert payload["reason_code"] == "invalid_request"
    assert payload["data"] is None


@pytest.mark.anyio
async def test_envelope_id_continua_opcional_em_get_envelope_state(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ga = _spy_ga()
    ga.get_envelope_state.return_value = _denied()
    async with _connected(ga, monkeypatch) as session:
        await session.call_tool("get_envelope_state", {"project_id": "p", "request_id": "r"})
    ga.get_envelope_state.assert_called_once()
    assert ga.get_envelope_state.call_args.kwargs["envelope_id"] is None


# ---------------------------------------------------------------------------
# F1.4 — ToolAnnotations
# ---------------------------------------------------------------------------


@pytest.mark.anyio
async def test_tools_list_expoe_title_e_annotations_exatas_nas_duas_ferramentas(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with _connected(_spy_ga(), monkeypatch) as session:
        listed = await session.list_tools()
    por_nome = {t.name: t for t in listed.tools}
    assert set(por_nome) == set(TOOL_NAMES)
    for nome, tool in por_nome.items():
        assert tool.title == EXPECTED_TITLES[nome]
        annotations = tool.annotations
        assert annotations is not None, nome
        assert annotations.title == EXPECTED_TITLES[nome]
        assert annotations.read_only_hint is True
        assert annotations.destructive_hint is False
        expected = EXPECTED_HINTS_BY_TOOL[nome]
        if "idempotentHint" in expected:
            assert annotations.idempotent_hint is True
        else:
            assert annotations.idempotent_hint is None
        assert annotations.open_world_hint is False
        dumped = annotations.model_dump(by_alias=True, exclude_none=True)
        assert {k: dumped[k] for k in expected} == expected


@pytest.mark.anyio
async def test_credencial_sem_escopo_continua_negada_apesar_de_read_only_hint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Annotations são metadados: a GA real nega quem não tem escopo."""
    ga = create_governed_access_layer(tmp_path / "f1_escopo.db")
    project = ga.repo.create_project(Project(name="Alvo", north_star="Segurança"))
    ga.credentials.issue_credential(
        raw_token="token-teste-adaptador",
        client_id_institutional="cliente_sem_escopo",
        allowed_purposes=[AccessPurpose.PROJECT_BRIEF_READ.value],
        allowed_projects=["outro_projeto"],
        allowed_tools=["get_project_brief"],
    )
    async with _connected(ga, monkeypatch) as session:
        listed = await session.list_tools()
        assert all(t.annotations and t.annotations.read_only_hint for t in listed.tools)
        result = await session.call_tool(
            "get_project_brief", {"project_id": project.id, "request_id": "r1"}
        )
    assert result.is_error
    payload = _payload(result)
    assert payload["allowed"] is False
    assert payload["reason_code"] == "scope_denied"
    assert payload["data"] is None


@pytest.mark.anyio
async def test_credencial_sem_escopo_negada_em_get_governed_knowledge(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ga = create_governed_access_layer(tmp_path / "f2_escopo_gk.db")
    project = ga.repo.create_project(Project(name="Alvo GK", north_star="Segurança"))
    ga.credentials.issue_credential(
        raw_token="token-teste-adaptador",
        client_id_institutional="cliente_sem_escopo_gk",
        allowed_purposes=[AccessPurpose.GOVERNED_KNOWLEDGE_READ.value],
        allowed_projects=["outro_projeto"],
        allowed_tools=["get_governed_knowledge"],
    )
    async with _connected(ga, monkeypatch) as session:
        result = await session.call_tool(
            "get_governed_knowledge",
            {"project_id": project.id, "request_id": "r_gk", "kind": "decisions"},
        )
    assert result.is_error
    payload = _payload(result)
    assert payload["allowed"] is False
    assert payload["reason_code"] == "scope_denied"
    assert payload["data"] is None
