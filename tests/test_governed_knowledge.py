"""Testes da Etapa F2: Store read-only e GovernedAccessLayer.get_governed_knowledge.

Cobre os requisitos das seções 7, 8, 9, 10, 11, 12 e 13.4-13.5 do contrato V1.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from cockpit.access.audit import AuditStore
from cockpit.access.credentials import CredentialStore
from cockpit.access.governed_access import (
    INTERNAL_INTEGRITY_INVALID,
    INTERNAL_INVALID_REQUEST,
    INTERNAL_SECRET_DETECTED,
    PUBLIC_AUTH_FAILED,
    PUBLIC_SCOPE_DENIED,
    GovernedAccessLayer,
)
from cockpit.access.models import AccessPurpose, AuditEventType
from cockpit.domain.models import (
    Decision,
    EngineeringMemoryEntry,
    EngineeringMemoryEvent,
    EngineeringMemoryType,
    Evidence,
    EvidenceSourceType,
    LifecycleState,
    MemoryReviewState,
    MemoryValidityStatus,
    Project,
    VerificationState,
)
from cockpit.repositories.database import Database
from cockpit.repositories.store import CockpitRepository
from cockpit.services.egress_governance import EgressMode, EgressPolicy


def _make_ga(
    tmp_path: Path,
    *,
    name: str = "f2_ga.db",
    egress_policy: EgressPolicy | None = None,
) -> tuple[Database, CockpitRepository, CredentialStore, AuditStore, GovernedAccessLayer]:
    db = Database(tmp_path / name)
    repo = CockpitRepository(db)
    creds = CredentialStore(db)
    audit = AuditStore(db)
    ga = GovernedAccessLayer(
        repo=repo,
        db=db,
        credential_store=creds,
        audit_store=audit,
        egress_policy=egress_policy,
    )
    return db, repo, creds, audit, ga


def _issue_gk_token(
    creds: CredentialStore,
    project_id: str,
    *,
    purposes: list[str] | None = None,
    tools: list[str] | None = None,
) -> str:
    raw = CredentialStore.generate_opaque_token()
    token, _ = creds.issue_credential(
        raw_token=raw,
        client_id_institutional=f"client_{project_id}",
        allowed_purposes=purposes or [AccessPurpose.GOVERNED_KNOWLEDGE_READ.value],
        allowed_projects=[project_id],
        allowed_tools=tools or ["get_governed_knowledge"],
    )
    return token


def _create_memory(
    repo: CockpitRepository,
    *,
    project_id: str,
    memory_id: str,
    title: str = "Memoria",
    summary: str = "Resumo tecnico",
    memory_type: EngineeringMemoryType = EngineeringMemoryType.VERIFIED_FACT,
    validity_status: MemoryValidityStatus = MemoryValidityStatus.ACTIVE,
    review_state: MemoryReviewState = MemoryReviewState.APPROVED,
    created_at: str = "2026-01-01T00:00:00+00:00",
    version: int = 1,
    tamper_hash: bool = False,
) -> EngineeringMemoryEntry:
    entry = EngineeringMemoryEntry(
        id=memory_id,
        project_id=project_id,
        memory_type=memory_type,
        title=title,
        summary=summary,
        origin_kind="mission",
        origin_ref="mis_1",
        author="eng",
        validity_status=validity_status,
        review_state=review_state,
        reviewed_by="revisor" if review_state == MemoryReviewState.APPROVED else None,
        reviewed_at="2026-01-02T00:00:00+00:00"
        if review_state == MemoryReviewState.APPROVED
        else None,
        review_rationale="Aprovada" if review_state == MemoryReviewState.APPROVED else None,
        version=version,
        created_at=created_at,
        updated_at=created_at,
    )
    entry = entry.model_copy(
        update={
            "content_hash": (
                "sha256:" + "0" * 64 if tamper_hash else entry.compute_memory_hash()
            )
        }
    )
    event = EngineeringMemoryEvent(
        memory_id=entry.id,
        event_type="created",
        from_validity=None,
        to_validity=validity_status,
        from_review=None,
        to_review=review_state,
        actor="eng",
        rationale="Teste",
    )
    return repo.create_engineering_memory(entry, event)


# ---------------------------------------------------------------------------
# 13.5 — Testes do Store (SQL read-only, filtros, ordenação, limit + 1)
# ---------------------------------------------------------------------------


def test_store_list_governed_decisions_filtra_sql_ordena_e_usa_sentinela(
    tmp_path: Path,
) -> None:
    db = Database(tmp_path / "store_dec.db")
    repo = CockpitRepository(db)
    p1 = repo.create_project(Project(name="P1", north_star="n"))
    p2 = repo.create_project(Project(name="P2", north_star="n"))
    ts = "2026-01-01T00:00:00+00:00"

    # Mesma data para provar desempate determinístico por id ASC.
    repo.create_decision(
        Decision(
            id="dec_b",
            project_id=p1.id,
            statement="B",
            rationale="r",
            lifecycle_state=LifecycleState.APPROVED,
            approved_at=ts,
        )
    )
    repo.create_decision(
        Decision(
            id="dec_a",
            project_id=p1.id,
            statement="A",
            rationale="r",
            lifecycle_state=LifecycleState.APPROVED,
            approved_at=ts,
        )
    )
    repo.create_decision(
        Decision(
            id="dec_c",
            project_id=p1.id,
            statement="C",
            rationale="r",
            lifecycle_state=LifecycleState.APPROVED,
            approved_at=ts,
        )
    )
    # Não elegíveis e outro projeto.
    repo.create_decision(
        Decision(
            id="dec_draft",
            project_id=p1.id,
            statement="Draft",
            rationale="r",
            lifecycle_state=LifecycleState.CAPTURED,
            approved_at=ts,
        )
    )
    repo.create_decision(
        Decision(
            id="dec_revoked",
            project_id=p1.id,
            statement="Revoked",
            rationale="r",
            lifecycle_state=LifecycleState.REVOKED,
            approved_at=ts,
        )
    )
    repo.create_decision(
        Decision(
            id="dec_p2",
            project_id=p2.id,
            statement="Outro",
            rationale="r",
            lifecycle_state=LifecycleState.APPROVED,
            approved_at=ts,
        )
    )

    rows = repo.list_governed_decisions(p1.id, limit=2)
    assert [r.id for r in rows] == ["dec_a", "dec_b", "dec_c"]  # limit + 1 = 3


def test_store_list_governed_memories_filtra_sql_ordena_com_id_asc_e_sentinela(
    tmp_path: Path,
) -> None:
    db = Database(tmp_path / "store_mem.db")
    repo = CockpitRepository(db)
    p1 = repo.create_project(Project(name="P1", north_star="n"))
    p2 = repo.create_project(Project(name="P2", north_star="n"))
    ts = "2026-01-01T00:00:00+00:00"

    _create_memory(repo, project_id=p1.id, memory_id="mem_b", created_at=ts, version=1)
    _create_memory(repo, project_id=p1.id, memory_id="mem_a", created_at=ts, version=1)
    _create_memory(repo, project_id=p1.id, memory_id="mem_c", created_at=ts, version=1)
    _create_memory(
        repo,
        project_id=p1.id,
        memory_id="mem_cand",
        validity_status=MemoryValidityStatus.CANDIDATE,
        review_state=MemoryReviewState.UNREVIEWED,
        created_at=ts,
    )
    _create_memory(repo, project_id=p2.id, memory_id="mem_p2", created_at=ts)

    rows = repo.list_governed_memories(p1.id, limit=2)
    assert [r.id for r in rows] == ["mem_a", "mem_b", "mem_c"]


def test_store_list_governed_evidence_sql_read_only_e_parametrizado(
    tmp_path: Path,
) -> None:
    db = Database(tmp_path / "store_evd.db")
    repo = CockpitRepository(db)
    p1 = repo.create_project(Project(name="P1", north_star="n"))
    ts = "2026-01-01T00:00:00+00:00"

    repo.create_evidence(
        Evidence(
            id="evd_2",
            project_id=p1.id,
            source_type=EvidenceSourceType.LOCAL_FILE,
            locator="src/b.py",
            observed_at=ts,
        )
    )
    repo.create_evidence(
        Evidence(
            id="evd_1",
            project_id=p1.id,
            source_type=EvidenceSourceType.LOCAL_FILE,
            locator="src/a.py",
            observed_at=ts,
        )
    )

    # Parâmetro SQL vinculado: tentativa de SQL injection não retorna registros.
    assert repo.list_governed_evidence("' OR '1'='1", limit=10) == []
    rows = repo.list_governed_evidence(p1.id, limit=1)
    assert [r.id for r in rows] == ["evd_1", "evd_2"]

    # Read-only: nenhuma tabela de domínio alterada.
    with sqlite3.connect(db.db_path) as conn:
        count = conn.execute("SELECT COUNT(*) FROM evidence").fetchone()[0]
    assert count == 2


# ---------------------------------------------------------------------------
# 13.4 — Testes da GA: ordem de validação, anti-oráculo, limites e auditoria
# ---------------------------------------------------------------------------


def test_ga_autenticacao_e_autorizacao_antes_de_validacao_semantica(
    tmp_path: Path,
) -> None:
    _, repo, creds, audit, ga = _make_ga(tmp_path, name="order.db")
    p1 = repo.create_project(Project(name="P1", north_star="n"))
    p2 = repo.create_project(Project(name="P2", north_star="n"))
    token_p1 = _issue_gk_token(creds, p1.id)

    # 1. Credencial inválida + kind/limit inválidos -> authentication_failed (não invalid_request).
    d_auth = ga.get_governed_knowledge(
        raw_token="token-invalido",
        project_id=p1.id,
        kind="relations",
        limit=999,
        request_id="req_auth_first",
    )
    assert d_auth.allowed is False
    assert d_auth.reason_code == PUBLIC_AUTH_FAILED

    # 2. Credencial válida para p1, consultando p2 com kind/limit inválidos -> scope_denied.
    d_scope = ga.get_governed_knowledge(
        raw_token=token_p1,
        project_id=p2.id,
        kind="relations",
        limit=999,
        request_id="req_scope_first",
    )
    assert d_scope.allowed is False
    assert d_scope.reason_code == PUBLIC_SCOPE_DENIED

    # 3. Credencial válida + projeto autorizado + parâmetros inválidos -> invalid_request auditado.
    d_invalid = ga.get_governed_knowledge(
        raw_token=token_p1,
        project_id=p1.id,
        kind="relations",
        limit=10,
        request_id="req_invalid_kind",
    )
    assert d_invalid.allowed is False
    assert d_invalid.reason_code == INTERNAL_INVALID_REQUEST
    events = audit.list_events(request_id="req_invalid_kind")
    assert any(
        e.event_type == AuditEventType.DISCLOSURE_DENIED
        and e.reason_code == INTERNAL_INVALID_REQUEST
        for e in events
    )


@pytest.mark.parametrize("bad_kind", ["relations", "memory_events", "unknown", "", 123])
def test_ga_rejeita_kind_invalido_com_invalid_request(
    tmp_path: Path, bad_kind: Any
) -> None:
    _, repo, creds, _, ga = _make_ga(tmp_path, name="bad_kind.db")
    p1 = repo.create_project(Project(name="P1", north_star="n"))
    token = _issue_gk_token(creds, p1.id)

    dec = ga.get_governed_knowledge(
        raw_token=token,
        project_id=p1.id,
        kind=bad_kind,
        request_id="req_bad_kind",
    )
    assert dec.allowed is False
    assert dec.reason_code == INTERNAL_INVALID_REQUEST
    assert dec.data is None


@pytest.mark.parametrize("bad_limit", [True, False, 0, -1, 101, "10", 1.5])
def test_ga_rejeita_limit_invalido_ou_bool(tmp_path: Path, bad_limit: Any) -> None:
    _, repo, creds, _, ga = _make_ga(tmp_path, name="bad_limit.db")
    p1 = repo.create_project(Project(name="P1", north_star="n"))
    token = _issue_gk_token(creds, p1.id)

    dec = ga.get_governed_knowledge(
        raw_token=token,
        project_id=p1.id,
        kind="decisions",
        limit=bad_limit,
        request_id="req_bad_limit",
    )
    assert dec.allowed is False
    assert dec.reason_code == INTERNAL_INVALID_REQUEST
    assert dec.data is None


def test_ga_limit_default_50_e_truncamento_com_sentinela(tmp_path: Path) -> None:
    _, repo, creds, _, ga = _make_ga(tmp_path, name="limit.db")
    p1 = repo.create_project(Project(name="P1", north_star="n"))
    token = _issue_gk_token(creds, p1.id)

    for i in range(3):
        repo.create_decision(
            Decision(
                id=f"dec_{i:02d}",
                project_id=p1.id,
                statement=f"Dec {i}",
                rationale="Base",
                lifecycle_state=LifecycleState.APPROVED,
            )
        )

    d_default = ga.get_governed_knowledge(
        raw_token=token,
        project_id=p1.id,
        kind="decisions",
        request_id="req_def",
    )
    assert d_default.allowed is True
    assert d_default.data["limit"] == 50
    assert d_default.data["returned_count"] == 3
    assert d_default.data["truncated"] is False

    d_trunc = ga.get_governed_knowledge(
        raw_token=token,
        project_id=p1.id,
        kind="decisions",
        limit=2,
        request_id="req_trunc",
    )
    assert d_trunc.allowed is True
    assert d_trunc.data["limit"] == 2
    assert d_trunc.data["returned_count"] == 2
    assert d_trunc.data["truncated"] is True


# ---------------------------------------------------------------------------
# Contrato epistemológico e proveniência (Decisions, Memories, Evidence)
# ---------------------------------------------------------------------------


def test_ga_decisions_contrato_epistemico_e_proveniencia(tmp_path: Path) -> None:
    _, repo, creds, _, ga = _make_ga(tmp_path, name="ep_dec.db")
    p1 = repo.create_project(Project(name="P1", north_star="n"))
    token = _issue_gk_token(creds, p1.id)

    dec_obj = repo.create_decision(
        Decision(
            id="dec_ep_1",
            project_id=p1.id,
            statement="Usar SQLite WAL",
            rationale="Concorrência",
            author="tiago",
            lifecycle_state=LifecycleState.APPROVED,
            verification_state=VerificationState.SUPPORTED,
            package_id=None,
        )
    )

    res = ga.get_governed_knowledge(
        raw_token=token,
        project_id=p1.id,
        kind="decisions",
        request_id="req_ep_dec",
    )
    assert res.allowed is True
    item = res.data["items"][0]
    assert item["data"]["author"] == "tiago"
    assert item["data"]["package_id"] is None
    assert item["epistemic"] == {
        "integrity": None,
        "verification": "supported",
        "validity": "approved",
        "approval": None,
        "confidence": None,
    }
    assert item["provenance"] == {
        "source_method": "list_governed_decisions",
        "entity_id": dec_obj.id,
    }


def test_ga_memories_epistemologia_nao_promove_hipotese_e_trata_sentinela_invalida(
    tmp_path: Path,
) -> None:
    _, repo, creds, _, ga = _make_ga(tmp_path, name="ep_mem.db")
    p1 = repo.create_project(Project(name="P1", north_star="n"))
    token = _issue_gk_token(creds, p1.id)
    ts = "2026-01-01T00:00:00+00:00"

    # Memória 1: hipótese íntegra (nunca pode virar verified_fact).
    _create_memory(
        repo,
        project_id=p1.id,
        memory_id="mem_1",
        memory_type=EngineeringMemoryType.HYPOTHESIS,
        created_at=ts,
        tamper_hash=False,
    )
    # Memória 2 (sentinela quando limit=1): hash adulterado!
    _create_memory(
        repo,
        project_id=p1.id,
        memory_id="mem_2",
        memory_type=EngineeringMemoryType.VERIFIED_FACT,
        created_at=ts,
        tamper_hash=True,
    )

    # Com limit=1: sentinela tem hash inválido, mas NÃO deve negar e deve retornar truncated=True.
    res_ok = ga.get_governed_knowledge(
        raw_token=token,
        project_id=p1.id,
        kind="memories",
        limit=1,
        request_id="req_mem_sentinel",
    )
    assert res_ok.allowed is True
    assert res_ok.data["returned_count"] == 1
    assert res_ok.data["truncated"] is True
    item = res_ok.data["items"][0]
    assert item["data"]["memory_type"] == "hypothesis"
    assert item["epistemic"] == {
        "integrity": "valid",
        "verification": None,
        "validity": "active",
        "approval": {
            "review_state": "approved",
            "reviewed_by": "revisor",
            "reviewed_at": "2026-01-02T00:00:00+00:00",
        },
        "confidence": None,
    }
    assert item["provenance"] == {
        "source_method": "list_governed_memories",
        "entity_id": "mem_1",
    }

    # Com limit=2: mem_2 entra nos primeiros limit -> nega a consulta inteira com integrity_invalid.
    res_fail = ga.get_governed_knowledge(
        raw_token=token,
        project_id=p1.id,
        kind="memories",
        limit=2,
        request_id="req_mem_invalid",
    )
    assert res_fail.allowed is False
    assert res_fail.reason_code == INTERNAL_INTEGRITY_INVALID
    assert res_fail.data is None


# ---------------------------------------------------------------------------
# Evidence: locator multiplataforma, ausência de source_root, integridade
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("source_type", "raw_locator", "expected_locator"),
    [
        (EvidenceSourceType.LOCAL_FILE, r"C:\Users\thms\segredo.txt", None),
        (EvidenceSourceType.LOCAL_FILE, "/etc/passwd", None),
        (EvidenceSourceType.LOCAL_FILE, r"\\srv\share\segredo.txt", None),
        (EvidenceSourceType.LOCAL_FILE, "a/../b", None),
        (EvidenceSourceType.LOCAL_FILE, "https://example.com/file", None),
        (EvidenceSourceType.LOCAL_FILE, "a\x00b", None),
        (EvidenceSourceType.LOCAL_FILE, r"a\b", None),
        (EvidenceSourceType.LOCAL_FILE, "C:segredo.txt", None),
        (EvidenceSourceType.LOCAL_FILE, "src/cockpit/main.py", "src/cockpit/main.py"),
        (EvidenceSourceType.DOCUMENT, "docs/ADR/ADR-019.md", "docs/ADR/ADR-019.md"),
        (EvidenceSourceType.DOCUMENT, "secrets/private.pem", None),
        (EvidenceSourceType.GIT_COMMIT, "5e54e91cc53518c1d3765d95546d4bff331a1427", "5e54e91cc53518c1d3765d95546d4bff331a1427"),
        (EvidenceSourceType.GIT_COMMIT, "not-a-sha!", None),
        (EvidenceSourceType.URL, "https://example.com/file", None),
        (EvidenceSourceType.TEST_RUN, "pytest-run-1", None),
        (EvidenceSourceType.MANUAL_NOTE, "nota manual", None),
    ],
)
def test_ga_evidence_locator_multiplataforma_e_sem_source_root(
    tmp_path: Path,
    source_type: EvidenceSourceType,
    raw_locator: str,
    expected_locator: str | None,
) -> None:
    policy = EgressPolicy(
        mode=EgressMode.LOCAL_ONLY,
        forbidden_paths=("secrets/",),
    )
    _, repo, creds, _, ga = _make_ga(tmp_path, name="evd_loc.db", egress_policy=policy)
    p1 = repo.create_project(Project(name="P1", north_star="n"))
    token = _issue_gk_token(creds, p1.id)

    repo.create_evidence(
        Evidence(
            id="evd_loc_1",
            project_id=p1.id,
            source_type=source_type,
            locator=raw_locator,
            source_root="/home/thms/workspace-secreto",
            content_hash="sha256:" + "a" * 64 if expected_locator else None,
            verification_method="automated_hash",
            revalidated_by="ci",
            revalidated_at="2026-01-03T00:00:00+00:00",
        )
    )

    res = ga.get_governed_knowledge(
        raw_token=token,
        project_id=p1.id,
        kind="evidence",
        request_id="req_evd_loc",
    )
    assert res.allowed is True
    blob = json.dumps(res.data)
    assert "source_root" not in blob
    assert "workspace-secreto" not in blob

    item = res.data["items"][0]
    assert item["data"]["locator"] == expected_locator
    assert item["epistemic"] == {
        "integrity": "not_verified" if expected_locator else "not_applicable",
        "verification": None,
        "validity": None,
        "approval": None,
        "confidence": None,
    }
    assert item["provenance"] == {
        "source_method": "list_governed_evidence",
        "entity_id": "evd_loc_1",
    }


# ---------------------------------------------------------------------------
# Detecção de segredos fail-closed
# ---------------------------------------------------------------------------


def test_ga_detect_secrets_nega_consulta_inteira_sem_redacao_parcial(
    tmp_path: Path,
) -> None:
    _, repo, creds, audit, ga = _make_ga(tmp_path, name="secrets.db")
    p1 = repo.create_project(Project(name="P1", north_star="n"))
    token = _issue_gk_token(creds, p1.id)

    fake_secret = "sk-proj-abcdefghijklmnopqrstuvwxyz1234567890"
    repo.create_decision(
        Decision(
            id="dec_safe",
            project_id=p1.id,
            statement="Decisão limpa",
            rationale="Sem segredo",
            lifecycle_state=LifecycleState.APPROVED,
        )
    )
    repo.create_decision(
        Decision(
            id="dec_secret",
            project_id=p1.id,
            statement=f"Chave vazada: {fake_secret}",
            rationale="Erro",
            lifecycle_state=LifecycleState.APPROVED,
        )
    )

    res = ga.get_governed_knowledge(
        raw_token=token,
        project_id=p1.id,
        kind="decisions",
        request_id="req_secret",
    )
    assert res.allowed is False
    assert res.reason_code == INTERNAL_SECRET_DETECTED
    assert res.data is None
    assert fake_secret not in json.dumps(res.metadata_minimal)

    events = audit.list_events(request_id="req_secret")
    assert all(fake_secret not in (e.reason_code or "") for e in events)


# ---------------------------------------------------------------------------
# Frentes A-F — Fechamento técnico (Evidence, Memória, Negação, Store)
# ---------------------------------------------------------------------------


def test_ga_evidence_commit_sha_e_revalidacao_e_segredo_em_notes(
    tmp_path: Path,
) -> None:
    _, repo, creds, _, ga = _make_ga(tmp_path, name="evd_frentes.db")
    p1 = repo.create_project(Project(name="P1", north_star="n"))
    token = _issue_gk_token(creds, p1.id)

    repo.create_evidence(
        Evidence(
            id="evd_valid_sha",
            project_id=p1.id,
            source_type=EvidenceSourceType.LOCAL_FILE,
            locator="src/ok.py",
            commit_sha="5e54e91",
            content_hash="sha256:" + "b" * 64,
            previous_content_hash="sha256:" + "c" * 64,
            revalidated_by="ci",
            revalidated_at="2026-01-04T00:00:00+00:00",
        )
    )
    repo.create_evidence(
        Evidence(
            id="evd_bad_sha",
            project_id=p1.id,
            source_type=EvidenceSourceType.LOCAL_FILE,
            locator="src/ok2.py",
            commit_sha="C:\\caminho\\invalido",
            content_hash=None,
        )
    )

    res = ga.get_governed_knowledge(
        raw_token=token,
        project_id=p1.id,
        kind="evidence",
        request_id="req_evd_sha",
    )
    assert res.allowed is True
    by_id = {item["entity_id"]: item for item in res.data["items"]}
    assert by_id["evd_valid_sha"]["data"]["commit_sha"] == "5e54e91"
    assert by_id["evd_valid_sha"]["data"]["revalidated_by"] == "ci"
    assert by_id["evd_valid_sha"]["data"]["previous_content_hash"] == "sha256:" + "c" * 64
    assert by_id["evd_valid_sha"]["epistemic"]["integrity"] == "not_verified"
    assert by_id["evd_valid_sha"]["epistemic"]["verification"] is None
    assert by_id["evd_bad_sha"]["data"]["commit_sha"] is None
    assert by_id["evd_bad_sha"]["epistemic"]["integrity"] == "not_applicable"

    # Segredo inserido em Evidence.notes nega a consulta inteira.
    repo.create_evidence(
        Evidence(
            id="evd_secret_note",
            project_id=p1.id,
            source_type=EvidenceSourceType.LOCAL_FILE,
            locator="src/ok3.py",
            notes="token=sk-proj-abcdefghijklmnopqrstuvwxyz1234567890",
        )
    )
    res_sec = ga.get_governed_knowledge(
        raw_token=token,
        project_id=p1.id,
        kind="evidence",
        request_id="req_evd_sec",
    )
    assert res_sec.allowed is False
    assert res_sec.reason_code == INTERNAL_SECRET_DETECTED
    assert res_sec.data is None


def test_ga_memories_sem_hash_ou_adulterada_apos_persistencia_e_auditoria(
    tmp_path: Path,
) -> None:
    db, repo, creds, audit, ga = _make_ga(tmp_path, name="mem_frentes.db")
    p1 = repo.create_project(Project(name="P1", north_star="n"))
    token = _issue_gk_token(creds, p1.id)

    mem = _create_memory(
        repo,
        project_id=p1.id,
        memory_id="mem_alterada",
        summary="Resumo original",
    )
    # Adulteração direta de conteúdo no SQLite após persistência.
    with sqlite3.connect(db.db_path) as conn:
        conn.execute(
            "UPDATE engineering_memory SET summary = ? WHERE id = ?",
            ("Resumo adulterado", mem.id),
        )
        conn.commit()

    res_alt = ga.get_governed_knowledge(
        raw_token=token,
        project_id=p1.id,
        kind="memories",
        request_id="req_mem_alt",
    )
    assert res_alt.allowed is False
    assert res_alt.reason_code == INTERNAL_INTEGRITY_INVALID
    assert res_alt.data is None

    events = audit.list_events(request_id="req_mem_alt")
    assert any(
        e.event_type == AuditEventType.DISCLOSURE_DENIED
        and e.reason_code == INTERNAL_INTEGRITY_INVALID
        for e in events
    )
    assert not any(e.event_type == AuditEventType.DELIVERY_ATTEMPTED for e in events)

    # Memória com content_hash ausente ("") também falha na verificação de integridade.
    with sqlite3.connect(db.db_path) as conn:
        conn.execute(
            "UPDATE engineering_memory SET summary = ?, content_hash = ? WHERE id = ?",
            ("Resumo original", "", mem.id),
        )
        conn.commit()

    res_empty = ga.get_governed_knowledge(
        raw_token=token,
        project_id=p1.id,
        kind="memories",
        request_id="req_mem_empty_hash",
    )
    assert res_empty.allowed is False
    assert res_empty.reason_code == INTERNAL_INTEGRITY_INVALID
    assert res_empty.data is None


def test_store_isolamento_evidence_entre_projetos_e_elegibilidade_antes_do_limit(
    tmp_path: Path,
) -> None:
    db = Database(tmp_path / "store_iso.db")
    repo = CockpitRepository(db)
    p1 = repo.create_project(Project(name="P1", north_star="n"))
    p2 = repo.create_project(Project(name="P2", north_star="n"))

    repo.create_evidence(
        Evidence(
            id="evd_p1",
            project_id=p1.id,
            source_type=EvidenceSourceType.LOCAL_FILE,
            locator="src/p1.py",
        )
    )
    repo.create_evidence(
        Evidence(
            id="evd_p2",
            project_id=p2.id,
            source_type=EvidenceSourceType.LOCAL_FILE,
            locator="src/p2.py",
        )
    )
    assert [e.id for e in repo.list_governed_evidence(p1.id, limit=10)] == ["evd_p1"]

    # Elegibilidade no SQL antes do LIMIT: 2 captured antes de 1 approved com limit=1.
    repo.create_decision(
        Decision(
            id="dec_cap_1",
            project_id=p1.id,
            statement="Cap 1",
            rationale="r",
            lifecycle_state=LifecycleState.CAPTURED,
            approved_at="2026-01-01T00:00:00+00:00",
        )
    )
    repo.create_decision(
        Decision(
            id="dec_cap_2",
            project_id=p1.id,
            statement="Cap 2",
            rationale="r",
            lifecycle_state=LifecycleState.CAPTURED,
            approved_at="2026-01-02T00:00:00+00:00",
        )
    )
    repo.create_decision(
        Decision(
            id="dec_app_1",
            project_id=p1.id,
            statement="App 1",
            rationale="r",
            lifecycle_state=LifecycleState.APPROVED,
            approved_at="2026-01-03T00:00:00+00:00",
        )
    )
    assert [d.id for d in repo.list_governed_decisions(p1.id, limit=1)] == ["dec_app_1"]
