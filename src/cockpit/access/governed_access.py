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
)
from cockpit.domain.security import detect_secrets, redact_secrets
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
    # get_governed_knowledge fica reservado à Etapa F.
}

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
INTERNAL_AMBIGUOUS = "ambiguous_authorization"
INTERNAL_SECRET_DETECTED = "secret_detected"
INTERNAL_AUDIT_PERSISTENCE_FAILED = "audit_persistence_failed"


class GovernedAccessError(Exception):
    """Erro base da Governed Access Layer."""


class DisclosureBlockedError(GovernedAccessError):
    """Revelação bloqueada por controles de conteúdo ou política."""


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
    ) -> None:
        self.repo = repo
        self.db = db
        self.credentials = credential_store or CredentialStore(db)
        self.audit = audit_store or AuditStore(db)
        self.envelopes = envelope_service or MissionEnvelopeService(repo)
        self.egress_policy = egress_policy or DEFAULT_EGRESS_POLICY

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
                    "envelope_id": envelope_id,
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

        # Lista a cadeia completa da missão (se soubermos o mission_id)
        # ou todos os envelopes do projeto.
        envelopes = self.repo.list_mission_envelopes(project_id)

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
        metadata = {"path": None}
        return payload, metadata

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
            )
        except Exception as exc:  # falha de persistência = falha de auditoria
            raise AuditPersistenceError(
                reason_code=INTERNAL_AUDIT_PERSISTENCE_FAILED,
                public_message="Falha na persistência de auditoria de transporte. Operação bloqueada.",
            ) from exc
