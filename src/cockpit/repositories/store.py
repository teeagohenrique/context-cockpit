"""RepositÃ³rio SQLite para todas as 12 entidades do Cockpit de Contexto."""

from __future__ import annotations

import json
import sqlite3
from typing import TYPE_CHECKING, Any, Literal

from cockpit.domain.enums import (
    CandidateStatus,
    ContextItemType,
    ContextRelationType,
    ContextSufficiency,
    EngineeringMemoryType,
    EvidenceRelationType,
    EvidenceSourceType,
    GoalPlanStatus,
    GovernanceVerdict,
    IncludedLevel,
    IntegrationStatus,
    LifecycleState,
    MemoryReviewState,
    MemoryValidityStatus,
    MissionEnvelopeStatus,
    OutcomeResult,
    PackageStatus,
    PlanningVerdict,
    PrecisionType,
    ReasonCode,
    RecommendationActionKind,
    RecommendationDecisionType,
    ResourceAuthorizationState,
    RouteType,
    SelectionDecision,
    StageStatus,
    VerificationState,
)
from cockpit.domain.models import (
    ContextItem,
    ContextItemEvidence,
    ContextRelation,
    Decision,
    DiscoveredCandidate,
    EngineeringMemoryEntry,
    EngineeringMemoryEvent,
    Evidence,
    EvolutionSnapshot,
    GoalBudget,
    GoalPlan,
    GoalPlanStep,
    MissionEnvelope,
    MissionEnvelopeTransition,
    MissionExecutionRecord,
    Outcome,
    Package,
    PackageItem,
    Project,
    ProjectSkill,
    RecommendationDecisionRecord,
    Skill,
    SkillResourceAuthorization,
    SkillResourceRevocation,
    Stage,
    WorkspaceIntegrationEvent,
    WorkspaceIntegrationRecord,
    classify_interrupted_verdict,
    utc_now_iso,
    validate_and_split_execution_violations,
)
from cockpit.repositories.database import Database

if TYPE_CHECKING:
    from cockpit.services.egress_governance import EgressDecision
    from cockpit.services.observability_correlation import (
        ProposalAttemptRecord,
        RunSkillUsageRecord,
    )


class ConcurrentModificationError(RuntimeError):
    """Sinaliza que o registro alvo foi alterado concorrentemente antes da gravaÃ§Ã£o atÃ´mica."""


class MissingEvidenceReferenceError(ValueError):
    """Sinaliza que uma ou mais evidÃªncias exigidas nÃ£o existem no projeto alvo."""


class GoalBudgetExhaustedError(RuntimeError):
    """Sinaliza que o orÃ§amento global de retentativas/missÃµes do GoalPlan foi esgotado."""


class CockpitRepository:
    """OperaÃ§Ãµes CRUD determinÃ­sticas sobre SQLite (sem regras de negÃ³cio do compilador)."""

    def __init__(self, db: Database) -> None:
        self.db = db

    # --- Projects ---

    def create_project(self, project: Project) -> Project:
        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO projects (id, name, north_star, description, source_root, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    project.id,
                    project.name,
                    project.north_star,
                    project.description,
                    project.source_root,
                    project.created_at,
                    project.updated_at,
                ),
            )
        return project

    def update_project_source_root(self, project_id: str, source_root: str) -> Project | None:
        now = utc_now_iso()
        with self.db.transaction() as conn:
            conn.execute(
                "UPDATE projects SET source_root = ?, updated_at = ? WHERE id = ?",
                (source_root, now, project_id),
            )
        return self.get_project(project_id)

    def get_project(self, project_id: str) -> Project | None:
        with self.db.transaction() as conn:
            row = conn.execute("SELECT * FROM projects WHERE id = ?", (project_id,)).fetchone()
        return self._row_to_project(row) if row else None

    def list_projects(self) -> list[Project]:
        with self.db.transaction() as conn:
            rows = conn.execute("SELECT * FROM projects ORDER BY created_at ASC, id ASC").fetchall()
        return [self._row_to_project(r) for r in rows]

    # --- Stages ---

    def create_stage(self, stage: Stage) -> Stage:
        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO stages (
                    id, project_id, parent_stage_id, title, objective,
                    scope_json, done_criteria_json, status, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    stage.id,
                    stage.project_id,
                    stage.parent_stage_id,
                    stage.title,
                    stage.objective,
                    json.dumps(stage.scope, ensure_ascii=False),
                    json.dumps(stage.done_criteria, ensure_ascii=False),
                    stage.status.value,
                    stage.created_at,
                    stage.updated_at,
                ),
            )
        return stage

    def get_stage(self, stage_id: str) -> Stage | None:
        with self.db.transaction() as conn:
            row = conn.execute("SELECT * FROM stages WHERE id = ?", (stage_id,)).fetchone()
        return self._row_to_stage(row) if row else None

    def list_stages(self, project_id: str) -> list[Stage]:
        with self.db.transaction() as conn:
            rows = conn.execute(
                "SELECT * FROM stages WHERE project_id = ? ORDER BY created_at ASC, id ASC",
                (project_id,),
            ).fetchall()
        return [self._row_to_stage(r) for r in rows]

    # --- Context Items ---

    def create_context_item(self, item: ContextItem) -> ContextItem:
        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO context_items (
                    id, project_id, stage_id, item_type, title, payload_json, scope_json,
                    lifecycle_state, verification_state, mandatory, author, version,
                    supersedes_id, content_hash, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    item.id,
                    item.project_id,
                    item.stage_id,
                    item.item_type.value,
                    item.title,
                    json.dumps(item.payload, sort_keys=True, ensure_ascii=False),
                    json.dumps(item.scope, ensure_ascii=False),
                    item.lifecycle_state.value,
                    item.verification_state.value,
                    int(item.mandatory),
                    item.author,
                    item.version,
                    item.supersedes_id,
                    item.content_hash,
                    item.created_at,
                    item.updated_at,
                ),
            )
        return item

    def get_context_item(self, item_id: str) -> ContextItem | None:
        with self.db.transaction() as conn:
            row = conn.execute("SELECT * FROM context_items WHERE id = ?", (item_id,)).fetchone()
        return self._row_to_context_item(row) if row else None

    def find_context_items_by_title(self, project_id: str, title: str) -> list[ContextItem]:
        with self.db.transaction() as conn:
            rows = conn.execute(
                "SELECT * FROM context_items WHERE project_id = ? AND lower(title) = lower(?) ORDER BY id ASC",
                (project_id, title),
            ).fetchall()
        return [self._row_to_context_item(r) for r in rows]

    def list_context_items(self, project_id: str) -> list[ContextItem]:
        with self.db.transaction() as conn:
            rows = conn.execute(
                "SELECT * FROM context_items WHERE project_id = ? ORDER BY created_at ASC, id ASC",
                (project_id,),
            ).fetchall()
        return [self._row_to_context_item(r) for r in rows]

    def update_context_item_state(
        self,
        item_id: str,
        lifecycle_state: LifecycleState | None = None,
        verification_state: VerificationState | None = None,
        *,
        expected_lifecycle_state: LifecycleState | None = None,
    ) -> ContextItem | None:
        now = utc_now_iso()
        with self.db.transaction() as conn:
            row = conn.execute(
                "SELECT * FROM context_items WHERE id = ?", (item_id,)
            ).fetchone()
            if not row:
                return None
            current = self._row_to_context_item(row)
            new_lifecycle = lifecycle_state or current.lifecycle_state
            new_verif = verification_state or current.verification_state
            if expected_lifecycle_state is not None:
                cur = conn.execute(
                    """
                    UPDATE context_items
                    SET lifecycle_state = ?, verification_state = ?, updated_at = ?
                    WHERE id = ? AND lifecycle_state = ?
                    """,
                    (
                        new_lifecycle.value,
                        new_verif.value,
                        now,
                        item_id,
                        expected_lifecycle_state.value,
                    ),
                )
                if cur.rowcount != 1:
                    raise ConcurrentModificationError(
                        f"Conflito concorrente: estado do item '{item_id}' mudou antes da gravaÃ§Ã£o."
                    )
            else:
                conn.execute(
                    """
                    UPDATE context_items
                    SET lifecycle_state = ?, verification_state = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (new_lifecycle.value, new_verif.value, now, item_id),
                )
            updated_row = conn.execute(
                "SELECT * FROM context_items WHERE id = ?", (item_id,)
            ).fetchone()
        return self._row_to_context_item(updated_row) if updated_row else None

    # --- Decisions ---

    def create_decision(self, decision: Decision) -> Decision:
        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO decisions (
                    id, project_id, stage_id, statement, rationale, scope_json,
                    author, lifecycle_state, verification_state, mandatory,
                    approved_at, supersedes_id, package_id
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    decision.id,
                    decision.project_id,
                    decision.stage_id,
                    decision.statement,
                    decision.rationale,
                    json.dumps(decision.scope, ensure_ascii=False),
                    decision.author,
                    decision.lifecycle_state.value,
                    decision.verification_state.value,
                    int(decision.mandatory),
                    decision.approved_at,
                    decision.supersedes_id,
                    decision.package_id,
                ),
            )
        return decision

    def get_decision(self, decision_id: str) -> Decision | None:
        with self.db.transaction() as conn:
            row = conn.execute("SELECT * FROM decisions WHERE id = ?", (decision_id,)).fetchone()
        return self._row_to_decision(row) if row else None

    def list_decisions(self, project_id: str) -> list[Decision]:
        with self.db.transaction() as conn:
            rows = conn.execute(
                "SELECT * FROM decisions WHERE project_id = ? ORDER BY approved_at ASC, id ASC",
                (project_id,),
            ).fetchall()
        return [self._row_to_decision(r) for r in rows]

    def list_governed_decisions(self, project_id: str, *, limit: int) -> list[Decision]:
        """Consulta read-only de decisões elegíveis (approved) com sentinela limit + 1."""
        if limit < 1:
            raise ValueError("limit deve ser >= 1.")
        with self.db.transaction() as conn:
            rows = conn.execute(
                """
                SELECT * FROM decisions
                WHERE project_id = ? AND lifecycle_state = ?
                ORDER BY approved_at ASC, id ASC
                LIMIT ?
                """,
                (project_id, LifecycleState.APPROVED.value, limit + 1),
            ).fetchall()
        return [self._row_to_decision(r) for r in rows]

    def update_decision_state(self, decision_id: str, lifecycle_state: LifecycleState) -> Decision | None:
        with self.db.transaction() as conn:
            conn.execute(
                "UPDATE decisions SET lifecycle_state = ? WHERE id = ?",
                (lifecycle_state.value, decision_id),
            )
        return self.get_decision(decision_id)

    def revoke_decision(self, decision_id: str, rationale: str, revoked_at: str) -> Decision | None:
        """Revoga uma decisÃ£o preservando histÃ³rico, justificativa e snapshots antigos."""
        with self.db.transaction() as conn:
            conn.execute(
                """
                UPDATE decisions
                SET lifecycle_state = ?, revocation_rationale = ?, revoked_at = ?
                WHERE id = ?
                """,
                (LifecycleState.REVOKED.value, rationale, revoked_at, decision_id),
            )
        return self.get_decision(decision_id)

    # --- Evidence & Links ---

    def create_evidence(self, evidence: Evidence) -> Evidence:
        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO evidence (
                    id, project_id, source_type, locator, source_root, commit_sha,
                    content_hash, observed_at, verification_method, notes,
                    selector, excerpt_hash, revalidated_by, revalidated_at, previous_content_hash
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    evidence.id,
                    evidence.project_id,
                    evidence.source_type.value,
                    evidence.locator,
                    evidence.source_root,
                    evidence.commit_sha,
                    evidence.content_hash,
                    evidence.observed_at,
                    evidence.verification_method,
                    evidence.notes,
                    evidence.selector,
                    evidence.excerpt_hash,
                    evidence.revalidated_by,
                    evidence.revalidated_at,
                    evidence.previous_content_hash,
                ),
            )
        return evidence

    def list_evidence(self, project_id: str) -> list[Evidence]:
        with self.db.transaction() as conn:
            rows = conn.execute(
                "SELECT * FROM evidence WHERE project_id = ? ORDER BY observed_at ASC, id ASC",
                (project_id,),
            ).fetchall()
        return [self._row_to_evidence(r) for r in rows]

    def list_governed_evidence(self, project_id: str, *, limit: int) -> list[Evidence]:
        """Consulta read-only de evidências do projeto com sentinela limit + 1."""
        if limit < 1:
            raise ValueError("limit deve ser >= 1.")
        with self.db.transaction() as conn:
            rows = conn.execute(
                """
                SELECT * FROM evidence
                WHERE project_id = ?
                ORDER BY observed_at ASC, id ASC
                LIMIT ?
                """,
                (project_id, limit + 1),
            ).fetchall()
        return [self._row_to_evidence(r) for r in rows]

    def list_governed_decisions_for_envelope(
        self,
        project_id: str,
        *,
        decision_ids: list[str] | tuple[str, ...],
        package_id: str | None,
        limit: int,
    ) -> list[Decision]:
        """Consulta read-only de decisões elegíveis estritamente vinculadas ao envelope/pacote."""
        if limit < 1:
            raise ValueError("limit deve ser >= 1.")
        clean_ids = [d.strip() for d in decision_ids if isinstance(d, str) and d.strip()]
        clean_pkg = package_id.strip() if isinstance(package_id, str) and package_id.strip() else None
        if not clean_ids and clean_pkg is None:
            return []

        clauses: list[str] = []
        params: list[Any] = [project_id, LifecycleState.APPROVED.value]
        if clean_ids:
            placeholders = ",".join("?" for _ in clean_ids)
            clauses.append(f"id IN ({placeholders})")
            params.extend(clean_ids)
        if clean_pkg is not None:
            clauses.append("package_id = ?")
            params.append(clean_pkg)
            clauses.append(
                "id IN (SELECT entity_id FROM package_items WHERE package_id = ? AND entity_type = 'decision')"
            )
            params.append(clean_pkg)

        scope_sql = " OR ".join(clauses)
        params.append(limit + 1)
        with self.db.transaction() as conn:
            rows = conn.execute(
                f"""
                SELECT * FROM decisions
                WHERE project_id = ? AND lifecycle_state = ?
                  AND ({scope_sql})
                ORDER BY approved_at ASC, id ASC
                LIMIT ?
                """,
                params,
            ).fetchall()
        return [self._row_to_decision(r) for r in rows]

    def list_governed_evidence_for_package(
        self,
        project_id: str,
        *,
        package_id: str | None,
        limit: int,
    ) -> list[Evidence]:
        """Consulta read-only de evidências ligadas estritamente a context_items do pacote."""
        if limit < 1:
            raise ValueError("limit deve ser >= 1.")
        clean_pkg = package_id.strip() if isinstance(package_id, str) and package_id.strip() else None
        if clean_pkg is None:
            return []
        with self.db.transaction() as conn:
            rows = conn.execute(
                """
                SELECT DISTINCT e.*
                FROM evidence e
                JOIN context_item_evidence cie ON cie.evidence_id = e.id
                JOIN package_items pi ON pi.entity_id = cie.context_item_id
                WHERE e.project_id = ?
                  AND pi.package_id = ?
                  AND pi.entity_type = 'context_item'
                ORDER BY e.observed_at ASC, e.id ASC
                LIMIT ?
                """,
                (project_id, clean_pkg, limit + 1),
            ).fetchall()
        return [self._row_to_evidence(r) for r in rows]

    def find_evidence_by_locator(self, project_id: str, locator: str) -> list[Evidence]:
        with self.db.transaction() as conn:
            rows = conn.execute(
                "SELECT * FROM evidence WHERE project_id = ? AND locator = ? ORDER BY id ASC",
                (project_id, locator),
            ).fetchall()
        return [self._row_to_evidence(r) for r in rows]

    def link_evidence(self, link: ContextItemEvidence) -> ContextItemEvidence:
        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO context_item_evidence (
                    id, evidence_id, context_item_id, decision_id, relation_type, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    link.id,
                    link.evidence_id,
                    link.context_item_id,
                    link.decision_id,
                    link.relation_type.value,
                    link.created_at,
                ),
            )
        return link

    def list_evidence_links_for_evidence(self, evidence_id: str) -> list[ContextItemEvidence]:
        with self.db.transaction() as conn:
            rows = conn.execute(
                "SELECT * FROM context_item_evidence WHERE evidence_id = ? ORDER BY id ASC",
                (evidence_id,),
            ).fetchall()
        return [self._row_to_evidence_link(r) for r in rows]

    def list_evidence_for_context_item(self, context_item_id: str) -> list[Evidence]:
        with self.db.transaction() as conn:
            rows = conn.execute(
                """
                SELECT e.* FROM evidence e
                JOIN context_item_evidence cie ON cie.evidence_id = e.id
                WHERE cie.context_item_id = ?
                ORDER BY e.observed_at ASC, e.id ASC
                """,
                (context_item_id,),
            ).fetchall()
        return [self._row_to_evidence(r) for r in rows]

    def revalidate_item_evidence_atomic(
        self,
        *,
        item_id: str,
        evidence_updates: list[tuple[str, str | None, str | None, str | None]],
        actor: str,
        expected_item_state: LifecycleState | None = None,
        expected_evidence_hashes: dict[str, tuple[str | None, str | None]] | None = None,
    ) -> ContextItem | None:
        """Atualiza hashes/auditoria das evidÃªncias e restaura SOMENTE o item alvo em transaÃ§Ã£o Ãºnica (com guarda otimista)."""
        now = utc_now_iso()
        with self.db.transaction() as conn:
            for ev_id, new_content_hash, new_excerpt_hash, prev_content_hash in evidence_updates:
                if expected_evidence_hashes is not None and ev_id in expected_evidence_hashes:
                    exp_content_hash, exp_excerpt_hash = expected_evidence_hashes[ev_id]
                    cur_ev = conn.execute(
                        """
                        UPDATE evidence
                        SET content_hash = ?, excerpt_hash = COALESCE(?, excerpt_hash),
                            revalidated_by = ?, revalidated_at = ?, previous_content_hash = ?
                        WHERE id = ? AND content_hash IS ? AND excerpt_hash IS ?
                        """,
                        (
                            new_content_hash,
                            new_excerpt_hash,
                            actor,
                            now,
                            prev_content_hash,
                            ev_id,
                            exp_content_hash,
                            exp_excerpt_hash,
                        ),
                    )
                else:
                    cur_ev = conn.execute(
                        """
                        UPDATE evidence
                        SET content_hash = ?, excerpt_hash = COALESCE(?, excerpt_hash),
                            revalidated_by = ?, revalidated_at = ?, previous_content_hash = ?
                        WHERE id = ?
                        """,
                        (
                            new_content_hash,
                            new_excerpt_hash,
                            actor,
                            now,
                            prev_content_hash,
                            ev_id,
                        ),
                    )
                if cur_ev.rowcount != 1:
                    raise ConcurrentModificationError(
                        f"Conflito concorrente: evidÃªncia '{ev_id}' foi alterada antes da gravaÃ§Ã£o."
                    )

            if expected_item_state is not None:
                cur_item = conn.execute(
                    """
                    UPDATE context_items
                    SET lifecycle_state = ?, updated_at = ?
                    WHERE id = ? AND lifecycle_state = ?
                    """,
                    (LifecycleState.APPROVED.value, now, item_id, expected_item_state.value),
                )
            else:
                cur_item = conn.execute(
                    """
                    UPDATE context_items
                    SET lifecycle_state = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (LifecycleState.APPROVED.value, now, item_id),
                )
            if cur_item.rowcount != 1:
                raise ConcurrentModificationError(
                    f"Conflito concorrente: estado do item '{item_id}' mudou antes da gravaÃ§Ã£o."
                )

            row = conn.execute(
                "SELECT * FROM context_items WHERE id = ?", (item_id,)
            ).fetchone()
        return self._row_to_context_item(row) if row else None

    def retire_context_item_atomic(
        self,
        *,
        retired_item_id: str,
        successor_item: ContextItem,
    ) -> ContextItem:
        """Aposenta um item marcando-o como superseded e criando um sucessor explicativo em transaÃ§Ã£o Ãºnica."""
        now = utc_now_iso()
        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO context_items (
                    id, project_id, stage_id, item_type, title, payload_json, scope_json,
                    lifecycle_state, verification_state, mandatory, author, version,
                    supersedes_id, content_hash, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    successor_item.id,
                    successor_item.project_id,
                    successor_item.stage_id,
                    successor_item.item_type.value,
                    successor_item.title,
                    json.dumps(successor_item.payload, sort_keys=True, ensure_ascii=False),
                    json.dumps(successor_item.scope, ensure_ascii=False),
                    successor_item.lifecycle_state.value,
                    successor_item.verification_state.value,
                    int(successor_item.mandatory),
                    successor_item.author,
                    successor_item.version,
                    successor_item.supersedes_id,
                    successor_item.content_hash,
                    successor_item.created_at,
                    successor_item.updated_at,
                ),
            )
            conn.execute(
                """
                UPDATE context_items
                SET lifecycle_state = ?, updated_at = ?
                WHERE id = ?
                """,
                (LifecycleState.SUPERSEDED.value, now, retired_item_id),
            )
        return successor_item

    # --- Relations ---

    def create_relation(self, relation: ContextRelation) -> ContextRelation:
        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO context_relations (
                    id, project_id, from_entity_type, from_entity_id,
                    to_entity_type, to_entity_id, relation_type, created_by, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    relation.id,
                    relation.project_id,
                    relation.from_entity_type,
                    relation.from_entity_id,
                    relation.to_entity_type,
                    relation.to_entity_id,
                    relation.relation_type.value,
                    relation.created_by,
                    relation.created_at,
                ),
            )
        return relation

    def list_relations(self, project_id: str) -> list[ContextRelation]:
        with self.db.transaction() as conn:
            rows = conn.execute(
                "SELECT * FROM context_relations WHERE project_id = ? ORDER BY created_at ASC, id ASC",
                (project_id,),
            ).fetchall()
        return [self._row_to_relation(r) for r in rows]

    # --- Skills & Project Skills ---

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

    # --- Packages & Package Items ---

    def next_package_version(self, stage_id: str) -> int:
        with self.db.transaction() as conn:
            row = conn.execute(
                "SELECT COALESCE(MAX(version), 0) AS max_ver FROM packages WHERE stage_id = ?",
                (stage_id,),
            ).fetchone()
        return int(row["max_ver"]) + 1 if row else 1

    def save_package(self, package: Package, items: list[PackageItem]) -> Package:
        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO packages (
                    id, stage_id, version, route, schema_version, compiler_version,
                    budget_limit, fixed_tokens, required_tokens, estimated_tokens,
                    estimator, precision, status, snapshot_json, markdown_render,
                    content_hash, approved_by, approved_at, approval_rationale,
                    overrides_json, declared_actor, authenticated_principal,
                    auth_mechanism, human_confirmation_evidence, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    package.id,
                    package.stage_id,
                    package.version,
                    package.route.value,
                    package.schema_version,
                    package.compiler_version,
                    package.budget_limit,
                    package.fixed_tokens,
                    package.required_tokens,
                    package.estimated_tokens,
                    package.estimator,
                    package.precision.value,
                    package.status.value,
                    json.dumps(package.snapshot, sort_keys=True, ensure_ascii=False),
                    package.markdown_render,
                    package.content_hash,
                    package.approved_by,
                    package.approved_at,
                    package.approval_rationale,
                    json.dumps(package.overrides, ensure_ascii=False),
                    package.declared_actor,
                    package.authenticated_principal,
                    package.auth_mechanism,
                    package.human_confirmation_evidence,
                    package.created_at,
                ),
            )
            for item in items:
                conn.execute(
                    """
                    INSERT INTO package_items (
                        id, package_id, entity_type, entity_id, decision,
                        included_level, reason_code, reason_text, estimated_tokens
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        item.id,
                        package.id,
                        item.entity_type,
                        item.entity_id,
                        item.decision.value,
                        item.included_level.value if item.included_level else None,
                        item.reason_code.value,
                        item.reason_text,
                        item.estimated_tokens,
                    ),
                )
        return package

    def get_approval_idempotency(self, idempotency_key: str) -> tuple[str, str] | None:
        """Retorna (request_fingerprint, package_id) se a chave de idempotÃªncia jÃ¡ existir."""
        with self.db.transaction() as conn:
            row = conn.execute(
                "SELECT request_fingerprint, package_id FROM approval_idempotency WHERE idempotency_key = ?",
                (idempotency_key,),
            ).fetchone()
        if not row:
            return None
        return str(row["request_fingerprint"]), str(row["package_id"])

    def save_approved_package_with_decision(
        self,
        package: Package,
        items: list[PackageItem],
        decision: Decision,
        *,
        idempotency_key: str | None = None,
        request_fingerprint: str | None = None,
    ) -> tuple[Package, Decision]:
        """Persiste pacote, itens selecionados, mini-ADR e chave de idempotÃªncia atomicamente."""
        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO packages (
                    id, stage_id, version, route, schema_version, compiler_version,
                    budget_limit, fixed_tokens, required_tokens, estimated_tokens,
                    estimator, precision, status, snapshot_json, markdown_render,
                    content_hash, approved_by, approved_at, approval_rationale,
                    overrides_json, declared_actor, authenticated_principal,
                    auth_mechanism, human_confirmation_evidence, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    package.id,
                    package.stage_id,
                    package.version,
                    package.route.value,
                    package.schema_version,
                    package.compiler_version,
                    package.budget_limit,
                    package.fixed_tokens,
                    package.required_tokens,
                    package.estimated_tokens,
                    package.estimator,
                    package.precision.value,
                    package.status.value,
                    json.dumps(package.snapshot, sort_keys=True, ensure_ascii=False),
                    package.markdown_render,
                    package.content_hash,
                    package.approved_by,
                    package.approved_at,
                    package.approval_rationale,
                    json.dumps(package.overrides, ensure_ascii=False),
                    package.declared_actor,
                    package.authenticated_principal,
                    package.auth_mechanism,
                    package.human_confirmation_evidence,
                    package.created_at,
                ),
            )
            for item in items:
                conn.execute(
                    """
                    INSERT INTO package_items (
                        id, package_id, entity_type, entity_id, decision,
                        included_level, reason_code, reason_text, estimated_tokens
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        item.id,
                        package.id,
                        item.entity_type,
                        item.entity_id,
                        item.decision.value,
                        item.included_level.value if item.included_level else None,
                        item.reason_code.value,
                        item.reason_text,
                        item.estimated_tokens,
                    ),
                )
            conn.execute(
                """
                INSERT INTO decisions (
                    id, project_id, stage_id, statement, rationale, scope_json,
                    author, lifecycle_state, verification_state, mandatory,
                    approved_at, supersedes_id, package_id
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    decision.id,
                    decision.project_id,
                    decision.stage_id,
                    decision.statement,
                    decision.rationale,
                    json.dumps(decision.scope, ensure_ascii=False),
                    decision.author,
                    decision.lifecycle_state.value,
                    decision.verification_state.value,
                    int(decision.mandatory),
                    decision.approved_at,
                    decision.supersedes_id,
                    decision.package_id,
                ),
            )
            if idempotency_key and request_fingerprint:
                conn.execute(
                    """
                    INSERT INTO approval_idempotency (
                        idempotency_key, request_fingerprint, package_id, created_at
                    )
                    VALUES (?, ?, ?, ?)
                    """,
                    (idempotency_key, request_fingerprint, package.id, utc_now_iso()),
                )
        return package, decision

    def get_package(self, package_id: str) -> Package | None:
        with self.db.transaction() as conn:
            row = conn.execute("SELECT * FROM packages WHERE id = ?", (package_id,)).fetchone()
        return self._row_to_package(row) if row else None

    def get_package_for_project(self, project_id: str, package_id: str) -> Package | None:
        """Busca pacote restrito ao project_id via JOIN com stages (isolamento SQL)."""
        with self.db.transaction() as conn:
            row = conn.execute(
                """
                SELECT p.* FROM packages p
                INNER JOIN stages s ON p.stage_id = s.id
                WHERE p.id = ? AND s.project_id = ?
                """,
                (package_id, project_id),
            ).fetchone()
        return self._row_to_package(row) if row else None

    def list_packages_for_stage(self, stage_id: str) -> list[Package]:
        with self.db.transaction() as conn:
            rows = conn.execute(
                "SELECT * FROM packages WHERE stage_id = ? ORDER BY version ASC",
                (stage_id,),
            ).fetchall()
        return [self._row_to_package(r) for r in rows]

    def list_package_items(self, package_id: str) -> list[PackageItem]:
        with self.db.transaction() as conn:
            rows = conn.execute(
                "SELECT * FROM package_items WHERE package_id = ? ORDER BY id ASC",
                (package_id,),
            ).fetchall()
        return [self._row_to_package_item(r) for r in rows]

    # --- Outcomes ---

    def create_outcome(self, outcome: Outcome) -> Outcome:
        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO outcomes (
                    id, package_id, harness, result, tests_summary, actual_tokens,
                    measurement_source, prep_time_minutes, task_label, alternative_route_note,
                    context_sufficiency, missing_context_categories,
                    missing_context, unnecessary_context, rework_notes, recorded_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    outcome.id,
                    outcome.package_id,
                    outcome.harness,
                    outcome.result.value,
                    outcome.tests_summary,
                    outcome.actual_tokens,
                    outcome.measurement_source,
                    outcome.prep_time_minutes,
                    outcome.task_label,
                    outcome.alternative_route_note,
                    outcome.context_sufficiency.value,
                    json.dumps(outcome.missing_context_categories, ensure_ascii=False),
                    outcome.missing_context,
                    outcome.unnecessary_context,
                    outcome.rework_notes,
                    outcome.recorded_at,
                ),
            )
        return outcome

    def list_outcomes(self, package_id: str) -> list[Outcome]:
        with self.db.transaction() as conn:
            rows = conn.execute(
                "SELECT * FROM outcomes WHERE package_id = ? ORDER BY recorded_at ASC",
                (package_id,),
            ).fetchall()
        return [self._row_to_outcome(r) for r in rows]

    # --- Row Mappers ---

    @staticmethod
    def _row_to_project(row: sqlite3.Row) -> Project:
        return Project(
            id=row["id"],
            name=row["name"],
            north_star=row["north_star"],
            description=row["description"],
            source_root=row["source_root"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    @staticmethod
    def _row_to_stage(row: sqlite3.Row) -> Stage:
        return Stage(
            id=row["id"],
            project_id=row["project_id"],
            parent_stage_id=row["parent_stage_id"],
            title=row["title"],
            objective=row["objective"],
            scope=json.loads(row["scope_json"]),
            done_criteria=json.loads(row["done_criteria_json"]),
            status=StageStatus(row["status"]),
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    @staticmethod
    def _row_to_context_item(row: sqlite3.Row) -> ContextItem:
        return ContextItem(
            id=row["id"],
            project_id=row["project_id"],
            stage_id=row["stage_id"],
            item_type=ContextItemType(row["item_type"]),
            title=row["title"],
            payload=json.loads(row["payload_json"]),
            scope=json.loads(row["scope_json"]),
            lifecycle_state=LifecycleState(row["lifecycle_state"]),
            verification_state=VerificationState(row["verification_state"]),
            mandatory=bool(row["mandatory"]),
            author=row["author"],
            version=row["version"],
            supersedes_id=row["supersedes_id"],
            content_hash=row["content_hash"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    @staticmethod
    def _row_to_decision(row: sqlite3.Row) -> Decision:
        return Decision(
            id=row["id"],
            project_id=row["project_id"],
            stage_id=row["stage_id"],
            statement=row["statement"],
            rationale=row["rationale"],
            scope=json.loads(row["scope_json"]),
            author=row["author"],
            lifecycle_state=LifecycleState(row["lifecycle_state"]),
            verification_state=VerificationState(row["verification_state"]),
            mandatory=bool(row["mandatory"]),
            approved_at=row["approved_at"],
            supersedes_id=row["supersedes_id"],
            package_id=row["package_id"],
            revocation_rationale=row["revocation_rationale"],
            revoked_at=row["revoked_at"],
        )

    @staticmethod
    def _row_to_evidence(row: sqlite3.Row) -> Evidence:
        keys = set(row.keys())
        return Evidence(
            id=row["id"],
            project_id=row["project_id"],
            source_type=EvidenceSourceType(row["source_type"]),
            locator=row["locator"],
            source_root=row["source_root"],
            commit_sha=row["commit_sha"],
            content_hash=row["content_hash"],
            observed_at=row["observed_at"],
            verification_method=row["verification_method"],
            notes=row["notes"],
            selector=row["selector"] if "selector" in keys else None,
            excerpt_hash=row["excerpt_hash"] if "excerpt_hash" in keys else None,
            revalidated_by=row["revalidated_by"] if "revalidated_by" in keys else None,
            revalidated_at=row["revalidated_at"] if "revalidated_at" in keys else None,
            previous_content_hash=(
                row["previous_content_hash"] if "previous_content_hash" in keys else None
            ),
        )

    @staticmethod
    def _row_to_evidence_link(row: sqlite3.Row) -> ContextItemEvidence:
        return ContextItemEvidence(
            id=row["id"],
            evidence_id=row["evidence_id"],
            context_item_id=row["context_item_id"],
            decision_id=row["decision_id"],
            relation_type=EvidenceRelationType(row["relation_type"]),
            created_at=row["created_at"],
        )

    @staticmethod
    def _row_to_relation(row: sqlite3.Row) -> ContextRelation:
        from_type: Literal["context_item", "decision"] = row["from_entity_type"]
        to_type: Literal["context_item", "decision"] = row["to_entity_type"]
        return ContextRelation(
            id=row["id"],
            project_id=row["project_id"],
            from_entity_type=from_type,
            from_entity_id=row["from_entity_id"],
            to_entity_type=to_type,
            to_entity_id=row["to_entity_id"],
            relation_type=ContextRelationType(row["relation_type"]),
            created_by=row["created_by"],
            created_at=row["created_at"],
        )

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

    @staticmethod
    def _row_to_package(row: sqlite3.Row) -> Package:
        return Package(
            id=row["id"],
            stage_id=row["stage_id"],
            version=row["version"],
            route=RouteType(row["route"]),
            schema_version=row["schema_version"],
            compiler_version=row["compiler_version"],
            budget_limit=row["budget_limit"],
            fixed_tokens=row["fixed_tokens"],
            required_tokens=row["required_tokens"],
            estimated_tokens=row["estimated_tokens"],
            estimator=row["estimator"],
            precision=PrecisionType(row["precision"]),
            status=PackageStatus(row["status"]),
            snapshot=json.loads(row["snapshot_json"]),
            markdown_render=row["markdown_render"],
            content_hash=row["content_hash"],
            approved_by=row["approved_by"],
            approved_at=row["approved_at"],
            approval_rationale=row["approval_rationale"],
            overrides=json.loads(row["overrides_json"]),
            declared_actor=row["declared_actor"],
            authenticated_principal=row["authenticated_principal"],
            auth_mechanism=row["auth_mechanism"],
            human_confirmation_evidence=row["human_confirmation_evidence"],
            created_at=row["created_at"],
        )

    @staticmethod
    def _row_to_package_item(row: sqlite3.Row) -> PackageItem:
        entity_type: Literal["context_item", "decision", "skill"] = row["entity_type"]
        return PackageItem(
            id=row["id"],
            package_id=row["package_id"],
            entity_type=entity_type,
            entity_id=row["entity_id"],
            decision=SelectionDecision(row["decision"]),
            included_level=IncludedLevel(row["included_level"]) if row["included_level"] else None,
            reason_code=ReasonCode(row["reason_code"]),
            reason_text=row["reason_text"],
            estimated_tokens=row["estimated_tokens"],
        )

    @staticmethod
    def _row_to_outcome(row: sqlite3.Row) -> Outcome:
        return Outcome(
            id=row["id"],
            package_id=row["package_id"],
            harness=row["harness"],
            result=OutcomeResult(row["result"]),
            tests_summary=row["tests_summary"],
            actual_tokens=row["actual_tokens"],
            measurement_source=row["measurement_source"],
            prep_time_minutes=row["prep_time_minutes"],
            task_label=row["task_label"],
            alternative_route_note=row["alternative_route_note"],
            context_sufficiency=ContextSufficiency(row["context_sufficiency"]),
            missing_context_categories=json.loads(row["missing_context_categories"]),
            missing_context=row["missing_context"],
            unnecessary_context=row["unnecessary_context"],
            rework_notes=row["rework_notes"],
            recorded_at=row["recorded_at"],
        )

    # --- Discovered Candidates (InventÃ¡rio Estrutural â€” ADR-013/014) ---

    def upsert_discovered_candidate(self, candidate: DiscoveredCandidate) -> DiscoveredCandidate:
        """Persiste candidato sem duplicar; dismissed/promoted sÃ³ reaparecem se excerpt_hash mudar."""
        now = utc_now_iso()
        with self.db.transaction() as conn:
            existing = conn.execute(
                """
                SELECT * FROM discovered_candidates
                WHERE project_id = ? AND relative_path = ? AND title = ?
                """,
                (candidate.project_id, candidate.relative_path, candidate.title),
            ).fetchone()

            if existing is None:
                conn.execute(
                    """
                    INSERT INTO discovered_candidates (
                        id, project_id, source_root, relative_path, source_hash,
                        excerpt, excerpt_hash, candidate_type, title, payload_json,
                        scope_json, status, was_edited, payload_edited,
                        review_duration_seconds, promoted_item_id, evidence_id,
                        discovered_at, updated_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        candidate.id,
                        candidate.project_id,
                        candidate.source_root,
                        candidate.relative_path,
                        candidate.source_hash,
                        candidate.excerpt,
                        candidate.excerpt_hash,
                        candidate.candidate_type.value,
                        candidate.title,
                        json.dumps(candidate.payload, ensure_ascii=False, sort_keys=True),
                        json.dumps(candidate.scope, ensure_ascii=False),
                        candidate.status.value,
                        int(candidate.was_edited),
                        int(candidate.payload_edited),
                        candidate.review_duration_seconds,
                        candidate.promoted_item_id,
                        candidate.evidence_id,
                        candidate.discovered_at,
                        now,
                    ),
                )
                return candidate

            if existing["excerpt_hash"] == candidate.excerpt_hash:
                # Trecho idÃªntico: preserva status atual (inclusive dismissed/promoted) sem duplicar
                if existing["source_hash"] != candidate.source_hash:
                    conn.execute(
                        "UPDATE discovered_candidates SET source_hash = ?, updated_at = ? WHERE id = ?",
                        (candidate.source_hash, now, existing["id"]),
                    )
                row = conn.execute(
                    "SELECT * FROM discovered_candidates WHERE id = ?", (existing["id"],)
                ).fetchone()
                return self._row_to_discovered_candidate(row)

            # Trecho mudou: atualiza dados e reabre como suggested
            conn.execute(
                """
                UPDATE discovered_candidates
                SET source_root = ?, source_hash = ?, excerpt = ?, excerpt_hash = ?,
                    payload_json = ?, scope_json = ?, status = 'suggested', updated_at = ?
                WHERE id = ?
                """,
                (
                    candidate.source_root,
                    candidate.source_hash,
                    candidate.excerpt,
                    candidate.excerpt_hash,
                    json.dumps(candidate.payload, ensure_ascii=False, sort_keys=True),
                    json.dumps(candidate.scope, ensure_ascii=False),
                    now,
                    existing["id"],
                ),
            )
            row = conn.execute(
                "SELECT * FROM discovered_candidates WHERE id = ?", (existing["id"],)
            ).fetchone()
            return self._row_to_discovered_candidate(row)

    def get_discovered_candidate(self, candidate_id: str) -> DiscoveredCandidate | None:
        with self.db.transaction() as conn:
            row = conn.execute(
                "SELECT * FROM discovered_candidates WHERE id = ?", (candidate_id,)
            ).fetchone()
        return self._row_to_discovered_candidate(row) if row else None

    def list_discovered_candidates(
        self, project_id: str, *, status: CandidateStatus | None = None
    ) -> list[DiscoveredCandidate]:
        with self.db.transaction() as conn:
            if status is not None:
                rows = conn.execute(
                    """
                    SELECT * FROM discovered_candidates
                    WHERE project_id = ? AND status = ?
                    ORDER BY discovered_at ASC, id ASC
                    """,
                    (project_id, status.value),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT * FROM discovered_candidates
                    WHERE project_id = ?
                    ORDER BY discovered_at ASC, id ASC
                    """,
                    (project_id,),
                ).fetchall()
        return [self._row_to_discovered_candidate(r) for r in rows]

    def update_discovered_candidate(
        self,
        candidate_id: str,
        *,
        status: CandidateStatus,
        was_edited: bool | None = None,
        payload_edited: bool | None = None,
        review_duration_seconds: float | None = None,
        promoted_item_id: str | None = None,
        evidence_id: str | None = None,
    ) -> DiscoveredCandidate | None:
        now = utc_now_iso()
        with self.db.transaction() as conn:
            existing = conn.execute(
                "SELECT * FROM discovered_candidates WHERE id = ?", (candidate_id,)
            ).fetchone()
            if existing is None:
                return None
            new_edited = int(was_edited) if was_edited is not None else existing["was_edited"]
            new_payload_edited = (
                int(payload_edited) if payload_edited is not None else existing["payload_edited"]
            )
            new_duration = (
                review_duration_seconds
                if review_duration_seconds is not None
                else existing["review_duration_seconds"]
            )
            new_item_id = (
                promoted_item_id if promoted_item_id is not None else existing["promoted_item_id"]
            )
            new_ev_id = evidence_id if evidence_id is not None else existing["evidence_id"]
            conn.execute(
                """
                UPDATE discovered_candidates
                SET status = ?, was_edited = ?, payload_edited = ?, review_duration_seconds = ?,
                    promoted_item_id = ?, evidence_id = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    status.value,
                    new_edited,
                    new_payload_edited,
                    new_duration,
                    new_item_id,
                    new_ev_id,
                    now,
                    candidate_id,
                ),
            )
            row = conn.execute(
                "SELECT * FROM discovered_candidates WHERE id = ?", (candidate_id,)
            ).fetchone()
        return self._row_to_discovered_candidate(row) if row else None

    def promote_candidate_atomic(
        self,
        *,
        candidate_id: str,
        item: ContextItem,
        evidence: Evidence,
        link: ContextItemEvidence,
        previous_item_id: str | None,
        was_edited: bool,
        payload_edited: bool,
        review_duration_seconds: float | None,
    ) -> tuple[ContextItem, Evidence]:
        """Persiste item, supersessÃ£o, evidÃªncia, vÃ­nculo e status do candidato em uma Ãºnica transaÃ§Ã£o."""
        now = utc_now_iso()
        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO context_items (
                    id, project_id, stage_id, item_type, title, payload_json, scope_json,
                    lifecycle_state, verification_state, mandatory, author, version,
                    supersedes_id, content_hash, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    item.id,
                    item.project_id,
                    item.stage_id,
                    item.item_type.value,
                    item.title,
                    json.dumps(item.payload, sort_keys=True, ensure_ascii=False),
                    json.dumps(item.scope, ensure_ascii=False),
                    item.lifecycle_state.value,
                    item.verification_state.value,
                    int(item.mandatory),
                    item.author,
                    item.version,
                    item.supersedes_id,
                    item.content_hash,
                    item.created_at,
                    item.updated_at,
                ),
            )
            if previous_item_id:
                conn.execute(
                    """
                    UPDATE context_items
                    SET lifecycle_state = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (LifecycleState.SUPERSEDED.value, now, previous_item_id),
                )
            conn.execute(
                """
                INSERT INTO evidence (
                    id, project_id, source_type, locator, source_root, commit_sha,
                    content_hash, observed_at, verification_method, notes,
                    selector, excerpt_hash, revalidated_by, revalidated_at, previous_content_hash
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    evidence.id,
                    evidence.project_id,
                    evidence.source_type.value,
                    evidence.locator,
                    evidence.source_root,
                    evidence.commit_sha,
                    evidence.content_hash,
                    evidence.observed_at,
                    evidence.verification_method,
                    evidence.notes,
                    evidence.selector,
                    evidence.excerpt_hash,
                    evidence.revalidated_by,
                    evidence.revalidated_at,
                    evidence.previous_content_hash,
                ),
            )
            conn.execute(
                """
                INSERT INTO context_item_evidence (
                    id, evidence_id, context_item_id, decision_id, relation_type, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    link.id,
                    link.evidence_id,
                    link.context_item_id,
                    link.decision_id,
                    link.relation_type.value,
                    link.created_at,
                ),
            )
            updated = conn.execute(
                """
                UPDATE discovered_candidates
                SET status = ?, was_edited = ?, payload_edited = ?, review_duration_seconds = ?,
                    promoted_item_id = ?, evidence_id = ?, updated_at = ?
                WHERE id = ? AND status = ?
                """,
                (
                    CandidateStatus.PROMOTED.value,
                    int(was_edited),
                    int(payload_edited),
                    review_duration_seconds,
                    item.id,
                    evidence.id,
                    now,
                    candidate_id,
                    CandidateStatus.SUGGESTED.value,
                ),
            )
            if updated.rowcount != 1:
                raise sqlite3.IntegrityError(
                    f"Candidato '{candidate_id}' nÃ£o estÃ¡ mais em estado 'suggested'."
                )
        return item, evidence

    @staticmethod
    def _row_to_discovered_candidate(row: sqlite3.Row) -> DiscoveredCandidate:
        return DiscoveredCandidate(
            id=row["id"],
            project_id=row["project_id"],
            source_root=row["source_root"],
            relative_path=row["relative_path"],
            source_hash=row["source_hash"],
            excerpt=row["excerpt"],
            excerpt_hash=row["excerpt_hash"],
            candidate_type=ContextItemType(row["candidate_type"]),
            title=row["title"],
            payload=json.loads(row["payload_json"]),
            scope=json.loads(row["scope_json"]),
            status=CandidateStatus(row["status"]),
            was_edited=bool(row["was_edited"]),
            payload_edited=bool(row["payload_edited"]),
            review_duration_seconds=row["review_duration_seconds"],
            promoted_item_id=row["promoted_item_id"],
            evidence_id=row["evidence_id"],
            discovered_at=row["discovered_at"],
            updated_at=row["updated_at"],
        )

    # --- AutorizaÃ§Ã£o granular append-only de recursos N3 (ADR-018) ---------------------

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

    # --- MissionEnvelopes (Entrega 2A) ---

    @staticmethod
    def _serialize_envelope_contract(envelope: MissionEnvelope) -> str:
        return json.dumps(envelope.contract_payload(), sort_keys=True, ensure_ascii=False)

    @staticmethod
    def _row_to_mission_envelope(row: sqlite3.Row) -> MissionEnvelope:
        contract = json.loads(row["contract_json"])
        return MissionEnvelope.model_validate(
            {
                **contract,
                "status": MissionEnvelopeStatus(row["status"]),
                "envelope_hash": row["envelope_hash"],
                "authorized_by": row["authorized_by"],
                "authorized_at": row["authorized_at"],
                "authorization_ref": row["authorization_ref"],
                "created_at": row["created_at"],
                "updated_at": row["updated_at"],
            }
        )

    @staticmethod
    def _row_to_mission_envelope_transition(row: sqlite3.Row) -> MissionEnvelopeTransition:
        return MissionEnvelopeTransition(
            seq=row["seq"],
            id=row["id"],
            envelope_id=row["envelope_id"],
            from_status=(
                MissionEnvelopeStatus(row["from_status"])
                if row["from_status"] is not None
                else None
            ),
            to_status=MissionEnvelopeStatus(row["to_status"]),
            actor=row["actor"],
            decision_ref=row["decision_ref"],
            reason=row["reason"],
            recorded_at=row["recorded_at"],
            declared_actor=row["declared_actor"],
            authenticated_principal=row["authenticated_principal"],
            auth_mechanism=row["auth_mechanism"],
            human_confirmation_evidence=row["human_confirmation_evidence"],
        )

    def create_mission_envelope(
        self,
        envelope: MissionEnvelope,
        initial_transition: MissionEnvelopeTransition,
    ) -> MissionEnvelope:
        contract_json = self._serialize_envelope_contract(envelope)
        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO mission_envelopes (
                    id, mission_id, envelope_version, supersedes_envelope_id,
                    goal_id, project_id, base_ref, objective, contract_json,
                    status, envelope_hash, authorized_by, authorized_at,
                    authorization_ref, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    envelope.id,
                    envelope.mission_id,
                    envelope.envelope_version,
                    envelope.supersedes_envelope_id,
                    envelope.goal_id,
                    envelope.project_id,
                    envelope.base_ref,
                    envelope.objective,
                    contract_json,
                    envelope.status.value,
                    envelope.envelope_hash,
                    envelope.authorized_by,
                    envelope.authorized_at,
                    envelope.authorization_ref,
                    envelope.created_at,
                    envelope.updated_at,
                ),
            )
            conn.execute(
                """
                INSERT INTO mission_envelope_transitions (
                    id, envelope_id, from_status, to_status, actor,
                    decision_ref, reason, recorded_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    initial_transition.id,
                    initial_transition.envelope_id,
                    initial_transition.from_status.value
                    if initial_transition.from_status is not None
                    else None,
                    initial_transition.to_status.value,
                    initial_transition.actor,
                    initial_transition.decision_ref,
                    initial_transition.reason,
                    initial_transition.recorded_at,
                ),
            )
        return envelope

    def get_mission_envelope(self, envelope_id: str) -> MissionEnvelope | None:
        with self.db.transaction() as conn:
            row = conn.execute(
                "SELECT * FROM mission_envelopes WHERE id = ?",
                (envelope_id,),
            ).fetchone()
            return self._row_to_mission_envelope(row) if row else None

    def get_mission_envelope_by_version(
        self, mission_id: str, envelope_version: int
    ) -> MissionEnvelope | None:
        with self.db.transaction() as conn:
            row = conn.execute(
                "SELECT * FROM mission_envelopes WHERE mission_id = ? AND envelope_version = ?",
                (mission_id, envelope_version),
            ).fetchone()
            return self._row_to_mission_envelope(row) if row else None

    def list_mission_envelopes(
        self,
        project_id: str,
        *,
        mission_id: str | None = None,
    ) -> list[MissionEnvelope]:
        with self.db.transaction() as conn:
            if mission_id is not None:
                rows = conn.execute(
                    """
                    SELECT * FROM mission_envelopes
                    WHERE project_id = ? AND mission_id = ?
                    ORDER BY envelope_version ASC
                    """,
                    (project_id, mission_id),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT * FROM mission_envelopes
                    WHERE project_id = ?
                    ORDER BY created_at ASC, envelope_version ASC
                    """,
                    (project_id,),
                ).fetchall()
            return [self._row_to_mission_envelope(row) for row in rows]

    def list_mission_envelope_transitions(
        self, envelope_id: str
    ) -> list[MissionEnvelopeTransition]:
        with self.db.transaction() as conn:
            rows = conn.execute(
                """
                SELECT * FROM mission_envelope_transitions
                WHERE envelope_id = ?
                ORDER BY seq ASC
                """,
                (envelope_id,),
            ).fetchall()
            return [self._row_to_mission_envelope_transition(row) for row in rows]

    def update_draft_mission_envelope(self, envelope: MissionEnvelope) -> MissionEnvelope:
        contract_json = self._serialize_envelope_contract(envelope)
        with self.db.transaction() as conn:
            cur = conn.execute(
                """
                UPDATE mission_envelopes
                SET base_ref = ?, objective = ?, contract_json = ?,
                    envelope_hash = ?, updated_at = ?
                WHERE id = ? AND status = ?
                """,
                (
                    envelope.base_ref,
                    envelope.objective,
                    contract_json,
                    envelope.envelope_hash,
                    envelope.updated_at,
                    envelope.id,
                    MissionEnvelopeStatus.DRAFT.value,
                ),
            )
            if cur.rowcount == 0:
                raise ConcurrentModificationError(
                    f"MissionEnvelope {envelope.id} nÃ£o estÃ¡ em DRAFT ou foi alterado concorrentemente."
                )
        return envelope

    def transition_mission_envelope(
        self,
        envelope_id: str,
        *,
        expected_from_status: MissionEnvelopeStatus,
        new_status: MissionEnvelopeStatus,
        transition: MissionEnvelopeTransition,
        expected_envelope_hash: str | None = None,
        envelope_hash: str | None = None,
        authorized_by: str | None = None,
        authorized_at: str | None = None,
        authorization_ref: str | None = None,
        updated_at: str | None = None,
    ) -> MissionEnvelope:
        if expected_from_status != MissionEnvelopeStatus.DRAFT and not (
            expected_envelope_hash or ""
        ).strip():
            raise ValueError(
                "expected_envelope_hash é obrigatório ao transitar envelope fora de DRAFT."
            )
        now = updated_at or utc_now_iso()
        with self.db.transaction() as conn:
            if expected_from_status == MissionEnvelopeStatus.DRAFT and not (
                expected_envelope_hash or ""
            ).strip():
                cur = conn.execute(
                    """
                    UPDATE mission_envelopes
                    SET status = ?,
                        envelope_hash = COALESCE(?, envelope_hash),
                        authorized_by = COALESCE(?, authorized_by),
                        authorized_at = COALESCE(?, authorized_at),
                        authorization_ref = COALESCE(?, authorization_ref),
                        updated_at = ?
                    WHERE id = ? AND status = ?
                    """,
                    (
                        new_status.value,
                        envelope_hash,
                        authorized_by,
                        authorized_at,
                        authorization_ref,
                        now,
                        envelope_id,
                        expected_from_status.value,
                    ),
                )
            else:
                cur = conn.execute(
                    """
                    UPDATE mission_envelopes
                    SET status = ?,
                        envelope_hash = COALESCE(?, envelope_hash),
                        authorized_by = COALESCE(?, authorized_by),
                        authorized_at = COALESCE(?, authorized_at),
                        authorization_ref = COALESCE(?, authorization_ref),
                        updated_at = ?
                    WHERE id = ? AND status = ? AND envelope_hash = ?
                    """,
                    (
                        new_status.value,
                        envelope_hash,
                        authorized_by,
                        authorized_at,
                        authorization_ref,
                        now,
                        envelope_id,
                        expected_from_status.value,
                        expected_envelope_hash,
                    ),
                )
            if cur.rowcount == 0:
                raise ConcurrentModificationError(
                    f"MissionEnvelope {envelope_id} nÃ£o estÃ¡ mais em {expected_from_status.value}."
                )
            conn.execute(
                """
                INSERT INTO mission_envelope_transitions (
                    id, envelope_id, from_status, to_status, actor,
                    decision_ref, reason, recorded_at,
                    declared_actor, authenticated_principal,
                    auth_mechanism, human_confirmation_evidence
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    transition.id,
                    transition.envelope_id,
                    transition.from_status.value
                    if transition.from_status is not None
                    else None,
                    transition.to_status.value,
                    transition.actor,
                    transition.decision_ref,
                    transition.reason,
                    transition.recorded_at,
                    transition.declared_actor,
                    transition.authenticated_principal,
                    transition.auth_mechanism,
                    transition.human_confirmation_evidence,
                ),
            )
            row = conn.execute(
                "SELECT * FROM mission_envelopes WHERE id = ?",
                (envelope_id,),
            ).fetchone()
            assert row is not None
            return self._row_to_mission_envelope(row)

    def replan_mission_envelope(
        self,
        *,
        old_envelope_id: str,
        expected_from_status: MissionEnvelopeStatus,
        supersession_transition: MissionEnvelopeTransition,
        new_envelope: MissionEnvelope,
        new_initial_transition: MissionEnvelopeTransition,
        updated_at: str | None = None,
    ) -> MissionEnvelope:
        now = updated_at or utc_now_iso()
        contract_json = self._serialize_envelope_contract(new_envelope)
        with self.db.transaction() as conn:
            cur = conn.execute(
                """
                UPDATE mission_envelopes
                SET status = ?, updated_at = ?
                WHERE id = ? AND status = ?
                """,
                (
                    MissionEnvelopeStatus.SUPERSEDED.value,
                    now,
                    old_envelope_id,
                    expected_from_status.value,
                ),
            )
            if cur.rowcount == 0:
                raise ConcurrentModificationError(
                    f"MissionEnvelope {old_envelope_id} nÃ£o estÃ¡ mais em {expected_from_status.value}."
                )
            conn.execute(
                """
                INSERT INTO mission_envelope_transitions (
                    id, envelope_id, from_status, to_status, actor,
                    decision_ref, reason, recorded_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    supersession_transition.id,
                    supersession_transition.envelope_id,
                    supersession_transition.from_status.value
                    if supersession_transition.from_status is not None
                    else None,
                    supersession_transition.to_status.value,
                    supersession_transition.actor,
                    supersession_transition.decision_ref,
                    supersession_transition.reason,
                    supersession_transition.recorded_at,
                ),
            )
            conn.execute(
                """
                INSERT INTO mission_envelopes (
                    id, mission_id, envelope_version, supersedes_envelope_id,
                    goal_id, project_id, base_ref, objective, contract_json,
                    status, envelope_hash, authorized_by, authorized_at,
                    authorization_ref, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    new_envelope.id,
                    new_envelope.mission_id,
                    new_envelope.envelope_version,
                    new_envelope.supersedes_envelope_id,
                    new_envelope.goal_id,
                    new_envelope.project_id,
                    new_envelope.base_ref,
                    new_envelope.objective,
                    contract_json,
                    new_envelope.status.value,
                    new_envelope.envelope_hash,
                    new_envelope.authorized_by,
                    new_envelope.authorized_at,
                    new_envelope.authorization_ref,
                    new_envelope.created_at,
                    new_envelope.updated_at,
                ),
            )
            conn.execute(
                """
                INSERT INTO mission_envelope_transitions (
                    id, envelope_id, from_status, to_status, actor,
                    decision_ref, reason, recorded_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    new_initial_transition.id,
                    new_initial_transition.envelope_id,
                    new_initial_transition.from_status.value
                    if new_initial_transition.from_status is not None
                    else None,
                    new_initial_transition.to_status.value,
                    new_initial_transition.actor,
                    new_initial_transition.decision_ref,
                    new_initial_transition.reason,
                    new_initial_transition.recorded_at,
                ),
            )
        return new_envelope

    # --- EngineeringMemory (Entrega 2B) ---

    @staticmethod
    def _serialize_memory_payload(entry: EngineeringMemoryEntry) -> str:
        return json.dumps(
            {
                "context_text": entry.context_text,
                "cause_text": entry.cause_text,
                "fix_text": entry.fix_text,
            },
            sort_keys=True,
            ensure_ascii=False,
        )

    @staticmethod
    def _row_to_engineering_memory(row: sqlite3.Row) -> EngineeringMemoryEntry:
        payload = json.loads(row["payload_json"])
        return EngineeringMemoryEntry(
            id=row["id"],
            project_id=row["project_id"],
            memory_type=EngineeringMemoryType(row["memory_type"]),
            title=row["title"],
            summary=row["summary"],
            origin_kind=row["origin_kind"],
            origin_ref=row["origin_ref"],
            author=row["author"],
            mission_id=row["mission_id"],
            envelope_id=row["envelope_id"],
            context_text=payload.get("context_text", ""),
            cause_text=payload.get("cause_text", ""),
            fix_text=payload.get("fix_text", ""),
            applicability_scope=json.loads(row["scope_json"]),
            tags=json.loads(row["tags_json"]),
            evidence_ids=json.loads(row["evidence_ids_json"]),
            transient_env_failure=bool(row["transient_env_failure"]),
            validity_status=MemoryValidityStatus(row["validity_status"]),
            review_state=MemoryReviewState(row["review_state"]),
            reviewed_by=row["reviewed_by"],
            reviewed_at=row["reviewed_at"],
            review_rationale=row["review_rationale"],
            supersedes_memory_id=row["supersedes_memory_id"],
            version=row["version"],
            content_hash=row["content_hash"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    @staticmethod
    def _row_to_engineering_memory_event(row: sqlite3.Row) -> EngineeringMemoryEvent:
        return EngineeringMemoryEvent(
            seq=row["seq"],
            id=row["id"],
            memory_id=row["memory_id"],
            event_type=row["event_type"],
            from_validity=(
                MemoryValidityStatus(row["from_validity"])
                if row["from_validity"] is not None
                else None
            ),
            to_validity=MemoryValidityStatus(row["to_validity"]),
            from_review=(
                MemoryReviewState(row["from_review"])
                if row["from_review"] is not None
                else None
            ),
            to_review=MemoryReviewState(row["to_review"]),
            actor=row["actor"],
            rationale=row["rationale"],
            recorded_at=row["recorded_at"],
        )

    @staticmethod
    def _insert_memory_event(conn: sqlite3.Connection, event: EngineeringMemoryEvent) -> None:
        conn.execute(
            """
            INSERT INTO engineering_memory_events (
                id, memory_id, event_type, from_validity, to_validity,
                from_review, to_review, actor, rationale, recorded_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                event.id,
                event.memory_id,
                event.event_type,
                event.from_validity.value if event.from_validity is not None else None,
                event.to_validity.value,
                event.from_review.value if event.from_review is not None else None,
                event.to_review.value,
                event.actor,
                event.rationale,
                event.recorded_at,
            ),
        )

    def create_engineering_memory(
        self,
        entry: EngineeringMemoryEntry,
        initial_event: EngineeringMemoryEvent,
    ) -> EngineeringMemoryEntry:
        payload_json = self._serialize_memory_payload(entry)
        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO engineering_memory (
                    id, project_id, memory_type, title, summary, origin_kind,
                    origin_ref, author, mission_id, envelope_id, payload_json,
                    tags_json, scope_json, evidence_ids_json, transient_env_failure,
                    validity_status, review_state, reviewed_by, reviewed_at,
                    review_rationale, supersedes_memory_id, version, content_hash,
                    created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    entry.id,
                    entry.project_id,
                    entry.memory_type.value,
                    entry.title,
                    entry.summary,
                    entry.origin_kind,
                    entry.origin_ref,
                    entry.author,
                    entry.mission_id,
                    entry.envelope_id,
                    payload_json,
                    json.dumps(entry.tags, ensure_ascii=False),
                    json.dumps(entry.applicability_scope, ensure_ascii=False),
                    json.dumps(entry.evidence_ids, ensure_ascii=False),
                    1 if entry.transient_env_failure else 0,
                    entry.validity_status.value,
                    entry.review_state.value,
                    entry.reviewed_by,
                    entry.reviewed_at,
                    entry.review_rationale,
                    entry.supersedes_memory_id,
                    entry.version,
                    entry.content_hash,
                    entry.created_at,
                    entry.updated_at,
                ),
            )
            self._insert_memory_event(conn, initial_event)
        return entry

    def get_engineering_memory(self, memory_id: str) -> EngineeringMemoryEntry | None:
        with self.db.transaction() as conn:
            row = conn.execute(
                "SELECT * FROM engineering_memory WHERE id = ?",
                (memory_id,),
            ).fetchone()
            return self._row_to_engineering_memory(row) if row else None

    def list_engineering_memories(self, project_id: str) -> list[EngineeringMemoryEntry]:
        with self.db.transaction() as conn:
            rows = conn.execute(
                """
                SELECT * FROM engineering_memory
                WHERE project_id = ?
                ORDER BY created_at ASC, version ASC
                """,
                (project_id,),
            ).fetchall()
            return [self._row_to_engineering_memory(row) for row in rows]

    def list_governed_memories(
        self, project_id: str, *, limit: int
    ) -> list[EngineeringMemoryEntry]:
        """Consulta read-only de memórias elegíveis (active + approved) com sentinela limit + 1."""
        if limit < 1:
            raise ValueError("limit deve ser >= 1.")
        with self.db.transaction() as conn:
            rows = conn.execute(
                """
                SELECT * FROM engineering_memory
                WHERE project_id = ? AND validity_status = ? AND review_state = ?
                ORDER BY created_at ASC, version ASC, id ASC
                LIMIT ?
                """,
                (
                    project_id,
                    MemoryValidityStatus.ACTIVE.value,
                    MemoryReviewState.APPROVED.value,
                    limit + 1,
                ),
            ).fetchall()
            return [self._row_to_engineering_memory(row) for row in rows]

    def list_governed_memories_for_envelope(
        self,
        project_id: str,
        *,
        mission_id: str,
        envelope_id: str,
        limit: int,
    ) -> list[EngineeringMemoryEntry]:
        """Consulta read-only de memórias elegíveis vinculadas à missão/envelope."""
        if limit < 1:
            raise ValueError("limit deve ser >= 1.")
        with self.db.transaction() as conn:
            rows = conn.execute(
                """
                SELECT * FROM engineering_memory
                WHERE project_id = ?
                  AND validity_status = ?
                  AND review_state = ?
                  AND mission_id = ?
                  AND (envelope_id IS NULL OR envelope_id = ?)
                ORDER BY created_at ASC, version ASC, id ASC
                LIMIT ?
                """,
                (
                    project_id,
                    MemoryValidityStatus.ACTIVE.value,
                    MemoryReviewState.APPROVED.value,
                    mission_id,
                    envelope_id,
                    limit + 1,
                ),
            ).fetchall()
            return [self._row_to_engineering_memory(row) for row in rows]

    def list_engineering_memory_events(self, memory_id: str) -> list[EngineeringMemoryEvent]:
        with self.db.transaction() as conn:
            rows = conn.execute(
                """
                SELECT * FROM engineering_memory_events
                WHERE memory_id = ?
                ORDER BY seq ASC
                """,
                (memory_id,),
            ).fetchall()
            return [self._row_to_engineering_memory_event(row) for row in rows]

    def transition_engineering_memory(
        self,
        memory_id: str,
        *,
        expected_validity: MemoryValidityStatus,
        expected_review: MemoryReviewState,
        new_validity: MemoryValidityStatus,
        new_review: MemoryReviewState,
        event: EngineeringMemoryEvent,
        reviewed_by: str | None = None,
        reviewed_at: str | None = None,
        review_rationale: str | None = None,
        updated_at: str | None = None,
        require_evidence_project_id: str | None = None,
        require_evidence_ids: tuple[str, ...] = (),
    ) -> EngineeringMemoryEntry:
        now = updated_at or utc_now_iso()
        with self.db.transaction() as conn:
            if require_evidence_project_id is not None and require_evidence_ids:
                placeholders = ",".join("?" for _ in require_evidence_ids)
                found_rows = conn.execute(
                    f"""
                    SELECT id FROM evidence
                    WHERE project_id = ? AND id IN ({placeholders})
                    """,
                    (require_evidence_project_id, *require_evidence_ids),
                ).fetchall()
                found_ids = {r["id"] for r in found_rows}
                missing = [eid for eid in require_evidence_ids if eid not in found_ids]
                if missing:
                    raise MissingEvidenceReferenceError(
                        f"EvidÃªncias inexistentes ou de outro projeto na promoÃ§Ã£o: {missing}"
                    )

            cur = conn.execute(
                """
                UPDATE engineering_memory
                SET validity_status = ?,
                    review_state = ?,
                    reviewed_by = COALESCE(?, reviewed_by),
                    reviewed_at = COALESCE(?, reviewed_at),
                    review_rationale = COALESCE(?, review_rationale),
                    updated_at = ?
                WHERE id = ? AND validity_status = ? AND review_state = ?
                """,
                (
                    new_validity.value,
                    new_review.value,
                    reviewed_by,
                    reviewed_at,
                    review_rationale,
                    now,
                    memory_id,
                    expected_validity.value,
                    expected_review.value,
                ),
            )
            if cur.rowcount == 0:
                raise ConcurrentModificationError(
                    f"EngineeringMemory {memory_id} mudou de estado concorrentemente."
                )
            self._insert_memory_event(conn, event)
            row = conn.execute(
                "SELECT * FROM engineering_memory WHERE id = ?",
                (memory_id,),
            ).fetchone()
            assert row is not None
            return self._row_to_engineering_memory(row)

    def supersede_engineering_memory(
        self,
        *,
        old_memory_id: str,
        expected_validity: MemoryValidityStatus,
        supersession_event: EngineeringMemoryEvent,
        new_entry: EngineeringMemoryEntry,
        new_initial_event: EngineeringMemoryEvent,
        updated_at: str | None = None,
    ) -> EngineeringMemoryEntry:
        now = updated_at or utc_now_iso()
        payload_json = self._serialize_memory_payload(new_entry)
        with self.db.transaction() as conn:
            cur = conn.execute(
                """
                UPDATE engineering_memory
                SET validity_status = ?, updated_at = ?
                WHERE id = ? AND validity_status = ?
                """,
                (
                    MemoryValidityStatus.SUPERSEDED.value,
                    now,
                    old_memory_id,
                    expected_validity.value,
                ),
            )
            if cur.rowcount == 0:
                raise ConcurrentModificationError(
                    f"EngineeringMemory {old_memory_id} nÃ£o estÃ¡ mais em {expected_validity.value}."
                )
            self._insert_memory_event(conn, supersession_event)
            conn.execute(
                """
                INSERT INTO engineering_memory (
                    id, project_id, memory_type, title, summary, origin_kind,
                    origin_ref, author, mission_id, envelope_id, payload_json,
                    tags_json, scope_json, evidence_ids_json, transient_env_failure,
                    validity_status, review_state, reviewed_by, reviewed_at,
                    review_rationale, supersedes_memory_id, version, content_hash,
                    created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    new_entry.id,
                    new_entry.project_id,
                    new_entry.memory_type.value,
                    new_entry.title,
                    new_entry.summary,
                    new_entry.origin_kind,
                    new_entry.origin_ref,
                    new_entry.author,
                    new_entry.mission_id,
                    new_entry.envelope_id,
                    payload_json,
                    json.dumps(new_entry.tags, ensure_ascii=False),
                    json.dumps(new_entry.applicability_scope, ensure_ascii=False),
                    json.dumps(new_entry.evidence_ids, ensure_ascii=False),
                    1 if new_entry.transient_env_failure else 0,
                    new_entry.validity_status.value,
                    new_entry.review_state.value,
                    new_entry.reviewed_by,
                    new_entry.reviewed_at,
                    new_entry.review_rationale,
                    new_entry.supersedes_memory_id,
                    new_entry.version,
                    new_entry.content_hash,
                    new_entry.created_at,
                    new_entry.updated_at,
                ),
            )
            self._insert_memory_event(conn, new_initial_event)
        return new_entry

    # --- GoalPlans (Entrega 2C) ---

    def _insert_mission_envelope_in_tx(
        self,
        conn: sqlite3.Connection,
        envelope: MissionEnvelope,
        initial_transition: MissionEnvelopeTransition,
    ) -> None:
        contract_json = self._serialize_envelope_contract(envelope)
        conn.execute(
            """
            INSERT INTO mission_envelopes (
                id, mission_id, envelope_version, supersedes_envelope_id,
                goal_id, project_id, base_ref, objective, contract_json,
                status, envelope_hash, authorized_by, authorized_at,
                authorization_ref, created_at, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                envelope.id,
                envelope.mission_id,
                envelope.envelope_version,
                envelope.supersedes_envelope_id,
                envelope.goal_id,
                envelope.project_id,
                envelope.base_ref,
                envelope.objective,
                contract_json,
                envelope.status.value,
                envelope.envelope_hash,
                envelope.authorized_by,
                envelope.authorized_at,
                envelope.authorization_ref,
                envelope.created_at,
                envelope.updated_at,
            ),
        )
        conn.execute(
            """
            INSERT INTO mission_envelope_transitions (
                id, envelope_id, from_status, to_status, actor,
                decision_ref, reason, recorded_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                initial_transition.id,
                initial_transition.envelope_id,
                initial_transition.from_status.value
                if initial_transition.from_status is not None
                else None,
                initial_transition.to_status.value,
                initial_transition.actor,
                initial_transition.decision_ref,
                initial_transition.reason,
                initial_transition.recorded_at,
            ),
        )

    def _hydrate_goal_plan(self, conn: sqlite3.Connection, row: sqlite3.Row) -> GoalPlan:
        step_rows = conn.execute(
            """
            SELECT * FROM goal_plan_steps
            WHERE plan_id = ?
            ORDER BY step_order ASC
            """,
            (row["id"],),
        ).fetchall()
        steps = [
            GoalPlanStep(
                id=sr["id"],
                plan_id=sr["plan_id"],
                step_order=sr["step_order"],
                step_key=sr["step_key"],
                mission_id=sr["mission_id"],
                envelope_id=sr["envelope_id"],
                depends_on_mission_ids=json.loads(sr["depends_on_json"]),
                status=sr["status"],
            )
            for sr in step_rows
        ]
        return GoalPlan(
            id=row["id"],
            project_id=row["project_id"],
            goal_id=row["goal_id"],
            objective=row["objective"],
            package_id=row["package_id"],
            planning_verdict=PlanningVerdict(row["planning_verdict"]),
            verdict_reason=row["verdict_reason"],
            budget=GoalBudget(
                max_missions_per_goal=row["max_missions_per_goal"],
                max_total_retries_per_goal=row["max_total_retries_per_goal"],
                missions_created_count=row["missions_created_count"],
                retries_used_count=row["retries_used_count"],
            ),
            status=GoalPlanStatus(row["status"]),
            steps=steps,
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    def _insert_goal_plan_in_tx(
        self,
        conn: sqlite3.Connection,
        plan: GoalPlan,
        envelopes_with_transitions: list[tuple[MissionEnvelope, MissionEnvelopeTransition]],
    ) -> GoalPlan:
        if plan.budget.missions_created_count > 0:
            used_row = conn.execute(
                """
                SELECT COALESCE(SUM(missions_created_count), 0) AS used
                FROM goal_plans
                WHERE project_id = ? AND goal_id = ?
                """,
                (plan.project_id, plan.goal_id),
            ).fetchone()
            used_missions = int(used_row["used"]) if used_row is not None else 0
            if used_missions + plan.budget.missions_created_count > plan.budget.max_missions_per_goal:
                raise GoalBudgetExhaustedError(
                    f"Orçamento compartilhado de missões excedido para goal {plan.goal_id!r}: "
                    f"usadas={used_missions}, novas={plan.budget.missions_created_count}, "
                    f"limite={plan.budget.max_missions_per_goal}."
                )

        conn.execute(
            """
            INSERT INTO goal_plans (
                id, project_id, goal_id, objective, package_id,
                planning_verdict, verdict_reason, max_missions_per_goal,
                max_total_retries_per_goal, missions_created_count,
                retries_used_count, status, created_at, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                plan.id,
                plan.project_id,
                plan.goal_id,
                plan.objective,
                plan.package_id,
                plan.planning_verdict.value,
                plan.verdict_reason,
                plan.budget.max_missions_per_goal,
                plan.budget.max_total_retries_per_goal,
                plan.budget.missions_created_count,
                plan.budget.retries_used_count,
                plan.status.value,
                plan.created_at,
                plan.updated_at,
            ),
        )
        for env, trans in envelopes_with_transitions:
            self._insert_mission_envelope_in_tx(conn, env, trans)
        for step in plan.steps:
            conn.execute(
                """
                INSERT INTO goal_plan_steps (
                    id, plan_id, step_order, step_key, mission_id,
                    envelope_id, depends_on_json, status
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    step.id,
                    plan.id,
                    step.step_order,
                    step.step_key,
                    step.mission_id,
                    step.envelope_id,
                    json.dumps(step.depends_on_mission_ids, ensure_ascii=False),
                    step.status,
                ),
            )
        return plan

    def create_goal_plan_atomic(
        self,
        plan: GoalPlan,
        envelopes_with_transitions: list[tuple[MissionEnvelope, MissionEnvelopeTransition]],
    ) -> GoalPlan:
        with self.db.immediate_transaction() as conn:
            return self._insert_goal_plan_in_tx(conn, plan, envelopes_with_transitions)

    def get_goal_plan(self, plan_id: str) -> GoalPlan | None:
        with self.db.transaction() as conn:
            row = conn.execute(
                "SELECT * FROM goal_plans WHERE id = ?",
                (plan_id,),
            ).fetchone()
            return self._hydrate_goal_plan(conn, row) if row else None

    def list_goal_plans(self, project_id: str) -> list[GoalPlan]:
        with self.db.transaction() as conn:
            rows = conn.execute(
                "SELECT * FROM goal_plans WHERE project_id = ? ORDER BY created_at ASC",
                (project_id,),
            ).fetchall()
            return [self._hydrate_goal_plan(conn, row) for row in rows]

    def replan_goal_plan_step_atomic(
        self,
        *,
        plan_id: str,
        step_id: str,
        old_envelope_id: str,
        expected_from_status: MissionEnvelopeStatus,
        supersession_transition: MissionEnvelopeTransition,
        new_envelope: MissionEnvelope,
        new_initial_transition: MissionEnvelopeTransition,
        updated_at: str | None = None,
    ) -> tuple[GoalPlan, MissionEnvelope]:
        now = updated_at or utc_now_iso()
        with self.db.immediate_transaction() as conn:
            cur_budget = conn.execute(
                """
                UPDATE goal_plans
                SET retries_used_count = retries_used_count + 1,
                    updated_at = ?
                WHERE id = ? AND retries_used_count < max_total_retries_per_goal
                """,
                (now, plan_id),
            )
            if cur_budget.rowcount == 0:
                raise GoalBudgetExhaustedError(
                    f"GoalBudget esgotado ou GoalPlan {plan_id} inexistente para replanejamento."
                )

            cur_env = conn.execute(
                """
                UPDATE mission_envelopes
                SET status = ?, updated_at = ?
                WHERE id = ? AND status = ?
                """,
                (
                    MissionEnvelopeStatus.SUPERSEDED.value,
                    now,
                    old_envelope_id,
                    expected_from_status.value,
                ),
            )
            if cur_env.rowcount == 0:
                raise ConcurrentModificationError(
                    f"MissionEnvelope {old_envelope_id} nÃ£o estÃ¡ mais em {expected_from_status.value}."
                )

            conn.execute(
                """
                INSERT INTO mission_envelope_transitions (
                    id, envelope_id, from_status, to_status, actor,
                    decision_ref, reason, recorded_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    supersession_transition.id,
                    supersession_transition.envelope_id,
                    supersession_transition.from_status.value
                    if supersession_transition.from_status is not None
                    else None,
                    supersession_transition.to_status.value,
                    supersession_transition.actor,
                    supersession_transition.decision_ref,
                    supersession_transition.reason,
                    supersession_transition.recorded_at,
                ),
            )
            self._insert_mission_envelope_in_tx(conn, new_envelope, new_initial_transition)

            cur_step = conn.execute(
                """
                UPDATE goal_plan_steps
                SET envelope_id = ?, status = ?
                WHERE id = ? AND plan_id = ?
                """,
                (new_envelope.id, new_envelope.status.value, step_id, plan_id),
            )
            if cur_step.rowcount == 0:
                raise ConcurrentModificationError(
                    f"GoalPlanStep {step_id} nÃ£o encontrado no plano {plan_id}."
                )

            plan_row = conn.execute(
                "SELECT * FROM goal_plans WHERE id = ?",
                (plan_id,),
            ).fetchone()
            assert plan_row is not None
            return self._hydrate_goal_plan(conn, plan_row), new_envelope

    # --- Mission Executions (Entrega 3B) ---

    @staticmethod
    def _parse_execution_violations(raw_json: str) -> tuple[list[dict[str, Any]], bool]:
        """Desserializa ``violations_json`` e valida marcadores reservados do oráculo."""
        parsed = json.loads(raw_json)
        violations, oracle_paths = validate_and_split_execution_violations(parsed)
        return violations, bool(oracle_paths)

    @staticmethod
    def _row_to_mission_execution(row: sqlite3.Row) -> MissionExecutionRecord:
        violations, self_modified_oracle = CockpitRepository._parse_execution_violations(
            row["violations_json"]
        )
        check_results = json.loads(row["check_results_json"])
        final_status = MissionEnvelopeStatus(row["final_status"])
        termination_state = row["termination_state"]
        timed_out = bool(row["timed_out"])
        scope_allowed = bool(row["scope_allowed"])
        result_state_hash = row["result_state_hash"]
        error_message = row["error_message"]
        row_cols = set(row.keys())
        primary_cleanup_status = (
            row["primary_cleanup_status"] if "primary_cleanup_status" in row_cols else None
        )

        governance_verdict: GovernanceVerdict | None
        if final_status == MissionEnvelopeStatus.DISPATCHED:
            if self_modified_oracle:
                raise ValueError("Execução DISPATCHED não pode conter marcador self_modified_oracle.")
            governance_verdict = None
        elif final_status == MissionEnvelopeStatus.COMPLETED:
            if self_modified_oracle:
                raise ValueError("Execução COMPLETED não pode conter marcador self_modified_oracle.")
            governance_verdict = GovernanceVerdict.ALLOW
        elif final_status == MissionEnvelopeStatus.INTERRUPTED:
            if self_modified_oracle:
                governance_verdict = GovernanceVerdict.ESCALATE
            else:
                governance_verdict = classify_interrupted_verdict(
                    termination_state=termination_state,
                    timed_out=timed_out,
                    scope_allowed=scope_allowed,
                    violations=violations,
                    check_results=check_results,
                    result_state_hash=result_state_hash,
                    error_message=error_message,
                    primary_cleanup_status=primary_cleanup_status,
                )
        else:
            governance_verdict = None

        return MissionExecutionRecord(
            id=row["id"],
            project_id=row["project_id"],
            mission_id=row["mission_id"],
            envelope_id=row["envelope_id"],
            base_commit_sha=row["base_commit_sha"],
            result_state_hash=result_state_hash,
            termination_state=termination_state,
            exit_code=row["exit_code"],
            stdout=row["stdout"],
            stderr=row["stderr"],
            output_truncated=bool(row["output_truncated"]),
            timed_out=timed_out,
            scope_allowed=scope_allowed,
            patch_discarded=bool(row["patch_discarded"]),
            diff_text=row["diff_text"],
            violations=violations,
            check_results=check_results,
            evidence_ids=json.loads(row["evidence_ids_json"]),
            final_status=final_status,
            error_message=error_message,
            started_at=row["started_at"],
            finished_at=row["finished_at"],
            declared_actor=row["declared_actor"],
            authenticated_principal=row["authenticated_principal"],
            auth_mechanism=row["auth_mechanism"],
            human_confirmation_evidence=row["human_confirmation_evidence"],
            proposal_attempt_id=(
                row["proposal_attempt_id"]
                if "proposal_attempt_id" in row_cols
                else None
            ),
            trace_id=row["trace_id"] if "trace_id" in row_cols else None,
            primary_cleanup_status=primary_cleanup_status,
            self_modified_oracle=self_modified_oracle,
            governance_verdict=governance_verdict,
        )

    def claim_mission_execution_atomic(
        self,
        envelope_id: str,
        *,
        expected_envelope_hash: str,
        transition: MissionEnvelopeTransition,
        record: MissionExecutionRecord,
    ) -> tuple[MissionEnvelope, MissionExecutionRecord]:
        if not expected_envelope_hash.strip():
            raise ValueError("expected_envelope_hash é obrigatório para claim atômico.")
        now = transition.recorded_at
        with self.db.immediate_transaction() as conn:
            cur = conn.execute(
                """
                UPDATE mission_envelopes
                SET status = ?, updated_at = ?
                WHERE id = ? AND status = ? AND envelope_hash = ?
                """,
                (
                    MissionEnvelopeStatus.DISPATCHED.value,
                    now,
                    envelope_id,
                    MissionEnvelopeStatus.AUTHORIZED.value,
                    expected_envelope_hash,
                ),
            )
            if cur.rowcount == 0:
                raise ConcurrentModificationError(
                    f"MissionEnvelope {envelope_id} nÃ£o estÃ¡ mais em authorized."
                )
            conn.execute(
                """
                INSERT INTO mission_envelope_transitions (
                    id, envelope_id, from_status, to_status, actor,
                    decision_ref, reason, recorded_at,
                    declared_actor, authenticated_principal,
                    auth_mechanism, human_confirmation_evidence
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    transition.id,
                    transition.envelope_id,
                    transition.from_status.value if transition.from_status else None,
                    transition.to_status.value,
                    transition.actor,
                    transition.decision_ref,
                    transition.reason,
                    transition.recorded_at,
                    transition.declared_actor,
                    transition.authenticated_principal,
                    transition.auth_mechanism,
                    transition.human_confirmation_evidence,
                ),
            )
            conn.execute(
                """
                INSERT INTO mission_executions (
                    id, project_id, mission_id, envelope_id, base_commit_sha,
                    result_state_hash, termination_state, exit_code, stdout, stderr,
                    output_truncated, timed_out, scope_allowed, patch_discarded,
                    diff_text, violations_json, check_results_json, evidence_ids_json,
                    final_status, error_message, started_at, finished_at,
                    declared_actor, authenticated_principal,
                    auth_mechanism, human_confirmation_evidence,
                    proposal_attempt_id, trace_id, primary_cleanup_status
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record.id,
                    record.project_id,
                    record.mission_id,
                    record.envelope_id,
                    record.base_commit_sha,
                    record.result_state_hash,
                    record.termination_state,
                    record.exit_code,
                    record.stdout,
                    record.stderr,
                    int(record.output_truncated),
                    int(record.timed_out),
                    int(record.scope_allowed),
                    int(record.patch_discarded),
                    record.diff_text,
                    json.dumps(record.violations),
                    json.dumps(record.check_results),
                    json.dumps(record.evidence_ids),
                    record.final_status.value,
                    record.error_message,
                    record.started_at,
                    record.finished_at,
                    record.declared_actor,
                    record.authenticated_principal,
                    record.auth_mechanism,
                    record.human_confirmation_evidence,
                    record.proposal_attempt_id,
                    record.trace_id,
                    record.primary_cleanup_status,
                ),
            )
            row = conn.execute(
                "SELECT * FROM mission_envelopes WHERE id = ?",
                (envelope_id,),
            ).fetchone()
            assert row is not None
            return self._row_to_mission_envelope(row), record

    def finalize_mission_execution_atomic(
        self,
        record: MissionExecutionRecord,
        *,
        transition: MissionEnvelopeTransition,
        evidence: Evidence | None = None,
    ) -> MissionExecutionRecord:
        """Persiste ``Evidence`` (opcional), ``mission_executions`` e ``DISPATCHED -> COMPLETED|INTERRUPTED`` atomicamente."""
        now = transition.recorded_at
        with self.db.immediate_transaction() as conn:
            if evidence is not None:
                conn.execute(
                    """
                    INSERT INTO evidence (
                        id, project_id, source_type, locator, source_root, commit_sha,
                        content_hash, observed_at, verification_method, notes,
                        selector, excerpt_hash, revalidated_by, revalidated_at, previous_content_hash
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        evidence.id,
                        evidence.project_id,
                        evidence.source_type.value,
                        evidence.locator,
                        evidence.source_root,
                        evidence.commit_sha,
                        evidence.content_hash,
                        evidence.observed_at,
                        evidence.verification_method,
                        evidence.notes,
                        evidence.selector,
                        evidence.excerpt_hash,
                        evidence.revalidated_by,
                        evidence.revalidated_at,
                        evidence.previous_content_hash,
                    ),
                )

            cur_exec = conn.execute(
                """
                UPDATE mission_executions
                SET result_state_hash = ?, termination_state = ?, exit_code = ?,
                    stdout = ?, stderr = ?, output_truncated = ?, timed_out = ?,
                    scope_allowed = ?, patch_discarded = ?, diff_text = ?,
                    violations_json = ?, check_results_json = ?, evidence_ids_json = ?,
                    final_status = ?, error_message = ?, finished_at = ?,
                    primary_cleanup_status = ?
                WHERE id = ? AND final_status = ?
                """,
                (
                    record.result_state_hash,
                    record.termination_state,
                    record.exit_code,
                    record.stdout,
                    record.stderr,
                    int(record.output_truncated),
                    int(record.timed_out),
                    int(record.scope_allowed),
                    int(record.patch_discarded),
                    record.diff_text,
                    json.dumps(record.violations),
                    json.dumps(record.check_results),
                    json.dumps(record.evidence_ids),
                    record.final_status.value,
                    record.error_message,
                    record.finished_at,
                    record.primary_cleanup_status,
                    record.id,
                    MissionEnvelopeStatus.DISPATCHED.value,
                ),
            )
            if cur_exec.rowcount == 0:
                raise ConcurrentModificationError(
                    f"MissionExecutionRecord {record.id} não encontrado ou não está mais em dispatched."
                )

            cur_env = conn.execute(
                """
                UPDATE mission_envelopes
                SET status = ?, updated_at = ?
                WHERE id = ? AND status = ?
                """,
                (
                    transition.to_status.value,
                    now,
                    record.envelope_id,
                    MissionEnvelopeStatus.DISPATCHED.value,
                ),
            )
            if cur_env.rowcount == 0:
                raise ConcurrentModificationError(
                    f"MissionEnvelope {record.envelope_id} nÃ£o estÃ¡ mais em dispatched."
                )

            conn.execute(
                """
                INSERT INTO mission_envelope_transitions (
                    id, envelope_id, from_status, to_status, actor,
                    decision_ref, reason, recorded_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    transition.id,
                    transition.envelope_id,
                    transition.from_status.value if transition.from_status else None,
                    transition.to_status.value,
                    transition.actor,
                    transition.decision_ref,
                    transition.reason,
                    transition.recorded_at,
                ),
            )
        return record

    def mark_mission_execution_interrupted_if_dispatched(
        self,
        record: MissionExecutionRecord,
    ) -> MissionExecutionRecord:
        """Transiciona execução de ``dispatched`` para ``interrupted`` sob ``BEGIN IMMEDIATE``."""
        if record.final_status != MissionEnvelopeStatus.INTERRUPTED:
            raise ValueError(
                "mark_mission_execution_interrupted_if_dispatched aceita exclusivamente "
                f"registros com final_status == INTERRUPTED (recebido: {record.final_status.value!r})."
            )
        with self.db.immediate_transaction() as conn:
            cur = conn.execute(
                """
                UPDATE mission_executions
                SET result_state_hash = ?, termination_state = ?, exit_code = ?,
                    stdout = ?, stderr = ?, output_truncated = ?, timed_out = ?,
                    scope_allowed = ?, patch_discarded = ?, diff_text = ?,
                    violations_json = ?, check_results_json = ?, evidence_ids_json = ?,
                    final_status = ?, error_message = ?, finished_at = ?,
                    primary_cleanup_status = ?
                WHERE id = ? AND final_status = ?
                """,
                (
                    record.result_state_hash,
                    record.termination_state,
                    record.exit_code,
                    record.stdout,
                    record.stderr,
                    int(record.output_truncated),
                    int(record.timed_out),
                    int(record.scope_allowed),
                    int(record.patch_discarded),
                    record.diff_text,
                    json.dumps(record.violations),
                    json.dumps(record.check_results),
                    json.dumps(record.evidence_ids),
                    record.final_status.value,
                    record.error_message,
                    record.finished_at,
                    record.primary_cleanup_status,
                    record.id,
                    MissionEnvelopeStatus.DISPATCHED.value,
                ),
            )
            if cur.rowcount == 0:
                raise ConcurrentModificationError(
                    f"MissionExecutionRecord {record.id} não encontrado ou não está mais em dispatched."
                )
        return record

    def create_mission_execution(self, record: MissionExecutionRecord) -> MissionExecutionRecord:
        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO mission_executions (
                    id, project_id, mission_id, envelope_id, base_commit_sha,
                    result_state_hash, termination_state, exit_code, stdout, stderr,
                    output_truncated, timed_out, scope_allowed, patch_discarded,
                    diff_text, violations_json, check_results_json, evidence_ids_json,
                    final_status, error_message, started_at, finished_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record.id,
                    record.project_id,
                    record.mission_id,
                    record.envelope_id,
                    record.base_commit_sha,
                    record.result_state_hash,
                    record.termination_state,
                    record.exit_code,
                    record.stdout,
                    record.stderr,
                    int(record.output_truncated),
                    int(record.timed_out),
                    int(record.scope_allowed),
                    int(record.patch_discarded),
                    record.diff_text,
                    json.dumps(record.violations),
                    json.dumps(record.check_results),
                    json.dumps(record.evidence_ids),
                    record.final_status.value,
                    record.error_message,
                    record.started_at,
                    record.finished_at,
                ),
            )
        return record

    def update_mission_execution(self, record: MissionExecutionRecord) -> MissionExecutionRecord:
        with self.db.transaction() as conn:
            cur = conn.execute(
                """
                UPDATE mission_executions
                SET result_state_hash = ?, termination_state = ?, exit_code = ?,
                    stdout = ?, stderr = ?, output_truncated = ?, timed_out = ?,
                    scope_allowed = ?, patch_discarded = ?, diff_text = ?,
                    violations_json = ?, check_results_json = ?, evidence_ids_json = ?,
                    final_status = ?, error_message = ?, finished_at = ?,
                    primary_cleanup_status = ?
                WHERE id = ?
                """,
                (
                    record.result_state_hash,
                    record.termination_state,
                    record.exit_code,
                    record.stdout,
                    record.stderr,
                    int(record.output_truncated),
                    int(record.timed_out),
                    int(record.scope_allowed),
                    int(record.patch_discarded),
                    record.diff_text,
                    json.dumps(record.violations),
                    json.dumps(record.check_results),
                    json.dumps(record.evidence_ids),
                    record.final_status.value,
                    record.error_message,
                    record.finished_at,
                    record.primary_cleanup_status,
                    record.id,
                ),
            )
            if cur.rowcount == 0:
                raise ConcurrentModificationError(
                    f"MissionExecutionRecord {record.id} nÃ£o encontrado."
                )
        return record

    def get_mission_execution(self, execution_id: str) -> MissionExecutionRecord | None:
        with self.db.transaction() as conn:
            row = conn.execute(
                "SELECT * FROM mission_executions WHERE id = ?",
                (execution_id,),
            ).fetchone()
            return self._row_to_mission_execution(row) if row else None

    def list_mission_executions(
        self,
        project_id: str,
        *,
        envelope_id: str | None = None,
    ) -> list[MissionExecutionRecord]:
        with self.db.transaction() as conn:
            if envelope_id is not None:
                rows = conn.execute(
                    """
                    SELECT * FROM mission_executions
                    WHERE project_id = ? AND envelope_id = ?
                    ORDER BY started_at DESC
                    """,
                    (project_id, envelope_id),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT * FROM mission_executions
                    WHERE project_id = ?
                    ORDER BY started_at DESC
                    """,
                    (project_id,),
                ).fetchall()
            return [self._row_to_mission_execution(row) for row in rows]

    # --- Workspace Integrations (L3-3 / Contrato 4.4) ---

    @staticmethod
    def _row_to_workspace_integration(row: sqlite3.Row) -> WorkspaceIntegrationRecord:
        return WorkspaceIntegrationRecord(
            id=row["id"],
            execution_id=row["execution_id"],
            project_id=row["project_id"],
            envelope_id=row["envelope_id"],
            status=IntegrationStatus(row["status"]),
            patch_hash=row["patch_hash"],
            expected_base_commit_sha=row["expected_base_commit_sha"],
            observed_head_sha=row["observed_head_sha"],
            target_paths=json.loads(row["target_paths_json"]),
            decided_by=row["decided_by"],
            decision_ref=row["decision_ref"],
            rationale=row["rationale"],
            error_message=row["error_message"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    @staticmethod
    def _row_to_workspace_integration_event(row: sqlite3.Row) -> WorkspaceIntegrationEvent:
        return WorkspaceIntegrationEvent(
            seq=row["seq"],
            id=row["id"],
            integration_id=row["integration_id"],
            execution_id=row["execution_id"],
            action=row["action"],
            from_status=IntegrationStatus(row["from_status"]) if row["from_status"] else None,
            to_status=IntegrationStatus(row["to_status"]),
            actor=row["actor"],
            decision_ref=row["decision_ref"],
            rationale=row["rationale"],
            observed_head_sha=row["observed_head_sha"],
            recorded_at=row["recorded_at"],
            declared_actor=row["declared_actor"],
            authenticated_principal=row["authenticated_principal"],
            auth_mechanism=row["auth_mechanism"],
            human_confirmation_evidence=row["human_confirmation_evidence"],
        )

    @staticmethod
    def _insert_integration_event_in_tx(
        conn: sqlite3.Connection, event: WorkspaceIntegrationEvent
    ) -> None:
        conn.execute(
            """
            INSERT INTO workspace_integration_events (
                id, integration_id, execution_id, action, from_status, to_status,
                actor, decision_ref, rationale, observed_head_sha, recorded_at,
                declared_actor, authenticated_principal,
                auth_mechanism, human_confirmation_evidence
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                event.id,
                event.integration_id,
                event.execution_id,
                event.action,
                event.from_status.value if event.from_status else None,
                event.to_status.value,
                event.actor,
                event.decision_ref,
                event.rationale,
                event.observed_head_sha,
                event.recorded_at,
                event.declared_actor,
                event.authenticated_principal,
                event.auth_mechanism,
                event.human_confirmation_evidence,
            ),
        )

    def get_workspace_integration_by_execution(
        self, execution_id: str
    ) -> WorkspaceIntegrationRecord | None:
        with self.db.transaction() as conn:
            row = conn.execute(
                "SELECT * FROM workspace_integrations WHERE execution_id = ?",
                (execution_id,),
            ).fetchone()
            return self._row_to_workspace_integration(row) if row else None


    def list_workspace_integration_events(
        self, execution_id: str
    ) -> list[WorkspaceIntegrationEvent]:
        with self.db.transaction() as conn:
            rows = conn.execute(
                """
                SELECT * FROM workspace_integration_events
                WHERE execution_id = ?
                ORDER BY seq ASC
                """,
                (execution_id,),
            ).fetchall()
            return [self._row_to_workspace_integration_event(row) for row in rows]

    def upsert_workspace_integration_atomic(
        self,
        record: WorkspaceIntegrationRecord,
        event: WorkspaceIntegrationEvent,
        *,
        allowed_from_statuses: set[IntegrationStatus],
    ) -> WorkspaceIntegrationRecord:
        """Cria ou transiciona o estado de integraÃ§Ã£o + evento append-only em uma transaÃ§Ã£o."""
        with self.db.transaction() as conn:
            existing = conn.execute(
                "SELECT id, status FROM workspace_integrations WHERE execution_id = ?",
                (record.execution_id,),
            ).fetchone()
            if existing is None:
                conn.execute(
                    """
                    INSERT INTO workspace_integrations (
                        id, execution_id, project_id, envelope_id, status, patch_hash,
                        expected_base_commit_sha, observed_head_sha, target_paths_json,
                        decided_by, decision_ref, rationale, error_message, created_at, updated_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        record.id,
                        record.execution_id,
                        record.project_id,
                        record.envelope_id,
                        record.status.value,
                        record.patch_hash,
                        record.expected_base_commit_sha,
                        record.observed_head_sha,
                        json.dumps(record.target_paths),
                        record.decided_by,
                        record.decision_ref,
                        record.rationale,
                        record.error_message,
                        record.created_at,
                        record.updated_at,
                    ),
                )
                self._insert_integration_event_in_tx(conn, event)
                return record

            allowed_vals = [s.value for s in allowed_from_statuses]
            placeholders = ", ".join("?" for _ in allowed_vals)
            cur = conn.execute(
                f"""
                UPDATE workspace_integrations
                SET status = ?, observed_head_sha = ?, target_paths_json = ?,
                    decided_by = ?, decision_ref = ?, rationale = ?, error_message = ?,
                    updated_at = ?
                WHERE execution_id = ? AND status IN ({placeholders})
                """,
                (
                    record.status.value,
                    record.observed_head_sha,
                    json.dumps(record.target_paths),
                    record.decided_by,
                    record.decision_ref,
                    record.rationale,
                    record.error_message,
                    record.updated_at,
                    record.execution_id,
                    *allowed_vals,
                ),
            )
            if cur.rowcount == 0:
                raise ConcurrentModificationError(
                    f"IntegraÃ§Ã£o da execuÃ§Ã£o {record.execution_id} nÃ£o estÃ¡ em estado elegÃ­vel "
                    f"(atual={existing['status']!r})."
                )
            fixed_event = event.model_copy(
                update={
                    "integration_id": existing["id"],
                    "from_status": IntegrationStatus(existing["status"]),
                }
            )
            self._insert_integration_event_in_tx(conn, fixed_event)
            row = conn.execute(
                "SELECT * FROM workspace_integrations WHERE execution_id = ?",
                (record.execution_id,),
            ).fetchone()
            assert row is not None
            return self._row_to_workspace_integration(row) if row else None


    def finalize_workspace_integration_atomic(
        self,
        execution_id: str,
        *,
        expected_from_status: IntegrationStatus,
        new_status: IntegrationStatus,
        observed_head_sha: str,
        error_message: str,
        event: WorkspaceIntegrationEvent,
    ) -> WorkspaceIntegrationRecord:
        """Finaliza transiÃ§Ã£o ``APPLYING -> APPLIED|DRIFT_BLOCKED|FAILED`` atomicamente."""
        with self.db.transaction() as conn:
            cur = conn.execute(
                """
                UPDATE workspace_integrations
                SET status = ?, observed_head_sha = ?, error_message = ?, updated_at = ?
                WHERE execution_id = ? AND status = ?
                """,
                (
                    new_status.value,
                    observed_head_sha,
                    error_message,
                    event.recorded_at,
                    execution_id,
                    expected_from_status.value,
                ),
            )
            if cur.rowcount == 0:
                raise ConcurrentModificationError(
                    f"IntegraÃ§Ã£o da execuÃ§Ã£o {execution_id} nÃ£o estÃ¡ mais em {expected_from_status.value}."
                )
            self._insert_integration_event_in_tx(conn, event)
            row = conn.execute(
                "SELECT * FROM workspace_integrations WHERE execution_id = ?",
                (execution_id,),
            ).fetchone()
            assert row is not None
            return self._row_to_workspace_integration(row) if row else None

    def list_workspace_integrations(self, project_id: str) -> list[WorkspaceIntegrationRecord]:
        with self.db.transaction() as conn:
            rows = conn.execute(
                """
                SELECT * FROM workspace_integrations
                WHERE project_id = ?
                ORDER BY created_at ASC, id ASC
                """,
                (project_id,),
            ).fetchall()
            return [self._row_to_workspace_integration(row) for row in rows]

    # --- Evolution Snapshots (Etapa 4B) ---

    @staticmethod
    def _row_to_evolution_snapshot(row: sqlite3.Row) -> EvolutionSnapshot:
        raw_metrics = json.loads(row["metrics_json"])
        if not isinstance(raw_metrics, dict) or any(
            not isinstance(val, int) or isinstance(val, bool)
            for val in raw_metrics.values()
        ):
            raise ValueError(
                f"metrics_json inválido em evolution_snapshots ({row['id']!r})."
            )
        return EvolutionSnapshot(
            id=row["id"],
            project_id=row["project_id"],
            version=row["version"],
            label=row["label"],
            notes=row["notes"],
            actor=row["actor"],
            captured_at=row["captured_at"],
            snapshot_hash=row["snapshot_hash"],
            metrics=raw_metrics,
            state=json.loads(row["state_json"]),
        )

    @staticmethod
    def _insert_evolution_snapshot_row(conn: sqlite3.Connection, snapshot: EvolutionSnapshot) -> None:
        conn.execute(
            """
            INSERT INTO evolution_snapshots (
                id, project_id, version, label, notes, actor, captured_at,
                snapshot_hash, metrics_json, state_json
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                snapshot.id,
                snapshot.project_id,
                snapshot.version,
                snapshot.label,
                snapshot.notes,
                snapshot.actor,
                snapshot.captured_at,
                snapshot.snapshot_hash,
                json.dumps(snapshot.metrics, sort_keys=True, ensure_ascii=False),
                json.dumps(snapshot.state, sort_keys=True, ensure_ascii=False),
            ),
        )

    def create_evolution_snapshot(self, snapshot: EvolutionSnapshot) -> EvolutionSnapshot:
        with self.db.transaction() as conn:
            self._insert_evolution_snapshot_row(conn, snapshot)
        return snapshot

    def capture_evolution_snapshot_atomic(
        self,
        project_id: str,
        builder_fn: Any,
    ) -> EvolutionSnapshot:
        """Captura todas as 6 dimensões + versão sequencial em uma única transação ``BEGIN IMMEDIATE``."""
        with self.db.immediate_transaction() as conn:
            prj_row = conn.execute(
                "SELECT id FROM projects WHERE id = ?",
                (project_id,),
            ).fetchone()
            if prj_row is None:
                raise KeyError(project_id)

            ver_row = conn.execute(
                "SELECT COALESCE(MAX(version), 0) + 1 AS next_ver FROM evolution_snapshots WHERE project_id = ?",
                (project_id,),
            ).fetchone()
            next_version = int(ver_row["next_ver"])

            dec_rows = conn.execute(
                "SELECT * FROM decisions WHERE project_id = ? ORDER BY id ASC",
                (project_id,),
            ).fetchall()
            decisions = [self._row_to_decision(r) for r in dec_rows]

            mem_rows = conn.execute(
                "SELECT * FROM engineering_memory WHERE project_id = ? ORDER BY id ASC, version ASC",
                (project_id,),
            ).fetchall()
            memories = [self._row_to_engineering_memory(r) for r in mem_rows]

            plan_rows = conn.execute(
                "SELECT * FROM goal_plans WHERE project_id = ? ORDER BY id ASC",
                (project_id,),
            ).fetchall()
            plans = [self._hydrate_goal_plan(conn, r) for r in plan_rows]

            env_rows = conn.execute(
                "SELECT * FROM mission_envelopes WHERE project_id = ? ORDER BY id ASC, envelope_version ASC",
                (project_id,),
            ).fetchall()
            envelopes = [self._row_to_mission_envelope(r) for r in env_rows]

            exec_rows = conn.execute(
                "SELECT * FROM mission_executions WHERE project_id = ? ORDER BY id ASC",
                (project_id,),
            ).fetchall()
            executions = [self._row_to_mission_execution(r) for r in exec_rows]

            int_rows = conn.execute(
                "SELECT * FROM workspace_integrations WHERE project_id = ? ORDER BY id ASC",
                (project_id,),
            ).fetchall()
            integrations = [self._row_to_workspace_integration(r) for r in int_rows]

            attempts = self._query_proposal_attempts(conn, project_id)
            egress_decisions = self._query_egress_decisions(conn, project_id)
            skill_usages = self._query_run_skill_usages(conn, project_id)

            snapshot: EvolutionSnapshot = builder_fn(
                next_version,
                decisions,
                memories,
                plans,
                envelopes,
                executions,
                integrations,
                attempts,
                egress_decisions,
                skill_usages,
            )
            self._insert_evolution_snapshot_row(conn, snapshot)
            return snapshot

    def get_evolution_snapshot(self, snapshot_id: str) -> EvolutionSnapshot | None:
        with self.db.transaction() as conn:
            row = conn.execute(
                "SELECT * FROM evolution_snapshots WHERE id = ?",
                (snapshot_id,),
            ).fetchone()
            return self._row_to_evolution_snapshot(row) if row else None

    def list_evolution_snapshots(self, project_id: str) -> list[EvolutionSnapshot]:
        with self.db.transaction() as conn:
            rows = conn.execute(
                """
                SELECT * FROM evolution_snapshots
                WHERE project_id = ?
                ORDER BY version DESC
                """,
                (project_id,),
            ).fetchall()
            return [self._row_to_evolution_snapshot(row) for row in rows]

    # --- Operational Recommendation Decisions (Etapa 4C) ---

    @staticmethod
    def _row_to_recommendation_decision(row: sqlite3.Row) -> RecommendationDecisionRecord:
        return RecommendationDecisionRecord(
            seq=row["seq"],
            id=row["id"],
            project_id=row["project_id"],
            recommendation_key=row["recommendation_key"],
            action_kind=RecommendationActionKind(row["action_kind"]),
            decision=RecommendationDecisionType(row["decision"]),
            actor=row["actor"],
            rationale=row["rationale"],
            modifications=json.loads(row["modifications_json"]),
            created_plan_id=row["created_plan_id"],
            related_ids=json.loads(row["related_ids_json"]),
            recorded_at=row["recorded_at"],
        )

    @staticmethod
    def _ensure_recommendation_not_terminal(
        conn: sqlite3.Connection,
        project_id: str,
        recommendation_key: str,
    ) -> None:
        existing_terminal = conn.execute(
            """
            SELECT id FROM operational_recommendation_decisions
            WHERE project_id = ?
              AND recommendation_key = ?
              AND decision IN ('accepted', 'modified_and_accepted', 'rejected')
            LIMIT 1
            """,
            (project_id, recommendation_key),
        ).fetchone()
        if existing_terminal is not None:
            raise ValueError(
                f"Recomendação {recommendation_key!r} já possui decisão terminal."
            )

    def _insert_recommendation_decision_in_tx(
        self,
        conn: sqlite3.Connection,
        record: RecommendationDecisionRecord,
    ) -> RecommendationDecisionRecord:
        self._ensure_recommendation_not_terminal(
            conn, record.project_id, record.recommendation_key
        )
        cur = conn.execute(
            """
            INSERT INTO operational_recommendation_decisions (
                id, project_id, recommendation_key, action_kind, decision,
                actor, rationale, modifications_json, created_plan_id,
                related_ids_json, recorded_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                record.id,
                record.project_id,
                record.recommendation_key,
                record.action_kind.value,
                record.decision.value,
                record.actor,
                record.rationale,
                json.dumps(record.modifications, sort_keys=True, ensure_ascii=False),
                record.created_plan_id,
                json.dumps(record.related_ids, ensure_ascii=False),
                record.recorded_at,
            ),
        )
        return record.model_copy(update={"seq": cur.lastrowid})

    def record_recommendation_decision_atomic(
        self,
        record: RecommendationDecisionRecord,
    ) -> RecommendationDecisionRecord:
        """Persiste decisão humana em ledger append-only com lock de estado terminal."""
        with self.db.immediate_transaction() as conn:
            return self._insert_recommendation_decision_in_tx(conn, record)

    def create_goal_plan_with_recommendation_decision_atomic(
        self,
        plan: GoalPlan,
        envelopes_with_transitions: list[tuple[MissionEnvelope, MissionEnvelopeTransition]],
        record: RecommendationDecisionRecord,
    ) -> RecommendationDecisionRecord:
        """Persiste GoalPlan + envelopes DRAFT + decisão humana em uma única transação atômica."""
        with self.db.immediate_transaction() as conn:
            self._ensure_recommendation_not_terminal(
                conn, record.project_id, record.recommendation_key
            )
            persisted_plan = self._insert_goal_plan_in_tx(conn, plan, envelopes_with_transitions)
            return self._insert_recommendation_decision_in_tx(
                conn,
                record.model_copy(update={"created_plan_id": persisted_plan.id}),
            )

    def list_recommendation_decisions(
        self, project_id: str
    ) -> list[RecommendationDecisionRecord]:
        with self.db.transaction() as conn:
            rows = conn.execute(
                """
                SELECT * FROM operational_recommendation_decisions
                WHERE project_id = ?
                ORDER BY seq DESC
                """,
                (project_id,),
            ).fetchall()
            return [self._row_to_recommendation_decision(r) for r in rows]

    def get_latest_recommendation_decision(
        self,
        project_id: str,
        recommendation_key: str,
    ) -> RecommendationDecisionRecord | None:
        with self.db.transaction() as conn:
            row = conn.execute(
                """
                SELECT * FROM operational_recommendation_decisions
                WHERE project_id = ? AND recommendation_key = ?
                ORDER BY seq DESC
                LIMIT 1
                """,
                (project_id, recommendation_key),
            ).fetchone()
            return self._row_to_recommendation_decision(row) if row else None

    def list_abandoned_executions(
        self,
        project_id: str | None = None,
    ) -> list[MissionExecutionRecord]:
        with self.db.transaction() as conn:
            if project_id is not None:
                rows = conn.execute(
                    """
                    SELECT * FROM mission_executions
                    WHERE project_id = ? AND final_status = ?
                    ORDER BY started_at ASC
                    """,
                    (project_id, MissionEnvelopeStatus.DISPATCHED.value),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT * FROM mission_executions
                    WHERE final_status = ?
                    ORDER BY started_at ASC
                    """,
                    (MissionEnvelopeStatus.DISPATCHED.value,),
                ).fetchall()
            return [self._row_to_mission_execution(row) for row in rows]

    # --- Observabilidade (Etapa 6.4D, somente leitura) ---

    @staticmethod
    def _row_to_proposal_attempt(row: sqlite3.Row) -> ProposalAttemptRecord:
        from cockpit.services.observability_correlation import (
            AttemptOutcomeStatus,
            DurationSource,
            MetricSource,
            ProposalAttemptRecord,
        )

        raw_valid = row["proposal_valid"]
        proposal_valid = True if raw_valid == 1 else (False if raw_valid == 0 else None)
        return ProposalAttemptRecord(
            attempt_id=row["attempt_id"],
            trace_id=row["trace_id"],
            project_id=row["project_id"],
            goal_id=row["goal_id"],
            mission_id=row["mission_id"],
            envelope_id=row["envelope_id"],
            attempt_number=row["attempt_number"],
            policy_egress_decision_id=row["policy_egress_decision_id"],
            sealed_egress_decision_id=row["sealed_egress_decision_id"],
            authorization_ref=row["authorization_ref"],
            egress_mode=row["egress_mode"],
            adapter_name=row["adapter_name"],
            provider=row["provider"],
            model=row["model"],
            outcome_status=AttemptOutcomeStatus(row["outcome_status"]),
            proposal_valid=proposal_valid,
            governance_action=row["governance_action"],
            exit_code=row["exit_code"],
            termination_state=row["termination_state"],
            stop_reason=row["stop_reason"],
            error_code=row["error_code"],
            sanitized_error=row["sanitized_error"],
            started_at=row["started_at"],
            finished_at=row["finished_at"],
            duration_ms=row["duration_ms"],
            duration_source=DurationSource(row["duration_source"]),
            tokens_in=row["tokens_in"],
            tokens_out=row["tokens_out"],
            tokens_reasoning=row["tokens_reasoning"],
            tokens_cache_read=row["tokens_cache_read"],
            tokens_cache_write=row["tokens_cache_write"],
            tokens_source=MetricSource(row["tokens_source"]),
            cost_usd=row["cost_usd"],
            cost_source=MetricSource(row["cost_source"]),
            ndjson_step_count=row["ndjson_step_count"],
        )

    @staticmethod
    def _row_to_egress_decision(row: sqlite3.Row) -> EgressDecision:
        from cockpit.services.egress_governance import EgressDecision, EgressMode

        return EgressDecision(
            decision_id=row["decision_id"],
            envelope_id=row["envelope_id"],
            authorization_ref=row["authorization_ref"],
            package_hash=row["package_hash"],
            expected_package_hash=row["expected_package_hash"],
            mode=EgressMode(row["mode"]),
            provider=row["provider"],
            model=row["model"],
            endpoint=row["endpoint"],
            purpose=row["purpose"],
            operation=row["operation"],
            authenticated_principal=row["authenticated_principal"],
            allowed=bool(row["allowed"]),
            reason_code=row["reason_code"],
            excluded_paths=tuple(json.loads(row["excluded_paths_json"])),
            secret_findings_count=row["secret_findings_count"],
            execution_ref=row["execution_ref"],
            created_at=row["created_at"],
        )

    @staticmethod
    def _row_to_run_skill_usage(row: sqlite3.Row) -> RunSkillUsageRecord:
        from cockpit.services.observability_correlation import (
            RunSkillUsageRecord,
            SkillUsageSource,
        )

        return RunSkillUsageRecord(
            id=row["id"],
            trace_id=row["trace_id"],
            envelope_id=row["envelope_id"],
            attempt_id=row["attempt_id"],
            execution_id=row["execution_id"],
            skill_id=row["skill_id"],
            skill_name=row["skill_name"],
            skill_commit_sha=row["skill_commit_sha"],
            skill_content_hash=row["skill_content_hash"],
            usage_source=SkillUsageSource(row["usage_source"]),
            recorded_at=row["recorded_at"],
        )

    def _query_proposal_attempts(
        self,
        conn: sqlite3.Connection,
        project_id: str,
        *,
        envelope_id: str | None = None,
    ) -> list[ProposalAttemptRecord]:
        if envelope_id is not None:
            rows = conn.execute(
                """
                SELECT * FROM proposal_attempts
                WHERE project_id = ? AND envelope_id = ?
                ORDER BY started_at DESC, attempt_number DESC, attempt_id ASC
                """,
                (project_id, envelope_id),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT * FROM proposal_attempts
                WHERE project_id = ?
                ORDER BY started_at DESC, attempt_number DESC, attempt_id ASC
                """,
                (project_id,),
            ).fetchall()
        return [self._row_to_proposal_attempt(row) for row in rows]

    def _query_egress_decisions(
        self,
        conn: sqlite3.Connection,
        project_id: str,
        *,
        envelope_id: str | None = None,
    ) -> list[EgressDecision]:
        if envelope_id is not None:
            rows = conn.execute(
                """
                SELECT ed.* FROM egress_decisions ed
                INNER JOIN mission_envelopes me ON me.id = ed.envelope_id
                WHERE me.project_id = ? AND ed.envelope_id = ?
                ORDER BY ed.seq DESC
                """,
                (project_id, envelope_id),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT ed.* FROM egress_decisions ed
                INNER JOIN mission_envelopes me ON me.id = ed.envelope_id
                WHERE me.project_id = ?
                ORDER BY ed.seq DESC
                """,
                (project_id,),
            ).fetchall()
        return [self._row_to_egress_decision(row) for row in rows]

    def _query_run_skill_usages(
        self,
        conn: sqlite3.Connection,
        project_id: str,
        *,
        envelope_id: str | None = None,
    ) -> list[RunSkillUsageRecord]:
        if envelope_id is not None:
            rows = conn.execute(
                """
                SELECT rsu.* FROM run_skill_usages rsu
                INNER JOIN mission_envelopes me ON me.id = rsu.envelope_id
                WHERE me.project_id = ? AND rsu.envelope_id = ?
                ORDER BY rsu.recorded_at DESC, rsu.id ASC
                """,
                (project_id, envelope_id),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT rsu.* FROM run_skill_usages rsu
                INNER JOIN mission_envelopes me ON me.id = rsu.envelope_id
                WHERE me.project_id = ?
                ORDER BY rsu.recorded_at DESC, rsu.id ASC
                """,
                (project_id,),
            ).fetchall()
        return [self._row_to_run_skill_usage(row) for row in rows]

    def list_proposal_attempts(
        self,
        project_id: str,
        *,
        envelope_id: str | None = None,
    ) -> list[ProposalAttemptRecord]:
        """Lista tentativas de proposta do projeto em ordem determinística."""
        with self.db.transaction() as conn:
            return self._query_proposal_attempts(conn, project_id, envelope_id=envelope_id)

    def list_egress_decisions(
        self,
        project_id: str,
        *,
        envelope_id: str | None = None,
    ) -> list[EgressDecision]:
        """Lista decisões de egresso (6.3) do projeto via ``mission_envelopes``."""
        with self.db.transaction() as conn:
            return self._query_egress_decisions(conn, project_id, envelope_id=envelope_id)

    def list_run_skill_usages(
        self,
        project_id: str,
        *,
        envelope_id: str | None = None,
    ) -> list[RunSkillUsageRecord]:
        """Lista usos versionados de skills do projeto via ``mission_envelopes``."""
        with self.db.transaction() as conn:
            return self._query_run_skill_usages(conn, project_id, envelope_id=envelope_id)
