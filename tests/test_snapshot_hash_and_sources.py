"""Reverificação do hash canônico do snapshot e detecção de fontes locais alteradas."""

from __future__ import annotations

from pathlib import Path

import pytest

from cockpit.domain.enums import (
    ContextItemType,
    EvidenceRelationType,
    EvidenceSourceType,
    LifecycleState,
    RouteType,
    ServiceStatus,
)
from cockpit.domain.models import (
    ContextItem,
    ContextItemEvidence,
    Decision,
    Evidence,
    Project,
    Stage,
)
from cockpit.domain.security import compute_file_sha256
from cockpit.export.renderer import verify_snapshot_hash
from cockpit.repositories.database import Database
from cockpit.repositories.store import CockpitRepository
from cockpit.services.compiler import ContextCompiler
from cockpit.services.governance import GovernanceService


@pytest.fixture()
def env(tmp_path: Path):
    db = Database(tmp_path / "cockpit_test.db")
    repo = CockpitRepository(db)
    compiler = ContextCompiler(repo)
    gov = GovernanceService(repo, compiler)
    return repo, compiler, gov, tmp_path


def _seed(repo: CockpitRepository) -> tuple[Project, Stage]:
    project = repo.create_project(Project(name="Demo", north_star="Estrela Norte de teste."))
    stage = repo.create_stage(
        Stage(
            project_id=project.id,
            title="Etapa de teste",
            objective="Validar integridade.",
            scope=["auth"],
            done_criteria=["Testes passam."],
        )
    )
    return project, stage


def _add_mandatory_fact(repo: CockpitRepository, project: Project, stage: Stage) -> ContextItem:
    return repo.create_context_item(
        ContextItem(
            project_id=project.id,
            stage_id=stage.id,
            item_type=ContextItemType.HARD_FACT,
            title="TTL do token",
            payload={"ttl_minutes": 15},
            lifecycle_state=LifecycleState.APPROVED,
            mandatory=True,
        )
    )


# ---------------------------------------------------------------------------
# Grupo 1 — hash do snapshot é reverificável
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("route", [RouteType.FOCUS, RouteType.COVERAGE])
def test_compiled_snapshot_hash_can_be_reverified(env, route) -> None:
    repo, compiler, _, _ = env
    project, stage = _seed(repo)
    _add_mandatory_fact(repo, project, stage)

    result = compiler.compile_route(stage.id, route, 1200)

    assert result.can_approve
    assert verify_snapshot_hash(result.snapshot) is True
    assert result.snapshot["content_hash"] == result.content_hash
    assert result.content_hash in result.markdown_render


def test_approved_package_hash_reverifies_after_db_roundtrip(env) -> None:
    repo, _, gov, _ = env
    project, stage = _seed(repo)
    _add_mandatory_fact(repo, project, stage)

    res = gov.approve_and_freeze_package(
        stage_id=stage.id,
        route=RouteType.FOCUS,
        budget_limit=1200,
        rationale="Teste de integridade do hash.",
    )
    assert res.status == ServiceStatus.OK
    assert res.data is not None

    stored = repo.get_package(res.data.id)
    assert stored is not None
    assert verify_snapshot_hash(stored.snapshot) is True
    assert stored.snapshot["content_hash"] == stored.content_hash
    assert stored.content_hash in stored.markdown_render


def test_approved_hash_matches_reviewed_compilation(env) -> None:
    repo, compiler, gov, _ = env
    project, stage = _seed(repo)
    _add_mandatory_fact(repo, project, stage)

    compiled = compiler.compile_route(stage.id, RouteType.FOCUS, 1200)
    res = gov.approve_and_freeze_package(
        stage_id=stage.id,
        route=RouteType.FOCUS,
        budget_limit=1200,
        rationale="Aprovar a compilação revisada.",
        expected_compilation_fingerprint=compiled.compilation_fingerprint,
    )

    assert res.status == ServiceStatus.OK
    assert res.data is not None
    assert res.data.content_hash == compiled.content_hash


# ---------------------------------------------------------------------------
# Grupo 2 — verify_local_sources
# ---------------------------------------------------------------------------


def _local_evidence(
    repo: CockpitRepository, project: Project, path: Path, content_hash: str
) -> Evidence:
    return repo.create_evidence(
        Evidence(
            project_id=project.id,
            source_type=EvidenceSourceType.LOCAL_FILE,
            locator=str(path),
            content_hash=content_hash,
        )
    )


def _decision_linked_to(
    repo: CockpitRepository, project: Project, stage: Stage, evidence: Evidence
) -> Decision:
    dec = repo.create_decision(
        Decision(
            project_id=project.id,
            stage_id=stage.id,
            statement="Manter TTL de 15 minutos.",
            rationale="Contrato público da API.",
        )
    )
    repo.link_evidence(
        ContextItemEvidence(
            evidence_id=evidence.id,
            decision_id=dec.id,
            relation_type=EvidenceRelationType.SUPPORTS,
        )
    )
    return dec


def _item_linked_to(
    repo: CockpitRepository, project: Project, stage: Stage, evidence: Evidence
) -> ContextItem:
    item = _add_mandatory_fact(repo, project, stage)
    repo.link_evidence(
        ContextItemEvidence(
            evidence_id=evidence.id,
            context_item_id=item.id,
            relation_type=EvidenceRelationType.SUPPORTS,
        )
    )
    return item


def _source_file(tmp_path: Path) -> tuple[Path, str]:
    src = tmp_path / "contrato.md"
    src.write_text("v1", encoding="utf-8")
    return src, compute_file_sha256(str(src))


def test_verify_sources_intact_returns_ok_and_changes_nothing(env) -> None:
    repo, _, gov, tmp_path = env
    project, stage = _seed(repo)
    src, digest = _source_file(tmp_path)
    ev = _local_evidence(repo, project, src, digest)
    dec = _decision_linked_to(repo, project, stage, ev)

    res = gov.verify_local_sources(project.id)

    assert res.status == ServiceStatus.OK
    assert res.data == []
    loaded = repo.get_decision(dec.id)
    assert loaded is not None and loaded.lifecycle_state == LifecycleState.APPROVED


def test_verify_sources_item_changed_is_flagged(env) -> None:
    repo, _, gov, tmp_path = env
    project, stage = _seed(repo)
    src, digest = _source_file(tmp_path)
    ev = _local_evidence(repo, project, src, digest)
    item = _item_linked_to(repo, project, stage, ev)
    src.write_text("v2", encoding="utf-8")

    res = gov.verify_local_sources(project.id)

    assert res.status == ServiceStatus.STALE_SOURCE
    assert res.data is not None and item.id in res.data
    loaded = repo.get_context_item(item.id)
    assert loaded is not None and loaded.lifecycle_state == LifecycleState.REVIEW_REQUIRED


def test_verify_sources_decision_changed_is_flagged(env) -> None:
    repo, _, gov, tmp_path = env
    project, stage = _seed(repo)
    src, digest = _source_file(tmp_path)
    ev = _local_evidence(repo, project, src, digest)
    dec = _decision_linked_to(repo, project, stage, ev)
    src.write_text("v2", encoding="utf-8")

    res = gov.verify_local_sources(project.id)

    assert res.status == ServiceStatus.STALE_SOURCE
    assert "íntegras" not in res.message
    assert res.data is not None and dec.id in res.data
    loaded = repo.get_decision(dec.id)
    assert loaded is not None and loaded.lifecycle_state == LifecycleState.REVIEW_REQUIRED


def test_verify_sources_missing_file_flags_item_and_decision(env) -> None:
    repo, _, gov, tmp_path = env
    project, stage = _seed(repo)
    src, digest = _source_file(tmp_path)
    ev = _local_evidence(repo, project, src, digest)
    item = _item_linked_to(repo, project, stage, ev)
    dec = _decision_linked_to(repo, project, stage, ev)
    src.unlink()

    res = gov.verify_local_sources(project.id)

    assert res.status == ServiceStatus.STALE_SOURCE
    assert res.data is not None and {item.id, dec.id} <= set(res.data)


def test_verify_sources_mixed_item_and_decision_are_both_reported(env) -> None:
    repo, _, gov, tmp_path = env
    project, stage = _seed(repo)
    src, digest = _source_file(tmp_path)
    ev = _local_evidence(repo, project, src, digest)
    item = _item_linked_to(repo, project, stage, ev)
    dec = _decision_linked_to(repo, project, stage, ev)
    src.write_text("v2", encoding="utf-8")

    res = gov.verify_local_sources(project.id)

    assert res.data is not None and set(res.data) == {item.id, dec.id}
    loaded_item = repo.get_context_item(item.id)
    loaded_dec = repo.get_decision(dec.id)
    assert loaded_item is not None and loaded_item.lifecycle_state == LifecycleState.REVIEW_REQUIRED
    assert loaded_dec is not None and loaded_dec.lifecycle_state == LifecycleState.REVIEW_REQUIRED


def test_verify_sources_unreadable_locator_does_not_crash(env) -> None:
    repo, _, gov, tmp_path = env
    project, stage = _seed(repo)
    directory = tmp_path / "pasta"
    directory.mkdir()
    ev = _local_evidence(repo, project, directory, "sha256:" + "0" * 64)
    item = _item_linked_to(repo, project, stage, ev)

    res = gov.verify_local_sources(project.id)

    assert res.status == ServiceStatus.STALE_SOURCE
    assert res.data is not None and item.id in res.data


def test_versioned_snapshot_integrity_handles_v01_valid_legacy_and_v02_tampering(env) -> None:
    import copy

    from cockpit.domain.enums import SnapshotHashStatus
    from cockpit.domain.security import compute_content_hash
    from cockpit.export.renderer import verify_snapshot_hash, verify_snapshot_integrity

    repo, compiler, _, _ = env
    project, stage = _seed(repo)
    _add_mandatory_fact(repo, project, stage)
    compiled = compiler.compile_route(stage.id, RouteType.FOCUS, budget_limit=2000)

    # 1) Snapshot 0.2.0 íntegro -> VALID
    snap_v02 = copy.deepcopy(compiled.snapshot)
    assert verify_snapshot_integrity(snap_v02) == SnapshotHashStatus.VALID
    assert verify_snapshot_hash(snap_v02) is True

    # 2) Snapshot 0.2.0 adulterado -> TAMPERED
    tampered_v02 = copy.deepcopy(snap_v02)
    tampered_v02["stage"]["objective"] = "Objetivo adulterado"
    assert verify_snapshot_integrity(tampered_v02) == SnapshotHashStatus.TAMPERED
    assert verify_snapshot_hash(tampered_v02) is False

    # 3) Snapshot legado 0.1.0 válido pela regra original 0.1.0 -> VALID
    legacy_core = {
        k: v for k, v in copy.deepcopy(snap_v02).items() if k not in ("approval", "content_hash")
    }
    legacy_core["compiler_version"] = "0.1.0"
    legacy_hash = compute_content_hash(legacy_core)
    legacy_valid = {**legacy_core, "approval": None, "content_hash": legacy_hash}
    assert verify_snapshot_integrity(legacy_valid) == SnapshotHashStatus.VALID
    assert verify_snapshot_hash(legacy_valid) is True

    # 4) Snapshot legado 0.1.0 cujo estimated_tokens foi sobrescrito pós-hash -> LEGACY_UNVERIFIABLE (não TAMPERED)
    legacy_unverifiable = copy.deepcopy(legacy_valid)
    legacy_unverifiable["budget"]["estimated_tokens"] += 17
    assert verify_snapshot_integrity(legacy_unverifiable) == SnapshotHashStatus.LEGACY_UNVERIFIABLE


def test_detect_secrets_flags_credential_patterns_in_nested_payloads() -> None:
    from cockpit.domain.security import detect_secrets

    # Tokens sintéticos montados em tempo de execução para não acionar scanners estáticos
    payload = {
        "headers": ["Bearer " + "x" * 24],
        "keys": {
            "openai": "sk-" + "A1b2C3d4E5" * 3,
            "github": "ghp_" + "9z8y7x6w5v" * 4,
            "aws": "AKIA" + "0123456789ABCDEF",
            "pem": "-----BEGIN " + "RSA PRIVATE KEY-----",
            "cfg": "api_key = " + "notRealSecret123456",
        },
    }

    findings = detect_secrets(payload, field_path="payload")
    rules = {f.rule_name for f in findings}
    paths = {f.field_path for f in findings}

    assert {
        "bearer_token",
        "openai_api_key",
        "github_pat",
        "aws_access_key",
        "private_key_block",
        "generic_secret_assignment",
    } <= rules
    assert "payload.headers[0]" in paths
    assert "payload.keys.openai" in paths
    assert "payload.keys.github" in paths
    assert "payload.keys.aws" in paths


def test_detect_secrets_ignores_safe_technical_text() -> None:
    from cockpit.domain.security import detect_secrets

    safe_payload = {
        "endpoint": "POST /v1/auth/password-reset",
        "content_hash": "sha256:87f6125ade1046d6bfb53f1c64982ddefaca6958af59b8dbc3b2c4f09828fc54",
        "notes": ["Não alterar contrato público", "TTL de 15 minutos em UTC"],
        "env_var_name": "OPENAI_API_KEY",
    }
    assert detect_secrets(safe_payload) == []


def test_canonical_json_hash_is_key_order_independent() -> None:
    from cockpit.domain.security import compute_content_hash

    h1 = compute_content_hash({"b": 2, "a": 1, "nested": {"z": True, "m": "ok"}})
    h2 = compute_content_hash({"nested": {"m": "ok", "z": True}, "a": 1, "b": 2})
    assert h1 == h2
    assert h1.startswith("sha256:")

