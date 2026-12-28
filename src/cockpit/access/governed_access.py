"""Orquestração protegida da Governed Access Layer (GA).

Este módulo implementa a fronteira institucional de aplicação de políticas de
acesso para operações de leitura protegidas (read-only do MVP):

- ``get_project_brief``
- ``get_envelope_state``

A GA não acessa SQLite diretamente: utiliza ``CockpitRepository`` como gateway
institucional e ``CredentialStore``/``AuditStore`` para persistência de
credenciais e auditoria. Não implementa protocolo de transporte nem depende do
OpenCode.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

from cockpit.access.audit import AuditStore
from cockpit.access.credentials import (
    CredentialAuthenticationError,
    CredentialStore,
)
from cockpit.access.models import (
    AccessPurpose,
    AuditDecision,
    AuditDeliveryResult,
    AuditEventType,
    AuthContext,
    AuthorizationDecision,
    CredentialState,
    DisclosureDecision,
    GrantScope,
)
from cockpit.domain.enums import PointerResolutionStatus, ValidityState
from cockpit.domain.models import (
    LifecycleState,
    PackageStatus,
    RecoverablePointer,
    compute_institutional_pointer_hash,
)
from cockpit.domain.security import canonical_json, detect_secrets, redact_secrets
from cockpit.domain.text_guards import neutralize_reserved_untrusted_tags, neutralize_untrusted_tag
from cockpit.export.renderer import (
    CharDiv4Estimator,
    SnapshotHashStatus,
    render_package_markdown,
    verify_snapshot_integrity,
)
from cockpit.repositories.database import Database
from cockpit.repositories.store import CockpitRepository
from cockpit.services.egress_governance import (
    EgressMode,
    EgressPolicy,
    PathClassification,
    classify_path,
)
from cockpit.services.mission_envelope import (
    MissionEnvelopeService,
    MissionEnvelopeStatus,
)

# Política institucional de revelação do MVP: LOCAL_ONLY.
# Não é uma garantia contra encaminhamento downstream pelo consumidor.
DEFAULT_EGRESS_POLICY = EgressPolicy(mode=EgressMode.LOCAL_ONLY)

# Mapeamento institucional ferramenta -> finalidade exigida.
TOOL_PURPOSE_MAP: dict[str, str] = {
    "get_project_brief": AccessPurpose.PROJECT_BRIEF_READ.value,
    "get_envelope_state": AccessPurpose.ENVELOPE_STATE_READ.value,
    "get_governed_knowledge": AccessPurpose.GOVERNED_KNOWLEDGE_READ.value,
    "get_compiled_context": AccessPurpose.COMPILED_CONTEXT_READ.value,
    "resolve_context_pointer": AccessPurpose.CONTEXT_POINTER_RESOLVE.value,
}

# Constantes de validação para get_governed_knowledge (V1).
GOVERNED_KNOWLEDGE_KINDS: frozenset[str] = frozenset({"decisions", "memories", "evidence"})
GOVERNED_KNOWLEDGE_DEFAULT_LIMIT = 50
GOVERNED_KNOWLEDGE_MIN_LIMIT = 1
GOVERNED_KNOWLEDGE_MAX_LIMIT = 100

_GIT_COMMIT_SHA_RE = re.compile(r"^[0-9a-fA-F]{7,40}$")
_WINDOWS_DRIVE_PREFIX_RE = re.compile(r"^[A-Za-z]:")

# Códigos de motivo públicos uniformes (anti-oráculo).
PUBLIC_AUTH_FAILED = "authentication_failed"
PUBLIC_SCOPE_DENIED = "scope_denied"

# Motivos internos granulares (apenas na auditoria, nunca expostos).
INTERNAL_CREDENTIAL_NOT_FOUND = "credential_not_found"
INTERNAL_CREDENTIAL_REVOKED = "credential_revoked"
INTERNAL_CREDENTIAL_EXPIRED = "credential_expired"
INTERNAL_PURPOSE_MISMATCH = "purpose_mismatch"
INTERNAL_SCOPE_DENIED = "scope_denied"
INTERNAL_RESOURCE_NOT_FOUND = "resource_not_found"
INTERNAL_INTEGRITY_INVALID = "integrity_invalid"
INTERNAL_INVALID_REQUEST = "invalid_request"
INTERNAL_AMBIGUOUS = "ambiguous_authorization"
INTERNAL_SECRET_DETECTED = "secret_detected"
INTERNAL_AUDIT_PERSISTENCE_FAILED = "audit_persistence_failed"
INTERNAL_ENVELOPE_NOT_AUTHORIZED = "envelope_not_authorized"
INTERNAL_ENVELOPE_MISSING_PACKAGE = "envelope_missing_package"
INTERNAL_PACKAGE_NOT_APPROVED = "package_not_approved"
INTERNAL_PAYLOAD_TOO_LARGE = "payload_too_large"

# Códigos de negação que representam falha operacional/interna do servidor
# (distintos de negações determinísticas de política, escopo, auth ou validação).
OPERATIONAL_ERROR_REASON_CODES: frozenset[str] = frozenset({
    INTERNAL_AUDIT_PERSISTENCE_FAILED,
    "serialization_failed",
    "internal_error",
})


class GovernedAccessError(Exception):
    """Erro base da Governed Access Layer."""


class DisclosureBlockedError(GovernedAccessError):
    """Revelação bloqueada por controles de conteúdo ou política."""


def serialize_disclosure_decision(
    decision: Any, *, is_error: bool | None = None
) -> dict[str, Any]:
    """Serializa uma ``DisclosureDecision`` no formato exato do envelope MCP.

    Quando ``is_error`` é omitido (``None``), reflete exclusivamente falhas
    operacionais (``OPERATIONAL_ERROR_REASON_CODES``), distinguindo-as de
    negações determinísticas de política/autorização.
    """
    if is_error is None:
        effective_is_error = (not bool(decision.allowed)) and (
            getattr(decision, "reason_code", None) in OPERATIONAL_ERROR_REASON_CODES
        )
    else:
        effective_is_error = bool(is_error)
    return {
        "allowed": decision.allowed,
        "reason_code": decision.reason_code,
        "policy": decision.policy,
        "data": decision.data,
        "metadata_minimal": getattr(decision, "metadata_minimal", {}) or {},
        "project_id": getattr(decision, "project_id", None),
        "tool": getattr(decision, "tool", None),
        "purpose": getattr(decision, "purpose", None),
        "is_error": effective_is_error,
    }


def _converge_mcp_envelope_bytes(
    *,
    reason_code: str | None,
    policy: str,
    data: Any,
    base_meta: dict[str, Any],
) -> tuple[bool, int]:
    """Calcula em forma fechada O(1) o tamanho UTF-8 exato do envelope JSON MCP.

    Seja ``B`` o tamanho em bytes UTF-8 do envelope quando ``payload_bytes = 0``
    (1 dígito ASCII). Para qualquer inteiro não negativo ``N`` com ``d`` dígitos,
    o tamanho exato é ``S(d) = (B - 1) + d``. Como ``B >= 2``, o ponto fixo
    ``N = (B - 1) + d`` com ``d = len(str(N))`` é atingido em no máximo 2 passos
    (``d0`` ou ``d0 + 1``) e validado por uma serialização final exata.
    """
    probe = DisclosureDecision(
        allowed=True,
        reason_code=reason_code,
        policy=policy,
        data=data,
        metadata_minimal={**base_meta, "payload_bytes": 0},
    )
    base_bytes_with_zero = len(
        json.dumps(
            serialize_disclosure_decision(probe, is_error=False),
            ensure_ascii=False,
        ).encode("utf-8")
    )
    fixed_without_digits = base_bytes_with_zero - 1
    digits = len(str(max(fixed_without_digits, 1)))
    candidate_size = fixed_without_digits + digits
    if len(str(candidate_size)) != digits:
        digits = len(str(candidate_size))
        candidate_size = fixed_without_digits + digits

    verified = DisclosureDecision(
        allowed=True,
        reason_code=reason_code,
        policy=policy,
        data=data,
        metadata_minimal={**base_meta, "payload_bytes": candidate_size},
    )
    actual_bytes = len(
        json.dumps(
            serialize_disclosure_decision(verified, is_error=False),
            ensure_ascii=False,
        ).encode("utf-8")
    )
    if actual_bytes != candidate_size:
        return False, actual_bytes
    return True, actual_bytes


class AuditPersistenceError(GovernedAccessError):
    """Falha ao persistir evento obrigatório de auditoria.

    Qualquer falha de persistência de auditoria é tratada como falha
    fail-closed: a operação é bloqueada e nenhum conteúdo protegido é
    entregue.
    """

    def __init__(
        self,
        *,
        reason_code: str,
        public_message: str = "Falha na persistência de auditoria. Operação bloqueada.",
    ) -> None:
        super().__init__(public_message)
        self.reason_code = reason_code
        self.public_message = public_message


class GovernedAccessLayer:
    """Fronteira institucional de aplicação de políticas de acesso.

    Orquestra autenticação, autorização, decisão de revelação e auditoria
    para operações protegidas. Não acessa SQLite diretamente.
    """

    def __init__(
        self,
        repo: CockpitRepository,
        db: Database,
        credential_store: CredentialStore | None = None,
        audit_store: AuditStore | None = None,
        envelope_service: MissionEnvelopeService | None = None,
        egress_policy: EgressPolicy | None = None,
        require_execution_bound: bool = False,
        external_pointer_resolver: Callable[..., Any] | None = None,
    ) -> None:
        self.repo = repo
        self.db = db
        self.credentials = credential_store or CredentialStore(db)
        self.audit = audit_store or AuditStore(db)
        self.envelopes = envelope_service or MissionEnvelopeService(repo)
        self.egress_policy = egress_policy or DEFAULT_EGRESS_POLICY
        self.require_execution_bound = require_execution_bound
        self.external_pointer_resolver = external_pointer_resolver

    # ------------------------------------------------------------------
    # Scrubbing explícito de credenciais (Ajuste B — D4)
    # ------------------------------------------------------------------

    def _scrub_raw_token(self, *, raw_token: str, fields: dict[str, Any]) -> dict[str, Any]:
        """Substitui ocorrências do ``raw_token`` como substring em campos
        textuais por ``[REDACTED_CREDENTIAL]``, antes de qualquer
        persistência ou logging.

        ``redact_secrets()`` não reconhece necessariamente um token puro
        gerado por ``secrets.token_urlsafe(32)``; este scrubbing explícito
        garante que o token bruto da requisição atual nunca seja registrado
        em texto puro, mesmo quando injetado como substring em campos não
        confiáveis (ex.: ``project_id``, ``declared_actor``, ``request_id``).

        Não altera o formato, o hash nem a autenticação de credenciais.
        """
        if not raw_token:
            return fields
        scrubbed: dict[str, Any] = {}
        for key, value in fields.items():
            if isinstance(value, str) and raw_token in value:
                scrubbed[key] = value.replace(raw_token, "[REDACTED_CREDENTIAL]")
            else:
                scrubbed[key] = value
        return scrubbed

    # ------------------------------------------------------------------
    # Orquestração de operações protegidas
    # ------------------------------------------------------------------

    def get_project_brief(
        self,
        *,
        raw_token: str,
        project_id: str,
        request_id: str,
        declared_actor: str | None = None,
    ) -> DisclosureDecision:
        """Leitura governada do resumo de um projeto.

        Sequência obrigatória:
        1. REQUEST_RECEIVED
        2. Autenticação (purpose = project_brief_read)
        3. Autorização (projeto + ferramenta + finalidade)
        4. Montagem do payload via serviços institucionais
        5. Classificação de caminhos + detecção recursiva de segredos
        6. DISCLOSURE_AUTHORIZED / DISCLOSURE_DENIED (persistido antes da entrega)
        7. Retorno do payload somente após commit confirmado
        """
        try:
            return self._execute_protected_operation(
                raw_token=raw_token,
                project_id=project_id,
                tool="get_project_brief",
                request_id=request_id,
                declared_actor=declared_actor,
                _read_callable=self._read_project_brief,
            )
        except AuditPersistenceError:
            return DisclosureDecision(
                allowed=False,
                reason_code=INTERNAL_AUDIT_PERSISTENCE_FAILED,
                policy=self.egress_policy.mode.value,
            )

    def get_envelope_state(
        self,
        *,
        raw_token: str,
        project_id: str,
        envelope_id: str | None = None,
        request_id: str,
        declared_actor: str | None = None,
    ) -> DisclosureDecision:
        """Consulta governada do estado de um envelope (contrato B v4).

        Preserva integralmente:
        - distinção entre envelope solicitado e versão atual;
        - current_envelope, operational_authorization, envelope_integrity;
        - anti-oráculo cross-project (SCOPE_DENIED genérico);
        - RESOURCE_NOT_FOUND somente dentro de escopo autorizado;
        - integridade inválida → NONE com integrity_invalid;
        - múltiplos AUTHORIZED íntegros → AMBIGUOUS;
        - DISPATCHED não autoriza iniciar nova execução.
        """
        try:
            return self._execute_protected_operation(
                raw_token=raw_token,
                project_id=project_id,
                tool="get_envelope_state",
                request_id=request_id,
                declared_actor=declared_actor,
                envelope_id=envelope_id,
                _read_callable=self._read_envelope_state,
            )
        except AuditPersistenceError:
            return DisclosureDecision(
                allowed=False,
                reason_code=INTERNAL_AUDIT_PERSISTENCE_FAILED,
                policy=self.egress_policy.mode.value,
            )

    def get_governed_knowledge(
        self,
        *,
        raw_token: str,
        project_id: str,
        kind: str,
        limit: int | None = None,
        request_id: str,
        declared_actor: str | None = None,
    ) -> DisclosureDecision:
        """Consulta governada de conhecimento institucional (V1: decisions, memories, evidence).

        Ordem obrigatória:
        1. Autenticação da credencial
        2. Autorização de finalidade e escopo de projeto (anti-oráculo)
        3. Validação semântica de ``kind`` e ``limit``
        4. Consulta SQL read-only (``limit + 1``), verificação de integridade,
           proteção de locator, detecção de segredos e auditoria append-only
        """

        def _validate_params() -> str | None:
            valid, _ = self._validate_governed_knowledge_params(kind, limit)
            return None if valid else INTERNAL_INVALID_REQUEST

        def _read(
            auth_ctx: AuthContext,
            *,
            project_id: str,
            envelope_id: str | None = None,
        ) -> tuple[Any, dict[str, Any]]:
            _, effective_limit = self._validate_governed_knowledge_params(kind, limit)
            return self._read_governed_knowledge(
                auth_ctx,
                project_id=project_id,
                kind=kind,
                limit=effective_limit,
            )

        try:
            return self._execute_protected_operation(
                raw_token=raw_token,
                project_id=project_id,
                tool="get_governed_knowledge",
                request_id=request_id,
                declared_actor=declared_actor,
                pre_read_validator=_validate_params,
                _read_callable=_read,
            )
        except AuditPersistenceError:
            return DisclosureDecision(
                allowed=False,
                reason_code=INTERNAL_AUDIT_PERSISTENCE_FAILED,
                policy=self.egress_policy.mode.value,
            )

    def get_compiled_context(
        self,
        *,
        raw_token: str,
        project_id: str,
        request_id: str,
        envelope_id: str | None = None,
        package_id: str | None = None,
        declared_actor: str | None = None,
    ) -> DisclosureDecision:
        """Consulta governada de contexto compilado congelado e aprovado (V1).

        Serve exclusivamente ``Package`` aprovado e íntegro no SQLite (sem
        compilação live, sem acesso a filesystem/Git, sem seleção N3 dinâmica).
        """

        def _validate_params() -> str | None:
            valid = self._validate_compiled_context_params(envelope_id, package_id)
            return None if valid else INTERNAL_INVALID_REQUEST

        def _read(
            auth_ctx: AuthContext,
            *,
            project_id: str,
            envelope_id: str | None = None,
        ) -> tuple[Any, dict[str, Any]]:
            return self._read_compiled_context(
                auth_ctx,
                project_id=project_id,
                envelope_id=envelope_id,
                package_id=package_id,
            )

        try:
            return self._execute_protected_operation(
                raw_token=raw_token,
                project_id=project_id,
                tool="get_compiled_context",
                request_id=request_id,
                declared_actor=declared_actor,
                envelope_id=envelope_id,
                pre_read_validator=_validate_params,
                _read_callable=_read,
            )
        except AuditPersistenceError:
            return DisclosureDecision(
                allowed=False,
                reason_code=INTERNAL_AUDIT_PERSISTENCE_FAILED,
                policy=self.egress_policy.mode.value,
            )

    def resolve_context_pointer(
        self,
        *,
        raw_token: str,
        project_id: str,
        package_id: str,
        entity_id: str,
        request_id: str,
        envelope_id: str | None = None,
        max_bytes: int = 32_768,
        max_tokens: int = 1_200,
        declared_actor: str | None = None,
    ) -> DisclosureDecision:
        """Resolve individualmente um RecoverablePointer autenticado no snapshot do pacote."""

        def _validate_params() -> str | None:
            if not isinstance(package_id, str) or not package_id.strip():
                return INTERNAL_INVALID_REQUEST
            if not isinstance(entity_id, str) or not entity_id.strip():
                return INTERNAL_INVALID_REQUEST
            if isinstance(max_bytes, bool) or not isinstance(max_bytes, int) or max_bytes < 1 or max_bytes > 131_072:
                return INTERNAL_INVALID_REQUEST
            if isinstance(max_tokens, bool) or not isinstance(max_tokens, int) or max_tokens < 1 or max_tokens > 4_800:
                return INTERNAL_INVALID_REQUEST
            return None

        def _read(
            auth_ctx: AuthContext,
            *,
            project_id: str,
            envelope_id: str | None = None,
        ) -> tuple[Any, dict[str, Any]]:
            return self._read_context_pointer(
                auth_ctx,
                project_id=project_id,
                package_id=package_id,
                entity_id=entity_id,
                envelope_id=envelope_id,
                max_bytes=max_bytes,
                max_tokens=max_tokens,
            )

        try:
            return self._execute_protected_operation(
                raw_token=raw_token,
                project_id=project_id,
                tool="resolve_context_pointer",
                request_id=request_id,
                declared_actor=declared_actor,
                envelope_id=envelope_id,
                pre_read_validator=_validate_params,
                _read_callable=_read,
            )
        except AuditPersistenceError:
            return DisclosureDecision(
                allowed=False,
                reason_code=INTERNAL_AUDIT_PERSISTENCE_FAILED,
                policy=self.egress_policy.mode.value,
            )

    # ------------------------------------------------------------------
    # Fluxo crítico integralmente dentro da GA
    # ------------------------------------------------------------------

    def _execute_protected_operation(
        self,
        *,
        raw_token: str,
        project_id: str,
        tool: str,
        request_id: str,
        declared_actor: str | None = None,
        envelope_id: str | None = None,
        pre_read_validator: Callable[[], str | None] | None = None,
        _read_callable: Any,
    ) -> DisclosureDecision:
        """Executa o fluxo crítico de autenticação → autorização → revelação
        com auditoria persistida antes de qualquer entrega de conteúdo.

        Toda chamada de persistência de auditoria é envolvida em try/except:
        qualquer falha de commit é tratada como falha de auditoria
        (fail-closed), bloqueando a operação e não retornando conteúdo
        protegido.
        """

        def _record_audit_event(
            *,
            event_type: AuditEventType,
            decision: AuditDecision,
            token_id: str | None = None,
            client_id_institutional: str | None = None,
            purpose: str | None = None,
            reason_code: str | None = None,
            policy: str | None = None,
            delivery_result: AuditDeliveryResult | None = None,
            mission_id: str | None = None,
            envelope_id: str | None = None,
            execution_id: str | None = None,
        ) -> None:
            """Persiste um evento de auditoria com falha fail-closed.

            Qualquer exceção de persistência é convertida em negação segura:
            levanta AuditPersistenceError para chamador tratar, garantindo
            que nenhum conteúdo protegido seja entregue sem auditoria
            confirmada.

            Antes da persistência, aplica scrubbing explícito do ``raw_token``
            nos campos textuais, impedindo que o token bruto seja registrado,
            e sanitização defensiva via ``redact_secrets()`` para padrões
            conhecidos de segredos.
            """
            try:
                _campos_textuais = {
                    "client_id_institutional": client_id_institutional,
                    "project_id": project_id,
                    "tool": tool,
                    "request_id": request_id,
                    "purpose": purpose,
                    "reason_code": reason_code,
                    "policy": policy or self.egress_policy.mode.value,
                }
                _campos_scrubados = self._scrub_raw_token(
                    raw_token=raw_token, fields=_campos_textuais
                )
                # Sanitização defensiva adicional para padrões conhecidos de
                # segredos que não sejam o raw_token da requisição atual.
                _campos_sanitizados = {
                    key: redact_secrets(value) if isinstance(value, str) else value
                    for key, value in _campos_scrubados.items()
                }
                self.audit.record_event(
                    event_type=event_type,
                    decision=decision,
                    token_id=token_id,
                    client_id_institutional=_campos_sanitizados["client_id_institutional"],
                    project_id=_campos_sanitizados["project_id"],
                    tool=_campos_sanitizados["tool"],
                    request_id=_campos_sanitizados["request_id"],
                    purpose=_campos_sanitizados["purpose"],
                    reason_code=_campos_sanitizados["reason_code"],
                    policy=_campos_sanitizados["policy"],
                    delivery_result=delivery_result,
                    mission_id=mission_id,
                    envelope_id=envelope_id,
                    execution_id=execution_id,
                )
            except Exception as exc:  # falha de persistência = falha de auditoria
                raise AuditPersistenceError(
                    reason_code=INTERNAL_AUDIT_PERSISTENCE_FAILED,
                    public_message="Falha na persistência de auditoria. Operação bloqueada.",
                ) from exc

        purpose = TOOL_PURPOSE_MAP.get(tool)
        if purpose is None:
            # Ferramenta desconhecida → negação genérica (não revela se existe).
            try:
                _record_audit_event(
                    event_type=AuditEventType.REQUEST_RECEIVED,
                    decision=AuditDecision.RECEIVED,
                    policy=self.egress_policy.mode.value,
                )
                _record_audit_event(
                    event_type=AuditEventType.AUTHORIZATION_DENIED,
                    decision=AuditDecision.DENIED,
                    token_id=None,
                    client_id_institutional=None,
                    purpose=purpose,
                    reason_code=INTERNAL_SCOPE_DENIED,
                    policy=self.egress_policy.mode.value,
                )
            except AuditPersistenceError:
                return DisclosureDecision(
                    allowed=False,
                    reason_code=PUBLIC_SCOPE_DENIED,
                    policy=self.egress_policy.mode.value,
                )
            return DisclosureDecision(
                allowed=False,
                reason_code=PUBLIC_SCOPE_DENIED,
                policy=self.egress_policy.mode.value,
            )

        # 1. REQUEST_RECEIVED
        _record_audit_event(
            event_type=AuditEventType.REQUEST_RECEIVED,
            decision=AuditDecision.RECEIVED,
            purpose=purpose,
            policy=self.egress_policy.mode.value,
        )

        # 2. Autenticação
        try:
            auth_ctx = self.credentials.authenticate(
                raw_token,
                purpose=purpose,
                declared_actor=declared_actor,
            )
        except CredentialAuthenticationError as exc:
            _record_audit_event(
                event_type=AuditEventType.IDENTITY_REJECTED,
                decision=AuditDecision.REJECTED,
                token_id=None,
                client_id_institutional=None,
                purpose=purpose,
                reason_code=exc.reason_code,
                policy=self.egress_policy.mode.value,
            )
            return DisclosureDecision(
                allowed=False,
                reason_code=PUBLIC_AUTH_FAILED,
                policy=self.egress_policy.mode.value,
            )

        _record_audit_event(
            event_type=AuditEventType.IDENTITY_AUTHENTICATED,
            decision=AuditDecision.AUTHENTICATED,
            token_id=auth_ctx.token_id,
            client_id_institutional=auth_ctx.client_id_institutional,
            purpose=auth_ctx.purpose,
            policy=self.egress_policy.mode.value,
            mission_id=auth_ctx.mission_id,
            envelope_id=auth_ctx.envelope_id,
            execution_id=auth_ctx.execution_id,
        )

        # 3. Autorização (anti-oráculo: não consulta existência antes do escopo)
        auth_decision = self.authorize(
            auth_ctx,
            project_id=project_id,
            tool=tool,
            purpose=purpose,
        )
        if not auth_decision.allowed:
            _record_audit_event(
                event_type=AuditEventType.AUTHORIZATION_DENIED,
                decision=AuditDecision.DENIED,
                token_id=auth_ctx.token_id,
                client_id_institutional=auth_ctx.client_id_institutional,
                purpose=auth_ctx.purpose,
                reason_code=auth_decision.reason_code,
                policy=auth_decision.policy,
                mission_id=auth_ctx.mission_id,
                envelope_id=auth_ctx.envelope_id,
                execution_id=auth_ctx.execution_id,
            )
            return DisclosureDecision(
                allowed=False,
                reason_code=PUBLIC_SCOPE_DENIED,
                policy=auth_decision.policy,
            )

        _record_audit_event(
            event_type=AuditEventType.AUTHORIZATION_GRANTED,
            decision=AuditDecision.GRANTED,
            token_id=auth_ctx.token_id,
            client_id_institutional=auth_ctx.client_id_institutional,
            purpose=auth_ctx.purpose,
            policy=auth_decision.policy,
            mission_id=auth_ctx.mission_id,
            envelope_id=auth_ctx.envelope_id,
            execution_id=auth_ctx.execution_id,
        )

        if pre_read_validator is not None:
            validation_error = pre_read_validator()
            if validation_error is not None:
                _record_audit_event(
                    event_type=AuditEventType.DISCLOSURE_DENIED,
                    decision=AuditDecision.DENIED,
                    token_id=auth_ctx.token_id,
                    client_id_institutional=auth_ctx.client_id_institutional,
                    purpose=purpose,
                    reason_code=validation_error,
                    policy=auth_decision.policy,
                    mission_id=auth_ctx.mission_id,
                    envelope_id=auth_ctx.envelope_id,
                    execution_id=auth_ctx.execution_id,
                )
                return DisclosureDecision(
                    allowed=False,
                    reason_code=validation_error,
                    policy=auth_decision.policy,
                    data=None,
                    metadata_minimal={"project_id": project_id, "tool": tool},
                )

        # 4. Montagem do payload via serviços institucionais.
        payload, metadata = _read_callable(
            auth_ctx,
            project_id=project_id,
            envelope_id=envelope_id,
        )

        # 5. Classificação de caminhos + detecção recursiva de segredos.
        disclosure = self._evaluate_disclosure(
            auth_ctx=auth_ctx,
            project_id=project_id,
            tool=tool,
            purpose=purpose,
            payload=payload,
            metadata=metadata,
        )

        # Envelope solicitado não existe dentro do escopo autorizado:
        # RESOURCE_NOT_FOUND (dentro do escopo), não SCOPE_DENIED (anti-oráculo
        # só se aplica fora do escopo). Contrato B v4.
        if metadata.get("envelope_not_found"):
            disclosure = DisclosureDecision(
                allowed=False,
                reason_code=INTERNAL_RESOURCE_NOT_FOUND,
                policy=disclosure.policy,
                data=None,
                metadata_minimal={
                    "project_id": project_id,
                    "tool": tool,
                    "resource": "envelope",
                    **(
                        {"envelope_id": envelope_id}
                        if tool != "get_envelope_state"
                        else {}
                    ),
                },
            )

        # Projeto não existe dentro do escopo autorizado:
        # RESOURCE_NOT_FOUND (dentro do escopo), não SCOPE_DENIED.
        if metadata.get("resource_not_found"):
            disclosure = DisclosureDecision(
                allowed=False,
                reason_code=INTERNAL_RESOURCE_NOT_FOUND,
                policy=disclosure.policy,
                data=None,
                metadata_minimal={
                    "project_id": project_id,
                    "tool": tool,
                    "resource": "project",
                },
            )

        # Falha de integridade em registro elegível à divulgação (fail-closed).
        if metadata.get("integrity_invalid"):
            disclosure = DisclosureDecision(
                allowed=False,
                reason_code=INTERNAL_INTEGRITY_INVALID,
                policy=disclosure.policy,
                data=None,
                metadata_minimal={
                    "project_id": project_id,
                    "tool": tool,
                },
            )

        if metadata.get("package_not_found") and disclosure.allowed:
            disclosure = DisclosureDecision(
                allowed=False,
                reason_code=INTERNAL_RESOURCE_NOT_FOUND,
                policy=disclosure.policy,
                data=None,
                metadata_minimal={
                    "project_id": project_id,
                    "tool": tool,
                    "resource": "package",
                },
            )

        denial_reason = metadata.get("denial_reason_code")
        if denial_reason and disclosure.allowed:
            disclosure = DisclosureDecision(
                allowed=False,
                reason_code=str(denial_reason),
                policy=disclosure.policy,
                data=None,
                metadata_minimal={
                    "project_id": project_id,
                    "tool": tool,
                },
            )

        if disclosure.allowed and metadata.get("enforce_max_egress_bytes"):
            op_meta = {
                k: v
                for k, v in metadata.items()
                if k != "enforce_max_egress_bytes"
            }
            base_meta = {
                **disclosure.metadata_minimal,
                **op_meta,
                "reason_code": disclosure.reason_code,
            }
            base_meta.pop("enforce_max_egress_bytes", None)
            converged, encoded_size = _converge_mcp_envelope_bytes(
                reason_code=disclosure.reason_code,
                policy=disclosure.policy,
                data=disclosure.data,
                base_meta=base_meta,
            )

            if not converged or encoded_size > self.egress_policy.max_egress_bytes:
                denied_meta_full = {
                    "project_id": project_id,
                    "tool": tool,
                    **op_meta,
                    "reason_code": INTERNAL_PAYLOAD_TOO_LARGE,
                }
                if converged:
                    denied_meta_full["payload_bytes"] = encoded_size
                denied_decision = DisclosureDecision(
                    allowed=False,
                    reason_code=INTERNAL_PAYLOAD_TOO_LARGE,
                    policy=disclosure.policy,
                    data=None,
                    metadata_minimal=denied_meta_full,
                )
                denied_bytes = len(
                    json.dumps(
                        serialize_disclosure_decision(denied_decision, is_error=False),
                        ensure_ascii=False,
                    ).encode("utf-8")
                )
                if denied_bytes > self.egress_policy.max_egress_bytes:
                    denied_decision = DisclosureDecision(
                        allowed=False,
                        reason_code=INTERNAL_PAYLOAD_TOO_LARGE,
                        policy=disclosure.policy,
                        data=None,
                        metadata_minimal={
                            "project_id": project_id,
                            "tool": tool,
                            "reason_code": INTERNAL_PAYLOAD_TOO_LARGE,
                        },
                    )
                disclosure = denied_decision
            else:
                disclosure = DisclosureDecision(
                    allowed=True,
                    reason_code=disclosure.reason_code,
                    policy=disclosure.policy,
                    data=disclosure.data,
                    metadata_minimal={**base_meta, "payload_bytes": encoded_size},
                )

        # 6. Persistir DISCLOSURE_AUTHORIZED / DISCLOSURE_DENIED ANTES da entrega.
        decision_event_type = (
            AuditEventType.DISCLOSURE_AUTHORIZED
            if disclosure.allowed
            else AuditEventType.DISCLOSURE_DENIED
        )
        decision_decision = (
            AuditDecision.AUTHORIZED
            if disclosure.allowed
            else AuditDecision.DENIED
        )
        _record_audit_event(
            event_type=decision_event_type,
            decision=decision_decision,
            token_id=auth_ctx.token_id,
            client_id_institutional=auth_ctx.client_id_institutional,
            purpose=purpose,
            reason_code=disclosure.reason_code,
            policy=disclosure.policy,
            mission_id=auth_ctx.mission_id,
            envelope_id=auth_ctx.envelope_id,
            execution_id=auth_ctx.execution_id,
        )

        # 7. Gate confirmado: só retorna payload se allowed=True.
        if not disclosure.allowed:
            return disclosure

        return disclosure

    # ------------------------------------------------------------------
    # Autorização
    # ------------------------------------------------------------------

    def authorize(
        self,
        auth_ctx: AuthContext,
        *,
        project_id: str,
        tool: str,
        purpose: str,
        require_execution_bound: bool | None = None,
    ) -> AuthorizationDecision:
        """Verifica credencial ativa, projeto autorizado, ferramenta autorizada
        e finalidade permitida. Revalida a cada chamada contra o registro
        institucional, nunca confiando apenas no AuthContext em memória."""

        # Revalida o estado efetivo da credencial contra o registro.
        # Um AuthContext obtido anteriormente pode estar obsoleto se a
        # credencial foi revogada ou expirou após a autenticação.
        credential = self.credentials.get_credential_by_token_id(auth_ctx.token_id)
        if credential is None:
            return AuthorizationDecision(
                allowed=False,
                reason_code=INTERNAL_CREDENTIAL_NOT_FOUND,
                policy=self.egress_policy.mode.value,
                project_id=project_id,
                tool=tool,
                purpose=purpose,
            )

        is_revoked = self.credentials.is_revoked(auth_ctx.token_id)
        state = CredentialStore.effective_credential_state(
            credential, is_revoked
        )
        if state == CredentialState.REVOKED:
            return AuthorizationDecision(
                allowed=False,
                reason_code=INTERNAL_CREDENTIAL_REVOKED,
                policy=self.egress_policy.mode.value,
                project_id=project_id,
                tool=tool,
                purpose=purpose,
            )
        if state == CredentialState.EXPIRED:
            return AuthorizationDecision(
                allowed=False,
                reason_code=INTERNAL_CREDENTIAL_EXPIRED,
                policy=self.egress_policy.mode.value,
                project_id=project_id,
                tool=tool,
                purpose=purpose,
            )

        # A credencial está ativa. Revalidar escopos contra o registro
        # institucional (fonte da verdade), não confiar apenas no
        # AuthContext em memória, que pode estar obsoleto se os escopos
        # da credencial foram alterados após a autenticação.
        if project_id not in credential.allowed_projects:
            return AuthorizationDecision(
                allowed=False,
                reason_code=INTERNAL_SCOPE_DENIED,
                policy=self.egress_policy.mode.value,
                project_id=project_id,
                tool=tool,
                purpose=purpose,
            )

        if tool not in credential.allowed_tools:
            return AuthorizationDecision(
                allowed=False,
                reason_code=INTERNAL_SCOPE_DENIED,
                policy=self.egress_policy.mode.value,
                project_id=project_id,
                tool=tool,
                purpose=purpose,
            )

        # Coerência ferramenta → finalidade contra o registro atual.
        if purpose not in credential.allowed_purposes:
            return AuthorizationDecision(
                allowed=False,
                reason_code=INTERNAL_PURPOSE_MISMATCH,
                policy=self.egress_policy.mode.value,
                project_id=project_id,
                tool=tool,
                purpose=purpose,
            )

        # Defesa em profundidade: o AuthContext também deve coerir.
        if project_id not in auth_ctx.allowed_projects:
            return AuthorizationDecision(
                allowed=False,
                reason_code=INTERNAL_SCOPE_DENIED,
                policy=self.egress_policy.mode.value,
                project_id=project_id,
                tool=tool,
                purpose=purpose,
            )

        if tool not in auth_ctx.allowed_tools:
            return AuthorizationDecision(
                allowed=False,
                reason_code=INTERNAL_SCOPE_DENIED,
                policy=self.egress_policy.mode.value,
                project_id=project_id,
                tool=tool,
                purpose=purpose,
            )

        expected_purpose = TOOL_PURPOSE_MAP.get(tool)
        if expected_purpose is None or purpose != expected_purpose:
            return AuthorizationDecision(
                allowed=False,
                reason_code=INTERNAL_PURPOSE_MISMATCH,
                policy=self.egress_policy.mode.value,
                project_id=project_id,
                tool=tool,
                purpose=purpose,
            )

        enforce_exec_bound = (
            self.require_execution_bound
            if require_execution_bound is None
            else require_execution_bound
        )
        if enforce_exec_bound and credential.grant_scope != GrantScope.EXECUTION_BOUND:
            return AuthorizationDecision(
                allowed=False,
                reason_code=INTERNAL_SCOPE_DENIED,
                policy=self.egress_policy.mode.value,
                project_id=project_id,
                tool=tool,
                purpose=purpose,
            )

        if credential.grant_scope == GrantScope.EXECUTION_BOUND:
            if (
                len(credential.allowed_projects) != 1
                or not project_id.strip()
                or credential.allowed_projects[0] != project_id
                or not credential.mission_id
                or not credential.envelope_id
                or not credential.execution_id
                or auth_ctx.grant_scope != GrantScope.EXECUTION_BOUND
                or auth_ctx.mission_id != credential.mission_id
                or auth_ctx.envelope_id != credential.envelope_id
                or auth_ctx.execution_id != credential.execution_id
            ):
                return AuthorizationDecision(
                    allowed=False,
                    reason_code=INTERNAL_SCOPE_DENIED,
                    policy=self.egress_policy.mode.value,
                    project_id=project_id,
                    tool=tool,
                    purpose=purpose,
                )

            bound_env = self.repo.get_mission_envelope(credential.envelope_id)
            if (
                bound_env is None
                or bound_env.mission_id != credential.mission_id
                or bound_env.project_id != project_id
                or bound_env.status
                not in {MissionEnvelopeStatus.AUTHORIZED, MissionEnvelopeStatus.DISPATCHED}
            ):
                return AuthorizationDecision(
                    allowed=False,
                    reason_code=INTERNAL_SCOPE_DENIED,
                    policy=self.egress_policy.mode.value,
                    project_id=project_id,
                    tool=tool,
                    purpose=purpose,
                )

            bound_exec = self.repo.get_mission_execution(credential.execution_id)
            if (
                bound_exec is None
                or bound_exec.mission_id != credential.mission_id
                or bound_exec.envelope_id != credential.envelope_id
                or bound_exec.project_id != project_id
                or bound_exec.final_status != MissionEnvelopeStatus.DISPATCHED
                or bound_exec.finished_at is not None
            ):
                return AuthorizationDecision(
                    allowed=False,
                    reason_code=INTERNAL_SCOPE_DENIED,
                    policy=self.egress_policy.mode.value,
                    project_id=project_id,
                    tool=tool,
                    purpose=purpose,
                )

        return AuthorizationDecision(
            allowed=True,
            reason_code=None,
            policy=self.egress_policy.mode.value,
            project_id=project_id,
            tool=tool,
            purpose=purpose,
        )

    # ------------------------------------------------------------------
    # Decisão de revelação (LOCAL_ONLY, classificação, segredos)
    # ------------------------------------------------------------------

    def _evaluate_disclosure(
        self,
        *,
        auth_ctx: AuthContext,
        project_id: str,
        tool: str,
        purpose: str,
        payload: Any,
        metadata: dict[str, Any],
    ) -> DisclosureDecision:
        """Aplica LOCAL_ONLY, classificação de caminhos e detecção recursiva
        de segredos. Retorna DisclosureDecision com data=None quando negado."""
        policy = self.egress_policy.mode.value

        # Classificação de caminho (se houver caminho no metadata).
        path = metadata.get("path")
        if path is not None:
            classification = classify_path(
                path,
                forbidden_paths=self.egress_policy.forbidden_paths,
                restricted_paths=self.egress_policy.restricted_paths,
            )
            if classification == PathClassification.FORBIDDEN:
                return DisclosureDecision(
                    allowed=False,
                    reason_code=INTERNAL_SCOPE_DENIED,
                    policy=policy,
                    data=None,
                    metadata_minimal={"project_id": project_id, "tool": tool},
                )
            if classification == PathClassification.LOCAL_ONLY_RESTRICTED:
                return DisclosureDecision(
                    allowed=False,
                    reason_code=INTERNAL_SCOPE_DENIED,
                    policy=policy,
                    data=None,
                    metadata_minimal={
                        "project_id": project_id,
                        "tool": tool,
                        "restricted_path": path,
                    },
                )

        # Detecção recursiva de segredos em todo o payload estruturado.
        findings = detect_secrets(payload, "disclosure_payload")
        if findings:
            return DisclosureDecision(
                allowed=False,
                reason_code=INTERNAL_SECRET_DETECTED,
                policy=policy,
                data=None,
                metadata_minimal={
                    "project_id": project_id,
                    "tool": tool,
                    "secret_findings_count": len(findings),
                },
            )

        # Detecção de segredos nos metadados (entrada não confiável).
        meta_findings = detect_secrets(metadata or {}, "disclosure_metadata")
        if meta_findings:
            return DisclosureDecision(
                allowed=False,
                reason_code=INTERNAL_SECRET_DETECTED,
                policy=policy,
                data=None,
                metadata_minimal={
                    "project_id": project_id,
                    "tool": tool,
                    "secret_findings_count": len(meta_findings),
                },
            )

        # Sanitização defensiva de logs/metadados (não expõe segredos).
        safe_metadata = dict(metadata or {})
        safe_metadata["project_id"] = project_id
        safe_metadata["tool"] = tool
        # Redige valores textuais dos metadados antes de expor no resultado.
        for key, value in list(safe_metadata.items()):
            if isinstance(value, str):
                safe_metadata[key] = redact_secrets(value)

        return DisclosureDecision(
            allowed=True,
            reason_code=None,
            policy=policy,
            data=payload,
            metadata_minimal=safe_metadata,
        )

    # ------------------------------------------------------------------
    # Leitura via serviços institucionais (não acessa SQLite diretamente)
    # ------------------------------------------------------------------

    def _read_project_brief(
        self,
        auth_ctx: AuthContext,
        *,
        project_id: str,
        envelope_id: str | None = None,
    ) -> tuple[Any, dict[str, Any]]:
        """Monta o resumo do projeto usando apenas serviços institucionais.

        O ``project_id`` vem da requisição autorizada (já validado contra
        ``auth_ctx.allowed_projects`` na etapa de autorização).
        """
        project = self.repo.get_project(project_id)
        if project is None:
            # Projeto não existe dentro do escopo autorizado: não revela
            # se existe em outro projeto (anti-oráculo).
            return None, {"path": None, "resource_not_found": True}

        envelopes = self.repo.list_mission_envelopes(project_id)
        if auth_ctx.grant_scope == GrantScope.EXECUTION_BOUND:
            envelopes = [
                e
                for e in envelopes
                if e.mission_id == auth_ctx.mission_id and e.id == auth_ctx.envelope_id
            ]
        payload = {
            "project_id": project.id,
            "name": project.name,
            "envelope_count": len(envelopes),
            "provenance": {"source": "store.py:get_project", "line": 125},
        }
        metadata = {"path": None}
        return payload, metadata

    def _read_envelope_state(
        self,
        auth_ctx: AuthContext,
        *,
        project_id: str,
        envelope_id: str | None = None,
    ) -> tuple[Any, dict[str, Any]]:
        """Monta o estado do envelope preservando o contrato B v4.

        Retorna (payload, metadata) com:
        - current_envelope, operational_authorization, envelope_integrity
        - anti-oráculo, RESOURCE_NOT_FOUND, integridade inválida, AMBIGUOUS,
          DISPATCHED não autorizando nova execução.
        """
        requested_envelope_id = envelope_id
        if auth_ctx.grant_scope == GrantScope.EXECUTION_BOUND:
            if (
                requested_envelope_id is not None
                and requested_envelope_id.strip() != auth_ctx.envelope_id
            ):
                return None, {"path": None, "denial_reason_code": INTERNAL_SCOPE_DENIED}
            requested_envelope_id = auth_ctx.envelope_id

        # Lista a cadeia completa da missão (se soubermos o mission_id)
        # ou todos os envelopes do projeto.
        envelopes = self.repo.list_mission_envelopes(project_id)
        if auth_ctx.grant_scope == GrantScope.EXECUTION_BOUND:
            envelopes = [
                e
                for e in envelopes
                if e.mission_id == auth_ctx.mission_id and e.id == auth_ctx.envelope_id
            ]

        if not envelopes:
            # Projeto autorizado, mas sem envelopes.
            metadata = {"path": None}
            if requested_envelope_id is not None:
                metadata["envelope_not_found"] = True
            return (
                {
                    "current_envelope": None,
                    "operational_authorization": {
                        "state": "NONE",
                        "reason": "no_envelopes_for_mission",
                    },
                    "envelope_integrity": "not_applicable",
                },
                metadata,
            )

        # Se envelope_id solicitado, buscar esse específico dentro do escopo.
        requested = None
        for env in envelopes:
            if env.id == requested_envelope_id:
                requested = env
                break

        metadata = {"path": None}
        if requested_envelope_id is not None and requested is None:
            # Envelope solicitado não existe dentro do escopo autorizado.
            metadata["envelope_not_found"] = True

        # Identificar versão atual (maior envelope_version).
        current = max(envelopes, key=lambda e: e.envelope_version)

        # Integridade do envelope consultado (requested) e do atual.
        requested_integrity = None
        current_integrity = None
        if requested is not None:
            requested_integrity = self._envelope_integrity(requested)
        current_integrity = self._envelope_integrity(current)

        # operational_authorization sobre a cadeia inteira.
        operational = self._compute_operational_authorization(
            envelopes, requested, current_integrity
        )

        payload = {
            "project_id": project_id,
            "requested_envelope": {
                "envelope_id": requested.id if requested else None,
                "mission_id": requested.mission_id if requested else None,
                "envelope_version": requested.envelope_version if requested else None,
                "status": requested.status.value if requested else None,
            } if requested else None,
            "current_envelope": {
                "envelope_id": current.id,
                "mission_id": current.mission_id,
                "envelope_version": current.envelope_version,
                "status": current.status.value,
            },
            "operational_authorization": operational,
            "envelope_integrity": (
                requested_integrity if requested is not None else current_integrity
            ),
            "provenance": {
                "source": "store.py:get_mission_envelope",
                "line": 1786,
            },
        }
        return payload, metadata

    # ------------------------------------------------------------------
    # Conhecimento governado (Etapa F2)
    # ------------------------------------------------------------------

    @staticmethod
    def _validate_governed_knowledge_params(kind: Any, limit: Any) -> tuple[bool, int]:
        """Valida semanticamente ``kind`` e ``limit`` (rejeitando ``bool``)."""
        if not isinstance(kind, str) or kind not in GOVERNED_KNOWLEDGE_KINDS:
            return False, GOVERNED_KNOWLEDGE_DEFAULT_LIMIT
        if limit is None:
            return True, GOVERNED_KNOWLEDGE_DEFAULT_LIMIT
        if isinstance(limit, bool) or not isinstance(limit, int):
            return False, GOVERNED_KNOWLEDGE_DEFAULT_LIMIT
        if limit < GOVERNED_KNOWLEDGE_MIN_LIMIT or limit > GOVERNED_KNOWLEDGE_MAX_LIMIT:
            return False, GOVERNED_KNOWLEDGE_DEFAULT_LIMIT
        return True, limit

    @staticmethod
    def _sanitize_evidence_locator(
        source_type: str,
        locator: Any,
        policy: EgressPolicy,
    ) -> str | None:
        """Política multiplataforma fail-closed para ``Evidence.locator``."""
        if not isinstance(locator, str):
            return None
        if source_type in ("local_file", "document"):
            if (
                not locator
                or not locator.strip()
                or "\x00" in locator
                or "://" in locator
                or _WINDOWS_DRIVE_PREFIX_RE.match(locator)
                or locator.startswith("/")
                or locator.startswith("\\")
                or "\\" in locator
                or ".." in locator.split("/")
            ):
                return None
            classification = classify_path(
                locator,
                forbidden_paths=policy.forbidden_paths,
                restricted_paths=policy.restricted_paths,
            )
            return locator if classification == PathClassification.ALLOWED else None
        if source_type == "git_commit":
            return locator if _GIT_COMMIT_SHA_RE.fullmatch(locator) else None
        return None

    def _read_governed_knowledge(
        self,
        auth_ctx: AuthContext,
        *,
        project_id: str,
        kind: str,
        limit: int,
    ) -> tuple[Any, dict[str, Any]]:
        """Consulta read-only e montagem epistemológica/proveniência para V1."""
        project = self.repo.get_project(project_id)
        if project is None:
            return None, {"path": None, "resource_not_found": True}

        if kind == "decisions":
            if auth_ctx.grant_scope == GrantScope.EXECUTION_BOUND:
                bound_env = (
                    self.repo.get_mission_envelope(auth_ctx.envelope_id)
                    if auth_ctx.envelope_id
                    else None
                )
                rows = (
                    self.repo.list_governed_decisions_for_envelope(
                        project_id,
                        decision_ids=bound_env.decision_ids,
                        package_id=bound_env.package_id,
                        limit=limit,
                    )
                    if bound_env is not None and bound_env.project_id == project_id
                    else []
                )
            else:
                rows = self.repo.list_governed_decisions(project_id, limit=limit)
            truncated = len(rows) > limit
            visible = rows[:limit]
            items = [self._serialize_governed_decision(d) for d in visible]
        elif kind == "memories":
            if auth_ctx.grant_scope == GrantScope.EXECUTION_BOUND:
                rows = (
                    self.repo.list_governed_memories_for_envelope(
                        project_id,
                        mission_id=auth_ctx.mission_id or "",
                        envelope_id=auth_ctx.envelope_id or "",
                        limit=limit,
                    )
                    if auth_ctx.mission_id and auth_ctx.envelope_id
                    else []
                )
            else:
                rows = self.repo.list_governed_memories(project_id, limit=limit)
            truncated = len(rows) > limit
            visible = rows[:limit]
            for mem in visible:
                try:
                    valid = mem.verify_integrity()
                except Exception:
                    valid = False
                if not valid:
                    return None, {"path": None, "integrity_invalid": True}
            items = [self._serialize_governed_memory(m) for m in visible]
        else:
            if auth_ctx.grant_scope == GrantScope.EXECUTION_BOUND:
                bound_env = (
                    self.repo.get_mission_envelope(auth_ctx.envelope_id)
                    if auth_ctx.envelope_id
                    else None
                )
                pkg_id = (
                    bound_env.package_id
                    if bound_env is not None and bound_env.project_id == project_id
                    else None
                )
                rows = self.repo.list_governed_evidence_for_package(
                    project_id,
                    package_id=pkg_id,
                    limit=limit,
                )
            else:
                rows = self.repo.list_governed_evidence(project_id, limit=limit)
            truncated = len(rows) > limit
            visible = rows[:limit]
            items = [self._serialize_governed_evidence(e) for e in visible]

        payload = {
            "project_id": project_id,
            "kind": kind,
            "limit": limit,
            "returned_count": len(items),
            "truncated": truncated,
            "untrusted_content_not_authority": True,
            "items": items,
        }
        return payload, {"path": None}

    @staticmethod
    def _serialize_governed_decision(decision: Any) -> dict[str, Any]:
        return {
            "entity_id": decision.id,
            "untrusted_content_not_authority": True,
            "data": {
                "id": decision.id,
                "project_id": decision.project_id,
                "stage_id": decision.stage_id,
                "statement": neutralize_reserved_untrusted_tags(decision.statement),
                "rationale": neutralize_reserved_untrusted_tags(decision.rationale),
                "scope": [neutralize_reserved_untrusted_tags(s) for s in decision.scope],
                "author": neutralize_reserved_untrusted_tags(decision.author),
                "lifecycle_state": decision.lifecycle_state.value,
                "verification_state": decision.verification_state.value,
                "mandatory": decision.mandatory,
                "approved_at": decision.approved_at,
                "supersedes_id": decision.supersedes_id,
                "package_id": decision.package_id,
            },
            "epistemic": {
                "integrity": None,
                "verification": decision.verification_state.value,
                "validity": decision.lifecycle_state.value,
                "approval": None,
                "confidence": None,
            },
            "provenance": {
                "source_method": "list_governed_decisions",
                "entity_id": decision.id,
            },
        }

    @staticmethod
    def _serialize_governed_memory(memory: Any) -> dict[str, Any]:
        return {
            "entity_id": memory.id,
            "untrusted_content_not_authority": True,
            "data": {
                "id": memory.id,
                "project_id": memory.project_id,
                "memory_type": memory.memory_type.value,
                "title": neutralize_reserved_untrusted_tags(memory.title),
                "summary": neutralize_reserved_untrusted_tags(memory.summary),
                "origin_kind": neutralize_reserved_untrusted_tags(memory.origin_kind),
                "origin_ref": neutralize_reserved_untrusted_tags(memory.origin_ref),
                "author": neutralize_reserved_untrusted_tags(memory.author),
                "mission_id": memory.mission_id,
                "envelope_id": memory.envelope_id,
                "context_text": neutralize_reserved_untrusted_tags(memory.context_text),
                "cause_text": neutralize_reserved_untrusted_tags(memory.cause_text),
                "fix_text": neutralize_reserved_untrusted_tags(memory.fix_text),
                "applicability_scope": [
                    neutralize_reserved_untrusted_tags(s) for s in memory.applicability_scope
                ],
                "tags": [neutralize_reserved_untrusted_tags(t) for t in memory.tags],
                "evidence_ids": list(memory.evidence_ids),
                "validity_status": memory.validity_status.value,
                "review_state": memory.review_state.value,
                "reviewed_by": neutralize_reserved_untrusted_tags(memory.reviewed_by),
                "reviewed_at": memory.reviewed_at,
                "review_rationale": neutralize_reserved_untrusted_tags(memory.review_rationale),
                "supersedes_memory_id": memory.supersedes_memory_id,
                "version": memory.version,
                "content_hash": memory.content_hash,
                "created_at": memory.created_at,
                "updated_at": memory.updated_at,
            },
            "epistemic": {
                "integrity": "valid",
                "verification": None,
                "validity": memory.validity_status.value,
                "approval": {
                    "review_state": memory.review_state.value,
                    "reviewed_by": neutralize_reserved_untrusted_tags(memory.reviewed_by),
                    "reviewed_at": memory.reviewed_at,
                },
                "confidence": None,
            },
            "provenance": {
                "source_method": "list_governed_memories",
                "entity_id": memory.id,
            },
        }

    def _serialize_governed_evidence(self, evidence: Any) -> dict[str, Any]:
        source_type = evidence.source_type.value
        safe_locator = self._sanitize_evidence_locator(
            source_type, evidence.locator, self.egress_policy
        )
        safe_commit_sha = (
            evidence.commit_sha
            if isinstance(evidence.commit_sha, str)
            and _GIT_COMMIT_SHA_RE.fullmatch(evidence.commit_sha)
            else None
        )
        integrity_status = (
            "not_verified"
            if isinstance(evidence.content_hash, str) and evidence.content_hash.strip()
            else "not_applicable"
        )
        return {
            "entity_id": evidence.id,
            "untrusted_content_not_authority": True,
            "data": {
                "id": evidence.id,
                "project_id": evidence.project_id,
                "source_type": source_type,
                "locator": neutralize_reserved_untrusted_tags(safe_locator),
                "commit_sha": safe_commit_sha,
                "content_hash": evidence.content_hash,
                "observed_at": evidence.observed_at,
                "verification_method": neutralize_reserved_untrusted_tags(
                    evidence.verification_method
                ),
                "notes": neutralize_reserved_untrusted_tags(evidence.notes),
                "selector": neutralize_reserved_untrusted_tags(evidence.selector),
                "excerpt_hash": evidence.excerpt_hash,
                "revalidated_by": neutralize_reserved_untrusted_tags(evidence.revalidated_by),
                "revalidated_at": evidence.revalidated_at,
                "previous_content_hash": evidence.previous_content_hash,
            },
            "epistemic": {
                "integrity": integrity_status,
                "verification": None,
                "validity": None,
                "approval": None,
                "confidence": None,
            },
            "provenance": {
                "source_method": "list_governed_evidence",
                "entity_id": evidence.id,
            },
        }

    # ------------------------------------------------------------------
    # Helpers internos de envelope
    # ------------------------------------------------------------------

    def _envelope_integrity(self, envelope: Any) -> str:
        """Retorna 'valid', 'invalid' ou 'not_applicable'."""
        try:
            if envelope.verify_integrity():
                return "valid"
            return "invalid"
        except Exception:
            return "invalid"

    def _compute_operational_authorization(
        self,
        envelopes: list[Any],
        requested: Any | None,
        current_integrity: str,
    ) -> dict[str, Any]:
        """Calcula operational_authorization sobre a cadeia inteira.

        Regras (ADR-019:117-141):
        - AUTHORIZED → operacionalmente utilizável (não despachado, não concluído).
        - DISPATCHED → já despachado; NÃO disponível para nova execução.
        - COMPLETED → concluído; não disponível.
        - INTERRUPTED → interrompido; não disponível.
        - SUPERSEDED → substituído; não disponível.
        - DRAFT/VALIDATED → não autorizado para execução.
        - Exatamente 1 AUTHORIZED íntegro e elegível → AUTHORIZED.
        - Nenhum AUTHORIZED elegível → NONE com motivo exato.
        - Mais de 1 AUTHORIZED íntegro → AMBIGUOUS (fail-closed).
        - Integridade inválida → NONE com integrity_invalid.
        """
        # Filtra envelopes íntegros e em status AUTHORIZED.
        eligible_authorized = []
        all_terminal = True
        any_envelopes = len(envelopes) > 0

        for env in envelopes:
            if env.status == MissionEnvelopeStatus.AUTHORIZED and self._envelope_integrity(env) == "valid":
                eligible_authorized.append(env)
            if env.status not in {
                MissionEnvelopeStatus.COMPLETED,
                MissionEnvelopeStatus.REJECTED,
                MissionEnvelopeStatus.INTERRUPTED,
                MissionEnvelopeStatus.SUPERSEDED,
            }:
                all_terminal = False

        # Integridade inválida do envelope relevante tem precedência.
        relevant = requested if requested is not None else (
            max(envelopes, key=lambda e: e.envelope_version) if envelopes else None
        )
        if relevant is not None and self._envelope_integrity(relevant) == "invalid":
            return {
                "state": "NONE",
                "reason": "integrity_invalid",
                "eligible_count": 0,
            }

        if not any_envelopes:
            return {
                "state": "NONE",
                "reason": "no_envelopes_for_mission",
                "eligible_count": 0,
            }

        if all_terminal:
            return {
                "state": "NONE",
                "reason": "all_envelopes_terminal",
                "eligible_count": 0,
            }

        if len(eligible_authorized) > 1:
            return {
                "state": "AMBIGUOUS",
                "reason": None,
                "eligible_count": len(eligible_authorized),
            }

        if len(eligible_authorized) == 1:
            return {
                "state": "AUTHORIZED",
                "reason": None,
                "eligible_count": 1,
            }

        # Nenhum AUTHORIZED elegível: determinar motivo exato.
        # current_envelope not authorized (mais recente em DRAFT/VALIDATED)
        latest = max(envelopes, key=lambda e: e.envelope_version)
        if latest.status in {
            MissionEnvelopeStatus.DRAFT,
            MissionEnvelopeStatus.VALIDATED,
        }:
            return {
                "state": "NONE",
                "reason": "current_envelope_not_authorized",
                "eligible_count": 0,
            }

        return {
            "state": "NONE",
            "reason": "all_envelopes_terminal",
            "eligible_count": 0,
        }

    # ------------------------------------------------------------------
    # Leitura de contexto compilado congelado (get_compiled_context)
    # ------------------------------------------------------------------

    @staticmethod
    def _validate_compiled_context_params(
        envelope_id: str | None,
        package_id: str | None,
    ) -> bool:
        """Valida XOR estrito entre envelope_id e package_id sem coerção de whitespace."""
        if envelope_id is not None and (
            not isinstance(envelope_id, str) or not envelope_id.strip()
        ):
            return False
        if package_id is not None and (
            not isinstance(package_id, str) or not package_id.strip()
        ):
            return False
        return (envelope_id is not None) ^ (package_id is not None)

    def _read_compiled_context(
        self,
        auth_ctx: AuthContext,
        *,
        project_id: str,
        envelope_id: str | None = None,
        package_id: str | None = None,
    ) -> tuple[Any, dict[str, Any]]:
        """Resolve Package aprovado e íntegro, re-renderiza Markdown e monta manifesto."""
        _ = auth_ctx
        envelope_meta: dict[str, Any] | None = None
        if auth_ctx.grant_scope == GrantScope.EXECUTION_BOUND:
            if envelope_id is None:
                if package_id is not None:
                    return None, {"denial_reason_code": INTERNAL_SCOPE_DENIED}
                envelope_id = auth_ctx.envelope_id
            elif envelope_id.strip() != auth_ctx.envelope_id:
                return None, {"denial_reason_code": INTERNAL_SCOPE_DENIED}

        if envelope_id is not None:
            envelope = self.repo.get_mission_envelope(envelope_id.strip())
            if envelope is None or envelope.project_id != project_id:
                return None, {"envelope_not_found": True}
            if not envelope.verify_integrity():
                return None, {"integrity_invalid": True}
            allowed_env_statuses = (
                {MissionEnvelopeStatus.AUTHORIZED, MissionEnvelopeStatus.DISPATCHED}
                if auth_ctx.grant_scope == GrantScope.EXECUTION_BOUND
                else {MissionEnvelopeStatus.AUTHORIZED}
            )
            if envelope.status not in allowed_env_statuses:
                return None, {"denial_reason_code": INTERNAL_ENVELOPE_NOT_AUTHORIZED}
            resolved_package_id = (envelope.package_id or "").strip()
            if not resolved_package_id:
                return None, {"denial_reason_code": INTERNAL_ENVELOPE_MISSING_PACKAGE}

            package = self.repo.get_package_for_project(project_id, resolved_package_id)
            if package is None:
                return None, {"package_not_found": True}
            if package.status != PackageStatus.APPROVED:
                return None, {"denial_reason_code": INTERNAL_PACKAGE_NOT_APPROVED}
            if not self._is_package_integrity_valid(package):
                return None, {"integrity_invalid": True}

            env_context_hash = (envelope.context_hash or "").strip()
            if env_context_hash:
                if env_context_hash != package.content_hash:
                    return None, {"integrity_invalid": True}
                context_hash_bound = True
            else:
                context_hash_bound = False

            resolution_mode = "envelope"
            envelope_meta = {
                "id": envelope.id,
                "status": envelope.status.value,
                "version": envelope.envelope_version,
                "context_hash_bound": context_hash_bound,
            }
        else:
            assert package_id is not None
            package = self.repo.get_package_for_project(project_id, package_id.strip())
            if package is None:
                return None, {"package_not_found": True}
            if package.status != PackageStatus.APPROVED:
                return None, {"denial_reason_code": INTERNAL_PACKAGE_NOT_APPROVED}
            if not self._is_package_integrity_valid(package):
                return None, {"integrity_invalid": True}
            resolution_mode = "direct_package"

        snapshot = package.snapshot
        rendered_markdown = render_package_markdown(snapshot)
        premise_manifest = self._build_premise_manifest(snapshot)
        drift = self._compute_compiled_context_drift(project_id, snapshot)

        payload = {
            "project_id": project_id,
            "resolution_mode": resolution_mode,
            "envelope": envelope_meta,
            "package": {
                "id": package.id,
                "stage_id": package.stage_id,
                "version": package.version,
                "route": package.route.value,
                "status": package.status.value,
                "content_hash": package.content_hash,
                "approved_at": package.approved_at,
                "schema_version": package.schema_version,
                "compiler_version": package.compiler_version,
                "budget": snapshot.get("budget"),
            },
            "epistemic": {
                "integrity": "valid",
                "verification": "not_applicable",
                "validity": "approved",
                "approval": {
                    "approved_by": package.approved_by,
                    "approved_at": package.approved_at,
                },
                "confidence": None,
            },
            "markdown": rendered_markdown,
            "premise_manifest": premise_manifest,
            "drift": drift,
        }
        return payload, {
            "enforce_max_egress_bytes": True,
            "resolution_mode": resolution_mode,
            "package_id": package.id,
            "envelope_id": envelope_meta["id"] if envelope_meta else None,
            "content_hash": package.content_hash,
            "context_hash_bound": (
                envelope_meta["context_hash_bound"] if envelope_meta else None
            ),
            "drift_check_status": drift["drift_check_status"],
            "drift_detected": drift["drift_detected"],
            "drifted_count": len(drift["items"]),
        }

    @staticmethod
    def _is_package_integrity_valid(package: Any) -> bool:
        """Verifica hash não vazio, igualdade com snapshot e integridade canônica."""
        if not isinstance(package.content_hash, str) or not package.content_hash.strip():
            return False
        snapshot = package.snapshot
        if not isinstance(snapshot, dict):
            return False
        if snapshot.get("content_hash") != package.content_hash:
            return False
        return verify_snapshot_integrity(snapshot) == SnapshotHashStatus.VALID

    def _read_context_pointer(
        self,
        auth_ctx: AuthContext,
        *,
        project_id: str,
        package_id: str,
        entity_id: str,
        envelope_id: str | None,
        max_bytes: int,
        max_tokens: int,
    ) -> tuple[Any, dict[str, Any]]:
        """Resolve ponteiro autenticado no snapshot do pacote aprovado com resposta anti-oráculo."""
        denied = (
            None,
            {"denial_reason_code": PointerResolutionStatus.DENIED_OR_NOT_FOUND.value},
        )
        eff_package_id = package_id.strip()
        eff_entity_id = entity_id.strip()
        eff_envelope_id = envelope_id.strip() if isinstance(envelope_id, str) and envelope_id.strip() else None

        if auth_ctx.grant_scope == GrantScope.EXECUTION_BOUND:
            if eff_envelope_id is None:
                eff_envelope_id = auth_ctx.envelope_id
            elif eff_envelope_id != auth_ctx.envelope_id:
                return denied

        envelope = None
        if eff_envelope_id is not None:
            envelope = self.repo.get_mission_envelope(eff_envelope_id)
            if envelope is None or envelope.project_id != project_id:
                return denied
            if not envelope.verify_integrity():
                return denied
            allowed_env_statuses = (
                {MissionEnvelopeStatus.AUTHORIZED, MissionEnvelopeStatus.DISPATCHED}
                if auth_ctx.grant_scope == GrantScope.EXECUTION_BOUND
                else {MissionEnvelopeStatus.AUTHORIZED}
            )
            if envelope.status not in allowed_env_statuses:
                return denied
            if (envelope.package_id or "").strip() != eff_package_id:
                return denied

        package = self.repo.get_package_for_project(project_id, eff_package_id)
        if package is None or package.status != PackageStatus.APPROVED:
            return denied
        if not self._is_package_integrity_valid(package):
            return denied
        if envelope is not None:
            expected_ctx_hash = (envelope.context_hash or "").strip()
            if not expected_ctx_hash or package.content_hash != expected_ctx_hash:
                return denied

        raw_pointers = package.snapshot.get("recoverable_pointers")
        if not isinstance(raw_pointers, list):
            return denied
        matched_raw = next(
            (
                item
                for item in raw_pointers
                if isinstance(item, dict) and item.get("entity_id") == eff_entity_id
            ),
            None,
        )
        if matched_raw is None:
            return denied
        try:
            ptr = RecoverablePointer.model_validate(matched_raw)
        except Exception:
            return denied

        if ptr.entity_type in ("context_item", "decision", "skill"):
            return self._resolve_institutional_pointer(
                project_id=project_id,
                ptr=ptr,
                max_bytes=max_bytes,
                max_tokens=max_tokens,
            )

        if ptr.entity_type == "external_evidence":
            if envelope is None or self.external_pointer_resolver is None:
                return denied
            project = self.repo.get_project(project_id)
            if project is None or not isinstance(project.source_root, str) or not project.source_root.strip():
                return denied
            try:
                ext_res = self.external_pointer_resolver(
                    pointer=ptr,
                    source_root=Path(project.source_root),
                    allowed_read_paths=tuple(envelope.allowed_read_paths),
                    forbidden_paths=tuple(envelope.forbidden_paths),
                    max_bytes=max_bytes,
                    max_tokens=max_tokens,
                )
            except Exception:
                return denied
            return self._sanitize_external_pointer_result(
                ptr=ptr,
                ext_res=ext_res,
                max_bytes=max_bytes,
                max_tokens=max_tokens,
            )

        return denied

    def _resolve_institutional_pointer(
        self,
        *,
        project_id: str,
        ptr: RecoverablePointer,
        max_bytes: int,
        max_tokens: int,
    ) -> tuple[Any, dict[str, Any]]:
        denied = (
            None,
            {"denial_reason_code": PointerResolutionStatus.DENIED_OR_NOT_FOUND.value},
        )
        obj: Any = None
        is_active = False
        serialized_obj: dict[str, Any] = {}
        if ptr.entity_type == "context_item":
            obj = self.repo.get_context_item(ptr.entity_id)
            if obj is None or obj.project_id != project_id:
                return denied
            is_active = obj.lifecycle_state == LifecycleState.APPROVED
            serialized_obj = {
                "id": obj.id,
                "title": obj.title,
                "item_type": obj.item_type.value,
                "payload": obj.payload,
                "lifecycle_state": obj.lifecycle_state.value,
                "verification_state": obj.verification_state.value,
                "version": obj.version,
            }
        elif ptr.entity_type == "decision":
            obj = self.repo.get_decision(ptr.entity_id)
            if obj is None or obj.project_id != project_id:
                return denied
            is_active = obj.lifecycle_state == LifecycleState.APPROVED
            serialized_obj = {
                "id": obj.id,
                "statement": obj.statement,
                "rationale": obj.rationale,
                "scope": list(obj.scope),
                "lifecycle_state": obj.lifecycle_state.value,
                "verification_state": obj.verification_state.value,
            }
        elif ptr.entity_type == "skill":
            skills_state = self.repo.list_project_skills_state(project_id)
            entry = skills_state.get(ptr.entity_id)
            if entry is None or not entry[1]:
                return denied
            obj = entry[0]
            is_active = obj.review_state == LifecycleState.APPROVED
            serialized_obj = {
                "id": obj.id,
                "name": obj.name,
                "description": obj.description,
                "body_markdown": obj.body_markdown,
                "review_state": obj.review_state.value,
                "commit_sha": obj.commit_sha,
            }
        else:
            return denied

        observed_hash = compute_institutional_pointer_hash(ptr.entity_type, obj)
        if not is_active:
            if ptr.expected_content_hash is not None:
                return {
                    "status": PointerResolutionStatus.RESOLVED_STALE.value,
                    "entity_type": ptr.entity_type,
                    "entity_id": ptr.entity_id,
                    "locator": ptr.locator,
                    "validity_state": ValidityState.STALE.value,
                    "content": None,
                    "content_hash": observed_hash,
                    "expected_content_hash": ptr.expected_content_hash,
                    "untrusted": True,
                    "untrusted_content_not_authority": True,
                }, {"enforce_max_egress_bytes": True}
            return denied

        if ptr.expected_content_hash is None:
            res_status = PointerResolutionStatus.RESOLVED_UNKNOWN
            validity = ValidityState.UNKNOWN
        elif observed_hash != ptr.expected_content_hash:
            return {
                "status": PointerResolutionStatus.RESOLVED_STALE.value,
                "entity_type": ptr.entity_type,
                "entity_id": ptr.entity_id,
                "locator": ptr.locator,
                "validity_state": ValidityState.STALE.value,
                "content": None,
                "content_hash": observed_hash,
                "expected_content_hash": ptr.expected_content_hash,
                "untrusted": True,
                "untrusted_content_not_authority": True,
            }, {"enforce_max_egress_bytes": True}
        else:
            res_status = PointerResolutionStatus.RESOLVED_CURRENT
            validity = ValidityState.CURRENT

        raw_content = canonical_json(serialized_obj)
        if detect_secrets(raw_content, f"resolve_context_pointer.{ptr.entity_id}"):
            return None, {"denial_reason_code": PointerResolutionStatus.SECRET_BLOCKED.value}
        safe_content = neutralize_untrusted_tag(
            neutralize_reserved_untrusted_tags(raw_content) or "", "untrusted_code_evidence"
        )
        est_tokens = CharDiv4Estimator().count(safe_content)
        if len(safe_content.encode("utf-8")) > max_bytes or est_tokens > max_tokens:
            return None, {"denial_reason_code": PointerResolutionStatus.LIMIT_EXCEEDED.value}

        return {
            "status": res_status.value,
            "entity_type": ptr.entity_type,
            "entity_id": ptr.entity_id,
            "locator": ptr.locator,
            "validity_state": validity.value,
            "content": safe_content,
            "content_hash": observed_hash,
            "expected_content_hash": ptr.expected_content_hash,
            "estimated_tokens": est_tokens,
            "untrusted": True,
            "untrusted_content_not_authority": True,
        }, {"enforce_max_egress_bytes": True}

    @staticmethod
    def _sanitize_external_pointer_result(
        *,
        ptr: RecoverablePointer,
        ext_res: Any,
        max_bytes: int,
        max_tokens: int,
    ) -> tuple[Any, dict[str, Any]]:
        denied = (
            None,
            {"denial_reason_code": PointerResolutionStatus.DENIED_OR_NOT_FOUND.value},
        )
        if ext_res is None:
            return denied
        data = ext_res.model_dump(mode="json") if hasattr(ext_res, "model_dump") else dict(ext_res)
        status_val = str(data.get("status", ""))
        if status_val == PointerResolutionStatus.DENIED_OR_NOT_FOUND.value:
            return denied
        if status_val in (
            PointerResolutionStatus.SECRET_BLOCKED.value,
            PointerResolutionStatus.LIMIT_EXCEEDED.value,
        ):
            return None, {"denial_reason_code": status_val}
        if status_val == PointerResolutionStatus.RESOLVED_STALE.value:
            return {
                "status": PointerResolutionStatus.RESOLVED_STALE.value,
                "entity_type": ptr.entity_type,
                "entity_id": ptr.entity_id,
                "locator": ptr.locator,
                "validity_state": ValidityState.STALE.value,
                "content": None,
                "content_hash": data.get("content_hash"),
                "file_hash": data.get("file_hash"),
                "expected_content_hash": ptr.expected_content_hash,
                "expected_file_hash": ptr.expected_file_hash,
                "expected_commit_sha": ptr.expected_commit_sha,
                "observed_commit_sha": data.get("observed_commit_sha"),
                "untrusted": True,
                "untrusted_content_not_authority": True,
            }, {"enforce_max_egress_bytes": True}
        if status_val not in (
            PointerResolutionStatus.RESOLVED_CURRENT.value,
            PointerResolutionStatus.RESOLVED_UNKNOWN.value,
        ):
            return denied

        raw_content = data.get("content")
        if not isinstance(raw_content, str) or not raw_content:
            return denied
        if detect_secrets(raw_content, f"resolve_context_pointer.{ptr.entity_id}"):
            return None, {"denial_reason_code": PointerResolutionStatus.SECRET_BLOCKED.value}
        safe_content = neutralize_untrusted_tag(
            neutralize_reserved_untrusted_tags(raw_content) or "", "untrusted_code_evidence"
        )
        est_tokens = CharDiv4Estimator().count(safe_content)
        if len(safe_content.encode("utf-8")) > max_bytes or est_tokens > max_tokens:
            return None, {"denial_reason_code": PointerResolutionStatus.LIMIT_EXCEEDED.value}

        return {
            "status": status_val,
            "entity_type": ptr.entity_type,
            "entity_id": ptr.entity_id,
            "locator": ptr.locator,
            "validity_state": (
                ValidityState.CURRENT.value
                if status_val == PointerResolutionStatus.RESOLVED_CURRENT.value
                else ValidityState.UNKNOWN.value
            ),
            "content": safe_content,
            "content_hash": data.get("content_hash"),
            "file_hash": data.get("file_hash"),
            "expected_content_hash": ptr.expected_content_hash,
            "expected_file_hash": ptr.expected_file_hash,
            "expected_commit_sha": ptr.expected_commit_sha,
            "observed_commit_sha": data.get("observed_commit_sha"),
            "estimated_tokens": est_tokens,
            "untrusted": True,
            "untrusted_content_not_authority": True,
        }, {"enforce_max_egress_bytes": True}

    @staticmethod
    def _build_premise_manifest(snapshot: dict[str, Any]) -> dict[str, Any]:
        """Constrói manifesto enxuto a partir das seções reais do snapshot."""
        return {
            "constraints": [
                {
                    "id": item.get("id"),
                    "title": item.get("title"),
                    "mandatory": bool(item.get("mandatory", False)),
                    "content_hash": item.get("content_hash"),
                }
                for item in (snapshot.get("constraints") or [])
                if isinstance(item, dict)
            ],
            "acceptance_criteria": [
                {
                    "id": item.get("id"),
                    "title": item.get("title"),
                    "mandatory": bool(item.get("mandatory", False)),
                    "content_hash": item.get("content_hash"),
                }
                for item in (snapshot.get("acceptance_criteria") or [])
                if isinstance(item, dict)
            ],
            "hard_facts": [
                {
                    "id": item.get("id"),
                    "title": item.get("title"),
                    "mandatory": bool(item.get("mandatory", False)),
                    "version": item.get("version"),
                    "content_hash": item.get("content_hash"),
                    "verification_state": item.get("verification_state"),
                }
                for item in (snapshot.get("hard_facts") or [])
                if isinstance(item, dict)
            ],
            "narrative_summary": [
                {
                    "id": item.get("id"),
                    "title": item.get("title"),
                    "version": item.get("version"),
                    "content_hash": item.get("content_hash"),
                }
                for item in (snapshot.get("narrative_summary") or [])
                if isinstance(item, dict)
            ],
            "decisions": [
                {
                    "id": dec.get("id"),
                    "approved_at": dec.get("approved_at"),
                    "content_hash": None,
                }
                for dec in (snapshot.get("decisions") or [])
                if isinstance(dec, dict)
            ],
            "skills": [
                {
                    "id": skl.get("id"),
                    "name": skl.get("name"),
                    "included_level": skl.get("included_level"),
                    "body_included": bool(skl.get("body_included", False)),
                    "commit_sha": (
                        skl.get("commit_sha")
                        if isinstance(skl.get("commit_sha"), str)
                        and _GIT_COMMIT_SHA_RE.match(skl.get("commit_sha"))
                        else None
                    ),
                    "content_hash": skl.get("content_hash"),
                    "untrusted": True,
                }
                for skl in (snapshot.get("skills") or [])
                if isinstance(skl, dict)
            ],
            "evidence": {
                "status": "not_represented_in_snapshot",
                "items": [],
            },
            "engineering_memories": {
                "status": "not_considered",
                "items": [],
            },
        }

    def _compute_compiled_context_drift(
        self,
        project_id: str,
        snapshot: dict[str, Any],
    ) -> dict[str, Any]:
        """Compara premissas congeladas do snapshot com o estado atual no banco (informativo)."""
        try:
            current_items = {
                item.id: item for item in self.repo.list_context_items(project_id)
            }
            current_decisions = {
                dec.id: dec for dec in self.repo.list_decisions(project_id)
            }
            current_skills = self.repo.list_project_skills_state(project_id)
        except Exception:
            return {
                "drift_check_status": "unavailable",
                "drift_detected": None,
                "drifted_count": 0,
                "informative_only": True,
                "items": [],
            }

        drift_items: list[dict[str, Any]] = []

        for section in ("constraints", "acceptance_criteria", "hard_facts", "narrative_summary"):
            for entry in snapshot.get(section) or []:
                if not isinstance(entry, dict):
                    continue
                item_id = entry.get("id")
                if not isinstance(item_id, str):
                    continue
                reasons: list[str] = []
                cur_item = current_items.get(item_id)
                if cur_item is None:
                    reasons.append("missing_in_project")
                else:
                    if cur_item.lifecycle_state.value != "approved":
                        reasons.append("lifecycle_not_approved")
                    snap_version = entry.get("version")
                    if snap_version is not None and cur_item.version != snap_version:
                        reasons.append("version_changed")
                    snap_hash = entry.get("content_hash")
                    if snap_hash and cur_item.content_hash != snap_hash:
                        reasons.append("content_hash_changed")
                if reasons:
                    drift_items.append(
                        {
                            "entity_type": "context_item",
                            "entity_id": item_id,
                            "reasons": reasons,
                        }
                    )

        for entry in snapshot.get("decisions") or []:
            if not isinstance(entry, dict):
                continue
            dec_id = entry.get("id")
            if not isinstance(dec_id, str):
                continue
            reasons = []
            cur_dec = current_decisions.get(dec_id)
            if cur_dec is None:
                reasons.append("missing_in_project")
            elif cur_dec.lifecycle_state.value != "approved":
                reasons.append("lifecycle_not_approved")
            if reasons:
                drift_items.append(
                    {
                        "entity_type": "decision",
                        "entity_id": dec_id,
                        "reasons": reasons,
                    }
                )

        for entry in snapshot.get("skills") or []:
            if not isinstance(entry, dict):
                continue
            skl_id = entry.get("id")
            if not isinstance(skl_id, str):
                continue
            reasons = []
            skill_state = current_skills.get(skl_id)
            if skill_state is None:
                reasons.append("missing_in_project")
            else:
                cur_skl, enabled = skill_state
                if not enabled:
                    reasons.append("disabled_in_project")
                if cur_skl.review_state != LifecycleState.APPROVED:
                    reasons.append("review_not_approved")
                snap_hash = entry.get("content_hash")
                if snap_hash and cur_skl.content_hash != snap_hash:
                    reasons.append("content_hash_changed")
            if reasons:
                drift_items.append(
                    {
                        "entity_type": "skill",
                        "entity_id": skl_id,
                        "reasons": reasons,
                    }
                )

        return {
            "drift_check_status": "complete",
            "drift_detected": bool(drift_items),
            "drifted_count": len(drift_items),
            "informative_only": True,
            "items": drift_items,
        }

    # ------------------------------------------------------------------
    # Eventos de transporte (entrega)
    # ------------------------------------------------------------------

    def record_delivery_event(
        self,
        *,
        event_type: AuditEventType,
        decision: AuditDecision,
        token_id: str | None = None,
        client_id_institutional: str | None = None,
        project_id: str | None = None,
        tool: str | None = None,
        request_id: str | None = None,
        purpose: str | None = None,
        delivery_result: AuditDeliveryResult,
        reason_code: str | None = None,
        policy: str | None = None,
        mission_id: str | None = None,
        envelope_id: str | None = None,
        execution_id: str | None = None,
    ) -> None:
        """Registra um evento de entrega (DELIVERY_ATTEMPTED,
        TRANSPORT_WRITE_COMPLETED, TRANSPORT_WRITE_FAILED).

        A GA não declara transport_write_completed antes de receber a
        confirmação do adaptador responsável pela escrita. Esse evento
        significa somente que a escrita no transporte foi concluída, não
        que o consumidor recebeu, leu ou utilizou o conteúdo.
        """
        if event_type not in {
            AuditEventType.DELIVERY_ATTEMPTED,
            AuditEventType.TRANSPORT_WRITE_COMPLETED,
            AuditEventType.TRANSPORT_WRITE_FAILED,
        }:
            raise GovernedAccessError(
                "record_delivery_event só aceita eventos de transporte."
            )

        try:
            self.audit.record_event(
                event_type=event_type,
                decision=decision,
                token_id=token_id,
                client_id_institutional=client_id_institutional,
                project_id=project_id,
                tool=tool,
                request_id=request_id,
                purpose=purpose,
                reason_code=reason_code,
                policy=policy or self.egress_policy.mode.value,
                delivery_result=delivery_result,
                mission_id=mission_id,
                envelope_id=envelope_id,
                execution_id=execution_id,
            )
        except Exception as exc:  # falha de persistência = falha de auditoria
            raise AuditPersistenceError(
                reason_code=INTERNAL_AUDIT_PERSISTENCE_FAILED,
                public_message="Falha na persistência de auditoria de transporte. Operação bloqueada.",
            ) from exc
