"""Mixin de envelopes de missão e planejamento controlado (GoalPlan)."""

from __future__ import annotations

import json
import sqlite3
from typing import TYPE_CHECKING

from cockpit.domain.enums import (
    GoalPlanStatus,
    MissionEnvelopeStatus,
    PlanningVerdict,
)
from cockpit.domain.models import (
    GoalBudget,
    GoalPlan,
    GoalPlanStep,
    MissionEnvelope,
    MissionEnvelopeTransition,
    utc_now_iso,
)
from cockpit.repositories._errors import (
    ConcurrentModificationError,
    GoalBudgetExhaustedError,
)

if TYPE_CHECKING:
    from cockpit.repositories.database import Database


class PlannerAndEnvelopesMixin:
    """Mixin de envelopes de missão e planejamento controlado (GoalPlan)."""

    db: Database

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

    def create_followup_mission_envelope(
        self,
        *,
        source_envelope_id: str,
        expected_source_status: MissionEnvelopeStatus,
        new_envelope: MissionEnvelope,
        new_initial_transition: MissionEnvelopeTransition,
    ) -> MissionEnvelope:
        """Persiste envelope de follow-up pós-execução (``COMPLETED``/``INTERRUPTED``) sem mutar a origem."""
        if expected_source_status not in (
            MissionEnvelopeStatus.COMPLETED,
            MissionEnvelopeStatus.INTERRUPTED,
        ):
            raise ValueError(
                f"Status de origem inválido para follow-up: {expected_source_status.value!r}."
            )

        contract_json = self._serialize_envelope_contract(new_envelope)
        with self.db.immediate_transaction() as conn:
            row = conn.execute(
                """
                SELECT status, mission_id, project_id, envelope_version
                FROM mission_envelopes
                WHERE id = ?
                """,
                (source_envelope_id,),
            ).fetchone()
            if row is None:
                raise ConcurrentModificationError(
                    f"MissionEnvelope de origem {source_envelope_id!r} não encontrado."
                )
            if row["status"] != expected_source_status.value or row["status"] not in (
                MissionEnvelopeStatus.COMPLETED.value,
                MissionEnvelopeStatus.INTERRUPTED.value,
            ):
                raise ConcurrentModificationError(
                    f"MissionEnvelope {source_envelope_id!r} em status {row['status']!r} "
                    f"diverge de {expected_source_status.value!r}."
                )

            if new_envelope.mission_id != row["mission_id"]:
                raise ValueError("new_envelope.mission_id diverge do envelope de origem.")
            if new_envelope.project_id != row["project_id"]:
                raise ValueError("new_envelope.project_id diverge do envelope de origem.")
            if new_envelope.envelope_version != int(row["envelope_version"]) + 1:
                raise ValueError("new_envelope.envelope_version deve ser source.envelope_version + 1.")
            if new_envelope.supersedes_envelope_id != source_envelope_id:
                raise ValueError("new_envelope.supersedes_envelope_id deve apontar para a origem.")
            if new_envelope.status != MissionEnvelopeStatus.DRAFT:
                raise ValueError("new_envelope deve nascer em status DRAFT.")
            if type(new_envelope.retry_budget) is not int or new_envelope.retry_budget != 0:
                raise ValueError("new_envelope.retry_budget deve ser exatamente 0.")
            if (
                new_envelope.authorized_by is not None
                or new_envelope.authorized_at is not None
                or new_envelope.authorization_ref is not None
            ):
                raise ValueError("new_envelope não pode nascer com campos de autorização preenchidos.")
            if (
                not isinstance(new_envelope.prior_verification_ref, str)
                or not new_envelope.prior_verification_ref.strip()
            ):
                raise ValueError("new_envelope.prior_verification_ref é obrigatório e não pode ser vazio.")
            if not new_envelope.envelope_hash or new_envelope.envelope_hash != new_envelope.compute_envelope_hash():
                raise ValueError("new_envelope.envelope_hash deve corresponder a new_envelope.compute_envelope_hash().")
            if new_initial_transition.envelope_id != new_envelope.id:
                raise ValueError("new_initial_transition.envelope_id deve corresponder a new_envelope.id.")
            if new_initial_transition.from_status is not None:
                raise ValueError("new_initial_transition.from_status deve ser None.")
            if new_initial_transition.to_status != MissionEnvelopeStatus.DRAFT:
                raise ValueError("new_initial_transition.to_status deve ser DRAFT.")
            if (
                not isinstance(new_initial_transition.actor, str)
                or not new_initial_transition.actor.strip()
            ):
                raise ValueError("new_initial_transition.actor é obrigatório e não pode ser vazio.")

            newer_exists = conn.execute(
                """
                SELECT 1 FROM mission_envelopes
                WHERE mission_id = ? AND envelope_version > ?
                LIMIT 1
                """,
                (row["mission_id"], int(row["envelope_version"])),
            ).fetchone()
            if newer_exists is not None:
                raise ConcurrentModificationError(
                    f"Já existe versão posterior para a missão {row['mission_id']!r}."
                )

            child_exists = conn.execute(
                """
                SELECT 1 FROM mission_envelopes
                WHERE supersedes_envelope_id = ?
                LIMIT 1
                """,
                (source_envelope_id,),
            ).fetchone()
            if child_exists is not None:
                raise ConcurrentModificationError(
                    f"MissionEnvelope {source_envelope_id!r} já possui follow-up registrado."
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
