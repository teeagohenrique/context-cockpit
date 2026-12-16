"""Testes HTTP somente-leitura para as rotas L2 (Memória, Planejamento e Envelopes)."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from cockpit.api.app import create_app
from cockpit.domain.enums import (
    EngineeringMemoryType,
    EvidenceSourceType,
    MemoryValidityStatus,
    MissionEnvelopeStatus,
    PlanningVerdict,
)
from cockpit.domain.models import Evidence, PlannedStepSpec, Project
from cockpit.repositories.database import Database
from cockpit.repositories.store import CockpitRepository
from cockpit.services.engineering_memory import EngineeringMemoryService
from cockpit.services.mission_envelope import MissionEnvelopeService
from cockpit.services.planner import ControlledPlannerService


def _seed_l2_fixture(db_path: Path) -> dict[str, str]:
    db = Database(db_path)
    repo = CockpitRepository(db)
    mem_svc = EngineeringMemoryService(repo)
    planner = ControlledPlannerService(repo)
    env_svc = MissionEnvelopeService(repo)

    project = repo.create_project(Project(name="L2 API Project", north_star="Validar L2 GET"))
    evidence = repo.create_evidence(
        Evidence(
            project_id=project.id,
            source_type=EvidenceSourceType.LOCAL_FILE,
            locator="src/cockpit/api/l2_routes.py",
        )
    )

    # Memória ativa e aprovada
    active_mem = mem_svc.record_memory(
        project_id=project.id,
        memory_type=EngineeringMemoryType.VERIFIED_FACT,
        title="Fato verificado",
        summary="Rota GET deve falhar fechado em IDs inexistentes.",
        origin_kind="code_review",
        origin_ref="PR#42",
        author="reviewer",
        applicability_scope=["src/cockpit/api"],
        tags=["api", "security"],
        evidence_ids=[evidence.id],
    )
    active_mem = mem_svc.review_memory(
        active_mem.id,
        approved=True,
        reviewed_by="lead",
        review_rationale="Evidência conferida.",
    )

    # Memória candidata (não revisada)
    cand_mem = mem_svc.record_memory(
        project_id=project.id,
        memory_type=EngineeringMemoryType.HYPOTHESIS,
        title="Hipótese aberta",
        summary="Cache pode acelerar consultas repetidas.",
        origin_kind="observation",
        origin_ref="obs-1",
        author="dev",
        applicability_scope=["src/cockpit/repositories"],
        tags=["perf"],
    )

    # Memória obsoleta (STALE) — excluída por padrão
    stale_mem = mem_svc.record_memory(
        project_id=project.id,
        memory_type=EngineeringMemoryType.LESSON_LEARNED,
        title="Lição antiga",
        summary="Padrão legado substituído.",
        origin_kind="postmortem",
        origin_ref="pm-1",
        author="dev",
        applicability_scope=["src/cockpit/api"],
        tags=["legacy"],
        evidence_ids=[evidence.id],
    )
    stale_mem = mem_svc.review_memory(
        stale_mem.id,
        approved=True,
        reviewed_by="lead",
        review_rationale="Válida na época.",
    )
    stale_mem = mem_svc.mark_stale(
        stale_mem.id,
        actor="lead",
        rationale="Substituída pela arquitetura atual.",
    )

    plan = planner.create_plan(
        project_id=project.id,
        goal_id="goal_l2_ui",
        objective="Expor dados de planejamento na UI",
        base_ref="HEAD",
        steps=[
            PlannedStepSpec(
                step_key="step_api",
                objective="Criar rotas GET",
                allowed_write_paths=["src/cockpit/api"],
                acceptance_criteria=["pytest pass"],
            ),
            PlannedStepSpec(
                step_key="step_ui",
                objective="Integrar frontend",
                allowed_write_paths=["frontend/src"],
                acceptance_criteria=["build pass"],
                depends_on=["step_api"],
            ),
        ],
        max_missions_per_goal=4,
        max_total_retries_per_goal=2,
        actor="architect",
    )
    first_envelope_id = plan.steps[0].envelope_id
    env_svc.validate_envelope(first_envelope_id, actor="validator")

    return {
        "project_id": project.id,
        "active_mem_id": active_mem.id,
        "cand_mem_id": cand_mem.id,
        "stale_mem_id": stale_mem.id,
        "plan_id": plan.id,
        "first_envelope_id": first_envelope_id,
        "first_mission_id": plan.steps[0].mission_id,
    }


def test_l2_get_routes_fail_closed_404_for_missing_ids(tmp_path: Path) -> None:
    db_path = tmp_path / "l2_404.db"
    _seed_l2_fixture(db_path)

    with TestClient(create_app(db_path)) as client:
        for url in (
            "/api/projects/prj_missing/memories",
            "/api/memories/mem_missing/events",
            "/api/projects/prj_missing/plans",
            "/api/projects/prj_missing/envelopes",
            "/api/envelopes/env_missing/transitions",
        ):
            res = client.get(url)
            assert res.status_code == 404, f"{url} returned {res.status_code}"


def test_l2_get_memories_filters_and_historical_toggle(tmp_path: Path) -> None:
    db_path = tmp_path / "l2_mem.db"
    ids = _seed_l2_fixture(db_path)

    with TestClient(create_app(db_path)) as client:
        # Por padrão exclui STALE/SUPERSEDED/RETIRED
        res_default = client.get(f"/api/projects/{ids['project_id']}/memories")
        assert res_default.status_code == 200
        returned_ids = {m["id"] for m in res_default.json()}
        assert returned_ids == {ids["active_mem_id"], ids["cand_mem_id"]}

        # Toggle include_historical=true inclui STALE
        res_hist = client.get(
            f"/api/projects/{ids['project_id']}/memories",
            params={"include_historical": "true"},
        )
        assert res_hist.status_code == 200
        assert {m["id"] for m in res_hist.json()} == {
            ids["active_mem_id"],
            ids["cand_mem_id"],
            ids["stale_mem_id"],
        }

        # Filtros combinados: tag + scope_prefix + memory_type + validity_status
        res_filtered = client.get(
            f"/api/projects/{ids['project_id']}/memories",
            params={
                "memory_type": EngineeringMemoryType.VERIFIED_FACT.value,
                "validity_status": MemoryValidityStatus.ACTIVE.value,
                "tag": "API",
                "scope_prefix": "src/cockpit/api/l2_routes.py",
            },
        )
        assert res_filtered.status_code == 200
        assert [m["id"] for m in res_filtered.json()] == [ids["active_mem_id"]]

        # scope_prefix inválido falha fechado com 422
        res_bad_scope = client.get(
            f"/api/projects/{ids['project_id']}/memories",
            params={"scope_prefix": "../escape"},
        )
        assert res_bad_scope.status_code == 422


def test_l2_get_memory_events_plans_envelopes_and_transitions(tmp_path: Path) -> None:
    db_path = tmp_path / "l2_plan.db"
    ids = _seed_l2_fixture(db_path)

    with TestClient(create_app(db_path)) as client:
        # Eventos da memória obsoleta (recorded -> approved -> marked_stale)
        ev_res = client.get(f"/api/memories/{ids['stale_mem_id']}/events")
        assert ev_res.status_code == 200
        events = ev_res.json()
        assert [e["event_type"] for e in events] == ["recorded", "reviewed_approved", "marked_stale"]

        # Planos do projeto
        plans_res = client.get(f"/api/projects/{ids['project_id']}/plans")
        assert plans_res.status_code == 200
        plans = plans_res.json()
        assert len(plans) == 1
        assert plans[0]["id"] == ids["plan_id"]
        assert plans[0]["planning_verdict"] == PlanningVerdict.VALID.value
        assert plans[0]["budget"]["missions_created_count"] == 2
        assert len(plans[0]["steps"]) == 2

        # Envelopes do projeto (todos e filtrados por mission_id)
        envs_res = client.get(f"/api/projects/{ids['project_id']}/envelopes")
        assert envs_res.status_code == 200
        assert len(envs_res.json()) == 2

        env_filtered = client.get(
            f"/api/projects/{ids['project_id']}/envelopes",
            params={"mission_id": ids["first_mission_id"]},
        )
        assert env_filtered.status_code == 200
        assert len(env_filtered.json()) == 1
        assert env_filtered.json()[0]["id"] == ids["first_envelope_id"]
        assert env_filtered.json()[0]["status"] == MissionEnvelopeStatus.VALIDATED.value

        # Transições do envelope validado
        tr_res = client.get(f"/api/envelopes/{ids['first_envelope_id']}/transitions")
        assert tr_res.status_code == 200
        transitions = tr_res.json()
        assert [t["to_status"] for t in transitions] == [
            MissionEnvelopeStatus.DRAFT.value,
            MissionEnvelopeStatus.VALIDATED.value,
        ]
