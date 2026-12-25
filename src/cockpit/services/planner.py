"""Serviço de Planejamento Controlado (Entrega 2C / Contratos 2 e 7)."""

from __future__ import annotations

from collections.abc import Sequence

from cockpit.domain.enums import (
    GoalPlanStatus,
    LifecycleState,
    MemoryReviewState,
    MemoryValidityStatus,
    MissionEnvelopeStatus,
    PackageStatus,
    PlanningVerdict,
)
from cockpit.domain.models import (
    CommandSpec,
    EngineeringMemoryEntry,
    GoalBudget,
    GoalPlan,
    GoalPlanStep,
    MissionEnvelope,
    MissionEnvelopeTransition,
    PlannedStepSpec,
    new_id,
    utc_now_iso,
)
from cockpit.domain.security import detect_secrets
from cockpit.repositories.store import CockpitRepository, GoalBudgetExhaustedError
from cockpit.services.engineering_memory import (
    FACTUAL_MEMORY_TYPES,
    EngineeringMemoryService,
)
from cockpit.services.mission_envelope import (
    REPLAN_SOURCE_STATUSES,
    EnvelopeValidationError,
    _normalize_path_list,
    normalize_workspace_relpath,
    paths_overlap,
)


class PlanningError(ValueError):
    """Erro base para violações de planejamento controlado."""


class PlanningValidationError(PlanningError):
    """Falha na validação de DAG, escopo de projeto, referências ou critérios."""


class PlanningBudgetError(PlanningError):
    """Orçamento global do objetivo (GoalBudget) excedido ou inválido."""


class PlanningIntegrityError(PlanningError):
    """Memória ou pacote consumido apresentou falha de integridade."""


def validate_step_dag(steps: Sequence[PlannedStepSpec]) -> None:
    """Valida que ``depends_on`` referencia chaves existentes no plano e forma um DAG acíclico."""
    if not steps:
        raise PlanningValidationError("O plano deve conter ao menos uma etapa.")

    keys = [s.step_key for s in steps]
    if len(set(keys)) != len(keys):
        raise PlanningValidationError("step_key duplicada no mesmo plano.")

    key_set = set(keys)
    adj: dict[str, list[str]] = {}
    for step in steps:
        for dep in step.depends_on:
            if dep == step.step_key:
                raise PlanningValidationError(
                    f"Auto-dependência detectada na etapa {step.step_key!r}."
                )
            if dep not in key_set:
                raise PlanningValidationError(
                    f"Etapa {step.step_key!r} referencia dependência inexistente {dep!r}."
                )
        adj[step.step_key] = list(step.depends_on)

    # Detecção de ciclo por DFS (0=unvisited, 1=visiting, 2=visited)
    state: dict[str, int] = {k: 0 for k in keys}

    def _visit(node: str) -> None:
        state[node] = 1
        for dep in adj[node]:
            if state[dep] == 1:
                raise PlanningValidationError(
                    f"Ciclo detectado no DAG de dependências envolvendo {dep!r}."
                )
            if state[dep] == 0:
                _visit(dep)
        state[node] = 2

    for k in keys:
        if state[k] == 0:
            _visit(k)


class ControlledPlannerService:
    """Transforma objetivo, contexto compilado e Memória ativa em planos e envelopes DRAFT."""

    def __init__(self, repo: CockpitRepository) -> None:
        self.repo = repo
        self.memory_svc = EngineeringMemoryService(repo)

    def build_plan_artifacts(
        self,
        *,
        project_id: str,
        goal_id: str,
        objective: str,
        base_ref: str,
        steps: Sequence[PlannedStepSpec],
        max_missions_per_goal: int,
        max_total_retries_per_goal: int = 0,
        actor: str = "planner",
        package_id: str | None = None,
        decision_ids: Sequence[str] = (),
        requires_clarification: bool = False,
    ) -> tuple[GoalPlan, list[tuple[MissionEnvelope, MissionEnvelopeTransition]]]:
        """Valida regras do planner e constrói GoalPlan + envelopes em DRAFT sem persistir."""
        if not actor.strip():
            raise PlanningValidationError("actor não pode ser vazio.")
        if max_missions_per_goal < 1:
            raise PlanningBudgetError("max_missions_per_goal deve ser >= 1.")
        if max_total_retries_per_goal < 0:
            raise PlanningBudgetError("max_total_retries_per_goal deve ser >= 0.")

        if self.repo.get_project(project_id) is None:
            raise PlanningValidationError(f"Projeto {project_id!r} não encontrado.")

        validate_step_dag(steps)

        if len(steps) > max_missions_per_goal:
            raise PlanningBudgetError(
                f"Número de etapas ({len(steps)}) excede max_missions_per_goal ({max_missions_per_goal})."
            )

        context_hash = self._validate_package_for_project(project_id, package_id)
        self._validate_decisions_for_project(project_id, decision_ids)

        # Carrega e verifica integridade de todas as memórias ACTIVE + APPROVED do projeto
        active_memories = self.memory_svc.query_memories(
            project_id,
            validity_status=MemoryValidityStatus.ACTIVE,
            review_state=MemoryReviewState.APPROVED,
        )
        for mem in active_memories:
            if not mem.verify_integrity():
                raise PlanningIntegrityError(
                    f"Integridade comprometida na memória {mem.id} consumida pelo planner."
                )

        factual_memories = [m for m in active_memories if m.memory_type in FACTUAL_MEMORY_TYPES]
        hypothesis_memories = [
            m for m in active_memories if m.memory_type not in FACTUAL_MEMORY_TYPES
        ]

        # Premise check determinístico
        blocked_reason = self._run_premise_check(steps)
        now = utc_now_iso()

        if blocked_reason is not None:
            plan = GoalPlan(
                project_id=project_id,
                goal_id=goal_id,
                objective=objective,
                package_id=package_id,
                planning_verdict=PlanningVerdict.BLOCKED,
                verdict_reason=blocked_reason,
                budget=GoalBudget(
                    max_missions_per_goal=max_missions_per_goal,
                    max_total_retries_per_goal=max_total_retries_per_goal,
                    missions_created_count=0,
                    retries_used_count=0,
                ),
                status=GoalPlanStatus.BLOCKED,
                steps=[],
                created_at=now,
                updated_at=now,
            )
            return plan, []

        if requires_clarification:
            plan = GoalPlan(
                project_id=project_id,
                goal_id=goal_id,
                objective=objective,
                package_id=package_id,
                planning_verdict=PlanningVerdict.CLARIFICATION_REQUIRED,
                verdict_reason="Esclarecimento humano solicitado antes da geração de envelopes.",
                budget=GoalBudget(
                    max_missions_per_goal=max_missions_per_goal,
                    max_total_retries_per_goal=max_total_retries_per_goal,
                    missions_created_count=0,
                    retries_used_count=0,
                ),
                status=GoalPlanStatus.WAITING_HUMAN,
                steps=[],
                created_at=now,
                updated_at=now,
            )
            return plan, []

        verdict = PlanningVerdict.ADJUSTED if hypothesis_memories else PlanningVerdict.VALID
        verdict_reason = (
            f"Ajustado com {len(hypothesis_memories)} hipótese(s)/recomendação(ões) em assumptions."
            if hypothesis_memories
            else "Premise check aprovado sem ajustes ou bloqueios."
        )
        plan_id = new_id("pln")
        mission_ids_by_key = {step.step_key: new_id("msn") for step in steps}

        plan_steps: list[GoalPlanStep] = []
        envelopes_with_transitions: list[tuple[MissionEnvelope, MissionEnvelopeTransition]] = []

        for idx, step in enumerate(steps):
            mission_id = mission_ids_by_key[step.step_key]
            dep_missions = [mission_ids_by_key[k] for k in step.depends_on]

            k_refs = self._select_knowledge_refs(factual_memories, step)
            assumptions = self._select_assumptions(hypothesis_memories, step)

            try:
                norm_read = _normalize_path_list(step.allowed_read_paths)
                norm_write = _normalize_path_list(step.allowed_write_paths, forbid_git_write=True)
                norm_forbidden = _normalize_path_list(step.forbidden_paths)
                norm_cmds = [
                    cmd.model_copy(update={"cwd_rel": normalize_workspace_relpath(cmd.cwd_rel)})
                    for cmd in step.allowed_commands
                ]
            except EnvelopeValidationError as exc:
                raise PlanningValidationError(str(exc)) from exc

            envelope = MissionEnvelope(
                mission_id=mission_id,
                envelope_version=1,
                supersedes_envelope_id=None,
                goal_id=goal_id,
                project_id=project_id,
                base_ref=base_ref,
                objective=step.objective,
                package_id=package_id,
                context_hash=context_hash,
                decision_ids=list(decision_ids),
                assumptions=assumptions,
                planning_verdict=verdict,
                knowledge_refs=k_refs,
                allowed_read_paths=norm_read,
                allowed_write_paths=norm_write,
                forbidden_paths=norm_forbidden,
                allowed_commands=norm_cmds,
                retry_budget=step.retry_budget,
                acceptance_criteria=list(step.acceptance_criteria),
                required_checks=list(step.required_checks),
                expected_evidence=list(step.expected_evidence),
                stop_conditions=list(step.stop_conditions),
                execution_policy_id="local_only",
                status=MissionEnvelopeStatus.DRAFT,
                authorized_by=None,
                authorized_at=None,
                authorization_ref=None,
                created_at=now,
                updated_at=now,
            )
            envelope = envelope.model_copy(update={"envelope_hash": envelope.compute_envelope_hash()})
            transition = MissionEnvelopeTransition(
                envelope_id=envelope.id,
                from_status=None,
                to_status=MissionEnvelopeStatus.DRAFT,
                actor=actor,
                reason=f"Planejado no GoalPlan {plan_id} (etapa {step.step_key}) em DRAFT.",
                recorded_at=now,
            )
            envelopes_with_transitions.append((envelope, transition))
            plan_steps.append(
                GoalPlanStep(
                    plan_id=plan_id,
                    step_order=idx,
                    step_key=step.step_key,
                    mission_id=mission_id,
                    envelope_id=envelope.id,
                    depends_on_mission_ids=dep_missions,
                    status=MissionEnvelopeStatus.DRAFT.value,
                )
            )

        plan = GoalPlan(
            id=plan_id,
            project_id=project_id,
            goal_id=goal_id,
            objective=objective,
            package_id=package_id,
            planning_verdict=verdict,
            verdict_reason=verdict_reason,
            budget=GoalBudget(
                max_missions_per_goal=max_missions_per_goal,
                max_total_retries_per_goal=max_total_retries_per_goal,
                missions_created_count=len(plan_steps),
                retries_used_count=0,
            ),
            status=GoalPlanStatus.PLANNED,
            steps=plan_steps,
            created_at=now,
            updated_at=now,
        )
        return plan, envelopes_with_transitions

    def create_plan(
        self,
        *,
        project_id: str,
        goal_id: str,
        objective: str,
        base_ref: str,
        steps: Sequence[PlannedStepSpec],
        max_missions_per_goal: int,
        max_total_retries_per_goal: int = 0,
        actor: str = "planner",
        package_id: str | None = None,
        decision_ids: Sequence[str] = (),
        requires_clarification: bool = False,
    ) -> GoalPlan:
        """Gera um ``GoalPlan`` com etapas verificáveis e envelopes sempre em ``DRAFT``."""
        plan, envelopes_with_transitions = self.build_plan_artifacts(
            project_id=project_id,
            goal_id=goal_id,
            objective=objective,
            base_ref=base_ref,
            steps=steps,
            max_missions_per_goal=max_missions_per_goal,
            max_total_retries_per_goal=max_total_retries_per_goal,
            actor=actor,
            package_id=package_id,
            decision_ids=decision_ids,
            requires_clarification=requires_clarification,
        )
        try:
            return self.repo.create_goal_plan_atomic(plan, envelopes_with_transitions)
        except GoalBudgetExhaustedError as exc:
            raise PlanningBudgetError(str(exc)) from exc

    def replan_step(
        self,
        plan_id: str,
        step_id: str,
        *,
        actor: str,
        replan_rationale: str,
        prior_verification_ref: str | None = None,
        objective: str | None = None,
        allowed_write_paths: Sequence[str] | None = None,
        acceptance_criteria: Sequence[str] | None = None,
        allowed_commands: Sequence[CommandSpec] | None = None,
    ) -> tuple[GoalPlan, MissionEnvelope]:
        """Replana etapa consumindo ``GoalBudget`` e emitindo nova versão de envelope em ``DRAFT``."""
        if not actor.strip() or not replan_rationale.strip():
            raise PlanningValidationError("actor e replan_rationale são obrigatórios.")

        plan = self.repo.get_goal_plan(plan_id)
        if plan is None:
            raise PlanningValidationError(f"GoalPlan {plan_id!r} não encontrado.")

        target_step = next((s for s in plan.steps if s.id == step_id), None)
        if target_step is None:
            raise PlanningValidationError(f"Etapa {step_id!r} não pertence ao plano {plan_id!r}.")

        current_env = self.repo.get_mission_envelope(target_step.envelope_id)
        if current_env is None:
            raise PlanningValidationError(f"MissionEnvelope {target_step.envelope_id!r} não encontrado.")
        if current_env.status not in REPLAN_SOURCE_STATUSES:
            raise PlanningValidationError(
                f"Replanejamento permitido apenas em VALIDATED/AUTHORIZED; "
                f"status atual é {current_env.status.value}."
            )
        if not current_env.verify_integrity():
            raise PlanningIntegrityError(
                f"Falha de integridade em {current_env.id} antes do replanejamento."
            )

        if plan.budget.retries_used_count >= plan.budget.max_total_retries_per_goal:
            raise PlanningBudgetError("GoalBudget de retentativas esgotado para este objetivo.")

        now = utc_now_iso()
        try:
            norm_write = (
                _normalize_path_list(allowed_write_paths, forbid_git_write=True)
                if allowed_write_paths is not None
                else list(current_env.allowed_write_paths)
            )
            norm_cmds = (
                [
                    cmd.model_copy(update={"cwd_rel": normalize_workspace_relpath(cmd.cwd_rel)})
                    for cmd in allowed_commands
                ]
                if allowed_commands is not None
                else list(current_env.allowed_commands)
            )
        except EnvelopeValidationError as exc:
            raise PlanningValidationError(str(exc)) from exc

        new_env = MissionEnvelope(
            mission_id=current_env.mission_id,
            envelope_version=current_env.envelope_version + 1,
            supersedes_envelope_id=current_env.id,
            goal_id=current_env.goal_id,
            project_id=current_env.project_id,
            base_ref=current_env.base_ref,
            objective=objective if objective is not None else current_env.objective,
            package_id=current_env.package_id,
            context_hash=current_env.context_hash,
            decision_ids=list(current_env.decision_ids),
            check_rule_refs=list(current_env.check_rule_refs),
            assumptions=list(current_env.assumptions),
            planning_verdict=PlanningVerdict.ADJUSTED,
            knowledge_refs=list(current_env.knowledge_refs),
            allowed_read_paths=list(current_env.allowed_read_paths),
            allowed_write_paths=norm_write,
            forbidden_paths=list(current_env.forbidden_paths),
            allowed_commands=norm_cmds,
            resource_budget=dict(current_env.resource_budget),
            retry_budget=current_env.retry_budget,
            acceptance_criteria=(
                list(acceptance_criteria)
                if acceptance_criteria is not None
                else list(current_env.acceptance_criteria)
            ),
            required_checks=list(current_env.required_checks),
            expected_evidence=list(current_env.expected_evidence),
            stop_conditions=list(current_env.stop_conditions),
            execution_policy_id=current_env.execution_policy_id,
            replan_rationale=replan_rationale,
            prior_verification_ref=prior_verification_ref,
            status=MissionEnvelopeStatus.DRAFT,
            authorized_by=None,
            authorized_at=None,
            authorization_ref=None,
            created_at=now,
            updated_at=now,
        )
        new_env = new_env.model_copy(update={"envelope_hash": new_env.compute_envelope_hash()})

        supersession_transition = MissionEnvelopeTransition(
            envelope_id=current_env.id,
            from_status=current_env.status,
            to_status=MissionEnvelopeStatus.SUPERSEDED,
            actor=actor,
            decision_ref=prior_verification_ref,
            reason=f"Replanejamento no plano {plan_id} -> v{new_env.envelope_version}: {replan_rationale}",
            recorded_at=now,
        )
        new_initial_transition = MissionEnvelopeTransition(
            envelope_id=new_env.id,
            from_status=None,
            to_status=MissionEnvelopeStatus.DRAFT,
            actor=actor,
            decision_ref=prior_verification_ref,
            reason=f"Nova versão v{new_env.envelope_version} em DRAFT ({plan_id}): {replan_rationale}",
            recorded_at=now,
        )
        try:
            return self.repo.replan_goal_plan_step_atomic(
                plan_id=plan.id,
                step_id=target_step.id,
                old_envelope_id=current_env.id,
                expected_from_status=current_env.status,
                supersession_transition=supersession_transition,
                new_envelope=new_env,
                new_initial_transition=new_initial_transition,
                updated_at=now,
            )
        except GoalBudgetExhaustedError as exc:
            raise PlanningBudgetError(str(exc)) from exc

    def _validate_package_for_project(
        self, project_id: str, package_id: str | None
    ) -> str:
        if package_id is None:
            return ""
        pkg = self.repo.get_package(package_id)
        if pkg is None:
            raise PlanningValidationError(f"Package {package_id!r} não encontrado.")
        stage = self.repo.get_stage(pkg.stage_id)
        if stage is None or stage.project_id != project_id:
            raise PlanningValidationError(
                f"Package {package_id!r} não pertence ao projeto {project_id!r}."
            )
        if pkg.status != PackageStatus.APPROVED:
            raise PlanningValidationError(
                f"Package {package_id!r} deve estar APPROVED para planejamento (atual: {pkg.status.value})."
            )
        if not pkg.content_hash.strip():
            raise PlanningValidationError(
                f"Package {package_id!r} não possui content_hash válido."
            )
        return pkg.content_hash

    def _validate_decisions_for_project(
        self, project_id: str, decision_ids: Sequence[str]
    ) -> None:
        for did in decision_ids:
            dec = self.repo.get_decision(did)
            if dec is None:
                raise PlanningValidationError(f"Decisão {did!r} não encontrada.")
            if dec.project_id != project_id:
                raise PlanningValidationError(
                    f"Decisão {did!r} pertence a outro projeto ({dec.project_id})."
                )
            if dec.lifecycle_state != LifecycleState.APPROVED:
                raise PlanningValidationError(
                    f"Decisão {did!r} não está vigente/APPROVED (estado: {dec.lifecycle_state.value})."
                )

    def _run_premise_check(self, steps: Sequence[PlannedStepSpec]) -> str | None:
        for step in steps:
            if not step.acceptance_criteria or any(not c.strip() for c in step.acceptance_criteria):
                return f"Etapa {step.step_key!r} sem acceptance_criteria."
            try:
                norm_write = _normalize_path_list(step.allowed_write_paths, forbid_git_write=True)
                norm_forbidden = _normalize_path_list(step.forbidden_paths)
            except EnvelopeValidationError as exc:
                return str(exc)

            for w_path in norm_write:
                for f_path in norm_forbidden:
                    if paths_overlap(w_path, f_path):
                        return (
                            f"Conflito em {step.step_key!r}: {w_path!r} sobrepõe {f_path!r}."
                        )

            findings = detect_secrets(step.model_dump())
            if findings:
                return f"Segredo detectado na etapa {step.step_key!r}."
        return None

    @staticmethod
    def _memory_matches_step(mem: EngineeringMemoryEntry, step: PlannedStepSpec) -> bool:
        if not mem.applicability_scope:
            return True
        step_paths = [*step.allowed_read_paths, *step.allowed_write_paths]
        if not step_paths:
            return True
        return any(
            paths_overlap(mem_scope, sp)
            for mem_scope in mem.applicability_scope
            for sp in step_paths
        )

    def _select_knowledge_refs(
        self, factual_memories: Sequence[EngineeringMemoryEntry], step: PlannedStepSpec
    ) -> list[str]:
        return [
            f"{m.memory_type.value}:{m.id}:{m.title}"
            for m in factual_memories
            if self._memory_matches_step(m, step)
        ]

    def _select_assumptions(
        self, hypothesis_memories: Sequence[EngineeringMemoryEntry], step: PlannedStepSpec
    ) -> list[str]:
        return [
            f"[{m.memory_type.value}:{m.id}] {m.title}: {m.summary}"
            for m in hypothesis_memories
            if self._memory_matches_step(m, step)
        ]
