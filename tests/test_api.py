"""Testes da camada HTTP FastAPI local (Marco 2)."""

from __future__ import annotations

import importlib.util
from pathlib import Path

from fastapi.testclient import TestClient

from cockpit.api.app import create_app
from session_test_helpers import authenticate_client_via_bootstrap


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
    _code = app.state.session_manager.initial_bootstrap_code
    if _code:
        client.get(f"/?bootstrap={_code}", follow_redirects=False)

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


def test_api_returns_404_for_missing_stage_package_and_decision(tmp_path: Path) -> None:
    app = create_app(tmp_path / "missing_entities.db")
    client = TestClient(app)
    _code = app.state.session_manager.initial_bootstrap_code
    if _code:
        client.get(f"/?bootstrap={_code}", follow_redirects=False)

    assert client.get("/api/stages/stg_inexistente/graph").status_code == 404
    assert client.get("/api/packages/pkg_inexistente").status_code == 404
    assert (
        client.patch(
            "/api/decisions/dec_inexistente/revoke",
            json={"rationale": "Não existe"},
        ).status_code
        == 404
    )


def test_api_revoke_decision_requires_rationale_and_revokes(tmp_path: Path) -> None:
    app = create_app(tmp_path / "revoke_api.db")
    client = TestClient(app)
    _code = app.state.session_manager.initial_bootstrap_code
    if _code:
        client.get(f"/?bootstrap={_code}", follow_redirects=False)

    prj = client.post(
        "/api/projects",
        json={"name": "API Revoke Test", "north_star": "Validar revogação"},
    ).json()
    dec = client.post(
        f"/api/projects/{prj['id']}/decisions",
        json={"statement": "Usar timeout de 30s", "rationale": "Decisão inicial"},
    ).json()

    # Justificativa vazia ou só espaços deve retornar 422
    empty_resp = client.patch(
        f"/api/decisions/{dec['id']}/revoke",
        json={"rationale": "   "},
    )
    assert empty_resp.status_code == 422

    # Justificativa válida revoga preservando histórico
    ok_resp = client.patch(
        f"/api/decisions/{dec['id']}/revoke",
        json={"rationale": "Substituída por timeout configurável por rota"},
    )
    assert ok_resp.status_code == 200
    assert ok_resp.json()["status"] == "ok"
    assert ok_resp.json()["data"]["lifecycle_state"] == "revoked"


def test_api_packages_diff_between_two_versions(tmp_path: Path) -> None:
    db_file = tmp_path / "diff_api.db"
    seed_mod = _load_seed_module()
    project_id, stage_id = seed_mod.seed_user_management_api(db_file)

    app = create_app(db_file)
    client = TestClient(app)
    _code = app.state.session_manager.initial_bootstrap_code
    if _code:
        client.get(f"/?bootstrap={_code}", follow_redirects=False)

    # Aprova v1 em Rota de Foco
    comp_v1 = client.post(f"/api/stages/{stage_id}/compile", json={"budget_limit": 1200}).json()
    v1_resp = client.post(
        f"/api/stages/{stage_id}/approve",
        headers={"Idempotency-Key": "diff-v1"},
        json={
            "route": "focus",
            "budget_limit": 1200,
            "rationale": "Versão 1 inicial",
            "expected_compilation_fingerprint": comp_v1["focus"]["compilation_fingerprint"],
        },
    ).json()
    pkg_v1_id = v1_resp["data"]["id"]

    # Adiciona e aprova um novo fato obrigatório na etapa para gerar v2
    created = client.post(
        f"/api/projects/{project_id}/items",
        json={
            "stage_id": stage_id,
            "item_type": "hard_fact",
            "title": "Regra adicional para diff v2",
            "payload": {"max_attempts": 5},
            "scope": ["auth", "password-recovery"],
            "mandatory": True,
        },
    ).json()
    new_item_id = created["data"]["id"]
    assert (
        client.patch(
            f"/api/items/{new_item_id}/state",
            json={"lifecycle_state": "approved"},
        ).status_code
        == 200
    )

    comp_v2 = client.post(f"/api/stages/{stage_id}/compile", json={"budget_limit": 1200}).json()
    v2_resp = client.post(
        f"/api/stages/{stage_id}/approve",
        headers={"Idempotency-Key": "diff-v2"},
        json={
            "route": "focus",
            "budget_limit": 1200,
            "rationale": "Versão 2 com regra adicional",
            "expected_compilation_fingerprint": comp_v2["focus"]["compilation_fingerprint"],
        },
    ).json()
    pkg_v2_id = v2_resp["data"]["id"]

    diff_resp = client.get(
        f"/api/packages/diff?previous_id={pkg_v1_id}&current_id={pkg_v2_id}"
    )
    assert diff_resp.status_code == 200
    diff_body = diff_resp.json()
    assert diff_body["status"] == "ok"
    assert new_item_id in diff_body["data"]["added"]
    assert diff_body["data"]["previous_package_id"] == pkg_v1_id
    assert diff_body["data"]["current_package_id"] == pkg_v2_id


def test_api_rejects_untrusted_host_header(tmp_path: Path) -> None:
    app = create_app(tmp_path / "trusted_host.db")
    client = TestClient(app)
    _code = app.state.session_manager.initial_bootstrap_code
    if _code:
        client.get(f"/?bootstrap={_code}", follow_redirects=False)

    resp = client.get("/api/health", headers={"Host": "evil.example.com"})
    assert resp.status_code == 400


def test_api_blocks_secrets_on_project_stage_decision_and_outcome(tmp_path: Path) -> None:
    db_file = tmp_path / "secrets_entry.db"
    seed_mod = _load_seed_module()
    project_id, stage_id = seed_mod.seed_user_management_api(db_file)

    app = create_app(db_file)
    client = TestClient(app)
    _code = app.state.session_manager.initial_bootstrap_code
    if _code:
        client.get(f"/?bootstrap={_code}", follow_redirects=False)
    fake_secret = "sk-" + "Z9y8X7w6V5" * 3

    # 1. Projeto com segredo na Estrela Norte -> 422 e não persiste
    prj_resp = client.post(
        "/api/projects",
        json={"name": "Leak Prj", "north_star": f"Usar chave {fake_secret}"},
    )
    assert prj_resp.status_code == 422
    assert len(client.get("/api/projects").json()) == 1

    # 2. Etapa com segredo no objetivo -> 422 e não persiste
    stg_resp = client.post(
        f"/api/projects/{project_id}/stages",
        json={"title": "Leak Stage", "objective": f"Configurar {fake_secret}"},
    )
    assert stg_resp.status_code == 422
    assert len(client.get(f"/api/projects/{project_id}/stages").json()) == 1

    # 3. Decisão com segredo na justificativa -> 422 e não persiste
    before_decs = len(client.get(f"/api/projects/{project_id}/decisions").json())
    dec_resp = client.post(
        f"/api/projects/{project_id}/decisions",
        json={"statement": "Decisão qualquer", "rationale": f"Token {fake_secret}"},
    )
    assert dec_resp.status_code == 422
    assert len(client.get(f"/api/projects/{project_id}/decisions").json()) == before_decs

    # 4. Outcome com segredo em rework_notes -> 422 e não persiste
    comp = client.post(f"/api/stages/{stage_id}/compile", json={"budget_limit": 1200}).json()
    approved = client.post(
        f"/api/stages/{stage_id}/approve",
        headers={"Idempotency-Key": "sec-outcome-1"},
        json={
            "route": "focus",
            "budget_limit": 1200,
            "rationale": "Pacote limpo",
            "expected_compilation_fingerprint": comp["focus"]["compilation_fingerprint"],
        },
    ).json()
    pkg_id = approved["data"]["id"]
    out_resp = client.post(
        f"/api/packages/{pkg_id}/outcomes",
        json={
            "harness": "antigravity-ide",
            "result": "success",
            "rework_notes": f"Erro expôs {fake_secret}",
        },
    )
    assert out_resp.status_code == 422
    assert client.get(f"/api/packages/{pkg_id}/outcomes").json() == []

    # 5. Campos secundários: author em decisão/item, justificativa de revogação, harness e measurement_source
    dec_author_resp = client.post(
        f"/api/projects/{project_id}/decisions",
        json={"statement": "Regra limpa", "rationale": "Motivo limpo", "author": fake_secret},
    )
    assert dec_author_resp.status_code == 422

    item_author_resp = client.post(
        f"/api/projects/{project_id}/items",
        json={
            "stage_id": stage_id,
            "item_type": "hard_fact",
            "title": "Fato limpo",
            "payload": {"ok": True},
            "author": fake_secret,
        },
    ).json()
    assert item_author_resp["status"] == "invalid_input"

    valid_dec = client.post(
        f"/api/projects/{project_id}/decisions",
        json={"statement": "Decisão revogável", "rationale": "Motivo válido"},
    ).json()
    revoke_secret_resp = client.patch(
        f"/api/decisions/{valid_dec['id']}/revoke",
        json={"rationale": f"Revogado por vazamento de {fake_secret}"},
    )
    assert revoke_secret_resp.status_code == 422

    harness_secret_resp = client.post(
        f"/api/packages/{pkg_id}/outcomes",
        json={"harness": fake_secret, "result": "success"},
    )
    assert harness_secret_resp.status_code == 422

    source_secret_resp = client.post(
        f"/api/packages/{pkg_id}/outcomes",
        json={
            "harness": "antigravity-ide",
            "result": "success",
            "measurement_source": fake_secret,
        },
    )
    assert source_secret_resp.status_code == 422
    assert client.get(f"/api/packages/{pkg_id}/outcomes").json() == []


def test_api_decision_missing_project_and_cross_project_stage_validation(tmp_path: Path) -> None:
    app = create_app(tmp_path / "ownership.db")
    client = TestClient(app)
    _code = app.state.session_manager.initial_bootstrap_code
    if _code:
        client.get(f"/?bootstrap={_code}", follow_redirects=False)

    # Projeto inexistente ao criar decisão -> 404 (nunca 500)
    missing_resp = client.post(
        "/api/projects/prj_inexistente/decisions",
        json={"statement": "Qualquer", "rationale": "Teste"},
    )
    assert missing_resp.status_code == 404

    # Dois projetos distintos para testar integridade de pertencimento
    prj_a = client.post(
        "/api/projects",
        json={"name": "Projeto A", "north_star": "Auth"},
    ).json()
    prj_b = client.post(
        "/api/projects",
        json={"name": "Projeto B", "north_star": "Pagamentos"},
    ).json()
    stg_b = client.post(
        f"/api/projects/{prj_b['id']}/stages",
        json={"title": "Etapa B", "objective": "Cobrança"},
    ).json()

    # Etapa-pai de outro projeto -> 422
    bad_parent = client.post(
        f"/api/projects/{prj_a['id']}/stages",
        json={"title": "Etapa A", "objective": "Login", "parent_stage_id": stg_b["id"]},
    )
    assert bad_parent.status_code == 422

    # Decisão em Projeto A apontando para Etapa B -> 422
    bad_dec = client.post(
        f"/api/projects/{prj_a['id']}/decisions",
        json={"stage_id": stg_b["id"], "statement": "Regra A", "rationale": "Motivo"},
    )
    assert bad_dec.status_code == 422

    # Item em Projeto A apontando para Etapa B -> invalid_input sem persistir
    bad_item = client.post(
        f"/api/projects/{prj_a['id']}/items",
        json={
            "stage_id": stg_b["id"],
            "item_type": "hard_fact",
            "title": "Fato cruzado",
            "payload": {"k": "v"},
        },
    ).json()
    assert bad_item["status"] == "invalid_input"
    assert client.get(f"/api/projects/{prj_a['id']}/items").json() == []


def test_api_bootstrap_candidates_scan_review_promote_and_dismiss(tmp_path: Path) -> None:
    import json

    repo_root = tmp_path / "sample_repo"
    repo_root.mkdir()
    (repo_root / "pyproject.toml").write_text(
        '[project]\nname = "demo"\nrequires-python = ">=3.11"\ndependencies = ["fastapi"]\n',
        encoding="utf-8",
    )
    fe_dir = repo_root / "frontend"
    fe_dir.mkdir()
    (fe_dir / "package.json").write_text(
        json.dumps({"name": "fe", "scripts": {"test": "vitest run", "build": "vite build"}}),
        encoding="utf-8",
    )

    app = create_app(tmp_path / "bootstrap_api.db")
    client = TestClient(app)
    _code = app.state.session_manager.initial_bootstrap_code
    if _code:
        client.get(f"/?bootstrap={_code}", follow_redirects=False)

    prj = client.post(
        "/api/projects",
        json={"name": "Demo 4A", "north_star": "Revisar candidatos sem aprovação em massa"},
    ).json()
    stg = client.post(
        f"/api/projects/{prj['id']}/stages",
        json={"title": "Etapa Frontend", "objective": "Testes UI", "scope": ["frontend"]},
    ).json()

    # Tentar escanear antes de registrar source_root -> 422
    assert client.post(f"/api/projects/{prj['id']}/candidates/scan").status_code == 422

    # Registra pasta autorizada uma vez
    root_resp = client.patch(
        f"/api/projects/{prj['id']}/source-root",
        json={"source_root": str(repo_root)},
    )
    assert root_resp.status_code == 200
    assert root_resp.json()["source_root"] == str(repo_root.resolve())

    # Escaneia usando a pasta registrada (sem path no body)
    scan_resp = client.post(f"/api/projects/{prj['id']}/candidates/scan")
    assert scan_resp.status_code == 200
    assert scan_resp.json()["status"] == "ok"

    # Lista até 5 priorizando a etapa ativa (escopo frontend vem primeiro!)
    list_resp = client.get(f"/api/projects/{prj['id']}/candidates?stage_id={stg['id']}&limit=5")
    assert list_resp.status_code == 200
    data = list_resp.json()["data"]
    assert len(data["items"]) <= 5
    assert data["items"][0]["relative_path"] == "frontend/package.json"
    assert data["summary"]["suggested"] == 3

    # Nada entrou em context_items antes do clique humano
    assert client.get(f"/api/projects/{prj['id']}/items").json() == []

    # Promove com edição o 1º candidato e descarta o 2º
    c0, c1 = data["items"][0], data["items"][1]
    prom = client.post(
        f"/api/candidates/{c0['id']}/promote",
        json={"stage_id": stg["id"], "title": "Scripts oficiais frontend"},
    )
    assert prom.status_code == 200
    assert prom.json()["details"]["was_edited"] is True
    assert prom.json()["data"]["verification_state"] == "unverified"

    dism = client.post(f"/api/candidates/{c1['id']}/dismiss")
    assert dism.status_code == 200
    assert dism.json()["data"]["status"] == "dismissed"

    # Resumo atualizado mede promovidos, editados e descartados
    after = client.get(f"/api/projects/{prj['id']}/candidates?stage_id={stg['id']}").json()["data"]
    assert after["summary"]["promoted"] == 1
    assert after["summary"]["edited_count"] == 1
    assert after["summary"]["dismissed"] == 1
    assert after["summary"]["suggested"] == 1


def test_api_rejects_cross_origin_write_requests(tmp_path: Path) -> None:
    app = create_app(tmp_path / "origin_guard.db", port=8009)
    client = TestClient(app)
    _code = app.state.session_manager.initial_bootstrap_code
    if _code:
        client.get(f"/?bootstrap={_code}", follow_redirects=False)

    # POST cross-origin externo com JSON -> 403 e não cria projeto
    bad_json = client.post(
        "/api/projects",
        headers={"Origin": "https://evil.example"},
        json={"name": "Evil", "north_star": "CSRF"},
    )
    assert bad_json.status_code == 403

    # POST cross-origin externo sem Content-Type -> 403 (protege independente da versão do FastAPI)
    bad_raw = client.post(
        "/api/projects",
        headers={"Origin": "https://evil.example"},
        content=b'{"name":"EvilRaw","north_star":"CSRF"}',
    )
    assert bad_raw.status_code == 403

    # Outra porta local não autorizada (ex.: 9999 fora de {5173, 8000, 8009}) -> 403
    bad_local_port = client.post(
        "/api/projects",
        headers={"Origin": "http://127.0.0.1:9999"},
        json={"name": "OtherLocalApp", "north_star": "Bloqueado"},
    )
    assert bad_local_port.status_code == 403
    assert client.get("/api/projects").json() == []

    # POST de origens locais explicitamente permitidas (5173 dev, 8000 padrão, 8009 --port e sem Origin) -> 200
    for idx, headers in enumerate(
        [
            {"Origin": "http://127.0.0.1:5173"},
            {"Origin": "http://localhost:8000"},
            {"Origin": "http://127.0.0.1:8009"},
            {},
        ],
        start=1,
    ):
        ok_local = client.post(
            "/api/projects",
            headers=headers,
            json={"name": f"Local OK {idx}", "north_star": "Permitido"},
        )
        assert ok_local.status_code == 200
    assert len(client.get("/api/projects").json()) == 4


def test_cli_rejects_non_local_host(capsys) -> None:
    from cockpit.__main__ import main as cli_main

    code = cli_main(["--host", "0.0.0.0"])
    captured = capsys.readouterr()
    assert code == 2
    assert "loopback" in captured.err.lower()


def test_stage_graph_separates_hash_state_from_verification_state_for_evidence(
    tmp_path: Path,
) -> None:
    from cockpit.domain.enums import EvidenceSourceType
    from cockpit.domain.models import Evidence
    from cockpit.repositories.database import Database
    from cockpit.repositories.store import CockpitRepository

    db_file = tmp_path / "graph_evidence_hash_state.db"
    app = create_app(db_file)
    client = authenticate_client_via_bootstrap(TestClient(app), app)

    prj = client.post(
        "/api/projects",
        json={"name": "Graph Hash State", "north_star": "Separar hash registrado de conferência"},
    ).json()
    stg = client.post(
        f"/api/projects/{prj['id']}/stages",
        json={
            "title": "Etapa 1",
            "objective": "Validar nós de evidência",
            "scope": ["graph"],
            "done_criteria": ["hashState explícito"],
        },
    ).json()

    repo = CockpitRepository(Database(db_file))
    ev_hashed = repo.create_evidence(
        Evidence(
            project_id=prj["id"],
            source_type=EvidenceSourceType.LOCAL_FILE,
            locator="pyproject.toml",
            content_hash="sha256:abc123",
            verification_method="manifest_scanner_v1",
        )
    )
    ev_unhashed = repo.create_evidence(
        Evidence(
            project_id=prj["id"],
            source_type=EvidenceSourceType.LOCAL_FILE,
            locator="README.md",
            content_hash=None,
            verification_method="manual",
        )
    )

    graph = client.get(f"/api/stages/{stg['id']}/graph?budget_limit=1200&route=focus").json()
    nodes_by_id = {n["id"]: n for n in graph["nodes"]}

    hashed_node = nodes_by_id[ev_hashed.id]
    assert hashed_node["nodeType"] == "evidence"
    assert hashed_node["hashState"] == "hashed"
    assert "integrityState" not in hashed_node
    assert hashed_node["verificationState"] == "not_applicable"

    unhashed_node = nodes_by_id[ev_unhashed.id]
    assert unhashed_node["nodeType"] == "evidence"
    assert unhashed_node["hashState"] == "unhashed"
    assert "integrityState" not in unhashed_node
    assert unhashed_node["verificationState"] == "not_applicable"




