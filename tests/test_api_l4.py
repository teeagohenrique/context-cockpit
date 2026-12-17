"""Testes HTTP das rotas L4 (Evolution Snapshots & Comparação Determinística)."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from cockpit.api.app import create_app


def test_evolution_snapshots_routes_crud_and_compare(tmp_path: Path) -> None:
    app = create_app(tmp_path / "api_l4.db")
    with TestClient(app) as client:
        # Projeto inexistente -> 404
        assert client.get("/api/projects/prj_nope/evolution-snapshots").status_code == 404
        assert (
            client.post(
                "/api/projects/prj_nope/evolution-snapshots",
                json={"actor": "lead"},
            ).status_code
            == 404
        )

        # Cria dois projetos
        p1 = client.post(
            "/api/projects",
            json={"name": "P1", "north_star": "NS1"},
        ).json()
        p2 = client.post(
            "/api/projects",
            json={"name": "P2", "north_star": "NS2"},
        ).json()

        # Rejeita extra="forbid" e segredo em notes sem vazar o segredo
        assert (
            client.post(
                f"/api/projects/{p1['id']}/evolution-snapshots",
                json={"actor": "lead", "extra_field": 1},
            ).status_code
            == 422
        )
        secret_tok = "ghp_1234567890abcdefghijklmnopqrstuvwxyz1234"
        r_secret = client.post(
            f"/api/projects/{p1['id']}/evolution-snapshots",
            json={"actor": "lead", "notes": f"leaked={secret_tok}"},
        )
        assert r_secret.status_code == 422
        assert secret_tok not in r_secret.text

        # Captura v1 e v2 em P1, e v1 em P2
        r1 = client.post(
            f"/api/projects/{p1['id']}/evolution-snapshots",
            json={"actor": "lead", "label": "v1", "notes": "base"},
        )
        assert r1.status_code == 201
        s1 = r1.json()
        assert s1["version"] == 1
        assert s1["actor"] == "lead"
        assert s1["notes"] == "base"

        # Adiciona decisão aprovada entre v1 e v2
        dec = client.post(
            f"/api/projects/{p1['id']}/decisions",
            json={"statement": "Usar isolamento", "rationale": "Segurança"},
        ).json()
        client.post(
            f"/api/decisions/{dec['id']}/approve",
            json={"decided_by": "lead", "rationale": "ok"},
        )

        r2 = client.post(
            f"/api/projects/{p1['id']}/evolution-snapshots",
            json={"actor": "lead", "label": "v2"},
        )
        assert r2.status_code == 201
        s2 = r2.json()
        assert s2["version"] == 2

        sp2 = client.post(
            f"/api/projects/{p2['id']}/evolution-snapshots",
            json={"actor": "lead", "label": "p2-v1"},
        ).json()

        # Listagem
        r_list = client.get(f"/api/projects/{p1['id']}/evolution-snapshots")
        assert r_list.status_code == 200
        assert [item["version"] for item in r_list.json()] == [2, 1]

        # Comparação válida -> 200
        r_cmp = client.get(
            f"/api/projects/{p1['id']}/evolution-snapshots/compare",
            params={"from_id": s1["id"], "to_id": s2["id"]},
        )
        assert r_cmp.status_code == 200
        cmp_body = r_cmp.json()
        assert cmp_body["summary_deltas"]["decisions_approved"] == 1
        assert dec["id"] in cmp_body["dimensions"]["decisions"]["added"]

        # Mesmo snapshot -> 422
        assert (
            client.get(
                f"/api/projects/{p1['id']}/evolution-snapshots/compare",
                params={"from_id": s1["id"], "to_id": s1["id"]},
            ).status_code
            == 422
        )

        # Cross-project -> 409
        assert (
            client.get(
                f"/api/projects/{p1['id']}/evolution-snapshots/compare",
                params={"from_id": s1["id"], "to_id": sp2["id"]},
            ).status_code
            == 409
        )

        # Snapshot inexistente -> 404
        assert (
            client.get(
                f"/api/projects/{p1['id']}/evolution-snapshots/compare",
                params={"from_id": s1["id"], "to_id": "evs_nope"},
            ).status_code
            == 404
        )
