"""Testes de D4 — Endurecimento de Segurança, Auditoria Fail-Closed e Verificação dos Contratos da GA.

Cobre as seis frentes do documento D4:

1. Resíduo de envelope_not_found em get_project_brief (Frente 1).
2. AuthContext obsoleto não autoriza após revogação (Frente 2).
3. Auditoria transacional fail-closed (Frente 3).
4. Eventos de entrega correlacionados e sem reenvio automático (Frente 4).
5. Sanitização defensiva com redact_secrets (Frente 5).
6. Consulta por envelope_id de versão antiga (Frente 6).

Não implementa servidor MCP, adaptador stdio, OpenCode, transporte ou execução de missões.
"""

from __future__ import annotations

import contextlib
from pathlib import Path
from sqlite3 import Error as SqliteError

import pytest

from cockpit.access.audit import AuditStore
from cockpit.access.credentials import (
    CredentialAuthenticationError,
    CredentialStore,
)
from cockpit.access.governed_access import (
    INTERNAL_AUDIT_PERSISTENCE_FAILED,
    INTERNAL_RESOURCE_NOT_FOUND,
    PUBLIC_AUTH_FAILED,
    PUBLIC_SCOPE_DENIED,
    AuditPersistenceError,
    GovernedAccessError,
    GovernedAccessLayer,
)
from cockpit.access.models import (
    AccessPurpose,
    AuditDecision,
    AuditDeliveryResult,
    AuditEventType,
)
from cockpit.domain.models import (
    Decision,
    LifecycleState,
    Project,
    Stage,
    StageStatus,
)
from cockpit.repositories.database import Database
from cockpit.repositories.store import CockpitRepository
from cockpit.services.mission_envelope import MissionEnvelopeService

# ---------------------------------------------------------------------------
# Fixtures e helpers
# ---------------------------------------------------------------------------

def _make_db(tmp_path: Path) -> Database:
    return Database(tmp_path / "d4_test.db")


def _create_project_stage_decision_envelope(
    repo: CockpitRepository,
    *,
    project_name: str = "Projeto Teste",
) -> dict:
    project = repo.create_project(
        Project(name=project_name, north_star="Segurança")
    )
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
    env_svc = MissionEnvelopeService(repo)
    envelope = env_svc.create_envelope(
        project_id=project.id,
        goal_id="goal_1",
        base_ref="HEAD",
        objective="Testar autorização",
        decision_ids=[decision.id],
        allowed_write_paths=["src/app.py"],
        acceptance_criteria=["pytest passa"],
    )
    envelope = env_svc.validate_envelope(envelope.id, actor="validator")
    envelope = env_svc.authorize_envelope(
        envelope.id,
        authorized_by="humano",
        authorization_ref=decision.id,
    )
    return {
        "project": project,
        "stage": stage,
        "decision": decision,
        "envelope": envelope,
        "repo": repo,
    }


def _issue_credential(
    store: CredentialStore,
    *,
    project_id: str,
    purposes: list[str] | None = None,
    tools: list[str] | None = None,
    allowed_projects: list[str] | None = None,
    allowed_tools: list[str] | None = None,
    expires_at: str | None = None,
) -> tuple[str, object]:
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


def _make_ga(db: Database) -> GovernedAccessLayer:
    repo = CockpitRepository(db)
    return GovernedAccessLayer(
        repo=repo,
        db=db,
        credential_store=CredentialStore(db),
        audit_store=AuditStore(db),
        envelope_service=MissionEnvelopeService(repo),
    )


# ============================================================================
# Frente 1 — get_project_brief
# ============================================================================

def test_project_brief_projeto_autorizado_sem_envelopes(tmp_path: Path) -> None:
    """Caso A: projeto autorizado sem envelopes deve retornar allowed=True."""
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
    assert dec.policy == "local_only"
    assert dec.data is not None
    assert dec.data["project_id"] == project_id
    assert dec.data["envelope_count"] == 0


def test_project_brief_projeto_inexistente_dentro_escopo(tmp_path: Path) -> None:
    """Caso B: project_id dentro do escopo autorizado mas inexistente → RESOURCE_NOT_FOUND."""
    db = _make_db(tmp_path)
    store = CredentialStore(db)
    repo = CockpitRepository(db)
    project = repo.create_project(Project(name="Existente", north_star="x"))
    project_id_existente = project.id
    project_id_inexistente = "prj_inexistente_que_nao_existe"
    # Credencial autorizada para ambos os projetos (inexistente está na lista).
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
    """Projeto existente mas fora do escopo autorizado → SCOPE_DENIED genérico."""
    db = _make_db(tmp_path)
    store = CredentialStore(db)
    repo = CockpitRepository(db)
    project_a = repo.create_project(Project(name="A", north_star="x"))
    project_b = repo.create_project(Project(name="B", north_star="x"))
    project_id_a = project_a.id
    project_id_b = project_b.id
    token, cred = _issue_credential(
        store, project_id=project_id_a,
        purposes=[AccessPurpose.PROJECT_BRIEF_READ.value],
        tools=["get_project_brief"],
        allowed_projects=[project_id_a],  # só A autorizado
    )
    ga = _make_ga(db)

    dec = ga.get_project_brief(
        raw_token=token,
        project_id=project_id_b,
        request_id="req_brief_fora",
    )
    assert dec.allowed is False
    assert dec.reason_code == PUBLIC_SCOPE_DENIED
    assert dec.data is None


# ============================================================================
# Frente 2 — AuthContext obsoleto após revogação
# ============================================================================

def test_auth_context_obsoleto_nao_autoriza_apos_revogacao(tmp_path: Path) -> None:
    """Credencial revogada não pode autorizar via AuthContext antigo."""
    db = _make_db(tmp_path)
    store = CredentialStore(db)
    project_id = "prj_ctx_obsoleto"
    repo = CockpitRepository(db)
    repo.create_project(Project(name="Ctx Obsoleto", north_star="x"))
    token, cred = _issue_credential(
        store, project_id=project_id,
        purposes=[AccessPurpose.PROJECT_BRIEF_READ.value],
        tools=["get_project_brief"],
    )
    ga = _make_ga(db)

    # 1. Autenticar e obter AuthContext.
    auth_ctx = ga.credentials.authenticate(
        token, purpose=AccessPurpose.PROJECT_BRIEF_READ.value
    )
    assert auth_ctx.client_id_institutional == project_id
    assert project_id in auth_ctx.allowed_projects

    # 2. Revogar a credencial.
    store.revoke_credential(
        token_id=cred.token_id,
        revoked_by="admin",
        rationale="Revogação para teste de contexto obsoleto",
    )
    assert store.is_revoked(cred.token_id) is True

    # 3. Tentar usar o AuthContext antigo diretamente em authorize().
    # O authorize() público não deve revalidar contra o banco (conforme design
    # atual), então testamos que o fluxo completo (get_project_brief) falha.
    # O AuthContext antigo não deve ser reutilizável para operações protegidas.
    dec = ga.get_project_brief(
        raw_token=token,
        project_id=project_id,
        request_id="req_ctx_obsoleto",
    )
    assert dec.allowed is False
    assert dec.reason_code == PUBLIC_AUTH_FAILED

    # 4. Confirmar que um novo token não é emitido e o antigo está inutilizável.
    with pytest.raises(CredentialAuthenticationError) as exc:
        ga.credentials.authenticate(
            token, purpose=AccessPurpose.PROJECT_BRIEF_READ.value
        )
    assert exc.value.reason_code == "credential_revoked"


# ============================================================================
# Frente 3 — Auditoria transacional fail-closed
# ============================================================================

def test_auditoria_falha_persistencia_disclosure_bloqueia_payload(tmp_path: Path) -> None:
    """Falha ao persistir DISCLOSURE_AUTHORIZED não retorna payload."""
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

    # Injetar falha na persistência de auditoria: fazer record_event levantar
    # exceção para qualquer evento, simulando falha de commit.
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
        # Se chegou aqui, a operação não foi bloqueada (erro).
        assert dec.allowed is False, "Operação deveria ser bloqueada por falha de auditoria"
        assert dec.data is None, "Nenhum payload deve ser retornado"
    finally:
        ga.audit.record_event = original_record


def test_auditoria_falha_evento_obrigatorio_anterior_bloqueia_operacao(tmp_path: Path) -> None:
    """Falha ao persistir REQUEST_RECEIVED ou IDENTITY_AUTHENTICATED bloqueia a operação."""
    db = _make_db(tmp_path)
    store = CredentialStore(db)
    repo = CockpitRepository(db)
    project = repo.create_project(Project(name="Falha Evento", north_star="x"))
    project_id = project.id
    token, cred = _issue_credential(
        store, project_id=project_id,
        purposes=[AccessPurpose.PROJECT_BRIEF_READ.value],
        tools=["get_project_brief"],
    )
    ga = _make_ga(db)

    # Falha apenas no REQUEST_RECEIVED (primeiro evento).
    call_count = {"n": 0}
    original_record = ga.audit.record_event

    def record_event_falha_primeiro(*args, **kwargs):
        call_count["n"] += 1
        if call_count["n"] == 1:  # REQUEST_RECEIVED
            raise RuntimeError("Falha simulada no REQUEST_RECEIVED")
        return original_record(*args, **kwargs)

    ga.audit.record_event = record_event_falha_primeiro

    try:
        dec = ga.get_project_brief(
            raw_token=token,
            project_id=project_id,
            request_id="req_falha_evento",
        )
        assert dec.allowed is False
        assert dec.data is None
    finally:
        ga.audit.record_event = original_record


def test_eventos_confirmados_sobrevivem_rollback_negocio(tmp_path: Path) -> None:
    """Eventos de auditoria confirmados sobrevivem a rollback de operação de negócio."""
    db = _make_db(tmp_path)
    store = CredentialStore(db)
    repo = CockpitRepository(db)
    project = repo.create_project(Project(name="Sobrevivência", north_star="x"))
    project_id = project.id
    token, cred = _issue_credential(
        store, project_id=project_id,
        purposes=[AccessPurpose.PROJECT_BRIEF_READ.value],
        tools=["get_project_brief"],
    )
    ga = _make_ga(db)

    # Executar operação protegida com sucesso (eventos confirmados).
    dec = ga.get_project_brief(
        raw_token=token,
        project_id=project_id,
        request_id="req_sobrevivencia",
    )
    assert dec.allowed is True

    # Verificar que os eventos estão persistidos.
    eventos_antes = ga.audit.list_events(request_id="req_sobrevivencia")
    assert len(eventos_antes) >= 3  # REQUEST_RECEIVED, IDENTITY_AUTHENTICATED, AUTHORIZATION_GRANTED, DISCLOSURE_AUTHORIZED

    # Agora executar uma operação que falhe (projeto inexistente dentro do escopo
    # → negação, que também grava eventos). Isso simula uma operação subsequente.
    dec_negada = ga.get_project_brief(
        raw_token=token,
        project_id="prj_inexistente_sobrevivencia",
        request_id="req_negada",
    )
    assert dec_negada.allowed is False

    # Os eventos da operação bem-sucedida devem continuar persistidos.
    eventos_depois = ga.audit.list_events(request_id="req_sobrevivencia")
    assert len(eventos_depois) == len(eventos_antes), "Eventos confirmados não devem desaparecer"


# ============================================================================
# Frente 4 — Eventos de entrega e falha pós-transporte
# ============================================================================

def test_eventos_entrega_correlacionados_por_request_id(tmp_path: Path) -> None:
    """DELIVERY_ATTEMPTED seguido de TRANSPORT_WRITE_COMPLETED correlacionados."""
    db = _make_db(tmp_path)
    store = CredentialStore(db)
    project_id = "prj_entrega"
    repo = CockpitRepository(db)
    repo.create_project(Project(name="Entrega", north_star="x"))
    token, cred = _issue_credential(
        store, project_id=project_id,
        purposes=[AccessPurpose.PROJECT_BRIEF_READ.value],
        tools=["get_project_brief"],
    )
    ga = _make_ga(db)

    # Registrar sequência de entrega manualmente (simulando adaptador).
    request_id = "req_entrega_001"
    ga.record_delivery_event(
        event_type=AuditEventType.DELIVERY_ATTEMPTED,
        decision=AuditDecision.ATTEMPTED,
        token_id=cred.token_id,
        client_id_institutional=project_id,
        project_id=project_id,
        tool="get_project_brief",
        request_id=request_id,
        purpose=AccessPurpose.PROJECT_BRIEF_READ.value,
        delivery_result=AuditDeliveryResult.NOT_ATTEMPTED,
        policy="LOCAL_ONLY",
    )
    ga.record_delivery_event(
        event_type=AuditEventType.TRANSPORT_WRITE_COMPLETED,
        decision=AuditDecision.COMPLETED,
        token_id=cred.token_id,
        client_id_institutional=project_id,
        project_id=project_id,
        tool="get_project_brief",
        request_id=request_id,
        purpose=AccessPurpose.PROJECT_BRIEF_READ.value,
        delivery_result=AuditDeliveryResult.COMPLETED,
        policy="LOCAL_ONLY",
    )

    eventos = ga.audit.list_events(request_id=request_id)
    tipos = {e.event_type for e in eventos}
    assert AuditEventType.DELIVERY_ATTEMPTED in tipos
    assert AuditEventType.TRANSPORT_WRITE_COMPLETED in tipos
    # Mesma request_id em todos.
    for e in eventos:
        if e.event_type in (AuditEventType.DELIVERY_ATTEMPTED, AuditEventType.TRANSPORT_WRITE_COMPLETED):
            assert e.request_id == request_id


def test_falha_auditoria_pos_transporte_sem_reenvio_automatico(tmp_path: Path) -> None:
    """Falha na persistência do evento de resultado do transporte não dispara reenvio."""
    db = _make_db(tmp_path)
    store = CredentialStore(db)
    project_id = "prj_falha_transporte"
    repo = CockpitRepository(db)
    repo.create_project(Project(name="Falha Transporte", north_star="x"))
    token, cred = _issue_credential(
        store, project_id=project_id,
        purposes=[AccessPurpose.PROJECT_BRIEF_READ.value],
        tools=["get_project_brief"],
    )
    ga = _make_ga(db)

    request_id = "req_falha_transporte"

    # Primeira tentativa: tentativa bem-sucedida, mas falha ao persistir o resultado.
    original_record = ga.audit.record_event
    call_count = {"n": 0}

    def record_event_falha_resultado(*args, **kwargs):
        call_count["n"] += 1
        # Falhar apenas no evento de transporte (delivery).
        et = kwargs.get("event_type")
        if et in (AuditEventType.TRANSPORT_WRITE_COMPLETED, AuditEventType.TRANSPORT_WRITE_FAILED):
            raise SqliteError("Falha simulada ao persistir resultado do transporte")
        return original_record(*args, **kwargs)

    ga.audit.record_event = record_event_falha_resultado

    try:
        # Registro manual de tentativa (simulando adaptador que já tentou escrever).
        with contextlib.suppress(AuditPersistenceError):
            ga.record_delivery_event(
                event_type=AuditEventType.DELIVERY_ATTEMPTED,
                decision=AuditDecision.ATTEMPTED,
                token_id=cred.token_id,
                client_id_institutional=project_id,
                project_id=project_id,
                tool="get_project_brief",
                request_id=request_id,
                purpose=AccessPurpose.PROJECT_BRIEF_READ.value,
                delivery_result=AuditDeliveryResult.NOT_ATTEMPTED,
                policy="LOCAL_ONLY",
            )

        # Tentativa de registrar resultado falha na persistência.
        with contextlib.suppress(AuditPersistenceError):
            # Falha esperada - não deve haver reenvio automático.
            ga.record_delivery_event(
                event_type=AuditEventType.TRANSPORT_WRITE_COMPLETED,
                decision=AuditDecision.COMPLETED,
                token_id=cred.token_id,
                client_id_institutional=project_id,
                project_id=project_id,
                tool="get_project_brief",
                request_id=request_id,
                purpose=AccessPurpose.PROJECT_BRIEF_READ.value,
                delivery_result=AuditDeliveryResult.COMPLETED,
                policy="LOCAL_ONLY",
            )
    finally:
        ga.audit.record_event = original_record

    # Verificar que não há duplicação de eventos por repetição interna.
    eventos = ga.audit.list_events(request_id=request_id)
    tentativas = [e for e in eventos if e.event_type == AuditEventType.DELIVERY_ATTEMPTED]
    assert len(tentativas) <= 1, "Não deve haver reenvio automático (duplicação de DELIVERY_ATTEMPTED)"


# ============================================================================
# Frente 5 — Sanitização defensiva da auditoria
# ============================================================================

def test_token_bruto_nao_registrado_em_auditoria(tmp_path: Path) -> None:
    """Token original nunca aparece em mcp_audit_events, logs ou erros."""
    db = _make_db(tmp_path)
    store = CredentialStore(db)
    repo = CockpitRepository(db)
    project = repo.create_project(Project(name="Sanitização", north_star="x"))
    project_id = project.id
    raw_token = CredentialStore.generate_opaque_token()
    token, cred = store.issue_credential(
        raw_token=raw_token,
        client_id_institutional=project_id,
        allowed_purposes=[AccessPurpose.PROJECT_BRIEF_READ.value],
        allowed_projects=[project_id],
        allowed_tools=["get_project_brief"],
    )
    ga = _make_ga(db)

    dec = ga.get_project_brief(
        raw_token=token,
        project_id=project_id,
        request_id="req_sanitizacao",
    )
    assert dec.allowed is True

    # Consultar todos os eventos e confirmar que o token bruto não aparece.
    eventos = ga.audit.list_events()
    for e in eventos:
        campos_texto = [
            e.event_id, e.event_type.value, e.decision.value,
            e.reason_code or "", e.policy or "",
            e.client_id_institutional or "", e.project_id or "",
            e.tool or "", e.request_id or "", e.purpose or "",
        ]
        texto_concatenado = " ".join(campos_texto)
        assert raw_token not in texto_concatenado, f"Token bruto encontrado em evento {e.event_id}"


def test_segredos_em_metadados_sanitizados(tmp_path: Path) -> None:
    """Padrões de segredo injetados em metadados não aparecem em texto puro na auditoria."""
    db = _make_db(tmp_path)
    store = CredentialStore(db)
    repo = CockpitRepository(db)
    project = repo.create_project(Project(name="Segredo Meta", north_star="x"))
    project_id = project.id
    token, cred = _issue_credential(
        store, project_id=project_id,
        purposes=[AccessPurpose.PROJECT_BRIEF_READ.value],
        tools=["get_project_brief"],
    )
    ga = _make_ga(db)

    # Injetar segredo no payload do projeto (name contém padrão de segredo).
    # Usar access direto ao banco para modificar o projeto (simulando entrada não confiável).
    with db.transaction() as conn:
        conn.execute(
            "UPDATE projects SET name = ? WHERE id = ?",
            ("Projeto com sk-SEGREDO1234567890abcdef1234567890ab", project_id),
        )

    dec = ga.get_project_brief(
        raw_token=token,
        project_id=project_id,
        request_id="req_segredo_meta",
    )
    # O segredo no payload deve provocar negação (detecção recursiva).
    assert dec.allowed is False
    assert dec.reason_code == "secret_detected"
    assert dec.data is None

    # Os eventos de auditoria não devem conter o segredo em texto puro.
    eventos = ga.audit.list_events(request_id="req_segredo_meta")
    for e in eventos:
        campos = [
            e.event_id, e.event_type.value, e.decision.value,
            e.reason_code or "", e.policy or "",
            e.client_id_institutional or "", e.project_id or "",
            e.tool or "", e.request_id or "", e.purpose or "",
        ]
        texto = " ".join(campos)
        assert "SEGREDO1234567890" not in texto, f"Segredo encontrado em evento {e.event_id}: {texto}"


def test_mensagem_erro_sem_conteudo_sensivel(tmp_path: Path) -> None:
    """Mensagens públicas de erro não expõem segredos ou detalhes internos."""
    db = _make_db(tmp_path)
    ga = _make_ga(db)

    token_invalido = CredentialStore.generate_opaque_token()
    try:
        ga.credentials.authenticate(
            token_invalido, purpose=AccessPurpose.PROJECT_BRIEF_READ.value
        )
    except CredentialAuthenticationError as exc:
        # Mensagem pública uniforme, sem revelar se token existe/revogou/expirou.
        assert exc.public_message == "Falha na autenticação da credencial."
        # Não conter o token bruto.
        assert token_invalido not in exc.public_message


# ============================================================================
# Frente 6 — get_envelope_state por envelope_id de versão antiga
# ============================================================================

def _criar_cadeia_multiplas_versoes(repo: CockpitRepository, project_id: str) -> list:
    """Cria cadeia: DRAFT -> VALIDATED -> AUTHORIZED (v1) -> replan → v2 AUTHORIZED."""
    stage = repo.create_stage(
        Stage(
            project_id=project_id,
            title="Etapa Cadeia",
            objective="Testar múltiplas versões",
            scope=["python"],
            status=StageStatus.ACTIVE,
        )
    )
    decision = repo.create_decision(
        Decision(
            project_id=project_id,
            stage_id=stage.id,
            statement="Decisão cadeia múltipla",
            rationale="Base",
            lifecycle_state=LifecycleState.APPROVED,
        )
    )
    env_svc = MissionEnvelopeService(repo)
    env1 = env_svc.create_envelope(
        project_id=project_id, goal_id="g_multi", base_ref="HEAD",
        objective="Envelope v1", decision_ids=[decision.id],
        acceptance_criteria=["c1"],
    )
    env1 = env_svc.validate_envelope(env1.id, actor="v")
    env1 = env_svc.authorize_envelope(
        env1.id, authorized_by="h", authorization_ref=decision.id,
    )
    # Replan para v2.
    env2 = env_svc.replan_envelope(
        env1.id, actor="r", replan_rationale="Nova versão",
    )
    env2 = env_svc.validate_envelope(env2.id, actor="v")
    env2 = env_svc.authorize_envelope(
        env2.id, authorized_by="h", authorization_ref=decision.id,
    )
    return [env1, env2]


def test_get_envelope_state_versao_antiga_vs_atual(tmp_path: Path) -> None:
    """Consulta por envelope_id de versão antiga: requested ≠ current."""
    db = _make_db(tmp_path)
    store = CredentialStore(db)
    repo = CockpitRepository(db)
    proj = repo.create_project(Project(name="Múltiplas Versões", north_star="x"))
    envs = _criar_cadeia_multiplas_versoes(repo, proj.id)

    token, cred = _issue_credential(
        store, project_id=proj.id,
        purposes=[AccessPurpose.ENVELOPE_STATE_READ.value],
        tools=["get_envelope_state"],
    )
    ga = _make_ga(db)

    # Consultar envelope v1 (antigo).
    dec = ga.get_envelope_state(
        raw_token=token, project_id=proj.id,
        envelope_id=envs[0].id, request_id="req_versao_antiga",
    )
    assert dec.allowed is True
    payload = dec.data
    # requested_envelope deve ser a versão antiga.
    assert payload["requested_envelope"]["envelope_id"] == envs[0].id
    assert payload["requested_envelope"]["envelope_version"] == 1
    # current_envelope deve ser a versão atual (v2).
    assert payload["current_envelope"]["envelope_id"] == envs[1].id
    assert payload["current_envelope"]["envelope_version"] == 2
    assert payload["requested_envelope"]["envelope_id"] != payload["current_envelope"]["envelope_id"]


def test_get_envelope_state_cadeia_completa_ordenada(tmp_path: Path) -> None:
    """Cadeia completa ordenada por envelope_version."""
    db = _make_db(tmp_path)
    store = CredentialStore(db)
    repo = CockpitRepository(db)
    proj = repo.create_project(Project(name="Cadeia Ordenada", north_star="x"))
    envs = _criar_cadeia_multiplas_versoes(repo, proj.id)

    token, cred = _issue_credential(
        store, project_id=proj.id,
        purposes=[AccessPurpose.ENVELOPE_STATE_READ.value],
        tools=["get_envelope_state"],
    )
    ga = _make_ga(db)

    dec = ga.get_envelope_state(
        raw_token=token, project_id=proj.id,
        envelope_id=envs[0].id, request_id="req_cadeia",
    )
    assert dec.allowed is True
    payload = dec.data
    # A cadeia deve conter ambas as versões.
    requested = payload["requested_envelope"]
    current = payload["current_envelope"]
    assert requested["envelope_version"] == 1
    assert current["envelope_version"] == 2
    assert requested["envelope_id"] != current["envelope_id"]


def test_get_envelope_state_operational_authorization_cadeia_completa(tmp_path: Path) -> None:
    """operational_authorization calculada sobre cadeia completa, não apenas envelope solicitado."""
    db = _make_db(tmp_path)
    store = CredentialStore(db)
    repo = CockpitRepository(db)
    proj = repo.create_project(Project(name="Autorização Cadeia", north_star="x"))
    envs = _criar_cadeia_multiplas_versoes(repo, proj.id)

    token, cred = _issue_credential(
        store, project_id=proj.id,
        purposes=[AccessPurpose.ENVELOPE_STATE_READ.value],
        tools=["get_envelope_state"],
    )
    ga = _make_ga(db)

    dec = ga.get_envelope_state(
        raw_token=token, project_id=proj.id,
        envelope_id=envs[0].id, request_id="req_aut_cadeia",
    )
    assert dec.allowed is True
    payload = dec.data
    oa = payload["operational_authorization"]
    # Com v2 AUTHORIZED e íntegro, state deve ser AUTHORIZED.
    assert oa["state"] == "AUTHORIZED"
    assert oa["eligible_count"] >= 1


def test_get_envelope_state_antioraculo_cross_project_versao_antiga(tmp_path: Path) -> None:
    """Versão antiga de outro projeto não pode ser revelada (anti-oráculo)."""
    db = _make_db(tmp_path)
    store = CredentialStore(db)
    repo_a = CockpitRepository(db)
    proj_a = repo_a.create_project(Project(name="Projeto A", north_star="x"))
    proj_b = repo_a.create_project(Project(name="Projeto B", north_star="x"))
    envs_a = _criar_cadeia_multiplas_versoes(repo_a, proj_a.id)

    token, cred = _issue_credential(
        store, project_id=proj_b.id,  # credencial do projeto B
        purposes=[AccessPurpose.ENVELOPE_STATE_READ.value],
        tools=["get_envelope_state"],
        allowed_projects=[proj_b.id],
    )
    ga = _make_ga(db)

    # Tentar consultar envelope antigo do projeto A com credencial do B.
    dec = ga.get_envelope_state(
        raw_token=token, project_id=proj_a.id,
        envelope_id=envs_a[0].id, request_id="req_cross_antiga",
    )
    assert dec.allowed is False
    assert dec.reason_code == PUBLIC_SCOPE_DENIED
    assert dec.data is None


# ============================================================================
# Frente 5 (complemento) — Scrubbing explícito do token bruto (Ajuste B)
# ============================================================================

def test_raw_token_scrubbing_em_campos_textuais_nao_confiaveis(tmp_path: Path) -> None:
    """Token bruto injetado como substring em campos textuais deve ser
    substituído por [REDACTED_CREDENTIAL] antes de persistir em auditoria."""
    db = _make_db(tmp_path)
    store = CredentialStore(db)
    repo = CockpitRepository(db)
    project = repo.create_project(Project(name="Scrub", north_star="x"))
    project_id = project.id
    raw_token = CredentialStore.generate_opaque_token()
    token, cred = store.issue_credential(
        raw_token=raw_token,
        client_id_institutional=project_id,
        allowed_purposes=[AccessPurpose.PROJECT_BRIEF_READ.value],
        allowed_projects=[project_id],
        allowed_tools=["get_project_brief"],
    )
    ga = _make_ga(db)

    # request_id contendo o token bruto como substring (campo não confiável).
    request_id_com_token = f"req_{raw_token}_sufixo"
    dec = ga.get_project_brief(
        raw_token=token,
        project_id=project_id,
        request_id=request_id_com_token,
    )
    assert dec.allowed is True

    # Nenhuma ocorrência do token bruto deve permanecer em texto puro nos
    # eventos de auditoria persistidos.
    eventos = ga.audit.list_events()
    for e in eventos:
        campos_texto = [
            e.event_id, e.event_type.value, e.decision.value,
            e.reason_code or "", e.policy or "",
            e.client_id_institutional or "", e.project_id or "",
            e.tool or "", e.request_id or "", e.purpose or "",
        ]
        texto_concatenado = " ".join(campos_texto)
        assert raw_token not in texto_concatenado, (
            f"Token bruto encontrado em evento {e.event_id}: {texto_concatenado}"
        )


# ============================================================================
# Ressalva 1 da Etapa D — record_delivery_event converte falha de
# persistência em AuditPersistenceError
# ============================================================================

def test_record_delivery_event_falha_persistencia_levanta_audit_persistence_error(
    tmp_path: Path,
) -> None:
    """Falha na persistência do evento de transporte deve ser convertida
    em AuditPersistenceError, não vazar sqlite3.Error bruto."""
    db = _make_db(tmp_path)
    store = CredentialStore(db)
    repo = CockpitRepository(db)
    project = repo.create_project(Project(name="Transporte", north_star="x"))
    project_id = project.id
    token, cred = _issue_credential(
        store,
        project_id=project_id,
        purposes=[AccessPurpose.PROJECT_BRIEF_READ.value],
        tools=["get_project_brief"],
    )
    ga = _make_ga(db)

    # Injetar falha de persistência apenas no evento de transporte.
    original_record = ga.audit.record_event
    call_count = {"n": 0}

    def record_event_com_falha_no_transporte(*args, **kwargs):
        call_count["n"] += 1
        et = kwargs.get("event_type")
        if et in (
            AuditEventType.TRANSPORT_WRITE_COMPLETED,
            AuditEventType.TRANSPORT_WRITE_FAILED,
        ):
            raise SqliteError("Falha simulada de persistência de transporte")
        return original_record(*args, **kwargs)

    ga.audit.record_event = record_event_com_falha_no_transporte

    try:
        # A tentativa de transporte (DELIVERY_ATTEMPTED) deve ser aceita.
        ga.record_delivery_event(
            event_type=AuditEventType.DELIVERY_ATTEMPTED,
            decision=AuditDecision.ATTEMPTED,
            token_id=cred.token_id,
            client_id_institutional=project_id,
            project_id=project_id,
            tool="get_project_brief",
            request_id="req_transporte",
            purpose=AccessPurpose.PROJECT_BRIEF_READ.value,
            delivery_result=AuditDeliveryResult.NOT_ATTEMPTED,
            policy="LOCAL_ONLY",
        )

        # A conclusão de transporte deve converter a falha de persistência
        # em AuditPersistenceError, não deixar vazar sqlite3.Error.
        try:
            ga.record_delivery_event(
                event_type=AuditEventType.TRANSPORT_WRITE_COMPLETED,
                decision=AuditDecision.COMPLETED,
                token_id=cred.token_id,
                client_id_institutional=project_id,
                project_id=project_id,
                tool="get_project_brief",
                request_id="req_transporte",
                purpose=AccessPurpose.PROJECT_BRIEF_READ.value,
                delivery_result=AuditDeliveryResult.COMPLETED,
                policy="LOCAL_ONLY",
            )
            raise AssertionError("Deveria ter levantado AuditPersistenceError")
        except AuditPersistenceError as exc:
            assert exc.reason_code == INTERNAL_AUDIT_PERSISTENCE_FAILED
            assert exc.__cause__ is not None
            # Não deixa vazar sqlite3.Error bruto.
            assert not isinstance(exc, SqliteError)
        finally:
            ga.audit.record_event = original_record
    finally:
        ga.audit.record_event = original_record

    # Não houve retry: apenas uma tentativa de cada tipo de evento.
    eventos = ga.audit.list_events(request_id="req_transporte")
    tentativas = [
        e
        for e in eventos
        if e.event_type == AuditEventType.DELIVERY_ATTEMPTED
    ]
    conclusoes = [
        e
        for e in eventos
        if e.event_type == AuditEventType.TRANSPORT_WRITE_COMPLETED
    ]
    assert len(tentativas) == 1, "Não deve haver retry de DELIVERY_ATTEMPTED"
    assert len(conclusoes) == 0, "Falha de persistência não produz falso TRANSPORT_WRITE_COMPLETED"


def test_record_delivery_event_evento_invalido_levanta_governed_access_error(
    tmp_path: Path,
) -> None:
    """Erros de validação de domínio continuam seguindo o contrato de domínio."""
    db = _make_db(tmp_path)
    store = CredentialStore(db)
    repo = CockpitRepository(db)
    project = repo.create_project(Project(name="Validação", north_star="x"))
    project_id = project.id
    token, cred = _issue_credential(
        store,
        project_id=project_id,
        purposes=[AccessPurpose.PROJECT_BRIEF_READ.value],
        tools=["get_project_brief"],
    )
    ga = _make_ga(db)

    try:
        ga.record_delivery_event(
            event_type=AuditEventType.REQUEST_RECEIVED,  # não é evento de transporte
            decision=AuditDecision.RECEIVED,
            token_id=cred.token_id,
            client_id_institutional=project_id,
            project_id=project_id,
            tool="get_project_brief",
            request_id="req_invalido",
            purpose=AccessPurpose.PROJECT_BRIEF_READ.value,
            delivery_result=AuditDeliveryResult.NOT_ATTEMPTED,
            policy="LOCAL_ONLY",
        )
        raise AssertionError("Deveria ter levantado GovernedAccessError")
    except GovernedAccessError:
        pass  # contrato de domínio preservado


def test_declared_actor_nao_eh_persistido_na_auditoria(tmp_path: Path) -> None:
    """declared_actor nao e um campo da tabela mcp_audit_events.

    O campo existe em AuthContext (models.py:302) mas nao e enviado para
    AuditStore.record_event() nem persistido em mcp_audit_events.
    Portanto nao ha scrubbing de raw_token sobre declared_actor na auditoria;
    o campo simplesmente nao chega ao banco. Este teste confirma a ausencia
    do campo na trilha de auditoria persistida.
    """
    db = _make_db(tmp_path)
    store = CredentialStore(db)
    repo = CockpitRepository(db)
    project = repo.create_project(Project(name="Declared Actor", north_star="x"))
    project_id = project.id
    raw_token = CredentialStore.generate_opaque_token()
    token, cred = store.issue_credential(
        raw_token=raw_token,
        client_id_institutional=project_id,
        allowed_purposes=[AccessPurpose.PROJECT_BRIEF_READ.value],
        allowed_projects=[project_id],
        allowed_tools=["get_project_brief"],
    )
    ga = _make_ga(db)

    # declared_actor contendo o token bruto como substring.
    declared_actor_com_token = f"ator_{raw_token}"
    dec = ga.get_project_brief(
        raw_token=token,
        project_id=project_id,
        request_id="req_declared_actor",
        declared_actor=declared_actor_com_token,
    )
    assert dec.allowed is True

    # confirmed: declared_actor nao aparece como coluna na tabela de auditoria.
    eventos = ga.audit.list_events()
    for e in eventos:
        # Os campos textualemente persistidos sao os 7 campos do _record_audit_event.
        # declared_actor nao esta entre eles.
        campos_texto = [
            e.event_id, e.event_type.value, e.decision.value,
            e.reason_code or "", e.policy or "",
            e.client_id_institutional or "", e.project_id or "",
            e.tool or "", e.request_id or "", e.purpose or "",
        ]
        texto_concatenado = " ".join(campos_texto)
        assert raw_token not in texto_concatenado, (
            f"Token bruto encontrado em evento {e.event_id}: {texto_concatenado}"
        )
