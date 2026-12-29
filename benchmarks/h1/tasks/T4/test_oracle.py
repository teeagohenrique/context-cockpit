from __future__ import annotations

import subprocess
from pathlib import Path
from unittest.mock import MagicMock

from fastapi.testclient import TestClient

from cockpit.api.app import create_app
from cockpit.domain.enums import LifecycleState
from cockpit.domain.models import Project, ProjectSkill, Skill
from cockpit.ingestion.skill_resources import (
    MAX_RESOURCE_BYTES,
    DiscoveredSkillResource,
    summarize_discovered_resources,
)
from cockpit.repositories.database import Database
from cockpit.repositories.store import CockpitRepository
from cockpit.services.skill_resource_governance import SkillResourceGovernanceService


def _git(repo: Path, *args: str) -> str:
    res = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    return res.stdout.strip()


def test_t4_summarize_discovered_resources_deterministic() -> None:
    resources = [
        DiscoveredSkillResource("references/guide.MD", "oid1", 120, "sha1", "tree1"),
        DiscoveredSkillResource("scripts/check.py", "oid2", MAX_RESOURCE_BYTES + 1, "sha1", "tree1"),
        DiscoveredSkillResource("README", "oid3", 30, "sha1", "tree1"),
    ]
    summary = summarize_discovered_resources(resources)
    assert summary == {
        "total_count": 3,
        "total_bytes": 120 + MAX_RESOURCE_BYTES + 1 + 30,
        "oversized_count": 1,
        "extensions": {"(none)": 1, ".md": 1, ".py": 1},
    }
    assert list(summary["extensions"].keys()) == ["(none)", ".md", ".py"]

    svc = SkillResourceGovernanceService(MagicMock())
    assert svc.build_resource_summary(resources) == summary


def test_t4_api_list_skill_resources_exposes_summary(tmp_path: Path) -> None:
    repo_dir = tmp_path / "proj"
    repo_dir.mkdir()
    _git(repo_dir, "init")
    _git(repo_dir, "config", "core.autocrlf", "false")
    _git(repo_dir, "config", "user.email", "test@example.com")
    _git(repo_dir, "config", "user.name", "Test User")

    skill_dir = repo_dir / "skills" / "auth"
    (skill_dir / "references").mkdir(parents=True)
    skill_md = b"# Auth Skill\n"
    checklist_md = b"# Checklist\n"
    (skill_dir / "SKILL.md").write_bytes(skill_md)
    (skill_dir / "references" / "checklist.md").write_bytes(checklist_md)
    _git(repo_dir, "add", ".")
    _git(repo_dir, "commit", "-m", "v1")
    c1 = _git(repo_dir, "rev-parse", "HEAD")

    db_file = tmp_path / "t4_oracle.db"
    store = CockpitRepository(Database(db_file))
    project = store.create_project(
        Project(name="T4 Oracle", north_star="API N3", source_root=str(repo_dir))
    )
    skill = store.create_skill(
        Skill(
            name="auth-skill",
            description="Skill auth",
            body_markdown="# Auth Skill\n",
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

    resp = client.get(f"/api/projects/{project.id}/skills/{skill.id}/resources")
    assert resp.status_code == 200
    body = resp.json()
    assert "summary" in body
    assert body["summary"] == {
        "total_count": 1,
        "total_bytes": len(checklist_md),
        "oversized_count": 0,
        "extensions": {".md": 1},
    }
