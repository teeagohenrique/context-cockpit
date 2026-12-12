"""Testes da Primeira Fatia do Marco 4A: leitor read-only de manifestos e promoção humana (ADR-013/014)."""

from __future__ import annotations

import json
import os
from pathlib import Path

from cockpit.domain.enums import (
    CandidateStatus,
    LifecycleState,
    ServiceStatus,
    VerificationState,
)
from cockpit.domain.models import Project
from cockpit.repositories.database import Database
from cockpit.repositories.store import CockpitRepository
from cockpit.services.governance import GovernanceService


def _create_sample_repo(root: Path) -> None:
    root.mkdir(parents=True, exist_ok=True)
    (root / "pyproject.toml").write_text(
        """
[project]
name = "sample-app"
version = "0.1.0"
requires-python = ">=3.11"
dependencies = ["pydantic>=2.0", "fastapi>=0.115"]

[tool.pytest.ini_options]
testpaths = ["tests"]
""".strip(),
        encoding="utf-8",
    )
    fe = root / "frontend"
    fe.mkdir(exist_ok=True)
    (fe / "package.json").write_text(
        json.dumps(
            {
                "name": "sample-fe",
                "version": "1.0.0",
                "scripts": {"test": "vitest run", "build": "tsc && vite build"},
                "dependencies": {"react": "^19.0.0", "cytoscape": "^3.30.0"},
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    # .env deve ser ignorado silenciosamente (nunca lido como manifesto)
    (root / ".env").write_text("API_KEY=sk-" + "A" * 24 + "\n", encoding="utf-8")


def test_scan_manifests_is_read_only_no_auto_approval_and_no_duplicates(tmp_path: Path) -> None:
    repo_root = tmp_path / "target_repo"
    _create_sample_repo(repo_root)

    db = Database(tmp_path / "cockpit.db")
    store = CockpitRepository(db)
    gov = GovernanceService(store)
    project = store.create_project(Project(name="Sample", north_star="Testar 4A"))

    res1 = gov.scan_project_manifests(project.id, repo_root)
    assert res1.status == ServiceStatus.OK
    assert res1.data is not None
    assert len(res1.data) == 5  # 3 de pyproject.toml + 2 de frontend/package.json

    # Zero aprovação automática: context_items permanece vazio
    assert store.list_context_items(project.id) == []
    assert all(c.status == CandidateStatus.SUGGESTED for c in res1.data)
    assert all(c.excerpt != "" and c.excerpt_hash.startswith("sha256:") for c in res1.data)

    # Varredura repetida não duplica candidatos
    res2 = gov.scan_project_manifests(project.id, repo_root)
    assert res2.status == ServiceStatus.OK
    assert len(store.list_discovered_candidates(project.id)) == 5


def test_dismissed_stays_dismissed_on_unrelated_change_and_reappears_when_excerpt_changes(
    tmp_path: Path,
) -> None:
    repo_root = tmp_path / "target_repo"
    _create_sample_repo(repo_root)

    db = Database(tmp_path / "cockpit.db")
    store = CockpitRepository(db)
    gov = GovernanceService(store)
    project = store.create_project(Project(name="Sample", north_star="Testar dismissed"))

    res = gov.scan_project_manifests(project.id, repo_root)
    assert res.data is not None
    scripts_cand = next(c for c in res.data if "Comandos de teste e build" in c.title)

    # Descarta o candidato
    dismiss_res = gov.dismiss_candidate(scripts_cand.id)
    assert dismiss_res.status == ServiceStatus.OK
    assert dismiss_res.data is not None and dismiss_res.data.status == CandidateStatus.DISMISSED

    # Altera apenas "version" no package.json (trecho de scripts NÃO mudou)
    pkg_path = repo_root / "frontend" / "package.json"
    pkg_data = json.loads(pkg_path.read_text(encoding="utf-8"))
    pkg_data["version"] = "1.0.1"
    pkg_path.write_text(json.dumps(pkg_data, indent=2), encoding="utf-8")

    gov.scan_project_manifests(project.id, repo_root)
    reloaded = store.get_discovered_candidate(scripts_cand.id)
    assert reloaded is not None
    assert reloaded.status == CandidateStatus.DISMISSED

    # Agora altera efetivamente o script de build (excerpt_hash mudou) -> deve reaparecer como suggested
    pkg_data["scripts"]["build"] = "tsc --noEmit && vite build"
    pkg_path.write_text(json.dumps(pkg_data, indent=2), encoding="utf-8")

    gov.scan_project_manifests(project.id, repo_root)
    reopened = store.get_discovered_candidate(scripts_cand.id)
    assert reopened is not None
    assert reopened.status == CandidateStatus.SUGGESTED


def test_promote_records_edits_creates_unverified_item_and_verify_sources_works_from_other_cwd(
    tmp_path: Path, monkeypatch
) -> None:
    repo_root = tmp_path / "target_repo"
    other_cwd = tmp_path / "other_working_dir"
    other_cwd.mkdir()
    _create_sample_repo(repo_root)

    db = Database(tmp_path / "cockpit.db")
    store = CockpitRepository(db)
    gov = GovernanceService(store)
    project = store.create_project(Project(name="Sample", north_star="Testar promoção"))

    scan = gov.scan_project_manifests(project.id, repo_root)
    assert scan.data is not None
    py_cand = next(c for c in scan.data if "Restrição de runtime Python" in c.title)

    # Promove com edição humana no título -> was_edited deve ficar True
    prom = gov.promote_candidate(
        py_cand.id,
        title="Python >= 3.11 obrigatório (não usar sintaxe mais nova)",
        mandatory=True,
    )
    assert prom.status == ServiceStatus.OK
    assert prom.data is not None
    assert prom.data.lifecycle_state == LifecycleState.APPROVED
    assert prom.data.verification_state == VerificationState.UNVERIFIED
    assert prom.details["was_edited"] is True

    updated_cand = store.get_discovered_candidate(py_cand.id)
    assert updated_cand is not None
    assert updated_cand.status == CandidateStatus.PROMOTED
    assert updated_cand.was_edited is True
    assert updated_cand.promoted_item_id == prom.data.id

    # Evidência usa caminho relativo + source_root
    evidences = store.list_evidence(project.id)
    assert len(evidences) == 1
    assert evidences[0].locator == "pyproject.toml"
    assert evidences[0].source_root == str(repo_root.resolve())

    # verify_local_sources deve funcionar mesmo quando executado a partir de OUTRO cwd!
    monkeypatch.chdir(other_cwd)
    assert Path(os.getcwd()).resolve() == other_cwd.resolve()
    verify_ok = gov.verify_local_sources(project.id)
    assert verify_ok.status == ServiceStatus.OK
    assert verify_ok.data == []

    # Se o arquivo mudar, verify_local_sources (ainda de outro cwd) detecta e marca review_required
    (repo_root / "pyproject.toml").write_text(
        '[project]\nname = "sample-app"\nrequires-python = ">=3.12"\n',
        encoding="utf-8",
    )
    verify_stale = gov.verify_local_sources(project.id)
    assert verify_stale.status == ServiceStatus.STALE_SOURCE
    assert prom.data.id in (verify_stale.data or [])


def test_scan_blocks_secrets_inside_manifest(tmp_path: Path) -> None:
    repo_root = tmp_path / "secret_repo"
    repo_root.mkdir()
    fake_secret = "sk-" + "Q1w2E3r4T5" * 3
    (repo_root / "package.json").write_text(
        json.dumps({"name": "leaky", "scripts": {"build": f"TOKEN={fake_secret} vite build"}}),
        encoding="utf-8",
    )

    db = Database(tmp_path / "cockpit.db")
    store = CockpitRepository(db)
    gov = GovernanceService(store)
    project = store.create_project(Project(name="Leaky", north_star="Segurança"))

    res = gov.scan_project_manifests(project.id, repo_root)
    assert res.status == ServiceStatus.OK
    assert res.data == []
    assert len(res.details["secret_blocked"]) == 1
    assert store.list_discovered_candidates(project.id) == []


def test_promote_and_dismiss_only_allowed_from_suggested(tmp_path: Path) -> None:
    repo_root = tmp_path / "state_guard_repo"
    _create_sample_repo(repo_root)

    db = Database(tmp_path / "cockpit.db")
    store = CockpitRepository(db)
    gov = GovernanceService(store)
    project = store.create_project(Project(name="Guard", north_star="Sem duplicata"))

    cands = gov.scan_project_manifests(project.id, repo_root).data or []
    c0, c1 = cands[0], cands[1]

    # Promove c0 -> tentar descartar ou promover de novo deve retornar CONFLICT
    assert gov.promote_candidate(c0.id).status == ServiceStatus.OK
    assert gov.dismiss_candidate(c0.id).status == ServiceStatus.CONFLICT
    assert gov.promote_candidate(c0.id).status == ServiceStatus.CONFLICT
    assert len(store.list_context_items(project.id)) == 1

    # Descarta c1 -> tentar promover ou descartar de novo deve retornar CONFLICT
    assert gov.dismiss_candidate(c1.id).status == ServiceStatus.OK
    assert gov.promote_candidate(c1.id).status == ServiceStatus.CONFLICT
    assert gov.dismiss_candidate(c1.id).status == ServiceStatus.CONFLICT
    assert len(store.list_context_items(project.id)) == 1


def test_scan_blocks_url_credentials_in_dependencies(tmp_path: Path) -> None:
    repo_root = tmp_path / "url_cred_repo"
    repo_root.mkdir()
    cred_url = "https://" + "deploy_user" + ":" + "fakePass999" + "@git.example.com/pkg.git"
    (repo_root / "pyproject.toml").write_text(
        f'[project]\nname = "url-test"\ndependencies = ["pkg @ {cred_url}"]\n',
        encoding="utf-8",
    )

    db = Database(tmp_path / "cockpit.db")
    store = CockpitRepository(db)
    gov = GovernanceService(store)
    project = store.create_project(Project(name="URLCred", north_star="Segurança"))

    res = gov.scan_project_manifests(project.id, repo_root)
    assert res.status == ServiceStatus.OK
    assert res.data == []
    assert any("url_credentials" in entry for entry in res.details["secret_blocked"])


def test_broken_or_non_object_package_json_is_skipped_without_aborting_pyproject(
    tmp_path: Path,
) -> None:
    repo_root = tmp_path / "partial_broken_repo"
    repo_root.mkdir()
    (repo_root / "pyproject.toml").write_text(
        '[project]\nname = "good-py"\nrequires-python = ">=3.11"\n',
        encoding="utf-8",
    )
    fe_broken = repo_root / "broken_fe"
    fe_broken.mkdir()
    (fe_broken / "package.json").write_text("{ invalid json", encoding="utf-8")

    fe_list = repo_root / "list_fe"
    fe_list.mkdir()
    (fe_list / "package.json").write_text('["not", "an", "object"]', encoding="utf-8")

    db = Database(tmp_path / "cockpit.db")
    store = CockpitRepository(db)
    gov = GovernanceService(store)
    project = store.create_project(Project(name="Partial", north_star="Resiliência"))

    res = gov.scan_project_manifests(project.id, repo_root)
    assert res.status == ServiceStatus.OK
    assert res.data is not None and len(res.data) == 1
    assert res.data[0].relative_path == "pyproject.toml"
    assert len(res.details["skipped_files"]) == 2
    assert any("broken_fe/package.json" in s for s in res.details["skipped_files"])
    assert any("list_fe/package.json" in s for s in res.details["skipped_files"])


def test_repromoting_updated_candidate_supersedes_previous_item(tmp_path: Path) -> None:
    repo_root = tmp_path / "supersede_repo"
    _create_sample_repo(repo_root)

    db = Database(tmp_path / "cockpit.db")
    store = CockpitRepository(db)
    gov = GovernanceService(store)
    project = store.create_project(Project(name="Supersede", north_star="Evolução limpa"))

    cands = gov.scan_project_manifests(project.id, repo_root).data or []
    py_cand = next(c for c in cands if "Restrição de runtime Python" in c.title)

    v1_res = gov.promote_candidate(py_cand.id)
    assert v1_res.status == ServiceStatus.OK and v1_res.data is not None
    v1_id = v1_res.data.id

    # Arquivo muda -> trecho muda -> candidato volta a suggested
    (repo_root / "pyproject.toml").write_text(
        '[project]\nname = "sample-app"\nrequires-python = ">=3.12"\n',
        encoding="utf-8",
    )
    gov.scan_project_manifests(project.id, repo_root)

    v2_res = gov.promote_candidate(py_cand.id)
    assert v2_res.status == ServiceStatus.OK and v2_res.data is not None
    assert v2_res.data.id != v1_id
    assert v2_res.data.supersedes_id == v1_id
    assert v2_res.data.lifecycle_state == LifecycleState.APPROVED

    old_item = store.get_context_item(v1_id)
    assert old_item is not None
    assert old_item.lifecycle_state == LifecycleState.SUPERSEDED


def test_project_level_promotion_payload_edit_derived_from_and_persisted_review_duration(
    tmp_path: Path,
) -> None:
    from cockpit.domain.enums import EvidenceRelationType, RouteType, SelectionDecision
    from cockpit.domain.models import Stage
    from cockpit.services.compiler import ContextCompiler

    repo_root = tmp_path / "three_fixes_repo"
    _create_sample_repo(repo_root)

    db = Database(tmp_path / "cockpit.db")
    store = CockpitRepository(db)
    gov = GovernanceService(store)
    compiler = ContextCompiler(store)

    project = store.create_project(Project(name="ThreeFixes", north_star="Validar 3 correções"))
    store.create_stage(
        Stage(project_id=project.id, title="Etapa 1", objective="Obj 1", scope=["python"])
    )
    stg2 = store.create_stage(
        Stage(project_id=project.id, title="Etapa 2", objective="Obj 2", scope=["python"])
    )

    cands = gov.scan_project_manifests(project.id, repo_root).data or []
    py_cand = next(c for c in cands if "Restrição de runtime Python" in c.title)
    deps_cand = next(c for c in cands if "Dependências principais Python" in c.title)

    # 1) Promover com stage_id=None -> deve aparecer na compilação da Etapa 2!
    prom_ok = gov.promote_candidate(py_cand.id, stage_id=None, review_duration_seconds=12.5)
    assert prom_ok.status == ServiceStatus.OK and prom_ok.data is not None
    assert prom_ok.data.stage_id is None
    assert prom_ok.details["evidence_relation"] == EvidenceRelationType.SUPPORTS.value
    assert prom_ok.details["counts_toward_provenance_goal"] is True

    compiled_stg2 = compiler.compile_route(stg2.id, route=RouteType.FOCUS, budget_limit=1200)
    included_ids = {
        c.entity_id for c in compiled_stg2.candidates if c.decision == SelectionDecision.INCLUDED
    }
    assert prom_ok.data.id in included_ids

    # 2) Editar o PAYLOAD -> relação deve ser DERIVED_FROM (não SUPPORTS) e fora da meta
    prom_edited = gov.promote_candidate(
        deps_cand.id,
        stage_id=None,
        payload={"dependencies": ["outra-lib-divergente"]},
        review_duration_seconds=27.5,
    )
    assert prom_edited.status == ServiceStatus.OK and prom_edited.data is not None
    assert prom_edited.details["payload_edited"] is True
    assert prom_edited.details["evidence_relation"] == EvidenceRelationType.DERIVED_FROM.value
    assert prom_edited.details["counts_toward_provenance_goal"] is False

    links = store.list_evidence_links_for_evidence(prom_edited.details["evidence_id"])
    assert len(links) == 1
    assert links[0].relation_type == EvidenceRelationType.DERIVED_FROM

    # 3) Resumo persistido no banco: avg_review_seconds = (12.5 + 27.5)/2 = 20.0 e só 1 conta como SUPPORTS
    review_res = gov.list_candidates_for_review(project.id)
    assert review_res.data is not None
    summary = review_res.data["summary"]
    assert summary["promoted"] == 2
    assert summary["promoted_with_supporting_evidence"] == 1
    assert summary["avg_review_seconds"] == 20.0


def test_promote_candidate_rolls_back_atomically_on_mid_transaction_failure(tmp_path: Path) -> None:
    import sqlite3

    import pytest

    repo_root = tmp_path / "atomic_repo"
    repo_root.mkdir()
    (repo_root / "pyproject.toml").write_text(
        '[project]\nname = "atomic-demo"\nrequires-python = ">=3.11"\n',
        encoding="utf-8",
    )

    db = Database(tmp_path / "atomic.db")
    store = CockpitRepository(db)
    gov = GovernanceService(store)

    project = store.create_project(Project(name="Atomic Demo", north_star="Testar atomicidade"))
    gov.set_project_source_root(project.id, str(repo_root))
    gov.scan_project_manifests(project.id, repo_root)
    candidates = store.list_discovered_candidates(project.id)
    assert len(candidates) >= 1
    cand = candidates[0]

    # Simula falha no meio da promoção (logo antes de vincular a evidência)
    with db.transaction() as conn:
        conn.execute(
            """
            CREATE TRIGGER fail_evidence_link
            BEFORE INSERT ON context_item_evidence
            BEGIN
                SELECT RAISE(ABORT, 'simulated link failure');
            END;
            """
        )

    with pytest.raises(sqlite3.IntegrityError, match="simulated link failure"):
        gov.promote_candidate(cand.id, stage_id=None, review_duration_seconds=5.0)

    # Rollback completo: nenhum item órfão, nenhuma evidência órfã, candidato segue 'suggested'
    assert store.list_context_items(project.id) == []
    assert store.list_evidence(project.id) == []
    reloaded = store.get_discovered_candidate(cand.id)
    assert reloaded is not None
    assert reloaded.status == CandidateStatus.SUGGESTED
    assert reloaded.promoted_item_id is None
    assert reloaded.evidence_id is None



