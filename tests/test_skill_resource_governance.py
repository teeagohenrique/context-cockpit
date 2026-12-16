"""Testes da Etapa 3 (ADR-018): autorização append-only, V2, inline e bloqueio de override."""

from __future__ import annotations

import hashlib
import subprocess
from pathlib import Path

import pytest

from cockpit.domain.enums import (
    LifecycleState,
    ReasonCode,
    ResourceAuthorizationState,
    SelectionDecision,
)
from cockpit.domain.models import (
    Project,
    ProjectSkill,
    Skill,
    SkillResourceAuthorization,
    SkillResourceRevocation,
)
from cockpit.repositories.database import Database
from cockpit.repositories.store import CockpitRepository
from cockpit.services.skill_resource_governance import (
    ForbiddenResourceOverrideError,
    SkillResourceGovernanceService,
)


def _git(repo: Path, *args: str) -> str:
    res = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    return res.stdout.strip()


def _setup_repo_and_store(tmp_path: Path):
    repo_dir = tmp_path / "proj"
    repo_dir.mkdir()
    _git(repo_dir, "init")
    _git(repo_dir, "config", "core.autocrlf", "false")
    _git(repo_dir, "config", "user.email", "test@example.com")
    _git(repo_dir, "config", "user.name", "Test User")

    skill_dir = repo_dir / "skills" / "auth"
    (skill_dir / "references").mkdir(parents=True)
    (skill_dir / "SKILL.md").write_bytes(b"# Auth Skill\nInstrucoes v1.\n")
    res_bytes = b"# Checklist\n- Validar token\n"
    (skill_dir / "references" / "checklist.md").write_bytes(res_bytes)

    _git(repo_dir, "add", ".")
    _git(repo_dir, "commit", "-m", "v1")
    c1 = _git(repo_dir, "rev-parse", "HEAD")

    db = Database(tmp_path / "test.db")
    store = CockpitRepository(db)
    project = store.create_project(
        Project(name="P1", north_star="N3 seguro", source_root=str(repo_dir))
    )
    skill = store.create_skill(
        Skill(
            name="auth-skill",
            description="Skill de auth",
            body_markdown="# Auth Skill",
            repo_url="https://example.com/repo",
            skill_path="skills/auth/SKILL.md",
            commit_sha=c1,
            license="MIT",
            review_state=LifecycleState.APPROVED,
        )
    )
    store.set_project_skill(ProjectSkill(project_id=project.id, skill_id=skill.id, enabled=True))
    gov = SkillResourceGovernanceService(store)
    content_hash = f"sha256:{hashlib.sha256(res_bytes).hexdigest()}"
    return repo_dir, c1, store, project, skill, gov, content_hash


def test_approved_skill_does_not_auto_authorize_n3_resource(tmp_path: Path) -> None:
    repo_dir, c1, store, project, skill, gov, content_hash = _setup_repo_and_store(tmp_path)

    verdict = gov.evaluate_candidate(
        project=project,
        skill=skill,
        resource_path="references/checklist.md",
        observed_commit_sha=c1,
    )

    assert verdict.eligible is False
    assert verdict.reason_code == ReasonCode.EXCLUDED_NOT_AUTHORIZED


def test_append_only_revocation_rules_and_no_implicit_reactivation(tmp_path: Path) -> None:
    repo_dir, c1, store, project, skill, gov, content_hash = _setup_repo_and_store(tmp_path)

    # 1. A1 autorizado
    a1 = gov.record_authorization(
        SkillResourceAuthorization(
            project_id=project.id,
            skill_id=skill.id,
            resource_path="references/checklist.md",
            authorized_skill_commit_sha=c1,
            content_hash=content_hash,
            state=ResourceAuthorizationState.AUTHORIZED,
        )
    )
    assert gov.is_authorized_for_identity(
        project_id=project.id,
        skill_id=skill.id,
        resource_path="references/checklist.md",
        content_hash=content_hash,
    )

    # 2. A2 autorizado depois de A1
    a2 = gov.record_authorization(
        SkillResourceAuthorization(
            project_id=project.id,
            skill_id=skill.id,
            resource_path="references/checklist.md",
            authorized_skill_commit_sha=c1,
            content_hash=content_hash,
            state=ResourceAuthorizationState.AUTHORIZED,
        )
    )
    # Revogar A1 NÃO deve invalidar A2
    gov.record_revocation(
        SkillResourceRevocation(decision_id=a1.id, rationale="Revogando apenas A1.")
    )
    assert gov.is_authorized_for_identity(
        project_id=project.id,
        skill_id=skill.id,
        resource_path="references/checklist.md",
        content_hash=content_hash,
    )

    # 3. Revogar A2 NÃO deve reativar A1 (nem outra autorização anterior)
    gov.record_revocation(
        SkillResourceRevocation(decision_id=a2.id, rationale="Revogando A2.")
    )
    assert not gov.is_authorized_for_identity(
        project_id=project.id,
        skill_id=skill.id,
        resource_path="references/checklist.md",
        content_hash=content_hash,
    )

    # 4. Histórico permanece intacto (append-only)
    history = store.list_skill_resource_authorizations(project.id, skill.id, "references/checklist.md")
    assert [h.id for h in history] == [a1.id, a2.id]


def test_v2_reuses_authorization_across_commits_recording_both_shas(tmp_path: Path) -> None:
    repo_dir, c1, store, project, skill, gov, content_hash = _setup_repo_and_store(tmp_path)
    gov.record_authorization(
        SkillResourceAuthorization(
            project_id=project.id,
            skill_id=skill.id,
            resource_path="references/checklist.md",
            authorized_skill_commit_sha=c1,
            content_hash=content_hash,
            state=ResourceAuthorizationState.AUTHORIZED,
        )
    )

    # Novo commit C2 altera apenas SKILL.md, mantendo checklist.md com mesmo caminho e hash
    (repo_dir / "skills" / "auth" / "SKILL.md").write_bytes(b"# Auth Skill\nInstrucoes v2.\n")
    _git(repo_dir, "add", "skills/auth/SKILL.md")
    _git(repo_dir, "commit", "-m", "v2")
    c2 = _git(repo_dir, "rev-parse", "HEAD")

    verdict = gov.evaluate_candidate(
        project=project,
        skill=skill,
        resource_path="references/checklist.md",
        observed_commit_sha=c2,
    )

    assert verdict.eligible is True
    assert verdict.reason_code == ReasonCode.RESOURCE_INCLUDED
    assert verdict.authorized_skill_commit_sha == c1
    assert verdict.observed_skill_commit_sha == c2
    assert verdict.validated_resource is not None
    assert verdict.validated_resource.content_hash == content_hash


def test_inline_resources_rejected_in_n3_and_forbidden_overrides_blocked(tmp_path: Path) -> None:
    repo_dir, c1, store, project, skill, gov, content_hash = _setup_repo_and_store(tmp_path)

    # Inline Skill.resources rejeitado em N3
    inline_skill = Skill(
        name="inline-skill",
        description="Skill inline",
        body_markdown="# Inline",
        resources=[{"name": "inline.md", "content": "texto inline"}],
        repo_url="https://example.com/repo",
        skill_path="skills/auth/SKILL.md",
        commit_sha=c1,
        license="MIT",
        review_state=LifecycleState.APPROVED,
    )
    inline_verdict = gov.evaluate_inline_resources_for_n3(inline_skill)
    assert inline_verdict.eligible is False
    assert inline_verdict.reason_code == ReasonCode.EXCLUDED_NOT_AUTHORIZED

    # Override humano bloqueado para os 3 motivos de segurança/autorização
    for forbidden_reason in (
        ReasonCode.EXCLUDED_NOT_AUTHORIZED,
        ReasonCode.EXCLUDED_INTEGRITY_MISMATCH,
        ReasonCode.EXCLUDED_SECRET_SUSPECTED,
    ):
        with pytest.raises(ForbiddenResourceOverrideError):
            gov.validate_resource_override(
                decision=SelectionDecision.INCLUDED,
                current_reason_code=forbidden_reason,
            )


def test_denied_and_revoked_require_rationale_and_migration_009_upgrades_v8(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        SkillResourceAuthorization(
            project_id="prj_1",
            skill_id="skl_1",
            resource_path="references/checklist.md",
            authorized_skill_commit_sha="abc1234",
            content_hash="sha256:" + "0" * 64,
            state=ResourceAuthorizationState.DENIED,
            rationale="   ",
        )

    with pytest.raises(ValueError):
        SkillResourceAuthorization(
            project_id="prj_1",
            skill_id="skl_1",
            resource_path="references/checklist.md",
            authorized_skill_commit_sha="abc1234",
            content_hash="sha256:" + "0" * 64,
            state=ResourceAuthorizationState.REVOKED,
            rationale="tentativa direta",
        )

    with pytest.raises(ValueError):
        SkillResourceRevocation(decision_id="sra_1", rationale="   ")

    # Verifica que Database aplica migration 009 sobre um banco v8 legado
    db_path = tmp_path / "legacy_v8.db"
    import sqlite3

    conn = sqlite3.connect(db_path)
    conn.execute("CREATE TABLE projects (id TEXT PRIMARY KEY);")
    conn.execute("CREATE TABLE skills (id TEXT PRIMARY KEY);")
    conn.execute("PRAGMA user_version = 8;")
    conn.commit()
    conn.close()

    migrated = Database(db_path)
    with migrated.transaction() as c:
        ver = c.execute("PRAGMA user_version;").fetchone()[0]
        tables = {
            r[0]
            for r in c.execute(
                "SELECT name FROM sqlite_master WHERE type='table';"
            ).fetchall()
        }
    assert ver == 11
    assert "skill_resource_authorizations" in tables
    assert "skill_resource_revocations" in tables


def test_sqlite_triggers_block_update_and_delete_on_append_only_tables(tmp_path: Path) -> None:
    import sqlite3

    repo_dir, c1, store, project, skill, gov, content_hash = _setup_repo_and_store(tmp_path)
    auth = gov.record_authorization(
        SkillResourceAuthorization(
            project_id=project.id,
            skill_id=skill.id,
            resource_path="references/checklist.md",
            authorized_skill_commit_sha=c1,
            content_hash=content_hash,
            state=ResourceAuthorizationState.AUTHORIZED,
        )
    )
    rev = gov.record_revocation(
        SkillResourceRevocation(decision_id=auth.id, rationale="Teste de bloqueio SQL.")
    )

    with store.db.transaction() as conn:
        with pytest.raises(sqlite3.DatabaseError, match="append_only_violation"):
            conn.execute(
                "UPDATE skill_resource_authorizations SET state = 'denied' WHERE id = ?",
                (auth.id,),
            )
        with pytest.raises(sqlite3.DatabaseError, match="append_only_violation"):
            conn.execute(
                "DELETE FROM skill_resource_authorizations WHERE id = ?",
                (auth.id,),
            )
        with pytest.raises(sqlite3.DatabaseError, match="append_only_violation"):
            conn.execute(
                "UPDATE skill_resource_revocations SET rationale = 'alterado' WHERE id = ?",
                (rev.id,),
            )
        with pytest.raises(sqlite3.DatabaseError, match="append_only_violation"):
            conn.execute(
                "DELETE FROM skill_resource_revocations WHERE id = ?",
                (rev.id,),
            )
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                """
                INSERT INTO skill_resource_authorizations (
                    id, project_id, skill_id, resource_path,
                    authorized_skill_commit_sha, content_hash, state,
                    decided_by, decided_at, rationale
                )
                VALUES ('sra_bad', ?, ?, 'references/checklist.md', ?, ?, 'denied', 'human', '2026-12-14T00:00:00Z', '   ')
                """,
                (project.id, skill.id, c1, content_hash),
            )
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                """
                INSERT INTO skill_resource_revocations (
                    id, decision_id, revoked_by, revoked_at, rationale
                )
                VALUES ('srr_bad', ?, 'human', '2026-12-14T00:00:00Z', '   ')
                """,
                (auth.id,),
            )


def test_v2_authorization_is_strictly_isolated_by_project_id_and_skill_id(tmp_path: Path) -> None:
    repo_dir, c1, store, project1, skill1, gov, content_hash = _setup_repo_and_store(tmp_path)
    gov.record_authorization(
        SkillResourceAuthorization(
            project_id=project1.id,
            skill_id=skill1.id,
            resource_path="references/checklist.md",
            authorized_skill_commit_sha=c1,
            content_hash=content_hash,
            state=ResourceAuthorizationState.AUTHORIZED,
        )
    )

    # Outro projeto apontando para o mesmo repo/commit/arquivo/hash NÃO herda autorização
    project2 = store.create_project(
        Project(name="P2", north_star="Isolamento", source_root=str(repo_dir))
    )
    verdict_other_project = gov.evaluate_candidate(
        project=project2,
        skill=skill1,
        resource_path="references/checklist.md",
        observed_commit_sha=c1,
    )
    assert verdict_other_project.eligible is False
    assert verdict_other_project.reason_code == ReasonCode.EXCLUDED_NOT_AUTHORIZED

    # Outra skill no mesmo projeto apontando para o mesmo arquivo/hash NÃO herda autorização
    skill2 = store.create_skill(
        Skill(
            name="other-auth-skill",
            description="Outra skill",
            body_markdown="# Outra",
            repo_url="https://example.com/repo",
            skill_path="skills/auth/SKILL.md",
            commit_sha=c1,
            license="MIT",
            review_state=LifecycleState.APPROVED,
        )
    )
    store.set_project_skill(ProjectSkill(project_id=project1.id, skill_id=skill2.id, enabled=True))
    verdict_other_skill = gov.evaluate_candidate(
        project=project1,
        skill=skill2,
        resource_path="references/checklist.md",
        observed_commit_sha=c1,
    )
    assert verdict_other_skill.eligible is False
    assert verdict_other_skill.reason_code == ReasonCode.EXCLUDED_NOT_AUTHORIZED


def test_record_authorization_rejects_unverifiable_commit(tmp_path: Path) -> None:
    repo_dir, c1, store, project, skill, gov, content_hash = _setup_repo_and_store(tmp_path)

    with pytest.raises(ForbiddenResourceOverrideError, match="proveniência"):
        gov.record_authorization(
            SkillResourceAuthorization(
                project_id=project.id,
                skill_id=skill.id,
                resource_path="references/checklist.md",
                authorized_skill_commit_sha="deadbeef",
                content_hash=content_hash,
                state=ResourceAuthorizationState.AUTHORIZED,
            )
        )


def test_record_authorization_rejects_mismatched_content_hash(tmp_path: Path) -> None:
    repo_dir, c1, store, project, skill, gov, content_hash = _setup_repo_and_store(tmp_path)

    with pytest.raises(ForbiddenResourceOverrideError, match="content_hash"):
        gov.record_authorization(
            SkillResourceAuthorization(
                project_id=project.id,
                skill_id=skill.id,
                resource_path="references/checklist.md",
                authorized_skill_commit_sha=c1,
                content_hash="sha256:" + ("0" * 64),
                state=ResourceAuthorizationState.AUTHORIZED,
            )
        )
