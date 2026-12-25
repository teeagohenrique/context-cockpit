"""Mixin de skills de projeto e governança de recursos N3."""

from __future__ import annotations

import json
import sqlite3
from typing import TYPE_CHECKING

from cockpit.domain.enums import (
    LifecycleState,
    ResourceAuthorizationState,
)
from cockpit.domain.models import (
    ProjectSkill,
    Skill,
    SkillResourceAuthorization,
    SkillResourceRevocation,
)

if TYPE_CHECKING:
    from cockpit.repositories.database import Database


class SkillsAndN3Mixin:
    """Mixin de skills de projeto e governança de recursos N3."""

    db: Database

    def create_skill(self, skill: Skill) -> Skill:
        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO skills (
                    id, name, description, body_markdown, resources_json, tags_json,
                    compatible_harnesses_json, repo_url, skill_path, commit_sha, license,
                    content_hash, permissions_declared_json, review_state, risk_notes,
                    reviewed_by, reviewed_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    skill.id,
                    skill.name,
                    skill.description,
                    skill.body_markdown,
                    json.dumps(skill.resources, ensure_ascii=False),
                    json.dumps(skill.tags, ensure_ascii=False),
                    json.dumps(skill.compatible_harnesses, ensure_ascii=False),
                    skill.repo_url,
                    skill.skill_path,
                    skill.commit_sha,
                    skill.license,
                    skill.content_hash,
                    json.dumps(skill.permissions_declared, ensure_ascii=False),
                    skill.review_state.value,
                    skill.risk_notes,
                    skill.reviewed_by,
                    skill.reviewed_at,
                ),
            )
        return skill

    def get_skill(self, skill_id: str) -> Skill | None:
        with self.db.transaction() as conn:
            row = conn.execute("SELECT * FROM skills WHERE id = ?", (skill_id,)).fetchone()
        return self._row_to_skill(row) if row else None

    def list_skills(self) -> list[Skill]:
        with self.db.transaction() as conn:
            rows = conn.execute("SELECT * FROM skills ORDER BY name ASC").fetchall()
        return [self._row_to_skill(r) for r in rows]

    def set_project_skill(self, project_skill: ProjectSkill) -> ProjectSkill:
        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO project_skills (project_id, skill_id, enabled, approved_by, approved_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(project_id, skill_id) DO UPDATE SET
                    enabled = excluded.enabled,
                    approved_by = excluded.approved_by,
                    approved_at = excluded.approved_at
                """,
                (
                    project_skill.project_id,
                    project_skill.skill_id,
                    int(project_skill.enabled),
                    project_skill.approved_by,
                    project_skill.approved_at,
                ),
            )
        return project_skill

    def list_enabled_skills_for_project(self, project_id: str) -> list[Skill]:
        with self.db.transaction() as conn:
            rows = conn.execute(
                """
                SELECT s.* FROM skills s
                INNER JOIN project_skills ps ON ps.skill_id = s.id
                WHERE ps.project_id = ? AND ps.enabled = 1
                ORDER BY s.name ASC
                """,
                (project_id,),
            ).fetchall()
        return [self._row_to_skill(r) for r in rows]

    def list_project_skills_state(self, project_id: str) -> dict[str, tuple[Skill, bool]]:
        """Retorna skills associadas ao projeto (habilitadas ou não) com flag enabled."""
        with self.db.transaction() as conn:
            rows = conn.execute(
                """
                SELECT s.*, ps.enabled AS project_enabled
                FROM project_skills ps
                INNER JOIN skills s ON s.id = ps.skill_id
                WHERE ps.project_id = ?
                ORDER BY s.id ASC
                """,
                (project_id,),
            ).fetchall()
        return {
            str(row["id"]): (self._row_to_skill(row), bool(row["project_enabled"]))
            for row in rows
        }

    @staticmethod
    def _row_to_skill(row: sqlite3.Row) -> Skill:
        return Skill(
            id=row["id"],
            name=row["name"],
            description=row["description"],
            body_markdown=row["body_markdown"],
            resources=json.loads(row["resources_json"]),
            tags=json.loads(row["tags_json"]),
            compatible_harnesses=json.loads(row["compatible_harnesses_json"]),
            repo_url=row["repo_url"],
            skill_path=row["skill_path"],
            commit_sha=row["commit_sha"],
            license=row["license"],
            content_hash=row["content_hash"],
            permissions_declared=json.loads(row["permissions_declared_json"]),
            review_state=LifecycleState(row["review_state"]),
            risk_notes=row["risk_notes"],
            reviewed_by=row["reviewed_by"],
            reviewed_at=row["reviewed_at"],
        )

    def record_skill_resource_authorization(
        self, auth: SkillResourceAuthorization
    ) -> SkillResourceAuthorization:
        """Insere decisÃ£o humana append-only em skill_resource_authorizations."""
        with self.db.transaction() as conn:
            cur = conn.execute(
                """
                INSERT INTO skill_resource_authorizations (
                    id, project_id, skill_id, resource_path,
                    authorized_skill_commit_sha, content_hash, state,
                    decided_by, decided_at, rationale,
                    declared_actor, authenticated_principal,
                    auth_mechanism, human_confirmation_evidence
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    auth.id,
                    auth.project_id,
                    auth.skill_id,
                    auth.resource_path,
                    auth.authorized_skill_commit_sha,
                    auth.content_hash,
                    auth.state.value,
                    auth.decided_by,
                    auth.decided_at,
                    auth.rationale,
                    auth.declared_actor,
                    auth.authenticated_principal,
                    auth.auth_mechanism,
                    auth.human_confirmation_evidence,
                ),
            )
            seq = cur.lastrowid
        return auth.model_copy(update={"seq": seq})

    def record_skill_resource_revocation(
        self, revocation: SkillResourceRevocation
    ) -> SkillResourceRevocation:
        """Insere revogaÃ§Ã£o append-only vinculada ao decision_id especÃ­fico."""
        with self.db.transaction() as conn:
            cur = conn.execute(
                """
                INSERT INTO skill_resource_revocations (
                    id, decision_id, revoked_by, revoked_at, rationale
                )
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    revocation.id,
                    revocation.decision_id,
                    revocation.revoked_by,
                    revocation.revoked_at,
                    revocation.rationale,
                ),
            )
            seq = cur.lastrowid
        return revocation.model_copy(update={"seq": seq})

    def list_skill_resource_authorizations(
        self,
        project_id: str,
        skill_id: str,
        resource_path: str,
    ) -> list[SkillResourceAuthorization]:
        """Retorna o histÃ³rico completo ordenado por seq ascendente."""
        with self.db.transaction() as conn:
            rows = conn.execute(
                """
                SELECT * FROM skill_resource_authorizations
                WHERE project_id = ? AND skill_id = ? AND resource_path = ?
                ORDER BY seq ASC
                """,
                (project_id, skill_id, resource_path),
            ).fetchall()
        return [
            SkillResourceAuthorization(
                seq=row["seq"],
                id=row["id"],
                project_id=row["project_id"],
                skill_id=row["skill_id"],
                resource_path=row["resource_path"],
                authorized_skill_commit_sha=row["authorized_skill_commit_sha"],
                content_hash=row["content_hash"],
                state=ResourceAuthorizationState(row["state"]),
                decided_by=row["decided_by"],
                decided_at=row["decided_at"],
                rationale=row["rationale"],
                declared_actor=row["declared_actor"],
                authenticated_principal=row["authenticated_principal"],
                auth_mechanism=row["auth_mechanism"],
                human_confirmation_evidence=row["human_confirmation_evidence"],
            )
            for row in rows
        ]

    def get_latest_skill_resource_authorization(
        self,
        project_id: str,
        skill_id: str,
        resource_path: str,
        content_hash: str,
    ) -> SkillResourceAuthorization | None:
        """Retorna a decisÃ£o mais recente (por seq) para a identidade completa."""
        with self.db.transaction() as conn:
            row = conn.execute(
                """
                SELECT * FROM skill_resource_authorizations
                WHERE project_id = ? AND skill_id = ? AND resource_path = ? AND content_hash = ?
                ORDER BY seq DESC
                LIMIT 1
                """,
                (project_id, skill_id, resource_path, content_hash),
            ).fetchone()
        if not row:
            return None
        return SkillResourceAuthorization(
            seq=row["seq"],
            id=row["id"],
            project_id=row["project_id"],
            skill_id=row["skill_id"],
            resource_path=row["resource_path"],
            authorized_skill_commit_sha=row["authorized_skill_commit_sha"],
            content_hash=row["content_hash"],
            state=ResourceAuthorizationState(row["state"]),
            decided_by=row["decided_by"],
            decided_at=row["decided_at"],
            rationale=row["rationale"],
            declared_actor=row["declared_actor"],
            authenticated_principal=row["authenticated_principal"],
            auth_mechanism=row["auth_mechanism"],
            human_confirmation_evidence=row["human_confirmation_evidence"],
        )

    def is_skill_resource_decision_revoked(self, decision_id: str) -> bool:
        """Verifica se o decision_id especÃ­fico possui registro de revogaÃ§Ã£o."""
        with self.db.transaction() as conn:
            row = conn.execute(
                "SELECT 1 FROM skill_resource_revocations WHERE decision_id = ? LIMIT 1",
                (decision_id,),
            ).fetchone()
        return row is not None

    def has_project_skill(self, project_id: str, skill_id: str) -> bool:
        """Verifica se a skill estÃ¡ vinculada ao projeto em project_skills."""
        with self.db.transaction() as conn:
            row = conn.execute(
                "SELECT 1 FROM project_skills WHERE project_id = ? AND skill_id = ? LIMIT 1",
                (project_id, skill_id),
            ).fetchone()
        return row is not None

    def revoke_latest_skill_resource_authorization_atomic(
        self,
        *,
        project_id: str,
        skill_id: str,
        revocation: SkillResourceRevocation,
    ) -> tuple[str, SkillResourceRevocation | None]:
        """Verifica vÃ­nculo, vigÃªncia V2 (Ãºltimo seq) e grava revogaÃ§Ã£o atomicamente."""
        try:
            with self.db.immediate_transaction() as conn:
                target = conn.execute(
                    """
                    SELECT id, resource_path, content_hash, state
                    FROM skill_resource_authorizations
                    WHERE id = ? AND project_id = ? AND skill_id = ?
                    """,
                    (revocation.decision_id, project_id, skill_id),
                ).fetchone()
                if not target:
                    return "not_found", None

                latest = conn.execute(
                    """
                    SELECT id, state FROM skill_resource_authorizations
                    WHERE project_id = ? AND skill_id = ? AND resource_path = ? AND content_hash = ?
                    ORDER BY seq DESC
                    LIMIT 1
                    """,
                    (project_id, skill_id, target["resource_path"], target["content_hash"]),
                ).fetchone()
                if (
                    not latest
                    or latest["id"] != revocation.decision_id
                    or latest["state"] != ResourceAuthorizationState.AUTHORIZED.value
                ):
                    return "conflict", None

                already_revoked = conn.execute(
                    "SELECT 1 FROM skill_resource_revocations WHERE decision_id = ? LIMIT 1",
                    (revocation.decision_id,),
                ).fetchone()
                if already_revoked:
                    return "conflict", None

                cur = conn.execute(
                    """
                    INSERT INTO skill_resource_revocations (
                        id, decision_id, revoked_by, revoked_at, rationale
                    )
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (
                        revocation.id,
                        revocation.decision_id,
                        revocation.revoked_by,
                        revocation.revoked_at,
                        revocation.rationale,
                    ),
                )
                seq = cur.lastrowid
            return "revoked", revocation.model_copy(update={"seq": seq})
        except sqlite3.IntegrityError as exc:
            msg = str(exc)
            if "skill_resource_revocations.decision_id" in msg or "idx_srr_decision_unique" in msg:
                return "conflict", None
            raise
