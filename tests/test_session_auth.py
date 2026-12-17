"""Testes determinísticos da sessão local efêmera, TTL, logout, CSRF, atomicidade e auditoria 018."""

from __future__ import annotations

import concurrent.futures
import os
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from cockpit.api.app import create_app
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
