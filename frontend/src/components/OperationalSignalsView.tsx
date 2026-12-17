import { useCallback, useEffect, useState } from "react";
import { api } from "../api";
import { useI18n } from "../contexts/I18nContext";
import type {
  ProjectSignalsReport,
  RecommendationDecisionType,
} from "../types";

type TargetTab = "memory" | "planning" | "governance" | "decisions" | "execution" | "evolution";

interface Props {
  projectId: string | null;
  onNavigate?: (area: TargetTab) => void;
}

export function OperationalSignalsView({ projectId, onNavigate }: Props) {
  const { t } = useI18n();
  const s = t.signals;

  const [report, setReport] = useState<ProjectSignalsReport | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const [actor, setActor] = useState("");
  const [rationale, setRationale] = useState("");
  const [objectiveEdits, setObjectiveEdits] = useState<Record<string, string>>({});
  const [submittingKey, setSubmittingKey] = useState<string | null>(null);

  const loadSignals = useCallback(async () => {
    if (!projectId) {
      setReport(null);
      return;
    }
    setLoading(true);
    setError(null);
    try {
      const data = await api.getProjectSignals(projectId);
      setReport(data);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setLoading(false);
    }
  }, [projectId]);

  useEffect(() => {
    void loadSignals();
  }, [loadSignals]);

  const handleDecide = async (
    recommendationKey: string,
    decision: RecommendationDecisionType
  ) => {
    if (!projectId || !actor.trim() || !rationale.trim()) return;
    setSubmittingKey(recommendationKey);
    setError(null);
    try {
      const modObj = objectiveEdits[recommendationKey]?.trim();
      await api.decideRecommendation(projectId, recommendationKey, {
        decision,
        actor: actor.trim(),
        rationale: rationale.trim(),
        modifications:
          decision === "modified_and_accepted" && modObj ? { objective: modObj } : {},
      });
      await loadSignals();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setSubmittingKey(null);
    }
  };

  if (!projectId) {
    return <div className="p-6 text-sm text-ink-secondary">{s.noProject}</div>;
  }

  return (
    <div className="space-y-6 p-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2 className="text-lg font-semibold text-ink-primary">{s.title}</h2>
          <p className="text-xs text-ink-secondary">{s.subtitle}</p>
        </div>
        <button
          type="button"
          onClick={() => void loadSignals()}
          disabled={loading}
          className="rounded-md border border-borderSubtle bg-panel px-3 py-1.5 text-xs font-medium text-ink-primary hover:bg-panelHover disabled:opacity-50"
        >
          {s.refreshBtn}
        </button>
      </div>

      <div className="rounded-md border border-amber-500/30 bg-amber-500/10 px-4 py-2 text-xs text-amber-200">
        {s.governanceNotice}
      </div>

      {error && (
        <div
          role="alert"
          className="rounded-md border border-rose-500/40 bg-rose-500/10 px-4 py-2 text-xs text-rose-300"
        >
          {error}
        </div>
      )}

      {loading && !report ? (
        <p className="text-xs text-ink-secondary">{s.loading}</p>
      ) : (
        report && (
          <>
            <div className="rounded-lg border border-borderSubtle bg-panel p-4">
              <h3 className="mb-2 text-xs font-semibold uppercase tracking-wide text-ink-secondary">
                {s.coverageTitle}
              </h3>
              <div className="flex flex-wrap gap-2">
                {Object.entries(report.coverage).map(([k, v]) => (
                  <span
                    key={k}
                    className="rounded border border-borderSubtle bg-canvas px-2 py-0.5 font-mono text-[11px] text-ink-primary"
                  >
                    {k}: {v}
                  </span>
                ))}
              </div>
            </div>

            <div className="space-y-3 rounded-lg border border-borderSubtle bg-panel p-4">
              <h3 className="text-sm font-semibold text-ink-primary">{s.signalsTitle}</h3>
              <div className="space-y-2.5">
                {report.signals.map((sig) => (
                  <div
                    key={sig.signal_id}
                    className="space-y-1.5 rounded-md border border-borderSubtle bg-canvas p-3 text-xs"
                  >
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <span className="font-semibold text-ink-primary">{sig.title}</span>
                      <div className="flex items-center gap-2 font-mono text-[11px]">
                        <span className="rounded bg-slate-800 px-1.5 py-0.5 text-amber-300">
                          {s.categories[sig.category]}
                        </span>
                        <span className="rounded bg-slate-800 px-1.5 py-0.5 text-sky-300">
                          {s.confidenceLabel}: {s.confidenceLabels[sig.confidence]}
                        </span>
                      </div>
                    </div>
                    <p className="text-ink-secondary">{sig.explanation}</p>
                    <div className="flex flex-wrap gap-4 text-[11px] text-ink-muted">
                      <span>
                        {s.frequencyLabel}: <strong className="text-ink-primary">{sig.frequency}</strong>
                      </span>
                      <span>
                        {s.recurrenceLabel}: <strong className="text-ink-primary">{sig.recurrence}</strong>
                      </span>
                      <span>
                        {s.impactLabel}: <strong className="text-ink-primary">{sig.impact}</strong>
                      </span>
                    </div>
                    <div className="text-[11px] text-ink-muted">
                      {s.relatedIdsLabel}:{" "}
                      <span className="font-mono text-ink-secondary">
                        {sig.related_ids.length ? sig.related_ids.join(", ") : s.noRelatedIds}
                      </span>
                    </div>
                  </div>
                ))}
              </div>
            </div>

            <div className="space-y-4 rounded-lg border border-borderSubtle bg-panel p-4">
              <h3 className="text-sm font-semibold text-ink-primary">{s.recommendationsTitle}</h3>

              {report.recommendations.length > 0 && (
                <div className="grid gap-3 md:grid-cols-2">
                  <label className="flex flex-col gap-1 text-xs text-ink-secondary">
                    <span>{s.actorLabel}</span>
                    <input
                      type="text"
                      value={actor}
                      onChange={(e) => setActor(e.target.value)}
                      placeholder={s.actorPlaceholder}
                      className="rounded-md border border-borderSubtle bg-canvas px-3 py-1.5 text-xs text-ink-primary"
                    />
                  </label>
                  <label className="flex flex-col gap-1 text-xs text-ink-secondary">
                    <span>{s.rationaleLabel}</span>
                    <input
                      type="text"
                      value={rationale}
                      onChange={(e) => setRationale(e.target.value)}
                      placeholder={s.rationalePlaceholder}
                      className="rounded-md border border-borderSubtle bg-canvas px-3 py-1.5 text-xs text-ink-primary"
                    />
                  </label>
                </div>
              )}

              {report.recommendations.length === 0 ? (
                <p className="text-xs text-ink-secondary">{s.noRecommendations}</p>
              ) : (
                <div className="space-y-3">
                  {report.recommendations.map((rec) => {
                    const isTerminal =
                      rec.current_decision === "accepted" ||
                      rec.current_decision === "modified_and_accepted" ||
                      rec.current_decision === "rejected";
                    const busy = submittingKey === rec.recommendation_key;
                    const canAct = !isTerminal && !busy && Boolean(actor.trim() && rationale.trim());
                    return (
                      <div
                        key={rec.recommendation_key}
                        className="space-y-2 rounded-md border border-borderSubtle bg-canvas p-3 text-xs"
                      >
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <div>
                            <div className="font-semibold text-ink-primary">{rec.proposed_title}</div>
                            <div className="text-ink-secondary">{rec.proposed_objective}</div>
                          </div>
                          {onNavigate && (
                            <button
                              type="button"
                              onClick={() => onNavigate(rec.target_area as TargetTab)}
                              className="rounded border border-borderSubtle px-2 py-1 text-[11px] text-ink-primary hover:bg-panelHover"
                            >
                              {s.openAreaBtn} ({rec.target_area})
                            </button>
                          )}
                        </div>

                        {rec.action_kind === "create_draft_plan" && !isTerminal && (
                          <label className="flex flex-col gap-1 text-[11px] text-ink-secondary">
                            <span>{s.modifyObjectiveLabel}</span>
                            <input
                              type="text"
                              value={objectiveEdits[rec.recommendation_key] ?? ""}
                              onChange={(e) =>
                                setObjectiveEdits((prev) => ({
                                  ...prev,
                                  [rec.recommendation_key]: e.target.value,
                                }))
                              }
                              placeholder={rec.proposed_objective}
                              className="rounded-md border border-borderSubtle bg-panel px-2.5 py-1 text-xs text-ink-primary"
                            />
                          </label>
                        )}

                        {rec.current_decision && (
                          <div className="rounded border border-emerald-500/30 bg-emerald-500/10 px-2.5 py-1 text-[11px] text-emerald-200">
                            {s.statusLabel}: <strong>{s.decisionLabels[rec.current_decision]}</strong>{" "}
                            · {rec.decided_by}
                            {rec.created_plan_id && (
                              <span className="ml-2 font-mono">
                                ({s.createdPlanLabel}: {rec.created_plan_id})
                              </span>
                            )}
                          </div>
                        )}

                        {!isTerminal && (
                          <div className="flex flex-wrap gap-2 pt-1">
                            <button
                              type="button"
                              disabled={!canAct}
                              onClick={() => void handleDecide(rec.recommendation_key, "accepted")}
                              className="rounded bg-emerald-500 px-2.5 py-1 text-xs font-semibold text-slate-950 hover:bg-emerald-400 disabled:opacity-50"
                            >
                              {s.acceptBtn}
                            </button>
                            {rec.action_kind === "create_draft_plan" && (
                              <button
                                type="button"
                                disabled={!canAct}
                                onClick={() =>
                                  void handleDecide(rec.recommendation_key, "modified_and_accepted")
                                }
                                className="rounded bg-amber-500 px-2.5 py-1 text-xs font-semibold text-slate-950 hover:bg-amber-400 disabled:opacity-50"
                              >
                                {s.modifyAcceptBtn}
                              </button>
                            )}
                            <button
                              type="button"
                              disabled={!canAct}
                              onClick={() => void handleDecide(rec.recommendation_key, "deferred")}
                              className="rounded border border-borderSubtle bg-panel px-2.5 py-1 text-xs text-ink-primary hover:bg-panelHover disabled:opacity-50"
                            >
                              {s.deferBtn}
                            </button>
                            <button
                              type="button"
                              disabled={!canAct}
                              onClick={() => void handleDecide(rec.recommendation_key, "rejected")}
                              className="rounded border border-rose-500/40 bg-rose-500/10 px-2.5 py-1 text-xs text-rose-300 hover:bg-rose-500/20 disabled:opacity-50"
                            >
                              {s.rejectBtn}
                            </button>
                          </div>
                        )}
                      </div>
                    );
                  })}
                </div>
              )}
            </div>

            <div className="space-y-2 rounded-lg border border-borderSubtle bg-panel p-4">
              <h3 className="text-sm font-semibold text-ink-primary">{s.historyTitle}</h3>
              {report.decision_history.length === 0 ? (
                <p className="text-xs text-ink-secondary">{s.noHistory}</p>
              ) : (
                <div className="space-y-1.5 text-xs">
                  {report.decision_history.map((item) => (
                    <div
                      key={item.id}
                      className="flex flex-wrap items-center justify-between gap-2 rounded border border-borderSubtle bg-canvas px-3 py-1.5"
                    >
                      <span>
                        <strong>{s.decisionLabels[item.decision]}</strong> · {item.actor} —{" "}
                        {item.rationale}
                      </span>
                      <span className="font-mono text-[11px] text-ink-muted">
                        {item.created_plan_id ?? item.recommendation_key}
                      </span>
                    </div>
                  ))}
                </div>
              )}
            </div>
          </>
        )
      )}
    </div>
  );
}
