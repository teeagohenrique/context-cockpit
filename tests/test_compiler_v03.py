"""Testes da calibração do compilador v0.3.0 (skills fora de escopo em Tier 3 + compatibilidade 0.1/0.2)."""

from __future__ import annotations

import copy
from pathlib import Path

from cockpit import COMPILER_VERSION
from cockpit.domain.enums import (
    LifecycleState,
    ReasonCode,
    RouteType,
    SelectionDecision,
    SnapshotHashStatus,
)
from cockpit.domain.models import Project, ProjectSkill, Skill, Stage
from cockpit.domain.security import compute_content_hash
from cockpit.export.renderer import verify_snapshot_integrity
from cockpit.repositories.database import Database
from cockpit.repositories.store import CockpitRepository
from cockpit.services.compiler import ContextCompiler


def _setup_repo_with_skills(tmp_path: Path) -> tuple[CockpitRepository, ContextCompiler, Stage, Skill, Skill]:
    db = Database(tmp_path / "compiler_v03.db")
    repo = CockpitRepository(db)
    compiler = ContextCompiler(repo)

    project = repo.create_project(Project(name="Test", north_star="Calibrar skills"))
    stage = repo.create_stage(
        Stage(
            project_id=project.id,
            title="Etapa de testes",
            objective="Escrever testes",
            scope=["frontend", "testing"],
            done_criteria=["Passar"],
        )
    )

    matching_skill = repo.create_skill(
        Skill(
            name="tdd-skill",
            description="TDD para testes",
            body_markdown="Escreva testes primeiro.",
            tags=["testing"],
            repo_url="https://example.com/tdd",
            skill_path="tdd/SKILL.md",
            commit_sha="aaa111",
            license="MIT",
            review_state=LifecycleState.APPROVED,
        )
    )
    off_scope_skill = repo.create_skill(
        Skill(
            name="sec-skill",
            description="Auditoria de segurança",
            body_markdown="Verifique OWASP.",
            tags=["security"],
            repo_url="https://example.com/sec",
            skill_path="sec/SKILL.md",
            commit_sha="bbb222",
            license="MIT",
            review_state=LifecycleState.APPROVED,
        )
    )
    for skl in (matching_skill, off_scope_skill):
        repo.set_project_skill(
            ProjectSkill(
                project_id=project.id,
                skill_id=skl.id,
                enabled=True,
                approved_by="human",
            )
        )
    return repo, compiler, stage, matching_skill, off_scope_skill


def test_compiler_v03_excludes_off_scope_skills_and_allows_manual_override(tmp_path: Path) -> None:
    assert COMPILER_VERSION == "0.4.0"
    _, compiler, stage, matching_skill, off_scope_skill = _setup_repo_with_skills(tmp_path)

    for route in (RouteType.FOCUS, RouteType.COVERAGE):
        compiled = compiler.compile_route(stage.id, route=route, budget_limit=1200)
        by_id = {c.entity_id: c for c in compiled.candidates if c.entity_type == "skill"}

        assert by_id[matching_skill.id].decision == SelectionDecision.INCLUDED
        assert by_id[off_scope_skill.id].decision == SelectionDecision.EXCLUDED
        assert by_id[off_scope_skill.id].reason_code == ReasonCode.EXCLUDED_LOW_RELEVANCE

    # Inclusão manual na Sala de Decisão (optional_overrides) continua funcionando
    overridden = compiler.compile_route(
        stage.id,
        route=RouteType.FOCUS,
        budget_limit=1200,
        optional_overrides={off_scope_skill.id: SelectionDecision.INCLUDED},
    )
    by_id_override = {c.entity_id: c for c in overridden.candidates if c.entity_type == "skill"}
    assert by_id_override[off_scope_skill.id].decision == SelectionDecision.INCLUDED


def test_historical_v01_and_v02_snapshots_remain_valid_under_v03(tmp_path: Path) -> None:
    _, compiler, stage, _, _ = _setup_repo_with_skills(tmp_path)
    compiled = compiler.compile_route(stage.id, route=RouteType.FOCUS, budget_limit=1200)

    # Snapshot v0.3.0 atual -> VALID
    assert verify_snapshot_integrity(compiled.snapshot) == SnapshotHashStatus.VALID

    # Snapshot histórico v0.2.0 -> VALID
    snap_v02 = copy.deepcopy(compiled.snapshot)
    snap_v02["compiler_version"] = "0.2.0"
    stable_v02 = {
        k: v for k, v in snap_v02.items() if k not in ("approval", "content_hash", "budget")
    }
    stable_v02["budget"] = {
        k: v for k, v in snap_v02["budget"].items() if k != "estimated_tokens"
    }
    snap_v02["content_hash"] = compute_content_hash(stable_v02)
    assert verify_snapshot_integrity(snap_v02) == SnapshotHashStatus.VALID

    # Snapshot histórico v0.1.0 -> VALID
    legacy_core = {
        k: v for k, v in copy.deepcopy(compiled.snapshot).items() if k not in ("approval", "content_hash")
    }
    legacy_core["compiler_version"] = "0.1.0"
    legacy_v01 = {**legacy_core, "approval": None, "content_hash": compute_content_hash(legacy_core)}
    assert verify_snapshot_integrity(legacy_v01) == SnapshotHashStatus.VALID
