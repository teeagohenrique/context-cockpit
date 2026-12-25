"""Mixin de integração de workspace e eventos."""

from __future__ import annotations

import json
import sqlite3
from typing import TYPE_CHECKING

from cockpit.domain.enums import IntegrationStatus
from cockpit.domain.models import (
    WorkspaceIntegrationEvent,
    WorkspaceIntegrationRecord,
)
from cockpit.repositories._errors import ConcurrentModificationError

if TYPE_CHECKING:
    from cockpit.repositories.database import Database


class WorkspaceIntegrationMixin:
    """Mixin de integração de workspace e eventos."""

    db: Database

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
