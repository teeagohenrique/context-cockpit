"""Servidor MCP stdio como adaptador fino da Governed Access Layer (GA).

Este módulo implementa o servidor MCP local via stdio utilizando o SDK MCP
Python oficial (versão 2.3.0). O servidor é uma porta de entrada para a GA:
não implementa políticas institucionais, não acessa SQLite diretamente e não
cria decisões de autorização próprias. Toda operação atravessa a GA.

Exposição:
- exatamente três ferramentas read-only: ``get_project_brief``,
  ``get_envelope_state`` e ``get_governed_knowledge``.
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
from collections.abc import Callable
from typing import Any

import anyio

from cockpit.access import create_governed_access_layer
from cockpit.access.credentials import CredentialAuthenticationError
from cockpit.access.governed_access import (
    PUBLIC_AUTH_FAILED,
    TOOL_PURPOSE_MAP,
    AuditPersistenceError,
    GovernedAccessLayer,
    serialize_disclosure_decision,
)
from cockpit.access.models import (
    AuditDecision,
    AuditDeliveryResult,
    AuditEventType,
)

logger = logging.getLogger("cockpit.mcp")

# Nome e versão do servidor MCP.
MCP_SERVER_NAME = "cockpit-ga"
MCP_SERVER_VERSION = "1.0.0"

# ToolAnnotations compartilhadas pelas ferramentas read-only.
#
# As annotations são metadados DECLARATIVOS para clientes MCP (dicas, não
# garantias). Elas NÃO concedem autorização e NÃO substituem autenticação,
# autorização nem auditoria: a GA continua sendo a única autoridade e revalida
# a credencial a cada chamada.
#
# ``readOnlyHint=True`` significa ausência de alteração dos DADOS DE DOMÍNIO.
# A operação ainda gera escrita append-only em ``mcp_audit_events``; leitura de
# domínio não significa ausência absoluta de efeitos colaterais. Por isso,
# ``destructiveHint`` e ``idempotentHint`` são informativos (o SDK os define
# como significativos apenas quando ``readOnlyHint`` é falso).
_READ_ONLY_TOOL_HINTS: dict[str, bool] = {
    "readOnlyHint": True,
    "destructiveHint": False,
    "idempotentHint": True,
    "openWorldHint": False,
}

# ``get_compiled_context`` omite ``idempotentHint`` explicitamente por gerar
# registro append-only em ``mcp_audit_events`` a cada chamada (ADR-019, Seção 10).
_COMPILED_CONTEXT_TOOL_HINTS: dict[str, bool] = {
    "readOnlyHint": True,
    "destructiveHint": False,
    "openWorldHint": False,
}

# Ferramentas expostas pelo adaptador MCP (exatamente quatro, read-only nos dados de domínio).
# A fonte única de verdade ferramenta -> finalidade é ``TOOL_PURPOSE_MAP`` (GA);
# o adaptador não mantém mapa próprio.
MCP_TOOLS: list[dict[str, Any]] = [
    {
        "name": "get_project_brief",
        "title": "Resumo do projeto",
        "description": "Resumo institucional de um projeto, governado pela GA.",
        "annotations": _READ_ONLY_TOOL_HINTS,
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
        "title": "Estado do envelope de missão",
        "description": "Estado de envelope de missão, governado pela GA.",
        "annotations": _READ_ONLY_TOOL_HINTS,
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
    {
        "name": "get_governed_knowledge",
        "title": "Conhecimento institucional governado",
        "description": (
            "Consulta conhecimento institucional governado (decisions, memories, evidence) "
            "de um projeto, sob políticas da GA. Read-only nos dados de domínio; gera "
            "registro append-only na auditoria MCP."
        ),
        "annotations": _READ_ONLY_TOOL_HINTS,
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
                "kind": {
                    "type": "string",
                    "description": "Categoria de conhecimento solicitada (decisions, memories ou evidence).",
                },
                "limit": {
                    "type": "integer",
                    "description": "Quantidade máxima de registros retornados (1 a 100; padrão 50).",
                    "minimum": 1,
                    "maximum": 100,
                    "default": 50,
                },
            },
            "required": ["project_id", "request_id", "kind"],
            "additionalProperties": False,
        },
    },
    {
        "name": "get_compiled_context",
        "title": "Get Compiled Context",
        "description": (
            "Retorna contexto compilado a partir de um Package aprovado e congelado no "
            "SQLite, com re-renderização verificada, premise_manifest e drift informativo, "
            "sob políticas da GA. Read-only nos dados de domínio; gera registro "
            "append-only em mcp_audit_events."
        ),
        "annotations": _COMPILED_CONTEXT_TOOL_HINTS,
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
                "envelope_id": {
                    "type": "string",
                    "description": "Identificador do MissionEnvelope autorizado (mutuamente exclusivo com package_id).",
                },
                "package_id": {
                    "type": "string",
                    "description": "Identificador direto do Package aprovado (mutuamente exclusivo com envelope_id).",
                },
            },
            "required": ["project_id", "request_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "resolve_context_pointer",
        "title": "Resolve Context Pointer",
        "description": (
            "Resolve individualmente um RecoverablePointer autenticado no snapshot de um "
            "Package aprovado, com revalidação de validade, sanitização e auditoria MCP."
        ),
        "annotations": _COMPILED_CONTEXT_TOOL_HINTS,
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_id": {
                    "type": "string",
                    "description": "Identificador do projeto dentro do escopo autorizado.",
                },
                "package_id": {
                    "type": "string",
                    "description": "Identificador do Package aprovado que contém o ponteiro.",
                },
                "entity_id": {
                    "type": "string",
                    "description": "Identificador do item ou evidência no manifesto recoverable_pointers.",
                },
                "request_id": {
                    "type": "string",
                    "description": "Identificador de correlação da requisição.",
                },
                "envelope_id": {
                    "type": "string",
                    "description": "Identificador do MissionEnvelope autorizado (obrigatório para external_evidence e EXECUTION_BOUND).",
                },
                "max_bytes": {
                    "type": "integer",
                    "description": "Limite máximo em bytes UTF-8 do conteúdo retornado (1 a 131072; padrão 32768).",
                    "minimum": 1,
                    "maximum": 131072,
                    "default": 32768,
                },
                "max_tokens": {
                    "type": "integer",
                    "description": "Limite máximo estimado em tokens do conteúdo retornado (1 a 4800; padrão 1200).",
                    "minimum": 1,
                    "maximum": 4800,
                    "default": 1200,
                },
            },
            "required": ["project_id", "package_id", "entity_id", "request_id"],
            "additionalProperties": False,
        },
    },
]

# Campos e tipos estruturalmente permitidos por ferramenta, derivados do MESMO
# ``inputSchema`` publicado (uma única definição para schema e validação).
_TOOL_PROPERTIES: dict[str, dict[str, Any]] = {
    tool["name"]: tool["inputSchema"]["properties"] for tool in MCP_TOOLS
}
_ALLOWED_FIELDS: dict[str, frozenset[str]] = {
    tool["name"]: frozenset(tool["inputSchema"]["properties"]) for tool in MCP_TOOLS
}
_REQUIRED_FIELDS: dict[str, tuple[str, ...]] = {
    tool["name"]: tuple(tool["inputSchema"]["required"]) for tool in MCP_TOOLS
}


def _validate_structure(name: str, arguments: Any) -> str | None:
    """Validação ESTRUTURAL dos argumentos (responsabilidade do adaptador).

    Retorna uma mensagem de erro, ou ``None`` se a estrutura é válida. O
    ``additionalProperties: false`` e os tipos do schema são verificados aqui,
    antes de qualquer chamada à GA. Não valida semântica (``kind`` válido,
    intervalo de ``limit``, autenticação, autorização, regras de domínio):
    isso pertence à GA. Nunca ecoa valores recebidos (podem ser credenciais).
    """
    if not isinstance(arguments, dict):
        return "Argumentos devem ser um objeto."
    if set(arguments) - _ALLOWED_FIELDS[name]:
        return "Argumentos não declarados no schema da ferramenta."

    props = _TOOL_PROPERTIES[name]
    required = _REQUIRED_FIELDS[name]

    for field in required:
        value = arguments.get(field)
        expected_type = props[field].get("type")
        if expected_type == "string":
            if not isinstance(value, str) or not value.strip():
                return f"Campo obrigatório '{field}' deve ser uma string não vazia."
        elif expected_type == "integer":
            if isinstance(value, bool) or not isinstance(value, int):
                return f"Campo obrigatório '{field}' deve ser um inteiro."
        elif value is None:
            return f"Campo obrigatório '{field}' é obrigatório."

    for field, value in arguments.items():
        if value is None:
            if field in required:
                return f"Campo obrigatório '{field}' não pode ser nulo."
            continue
        expected_type = props[field].get("type")
        if expected_type == "string" and not isinstance(value, str):
            return f"Campo '{field}' deve ser uma string."
        if expected_type == "integer" and (isinstance(value, bool) or not isinstance(value, int)):
            return f"Campo '{field}' deve ser um inteiro."

    return None


def _build_tool_handlers(
    ga: GovernedAccessLayer, raw_token: str
) -> dict[str, Callable[[dict[str, Any]], Any]]:
    """Dispatch EXPLÍCITO: cada ferramenta conhecida mapeia a um único handler.

    Nomes ausentes deste dicionário nunca alcançam a GA (fail-closed); não há
    fallback para o handler de outra ferramenta.
    """

    def _project_brief(arguments: dict[str, Any]) -> Any:
        return ga.get_project_brief(
            raw_token=raw_token,
            project_id=arguments["project_id"],
            request_id=arguments["request_id"],
        )

    def _envelope_state(arguments: dict[str, Any]) -> Any:
        return ga.get_envelope_state(
            raw_token=raw_token,
            project_id=arguments["project_id"],
            envelope_id=arguments.get("envelope_id"),
            request_id=arguments["request_id"],
        )

    def _governed_knowledge(arguments: dict[str, Any]) -> Any:
        return ga.get_governed_knowledge(
            raw_token=raw_token,
            project_id=arguments["project_id"],
            kind=arguments["kind"],
            limit=arguments.get("limit"),
            request_id=arguments["request_id"],
        )

    def _compiled_context(arguments: dict[str, Any]) -> Any:
        return ga.get_compiled_context(
            raw_token=raw_token,
            project_id=arguments["project_id"],
            request_id=arguments["request_id"],
            envelope_id=arguments.get("envelope_id"),
            package_id=arguments.get("package_id"),
        )

    def _resolve_context_pointer(arguments: dict[str, Any]) -> Any:
        return ga.resolve_context_pointer(
            raw_token=raw_token,
            project_id=arguments["project_id"],
            package_id=arguments["package_id"],
            entity_id=arguments["entity_id"],
            request_id=arguments["request_id"],
            envelope_id=arguments.get("envelope_id"),
            max_bytes=arguments.get("max_bytes", 32_768),
            max_tokens=arguments.get("max_tokens", 1_200),
        )

    return {
        "get_project_brief": _project_brief,
        "get_envelope_state": _envelope_state,
        "get_governed_knowledge": _governed_knowledge,
        "get_compiled_context": _compiled_context,
        "resolve_context_pointer": _resolve_context_pointer,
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


def _build_ga(
    *, external_pointer_resolver: Any = None
) -> GovernedAccessLayer:
    """Constrói uma instância da Governed Access Layer usando a fábrica
    institucional ``cockpit.access.create_governed_access_layer``.

    O caminho do banco é resolvido em runtime (não na importação do módulo).
    Não importa nem constrói diretamente módulos de serviço ou repositório
    fora da camada de acesso governado.
    """
    require_exec_bound = os.environ.get("COCKPIT_MCP_REQUIRE_EXECUTION_BOUND", "").strip() == "1"
    return create_governed_access_layer(
        _resolve_db_path(),
        require_execution_bound=require_exec_bound,
        external_pointer_resolver=external_pointer_resolver,
    )


def _decision_to_mcp_result(decision: Any, *, is_error: bool | None = None) -> dict[str, Any]:
    """Converte uma ``DisclosureDecision`` em dicionário serializável para o
    ``structuredContent`` do MCP.

    Nunca inclui o token bruto. Quando ``allowed`` é False, ``data`` é None.
    """
    return serialize_disclosure_decision(decision, is_error=is_error)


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
        "mission_id": auth_ctx.mission_id,
        "envelope_id": auth_ctx.envelope_id,
        "execution_id": auth_ctx.execution_id,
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


def create_mcp_server(
    *, external_pointer_resolver: Any = None
) -> Any:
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
        ToolAnnotations,
    )

    raw_token = _load_startup_token()
    ga = (
        _build_ga()
        if external_pointer_resolver is None
        else _build_ga(external_pointer_resolver=external_pointer_resolver)
    )
    handlers = _build_tool_handlers(ga, raw_token)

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
                    title=tool["title"],
                    description=tool["description"],
                    inputSchema=tool["inputSchema"],
                    annotations=ToolAnnotations(title=tool["title"], **tool["annotations"]),
                )
                for tool in MCP_TOOLS
            ]
        )

    async def _call_tool_handler(context: Any, params: Any) -> CallToolResult:
        name = params.name
        arguments = {} if params.arguments is None else params.arguments
        handler = handlers.get(name)
        purpose = TOOL_PURPOSE_MAP.get(name)

        if handler is None or purpose is None:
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

        structural_error = _validate_structure(name, arguments)
        if structural_error is not None:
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
                                "metadata_minimal": {"error": structural_error},
                            },
                            ensure_ascii=False,
                        ),
                    )
                ],
                isError=True,
            )

        project_id = arguments["project_id"]
        request_id = arguments["request_id"]
        try:
            decision = handler(arguments)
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
            "Expõe get_project_brief, get_envelope_state e get_governed_knowledge. "
            "Toda operação atravessa a GA; não é um segundo gateway institucional."
        ),
        on_list_tools=_list_tools_handler,
        on_call_tool=_call_tool_handler,
    )

    return server


def main(*, external_pointer_resolver: Any = None) -> None:
    """Ponto de entrada do servidor MCP stdio.

    Inicializa o servidor, lê a credencial de startup e roda o loop stdio.
    Toda saída de diagnóstico vai para stderr; stdout é reservado a
    mensagens JSON-RPC do protocolo MCP.
    """
    from mcp.server import InitializationOptions
    from mcp.server.stdio import stdio_server
    from mcp.types import ServerCapabilities

    server = create_mcp_server(external_pointer_resolver=external_pointer_resolver)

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
