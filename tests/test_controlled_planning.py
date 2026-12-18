"""Testes unitários e de persistência SQLite para Planejamento Controlado (Entrega 2C)."""

from __future__ import annotations

import concurrent.futures
import sqlite3
from pathlib import Path

import pytest

from cockpit.domain.enums import (
    EngineeringMemoryType,
    EvidenceSourceType,
    GoalPlanStatus,
    LifecycleState,
    MissionEnvelopeStatus,
    PackageStatus,
    PlanningVerdict,
    RouteType,
)
from cockpit.domain.models import (
    Decision,
    Evidence,
    Package,
    PlannedStepSpec,
    Project,
    Stage,
)
from cockpit.repositories.database import Database
from cockpit.repositories.store import CockpitRepository
from cockpit.services.engineering_memory import EngineeringMemoryService
from cockpit.services.mission_envelope import MissionEnvelopeService
from cockpit.services.planner import (
    ControlledPlannerService,
    PlanningBudgetError,
    PlanningIntegrityError,
    PlanningValidationError,
    validate_step_dag,
)


def _setup(
    tmp_path: Path,
) -> tuple[
    Database,
    CockpitRepository,
    ControlledPlannerService,
    EngineeringMemoryService,
    MissionEnvelopeService,
    str,
    str,
    str,
]:
    db = Database(tmp_path / "cockpit.db")
    repo = CockpitRepository(db)
    project = repo.create_project(Project(name="PlanProj", north_star="Controlled plans"))
    stage = repo.create_stage(
        Stage(project_id=project.id, title="S1", objective="Base stage")
    )
    pkg = repo.save_package(
        Package(
            stage_id=stage.id,
            route=RouteType.FOCUS,
            budget_limit=8000,
            fixed_tokens=100,
            required_tokens=200,
            estimated_tokens=300,
            estimator="char_div_4",
            status=PackageStatus.APPROVED,
            content_hash="sha256:" + "a" * 64,
        ),
        [],
    )
    ev = repo.create_evidence(
        Evidence(
            project_id=project.id,
            source_type=EvidenceSourceType.TEST_RUN,
            locator="pytest::ok",
            notes="passed",
        )
    )
    return (
        db,
        repo,
        ControlledPlannerService(repo),
        EngineeringMemoryService(repo),
        MissionEnvelopeService(repo),
        project.id,
        pkg.id,
        ev.id,
    )


def test_create_plan_generates_draft_envelopes_and_separates_fact_vs_hypothesis(
    tmp_path: Path,
) -> None:
    _, repo, planner, mem_svc, _, project_id, pkg_id, ev_id = _setup(tmp_path)
    dec = repo.create_decision(
        Decision(
            project_id=project_id,
            statement="Usar SQLite",
            rationale="Local-first",
            lifecycle_state=LifecycleState.APPROVED,
        )
    )

    # Fato verificado ACTIVE (deve ir para knowledge_refs)
    fact = mem_svc.record_memory(
        project_id=project_id,
        memory_type=EngineeringMemoryType.VERIFIED_FACT,
        title="WAL ativo",
        summary="SQLite usa WAL.",
        origin_kind="verification",
        origin_ref="v1",
        author="human",
        applicability_scope=["src/cockpit"],
        evidence_ids=[ev_id],
    )
    mem_svc.review_memory(fact.id, approved=True, reviewed_by="human", review_rationale="ok")

    # Hipótese ACTIVE (deve ir apenas para assumptions)
    hyp = mem_svc.record_memory(
        project_id=project_id,
        memory_type=EngineeringMemoryType.HYPOTHESIS,
        title="Índice acelera",
        summary="Índice composto pode reduzir latência.",
        origin_kind="human_note",
        origin_ref="n1",
        author="human",
        applicability_scope=["src/cockpit"],
    )
    mem_svc.review_memory(hyp.id, approved=True, reviewed_by="human", review_rationale="ok")

    # Memória CANDIDATE não revisada (deve ser ignorada)
    mem_svc.record_memory(
        project_id=project_id,
        memory_type=EngineeringMemoryType.LESSON_LEARNED,
        title="Não revisada",
        summary="Ignorar",
        origin_kind="human_note",
        origin_ref="n2",
        author="agent",
        evidence_ids=[ev_id],
    )

    plan = planner.create_plan(
        project_id=project_id,
        goal_id="goal_1",
        objective="Implementar módulo X",
        base_ref="HEAD",
        package_id=pkg_id,
        decision_ids=[dec.id],
        max_missions_per_goal=3,
        max_total_retries_per_goal=2,
        steps=[
            PlannedStepSpec(
                step_key="s1",
                objective="Criar modelo",
                allowed_write_paths=["src/cockpit/mod.py"],
                acceptance_criteria=["pytest passa"],
            ),
            PlannedStepSpec(
                step_key="s2",
                objective="Criar testes",
                allowed_write_paths=["tests/test_mod.py"],
                acceptance_criteria=["cobertura ok"],
                depends_on=["s1"],
            ),
        ],
    )

    assert plan.status == GoalPlanStatus.PLANNED
    assert plan.planning_verdict == PlanningVerdict.ADJUSTED
    assert "hipótese" in plan.verdict_reason.lower()
    assert plan.budget.missions_created_count == 2
    assert len(plan.steps) == 2
    assert plan.steps[1].depends_on_mission_ids == [plan.steps[0].mission_id]

    env1 = repo.get_mission_envelope(plan.steps[0].envelope_id)
    assert env1 is not None
    assert env1.status == MissionEnvelopeStatus.DRAFT
    assert env1.authorized_by is None
    assert any(fact.id in k for k in env1.knowledge_refs)
    assert not any(hyp.id in k for k in env1.knowledge_refs)
    assert any(hyp.id in a for a in env1.assumptions)
    assert not any("Não revisada" in k for k in env1.knowledge_refs)


def test_planner_fails_closed_on_tampered_active_memory(tmp_path: Path) -> None:
    db, _, planner, mem_svc, _, project_id, _, ev_id = _setup(tmp_path)
    fact = mem_svc.record_memory(
        project_id=project_id,
        memory_type=EngineeringMemoryType.VERIFIED_FACT,
        title="Fato íntegro",
        summary="Original",
        origin_kind="verification",
        origin_ref="v1",
        author="human",
        evidence_ids=[ev_id],
    )
    mem_svc.review_memory(fact.id, approved=True, reviewed_by="human", review_rationale="ok")

    with db.transaction() as conn:
        conn.execute(
            "UPDATE engineering_memory SET summary = 'Adulterado' WHERE id = ?",
            (fact.id,),
        )

    with pytest.raises(PlanningIntegrityError):
        planner.create_plan(
            project_id=project_id,
            goal_id="g1",
            objective="Obj",
            base_ref="HEAD",
            max_missions_per_goal=2,
            steps=[
                PlannedStepSpec(
                    step_key="s1",
                    objective="Etapa 1",
                    allowed_write_paths=["src/a.py"],
                    acceptance_criteria=["ok"],
                )
            ],
        )


def test_validate_step_dag_rejects_cycles_self_deps_and_unknown_refs() -> None:
    s = lambda key, deps: PlannedStepSpec(  # noqa: E731
        step_key=key,
        objective=key,
        acceptance_criteria=["ok"],
        depends_on=deps,
    )

    with pytest.raises(PlanningValidationError):
        validate_step_dag([])
    with pytest.raises(PlanningValidationError):
        validate_step_dag([s("a", ["a"])])
    with pytest.raises(PlanningValidationError):
        validate_step_dag([s("a", ["missing"])])
    with pytest.raises(PlanningValidationError):
        validate_step_dag([s("a", ["b"]), s("b", ["a"])])
    with pytest.raises(PlanningValidationError):
        validate_step_dag([s("a", []), s("a", [])])


def test_budget_and_blocked_verdict_do_not_create_envelopes(tmp_path: Path) -> None:
    _, repo, planner, _, _, project_id, _, _ = _setup(tmp_path)

    with pytest.raises(PlanningBudgetError):
        planner.create_plan(
            project_id=project_id,
            goal_id="g1",
            objective="Excede orçamento",
            base_ref="HEAD",
            max_missions_per_goal=1,
            steps=[
                PlannedStepSpec(step_key="s1", objective="1", acceptance_criteria=["ok"]),
                PlannedStepSpec(step_key="s2", objective="2", acceptance_criteria=["ok"]),
            ],
        )
    assert repo.list_mission_envelopes(project_id) == []

    # Conflito allowed_write_paths x forbidden_paths -> BLOCKED sem envelopes criados
    blocked = planner.create_plan(
        project_id=project_id,
        goal_id="g2",
        objective="Bloqueado",
        base_ref="HEAD",
        max_missions_per_goal=2,
        steps=[
            PlannedStepSpec(
                step_key="s1",
                objective="Conflito",
                allowed_write_paths=["src/secret.py"],
                forbidden_paths=["src"],
                acceptance_criteria=["ok"],
            )
        ],
    )
    assert blocked.status == GoalPlanStatus.BLOCKED
    assert blocked.planning_verdict == PlanningVerdict.BLOCKED
    assert "Conflito" in blocked.verdict_reason
    assert blocked.steps == []
    assert repo.list_mission_envelopes(project_id) == []


def test_replan_step_consumes_goal_budget_atomically(tmp_path: Path) -> None:
    _, repo, planner, _, env_svc, project_id, _, _ = _setup(tmp_path)
    plan = planner.create_plan(
        project_id=project_id,
        goal_id="g1",
        objective="Replan",
        base_ref="HEAD",
        max_missions_per_goal=2,
        max_total_retries_per_goal=1,
        steps=[
            PlannedStepSpec(
                step_key="s1",
                objective="Etapa 1",
                allowed_write_paths=["src/x.py"],
                acceptance_criteria=["ok"],
            )
        ],
    )
    step = plan.steps[0]
    env_svc.validate_envelope(step.envelope_id)

    updated_plan, v2 = planner.replan_step(
        plan.id,
        step.id,
        actor="planner",
        replan_rationale="Ajuste de escopo",
        allowed_write_paths=["src/x.py", "src/y.py"],
    )
    assert updated_plan.budget.retries_used_count == 1
    assert updated_plan.steps[0].envelope_id == v2.id
    assert v2.envelope_version == 2
    assert v2.status == MissionEnvelopeStatus.DRAFT

    v1_old = repo.get_mission_envelope(step.envelope_id)
    assert v1_old is not None
    assert v1_old.status == MissionEnvelopeStatus.SUPERSEDED

    # Segunda tentativa deve falhar por GoalBudget esgotado
    env_svc.validate_envelope(v2.id)
    with pytest.raises(PlanningBudgetError):
        planner.replan_step(
            plan.id,
            step.id,
            actor="planner",
            replan_rationale="Sem saldo",
        )


def test_project_scope_validation_for_package_and_decisions(tmp_path: Path) -> None:
    _, repo, planner, _, _, project_id, _, _ = _setup(tmp_path)
    other_proj = repo.create_project(Project(name="Other", north_star="Isolate"))
    other_stage = repo.create_stage(Stage(project_id=other_proj.id, title="S", objective="O"))
    other_pkg = repo.save_package(
        Package(
            stage_id=other_stage.id,
            route=RouteType.FOCUS,
            budget_limit=5000,
            fixed_tokens=50,
            required_tokens=100,
            estimated_tokens=150,
            estimator="char_div_4",
        ),
        [],
    )
    other_dec = repo.create_decision(
        Decision(
            project_id=other_proj.id,
            statement="Outra",
            rationale="Outro projeto",
            lifecycle_state=LifecycleState.APPROVED,
        )
    )

    step = PlannedStepSpec(step_key="s1", objective="E1", acceptance_criteria=["ok"])

    with pytest.raises(PlanningValidationError):
        planner.create_plan(
            project_id=project_id,
            goal_id="g1",
            objective="Cross pkg",
            base_ref="HEAD",
            package_id=other_pkg.id,
            max_missions_per_goal=1,
            steps=[step],
        )

    with pytest.raises(PlanningValidationError):
        planner.create_plan(
            project_id=project_id,
            goal_id="g1",
            objective="Cross dec",
            base_ref="HEAD",
            decision_ids=[other_dec.id],
            max_missions_per_goal=1,
            steps=[step],
        )


def test_migration_013_upgrades_from_user_version_12(tmp_path: Path) -> None:
    db_file = tmp_path / "v12.db"
    conn = sqlite3.connect(db_file)
    try:
        conn.executescript(
            """
            CREATE TABLE projects (id TEXT PRIMARY KEY);
            CREATE TABLE packages (id TEXT PRIMARY KEY);
            CREATE TABLE mission_envelopes (id TEXT PRIMARY KEY);
            PRAGMA user_version = 12;
            """
        )
        conn.commit()
    finally:
        conn.close()

    db = Database(db_file)
    with db.transaction() as check:
        assert int(check.execute("PRAGMA user_version;").fetchone()[0]) == 20
        tables = {
            r[0]
            for r in check.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
        }
        assert "goal_plans" in tables
        assert "goal_plan_steps" in tables


def test_shared_goal_budget_concurrent_plans_and_rollback(tmp_path: Path) -> None:
    _, repo, planner, _, _, project_id, _, _ = _setup(tmp_path)

    # Plano 1 consome 1 de 2 missões permitidas para goal_shared
    p1 = planner.create_plan(
        project_id=project_id,
        goal_id="goal_shared",
        objective="Parte 1",
        base_ref="HEAD",
        max_missions_per_goal=2,
        steps=[PlannedStepSpec(step_key="s1", objective="E1", acceptance_criteria=["ok"])],
    )
    assert p1.budget.missions_created_count == 1
    assert "aprovado" in p1.verdict_reason.lower()

    # Duas chamadas concorrentes tentando criar 1 missão cada (restam 1, logo só 1 pode passar)
    def _create_second(idx: int) -> str:
        planner.create_plan(
            project_id=project_id,
            goal_id="goal_shared",
            objective=f"Concorrente {idx}",
            base_ref="HEAD",
            max_missions_per_goal=2,
            steps=[
                PlannedStepSpec(
                    step_key=f"sc_{idx}", objective=f"EC {idx}", acceptance_criteria=["ok"]
                )
            ],
        )
        return "ok"

    outcomes: list[str] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        futs = [pool.submit(_create_second, 1), pool.submit(_create_second, 2)]
        for fut in futs:
            try:
                outcomes.append(fut.result())
            except PlanningBudgetError:
                outcomes.append("budget_error")

    assert sorted(outcomes) == ["budget_error", "ok"]
    plans = [p for p in repo.list_goal_plans(project_id) if p.goal_id == "goal_shared"]
    assert len(plans) == 2
    assert sum(p.budget.missions_created_count for p in plans) == 2
    assert len(repo.list_mission_envelopes(project_id)) == 2


def test_decisions_lifecycle_and_package_status_hash_validation(tmp_path: Path) -> None:
    _, repo, planner, _, _, project_id, pkg_id, _ = _setup(tmp_path)
    stage = repo.list_stages(project_id)[0]
    step = PlannedStepSpec(step_key="s1", objective="E1", acceptance_criteria=["ok"])

    dec_approved = repo.create_decision(
        Decision(
            project_id=project_id,
            statement="Vigente",
            rationale="OK",
            lifecycle_state=LifecycleState.APPROVED,
        )
    )
    dec_revoked = repo.create_decision(
        Decision(
            project_id=project_id,
            statement="Revogada",
            rationale="Não vale",
            lifecycle_state=LifecycleState.REVOKED,
        )
    )
    dec_superseded = repo.create_decision(
        Decision(
            project_id=project_id,
            statement="Supersedida",
            rationale="Antiga",
            lifecycle_state=LifecycleState.SUPERSEDED,
        )
    )

    for bad_dec in (dec_revoked, dec_superseded):
        with pytest.raises(PlanningValidationError):
            planner.create_plan(
                project_id=project_id,
                goal_id="g_dec",
                objective="Decisão inválida",
                base_ref="HEAD",
                package_id=pkg_id,
                decision_ids=[bad_dec.id],
                max_missions_per_goal=1,
                steps=[step],
            )

    # Package em DRAFT (não aprovado) e Package APPROVED sem content_hash
    pkg_draft = repo.save_package(
        Package(
            stage_id=stage.id,
            version=2,
            route=RouteType.FOCUS,
            budget_limit=5000,
            fixed_tokens=50,
            required_tokens=100,
            estimated_tokens=150,
            estimator="char_div_4",
            status=PackageStatus.DRAFT,
            content_hash="sha256:" + "b" * 64,
        ),
        [],
    )
    pkg_no_hash = repo.save_package(
        Package(
            stage_id=stage.id,
            version=3,
            route=RouteType.FOCUS,
            budget_limit=5000,
            fixed_tokens=50,
            required_tokens=100,
            estimated_tokens=150,
            estimator="char_div_4",
            status=PackageStatus.APPROVED,
            content_hash="",
        ),
        [],
    )

    for bad_pkg in (pkg_draft, pkg_no_hash):
        with pytest.raises(PlanningValidationError):
            planner.create_plan(
                project_id=project_id,
                goal_id="g_pkg",
                objective="Pkg inválido",
                base_ref="HEAD",
                package_id=bad_pkg.id,
                decision_ids=[dec_approved.id],
                max_missions_per_goal=1,
                steps=[step],
            )

    # CLARIFICATION_REQUIRED persiste verdict_reason sem criar envelopes
    clar = planner.create_plan(
        project_id=project_id,
        goal_id="g_clar",
        objective="Ambíguo",
        base_ref="HEAD",
        package_id=pkg_id,
        decision_ids=[dec_approved.id],
        max_missions_per_goal=1,
        requires_clarification=True,
        steps=[step],
    )
    assert clar.planning_verdict == PlanningVerdict.CLARIFICATION_REQUIRED
    assert clar.verdict_reason != ""
    assert clar.steps == []
