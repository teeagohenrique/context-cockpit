import { useState } from "react";
import { ArrowDown, ArrowUp, Check, FileText, ShieldAlert, ShieldCheck, X } from "lucide-react";
import type { ResourceSelectionInput, SkillResourceCatalogResponse } from "../types";
import { humanResourceState } from "../utils/labels";
import { useI18n } from "../contexts/I18nContext";

interface Props {
  catalog: SkillResourceCatalogResponse;
  selections: ResourceSelectionInput[];
  onAuthorize: (
    resourcePath: string,
    state: "pending" | "authorized" | "denied",
    rationale?: string
  ) => Promise<void>;
  onRevoke: (decisionId: string, rationale: string) => Promise<void>;
  onSelectionsChange: (next: ResourceSelectionInput[]) => void;
}

const STATE_BADGE_CLASSES: Record<string, string> = {
  not_reviewed: "bg-slate-700/60 text-slate-200",
  pending: "bg-amber-500/20 text-amber-300",
  authorized: "bg-emerald-500/20 text-emerald-300",
  denied: "bg-rose-500/20 text-rose-300",
  revoked: "bg-orange-500/20 text-orange-300",
};

export function SkillResourcesPanel({
  catalog,
  selections,
  onAuthorize,
  onRevoke,
  onSelectionsChange,
}: Props) {
  const { t } = useI18n();
  const [denyingPath, setDenyingPath] = useState<string | null>(null);
  const [denyRationale, setDenyRationale] = useState("");
  const [revokingDecisionId, setRevokingDecisionId] = useState<string | null>(null);
  const [revokeRationale, setRevokeRationale] = useState("");
  const [busy, setBusy] = useState(false);

  const orderedSelections = [...selections].sort((a, b) => a.priority - b.priority);

  const reindex = (items: ResourceSelectionInput[]): ResourceSelectionInput[] =>
    items.map((item, idx) => ({ ...item, priority: idx }));

  const toggleSelect = (resourcePath: string, observedCommitSha: string) => {
    const exists = orderedSelections.some((s) => s.resource_path === resourcePath);
    if (exists) {
      onSelectionsChange(
        reindex(orderedSelections.filter((s) => s.resource_path !== resourcePath))
      );
      return;
    }
    if (orderedSelections.length >= catalog.max_selected_per_skill) return;
    onSelectionsChange(
      reindex([
        ...orderedSelections,
        { resource_path: resourcePath, priority: orderedSelections.length, observed_commit_sha: observedCommitSha },
      ])
    );
  };

  const movePriority = (resourcePath: string, delta: -1 | 1) => {
    const idx = orderedSelections.findIndex((s) => s.resource_path === resourcePath);
    if (idx < 0) return;
    const targetIdx = idx + delta;
    if (targetIdx < 0 || targetIdx >= orderedSelections.length) return;
    const copy = [...orderedSelections];
    const [moved] = copy.splice(idx, 1);
    copy.splice(targetIdx, 0, moved);
    onSelectionsChange(reindex(copy));
  };

  const handleConfirmDeny = async (resourcePath: string) => {
    if (!denyRationale.trim()) return;
    setBusy(true);
    try {
      await onAuthorize(resourcePath, "denied", denyRationale.trim());
      setDenyingPath(null);
      setDenyRationale("");
    } finally {
      setBusy(false);
    }
  };

  const handleConfirmRevoke = async (decisionId: string) => {
    if (!revokeRationale.trim()) return;
    setBusy(true);
    try {
      await onRevoke(decisionId, revokeRationale.trim());
      setRevokingDecisionId(null);
      setRevokeRationale("");
    } finally {
      setBusy(false);
    }
  };

  if (catalog.resources.length === 0) {
    return (
      <div className="rounded-lg border border-borderSubtle bg-canvas p-3 text-xs text-ink-muted">
        {t.n3Resources.emptyCatalog}
      </div>
    );
  }

  return (
    <div className="space-y-3 rounded-xl border border-borderSubtle bg-panel p-4 shadow-card">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h4 className="flex items-center gap-1.5 text-sm font-semibold text-ink-primary">
            <ShieldCheck className="h-4 w-4 text-brand-500" />
            {t.n3Resources.title} — {catalog.skill_name}
          </h4>
          <p className="text-xs text-ink-muted">{t.n3Resources.subtitle}</p>
        </div>
        <span className="rounded bg-canvas px-2 py-0.5 font-mono text-[11px] text-ink-secondary">
          {orderedSelections.length}/{catalog.max_selected_per_skill} S1
        </span>
      </div>

      <div className="space-y-2.5">
        {catalog.resources.map((res) => {
          const selectionIdx = orderedSelections.findIndex(
            (s) => s.resource_path === res.resource_path
          );
          const isSelected = selectionIdx >= 0;
          const canAuthorize = res.preview_status === "ok";
          const canRevoke =
            res.effective_state === "authorized" && Boolean(res.latest_decision_id);

          return (
            <div
              key={res.resource_path}
              className="space-y-2 rounded-lg border border-borderSubtle bg-canvas p-3 text-xs"
            >
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex flex-wrap items-center gap-2">
                  <FileText className="h-3.5 w-3.5 text-brand-500" />
                  <span className="font-mono font-medium text-ink-primary">
                    {res.resource_path}
                  </span>
                  <span
                    className={`rounded px-2 py-0.5 text-[11px] font-medium ${
                      STATE_BADGE_CLASSES[res.effective_state] ?? "bg-slate-700 text-slate-200"
                    }`}
                  >
                    {humanResourceState(res.effective_state)}
                  </span>
                </div>

                <div className="flex flex-wrap items-center gap-2 font-mono text-[11px] text-ink-muted">
                  <span>
                    {t.n3Resources.originLabel}: {res.origin_type} ·{" "}
                    {res.observed_commit_sha.slice(0, 7)}
                  </span>
                  <span>
                    {res.estimated_tokens !== null ? `${res.estimated_tokens} tokens` : "—"}
                  </span>
                  {res.latest_decision_id && (
                    <span>
                      {t.n3Resources.decisionLabel}: {res.latest_decision_id}
                    </span>
                  )}
                </div>
              </div>

              {res.preview_status === "ok" && res.preview !== null ? (
                <pre className="max-h-28 overflow-auto whitespace-pre-wrap rounded border border-borderSubtle bg-panel p-2 font-mono text-[11px] text-ink-secondary">
                  {res.preview}
                </pre>
              ) : (
                <div className="flex items-center gap-1.5 rounded border border-amber-500/30 bg-amber-500/10 px-2.5 py-1.5 text-[11px] text-amber-300">
                  <ShieldAlert className="h-3.5 w-3.5 shrink-0" />
                  <span>
                    {res.preview_status}: {res.status_note}
                  </span>
                </div>
              )}

              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex flex-wrap items-center gap-1.5">
                  <button
                    type="button"
                    disabled={!canAuthorize || busy || res.effective_state === "authorized"}
                    onClick={() => void onAuthorize(res.resource_path, "authorized")}
                    className="flex items-center gap-1 rounded bg-emerald-600 px-2.5 py-1 text-[11px] font-medium text-white disabled:cursor-not-allowed disabled:opacity-40 hover:bg-emerald-500"
                  >
                    <Check className="h-3 w-3" /> {t.n3Resources.authorizeBtn}
                  </button>
                  <button
                    type="button"
                    disabled={busy}
                    onClick={() => void onAuthorize(res.resource_path, "pending")}
                    className="rounded border border-borderSubtle bg-panel px-2 py-1 text-[11px] text-ink-secondary hover:border-brand-500"
                  >
                    {t.n3Resources.pendingBtn}
                  </button>
                  <button
                    type="button"
                    disabled={busy}
                    onClick={() => {
                      setDenyingPath(res.resource_path);
                      setRevokingDecisionId(null);
                    }}
                    className="flex items-center gap-1 rounded bg-rose-600/80 px-2 py-1 text-[11px] font-medium text-white hover:bg-rose-500"
                  >
                    <X className="h-3 w-3" /> {t.n3Resources.denyBtn}
                  </button>
                  {canRevoke && res.latest_decision_id && (
                    <button
                      type="button"
                      disabled={busy}
                      onClick={() => {
                        setRevokingDecisionId(res.latest_decision_id);
                        setDenyingPath(null);
                      }}
                      className="rounded border border-orange-500/50 bg-orange-500/10 px-2 py-1 text-[11px] font-medium text-orange-300 hover:bg-orange-500/20"
                    >
                      {t.n3Resources.revokeBtn}
                    </button>
                  )}
                </div>

                {res.effective_state === "authorized" && (
                  <div className="flex items-center gap-1.5">
                    <label className="flex cursor-pointer items-center gap-1.5 text-[11px] text-ink-primary">
                      <input
                        type="checkbox"
                        checked={isSelected}
                        onChange={() =>
                          toggleSelect(res.resource_path, res.observed_commit_sha)
                        }
                      />
                      <span>{t.n3Resources.includeInCompile}</span>
                    </label>
                    {isSelected && (
                      <div className="flex items-center gap-1">
                        <span className="rounded bg-brand-600/20 px-1.5 py-0.5 font-mono text-[10px] text-brand-400">
                          #{selectionIdx + 1}
                        </span>
                        <button
                          type="button"
                          aria-label={t.n3Resources.priorityUp}
                          disabled={selectionIdx === 0}
                          onClick={() => movePriority(res.resource_path, -1)}
                          className="rounded border border-borderSubtle p-0.5 text-ink-secondary disabled:opacity-40"
                        >
                          <ArrowUp className="h-3 w-3" />
                        </button>
                        <button
                          type="button"
                          aria-label={t.n3Resources.priorityDown}
                          disabled={selectionIdx === orderedSelections.length - 1}
                          onClick={() => movePriority(res.resource_path, 1)}
                          className="rounded border border-borderSubtle p-0.5 text-ink-secondary disabled:opacity-40"
                        >
                          <ArrowDown className="h-3 w-3" />
                        </button>
                      </div>
                    )}
                  </div>
                )}
              </div>

              {denyingPath === res.resource_path && (
                <div className="flex flex-wrap items-center gap-2 rounded border border-rose-500/40 bg-panel p-2">
                  <input
                    value={denyRationale}
                    onChange={(e) => setDenyRationale(e.target.value)}
                    placeholder={t.n3Resources.denyPlaceholder}
                    className="min-w-[220px] flex-1 rounded border border-borderSubtle bg-canvas px-2 py-1 text-xs text-ink-primary"
                  />
                  <button
                    type="button"
                    disabled={!denyRationale.trim() || busy}
                    onClick={() => void handleConfirmDeny(res.resource_path)}
                    className="rounded bg-rose-600 px-2.5 py-1 text-[11px] font-medium text-white disabled:opacity-40"
                  >
                    {t.n3Resources.confirmDenyBtn}
                  </button>
                  <button
                    type="button"
                    onClick={() => {
                      setDenyingPath(null);
                      setDenyRationale("");
                    }}
                    className="rounded border border-borderSubtle px-2 py-1 text-[11px] text-ink-secondary"
                  >
                    {t.n3Resources.cancelBtn}
                  </button>
                </div>
              )}

              {revokingDecisionId && revokingDecisionId === res.latest_decision_id && (
                <div className="flex flex-wrap items-center gap-2 rounded border border-orange-500/40 bg-panel p-2">
                  <input
                    value={revokeRationale}
                    onChange={(e) => setRevokeRationale(e.target.value)}
                    placeholder={t.n3Resources.revokePlaceholder}
                    className="min-w-[220px] flex-1 rounded border border-borderSubtle bg-canvas px-2 py-1 text-xs text-ink-primary"
                  />
                  <button
                    type="button"
                    disabled={!revokeRationale.trim() || busy}
                    onClick={() => void handleConfirmRevoke(revokingDecisionId)}
                    className="rounded bg-orange-600 px-2.5 py-1 text-[11px] font-medium text-white disabled:opacity-40"
                  >
                    {t.n3Resources.confirmRevokeBtn}
                  </button>
                  <button
                    type="button"
                    onClick={() => {
                      setRevokingDecisionId(null);
                      setRevokeRationale("");
                    }}
                    className="rounded border border-borderSubtle px-2 py-1 text-[11px] text-ink-secondary"
                  >
                    {t.n3Resources.cancelBtn}
                  </button>
                </div>
              )}
            </div>
          );
        })}
      </div>
    </div>
  );
}
