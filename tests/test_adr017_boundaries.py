"""Testes TDD (ADR-017) para fronteiras de revalidação, concorrência, evidências sem hash e sucessão entre etapas."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from cockpit.api.app import create_app
from cockpit.domain.enums import (
    BlockingCode,
    CandidateStatus,
    ContextItemType,
    EvidenceRelationType,
    EvidenceSourceType,
    LifecycleState,
    RouteType,
    SelectionDecision,
    ServiceStatus,
)
from cockpit.domain.models import (
    ContextItem,
    ContextItemEvidence,
    Evidence,
    Project,
    Stage,
)
from cockpit.domain.security import compute_file_sha256
from cockpit.repositories.database import Database
from cockpit.repositories.store import CockpitRepository
from cockpit.services.compiler import ContextCompiler
from cockpit.services.governance import GovernanceService
from session_test_helpers import authenticate_client_via_bootstrap


def _make_env(tmp_path: Path):
    db_path = tmp_path / "cockpit.db"
    db = Database(db_path)
    store = CockpitRepository(db)
    compiler = ContextCompiler(store)
    gov = GovernanceService(store, compiler)
    project = store.create_project(Project(name="Demo ADR-017", north_star="Validar fronteiras"))
    stg1 = store.create_stage(
        Stage(
            project_id=project.id,
            title="Etapa 1",
            objective="Escopo backend",
            scope=["python", "backend"],
        )
    )
    stg2 = store.create_stage(
        Stage(
            project_id=project.id,
            title="Etapa 2",
            objective="Escopo frontend",
            scope=["frontend", "testing"],
        )
    )
    return db_path, db, store, compiler, gov, project, stg1, stg2


# =============================================================================
# Ponto 1 — Seletor ausente ou ambíguo (manifest_scanner_v1)
# =============================================================================


def test_p1_manifest_evidence_with_unresolvable_selector_returns_conflict(tmp_path: Path) -> None:
    """Evidência manifest_scanner_v1 sem selector e com título editado não pode cair no fallback integral."""
    _, db, store, _, gov, project, stg1, _ = _make_env(tmp_path)
    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    pkg_json = repo_root / "package.json"
    pkg_json.write_text(
        '{"name": "demo", "scripts": {"test": "vitest run", "build": "vite build"}}\n',
        encoding="utf-8",
    )

    gov.set_project_source_root(project.id, str(repo_root))
    gov.scan_project_manifests(project.id, repo_root)
    cands = store.list_discovered_candidates(project.id)
    scripts_cand = next(c for c in cands if "scripts" in c.payload)

    # Usuário promove editando o título (não começa mais com "Comandos de teste e build")
    prom = gov.promote_candidate(
        scripts_cand.id,
        stage_id=stg1.id,
        title="Sempre validar com vitest run e vite build",
    )
    assert prom.status == ServiceStatus.OK and prom.data is not None
    item = prom.data

    # Simula evidência legada sem selector/excerpt_hash (ex.: rescan antes da Migration 008)
    evs = store.list_evidence_for_context_item(item.id)
    assert len(evs) == 1
    orig_hash = evs[0].content_hash
    with db.transaction() as conn:
        conn.execute(
            "UPDATE evidence SET selector = NULL, excerpt_hash = NULL WHERE id = ?",
            (evs[0].id,),
        )

    # Altera o script no arquivo-fonte
    pkg_json.write_text(
        '{"name": "demo", "scripts": {"test": "jest", "build": "vite build"}}\n',
        encoding="utf-8",
    )
    ver = gov.verify_local_sources(project.id)
    assert ver.status == ServiceStatus.STALE_SOURCE
    assert item.id in (ver.data or [])

    # "Continua válido" DEVE recusar com CONFLICT (selector_unresolvable) em vez de aprovar por hash integral
    reval = gov.confirm_item_evidence_revalidation(item.id, actor="human")
    assert reval.status == ServiceStatus.CONFLICT
    assert reval.details.get("reason") == "selector_unresolvable"

    # Item continua em review_required e content_hash não foi sobrescrito
    refreshed_item = store.get_context_item(item.id)
    assert refreshed_item is not None
    assert refreshed_item.lifecycle_state == LifecycleState.REVIEW_REQUIRED
    refreshed_evs = store.list_evidence_for_context_item(item.id)
    assert refreshed_evs[0].content_hash == orig_hash


def test_p1_manifest_evidence_without_excerpt_marker_in_notes_returns_conflict(
    tmp_path: Path,
) -> None:
    """Evidência manifest_scanner_v1 sem selector e sem marcador de trecho em notes deve retornar CONFLICT."""
    _, _, store, _, gov, project, stg1, _ = _make_env(tmp_path)
    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    pyproject = repo_root / "pyproject.toml"
    pyproject.write_text('[project]\nname = "demo"\nrequires-python = ">=3.11"\n', encoding="utf-8")

    item = store.create_context_item(
        ContextItem(
            project_id=project.id,
            stage_id=stg1.id,
            item_type=ContextItemType.CONSTRAINT,
            title="Restrição customizada",
            payload={"requires_python": ">=3.11"},
            lifecycle_state=LifecycleState.REVIEW_REQUIRED,
            mandatory=True,
        )
    )
    ev = store.create_evidence(
        Evidence(
            project_id=project.id,
            source_type=EvidenceSourceType.LOCAL_FILE,
            locator="pyproject.toml",
            source_root=str(repo_root),
            content_hash=compute_file_sha256(str(pyproject)),
            verification_method="manifest_scanner_v1",
            notes="Nota livre sem marcador de trecho",
            selector=None,
            excerpt_hash=None,
        )
    )
    store.link_evidence(
        ContextItemEvidence(
            evidence_id=ev.id,
            context_item_id=item.id,
            relation_type=EvidenceRelationType.SUPPORTS,
        )
    )

    reval = gov.confirm_item_evidence_revalidation(item.id, actor="human")
    assert reval.status == ServiceStatus.CONFLICT
    assert reval.details.get("reason") == "selector_unresolvable"


# =============================================================================
# Ponto 2 — Concorrência (TOCTOU) e transição de estado na revalidação
# =============================================================================


def test_p2_revalidation_rejects_captured_and_in_review_items(tmp_path: Path) -> None:
    """confirm_item_evidence_revalidation() não pode promover itens em captured ou in_review para approved."""
    _, _, store, _, gov, project, stg1, _ = _make_env(tmp_path)
    doc = tmp_path / "spec.md"
    doc.write_text("# Spec\n", encoding="utf-8")
    doc_hash = compute_file_sha256(str(doc))

    for initial_state in (LifecycleState.CAPTURED, LifecycleState.IN_REVIEW):
        item = store.create_context_item(
            ContextItem(
                project_id=project.id,
                stage_id=stg1.id,
                item_type=ContextItemType.HARD_FACT,
                title=f"Item {initial_state.value}",
                payload={"ok": True},
                lifecycle_state=initial_state,
            )
        )
        ev = store.create_evidence(
            Evidence(
                project_id=project.id,
                source_type=EvidenceSourceType.LOCAL_FILE,
                locator=str(doc),
                content_hash=doc_hash,
                verification_method="manual",
            )
        )
        store.link_evidence(
            ContextItemEvidence(
                evidence_id=ev.id,
                context_item_id=item.id,
                relation_type=EvidenceRelationType.SUPPORTS,
            )
        )

        res = gov.confirm_item_evidence_revalidation(item.id, actor="human")
        assert res.status == ServiceStatus.CONFLICT
        persisted = store.get_context_item(item.id)
        assert persisted is not None
        assert persisted.lifecycle_state == initial_state


def test_p2_revalidation_aborts_on_concurrent_item_state_change(tmp_path: Path) -> None:
    """Se o item mudar para revoked entre a leitura e a transação, a revalidação deve falhar com rollback."""
    _, _, store, _, gov, project, stg1, _ = _make_env(tmp_path)
    doc = tmp_path / "doc.txt"
    doc.write_text("v1\n", encoding="utf-8")
    old_hash = compute_file_sha256(str(doc))

    item = store.create_context_item(
        ContextItem(
            project_id=project.id,
            stage_id=stg1.id,
            item_type=ContextItemType.HARD_FACT,
            title="Fato manual",
            payload={"v": 1},
            lifecycle_state=LifecycleState.REVIEW_REQUIRED,
        )
    )
    ev = store.create_evidence(
        Evidence(
            project_id=project.id,
            source_type=EvidenceSourceType.LOCAL_FILE,
            locator=str(doc),
            content_hash=old_hash,
            verification_method="manual",
        )
    )
    store.link_evidence(
        ContextItemEvidence(
            evidence_id=ev.id,
            context_item_id=item.id,
            relation_type=EvidenceRelationType.SUPPORTS,
        )
    )
    doc.write_text("v2\n", encoding="utf-8")

    # Simula operação concorrente revogando o item logo antes da transação de gravação
    real_atomic = store.revalidate_item_evidence_atomic

    def _raced_atomic(*args, **kwargs):
        store.update_context_item_state(item.id, lifecycle_state=LifecycleState.REVOKED)
        return real_atomic(*args, **kwargs)

    store.revalidate_item_evidence_atomic = _raced_atomic  # type: ignore[method-assign]

    res = gov.confirm_item_evidence_revalidation(item.id, actor="human")
    assert res.status == ServiceStatus.CONFLICT
    assert res.details.get("reason") == "concurrent_modification"

    # Item permanece REVOKED e evidência sofreu rollback (mantém old_hash e revalidated_at=None)
    persisted_item = store.get_context_item(item.id)
    assert persisted_item is not None
    assert persisted_item.lifecycle_state == LifecycleState.REVOKED
    persisted_ev = store.list_evidence_for_context_item(item.id)[0]
    assert persisted_ev.content_hash == old_hash
    assert persisted_ev.revalidated_at is None


def test_p2_revalidation_aborts_on_concurrent_evidence_hash_change(tmp_path: Path) -> None:
    """Se content_hash da evidência mudar concorrentemente antes da gravação, a transação deve abortar."""
    _, db, store, _, gov, project, stg1, _ = _make_env(tmp_path)
    doc = tmp_path / "doc.txt"
    doc.write_text("v1\n", encoding="utf-8")
    old_hash = compute_file_sha256(str(doc))

    item = store.create_context_item(
        ContextItem(
            project_id=project.id,
            stage_id=stg1.id,
            item_type=ContextItemType.HARD_FACT,
            title="Fato concorrente",
            payload={"v": 1},
            lifecycle_state=LifecycleState.REVIEW_REQUIRED,
        )
    )
    ev = store.create_evidence(
        Evidence(
            project_id=project.id,
            source_type=EvidenceSourceType.LOCAL_FILE,
            locator=str(doc),
            content_hash=old_hash,
            verification_method="manual",
        )
    )
    store.link_evidence(
        ContextItemEvidence(
            evidence_id=ev.id,
            context_item_id=item.id,
            relation_type=EvidenceRelationType.SUPPORTS,
        )
    )
    doc.write_text("v2\n", encoding="utf-8")

    real_atomic = store.revalidate_item_evidence_atomic

    def _raced_ev_update(*args, **kwargs):
        with db.transaction() as conn:
            conn.execute(
                "UPDATE evidence SET content_hash = ? WHERE id = ?",
                ("sha256:concurrent_external_write", ev.id),
            )
        return real_atomic(*args, **kwargs)

    store.revalidate_item_evidence_atomic = _raced_ev_update  # type: ignore[method-assign]

    res = gov.confirm_item_evidence_revalidation(item.id, actor="human")
    assert res.status == ServiceStatus.CONFLICT
    assert res.details.get("reason") == "concurrent_modification"

    persisted_item = store.get_context_item(item.id)
    assert persisted_item is not None
    assert persisted_item.lifecycle_state == LifecycleState.REVIEW_REQUIRED
    persisted_ev = store.list_evidence_for_context_item(item.id)[0]
    assert persisted_ev.content_hash == "sha256:concurrent_external_write"


# =============================================================================
# Ponto 3 — Evidências locais sem content_hash em verify_local_sources()
# =============================================================================


def test_p3_verify_local_sources_classifies_unhashed_and_warns_clearly(tmp_path: Path) -> None:
    """verify_local_sources() mantém OK quando só falta hash, mas classifica details e avisa na mensagem."""
    _, _, store, _, gov, project, stg1, _ = _make_env(tmp_path)
    ok_file = tmp_path / "ok.txt"
    ok_file.write_text("integro\n", encoding="utf-8")
    no_hash_file = tmp_path / "no_hash.txt"
    no_hash_file.write_text("sem hash\n", encoding="utf-8")

    ev_ok = store.create_evidence(
        Evidence(
            project_id=project.id,
            source_type=EvidenceSourceType.LOCAL_FILE,
            locator=str(ok_file),
            content_hash=compute_file_sha256(str(ok_file)),
        )
    )
    ev_unhashed = store.create_evidence(
        Evidence(
            project_id=project.id,
            source_type=EvidenceSourceType.LOCAL_FILE,
            locator=str(no_hash_file),
            content_hash=None,
        )
    )
    store.create_evidence(
        Evidence(
            project_id=project.id,
            source_type=EvidenceSourceType.GIT_COMMIT,
            locator="abc1234",
            content_hash=None,
        )
    )

    res = gov.verify_local_sources(project.id)
    assert res.status == ServiceStatus.OK
    assert res.data == []
    assert res.details["verified_evidence_ids"] == [ev_ok.id]
    assert res.details["stale_evidence_ids"] == []
    assert res.details["unverifiable_evidence_ids"] == []
    assert res.details["unhashed_evidence_ids"] == [ev_unhashed.id]
    assert res.details["non_local_count"] == 1
    assert "sem hash" in res.message.lower()
    assert res.message != "Todas as fontes locais verificadas estão íntegras."

    # Agora testa também stale + unverifiable no mesmo projeto
    item_stale = store.create_context_item(
        ContextItem(
            project_id=project.id,
            stage_id=stg1.id,
            item_type=ContextItemType.HARD_FACT,
            title="Item ligado a arquivo que vai sumir",
            payload={"k": "v"},
            lifecycle_state=LifecycleState.APPROVED,
        )
    )
    ev_missing = store.create_evidence(
        Evidence(
            project_id=project.id,
            source_type=EvidenceSourceType.LOCAL_FILE,
            locator=str(tmp_path / "nao_existe.txt"),
            content_hash="sha256:0000",
        )
    )
    store.link_evidence(
        ContextItemEvidence(
            evidence_id=ev_missing.id,
            context_item_id=item_stale.id,
            relation_type=EvidenceRelationType.SUPPORTS,
        )
    )
    ok_file.write_text("alterado\n", encoding="utf-8")

    res2 = gov.verify_local_sources(project.id)
    assert res2.status == ServiceStatus.STALE_SOURCE
    assert res2.details["verified_evidence_ids"] == []
    assert res2.details["stale_evidence_ids"] == [ev_ok.id]
    assert res2.details["unverifiable_evidence_ids"] == [ev_missing.id]
    assert res2.details["unhashed_evidence_ids"] == [ev_unhashed.id]
    assert res2.details["non_local_count"] == 1


# =============================================================================
# Ponto 4 — Sucessão entre etapas (Defesa + Prevenção + Saída para dados legados)
# =============================================================================


def test_p4_compiler_blocks_when_approved_successor_belongs_only_to_other_stage(
    tmp_path: Path,
) -> None:
    """Sucessor aprovado em outra etapa não pode destravar item obrigatório da etapa original."""
    _, _, store, compiler, _, project, stg1, stg2 = _make_env(tmp_path)

    # Caso A: item obrigatório da Etapa 1 substituído por item da Etapa 2
    item_a = store.create_context_item(
        ContextItem(
            project_id=project.id,
            stage_id=stg1.id,
            item_type=ContextItemType.CONSTRAINT,
            title="Regra obrigatória da Etapa 1",
            payload={"rule": "v1"},
            lifecycle_state=LifecycleState.SUPERSEDED,
            mandatory=True,
        )
    )
    store.create_context_item(
        ContextItem(
            project_id=project.id,
            stage_id=stg2.id,
            item_type=ContextItemType.CONSTRAINT,
            title="Substituto apenas na Etapa 2",
            payload={"rule": "v2"},
            lifecycle_state=LifecycleState.APPROVED,
            mandatory=True,
            supersedes_id=item_a.id,
        )
    )

    comp1 = compiler.compile_route(stg1.id, RouteType.FOCUS, 1200)
    assert comp1.can_approve is False
    assert any(
        b.code == BlockingCode.MANDATORY_REVOKED and b.entity_id == item_a.id
        for b in comp1.blockers
    )

    # Caso B: item global substituído por item restrito à Etapa 1 -> Etapa 2 deve bloquear
    item_g = store.create_context_item(
        ContextItem(
            project_id=project.id,
            stage_id=None,
            item_type=ContextItemType.CONSTRAINT,
            title="Regra global Python",
            payload={"requires_python": ">=3.11"},
            lifecycle_state=LifecycleState.SUPERSEDED,
            mandatory=True,
        )
    )
    store.create_context_item(
        ContextItem(
            project_id=project.id,
            stage_id=stg1.id,
            item_type=ContextItemType.CONSTRAINT,
            title="Substituto restrito à Etapa 1",
            payload={"requires_python": ">=3.12"},
            lifecycle_state=LifecycleState.APPROVED,
            mandatory=True,
            supersedes_id=item_g.id,
        )
    )

    comp2 = compiler.compile_route(stg2.id, RouteType.FOCUS, 1200)
    assert comp2.can_approve is False
    assert any(
        b.code == BlockingCode.MANDATORY_REVOKED and b.entity_id == item_g.id
        for b in comp2.blockers
    )

    # Caso C: cadeia transitiva X (stg1) -> Y (stg1) -> Z (stg2) também deve bloquear stg1
    item_x = store.create_context_item(
        ContextItem(
            project_id=project.id,
            stage_id=stg1.id,
            item_type=ContextItemType.CONSTRAINT,
            title="Cadeia X",
            payload={"v": 1},
            lifecycle_state=LifecycleState.SUPERSEDED,
            mandatory=True,
        )
    )
    item_y = store.create_context_item(
        ContextItem(
            project_id=project.id,
            stage_id=stg1.id,
            item_type=ContextItemType.CONSTRAINT,
            title="Cadeia Y",
            payload={"v": 2},
            lifecycle_state=LifecycleState.SUPERSEDED,
            mandatory=True,
            supersedes_id=item_x.id,
        )
    )
    store.create_context_item(
        ContextItem(
            project_id=project.id,
            stage_id=stg2.id,
            item_type=ContextItemType.CONSTRAINT,
            title="Cadeia Z em outra etapa",
            payload={"v": 3},
            lifecycle_state=LifecycleState.APPROVED,
            mandatory=True,
            supersedes_id=item_y.id,
        )
    )
    comp1_chain = compiler.compile_route(stg1.id, RouteType.FOCUS, 1200)
    assert any(
        b.code == BlockingCode.MANDATORY_REVOKED and b.entity_id == item_x.id
        for b in comp1_chain.blockers
    )

    # Caso D: item da Etapa 1 substituído por item GLOBAL (stage_id=None) -> Etapa 1 liberada para esse item
    item_m = store.create_context_item(
        ContextItem(
            project_id=project.id,
            stage_id=stg1.id,
            item_type=ContextItemType.CONSTRAINT,
            title="Regra local M",
            payload={"v": 1},
            lifecycle_state=LifecycleState.SUPERSEDED,
            mandatory=True,
        )
    )
    store.create_context_item(
        ContextItem(
            project_id=project.id,
            stage_id=None,
            item_type=ContextItemType.CONSTRAINT,
            title="Regra global N",
            payload={"v": 2},
            lifecycle_state=LifecycleState.APPROVED,
            mandatory=True,
            supersedes_id=item_m.id,
        )
    )
    comp1_global = compiler.compile_route(stg1.id, RouteType.FOCUS, 1200)
    assert not any(b.entity_id == item_m.id for b in comp1_global.blockers)


def test_p4_promote_candidate_prevents_incompatible_stage_narrowing_via_api(tmp_path: Path) -> None:
    """Prevenção obrigatória: promover substituto restringindo ou trocando etapa deve retornar HTTP 409."""
    db_path, _, store, _, gov, project, stg1, stg2 = _make_env(tmp_path)
    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    pyproject = repo_root / "pyproject.toml"
    pyproject.write_text('[project]\nname = "demo"\nrequires-python = ">=3.11"\n', encoding="utf-8")

    gov.set_project_source_root(project.id, str(repo_root))
    gov.scan_project_manifests(project.id, repo_root)
    cand = next(c for c in store.list_discovered_candidates(project.id) if "requires-python" in c.excerpt)

    # Promove inicialmente como global (stage_id=None)
    prom1 = gov.promote_candidate(cand.id, stage_id=None)
    assert prom1.status == ServiceStatus.OK and prom1.data is not None
    orig_item = prom1.data

    # Muda o trecho e reescaneia (candidato reabre como suggested apontando para orig_item)
    pyproject.write_text('[project]\nname = "demo"\nrequires-python = ">=3.12"\n', encoding="utf-8")
    gov.scan_project_manifests(project.id, repo_root)

    app = create_app(db_path)
    client = authenticate_client_via_bootstrap(TestClient(app), app)
    # Tentar promover restringindo item global para stg1 deve ser recusado (409)
    resp = client.post(
        f"/api/candidates/{cand.id}/promote",
        json={"stage_id": stg1.id, "author": "human"},
    )
    assert resp.status_code == 409

    # Candidato segue suggested e item global original segue aprovado (não virou superseded)
    cand_after = store.get_discovered_candidate(cand.id)
    assert cand_after is not None and cand_after.status == CandidateStatus.SUGGESTED
    orig_after = store.get_context_item(orig_item.id)
    assert orig_after is not None and orig_after.lifecycle_state == LifecycleState.APPROVED

    # Também testa substituição entre etapas distintas (stg1 -> stg2) recusada
    pkg_json = repo_root / "package.json"
    pkg_json.write_text('{"name": "demo", "scripts": {"test": "vitest"}}\n', encoding="utf-8")
    gov.scan_project_manifests(project.id, repo_root)
    pkg_cand = next(c for c in store.list_discovered_candidates(project.id) if "scripts" in c.payload)
    prom_stg1 = gov.promote_candidate(pkg_cand.id, stage_id=stg1.id)
    assert prom_stg1.status == ServiceStatus.OK

    pkg_json.write_text('{"name": "demo", "scripts": {"test": "vitest run"}}\n', encoding="utf-8")
    gov.scan_project_manifests(project.id, repo_root)

    resp_cross = client.post(
        f"/api/candidates/{pkg_cand.id}/promote",
        json={"stage_id": stg2.id, "author": "human"},
    )
    assert resp_cross.status_code == 409


def test_p4_legacy_cross_stage_superseded_item_unblocks_via_retire_api(tmp_path: Path) -> None:
    """Dados já gravados com substituto em outra etapa devem ter saída pela API sem perder a outra etapa."""
    db_path, _, store, _, _, project, stg1, stg2 = _make_env(tmp_path)

    # Estado legado já gravado no banco: item global G superseded por S1 restrito à Etapa 1
    item_g = store.create_context_item(
        ContextItem(
            project_id=project.id,
            stage_id=None,
            item_type=ContextItemType.CONSTRAINT,
            title="Restrição global legada",
            payload={"requires_python": ">=3.11"},
            lifecycle_state=LifecycleState.SUPERSEDED,
            mandatory=True,
        )
    )
    item_s1 = store.create_context_item(
        ContextItem(
            project_id=project.id,
            stage_id=stg1.id,
            item_type=ContextItemType.CONSTRAINT,
            title="Substituto apenas na Etapa 1",
            payload={"requires_python": ">=3.12"},
            lifecycle_state=LifecycleState.APPROVED,
            mandatory=True,
            supersedes_id=item_g.id,
        )
    )

    app = create_app(db_path)
    client = authenticate_client_via_bootstrap(TestClient(app), app)

    # Antes de aposentar: Etapa 2 está bloqueada por item_g; Etapa 1 está liberada (tem item_s1)
    comp2_before = client.post(
        f"/api/stages/{stg2.id}/compile", json={"budget_limit": 1200}
    ).json()["focus"]
    assert comp2_before["can_approve"] is False

    # Saída exclusivamente pela API: aposentar item_g para a etapa 2 com justificativa
    retire_resp = client.post(
        f"/api/items/{item_g.id}/retire",
        json={
            "rationale": "Regra substituída apenas na Etapa 1 e não aplicável à Etapa 2.",
            "actor": "human",
            "stage_id": stg2.id,
        },
    )
    assert retire_resp.status_code == 200
    retire_body = retire_resp.json()
    assert retire_body["status"] == "ok"
    retirement_id = retire_body["data"]["id"]

    # Etapa 2 agora está liberada e o registro de aposentadoria não entra no pacote
    comp2_after = client.post(
        f"/api/stages/{stg2.id}/compile", json={"budget_limit": 1200}
    ).json()["focus"]
    assert comp2_after["can_approve"] is True
    included_ids_stg2 = {
        c["entity_id"]
        for c in comp2_after["candidates"]
        if c["decision"] == SelectionDecision.INCLUDED.value
    }
    assert retirement_id not in included_ids_stg2

    # Etapa 1 continua liberada e preserva item_s1 incluído no pacote
    comp1_after = client.post(
        f"/api/stages/{stg1.id}/compile", json={"budget_limit": 1200}
    ).json()["focus"]
    assert comp1_after["can_approve"] is True
    included_ids_stg1 = {
        c["entity_id"]
        for c in comp1_after["candidates"]
        if c["decision"] == SelectionDecision.INCLUDED.value
    }
    assert item_s1.id in included_ids_stg1


def test_p3_verify_local_sources_flags_stale_source_even_without_active_items(tmp_path: Path) -> None:
    """Evidência divergente sem itens ativos (ou ligada só a item superseded) não pode retornar OK."""
    _, _, store, _, gov, project, stg1, _ = _make_env(tmp_path)
    changed_file = tmp_path / "orphan.txt"
    changed_file.write_text("v1\n", encoding="utf-8")

    ev_stale = store.create_evidence(
        Evidence(
            project_id=project.id,
            source_type=EvidenceSourceType.LOCAL_FILE,
            locator=str(changed_file),
            content_hash=compute_file_sha256(str(changed_file)),
        )
    )
    superseded_item = store.create_context_item(
        ContextItem(
            project_id=project.id,
            stage_id=stg1.id,
            item_type=ContextItemType.HARD_FACT,
            title="Item já substituído",
            payload={"v": 1},
            lifecycle_state=LifecycleState.SUPERSEDED,
        )
    )
    store.link_evidence(
        ContextItemEvidence(
            evidence_id=ev_stale.id,
            context_item_id=superseded_item.id,
            relation_type=EvidenceRelationType.SUPPORTS,
        )
    )
    changed_file.write_text("v2\n", encoding="utf-8")

    res = gov.verify_local_sources(project.id)
    assert res.status == ServiceStatus.STALE_SOURCE
    assert res.data == []
    assert res.details["stale_evidence_ids"] == [ev_stale.id]
    assert "divergente" in res.message.lower()
    assert res.message != "Todas as fontes locais verificadas estão íntegras."
    # Item superseded não foi revertido para review_required
    reloaded = store.get_context_item(superseded_item.id)
    assert reloaded is not None and reloaded.lifecycle_state == LifecycleState.SUPERSEDED


def test_p4_patch_item_state_blocks_direct_reactivation_of_superseded_item(tmp_path: Path) -> None:
    """PATCH /api/items/{id}/state deve recusar (409) a transição superseded -> approved."""
    db_path, _, store, _, _, project, stg1, _ = _make_env(tmp_path)
    superseded_item = store.create_context_item(
        ContextItem(
            project_id=project.id,
            stage_id=stg1.id,
            item_type=ContextItemType.CONSTRAINT,
            title="Restrição substituída",
            payload={"rule": "old"},
            lifecycle_state=LifecycleState.SUPERSEDED,
            mandatory=True,
        )
    )

    app = create_app(db_path)
    client = authenticate_client_via_bootstrap(TestClient(app), app)
    resp = client.patch(
        f"/api/items/{superseded_item.id}/state",
        json={"lifecycle_state": "approved"},
    )
    assert resp.status_code == 409

    reloaded = store.get_context_item(superseded_item.id)
    assert reloaded is not None
    assert reloaded.lifecycle_state == LifecycleState.SUPERSEDED


def test_p4_update_item_state_aborts_on_concurrent_transition_to_superseded(tmp_path: Path) -> None:
    """Se outra operação mover o item para superseded antes do UPDATE, a atualização retorna CONFLICT."""
    _, db, store, _, gov, project, stg1, _ = _make_env(tmp_path)
    item = store.create_context_item(
        ContextItem(
            project_id=project.id,
            stage_id=stg1.id,
            item_type=ContextItemType.CONSTRAINT,
            title="Restrição ativa",
            payload={"rule": "v1"},
            lifecycle_state=LifecycleState.REVIEW_REQUIRED,
            mandatory=True,
        )
    )

    real_update = store.update_context_item_state

    def _raced_update(*args, **kwargs):
        with db.transaction() as conn:
            conn.execute(
                "UPDATE context_items SET lifecycle_state = ? WHERE id = ?",
                (LifecycleState.SUPERSEDED.value, item.id),
            )
        return real_update(*args, **kwargs)

    store.update_context_item_state = _raced_update  # type: ignore[method-assign]

    res = gov.update_context_item_state(item.id, lifecycle_state=LifecycleState.APPROVED)
    assert res.status == ServiceStatus.CONFLICT
    assert res.details.get("reason") == "concurrent_modification"

    persisted = store.get_context_item(item.id)
    assert persisted is not None
    assert persisted.lifecycle_state == LifecycleState.SUPERSEDED
