"""Testes unitários de exportação determinística (renderer.py)."""

from __future__ import annotations

from cockpit.domain.enums import (
    ContextItemType,
    IncludedLevel,
    LifecycleState,
    RouteType,
    SnapshotHashStatus,
    VerificationState,
)
from cockpit.domain.models import ContextItem, Decision, Project, Skill, Stage
from cockpit.export.renderer import (
    CharDiv4Estimator,
    build_canonical_snapshot,
    format_skill_payload,
    render_package_markdown,
    verify_snapshot_integrity,
)


def _sample_skill() -> Skill:
    return Skill(
        name="tdd-guide",
        description="Guia de TDD.",
        body_markdown="## Regras de TDD\nEscreva o teste antes.",
        resources=[{"name": "checklist.md", "content": "item 1"}],
        repo_url="https://example.com/skills",
        skill_path="skills/tdd/SKILL.md",
        commit_sha="abc1234",
        license="MIT",
        review_state=LifecycleState.APPROVED,
    )


def test_char_div_4_estimator_handles_empty_and_non_empty() -> None:
    est = CharDiv4Estimator()
    assert est.count("") == 0
    assert est.count("a") == 1
    assert est.count("abcd") == 1
    assert est.count("abcde") == 2


def test_format_skill_payload_progressive_levels_n1_n2_n3() -> None:
    skill = _sample_skill()

    n1 = format_skill_payload(skill, IncludedLevel.N1)
    assert n1["body_included"] is False
    assert "body_markdown" not in n1
    assert "N2" in n1["notice"]

    n2 = format_skill_payload(skill, IncludedLevel.N2)
    assert n2["body_included"] is True
    assert n2["body_markdown"] == skill.body_markdown
    assert "resources" not in n2

    n3 = format_skill_payload(skill, IncludedLevel.N3)
    assert n3["body_included"] is True
    assert n3["resources"] == skill.resources


def test_build_snapshot_and_markdown_preserves_hard_fact_and_n1_notice() -> None:
    project = Project(name="Demo", north_star="Confiabilidade")
    stage = Stage(
        project_id=project.id,
        title="Etapa 1",
        objective="Exportar snapshot fiel",
        scope=["export"],
        done_criteria=["Hash válido"],
    )
    fact = ContextItem(
        project_id=project.id,
        stage_id=stage.id,
        item_type=ContextItemType.HARD_FACT,
        title="Contrato exato",
        payload={"endpoint": "/v1/reset", "ttl_minutes": 15},
        lifecycle_state=LifecycleState.APPROVED,
        verification_state=VerificationState.VERIFIED,
        mandatory=True,
    )
    decision = Decision(
        project_id=project.id,
        stage_id=stage.id,
        statement="Preservar contrato v1",
        rationale="Compatibilidade mobile",
    )
    skill = _sample_skill()

    snapshot, content_hash = build_canonical_snapshot(
        project=project,
        stage=stage,
        route=RouteType.COVERAGE,
        budget_limit=1200,
        estimated_tokens=320,
        estimator=CharDiv4Estimator(),
        included_items=[fact],
        included_decisions=[decision],
        included_skills=[(skill, IncludedLevel.N1)],
        candidates=[],
    )

    assert content_hash.startswith("sha256:")
    assert verify_snapshot_integrity(snapshot) == SnapshotHashStatus.VALID

    # Snapshot sem content_hash válido deve falhar como TAMPERED
    broken = {**snapshot, "content_hash": "invalido"}
    assert verify_snapshot_integrity(broken) == SnapshotHashStatus.TAMPERED

    md = render_package_markdown(snapshot)
    assert "## Fatos Rígidos" in md
    assert '"/v1/reset"' in md
    assert '"ttl_minutes": 15' in md
    assert "Preservar contrato v1" in md
    assert "tdd-guide" in md
    assert "N1" in md
