"""Testes TDD (ADR-016) para revalidação de evidências por trecho, sucessão e Migration 008."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from cockpit.domain.enums import (
    ContextItemType,
    LifecycleState,
    RouteType,
    ServiceStatus,
)
from cockpit.domain.models import ContextItem, Project, Stage
from cockpit.repositories.database import Database
from cockpit.repositories.store import CockpitRepository
from cockpit.services.compiler import ContextCompiler
from cockpit.services.governance import GovernanceService


def _setup_project_with_pyproject(tmp_path: Path, pyproject_content: str):
    repo_root = tmp_path / "sample_repo"
    repo_root.mkdir()
    (repo_root / "pyproject.toml").write_text(pyproject_content, encoding="utf-8")

    db = Database(tmp_path / "cockpit.db")
    store = CockpitRepository(db)
    compiler = ContextCompiler(store)
    gov = GovernanceService(store, compiler)

    project = store.create_project(Project(name="Demo ADR-016", north_star="Validar evidências"))
    stage = store.create_stage(
        Stage(
            project_id=project.id,
            title="Etapa 1",
            objective="Testar aprovação com manifesto",
            scope=["python", "backend"],
        )
    )
    gov.set_project_source_root(project.id, str(repo_root))
    gov.scan_project_manifests(project.id, repo_root)
    return repo_root, db, store, compiler, gov, project, stage


def test_only_version_changed_in_pyproject_does_not_block_package_approval(tmp_path: Path) -> None:
    """Cenário 1: mudar apenas 'version' no pyproject.toml não trava requires-python."""
    repo_root, _, store, compiler, gov, project, stage = _setup_project_with_pyproject(
        tmp_path,
        '[project]\nname = "demo"\nversion = "0.1.0"\nrequires-python = ">=3.11"\n',
    )
    cands = store.list_discovered_candidates(project.id)
    req_cand = next(c for c in cands if "requires-python" in c.excerpt)

    prom = gov.promote_candidate(req_cand.id, stage_id=None)
    assert prom.status == ServiceStatus.OK and prom.data is not None

    # Muda APENAS a versão do projeto no pyproject.toml (trecho requires-python segue igual)
    (repo_root / "pyproject.toml").write_text(
        '[project]\nname = "demo"\nversion = "0.4.2"\nrequires-python = ">=3.11"\n',
        encoding="utf-8",
    )

    ver = gov.verify_local_sources(project.id)
    assert ver.status == ServiceStatus.OK
    assert ver.data == []

    comp = compiler.compile_route(stage.id, RouteType.FOCUS, 1200)
    assert comp.can_approve is True

    app_res = gov.approve_and_freeze_package(
        stage_id=stage.id,
        route=RouteType.FOCUS,
        budget_limit=1200,
        rationale="Trecho requires-python intacto apesar da mudança de version.",
        expected_compilation_fingerprint=comp.compilation_fingerprint,
    )
    assert app_res.status == ServiceStatus.OK and app_res.data is not None


def test_excerpt_changed_blocks_confirm_and_unblocks_after_superseding_replacement(
    tmp_path: Path,
) -> None:
    """Cenário 2: mudar requires-python (>=3.11 -> >=3.12) recusa confirmação simples e destrava por substituição."""
    repo_root, _, store, compiler, gov, project, stage = _setup_project_with_pyproject(
        tmp_path,
        '[project]\nname = "demo"\nversion = "0.1.0"\nrequires-python = ">=3.11"\n',
    )
    cands = store.list_discovered_candidates(project.id)
    req_cand = next(c for c in cands if "requires-python" in c.excerpt)
    prom_old = gov.promote_candidate(req_cand.id, stage_id=None)
    assert prom_old.status == ServiceStatus.OK and prom_old.data is not None
    old_item = prom_old.data

    # Muda o trecho real: >=3.11 -> >=3.12
    (repo_root / "pyproject.toml").write_text(
        '[project]\nname = "demo"\nversion = "0.1.0"\nrequires-python = ">=3.12"\n',
        encoding="utf-8",
    )

    ver = gov.verify_local_sources(project.id)
    assert ver.status == ServiceStatus.STALE_SOURCE
    assert old_item.id in (ver.data or [])

    # Confirmação simples ("continua válido") DEVE recusar com CONFLICT e mostrar before/after
    confirm_res = gov.confirm_item_evidence_revalidation(old_item.id, actor="human")
    assert confirm_res.status == ServiceStatus.CONFLICT
    assert confirm_res.details is not None
    assert "before" in confirm_res.details and "after" in confirm_res.details

    # Re-scan e promoção do novo candidato -> substitui o antigo (superseded) e destrava aprovação
    gov.scan_project_manifests(project.id, repo_root)
    new_cand = next(
        c for c in store.list_discovered_candidates(project.id) if ">=3.12" in c.excerpt
    )
    prom_new = gov.promote_candidate(new_cand.id, stage_id=None)
    assert prom_new.status == ServiceStatus.OK and prom_new.data is not None

    # Item antigo virou superseded e NÃO bloqueia mais a compilação nem a aprovação
    reloaded_old = store.get_context_item(old_item.id)
    assert reloaded_old is not None and reloaded_old.lifecycle_state == LifecycleState.SUPERSEDED

    comp = compiler.compile_route(stage.id, RouteType.FOCUS, 1200)
    assert comp.can_approve is True

    app_res = gov.approve_and_freeze_package(
        stage_id=stage.id,
        route=RouteType.FOCUS,
        budget_limit=1200,
        rationale="Restrição substituída por >=3.12 com evidência atualizada.",
        expected_compilation_fingerprint=comp.compilation_fingerprint,
    )
    assert app_res.status == ServiceStatus.OK and app_res.data is not None


def test_excerpt_removed_refuses_confirm_and_unblocks_after_replacement(tmp_path: Path) -> None:
    """Cenário 3: se requires-python sumir do arquivo, confirmação simples recusa; substituir destrava."""
    repo_root, _, store, compiler, gov, project, stage = _setup_project_with_pyproject(
        tmp_path,
        '[project]\nname = "demo"\nversion = "0.1.0"\nrequires-python = ">=3.11"\n',
    )
    cands = store.list_discovered_candidates(project.id)
    req_cand = next(c for c in cands if "requires-python" in c.excerpt)
    prom_old = gov.promote_candidate(req_cand.id, stage_id=None)
    assert prom_old.status == ServiceStatus.OK and prom_old.data is not None
    old_item = prom_old.data

    # Remove requires-python do arquivo
    (repo_root / "pyproject.toml").write_text(
        '[project]\nname = "demo"\nversion = "0.1.0"\n',
        encoding="utf-8",
    )

    ver = gov.verify_local_sources(project.id)
    assert ver.status == ServiceStatus.STALE_SOURCE
    assert old_item.id in (ver.data or [])

    # Confirmação simples DEVE recusar quando o trecho sumiu
    confirm_res = gov.confirm_item_evidence_revalidation(old_item.id, actor="human")
    assert confirm_res.status == ServiceStatus.CONFLICT

    # Humano substitui o item antigo por uma nova decisão/restrição aprovada com supersedes_id
    replacement = store.create_context_item(
        ContextItem(
            project_id=project.id,
            stage_id=None,
            item_type=ContextItemType.CONSTRAINT,
            title="Restrição de runtime Python removida do manifesto",
            payload={"regra": "Sem restrição explícita de requires-python no momento."},
            scope=["python", "backend"],
            lifecycle_state=LifecycleState.APPROVED,
            supersedes_id=old_item.id,
        )
    )
    store.update_context_item_state(old_item.id, lifecycle_state=LifecycleState.SUPERSEDED)
    assert replacement.supersedes_id == old_item.id

    comp = compiler.compile_route(stage.id, RouteType.FOCUS, 1200)
    assert comp.can_approve is True

    app_res = gov.approve_and_freeze_package(
        stage_id=stage.id,
        route=RouteType.FOCUS,
        budget_limit=1200,
        rationale="Trecho removido substituído explicitamente pelo humano.",
        expected_compilation_fingerprint=comp.compilation_fingerprint,
    )
    assert app_res.status == ServiceStatus.OK and app_res.data is not None


def test_legacy_v7_db_migration_008_backfills_excerpt_hash_and_unblocks(tmp_path: Path) -> None:
    """Cenário 4: banco v7 com item já travado recebe backfill na Migration 008 e destrava quando só version mudou."""
    repo_root = tmp_path / "legacy_repo"
    repo_root.mkdir()
    # Arquivo atual já está com version = 0.4.2, mas requires-python continua >=3.11
    (repo_root / "pyproject.toml").write_text(
        '[project]\nname = "legacy"\nversion = "0.4.2"\nrequires-python = ">=3.11"\n',
        encoding="utf-8",
    )

    # Cria um banco v7 simulando exatamente um item já travado em review_required
    db_file = tmp_path / "legacy_v7.db"
    db_init = Database(db_file)
    store_v7 = CockpitRepository(db_init)
    project = store_v7.create_project(
        Project(name="Legacy", north_star="Destravar v7", source_root=str(repo_root))
    )
    stage = store_v7.create_stage(
        Stage(
            project_id=project.id,
            title="Etapa v7",
            objective="Aprovar pacote após migração 008",
            scope=["python"],
        )
    )
    gov_v7 = GovernanceService(store_v7, ContextCompiler(store_v7))
    gov_v7.scan_project_manifests(project.id, repo_root)
    req_cand = next(
        c for c in store_v7.list_discovered_candidates(project.id) if "requires-python" in c.excerpt
    )
    prom = gov_v7.promote_candidate(req_cand.id, stage_id=None)
    assert prom.data is not None
    item_id = prom.data.id
    ev_id = prom.details["evidence_id"]

    # Força o estado exatamente como era na v7 (sem colunas da 008, hash antigo e item travado em review_required)
    raw = sqlite3.connect(db_file)
    for col in ("selector", "excerpt_hash", "revalidated_by", "revalidated_at", "previous_content_hash"):
        raw.execute(f"ALTER TABLE evidence DROP COLUMN {col};")
    raw.execute("UPDATE evidence SET content_hash = 'sha256:old_file_hash_v010' WHERE id = ?", (ev_id,))
    raw.execute("UPDATE context_items SET lifecycle_state = 'review_required' WHERE id = ?", (item_id,))
    raw.execute("PRAGMA user_version = 7;")
    raw.commit()
    raw.close()

    # Reabre Database -> roda Migration 008 (v7 -> v8) fazendo backfill de selector e excerpt_hash
    db_v8 = Database(db_file)
    with db_v8.transaction() as conn:
        assert int(conn.execute("PRAGMA user_version;").fetchone()[0]) == 21
        ev_row = conn.execute(
            "SELECT selector, excerpt_hash FROM evidence WHERE id = ?", (ev_id,)
        ).fetchone()
        assert ev_row["selector"] == "pyproject.requires-python"
        assert ev_row["excerpt_hash"] == req_cand.excerpt_hash

    # Humano confirma revalidação ("continua válido" pois o trecho >=3.11 é igual!) -> destrava permanentemente
    store_v8 = CockpitRepository(db_v8)
    compiler_v8 = ContextCompiler(store_v8)
    gov_v8 = GovernanceService(store_v8, compiler_v8)

    confirm = gov_v8.confirm_item_evidence_revalidation(item_id, actor="human")
    assert confirm.status == ServiceStatus.OK

    comp = compiler_v8.compile_route(stage.id, RouteType.FOCUS, 1200)
    assert comp.can_approve is True

    app_res = gov_v8.approve_and_freeze_package(
        stage_id=stage.id,
        route=RouteType.FOCUS,
        budget_limit=1200,
        rationale="Item legado v7 destravado via Migration 008 e confirmação humana.",
        expected_compilation_fingerprint=comp.compilation_fingerprint,
    )
    assert app_res.status == ServiceStatus.OK and app_res.data is not None


def test_shared_evidence_revalidation_does_not_auto_approve_other_items(tmp_path: Path) -> None:
    """Cenário 5: confirmar item A em evidência compartilhada não aprova automaticamente item B."""
    repo_root, _, store, compiler, gov, project, _ = _setup_project_with_pyproject(
        tmp_path,
        '[project]\nname = "shared"\nversion = "0.1.0"\nrequires-python = ">=3.11"\n',
    )
    req_cand = next(
        c for c in store.list_discovered_candidates(project.id) if "requires-python" in c.excerpt
    )
    prom = gov.promote_candidate(req_cand.id, stage_id=None)
    assert prom.data is not None
    item_a = prom.data
    ev_id = prom.details["evidence_id"]

    # Segundo item B em review_required compartilhando a MESMA evidência
    from cockpit.domain.enums import EvidenceRelationType
    from cockpit.domain.models import ContextItemEvidence

    item_b = store.create_context_item(
        ContextItem(
            project_id=project.id,
            stage_id=None,
            item_type=ContextItemType.HARD_FACT,
            title="Item B compartilhando evidência",
            payload={"regra": "Outro fato"},
            lifecycle_state=LifecycleState.REVIEW_REQUIRED,
        )
    )
    store.link_evidence(
        ContextItemEvidence(
            evidence_id=ev_id,
            context_item_id=item_b.id,
            relation_type=EvidenceRelationType.SUPPORTS,
        )
    )
    store.update_context_item_state(item_a.id, lifecycle_state=LifecycleState.REVIEW_REQUIRED)

    # Confirmar item A restaura A para approved, mas B DEVE continuar em review_required!
    res = gov.confirm_item_evidence_revalidation(item_a.id, actor="human")
    assert res.status == ServiceStatus.OK
    assert store.get_context_item(item_a.id).lifecycle_state == LifecycleState.APPROVED  # type: ignore[union-attr]
    assert store.get_context_item(item_b.id).lifecycle_state == LifecycleState.REVIEW_REQUIRED  # type: ignore[union-attr]


def test_transitive_supersede_chain_a_to_b_to_c_does_not_block(tmp_path: Path) -> None:
    """Cadeia transitiva A (superseded) -> B (superseded) -> C (approved) não bloqueia aprovação."""
    _, _, store, compiler, gov, project, stage = _setup_project_with_pyproject(
        tmp_path,
        '[project]\nname = "chain"\nversion = "0.1.0"\nrequires-python = ">=3.11"\n',
    )
    item_a = store.create_context_item(
        ContextItem(
            project_id=project.id,
            stage_id=stage.id,
            item_type=ContextItemType.CONSTRAINT,
            title="Restrição A",
            payload={"regra": "Python >=3.10"},
            mandatory=True,
            lifecycle_state=LifecycleState.SUPERSEDED,
        )
    )
    item_b = store.create_context_item(
        ContextItem(
            project_id=project.id,
            stage_id=stage.id,
            item_type=ContextItemType.CONSTRAINT,
            title="Restrição B",
            payload={"regra": "Python >=3.11"},
            mandatory=True,
            lifecycle_state=LifecycleState.SUPERSEDED,
            supersedes_id=item_a.id,
        )
    )
    item_c = store.create_context_item(
        ContextItem(
            project_id=project.id,
            stage_id=stage.id,
            item_type=ContextItemType.CONSTRAINT,
            title="Restrição C",
            payload={"regra": "Python >=3.12"},
            mandatory=True,
            lifecycle_state=LifecycleState.APPROVED,
            supersedes_id=item_b.id,
        )
    )
    assert item_c.supersedes_id == item_b.id

    comp = compiler.compile_route(stage.id, RouteType.FOCUS, 1200)
    assert comp.can_approve is True
    assert comp.blockers == []


def test_successor_preserves_mandatory_and_stage_id_from_superseded_item(tmp_path: Path) -> None:
    """Promover candidato sucessor herda mandatory e stage_id do item substituído."""
    repo_root, _, store, _, gov, project, stage = _setup_project_with_pyproject(
        tmp_path,
        '[project]\nname = "inherit"\nversion = "0.1.0"\nrequires-python = ">=3.11"\n',
    )
    req_cand = next(
        c for c in store.list_discovered_candidates(project.id) if "requires-python" in c.excerpt
    )
    prom_old = gov.promote_candidate(req_cand.id, stage_id=stage.id, mandatory=True)
    assert prom_old.data is not None
    assert prom_old.data.mandatory is True
    assert prom_old.data.stage_id == stage.id

    # Muda requires-python e re-escaneia; promove sucessor sem passar mandatory/stage_id
    (repo_root / "pyproject.toml").write_text(
        '[project]\nname = "inherit"\nversion = "0.1.0"\nrequires-python = ">=3.12"\n',
        encoding="utf-8",
    )
    gov.scan_project_manifests(project.id, repo_root)
    new_cand = next(
        c for c in store.list_discovered_candidates(project.id) if ">=3.12" in c.excerpt
    )
    prom_new = gov.promote_candidate(new_cand.id)
    assert prom_new.status == ServiceStatus.OK and prom_new.data is not None
    assert prom_new.data.mandatory is True
    assert prom_new.data.stage_id == stage.id
    assert prom_new.data.supersedes_id == prom_old.data.id


def test_confirm_revalidation_rolls_back_atomically_on_mid_transaction_failure(
    tmp_path: Path,
) -> None:
    """Falha no meio da revalidação atômica desfaz tanto o hash da evidência quanto o estado do item."""
    import pytest

    repo_root, db, store, _, gov, project, _ = _setup_project_with_pyproject(
        tmp_path,
        '[project]\nname = "rollback"\nversion = "0.1.0"\nrequires-python = ">=3.11"\n',
    )
    req_cand = next(
        c for c in store.list_discovered_candidates(project.id) if "requires-python" in c.excerpt
    )
    prom = gov.promote_candidate(req_cand.id, stage_id=None)
    assert prom.data is not None
    item_id = prom.data.id
    ev_id = prom.details["evidence_id"]

    # Altera só version e marca manualmente item em review_required com hash antigo
    (repo_root / "pyproject.toml").write_text(
        '[project]\nname = "rollback"\nversion = "0.4.2"\nrequires-python = ">=3.11"\n',
        encoding="utf-8",
    )
    store.update_context_item_state(item_id, lifecycle_state=LifecycleState.REVIEW_REQUIRED)
    orig_ev = next(e for e in store.list_evidence(project.id) if e.id == ev_id)
    orig_hash = orig_ev.content_hash

    with db.transaction() as conn:
        conn.execute(
            """
            CREATE TRIGGER fail_reval_item_update
            BEFORE UPDATE ON context_items
            BEGIN
                SELECT RAISE(ABORT, 'simulated revalidation failure');
            END;
            """
        )

    with pytest.raises(sqlite3.IntegrityError, match="simulated revalidation failure"):
        gov.confirm_item_evidence_revalidation(item_id, actor="human")

    # Rollback total: evidência preserva hash original e revalidated_by = None; item segue review_required
    reloaded_ev = next(e for e in store.list_evidence(project.id) if e.id == ev_id)
    assert reloaded_ev.content_hash == orig_hash
    assert reloaded_ev.revalidated_by is None
    reloaded_item = store.get_context_item(item_id)
    assert reloaded_item is not None and reloaded_item.lifecycle_state == LifecycleState.REVIEW_REQUIRED


def test_v7_rescan_before_migration_008_does_not_approve_stale_fact(tmp_path: Path) -> None:
    """RED 1: v7 promove >=3.11, muda para >=3.12, rescan sobrescreve candidate, depois migra v7->v8."""
    repo_root = tmp_path / "rescan_legacy_repo"
    repo_root.mkdir()
    (repo_root / "pyproject.toml").write_text(
        '[project]\nname = "legacy-rescan"\nversion = "0.1.0"\nrequires-python = ">=3.11"\n',
        encoding="utf-8",
    )

    db_file = tmp_path / "legacy_rescan_v7.db"
    db_init = Database(db_file)
    store_init = CockpitRepository(db_init)
    project = store_init.create_project(
        Project(name="Legacy Rescan", north_star="Não aprovar fato antigo", source_root=str(repo_root))
    )
    stage = store_init.create_stage(
        Stage(
            project_id=project.id,
            title="Etapa Rescan",
            objective="Garantir revisão após rescan pré-migração",
            scope=["python"],
        )
    )
    gov_init = GovernanceService(store_init, ContextCompiler(store_init))
    gov_init.scan_project_manifests(project.id, repo_root)
    req_cand = next(
        c for c in store_init.list_discovered_candidates(project.id) if "requires-python" in c.excerpt
    )
    prom = gov_init.promote_candidate(req_cand.id, stage_id=None)
    assert prom.data is not None
    old_item_id = prom.data.id

    # Arquivo muda para >=3.12 e usuário roda novo scan ANTES da migração (sobrescreve discovered_candidates!)
    (repo_root / "pyproject.toml").write_text(
        '[project]\nname = "legacy-rescan"\nversion = "0.1.0"\nrequires-python = ">=3.12"\n',
        encoding="utf-8",
    )
    gov_init.scan_project_manifests(project.id, repo_root)

    # Simula estado exato de banco v7 (sem colunas da 008)
    raw = sqlite3.connect(db_file)
    for col in ("selector", "excerpt_hash", "revalidated_by", "revalidated_at", "previous_content_hash"):
        raw.execute(f"ALTER TABLE evidence DROP COLUMN {col};")
    raw.execute("PRAGMA user_version = 7;")
    raw.commit()
    raw.close()

    # Roda Migration 008 (v7 -> v8)
    db_v8 = Database(db_file)
    store_v8 = CockpitRepository(db_v8)
    comp_v8 = ContextCompiler(store_v8)
    gov_v8 = GovernanceService(store_v8, comp_v8)

    # O item antigo (>=3.11) DEVE pedir revisão, recusar "Continua válido" e impedir aprovação
    ver = gov_v8.verify_local_sources(project.id)
    assert ver.status == ServiceStatus.STALE_SOURCE
    assert old_item_id in (ver.data or [])

    confirm = gov_v8.confirm_item_evidence_revalidation(old_item_id, actor="human")
    assert confirm.status == ServiceStatus.CONFLICT

    comp_blocked = comp_v8.compile_route(stage.id, RouteType.FOCUS, 1200)
    assert comp_blocked.can_approve is False

    # Só destrava promovendo o substituto (>=3.12)
    new_cand = next(
        c for c in store_v8.list_discovered_candidates(project.id) if ">=3.12" in c.excerpt
    )
    prom_new = gov_v8.promote_candidate(new_cand.id, stage_id=None)
    assert prom_new.status == ServiceStatus.OK

    comp_ok = comp_v8.compile_route(stage.id, RouteType.FOCUS, 1200)
    assert comp_ok.can_approve is True


def test_removed_excerpt_can_be_unblocked_via_api_retire_without_store(tmp_path: Path) -> None:
    """RED 2: trecho removido do manifesto é destravado usando APENAS a API (sem chamar store)."""
    from fastapi.testclient import TestClient

    from cockpit.api.app import create_app

    repo_root = tmp_path / "api_retire_repo"
    repo_root.mkdir()
    (repo_root / "pyproject.toml").write_text(
        '[project]\nname = "api-retire"\nversion = "0.1.0"\nrequires-python = ">=3.11"\n',
        encoding="utf-8",
    )

    app = create_app(tmp_path / "api_retire.db")
    client = TestClient(app)
    code = app.state.session_manager.initial_bootstrap_code
    assert code is not None
    client.get(f"/?bootstrap={code}", follow_redirects=False)

    prj = client.post(
        "/api/projects",
        json={"name": "API Retire", "north_star": "Destravar via API"},
    ).json()
    stg = client.post(
        f"/api/projects/{prj['id']}/stages",
        json={"title": "Etapa 1", "objective": "Aprovar via API", "scope": ["python"]},
    ).json()
    assert client.patch(
        f"/api/projects/{prj['id']}/source-root",
        json={"source_root": str(repo_root)},
    ).status_code == 200
    assert client.post(f"/api/projects/{prj['id']}/candidates/scan").status_code == 200

    cands = client.get(f"/api/projects/{prj['id']}/candidates?stage_id={stg['id']}").json()["data"]["items"]
    req_cand = next(c for c in cands if "requires-python" in c["excerpt"])
    prom = client.post(f"/api/candidates/{req_cand['id']}/promote", json={"stage_id": None}).json()
    item_id = prom["data"]["id"]

    # Remove requires-python do arquivo e verifica fontes pela API
    (repo_root / "pyproject.toml").write_text(
        '[project]\nname = "api-retire"\nversion = "0.1.0"\n',
        encoding="utf-8",
    )
    ver = client.post(f"/api/projects/{prj['id']}/verify-sources").json()
    assert ver["status"] == "stale_source"

    # "Continua válido" via API -> 409 Conflict
    conf = client.post(f"/api/items/{item_id}/confirm-evidence")
    assert conf.status_code == 409

    # Aposenta o item com justificativa via API -> 200 e destrava a aprovação do pacote
    retire = client.post(
        f"/api/items/{item_id}/retire",
        json={"rationale": "Restrição requires-python removida do pyproject.toml."},
    )
    assert retire.status_code == 200

    comp = client.post(
        f"/api/stages/{stg['id']}/compile",
        json={"budget_limit": 1200, "optional_overrides": {}},
    ).json()
    assert comp["focus"]["can_approve"] is True

    app_res = client.post(
        f"/api/stages/{stg['id']}/approve",
        headers={"Idempotency-Key": "api-retire-approve-1"},
        json={
            "route": "focus",
            "budget_limit": 1200,
            "rationale": "Item aposentado via API após remoção do trecho.",
            "optional_overrides": {},
            "expected_compilation_fingerprint": comp["focus"]["compilation_fingerprint"],
        },
    ).json()
    assert app_res["status"] == "ok"


def test_v7_edited_item_compares_against_original_excerpt_in_notes(tmp_path: Path) -> None:
    """RED final 1: item editado (notes 'Derivado... Trecho original: X') com rescan v7->v8 recusa confirmar."""
    repo_root = tmp_path / "edited_legacy_repo"
    repo_root.mkdir()
    (repo_root / "pyproject.toml").write_text(
        '[project]\nname = "edited-legacy"\nversion = "0.1.0"\nrequires-python = ">=3.11"\n',
        encoding="utf-8",
    )

    db_file = tmp_path / "edited_legacy_v7.db"
    db_init = Database(db_file)
    store_init = CockpitRepository(db_init)
    project = store_init.create_project(
        Project(name="Edited Legacy", north_star="Não liberar editado stale", source_root=str(repo_root))
    )
    gov_init = GovernanceService(store_init, ContextCompiler(store_init))
    gov_init.scan_project_manifests(project.id, repo_root)
    req_cand = next(
        c for c in store_init.list_discovered_candidates(project.id) if "requires-python" in c.excerpt
    )
    # Promove EDITANDO o payload -> notes fica "Derivado ... Trecho original: requires-python = \">=3.11\""
    prom = gov_init.promote_candidate(
        req_cand.id,
        stage_id=None,
        payload={"requires_python": ">=3.11", "nota": "editado pelo humano"},
    )
    assert prom.data is not None
    old_item_id = prom.data.id

    # Muda para >=3.12 e faz rescan ANTES da migração
    (repo_root / "pyproject.toml").write_text(
        '[project]\nname = "edited-legacy"\nversion = "0.1.0"\nrequires-python = ">=3.12"\n',
        encoding="utf-8",
    )
    gov_init.scan_project_manifests(project.id, repo_root)

    raw = sqlite3.connect(db_file)
    for col in ("selector", "excerpt_hash", "revalidated_by", "revalidated_at", "previous_content_hash"):
        raw.execute(f"ALTER TABLE evidence DROP COLUMN {col};")
    raw.execute("PRAGMA user_version = 7;")
    raw.commit()
    raw.close()

    # Migra v7 -> v8
    db_v8 = Database(db_file)
    store_v8 = CockpitRepository(db_v8)
    gov_v8 = GovernanceService(store_v8, ContextCompiler(store_v8))

    ver = gov_v8.verify_local_sources(project.id)
    assert ver.status == ServiceStatus.STALE_SOURCE
    assert old_item_id in (ver.data or [])

    # "Continua válido" DEVE recusar com CONFLICT comparando contra o Trecho original em notes!
    conf = gov_v8.confirm_item_evidence_revalidation(old_item_id, actor="human")
    assert conf.status == ServiceStatus.CONFLICT


def test_retirement_successor_stays_in_history_and_is_excluded_from_compiled_package(
    tmp_path: Path,
) -> None:
    """RED final 2: o registro de aposentadoria destrava a etapa, mas não entra no pacote compilado."""
    repo_root, _, store, compiler, gov, project, stage = _setup_project_with_pyproject(
        tmp_path,
        '[project]\nname = "retire-clean"\nversion = "0.1.0"\nrequires-python = ">=3.11"\n',
    )
    req_cand = next(
        c for c in store.list_discovered_candidates(project.id) if "requires-python" in c.excerpt
    )
    prom = gov.promote_candidate(req_cand.id, stage_id=None)
    assert prom.data is not None
    item_id = prom.data.id

    (repo_root / "pyproject.toml").write_text(
        '[project]\nname = "retire-clean"\nversion = "0.1.0"\n',
        encoding="utf-8",
    )
    gov.verify_local_sources(project.id)
    ret = gov.retire_context_item(item_id, rationale="Restrição removida do projeto.")
    assert ret.status == ServiceStatus.OK and ret.data is not None
    retire_record_id = ret.data.id

    comp = compiler.compile_route(stage.id, RouteType.FOCUS, 1200)
    assert comp.can_approve is True
    included_ids = {c.entity_id for c in comp.candidates if c.decision.value == "included"}
    assert retire_record_id not in included_ids
    assert "Aposentadoria:" not in comp.markdown_render



