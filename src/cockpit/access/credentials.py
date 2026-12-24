"""Persistência e consultas de credenciais e revogações da Governed Access Layer.

Utiliza ``Database`` (via ``cockpit.repositories.database``) como gateway de
leitura/escrita nas tabelas ``mcp_client_credentials`` e
``mcp_client_credential_revocations``. Não duplica responsabilidades de
``CockpitRepository``, que cuida das entidades de domínio de negócio.

Nunca armazena o token original: apenas o hash SHA-256 (prefixo ``sha256:``).
"""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import sqlite3
from datetime import datetime
from typing import Any

from cockpit.access.models import (
    AuthContext,
    ClientCredential,
    ClientCredentialRevocation,
    CredentialState,
    GrantScope,
    _validate_credential_hash,
)
from cockpit.domain.models import utc_now_iso
from cockpit.repositories.database import Database


class CredentialAuthenticationError(Exception):
    """Falha na autenticação de credencial.

    O código interno pode ser granular, mas a mensagem pública deve ser
    uniforme (não revelar se o token existe, foi revogado ou expirou).
    """

    def __init__(
        self,
        *,
        reason_code: str,
        public_message: str = "Falha na autenticação da credencial.",
    ) -> None:
        super().__init__(public_message)
        self.reason_code = reason_code
        self.public_message = public_message


class CredentialStore:
    """Operações de persistência, autenticação, estado efetivo e rotação de
    credenciais e revogações da Governed Access Layer."""

    def __init__(self, db: Database) -> None:
        self.db = db

    # --- Credenciais ---

    def create_credential(
        self,
        *,
        credential_hash: str,
        client_id_institutional: str,
        allowed_purposes: list[str],
        allowed_projects: list[str] | None = None,
        allowed_tools: list[str] | None = None,
        expires_at: str | None = None,
        replaces_token_id: str | None = None,
        token_id: str | None = None,
        grant_scope: GrantScope | str = GrantScope.LEGACY_PROJECT,
        mission_id: str | None = None,
        envelope_id: str | None = None,
        execution_id: str | None = None,
    ) -> ClientCredential:
        """Insere uma nova credencial imutável.

        Valida o formato do hash, a unicidade (constraint do banco) e a
        ausência de auto-referência em ``replaces_token_id``.
        """
        # Valida o hash antes de enviar ao banco (falha rápida, mensagem clara).
        _validate_credential_hash(credential_hash)

        allowed_projects = allowed_projects or []
        allowed_tools = allowed_tools or []

        now = utc_now_iso()
        tid = token_id or f"mct_{__import__('uuid').uuid4().hex[:12]}"

        # Constrói o modelo Pydantic primeiro: valida todos os campos
        # (identificadores não vazios, hash, finalidades, auto-referência)
        # ANTES de qualquer gravação no banco.
        cred = ClientCredential(
            token_id=tid,
            credential_hash=credential_hash,
            client_id_institutional=client_id_institutional,
            allowed_purposes=sorted(set(allowed_purposes)),
            allowed_projects=sorted(set(allowed_projects)),
            allowed_tools=sorted(set(allowed_tools)),
            created_at=now,
            expires_at=expires_at,
            replaces_token_id=replaces_token_id,
            grant_scope=GrantScope(grant_scope),
            mission_id=mission_id.strip() if isinstance(mission_id, str) else mission_id,
            envelope_id=envelope_id.strip() if isinstance(envelope_id, str) else envelope_id,
            execution_id=execution_id.strip() if isinstance(execution_id, str) else execution_id,
        )

        # Serialização determinística das listas (espelho do padrão do códigobase:
        # scope_json, resources_json, tags_json, overrides_json, snapshot_json).
        allowed_purposes_json = json.dumps(
            cred.allowed_purposes, ensure_ascii=False, separators=(",", ":")
        )
        allowed_projects_json = json.dumps(
            cred.allowed_projects, ensure_ascii=False, separators=(",", ":")
        )
        allowed_tools_json = json.dumps(
            cred.allowed_tools, ensure_ascii=False, separators=(",", ":")
        )

        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO mcp_client_credentials (
                    token_id, credential_hash, client_id_institutional,
                    allowed_purposes, allowed_projects, allowed_tools,
                    created_at, expires_at, replaces_token_id,
                    grant_scope, mission_id, envelope_id, execution_id
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    cred.token_id,
                    cred.credential_hash,
                    cred.client_id_institutional,
                    allowed_purposes_json,
                    allowed_projects_json,
                    allowed_tools_json,
                    cred.created_at,
                    cred.expires_at,
                    cred.replaces_token_id,
                    cred.grant_scope.value,
                    cred.mission_id,
                    cred.envelope_id,
                    cred.execution_id,
                ),
            )

        return cred

    def get_credential_by_hash(
        self, credential_hash: str
    ) -> ClientCredential | None:
        """Busca credencial pelo hash SHA-256 (consulta de autenticação)."""
        _validate_credential_hash(credential_hash)
        with self.db.transaction() as conn:
            row = conn.execute(
                """
                SELECT token_id, credential_hash, client_id_institutional,
                       allowed_purposes, allowed_projects, allowed_tools,
                       created_at, expires_at, replaces_token_id,
                       grant_scope, mission_id, envelope_id, execution_id
                FROM mcp_client_credentials
                WHERE credential_hash = ?
                """,
                (credential_hash,),
            ).fetchone()
        return self._row_to_credential(row) if row else None

    def get_credential_by_token_id(
        self, token_id: str
    ) -> ClientCredential | None:
        """Busca credencial pelo identificador institucional."""
        with self.db.transaction() as conn:
            row = conn.execute(
                """
                SELECT token_id, credential_hash, client_id_institutional,
                       allowed_purposes, allowed_projects, allowed_tools,
                       created_at, expires_at, replaces_token_id,
                       grant_scope, mission_id, envelope_id, execution_id
                FROM mcp_client_credentials
                WHERE token_id = ?
                """,
                (token_id,),
            ).fetchone()
        return self._row_to_credential(row) if row else None

    def list_credentials(self) -> list[ClientCredential]:
        """Lista todas as credenciais (uso administrativo e testes)."""
        with self.db.transaction() as conn:
            rows = conn.execute(
                """
                SELECT token_id, credential_hash, client_id_institutional,
                       allowed_purposes, allowed_projects, allowed_tools,
                       created_at, expires_at, replaces_token_id,
                       grant_scope, mission_id, envelope_id, execution_id
                FROM mcp_client_credentials
                ORDER BY created_at ASC, token_id ASC
                """
            ).fetchall()
        return [self._row_to_credential(r) for r in rows]

    # --- Revogações ---

    def revoke_credential(
        self,
        *,
        token_id: str,
        revoked_by: str,
        rationale: str,
        replaced_by_token_id: str | None = None,
        revoked_at: str | None = None,
        idempotent: bool = False,
    ) -> ClientCredentialRevocation:
        """Registra uma revogação append-only.

        A constraint UNIQUE(token_id) no banco impede dupla revogação.
        Quando ``idempotent=True``, devolve o registro existente em caso de
        revogação prévia sem executar UPDATE/DELETE.
        """
        if idempotent:
            existing = self.get_revocations_for_token(token_id)
            if existing:
                return existing[0]

        now = revoked_at or utc_now_iso()
        revocation_id = f"mcr_{__import__('uuid').uuid4().hex[:12]}"

        # Constrói o modelo Pydantic primeiro: valida identificadores não vazios
        # e ausência de auto-referência em replaced_by_token_id, ANTES do INSERT.
        rev = ClientCredentialRevocation(
            revocation_id=revocation_id,
            token_id=token_id,
            revoked_by=revoked_by,
            revoked_at=now,
            rationale=rationale,
            replaced_by_token_id=replaced_by_token_id,
        )

        try:
            with self.db.transaction() as conn:
                conn.execute(
                    """
                    INSERT INTO mcp_client_credential_revocations (
                        revocation_id, token_id, revoked_by, revoked_at,
                        rationale, replaced_by_token_id
                    )
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        rev.revocation_id,
                        rev.token_id,
                        rev.revoked_by,
                        rev.revoked_at,
                        rev.rationale,
                        rev.replaced_by_token_id,
                    ),
                )
        except sqlite3.IntegrityError:
            if idempotent:
                existing = self.get_revocations_for_token(token_id)
                if existing:
                    return existing[0]
            raise

        return rev

    def revoke_execution_bound_credentials(
        self,
        execution_id: str,
        *,
        revoked_by: str,
        rationale: str,
    ) -> int:
        """Revoga de forma idempotente todas as credenciais execution_bound da execução."""
        with self.db.transaction() as conn:
            rows = conn.execute(
                """
                SELECT token_id
                FROM mcp_client_credentials
                WHERE grant_scope = 'execution_bound' AND execution_id = ?
                ORDER BY created_at ASC, token_id ASC
                """,
                (execution_id,),
            ).fetchall()
        revoked_count = 0
        for row in rows:
            token_id = row["token_id"]
            if not self.is_revoked(token_id):
                self.revoke_credential(
                    token_id=token_id,
                    revoked_by=revoked_by,
                    rationale=rationale,
                    idempotent=True,
                )
                revoked_count += 1
        return revoked_count

    def get_revocations_for_token(
        self, token_id: str
    ) -> list[ClientCredentialRevocation]:
        """Lista revogações de uma credencial (deve ser 0 ou 1 pela UNIQUE)."""
        with self.db.transaction() as conn:
            rows = conn.execute(
                """
                SELECT revocation_id, token_id, revoked_by, revoked_at,
                       rationale, replaced_by_token_id
                FROM mcp_client_credential_revocations
                WHERE token_id = ?
                ORDER BY revoked_at ASC, revocation_id ASC
                """,
                (token_id,),
            ).fetchall()
        return [self._row_to_revocation(r) for r in rows]

    def is_revoked(self, token_id: str) -> bool:
        """Verifica se existe revogação para a credencial."""
        return len(self.get_revocations_for_token(token_id)) > 0

    # --- Helpers de geração e hash de credenciais ---

    @staticmethod
    def generate_opaque_token() -> str:
        """Gera um token opaco de alta entropia para emissão de credencial.

        Utiliza ``secrets.token_urlsafe(32)``, adequado para uso como credencial
        de acesso. O token original só deve ser apresentado ao solicitante no
        momento da emissão.
        """
        return secrets.token_urlsafe(32)

    @staticmethod
    def hash_credential(raw_token: str) -> str:
        """Calcula o hash SHA-256 de um token de credencial.

        Retorna ``sha256:`` seguido de 64 caracteres hexadecimais minúsculos.
        Nunca armazena o token original.
        """
        digest = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
        return f"sha256:{digest}"

    @staticmethod
    def compare_credential_hash(raw_token: str, stored_hash: str) -> bool:
        """Compara um token bruto com um hash armazenado de forma segura.

        Utiliza ``hmac.compare_digest`` para evitar ataques de temporização.
        """
        expected = CredentialStore.hash_credential(raw_token)
        return hmac.compare_digest(expected, stored_hash)

    # --- Estado efetivo da credencial (calculado, não persistido) ---

    @staticmethod
    def effective_credential_state(
        credential: ClientCredential | None,
        is_revoked: bool,
        now_iso: str | None = None,
    ) -> CredentialState:
        """Calcula o estado efetivo de uma credencial de forma determinística.

        Prioridade:
        1. Revogada → REVOKED
        2. Expirada (e não revogada) → EXPIRED
        3. Caso contrário → ACTIVE

        A expiração compara instantes temporais (datetime com timezone), nunca
        ordenação lexicográfica de strings ISO-8601.
        """
        now = now_iso or utc_now_iso()

        if is_revoked:
            return CredentialState.REVOKED

        if credential is not None and credential.expires_at:
            try:
                exp_dt = datetime.fromisoformat(credential.expires_at)
                now_dt = datetime.fromisoformat(now)
                if exp_dt.tzinfo is None or now_dt.tzinfo is None:
                    return CredentialState.EXPIRED
                if exp_dt <= now_dt:
                    return CredentialState.EXPIRED
            except (ValueError, TypeError):
                return CredentialState.EXPIRED

        return CredentialState.ACTIVE

    # --- Autenticação ---

    def authenticate(
        self,
        raw_token: str,
        *,
        purpose: str,
        declared_actor: str | None = None,
        now_iso: str | None = None,
    ) -> AuthContext:
        """Autentica uma credencial opaca e resolve a identidade institucional.

        Fluxo:
        1. Calcula o hash do token bruto.
        2. Consulta a credencial por hash.
        3. Verifica revogação e expiração (estado efetivo).
        4. Valida que a finalidade é permitida pela credencial.
        5. Constrói e retorna AuthContext somente após validação completa.

        Lança CredentialAuthenticationError em qualquer falha, com código
        interno granular mas mensagem pública uniforme.
        """
        now = now_iso or utc_now_iso()
        credential_hash = self.hash_credential(raw_token)

        credential = self.get_credential_by_hash(credential_hash)
        if credential is None:
            raise CredentialAuthenticationError(
                reason_code="credential_not_found",
            )

        is_revoked = self.is_revoked(credential.token_id)
        state = self.effective_credential_state(credential, is_revoked, now_iso=now)

        if state == CredentialState.REVOKED:
            raise CredentialAuthenticationError(
                reason_code="credential_revoked",
            )
        if state == CredentialState.EXPIRED:
            raise CredentialAuthenticationError(
                reason_code="credential_expired",
            )

        # Valida a finalidade contra os propósitos autorizados da credencial.
        if purpose not in credential.allowed_purposes:
            raise CredentialAuthenticationError(
                reason_code="purpose_mismatch",
            )

        return AuthContext(
            client_id_institutional=credential.client_id_institutional,
            authenticated_principal=credential.client_id_institutional,
            auth_mechanism="opaque_credential_sha256",
            token_id=credential.token_id,
            purpose=purpose,
            allowed_projects=list(credential.allowed_projects),
            allowed_tools=list(credential.allowed_tools),
            human_confirmation_evidence=None,
            declared_actor=declared_actor,
            grant_scope=credential.grant_scope,
            mission_id=credential.mission_id,
            envelope_id=credential.envelope_id,
            execution_id=credential.execution_id,
        )

    # --- Rotação atômica ---

    def rotate_credential(
        self,
        *,
        old_token_id: str,
        revoked_by: str,
        rationale: str,
        new_client_id_institutional: str | None = None,
        new_allowed_purposes: list[str] | None = None,
        new_allowed_projects: list[str] | None = None,
        new_allowed_tools: list[str] | None = None,
        new_expires_at: str | None = None,
        revoked_at: str | None = None,
        now_iso: str | None = None,
    ) -> tuple[ClientCredential, ClientCredentialRevocation]:
        """Rotaciona uma credencial de forma atômica.

        Sequência em uma única ``immediate_transaction()``:
        1. Verifica que old_token_id existe.
        2. Verifica que não está revogado.
        3. Verifica que não está expirada.
        4. Gera a nova credencial.
        5. Persiste a nova credencial com replaces_token_id = old_token_id.
        6. Persiste a revogação da antiga com replaced_by_token_id = new_token_id.
        7. Confirma uma única transação.

        Qualquer falha antes do commit desfaz ambas as alterações.

        Retorna (nova_credencial, revogação).
        """
        now = now_iso or utc_now_iso()

        old_credential = self.get_credential_by_token_id(old_token_id)
        if old_credential is None:
            raise CredentialAuthenticationError(
                reason_code="credential_not_found",
                public_message="Credencial não encontrada para rotação.",
            )

        is_revoked = self.is_revoked(old_token_id)
        state = self.effective_credential_state(old_credential, is_revoked, now_iso=now)
        if state == CredentialState.REVOKED:
            raise CredentialAuthenticationError(
                reason_code="credential_revoked",
                public_message="Não é possível rotacionar credencial revogada.",
            )
        if state == CredentialState.EXPIRED:
            raise CredentialAuthenticationError(
                reason_code="credential_expired",
                public_message="Não é possível rotacionar credencial expirada.",
            )

        # Gera o token novo ANTES de iniciar a transação, para que o hash seja
        # conhecido e possa ser persistido atômico com a revogação.
        new_raw_token = self.generate_opaque_token()
        new_credential_hash = self.hash_credential(new_raw_token)
        new_token_id = f"mct_{__import__('uuid').uuid4().hex[:12]}"

        # Determina escopos da nova credencial (herda do antigo se não informados).
        allowed_purposes = (
            new_allowed_purposes if new_allowed_purposes is not None
            else old_credential.allowed_purposes
        )
        allowed_projects = (
            new_allowed_projects if new_allowed_projects is not None
            else old_credential.allowed_projects
        )
        allowed_tools = (
            new_allowed_tools if new_allowed_tools is not None
            else old_credential.allowed_tools
        )
        client_id = (
            new_client_id_institutional if new_client_id_institutional is not None
            else old_credential.client_id_institutional
        )

        with self.db.immediate_transaction() as conn:
            # Persiste a nova credencial.
            conn.execute(
                """
                INSERT INTO mcp_client_credentials (
                    token_id, credential_hash, client_id_institutional,
                    allowed_purposes, allowed_projects, allowed_tools,
                    created_at, expires_at, replaces_token_id
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    new_token_id,
                    new_credential_hash,
                    client_id,
                    json.dumps(sorted(set(allowed_purposes)), ensure_ascii=False,
                               separators=(",", ":")),
                    json.dumps(sorted(set(allowed_projects)), ensure_ascii=False,
                               separators=(",", ":")),
                    json.dumps(sorted(set(allowed_tools)), ensure_ascii=False,
                               separators=(",", ":")),
                    now,
                    new_expires_at,
                    old_token_id,
                ),
            )

            # Persiste a revogação da credencial antiga.
            revocation_id = f"mcr_{__import__('uuid').uuid4().hex[:12]}"
            revoked = revoked_at or now
            conn.execute(
                """
                INSERT INTO mcp_client_credential_revocations (
                    revocation_id, token_id, revoked_by, revoked_at,
                    rationale, replaced_by_token_id
                )
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    revocation_id,
                    old_token_id,
                    revoked_by,
                    revoked,
                    rationale,
                    new_token_id,
                ),
            )

        new_credential = ClientCredential(
            token_id=new_token_id,
            credential_hash=new_credential_hash,
            client_id_institutional=client_id,
            allowed_purposes=sorted(set(allowed_purposes)),
            allowed_projects=sorted(set(allowed_projects)),
            allowed_tools=sorted(set(allowed_tools)),
            created_at=now,
            expires_at=new_expires_at,
            replaces_token_id=old_token_id,
        )

        revocation = ClientCredentialRevocation(
            revocation_id=revocation_id,
            token_id=old_token_id,
            revoked_by=revoked_by,
            revoked_at=revoked,
            rationale=rationale,
            replaced_by_token_id=new_token_id,
        )

        return new_credential, revocation

    # --- Emissão (token original apresentado apenas uma vez) ---

    def issue_credential(
        self,
        *,
        raw_token: str,
        client_id_institutional: str,
        allowed_purposes: list[str],
        allowed_projects: list[str] | None = None,
        allowed_tools: list[str] | None = None,
        expires_at: str | None = None,
        token_id: str | None = None,
        grant_scope: GrantScope | str = GrantScope.LEGACY_PROJECT,
        mission_id: str | None = None,
        envelope_id: str | None = None,
        execution_id: str | None = None,
    ) -> tuple[str, ClientCredential]:
        """Emite uma credencial, retornando o token original e o modelo.

        O token original deve ser apresentado ao solicitante apenas uma vez,
        no momento da emissão. Não é armazenado em nenhum lugar.
        """
        allowed_projects = allowed_projects or []
        allowed_tools = allowed_tools or []
        credential_hash = self.hash_credential(raw_token)
        cred = self.create_credential(
            credential_hash=credential_hash,
            client_id_institutional=client_id_institutional,
            allowed_purposes=allowed_purposes,
            allowed_projects=allowed_projects,
            allowed_tools=allowed_tools,
            expires_at=expires_at,
            token_id=token_id,
            grant_scope=grant_scope,
            mission_id=mission_id,
            envelope_id=envelope_id,
            execution_id=execution_id,
        )
        return raw_token, cred

    # --- Mapeadores de linha ---

    @staticmethod
    def _row_to_credential(row: Any) -> ClientCredential:
        return ClientCredential(
            token_id=row["token_id"],
            credential_hash=row["credential_hash"],
            client_id_institutional=row["client_id_institutional"],
            allowed_purposes=json.loads(row["allowed_purposes"] or "[]"),
            allowed_projects=json.loads(row["allowed_projects"] or "[]"),
            allowed_tools=json.loads(row["allowed_tools"] or "[]"),
            created_at=row["created_at"],
            expires_at=row["expires_at"],
            replaces_token_id=row["replaces_token_id"],
            grant_scope=GrantScope(row["grant_scope"]),
            mission_id=row["mission_id"],
            envelope_id=row["envelope_id"],
            execution_id=row["execution_id"],
        )

    @staticmethod
    def _row_to_revocation(row: Any) -> ClientCredentialRevocation:
        return ClientCredentialRevocation(
            revocation_id=row["revocation_id"],
            token_id=row["token_id"],
            revoked_by=row["revoked_by"],
            revoked_at=row["revoked_at"],
            rationale=row["rationale"],
            replaced_by_token_id=row["replaced_by_token_id"],
        )
