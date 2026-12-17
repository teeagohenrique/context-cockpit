"""Testes de contrato da divulgação progressiva de skills (N1/N2/N3) e do orçamento.

Escopo: comprovar o comportamento ATUAL do compilador frente a docs/PRODUCT_SPEC.md
(seções 5 e 10.2), sem alterar código de produção.

- Testes comuns: comportamento já conforme à especificação.
- `xfail(strict=True)`: lacunas confirmadas na auditoria (pendências B, D e E). Cada uma
  documenta o comportamento esperado e passa a falhar o CI (XPASS estrito) assim que o
  defeito for corrigido, forçando a remoção do marcador.
- O fluxo N3 no compilador (pendências A e C) depende do ADR-018 e não é testado aqui,
  exceto pelo teste de caracterização que registra o estado atual.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from cockpit.domain.enums import (
    BlockingCode,
    ContextItemType,
    IncludedLevel,
    LifecycleState,
    ReasonCode,
    RouteType,
    SelectionDecision,
    ServiceStatus,
)
from cockpit.domain.models import (
    ContextItem,
    Decision,
    Project,
    ProjectSkill,
    Skill,
    Stage,
)
from cockpit.export.renderer import (
    CharDiv4Estimator,
    build_canonical_snapshot,
    render_package_markdown,
)
from cockpit.repositories.database import Database
from cockpit.repositories.store import CockpitRepository
from cockpit.services.compiler import ContextCompiler

BODY_MARKER = "CORPO-INTEGRAL-DA-SKILL"
RESOURCE_MARKER = "RECURSO-N3-CONTEUDO-UNICO"
BIG_BUDGET = 100_000


@pytest.fixture()
def env(tmp_path: Path):
    repo = CockpitRepository(Database(tmp_path / "contract.db"))
    return repo, ContextCompiler(repo)


def _project_and_stage(repo: CockpitRepository) -> tuple[Project, Stage]:
    project = repo.create_project(
        Project(name="Contrato N1/N2/N3", north_star="Divulgação progressiva previsível.")
    )
    stage = repo.create_stage(
        Stage(
            project_id=project.id,
            title="Etapa de auth",
            objective="Validar a divulgação progressiva de skills.",
            scope=["auth"],
            done_criteria=["Contrato verificado."],
        )
    )
    return project, stage


def _mandatory_fact(repo: CockpitRepository, project: Project, stage: Stage) -> None:
    repo.create_context_item(
        ContextItem(
            project_id=project.id,
            stage_id=stage.id,
            item_type=ContextItemType.HARD_FACT,
            title="Fato obrigatório",
            payload={"regra": "valor exato"},
            lifecycle_state=LifecycleState.APPROVED,
            mandatory=True,
        )
    )


def _skill(
    repo: CockpitRepository,
    project: Project,
    *,
    name: str = "auth-skill",
    review_state: LifecycleState = LifecycleState.APPROVED,
    resources: list[dict] | None = None,
) -> Skill:
    skill = repo.create_skill(
        Skill(
            name=name,
            description="Skill de autenticação para o contrato.",
            body_markdown=f"{BODY_MARKER} " + "Instruções detalhadas. " * 60,
            resources=resources or [],
            tags=["auth"],
            repo_url="https://example.com/skills",
            skill_path=f"skills/{name}/SKILL.md",
            commit_sha="abc1234",
            license="MIT",
            review_state=review_state,
        )
    )
    repo.set_project_skill(
        ProjectSkill(project_id=project.id, skill_id=skill.id, enabled=True, approved_by="human")
    )
    return skill


def _by_id(result) -> dict:
    return {c.entity_id: c for c in result.candidates}


def _calibrate(compiler: ContextCompiler, stage: Stage, skill: Skill) -> tuple[int, int]:
    """Retorna (reserva_obrigatória, custo_da_skill_em_N2) medidos pelo próprio compilador.

    O espaço opcional é `budget - fixed_tokens - required_tokens`; por isso a reserva
    obrigatória usa essas duas parcelas, e não `estimated_tokens` (medido sobre o artefato).
    """
    big = compiler.compile_route(stage.id, RouteType.FOCUS, BIG_BUDGET)
    skill_n2 = _by_id(big)[skill.id].estimated_tokens
    return big.fixed_tokens + big.required_tokens, skill_n2


# --- N1 / N2: o que é entregue em cada nível ------------------------------------------


def test_skill_in_n2_delivers_full_body_in_snapshot_and_markdown(env) -> None:
    repo, compiler = env
    project, stage = _project_and_stage(repo)
    _mandatory_fact(repo, project, stage)
    skill = _skill(repo, project)

    focus = compiler.compile_route(stage.id, RouteType.FOCUS, BIG_BUDGET)

    cand = _by_id(focus)[skill.id]
    assert cand.decision == SelectionDecision.INCLUDED
    assert cand.included_level == IncludedLevel.N2
    assert focus.snapshot["skills"][0]["body_included"] is True
    assert BODY_MARKER in focus.snapshot["skills"][0]["body_markdown"]
    assert BODY_MARKER in focus.markdown_render
    assert '<untrusted_skill name="auth-skill">' in focus.markdown_render


def test_skill_in_n1_does_not_leak_body_and_declares_it(env) -> None:
    repo, compiler = env
    project, stage = _project_and_stage(repo)
    _mandatory_fact(repo, project, stage)
    skill = _skill(repo, project)
    base, n2 = _calibrate(compiler, stage, skill)

    # Cobertura rebaixa a skill para N1 (rota definida para amplitude).
    coverage = compiler.compile_both_routes(stage.id, budget_limit=base + n2 - 1)[
        RouteType.COVERAGE
    ]

    cand = _by_id(coverage)[skill.id]
    assert cand.included_level == IncludedLevel.N1
    snap_skill = coverage.snapshot["skills"][0]
    assert snap_skill["body_included"] is False
    assert "body_markdown" not in snap_skill
    assert BODY_MARKER not in coverage.markdown_render
    assert "não enviado" in coverage.markdown_render.lower()
    # O aviso geral de segurança cita o delimitador; o bloco da skill, não.
    assert "<untrusted_skill name=" not in coverage.markdown_render


# --- Rebaixamento por orçamento e exclusão ---------------------------------------------


def test_focus_downgrades_skill_n2_to_n1_when_only_n1_fits(env) -> None:
    repo, compiler = env
    project, stage = _project_and_stage(repo)
    _mandatory_fact(repo, project, stage)
    skill = _skill(repo, project)
    base, n2 = _calibrate(compiler, stage, skill)

    focus = compiler.compile_route(stage.id, RouteType.FOCUS, budget_limit=base + n2 - 1)

    assert focus.status == ServiceStatus.OK
    cand = _by_id(focus)[skill.id]
    assert cand.decision == SelectionDecision.INCLUDED
    assert cand.included_level == IncludedLevel.N1
    assert cand.estimated_tokens < n2
    assert focus.snapshot["skills"][0]["body_included"] is False
    assert BODY_MARKER not in focus.markdown_render
    assert "<untrusted_skill name=" not in focus.markdown_render
    assert focus.estimated_tokens <= focus.budget_limit


def test_focus_budget_downgrade_does_not_claim_coverage_reason(env) -> None:
    repo, compiler = env
    project, stage = _project_and_stage(repo)
    _mandatory_fact(repo, project, stage)
    skill = _skill(repo, project)
    base, n2 = _calibrate(compiler, stage, skill)

    focus = compiler.compile_route(stage.id, RouteType.FOCUS, budget_limit=base + n2 - 1)

    cand = _by_id(focus)[skill.id]
    assert cand.included_level == IncludedLevel.N1
    assert cand.reason_code == ReasonCode.DOWNGRADED_BUDGET
    assert cand.reason_code != ReasonCode.DOWNGRADED_FOR_COVERAGE


def test_coverage_downgrade_reason_matches_coverage_strategy(env) -> None:
    repo, compiler = env
    project, stage = _project_and_stage(repo)
    _mandatory_fact(repo, project, stage)
    skill = _skill(repo, project)
    base, n2 = _calibrate(compiler, stage, skill)

    coverage = compiler.compile_both_routes(stage.id, budget_limit=base + n2 - 1)[
        RouteType.COVERAGE
    ]

    cand = _by_id(coverage)[skill.id]
    assert cand.included_level == IncludedLevel.N1
    assert cand.reason_code == ReasonCode.DOWNGRADED_FOR_COVERAGE
    assert "amplitude" in cand.reason_text.lower()


def test_focus_vs_coverage_trades_skill_depth_for_tier2_breadth_under_same_budget(env) -> None:
    """Sob disputa real, Foco preserva N2 e exclui Tier 2; Cobertura rebaixa para N1 e inclui Tier 2."""
    repo, compiler = env
    project, stage = _project_and_stage(repo)
    _mandatory_fact(repo, project, stage)
    skill = _skill(repo, project)

    tier2_statement = "Manter compatibilidade com clientes v1 em todas as rotas de auth."
    tier2_decision = repo.create_decision(
        Decision(
            project_id=project.id,
            stage_id=None,
            statement=tier2_statement,
            rationale="Clientes legados ainda consomem o contrato atual e exigem compatibilidade.",
            scope=["legacy-clients"],
            lifecycle_state=LifecycleState.APPROVED,
        )
    )

    big_focus = compiler.compile_route(stage.id, RouteType.FOCUS, BIG_BUDGET)
    base = big_focus.fixed_tokens + big_focus.required_tokens
    n2_tokens = _by_id(big_focus)[skill.id].estimated_tokens
    tier2_tokens = _by_id(big_focus)[tier2_decision.id].estimated_tokens
    assert tier2_tokens >= 2

    # Teto onde cabe base + skill N2, mas não cabe base + skill N2 + decisão Tier 2.
    contested_budget = base + n2_tokens + tier2_tokens - 1
    routes = compiler.compile_both_routes(stage.id, budget_limit=contested_budget)
    focus = routes[RouteType.FOCUS]
    coverage = routes[RouteType.COVERAGE]

    assert focus.status == ServiceStatus.OK
    assert coverage.status == ServiceStatus.OK
    assert focus.content_hash != coverage.content_hash

    focus_by_id = _by_id(focus)
    cov_by_id = _by_id(coverage)

    # Foco: profundidade (skill em N2) às custas do item adjacente Tier 2
    assert focus_by_id[skill.id].decision == SelectionDecision.INCLUDED
    assert focus_by_id[skill.id].included_level == IncludedLevel.N2
    assert BODY_MARKER in focus.markdown_render
    assert focus_by_id[tier2_decision.id].decision == SelectionDecision.EXCLUDED
    assert focus_by_id[tier2_decision.id].reason_code == ReasonCode.EXCLUDED_BUDGET
    assert tier2_statement not in focus.markdown_render

    # Cobertura: amplitude (rebaixa skill para N1 e inclui decisão adjacente Tier 2)
    assert cov_by_id[skill.id].decision == SelectionDecision.INCLUDED
    assert cov_by_id[skill.id].included_level == IncludedLevel.N1
    assert cov_by_id[skill.id].reason_code == ReasonCode.DOWNGRADED_FOR_COVERAGE
    assert coverage.snapshot["skills"][0]["body_included"] is False
    assert BODY_MARKER not in coverage.markdown_render
    assert cov_by_id[tier2_decision.id].decision == SelectionDecision.INCLUDED
    assert cov_by_id[tier2_decision.id].reason_code == ReasonCode.INCLUDED_FOR_COVERAGE
    assert tier2_statement in coverage.markdown_render


def test_skill_is_excluded_by_budget_when_not_even_n1_fits(env) -> None:
    repo, compiler = env
    project, stage = _project_and_stage(repo)
    _mandatory_fact(repo, project, stage)
    skill = _skill(repo, project)
    base, _ = _calibrate(compiler, stage, skill)

    focus = compiler.compile_route(stage.id, RouteType.FOCUS, budget_limit=base + 1)

    assert focus.status == ServiceStatus.OK
    cand = _by_id(focus)[skill.id]
    assert cand.decision == SelectionDecision.EXCLUDED
    assert cand.included_level is None
    assert cand.reason_code == ReasonCode.EXCLUDED_BUDGET
    assert focus.snapshot["skills"] == []
    assert skill.name not in focus.markdown_render
    assert BODY_MARKER not in focus.markdown_render


# --- Obrigatório nunca é omitido em silêncio ------------------------------------------


def test_mandatory_content_above_budget_blocks_without_silent_omission(env) -> None:
    repo, compiler = env
    project, stage = _project_and_stage(repo)
    mandatory_fact = repo.create_context_item(
        ContextItem(
            project_id=project.id,
            stage_id=stage.id,
            item_type=ContextItemType.HARD_FACT,
            title="Schema obrigatório grande",
            payload={"campos": [f"campo_{i}" for i in range(80)]},
            lifecycle_state=LifecycleState.APPROVED,
            mandatory=True,
        )
    )

    focus = compiler.compile_route(stage.id, RouteType.FOCUS, budget_limit=50)

    assert focus.status == ServiceStatus.OVER_BUDGET
    assert focus.can_approve is False
    assert BlockingCode.OVER_BUDGET in {b.code for b in focus.blockers}
    assert focus.blocking_reasons
    snapshot_fact_ids = {item["id"] for item in focus.snapshot["hard_facts"]}
    assert mandatory_fact.id in snapshot_fact_ids
    assert _by_id(focus)[mandatory_fact.id].decision == SelectionDecision.INCLUDED


# --- Elegibilidade de skill ---------------------------------------------------------------


def test_skill_not_approved_is_excluded_with_explicit_reason(env) -> None:
    repo, compiler = env
    project, stage = _project_and_stage(repo)
    _mandatory_fact(repo, project, stage)
    skill = _skill(repo, project, name="draft-skill", review_state=LifecycleState.IN_REVIEW)

    focus = compiler.compile_route(stage.id, RouteType.FOCUS, BIG_BUDGET)

    cand = _by_id(focus)[skill.id]
    assert cand.decision == SelectionDecision.EXCLUDED
    assert cand.included_level is None
    assert cand.reason_code == ReasonCode.NOT_APPROVED
    assert focus.snapshot["skills"] == []
    assert skill.name not in focus.markdown_render
    assert BODY_MARKER not in focus.markdown_render


# --- N3: estado atual (depende do ADR-018) ---------------------------------------------


def test_current_compiler_selects_only_n1_or_n2_pending_adr018(env) -> None:
    """Caracterização (pendências A e C): o compilador não escolhe N3 nem autoriza recursos.

    Quando o ADR-018 for implementado, este teste deve ser substituído pelos testes de
    seleção e autorização de recursos N3.
    """
    repo, compiler = env
    project, stage = _project_and_stage(repo)
    _mandatory_fact(repo, project, stage)
    skill = _skill(
        repo, project, resources=[{"name": "checklist.md", "content": RESOURCE_MARKER}]
    )

    routes = compiler.compile_both_routes(stage.id, budget_limit=BIG_BUDGET)

    for result in routes.values():
        cand = _by_id(result)[skill.id]
        assert cand.included_level in (IncludedLevel.N1, IncludedLevel.N2)
        assert cand.included_level != IncludedLevel.N3
        assert "resources" not in result.snapshot["skills"][0]
        assert RESOURCE_MARKER not in result.markdown_render


# --- Lacunas confirmadas que precisam ser corrigidas antes de habilitar o N3 --------------


def test_estimator_counts_resources_when_level_is_n3(env) -> None:
    repo, compiler = env
    project, _ = _project_and_stage(repo)
    skill = _skill(repo, project)
    selected = [
        {
            "path": "references/checklist.md",
            "sha256": "sha256:" + "a" * 64,
            "content": RESOURCE_MARKER * 40,
        }
    ]

    n2_cost = compiler._estimate_skill(skill, IncludedLevel.N2)
    n3_cost = compiler._estimate_skill(skill, IncludedLevel.N3, selected_resources=selected)

    assert n3_cost > n2_cost


def test_markdown_delivers_same_resources_as_json_snapshot_for_n3() -> None:
    project = Project(name="Demo", north_star="Consistência JSON e Markdown")
    stage = Stage(
        project_id=project.id,
        title="Etapa",
        objective="Exportar N3",
        scope=["export"],
        done_criteria=["JSON e Markdown coerentes"],
    )
    skill = Skill(
        name="n3-skill",
        description="Skill com recurso.",
        body_markdown="Corpo da skill.",
        repo_url="https://example.com/skills",
        skill_path="skills/n3/SKILL.md",
        commit_sha="abc1234",
        license="MIT",
        review_state=LifecycleState.APPROVED,
    )
    selected = [
        {
            "path": "references/checklist.md",
            "sha256": "sha256:" + "a" * 64,
            "content": RESOURCE_MARKER,
        }
    ]

    snapshot, _ = build_canonical_snapshot(
        project=project,
        stage=stage,
        route=RouteType.FOCUS,
        budget_limit=1200,
        estimated_tokens=100,
        estimator=CharDiv4Estimator(),
        included_items=[],
        included_decisions=[],
        included_skills=[(skill, IncludedLevel.N3)],
        candidates=[],
        included_skill_resources={skill.id: selected},
    )

    rendered = render_package_markdown(snapshot)
    assert RESOURCE_MARKER in str(snapshot["skills"][0]["selected_resources"])
    assert "references/checklist.md" in rendered
    assert "sha256:" + "a" * 64 in rendered
    assert RESOURCE_MARKER in rendered
