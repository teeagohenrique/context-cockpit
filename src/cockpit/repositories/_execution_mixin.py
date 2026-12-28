"""Mixin de execuções de missão e operações atômicas de claim/finalize/interrupt."""

from __future__ import annotations

import json
import sqlite3
from typing import TYPE_CHECKING, Any

from cockpit.domain.enums import (
    GovernanceVerdict,
    MissionEnvelopeStatus,
    PackageStatus,
    SnapshotHashStatus,
)
from cockpit.domain.models import (
    Evidence,
    MissionEnvelope,
    MissionEnvelopeTransition,
    MissionExecutionRecord,
    classify_interrupted_verdict,
    validate_and_split_execution_violations,
)
from cockpit.export.renderer import verify_snapshot_integrity
from cockpit.repositories._errors import ConcurrentModificationError, PackageIntegrityError

if TYPE_CHECKING:
    from cockpit.repositories.database import Database


class MissionExecutionMixin:
    """Mixin de execuções de missão e operações atômicas de claim/finalize/interrupt."""

    db: Database

    @staticmethod
    def _parse_execution_violations(raw_json: str) -> tuple[list[dict[str, Any]], bool]:
        """Desserializa ``violations_json`` e valida marcadores reservados do oráculo."""
        parsed = json.loads(raw_json)
        violations, oracle_paths = validate_and_split_execution_violations(parsed)
        return violations, bool(oracle_paths)

    @staticmethod
    def _row_to_mission_execution(row: sqlite3.Row) -> MissionExecutionRecord:
        violations, self_modified_oracle = MissionExecutionMixin._parse_execution_violations(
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
        expected_package_id: str | None = None,
        expected_package_content_hash: str | None = None,
    ) -> tuple[MissionEnvelope, MissionExecutionRecord]:
        if not expected_envelope_hash.strip():
            raise ValueError("expected_envelope_hash é obrigatório para claim atômico.")
        if expected_package_id is None and expected_package_content_hash is not None:
            raise ValueError(
                "expected_package_content_hash não pode ser informado sem expected_package_id."
            )
        now = transition.recorded_at
        with self.db.immediate_transaction() as conn:
            if expected_package_id is not None:
                pkg_id = expected_package_id.strip()
                if not pkg_id:
                    raise PackageIntegrityError(
                        "expected_package_id não pode ser vazio ou somente espaços."
                    )
                if (
                    not isinstance(expected_package_content_hash, str)
                    or not expected_package_content_hash.strip()
                ):
                    raise PackageIntegrityError(
                        "expected_package_content_hash é obrigatório quando há pacote vinculado."
                    )
                exp_pkg_hash = expected_package_content_hash.strip()
                pkg_row = conn.execute(
                    """
                    SELECT p.id, p.status, p.content_hash, p.snapshot_json
                    FROM packages p
                    INNER JOIN stages s ON s.id = p.stage_id
                    WHERE s.project_id = ? AND p.id = ?
                    """,
                    (record.project_id, pkg_id),
                ).fetchone()
                if pkg_row is None:
                    raise PackageIntegrityError(
                        f"Pacote vinculado {pkg_id!r} não encontrado no projeto {record.project_id!r}."
                    )
                if pkg_row["status"] != PackageStatus.APPROVED.value:
                    raise PackageIntegrityError(
                        f"Pacote vinculado {pkg_id!r} não está em status APPROVED ({pkg_row['status']!r})."
                    )
                stored_pkg_hash = (
                    pkg_row["content_hash"].strip()
                    if isinstance(pkg_row["content_hash"], str)
                    else ""
                )
                if not stored_pkg_hash or stored_pkg_hash != exp_pkg_hash:
                    raise PackageIntegrityError(
                        f"content_hash do pacote {pkg_id!r} diverge do hash esperado no claim atômico."
                    )
                try:
                    snapshot = json.loads(pkg_row["snapshot_json"])
                except Exception as exc:
                    raise PackageIntegrityError(
                        f"snapshot_json inválido no pacote vinculado {pkg_id!r}."
                    ) from exc
                if not isinstance(snapshot, dict):
                    raise PackageIntegrityError(
                        f"snapshot do pacote vinculado {pkg_id!r} deve ser um objeto JSON."
                    )
                if snapshot.get("content_hash") != exp_pkg_hash:
                    raise PackageIntegrityError(
                        f"snapshot.content_hash do pacote {pkg_id!r} diverge do hash esperado."
                    )
                if verify_snapshot_integrity(snapshot) != SnapshotHashStatus.VALID:
                    raise PackageIntegrityError(
                        f"Snapshot do pacote vinculado {pkg_id!r} falhou na verificação de integridade."
                    )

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
