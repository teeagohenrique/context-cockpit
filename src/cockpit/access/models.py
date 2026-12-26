"""Modelos e enums institucionais da camada de Governed Access (GA).

Define:
- ``AccessPurpose``: finalidades institucionais de acesso read-only.
- ``AuditEventType``: eventos fechados da trilha de auditoria MCP.
- ``AuditDecision``: resultados associados a cada evento de auditoria.
- ``AuditDeliveryResult``: resultados observáveis de entrega no transporte.
- ``ClientCredential``: modelo de emissão imutável de credencial.
- ``ClientCredentialRevocation``: registro append-only de revogação.
- ``McpAuditEvent``: evento append-only de auditoria de acesso MCP.

Todos os modelos usam ``extra="forbid"``, consistente com o restante do
domínio (``src/cockpit/domain/models.py``).
"""

from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum
from typing import Any
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid4().hex[:12]}"


def utc_now() -> str:
    return datetime.now(UTC).isoformat()


class AccessPurpose(StrEnum):
    """Finalidades institucionais de acesso read-only (Etapa D).

    A futura GA derivará a finalidade exigida pelo mapeamento institucional
    da ferramenta solicitada. O consumidor não escolhe a finalidade
    arbitrariamente.
    """

    PROJECT_BRIEF_READ = "project_brief_read"
    ENVELOPE_STATE_READ = "envelope_state_read"
    GOVERNED_KNOWLEDGE_READ = "governed_knowledge_read"
    COMPILED_CONTEXT_READ = "compiled_context_read"
    CONTEXT_POINTER_RESOLVE = "context_pointer_resolve"


class AuditEventType(StrEnum):
    """Eventos fechados da trilha de auditoria MCP (ADR-019:149-155)."""

    REQUEST_RECEIVED = "request_received"
    IDENTITY_AUTHENTICATED = "identity_authenticated"
    IDENTITY_REJECTED = "identity_rejected"
    AUTHORIZATION_GRANTED = "authorization_granted"
    AUTHORIZATION_DENIED = "authorization_denied"
    DISCLOSURE_AUTHORIZED = "disclosure_authorized"
    DISCLOSURE_DENIED = "disclosure_denied"
    DELIVERY_ATTEMPTED = "delivery_attempted"
    TRANSPORT_WRITE_COMPLETED = "transport_write_completed"
    TRANSPORT_WRITE_FAILED = "transport_write_failed"


class AuditDecision(StrEnum):
    """Resultado associado a um evento de auditoria.

    Não duplica nomes de eventos; registra o resultado do acontecimento.
    """

    RECEIVED = "received"
    AUTHENTICATED = "authenticated"
    REJECTED = "rejected"
    GRANTED = "granted"
    DENIED = "denied"
    AUTHORIZED = "authorized"
    ATTEMPTED = "attempted"
    COMPLETED = "completed"
    FAILED = "failed"


class AuditDeliveryResult(StrEnum):
    """Resultado observável de escrita no transporte (apenas delivery)."""

    COMPLETED = "completed"
    FAILED = "failed"
    NOT_ATTEMPTED = "not_attempted"


# Mapeamento evento -> decisão, documentado e testado.
EVENT_TO_DECISION: dict[AuditEventType, AuditDecision] = {
    AuditEventType.REQUEST_RECEIVED: AuditDecision.RECEIVED,
    AuditEventType.IDENTITY_AUTHENTICATED: AuditDecision.AUTHENTICATED,
    AuditEventType.IDENTITY_REJECTED: AuditDecision.REJECTED,
    AuditEventType.AUTHORIZATION_GRANTED: AuditDecision.GRANTED,
    AuditEventType.AUTHORIZATION_DENIED: AuditDecision.DENIED,
    AuditEventType.DISCLOSURE_AUTHORIZED: AuditDecision.AUTHORIZED,
    AuditEventType.DISCLOSURE_DENIED: AuditDecision.DENIED,
    AuditEventType.DELIVERY_ATTEMPTED: AuditDecision.ATTEMPTED,
    AuditEventType.TRANSPORT_WRITE_COMPLETED: AuditDecision.COMPLETED,
    AuditEventType.TRANSPORT_WRITE_FAILED: AuditDecision.FAILED,
}


def _validate_non_empty_strings(values: list[str], field_name: str) -> list[str]:
    seen: set[str] = set()
    cleaned: list[str] = []
    for raw in values:
        if not isinstance(raw, str) or not raw.strip():
            raise ValueError(f"{field_name} não pode conter elementos vazios ou não-string.")
        norm = raw.strip()
        if norm in seen:
            raise ValueError(f"{field_name} contém duplicata: {norm!r}.")
        seen.add(norm)
        cleaned.append(norm)
    return cleaned


def _validate_credential_hash(value: str) -> str:
    if not value.startswith("sha256:"):
        raise ValueError("credential_hash deve iniciar com o prefixo 'sha256:'.")
    hex_part = value[len("sha256:"):]
    if len(hex_part) != 64:
        raise ValueError("credential_hash deve conter exatamente 64 caracteres hexadecimais após 'sha256:'.")
    try:
        int(hex_part, 16)
    except ValueError as exc:
        raise ValueError("credential_hash deve conter apenas caracteres hexadecimais após 'sha256:'.") from exc
    return value


class GrantScope(StrEnum):
    """Escopo institucional formal de uma credencial MCP (AUD-006 / Onda 2A)."""

    LEGACY_PROJECT = "legacy_project"
    EXECUTION_BOUND = "execution_bound"


class ClientCredential(BaseModel):
    """Emissão imutável de uma credencial de cliente MCP.

    Nunca armazena o token original, apenas o hash SHA-256.
    O estado efetivo (ACTIVE/EXPIRED/REVOKED) é calculado
    deterministically pela futura GA, não persistido aqui.
    """

    model_config = ConfigDict(extra="forbid")

    token_id: str = Field(default_factory=lambda: new_id("mct"))
    credential_hash: str
    client_id_institutional: str
    allowed_purposes: list[str] = Field(default_factory=list)
    allowed_projects: list[str] = Field(default_factory=list)
    allowed_tools: list[str] = Field(default_factory=list)
    created_at: str = Field(default_factory=utc_now)
    expires_at: str | None = None
    replaces_token_id: str | None = None
    grant_scope: GrantScope = GrantScope.LEGACY_PROJECT
    mission_id: str | None = None
    envelope_id: str | None = None
    execution_id: str | None = None

    @field_validator("token_id", "client_id_institutional")
    @classmethod
    def _validate_non_empty_id(cls, value: str) -> str:
        if not value or not value.strip():
            raise ValueError("Identificador obrigatório não pode ser vazio.")
        return value.strip()

    @field_validator("credential_hash")
    @classmethod
    def _validate_credential_hash_field(cls, value: str) -> str:
        return _validate_credential_hash(value)

    @field_validator("allowed_purposes")
    @classmethod
    def _validate_allowed_purposes(cls, value: list[str]) -> list[str]:
        cleaned = _validate_non_empty_strings(value, "allowed_purposes")
        valid = {p.value for p in AccessPurpose}
        for item in cleaned:
            if item not in valid:
                raise ValueError(
                    f"Propósito não reconhecido: {item!r}. Valores válidos: {sorted(valid)}."
                )
        return cleaned

    @field_validator("allowed_projects", "allowed_tools")
    @classmethod
    def _validate_scope_lists(cls, value: list[str]) -> list[str]:
        return _validate_non_empty_strings(value, "scope_list")

    @field_validator("replaces_token_id")
    @classmethod
    def _validate_no_self_reference(
        cls, value: str | None, info: Any
    ) -> str | None:
        if value is not None and info.data.get("token_id") == value:
            raise ValueError("replaces_token_id não pode apontar para o próprio token_id.")
        return value

    @model_validator(mode="after")
    def _validate_grant_scope_invariants(self) -> ClientCredential:
        if self.grant_scope == GrantScope.LEGACY_PROJECT:
            if (
                self.mission_id is not None
                or self.envelope_id is not None
                or self.execution_id is not None
            ):
                raise ValueError(
                    "Credencial legacy_project não pode vincular mission_id, envelope_id ou execution_id."
                )
            return self

        for field_name in ("mission_id", "envelope_id", "execution_id", "expires_at"):
            val = getattr(self, field_name)
            if not isinstance(val, str) or not val.strip():
                raise ValueError(
                    f"Credencial execution_bound exige {field_name} não-nulo e não-vazio."
                )
        if len(self.allowed_projects) != 1 or not self.allowed_projects[0].strip():
            raise ValueError(
                "Credencial execution_bound exige exatamente 1 project_id não-vazio em allowed_projects."
            )
        return self


class ClientCredentialRevocation(BaseModel):
    """Registro append-only de revogação de uma credencial."""

    model_config = ConfigDict(extra="forbid")

    revocation_id: str = Field(default_factory=lambda: new_id("mcr"))
    token_id: str
    revoked_by: str
    revoked_at: str = Field(default_factory=utc_now)
    rationale: str
    replaced_by_token_id: str | None = None

    @field_validator("token_id", "revoked_by", "rationale")
    @classmethod
    def _validate_non_empty(cls, value: str) -> str:
        if not value or not value.strip():
            raise ValueError("Campo obrigatório não pode ser vazio.")
        return value.strip()

    @field_validator("replaced_by_token_id")
    @classmethod
    def _validate_no_self_reference_revocation(
        cls, value: str | None, info: Any
    ) -> str | None:
        if value is not None and info.data.get("token_id") == value:
            raise ValueError("replaced_by_token_id não pode apontar para o próprio token_id.")
        return value


class McpAuditEvent(BaseModel):
    """Evento append-only de auditoria de acesso MCP."""

    model_config = ConfigDict(extra="forbid")

    event_id: str = Field(default_factory=lambda: new_id("mcae"))
    event_type: AuditEventType
    timestamp: str = Field(default_factory=utc_now)
    token_id: str | None = None
    client_id_institutional: str | None = None
    project_id: str | None = None
    tool: str | None = None
    request_id: str | None = None
    purpose: str | None = None
    decision: AuditDecision
    reason_code: str | None = None
    policy: str | None = None
    delivery_result: AuditDeliveryResult | None = None
    created_at: str = Field(default_factory=utc_now)
    mission_id: str | None = None
    envelope_id: str | None = None
    execution_id: str | None = None

    @field_validator("decision")
    @classmethod
    def _validate_decision_matches_event(
        cls, value: AuditDecision, info: Any
    ) -> AuditDecision:
        event_type = info.data.get("event_type")
        if event_type is not None:
            expected = EVENT_TO_DECISION.get(event_type)
            if expected is not None and value != expected:
                raise ValueError(
                    f"Decisão {value.value} incompatível com evento {event_type.value}; "
                    f"esperado {expected.value}."
                )
        return value

    @field_validator("delivery_result")
    @classmethod
    def _validate_delivery_result_only_for_delivery_events(
        cls, value: AuditDeliveryResult | None, info: Any
    ) -> AuditDeliveryResult | None:
        event_type = info.data.get("event_type")
        delivery_events = {
            AuditEventType.DELIVERY_ATTEMPTED,
            AuditEventType.TRANSPORT_WRITE_COMPLETED,
            AuditEventType.TRANSPORT_WRITE_FAILED,
        }
        if event_type in delivery_events and value is None:
            raise ValueError(
                f"Evento {event_type.value} exige delivery_result preenchido."
            )
        if event_type not in delivery_events and value is not None:
            raise ValueError(
                f"delivery_result só é válido para eventos de entrega, não para {event_type.value}."
            )
        return value


class CredentialState(StrEnum):
    """Estado efetivo de uma credencial, calculado dinamicamente (não persistido)."""

    ACTIVE = "active"
    EXPIRED = "expired"
    REVOKED = "revoked"


class AuthContext(BaseModel):
    """Contexto institucional confiável, produzido exclusivamente pela GA.

    Nunca é construído ou alterado pelo adaptador MCP ou por qualquer chamador
    externo. Representa a identidade autenticada e os escopos válidos para
    autorização.
    """

    model_config = ConfigDict(extra="forbid")

    client_id_institutional: str
    authenticated_principal: str
    auth_mechanism: str
    token_id: str
    purpose: str
    allowed_projects: list[str] = Field(default_factory=list)
    allowed_tools: list[str] = Field(default_factory=list)
    human_confirmation_evidence: str | None = None
    declared_actor: str | None = None
    grant_scope: GrantScope = GrantScope.LEGACY_PROJECT
    mission_id: str | None = None
    envelope_id: str | None = None
    execution_id: str | None = None

    def to_audit_dict(self) -> dict[str, str | None]:
        return {
            "client_id_institutional": self.client_id_institutional,
            "authenticated_principal": self.authenticated_principal,
            "auth_mechanism": self.auth_mechanism,
            "token_id": self.token_id,
            "purpose": self.purpose,
            "human_confirmation_evidence": self.human_confirmation_evidence,
            "declared_actor": self.declared_actor,
        }


class AuthorizationDecision(BaseModel):
    """Resultado de autorização de uma operação protegida.

    ``allowed`` é True somente quando credencial, projeto, ferramenta e
    finalidade estão todos autorizados.
    """

    model_config = ConfigDict(extra="forbid")

    allowed: bool
    reason_code: str | None = None
    policy: str
    project_id: str | None = None
    tool: str | None = None
    purpose: str | None = None


class DisclosureDecision(BaseModel):
    """Decisão de revelação de conteúdo protegido.

    O campo ``data`` só é preenchido quando ``allowed`` é True e a persistência
    de ``disclosure_authorized`` foi confirmada.
    """

    model_config = ConfigDict(extra="forbid")

    allowed: bool
    reason_code: str | None = None
    policy: str
    data: Any | None = None
    metadata_minimal: dict[str, Any] = Field(default_factory=dict)
    project_id: str | None = None
    tool: str | None = None
    purpose: str | None = None

