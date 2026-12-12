import { useState } from "react";
import { ChevronDown, ChevronRight, CheckCircle2, AlertTriangle, HelpCircle, HardDrive, FolderPlus } from "lucide-react";
import type { ContextSufficiency, OutcomeRecord, PackageRecord, ProjectMetrics } from "../types";
import { useI18n } from "../contexts/I18nContext";

interface Props {
  activePackage: PackageRecord | null;
  outcomes: OutcomeRecord[];
  metrics: ProjectMetrics | null;
  onRecordOutcome: (body: {
    harness: string;
    result: "success" | "partial" | "failed" | "aborted";
    tests_summary: string;
    actual_tokens: number | null;
    measurement_source: string | null;
    prep_time_minutes?: number | null;
    task_label?: string;
    alternative_route_note?: string;
    context_sufficiency?: ContextSufficiency;
    missing_context_categories?: string[];
    missing_context: string;
    unnecessary_context: string;
    rework_notes: string;
  }) => Promise<boolean>;
}

const MISSING_CATEGORY_KEYS = [
  "fact_or_rule",
  "previous_decision",
  "file_or_schema",
  "skill",
  "dependency",
  "constraint",
  "other",
] as const;

export function OutcomesView({ activePackage, outcomes, metrics, onRecordOutcome }: Props) {
  const { t, formatNumber } = useI18n();
  const [harness, setHarness] = useState("claude-code");
  const [result, setResult] = useState<"success" | "partial" | "failed" | "aborted">("success");
  const [sufficiency, setSufficiency] = useState<ContextSufficiency>("not_assessed");
  const [selectedCategories, setSelectedCategories] = useState<string[]>([]);
  const [showAdvanced, setShowAdvanced] = useState(false);
  const [showMetricsGuide, setShowMetricsGuide] = useState(false);

  const [taskLabel, setTaskLabel] = useState("");
  const [prepTime, setPrepTime] = useState("");
  const [altRouteNote, setAltRouteNote] = useState("");
  const [testsSummary, setTestsSummary] = useState("");
  const [actualTokens, setActualTokens] = useState("");
  const [source, setSource] = useState("");
  const [missing, setMissing] = useState("");
  const [unnecessary, setUnnecessary] = useState("");
  const [rework, setRework] = useState("");

  if (!activePackage) {
    return (
      <div className="mx-auto max-w-4xl p-8 text-center text-sm text-ink-muted">
        {t.outcomes.noPackage}
      </div>
    );
  }

  const toggleCategory = (catKey: string) => {
    setSelectedCategories((prev) =>
      prev.includes(catKey) ? prev.filter((k) => k !== catKey) : [...prev, catKey]
    );
  };

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    try {
      const parsedTokens = actualTokens ? Number(actualTokens) : null;
      const ok = await onRecordOutcome({
        harness,
        result,
        tests_summary: testsSummary,
        actual_tokens: parsedTokens,
        measurement_source:
          parsedTokens !== null ? source.trim() || "manual_log" : source.trim() || null,
        prep_time_minutes: prepTime ? Number(prepTime) : null,
        task_label: taskLabel.trim(),
        alternative_route_note: altRouteNote.trim(),
        context_sufficiency: sufficiency,
        missing_context_categories: sufficiency === "insufficient" ? selectedCategories : [],
        missing_context: sufficiency === "insufficient" ? missing.trim() : "",
        unnecessary_context: unnecessary.trim(),
        rework_notes: rework.trim(),
      });
      if (ok) {
        setSufficiency("not_assessed");
        setSelectedCategories([]);
        setTaskLabel("");
        setPrepTime("");
        setAltRouteNote("");
        setTestsSummary("");
        setActualTokens("");
        setMissing("");
        setUnnecessary("");
        setRework("");
      }
    } catch {
      // Erro sinalizado pelo chamador; preserva campos preenchidos
    }
  };

  const assessed = metrics?.sufficiency.assessed_count ?? 0;
  const sufficientCount = metrics?.sufficiency.sufficient_count ?? 0;
  const notAssessedCount = metrics?.sufficiency.not_assessed_count ?? 0;
  const sufficiencyPct = metrics?.sufficiency.sufficiency_rate_pct ?? null;

  return (
    <div className="mx-auto max-w-5xl space-y-6 p-6">
      {metrics && (
        <div className="space-y-3">
        <div className="grid grid-cols-1 gap-4 md:grid-cols-3">
          {/* Cartão 1: Tamanho dos pacotes */}
          <div className="rounded-xl border border-borderSubtle bg-panel p-5 shadow-card">
            <div className="flex items-center gap-2">
              <HardDrive className="h-4 w-4 text-brand-600 dark:text-brand-400" />
              <h2 className="text-sm font-semibold text-ink-primary">
                {t.outcomes.cardPackagesTitle}
              </h2>
            </div>
            <p className="mt-0.5 text-[11px] text-ink-muted">{t.outcomes.cardPackagesSub}</p>
            <div className="mt-3 space-y-1.5 text-xs tabular-nums text-ink-secondary">
              <p className="flex justify-between">
                <span>{t.outcomes.packagesApproved}</span>
                <strong className="text-ink-primary">{metrics.efficiency.packages_approved}</strong>
              </p>
              <p className="flex justify-between">
                <span>{t.outcomes.avgEstimated}</span>
                <strong className="text-brand-600 dark:text-accent-cyan">
                  {formatNumber(metrics.efficiency.avg_package_estimated_tokens)} tok
                </strong>
              </p>
              <p className="flex justify-between">
                <span>{t.outcomes.avgReal}</span>
                <strong className="text-ink-primary">
                  {metrics.efficiency.avg_harness_actual_tokens !== null
                    ? `${formatNumber(metrics.efficiency.avg_harness_actual_tokens)} tok`
                    : t.common.notAvailable}
                </strong>
              </p>
              {metrics.efficiency.avg_prep_time_minutes != null && (
                <p className="flex justify-between">
                  <span>{t.outcomes.avgPrepTime}</span>
                  <strong className="text-ink-primary">
                    {formatNumber(metrics.efficiency.avg_prep_time_minutes)} min
                  </strong>
                </p>
              )}
            </div>
          </div>

          {/* Cartão 2: Qualidade do contexto */}
          <div className="rounded-xl border border-borderSubtle bg-panel p-5 shadow-card">
            <div className="flex items-center gap-2">
              <AlertTriangle className="h-4 w-4 text-brand-600 dark:text-brand-400" />
              <h2 className="text-sm font-semibold text-ink-primary">
                {t.outcomes.cardQualityTitle}
              </h2>
            </div>
            <p className="mt-0.5 text-[11px] text-ink-muted">{t.outcomes.cardQualitySub}</p>
            <div className="mt-3 space-y-1.5 text-xs tabular-nums text-ink-secondary">
              {assessed > 0 && sufficiencyPct !== null ? (
                <div className="rounded-lg border border-borderSubtle bg-canvas p-3">
                  <div className="flex items-center gap-2">
                    <span className="font-display text-2xl font-bold text-brand-600 dark:text-accent-cyan">
                      {formatNumber(sufficiencyPct)}%
                    </span>
                  </div>
                  <p className="mt-1 text-[11px] text-ink-muted">
                    {sufficientCount} {t.outcomes.sufficiencySufficient} / {assessed}{" "}
                    {t.outcomes.sufficiencySample}
                    {notAssessedCount > 0
                      ? ` · ${notAssessedCount} ${t.outcomes.sufficiencyNotAssessed}`
                      : ""}
                  </p>
                </div>
              ) : (
                <p className="rounded-lg bg-canvas px-2.5 py-2 text-[11px] text-ink-muted">
                  {t.outcomes.sufficiencyNoData}
                  {notAssessedCount > 0
                    ? ` (${notAssessedCount} ${t.outcomes.sufficiencyNotAssessed})`
                    : ""}
                </p>
              )}
              <p className="flex justify-between pt-1">
                <span>{t.outcomes.tasksCompleted}</span>
                <strong className="text-ink-primary">
                  {metrics.sufficiency.success_count} / {metrics.sufficiency.partial_count}
                </strong>
              </p>
            </div>
          </div>

          {/* Cartão 3: Organização do projeto */}
          <div className="rounded-xl border border-borderSubtle bg-panel p-5 shadow-card">
            <div className="flex items-center gap-2">
              <FolderPlus className="h-4 w-4 text-brand-600 dark:text-brand-400" />
              <h2 className="text-sm font-semibold text-ink-primary">
                {t.outcomes.cardOrgTitle}
              </h2>
            </div>
            <p className="mt-0.5 text-[11px] text-ink-muted">{t.outcomes.cardOrgSub}</p>
            <div className="mt-3 space-y-1.5 text-xs tabular-nums text-ink-secondary">
              <p className="flex justify-between">
                <span>{t.outcomes.pendingItems}</span>
                <strong className="text-ink-primary">{metrics.governance.pending_items ?? 0}</strong>
              </p>
              <p className="flex justify-between">
                <span>{t.outcomes.reviewItems}</span>
                <strong
                  className={
                    metrics.governance.review_required_items > 0
                      ? "text-amber-600 dark:text-amber-300"
                      : "text-ink-primary"
                  }
                >
                  {metrics.governance.review_required_items}
                </strong>
              </p>
              <p className="flex justify-between">
                <span>{t.outcomes.conflictsItems}</span>
                <strong
                  className={
                    (metrics.governance.conflicts_count ?? 0) > 0
                      ? "text-rose-600 dark:text-rose-300"
                      : "text-ink-primary"
                  }
                >
                  {metrics.governance.conflicts_count ?? 0}
                </strong>
              </p>
              <p className="flex justify-between">
                <span>{t.outcomes.decisionsTotal}</span>
                <strong className="text-ink-primary">{metrics.governance.total_decisions}</strong>
              </p>
            </div>
          </div>
        </div>
        <div className="rounded-xl border border-borderSubtle bg-panel px-4 py-2.5 shadow-card">
          <button
            type="button"
            aria-expanded={showMetricsGuide}
            onClick={() => setShowMetricsGuide((v) => !v)}
            className="flex w-full items-center gap-1.5 text-left text-xs font-medium text-brand-600 hover:underline dark:text-brand-400"
          >
            <HelpCircle className="h-3.5 w-3.5 shrink-0" />
            <span className="flex-1">{t.outcomes.metricsGuideBtn}</span>
            {showMetricsGuide ? (
              <ChevronDown className="h-3.5 w-3.5 shrink-0" />
            ) : (
              <ChevronRight className="h-3.5 w-3.5 shrink-0" />
            )}
          </button>
          {showMetricsGuide && (
            <ul className="mt-2.5 space-y-1.5 border-t border-borderSubtle pt-2.5 text-[11px] leading-relaxed text-ink-secondary">
              <li>{t.outcomes.metricsGuideEstimated}</li>
              <li>{t.outcomes.metricsGuideReal}</li>
              <li>{t.outcomes.metricsGuideSufficiency}</li>
              <li>{t.outcomes.metricsGuideOrg}</li>
            </ul>
          )}
        </div>
        </div>
      )}

      {/* Aviso explícito de transparência local-first */}
      <div className="flex items-start gap-2.5 rounded-xl border border-brand-500/25 bg-brand-600/5 px-4 py-3 text-xs text-ink-secondary dark:bg-brand-500/10">
        <HardDrive className="mt-0.5 h-4 w-4 shrink-0 text-brand-600 dark:text-brand-400" />
        <p>{t.common.localPrivacyNotice}</p>
      </div>

      {/* Formulário progressivo de registro rápido */}
      <div className="rounded-xl border border-borderSubtle bg-panel p-5 shadow-card">
        <div className="flex items-center justify-between">
          <div>
            <h2 className="text-lg font-semibold text-ink-primary">
              {t.outcomes.formTitle} {activePackage.version}
            </h2>
            <p className="mt-0.5 text-xs text-ink-muted">
              {t.outcomes.formSubtitle}{" "}
              <strong className="text-ink-primary tabular-nums">
                {activePackage.estimated_tokens} tokens
              </strong>
              .
            </p>
          </div>
        </div>

        <form onSubmit={handleSubmit} className="mt-5 space-y-5">
          {/* Passo 1: Como foi a execução? */}
          <div>
            <p className="mb-2 text-xs font-semibold text-ink-primary">{t.outcomes.step1Question}</p>
            <div className="grid grid-cols-1 gap-2 sm:grid-cols-3">
              {(
                [
                  { id: "success", label: t.outcomes.resultSuccess },
                  { id: "partial", label: t.outcomes.resultPartial },
                  { id: "failed", label: t.outcomes.resultFailed },
                ] as const
              ).map((opt) => {
                const active = result === opt.id;
                return (
                  <button
                    key={opt.id}
                    type="button"
                    onClick={() => setResult(opt.id)}
                    aria-pressed={active}
                    className={`flex items-center justify-center gap-1.5 rounded-lg border px-3 py-2.5 text-xs font-medium transition ${
                      active
                        ? "border-brand-500 bg-brand-600/15 text-brand-700 dark:bg-brand-500/20 dark:text-ink-primary"
                        : "border-borderSubtle bg-canvas text-ink-secondary hover:border-brand-500/50"
                    }`}
                  >
                    {opt.label}
                  </button>
                );
              })}
            </div>
          </div>

          {/* Passo 2: O contexto fornecido foi suficiente? */}
          <div>
            <p className="mb-2 text-xs font-semibold text-ink-primary">{t.outcomes.step2Question}</p>
            <div className="grid grid-cols-1 gap-2 sm:grid-cols-3">
              {(
                [
                  {
                    id: "sufficient",
                    label: t.outcomes.suffSufficient,
                    icon: CheckCircle2,
                  },
                  {
                    id: "insufficient",
                    label: t.outcomes.suffInsufficient,
                    icon: AlertTriangle,
                  },
                  {
                    id: "not_assessed",
                    label: t.outcomes.suffNotAssessed,
                    icon: HelpCircle,
                  },
                ] as const
              ).map(({ id, label, icon: Icon }) => {
                const active = sufficiency === id;
                return (
                  <button
                    key={id}
                    type="button"
                    onClick={() => setSufficiency(id)}
                    aria-pressed={active}
                    className={`flex items-center justify-center gap-1.5 rounded-lg border px-3 py-2.5 text-xs font-medium transition ${
                      active
                        ? "border-brand-500 bg-brand-600/15 text-brand-700 dark:bg-brand-500/20 dark:text-ink-primary"
                        : "border-borderSubtle bg-canvas text-ink-secondary hover:border-brand-500/50"
                    }`}
                  >
                    <Icon className="h-3.5 w-3.5 shrink-0" />
                    {label}
                  </button>
                );
              })}
            </div>
          </div>

          {/* Cascata condicional: só aparece quando o usuário marca "Não, faltou contexto" */}
          {sufficiency === "insufficient" && (
            <div className="space-y-3 rounded-xl border border-amber-500/35 bg-amber-500/5 p-4">
              <p className="text-xs font-semibold text-amber-700 dark:text-amber-300">
                {t.outcomes.cascadeQuestion}
              </p>
              <div className="flex flex-wrap gap-2">
                {MISSING_CATEGORY_KEYS.map((catKey) => {
                  const active = selectedCategories.includes(catKey);
                  return (
                    <button
                      key={catKey}
                      type="button"
                      onClick={() => toggleCategory(catKey)}
                      aria-pressed={active}
                      className={`rounded-full border px-3 py-1 text-xs font-medium transition ${
                        active
                          ? "border-amber-500 bg-amber-500/20 text-amber-800 dark:text-amber-200"
                          : "border-borderSubtle bg-canvas text-ink-secondary hover:border-amber-500/50"
                      }`}
                    >
                      {t.outcomes.missingCategories[catKey]}
                    </button>
                  );
                })}
              </div>
              <input
                value={missing}
                onChange={(e) => setMissing(e.target.value)}
                placeholder={t.outcomes.cascadeExplainPlaceholder}
                className="w-full rounded-lg border border-borderSubtle bg-canvas px-3 py-2 text-xs text-ink-primary focus:border-brand-500 focus:outline-none"
              />
            </div>
          )}

          {/* Área recolhida: detalhes opcionais */}
          <details
            open={showAdvanced}
            onToggle={(e) => setShowAdvanced((e.target as HTMLDetailsElement).open)}
            className="rounded-xl border border-borderSubtle bg-canvas/50"
          >
            <summary className="flex cursor-pointer list-none items-center gap-2 px-4 py-2.5 text-xs font-medium text-ink-secondary hover:text-ink-primary">
              {showAdvanced ? (
                <ChevronDown className="h-3.5 w-3.5 text-brand-500" />
              ) : (
                <ChevronRight className="h-3.5 w-3.5 text-brand-500" />
              )}
              {showAdvanced ? t.outcomes.hideAdvanced : t.outcomes.showAdvanced}
            </summary>
            <div className="grid grid-cols-1 gap-3 border-t border-borderSubtle p-4 md:grid-cols-2">
              <input
                value={taskLabel}
                onChange={(e) => setTaskLabel(e.target.value)}
                placeholder={t.outcomes.taskLabelPlaceholder}
                className="rounded-lg border border-borderSubtle bg-canvas px-3 py-2 text-xs text-ink-primary focus:border-brand-500 focus:outline-none"
              />
              <input
                value={prepTime}
                onChange={(e) => setPrepTime(e.target.value)}
                type="number"
                step="0.5"
                min="0"
                placeholder={t.outcomes.prepTimePlaceholder}
                className="rounded-lg border border-borderSubtle bg-canvas px-3 py-2 text-xs text-ink-primary focus:border-brand-500 focus:outline-none"
              />
              <input
                value={harness}
                onChange={(e) => setHarness(e.target.value)}
                placeholder={t.outcomes.harnessPlaceholder}
                className="rounded-lg border border-borderSubtle bg-canvas px-3 py-2 text-xs text-ink-primary focus:border-brand-500 focus:outline-none"
              />
              <input
                value={actualTokens}
                onChange={(e) => setActualTokens(e.target.value)}
                type="number"
                min="0"
                placeholder={t.outcomes.actualTokensPlaceholder}
                className="rounded-lg border border-borderSubtle bg-canvas px-3 py-2 text-xs text-ink-primary focus:border-brand-500 focus:outline-none"
              />
              <input
                value={source}
                onChange={(e) => setSource(e.target.value)}
                placeholder={t.outcomes.sourcePlaceholder}
                className="rounded-lg border border-borderSubtle bg-canvas px-3 py-2 text-xs text-ink-primary focus:border-brand-500 focus:outline-none"
              />
              <input
                value={testsSummary}
                onChange={(e) => setTestsSummary(e.target.value)}
                placeholder={`Resumo de testes (${t.outcomes.testsPlaceholder})`}
                className="rounded-lg border border-borderSubtle bg-canvas px-3 py-2 text-xs text-ink-primary focus:border-brand-500 focus:outline-none"
              />
              <input
                value={unnecessary}
                onChange={(e) => setUnnecessary(e.target.value)}
                placeholder={t.outcomes.unnecessaryPlaceholder}
                className="rounded-lg border border-borderSubtle bg-canvas px-3 py-2 text-xs text-ink-primary focus:border-brand-500 focus:outline-none"
              />
              <input
                value={altRouteNote}
                onChange={(e) => setAltRouteNote(e.target.value)}
                placeholder={t.outcomes.altRoutePlaceholder}
                className="rounded-lg border border-borderSubtle bg-canvas px-3 py-2 text-xs text-ink-primary focus:border-brand-500 focus:outline-none"
              />
              <textarea
                value={rework}
                onChange={(e) => setRework(e.target.value)}
                rows={2}
                placeholder={t.outcomes.reworkPlaceholder}
                className="rounded-lg border border-borderSubtle bg-canvas px-3 py-2 text-xs text-ink-primary focus:border-brand-500 focus:outline-none md:col-span-2"
              />
            </div>
          </details>

          <button
            type="submit"
            className="w-full rounded-lg bg-brand-600 py-2.5 text-xs font-semibold text-white transition hover:bg-brand-500"
          >
            {t.outcomes.saveBtn}
          </button>
        </form>
      </div>

      {/* Histórico de resultados registrados */}
      {outcomes.length > 0 && (
        <div className="space-y-2.5">
          <h3 className="text-xs font-semibold uppercase tracking-wider text-ink-muted">
            {t.outcomes.recordedTitle} ({outcomes.length})
          </h3>
          {outcomes.map((o) => {
            const suff = o.context_sufficiency ?? "not_assessed";
            return (
              <div
                key={o.id}
                className="rounded-xl border border-borderSubtle bg-panel p-4 text-xs shadow-card"
              >
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="font-semibold text-ink-primary">
                      {o.task_label || o.harness}
                    </span>
                    <span className="rounded-full bg-brand-600/15 px-2 py-0.5 text-[11px] font-medium text-brand-700 dark:text-accent-cyan">
                      {o.result}
                    </span>
                    <span
                      className={`rounded-full px-2 py-0.5 text-[11px] font-medium ${
                        suff === "sufficient"
                          ? "bg-emerald-500/15 text-emerald-700 dark:text-emerald-300"
                          : suff === "insufficient"
                          ? "bg-amber-500/15 text-amber-700 dark:text-amber-300"
                          : "bg-canvas text-ink-muted"
                      }`}
                    >
                      {t.outcomes.sufficiencyBadge[suff]}
                    </span>
                  </div>
                  <span className="font-mono text-[11px] tabular-nums text-ink-muted">
                    {t.outcomes.realTokensLabel}: {o.actual_tokens ?? t.common.notInformed} (
                    {o.measurement_source ?? "n/a"})
                  </span>
                </div>
                {o.tests_summary && (
                  <p className="mt-1.5 text-ink-secondary">Testes: {o.tests_summary}</p>
                )}
                {o.missing_context && (
                  <p className="mt-1 text-amber-700 dark:text-amber-300">
                    Faltou: {o.missing_context}
                  </p>
                )}
                {o.rework_notes && <p className="mt-1 text-ink-muted">{o.rework_notes}</p>}
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}