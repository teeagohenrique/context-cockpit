"""Mixin de memória de engenharia (Fase 2)."""

from __future__ import annotations

import json
import sqlite3
from typing import TYPE_CHECKING

from cockpit.domain.enums import (
    EngineeringMemoryType,
    MemoryReviewState,
    MemoryValidityStatus,
)
from cockpit.domain.models import (
    EngineeringMemoryEntry,
    EngineeringMemoryEvent,
    utc_now_iso,
)
from cockpit.repositories._errors import (
    ConcurrentModificationError,
    MissingEvidenceReferenceError,
)

if TYPE_CHECKING:
    from cockpit.repositories.database import Database


class EngineeringMemoryMixin:
    """Mixin de memória de engenharia (Fase 2)."""

    db: Database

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
