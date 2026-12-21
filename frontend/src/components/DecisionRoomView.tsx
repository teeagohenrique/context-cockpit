import { useCallback, useEffect, useMemo, useState } from "react";
import { Check, X, ShieldAlert, CheckCircle2, ShieldCheck, ArrowRight } from "lucide-react";
import { api } from "../api";
import type {
  CompiledRouteResult,
  ProjectSkillRecord,
  ResourceSelectionInput,
  SkillResourceCatalogResponse,
} from "../types";
import { humanReason, humanStatus } from "../utils/labels";
import { useI18n } from "../contexts/I18nContext";
import { SkillResourcesPanel } from "./SkillResourcesPanel";

interface Props {
  focus: CompiledRouteResult | null;
  coverage: CompiledRouteResult | null;
  budgetLimit: number;
  overrides: Record<string, "included" | "excluded">;
  onBudgetChange: (limit: number) => void;
  onToggleOverride: (entityId: string, decision: "included" | "excluded") => void;
  onApprove: (
    route: "focus" | "coverage",
    rationale: string,
    expectedCompilationFingerprint: string,
    idempotencyKey: string
  ) => Promise<boolean>;
  onGoToMap?: () => void;
  projectId?: string | null;
  skills?: ProjectSkillRecord[];
  resourceSelections?: Record<string, ResourceSelectionInput[]>;
  onResourceSelectionsChange?: (skillId: string, next: ResourceSelectionInput[]) => void;
  onResourceCatalogChanged?: () => Promise<void>;
}

const EMPTY_SKILLS: ProjectSkillRecord[] = [];
const EMPTY_RESOURCE_SELECTIONS: Record<string, ResourceSelectionInput[]> = {};

export function generateApprovalIdempotencyKey(): string {
  if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") {
    return `apr_${crypto.randomUUID()}`;
  }
  if (typeof crypto !== "undefined" && typeof crypto.getRandomValues === "function") {
    const bytes = new Uint8Array(16);
    crypto.getRandomValues(bytes);
    const hex = Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("");
    return `apr_${hex}`;
  }
  throw new Error("Fonte criptográfica indisponível para gerar Idempotency-Key.");
}

export function DecisionRoomView({
  focus,
  coverage,
  budgetLimit,
  overrides,
  onBudgetChange,
  onToggleOverride,
  onApprove,
  onGoToMap,
  projectId = null,
  skills = EMPTY_SKILLS,
  resourceSelections = EMPTY_RESOURCE_SELECTIONS,
  onResourceSelectionsChange,
  onResourceCatalogChanged,
}: Props) {
  const { t } = useI18n();
  const [selectedRoute, setSelectedRoute] = useState<"focus" | "coverage">("focus");
  const [rationale, setRationale] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [catalogs, setCatalogs] = useState<Record<string, SkillResourceCatalogResponse>>({});
  const [n3Error, setN3Error] = useState<string | null>(null);

  const enabledSkills = useMemo(() => skills.filter((s) => s.enabled), [skills]);

  const loadCatalogs = useCallback(async () => {
    if (!projectId || enabledSkills.length === 0) {
      setCatalogs((prev) => (Object.keys(prev).length === 0 ? prev : {}));
      return;
    }
    const entries = await Promise.all(
      enabledSkills.map(async (skl) => {
        try {
          const cat = await api.listSkillResources(projectId, skl.id);
          return [skl.id, cat] as const;
        } catch {
          return [skl.id, null] as const;
        }
      })
    );
    const next: Record<string, SkillResourceCatalogResponse> = {};
    for (const [id, cat] of entries) {
      if (cat) next[id] = cat;
    }
    setCatalogs(next);
  }, [projectId, enabledSkills]);

  useEffect(() => {
    void loadCatalogs();
  }, [loadCatalogs]);

  const activeRouteData = selectedRoute === "focus" ? focus : coverage;
  const canApproveActive = Boolean(activeRouteData?.can_approve);

  // Context Preflight: deriva 100% de activeRouteData (blockers, orçamento, can_approve) sem duplicar regras
  const preflightChecks = useMemo(() => {
    if (!activeRouteData) return [];
    const blockers = activeRouteData.blockers ?? [];
    const findBlocker = (codes: string[]) => blockers.find((b) => codes.includes(b.code));

    const bMandatory = findBlocker(["mandatory_not_approved", "mandatory_revoked"]);
    const bDeps = findBlocker(["required_dependency_missing"]);
    const bConflicts = findBlocker(["conflict_unresolved"]);
    const bSources = findBlocker(["mandatory_review_required"]);
    const bSecrets = findBlocker(["secret_detected"]);
    const bBudget = findBlocker(["over_budget"]);
    const budgetOk =
      !bBudget &&
      activeRouteData.available_tokens >= 0 &&
      activeRouteData.estimated_tokens <= activeRouteData.budget_limit;

    return [
      {
        key: "mandatory",
        label: t.preflight.checks.mandatory.label,
        ok: !bMandatory,
        detail: bMandatory ? bMandatory.message : t.preflight.checks.mandatory.ok,
      },
      {
        key: "dependencies",
        label: t.preflight.checks.dependencies.label,
        ok: !bDeps,
        detail: bDeps ? bDeps.message : t.preflight.checks.dependencies.ok,
      },
      {
        key: "conflicts",
        label: t.preflight.checks.conflicts.label,
        ok: !bConflicts,
        detail: bConflicts ? bConflicts.message : t.preflight.checks.conflicts.ok,
      },
      {
        key: "sources",
        label: t.preflight.checks.sources.label,
        ok: !bSources,
        detail: bSources ? bSources.message : t.preflight.checks.sources.ok,
      },
      {
        key: "secrets",
        label: t.preflight.checks.secrets.label,
        ok: !bSecrets,
        detail: bSecrets ? bSecrets.message : t.preflight.checks.secrets.ok,
      },
      {
        key: "budget",
        label: t.preflight.checks.budget.label,
        ok: budgetOk,
        detail: bBudget
          ? bBudget.message
          : budgetOk
          ? t.preflight.checks.budget.ok
          : `${activeRouteData.estimated_tokens} / ${activeRouteData.budget_limit} tok`,
      },
    ];
  }, [activeRouteData, t]);

  const preflightPassed = preflightChecks.filter((c) => c.ok).length;

  // UUID único por intenção de aprovação (mantido em retries da mesma intenção; renovado ao mudar rota/fingerprint/justificativa)
  const idempotencyKey = useMemo(
    () => generateApprovalIdempotencyKey(),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [selectedRoute, activeRouteData?.compilation_fingerprint, rationale]
  );

  const handleApprove = async () => {
    if (!rationale.trim() || !canApproveActive || !activeRouteData) return;
    setSubmitting(true);
    try {
      const ok = await onApprove(
        selectedRoute,
        rationale.trim(),
        activeRouteData.compilation_fingerprint,
        idempotencyKey
      );
      if (ok) {
        setRationale("");
      }
    } catch {
      // Erro já sinalizado pelo chamador; preserva a justificativa sem unhandled rejection
    } finally {
      setSubmitting(false);
    }
  };

  const renderRouteCard = (title: string, data: CompiledRouteResult | null, key: "focus" | "coverage") => {
    if (!data) return null;
    const isSelected = selectedRoute === key;
    const pct = Math.min(100, Math.round((data.estimated_tokens / data.budget_limit) * 100));
    const overBudget = data.available_tokens < 0;

    return (
      <div
        onClick={() => setSelectedRoute(key)}
        className={`flex cursor-pointer flex-col rounded-xl border p-4 transition ${
          isSelected
            ? "border-cyan-500 bg-panel shadow-lg shadow-cyan-500/10"
            : "border-borderSubtle bg-panel/70 hover:border-slate-600"
        }`}
      >
        <div className="mb-3 flex items-center justify-between">
          <div>
            <h3 className="text-base font-semibold text-slate-100">{title}</h3>
            <p className="text-xs text-slate-400">
              Estimador: <span className="font-mono">{data.estimator}</span> ({data.precision})
            </p>
          </div>
          <span
            className={`rounded-full px-2.5 py-0.5 text-xs font-medium ${
              data.status === "ok"
                ? "bg-emerald-500/20 text-emerald-300"
                : data.status === "needs_review"
                ? "bg-amber-500/20 text-amber-300"
                : "bg-rose-500/20 text-rose-300"
            }`}
          >
            {humanStatus(data.status)}
          </span>
        </div>

        <div className="mb-3">
          <div className="mb-1 flex justify-between text-xs text-slate-300">
            <span>
              Pacote estimado: <strong>{data.estimated_tokens}</strong> / {data.budget_limit} tok
            </span>
            <span className="text-sm font-medium text-slate-500">
              Base fixa+obrigatória: {data.fixed_tokens + data.required_tokens} tok
            </span>
          </div>
          <div className="h-2 w-full overflow-hidden rounded-full bg-canvas">
            <div
              className={`h-full transition-all ${
                overBudget ? "bg-rose-500" : "bg-cyan-400"
              }`}
              style={{ width: `${pct}%` }}
            />
          </div>
          <div className="mt-1 flex items-center justify-between text-[10px] text-slate-400">
            <span>Estimado: {data.estimated_tokens} tok</span>
            <span>{humanStatus(data.status)}</span>
          </div>
        </div>

        {data.blocking_reasons.length > 0 && (
          <div className="mb-3 rounded-lg border border-rose-500/40 bg-rose-500/10 p-2.5 text-xs text-rose-200">
            <div className="mb-1 flex items-center gap-1.5 font-semibold">
              <ShieldAlert className="h-4 w-4" /> {t.decisionRoom.warningsTitle}
            </div>
            {data.blocking_reasons.map((b, i) => (
              <p key={i}>• {b}</p>
            ))}
          </div>
        )}

        <div className="max-h-96 space-y-2 overflow-y-auto pr-1">
          {data.candidates.map((c) => {
            const isRequired = c.reason_code === "required_by_stage";
            const manual = overrides[c.entity_id];
            return (
              <div
                key={`${key}_${c.entity_id}`}
                className={`rounded-lg border p-2.5 text-xs ${
                  c.decision === "included"
                    ? "border-emerald-500/25 bg-canvas"
                    : "border-borderSubtle bg-canvas/40 opacity-70"
                }`}
              >
                <div className="flex items-start justify-between gap-2">
                  <div>
                    <div className="flex items-center gap-1.5">
                      <span className="font-medium text-slate-100">{c.title}</span>
                      {c.included_level && (
                        <span className="rounded bg-cyan-500/20 px-1.5 py-0.5 font-mono text-[10px] text-cyan-300">
                          {c.included_level}
                        </span>
                      )}
                      {manual && (
                        <span className="rounded bg-violet-500/20 px-1.5 py-0.5 text-[10px] text-violet-300">
                          override
                        </span>
                      )}
                    </div>
                    <p className="mt-0.5 text-[11px] text-slate-400">
                      <span className="font-medium text-cyan-300/90">{humanReason(c.reason_code)}:</span>{" "}
                      {c.reason_text}
                    </p>
                  </div>
                  <div className="flex shrink-0 items-center gap-1">
                    <span className="mr-1 font-mono text-[10px] text-slate-400">
                      {c.estimated_tokens}t
                    </span>
                    {!isRequired && c.reason_code !== "not_approved" && c.reason_code !== "review_required" && (
                      <>
                        <button
                          title="Incluir manualmente"
                          onClick={(e) => {
                            e.stopPropagation();
                            onToggleOverride(c.entity_id, "included");
                          }}
                          className="rounded bg-emerald-500/20 p-1 text-emerald-300 hover:bg-emerald-500/30"
                        >
                          <Check className="h-3.5 w-3.5" />
                        </button>
                        <button
                          title="Excluir manualmente"
                          onClick={(e) => {
                            e.stopPropagation();
                            onToggleOverride(c.entity_id, "excluded");
                          }}
                          className="rounded bg-rose-500/20 p-1 text-rose-300 hover:bg-rose-500/30"
                        >
                          <X className="h-3.5 w-3.5" />
                        </button>
                      </>
                    )}
                  </div>
                </div>
              </div>
            );
          })}
        </div>
      </div>
    );
  };

  return (
    <div className="mx-auto max-w-7xl space-y-6 p-6">
      <div className="flex flex-wrap items-center justify-between gap-4 rounded-xl border border-borderSubtle bg-panel p-4 shadow-card">
        <div>
          <h2 className="text-lg font-semibold text-slate-100">Sala de Decisão — Foco vs Cobertura</h2>
          <p className="text-xs text-slate-400">
            {t.decisionRoom.subtitle}
          </p>
        </div>
        <div className="flex items-center gap-3">
          <span className="text-xs text-slate-300">Teto B_limit:</span>
          <input
            type="range"
            min={300}
            max={3000}
            step={50}
            value={budgetLimit}
            onChange={(e) => onBudgetChange(Number(e.target.value))}
            className="w-44 accent-cyan-400"
          />
          <span className="w-20 font-mono text-sm text-cyan-400">{budgetLimit} tok</span>
        </div>
      </div>

      <div className="grid grid-cols-1 gap-5 lg:grid-cols-2">
        {renderRouteCard(t.decisionRoom.focusTitle, focus, "focus")}
        {renderRouteCard(t.decisionRoom.coverageTitle, coverage, "coverage")}
      </div>

      {/* Context Preflight — inspeção determinística consumindo blockers/can_approve do compilador */}
      {activeRouteData && (
        <div className="rounded-xl border border-borderSubtle bg-panel p-4 shadow-card">
          <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2">
              <ShieldCheck
                className={`h-4 w-4 ${
                  canApproveActive
                    ? "text-emerald-600 dark:text-emerald-400"
                    : "text-rose-600 dark:text-rose-400"
                }`}
              />
              <div>
                <h3 className="font-display text-sm font-semibold text-ink-primary">
                  {t.preflight.title} —{" "}
                  <span className="font-mono tabular-nums">{preflightPassed}/6</span>{" "}
                  <span className="font-sans text-xs font-normal text-ink-muted">
                    ({t.preflight.passedOf})
                  </span>
                </h3>
                <p className="text-[11px] text-ink-muted">{t.preflight.subtitle}</p>
              </div>
            </div>
            <span
              className={`rounded-full px-2.5 py-0.5 text-[11px] font-semibold ${
                canApproveActive
                  ? "bg-emerald-500/15 text-emerald-700 dark:text-emerald-300"
                  : "bg-rose-500/15 text-rose-700 dark:text-rose-300"
              }`}
            >
              {canApproveActive ? t.preflight.readyBadge : t.preflight.blockedBadge}
            </span>
          </div>

          <div className="grid grid-cols-1 gap-2 sm:grid-cols-2 lg:grid-cols-3">
            {preflightChecks.map((chk) => (
              <div
                key={chk.key}
                className={`rounded-lg border p-2.5 text-xs ${
                  chk.ok
                    ? "border-borderSubtle bg-canvas"
                    : "border-rose-500/40 bg-rose-500/5"
                }`}
              >
                <div className="flex items-center justify-between gap-2">
                  <span className="font-semibold text-ink-primary">{chk.label}</span>
                  <span
                    className={`rounded px-1.5 py-0.5 font-mono text-[10px] font-semibold ${
                      chk.ok
                        ? "bg-emerald-500/15 text-emerald-700 dark:text-emerald-300"
                        : "bg-rose-500/15 text-rose-700 dark:text-rose-300"
                    }`}
                  >
                    {chk.ok ? "OK" : "FAIL"}
                  </span>
                </div>
                <p className="mt-1 text-[11px] text-ink-muted">{chk.detail}</p>
                {!chk.ok && onGoToMap && (
                  <button
                    type="button"
                    onClick={onGoToMap}
                    className="mt-1.5 inline-flex items-center gap-1 text-[11px] font-medium text-brand-600 hover:underline dark:text-brand-400"
                  >
                    {t.preflight.fixInMap} <ArrowRight className="h-3 w-3" />
                  </button>
                )}
              </div>
            ))}
          </div>
        </div>
      )}

      <div className="rounded-xl border border-borderSubtle bg-panel p-4 shadow-card">
        <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
          <div>
            <h3 className="font-display text-sm font-semibold text-ink-primary">
              {t.decisionRoom.recordTitle}{" "}
              <span className="font-sans text-xs font-medium text-brand-600 dark:text-accent-cyan">
                ({t.decisionRoom.selectedRouteLabel}:{" "}
                {selectedRoute === "focus" ? t.graph.focus : t.graph.coverage})
              </span>
            </h3>
            <p className="mt-0.5 text-xs text-ink-muted">{t.decisionRoom.recordHelper}</p>
          </div>
        </div>
        <div className="mt-3 flex flex-col gap-3 sm:flex-row">
          <input
            value={rationale}
            onChange={(e) => setRationale(e.target.value)}
            placeholder={t.decisionRoom.rationalePlaceholder}
            className="flex-1 rounded-lg border border-borderSubtle bg-canvas px-3 py-2 text-sm text-ink-primary placeholder-ink-muted focus:border-brand-500 focus:outline-none"
          />
          <button
            disabled={!rationale.trim() || !canApproveActive || submitting}
            onClick={handleApprove}
            className="flex items-center justify-center gap-2 rounded-lg bg-brand-600 px-5 py-2 text-sm font-semibold text-white transition hover:bg-brand-500 disabled:opacity-40"
          >
            <CheckCircle2 className="h-4 w-4" />
            {!canApproveActive
              ? t.decisionRoom.approvalBlocked
              : submitting
              ? t.decisionRoom.freezingBtn
              : t.decisionRoom.approveBtn}
          </button>
        </div>
      </div>

      {projectId && enabledSkills.length > 0 && (
        <div className="space-y-3">
          {n3Error && (
            <div className="rounded-lg border border-rose-500/40 bg-rose-500/10 px-3 py-2 text-xs text-rose-300">
              {n3Error}
            </div>
          )}
          {enabledSkills.map((skl) => {
            const cat = catalogs[skl.id];
            if (!cat) return null;
            return (
              <SkillResourcesPanel
                key={skl.id}
                catalog={cat}
                selections={resourceSelections[skl.id] ?? []}
                onAuthorize={async (resourcePath, state, authRationale) => {
                  setN3Error(null);
                  try {
                    await api.authorizeSkillResource(projectId, skl.id, {
                      resource_path: resourcePath,
                      state,
                      rationale: authRationale ?? "",
                    });
                    await loadCatalogs();
                    if (onResourceCatalogChanged) await onResourceCatalogChanged();
                  } catch (err) {
                    setN3Error(err instanceof Error ? err.message : "Erro ao autorizar recurso N3.");
                  }
                }}
                onRevoke={async (decisionId, revokeRationale) => {
                  setN3Error(null);
                  try {
                    await api.revokeSkillResource(projectId, skl.id, {
                      decision_id: decisionId,
                      rationale: revokeRationale,
                    });
                    await loadCatalogs();
                    if (onResourceCatalogChanged) await onResourceCatalogChanged();
                  } catch (err) {
                    setN3Error(err instanceof Error ? err.message : "Erro ao revogar autorização N3.");
                  }
                }}
                onSelectionsChange={(next) => {
                  if (onResourceSelectionsChange) {
                    onResourceSelectionsChange(skl.id, next);
                  }
                }}
              />
            );
          })}
        </div>
      )}
    </div>
  );
}