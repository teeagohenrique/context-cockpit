"""Testes de integração MCP com cliente e servidor stdio reais.

Inicia o servidor MCP como subprocesso real via ``stdio_client`` do SDK MCP,
comunica via JSON-RPC sobre stdio e valida: initialize, tools/list (schema
estrutural), tools/call com Governed Access Layer e ``MissionEnvelopeService``
reais, isolamento cross-project, auditoria de entrega, revogação na mesma
sessão, startup fail-closed, consumo do token do ambiente e encerramento por
EOF.

Usa o ``ClientSession`` do SDK MCP oficial (não mocks do servidor).
"""

from __future__ import annotations

import json
import os
import queue
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from mcp.client.session import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

from cockpit.access.audit import AuditStore
from cockpit.access.credentials import CredentialStore
from cockpit.access.models import AccessPurpose, AuditEventType
from cockpit.domain.models import (
    Decision,
    LifecycleState,
    Project,
    Stage,
    StageStatus,
)
from cockpit.mcp import server as mcp_server
from cockpit.repositories.database import Database
from cockpit.repositories.store import CockpitRepository
from cockpit.services.mission_envelope import MissionEnvelopeService

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src"

MCP_SERVER_CMD = [sys.executable, "-m", "cockpit.mcp.server"]

EXPECTED_TOOLS = {
    "get_project_brief",
    "get_envelope_state",
    "get_governed_knowledge",
    "get_compiled_context",
    "resolve_context_pointer",
}
EXPECTED_TITLES = {
    "get_project_brief": "Resumo do projeto",
    "get_envelope_state": "Estado do envelope de missão",
    "get_governed_knowledge": "Conhecimento institucional governado",
    "get_compiled_context": "Get Compiled Context",
    "resolve_context_pointer": "Resolve Context Pointer",
}


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def _child_env(extra: dict[str, str] | None = None, *, drop: tuple[str, ...] = ()) -> dict[str, str]:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(SRC)
    for key in drop:
        env.pop(key, None)
    if extra:
        env.update(extra)
    return env


def _start_params(env: dict[str, str] | None = None) -> StdioServerParameters:
    return StdioServerParameters(
        command=MCP_SERVER_CMD[0],
        args=MCP_SERVER_CMD[1:],
        env=_child_env(env),
        cwd=str(ROOT),
    )


def _text(resultado: Any) -> str:
    return "".join(c.text for c in resultado.content if c.type == "text")


def _payload(resultado: Any) -> dict[str, Any]:
    return json.loads(_text(resultado))


def _create_project_with_authorized_envelope(
    repo: CockpitRepository, name: str
) -> tuple[Project, Any]:
    project = repo.create_project(Project(name=name, north_star="Segurança"))
    stage = repo.create_stage(
        Stage(
            project_id=project.id,
            title="Etapa 1",
            objective="Testar envelope",
            scope=["python"],
            status=StageStatus.ACTIVE,
        )
    )
    decision = repo.create_decision(
        Decision(
            project_id=project.id,
            stage_id=stage.id,
            statement="Decisão de teste",
            rationale="Base",
            lifecycle_state=LifecycleState.APPROVED,
        )
    )
    svc = MissionEnvelopeService(repo)
    envelope = svc.create_envelope(
        project_id=project.id,
        goal_id="goal_1",
        base_ref="HEAD",
        objective="Testar autorização",
        decision_ids=[decision.id],
        allowed_write_paths=["src/app.py"],
        acceptance_criteria=["pytest passa"],
    )
    envelope = svc.validate_envelope(envelope.id, actor="validator")
    envelope = svc.authorize_envelope(
        envelope.id, authorized_by="humano", authorization_ref=decision.id
    )
    return project, envelope


def _issue(db: Database, raw_token: str, project_id: str) -> Any:
    _, cred = CredentialStore(db).issue_credential(
        raw_token=raw_token,
        client_id_institutional=project_id,
        allowed_purposes=[
            AccessPurpose.PROJECT_BRIEF_READ.value,
            AccessPurpose.ENVELOPE_STATE_READ.value,
            AccessPurpose.GOVERNED_KNOWLEDGE_READ.value,
        ],
        allowed_projects=[project_id],
        allowed_tools=[
            "get_project_brief",
            "get_envelope_state",
            "get_governed_knowledge",
        ],
    )
    return cred


# ---------------------------------------------------------------------------
# tools/list
# ---------------------------------------------------------------------------

_FORBIDDEN_FIELD_FRAGMENTS = (
    "token",
    "credential",
    "secret",
    "password",
    "passwd",
    "auth",
    "api_key",
    "apikey",
    "bearer",
)


def _property_names(schema: Any) -> list[str]:
    """Todas as chaves de ``properties`` em qualquer nível do schema."""
    nomes: list[str] = []
    if isinstance(schema, dict):
        props = schema.get("properties")
        if isinstance(props, dict):
            nomes.extend(props.keys())
        for valor in schema.values():
            nomes.extend(_property_names(valor))
    elif isinstance(schema, list):
        for item in schema:
            nomes.extend(_property_names(item))
    return nomes


@pytest.mark.anyio
async def test_protocolo_inicializar_listar_ferramentas_e_schema_sem_credencial(
    tmp_path: Path,
) -> None:
    """tools/list expõe exatamente 2 ferramentas e nenhum campo de credencial
    em ``inputSchema`` (inspeção estrutural das chaves)."""
    params = _start_params(
        {
            "COCKPIT_DB_PATH": str(tmp_path / "mcp_schema.db"),
            "COCKPIT_MCP_TOKEN": "token-teste-integracao",
        }
    )
    async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
        await session.initialize()
        listed = await session.list_tools()

    assert {t.name for t in listed.tools} == EXPECTED_TOOLS
    assert len(listed.tools) == 5

    for tool in listed.tools:
        assert tool.title == EXPECTED_TITLES[tool.name]
        assert tool.annotations is not None, tool.name
        assert tool.annotations.title == EXPECTED_TITLES[tool.name]
        assert tool.annotations.read_only_hint is True
        assert tool.annotations.destructive_hint is False
        if tool.name in ("get_compiled_context", "resolve_context_pointer"):
            assert tool.annotations.idempotent_hint is None
        else:
            assert tool.annotations.idempotent_hint is True
        assert tool.annotations.open_world_hint is False
        schema = tool.input_schema
        nomes = _property_names(schema)
        assert nomes, f"{tool.name}: schema sem propriedades."
        for nome in nomes:
            if nome == "max_tokens":
                continue
            for fragmento in _FORBIDDEN_FIELD_FRAGMENTS:
                assert fragmento not in nome.lower(), (
                    f"{tool.name}: campo '{nome}' sugere credencial no inputSchema."
                )
        # Nenhum campo extra pode ser aceito (impede o cliente de injetar credencial).
        assert schema.get("additionalProperties") is False, tool.name
        assert set(schema["properties"]) <= {
            "project_id",
            "envelope_id",
            "package_id",
            "request_id",
            "kind",
            "limit",
            "entity_id",
            "max_bytes",
            "max_tokens",
        }, tool.name


# ---------------------------------------------------------------------------
# Ferramenta desconhecida e vazamento do token
# ---------------------------------------------------------------------------


@pytest.mark.anyio
async def test_ferramenta_desconhecida_retorna_negacao_sem_revelar(tmp_path: Path) -> None:
    params = _start_params(
        {
            "COCKPIT_DB_PATH": str(tmp_path / "mcp_unknown.db"),
            "COCKPIT_MCP_TOKEN": "token-teste-integracao",
        }
    )
    async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
        await session.initialize()
        resultado = await session.call_tool("ferramenta_inexistente", {})
    assert resultado.is_error is True
    corpo = _payload(resultado)
    assert corpo["allowed"] is False
    assert corpo["reason_code"] == "tool_not_found"


@pytest.mark.anyio
async def test_token_nao_aparece_em_nenhuma_resposta_mcp(tmp_path: Path) -> None:
    """O token bruto não aparece em tools/list nem em respostas de tools/call
    (autorizada ou negada)."""
    raw_token = "token-bruto-super-secreto-integracao-abcdef1234567890"
    db_path = tmp_path / "mcp_leak.db"
    db = Database(db_path)
    project, envelope = _create_project_with_authorized_envelope(CockpitRepository(db), "Leak")
    _issue(db, raw_token, project.id)

    params = _start_params({"COCKPIT_DB_PATH": str(db_path), "COCKPIT_MCP_TOKEN": raw_token})
    async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
        await session.initialize()
        listed = await session.list_tools()
        ok = await session.call_tool(
            "get_envelope_state",
            {"project_id": project.id, "envelope_id": envelope.id, "request_id": "req_leak_ok"},
        )
        negado = await session.call_tool(
            "get_project_brief",
            {"project_id": "prj_inexistente", "request_id": "req_leak_deny"},
        )
    assert ok.is_error is not True
    assert negado.is_error is True
    blob = json.dumps([t.model_dump() for t in listed.tools], default=str)
    blob += _text(ok) + _text(negado)
    assert raw_token not in blob


# ---------------------------------------------------------------------------
# get_envelope_state com MissionEnvelopeService real + isolamento cross-project
# ---------------------------------------------------------------------------


@pytest.mark.anyio
async def test_get_envelope_state_via_mcp_usa_servico_real_e_audita_entrega(
    tmp_path: Path,
) -> None:
    """Chamada MCP real a ``get_envelope_state``: dados vindos do envelope
    persistido, via GA e ``MissionEnvelopeService`` reais; DELIVERY_ATTEMPTED
    registrado e TRANSPORT_WRITE_COMPLETED nunca emitido."""
    raw_token = "token-envelope-estado-1234567890"
    db_path = tmp_path / "mcp_env.db"
    db = Database(db_path)
    project, envelope = _create_project_with_authorized_envelope(CockpitRepository(db), "Env A")
    _issue(db, raw_token, project.id)

    params = _start_params({"COCKPIT_DB_PATH": str(db_path), "COCKPIT_MCP_TOKEN": raw_token})
    async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
        await session.initialize()
        resultado = await session.call_tool(
            "get_envelope_state",
            {
                "project_id": project.id,
                "envelope_id": envelope.id,
                "request_id": "req_env_ok",
            },
        )

    assert resultado.is_error is not True, _text(resultado)
    corpo = _payload(resultado)
    assert corpo["allowed"] is True
    data = corpo["data"]
    assert data["requested_envelope"]["envelope_id"] == envelope.id
    assert data["current_envelope"]["envelope_id"] == envelope.id
    assert data["operational_authorization"]["state"] == "AUTHORIZED"

    # Auditoria em banco real (conexão separada, após o servidor encerrar).
    tipos = [e.event_type for e in AuditStore(Database(db_path)).list_events(request_id="req_env_ok")]
    assert AuditEventType.DISCLOSURE_AUTHORIZED in tipos
    assert tipos.count(AuditEventType.DELIVERY_ATTEMPTED) == 1
    assert AuditEventType.TRANSPORT_WRITE_COMPLETED not in tipos
    assert tipos.index(AuditEventType.DISCLOSURE_AUTHORIZED) < tipos.index(
        AuditEventType.DELIVERY_ATTEMPTED
    )


@pytest.mark.anyio
async def test_get_envelope_state_isolamento_cross_project_anti_oraculo(
    tmp_path: Path,
) -> None:
    """Credencial do projeto A não consulta envelope do projeto B, e a
    resposta é indistinguível da de um projeto inexistente (anti-oráculo)."""
    raw_token = "token-cross-project-1234567890"
    db_path = tmp_path / "mcp_cross.db"
    db = Database(db_path)
    repo = CockpitRepository(db)
    proj_a, env_a = _create_project_with_authorized_envelope(repo, "Projeto A")
    proj_b, env_b = _create_project_with_authorized_envelope(repo, "Projeto B")
    _issue(db, raw_token, proj_a.id)  # escopo somente do projeto A

    params = _start_params({"COCKPIT_DB_PATH": str(db_path), "COCKPIT_MCP_TOKEN": raw_token})
    async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
        await session.initialize()
        em_escopo = await session.call_tool(
            "get_envelope_state",
            {"project_id": proj_a.id, "envelope_id": env_a.id, "request_id": "req_a"},
        )
        cross = await session.call_tool(
            "get_envelope_state",
            {"project_id": proj_b.id, "envelope_id": env_b.id, "request_id": "req_cross"},
        )
        inexistente = await session.call_tool(
            "get_envelope_state",
            {
                "project_id": "prj_inexistente_xyz",
                "envelope_id": "env_inexistente_xyz",
                "request_id": "req_inex",
            },
        )
        envelope_de_b_em_a = await session.call_tool(
            "get_envelope_state",
            {"project_id": proj_a.id, "envelope_id": env_b.id, "request_id": "req_b_em_a"},
        )

    assert em_escopo.is_error is not True
    assert _payload(em_escopo)["data"]["requested_envelope"]["envelope_id"] == env_a.id

    for negado in (cross, inexistente):
        assert negado.is_error is True
        corpo = _payload(negado)
        assert corpo["allowed"] is False
        assert corpo["reason_code"] == "scope_denied"
        assert corpo["data"] is None
    # Anti-oráculo: projeto existente fora do escopo == projeto inexistente.
    c, i = _payload(cross), _payload(inexistente)
    assert c["reason_code"] == i["reason_code"]
    assert c["metadata_minimal"] == i["metadata_minimal"]
    assert env_b.id not in _text(cross)
    assert proj_b.id not in json.dumps(c["data"])

    # Envelope de B pedido dentro do projeto A: nenhum dado de B é revelado.
    # (Observação: a GA atual não devolve resource_not_found aqui; ver relatório.
    # O contrato testado é a ausência de vazamento, não o reason_code.)
    corpo_b_em_a = _payload(envelope_de_b_em_a)
    assert env_b.id not in _text(envelope_de_b_em_a)
    assert proj_b.id not in _text(envelope_de_b_em_a)
    if corpo_b_em_a["allowed"]:
        assert corpo_b_em_a["data"]["project_id"] == proj_a.id
        assert corpo_b_em_a["data"]["requested_envelope"] is None
        assert corpo_b_em_a["data"]["current_envelope"]["envelope_id"] == env_a.id


# ---------------------------------------------------------------------------
# Token do ambiente: consumo (os.environ.pop) e startup fail-closed
# ---------------------------------------------------------------------------


def test_load_startup_token_le_e_consome_variavel_com_environ_pop() -> None:
    with patch.dict(os.environ, {"COCKPIT_MCP_TOKEN": "  segredo-startup  "}):
        with patch.object(os.environ, "pop", wraps=os.environ.pop) as spy:
            token = mcp_server._load_startup_token()
        spy.assert_any_call("COCKPIT_MCP_TOKEN", None)
        assert token == "segredo-startup"
        assert "COCKPIT_MCP_TOKEN" not in os.environ
        assert os.environ.get("COCKPIT_MCP_TOKEN") is None


@pytest.mark.parametrize("valor", [None, "", "   "])
def test_load_startup_token_ausente_ou_vazio_falha_fechado(valor: str | None) -> None:
    with patch.dict(os.environ, {}, clear=False):
        os.environ.pop("COCKPIT_MCP_TOKEN", None)
        if valor is not None:
            os.environ["COCKPIT_MCP_TOKEN"] = valor
        with pytest.raises(mcp_server.StartupCredentialError):
            mcp_server._load_startup_token()
        # Mesmo vazia, a variável é consumida.
        assert "COCKPIT_MCP_TOKEN" not in os.environ


@pytest.mark.parametrize("valor", [None, ""])
def test_processo_servidor_sem_token_encerra_com_erro_sem_escrever_no_stdout(
    tmp_path: Path, valor: str | None
) -> None:
    """Startup fail-closed em processo real: código de saída != 0 e stdout
    (reservado ao protocolo) vazio."""
    extra = {"COCKPIT_DB_PATH": str(tmp_path / "startup.db")}
    if valor is not None:
        extra["COCKPIT_MCP_TOKEN"] = valor
    proc = subprocess.run(
        MCP_SERVER_CMD,
        input=b"",
        capture_output=True,
        env=_child_env(extra, drop=("COCKPIT_MCP_TOKEN",) if valor is None else ()),
        cwd=str(ROOT),
        timeout=60,
        check=False,
    )
    assert proc.returncode != 0
    assert proc.stdout == b""
    assert b"StartupCredentialError" in proc.stderr or b"COCKPIT_MCP_TOKEN" in proc.stderr


# ---------------------------------------------------------------------------
# Revogação na MESMA sessão
# ---------------------------------------------------------------------------


@pytest.mark.anyio
async def test_revogacao_mid_session_na_mesma_clientsession(tmp_path: Path) -> None:
    """Uma única ClientSession: chamada 1 OK; revogação direta no SQLite sem
    encerrar a sessão; chamada 2 na mesma sessão é negada (authentication_failed)."""
    raw_token = "token-revogacao-mesma-sessao-1234567890"
    db_path = tmp_path / "mcp_rev.db"
    db = Database(db_path)
    repo = CockpitRepository(db)
    project = repo.create_project(Project(name="Projeto Revogacao", north_star="x"))
    cred = _issue(db, raw_token, project.id)

    params = _start_params({"COCKPIT_DB_PATH": str(db_path), "COCKPIT_MCP_TOKEN": raw_token})
    async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
        await session.initialize()

        antes = await session.call_tool(
            "get_project_brief",
            {"project_id": project.id, "request_id": "req_antes_revogacao"},
        )
        assert antes.is_error is not True, _text(antes)
        assert _payload(antes)["allowed"] is True

        # Revogação direta no SQLite, com a sessão MCP ainda aberta.
        store = CredentialStore(Database(db_path))
        store.revoke_credential(
            token_id=cred.token_id,
            revoked_by="admin-teste",
            rationale="Revogação mid-session (mesma ClientSession)",
        )
        assert store.is_revoked(cred.token_id) is True

        depois = await session.call_tool(
            "get_project_brief",
            {"project_id": project.id, "request_id": "req_depois_revogacao"},
        )

    assert depois.is_error is True
    corpo = _payload(depois)
    assert corpo["allowed"] is False
    assert corpo["reason_code"] == "authentication_failed"
    assert corpo["data"] is None

    tipos = [
        e.event_type
        for e in AuditStore(Database(db_path)).list_events(request_id="req_depois_revogacao")
    ]
    assert AuditEventType.IDENTITY_REJECTED in tipos
    assert AuditEventType.DELIVERY_ATTEMPTED not in tipos


# ---------------------------------------------------------------------------
# Encerramento por EOF
# ---------------------------------------------------------------------------


def test_encerramento_por_eof_termina_subprocesso(tmp_path: Path) -> None:
    """Após o handshake, o fechamento do stdin (EOF) encerra o subprocesso por
    conta própria (código 0). Sem temporizações arbitrárias: a sincronização
    é feita pela resposta ao ``initialize``; há timeout máximo e limpeza em
    ``finally`` (nenhum processo órfão)."""
    env = _child_env(
        {
            "COCKPIT_DB_PATH": str(tmp_path / "mcp_eof.db"),
            "COCKPIT_MCP_TOKEN": "token-eof-teste-1234567890",
        }
    )
    stderr_path = tmp_path / "eof_stderr.log"
    initialize = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "teste-eof", "version": "0"},
        },
    }
    with stderr_path.open("wb") as stderr_file:
        proc = subprocess.Popen(
            MCP_SERVER_CMD,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=stderr_file,
            env=env,
            cwd=str(ROOT),
        )
        try:
            assert proc.stdin is not None
            assert proc.stdout is not None
            stdout = proc.stdout
            primeira_linha: queue.Queue[bytes] = queue.Queue()
            threading.Thread(
                target=lambda: primeira_linha.put(stdout.readline()), daemon=True
            ).start()
            proc.stdin.write((json.dumps(initialize) + "\n").encode("utf-8"))
            proc.stdin.flush()
            try:
                linha = primeira_linha.get(timeout=60)
            except queue.Empty:
                pytest.fail("Servidor MCP não respondeu ao initialize (timeout).")
            resposta = json.loads(linha.decode("utf-8"))
            assert resposta.get("id") == 1
            assert "result" in resposta

            # O servidor ainda está vivo antes de fechar o stdin (EOF).
            assert proc.poll() is None
            proc.stdin.close()
            try:
                proc.wait(timeout=60)
            except subprocess.TimeoutExpired:
                pytest.fail("Servidor MCP não encerrou após EOF no stdin (timeout).")
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=10)
            if proc.stdout is not None:
                proc.stdout.close()

    assert proc.returncode == 0, stderr_path.read_text(encoding="utf-8", errors="replace")


@pytest.mark.anyio
async def test_get_governed_knowledge_via_stdio_real_e_audita_entrega(
    tmp_path: Path,
) -> None:
    """Chamada MCP real (subprocesso stdio) para get_governed_knowledge."""
    raw_token = "token-governed-knowledge-stdio-1234567890"
    db_path = tmp_path / "mcp_gk.db"
    db = Database(db_path)
    project, _ = _create_project_with_authorized_envelope(CockpitRepository(db), "GK Stdio")
    _issue(db, raw_token, project.id)

    params = _start_params({"COCKPIT_DB_PATH": str(db_path), "COCKPIT_MCP_TOKEN": raw_token})
    async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
        await session.initialize()
        resultado = await session.call_tool(
            "get_governed_knowledge",
            {
                "project_id": project.id,
                "kind": "decisions",
                "limit": 10,
                "request_id": "req_gk_stdio",
            },
        )

    assert resultado.is_error is not True, _text(resultado)
    corpo = _payload(resultado)
    assert corpo["allowed"] is True
    assert corpo["data"]["kind"] == "decisions"
    assert corpo["data"]["returned_count"] == 1
    assert corpo["data"]["truncated"] is False
    item = corpo["data"]["items"][0]
    assert item["epistemic"]["validity"] == "approved"
    assert item["provenance"]["source_method"] == "list_governed_decisions"

    tipos = [e.event_type for e in AuditStore(Database(db_path)).list_events(request_id="req_gk_stdio")]
    assert AuditEventType.DISCLOSURE_AUTHORIZED in tipos
    assert tipos.count(AuditEventType.DELIVERY_ATTEMPTED) == 1
    assert AuditEventType.TRANSPORT_WRITE_COMPLETED not in tipos
