import { useCallback, useEffect, useMemo, useState } from "react";
import {
  AlertTriangle,
  CheckCircle2,
  Clock,
  GitBranch,
  History,
  Lock,
  Plus,
  RefreshCw,
  ShieldCheck,
  XCircle,
} from "lucide-react";
import { api } from "../api";
import { useI18n } from "../contexts/I18nContext";
import type {
  GoalPlan,
  MissionEnvelope,
  MissionEnvelopeStatus,
  MissionEnvelopeTransition,
  PlanningVerdict,
} from "../types";

interface PlanningViewProps {
  projectId: string | null;
  onOpenExecution?: (envelopeId?: string) => void;
}

function extractErrorDetail(err: unknown): string {
  const raw = err instanceof Error ? err.message : String(err);
  const match = raw.match(/^HTTP \d+:\s*(.+)$/s);
  if (match) {
    try {
      const parsed = JSON.parse(match[1]) as { detail?: string };
      if (typeof parsed.detail === "string" && parsed.detail.trim()) {
        return parsed.detail;
      }
    } catch {
      // Fallback para texto bruto
    }
  }
  return raw;
}

function splitCsv(raw: string): string[] {
  return raw
    .split(",")
    .map((s) => s.trim())
    .filter(Boolean);
}

function verdictBadgeClass(verdict: PlanningVerdict): string {
  switch (verdict) {
    case "valid":
      return "border-emerald-500/40 bg-emerald-500/10 text-emerald-700 dark:text-emerald-300";
    case "adjusted":
      return "border-cyan-500/40 bg-cyan-500/10 text-cyan-700 dark:text-cyan-300";
    case "clarification_required":
      return "border-amber-500/40 bg-amber-500/10 text-amber-700 dark:text-amber-300";
    case "blocked":
      return "border-rose-500/40 bg-rose-500/10 text-rose-700 dark:text-rose-300";
  }
}

function envelopeBadgeClass(status: MissionEnvelopeStatus): string {
  switch (status) {
    case "draft":
      return "border-amber-500/40 bg-amber-500/10 text-amber-700 dark:text-amber-300";
    case "validated":
      return "border-cyan-500/40 bg-cyan-500/10 text-cyan-700 dark:text-cyan-300";
    case "authorized":
    case "completed":
      return "border-emerald-500/40 bg-emerald-500/10 text-emerald-700 dark:text-emerald-300";
    case "rejected":
    case "interrupted":
      return "border-rose-500/40 bg-rose-500/10 text-rose-700 dark:text-rose-300";
    default:
      return "border-borderStrong bg-canvas text-ink-muted";
  }
}

export function PlanningView({ projectId, onOpenExecution }: PlanningViewProps) {
  const { t } = useI18n();
  const pt = t.planning;

  const [plans, setPlans] = useState<GoalPlan[]>([]);
  const [envelopes, setEnvelopes] = useState<MissionEnvelope[]>([]);
  const [selectedPlanId, setSelectedPlanId] = useState<string | null>(null);
  const [selectedStepId, setSelectedStepId] = useState<string | null>(null);
  const [transitions, setTransitions] = useState<MissionEnvelopeTransition[]>([]);
  const [loading, setLoading] = useState(false);
  const [transitionsLoading, setTransitionsLoading] = useState(false);
  const [busy, setBusy] = useState(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  // Formulário de novo plano
  const [showCreateForm, setShowCreateForm] = useState(false);
  const [goalId, setGoalId] = useState("");
  const [planObjective, setPlanObjective] = useState("");
  const [baseRef, setBaseRef] = useState("HEAD");
  const [stepKey, setStepKey] = useState("step_1");
  const [stepObjective, setStepObjective] = useState("");
  const [writePaths, setWritePaths] = useState("src/cockpit");
  const [criteria, setCriteria] = useState("pytest pass");
  const [maxMissions, setMaxMissions] = useState(3);
  const [maxRetries, setMaxRetries] = useState(1);

  // Ações de envelope / replan
  const [validatorActor, setValidatorActor] = useState("validator");
  const [replanActor, setReplanActor] = useState("architect");
  const [replanRationale, setReplanRationale] = useState("");
  const [replanCriteria, setReplanCriteria] = useState("");

  const loadData = useCallback(async () => {
    if (!projectId) {
      setPlans([]);
      setEnvelopes([]);
      setSelectedPlanId(null);
      setSelectedStepId(null);
      return;
    }
    setLoading(true);
    setErrorMsg(null);
    try {
      const [plansData, envData] = await Promise.all([
        api.listPlans(projectId),
        api.listEnvelopes(projectId),
      ]);
      setPlans(plansData);
      setEnvelopes(envData);
      setSelectedPlanId((prev) => {
        if (prev && plansData.some((p) => p.id === prev)) return prev;
        return plansData[0]?.id ?? null;
      });
    } catch (err) {
      setErrorMsg(extractErrorDetail(err));
    } finally {
      setLoading(false);
    }
  }, [projectId]);

  useEffect(() => {
    void loadData();
  }, [loadData]);

  const selectedPlan = useMemo(
    () => plans.find((p) => p.id === selectedPlanId) ?? null,
    [plans, selectedPlanId]
  );

  useEffect(() => {
    if (!selectedPlan) {
      setSelectedStepId(null);
      return;
    }
    setSelectedStepId((prev) => {
      if (prev && selectedPlan.steps.some((s) => s.id === prev)) return prev;
      return selectedPlan.steps[0]?.id ?? null;
    });
  }, [selectedPlan]);

  const selectedStep = useMemo(
    () => selectedPlan?.steps.find((s) => s.id === selectedStepId) ?? null,
    [selectedPlan, selectedStepId]
  );

  const envelopeById = useMemo(() => {
    const map = new Map<string, MissionEnvelope>();
    for (const env of envelopes) {
      map.set(env.id, env);
    }
    return map;
  }, [envelopes]);

  const selectedEnvelope = selectedStep ? envelopeById.get(selectedStep.envelope_id) ?? null : null;

  const loadTransitions = useCallback(async (envelopeId: string | null) => {
    if (!envelopeId) {
      setTransitions([]);
      return;
    }
    setTransitionsLoading(true);
    try {
      const rows = await api.listEnvelopeTransitions(envelopeId);
      setTransitions(rows);
    } catch (err) {
      setErrorMsg(extractErrorDetail(err));
    } finally {
      setTransitionsLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadTransitions(selectedEnvelope?.id ?? null);
  }, [selectedEnvelope?.id, loadTransitions]);

  const handleCreatePlan = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!projectId) return;
    setBusy(true);
    setErrorMsg(null);
    try {
      const created = await api.createPlan(projectId, {
        goal_id: goalId,
        objective: planObjective,
        base_ref: baseRef,
        steps: [
          {
            step_key: stepKey,
            objective: stepObjective,
            allowed_write_paths: splitCsv(writePaths),
            acceptance_criteria: splitCsv(criteria),
          },
        ],
        max_missions_per_goal: maxMissions,
        max_total_retries_per_goal: maxRetries,
      });
      setShowCreateForm(false);
      setGoalId("");
      setPlanObjective("");
      setStepObjective("");
      await loadData();
      setSelectedPlanId(created.id);
    } catch (err) {
      setErrorMsg(extractErrorDetail(err));
    } finally {
      setBusy(false);
    }
  };

  const handleValidateEnvelope = async () => {
    if (!selectedEnvelope) return;
    setBusy(true);
    setErrorMsg(null);
    try {
      await api.validateEnvelope(selectedEnvelope.id, validatorActor);
      await loadData();
      await loadTransitions(selectedEnvelope.id);
    } catch (err) {
      setErrorMsg(extractErrorDetail(err));
    } finally {
      setBusy(false);
    }
  };

  const handleReplanStep = async () => {
    if (!selectedPlan || !selectedStep) return;
    setBusy(true);
    setErrorMsg(null);
    try {
      const parsedCriteria = splitCsv(replanCriteria);
      const res = await api.replanStep(selectedPlan.id, selectedStep.id, {
        actor: replanActor,
        replan_rationale: replanRationale,
        acceptance_criteria: parsedCriteria.length > 0 ? parsedCriteria : null,
      });
      setReplanRationale("");
      setReplanCriteria("");
      await loadData();
      await loadTransitions(res.envelope.id);
    } catch (err) {
      setErrorMsg(extractErrorDetail(err));
    } finally {
      setBusy(false);
    }
  };

  if (!projectId) {
    return (
      <div className="rounded-xl border border-borderSubtle bg-panel p-8 text-center text-sm text-ink-secondary">
        {pt.noProject}
      </div>
    );
  }

  return (
    <div className="space-y-4">
      {/* Cabeçalho */}
      <div className="flex flex-wrap items-start justify-between gap-3 rounded-xl border border-borderSubtle bg-panel p-4">
        <div>
          <div className="flex items-center gap-2">
            <GitBranch className="h-5 w-5 text-amber-500" />
            <h2 className="font-display text-base font-semibold text-ink-primary">{pt.title}</h2>
          </div>
          <p className="mt-0.5 text-xs text-ink-muted">{pt.subtitle}</p>
        </div>
        <div className="flex items-center gap-2">
          <button
            type="button"
            onClick={() => void loadData()}
            disabled={loading}
            className="inline-flex items-center gap-1.5 rounded-lg border border-borderSubtle bg-canvas px-3 py-1.5 text-xs font-medium text-ink-secondary transition hover:border-borderStrong hover:text-ink-primary disabled:opacity-50"
          >
            <RefreshCw className="h-3.5 w-3.5" />
            {pt.refreshBtn}
          </button>
          <button
            type="button"
            onClick={() => setShowCreateForm((v) => !v)}
            className="inline-flex items-center gap-1.5 rounded-lg bg-brand-600 px-3 py-1.5 text-xs font-semibold text-white transition hover:bg-brand-500"
          >
            <Plus className="h-3.5 w-3.5" />
            {showCreateForm ? pt.cancelBtn : pt.newPlanBtn}
          </button>
        </div>
      </div>

      {/* Aviso explícito de governança (DRAFT / VALIDATED != AUTHORIZED) */}
      <div className="flex items-start gap-2.5 rounded-xl border border-amber-500/40 bg-amber-500/5 px-4 py-3 text-xs">
        <Lock className="mt-0.5 h-4 w-4 shrink-0 text-amber-500" />
        <div>
          <div className="font-semibold text-amber-700 dark:text-amber-300">
            {pt.governanceNoticeTitle}
          </div>
          <p className="mt-0.5 text-ink-secondary">{pt.governanceNoticeBody}</p>
        </div>
      </div>

      {/* Erro inline */}
      {errorMsg && (
        <div
          role="alert"
          className="flex items-start gap-2 rounded-lg border border-rose-500/40 bg-rose-500/10 px-3.5 py-2.5 text-xs text-rose-700 dark:text-rose-300"
        >
          <XCircle className="mt-0.5 h-4 w-4 shrink-0" />
          <span>{errorMsg}</span>
        </div>
      )}

      {/* Formulário de Novo Plano */}
      {showCreateForm && (
        <form
          onSubmit={handleCreatePlan}
          className="space-y-3 rounded-xl border border-amber-500/40 bg-panel p-4"
        >
          <h3 className="text-xs font-semibold uppercase tracking-wider text-amber-600 dark:text-amber-400">
            {pt.form.title}
          </h3>
          <div className="grid gap-3 sm:grid-cols-3">
            <label className="space-y-1 text-xs">
              <span className="text-ink-muted">{pt.form.goalIdLabel}</span>
              <input
                type="text"
                required
                value={goalId}
                onChange={(e) => setGoalId(e.target.value)}
                placeholder={pt.form.goalIdPlaceholder}
                className="w-full rounded-lg border border-borderSubtle bg-canvas px-2.5 py-1.5 text-xs text-ink-primary"
              />
            </label>
            <label className="space-y-1 text-xs">
              <span className="text-ink-muted">{pt.form.baseRefLabel}</span>
              <input
                type="text"
                required
                value={baseRef}
                onChange={(e) => setBaseRef(e.target.value)}
                className="w-full rounded-lg border border-borderSubtle bg-canvas px-2.5 py-1.5 text-xs text-ink-primary"
              />
            </label>
            <label className="space-y-1 text-xs">
              <span className="text-ink-muted">{pt.form.stepKeyLabel}</span>
              <input
                type="text"
                required
                value={stepKey}
                onChange={(e) => setStepKey(e.target.value)}
                className="w-full rounded-lg border border-borderSubtle bg-canvas px-2.5 py-1.5 text-xs text-ink-primary"
              />
            </label>
          </div>
          <div className="grid gap-3 sm:grid-cols-2">
            <label className="space-y-1 text-xs">
              <span className="text-ink-muted">{pt.form.objectiveLabel}</span>
              <input
                type="text"
                required
                value={planObjective}
                onChange={(e) => setPlanObjective(e.target.value)}
                placeholder={pt.form.objectivePlaceholder}
                className="w-full rounded-lg border border-borderSubtle bg-canvas px-2.5 py-1.5 text-xs text-ink-primary"
              />
            </label>
            <label className="space-y-1 text-xs">
              <span className="text-ink-muted">{pt.form.stepObjectiveLabel}</span>
              <input
                type="text"
                required
                value={stepObjective}
                onChange={(e) => setStepObjective(e.target.value)}
                className="w-full rounded-lg border border-borderSubtle bg-canvas px-2.5 py-1.5 text-xs text-ink-primary"
              />
            </label>
          </div>
          <div className="grid gap-3 sm:grid-cols-4">
            <label className="space-y-1 text-xs">
              <span className="text-ink-muted">{pt.form.writePathsLabel}</span>
              <input
                type="text"
                value={writePaths}
                onChange={(e) => setWritePaths(e.target.value)}
                className="w-full rounded-lg border border-borderSubtle bg-canvas px-2.5 py-1.5 text-xs text-ink-primary"
              />
            </label>
            <label className="space-y-1 text-xs">
              <span className="text-ink-muted">{pt.form.criteriaLabel}</span>
              <input
                type="text"
                required
                value={criteria}
                onChange={(e) => setCriteria(e.target.value)}
                className="w-full rounded-lg border border-borderSubtle bg-canvas px-2.5 py-1.5 text-xs text-ink-primary"
              />
            </label>
            <label className="space-y-1 text-xs">
              <span className="text-ink-muted">{pt.form.maxMissionsLabel}</span>
              <input
                type="number"
                min={1}
                value={maxMissions}
                onChange={(e) => setMaxMissions(Number(e.target.value))}
                className="w-full rounded-lg border border-borderSubtle bg-canvas px-2.5 py-1.5 text-xs text-ink-primary"
              />
            </label>
            <label className="space-y-1 text-xs">
              <span className="text-ink-muted">{pt.form.maxRetriesLabel}</span>
              <input
                type="number"
                min={0}
                value={maxRetries}
                onChange={(e) => setMaxRetries(Number(e.target.value))}
                className="w-full rounded-lg border border-borderSubtle bg-canvas px-2.5 py-1.5 text-xs text-ink-primary"
              />
            </label>
          </div>
          <div className="flex justify-end">
            <button
              type="submit"
              disabled={busy}
              className="rounded-lg bg-brand-600 px-4 py-1.5 text-xs font-semibold text-white transition hover:bg-brand-500 disabled:opacity-50"
            >
              {pt.form.submitBtn}
            </button>
          </div>
        </form>
      )}

      {/* Mestre-Detalhe */}
      <div className="grid gap-4 lg:grid-cols-12">
        {/* Lista de Planos */}
        <div className="space-y-2 lg:col-span-5">
          {loading ? (
            <div className="rounded-xl border border-borderSubtle bg-panel p-6 text-center text-xs text-ink-muted">
              {pt.loading}
            </div>
          ) : plans.length === 0 ? (
            <div className="rounded-xl border border-borderSubtle bg-panel p-6 text-center text-xs text-ink-muted">
              {pt.emptyList}
            </div>
          ) : (
            plans.map((plan) => {
              const isSelected = plan.id === selectedPlan?.id;
              return (
                <button
                  key={plan.id}
                  type="button"
                  onClick={() => setSelectedPlanId(plan.id)}
                  className={`w-full rounded-xl border p-3.5 text-left transition ${
                    isSelected
                      ? "border-brand-500 bg-panel shadow-sm"
                      : "border-borderSubtle bg-panel/70 hover:border-borderStrong hover:bg-panel"
                  }`}
                >
                  <div className="flex flex-wrap items-center justify-between gap-1.5">
                    <span className="font-mono text-[11px] font-semibold text-ink-muted">
                      {plan.goal_id}
                    </span>
                    <div className="flex flex-wrap items-center gap-1">
                      <span
                        className={`rounded border px-1.5 py-0.5 text-[10px] font-medium ${verdictBadgeClass(
                          plan.planning_verdict
                        )}`}
                      >
                        {pt.verdicts[plan.planning_verdict]}
                      </span>
                      <span className="rounded border border-borderSubtle bg-canvas px-1.5 py-0.5 text-[10px] text-ink-secondary">
                        {pt.planStatus[plan.status]}
                      </span>
                    </div>
                  </div>
                  <div className="mt-1.5 text-sm font-semibold text-ink-primary">
                    {plan.objective}
                  </div>
                  {plan.verdict_reason && (
                    <p className="mt-1 text-xs text-ink-secondary">{plan.verdict_reason}</p>
                  )}
                  <div className="mt-2.5 flex flex-wrap items-center justify-between gap-2 font-mono text-[11px] text-ink-muted">
                    <span>
                      {pt.overview.missionsBudget}: {plan.budget.missions_created_count}/
                      {plan.budget.max_missions_per_goal}
                    </span>
                    <span>
                      {pt.overview.retriesBudget}: {plan.budget.retries_used_count}/
                      {plan.budget.max_total_retries_per_goal}
                    </span>
                    <span>
                      {plan.steps.length} {pt.overview.stepsCount}
                    </span>
                  </div>
                </button>
              );
            })
          )}
        </div>

        {/* Detalhes do Plano, Passos e Envelope */}
        <div className="lg:col-span-7">
          {!selectedPlan ? (
            <div className="rounded-xl border border-borderSubtle bg-panel p-8 text-center text-xs text-ink-muted">
              {pt.selectPrompt}
            </div>
          ) : (
            <div className="space-y-4 rounded-xl border border-borderSubtle bg-panel p-4">
              {/* Cabeçalho do plano */}
              <div className="border-b border-borderSubtle pb-3">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <span className="font-mono text-[11px] text-ink-muted">
                    {selectedPlan.id} · {selectedPlan.goal_id}
                  </span>
                  <span
                    className={`rounded border px-2 py-0.5 text-[11px] font-medium ${verdictBadgeClass(
                      selectedPlan.planning_verdict
                    )}`}
                  >
                    {pt.verdicts[selectedPlan.planning_verdict]}
                  </span>
                </div>
                <h3 className="mt-1.5 text-base font-semibold text-ink-primary">
                  {selectedPlan.objective}
                </h3>
                <div className="mt-2 rounded-lg border border-borderSubtle bg-canvas/60 px-3 py-2 text-xs">
                  <span className="font-semibold text-ink-primary">
                    {pt.detail.verdictReasonLabel}:{" "}
                  </span>
                  <span className="text-ink-secondary">
                    {selectedPlan.verdict_reason || pt.detail.noVerdictReason}
                  </span>
                </div>
              </div>

              {/* Etapas Ordenadas (DAG) */}
              <div className="space-y-2">
                <div className="text-xs font-semibold text-ink-primary">{pt.detail.stepsTitle}</div>
                <div className="space-y-1.5">
                  {selectedPlan.steps.map((step) => {
                    const env = envelopeById.get(step.envelope_id);
                    const isStepSelected = step.id === selectedStep?.id;
                    return (
                      <button
                        key={step.id}
                        type="button"
                        onClick={() => setSelectedStepId(step.id)}
                        className={`w-full rounded-lg border px-3 py-2 text-left text-xs transition ${
                          isStepSelected
                            ? "border-brand-500 bg-canvas"
                            : "border-borderSubtle bg-canvas/40 hover:border-borderStrong"
                        }`}
                      >
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <span className="font-mono font-semibold text-ink-primary">
                            #{step.step_order + 1} {step.step_key} ({step.mission_id})
                          </span>
                          {env && (
                            <span
                              className={`rounded border px-1.5 py-0.5 text-[10px] font-medium ${envelopeBadgeClass(
                                env.status
                              )}`}
                            >
                              {pt.envelopeStatus[env.status]}
                            </span>
                          )}
                        </div>
                        <div className="mt-1 text-[11px] text-ink-muted">
                          {pt.detail.dependsOnLabel}:{" "}
                          {step.depends_on_mission_ids.length > 0
                            ? step.depends_on_mission_ids.join(", ")
                            : pt.detail.noDependencies}
                        </div>
                      </button>
                    );
                  })}
                </div>
              </div>

              {/* MissionEnvelope vinculado */}
              {selectedEnvelope && (
                <div className="space-y-3 border-t border-borderSubtle pt-3">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex items-center gap-1.5 text-xs font-semibold text-ink-primary">
                      <ShieldCheck className="h-4 w-4 text-cyan-500" />
                      <span>
                        {pt.detail.envelopeTitle}: {selectedEnvelope.id} (v
                        {selectedEnvelope.envelope_version})
                      </span>
                    </div>
                    <span
                      className={`rounded border px-2 py-0.5 text-[11px] font-medium ${envelopeBadgeClass(
                        selectedEnvelope.status
                      )}`}
                    >
                      {pt.envelopeStatus[selectedEnvelope.status]}
                    </span>
                  </div>

                  {/* Estado e Próxima Ação */}
                  <div className="rounded-lg border border-amber-500/30 bg-amber-500/5 p-3 text-xs">
                    <div className="flex items-center gap-1.5 font-semibold text-amber-700 dark:text-amber-300">
                      <Clock className="h-3.5 w-3.5" />
                      <span>{pt.detail.nextActionTitle}</span>
                    </div>
                    <p className="mt-1 text-ink-secondary">
                      {selectedPlan.planning_verdict === "blocked" ||
                      selectedPlan.status === "exhausted"
                        ? pt.detail.nextActionBlocked
                        : selectedEnvelope.status === "draft"
                          ? pt.detail.nextActionDraft
                          : pt.detail.nextActionValidated}
                    </p>
                  </div>

                  {/* Separação visual: knowledge_refs vs assumptions */}
                  <div className="grid gap-3 sm:grid-cols-2">
                    <div className="rounded-lg border border-emerald-500/30 bg-emerald-500/5 p-3 text-xs">
                      <div className="flex items-center gap-1.5 font-semibold text-emerald-700 dark:text-emerald-300">
                        <CheckCircle2 className="h-3.5 w-3.5" />
                        <span>{pt.detail.knowledgeTitle}</span>
                      </div>
                      {selectedEnvelope.knowledge_refs.length === 0 ? (
                        <p className="mt-1 text-ink-muted">{pt.detail.noKnowledge}</p>
                      ) : (
                        <ul className="mt-1.5 space-y-1 font-mono text-[11px] text-ink-primary">
                          {selectedEnvelope.knowledge_refs.map((ref) => (
                            <li key={ref}>{ref}</li>
                          ))}
                        </ul>
                      )}
                    </div>

                    <div className="rounded-lg border border-amber-500/30 bg-amber-500/5 p-3 text-xs">
                      <div className="flex items-center gap-1.5 font-semibold text-amber-700 dark:text-amber-300">
                        <AlertTriangle className="h-3.5 w-3.5" />
                        <span>{pt.detail.assumptionsTitle}</span>
                      </div>
                      {selectedEnvelope.assumptions.length === 0 ? (
                        <p className="mt-1 text-ink-muted">{pt.detail.noAssumptions}</p>
                      ) : (
                        <ul className="mt-1.5 space-y-1 font-mono text-[11px] text-ink-primary">
                          {selectedEnvelope.assumptions.map((assump) => (
                            <li key={assump}>{assump}</li>
                          ))}
                        </ul>
                      )}
                    </div>
                  </div>

                  {/* Escopo, Proibições, Critérios e Hash */}
                  <div className="grid gap-2.5 rounded-lg border border-borderSubtle bg-canvas/60 p-3 text-xs sm:grid-cols-2">
                    <div>
                      <div className="text-[11px] text-ink-muted">
                        {pt.detail.writePathsLabel}
                      </div>
                      <div className="font-mono text-ink-primary">
                        {selectedEnvelope.allowed_write_paths.join(", ") || "—"}
                      </div>
                    </div>
                    <div>
                      <div className="text-[11px] text-ink-muted">
                        {pt.detail.forbiddenPathsLabel}
                      </div>
                      <div className="font-mono text-ink-primary">
                        {selectedEnvelope.forbidden_paths.join(", ") || "—"}
                      </div>
                    </div>
                    <div className="sm:col-span-2">
                      <div className="text-[11px] text-ink-muted">{pt.detail.criteriaLabel}</div>
                      <div className="text-ink-primary">
                        {selectedEnvelope.acceptance_criteria.join(" · ") || "—"}
                      </div>
                    </div>
                    <div className="sm:col-span-2">
                      <div className="text-[11px] text-ink-muted">{pt.detail.hashLabel}</div>
                      <div className="break-all font-mono text-[11px] text-ink-secondary">
                        {selectedEnvelope.envelope_hash || "—"}
                      </div>
                    </div>
                  </div>

                  {/* Ação 1: Validar Envelope (apenas em DRAFT) */}
                  {selectedEnvelope.status === "draft" && (
                    <div className="flex flex-wrap items-center gap-2 rounded-lg border border-borderStrong bg-canvas/70 p-3">
                      <input
                        type="text"
                        value={validatorActor}
                        onChange={(e) => setValidatorActor(e.target.value)}
                        placeholder={pt.actions.validatorPlaceholder}
                        className="rounded-lg border border-borderSubtle bg-panel px-2.5 py-1.5 text-xs text-ink-primary"
                      />
                      <button
                        type="button"
                        disabled={busy}
                        onClick={() => void handleValidateEnvelope()}
                        className="rounded-lg bg-cyan-600 px-3 py-1.5 text-xs font-semibold text-white transition hover:bg-cyan-500 disabled:opacity-50"
                      >
                        {pt.actions.validateBtn}
                      </button>
                    </div>
                  )}

                  {/* Ação 2: Replanejar Etapa */}
                  {(selectedEnvelope.status === "validated" ||
                    selectedEnvelope.status === "authorized") && (
                    <div className="space-y-2 rounded-lg border border-borderSubtle bg-canvas/50 p-3">
                      {onOpenExecution && (
                        <div className="flex justify-end">
                          <button
                            type="button"
                            onClick={() => onOpenExecution(selectedEnvelope.id)}
                            className="rounded-lg bg-amber-600 px-3 py-1.5 text-xs font-semibold text-white transition hover:bg-amber-500"
                          >
                            {pt.actions.goToExecutionBtn}
                          </button>
                        </div>
                      )}
                      <div className="text-xs font-semibold text-ink-primary">
                        {pt.actions.replanTitle}
                      </div>
                      <div className="grid gap-2 sm:grid-cols-2">
                        <input
                          type="text"
                          value={replanActor}
                          onChange={(e) => setReplanActor(e.target.value)}
                          placeholder={pt.actions.replanActorPlaceholder}
                          className="rounded-lg border border-borderSubtle bg-panel px-2.5 py-1.5 text-xs text-ink-primary"
                        />
                        <input
                          type="text"
                          value={replanRationale}
                          onChange={(e) => setReplanRationale(e.target.value)}
                          placeholder={pt.actions.replanRationalePlaceholder}
                          className="rounded-lg border border-borderSubtle bg-panel px-2.5 py-1.5 text-xs text-ink-primary"
                        />
                      </div>
                      <input
                        type="text"
                        value={replanCriteria}
                        onChange={(e) => setReplanCriteria(e.target.value)}
                        placeholder={pt.actions.replanCriteriaPlaceholder}
                        className="w-full rounded-lg border border-borderSubtle bg-panel px-2.5 py-1.5 text-xs text-ink-primary"
                      />
                      <button
                        type="button"
                        disabled={busy}
                        onClick={() => void handleReplanStep()}
                        className="rounded-lg border border-brand-500/40 bg-brand-500/10 px-3 py-1.5 text-xs font-semibold text-brand-700 transition hover:bg-brand-500/20 disabled:opacity-50 dark:text-brand-300"
                      >
                        {pt.actions.replanBtn}
                      </button>
                    </div>
                  )}

                  {/* Histórico de Transições */}
                  <div className="space-y-2 border-t border-borderSubtle pt-3">
                    <div className="flex items-center gap-1.5 text-xs font-semibold text-ink-primary">
                      <History className="h-3.5 w-3.5 text-amber-500" />
                      <span>{pt.detail.transitionsTitle}</span>
                    </div>
                    {transitionsLoading ? (
                      <p className="text-xs text-ink-muted">{pt.detail.transitionsLoading}</p>
                    ) : transitions.length === 0 ? (
                      <p className="text-xs text-ink-muted">{pt.detail.transitionsEmpty}</p>
                    ) : (
                      <ol className="space-y-1.5">
                        {transitions.map((tr) => (
                          <li
                            key={tr.id}
                            className="rounded-lg border border-borderSubtle bg-canvas/50 px-3 py-2 text-xs"
                          >
                            <div className="flex flex-wrap items-center justify-between gap-2">
                              <span className="font-mono font-semibold text-ink-primary">
                                {tr.from_status ?? "—"} → {tr.to_status}
                              </span>
                              <span className="font-mono text-[10px] text-ink-muted">
                                {tr.actor} · {tr.recorded_at}
                              </span>
                            </div>
                            <div className="mt-0.5 text-[11px] text-ink-secondary">{tr.reason}</div>
                          </li>
                        ))}
                      </ol>
                    )}
                  </div>
                </div>
              )}
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
