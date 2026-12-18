"""Motor determinístico de Sinais Operacionais e Recomendações Governadas (Etapa 4C)."""

from __future__ import annotations

import sqlite3
from typing import Any

from cockpit.domain.enums import (
    IntegrationStatus,
    LifecycleState,
    MemoryReviewState,
    MemoryValidityStatus,
    MissionEnvelopeStatus,
    RecommendationActionKind,
    RecommendationDecisionType,
    SignalCategory,
    SignalConfidence,
    SignalSeverity,
)
from cockpit.domain.models import (
    OperationalRecommendation,
    OperationalSignal,
    PlannedStepSpec,
    ProjectSignalsReport,
    RecommendationDecisionRecord,
)
from cockpit.domain.security import compute_content_hash, detect_secrets
from cockpit.repositories.store import CockpitRepository, GoalBudgetExhaustedError
from cockpit.services.evolution_snapshots import (
    EvolutionSnapshotError,
    EvolutionSnapshotService,
)
from cockpit.services.observability_correlation import AttemptOutcomeStatus
from cockpit.services.observability_summary import compute_observability_summary
from cockpit.services.planner import (
    ControlledPlannerService,
    PlanningBudgetError,
    PlanningError,
    PlanningValidationError,
)


class OperationalSignalError(ValueError):
    """Erro base para análise de sinais operacionais e decisões sobre recomendações."""


class SignalNotFoundError(OperationalSignalError):
    """Projeto ou recomendação não encontrada."""


class SignalValidationError(OperationalSignalError):
    """Erro de validação ou segredo detectado."""


class SignalConflictError(OperationalSignalError):
    """Conflito de estado (ex.: recomendação já decidida terminalmente ou orçamento esgotado)."""


def _stable_id(prefix: str, payload: dict[str, Any]) -> str:
    digest = compute_content_hash(payload).split(":", 1)[1][:16]
    return f"{prefix}_{digest}"


class OperationalSignalService:
    """Deriva sinais operacionais determinísticos e governa decisões humanas sobre recomendações."""

    def __init__(self, repo: CockpitRepository) -> None:
        self.repo = repo
        self._snapshot_svc = EvolutionSnapshotService(repo)
        self._planner_svc = ControlledPlannerService(repo)

    def analyze_project(self, project_id: str) -> ProjectSignalsReport:
        """Analisa o projeto de forma determinística (sem LLM, sem mutações e sem outputs brutos)."""
        if self.repo.get_project(project_id) is None:
            raise SignalNotFoundError(f"Projeto {project_id!r} não encontrado.")

        decisions = self.repo.list_decisions(project_id)
        memories = self.repo.list_engineering_memories(project_id)
        plans = self.repo.list_goal_plans(project_id)
        envelopes = self.repo.list_mission_envelopes(project_id)
        executions = self.repo.list_mission_executions(project_id)
        integrations = self.repo.list_workspace_integrations(project_id)
        snapshots = self.repo.list_evolution_snapshots(project_id)
        history = self.repo.list_recommendation_decisions(project_id)
        attempts = self.repo.list_proposal_attempts(project_id)
        egress_decisions = self.repo.list_egress_decisions(project_id)
        skill_usages = self.repo.list_run_skill_usages(project_id)

        obs_summary = compute_observability_summary(
            project_id=project_id,
            attempts=attempts,
            egress_decisions=egress_decisions,
            executions=executions,
            integrations=integrations,
            skill_usages=skill_usages,
        )

        coverage = {
            "decisions_evaluated": len(decisions),
            "memories_evaluated": len(memories),
            "plans_evaluated": len(plans),
            "envelopes_evaluated": len(envelopes),
            "executions_evaluated": len(executions),
            "integrations_evaluated": len(integrations),
            "snapshots_evaluated": len(snapshots),
            "proposal_attempts_evaluated": len(attempts),
            "egress_decisions_evaluated": len(egress_decisions),
            "skill_usages_evaluated": len(skill_usages),
        }

        signals: list[OperationalSignal] = []
        recommendations: list[OperationalRecommendation] = []

        latest_by_key: dict[str, RecommendationDecisionRecord] = {}
        for rec_dec in history:
            if rec_dec.recommendation_key not in latest_by_key:
                latest_by_key[rec_dec.recommendation_key] = rec_dec

        def _attach_signal_and_rec(
            *,
            signal_code: str,
            category: SignalCategory,
            severity: SignalSeverity,
            title: str,
            explanation: str,
            frequency: int,
            recurrence: int,
            impact: str,
            confidence: SignalConfidence,
            related_ids: list[str],
            action_kind: RecommendationActionKind | None = None,
            proposed_title: str = "",
            proposed_objective: str = "",
            proposed_steps: list[dict[str, Any]] | None = None,
            target_area: str = "evolution",
        ) -> None:
            sorted_ids = sorted(set(related_ids))
            sig_id = _stable_id(
                "sig",
                {"project_id": project_id, "signal_code": signal_code, "related_ids": sorted_ids},
            )
            signals.append(
                OperationalSignal(
                    signal_id=sig_id,
                    signal_code=signal_code,
                    category=category,
                    severity=severity,
                    title=title,
                    explanation=explanation,
                    frequency=frequency,
                    recurrence=recurrence,
                    impact=impact,
                    confidence=confidence,
                    related_ids=sorted_ids,
                )
            )
            if action_kind is not None:
                rec_key = _stable_id(
                    "rec",
                    {
                        "project_id": project_id,
                        "action_kind": action_kind.value,
                        "signal_code": signal_code,
                        "related_ids": sorted_ids,
                    },
                )
                prev = latest_by_key.get(rec_key)
                recommendations.append(
                    OperationalRecommendation(
                        recommendation_key=rec_key,
                        signal_id=sig_id,
                        signal_code=signal_code,
                        action_kind=action_kind,
                        proposed_title=proposed_title,
                        proposed_objective=proposed_objective,
                        proposed_steps=proposed_steps or [],
                        target_area=target_area,
                        related_ids=sorted_ids,
                        current_decision=prev.decision if prev else None,
                        decided_by=prev.actor if prev else None,
                        decision_rationale=prev.rationale if prev else None,
                        created_plan_id=prev.created_plan_id if prev else None,
                        decided_at=prev.recorded_at if prev else None,
                    )
                )

        # 1. Integrações bloqueadas ou com resultado incerto
        blocked_ints = [
            i
            for i in integrations
            if i.status
            in {
                IntegrationStatus.OUTCOME_UNKNOWN,
                IntegrationStatus.APPLY_FAILED,
                IntegrationStatus.DRIFT_BLOCKED,
            }
        ]
        if blocked_ints:
            _attach_signal_and_rec(
                signal_code="integration_blocked_or_uncertain",
                category=SignalCategory.REQUIRED_WORK,
                severity=SignalSeverity.HIGH,
                title="Integrações bloqueadas ou com resultado incerto",
                explanation=(
                    "Existem integrações no repositório principal em estado outcome_unknown, "
                    "apply_failed ou drift_blocked exigindo reconciliação ou decisão humana."
                ),
                frequency=len(blocked_ints),
                recurrence=len({i.execution_id for i in blocked_ints}),
                impact="Bloqueia aplicação segura de patches na working tree.",
                confidence=SignalConfidence.FACTUAL,
                related_ids=[i.id for i in blocked_ints],
                action_kind=RecommendationActionKind.RECONCILE_INTEGRATION,
                proposed_title="Reconciliar integrações pendentes na Execução",
                proposed_objective=(
                    "Inspecionar estado do repositório e reconciliar integrações bloqueadas."
                ),
                target_area="execution",
            )

        # 2. Execuções interrompidas, timeouts ou violações de escopo
        failed_execs = [
            x
            for x in executions
            if x.final_status == MissionEnvelopeStatus.INTERRUPTED
            or x.timed_out
            or not x.scope_allowed
            or x.patch_discarded
        ]
        if failed_execs:
            has_scope_violation = any(not x.scope_allowed for x in failed_execs)
            distinct_envelopes = len({x.envelope_id for x in failed_execs})
            _attach_signal_and_rec(
                signal_code="execution_failures_or_scope_violations",
                category=(
                    SignalCategory.REQUIRED_WORK
                    if has_scope_violation or len(failed_execs) >= 2
                    else SignalCategory.MONITORED_RISK
                ),
                severity=SignalSeverity.HIGH if has_scope_violation else SignalSeverity.MEDIUM,
                title="Falhas de execução ou violações de contenção",
                explanation=(
                    "Execuções isoladas terminaram interrompidas, excederam timeout ou tiveram "
                    "patch descartado por violação de escopo."
                ),
                frequency=len(failed_execs),
                recurrence=distinct_envelopes,
                impact="Missões não concluídas ou patches descartados antes da integração.",
                confidence=(
                    SignalConfidence.FACTUAL
                    if has_scope_violation
                    else SignalConfidence.HEURISTIC
                ),
                related_ids=[x.id for x in failed_execs],
                action_kind=RecommendationActionKind.CREATE_DRAFT_PLAN,
                proposed_title="Plano corretivo para execuções falhas",
                proposed_objective=(
                    "Corrigir causa raiz das falhas/violações observadas nas execuções recentes."
                ),
                proposed_steps=[
                    {
                        "step_key": "step_diagnose_and_fix",
                        "objective": (
                            "Investigar falhas/violações de escopo e propor correção delimitada."
                        ),
                        "allowed_write_paths": ["src", "tests"],
                        "acceptance_criteria": [
                            "Causa raiz corrigida sem violações de escopo ou timeout."
                        ],
                    }
                ],
                target_area="planning",
            )

        # 3. Decisões humanas pendentes
        pending_decisions = [
            d
            for d in decisions
            if d.lifecycle_state
            in {
                LifecycleState.CAPTURED,
                LifecycleState.IN_REVIEW,
                LifecycleState.REVIEW_REQUIRED,
            }
        ]
        if pending_decisions:
            _attach_signal_and_rec(
                signal_code="pending_human_decisions",
                category=SignalCategory.REQUIRED_WORK,
                severity=SignalSeverity.MEDIUM,
                title="Decisões arquiteturais aguardando aprovação humana",
                explanation=(
                    "Existem decisões registradas em estado não aprovado que podem bloquear "
                    "planejamento ou autorização de envelopes."
                ),
                frequency=len(pending_decisions),
                recurrence=len(pending_decisions),
                impact="Planejamento e autorização dependem de decisões aprovadas.",
                confidence=SignalConfidence.FACTUAL,
                related_ids=[d.id for d in pending_decisions],
                action_kind=RecommendationActionKind.REVIEW_DECISION,
                proposed_title="Revisar decisões pendentes na Sala de Decisão",
                proposed_objective="Aprovar ou revogar decisões pendentes com justificativa.",
                target_area="decisions",
            )

        # 4. Memórias obsoletas (STALE) ou candidatas não revisadas
        stale_memories = [
            m for m in memories if m.validity_status == MemoryValidityStatus.STALE
        ]
        if stale_memories:
            _attach_signal_and_rec(
                signal_code="stale_engineering_memories",
                category=SignalCategory.STALE_KNOWLEDGE,
                severity=SignalSeverity.MEDIUM,
                title="Conhecimento de engenharia marcado como obsoleto (STALE)",
                explanation=(
                    "Entradas de memória marcadas como STALE requerem substituição ou retirada "
                    "para evitar orientações desatualizadas."
                ),
                frequency=len(stale_memories),
                recurrence=len(stale_memories),
                impact="Planejamento não consome conhecimento marcado como STALE.",
                confidence=SignalConfidence.FACTUAL,
                related_ids=[m.id for m in stale_memories],
                action_kind=RecommendationActionKind.REVIEW_MEMORIES,
                proposed_title="Revalidar ou substituir memórias STALE",
                proposed_objective="Atualizar (supersede) ou retirar entradas STALE na Memória.",
                target_area="memory",
            )

        candidate_memories = [
            m
            for m in memories
            if m.validity_status == MemoryValidityStatus.CANDIDATE
            and m.review_state == MemoryReviewState.UNREVIEWED
        ]
        if candidate_memories:
            _attach_signal_and_rec(
                signal_code="unreviewed_candidate_memories",
                category=SignalCategory.RECOMMENDED_WORK,
                severity=SignalSeverity.LOW,
                title="Memórias candidatas aguardando revisão humana",
                explanation=(
                    "Aprendizados operacionais ou registros manuais permanecem em CANDIDATE + "
                    "UNREVIEWED e ainda não compõem a base ativa."
                ),
                frequency=len(candidate_memories),
                recurrence=len(candidate_memories),
                impact="Conhecimento ainda não utilizável pelo planejador controlado.",
                confidence=SignalConfidence.FACTUAL,
                related_ids=[m.id for m in candidate_memories],
                action_kind=RecommendationActionKind.REVIEW_MEMORIES,
                proposed_title="Revisar memórias candidatas pendentes",
                proposed_objective="Aprovar ou rejeitar memórias em CANDIDATE na aba Memória.",
                target_area="memory",
            )

        # 5. Regressões entre os 2 últimos snapshots íntegros
        if len(snapshots) >= 2:
            latest_snap = snapshots[0]
            prev_snap = snapshots[1]
            try:
                comp = self._snapshot_svc.compare_snapshots(
                    project_id, prev_snap.id, latest_snap.id
                )
                if comp.regressions:
                    _attach_signal_and_rec(
                        signal_code="snapshot_regressions_detected",
                        category=SignalCategory.MONITORED_RISK,
                        severity=SignalSeverity.HIGH,
                        title="Regressões detectadas entre os snapshots mais recentes",
                        explanation="; ".join(comp.regressions),
                        frequency=len(comp.regressions),
                        recurrence=1,
                        impact=(
                            f"Comparação v{prev_snap.version} -> v{latest_snap.version} "
                            "apontou regressões semânticas."
                        ),
                        confidence=SignalConfidence.FACTUAL,
                        related_ids=[prev_snap.id, latest_snap.id],
                        action_kind=RecommendationActionKind.INSPECT_REGRESSION,
                        proposed_title="Inspecionar regressões no comparador de snapshots",
                        proposed_objective=(
                            f"Investigar regressões entre v{prev_snap.version} e v{latest_snap.version}."
                        ),
                        target_area="evolution",
                    )
            except EvolutionSnapshotError:
                pass

        # 5b. Anomalia real de egresso: decisões allowed=1 sem tentativa correlata
        if obs_summary.egress_orphan_post_egress_count > 0:
            valid_attempt_pairs = {
                (att.envelope_id, att.attempt_id)
                for att in attempts
                if att.project_id == project_id
            }
            orphan_refs = sorted(
                {
                    dec.execution_ref
                    for dec in egress_decisions
                    if dec.allowed
                    and dec.execution_ref is not None
                    and bool(dec.execution_ref.strip())
                    and (dec.envelope_id, dec.execution_ref) not in valid_attempt_pairs
                }
            )
            _attach_signal_and_rec(
                signal_code="egress_orphan_post_egress_detected",
                category=SignalCategory.REQUIRED_WORK,
                severity=SignalSeverity.HIGH,
                title="Decisões de egresso permitido sem tentativa persistida",
                explanation=(
                    "Foram detectadas decisões de egresso permitido (allowed=1) com "
                    "execution_ref sem registro correspondente em proposal_attempts."
                ),
                frequency=obs_summary.egress_orphan_post_egress_count,
                recurrence=obs_summary.egress_orphan_post_egress_count,
                impact="Quebra de rastreabilidade entre barreira de egresso e tentativa registrada.",
                confidence=SignalConfidence.FACTUAL,
                related_ids=orphan_refs,
            )

        # 5c. Heurística operacional provisória: baixa taxa de aprovação em attempt_number == 1
        if (
            obs_summary.attempts_attempt_1_eligible >= 3
            and obs_summary.proposal_first_pass_rate is not None
            and obs_summary.proposal_first_pass_rate < 0.5
        ):
            failed_first_ids = [
                att.attempt_id
                for att in attempts
                if att.attempt_number == 1
                and att.outcome_status
                not in {
                    AttemptOutcomeStatus.BLOCKED_PRE_EGRESS,
                    AttemptOutcomeStatus.EGRESS_DENIED,
                    AttemptOutcomeStatus.PROPOSAL_VALID,
                }
            ]
            _attach_signal_and_rec(
                signal_code="low_proposal_first_pass_rate",
                category=SignalCategory.MONITORED_RISK,
                severity=SignalSeverity.MEDIUM,
                title="Taxa baixa de propostas válidas na primeira tentativa",
                explanation=(
                    f"Heurística operacional provisória: {obs_summary.attempts_attempt_1_valid}/"
                    f"{obs_summary.attempts_attempt_1_eligible} tentativas elegíveis (attempt_number=1) "
                    "resultaram em PROPOSAL_VALID. Sinaliza atenção operacional, não competência de agente."
                ),
                frequency=len(failed_first_ids),
                recurrence=len(failed_first_ids),
                impact="Maior necessidade de re-submissão antes da validação da proposta.",
                confidence=SignalConfidence.HEURISTIC,
                related_ids=failed_first_ids,
            )

        # 5d. Limitação de observabilidade: indisponibilidade de telemetria NDJSON em amostra limpa
        clean_ndjson_sample = (
            obs_summary.ndjson_clean_exec_reported_count
            + obs_summary.ndjson_clean_exec_unavailable_count
        )
        if (
            clean_ndjson_sample >= 3
            and (obs_summary.ndjson_clean_exec_unavailable_count / clean_ndjson_sample) > 0.5
        ):
            _attach_signal_and_rec(
                signal_code="ndjson_telemetry_unavailable_high",
                category=SignalCategory.MONITORED_RISK,
                severity=SignalSeverity.LOW,
                title="Alta indisponibilidade de telemetria NDJSON do provedor",
                explanation=(
                    f"Limitação de observabilidade: {obs_summary.ndjson_clean_exec_unavailable_count}/"
                    f"{clean_ndjson_sample} execuções limpas (ndjson_step_count <= 1) sem "
                    "métricas PROVIDER_REPORTED. Não representa falha ou incompetência do agente."
                ),
                frequency=obs_summary.ndjson_clean_exec_unavailable_count,
                recurrence=obs_summary.ndjson_clean_exec_unavailable_count,
                impact="Visibilidade reduzida de consumo de tokens e custo reportado pelo provedor.",
                confidence=SignalConfidence.FACTUAL,
                related_ids=[],
            )

        # 6. Estado explícito no_work_needed contextualizado à cobertura avaliada
        if not signals:
            evaluated_total = sum(coverage.values())
            _attach_signal_and_rec(
                signal_code="no_work_needed",
                category=SignalCategory.NO_WORK_NEEDED,
                severity=SignalSeverity.INFO,
                title="Nenhuma pendência operacional detectada no escopo avaliado",
                explanation=(
                    f"Avaliados {evaluated_total} registro(s) nas {len(coverage)} dimensões "
                    f"(decisões={coverage['decisions_evaluated']}, "
                    f"memórias={coverage['memories_evaluated']}, "
                    f"execuções={coverage['executions_evaluated']}, "
                    f"integrações={coverage['integrations_evaluated']}). "
                    "Ausência de sinais negativos refere-se exclusivamente aos registros avaliados."
                ),
                frequency=0,
                recurrence=0,
                impact="Sem trabalho corretivo obrigatório identificado neste recorte.",
                confidence=SignalConfidence.FACTUAL,
                related_ids=[],
            )

        return ProjectSignalsReport(
            project_id=project_id,
            coverage=coverage,
            signals=signals,
            recommendations=recommendations,
            decision_history=history,
        )

    def decide_recommendation(
        self,
        project_id: str,
        recommendation_key: str,
        *,
        decision: RecommendationDecisionType,
        actor: str,
        rationale: str,
        modifications: dict[str, Any] | None = None,
    ) -> RecommendationDecisionRecord:
        """Registra decisão humana sobre recomendação; criação de plano ocorre apenas em DRAFT."""
        if not actor.strip() or "\x00" in actor:
            raise SignalValidationError("actor obrigatório e sem byte NUL.")
        if not rationale.strip() or "\x00" in rationale:
            raise SignalValidationError("rationale obrigatório e sem byte NUL.")

        mods = dict(modifications or {})
        findings = detect_secrets(
            {"actor": actor, "rationale": rationale, "modifications": mods},
            field_path="recommendation_decision",
        )
        if findings:
            rules = ", ".join(sorted({f"{f.rule_name}@{f.field_path}" for f in findings}))
            raise SignalValidationError(
                f"Segredo detectado na decisão ({rules}); operação bloqueada."
            )

        report = self.analyze_project(project_id)
        rec = next(
            (r for r in report.recommendations if r.recommendation_key == recommendation_key),
            None,
        )
        if rec is None:
            raise SignalNotFoundError(
                f"Recomendação {recommendation_key!r} não encontrada no projeto {project_id!r}."
            )

        if rec.current_decision in {
            RecommendationDecisionType.ACCEPTED,
            RecommendationDecisionType.MODIFIED_AND_ACCEPTED,
            RecommendationDecisionType.REJECTED,
        }:
            raise SignalConflictError(
                f"Recomendação {recommendation_key!r} já possui decisão terminal ({rec.current_decision.value})."
            )

        if (
            decision
            in {
                RecommendationDecisionType.ACCEPTED,
                RecommendationDecisionType.MODIFIED_AND_ACCEPTED,
            }
            and rec.action_kind == RecommendationActionKind.CREATE_DRAFT_PLAN
        ):
            objective = str(mods.get("objective") or rec.proposed_objective).strip()
            goal_id = str(mods.get("goal_id") or f"goal_{rec.recommendation_key}").strip()
            base_ref = str(mods.get("base_ref") or "HEAD").strip()
            max_missions = int(mods.get("max_missions_per_goal", 3))
            if not objective:
                raise SignalValidationError("objective não pode ser vazio.")

            raw_steps = mods.get("steps") or rec.proposed_steps
            steps = [
                PlannedStepSpec(
                    step_key=str(st.get("step_key") or f"step_{idx + 1}"),
                    objective=str(st.get("objective") or objective),
                    allowed_write_paths=list(st.get("allowed_write_paths") or ["src"]),
                    acceptance_criteria=list(
                        st.get("acceptance_criteria") or ["Critério verificado"]
                    ),
                )
                for idx, st in enumerate(raw_steps)
            ]
            try:
                plan, envelopes_with_transitions = self._planner_svc.build_plan_artifacts(
                    project_id=project_id,
                    goal_id=goal_id,
                    objective=objective,
                    base_ref=base_ref,
                    steps=steps,
                    max_missions_per_goal=max_missions,
                    actor=actor.strip(),
                )
            except PlanningBudgetError as exc:
                raise SignalConflictError(str(exc)) from exc
            except PlanningValidationError as exc:
                raise SignalValidationError(str(exc)) from exc
            except PlanningError as exc:
                raise SignalConflictError(str(exc)) from exc

            record = RecommendationDecisionRecord(
                project_id=project_id,
                recommendation_key=rec.recommendation_key,
                action_kind=rec.action_kind,
                decision=decision,
                actor=actor.strip(),
                rationale=rationale.strip(),
                modifications=mods,
                created_plan_id=plan.id,
                related_ids=rec.related_ids,
            )
            try:
                return self.repo.create_goal_plan_with_recommendation_decision_atomic(
                    plan,
                    envelopes_with_transitions,
                    record,
                )
            except (GoalBudgetExhaustedError, ValueError, sqlite3.IntegrityError) as exc:
                raise SignalConflictError(str(exc)) from exc

        record = RecommendationDecisionRecord(
            project_id=project_id,
            recommendation_key=rec.recommendation_key,
            action_kind=rec.action_kind,
            decision=decision,
            actor=actor.strip(),
            rationale=rationale.strip(),
            modifications=mods,
            created_plan_id=None,
            related_ids=rec.related_ids,
        )
        try:
            return self.repo.record_recommendation_decision_atomic(record)
        except (ValueError, sqlite3.IntegrityError) as exc:
            raise SignalConflictError(str(exc)) from exc
