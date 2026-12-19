"""Testes de D5 — Verificação Integrada, Fechamento e Preparação da Consolidação da Etapa D.

Cobre as frentes de verificação integrada:

- Frente 1: revalidação direta de ga.authorize(stale_auth_ctx, ...) para
  credencial revogada (Caso A), expirada (Caso B) e escopos adulterados em
  memória (Caso C).
- Frente 2: redaction direta de redact_secrets() nos campos que chegam à
  auditoria (mcp_audit_events).
- Frente 3: invariantes de Project Brief (sem resíduo de envelope_not_found,
  projeto sem envelopes permite, projeto inexistente = RESOURCE_NOT_FOUND,
  anti-oráculo preservado).
- Frente 5: contrato de AuditPersistenceError nos métodos públicos.

Não implementa servidor MCP, adaptador stdio, OpenCode, D5 como nova
implementação da GA, nem qualquer etapa além de D.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from cockpit.access.audit import AuditStore
from cockpit.access.credentials import CredentialStore
from cockpit.domain.security import redact_secrets
from cockpit.access.governed_access import (
    GovernedAccessLayer,
    AuditPersistenceError,
    INTERNAL_CREDENTIAL_EXPIRED,
    INTERNAL_CREDENTIAL_NOT_FOUND,
    INTERNAL_CREDENTIAL_REVOKED,
    INTERNAL_PURPOSE_MISMATCH,
    INTERNAL_RESOURCE_NOT_FOUND,
    INTERNAL_SCOPE_DENIED,
    PUBLIC_AUTH_FAILED,
    PUBLIC_SCOPE_DENIED,
)
from cockpit.access.models import (
    AccessPurpose,
    AuditDecision,
    AuditDeliveryResult,
    AuditEventType,
)
from cockpit.domain.models import Project, utc_now_iso
from cockpit.repositories.database import Database
from cockpit.repositories.store import CockpitRepository
from cockpit.services.mission_envelope import MissionEnvelopeService


# ---------------------------------------------------------------------------
# Fixtures e helpers
# ---------------------------------------------------------------------------

def _make_db(tmp_path: Path) -> Database:
    return Database(tmp_path / "d5_test.db")


def _make_ga(db: Database) -> GovernedAccessLayer:
    repo = CockpitRepository(db)
    return GovernedAccessLayer(
        repo=repo,
        db=db,
        credential_store=CredentialStore(db),
        audit_store=AuditStore(db),
        envelope_service=MissionEnvelopeService(repo),
    )


def _issue_credential(
    store: CredentialStore,
    *,
    project_id: str,
    purposes: list[str] | None = None,
    tools: list[str] | None = None,
    allowed_projects: list[str] | None = None,
    allowed_tools: list[str] | None = None,
    expires_at: str | None = None,
):
    raw_token = CredentialStore.generate_opaque_token()
    token, cred = store.issue_credential(
        raw_token=raw_token,
        client_id_institutional=project_id,
        allowed_purposes=purposes or [
            AccessPurpose.PROJECT_BRIEF_READ.value,
            AccessPurpose.ENVELOPE_STATE_READ.value,
        ],
        allowed_projects=(
            allowed_projects if allowed_projects is not None else [project_id]
        ),
        allowed_tools=(
            allowed_tools if allowed_tools is not None
            else (tools if tools is not None
                  else ["get_project_brief", "get_envelope_state"])
        ),
        expires_at=expires_at,
    )
    return token, cred


# ---------------------------------------------------------------------------
# Frente 1 — Testes diretos de authorize() com AuthContext obsoleto
# ---------------------------------------------------------------------------

def test_authorize_revoked_credencial_negada_direto(tmp_path: Path) -> None:
    """Caso A: ga.authorize com AuthContext obtido antes da revogação deve
    negar, revalidando contra o registro persistente."""
    from cockpit.access.credentials import CredentialStore
    db = _make_db(tmp_path)
    store = CredentialStore(db)
    project_id = "prj_rev_direto"
    repo = CockpitRepository(db)
    repo.create_project(Project(name="Rev Direto", north_star="x"))
    token, cred = _issue_credential(store, project_id=project_id)
    ga = _make_ga(db)

    # AuthContext obtido ANTES da revogação.
    auth_ctx = ga.credentials.authenticate(
        token, purpose=AccessPurpose.PROJECT_BRIEF_READ.value
    )
    assert auth_ctx.token_id == cred.token_id

    # Revogar a credencial.
    store.revoke_credential(
        token_id=cred.token_id,
        revoked_by="admin",
        rationale="Revogação para teste direto de authorize",
    )
    assert store.is_revoked(cred.token_id) is True

    # Chamada DIRETA a authorize com AuthContext obsoleto.
    dec = ga.authorize(
        auth_ctx,
        project_id=project_id,
        tool="get_project_brief",
        purpose=AccessPurpose.PROJECT_BRIEF_READ.value,
    )
    assert dec.allowed is False
    assert dec.reason_code == INTERNAL_CREDENTIAL_REVOKED


def test_authorize_expirado_credencial_negada_direto(tmp_path: Path, monkeypatch) -> None:
    """Caso B: ga.authorize com AuthContext de credencial expirada deve
    negar, sem depender de espera real.

    Estratégia: emite credencial sem expiração, obtém AuthContext válido,
    depois faz monkeypatch do relógio para uma data futura, fazendo com que
    effective_credential_state() retorne EXPIRED na revalidação de authorize().
    Não modifica o registro persistido (tabela append-only).
    """
    from cockpit.access.credentials import CredentialStore
    db = _make_db(tmp_path)
    store = CredentialStore(db)
    project_id = "prj_exp_direto"
    repo = CockpitRepository(db)
    repo.create_project(Project(name="Exp Direto", north_star="x"))
    # Expiração daqui a 1 dia (válida no momento da emissão).
    expiracao_futura = (datetime.now(UTC) + timedelta(days=1)).isoformat()
    token, cred = _issue_credential(
        store, project_id=project_id, expires_at=expiracao_futura
    )
    ga = _make_ga(db)

    # AuthContext obtido quando a credencial ainda era válida.
    auth_ctx = ga.credentials.authenticate(
        token, purpose=AccessPurpose.PROJECT_BRIEF_READ.value
    )
    assert auth_ctx.token_id == cred.token_id

    # Simular passagem de tempo além da expiração.
    futuro = (datetime.now(UTC) + timedelta(days=2)).isoformat()
    monkeypatch.setattr(
        "cockpit.access.credentials.utc_now_iso",
        lambda: futuro,
    )

    dec = ga.authorize(
        auth_ctx,
        project_id=project_id,
        tool="get_project_brief",
        purpose=AccessPurpose.PROJECT_BRIEF_READ.value,
    )
    assert dec.allowed is False
    assert dec.reason_code == INTERNAL_CREDENTIAL_EXPIRED


def test_authorize_escopos_adulterados_em_memoria_negados(tmp_path: Path) -> None:
    """Caso C: AuthContext com allowed_projects adulterado para incluir
    projeto não autorizado na credencial persistida deve ser negado."""
    from cockpit.access.credentials import CredentialStore
    db = _make_db(tmp_path)
    store = CredentialStore(db)
    project_id_a = "prj_a_direto"
    project_id_b = "prj_b_direto"
    repo = CockpitRepository(db)
    repo.create_project(Project(name="Projeto A", north_star="x"))
    repo.create_project(Project(name="Projeto B", north_star="x"))
    token, cred = _issue_credential(
        store, project_id=project_id_a,
        allowed_projects=[project_id_a],  # só A na credencial persistida
    )
    ga = _make_ga(db)

    auth_ctx = ga.credentials.authenticate(
        token, purpose=AccessPurpose.PROJECT_BRIEF_READ.value
    )
    assert project_id_a in auth_ctx.allowed_projects
    assert project_id_b not in auth_ctx.allowed_projects

    # Adulterar o AuthContext em memória para adicionar projeto B.
    auth_ctx_adulterado = auth_ctx.model_copy(
        update={"allowed_projects": [project_id_a, project_id_b]}
    )

    # Chamada DIRETA a authorize com AuthContext adulterado.
    dec = ga.authorize(
        auth_ctx_adulterado,
        project_id=project_id_b,
        tool="get_project_brief",
        purpose=AccessPurpose.PROJECT_BRIEF_READ.value,
    )
    assert dec.allowed is False
    assert dec.reason_code == INTERNAL_SCOPE_DENIED


def test_authorize_credencial_inexistente_negada_direto(tmp_path: Path) -> None:
    """AuthContext com token_id inexistente no registro persistido resulta
    em negação fail-closed."""
    from cockpit.access.credentials import CredentialStore
    db = _make_db(tmp_path)
    store = CredentialStore(db)
    project_id = "prj_inex_direto"
    repo = CockpitRepository(db)
    repo.create_project(Project(name="Inex Direto", north_star="x"))
    ga = _make_ga(db)

    # Construir um AuthContext com token_id que não existe no banco.
    from cockpit.access.models import AuthContext
    auth_ctx_fake = AuthContext(
        client_id_institutional=project_id,
        authenticated_principal=project_id,
        auth_mechanism="opaque_credential_sha256",
        token_id="mct_nao_existe",
        purpose=AccessPurpose.PROJECT_BRIEF_READ.value,
        allowed_projects=[project_id],
        allowed_tools=["get_project_brief"],
    )

    dec = ga.authorize(
        auth_ctx_fake,
        project_id=project_id,
        tool="get_project_brief",
        purpose=AccessPurpose.PROJECT_BRIEF_READ.value,
    )
    assert dec.allowed is False
    assert dec.reason_code == INTERNAL_CREDENTIAL_NOT_FOUND


# ---------------------------------------------------------------------------
# Frente 2 — redact_secrets() diretamente na fronteira de auditoria
# ---------------------------------------------------------------------------

def test_redact_secrets_sanitiza_campo_texto_na_auditoria(tmp_path: Path) -> None:
    """redact_secrets() deve sanitizar um padrão de segredo injetado em um
    campo textual que chega à auditoria (mcp_audit_events)."""
    from cockpit.domain.security import redact_secrets
    db = _make_db(tmp_path)
    store = CredentialStore(db)
    repo = CockpitRepository(db)
    project = repo.create_project(Project(name="Redact", north_star="x"))
    project_id = project.id
    token, cred = _issue_credential(
        store, project_id=project_id,
        tools=["get_project_brief"],
    )
    ga = _make_ga(db)

    # Padrão reconhecido pela implementação real de redact_secrets().
    # openai_api_key: \bsk-[A-Za-z0-9_-]{20,}\b  (requer boundary de palavra).
    segredo = "sk-SEGREDO1234567890abcdef1234567890ab"

    # Injetar o segredo como valor completo de request_id (campo textual
    # da auditoria). Como valor completo, o boundary de palavra é respeitado
    # e redact_secrets() consegue detectar o padrão.
    request_id_com_segredo = segredo
    dec = ga.get_project_brief(
        raw_token=token,
        project_id=project_id,
        request_id=request_id_com_segredo,
    )
    assert dec.allowed is True

    # Confirmar que redact_secrets() realmente substitui o padrão.
    assert "[REDACTED:" in redact_secrets(segredo)
    assert segredo not in redact_secrets(segredo)

    # Consultar eventos de auditoria e confirmar que o segredo original não
    # aparece em texto puro em nenhum campo textual persistido.
    eventos = ga.audit.list_events()
    for e in eventos:
        campos_texto = [
            e.event_id, e.event_type.value, e.decision.value,
            e.reason_code or "", e.policy or "",
            e.client_id_institutional or "", e.project_id or "",
            e.tool or "", e.request_id or "", e.purpose or "",
        ]
        texto_concatenado = " ".join(campos_texto)
        assert segredo not in texto_concatenado, (
            f"Segredo bruto encontrado em evento {e.event_id}: {texto_concatenado}"
        )


# ---------------------------------------------------------------------------
# Frente 3 — Invariantes de Project Brief
# ---------------------------------------------------------------------------

def test_project_brief_sem_residuo_envelope_not_found(tmp_path: Path) -> None:
    """_read_project_brief não deve conter resíduo de envelope_not_found.
    Projeto autorizado sem envelopes deve retornar allowed=True."""
    db = _make_db(tmp_path)
    store = CredentialStore(db)
    repo = CockpitRepository(db)
    project = repo.create_project(Project(name="Sem Envelopes", north_star="x"))
    project_id = project.id
    token, cred = _issue_credential(
        store, project_id=project_id,
        purposes=[AccessPurpose.PROJECT_BRIEF_READ.value],
        tools=["get_project_brief"],
    )
    ga = _make_ga(db)

    dec = ga.get_project_brief(
        raw_token=token,
        project_id=project_id,
        request_id="req_brief_sem_env",
    )
    assert dec.allowed is True
    assert dec.data is not None
    assert dec.data["project_id"] == project_id
    assert dec.data["envelope_count"] == 0


def test_project_brief_projeto_inexistente_dentro_escopo(tmp_path: Path) -> None:
    """Projeto inexistente dentro do escopo autorizado deve retornar
    RESOURCE_NOT_FOUND, não SCOPE_DENIED (dentro do escopo)."""
    db = _make_db(tmp_path)
    store = CredentialStore(db)
    repo = CockpitRepository(db)
    project = repo.create_project(Project(name="Existente", north_star="x"))
    project_id_existente = project.id
    project_id_inexistente = "prj_inexistente_que_nao_existe"
    token, cred = _issue_credential(
        store, project_id=project_id_existente,
        purposes=[AccessPurpose.PROJECT_BRIEF_READ.value],
        tools=["get_project_brief"],
        allowed_projects=[project_id_existente, project_id_inexistente],
    )
    ga = _make_ga(db)

    dec = ga.get_project_brief(
        raw_token=token,
        project_id=project_id_inexistente,
        request_id="req_brief_inex",
    )
    assert dec.allowed is False
    assert dec.reason_code == INTERNAL_RESOURCE_NOT_FOUND
    assert dec.data is None


def test_project_brief_projeto_fora_escopo_antioraculo(tmp_path: Path) -> None:
    """Projeto existente fora do escopo autorizado deve retornar
    PUBLIC_SCOPE_DENIED (anti-oráculo), sem revelar existência."""
    db = _make_db(tmp_path)
    store = CredentialStore(db)
    repo = CockpitRepository(db)
    project_a = repo.create_project(Project(name="A", north_star="x"))
    project_b = repo.create_project(Project(name="B", north_star="x"))
    token, cred = _issue_credential(
        store, project_id=project_a.id,
        purposes=[AccessPurpose.PROJECT_BRIEF_READ.value],
        tools=["get_project_brief"],
        allowed_projects=[project_a.id],
    )
    ga = _make_ga(db)

    dec = ga.get_project_brief(
        raw_token=token,
        project_id=project_b.id,
        request_id="req_brief_fora",
    )
    assert dec.allowed is False
    assert dec.reason_code == PUBLIC_SCOPE_DENIED
    assert dec.data is None


# ---------------------------------------------------------------------------
# Frente 5 — Contrato de AuditPersistenceError
# ---------------------------------------------------------------------------

def test_audit_persistence_failed_sem_payload(tmp_path: Path) -> None:
    """Falha de persistência de DISCLOSURE_AUTHORIZED não deve retornar
    payload protegido."""
    db = _make_db(tmp_path)
    store = CredentialStore(db)
    repo = CockpitRepository(db)
    project = repo.create_project(Project(name="Falha Auditoria", north_star="x"))
    project_id = project.id
    token, cred = _issue_credential(
        store, project_id=project_id,
        purposes=[AccessPurpose.PROJECT_BRIEF_READ.value],
        tools=["get_project_brief"],
    )
    ga = _make_ga(db)

    original_record = ga.audit.record_event

    def record_event_com_falha(*args, **kwargs):
        raise RuntimeError("Falha simulada de persistência de auditoria")

    ga.audit.record_event = record_event_com_falha

    try:
        dec = ga.get_project_brief(
            raw_token=token,
            project_id=project_id,
            request_id="req_falha_auditoria",
        )
        assert dec.allowed is False
        assert dec.data is None
        assert dec.reason_code == "audit_persistence_failed"
    finally:
        ga.audit.record_event = original_record


def test_audit_persistence_contrato_publico_equivalente(tmp_path: Path) -> None:
    """O contrato público de AuditPersistenceError deve ser consistente:
    allowed=False, data=None, sem exceção inesperada vazando para o chamador."""
    db = _make_db(tmp_path)
    store = CredentialStore(db)
    repo = CockpitRepository(db)
    project = repo.create_project(Project(name="Contrato", north_star="x"))
    project_id = project.id
    token, cred = _issue_credential(
        store, project_id=project_id,
        purposes=[AccessPurpose.PROJECT_BRIEF_READ.value],
        tools=["get_envelope_state"],
    )
    ga = _make_ga(db)

    original_record = ga.audit.record_event

    def record_event_com_falha(*args, **kwargs):
        raise RuntimeError("Falha simulada")

    ga.audit.record_event = record_event_com_falha

    try:
        dec = ga.get_envelope_state(
            raw_token=token,
            project_id=project_id,
            request_id="req_contrato",
        )
        assert dec.allowed is False
        assert dec.data is None
        assert dec.reason_code == "audit_persistence_failed"
    finally:
        ga.audit.record_event = original_record


# ---------------------------------------------------------------------------
# Frente 4 (inspeção) — raw_token não armazenado em estado mutável da instância
# ---------------------------------------------------------------------------

def test_raw_token_nao_persistido_em_instancia_ga(tmp_path: Path) -> None:
    """raw_token deve ser transmitido somente por argumentos locais e closures,
    não armazenado em atributo de instância da GA."""
    db = _make_db(tmp_path)
    store = CredentialStore(db)
    repo = CockpitRepository(db)
    project = repo.create_project(Project(name="Instancia", north_star="x"))
    project_id = project.id
    token, cred = _issue_credential(
        store, project_id=project_id,
        tools=["get_project_brief"],
    )
    ga = _make_ga(db)

    # Antes de qualquer operação, não deve haver atributo de raw_token.
    assert not hasattr(ga, "_raw_token"), "GA não deve reter raw_token em atributo de instância"

    dec = ga.get_project_brief(
        raw_token=token,
        project_id=project_id,
        request_id="req_instancia",
    )
    assert dec.allowed is True

    # Após a operação, o atributo não deve ter sido criado.
    assert not hasattr(ga, "_raw_token"), "GA não deve reter raw_token após operação"
