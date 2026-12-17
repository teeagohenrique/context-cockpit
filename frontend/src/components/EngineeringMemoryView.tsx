import { useCallback, useEffect, useMemo, useState } from "react";
import {
  AlertTriangle,
  Brain,
  CheckCircle2,
  Clock,
  FileText,
  GitBranch,
  History,
  Plus,
  RefreshCw,
  ShieldAlert,
  XCircle,
} from "lucide-react";
import { api } from "../api";
import { useI18n } from "../contexts/I18nContext";
import type {
  EngineeringMemory,
  EngineeringMemoryType,
  MemoryEvent,
  MemoryReviewState,
  MemoryValidityStatus,
} from "../types";

interface EngineeringMemoryViewProps {
  projectId: string | null;
  initialMemoryId?: string | null;
  onOpenEvolution?: () => void;
}

const MEMORY_TYPES: EngineeringMemoryType[] = [
  "verified_fact",
  "hypothesis",
  "recommendation",
  "lesson_learned",
  "execution_failure",
  "regression",
  "fix_pattern",
];

const VALIDITY_STATUSES: MemoryValidityStatus[] = [
  "candidate",
  "active",
  "stale",
  "superseded",
  "retired",
];

const REVIEW_STATES: MemoryReviewState[] = ["unreviewed", "approved", "rejected"];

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
      // Fallback para texto bruto se não for JSON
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

function validityBadgeClass(status: MemoryValidityStatus): string {
  switch (status) {
    case "active":
      return "border-emerald-500/40 bg-emerald-500/10 text-emerald-700 dark:text-emerald-300";
    case "candidate":
      return "border-amber-500/40 bg-amber-500/10 text-amber-700 dark:text-amber-300";
    case "stale":
      return "border-orange-500/40 bg-orange-500/10 text-orange-700 dark:text-orange-300";
    case "superseded":
    case "retired":
      return "border-borderStrong bg-canvas text-ink-muted";
  }
}

function reviewBadgeClass(state: MemoryReviewState): string {
  switch (state) {
    case "approved":
      return "border-cyan-500/40 bg-cyan-500/10 text-cyan-700 dark:text-cyan-300";
    case "rejected":
      return "border-rose-500/40 bg-rose-500/10 text-rose-700 dark:text-rose-300";
    case "unreviewed":
      return "border-borderSubtle bg-canvas text-ink-secondary";
  }
}

export function EngineeringMemoryView({
  projectId,
  initialMemoryId = null,
  onOpenEvolution,
}: EngineeringMemoryViewProps) {
  const { t } = useI18n();
  const mt = t.memory;

  const [memories, setMemories] = useState<EngineeringMemory[]>([]);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [events, setEvents] = useState<MemoryEvent[]>([]);
  const [loading, setLoading] = useState(false);
  const [eventsLoading, setEventsLoading] = useState(false);
  const [busy, setBusy] = useState(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  // Filtros
  const [typeFilter, setTypeFilter] = useState<EngineeringMemoryType | "">("");
  const [validityFilter, setValidityFilter] = useState<MemoryValidityStatus | "">("");
  const [reviewFilter, setReviewFilter] = useState<MemoryReviewState | "">("");
  const [scopePrefix, setScopePrefix] = useState("");
  const [includeHistorical, setIncludeHistorical] = useState(false);

  // Formulário de registro
  const [showCreateForm, setShowCreateForm] = useState(false);
  const [formType, setFormType] = useState<EngineeringMemoryType>("hypothesis");
  const [formTitle, setFormTitle] = useState("");
  const [formSummary, setFormSummary] = useState("");
  const [formOriginKind, setFormOriginKind] = useState("code_review");
  const [formOriginRef, setFormOriginRef] = useState("");
  const [formAuthor, setFormAuthor] = useState("");
  const [formScopes, setFormScopes] = useState("");
  const [formTags, setFormTags] = useState("");
  const [formEvidenceIds, setFormEvidenceIds] = useState("");
  const [formTransient, setFormTransient] = useState(false);

  // Formulários de decisão/ciclo de vida
  const [reviewedBy, setReviewedBy] = useState("");
  const [reviewRationale, setReviewRationale] = useState("");
  const [lifecycleActor, setLifecycleActor] = useState("");
  const [lifecycleRationale, setLifecycleRationale] = useState("");
  const [supersedeSummary, setSupersedeSummary] = useState("");

  const loadMemories = useCallback(async () => {
    if (!projectId) {
      setMemories([]);
      setSelectedId(null);
      return;
    }
    setLoading(true);
    setErrorMsg(null);
    try {
      const data = await api.listMemories(projectId, {
        memory_type: typeFilter || undefined,
        validity_status: validityFilter || undefined,
        review_state: reviewFilter || undefined,
        scope_prefix: scopePrefix.trim() || undefined,
        include_historical: includeHistorical,
      });
      setMemories(data);
      setSelectedId((prev) => {
        if (initialMemoryId && data.some((m) => m.id === initialMemoryId)) {
          return initialMemoryId;
        }
        if (prev && data.some((m) => m.id === prev)) return prev;
        return data[0]?.id ?? null;
      });
    } catch (err) {
      setErrorMsg(extractErrorDetail(err));
    } finally {
      setLoading(false);
    }
  }, [projectId, initialMemoryId, typeFilter, validityFilter, reviewFilter, scopePrefix, includeHistorical]);

  useEffect(() => {
    void loadMemories();
  }, [loadMemories]);

  const selected = useMemo(
    () => memories.find((m) => m.id === selectedId) ?? null,
    [memories, selectedId]
  );

  const loadEvents = useCallback(async (memoryId: string | null) => {
    if (!memoryId) {
      setEvents([]);
      return;
    }
    setEventsLoading(true);
    try {
      const evs = await api.listMemoryEvents(memoryId);
      setEvents(evs);
    } catch (err) {
      setErrorMsg(extractErrorDetail(err));
    } finally {
      setEventsLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadEvents(selected?.id ?? null);
  }, [selected?.id, loadEvents]);

  const stats = useMemo(() => {
    let active = 0;
    let candidate = 0;
    let pendingReview = 0;
    let historical = 0;
    for (const m of memories) {
      if (m.validity_status === "active") active += 1;
      else if (m.validity_status === "candidate") candidate += 1;
      else historical += 1;
      if (m.review_state === "unreviewed") pendingReview += 1;
    }
    return { total: memories.length, active, candidate, pendingReview, historical };
  }, [memories]);

  const handleRecordMemory = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!projectId) return;
    setBusy(true);
    setErrorMsg(null);
    try {
      const created = await api.recordMemory(projectId, {
        memory_type: formType,
        title: formTitle,
        summary: formSummary,
        origin_kind: formOriginKind,
        origin_ref: formOriginRef,
        author: formAuthor,
        applicability_scope: splitCsv(formScopes),
        tags: splitCsv(formTags),
        evidence_ids: splitCsv(formEvidenceIds),
        transient_env_failure: formTransient,
      });
      setShowCreateForm(false);
      setFormTitle("");
      setFormSummary("");
      setFormOriginRef("");
      setFormScopes("");
      setFormTags("");
      setFormEvidenceIds("");
      setFormTransient(false);
      await loadMemories();
      setSelectedId(created.id);
    } catch (err) {
      setErrorMsg(extractErrorDetail(err));
    } finally {
      setBusy(false);
    }
  };

  const handleReview = async (approved: boolean) => {
    if (!selected) return;
    setBusy(true);
    setErrorMsg(null);
    try {
      const updated = await api.reviewMemory(selected.id, {
        approved,
        reviewed_by: reviewedBy,
        review_rationale: reviewRationale,
      });
      setReviewRationale("");
      await loadMemories();
      await loadEvents(updated.id);
    } catch (err) {
      setErrorMsg(extractErrorDetail(err));
    } finally {
      setBusy(false);
    }
  };

  const handleLifecycle = async (action: "stale" | "retire" | "supersede") => {
    if (!selected || !projectId) return;
    setBusy(true);
    setErrorMsg(null);
    try {
      let targetId = selected.id;
      if (action === "stale") {
        const updated = await api.markMemoryStale(selected.id, {
          actor: lifecycleActor,
          rationale: lifecycleRationale,
        });
        targetId = updated.id;
      } else if (action === "retire") {
        const updated = await api.retireMemory(selected.id, {
          actor: lifecycleActor,
          rationale: lifecycleRationale,
        });
        targetId = updated.id;
      } else {
        const v2 = await api.supersedeMemory(selected.id, {
          project_id: projectId,
          actor: lifecycleActor,
          rationale: lifecycleRationale,
          summary: supersedeSummary.trim() ? supersedeSummary.trim() : null,
        });
        targetId = v2.id;
        setSupersedeSummary("");
      }
      setLifecycleRationale("");
      await loadMemories();
      setSelectedId(targetId);
      await loadEvents(targetId);
    } catch (err) {
      setErrorMsg(extractErrorDetail(err));
    } finally {
      setBusy(false);
    }
  };

  if (!projectId) {
    return (
      <div className="rounded-xl border border-borderSubtle bg-panel p-8 text-center text-sm text-ink-secondary">
        {mt.noProject}
      </div>
    );
  }

  const isTerminal =
    selected?.validity_status === "stale" ||
    selected?.validity_status === "superseded" ||
    selected?.validity_status === "retired";

  return (
    <div className="space-y-4">
      {/* Cabeçalho e Ação de Registro */}
      <div className="flex flex-wrap items-start justify-between gap-3 rounded-xl border border-borderSubtle bg-panel p-4">
        <div>
          <div className="flex items-center gap-2">
            <Brain className="h-5 w-5 text-amber-500" />
            <h2 className="font-display text-base font-semibold text-ink-primary">{mt.title}</h2>
          </div>
          <p className="mt-0.5 text-xs text-ink-muted">{mt.subtitle}</p>
        </div>
        <div className="flex items-center gap-2">
          {onOpenEvolution && (
            <button
              type="button"
              onClick={onOpenEvolution}
              className="inline-flex items-center gap-1.5 rounded-lg border border-amber-500/40 bg-amber-500/10 px-3 py-1.5 text-xs font-medium text-amber-200 transition hover:bg-amber-500/20"
            >
              {mt.openEvolutionBtn}
            </button>
          )}
          <button
            type="button"
            onClick={() => void loadMemories()}
            disabled={loading}
            className="inline-flex items-center gap-1.5 rounded-lg border border-borderSubtle bg-canvas px-3 py-1.5 text-xs font-medium text-ink-secondary transition hover:border-borderStrong hover:text-ink-primary disabled:opacity-50"
          >
            <RefreshCw className="h-3.5 w-3.5" />
            {mt.refreshBtn}
          </button>
          <button
            type="button"
            onClick={() => setShowCreateForm((v) => !v)}
            className="inline-flex items-center gap-1.5 rounded-lg bg-brand-600 px-3 py-1.5 text-xs font-semibold text-white transition hover:bg-brand-500"
          >
            <Plus className="h-3.5 w-3.5" />
            {showCreateForm ? mt.cancelBtn : mt.newMemoryBtn}
          </button>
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

      {/* Visão Geral (Contadores) */}
      <div className="grid grid-cols-2 gap-2.5 sm:grid-cols-5">
        <div className="rounded-lg border border-borderSubtle bg-panel px-3 py-2">
          <div className="text-[11px] text-ink-muted">{mt.overview.total}</div>
          <div className="font-mono text-lg font-semibold text-ink-primary">{stats.total}</div>
        </div>
        <div className="rounded-lg border border-borderSubtle bg-panel px-3 py-2">
          <div className="text-[11px] text-ink-muted">{mt.overview.active}</div>
          <div className="font-mono text-lg font-semibold text-emerald-600 dark:text-emerald-400">
            {stats.active}
          </div>
        </div>
        <div className="rounded-lg border border-borderSubtle bg-panel px-3 py-2">
          <div className="text-[11px] text-ink-muted">{mt.overview.candidate}</div>
          <div className="font-mono text-lg font-semibold text-amber-600 dark:text-amber-400">
            {stats.candidate}
          </div>
        </div>
        <div className="rounded-lg border border-borderSubtle bg-panel px-3 py-2">
          <div className="text-[11px] text-ink-muted">{mt.overview.pendingReview}</div>
          <div className="font-mono text-lg font-semibold text-ink-primary">
            {stats.pendingReview}
          </div>
        </div>
        <div className="rounded-lg border border-borderSubtle bg-panel px-3 py-2">
          <div className="text-[11px] text-ink-muted">{mt.overview.historical}</div>
          <div className="font-mono text-lg font-semibold text-ink-secondary">
            {stats.historical}
          </div>
        </div>
      </div>

      {/* Formulário de Nova Memória */}
      {showCreateForm && (
        <form
          onSubmit={handleRecordMemory}
          className="space-y-3 rounded-xl border border-amber-500/40 bg-panel p-4"
        >
          <h3 className="text-xs font-semibold uppercase tracking-wider text-amber-600 dark:text-amber-400">
            {mt.form.title}
          </h3>
          <div className="grid gap-3 sm:grid-cols-3">
            <label className="space-y-1 text-xs">
              <span className="text-ink-muted">{mt.form.memoryType}</span>
              <select
                value={formType}
                onChange={(e) => setFormType(e.target.value as EngineeringMemoryType)}
                className="w-full rounded-lg border border-borderSubtle bg-canvas px-2.5 py-1.5 text-xs text-ink-primary"
              >
                {MEMORY_TYPES.map((typeKey) => (
                  <option key={typeKey} value={typeKey}>
                    {mt.types[typeKey]}
                  </option>
                ))}
              </select>
            </label>
            <label className="space-y-1 text-xs sm:col-span-2">
              <span className="text-ink-muted">{mt.form.titleLabel}</span>
              <input
                type="text"
                required
                value={formTitle}
                onChange={(e) => setFormTitle(e.target.value)}
                placeholder={mt.form.titlePlaceholder}
                className="w-full rounded-lg border border-borderSubtle bg-canvas px-2.5 py-1.5 text-xs text-ink-primary"
              />
            </label>
          </div>
          <label className="block space-y-1 text-xs">
            <span className="text-ink-muted">{mt.form.summaryLabel}</span>
            <textarea
              required
              rows={2}
              value={formSummary}
              onChange={(e) => setFormSummary(e.target.value)}
              placeholder={mt.form.summaryPlaceholder}
              className="w-full rounded-lg border border-borderSubtle bg-canvas px-2.5 py-1.5 text-xs text-ink-primary"
            />
          </label>
          <div className="grid gap-3 sm:grid-cols-3">
            <label className="space-y-1 text-xs">
              <span className="text-ink-muted">{mt.form.originKindLabel}</span>
              <input
                type="text"
                required
                value={formOriginKind}
                onChange={(e) => setFormOriginKind(e.target.value)}
                placeholder={mt.form.originKindPlaceholder}
                className="w-full rounded-lg border border-borderSubtle bg-canvas px-2.5 py-1.5 text-xs text-ink-primary"
              />
            </label>
            <label className="space-y-1 text-xs">
              <span className="text-ink-muted">{mt.form.originRefLabel}</span>
              <input
                type="text"
                required
                value={formOriginRef}
                onChange={(e) => setFormOriginRef(e.target.value)}
                placeholder={mt.form.originRefPlaceholder}
                className="w-full rounded-lg border border-borderSubtle bg-canvas px-2.5 py-1.5 text-xs text-ink-primary"
              />
            </label>
            <label className="space-y-1 text-xs">
              <span className="text-ink-muted">{mt.form.authorLabel}</span>
              <input
                type="text"
                required
                value={formAuthor}
                onChange={(e) => setFormAuthor(e.target.value)}
                placeholder={mt.form.authorPlaceholder}
                className="w-full rounded-lg border border-borderSubtle bg-canvas px-2.5 py-1.5 text-xs text-ink-primary"
              />
            </label>
          </div>
          <div className="grid gap-3 sm:grid-cols-3">
            <label className="space-y-1 text-xs">
              <span className="text-ink-muted">{mt.form.scopeLabel}</span>
              <input
                type="text"
                value={formScopes}
                onChange={(e) => setFormScopes(e.target.value)}
                placeholder={mt.form.scopePlaceholder}
                className="w-full rounded-lg border border-borderSubtle bg-canvas px-2.5 py-1.5 text-xs text-ink-primary"
              />
            </label>
            <label className="space-y-1 text-xs">
              <span className="text-ink-muted">{mt.form.tagsLabel}</span>
              <input
                type="text"
                value={formTags}
                onChange={(e) => setFormTags(e.target.value)}
                placeholder={mt.form.tagsPlaceholder}
                className="w-full rounded-lg border border-borderSubtle bg-canvas px-2.5 py-1.5 text-xs text-ink-primary"
              />
            </label>
            <label className="space-y-1 text-xs">
              <span className="text-ink-muted">{mt.form.evidenceIdsLabel}</span>
              <input
                type="text"
                value={formEvidenceIds}
                onChange={(e) => setFormEvidenceIds(e.target.value)}
                placeholder={mt.form.evidenceIdsPlaceholder}
                className="w-full rounded-lg border border-borderSubtle bg-canvas px-2.5 py-1.5 text-xs text-ink-primary"
              />
            </label>
          </div>
          <div className="flex flex-wrap items-center justify-between gap-3 pt-1">
            <label className="inline-flex items-center gap-2 text-xs text-ink-secondary">
              <input
                type="checkbox"
                checked={formTransient}
                onChange={(e) => setFormTransient(e.target.checked)}
                className="rounded border-borderSubtle"
              />
              <span>{mt.form.transientLabel}</span>
            </label>
            <button
              type="submit"
              disabled={busy}
              className="rounded-lg bg-brand-600 px-4 py-1.5 text-xs font-semibold text-white transition hover:bg-brand-500 disabled:opacity-50"
            >
              {mt.form.submitBtn}
            </button>
          </div>
        </form>
      )}

      {/* Barra de Filtros */}
      <div className="grid gap-2.5 rounded-xl border border-borderSubtle bg-panel p-3.5 sm:grid-cols-4">
        <label className="space-y-1 text-xs">
          <span className="text-ink-muted">{mt.filters.typeLabel}</span>
          <select
            aria-label={mt.filters.typeLabel}
            value={typeFilter}
            onChange={(e) => setTypeFilter(e.target.value as EngineeringMemoryType | "")}
            className="w-full rounded-lg border border-borderSubtle bg-canvas px-2 py-1.5 text-xs text-ink-primary"
          >
            <option value="">{mt.filters.allOption}</option>
            {MEMORY_TYPES.map((k) => (
              <option key={k} value={k}>
                {mt.types[k]}
              </option>
            ))}
          </select>
        </label>

        <label className="space-y-1 text-xs">
          <span className="text-ink-muted">{mt.filters.validityLabel}</span>
          <select
            aria-label={mt.filters.validityLabel}
            value={validityFilter}
            onChange={(e) => setValidityFilter(e.target.value as MemoryValidityStatus | "")}
            className="w-full rounded-lg border border-borderSubtle bg-canvas px-2 py-1.5 text-xs text-ink-primary"
          >
            <option value="">{mt.filters.allOption}</option>
            {VALIDITY_STATUSES.map((k) => (
              <option key={k} value={k}>
                {mt.validity[k]}
              </option>
            ))}
          </select>
        </label>

        <label className="space-y-1 text-xs">
          <span className="text-ink-muted">{mt.filters.reviewLabel}</span>
          <select
            aria-label={mt.filters.reviewLabel}
            value={reviewFilter}
            onChange={(e) => setReviewFilter(e.target.value as MemoryReviewState | "")}
            className="w-full rounded-lg border border-borderSubtle bg-canvas px-2 py-1.5 text-xs text-ink-primary"
          >
            <option value="">{mt.filters.allOption}</option>
            {REVIEW_STATES.map((k) => (
              <option key={k} value={k}>
                {mt.review[k]}
              </option>
            ))}
          </select>
        </label>

        <label className="space-y-1 text-xs">
          <span className="text-ink-muted">{mt.filters.scopeLabel}</span>
          <input
            type="text"
            aria-label={mt.filters.scopeLabel}
            value={scopePrefix}
            onChange={(e) => setScopePrefix(e.target.value)}
            placeholder={mt.filters.scopePlaceholder}
            className="w-full rounded-lg border border-borderSubtle bg-canvas px-2.5 py-1.5 text-xs text-ink-primary"
          />
        </label>

        <label className="inline-flex items-center gap-2 pt-1 text-xs text-ink-secondary sm:col-span-4">
          <input
            type="checkbox"
            checked={includeHistorical}
            onChange={(e) => setIncludeHistorical(e.target.checked)}
            className="rounded border-borderSubtle"
          />
          <History className="h-3.5 w-3.5 text-ink-muted" />
          <span>{mt.filters.includeHistorical}</span>
        </label>
      </div>

      {/* Mestre-Detalhe */}
      <div className="grid gap-4 lg:grid-cols-12">
        {/* Lista de Memórias */}
        <div className="space-y-2 lg:col-span-5">
          {loading ? (
            <div className="rounded-xl border border-borderSubtle bg-panel p-6 text-center text-xs text-ink-muted">
              {mt.loading}
            </div>
          ) : memories.length === 0 ? (
            <div className="rounded-xl border border-borderSubtle bg-panel p-6 text-center text-xs text-ink-muted">
              {mt.emptyList}
            </div>
          ) : (
            memories.map((mem) => {
              const isSelected = mem.id === selected?.id;
              return (
                <button
                  key={mem.id}
                  type="button"
                  onClick={() => setSelectedId(mem.id)}
                  className={`w-full rounded-xl border p-3.5 text-left transition ${
                    isSelected
                      ? "border-brand-500 bg-panel shadow-sm"
                      : "border-borderSubtle bg-panel/70 hover:border-borderStrong hover:bg-panel"
                  }`}
                >
                  <div className="flex flex-wrap items-center justify-between gap-1.5">
                    <span className="rounded border border-borderSubtle bg-canvas px-1.5 py-0.5 font-mono text-[10px] uppercase text-ink-secondary">
                      {mt.types[mem.memory_type]}
                    </span>
                    <div className="flex flex-wrap items-center gap-1">
                      <span
                        className={`rounded border px-1.5 py-0.5 text-[10px] font-medium ${validityBadgeClass(
                          mem.validity_status
                        )}`}
                      >
                        {mt.validity[mem.validity_status]}
                      </span>
                      <span
                        className={`rounded border px-1.5 py-0.5 text-[10px] font-medium ${reviewBadgeClass(
                          mem.review_state
                        )}`}
                      >
                        {mt.review[mem.review_state]}
                      </span>
                    </div>
                  </div>

                  <div className="mt-2 text-sm font-semibold text-ink-primary">{mem.title}</div>
                  <p className="mt-1 line-clamp-2 text-xs text-ink-secondary">{mem.summary}</p>

                  {mem.transient_env_failure && (
                    <div className="mt-2 flex items-center gap-1.5 rounded border border-rose-500/40 bg-rose-500/10 px-2 py-1 text-[11px] font-medium text-rose-700 dark:text-rose-300">
                      <AlertTriangle className="h-3.5 w-3.5 shrink-0" />
                      <span>{mt.badges.transientFailure}</span>
                    </div>
                  )}

                  <div className="mt-2.5 flex flex-wrap items-center justify-between gap-2 text-[11px] text-ink-muted">
                    <span className="font-mono">
                      {mt.badges.version}
                      {mem.version} · {mem.evidence_ids.length} {mt.badges.evidenceCount}
                    </span>
                    {mem.applicability_scope.length > 0 && (
                      <span className="truncate font-mono text-[10px]">
                        {mem.applicability_scope.join(", ")}
                      </span>
                    )}
                  </div>
                </button>
              );
            })
          )}
        </div>

        {/* Painel de Detalhes, Ações e Ledger */}
        <div className="lg:col-span-7">
          {!selected ? (
            <div className="rounded-xl border border-borderSubtle bg-panel p-8 text-center text-xs text-ink-muted">
              {mt.selectPrompt}
            </div>
          ) : (
            <div className="space-y-4 rounded-xl border border-borderSubtle bg-panel p-4">
              {/* Cabeçalho do detalhe */}
              <div className="border-b border-borderSubtle pb-3">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <span className="font-mono text-[11px] text-ink-muted">
                    {selected.id} · {mt.badges.version}
                    {selected.version}
                  </span>
                  <div className="flex flex-wrap items-center gap-1.5">
                    <span
                      className={`rounded border px-2 py-0.5 text-[11px] font-medium ${validityBadgeClass(
                        selected.validity_status
                      )}`}
                    >
                      {mt.validity[selected.validity_status]}
                    </span>
                    <span
                      className={`rounded border px-2 py-0.5 text-[11px] font-medium ${reviewBadgeClass(
                        selected.review_state
                      )}`}
                    >
                      {mt.review[selected.review_state]}
                    </span>
                  </div>
                </div>
                <h3 className="mt-1.5 text-base font-semibold text-ink-primary">
                  {selected.title}
                </h3>
                <p className="mt-1 text-xs leading-relaxed text-ink-secondary">
                  {selected.summary}
                </p>
              </div>

              {/* Estado e Próxima Ação */}
              <div className="rounded-lg border border-amber-500/30 bg-amber-500/5 p-3 text-xs">
                <div className="flex items-center gap-1.5 font-semibold text-amber-700 dark:text-amber-300">
                  <Clock className="h-3.5 w-3.5" />
                  <span>{mt.detail.nextActionTitle}</span>
                </div>
                <p className="mt-1 text-ink-secondary">
                  {selected.transient_env_failure
                    ? mt.detail.nextActionTransient
                    : selected.validity_status === "candidate"
                      ? mt.detail.nextActionCandidate
                      : selected.validity_status === "active"
                        ? mt.detail.nextActionActive
                        : mt.detail.nextActionTerminal}
                </p>
              </div>

              {/* Proveniência & Metadados */}
              <div className="grid gap-3 rounded-lg border border-borderSubtle bg-canvas/60 p-3 text-xs sm:grid-cols-2">
                <div>
                  <div className="text-[11px] text-ink-muted">{mt.detail.originLabel}</div>
                  <div className="font-mono text-ink-primary">
                    {selected.origin_kind}: {selected.origin_ref}
                  </div>
                </div>
                <div>
                  <div className="text-[11px] text-ink-muted">{mt.detail.authorLabel}</div>
                  <div className="text-ink-primary">{selected.author}</div>
                </div>
                <div className="sm:col-span-2">
                  <div className="text-[11px] text-ink-muted">{mt.detail.hashLabel}</div>
                  <div className="break-all font-mono text-[11px] text-ink-secondary">
                    {selected.content_hash}
                  </div>
                </div>
                <div>
                  <div className="text-[11px] text-ink-muted">{mt.detail.scopeLabel}</div>
                  <div className="font-mono text-ink-primary">
                    {selected.applicability_scope.length > 0
                      ? selected.applicability_scope.join(", ")
                      : "—"}
                  </div>
                </div>
                <div>
                  <div className="text-[11px] text-ink-muted">{mt.detail.tagsLabel}</div>
                  <div className="text-ink-primary">
                    {selected.tags.length > 0 ? selected.tags.join(", ") : "—"}
                  </div>
                </div>
              </div>

              {/* Evidências vinculadas */}
              <div className="space-y-1.5 text-xs">
                <div className="flex items-center gap-1.5 font-semibold text-ink-primary">
                  <FileText className="h-3.5 w-3.5 text-cyan-500" />
                  <span>{mt.detail.evidencesTitle}</span>
                </div>
                {selected.evidence_ids.length === 0 ? (
                  <p className="text-ink-muted">{mt.detail.noEvidences}</p>
                ) : (
                  <div className="flex flex-wrap gap-1.5">
                    {selected.evidence_ids.map((eid) => (
                      <span
                        key={eid}
                        className="rounded border border-borderSubtle bg-canvas px-2 py-0.5 font-mono text-[11px] text-ink-primary"
                      >
                        {eid}
                      </span>
                    ))}
                  </div>
                )}
              </div>

              {/* Registro de Revisão Humana existente */}
              {selected.reviewed_by && (
                <div className="rounded-lg border border-borderSubtle bg-canvas/60 p-3 text-xs">
                  <div className="font-semibold text-ink-primary">{mt.detail.reviewInfoTitle}</div>
                  <div className="mt-1 text-ink-secondary">
                    <span className="text-ink-muted">{mt.detail.reviewedByLabel}: </span>
                    <span className="font-medium text-ink-primary">{selected.reviewed_by}</span>
                  </div>
                  {selected.review_rationale && (
                    <div className="mt-0.5 text-ink-secondary">
                      <span className="text-ink-muted">{mt.detail.reviewRationaleLabel}: </span>
                      <span>{selected.review_rationale}</span>
                    </div>
                  )}
                </div>
              )}

              {/* Ação 1: Revisão Humana (CANDIDATE + UNREVIEWED) */}
              {selected.validity_status === "candidate" &&
                selected.review_state === "unreviewed" && (
                  <div className="space-y-2.5 rounded-lg border border-borderStrong bg-canvas/70 p-3">
                    <div className="flex items-center gap-1.5 text-xs font-semibold text-ink-primary">
                      <CheckCircle2 className="h-4 w-4 text-emerald-500" />
                      <span>{mt.actions.reviewTitle}</span>
                    </div>
                    <div className="grid gap-2 sm:grid-cols-2">
                      <input
                        type="text"
                        value={reviewedBy}
                        onChange={(e) => setReviewedBy(e.target.value)}
                        placeholder={mt.actions.reviewedByPlaceholder}
                        className="rounded-lg border border-borderSubtle bg-panel px-2.5 py-1.5 text-xs text-ink-primary"
                      />
                      <input
                        type="text"
                        value={reviewRationale}
                        onChange={(e) => setReviewRationale(e.target.value)}
                        placeholder={mt.actions.rationalePlaceholder}
                        className="rounded-lg border border-borderSubtle bg-panel px-2.5 py-1.5 text-xs text-ink-primary"
                      />
                    </div>
                    <div className="flex flex-wrap gap-2">
                      <button
                        type="button"
                        disabled={busy}
                        onClick={() => void handleReview(true)}
                        className="rounded-lg bg-emerald-600 px-3 py-1.5 text-xs font-semibold text-white transition hover:bg-emerald-500 disabled:opacity-50"
                      >
                        {mt.actions.approveBtn}
                      </button>
                      <button
                        type="button"
                        disabled={busy}
                        onClick={() => void handleReview(false)}
                        className="rounded-lg border border-rose-500/40 bg-rose-500/10 px-3 py-1.5 text-xs font-semibold text-rose-700 transition hover:bg-rose-500/20 disabled:opacity-50 dark:text-rose-300"
                      >
                        {mt.actions.rejectBtn}
                      </button>
                    </div>
                  </div>
                )}

              {/* Ação 2: Transições de Ciclo de Vida (Stale / Retire / Supersede) */}
              {!isTerminal && (
                <div className="space-y-2.5 rounded-lg border border-borderSubtle bg-canvas/50 p-3">
                  <div className="flex items-center gap-1.5 text-xs font-semibold text-ink-primary">
                    <GitBranch className="h-4 w-4 text-amber-500" />
                    <span>{mt.actions.lifecycleTitle}</span>
                  </div>
                  <div className="grid gap-2 sm:grid-cols-2">
                    <input
                      type="text"
                      value={lifecycleActor}
                      onChange={(e) => setLifecycleActor(e.target.value)}
                      placeholder={mt.actions.actorPlaceholder}
                      className="rounded-lg border border-borderSubtle bg-panel px-2.5 py-1.5 text-xs text-ink-primary"
                    />
                    <input
                      type="text"
                      value={lifecycleRationale}
                      onChange={(e) => setLifecycleRationale(e.target.value)}
                      placeholder={mt.actions.transitionRationalePlaceholder}
                      className="rounded-lg border border-borderSubtle bg-panel px-2.5 py-1.5 text-xs text-ink-primary"
                    />
                  </div>
                  <input
                    type="text"
                    value={supersedeSummary}
                    onChange={(e) => setSupersedeSummary(e.target.value)}
                    placeholder={mt.actions.supersedeSummaryPlaceholder}
                    className="w-full rounded-lg border border-borderSubtle bg-panel px-2.5 py-1.5 text-xs text-ink-primary"
                  />
                  <div className="flex flex-wrap gap-2">
                    {selected.validity_status === "active" && (
                      <button
                        type="button"
                        disabled={busy}
                        onClick={() => void handleLifecycle("stale")}
                        className="rounded-lg border border-orange-500/40 bg-orange-500/10 px-3 py-1.5 text-xs font-medium text-orange-700 transition hover:bg-orange-500/20 disabled:opacity-50 dark:text-orange-300"
                      >
                        {mt.actions.markStaleBtn}
                      </button>
                    )}
                    <button
                      type="button"
                      disabled={busy}
                      onClick={() => void handleLifecycle("retire")}
                      className="rounded-lg border border-borderSubtle bg-panel px-3 py-1.5 text-xs font-medium text-ink-secondary transition hover:border-borderStrong hover:text-ink-primary disabled:opacity-50"
                    >
                      {mt.actions.retireBtn}
                    </button>
                    <button
                      type="button"
                      disabled={busy}
                      onClick={() => void handleLifecycle("supersede")}
                      className="rounded-lg border border-brand-500/40 bg-brand-500/10 px-3 py-1.5 text-xs font-medium text-brand-700 transition hover:bg-brand-500/20 disabled:opacity-50 dark:text-brand-300"
                    >
                      {mt.actions.supersedeBtn}
                    </button>
                  </div>
                </div>
              )}

              {/* Ledger Cronológico de Eventos */}
              <div className="space-y-2 border-t border-borderSubtle pt-3">
                <div className="flex items-center gap-1.5 text-xs font-semibold text-ink-primary">
                  <ShieldAlert className="h-3.5 w-3.5 text-amber-500" />
                  <span>{mt.detail.ledgerTitle}</span>
                </div>
                {eventsLoading ? (
                  <p className="text-xs text-ink-muted">{mt.detail.ledgerLoading}</p>
                ) : events.length === 0 ? (
                  <p className="text-xs text-ink-muted">{mt.detail.ledgerEmpty}</p>
                ) : (
                  <ol className="space-y-1.5">
                    {events.map((ev) => (
                      <li
                        key={ev.id}
                        className="rounded-lg border border-borderSubtle bg-canvas/50 px-3 py-2 text-xs"
                      >
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <span className="font-mono font-semibold text-ink-primary">
                            #{ev.seq} {ev.event_type}
                          </span>
                          <span className="font-mono text-[10px] text-ink-muted">
                            {ev.actor} · {ev.recorded_at}
                          </span>
                        </div>
                        <div className="mt-0.5 text-[11px] text-ink-secondary">
                          {ev.rationale}
                        </div>
                      </li>
                    ))}
                  </ol>
                )}
              </div>
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
