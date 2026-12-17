"""Testes contratuais da API N3 (ADR-018): catálogo, autorização, revogação e compilação."""

from __future__ import annotations

import hashlib
import sqlite3
import subprocess
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from cockpit.api.app import create_app
from cockpit.domain.enums import LifecycleState, RouteType
from cockpit.domain.models import Project, ProjectSkill, Skill, SkillResourceRevocation, Stage
from cockpit.repositories.database import Database
from cockpit.repositories.store import CockpitRepository


def _git(repo: Path, *args: str) -> str:
    res = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    return res.stdout.strip()


def _seed_api_n3_env(tmp_path: Path, files: dict[str, bytes] | None = None):
    repo_dir = tmp_path / "proj"
    repo_dir.mkdir()
    _git(repo_dir, "init")
    _git(repo_dir, "config", "core.autocrlf", "false")
    _git(repo_dir, "config", "user.email", "test@example.com")
    _git(repo_dir, "config", "user.name", "Test User")

    skill_dir = repo_dir / "skills" / "auth"
    (skill_dir / "references").mkdir(parents=True)
    (skill_dir / "SKILL.md").write_bytes(b"# Auth Skill\nInstrucoes v1.\n")
    default_bytes = b"# Checklist\n- Validar token\n"
    (skill_dir / "references" / "checklist.md").write_bytes(default_bytes)
    if files:
        for rel, data in files.items():
            target = skill_dir / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)

    _git(repo_dir, "add", ".")
    _git(repo_dir, "commit", "-m", "v1")
    c1 = _git(repo_dir, "rev-parse", "HEAD")

    db_file = tmp_path / "api_n3.db"
    store = CockpitRepository(Database(db_file))
    project = store.create_project(
        Project(name="API N3", north_star="Governanca HTTP N3", source_root=str(repo_dir))
    )
    stage = store.create_stage(
        Stage(
            project_id=project.id,
            title="Etapa N3",
            objective="Testar API N3",
            scope=["auth"],
            done_criteria=["Endpoints validados"],
        )
    )
    skill = store.create_skill(
        Skill(
            name="auth-skill",
            description="Skill N3",
            body_markdown="# Auth Skill\nInstrucoes v1.\n",
            tags=["auth"],
            repo_url="https://example.com/repo",
            skill_path="skills/auth/SKILL.md",
            commit_sha=c1,
            license="MIT",
            review_state=LifecycleState.APPROVED,
        )
    )
    store.set_project_skill(ProjectSkill(project_id=project.id, skill_id=skill.id, enabled=True))
    app = create_app(db_file)
    client = TestClient(app)
    code = app.state.session_manager.initial_bootstrap_code
    assert code is not None
    client.get(f"/?bootstrap={code}", follow_redirects=False)
    return client, store, repo_dir, c1, project, stage, skill


def _catalog_item(client: TestClient, project_id: str, skill_id: str, path: str) -> dict:
    resp = client.get(f"/api/projects/{project_id}/skills/{skill_id}/resources")
    assert resp.status_code == 200
    for item in resp.json()["resources"]:
        if item["resource_path"] == path:
            return item
    raise AssertionError(f"Recurso {path} não encontrado no catálogo.")


# --- 1 a 8: Catálogo ---------------------------------------------------------------------


def test_01_catalog_returns_not_reviewed_for_new_resource(tmp_path: Path) -> None:
    client, _, _, _, project, _, skill = _seed_api_n3_env(tmp_path)
    item = _catalog_item(client, project.id, skill.id, "references/checklist.md")
    assert item["effective_state"] == "not_reviewed"
    assert item["latest_decision_id"] is None


def test_02_catalog_returns_safe_preview_truncated_at_400_chars(tmp_path: Path) -> None:
    long_text = b"X" * 600
    client, _, _, _, project, _, skill = _seed_api_n3_env(
        tmp_path, files={"references/long.md": long_text}
    )
    item = _catalog_item(client, project.id, skill.id, "references/long.md")
    assert item["preview_status"] == "ok"
    assert item["preview_truncated"] is True
    assert len(item["preview"]) == 400


def test_03_catalog_returns_blocked_secret_without_preview_text(tmp_path: Path) -> None:
    secret_bytes = b"OPENAI_KEY = sk-abcdefghijklmnopqrstuvwxyz123456\n"
    client, _, _, _, project, _, skill = _seed_api_n3_env(
        tmp_path, files={"references/secret.md": secret_bytes}
    )
    item = _catalog_item(client, project.id, skill.id, "references/secret.md")
    assert item["preview_status"] == "blocked_secret"
    assert item["error_code"] == "secret_suspected"
    assert item["preview"] is None
    assert item["content_hash"] == f"sha256:{hashlib.sha256(secret_bytes).hexdigest()}"


def test_04_catalog_returns_blocked_size_above_65536_bytes(tmp_path: Path) -> None:
    oversized = b"B" * 65_537
    client, _, _, _, project, _, skill = _seed_api_n3_env(
        tmp_path, files={"references/big.md": oversized}
    )
    item = _catalog_item(client, project.id, skill.id, "references/big.md")
    assert item["preview_status"] == "blocked_size"
    assert item["error_code"] == "resource_too_large"
    assert item["content_hash"] is None
    assert item["effective_state"] == "not_reviewed"
    assert item["preview"] is None


def test_05_catalog_returns_blocked_integrity_on_local_modification(tmp_path: Path) -> None:
    client, _, repo_dir, _, project, _, skill = _seed_api_n3_env(tmp_path)
    (repo_dir / "skills" / "auth" / "references" / "checklist.md").write_bytes(b"adulterado\n")
    item = _catalog_item(client, project.id, skill.id, "references/checklist.md")
    assert item["preview_status"] == "blocked_integrity"
    assert item["error_code"] == "integrity_or_handle_error"
    assert item["content_hash"] is None
    assert item["effective_state"] == "not_reviewed"


def test_06_catalog_never_exposes_absolute_paths_in_status_notes(tmp_path: Path) -> None:
    client, _, repo_dir, _, project, _, skill = _seed_api_n3_env(tmp_path)
    (repo_dir / "skills" / "auth" / "references" / "checklist.md").write_bytes(b"adulterado\n")
    item = _catalog_item(client, project.id, skill.id, "references/checklist.md")
    assert str(repo_dir) not in item["status_note"]
    assert str(tmp_path) not in item["status_note"]


def test_07_catalog_derives_pending_authorized_denied_and_revoked(tmp_path: Path) -> None:
    client, _, _, _, project, _, skill = _seed_api_n3_env(tmp_path)
    base_url = f"/api/projects/{project.id}/skills/{skill.id}/resources"

    r1 = client.post(f"{base_url}/authorize", json={"resource_path": "references/checklist.md", "state": "pending"})
    assert r1.status_code == 201
    assert _catalog_item(client, project.id, skill.id, "references/checklist.md")["effective_state"] == "pending"

    r2 = client.post(
        f"{base_url}/authorize",
        json={"resource_path": "references/checklist.md", "state": "denied", "rationale": "Não usar agora."},
    )
    assert r2.status_code == 201
    assert _catalog_item(client, project.id, skill.id, "references/checklist.md")["effective_state"] == "denied"

    r3 = client.post(
        f"{base_url}/authorize",
        json={"resource_path": "references/checklist.md", "state": "authorized", "rationale": "Revisado."},
    )
    assert r3.status_code == 201
    dec_id = r3.json()["id"]
    item_auth = _catalog_item(client, project.id, skill.id, "references/checklist.md")
    assert item_auth["effective_state"] == "authorized"
    assert item_auth["latest_decision_id"] == dec_id

    r4 = client.post(f"{base_url}/revoke", json={"decision_id": dec_id, "rationale": "Revogado."})
    assert r4.status_code == 201
    assert _catalog_item(client, project.id, skill.id, "references/checklist.md")["effective_state"] == "revoked"


def test_08_catalog_does_not_reactivate_a1_when_a2_is_revoked(tmp_path: Path) -> None:
    client, _, _, _, project, _, skill = _seed_api_n3_env(tmp_path)
    base_url = f"/api/projects/{project.id}/skills/{skill.id}/resources"

    client.post(f"{base_url}/authorize", json={"resource_path": "references/checklist.md", "state": "authorized"})
    a2 = client.post(f"{base_url}/authorize", json={"resource_path": "references/checklist.md", "state": "authorized"})
    a2_id = a2.json()["id"]
    client.post(f"{base_url}/revoke", json={"decision_id": a2_id, "rationale": "Revogando A2."})

    item = _catalog_item(client, project.id, skill.id, "references/checklist.md")
    assert item["effective_state"] == "revoked"
    assert item["latest_decision_id"] == a2_id


# --- 9 a 17: Autorização -----------------------------------------------------------------


def test_09_authorize_rejects_not_reviewed_with_422(tmp_path: Path) -> None:
    client, _, _, _, project, _, skill = _seed_api_n3_env(tmp_path)
    resp = client.post(
        f"/api/projects/{project.id}/skills/{skill.id}/resources/authorize",
        json={"resource_path": "references/checklist.md", "state": "not_reviewed"},
    )
    assert resp.status_code == 422


def test_10_authorize_rejects_denied_without_rationale_with_422(tmp_path: Path) -> None:
    client, _, _, _, project, _, skill = _seed_api_n3_env(tmp_path)
    resp = client.post(
        f"/api/projects/{project.id}/skills/{skill.id}/resources/authorize",
        json={"resource_path": "references/checklist.md", "state": "denied", "rationale": "   "},
    )
    assert resp.status_code == 422


def test_11_authorize_rejects_client_supplied_hash_or_commit_sha(tmp_path: Path) -> None:
    client, _, _, c1, project, _, skill = _seed_api_n3_env(tmp_path)
    resp = client.post(
        f"/api/projects/{project.id}/skills/{skill.id}/resources/authorize",
        json={
            "resource_path": "references/checklist.md",
            "state": "authorized",
            "content_hash": "sha256:" + "0" * 64,
            "authorized_skill_commit_sha": c1,
        },
    )
    assert resp.status_code == 422


def test_12_authorize_computes_hash_and_commit_exclusively_on_server(tmp_path: Path) -> None:
    client, _, repo_dir, c1, project, _, skill = _seed_api_n3_env(tmp_path)
    expected_bytes = (repo_dir / "skills" / "auth" / "references" / "checklist.md").read_bytes()
    expected_hash = f"sha256:{hashlib.sha256(expected_bytes).hexdigest()}"

    resp = client.post(
        f"/api/projects/{project.id}/skills/{skill.id}/resources/authorize",
        json={"resource_path": "references/checklist.md", "state": "authorized"},
    )
    assert resp.status_code == 201
    data = resp.json()
    assert data["content_hash"] == expected_hash
    assert data["authorized_skill_commit_sha"] == c1


def test_13_authorize_returns_404_when_project_skill_or_link_missing(tmp_path: Path) -> None:
    client, store, repo_dir, c1, project, _, skill = _seed_api_n3_env(tmp_path)
    unlinked_proj = store.create_project(
        Project(name="Outro", north_star="Sem vinculo", source_root=str(repo_dir))
    )
    for pid, sid in [("prj_missing", skill.id), (project.id, "skl_missing"), (unlinked_proj.id, skill.id)]:
        resp = client.post(
            f"/api/projects/{pid}/skills/{sid}/resources/authorize",
            json={"resource_path": "references/checklist.md", "state": "authorized"},
        )
        assert resp.status_code == 404


def test_14_authorize_blocks_secret_suspected_with_422(tmp_path: Path) -> None:
    client, _, _, _, project, _, skill = _seed_api_n3_env(
        tmp_path, files={"references/secret.md": b"OPENAI_KEY = sk-abcdefghijklmnopqrstuvwxyz123456\n"}
    )
    resp = client.post(
        f"/api/projects/{project.id}/skills/{skill.id}/resources/authorize",
        json={"resource_path": "references/secret.md", "state": "authorized"},
    )
    assert resp.status_code == 422
    assert resp.json()["detail"]["error_code"] == "secret_suspected"


def test_15_authorize_allows_denied_with_rationale_for_secret_suspected(tmp_path: Path) -> None:
    client, _, _, _, project, _, skill = _seed_api_n3_env(
        tmp_path, files={"references/secret.md": b"OPENAI_KEY = sk-abcdefghijklmnopqrstuvwxyz123456\n"}
    )
    resp = client.post(
        f"/api/projects/{project.id}/skills/{skill.id}/resources/authorize",
        json={
            "resource_path": "references/secret.md",
            "state": "denied",
            "rationale": "Contém chave de API.",
        },
    )
    assert resp.status_code == 201
    assert resp.json()["state"] == "denied"


def test_16_authorize_allows_pending_for_secret_suspected(tmp_path: Path) -> None:
    client, _, _, _, project, _, skill = _seed_api_n3_env(
        tmp_path, files={"references/secret.md": b"OPENAI_KEY = sk-abcdefghijklmnopqrstuvwxyz123456\n"}
    )
    resp = client.post(
        f"/api/projects/{project.id}/skills/{skill.id}/resources/authorize",
        json={"resource_path": "references/secret.md", "state": "pending"},
    )
    assert resp.status_code == 201
    assert resp.json()["state"] == "pending"


def test_17_authorize_rejects_when_no_verifiable_hash_exists(tmp_path: Path) -> None:
    client, _, _, _, project, _, skill = _seed_api_n3_env(
        tmp_path, files={"references/big.md": b"Z" * 65_537}
    )
    resp = client.post(
        f"/api/projects/{project.id}/skills/{skill.id}/resources/authorize",
        json={"resource_path": "references/big.md", "state": "authorized"},
    )
    assert resp.status_code == 422
    assert resp.json()["detail"]["error_code"] == "resource_too_large"


# --- 18 a 24: Revogação ------------------------------------------------------------------


def test_18_revoke_requires_non_blank_rationale(tmp_path: Path) -> None:
    client, _, _, _, project, _, skill = _seed_api_n3_env(tmp_path)
    resp = client.post(
        f"/api/projects/{project.id}/skills/{skill.id}/resources/revoke",
        json={"decision_id": "sra_any", "rationale": "   "},
    )
    assert resp.status_code == 422


def test_19_revoke_returns_404_for_decision_from_other_project_or_skill(tmp_path: Path) -> None:
    client, store, repo_dir, c1, project1, _, skill1 = _seed_api_n3_env(tmp_path)
    auth = client.post(
        f"/api/projects/{project1.id}/skills/{skill1.id}/resources/authorize",
        json={"resource_path": "references/checklist.md", "state": "authorized"},
    ).json()

    project2 = store.create_project(
        Project(name="P2", north_star="Outro", source_root=str(repo_dir))
    )
    store.set_project_skill(ProjectSkill(project_id=project2.id, skill_id=skill1.id, enabled=True))
    resp = client.post(
        f"/api/projects/{project2.id}/skills/{skill1.id}/resources/revoke",
        json={"decision_id": auth["id"], "rationale": "Tentativa cruzada."},
    )
    assert resp.status_code == 404


def test_20_revoke_latest_active_authorization_returns_201(tmp_path: Path) -> None:
    client, _, _, _, project, _, skill = _seed_api_n3_env(tmp_path)
    base_url = f"/api/projects/{project.id}/skills/{skill.id}/resources"
    auth = client.post(
        f"{base_url}/authorize",
        json={"resource_path": "references/checklist.md", "state": "authorized"},
    ).json()
    resp = client.post(
        f"{base_url}/revoke",
        json={"decision_id": auth["id"], "rationale": "Não mais necessário."},
    )
    assert resp.status_code == 201
    assert resp.json()["effective_state"] == "revoked"


def test_21_revoke_returns_409_for_pending_denied_or_already_revoked(tmp_path: Path) -> None:
    client, _, _, _, project, _, skill = _seed_api_n3_env(tmp_path)
    base_url = f"/api/projects/{project.id}/skills/{skill.id}/resources"

    pend = client.post(
        f"{base_url}/authorize",
        json={"resource_path": "references/checklist.md", "state": "pending"},
    ).json()
    assert client.post(f"{base_url}/revoke", json={"decision_id": pend["id"], "rationale": "x"}).status_code == 409

    den = client.post(
        f"{base_url}/authorize",
        json={"resource_path": "references/checklist.md", "state": "denied", "rationale": "negado"},
    ).json()
    assert client.post(f"{base_url}/revoke", json={"decision_id": den["id"], "rationale": "x"}).status_code == 409

    auth = client.post(
        f"{base_url}/authorize",
        json={"resource_path": "references/checklist.md", "state": "authorized"},
    ).json()
    assert client.post(f"{base_url}/revoke", json={"decision_id": auth["id"], "rationale": "1a"}).status_code == 201
    assert client.post(f"{base_url}/revoke", json={"decision_id": auth["id"], "rationale": "2a"}).status_code == 409


def test_22_revoke_returns_409_when_decision_id_is_not_latest_for_v2_identity(tmp_path: Path) -> None:
    client, _, _, _, project, _, skill = _seed_api_n3_env(tmp_path)
    base_url = f"/api/projects/{project.id}/skills/{skill.id}/resources"
    a1 = client.post(
        f"{base_url}/authorize",
        json={"resource_path": "references/checklist.md", "state": "authorized"},
    ).json()
    client.post(
        f"{base_url}/authorize",
        json={"resource_path": "references/checklist.md", "state": "authorized"},
    )
    resp = client.post(
        f"{base_url}/revoke",
        json={"decision_id": a1["id"], "rationale": "A1 antigo."},
    )
    assert resp.status_code == 409


def test_23_revoke_atomic_check_and_insert_rejects_concurrent_duplicate(tmp_path: Path) -> None:
    client, store, _, _, project, _, skill = _seed_api_n3_env(tmp_path)
    base_url = f"/api/projects/{project.id}/skills/{skill.id}/resources"
    auth = client.post(
        f"{base_url}/authorize",
        json={"resource_path": "references/checklist.md", "state": "authorized"},
    ).json()

    barrier = threading.Barrier(2)

    def _call_revoke(tag: str) -> int:
        barrier.wait(timeout=5)
        resp = client.post(
            f"{base_url}/revoke",
            json={"decision_id": auth["id"], "rationale": f"concorrente {tag}"},
        )
        return resp.status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        statuses = sorted(list(pool.map(_call_revoke, ["t1", "t2"])))

    assert statuses == [201, 409]
    with store.db.transaction() as conn:
        count = conn.execute(
            "SELECT COUNT(*) FROM skill_resource_revocations WHERE decision_id = ?",
            (auth["id"],),
        ).fetchone()[0]
    assert count == 1


def test_23b_direct_duplicate_revocation_insert_rejected_by_unique_constraint(
    tmp_path: Path,
) -> None:
    client, store, _, _, project, _, skill = _seed_api_n3_env(tmp_path)
    base_url = f"/api/projects/{project.id}/skills/{skill.id}/resources"
    auth = client.post(
        f"{base_url}/authorize",
        json={"resource_path": "references/checklist.md", "state": "authorized"},
    ).json()

    store.record_skill_resource_revocation(
        SkillResourceRevocation(decision_id=auth["id"], rationale="primeira direta")
    )
    with pytest.raises(sqlite3.IntegrityError):
        store.record_skill_resource_revocation(
            SkillResourceRevocation(decision_id=auth["id"], rationale="duplicata direta")
        )


def test_23c_operational_error_during_revoke_is_not_masked_as_conflict(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, store, _, _, project, _, skill = _seed_api_n3_env(tmp_path)
    base_url = f"/api/projects/{project.id}/skills/{skill.id}/resources"
    auth = client.post(
        f"{base_url}/authorize",
        json={"resource_path": "references/checklist.md", "state": "authorized"},
    ).json()

    def _fail_immediate(self):
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(Database, "immediate_transaction", _fail_immediate)

    with pytest.raises(sqlite3.OperationalError, match="disk I/O error"):
        client.post(
            f"{base_url}/revoke",
            json={"decision_id": auth["id"], "rationale": "erro operacional simulado"},
        )


def test_24_revoking_a2_does_not_reactivate_a1_in_compile(tmp_path: Path) -> None:
    client, _, _, c1, project, stage, skill = _seed_api_n3_env(tmp_path)
    base_url = f"/api/projects/{project.id}/skills/{skill.id}/resources"
    client.post(f"{base_url}/authorize", json={"resource_path": "references/checklist.md", "state": "authorized"})
    a2 = client.post(f"{base_url}/authorize", json={"resource_path": "references/checklist.md", "state": "authorized"}).json()
    client.post(f"{base_url}/revoke", json={"decision_id": a2["id"], "rationale": "Revogando A2."})

    comp = client.post(
        f"/api/stages/{stage.id}/compile",
        json={
            "budget_limit": 5000,
            "resource_selections": {
                skill.id: [{"resource_path": "references/checklist.md", "priority": 1, "observed_commit_sha": c1}]
            },
        },
    )
    assert comp.status_code == 200
    cand = next(c for c in comp.json()["focus"]["candidates"] if c["entity_id"] == skill.id)
    assert cand["included_level"] == "N2"


# --- 25 a 31: Compilação e Aprovação -----------------------------------------------------


def test_25_compile_accepts_typed_resource_selection_input(tmp_path: Path) -> None:
    client, _, _, c1, project, stage, skill = _seed_api_n3_env(tmp_path)
    client.post(
        f"/api/projects/{project.id}/skills/{skill.id}/resources/authorize",
        json={"resource_path": "references/checklist.md", "state": "authorized"},
    )
    bad = client.post(
        f"/api/stages/{stage.id}/compile",
        json={
            "budget_limit": 5000,
            "resource_selections": {skill.id: [{"resource_path": "../escape.md", "priority": 1}]},
        },
    )
    assert bad.status_code == 422

    ok = client.post(
        f"/api/stages/{stage.id}/compile",
        json={
            "budget_limit": 5000,
            "resource_selections": {
                skill.id: [{"resource_path": "references/checklist.md", "priority": 1, "observed_commit_sha": c1}]
            },
        },
    )
    assert ok.status_code == 200
    assert ok.json()["focus"]["snapshot"]["skills"][0]["included_level"] == "N3"


def test_26_compile_respects_s1_priority_and_deterministic_tie_break(tmp_path: Path) -> None:
    files = {
        "references/b_second.md": b"curto\n",
        "references/a_first.md": b"primeiro maior\n",
    }
    client, _, _, c1, project, stage, skill = _seed_api_n3_env(tmp_path, files=files)
    base_url = f"/api/projects/{project.id}/skills/{skill.id}/resources"
    for p in ("references/a_first.md", "references/b_second.md"):
        client.post(f"{base_url}/authorize", json={"resource_path": p, "state": "authorized"})

    resp = client.post(
        f"/api/stages/{stage.id}/compile",
        json={
            "budget_limit": 5000,
            "resource_selections": {
                skill.id: [
                    {"resource_path": "references/b_second.md", "priority": 2, "observed_commit_sha": c1},
                    {"resource_path": "references/a_first.md", "priority": 1, "observed_commit_sha": c1},
                ]
            },
        },
    )
    assert resp.status_code == 200
    selected = resp.json()["focus"]["snapshot"]["skills"][0]["selected_resources"]
    assert [r["path"] for r in selected] == ["references/a_first.md", "references/b_second.md"]


def test_27_compile_validates_observed_commit_sha_against_server(tmp_path: Path) -> None:
    client, _, _, _, project, stage, skill = _seed_api_n3_env(tmp_path)
    client.post(
        f"/api/projects/{project.id}/skills/{skill.id}/resources/authorize",
        json={"resource_path": "references/checklist.md", "state": "authorized"},
    )
    resp = client.post(
        f"/api/stages/{stage.id}/compile",
        json={
            "budget_limit": 5000,
            "resource_selections": {
                skill.id: [{"resource_path": "references/checklist.md", "priority": 1, "observed_commit_sha": "deadbeef"}]
            },
        },
    )
    assert resp.status_code == 422
    assert resp.json()["detail"]["error_code"] == "origin_not_verifiable"


def test_28_compile_converts_forbidden_override_to_http_403(tmp_path: Path) -> None:
    client, _, _, c1, project, stage, skill = _seed_api_n3_env(tmp_path)
    resp = client.post(
        f"/api/stages/{stage.id}/compile",
        json={
            "budget_limit": 5000,
            "resource_selections": {
                skill.id: [{"resource_path": "references/checklist.md", "priority": 1, "observed_commit_sha": c1}]
            },
            "resource_overrides": {skill.id: {"references/checklist.md": "included"}},
        },
    )
    assert resp.status_code == 403
    detail = resp.json()["detail"]
    assert detail["error_code"] == "forbidden_resource_override"
    assert detail["message"] == (
        "Override humano não permitido para recurso N3 não autorizado, "
        "com divergência de integridade ou suspeita de segredo."
    )
    assert "references/checklist.md" not in detail["message"]


def test_29_compile_blocks_override_for_not_authorized_integrity_and_secret(tmp_path: Path) -> None:
    files = {
        "references/tampered.md": b"original\n",
        "references/secret.md": b"OPENAI_KEY = sk-abcdefghijklmnopqrstuvwxyz123456\n",
    }
    client, store, repo_dir, c1, project, stage, skill = _seed_api_n3_env(tmp_path, files=files)
    base_url = f"/api/projects/{project.id}/skills/{skill.id}/resources"
    client.post(f"{base_url}/authorize", json={"resource_path": "references/tampered.md", "state": "authorized"})
    (repo_dir / "skills" / "auth" / "references" / "tampered.md").write_bytes(b"adulterado\n")

    for path in ("references/checklist.md", "references/tampered.md", "references/secret.md"):
        resp = client.post(
            f"/api/stages/{stage.id}/compile",
            json={
                "budget_limit": 5000,
                "resource_selections": {
                    skill.id: [{"resource_path": path, "priority": 1, "observed_commit_sha": c1}]
                },
                "resource_overrides": {skill.id: {path: "included"}},
            },
        )
        assert resp.status_code == 403
        detail = resp.json()["detail"]
        assert detail["error_code"] == "forbidden_resource_override"
        assert detail["message"] == (
            "Override humano não permitido para recurso N3 não autorizado, "
            "com divergência de integridade ou suspeita de segredo."
        )
        assert path not in detail["message"]


def test_30_compile_and_approve_preserve_n1_n2_compatibility_without_n3(tmp_path: Path) -> None:
    client, _, _, _, project, stage, skill = _seed_api_n3_env(tmp_path)
    comp = client.post(f"/api/stages/{stage.id}/compile", json={"budget_limit": 5000})
    assert comp.status_code == 200
    focus = comp.json()["focus"]
    assert focus["snapshot"]["skills"][0]["included_level"] == "N2"

    app_resp = client.post(
        f"/api/stages/{stage.id}/approve",
        headers={"Idempotency-Key": "idem-n2-compat"},
        json={
            "route": RouteType.FOCUS.value,
            "budget_limit": 5000,
            "rationale": "Aprovação N2 compatível.",
            "expected_compilation_fingerprint": focus["compilation_fingerprint"],
        },
    )
    assert app_resp.status_code == 200


def test_31_compile_and_approve_preserve_n3_budget_and_frozen_snapshot(tmp_path: Path) -> None:
    client, _, _, c1, project, stage, skill = _seed_api_n3_env(tmp_path)
    client.post(
        f"/api/projects/{project.id}/skills/{skill.id}/resources/authorize",
        json={"resource_path": "references/checklist.md", "state": "authorized"},
    )
    selections = {
        skill.id: [{"resource_path": "references/checklist.md", "priority": 1, "observed_commit_sha": c1}]
    }
    comp = client.post(
        f"/api/stages/{stage.id}/compile",
        json={"budget_limit": 5000, "resource_selections": selections},
    )
    assert comp.status_code == 200
    focus = comp.json()["focus"]

    app_resp = client.post(
        f"/api/stages/{stage.id}/approve",
        headers={"Idempotency-Key": "idem-n3-freeze"},
        json={
            "route": RouteType.FOCUS.value,
            "budget_limit": 5000,
            "rationale": "Congelamento N3.",
            "resource_selections": selections,
            "expected_compilation_fingerprint": focus["compilation_fingerprint"],
        },
    )
    assert app_resp.status_code == 200
    pkg = app_resp.json()["data"]
    assert pkg["estimated_tokens"] <= 5000
    assert pkg["snapshot"]["skills"][0]["included_level"] == "N3"
    assert pkg["snapshot"]["skills"][0]["selected_resources"][0]["path"] == "references/checklist.md"
    assert "references/checklist.md" in pkg["markdown_render"]
