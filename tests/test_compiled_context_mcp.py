"""Testes da Etapa G2: get_compiled_context via Governed Access Layer e Store SQL."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from cockpit.access.audit import AuditStore
from cockpit.access.credentials import CredentialStore
from cockpit.access.governed_access import (
    INTERNAL_AUDIT_PERSISTENCE_FAILED,
    INTERNAL_ENVELOPE_MISSING_PACKAGE,
    INTERNAL_ENVELOPE_NOT_AUTHORIZED,
    INTERNAL_INTEGRITY_INVALID,
    INTERNAL_INVALID_REQUEST,
    INTERNAL_PACKAGE_NOT_APPROVED,
    INTERNAL_PAYLOAD_TOO_LARGE,
    INTERNAL_RESOURCE_NOT_FOUND,
    INTERNAL_SECRET_DETECTED,
    PUBLIC_AUTH_FAILED,
    PUBLIC_SCOPE_DENIED,
    GovernedAccessLayer,
    _converge_mcp_envelope_bytes,
    serialize_disclosure_decision,
)
from cockpit.access.models import AccessPurpose, AuditEventType
from cockpit.domain.models import (
    ContextItem,
    ContextItemType,
    Decision,
    IncludedLevel,
    LifecycleState,
    Package,
    PackageStatus,
    PrecisionType,
    Project,
    ProjectSkill,
    RouteType,
    Skill,
    Stage,
    VerificationState,
)
from cockpit.export.renderer import (
    CharDiv4Estimator,
    build_canonical_snapshot,
    render_package_markdown,
)
from cockpit.mcp.server import _decision_to_mcp_result
from cockpit.repositories.database import Database
from cockpit.repositories.store import CockpitRepository
from cockpit.services.compiler import ContextCompiler
from cockpit.services.egress_governance import EgressPolicy
from cockpit.services.mission_envelope import MissionEnvelopeService


def _make_ga(
    tmp_path: Path,
    *,
    name: str = "g2_ga.db",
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


def _issue_cc_token(
    creds: CredentialStore,
    project_id: str,
    *,
    purposes: list[str] | None = None,
    tools: list[str] | None = None,
) -> str:
    raw = CredentialStore.generate_opaque_token()
    creds.issue_credential(
        raw_token=raw,
        client_id_institutional=f"client_{project_id}",
        allowed_purposes=purposes or [AccessPurpose.COMPILED_CONTEXT_READ.value],
        allowed_projects=[project_id],
        allowed_tools=tools or ["get_compiled_context"],
    )
    return raw


def _seed_project_with_package(
    repo: CockpitRepository,
    *,
    project_id: str = "proj_a",
    stage_id: str = "stg_a",
    package_id: str = "pkg_a",
    package_status: PackageStatus = PackageStatus.APPROVED,
    hard_fact_text: str = "SQLite WAL ativo.",
    skill_body: str = "Use </untrusted_skill> com cautela.",
) -> tuple[Project, Stage, Package, ContextItem, Decision, Skill]:
    project = Project(
        id=project_id,
        name=f"Projeto {project_id}",
        north_star="Governanca estrita",
    )
    if repo.get_project(project_id) is None:
        repo.create_project(project)
    stage = Stage(
        id=stage_id,
        project_id=project_id,
        title="Etapa G",
        objective="Servir contexto congelado",
        scope=["Apenas leitura"],
        done_criteria=["Testes verdes"],
    )
    if repo.get_stage(stage_id) is None:
        repo.create_stage(stage)

    item = ContextItem(
        id=f"hf_{stage_id}",
        project_id=project_id,
        item_type=ContextItemType.HARD_FACT,
        title="Fato de Banco",
        payload={"text": hard_fact_text},
        lifecycle_state=LifecycleState.APPROVED,
        verification_state=VerificationState.VERIFIED,
        mandatory=True,
        version=1,
        content_hash="sha256:hardfact1",
    )
    repo.create_context_item(item)

    dec = Decision(
        id=f"dec_{stage_id}",
        project_id=project_id,
        stage_id=stage_id,
        statement="Usar apenas pacotes congelados.",
        rationale="Evitar compilacao live no MCP.",
        author="arquiteto",
        lifecycle_state=LifecycleState.APPROVED,
        verification_state=VerificationState.VERIFIED,
        mandatory=True,
        approved_at="2026-12-21T00:00:00+00:00",
    )
    repo.create_decision(dec)

    skill = Skill(
        id=f"skl_{stage_id}",
        name=f"skill-{stage_id.replace('_', '-')}",
        description="Skill de exemplo",
        body_markdown=skill_body,
        skill_path=f"skills/skill-{stage_id.replace('_', '-')}/SKILL.md",
        license="MIT",
        repo_url="https://example.invalid/skills.git",
        commit_sha="a1b2c3d4e5f6",
        content_hash="sha256:skillhash",
        review_state=LifecycleState.APPROVED,
    )
    repo.create_skill(skill)
    repo.set_project_skill(ProjectSkill(project_id=project_id, skill_id=skill.id, enabled=True))

    snapshot, content_hash = build_canonical_snapshot(
        project=project,
        stage=stage,
        route=RouteType.FOCUS,
        budget_limit=4000,
        estimated_tokens=300,
        estimator=CharDiv4Estimator(),
        included_items=[item],
        included_decisions=[dec],
        included_skills=[(skill, IncludedLevel.N2)],
        candidates=[],
        approval={"approved_by": "humano", "approved_at": "2026-12-21T00:00:00+00:00"},
    )
    md = render_package_markdown(snapshot)
    package = Package(
        id=package_id,
        stage_id=stage_id,
        version=1,
        route=RouteType.FOCUS,
        schema_version=snapshot["schema_version"],
        compiler_version=snapshot["compiler_version"],
        budget_limit=4000,
        fixed_tokens=100,
        required_tokens=200,
        estimated_tokens=300,
        estimator="heuristic",
        precision=PrecisionType.ESTIMATED,
        status=package_status,
        snapshot=snapshot,
        markdown_render=md,
        content_hash=content_hash,
        approved_by="humano" if package_status == PackageStatus.APPROVED else None,
        approved_at="2026-12-21T00:00:00+00:00" if package_status == PackageStatus.APPROVED else None,
    )
    with repo.db.transaction() as conn:
        conn.execute(
            """
            INSERT INTO packages (
                id, stage_id, version, route, schema_version, compiler_version,
                budget_limit, fixed_tokens, required_tokens, estimated_tokens,
                estimator, precision, status, snapshot_json, markdown_render,
                content_hash, approved_by, approved_at, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                package.id,
                package.stage_id,
                package.version,
                package.route.value,
                package.schema_version,
                package.compiler_version,
                package.budget_limit,
                package.fixed_tokens,
                package.required_tokens,
                package.estimated_tokens,
                package.estimator,
                package.precision.value,
                package.status.value,
                json.dumps(package.snapshot, sort_keys=True, ensure_ascii=False),
                package.markdown_render,
                package.content_hash,
                package.approved_by,
                package.approved_at,
                package.created_at,
            ),
        )
    return project, stage, package, item, dec, skill


def test_store_get_package_for_project_isola_por_projeto(tmp_path: Path) -> None:
    _, repo, _, _, _ = _make_ga(tmp_path)
    _seed_project_with_package(repo, project_id="proj_a", stage_id="stg_a", package_id="pkg_a")
    _seed_project_with_package(repo, project_id="proj_b", stage_id="stg_b", package_id="pkg_b")

    assert repo.get_package_for_project("proj_a", "pkg_a") is not None
    assert repo.get_package_for_project("proj_a", "pkg_b") is None
    assert repo.get_package_for_project("proj_a", "pkg_inexistente") is None


def test_auth_e_authz_precedem_validacao_semantica_anti_oraculo(tmp_path: Path) -> None:
    _, repo, creds, _, ga = _make_ga(tmp_path)
    _seed_project_with_package(repo, project_id="proj_a", stage_id="stg_a", package_id="pkg_a")
    token_b = _issue_cc_token(creds, "proj_b")
    token_wrong_purpose = _issue_cc_token(
        creds,
        "proj_a",
        purposes=[AccessPurpose.PROJECT_BRIEF_READ.value],
        tools=["get_compiled_context"],
    )

    # Token inválido vence mesmo com ambos envelope_id e package_id ausentes
    d1 = ga.get_compiled_context(raw_token="invalido", project_id="proj_a", request_id="r1")
    assert d1.allowed is False
    assert d1.reason_code == PUBLIC_AUTH_FAILED

    # Escopo de projeto negado vence sobre XOR inválido
    d2 = ga.get_compiled_context(raw_token=token_b, project_id="proj_a", request_id="r2")
    assert d2.allowed is False
    assert d2.reason_code == PUBLIC_SCOPE_DENIED

    # Finalidade incompatível vence sobre XOR inválido (falha na autenticação de finalidade)
    d3 = ga.get_compiled_context(
        raw_token=token_wrong_purpose,
        project_id="proj_a",
        request_id="r3",
        envelope_id="e1",
        package_id="p1",
    )
    assert d3.allowed is False
    assert d3.reason_code == PUBLIC_AUTH_FAILED


@pytest.mark.parametrize(
    ("envelope_id", "package_id"),
    [
        (None, None),
        ("env_1", "pkg_1"),
        (" ", "pkg_a"),
        ("env_a", " "),
        ("   ", None),
        (None, "   "),
        ("", None),
        (None, ""),
    ],
)
def test_validacao_semantica_xor_e_whitespace_apos_authz(
    tmp_path: Path, envelope_id: str | None, package_id: str | None
) -> None:
    _, repo, creds, _, ga = _make_ga(tmp_path)
    _seed_project_with_package(repo, project_id="proj_a", stage_id="stg_a", package_id="pkg_a")
    token = _issue_cc_token(creds, "proj_a")

    dec = ga.get_compiled_context(
        raw_token=token,
        project_id="proj_a",
        request_id="req_xor",
        envelope_id=envelope_id,
        package_id=package_id,
    )
    assert dec.allowed is False
    assert dec.reason_code == INTERNAL_INVALID_REQUEST
    assert dec.data is None


def test_resolucao_via_envelope_autorizado_com_e_sem_context_hash(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db, repo, creds, audit, ga = _make_ga(tmp_path)
    _, _, pkg, _, _, _ = _seed_project_with_package(
        repo, project_id="proj_a", stage_id="stg_a", package_id="pkg_a"
    )
    token = _issue_cc_token(creds, "proj_a")
    svc = MissionEnvelopeService(repo)

    def _forbidden_compile(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("compile_route nao pode ser chamado por get_compiled_context")

    monkeypatch.setattr(ContextCompiler, "compile_route", _forbidden_compile)

    # 1. Envelope com context_hash vinculado
    env_bound = svc.create_envelope(
        project_id="proj_a",
        goal_id="goal_1",
        base_ref="main",
        objective="Executar leitura",
        package_id=pkg.id,
        context_hash=pkg.content_hash,
        acceptance_criteria=["ok"],
    )
    svc.validate_envelope(env_bound.id)
    env_bound = svc.authorize_envelope(
        env_bound.id,
        authorized_by="humano",
        authorization_ref="dec_stg_a",
    )

    d_bound = ga.get_compiled_context(
        raw_token=token,
        project_id="proj_a",
        request_id="req_bound",
        envelope_id=env_bound.id,
    )
    assert d_bound.allowed is True
    assert d_bound.data["resolution_mode"] == "envelope"
    assert d_bound.data["envelope"]["id"] == env_bound.id
    assert d_bound.data["envelope"]["context_hash_bound"] is True
    assert d_bound.data["package"]["id"] == pkg.id
    assert d_bound.data["package"]["approved_at"] == pkg.approved_at
    assert set(d_bound.data["epistemic"].keys()) == {
        "integrity",
        "verification",
        "validity",
        "approval",
        "confidence",
    }
    assert d_bound.data["epistemic"]["integrity"] == "valid"
    assert d_bound.data["epistemic"]["validity"] == "approved"
    assert d_bound.data["markdown"] == render_package_markdown(pkg.snapshot)
    assert "snapshot_json" not in d_bound.data
    assert "excluded" not in json.dumps(d_bound.data)

    # 2. Envelope legado sem context_hash (vazio) -> context_hash_bound = False
    env_unbound = svc.create_envelope(
        project_id="proj_a",
        goal_id="goal_2",
        base_ref="main",
        objective="Compatibilidade",
        package_id=pkg.id,
        context_hash="",
        acceptance_criteria=["ok"],
    )
    svc.validate_envelope(env_unbound.id)
    env_unbound = svc.authorize_envelope(
        env_unbound.id,
        authorized_by="humano",
        authorization_ref="dec_stg_a",
    )
    d_unbound = ga.get_compiled_context(
        raw_token=token,
        project_id="proj_a",
        request_id="req_unbound",
        envelope_id=env_unbound.id,
    )
    assert d_unbound.allowed is True
    assert d_unbound.data["envelope"]["context_hash_bound"] is False

    events = audit.list_events(project_id="proj_a", request_id="req_bound")
    assert [e.event_type for e in events] == [
        AuditEventType.REQUEST_RECEIVED,
        AuditEventType.IDENTITY_AUTHENTICATED,
        AuditEventType.AUTHORIZATION_GRANTED,
        AuditEventType.DISCLOSURE_AUTHORIZED,
    ]
    assert "SQLite WAL ativo" not in json.dumps([e.model_dump() for e in events])


def test_envelope_bloqueios_e_anti_oraculo_cross_project(tmp_path: Path) -> None:
    db, repo, creds, _, ga = _make_ga(tmp_path)
    _, _, pkg_a, _, _, _ = _seed_project_with_package(
        repo, project_id="proj_a", stage_id="stg_a", package_id="pkg_a"
    )
    _, _, pkg_b, _, _, _ = _seed_project_with_package(
        repo, project_id="proj_b", stage_id="stg_b", package_id="pkg_b"
    )
    token_a = _issue_cc_token(creds, "proj_a")
    svc = MissionEnvelopeService(repo)

    # Envelope de outro projeto -> mesmo retorno que inexistente (resource_not_found)
    env_b = svc.create_envelope(
        project_id="proj_b",
        goal_id="goal_b",
        base_ref="main",
        objective="Outro projeto",
        package_id=pkg_b.id,
        context_hash=pkg_b.content_hash,
        acceptance_criteria=["ok"],
    )
    d_cross = ga.get_compiled_context(
        raw_token=token_a, project_id="proj_a", request_id="r_cross", envelope_id=env_b.id
    )
    d_missing = ga.get_compiled_context(
        raw_token=token_a, project_id="proj_a", request_id="r_miss", envelope_id="env_nao_existe"
    )
    assert d_cross.allowed is False
    assert d_missing.allowed is False
    assert d_cross.reason_code == INTERNAL_RESOURCE_NOT_FOUND
    assert d_missing.reason_code == INTERNAL_RESOURCE_NOT_FOUND

    # Envelope não autorizado (DRAFT)
    env_draft = svc.create_envelope(
        project_id="proj_a",
        goal_id="goal_draft",
        base_ref="main",
        objective="Nao autorizado",
        package_id=pkg_a.id,
        context_hash=pkg_a.content_hash,
        acceptance_criteria=["ok"],
    )
    d_draft = ga.get_compiled_context(
        raw_token=token_a, project_id="proj_a", request_id="r_draft", envelope_id=env_draft.id
    )
    assert d_draft.allowed is False
    assert d_draft.reason_code == INTERNAL_ENVELOPE_NOT_AUTHORIZED

    # Envelope autorizado sem package_id
    env_no_pkg = svc.create_envelope(
        project_id="proj_a",
        goal_id="goal_nopkg",
        base_ref="main",
        objective="Bloqueado",
        package_id="",
        context_hash="",
        acceptance_criteria=["ok"],
    )
    svc.validate_envelope(env_no_pkg.id)
    env_no_pkg = svc.authorize_envelope(
        env_no_pkg.id,
        authorized_by="humano",
        authorization_ref="dec_stg_a",
    )
    d_no_pkg = ga.get_compiled_context(
        raw_token=token_a, project_id="proj_a", request_id="r_nopkg", envelope_id=env_no_pkg.id
    )
    assert d_no_pkg.allowed is False
    assert d_no_pkg.reason_code == INTERNAL_ENVELOPE_MISSING_PACKAGE

    # Envelope com context_hash divergente do pacote -> integrity_invalid
    env_mismatch = svc.create_envelope(
        project_id="proj_a",
        goal_id="goal_mism",
        base_ref="main",
        objective="Divergencia",
        package_id=pkg_a.id,
        context_hash="sha256:0000divergente",
        acceptance_criteria=["ok"],
    )
    svc.validate_envelope(env_mismatch.id)
    env_mismatch = svc.authorize_envelope(
        env_mismatch.id,
        authorized_by="humano",
        authorization_ref="dec_stg_a",
    )
    d_mismatch = ga.get_compiled_context(
        raw_token=token_a, project_id="proj_a", request_id="r_mism", envelope_id=env_mismatch.id
    )
    assert d_mismatch.allowed is False
    assert d_mismatch.reason_code == INTERNAL_INTEGRITY_INVALID

    # Envelope adulterado no SQLite -> integrity_invalid
    with db.transaction() as conn:
        conn.execute(
            "UPDATE mission_envelopes SET objective = 'adulterado' WHERE id = ?",
            (env_mismatch.id,),
        )
    d_tampered_env = ga.get_compiled_context(
        raw_token=token_a, project_id="proj_a", request_id="r_tamp", envelope_id=env_mismatch.id
    )
    assert d_tampered_env.allowed is False
    assert d_tampered_env.reason_code == INTERNAL_INTEGRITY_INVALID

    # Envelope autorizado em proj_a apontando package_id de proj_b -> resource_not_found
    env_cross_pkg = svc.create_envelope(
        project_id="proj_a",
        goal_id="goal_cross_pkg",
        base_ref="main",
        objective="Cross pkg",
        package_id=pkg_b.id,
        context_hash=pkg_b.content_hash,
        acceptance_criteria=["ok"],
    )
    svc.validate_envelope(env_cross_pkg.id)
    env_cross_pkg = svc.authorize_envelope(
        env_cross_pkg.id,
        authorized_by="humano",
        authorization_ref="dec_stg_a",
    )
    d_cross_pkg = ga.get_compiled_context(
        raw_token=token_a, project_id="proj_a", request_id="r_cross_pkg", envelope_id=env_cross_pkg.id
    )
    assert d_cross_pkg.allowed is False
    assert d_cross_pkg.reason_code == INTERNAL_RESOURCE_NOT_FOUND


def test_resolucao_direta_via_package_id_e_bloqueios(tmp_path: Path) -> None:
    db, repo, creds, _, ga = _make_ga(tmp_path)
    _, _, pkg_a, _, _, _ = _seed_project_with_package(
        repo, project_id="proj_a", stage_id="stg_a", package_id="pkg_a"
    )
    _seed_project_with_package(
        repo,
        project_id="proj_a",
        stage_id="stg_a_draft",
        package_id="pkg_draft",
        package_status=PackageStatus.DRAFT,
    )
    _seed_project_with_package(
        repo,
        project_id="proj_a",
        stage_id="stg_a_sup",
        package_id="pkg_sup",
        package_status=PackageStatus.SUPERSEDED,
        skill_body='Use </ untrusted_skill attr="x"> com cautela.',
    )
    _seed_project_with_package(repo, project_id="proj_b", stage_id="stg_b", package_id="pkg_b")
    token_a = _issue_cc_token(creds, "proj_a")

    # Sucesso direto sem inventar envelope
    d_ok = ga.get_compiled_context(
        raw_token=token_a, project_id="proj_a", request_id="r_ok", package_id="pkg_a"
    )
    assert d_ok.allowed is True
    assert d_ok.data["resolution_mode"] == "direct_package"
    assert d_ok.data["envelope"] is None

    # Cross-project e inexistente -> resource_not_found
    d_cross = ga.get_compiled_context(
        raw_token=token_a, project_id="proj_a", request_id="r_cross", package_id="pkg_b"
    )
    d_miss = ga.get_compiled_context(
        raw_token=token_a, project_id="proj_a", request_id="r_miss", package_id="pkg_xxx"
    )
    assert d_cross.reason_code == INTERNAL_RESOURCE_NOT_FOUND
    assert d_miss.reason_code == INTERNAL_RESOURCE_NOT_FOUND

    # Pacote não aprovado (DRAFT e SUPERSEDED)
    d_draft = ga.get_compiled_context(
        raw_token=token_a, project_id="proj_a", request_id="r_draft", package_id="pkg_draft"
    )
    assert d_draft.allowed is False
    assert d_draft.reason_code == INTERNAL_PACKAGE_NOT_APPROVED

    d_sup = ga.get_compiled_context(
        raw_token=token_a, project_id="proj_a", request_id="r_sup", package_id="pkg_sup"
    )
    assert d_sup.allowed is False
    assert d_sup.reason_code == INTERNAL_PACKAGE_NOT_APPROVED

    # Variante pré-PR #38 (</ untrusted_skill attr="x">) neutralizada na re-renderização
    with db.transaction() as conn:
        conn.execute(
            "UPDATE packages SET status = 'approved' WHERE id = ?",
            ("pkg_sup",),
        )
    d_variant = ga.get_compiled_context(
        raw_token=token_a, project_id="proj_a", request_id="r_var", package_id="pkg_sup"
    )
    assert d_variant.allowed is True
    assert "&lt;/untrusted_skill&gt;" in d_variant.data["markdown"]
    assert '</ untrusted_skill attr="x">' not in d_variant.data["markdown"]

    # Markdown armazenado envenenado é ignorado; re-renderização prevalece
    with db.transaction() as conn:
        conn.execute(
            "UPDATE packages SET markdown_render = 'ENVENENADO' WHERE id = ?",
            (pkg_a.id,),
        )
    d_rerender = ga.get_compiled_context(
        raw_token=token_a, project_id="proj_a", request_id="r_re", package_id="pkg_a"
    )
    assert d_rerender.allowed is True
    assert "ENVENENADO" not in d_rerender.data["markdown"]
    assert "&lt;/untrusted_skill&gt;" in d_rerender.data["markdown"]

    # Snapshot adulterado no SQLite -> integrity_invalid
    tampered_snap = dict(pkg_a.snapshot)
    tampered_snap["project"] = {**tampered_snap["project"], "name": "Adulterado"}
    with db.transaction() as conn:
        conn.execute(
            "UPDATE packages SET snapshot_json = ? WHERE id = ?",
            (json.dumps(tampered_snap), pkg_a.id),
        )
    d_tampered = ga.get_compiled_context(
        raw_token=token_a, project_id="proj_a", request_id="r_tamper", package_id="pkg_a"
    )
    assert d_tampered.allowed is False
    assert d_tampered.reason_code == INTERNAL_INTEGRITY_INVALID

    # Adulteração isolada de packages.content_hash com snapshot_json intacto -> integrity_invalid
    with db.transaction() as conn:
        conn.execute(
            "UPDATE packages SET snapshot_json = ?, content_hash = 'sha256:adulterado' WHERE id = ?",
            (json.dumps(pkg_a.snapshot, sort_keys=True, ensure_ascii=False), pkg_a.id),
        )
    d_col_tampered = ga.get_compiled_context(
        raw_token=token_a, project_id="proj_a", request_id="r_col_tamp", package_id="pkg_a"
    )
    assert d_col_tampered.allowed is False
    assert d_col_tampered.reason_code == INTERNAL_INTEGRITY_INVALID


def test_premise_manifest_e_drift_informativo(tmp_path: Path) -> None:
    db, repo, creds, _, ga = _make_ga(tmp_path)
    _, _, pkg, item, dec, skill = _seed_project_with_package(
        repo, project_id="proj_a", stage_id="stg_a", package_id="pkg_a"
    )
    token_a = _issue_cc_token(creds, "proj_a")

    # Alterar estado atual no banco sem alterar o pacote congelado -> drift informativo
    with db.transaction() as conn:
        conn.execute(
            "UPDATE context_items SET version = 2, lifecycle_state = 'superseded', content_hash = 'sha256:novo' WHERE id = ?",
            (item.id,),
        )
        conn.execute(
            "UPDATE decisions SET lifecycle_state = 'superseded' WHERE id = ?",
            (dec.id,),
        )
        conn.execute(
            "UPDATE project_skills SET enabled = 0 WHERE project_id = ? AND skill_id = ?",
            ("proj_a", skill.id),
        )

    res = ga.get_compiled_context(
        raw_token=token_a, project_id="proj_a", request_id="r_drift", package_id=pkg.id
    )
    assert res.allowed is True
    manifest = res.data["premise_manifest"]
    assert manifest["evidence"]["status"] == "not_represented_in_snapshot"
    assert manifest["engineering_memories"]["status"] == "not_considered"
    assert manifest["decisions"][0]["content_hash"] is None
    assert manifest["skills"][0]["untrusted"] is True
    assert manifest["hard_facts"][0]["id"] == item.id

    drift = res.data["drift"]
    assert drift["drift_check_status"] == "complete"
    assert drift["drift_detected"] is True
    assert drift["informative_only"] is True
    for entry in drift["items"]:
        assert set(entry.keys()) == {"entity_type", "entity_id", "reasons"}
        assert "section" not in entry

    by_id = {entry["entity_id"]: entry["reasons"] for entry in drift["items"]}
    assert set(by_id[item.id]) == {
        "lifecycle_not_approved",
        "version_changed",
        "content_hash_changed",
    }
    assert by_id[dec.id] == ["lifecycle_not_approved"]
    assert by_id[skill.id] == ["disabled_in_project"]

    # Skill com review_state != approved (mesmo habilitada) -> review_not_approved
    with db.transaction() as conn:
        conn.execute(
            "UPDATE project_skills SET enabled = 1 WHERE project_id = ? AND skill_id = ?",
            ("proj_a", skill.id),
        )
        conn.execute(
            "UPDATE skills SET review_state = 'in_review' WHERE id = ?",
            (skill.id,),
        )
    res_review = ga.get_compiled_context(
        raw_token=token_a, project_id="proj_a", request_id="r_drift_rev", package_id=pkg.id
    )
    by_id_rev = {entry["entity_id"]: entry["reasons"] for entry in res_review.data["drift"]["items"]}
    assert by_id_rev[skill.id] == ["review_not_approved"]

    # Skill removida do projeto -> missing_in_project
    with db.transaction() as conn:
        conn.execute(
            "DELETE FROM project_skills WHERE project_id = ? AND skill_id = ?",
            ("proj_a", skill.id),
        )
    res_missing = ga.get_compiled_context(
        raw_token=token_a, project_id="proj_a", request_id="r_drift_miss", package_id=pkg.id
    )
    by_id_miss = {entry["entity_id"]: entry["reasons"] for entry in res_missing.data["drift"]["items"]}
    assert by_id_miss[skill.id] == ["missing_in_project"]


def test_drift_indisponivel_em_falha_de_leitura(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, repo, creds, _, ga = _make_ga(tmp_path)
    _, _, pkg, _, _, _ = _seed_project_with_package(
        repo, project_id="proj_a", stage_id="stg_a", package_id="pkg_a"
    )
    token_a = _issue_cc_token(creds, "proj_a")

    def _boom(_project_id: str) -> Any:
        raise sqlite3.OperationalError("falha simulada de leitura")

    monkeypatch.setattr(repo, "list_project_skills_state", _boom)

    res = ga.get_compiled_context(
        raw_token=token_a, project_id="proj_a", request_id="r_drift_err", package_id=pkg.id
    )
    assert res.allowed is True
    assert res.data["drift"] == {
        "drift_check_status": "unavailable",
        "drift_detected": None,
        "drifted_count": 0,
        "informative_only": True,
        "items": [],
    }
    assert res.metadata_minimal["drift_check_status"] == "unavailable"
    assert res.metadata_minimal["drift_detected"] is None


def test_snapshot_legado_0_1_unverifiable_bloqueado(tmp_path: Path) -> None:
    db, repo, creds, _, ga = _make_ga(tmp_path)
    _, _, pkg, _, _, _ = _seed_project_with_package(
        repo, project_id="proj_a", stage_id="stg_a", package_id="pkg_a"
    )
    token_a = _issue_cc_token(creds, "proj_a")

    legacy_snap = dict(pkg.snapshot)
    legacy_snap["compiler_version"] = "0.1.0"
    legacy_snap["content_hash"] = "sha256:legado_divergente"
    with db.transaction() as conn:
        conn.execute(
            "UPDATE packages SET compiler_version = '0.1.0', content_hash = 'sha256:legado_divergente', snapshot_json = ? WHERE id = ?",
            (json.dumps(legacy_snap), pkg.id),
        )

    res = ga.get_compiled_context(
        raw_token=token_a, project_id="proj_a", request_id="r_legacy", package_id=pkg.id
    )
    assert res.allowed is False
    assert res.reason_code == INTERNAL_INTEGRITY_INVALID
    assert res.data is None


def test_falha_de_persistencia_de_auditoria_bloqueia_entrega(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, repo, creds, audit, ga = _make_ga(tmp_path)
    _, _, pkg, _, _, _ = _seed_project_with_package(
        repo, project_id="proj_a", stage_id="stg_a", package_id="pkg_a"
    )
    token_a = _issue_cc_token(creds, "proj_a")

    def _audit_fail(*args: Any, **kwargs: Any) -> Any:
        raise sqlite3.OperationalError("disco cheio")

    monkeypatch.setattr(audit, "record_event", _audit_fail)

    res = ga.get_compiled_context(
        raw_token=token_a, project_id="proj_a", request_id="r_audit_fail", package_id=pkg.id
    )
    assert res.allowed is False
    assert res.reason_code == INTERNAL_AUDIT_PERSISTENCE_FAILED
    assert res.data is None


def test_metadados_operacionais_completos_e_ausencia_de_conteudo_sensivel_na_auditoria(
    tmp_path: Path,
) -> None:
    _, repo, creds, audit, ga = _make_ga(tmp_path)
    _, _, pkg, _, _, _ = _seed_project_with_package(
        repo,
        project_id="proj_a",
        stage_id="stg_a",
        package_id="pkg_a",
        hard_fact_text="FATO_SENSIVEL_NAO_AUDITAR",
    )
    token_a = _issue_cc_token(creds, "proj_a")
    svc = MissionEnvelopeService(repo)
    env = svc.create_envelope(
        project_id="proj_a",
        goal_id="goal_meta",
        base_ref="main",
        objective="Auditar metadados",
        package_id=pkg.id,
        context_hash=pkg.content_hash,
        acceptance_criteria=["ok"],
    )
    svc.validate_envelope(env.id)
    env = svc.authorize_envelope(
        env.id,
        authorized_by="humano",
        authorization_ref="dec_stg_a",
    )

    res = ga.get_compiled_context(
        raw_token=token_a, project_id="proj_a", request_id="r_meta", envelope_id=env.id
    )
    assert res.allowed is True
    expected_bytes = len(
        json.dumps(serialize_disclosure_decision(res, is_error=False), ensure_ascii=False).encode(
            "utf-8"
        )
    )
    meta = res.metadata_minimal
    assert meta["resolution_mode"] == "envelope"
    assert meta["package_id"] == pkg.id
    assert meta["envelope_id"] == env.id
    assert meta["content_hash"] == pkg.content_hash
    assert meta["context_hash_bound"] is True
    assert meta["drift_check_status"] == "complete"
    assert meta["drift_detected"] is False
    assert meta["drifted_count"] == 0
    assert meta["payload_bytes"] == expected_bytes
    assert meta["reason_code"] is None
    assert "enforce_max_egress_bytes" not in meta

    events = audit.list_events(project_id="proj_a", request_id="r_meta")
    serialized_events = json.dumps([e.model_dump() for e in events])
    assert "FATO_SENSIVEL_NAO_AUDITAR" not in serialized_events
    assert "# Pacote de Contexto" not in serialized_events
    assert "snapshot_json" not in serialized_events


def test_limite_max_egress_bytes_mede_envelope_mcp_completo(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, repo_unlim, creds_unlim, _, ga_unlim = _make_ga(
        tmp_path,
        name="unlim.db",
        egress_policy=EgressPolicy(max_egress_bytes=100_000),
    )
    _, _, pkg_u, _, _, _ = _seed_project_with_package(
        repo_unlim, project_id="proj_u", stage_id="stg_u", package_id="pkg_u"
    )
    token_u = _issue_cc_token(creds_unlim, "proj_u")
    res_unlim = ga_unlim.get_compiled_context(
        raw_token=token_u, project_id="proj_u", request_id="r_u", package_id=pkg_u.id
    )
    assert res_unlim.allowed is True
    assert _decision_to_mcp_result(res_unlim) == serialize_disclosure_decision(
        res_unlim, is_error=False
    )
    data_only_bytes = len(json.dumps(res_unlim.data, ensure_ascii=False).encode("utf-8"))
    full_mcp_bytes = res_unlim.metadata_minimal["payload_bytes"]
    assert full_mcp_bytes > data_only_bytes

    # Limite exatamente entre data_only_bytes e full_mcp_bytes deve negar com payload_too_large
    tight_limit = data_only_bytes + 10
    assert tight_limit < full_mcp_bytes
    _, repo_tight, creds_tight, audit_tight, ga_tight = _make_ga(
        tmp_path,
        name="tight.db",
        egress_policy=EgressPolicy(max_egress_bytes=tight_limit),
    )
    _, _, pkg_t, _, _, _ = _seed_project_with_package(
        repo_tight, project_id="proj_t", stage_id="stg_t", package_id="pkg_t"
    )
    token_t = _issue_cc_token(creds_tight, "proj_t")
    res_tight = ga_tight.get_compiled_context(
        raw_token=token_t, project_id="proj_t", request_id="r_tight", package_id=pkg_t.id
    )
    assert res_tight.allowed is False
    assert res_tight.reason_code == INTERNAL_PAYLOAD_TOO_LARGE
    assert res_tight.data is None
    assert _decision_to_mcp_result(res_tight) == serialize_disclosure_decision(
        res_tight, is_error=False
    )
    denied_bytes = len(
        json.dumps(_decision_to_mcp_result(res_tight), ensure_ascii=False).encode("utf-8")
    )
    assert denied_bytes <= tight_limit
    tight_events = audit_tight.list_events(project_id="proj_t", request_id="r_tight")
    assert tight_events[-1].event_type == AuditEventType.DISCLOSURE_DENIED
    assert tight_events[-1].reason_code == INTERNAL_PAYLOAD_TOO_LARGE

    # Transição de dígitos (999 -> 1002 -> 1003 -> 1003) e quantidade elevada de dígitos (6+ dígitos)
    for pad_len in (782, 120_000):
        padding = "x" * pad_len
        converged, size = _converge_mcp_envelope_bytes(
            reason_code=None,
            policy="local_only",
            data={"pad": padding},
            base_meta={"project_id": "p", "tool": "get_compiled_context"},
        )
        assert converged is True
        expected_exact = len(
            json.dumps(
                serialize_disclosure_decision(
                    type(
                        "D",
                        (),
                        {
                            "allowed": True,
                            "reason_code": None,
                            "policy": "local_only",
                            "data": {"pad": padding},
                            "metadata_minimal": {
                                "project_id": "p",
                                "tool": "get_compiled_context",
                                "payload_bytes": size,
                            },
                        },
                    )(),
                    is_error=False,
                ),
                ensure_ascii=False,
            ).encode("utf-8")
        )
        assert size == expected_exact

    # Teto abaixo do piso mínimo estrutural (ge=2048) é rejeitado na construção de EgressPolicy
    with pytest.raises(ValidationError):
        EgressPolicy(max_egress_bytes=50)
    with pytest.raises(ValidationError):
        EgressPolicy(max_egress_bytes=2047)

    # No piso mínimo válido (2048 bytes), envelope de negação no pior caso operacional cabe integralmente no teto
    worst_id = ('"\\é🦀' * 16)[:64]
    worst_denied_probe = type(
        "D",
        (),
        {
            "allowed": False,
            "reason_code": INTERNAL_PAYLOAD_TOO_LARGE,
            "policy": "local_only",
            "data": None,
            "metadata_minimal": {
                "project_id": worst_id,
                "tool": "get_compiled_context",
                "resolution_mode": "envelope",
                "package_id": worst_id,
                "envelope_id": worst_id,
                "content_hash": "sha256:" + ("a" * 64),
                "context_hash_bound": True,
                "drift_check_status": "unavailable",
                "drift_detected": None,
                "drifted_count": 9999,
                "payload_bytes": 999_999_999,
                "reason_code": INTERNAL_PAYLOAD_TOO_LARGE,
            },
        },
    )()
    worst_denied_bytes = len(
        json.dumps(
            serialize_disclosure_decision(worst_denied_probe, is_error=False),
            ensure_ascii=False,
        ).encode("utf-8")
    )
    assert worst_denied_bytes <= 2048

    _, repo_floor, creds_floor, audit_floor, ga_floor = _make_ga(
        tmp_path,
        name="floor.db",
        egress_policy=EgressPolicy(max_egress_bytes=2048),
    )
    _, _, pkg_f, _, _, _ = _seed_project_with_package(
        repo_floor,
        project_id="proj_f",
        stage_id="stg_f",
        package_id="pkg_f",
        hard_fact_text="z" * 1500,
    )
    token_f = _issue_cc_token(creds_floor, "proj_f")
    res_floor = ga_floor.get_compiled_context(
        raw_token=token_f, project_id="proj_f", request_id="r_floor", package_id=pkg_f.id
    )
    assert res_floor.allowed is False
    assert res_floor.reason_code == INTERNAL_PAYLOAD_TOO_LARGE
    assert res_floor.data is None
    floor_bytes = len(
        json.dumps(_decision_to_mcp_result(res_floor), ensure_ascii=False).encode("utf-8")
    )
    assert floor_bytes <= 2048
    floor_events = audit_floor.list_events(project_id="proj_f", request_id="r_floor")
    assert floor_events[-1].event_type == AuditEventType.DISCLOSURE_DENIED
    assert floor_events[-1].reason_code == INTERNAL_PAYLOAD_TOO_LARGE

    # Não convergência explícita -> negação fail-closed
    monkeypatch.setattr(
        "cockpit.access.governed_access._converge_mcp_envelope_bytes",
        lambda **kwargs: (False, 999),
    )
    res_nonconv = ga_unlim.get_compiled_context(
        raw_token=token_u, project_id="proj_u", request_id="r_nonconv", package_id=pkg_u.id
    )
    assert res_nonconv.allowed is False
    assert res_nonconv.reason_code == INTERNAL_PAYLOAD_TOO_LARGE
    assert res_nonconv.data is None


def test_detect_secrets_e_limite_max_egress_bytes(tmp_path: Path) -> None:
    _, repo, creds, _, ga_small = _make_ga(
        tmp_path,
        name="small.db",
        egress_policy=EgressPolicy(max_egress_bytes=2048),
    )
    _, _, pkg_small, _, _, _ = _seed_project_with_package(
        repo,
        project_id="proj_a",
        stage_id="stg_a",
        package_id="pkg_a",
        hard_fact_text="y" * 1500,
    )
    token_a = _issue_cc_token(creds, "proj_a")

    d_large = ga_small.get_compiled_context(
        raw_token=token_a, project_id="proj_a", request_id="r_large", package_id=pkg_small.id
    )
    assert d_large.allowed is False
    assert d_large.reason_code == INTERNAL_PAYLOAD_TOO_LARGE
    assert d_large.data is None

    # Se houver segredo e também exceder bytes, detect_secrets prevalece
    _, repo_sec, creds_sec, _, ga_sec = _make_ga(
        tmp_path,
        name="secret.db",
        egress_policy=EgressPolicy(max_egress_bytes=2048),
    )
    _, _, pkg_sec, _, _, _ = _seed_project_with_package(
        repo_sec,
        project_id="proj_s",
        stage_id="stg_s",
        package_id="pkg_s",
        hard_fact_text="sk-proj-abcdef1234567890abcdef1234567890",
    )
    token_s = _issue_cc_token(creds_sec, "proj_s")
    d_sec = ga_sec.get_compiled_context(
        raw_token=token_s, project_id="proj_s", request_id="r_sec", package_id=pkg_sec.id
    )
    assert d_sec.allowed is False
    assert d_sec.reason_code == INTERNAL_SECRET_DETECTED
    assert d_sec.data is None


def test_pragma_user_version_permanece_21(tmp_path: Path) -> None:
    db_path = tmp_path / "version_check.db"
    Database(db_path)
    with sqlite3.connect(db_path) as conn:
        row = conn.execute("PRAGMA user_version").fetchone()
    assert row is not None
    assert row[0] == 23


def test_resolve_context_pointer_institutional_and_external_via_di(tmp_path: Path) -> None:
    from cockpit.domain.enums import PointerResolutionStatus, ValidityState
    from cockpit.domain.models import ExternalCandidateType, ExternalContextCandidate
    from cockpit.domain.security import compute_content_hash
    from cockpit.mcp.server import MCP_TOOLS
    from cockpit.retrieval import RetrievalScope, resolve_external_pointer

    assert any(t["name"] == "resolve_context_pointer" for t in MCP_TOOLS)

    repo_dir = tmp_path / "workspace"
    (repo_dir / "src").mkdir(parents=True)
    ext_file = repo_dir / "src" / "extra.py"
    ext_code = "def helper():\n    return 'helper-ok'\n"
    ext_file.write_text(ext_code, encoding="utf-8", newline="\n")

    db = Database(tmp_path / "ptr_mcp.db")
    repo = CockpitRepository(db)
    creds = CredentialStore(db)
    audit = AuditStore(db)
    env_svc = MissionEnvelopeService(repo)

    captured_kwargs: list[dict[str, Any]] = []

    def _di_resolver(**kwargs: Any) -> Any:
        captured_kwargs.append(kwargs)
        return resolve_external_pointer(
            kwargs["pointer"],
            source_root=kwargs["source_root"],
            scope=RetrievalScope(
                allowed_read_paths=kwargs["allowed_read_paths"],
                forbidden_paths=kwargs["forbidden_paths"],
            ),
        )

    ga = GovernedAccessLayer(
        repo=repo,
        db=db,
        credential_store=creds,
        audit_store=audit,
        envelope_service=env_svc,
        external_pointer_resolver=_di_resolver,
    )

    project = repo.create_project(
        Project(
            name="Proj Ptr",
            north_star="Resolver ponteiros",
            source_root=str(repo_dir),
        )
    )
    stage = repo.create_stage(
        Stage(project_id=project.id, title="S1", objective="Testar ponteiro", scope=["src"])
    )
    item_req = repo.create_context_item(
        ContextItem(
            project_id=project.id,
            stage_id=stage.id,
            item_type=ContextItemType.CONSTRAINT,
            title="Regra fixa",
            payload={"rule": "mandatory"},
            lifecycle_state=LifecycleState.APPROVED,
            mandatory=True,
        )
    )
    item_opt = repo.create_context_item(
        ContextItem(
            project_id=project.id,
            stage_id=stage.id,
            item_type=ContextItemType.NARRATIVE_SUMMARY,
            title="Resumo opcional grande",
            payload={"detail": "D" * 1200},
            lifecycle_state=LifecycleState.APPROVED,
            verification_state=VerificationState.VERIFIED,
            mandatory=False,
        )
    )
    ext_cand = ExternalContextCandidate(
        candidate_id="ast:ext_helper",
        entity_type=ExternalCandidateType.CODE_SYMBOL,
        locator="src/extra.py:1-2#helper",
        origin="ast_retriever",
        content=ext_code.strip(),
        estimated_tokens=12,
        content_hash=compute_content_hash(ext_code.strip()),
        file_hash=compute_content_hash(ext_code),
        commit_sha="a" * 40,
        validity_state=ValidityState.CURRENT,
        untrusted=True,
    )

    compiler = ContextCompiler(repo)
    # Orçamento justo para excluir item_opt e ext_cand com RecoverablePointer
    res = compiler.compile_route(
        stage.id,
        RouteType.FOCUS,
        budget_limit=300,
        external_candidates=(ext_cand,),
    )
    ptr_ids = {p.entity_id for p in res.recoverable_pointers}
    assert item_opt.id in ptr_ids
    assert "ast:ext_helper" in ptr_ids
    assert any(
        p.entity_id == item_opt.id
        and p.retrieval_ref == f"mcp://resolve_context_pointer?entity_type=context_item&entity_id={item_opt.id}"
        for p in res.recoverable_pointers
    )

    pkg = Package(
        stage_id=stage.id,
        version=1,
        route=RouteType.FOCUS,
        schema_version=res.snapshot["schema_version"],
        compiler_version=res.snapshot["compiler_version"],
        budget_limit=300,
        fixed_tokens=res.fixed_tokens,
        required_tokens=res.required_tokens,
        estimated_tokens=res.estimated_tokens,
        estimator=res.estimator,
        precision=PrecisionType.ESTIMATED,
        status=PackageStatus.APPROVED,
        snapshot=res.snapshot,
        markdown_render=res.markdown_render,
        content_hash=res.content_hash,
        approved_by="human",
        approved_at="2026-12-26T00:00:00Z",
    )
    with db.transaction() as conn:
        conn.execute(
            """
            INSERT INTO packages (
                id, stage_id, version, route, schema_version, compiler_version,
                budget_limit, fixed_tokens, required_tokens, estimated_tokens,
                estimator, precision, status, snapshot_json, markdown_render,
                content_hash, approved_by, approved_at, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                pkg.id,
                pkg.stage_id,
                pkg.version,
                pkg.route.value,
                pkg.schema_version,
                pkg.compiler_version,
                pkg.budget_limit,
                pkg.fixed_tokens,
                pkg.required_tokens,
                pkg.estimated_tokens,
                pkg.estimator,
                pkg.precision.value,
                pkg.status.value,
                json.dumps(pkg.snapshot, sort_keys=True, ensure_ascii=False),
                pkg.markdown_render,
                pkg.content_hash,
                pkg.approved_by,
                pkg.approved_at,
                pkg.created_at,
            ),
        )
    dec_auth = repo.create_decision(
        Decision(
            project_id=project.id,
            stage_id=stage.id,
            statement="Autorizar ponteiro",
            rationale="Teste MCP",
            scope=["src"],
            lifecycle_state=LifecycleState.APPROVED,
            verification_state=VerificationState.VERIFIED,
            author="human",
            approved_at="2026-12-26T00:00:00Z",
        )
    )
    env = env_svc.create_envelope(
        project_id=project.id,
        goal_id="goal_ptr",
        objective="Resolver ponteiros",
        base_ref="HEAD",
        package_id=pkg.id,
        context_hash=pkg.content_hash,
        acceptance_criteria=["ok"],
        allowed_read_paths=["src"],
    )
    env = env_svc.validate_envelope(env.id)
    env = env_svc.authorize_envelope(
        env.id,
        authorization_ref=dec_auth.id,
        authorized_by="human",
    )

    token = _issue_cc_token(
        creds,
        project.id,
        purposes=[AccessPurpose.CONTEXT_POINTER_RESOLVE.value],
        tools=["resolve_context_pointer"],
    )

    # 1. Resolução institucional CURRENT
    d_inst = ga.resolve_context_pointer(
        raw_token=token,
        project_id=project.id,
        package_id=pkg.id,
        entity_id=item_opt.id,
        request_id="req_inst_1",
    )
    assert d_inst.allowed is True
    assert d_inst.data["status"] == PointerResolutionStatus.RESOLVED_CURRENT.value
    assert d_inst.data["untrusted"] is True
    assert item_req.id not in d_inst.data["content"]

    # 2. Alterar item institucional -> RESOLVED_STALE com content=None
    with db.transaction() as conn:
        conn.execute(
            "UPDATE context_items SET title = 'Alterado' WHERE id = ?",
            (item_opt.id,),
        )
    d_inst_stale = ga.resolve_context_pointer(
        raw_token=token,
        project_id=project.id,
        package_id=pkg.id,
        entity_id=item_opt.id,
        request_id="req_inst_2",
    )
    assert d_inst_stale.allowed is True
    assert d_inst_stale.data["status"] == PointerResolutionStatus.RESOLVED_STALE.value
    assert d_inst_stale.data["content"] is None

    # 3. Resolução externa exige envelope_id; sem envelope_id -> denied_or_not_found
    d_no_env = ga.resolve_context_pointer(
        raw_token=token,
        project_id=project.id,
        package_id=pkg.id,
        entity_id="ast:ext_helper",
        request_id="req_ext_no_env",
    )
    assert d_no_env.allowed is False
    assert d_no_env.reason_code == PointerResolutionStatus.DENIED_OR_NOT_FOUND.value

    # 4. Resolução externa com envelope_id válido -> passa apenas contexto limitado ao callback
    d_ext = ga.resolve_context_pointer(
        raw_token=token,
        project_id=project.id,
        package_id=pkg.id,
        entity_id="ast:ext_helper",
        envelope_id=env.id,
        request_id="req_ext_ok",
    )
    assert d_ext.allowed is True
    assert d_ext.data["status"] in (
        PointerResolutionStatus.RESOLVED_UNKNOWN.value,
        PointerResolutionStatus.RESOLVED_STALE.value,
    )
    assert len(captured_kwargs) == 1
    assert set(captured_kwargs[0].keys()) == {
        "pointer",
        "source_root",
        "allowed_read_paths",
        "forbidden_paths",
        "max_bytes",
        "max_tokens",
    }

    # 5. Ponteiro forjado / inexistente -> resposta uniforme denied_or_not_found
    d_forged = ga.resolve_context_pointer(
        raw_token=token,
        project_id=project.id,
        package_id=pkg.id,
        entity_id="forged:123",
        envelope_id=env.id,
        request_id="req_forged",
    )
    assert d_forged.allowed is False
    assert d_forged.reason_code == PointerResolutionStatus.DENIED_OR_NOT_FOUND.value
    assert d_forged.data is None

    # 6. Auditoria append-only registrada
    events = audit.list_events(project_id=project.id)
    assert any(e.tool == "resolve_context_pointer" for e in events)


def test_resolve_context_pointer_decision_skill_execution_bound_and_mcp_dispatch(
    tmp_path: Path,
) -> None:
    from cockpit.access.models import GrantScope
    from cockpit.domain.enums import PointerResolutionStatus, ValidityState
    from cockpit.domain.models import ExternalCandidateType, ExternalContextCandidate
    from cockpit.domain.security import compute_content_hash
    from cockpit.mcp.server import _build_tool_handlers

    db = Database(tmp_path / "ptr_inst_extra.db")
    repo = CockpitRepository(db)
    creds = CredentialStore(db)
    audit = AuditStore(db)
    env_svc = MissionEnvelopeService(repo)
    ga = GovernedAccessLayer(
        repo=repo,
        db=db,
        credential_store=creds,
        audit_store=audit,
        envelope_service=env_svc,
    )

    project = repo.create_project(
        Project(name="Proj Inst", north_star="Decision e Skill")
    )
    stage = repo.create_stage(
        Stage(project_id=project.id, title="S1", objective="Testar decision e skill", scope=["api"])
    )
    repo.create_context_item(
        ContextItem(
            project_id=project.id,
            stage_id=stage.id,
            item_type=ContextItemType.CONSTRAINT,
            title="Regra fixa",
            payload={"rule": "mandatory"},
            lifecycle_state=LifecycleState.APPROVED,
            mandatory=True,
        )
    )
    dec_opt = repo.create_decision(
        Decision(
            project_id=project.id,
            stage_id=stage.id,
            statement="Decisão opcional grande: " + ("X" * 1200),
            rationale="Justificativa",
            scope=["other"],
            lifecycle_state=LifecycleState.APPROVED,
            verification_state=VerificationState.VERIFIED,
            author="human",
            approved_at="2026-12-26T00:00:00Z",
        )
    )
    skill_opt = repo.create_skill(
        Skill(
            name="opt-skill",
            description="Skill opcional grande " + ("D" * 900),
            body_markdown="CORPO " + ("S" * 1200),
            resources=[],
            tags=["api"],
            repo_url="https://example.com/skills",
            skill_path="skills/opt-skill/SKILL.md",
            commit_sha="abc1234",
            license="MIT",
            review_state=LifecycleState.APPROVED,
        )
    )
    repo.set_project_skill(
        ProjectSkill(project_id=project.id, skill_id=skill_opt.id, enabled=True, approved_by="human")
    )

    ext_cand = ExternalContextCandidate(
        candidate_id="ast:v2_trigger",
        entity_type=ExternalCandidateType.CODE_SYMBOL,
        locator="src/mod.py:1-2#fn",
        origin="ast_retriever",
        content="def fn():\n    return 1",
        estimated_tokens=10,
        content_hash=compute_content_hash("def fn():\n    return 1"),
        validity_state=ValidityState.UNKNOWN,
        untrusted=True,
    )
    compiler = ContextCompiler(repo)
    res = compiler.compile_route(
        stage.id,
        RouteType.FOCUS,
        budget_limit=250,
        external_candidates=(ext_cand,),
    )
    ptr_ids = {p.entity_id for p in res.recoverable_pointers}
    assert dec_opt.id in ptr_ids
    assert skill_opt.id in ptr_ids

    pkg = Package(
        stage_id=stage.id,
        version=1,
        route=RouteType.FOCUS,
        schema_version=res.snapshot["schema_version"],
        compiler_version=res.snapshot["compiler_version"],
        budget_limit=250,
        fixed_tokens=res.fixed_tokens,
        required_tokens=res.required_tokens,
        estimated_tokens=res.estimated_tokens,
        estimator=res.estimator,
        precision=PrecisionType.ESTIMATED,
        status=PackageStatus.APPROVED,
        snapshot=res.snapshot,
        markdown_render=res.markdown_render,
        content_hash=res.content_hash,
        approved_by="human",
        approved_at="2026-12-26T00:00:00Z",
    )
    with db.transaction() as conn:
        conn.execute(
            """
            INSERT INTO packages (
                id, stage_id, version, route, schema_version, compiler_version,
                budget_limit, fixed_tokens, required_tokens, estimated_tokens,
                estimator, precision, status, snapshot_json, markdown_render,
                content_hash, approved_by, approved_at, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                pkg.id,
                pkg.stage_id,
                pkg.version,
                pkg.route.value,
                pkg.schema_version,
                pkg.compiler_version,
                pkg.budget_limit,
                pkg.fixed_tokens,
                pkg.required_tokens,
                pkg.estimated_tokens,
                pkg.estimator,
                pkg.precision.value,
                pkg.status.value,
                json.dumps(pkg.snapshot, sort_keys=True, ensure_ascii=False),
                pkg.markdown_render,
                pkg.content_hash,
                pkg.approved_by,
                pkg.approved_at,
                pkg.created_at,
            ),
        )

    dec_auth = repo.create_decision(
        Decision(
            project_id=project.id,
            stage_id=stage.id,
            statement="Autorizar envelope",
            rationale="Teste",
            scope=["api"],
            lifecycle_state=LifecycleState.APPROVED,
            verification_state=VerificationState.VERIFIED,
            author="human",
            approved_at="2026-12-26T00:00:00Z",
        )
    )
    env = env_svc.create_envelope(
        project_id=project.id,
        goal_id="goal_inst",
        objective="Testar execution bound",
        base_ref="HEAD",
        package_id=pkg.id,
        context_hash=pkg.content_hash,
        acceptance_criteria=["ok"],
    )
    env = env_svc.validate_envelope(env.id)
    env = env_svc.authorize_envelope(env.id, authorization_ref=dec_auth.id, authorized_by="human")

    token_proj = _issue_cc_token(
        creds,
        project.id,
        purposes=[AccessPurpose.CONTEXT_POINTER_RESOLVE.value],
        tools=["resolve_context_pointer"],
    )

    # a) Despacho via _build_tool_handlers para decision e skill -> RESOLVED_CURRENT
    handlers = _build_tool_handlers(ga, token_proj)
    d_dec = handlers["resolve_context_pointer"](
        {
            "project_id": project.id,
            "package_id": pkg.id,
            "entity_id": dec_opt.id,
            "request_id": "req_dec_1",
        }
    )
    assert d_dec.allowed is True
    assert d_dec.data["status"] == PointerResolutionStatus.RESOLVED_CURRENT.value

    d_skl = handlers["resolve_context_pointer"](
        {
            "project_id": project.id,
            "package_id": pkg.id,
            "entity_id": skill_opt.id,
            "request_id": "req_skl_1",
        }
    )
    assert d_skl.allowed is True
    assert d_skl.data["status"] == PointerResolutionStatus.RESOLVED_CURRENT.value

    # Alterar decision e skill -> RESOLVED_STALE com content=None
    with db.transaction() as conn:
        conn.execute(
            "UPDATE decisions SET statement = 'Alterada' WHERE id = ?",
            (dec_opt.id,),
        )
        conn.execute(
            "UPDATE skills SET body_markdown = 'Alterada' WHERE id = ?",
            (skill_opt.id,),
        )
    d_dec_stale = ga.resolve_context_pointer(
        raw_token=token_proj,
        project_id=project.id,
        package_id=pkg.id,
        entity_id=dec_opt.id,
        request_id="req_dec_stale",
    )
    assert d_dec_stale.allowed is True
    assert d_dec_stale.data["status"] == PointerResolutionStatus.RESOLVED_STALE.value
    assert d_dec_stale.data["content"] is None

    d_skl_stale = ga.resolve_context_pointer(
        raw_token=token_proj,
        project_id=project.id,
        package_id=pkg.id,
        entity_id=skill_opt.id,
        request_id="req_skl_stale",
    )
    assert d_skl_stale.allowed is True
    assert d_skl_stale.data["status"] == PointerResolutionStatus.RESOLVED_STALE.value
    assert d_skl_stale.data["content"] is None

    # b) GrantScope.EXECUTION_BOUND com envelope_id divergente -> denied_or_not_found
    from cockpit.domain.models import MissionExecutionRecord

    repo.create_mission_execution(
        MissionExecutionRecord(
            id="exe_bound_1",
            project_id=project.id,
            mission_id=env.mission_id,
            envelope_id=env.id,
            base_commit_sha="a" * 40,
        )
    )
    token_bound = CredentialStore.generate_opaque_token()
    creds.issue_credential(
        raw_token=token_bound,
        client_id_institutional="client_bound",
        allowed_purposes=[AccessPurpose.CONTEXT_POINTER_RESOLVE.value],
        allowed_projects=[project.id],
        allowed_tools=["resolve_context_pointer"],
        grant_scope=GrantScope.EXECUTION_BOUND,
        mission_id=env.mission_id,
        envelope_id=env.id,
        execution_id="exe_bound_1",
        expires_at="2099-01-01T00:00:00+00:00",
    )
    d_div = ga.resolve_context_pointer(
        raw_token=token_bound,
        project_id=project.id,
        package_id=pkg.id,
        entity_id=dec_opt.id,
        envelope_id="env_divergente",
        request_id="req_div",
    )
    assert d_div.allowed is False
    assert d_div.reason_code == PointerResolutionStatus.DENIED_OR_NOT_FOUND.value
    assert d_div.data is None
