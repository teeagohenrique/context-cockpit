"""Mixin de pacotes, idempotência, outcomes e candidatos descobertos."""

from __future__ import annotations

import json
import sqlite3
from typing import TYPE_CHECKING, Literal

from cockpit.domain.enums import (
    CandidateStatus,
    ContextItemType,
    ContextSufficiency,
    IncludedLevel,
    LifecycleState,
    OutcomeResult,
    PackageStatus,
    PrecisionType,
    ReasonCode,
    RouteType,
    SelectionDecision,
)
from cockpit.domain.models import (
    ContextItem,
    ContextItemEvidence,
    Decision,
    DiscoveredCandidate,
    Evidence,
    Outcome,
    Package,
    PackageItem,
    utc_now_iso,
)

if TYPE_CHECKING:
    from cockpit.repositories.database import Database


class PackagesAndCandidatesMixin:
    """Mixin de pacotes, idempotência, outcomes e candidatos descobertos."""

    db: Database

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
