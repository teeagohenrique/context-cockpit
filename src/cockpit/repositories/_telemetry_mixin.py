"""Mixin de telemetria de propostas, egress e uso de skills."""

from __future__ import annotations

import json
import sqlite3
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from cockpit.repositories.database import Database
    from cockpit.services.egress_governance import EgressDecision
    from cockpit.services.observability_correlation import (
        ProposalAttemptRecord,
        RunSkillUsageRecord,
    )


class TelemetryMixin:
    """Mixin de telemetria de propostas, egress e uso de skills."""

    db: Database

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
