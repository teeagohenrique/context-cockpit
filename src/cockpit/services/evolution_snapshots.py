"""Serviço determinístico de Snapshots de Evolução e Comparação (Etapa 4B)."""

from __future__ import annotations

from typing import Any

from cockpit.domain.enums import (
    IntegrationStatus,
    LifecycleState,
    MemoryValidityStatus,
    MissionEnvelopeStatus,
)
from cockpit.domain.models import (
    Decision,
    EngineeringMemoryEntry,
    EvolutionComparison,
    EvolutionSnapshot,
    GoalPlan,
    MissionEnvelope,
    MissionExecutionRecord,
    WorkspaceIntegrationRecord,
)
from cockpit.domain.security import detect_secrets
from cockpit.repositories.store import CockpitRepository
from cockpit.services.egress_governance import EgressDecision
from cockpit.services.observability_correlation import (
    ProposalAttemptRecord,
    RunSkillUsageRecord,
)
from cockpit.services.observability_summary import compute_observability_summary


class EvolutionSnapshotError(ValueError):
    """Erro base para captura e comparação de snapshots de evolução."""


class SnapshotNotFoundError(EvolutionSnapshotError):
    """Projeto ou snapshot não encontrado."""


class SnapshotValidationError(EvolutionSnapshotError):
    """Parâmetros inválidos (ex.: captured_by vazio ou from_id == to_id)."""


class SnapshotScopeError(EvolutionSnapshotError):
    """Tentativa de acessar ou comparar snapshot de outro projeto."""


class SnapshotIntegrityError(EvolutionSnapshotError):
    """Divergência de ``snapshot_hash`` detectada."""


def _compute_metrics(
    decisions: list[Decision],
    memories: list[EngineeringMemoryEntry],
    plans: list[GoalPlan],
    envelopes: list[MissionEnvelope],
    executions: list[MissionExecutionRecord],
    integrations: list[WorkspaceIntegrationRecord],
    attempts: list[ProposalAttemptRecord] | None = None,
    egress_decisions: list[EgressDecision] | None = None,
    skill_usages: list[RunSkillUsageRecord] | None = None,
    *,
    project_id: str = "",
) -> dict[str, int]:
    obs = compute_observability_summary(
        project_id=project_id,
        attempts=attempts or [],
        egress_decisions=egress_decisions or [],
        executions=executions,
        integrations=integrations,
        skill_usages=skill_usages or [],
    )
    return {
        "decisions_total": len(decisions),
        "decisions_approved": sum(
            1 for d in decisions if d.lifecycle_state == LifecycleState.APPROVED
        ),
        "decisions_revoked": sum(
            1 for d in decisions if d.lifecycle_state == LifecycleState.REVOKED
        ),
        "memories_total": len(memories),
        "memories_active": sum(
            1 for m in memories if m.validity_status == MemoryValidityStatus.ACTIVE
        ),
        "memories_candidate": sum(
            1 for m in memories if m.validity_status == MemoryValidityStatus.CANDIDATE
        ),
        "memories_stale_or_retired": sum(
            1
            for m in memories
            if m.validity_status
            in {
                MemoryValidityStatus.STALE,
                MemoryValidityStatus.SUPERSEDED,
                MemoryValidityStatus.RETIRED,
            }
        ),
        "plans_total": len(plans),
        "envelopes_total": len(envelopes),
        "envelopes_authorized": sum(
            1 for e in envelopes if e.status == MissionEnvelopeStatus.AUTHORIZED
        ),
        "executions_total": len(executions),
        "executions_completed": sum(
            1 for x in executions if x.final_status == MissionEnvelopeStatus.COMPLETED
        ),
        "executions_interrupted": sum(
            1 for x in executions if x.final_status == MissionEnvelopeStatus.INTERRUPTED
        ),
        "integrations_total": len(integrations),
        "integrations_applied": sum(
            1 for i in integrations if i.status == IntegrationStatus.APPLIED
        ),
        "integrations_rejected": sum(
            1 for i in integrations if i.status == IntegrationStatus.REJECTED
        ),
        "integrations_drift_blocked": sum(
            1 for i in integrations if i.status == IntegrationStatus.DRIFT_BLOCKED
        ),
        "integrations_outcome_unknown": sum(
            1 for i in integrations if i.status == IntegrationStatus.OUTCOME_UNKNOWN
        ),
        "attempts_total": obs.attempts_total,
        "attempts_attempt_1_eligible": obs.attempts_attempt_1_eligible,
        "attempts_attempt_1_valid": obs.attempts_attempt_1_valid,
        "egress_allowed_total": obs.egress_allowed_count,
        "egress_denied_total": obs.egress_denied_count,
        "egress_orphan_post_egress_total": obs.egress_orphan_post_egress_count,
        "exec_correlated_total": obs.exec_correlated_count,
        "exec_uncorrelated_direct_total": obs.exec_uncorrelated_direct_count,
        "exec_legacy_pre_020_total": obs.exec_legacy_pre_020_count,
        "skill_usages_total": obs.skill_usage_count,
    }


def _build_canonical_state(
    decisions: list[Decision],
    memories: list[EngineeringMemoryEntry],
    plans: list[GoalPlan],
    envelopes: list[MissionEnvelope],
    executions: list[MissionExecutionRecord],
    integrations: list[WorkspaceIntegrationRecord],
    attempts: list[ProposalAttemptRecord] | None = None,
    egress_decisions: list[EgressDecision] | None = None,
    skill_usages: list[RunSkillUsageRecord] | None = None,
) -> dict[str, list[dict[str, Any]]]:
    """Extrai apenas metadados/IDs/status (nunca stdout, stderr ou diff_text bruto)."""
    return {
        "decisions": [
            {
                "id": d.id,
                "lifecycle_state": d.lifecycle_state.value,
                "verification_state": d.verification_state.value,
                "mandatory": d.mandatory,
            }
            for d in sorted(decisions, key=lambda x: x.id)
        ],
        "engineering_memories": [
            {
                "id": m.id,
                "memory_type": m.memory_type.value,
                "validity_status": m.validity_status.value,
                "review_state": m.review_state.value,
                "version": m.version,
                "content_hash": m.content_hash or None,
                "transient_env_failure": m.transient_env_failure,
            }
            for m in sorted(memories, key=lambda x: (x.id, x.version))
        ],
        "goal_plans": [
            {
                "id": p.id,
                "goal_id": p.goal_id,
                "planning_verdict": p.planning_verdict.value,
                "status": p.status.value,
                "missions_created_count": p.budget.missions_created_count,
                "retries_used_count": p.budget.retries_used_count,
            }
            for p in sorted(plans, key=lambda x: x.id)
        ],
        "mission_envelopes": [
            {
                "id": e.id,
                "mission_id": e.mission_id,
                "envelope_version": e.envelope_version,
                "envelope_hash": e.envelope_hash or None,
                "status": e.status.value,
                "planning_verdict": e.planning_verdict.value,
            }
            for e in sorted(envelopes, key=lambda x: (x.id, x.envelope_version))
        ],
        "mission_executions": [
            {
                "id": x.id,
                "mission_id": x.mission_id,
                "envelope_id": x.envelope_id,
                "final_status": x.final_status.value,
                "termination_state": x.termination_state,
                "scope_allowed": x.scope_allowed,
                "patch_discarded": x.patch_discarded,
                "timed_out": x.timed_out,
                "evidence_count": len(x.evidence_ids),
            }
            for x in sorted(executions, key=lambda item: item.id)
        ],
        "workspace_integrations": [
            {
                "id": i.id,
                "execution_id": i.execution_id,
                "status": i.status.value,
                "patch_hash": i.patch_hash or None,
                "expected_base_commit_sha": i.expected_base_commit_sha,
                "observed_head_sha": i.observed_head_sha,
            }
            for i in sorted(integrations, key=lambda item: item.id)
        ],
        "proposal_attempts": [
            {
                "attempt_id": a.attempt_id,
                "trace_id": a.trace_id,
                "envelope_id": a.envelope_id,
                "attempt_number": a.attempt_number,
                "outcome_status": a.outcome_status.value,
                "duration_source": a.duration_source.value,
                "tokens_source": a.tokens_source.value,
                "cost_source": a.cost_source.value,
                "ndjson_step_count": a.ndjson_step_count,
            }
            for a in sorted(attempts or [], key=lambda item: item.attempt_id)
        ],
        "egress_decisions": [
            {
                "decision_id": d.decision_id,
                "envelope_id": d.envelope_id,
                "mode": d.mode.value,
                "allowed": d.allowed,
                "reason_code": d.reason_code,
                "execution_ref": d.execution_ref,
            }
            for d in sorted(egress_decisions or [], key=lambda item: item.decision_id)
        ],
        "run_skill_usages": [
            {
                "id": u.id,
                "trace_id": u.trace_id,
                "envelope_id": u.envelope_id,
                "attempt_id": u.attempt_id,
                "execution_id": u.execution_id,
                "skill_id": u.skill_id,
                "skill_commit_sha": u.skill_commit_sha,
                "skill_content_hash": u.skill_content_hash,
                "usage_source": u.usage_source.value,
            }
            for u in sorted(skill_usages or [], key=lambda item: item.id)
        ],
    }


class EvolutionSnapshotService:
    """Captura snapshots imutáveis de projeto e realiza comparação determinística (sem LLM)."""

    def __init__(self, repo: CockpitRepository) -> None:
        self.repo = repo

    def capture_snapshot(
        self,
        project_id: str,
        *,
        actor: str,
        label: str = "",
        notes: str = "",
    ) -> EvolutionSnapshot:
        """Captura todas as 6 dimensões em visão transacional única com versão atômica."""
        if not actor.strip() or "\x00" in actor:
            raise SnapshotValidationError("actor obrigatório e sem byte NUL.")
        if "\x00" in label or "\x00" in notes:
            raise SnapshotValidationError("label e notes não podem conter byte NUL.")
        findings = detect_secrets(
            {"actor": actor, "label": label, "notes": notes},
            field_path="evolution_snapshot",
        )
        if findings:
            rules = ", ".join(sorted({f"{f.rule_name}@{f.field_path}" for f in findings}))
            raise SnapshotValidationError(
                f"Segredo detectado em metadados do snapshot ({rules}); captura bloqueada."
            )

        def _builder(
            version: int,
            decisions: list[Decision],
            memories: list[EngineeringMemoryEntry],
            plans: list[GoalPlan],
            envelopes: list[MissionEnvelope],
            executions: list[MissionExecutionRecord],
            integrations: list[WorkspaceIntegrationRecord],
            attempts: list[ProposalAttemptRecord],
            egress_decisions: list[EgressDecision],
            skill_usages: list[RunSkillUsageRecord],
        ) -> EvolutionSnapshot:
            metrics = _compute_metrics(
                decisions,
                memories,
                plans,
                envelopes,
                executions,
                integrations,
                attempts,
                egress_decisions,
                skill_usages,
                project_id=project_id,
            )
            state = _build_canonical_state(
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
            snap = EvolutionSnapshot(
                project_id=project_id,
                version=version,
                label=label.strip(),
                notes=notes.strip(),
                actor=actor.strip(),
                metrics=metrics,
                state=state,
            )
            return snap.model_copy(update={"snapshot_hash": snap.compute_snapshot_hash()})

        try:
            return self.repo.capture_evolution_snapshot_atomic(project_id, _builder)
        except KeyError as exc:
            raise SnapshotNotFoundError(f"Projeto {project_id!r} não encontrado.") from exc

    def list_snapshots(self, project_id: str) -> list[EvolutionSnapshot]:
        if self.repo.get_project(project_id) is None:
            raise SnapshotNotFoundError(f"Projeto {project_id!r} não encontrado.")
        return self.repo.list_evolution_snapshots(project_id)

    def verify_snapshot(self, snapshot_id: str) -> EvolutionSnapshot:
        try:
            snap = self.repo.get_evolution_snapshot(snapshot_id)
        except ValueError as exc:
            raise SnapshotIntegrityError(
                f"Integridade comprometida: metrics_json inválido em {snapshot_id!r}."
            ) from exc
        if snap is None:
            raise SnapshotNotFoundError(f"Snapshot {snapshot_id!r} não encontrado.")
        if not snap.verify_integrity():
            raise SnapshotIntegrityError(
                f"Integridade comprometida: snapshot_hash de {snap.id} diverge do conteúdo."
            )
        return snap

    def compare_snapshots(
        self,
        project_id: str,
        from_snapshot_id: str,
        to_snapshot_id: str,
    ) -> EvolutionComparison:
        """Compara dois snapshots do mesmo projeto de forma determinística e semântica."""
        if self.repo.get_project(project_id) is None:
            raise SnapshotNotFoundError(f"Projeto {project_id!r} não encontrado.")
        if from_snapshot_id == to_snapshot_id:
            raise SnapshotValidationError("Selecione dois snapshots distintos para comparar.")

        from_snap = self.verify_snapshot(from_snapshot_id)
        to_snap = self.verify_snapshot(to_snapshot_id)

        if from_snap.project_id != project_id or to_snap.project_id != project_id:
            raise SnapshotScopeError(
                "Snapshots pertencem a outro projeto; comparação cruzada proibida."
            )

        for snap_label, snap in (("from_snapshot", from_snap), ("to_snapshot", to_snap)):
            for metric_key, metric_val in snap.metrics.items():
                if not isinstance(metric_val, int) or isinstance(metric_val, bool):
                    raise SnapshotIntegrityError(
                        f"Métrica inválida em {snap_label} ({snap.id}): "
                        f"{metric_key}={metric_val!r}."
                    )

        common_metric_keys = sorted(set(from_snap.metrics) & set(to_snap.metrics))
        uncomparable_metric_keys = sorted(set(from_snap.metrics) ^ set(to_snap.metrics))
        summary_deltas = {
            k: to_snap.metrics[k] - from_snap.metrics[k]
            for k in common_metric_keys
        }

        dimension_keys = (
            "decisions",
            "engineering_memories",
            "goal_plans",
            "mission_envelopes",
            "mission_executions",
            "workspace_integrations",
            "proposal_attempts",
            "egress_decisions",
            "run_skill_usages",
        )
        dimensions = {
            dim: self._diff_dimension(
                from_snap.state[dim],
                to_snap.state[dim],
            )
            for dim in dimension_keys
            if dim in from_snap.state and dim in to_snap.state
        }

        decisions_changed = self._diff_decisions(
            from_snap.state.get("decisions", []),
            to_snap.state.get("decisions", []),
        )
        memories_changed = self._diff_memories(
            from_snap.state.get("engineering_memories", []),
            to_snap.state.get("engineering_memories", []),
        )
        exec_int_changed = self._diff_executions_and_integrations(
            from_snap.state.get("mission_executions", []),
            to_snap.state.get("mission_executions", []),
            from_snap.state.get("workspace_integrations", []),
            to_snap.state.get("workspace_integrations", []),
        )

        improvements: list[str] = []
        regressions: list[str] = []

        if decisions_changed["newly_approved"]:
            improvements.append(
                f"Decisões aprovadas: {', '.join(decisions_changed['newly_approved'])}"
            )
        if decisions_changed["revoked_or_invalidated"]:
            regressions.append(
                f"Decisões revogadas/invalidadas: {', '.join(decisions_changed['revoked_or_invalidated'])}"
            )

        if memories_changed["newly_active"]:
            improvements.append(
                f"Memórias promovidas a ACTIVE: {', '.join(memories_changed['newly_active'])}"
            )
        if memories_changed["lost_validity"]:
            regressions.append(
                f"Memórias que perderam validade: {', '.join(memories_changed['lost_validity'])}"
            )

        if exec_int_changed["completed"]:
            improvements.append(
                f"Execuções concluídas: {', '.join(exec_int_changed['completed'])}"
            )
        if exec_int_changed["applied"]:
            improvements.append(
                f"Patches aplicados na working tree: {', '.join(exec_int_changed['applied'])}"
            )
        if exec_int_changed["interrupted"]:
            regressions.append(
                f"Execuções interrompidas: {', '.join(exec_int_changed['interrupted'])}"
            )
        for key, label in (
            ("rejected", "Integrações rejeitadas"),
            ("drift_blocked", "Integrações bloqueadas por deriva"),
            ("outcome_unknown", "Integrações com resultado incerto"),
            ("apply_failed", "Falhas na aplicação de patch"),
        ):
            if exec_int_changed[key]:
                regressions.append(f"{label}: {', '.join(exec_int_changed[key])}")

        return EvolutionComparison(
            project_id=project_id,
            from_snapshot_id=from_snap.id,
            to_snapshot_id=to_snap.id,
            from_version=from_snap.version,
            to_version=to_snap.version,
            summary_deltas=summary_deltas,
            uncomparable_metric_keys=uncomparable_metric_keys,
            dimensions=dimensions,
            improvements=improvements,
            regressions=regressions,
        )

    @staticmethod
    def _diff_dimension(
        before: list[dict[str, Any]], after: list[dict[str, Any]]
    ) -> dict[str, list[Any]]:
        def _item_id(item: dict[str, Any]) -> str:
            return str(item.get("id") or item.get("attempt_id") or item.get("decision_id"))

        b_map = {_item_id(item): item for item in before}
        a_map = {_item_id(item): item for item in after}
        added = sorted(set(a_map) - set(b_map))
        removed = sorted(set(b_map) - set(a_map))
        changed = [
            {"id": item_id, "before": b_map[item_id], "after": a_map[item_id]}
            for item_id in sorted(set(a_map) & set(b_map))
            if a_map[item_id] != b_map[item_id]
        ]
        return {"added": added, "removed": removed, "changed": changed}

    @staticmethod
    def _diff_decisions(
        before: list[dict[str, Any]], after: list[dict[str, Any]]
    ) -> dict[str, list[str]]:
        b_map = {d["id"]: d for d in before}
        a_map = {d["id"]: d for d in after}
        added = sorted(set(a_map) - set(b_map))
        removed = sorted(set(b_map) - set(a_map))
        newly_approved: list[str] = []
        revoked_or_invalidated: list[str] = []
        metadata_only: list[str] = []

        for did in sorted(a_map):
            a_state = a_map[did]["lifecycle_state"]
            b_state = b_map[did]["lifecycle_state"] if did in b_map else None
            if a_state == LifecycleState.APPROVED.value and b_state != LifecycleState.APPROVED.value:
                newly_approved.append(did)
            elif (
                a_state in {LifecycleState.REVOKED.value, LifecycleState.SUPERSEDED.value}
                and b_state != a_state
            ):
                revoked_or_invalidated.append(did)
            elif did in b_map and a_map[did] != b_map[did]:
                metadata_only.append(did)

        return {
            "added": added,
            "removed": removed,
            "newly_approved": newly_approved,
            "revoked_or_invalidated": revoked_or_invalidated,
            "metadata_only": metadata_only,
        }

    @staticmethod
    def _diff_memories(
        before: list[dict[str, Any]], after: list[dict[str, Any]]
    ) -> dict[str, list[str]]:
        b_map = {m["id"]: m for m in before}
        a_map = {m["id"]: m for m in after}
        added = sorted(set(a_map) - set(b_map))
        removed = sorted(set(b_map) - set(a_map))
        newly_active: list[str] = []
        newly_candidate: list[str] = []
        lost_validity: list[str] = []
        metadata_only: list[str] = []

        invalid_states = {
            MemoryValidityStatus.STALE.value,
            MemoryValidityStatus.RETIRED.value,
            MemoryValidityStatus.SUPERSEDED.value,
        }
        for mid in sorted(a_map):
            a_val = a_map[mid]["validity_status"]
            b_val = b_map[mid]["validity_status"] if mid in b_map else None
            if a_val == MemoryValidityStatus.ACTIVE.value and b_val != MemoryValidityStatus.ACTIVE.value:
                newly_active.append(mid)
            elif (
                a_val == MemoryValidityStatus.CANDIDATE.value
                and b_val != MemoryValidityStatus.CANDIDATE.value
            ):
                newly_candidate.append(mid)
            elif a_val in invalid_states and b_val != a_val:
                lost_validity.append(mid)
            elif mid in b_map and a_map[mid] != b_map[mid]:
                metadata_only.append(mid)

        return {
            "added": added,
            "removed": removed,
            "newly_active": newly_active,
            "newly_candidate": newly_candidate,
            "lost_validity": lost_validity,
            "metadata_only": metadata_only,
        }

    @staticmethod
    def _diff_executions_and_integrations(
        before_execs: list[dict[str, Any]],
        after_execs: list[dict[str, Any]],
        before_ints: list[dict[str, Any]],
        after_ints: list[dict[str, Any]],
    ) -> dict[str, list[str]]:
        be_map = {e["id"]: e for e in before_execs}
        ae_map = {e["id"]: e for e in after_execs}
        completed: list[str] = []
        interrupted: list[str] = []
        for eid in sorted(ae_map):
            a_st = ae_map[eid]["final_status"]
            b_st = be_map[eid]["final_status"] if eid in be_map else None
            if a_st == MissionEnvelopeStatus.COMPLETED.value and b_st != a_st:
                completed.append(eid)
            elif a_st == MissionEnvelopeStatus.INTERRUPTED.value and b_st != a_st:
                interrupted.append(eid)

        bi_map = {i["id"]: i for i in before_ints}
        ai_map = {i["id"]: i for i in after_ints}
        applied: list[str] = []
        rejected: list[str] = []
        drift_blocked: list[str] = []
        outcome_unknown: list[str] = []
        apply_failed: list[str] = []

        for iid in sorted(ai_map):
            a_st = ai_map[iid]["status"]
            b_st = bi_map[iid]["status"] if iid in bi_map else None
            if a_st == b_st:
                continue
            if a_st == IntegrationStatus.APPLIED.value:
                applied.append(iid)
            elif a_st == IntegrationStatus.REJECTED.value:
                rejected.append(iid)
            elif a_st == IntegrationStatus.DRIFT_BLOCKED.value:
                drift_blocked.append(iid)
            elif a_st == IntegrationStatus.OUTCOME_UNKNOWN.value:
                outcome_unknown.append(iid)
            elif a_st == IntegrationStatus.APPLY_FAILED.value:
                apply_failed.append(iid)

        return {
            "completed": completed,
            "interrupted": interrupted,
            "applied": applied,
            "rejected": rejected,
            "drift_blocked": drift_blocked,
            "outcome_unknown": outcome_unknown,
            "apply_failed": apply_failed,
        }
