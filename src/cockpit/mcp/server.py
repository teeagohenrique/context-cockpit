"""Servidor MCP stdio como adaptador fino da Governed Access Layer (GA).

Este módulo implementa o servidor MCP local via stdio utilizando o SDK MCP
Python oficial (versão 2.3.0). O servidor é uma porta de entrada para a GA:
não implementa políticas institucionais, não acessa SQLite diretamente e não
cria decisões de autorização próprias. Toda operação atravessa a GA.

Exposição:
- exatamente duas ferramentas read-only: ``get_project_brief`` e
  ``get_envelope_state``.
- credencial lida da variável de ambiente ``COCKPIT_MCP_TOKEN`` no startup e
  removida imediatamente de ``os.environ``.

Auditoria de entrega (contrato da Etapa E):
- Quando a GA autoriza a revelação (``disclosure.allowed``), o adaptador
  registra ``DELIVERY_ATTEMPTED`` via ``ga.record_delivery_event`` ANTES de
  devolver o resultado ao SDK. Se esse registro não puder ser persistido, a
  operação falha de forma fechada (nenhum dado é devolvido).
- ``TRANSPORT_WRITE_FAILED`` só é registrado quando o próprio adaptador observa
  uma falha de serialização do resultado.
- ``TRANSPORT_WRITE_COMPLETED`` NUNCA é emitido aqui. No SDK ``mcp`` 2.3.0, o
  handler apenas retorna o resultado; a escrita em stdout ocorre depois, em
  uma tarefa separada do transporte (``stdio_server``), sem callback ou
  confirmação por mensagem. Não há, portanto, evidência observável pelo
  adaptador de que a escrita foi concluída.
"""

from __future__ import annotations

import json
import logging
import os
from typing import Any

import anyio

from cockpit.access import create_governed_access_layer
from cockpit.access.credentials import CredentialAuthenticationError
from cockpit.access.governed_access import (
    PUBLIC_AUTH_FAILED,
    AuditPersistenceError,
    GovernedAccessLayer,
)
from cockpit.access.models import (
    AccessPurpose,
    AuditDecision,
    AuditDeliveryResult,
    AuditEventType,
)

logger = logging.getLogger("cockpit.mcp")

# Nome e versão do servidor MCP.
MCP_SERVER_NAME = "cockpit-ga"
MCP_SERVER_VERSION = "1.0.0"

# Ferramentas expostas pelo adaptador MCP (exatamente duas, read-only).
MCP_TOOLS: list[dict[str, Any]] = [
    {
        "name": "get_project_brief",
        "description": "Resumo institucional de um projeto, governado pela GA.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_id": {
                    "type": "string",
                    "description": "Identificador do projeto dentro do escopo autorizado.",
                },
                "request_id": {
                    "type": "string",
                    "description": "Identificador de correlação da requisição.",
                },
            },
            "required": ["project_id", "request_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "get_envelope_state",
        "description": "Estado de envelope de missão, governado pela GA.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_id": {
                    "type": "string",
                    "description": "Identificador do projeto dentro do escopo autorizado.",
                },
                "envelope_id": {
                    "type": "string",
                    "description": "Identificador do envelope solicitado (versão antiga ou atual).",
                },
                "request_id": {
                    "type": "string",
                    "description": "Identificador de correlação da requisição.",
                },
            },
            "required": ["project_id", "request_id"],
            "additionalProperties": False,
        },
    },
]

# Ferramenta -> finalidade institucional (usada na auditoria de entrega).
_TOOL_PURPOSE: dict[str, str] = {
    "get_project_brief": AccessPurpose.PROJECT_BRIEF_READ.value,
    "get_envelope_state": AccessPurpose.ENVELOPE_STATE_READ.value,
}

# Caminho padrão do banco SQLite, resolvido em runtime (ver ``_resolve_db_path``).
_DEFAULT_DB_PATH = "data/cockpit.db"


class StartupCredentialError(ValueError):
    """Credencial de startup (``COCKPIT_MCP_TOKEN``) ausente ou vazia."""


def _resolve_db_path() -> str:
    """Resolve o caminho do banco em runtime, respeitando ``COCKPIT_DB_PATH``."""
    return os.environ.get("COCKPIT_DB_PATH", _DEFAULT_DB_PATH)


def _load_startup_token() -> str:
    """Lê a credencial de ``COCKPIT_MCP_TOKEN`` uma única vez no startup.

    A variável é removida de ``os.environ`` imediatamente após a leitura para
    reduzir herança acidental em processos filhos. Não armazena o token em
    atributo de classe nem expõe em logs.

    Raises:
        StartupCredentialError: se a variável estiver ausente ou vazia
            (fail-closed).
    """
    raw_token = os.environ.pop("COCKPIT_MCP_TOKEN", None)
    if not raw_token or not raw_token.strip():
        logger.critical(
            "COCKPIT_MCP_TOKEN ausente ou vazia. O servidor MCP não pode iniciar sem credencial."
        )
        raise StartupCredentialError("COCKPIT_MCP_TOKEN ausente ou vazia.")
    return raw_token.strip()


def _build_ga() -> GovernedAccessLayer:
    """Constrói uma instância da Governed Access Layer usando a fábrica
    institucional ``cockpit.access.create_governed_access_layer``.

    O caminho do banco é resolvido em runtime (não na importação do módulo).
    Não importa nem constrói diretamente módulos de serviço ou repositório
    fora da camada de acesso governado.
    """
    return create_governed_access_layer(_resolve_db_path())


def _decision_to_mcp_result(decision: Any, *, is_error: bool = False) -> dict[str, Any]:
    """Converte uma ``DisclosureDecision`` em dicionário serializável para o
    ``structuredContent`` do MCP.

    Nunca inclui o token bruto. Quando ``allowed`` é False, ``data`` é None.
    """
    return {
        "allowed": decision.allowed,
        "reason_code": decision.reason_code,
        "policy": decision.policy,
        "data": decision.data,
        "metadata_minimal": getattr(decision, "metadata_minimal", {}) or {},
        "project_id": getattr(decision, "project_id", None),
        "tool": getattr(decision, "tool", None),
        "purpose": getattr(decision, "purpose", None),
        "is_error": is_error,
    }


def _make_disclosure_decision_stub(
    *,
    reason_code: str,
    project_id: str,
    tool: str,
    purpose: str,
) -> Any:
    """Cria um objeto mínimo compatível com ``DisclosureDecision`` para erros
    de auditoria/serialização, sem expor o token bruto nem dados."""
    return type(
        "DisclosureDecisionStub",
        (),
        {
            "allowed": False,
            "reason_code": reason_code,
            "policy": "local_only",
            "data": None,
            "metadata_minimal": {},
            "project_id": project_id,
            "tool": tool,
            "purpose": purpose,
        },
    )()


def _prepare_delivery(
    ga: GovernedAccessLayer,
    raw_token: str,
    *,
    tool: str,
    purpose: str,
    project_id: str,
    request_id: str,
    decision: Any,
) -> tuple[Any, str | None]:
    """Aplica a auditoria de entrega a uma decisão autorizada.

    Retorna ``(decisão_final, texto_serializado)``. Se a decisão original foi
    negada, é devolvida sem alteração. Se algo falhar de forma observável
    (autenticação para obter a identidade da auditoria, persistência de
    ``DELIVERY_ATTEMPTED`` ou serialização), devolve uma negação sem dados
    (fail-closed) com texto ``None``.

    Nunca emite ``TRANSPORT_WRITE_COMPLETED`` (ver docstring do módulo).
    Não há retry automático.
    """
    if not decision.allowed:
        return decision, None

    def _denied(reason_code: str) -> tuple[Any, None]:
        return (
            _make_disclosure_decision_stub(
                reason_code=reason_code,
                project_id=project_id,
                tool=tool,
                purpose=purpose,
            ),
            None,
        )

    # Identidade institucional para o evento de auditoria. Produzida pela GA
    # (revalidada contra o registro); o adaptador não constrói AuthContext.
    try:
        auth_ctx = ga.credentials.authenticate(raw_token, purpose=purpose)
    except CredentialAuthenticationError:
        return _denied(PUBLIC_AUTH_FAILED)

    event_common: dict[str, Any] = {
        "token_id": auth_ctx.token_id,
        "client_id_institutional": auth_ctx.client_id_institutional,
        "project_id": project_id,
        "tool": tool,
        "request_id": request_id,
        "purpose": purpose,
        "policy": decision.policy,
    }

    try:
        ga.record_delivery_event(
            event_type=AuditEventType.DELIVERY_ATTEMPTED,
            decision=AuditDecision.ATTEMPTED,
            delivery_result=AuditDeliveryResult.NOT_ATTEMPTED,
            **event_common,
        )
    except AuditPersistenceError as exc:
        return _denied(exc.reason_code)

    # Falha de serialização é observável pelo adaptador.
    try:
        text = json.dumps(_decision_to_mcp_result(decision), ensure_ascii=False)
    except (TypeError, ValueError):
        try:
            ga.record_delivery_event(
                event_type=AuditEventType.TRANSPORT_WRITE_FAILED,
                decision=AuditDecision.FAILED,
                delivery_result=AuditDeliveryResult.FAILED,
                reason_code="serialization_failed",
                **event_common,
            )
        except AuditPersistenceError:
            logger.error("Falha ao auditar TRANSPORT_WRITE_FAILED (sem retry).")
        return _denied("serialization_failed")

    return decision, text


def create_mcp_server() -> Any:
    """Cria e configura o servidor MCP com os handlers de ferramentas.

    O servidor não acessa SQLite diretamente: toda operação protegida é
    encaminhada à Governed Access Layer.
    """
    from mcp.server.lowlevel import Server
    from mcp.types import (
        CallToolResult,
        ListToolsResult,
        TextContent,
        Tool,
    )

    raw_token = _load_startup_token()
    ga = _build_ga()

    def _result(decision: Any, text: str | None = None) -> CallToolResult:
        if text is None:
            payload = _decision_to_mcp_result(decision)
            text = json.dumps(payload, ensure_ascii=False)
        return CallToolResult(
            content=[TextContent(type="text", text=text)],
            isError=not decision.allowed,
            structuredContent=_decision_to_mcp_result(decision),
        )

    async def _list_tools_handler(context: Any, params: Any | None) -> ListToolsResult:
        return ListToolsResult(
            tools=[
                Tool(
                    name=tool["name"],
                    description=tool["description"],
                    inputSchema=tool["inputSchema"],
                )
                for tool in MCP_TOOLS
            ]
        )

    async def _call_tool_handler(context: Any, params: Any) -> CallToolResult:
        name = params.name
        arguments = params.arguments or {}
        project_id = arguments.get("project_id")
        request_id = arguments.get("request_id")
        envelope_id = arguments.get("envelope_id")

        if name not in _TOOL_PURPOSE:
            # Ferramenta desconhecida: negação genérica (não revela se existe).
            return CallToolResult(
                content=[
                    TextContent(
                        type="text",
                        text=json.dumps(
                            {
                                "allowed": False,
                                "reason_code": "tool_not_found",
                                "policy": "local_only",
                                "data": None,
                                "metadata_minimal": {
                                    "tool": name,
                                    "error": "Ferramenta não reconhecida pelo adaptador MCP.",
                                },
                            },
                            ensure_ascii=False,
                        ),
                    )
                ],
                isError=True,
            )

        if not project_id or not request_id:
            return CallToolResult(
                content=[
                    TextContent(
                        type="text",
                        text=json.dumps(
                            {
                                "allowed": False,
                                "reason_code": "invalid_request",
                                "policy": "local_only",
                                "data": None,
                                "metadata_minimal": {
                                    "error": "project_id e request_id são obrigatórios."
                                },
                            },
                            ensure_ascii=False,
                        ),
                    )
                ],
                isError=True,
            )

        purpose = _TOOL_PURPOSE[name]
        try:
            if name == "get_project_brief":
                decision = ga.get_project_brief(
                    raw_token=raw_token,
                    project_id=project_id,
                    request_id=request_id,
                )
            else:
                decision = ga.get_envelope_state(
                    raw_token=raw_token,
                    project_id=project_id,
                    envelope_id=envelope_id,
                    request_id=request_id,
                )
        except AuditPersistenceError as exc:
            stub = _make_disclosure_decision_stub(
                reason_code=exc.reason_code,
                project_id=project_id,
                tool=name,
                purpose=purpose,
            )
            return _result(stub)

        final_decision, text = _prepare_delivery(
            ga,
            raw_token,
            tool=name,
            purpose=purpose,
            project_id=project_id,
            request_id=request_id,
            decision=decision,
        )
        return _result(final_decision, text)

    server = Server(
        name=MCP_SERVER_NAME,
        version=MCP_SERVER_VERSION,
        instructions=(
            "Servidor MCP stdio da Governed Access Layer do Cockpit de Contexto. "
            "Expõe get_project_brief e get_envelope_state. Toda operação "
            "atravessa a GA; não é um segundo gateway institucional."
        ),
        on_list_tools=_list_tools_handler,
        on_call_tool=_call_tool_handler,
    )

    return server


def main() -> None:
    """Ponto de entrada do servidor MCP stdio.

    Inicializa o servidor, lê a credencial de startup e roda o loop stdio.
    Toda saída de diagnóstico vai para stderr; stdout é reservado a
    mensagens JSON-RPC do protocolo MCP.
    """
    from mcp.server import InitializationOptions
    from mcp.server.stdio import stdio_server
    from mcp.types import ServerCapabilities

    server = create_mcp_server()

    async def _run() -> None:
        async with stdio_server() as (read_stream, write_stream):
            await server.run(
                read_stream=read_stream,
                write_stream=write_stream,
                initialization_options=InitializationOptions(
                    server_name=MCP_SERVER_NAME,
                    server_version=MCP_SERVER_VERSION,
                    capabilities=ServerCapabilities(tools={}),
                ),
                raise_exceptions=False,
            )

    anyio.run(_run)


if __name__ == "__main__":  # pragma: no cover
    main()
