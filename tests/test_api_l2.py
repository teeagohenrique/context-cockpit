"""Testes HTTP para as rotas L2 (GET de consulta e POST de mutação/decisão)."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from cockpit.api.app import create_app
from cockpit.api.l2_routes import create_l2_router
from cockpit.domain.enums import (
    EngineeringMemoryType,
    EvidenceSourceType,
    MemoryReviewState,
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
from session_test_helpers import authenticate_client_via_bootstrap


def _seed_l2_fixture(db_path: Path) -> dict[str, str]:
    db = Database(db_path)
    repo = CockpitRepository(db)
    mem_svc = EngineeringMemoryService(repo)
    planner = ControlledPlannerService(repo)
    env_svc = MissionEnvelopeService(repo)

    project = repo.create_project(Project(name="L2 API Project", north_star="Validar L2"))
    evidence = repo.create_evidence(
        Evidence(
            project_id=project.id,
            source_type=EvidenceSourceType.LOCAL_FILE,
            locator="src/cockpit/api/l2_routes.py",
        )
    )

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
        "evidence_id": evidence.id,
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

    app = create_app(db_path)
    l2_paths = {getattr(route, "path", "") for route in create_l2_router(CockpitRepository(Database(db_path)), session_manager=app.state.session_manager).routes}
    assert "/api/envelopes/{envelope_id}/authorize" not in l2_paths
    assert "/api/envelopes/{envelope_id}/dispatch" not in l2_paths

    with TestClient(app) as raw_client:
        client = authenticate_client_via_bootstrap(raw_client, app)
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

    app = create_app(db_path)
    l2_paths = {getattr(route, "path", "") for route in create_l2_router(CockpitRepository(Database(db_path)), session_manager=app.state.session_manager).routes}
    assert "/api/envelopes/{envelope_id}/authorize" not in l2_paths
    assert "/api/envelopes/{envelope_id}/dispatch" not in l2_paths

    with TestClient(app) as raw_client:
        client = authenticate_client_via_bootstrap(raw_client, app)
        res_default = client.get(f"/api/projects/{ids['project_id']}/memories")
        assert res_default.status_code == 200
        returned_ids = {m["id"] for m in res_default.json()}
        assert returned_ids == {ids["active_mem_id"], ids["cand_mem_id"]}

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

        res_bad_scope = client.get(
            f"/api/projects/{ids['project_id']}/memories",
            params={"scope_prefix": "../escape"},
        )
        assert res_bad_scope.status_code == 422


def test_l2_get_memory_events_plans_envelopes_and_transitions(tmp_path: Path) -> None:
    db_path = tmp_path / "l2_plan.db"
    ids = _seed_l2_fixture(db_path)

    app = create_app(db_path)
    l2_paths = {getattr(route, "path", "") for route in create_l2_router(CockpitRepository(Database(db_path)), session_manager=app.state.session_manager).routes}
    assert "/api/envelopes/{envelope_id}/authorize" not in l2_paths
    assert "/api/envelopes/{envelope_id}/dispatch" not in l2_paths

    with TestClient(app) as raw_client:
        client = authenticate_client_via_bootstrap(raw_client, app)
        ev_res = client.get(f"/api/memories/{ids['stale_mem_id']}/events")
        assert ev_res.status_code == 200
        events = ev_res.json()
        assert [e["event_type"] for e in events] == ["recorded", "reviewed_approved", "marked_stale"]

        plans_res = client.get(f"/api/projects/{ids['project_id']}/plans")
        assert plans_res.status_code == 200
        plans = plans_res.json()
        assert len(plans) == 1
        assert plans[0]["id"] == ids["plan_id"]
        assert plans[0]["planning_verdict"] == PlanningVerdict.VALID.value
        assert plans[0]["budget"]["missions_created_count"] == 2
        assert len(plans[0]["steps"]) == 2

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

        tr_res = client.get(f"/api/envelopes/{ids['first_envelope_id']}/transitions")
        assert tr_res.status_code == 200
        transitions = tr_res.json()
        assert [t["to_status"] for t in transitions] == [
            MissionEnvelopeStatus.DRAFT.value,
            MissionEnvelopeStatus.VALIDATED.value,
        ]


def test_l2_post_memory_happy_paths(tmp_path: Path) -> None:
    db_path = tmp_path / "l2_post_mem.db"
    ids = _seed_l2_fixture(db_path)

    app = create_app(db_path)
    l2_paths = {getattr(route, "path", "") for route in create_l2_router(CockpitRepository(Database(db_path)), session_manager=app.state.session_manager).routes}
    assert "/api/envelopes/{envelope_id}/authorize" not in l2_paths
    assert "/api/envelopes/{envelope_id}/dispatch" not in l2_paths

    with TestClient(app) as client:
        authenticate_client_via_bootstrap(client, app)
        # 1. Record memory (nasce sempre em CANDIDATE + UNREVIEWED)
        rec_res = client.post(
            f"/api/projects/{ids['project_id']}/memories",
            json={
                "memory_type": "fix_pattern",
                "title": "Validar scope_prefix",
                "summary": "Usar normalize_workspace_relpath antes de filtrar.",
                "origin_kind": "pr_review",
                "origin_ref": "PR#55",
                "author": "alice",
                "applicability_scope": ["src/cockpit/api"],
                "tags": ["security"],
                "evidence_ids": [ids["evidence_id"]],
            },
        )
        assert rec_res.status_code == 201
        mem = rec_res.json()
        assert mem["validity_status"] == MemoryValidityStatus.CANDIDATE.value
        assert mem["review_state"] == MemoryReviewState.UNREVIEWED.value

        # 2. Review (aprovação humana -> ACTIVE + APPROVED)
        rev_res = client.post(
            f"/api/memories/{mem['id']}/review",
            json={
                "approved": True,
                "reviewed_by": "bob",
                "review_rationale": "Evidência validada.",
            },
        )
        assert rev_res.status_code == 200
        assert rev_res.json()["validity_status"] == MemoryValidityStatus.ACTIVE.value
        assert rev_res.json()["review_state"] == MemoryReviewState.APPROVED.value

        # 3. Supersede (cria v2 em CANDIDATE + UNREVIEWED e marca v1 SUPERSEDED)
        sup_res = client.post(
            f"/api/memories/{mem['id']}/supersede",
            json={
                "project_id": ids["project_id"],
                "actor": "alice",
                "rationale": "Refinamento da regra.",
                "summary": "Usar normalize_workspace_relpath e rejeitar NUL.",
            },
        )
        assert sup_res.status_code == 201
        mem_v2 = sup_res.json()
        assert mem_v2["version"] == 2
        assert mem_v2["supersedes_memory_id"] == mem["id"]
        assert mem_v2["validity_status"] == MemoryValidityStatus.CANDIDATE.value

        # 4. Stale em memória ACTIVE existente
        stale_res = client.post(
            f"/api/memories/{ids['active_mem_id']}/stale",
            json={"actor": "bob", "rationale": "Substituída por novo padrão."},
        )
        assert stale_res.status_code == 200
        assert stale_res.json()["validity_status"] == MemoryValidityStatus.STALE.value

        # 5. Retire em memória v2
        ret_res = client.post(
            f"/api/memories/{mem_v2['id']}/retire",
            json={"actor": "bob", "rationale": "Não mais necessária."},
        )
        assert ret_res.status_code == 200
        assert ret_res.json()["validity_status"] == MemoryValidityStatus.RETIRED.value


def test_l2_post_planning_validate_and_replan_happy_paths(tmp_path: Path) -> None:
    db_path = tmp_path / "l2_post_plan.db"
    ids = _seed_l2_fixture(db_path)

    app = create_app(db_path)
    l2_paths = {getattr(route, "path", "") for route in create_l2_router(CockpitRepository(Database(db_path)), session_manager=app.state.session_manager).routes}
    assert "/api/envelopes/{envelope_id}/authorize" not in l2_paths
    assert "/api/envelopes/{envelope_id}/dispatch" not in l2_paths

    with TestClient(app) as client:
        authenticate_client_via_bootstrap(client, app)
        # 1. Create plan (envelopes sempre nascem em DRAFT)
        plan_res = client.post(
            f"/api/projects/{ids['project_id']}/plans",
            json={
                "goal_id": "goal_post_1",
                "objective": "Implementar L2B UI",
                "base_ref": "HEAD",
                "steps": [
                    {
                        "step_key": "ui_step",
                        "objective": "Construir PlanningView",
                        "allowed_write_paths": ["frontend/src/components"],
                        "acceptance_criteria": ["npm run build passa"],
                    }
                ],
                "max_missions_per_goal": 2,
                "max_total_retries_per_goal": 1,
                "actor": "architect",
            },
        )
        assert plan_res.status_code == 201
        plan = plan_res.json()
        assert plan["budget"]["missions_created_count"] == 1
        step = plan["steps"][0]
        env_id = step["envelope_id"]

        # 2. Validate envelope (DRAFT -> VALIDATED; não autoriza execução)
        val_res = client.post(
            f"/api/envelopes/{env_id}/validate",
            json={"actor": "validator"},
        )
        assert val_res.status_code == 200
        assert val_res.json()["status"] == MissionEnvelopeStatus.VALIDATED.value

        # Garantir que dispatch não está exposto e validate não autorizou o envelope
        assert val_res.json()["authorized_by"] is None
        assert client.post(f"/api/envelopes/{env_id}/dispatch", json={}).status_code in {404, 405}

        # 3. Replan step (consome 1 retry do GoalBudget e emite v2 em DRAFT)
        rep_res = client.post(
            f"/api/plans/{plan['id']}/steps/{step['id']}/replan",
            json={
                "actor": "architect",
                "replan_rationale": "Incluir testes de componente.",
                "acceptance_criteria": ["npm run build passa", "vitest passa"],
            },
        )
        assert rep_res.status_code == 200
        payload = rep_res.json()
        assert payload["plan"]["budget"]["retries_used_count"] == 1
        assert payload["envelope"]["envelope_version"] == 2
        assert payload["envelope"]["status"] == MissionEnvelopeStatus.DRAFT.value

        # Orçamento esgotado -> 409 ao tentar replanejar após validar v2
        val_v2 = client.post(f"/api/envelopes/{payload['envelope']['id']}/validate")
        assert val_v2.status_code == 200
        exhausted_res = client.post(
            f"/api/plans/{plan['id']}/steps/{step['id']}/replan",
            json={"actor": "architect", "replan_rationale": "Tentativa além do limite."},
        )
        assert exhausted_res.status_code == 409


def test_l2_post_negative_cases_and_secret_sanitization(tmp_path: Path) -> None:
    db_path = tmp_path / "l2_post_neg.db"
    ids = _seed_l2_fixture(db_path)

    app = create_app(db_path)
    l2_paths = {getattr(route, "path", "") for route in create_l2_router(CockpitRepository(Database(db_path)), session_manager=app.state.session_manager).routes}
    assert "/api/envelopes/{envelope_id}/authorize" not in l2_paths
    assert "/api/envelopes/{envelope_id}/dispatch" not in l2_paths

    with TestClient(app) as client:
        authenticate_client_via_bootstrap(client, app)
        # 1. extra="forbid" -> 422
        extra_res = client.post(
            f"/api/memories/{ids['cand_mem_id']}/review",
            json={
                "approved": True,
                "reviewed_by": "bob",
                "review_rationale": "ok",
                "unexpected": "nope",
            },
        )
        assert extra_res.status_code == 422

        # 2. 404 para IDs inexistentes
        assert (
            client.post(
                "/api/projects/prj_missing/memories",
                json={
                    "memory_type": "hypothesis",
                    "title": "t",
                    "summary": "s",
                    "origin_kind": "note",
                    "origin_ref": "n1",
                    "author": "a",
                },
            ).status_code
            == 404
        )
        assert (
            client.post(
                "/api/memories/mem_missing/review",
                json={"approved": True, "reviewed_by": "bob", "review_rationale": "ok"},
            ).status_code
            == 404
        )
        assert client.post("/api/envelopes/env_missing/validate").status_code == 404
        assert (
            client.post(
                "/api/plans/pln_missing/steps/gps_missing/replan",
                json={"actor": "a", "replan_rationale": "r"},
            ).status_code
            == 404
        )
        assert (
            client.post(
                f"/api/plans/{ids['plan_id']}/steps/gps_missing/replan",
                json={"actor": "a", "replan_rationale": "r"},
            ).status_code
            == 404
        )

        # 3. Transições inválidas -> 409
        assert (
            client.post(
                f"/api/memories/{ids['cand_mem_id']}/stale",
                json={"actor": "bob", "rationale": "não é active"},
            ).status_code
            == 409
        )
        assert client.post(f"/api/envelopes/{ids['first_envelope_id']}/validate").status_code == 409

        # 4. Memória factual sem evidence_ids -> 409 ao aprovar
        fact_no_ev = client.post(
            f"/api/projects/{ids['project_id']}/memories",
            json={
                "memory_type": "verified_fact",
                "title": "Fato sem evidência",
                "summary": "Não pode virar ACTIVE sem evidência.",
                "origin_kind": "note",
                "origin_ref": "n2",
                "author": "dev",
            },
        ).json()
        assert (
            client.post(
                f"/api/memories/{fact_no_ev['id']}/review",
                json={"approved": True, "reviewed_by": "lead", "review_rationale": "tenta aprovar"},
            ).status_code
            == 409
        )

        # 5. transient_env_failure=True barrado de ACTIVE -> 409
        transient_mem = client.post(
            f"/api/projects/{ids['project_id']}/memories",
            json={
                "memory_type": "hypothesis",
                "title": "Timeout transitório",
                "summary": "Rede oscilou durante execução.",
                "origin_kind": "run",
                "origin_ref": "r1",
                "author": "dev",
                "transient_env_failure": True,
            },
        ).json()
        assert (
            client.post(
                f"/api/memories/{transient_mem['id']}/review",
                json={"approved": True, "reviewed_by": "lead", "review_rationale": "tenta aprovar"},
            ).status_code
            == 409
        )

        # 6. Supersede duplo -> segundo falha com 409
        first_sup = client.post(
            f"/api/memories/{ids['active_mem_id']}/supersede",
            json={
                "project_id": ids["project_id"],
                "actor": "lead",
                "rationale": "Nova versão",
            },
        )
        assert first_sup.status_code == 201
        second_sup = client.post(
            f"/api/memories/{ids['active_mem_id']}/supersede",
            json={
                "project_id": ids["project_id"],
                "actor": "lead",
                "rationale": "Concorrente",
            },
        )
        assert second_sup.status_code == 409

        # 7. Segredo detectado -> 422 sem vazar o valor sensível na resposta
        secret_value = "ghp_1234567890abcdefghijklmnopqrstuvwx99"
        secret_res = client.post(
            f"/api/projects/{ids['project_id']}/memories",
            json={
                "memory_type": "hypothesis",
                "title": "Token vazado",
                "summary": f"Chave usada: {secret_value}",
                "origin_kind": "note",
                "origin_ref": "n3",
                "author": "dev",
            },
        )
        assert secret_res.status_code == 422
        assert secret_value not in secret_res.text
