"""Testes da camada HTTP FastAPI local (Marco 2)."""

from __future__ import annotations

import importlib.util
from pathlib import Path

from fastapi.testclient import TestClient

from cockpit.api.app import create_app


def _load_seed_module():
    seed_path = (
        Path(__file__).resolve().parents[1] / "examples" / "user-management-api" / "seed.py"
    )
    spec = importlib.util.spec_from_file_location("seed_user_mgmt", seed_path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_api_end_to_end_with_demo_seed(tmp_path: Path) -> None:
    db_file = tmp_path / "demo_api.db"
    seed_mod = _load_seed_module()
    project_id, stage_id = seed_mod.seed_user_management_api(db_file)

    app = create_app(db_file)
    client = TestClient(app)

    # Health & Projects
    assert client.get("/api/health").status_code == 200
    projects = client.get("/api/projects").json()
    assert len(projects) == 1
    assert projects[0]["id"] == project_id

    # Mapa Vivo de Contexto (Cytoscape.js payload)
    graph = client.get(f"/api/stages/{stage_id}/graph?budget_limit=1200&route=focus").json()
    assert graph["stats"]["nodes"] >= 12
    assert graph["stats"]["edges"] >= 8
    assert any(n["nodeType"] == "stage" for n in graph["nodes"])
    assert any(n["nodeType"] == "hard_fact" for n in graph["nodes"])
    assert any(n["nodeType"] == "skill" for n in graph["nodes"])

    # Compilação comparativa Foco vs Cobertura
    comp = client.post(
        f"/api/stages/{stage_id}/compile",
        json={"budget_limit": 1200},
    ).json()
    assert comp["focus"]["status"] in ("ok", "needs_review")
    assert comp["coverage"]["status"] in ("ok", "needs_review")
    assert comp["focus"]["content_hash"] != comp["coverage"]["content_hash"]

    # Aprovação sem Idempotency-Key retorna HTTP 422
    no_key_resp = client.post(
        f"/api/stages/{stage_id}/approve",
        json={
            "route": "coverage",
            "budget_limit": 1200,
            "rationale": "Sem chave de idempotência",
            "expected_compilation_fingerprint": comp["coverage"]["compilation_fingerprint"],
        },
    )
    assert no_key_resp.status_code == 422

    # Aprovação sem expected_compilation_fingerprint retorna HTTP 422
    no_fp_resp = client.post(
        f"/api/stages/{stage_id}/approve",
        headers={"Idempotency-Key": "api-idem-missing-fp"},
        json={
            "route": "coverage",
            "budget_limit": 1200,
            "rationale": "Sem fingerprint",
        },
    )
    assert no_fp_resp.status_code == 422

    # Aprovação com fingerprint obsoleto retorna HTTP 409 Conflict
    stale_resp = client.post(
        f"/api/stages/{stage_id}/approve",
        headers={"Idempotency-Key": "api-idem-stale"},
        json={
            "route": "coverage",
            "budget_limit": 1200,
            "rationale": "Tentativa com fingerprint antigo",
            "expected_compilation_fingerprint": "sha256:stale-fingerprint",
        },
    )
    assert stale_resp.status_code == 409
    assert stale_resp.json()["status"] == "stale_source"

    # Aprovação válida com fingerprint + Idempotency-Key
    cov_fp = comp["coverage"]["compilation_fingerprint"]
    approved_resp = client.post(
        f"/api/stages/{stage_id}/approve",
        headers={"Idempotency-Key": "api-idem-1"},
        json={
            "route": "coverage",
            "budget_limit": 1200,
            "rationale": "Cobertura inclui decisões legadas e rebaixa skills para N1.",
            "expected_compilation_fingerprint": cov_fp,
        },
    )
    assert approved_resp.status_code == 200
    approved = approved_resp.json()
    assert approved["status"] == "ok"
    pkg_id = approved["data"]["id"]

    # Replay idempotente retorna o mesmo pacote sem duplicar
    replay_resp = client.post(
        f"/api/stages/{stage_id}/approve",
        headers={"Idempotency-Key": "api-idem-1"},
        json={
            "route": "coverage",
            "budget_limit": 1200,
            "rationale": "Cobertura inclui decisões legadas e rebaixa skills para N1.",
            "expected_compilation_fingerprint": cov_fp,
        },
    )
    assert replay_resp.status_code == 200
    assert replay_resp.json()["data"]["id"] == pkg_id

    pkg_detail = client.get(f"/api/packages/{pkg_id}").json()
    assert pkg_detail["content_hash"].startswith("sha256:")
    assert "## Fatos Rígidos" in pkg_detail["markdown_render"]

    out = client.post(
        f"/api/packages/{pkg_id}/outcomes",
        json={
            "harness": "claude-code",
            "result": "success",
            "tests_summary": "18 passed",
            "actual_tokens": 5100,
            "measurement_source": "claude_code_status",
        },
    ).json()
    assert out["status"] == "ok"

    # Default de item recém-criado via API deve ser CAPTURED (nunca aprovado silenciosamente)
    created_item = client.post(
        f"/api/projects/{project_id}/items",
        json={
            "stage_id": stage_id,
            "item_type": "hard_fact",
            "title": "Novo fato capturado",
            "payload": {"timeout_ms": 3000},
        },
    ).json()
    assert created_item["status"] == "ok"
    assert created_item["data"]["lifecycle_state"] == "captured"

    # Métricas consolidadas da Seção 17
    metrics_res = client.get(f"/api/projects/{project_id}/metrics").json()
    assert metrics_res["status"] == "ok"
    assert metrics_res["data"]["efficiency"]["packages_approved"] == 1
    assert metrics_res["data"]["efficiency"]["avg_harness_actual_tokens"] == 5100.0
    assert metrics_res["data"]["sufficiency"]["success_count"] == 1
