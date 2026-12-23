"""Testes determinísticos da sessão local efêmera, TTL, logout, CSRF, atomicidade e auditoria 018."""

from __future__ import annotations

import concurrent.futures
import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from starlette.routing import Mount, Route

from cockpit.api.app import create_app
from cockpit.api.evolution_routes import create_evolution_router
from cockpit.api.l2_routes import create_l2_router
from cockpit.api.l3_routes import create_l3_router
from cockpit.api.session_auth import (
    AUTH_MECHANISM,
    AUTHENTICATED_PRINCIPAL,
    SESSION_COOKIE_NAME,
)
from cockpit.domain.enums import (
    LifecycleState,
    MissionEnvelopeStatus,
    StageStatus,
)
from cockpit.domain.models import (
    Decision,
    MissionEnvelopeTransition,
    MissionExecutionRecord,
    Project,
    Stage,
)
from cockpit.repositories.database import Database
from cockpit.repositories.store import CockpitRepository, ConcurrentModificationError
from cockpit.services.mission_envelope import MissionEnvelopeService
from cockpit.services.opencode_adapter import _SAFE_ENV_KEYS


def _seed_auth_fixture(tmp_path: Path) -> dict[str, object]:
    db_path = tmp_path / "auth_test.db"
    repo = CockpitRepository(Database(db_path))
    project = repo.create_project(Project(name="Auth Test", north_star="Segurança"))
    stage = repo.create_stage(
        Stage(
            project_id=project.id,
            title="Etapa 1",
            objective="Testar sessão",
            scope=["python"],
            status=StageStatus.ACTIVE,
        )
    )
    decision = repo.create_decision(
        Decision(
            project_id=project.id,
            stage_id=stage.id,
            statement="Decisão aprovada",
            rationale="Base",
            lifecycle_state=LifecycleState.APPROVED,
        )
    )
    env_svc = MissionEnvelopeService(repo)
    env = env_svc.create_envelope(
        project_id=project.id,
        goal_id="goal_1",
        base_ref="HEAD",
        objective="Testar autorização",
        decision_ids=[decision.id],
        allowed_write_paths=["src/app.py"],
        acceptance_criteria=["pytest passa"],
    )
    env = env_svc.validate_envelope(env.id, actor="planner")
    return {
        "db_path": db_path,
        "repo": repo,
        "project": project,
        "stage": stage,
        "decision": decision,
        "envelope": env,
    }


def test_critical_routes_reject_missing_and_invalid_session_401(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fx = _seed_auth_fixture(tmp_path)
    monkeypatch.setenv("COCKPIT_HARNESS_ENABLED", "1")
    monkeypatch.setattr("cockpit.api.l3_routes.os", SimpleNamespace(name="nt", environ=os.environ))
    monkeypatch.setenv("COCKPIT_PYTHON_EXE", str(tmp_path / "python.exe"))
    monkeypatch.setenv("COCKPIT_SANDBOX_ROOT", str(tmp_path / "sandbox"))

    app = create_app(fx["db_path"], session_secret="sec-test", bootstrap_code="boot-test")
    env = fx["envelope"]
    project = fx["project"]
    stage = fx["stage"]
    decision = fx["decision"]

    targets = [
        ("POST", f"/api/envelopes/{env.id}/authorize", {"authorized_by": "human", "authorization_ref": decision.id}),
        ("POST", f"/api/envelopes/{env.id}/execute", {"repo_root": str(tmp_path), "python_args": ["-c", "pass"]}),
        ("POST", "/api/executions/exe_missing/integrate", {"action": "accept_and_apply", "decided_by": "human", "rationale": "ok"}),
        ("POST", f"/api/projects/{project.id}/skills/skl_missing/resources/authorize", {"resource_path": "a.md", "state": "authorized", "decided_by": "human"}),
        ("POST", f"/api/stages/{stage.id}/approve", {"route": "focus", "budget_limit": 4000, "rationale": "ok", "idempotency_key": "k1"}),
    ]

    with TestClient(app) as client:
        for method, url, payload in targets:
            assert client.request(method, url, json=payload).status_code == 401, url

        client.cookies.set(SESSION_COOKIE_NAME, "sid_fake.forged_sig")
        for method, url, payload in targets:
            assert client.request(method, url, json=payload).status_code == 401, url


def test_bootstrap_headers_single_use_and_concurrent_consumption(tmp_path: Path) -> None:
    fx = _seed_auth_fixture(tmp_path)
    app = create_app(fx["db_path"], session_secret="sec-123", bootstrap_code="boot-once")

    with TestClient(app) as client:
        assert client.get("/?bootstrap=wrong", follow_redirects=False).status_code == 401

        # Origem externa / cross-site bloqueada no bootstrap
        assert (
            client.get(
                "/?bootstrap=boot-once",
                headers={"Origin": "http://evil.example"},
                follow_redirects=False,
            ).status_code
            == 403
        )
        assert (
            client.get(
                "/?bootstrap=boot-once",
                headers={"Sec-Fetch-Site": "cross-site"},
                follow_redirects=False,
            ).status_code
            == 403
        )

    # Consumo concorrente: exatamente 1 sucesso (303) e os demais falham (401)
    def _attempt() -> int:
        with TestClient(app) as c:
            r = c.get("/?bootstrap=boot-once", follow_redirects=False)
            if r.status_code == 303:
                assert r.headers["location"] == "/"
                assert r.headers.get("cache-control") == "no-store"
                assert r.headers.get("referrer-policy") == "no-referrer"
                sc = r.headers.get("set-cookie", "")
                assert f"{SESSION_COOKIE_NAME}=" in sc
                assert "HttpOnly" in sc
                assert "SameSite=strict" in sc or "SameSite=Strict" in sc
                assert "Path=/" in sc
                assert "Max-Age" not in sc
            return r.status_code

    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        statuses = list(pool.map(lambda _: _attempt(), range(4)))
    assert statuses.count(303) == 1
    assert statuses.count(401) == 3

    # Reuso após consumo -> 401
    with TestClient(app) as client:
        assert client.get("/?bootstrap=boot-once", follow_redirects=False).status_code == 401


def test_bootstrap_ttl_session_ttl_and_logout_invalidation(tmp_path: Path) -> None:
    fx = _seed_auth_fixture(tmp_path)
    now = [1000.0]

    app_exp_boot = create_app(
        fx["db_path"],
        session_secret="sec-t1",
        bootstrap_code="boot-t1",
        bootstrap_ttl_seconds=10.0,
        clock=lambda: now[0],
    )
    now[0] = 1015.0
    with TestClient(app_exp_boot) as client:
        assert client.get("/?bootstrap=boot-t1", follow_redirects=False).status_code == 401

    now[0] = 2000.0
    app = create_app(
        fx["db_path"],
        session_secret="sec-t2",
        bootstrap_code="boot-t2",
        bootstrap_ttl_seconds=60.0,
        session_ttl_seconds=30.0,
        clock=lambda: now[0],
    )
    env = fx["envelope"]
    decision = fx["decision"]

    with TestClient(app) as client:
        assert client.get("/?bootstrap=boot-t2", follow_redirects=False).status_code == 303
        # Logout invalida sessão no servidor e impede reuso do cookie antigo
        old_cookie = client.cookies.get(SESSION_COOKIE_NAME)
        assert old_cookie is not None
        out = client.post("/api/session/logout")
        assert out.status_code == 200
        assert out.headers.get("cache-control") == "no-store"

        client.cookies.set(SESSION_COOKIE_NAME, old_cookie)
        assert (
            client.post(
                f"/api/envelopes/{env.id}/authorize",
                json={"authorized_by": "human", "authorization_ref": decision.id},
            ).status_code
            == 401
        )

    # Sessão expirada por TTL server-side -> 401
    now[0] = 3000.0
    app2 = create_app(
        fx["db_path"],
        session_secret="sec-t3",
        bootstrap_code="boot-t3",
        session_ttl_seconds=20.0,
        clock=lambda: now[0],
    )
    with TestClient(app2) as client:
        assert client.get("/?bootstrap=boot-t3", follow_redirects=False).status_code == 303
        now[0] = 3025.0
        assert (
            client.post(
                f"/api/envelopes/{env.id}/authorize",
                json={"authorized_by": "human", "authorization_ref": decision.id},
            ).status_code
            == 401
        )


def test_host_origin_and_csrf_protections(tmp_path: Path) -> None:
    fx = _seed_auth_fixture(tmp_path)
    app = create_app(fx["db_path"], session_secret="sec-csrf", bootstrap_code="boot-csrf")
    env = fx["envelope"]
    decision = fx["decision"]

    with TestClient(app) as client:
        assert client.get("/?bootstrap=boot-csrf", follow_redirects=False).status_code == 303

        # Host inválido -> TrustedHostMiddleware (400)
        bad_host = client.post(
            f"/api/envelopes/{env.id}/authorize",
            headers={"Host": "evil.example"},
            json={"authorized_by": "human", "authorization_ref": decision.id},
        )
        assert bad_host.status_code == 400

        # Origem externa -> 403
        bad_origin = client.post(
            f"/api/envelopes/{env.id}/authorize",
            headers={"Origin": "http://evil.example"},
            json={"authorized_by": "human", "authorization_ref": decision.id},
        )
        assert bad_origin.status_code == 403

        # Sec-Fetch-Site: cross-site -> 403 CSRF
        bad_csrf = client.post(
            f"/api/envelopes/{env.id}/authorize",
            headers={"Sec-Fetch-Site": "cross-site"},
            json={"authorized_by": "human", "authorization_ref": decision.id},
        )
        assert bad_csrf.status_code == 403


def test_atomic_hash_check_prevents_toctou_and_records_server_audit_fields(
    tmp_path: Path,
) -> None:
    fx = _seed_auth_fixture(tmp_path)
    repo: CockpitRepository = fx["repo"]
    env = fx["envelope"]
    decision = fx["decision"]
    app = create_app(fx["db_path"], session_secret="sec-abc", bootstrap_code="boot-abc")

    with pytest.raises(ConcurrentModificationError):
        repo.transition_mission_envelope(
            env.id,
            expected_from_status=MissionEnvelopeStatus.VALIDATED,
            new_status=MissionEnvelopeStatus.AUTHORIZED,
            expected_envelope_hash="sha256:" + "0" * 64,
            transition=MissionEnvelopeTransition(
                envelope_id=env.id,
                from_status=MissionEnvelopeStatus.VALIDATED,
                to_status=MissionEnvelopeStatus.AUTHORIZED,
                actor="attacker",
                reason="forged",
            ),
        )

    with pytest.raises(ValueError):
        repo.claim_mission_execution_atomic(
            env.id,
            expected_envelope_hash="",
            transition=MissionEnvelopeTransition(
                envelope_id=env.id,
                from_status=MissionEnvelopeStatus.AUTHORIZED,
                to_status=MissionEnvelopeStatus.DISPATCHED,
                actor="attacker",
                reason="empty hash",
            ),
            record=MissionExecutionRecord(
                project_id=env.project_id,
                mission_id=env.mission_id,
                envelope_id=env.id,
                base_commit_sha="deadbeef",
            ),
        )

    with TestClient(app) as client:
        assert client.get("/?bootstrap=boot-abc", follow_redirects=False).status_code == 303

        auth_res = client.post(
            f"/api/envelopes/{env.id}/authorize",
            json={"authorized_by": "thiago", "authorization_ref": decision.id},
        )
        assert auth_res.status_code == 200

        transitions = repo.list_mission_envelope_transitions(env.id)
        last_tr = transitions[-1]
        assert last_tr.declared_actor == "thiago"
        assert last_tr.authenticated_principal == AUTHENTICATED_PRINCIPAL
        assert last_tr.auth_mechanism == AUTH_MECHANISM
        assert last_tr.human_confirmation_evidence is None

        # Concorrência / segundo consumo -> 409 Conflict
        second_auth = client.post(
            f"/api/envelopes/{env.id}/authorize",
            json={"authorized_by": "thiago", "authorization_ref": decision.id},
        )
        assert second_auth.status_code == 409


def test_safe_env_keys_do_not_expose_session_secrets() -> None:
    forbidden_tokens = {"SESSION", "SECRET", "BOOTSTRAP", "COOKIE", "TOKEN", "AUTH"}
    for key in _SAFE_ENV_KEYS:
        upper = key.upper()
        assert not any(tok in upper for tok in forbidden_tokens)


_BUILTIN_DOCS_PATHS = frozenset({"/openapi.json", "/docs", "/docs/oauth2-redirect", "/redoc"})


def _iter_effective_api_routes(app: Any) -> list[Any]:
    out: list[Any] = []
    seen_ids: set[int] = set()

    def _visit(route: Any) -> None:
        if isinstance(route, APIRoute):
            if id(route) not in seen_ids:
                seen_ids.add(id(route))
                out.append(route)
            return

        effective_fn = getattr(route, "effective_route_contexts", None)
        if callable(effective_fn):
            for ctx in effective_fn():
                if hasattr(ctx, "dependant") and hasattr(ctx, "methods") and hasattr(ctx, "path"):
                    if id(ctx) not in seen_ids:
                        seen_ids.add(id(ctx))
                        out.append(ctx)
                else:
                    raise AssertionError(
                        f"Contexto de rota inesperado em effective_route_contexts(): {type(ctx)!r}"
                    )
            return

        if isinstance(route, Mount) or hasattr(route, "routes"):
            sub_routes = getattr(route, "routes", None)
            if sub_routes is None:
                raise AssertionError(f"Mount/roteador sem atributo routes: {type(route)!r}")
            for sub in sub_routes:
                _visit(sub)
            return

        if isinstance(route, Route) and getattr(route, "path", None) in _BUILTIN_DOCS_PATHS:
            return

        if hasattr(route, "dependant") and hasattr(route, "methods") and hasattr(route, "path"):
            if id(route) not in seen_ids:
                seen_ids.add(id(route))
                out.append(route)
            return

        raise AssertionError(
            f"Estrutura de rota não reconhecida na introspecção: {type(route)!r} "
            f"(path={getattr(route, 'path', None)!r})"
        )

    routes = getattr(app, "routes", None)
    if not isinstance(routes, list):
        raise AssertionError(f"Objeto app sem lista routes válida: {type(app)!r}")
    for route in routes:
        _visit(route)
    return out


def _collect_dependant_calls(dependant: Any) -> list[Any]:
    calls: list[Any] = []
    if getattr(dependant, "call", None) is not None:
        calls.append(dependant.call)
    for sub in getattr(dependant, "dependencies", ()) or ():
        calls.extend(_collect_dependant_calls(sub))
    return calls


EXPECTED_ROUTE_CLASSIFICATION: dict[tuple[str, str], str] = {
    ("GET", "/api/health"): "read",
    ("GET", "/api/projects"): "read",
    ("POST", "/api/projects"): "mutable",
    ("GET", "/api/projects/{project_id}/stages"): "read",
    ("POST", "/api/projects/{project_id}/stages"): "mutable",
    ("GET", "/api/projects/{project_id}/items"): "read",
    ("POST", "/api/projects/{project_id}/items"): "mutable",
    ("PATCH", "/api/items/{item_id}/state"): "mutable",
    ("POST", "/api/items/{item_id}/confirm-evidence"): "mutable",
    ("POST", "/api/items/{item_id}/retire"): "mutable",
    ("GET", "/api/projects/{project_id}/decisions"): "read",
    ("POST", "/api/projects/{project_id}/decisions"): "mutable",
    ("GET", "/api/projects/{project_id}/evidence"): "read",
    ("POST", "/api/projects/{project_id}/verify-sources"): "mutable",
    ("GET", "/api/projects/{project_id}/metrics"): "read",
    ("GET", "/api/projects/{project_id}/skills"): "read",
    ("POST", "/api/projects/{project_id}/skills/{skill_id}/toggle"): "mutable",
    ("GET", "/api/projects/{project_id}/skills/{skill_id}/resources"): "read",
    ("POST", "/api/projects/{project_id}/skills/{skill_id}/resources/authorize"): "mutable",
    ("POST", "/api/projects/{project_id}/skills/{skill_id}/resources/revoke"): "mutable",
    ("GET", "/api/stages/{stage_id}/graph"): "read",
    ("POST", "/api/stages/{stage_id}/compile"): "mutable",
    ("POST", "/api/stages/{stage_id}/approve"): "mutable",
    ("GET", "/api/stages/{stage_id}/packages"): "read",
    ("GET", "/api/packages/diff"): "read",
    ("GET", "/api/packages/{package_id}"): "read",
    ("GET", "/api/packages/{package_id}/outcomes"): "read",
    ("PATCH", "/api/decisions/{decision_id}/revoke"): "mutable",
    ("POST", "/api/packages/{package_id}/outcomes"): "mutable",
    ("PATCH", "/api/projects/{project_id}/source-root"): "mutable",
    ("POST", "/api/projects/{project_id}/candidates/scan"): "mutable",
    ("GET", "/api/projects/{project_id}/candidates"): "read",
    ("POST", "/api/candidates/{candidate_id}/promote"): "mutable",
    ("POST", "/api/candidates/{candidate_id}/dismiss"): "mutable",
    ("POST", "/api/harness/execute-python"): "execution",
    ("GET", "/api/projects/{project_id}/memories"): "read",
    ("POST", "/api/projects/{project_id}/memories"): "mutable",
    ("GET", "/api/memories/{memory_id}/events"): "read",
    ("POST", "/api/memories/{memory_id}/review"): "mutable",
    ("POST", "/api/memories/{memory_id}/stale"): "mutable",
    ("POST", "/api/memories/{memory_id}/retire"): "mutable",
    ("POST", "/api/memories/{memory_id}/supersede"): "mutable",
    ("GET", "/api/projects/{project_id}/plans"): "read",
    ("POST", "/api/projects/{project_id}/plans"): "mutable",
    ("POST", "/api/plans/{plan_id}/steps/{step_id}/replan"): "mutable",
    ("GET", "/api/projects/{project_id}/envelopes"): "read",
    ("GET", "/api/envelopes/{envelope_id}/transitions"): "read",
    ("POST", "/api/envelopes/{envelope_id}/validate"): "mutable",
    ("POST", "/api/envelopes/{envelope_id}/propose"): "mutable",
    ("POST", "/api/envelopes/{envelope_id}/authorize"): "mutable",
    ("GET", "/api/projects/{project_id}/executions"): "read",
    ("GET", "/api/executions/{execution_id}"): "read",
    ("POST", "/api/projects/{project_id}/executions/reconcile"): "mutable",
    ("POST", "/api/envelopes/{envelope_id}/execute"): "execution",
    ("GET", "/api/executions/{execution_id}/integration"): "read",
    ("POST", "/api/executions/{execution_id}/integrate"): "mutable",
    ("POST", "/api/executions/{execution_id}/integration/reconcile"): "mutable",
    ("GET", "/api/executions/{execution_id}/feedback-draft"): "read",
    ("POST", "/api/executions/{execution_id}/feedback"): "mutable",
    ("GET", "/api/projects/{project_id}/evolution-snapshots"): "read",
    ("POST", "/api/projects/{project_id}/evolution-snapshots"): "mutable",
    ("GET", "/api/projects/{project_id}/evolution-snapshots/compare"): "read",
    ("GET", "/api/projects/{project_id}/signals"): "read",
    ("POST", "/api/projects/{project_id}/recommendations/{recommendation_key}/decide"): "mutable",
    ("GET", "/api/projects/{project_id}/observability"): "read",
    ("POST", "/api/session/logout"): "mutable",
    ("GET", "/"): "bootstrap",
}


PUBLIC_GET_ALLOWLIST: frozenset[str] = frozenset({"/api/health", "/"})


def test_todas_rotas_mutaveis_exigem_require_session_real(tmp_path: Path) -> None:
    app = create_app(tmp_path / "guard.db", session_secret="guard-sec", bootstrap_code="guard-boot")
    expected_require = app.state.session_manager.require_session
    mutable_methods = {"POST", "PUT", "PATCH", "DELETE"}

    observed_classification: dict[tuple[str, str], str] = {}
    effective_routes = _iter_effective_api_routes(app)
    assert effective_routes, "Nenhuma rota descoberta na introspecção da aplicação"
    for route in effective_routes:
        methods = sorted(route.methods or set())
        for method in methods:
            key = (method, route.path)
            assert key in EXPECTED_ROUTE_CLASSIFICATION, (
                f"Rota não classificada no inventário de segurança: {key}"
            )
            observed_classification[key] = EXPECTED_ROUTE_CLASSIFICATION[key]

        if set(methods) & mutable_methods:
            calls = _collect_dependant_calls(route.dependant)
            assert any(c == expected_require for c in calls), (
                f"Rota mutável/executável sem require_session efetivo: {methods} {route.path}"
            )
        if "GET" in methods and route.path not in PUBLIC_GET_ALLOWLIST:
            calls = _collect_dependant_calls(route.dependant)
            assert any(c == expected_require for c in calls), (
                f"Rota GET protegida sem require_session efetivo: {route.path}"
            )

    assert observed_classification == EXPECTED_ROUTE_CLASSIFICATION


def test_rotas_mutaveis_e_harness_rejeitam_sem_sessao_401(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = create_app(tmp_path / "neg.db", session_secret="neg-sec", bootstrap_code="neg-boot")
    with TestClient(app) as client:
        # Apenas allowlist pública (/api/health e /) acessível sem sessão
        assert client.get("/api/health").status_code == 200
        assert client.get("/api/projects").status_code == 401

        checks: list[tuple[str, str, dict[str, Any]]] = [
            ("POST", "/api/projects", {"name": "P", "north_star": "N"}),
            ("POST", "/api/projects/p1/decisions", {"stage_id": None, "statement": "S", "rationale": "R", "scope": []}),
            ("PATCH", "/api/decisions/d1/revoke", {"rationale": "R"}),
            ("POST", "/api/projects/p1/items", {"stage_id": None, "item_type": "hard_fact", "title": "T", "payload": {}, "scope": [], "mandatory": False}),
            ("PATCH", "/api/items/i1/state", {"lifecycle_state": "approved"}),
            ("PATCH", "/api/projects/p1/source-root", {"source_root": "."}),
            ("POST", "/api/projects/p1/memories", {"memory_type": "verified_fact", "title": "T", "summary": "S", "origin_kind": "manual", "origin_ref": "o1", "author": "a"}),
            ("POST", "/api/memories/m1/review", {"review_state": "approved", "reviewed_by": "h", "rationale": "ok"}),
            ("POST", "/api/projects/p1/plans", {"goal_id": "g1", "base_ref": "main", "objective": "o", "steps": []}),
            ("POST", "/api/envelopes/e1/validate", {"actor": "v"}),
            ("POST", "/api/projects/p1/evolution-snapshots", {"actor": "a"}),
            ("POST", "/api/executions/ex1/integration/reconcile", {}),
        ]
        for method, path, body in checks:
            resp = client.request(method, path, json=body)
            assert resp.status_code == 401, f"{method} {path} retornou {resp.status_code}"

        # Harness sem sessão -> 401 tanto desabilitado quanto habilitado
        monkeypatch.setenv("COCKPIT_HARNESS_ENABLED", "0")
        assert client.post("/api/harness/execute-python", json={"code": "print(1)"}).status_code == 401
        monkeypatch.setenv("COCKPIT_HARNESS_ENABLED", "1")
        assert client.post("/api/harness/execute-python", json={"code": "print(1)"}).status_code == 401


def test_cookie_adulterado_expirado_e_logout_bloqueiam_rotas_mutaveis(tmp_path: Path) -> None:
    now = [100.0]
    app = create_app(
        tmp_path / "life.db",
        session_secret="life-sec",
        bootstrap_code="life-boot",
        session_ttl_seconds=30.0,
        clock=lambda: now[0],
    )
    with TestClient(app) as client:
        # Cookie adulterado -> 401
        client.cookies.set("cockpit_session", "forged.invalidsig")
        assert (
            client.post("/api/projects", json={"name": "P", "north_star": "N"}).status_code
            == 401
        )
        client.cookies.clear()

        # Bootstrap válido -> 200 na criação de projeto
        assert client.get("/?bootstrap=life-boot", follow_redirects=False).status_code == 303
        assert (
            client.post("/api/projects", json={"name": "P", "north_star": "N"}).status_code
            == 200
        )

        # Logout invalida imediatamente
        assert client.post("/api/session/logout").status_code == 200
        assert (
            client.post("/api/projects", json={"name": "P2", "north_star": "N2"}).status_code
            == 401
        )

    # Sessão expirada -> 401
    app_exp = create_app(
        tmp_path / "exp.db",
        session_secret="exp-sec",
        bootstrap_code="exp-boot",
        session_ttl_seconds=10.0,
        clock=lambda: now[0],
    )
    with TestClient(app_exp) as client_exp:
        assert client_exp.get("/?bootstrap=exp-boot", follow_redirects=False).status_code == 303
        now[0] += 11.0
        assert (
            client_exp.post("/api/projects", json={"name": "P3", "north_star": "N3"}).status_code
            == 401
        )


def test_router_factories_exigem_session_manager_explicito(tmp_path: Path) -> None:
    import threading

    repo = CockpitRepository(Database(tmp_path / "factories.db"))
    sem = concurrent.futures.ThreadPoolExecutor(max_workers=1)
    try:
        with pytest.raises(TypeError, match="session_manager"):
            create_l2_router(repo)  # type: ignore[call-arg]
        with pytest.raises(TypeError, match="session_manager"):
            create_evolution_router(repo)  # type: ignore[call-arg]
        with pytest.raises(TypeError, match="session_manager"):
            create_l3_router(  # type: ignore[call-arg]
                repo,
                harness_semaphore=threading.BoundedSemaphore(1),
                harness_executor=sem,
                is_shutting_down=lambda: False,
            )
    finally:
        sem.shutdown(wait=True)


def test_iter_effective_api_routes_fallback_e_rejeicao_estrutura_desconhecida() -> None:
    async def _dummy_endpoint() -> dict[str, str]:
        return {"ok": "1"}

    api_route = APIRoute("/api/sub", _dummy_endpoint, methods=["GET"])
    sub_router = SimpleNamespace(routes=[api_route, api_route])
    synthetic_app = SimpleNamespace(routes=[sub_router])

    discovered = _iter_effective_api_routes(synthetic_app)
    assert discovered == [api_route]

    bad_app = SimpleNamespace(routes=[SimpleNamespace(path="/mystery")])
    with pytest.raises(AssertionError, match="Estrutura de rota não reconhecida"):
        _iter_effective_api_routes(bad_app)


def _materialize_get_url(path_template: str) -> str:
    url = (
        path_template.replace("{project_id}", "p1")
        .replace("{stage_id}", "s1")
        .replace("{skill_id}", "sk1")
        .replace("{package_id}", "pk1")
        .replace("{memory_id}", "m1")
        .replace("{envelope_id}", "e1")
        .replace("{execution_id}", "ex1")
    )
    if url == "/api/packages/diff":
        return f"{url}?previous_id=a&current_id=b"
    if url.endswith("/evolution-snapshots/compare"):
        return f"{url}?from_id=a&to_id=b"
    return url


def test_todas_rotas_get_protegidas_rejeitam_sem_sessao_e_token_invalido(tmp_path: Path) -> None:
    app = create_app(tmp_path / "get_guard.db", session_secret="get-sec", bootstrap_code="get-boot")
    protected_gets = [
        path
        for (method, path) in EXPECTED_ROUTE_CLASSIFICATION
        if method == "GET" and path not in PUBLIC_GET_ALLOWLIST
    ]
    assert len(protected_gets) == 27

    with TestClient(app) as client:
        for path in protected_gets:
            url = _materialize_get_url(path)
            resp_no_cookie = client.get(url)
            assert resp_no_cookie.status_code == 401, (
                f"GET {url} sem cookie retornou {resp_no_cookie.status_code}"
            )

        client.cookies.set("cockpit_session", "forged.invalidsig")
        for path in protected_gets:
            url = _materialize_get_url(path)
            resp_bad_cookie = client.get(url)
            assert resp_bad_cookie.status_code == 401, (
                f"GET {url} com cookie inválido retornou {resp_bad_cookie.status_code}"
            )


def test_get_ciclo_de_vida_sessao_health_redigido_e_bloqueio_cross_origin(
    tmp_path: Path,
) -> None:
    now = [200.0]
    app = create_app(
        tmp_path / "get_life.db",
        session_secret="get-life-sec",
        bootstrap_code="get-life-boot",
        session_ttl_seconds=20.0,
        clock=lambda: now[0],
    )
    with TestClient(app) as client:
        # /api/health não vaza db_path nem caminhos absolutos de filesystem
        health = client.get("/api/health")
        assert health.status_code == 200
        health_json = health.json()
        assert set(health_json.keys()) == {"status", "version"}
        assert health_json["status"] == "ok"
        assert "db_path" not in health_json
        assert ":\\" not in str(health_json)
        assert "/tmp" not in str(health_json)

        # Origem externa e Sec-Fetch-Site cross-site bloqueados em GET /api/*
        ext_get = client.get("/api/projects", headers={"Origin": "https://evil.example"})
        assert ext_get.status_code == 403
        assert ext_get.headers.get("access-control-allow-origin") is None
        assert ext_get.headers.get("access-control-allow-credentials") is None

        ext_health = client.get("/api/health", headers={"Origin": "https://evil.example"})
        assert ext_health.status_code == 403
        assert ext_health.headers.get("access-control-allow-origin") is None

        cross_site_get = client.get("/api/projects", headers={"Sec-Fetch-Site": "cross-site"})
        assert cross_site_get.status_code == 403

        preflight = client.options(
            "/api/projects",
            headers={
                "Origin": "https://evil.example",
                "Access-Control-Request-Method": "GET",
            },
        )
        assert preflight.status_code == 403
        assert preflight.headers.get("access-control-allow-origin") is None
        assert preflight.headers.get("access-control-allow-credentials") is None

        # Origem autorizada (ex.: frontend local) + bootstrap válido + GET autenticado -> 200
        ok_preflight = client.options(
            "/api/projects",
            headers={
                "Origin": "http://localhost:5173",
                "Access-Control-Request-Method": "GET",
            },
        )
        assert ok_preflight.status_code == 200
        assert ok_preflight.headers.get("access-control-allow-origin") == "http://localhost:5173"
        assert ok_preflight.headers.get("access-control-allow-credentials") is None

        assert (
            client.get(
                "/?bootstrap=get-life-boot",
                headers={"Origin": "http://127.0.0.1:8000", "Sec-Fetch-Site": "same-origin"},
                follow_redirects=False,
            ).status_code
            == 303
        )
        assert (
            client.get(
                "/api/projects",
                headers={"Origin": "http://127.0.0.1:8000", "Sec-Fetch-Site": "same-origin"},
            ).status_code
            == 200
        )
        assert (
            client.get(
                "/api/packages/diff?previous_id=a&current_id=b",
                headers={"Origin": "http://localhost:5173", "Sec-Fetch-Site": "same-site"},
            ).status_code
            == 200
        )
        assert client.post("/api/session/logout").status_code == 200
        assert client.get("/api/projects").status_code == 401

    # Expiração de sessão também bloqueia GET
    app_exp = create_app(
        tmp_path / "get_exp.db",
        session_secret="get-exp-sec",
        bootstrap_code="get-exp-boot",
        session_ttl_seconds=10.0,
        clock=lambda: now[0],
    )
    with TestClient(app_exp) as client_exp:
        assert client_exp.get("/?bootstrap=get-exp-boot", follow_redirects=False).status_code == 303
        assert client_exp.get("/api/projects").status_code == 200
        now[0] += 11.0
        assert client_exp.get("/api/projects").status_code == 401
