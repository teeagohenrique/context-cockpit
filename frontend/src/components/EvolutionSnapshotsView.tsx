import { useCallback, useEffect, useState } from "react";
import { api } from "../api";
import { useI18n } from "../contexts/I18nContext";
import type { EvolutionComparison, EvolutionSnapshot } from "../types";

interface Props {
  projectId: string | null;
  onOpenSignals?: () => void;
}

export function EvolutionSnapshotsView({ projectId, onOpenSignals }: Props) {
  const { t } = useI18n();
  const s = t.snapshots;

  const [snapshots, setSnapshots] = useState<EvolutionSnapshot[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const [actor, setActor] = useState("");
  const [label, setLabel] = useState("");
  const [notes, setNotes] = useState("");
  const [capturing, setCapturing] = useState(false);

  const [fromId, setFromId] = useState("");
  const [toId, setToId] = useState("");
  const [comparing, setComparing] = useState(false);
  const [comparison, setComparison] = useState<EvolutionComparison | null>(null);

  const loadSnapshots = useCallback(async () => {
    if (!projectId) {
      setSnapshots([]);
      setComparison(null);
      return;
    }
    setLoading(true);
    setError(null);
    try {
      const list = await api.listEvolutionSnapshots(projectId);
      setSnapshots(list);
      if (list.length >= 2) {
        setToId((prev) => prev || list[0].id);
        setFromId((prev) => prev || list[list.length - 1].id);
      } else if (list.length === 1) {
        setFromId(list[0].id);
        setToId(list[0].id);
      } else {
        setFromId("");
        setToId("");
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setLoading(false);
    }
  }, [projectId]);

  useEffect(() => {
    void loadSnapshots();
  }, [loadSnapshots]);

  const handleCapture = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!projectId || !actor.trim()) return;
    setCapturing(true);
    setError(null);
    try {
      const created = await api.captureEvolutionSnapshot(projectId, {
        actor: actor.trim(),
        label: label.trim(),
        notes: notes.trim(),
      });
      setLabel("");
      setNotes("");
      const updated = [created, ...snapshots];
      setSnapshots(updated);
      if (updated.length >= 2) {
        setFromId(updated[1].id);
        setToId(created.id);
      } else {
        setFromId(created.id);
        setToId(created.id);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setCapturing(false);
    }
  };

  const handleCompare = async () => {
    if (!projectId || !fromId || !toId || fromId === toId) return;
    setComparing(true);
    setError(null);
    try {
      const res = await api.compareEvolutionSnapshots(projectId, fromId, toId);
      setComparison(res);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setComparing(false);
    }
  };

  if (!projectId) {
    return (
      <div className="p-6 text-sm text-ink-secondary">
        {s.noProject}
      </div>
    );
  }

  return (
    <div className="space-y-6 p-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2 className="text-lg font-semibold text-ink-primary">{s.title}</h2>
          <p className="text-xs text-ink-secondary">{s.subtitle}</p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          {onOpenSignals && (
            <button
              type="button"
              onClick={onOpenSignals}
              className="rounded-md border border-amber-500/40 bg-amber-500/10 px-3 py-1.5 text-xs font-medium text-amber-200 hover:bg-amber-500/20"
            >
              {s.openSignalsBtn}
            </button>
          )}
          <button
            type="button"
            onClick={() => void loadSnapshots()}
            disabled={loading}
            className="rounded-md border border-borderSubtle bg-panel px-3 py-1.5 text-xs font-medium text-ink-primary hover:bg-panelHover disabled:opacity-50"
          >
            {s.refreshBtn}
          </button>
        </div>
      </div>

      {error && (
        <div
          role="alert"
          className="rounded-md border border-rose-500/40 bg-rose-500/10 px-4 py-2 text-xs text-rose-300"
        >
          {error}
        </div>
      )}

      <form
        onSubmit={(e) => void handleCapture(e)}
        className="space-y-3 rounded-lg border border-borderSubtle bg-panel p-4"
      >
        <h3 className="text-sm font-semibold text-ink-primary">{s.formTitle}</h3>
        <div className="grid gap-3 md:grid-cols-3">
          <label className="flex flex-col gap-1 text-xs text-ink-secondary">
            <span>{s.actorLabel}</span>
            <input
              type="text"
              required
              value={actor}
              onChange={(e) => setActor(e.target.value)}
              placeholder={s.actorPlaceholder}
              className="rounded-md border border-borderSubtle bg-canvas px-3 py-1.5 text-xs text-ink-primary"
            />
          </label>
          <label className="flex flex-col gap-1 text-xs text-ink-secondary">
            <span>{s.labelLabel}</span>
            <input
              type="text"
              value={label}
              onChange={(e) => setLabel(e.target.value)}
              placeholder={s.labelPlaceholder}
              className="rounded-md border border-borderSubtle bg-canvas px-3 py-1.5 text-xs text-ink-primary"
            />
          </label>
          <label className="flex flex-col gap-1 text-xs text-ink-secondary">
            <span>{s.notesLabel}</span>
            <input
              type="text"
              value={notes}
              onChange={(e) => setNotes(e.target.value)}
              placeholder={s.notesPlaceholder}
              className="rounded-md border border-borderSubtle bg-canvas px-3 py-1.5 text-xs text-ink-primary"
            />
          </label>
        </div>
        <button
          type="submit"
          disabled={capturing || !actor.trim()}
          className="rounded-md bg-amber-500 px-3 py-1.5 text-xs font-semibold text-slate-950 hover:bg-amber-400 disabled:opacity-50"
        >
          {capturing ? s.capturingBtn : s.captureBtn}
        </button>
      </form>

      <div className="space-y-3 rounded-lg border border-borderSubtle bg-panel p-4">
        <h3 className="text-sm font-semibold text-ink-primary">{s.listTitle}</h3>
        {loading ? (
          <p className="text-xs text-ink-secondary">{s.loading}</p>
        ) : snapshots.length === 0 ? (
          <p className="text-xs text-ink-secondary">{s.emptyList}</p>
        ) : (
          <div className="space-y-2">
            {snapshots.map((snap) => (
              <div
                key={snap.id}
                className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-borderSubtle bg-canvas px-3 py-2 text-xs"
              >
                <div className="space-y-0.5">
                  <div className="flex items-center gap-2">
                    <span className="rounded bg-amber-500/20 px-1.5 py-0.5 font-mono font-semibold text-amber-300">
                      v{snap.version}
                    </span>
                    <span className="font-medium text-ink-primary">
                      {snap.label || snap.id}
                    </span>
                    <span className="text-ink-muted">· {snap.actor}</span>
                  </div>
                  {snap.notes && <p className="text-ink-secondary">{snap.notes}</p>}
                  <p className="font-mono text-[11px] text-ink-muted">
                    {s.hashLabel}: {snap.snapshot_hash}
                  </p>
                </div>
                <div className="text-right font-mono text-[11px] text-ink-secondary">
                  <div>{s.metricsSummary}</div>
                  <div className="text-ink-primary">
                    {snap.metrics.decisions_approved ?? 0} / {snap.metrics.memories_active ?? 0} /{" "}
                    {snap.metrics.executions_completed ?? 0} / {snap.metrics.integrations_applied ?? 0}
                  </div>
                </div>
              </div>
            ))}
          </div>
        )}
      </div>

      {snapshots.length >= 2 && (
        <div className="space-y-4 rounded-lg border border-borderSubtle bg-panel p-4">
          <h3 className="text-sm font-semibold text-ink-primary">{s.compareTitle}</h3>
          <div className="flex flex-wrap items-end gap-3">
            <label className="flex flex-col gap-1 text-xs text-ink-secondary">
              <span>{s.fromLabel}</span>
              <select
                value={fromId}
                onChange={(e) => setFromId(e.target.value)}
                className="rounded-md border border-borderSubtle bg-canvas px-3 py-1.5 text-xs text-ink-primary"
              >
                {snapshots.map((snap) => (
                  <option key={snap.id} value={snap.id}>
                    v{snap.version} {snap.label ? `— ${snap.label}` : `(${snap.id})`}
                  </option>
                ))}
              </select>
            </label>
            <label className="flex flex-col gap-1 text-xs text-ink-secondary">
              <span>{s.toLabel}</span>
              <select
                value={toId}
                onChange={(e) => setToId(e.target.value)}
                className="rounded-md border border-borderSubtle bg-canvas px-3 py-1.5 text-xs text-ink-primary"
              >
                {snapshots.map((snap) => (
                  <option key={snap.id} value={snap.id}>
                    v{snap.version} {snap.label ? `— ${snap.label}` : `(${snap.id})`}
                  </option>
                ))}
              </select>
            </label>
            <button
              type="button"
              disabled={comparing || !fromId || !toId || fromId === toId}
              onClick={() => void handleCompare()}
              className="rounded-md bg-emerald-500 px-3 py-1.5 text-xs font-semibold text-slate-950 hover:bg-emerald-400 disabled:opacity-50"
            >
              {comparing ? s.comparingBtn : s.compareBtn}
            </button>
          </div>
          {fromId === toId && (
            <p className="text-xs text-amber-300">{s.sameSnapshotHint}</p>
          )}

          {comparison && (
            <div className="space-y-4 border-t border-borderSubtle pt-3 text-xs">
              <div className="grid gap-3 md:grid-cols-2">
                <div className="rounded-md border border-emerald-500/30 bg-emerald-500/5 p-3">
                  <h4 className="mb-1.5 font-semibold text-emerald-300">{s.improvementsTitle}</h4>
                  {comparison.improvements.length === 0 ? (
                    <p className="text-ink-muted">{s.noImprovements}</p>
                  ) : (
                    <ul className="list-disc space-y-1 pl-4 text-ink-primary">
                      {comparison.improvements.map((item) => (
                        <li key={item}>{item}</li>
                      ))}
                    </ul>
                  )}
                </div>
                <div className="rounded-md border border-rose-500/30 bg-rose-500/5 p-3">
                  <h4 className="mb-1.5 font-semibold text-rose-300">{s.regressionsTitle}</h4>
                  {comparison.regressions.length === 0 ? (
                    <p className="text-ink-muted">{s.noRegressions}</p>
                  ) : (
                    <ul className="list-disc space-y-1 pl-4 text-ink-primary">
                      {comparison.regressions.map((item) => (
                        <li key={item}>{item}</li>
                      ))}
                    </ul>
                  )}
                </div>
              </div>

              <div>
                <h4 className="mb-1.5 font-semibold text-ink-primary">{s.deltasTitle}</h4>
                <div className="flex flex-wrap gap-2">
                  {Object.entries(comparison.summary_deltas)
                    .filter(([, delta]) => delta !== 0)
                    .map(([key, delta]) => (
                      <span
                        key={key}
                        className={`rounded border px-2 py-0.5 font-mono text-[11px] ${
                          delta > 0
                            ? "border-emerald-500/40 bg-emerald-500/10 text-emerald-300"
                            : "border-rose-500/40 bg-rose-500/10 text-rose-300"
                        }`}
                      >
                        {key}: {delta > 0 ? `+${delta}` : delta}
                      </span>
                    ))}
                </div>
              </div>

              <div className="space-y-2">
                <h4 className="font-semibold text-ink-primary">{s.dimensionsTitle}</h4>
                <div className="grid gap-2 md:grid-cols-2">
                  {Object.entries(comparison.dimensions).map(([dim, diff]) => {
                    const dimLabel =
                      s.dimensionNames[dim as keyof typeof s.dimensionNames] ?? dim;
                    return (
                      <div
                        key={dim}
                        className="rounded-md border border-borderSubtle bg-canvas p-2.5"
                      >
                        <div className="mb-1 font-semibold text-ink-primary">{dimLabel}</div>
                        <div className="space-y-0.5 text-[11px] text-ink-secondary">
                          <div>
                            {s.addedLabel}:{" "}
                            {diff.added.length ? diff.added.join(", ") : s.noneLabel}
                          </div>
                          <div>
                            {s.removedLabel}:{" "}
                            {diff.removed.length ? diff.removed.join(", ") : s.noneLabel}
                          </div>
                          <div>
                            {s.changedLabel}:{" "}
                            {diff.changed.length
                              ? diff.changed.map((c) => c.id).join(", ")
                              : s.noneLabel}
                          </div>
                        </div>
                      </div>
                    );
                  })}
                </div>
              </div>
            </div>
          )}
        </div>
      )}
    </div>
  );
}
