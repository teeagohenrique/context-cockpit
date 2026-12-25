"""Mixin de snapshots de evolução e decisões de recomendação."""

from __future__ import annotations

import json
import sqlite3
from typing import TYPE_CHECKING, Any

from cockpit.domain.enums import (
    RecommendationActionKind,
    RecommendationDecisionType,
)
from cockpit.domain.models import (
    EvolutionSnapshot,
    GoalPlan,
    MissionEnvelope,
    MissionEnvelopeTransition,
    RecommendationDecisionRecord,
)

if TYPE_CHECKING:
    from cockpit.repositories.database import Database


class EvolutionAndSignalsMixin:
    """Mixin de snapshots de evolução e decisões de recomendação."""

    db: Database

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
