import { useCallback, useEffect, useMemo, useState } from "react";
import {
  AlertTriangle,
  CheckCircle2,
  FileCode2,
  Lock,
  Play,
  RefreshCw,
  RotateCcw,
  ShieldAlert,
  Terminal,
  XCircle,
} from "lucide-react";
import { api, SessionAuthError } from "../api";
import { useI18n } from "../contexts/I18nContext";
import type {
  DecisionRecord,
  EngineeringMemoryType,
  ExecutionFeedbackDraft,
  IntegrationDecisionAction,
  MissionEnvelope,
  MissionEnvelopeStatus,
  MissionExecutionRecord,
  WorkspaceIntegrationStateResponse,
} from "../types";

interface ExecutionViewProps {
  projectId: string | null;
  projectSourceRoot?: string | null;
  initialEnvelopeId?: string | null;
  onOpenMemory?: (memoryId?: string) => void;
}

function parseHttpError(err: unknown): { status: number | null; detail: string } {
  const raw = err instanceof Error ? err.message : String(err);
  const match = raw.match(/^HTTP (\d+):\s*(.+)$/s);
  if (match) {
    const status = Number(match[1]);
    try {
      const parsed = JSON.parse(match[2]) as { detail?: string };
      if (typeof parsed.detail === "string" && parsed.detail.trim()) {
        return { status, detail: parsed.detail };
      }
    } catch {
      // Fallback para texto bruto
    }
    return { status, detail: match[2] };
  }
  return { status: null, detail: raw };
}

function splitCsvArgs(raw: string): string[] {
  return raw
    .split(",")
    .map((s) => s.trim())
    .filter(Boolean);
}

function statusBadgeClass(status: MissionEnvelopeStatus): string {
  switch (status) {
    case "validated":
      return "border-cyan-500/40 bg-cyan-500/10 text-cyan-700 dark:text-cyan-300";
    case "authorized":
      return "border-amber-500/40 bg-amber-500/10 text-amber-700 dark:text-amber-300";
    case "completed":
      return "border-emerald-500/40 bg-emerald-500/10 text-emerald-700 dark:text-emerald-300";
    case "interrupted":
    case "rejected":
      return "border-rose-500/40 bg-rose-500/10 text-rose-700 dark:text-rose-300";
    default:
      return "border-borderSubtle bg-canvas text-ink-secondary";
  }
}

export function ExecutionView({
  projectId,
  projectSourceRoot = null,
  initialEnvelopeId = null,
  onOpenMemory,
}: ExecutionViewProps) {
  const { t } = useI18n();
  const et = t.execution;
  const pt = t.planning;

  const [envelopes, setEnvelopes] = useState<MissionEnvelope[]>([]);
  const [executions, setExecutions] = useState<MissionExecutionRecord[]>([]);
  const [approvedDecisions, setApprovedDecisions] = useState<DecisionRecord[]>([]);
  const [selectedEnvId, setSelectedEnvId] = useState<string | null>(null);
  const [selectedExecId, setSelectedExecId] = useState<string | null>(null);
  const [selectedExecDetail, setSelectedExecDetail] = useState<MissionExecutionRecord | null>(null);
  const [integrationState, setIntegrationState] =
    useState<WorkspaceIntegrationStateResponse | null>(null);

  const [loading, setLoading] = useState(false);
  const [busy, setBusy] = useState(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [infoMsg, setInfoMsg] = useState<string | null>(null);
  const [lastCreatedMemoryId, setLastCreatedMemoryId] = useState<string | null>(null);

  // Formulário de autorização
  const [authRef, setAuthRef] = useState("");
  const [authorizedBy, setAuthorizedBy] = useState("");
  const [authRationale, setAuthRationale] = useState("");

  // Formulário de despacho
  const [repoRoot, setRepoRoot] = useState("");
  const [pythonArgs, setPythonArgs] = useState("-c, pass");
  const [execActor, setExecActor] = useState("executor");

  // Formulário de integração governada (3C)
  const [intDecidedBy, setIntDecidedBy] = useState("");
  const [intRationale, setIntRationale] = useState("");
  const [intRepoRoot, setIntRepoRoot] = useState("");

  // Retroalimentação para Memória de Engenharia (4A)
  const [fbDraft, setFbDraft] = useState<ExecutionFeedbackDraft | null>(null);
  const [fbType, setFbType] = useState<EngineeringMemoryType>("lesson_learned");
  const [fbTitle, setFbTitle] = useState("");
  const [fbSummary, setFbSummary] = useState("");
  const [fbScope, setFbScope] = useState("");
  const [fbAuthor, setFbAuthor] = useState("");

  const loadData = useCallback(async () => {
    if (!projectId) {
      setEnvelopes([]);
      setExecutions([]);
      setApprovedDecisions([]);
      setSelectedEnvId(null);
      setSelectedExecId(null);
      setSelectedExecDetail(null);
      return;
    }
    setLoading(true);
    setErrorMsg(null);
    try {
      const decisionsPromise =
        typeof api.listDecisions === "function"
          ? Promise.resolve(api.listDecisions(projectId)).catch((err) => {
              if (err instanceof SessionAuthError) throw err;
              return [] as DecisionRecord[];
            })
          : Promise.resolve([] as DecisionRecord[]);
      const [envs, execs, decs] = await Promise.all([
        api.listEnvelopes(projectId),
        api.listProjectExecutions(projectId),
        decisionsPromise,
      ]);
      setEnvelopes(envs);
      setExecutions(execs);
      setApprovedDecisions(
        Array.isArray(decs)
          ? decs.filter((d) => d.project_id === projectId && d.lifecycle_state === "approved")
          : []
      );
      setSelectedEnvId((prev) => {
        if (initialEnvelopeId && envs.some((e) => e.id === initialEnvelopeId)) {
          return initialEnvelopeId;
        }
        if (prev && envs.some((e) => e.id === prev)) return prev;
        return (
          envs.find((e) => e.status === "authorized" || e.status === "validated")?.id ??
          envs[0]?.id ??
          null
        );
      });
      setSelectedExecId((prev) => {
        if (prev && execs.some((r) => r.id === prev)) return prev;
        return execs[0]?.id ?? null;
      });
    } catch (err) {
      setErrorMsg(parseHttpError(err).detail);
    } finally {
      setLoading(false);
    }
  }, [projectId, initialEnvelopeId]);

  useEffect(() => {
    void loadData();
  }, [loadData]);

  // Pré-preenche repoRoot/intRepoRoot com source_root do projeto quando disponível (sem sobrescrever edição manual)
  useEffect(() => {
    const cleanRoot = projectSourceRoot?.trim() ?? "";
    setRepoRoot(cleanRoot);
    setIntRepoRoot(cleanRoot);
    setAuthRef("");
    setLastCreatedMemoryId(null);
  }, [projectId, projectSourceRoot]);

  useEffect(() => {
    setFbDraft(null);
    if (!selectedExecId) {
      setSelectedExecDetail(null);
      setIntegrationState(null);
      return;
    }
    let cancelled = false;
    void api
      .getExecution(selectedExecId)
      .then((detail) => {
        if (!cancelled) setSelectedExecDetail(detail);
      })
      .catch((err) => {
        if (!cancelled) setErrorMsg(parseHttpError(err).detail);
      });
    if (typeof api.getExecutionIntegration === "function") {
      void api
        .getExecutionIntegration(selectedExecId)
        .then((state) => {
          if (!cancelled) setIntegrationState(state);
        })
        .catch(() => {
          if (!cancelled) setIntegrationState(null);
        });
    }
    return () => {
      cancelled = true;
    };
  }, [selectedExecId]);

  const selectedEnvelope = useMemo(
    () => envelopes.find((e) => e.id === selectedEnvId) ?? null,
    [envelopes, selectedEnvId]
  );

  const handleAuthorize = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!selectedEnvelope) return;
    setBusy(true);
    setErrorMsg(null);
    setInfoMsg(null);
    try {
      await api.authorizeEnvelope(selectedEnvelope.id, {
        authorization_ref: authRef,
        authorized_by: authorizedBy,
        rationale: authRationale,
      });
      setAuthRationale("");
      await loadData();
    } catch (err) {
      setErrorMsg(parseHttpError(err).detail);
    } finally {
      setBusy(false);
    }
  };

  const handleExecute = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!selectedEnvelope) return;
    setBusy(true);
    setErrorMsg(null);
    setInfoMsg(null);
    try {
      const rec = await api.executeEnvelope(selectedEnvelope.id, {
        repo_root: repoRoot,
        python_args: splitCsvArgs(pythonArgs),
        actor: execActor,
      });
      await loadData();
      setSelectedExecId(rec.id);
      setSelectedExecDetail(rec);
    } catch (err) {
      const parsed = parseHttpError(err);
      if (parsed.status === 503) {
        setErrorMsg(et.harnessDisabledNotice);
      } else {
        setErrorMsg(parsed.detail);
      }
    } finally {
      setBusy(false);
    }
  };

  const handleReconcile = async () => {
    if (!projectId) return;
    setBusy(true);
    setErrorMsg(null);
    setInfoMsg(null);
    try {
      const rows = await api.reconcileExecutions(projectId);
      setInfoMsg(
        rows.length > 0 ? `${et.reconcileSuccess} ${rows.length}` : et.reconcileNone
      );
      await loadData();
    } catch (err) {
      setErrorMsg(parseHttpError(err).detail);
    } finally {
      setBusy(false);
    }
  };

  const handleIntegrate = async (action: IntegrationDecisionAction) => {
    if (!selectedExecDetail) return;
    setBusy(true);
    setErrorMsg(null);
    setInfoMsg(null);
    try {
      const next = await api.integrateExecution(selectedExecDetail.id, {
        action,
        decided_by: intDecidedBy,
        rationale: intRationale,
        repo_root:
          action === "accept_and_apply"
            ? intRepoRoot.trim() || repoRoot.trim() || null
            : null,
      });
      setIntegrationState(next);
      setIntRationale("");
    } catch (err) {
      setErrorMsg(parseHttpError(err).detail);
      if (typeof api.getExecutionIntegration === "function") {
        void api
          .getExecutionIntegration(selectedExecDetail.id)
          .then(setIntegrationState)
          .catch(() => {});
      }
    } finally {
      setBusy(false);
    }
  };

  const handleReconcileIntegration = async () => {
    if (!selectedExecDetail) return;
    setBusy(true);
    setErrorMsg(null);
    try {
      const next = await api.reconcileExecutionIntegration(selectedExecDetail.id);
      setIntegrationState(next);
    } catch (err) {
      setErrorMsg(parseHttpError(err).detail);
    } finally {
      setBusy(false);
    }
  };

  const handleLoadFeedbackDraft = async () => {
    if (!selectedExecDetail) return;
    setBusy(true);
    setErrorMsg(null);
    setInfoMsg(null);
    try {
      const draft = await api.getExecutionFeedbackDraft(selectedExecDetail.id);
      setFbDraft(draft);
      setFbType(draft.memory_type);
      setFbTitle(draft.title);
      setFbSummary(draft.summary);
      setFbScope(draft.applicability_scope.join(", "));
    } catch (err) {
      setErrorMsg(parseHttpError(err).detail);
    } finally {
      setBusy(false);
    }
  };

  const handleRecordFeedback = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!selectedExecDetail) return;
    setBusy(true);
    setErrorMsg(null);
    setInfoMsg(null);
    try {
      const created = await api.recordExecutionFeedback(selectedExecDetail.id, {
        author: fbAuthor,
        memory_type: fbType,
        title: fbTitle,
        summary: fbSummary,
        applicability_scope: splitCsvArgs(fbScope),
      });
      setInfoMsg(`${et.feedback.successPrefix} ${created.id}`);
      setLastCreatedMemoryId(created.id);
      setFbDraft(null);
    } catch (err) {
      setErrorMsg(parseHttpError(err).detail);
    } finally {
      setBusy(false);
    }
  };

  if (!projectId) {
    return (
      <div className="rounded-xl border border-borderSubtle bg-panel p-8 text-center text-sm text-ink-secondary">
        {et.noProject}
      </div>
    );
  }

  return (
    <div className="space-y-4">
      {/* Cabeçalho */}
      <div className="flex flex-wrap items-start justify-between gap-3 rounded-xl border border-borderSubtle bg-panel p-4">
        <div>
          <div className="flex items-center gap-2">
            <Terminal className="h-5 w-5 text-amber-500" />
            <h2 className="font-display text-base font-semibold text-ink-primary">{et.title}</h2>
          </div>
          <p className="mt-0.5 text-xs text-ink-muted">{et.subtitle}</p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            disabled={busy}
            onClick={() => void handleReconcile()}
            className="inline-flex items-center gap-1.5 rounded-lg border border-borderSubtle bg-canvas px-3 py-1.5 text-xs font-medium text-ink-secondary transition hover:border-amber-500/60 hover:text-ink-primary disabled:opacity-50"
          >
            <RotateCcw className="h-3.5 w-3.5" />
            {et.reconcileBtn}
          </button>
          <button
            type="button"
            disabled={loading}
            onClick={() => void loadData()}
            className="inline-flex items-center gap-1.5 rounded-lg border border-borderSubtle bg-canvas px-3 py-1.5 text-xs font-medium text-ink-secondary transition hover:border-borderStrong hover:text-ink-primary disabled:opacity-50"
          >
            <RefreshCw className="h-3.5 w-3.5" />
            {et.refreshBtn}
          </button>
        </div>
      </div>

      {/* Alertas inline */}
      {errorMsg && (
        <div
          role="alert"
          className="flex items-start gap-2 rounded-lg border border-rose-500/40 bg-rose-500/10 px-3.5 py-2.5 text-xs text-rose-700 dark:text-rose-300"
        >
          <XCircle className="mt-0.5 h-4 w-4 shrink-0" />
          <span>{errorMsg}</span>
        </div>
      )}

      {infoMsg && (
        <div
          role="status"
          className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-cyan-500/40 bg-cyan-500/10 px-3.5 py-2.5 text-xs text-cyan-700 dark:text-cyan-300"
        >
          <div className="flex items-start gap-2">
            <CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0" />
            <span>{infoMsg}</span>
          </div>
          {lastCreatedMemoryId && onOpenMemory && (
            <button
              type="button"
              onClick={() => onOpenMemory(lastCreatedMemoryId)}
              className="rounded border border-cyan-500/40 bg-panel px-2.5 py-1 text-[11px] font-semibold text-cyan-700 transition hover:bg-panelHover dark:text-cyan-300"
            >
              {et.feedback.openMemoryBtn}
            </button>
          )}
        </div>
      )}

      {/* Seção 1: Envelopes e Governança Pré-Execução */}
      <div className="rounded-xl border border-borderSubtle bg-panel p-4 space-y-3">
        <div className="text-xs font-semibold uppercase tracking-wider text-ink-muted">
          {et.envelopesSection}
        </div>
        {envelopes.length === 0 ? (
          <p className="text-xs text-ink-muted">{et.emptyEnvelopes}</p>
        ) : (
          <div className="grid gap-3 lg:grid-cols-12">
            <div className="space-y-1.5 lg:col-span-5">
              {envelopes.map((env) => {
                const isSel = env.id === selectedEnvelope?.id;
                return (
                  <button
                    key={env.id}
                    type="button"
                    onClick={() => setSelectedEnvId(env.id)}
                    className={`w-full rounded-lg border px-3 py-2 text-left text-xs transition ${
                      isSel
                        ? "border-brand-500 bg-canvas"
                        : "border-borderSubtle bg-canvas/50 hover:border-borderStrong"
                    }`}
                  >
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <span className="font-mono font-semibold text-ink-primary">
                        {env.id} (v{env.envelope_version})
                      </span>
                      <span
                        className={`rounded border px-1.5 py-0.5 text-[10px] font-medium ${statusBadgeClass(
                          env.status
                        )}`}
                      >
                        {pt.envelopeStatus[env.status]}
                      </span>
                    </div>
                    <div className="mt-1 truncate text-ink-secondary">{env.objective}</div>
                  </button>
                );
              })}
            </div>

            <div className="lg:col-span-7">
              {selectedEnvelope?.status === "validated" && (
                <form
                  onSubmit={handleAuthorize}
                  className="space-y-2.5 rounded-lg border border-cyan-500/40 bg-canvas/60 p-3.5"
                >
                  <div className="flex items-center gap-1.5 text-xs font-semibold text-cyan-700 dark:text-cyan-300">
                    <Lock className="h-3.5 w-3.5" />
                    <span>{et.authorizeForm.title}</span>
                  </div>
                  <div className="space-y-1">
                    <div className="text-[11px] text-ink-muted">
                      {et.authorizeForm.suggestedDecisionsLabel}
                    </div>
                    {approvedDecisions.length === 0 ? (
                      <p className="text-[11px] text-ink-muted">
                        {et.authorizeForm.noApprovedDecisions}
                      </p>
                    ) : (
                      <select
                        aria-label={et.authorizeForm.suggestedDecisionsLabel}
                        value={
                          approvedDecisions.some((d) => d.id === authRef) ? authRef : ""
                        }
                        onChange={(e) => {
                          if (e.target.value) setAuthRef(e.target.value);
                        }}
                        className="w-full rounded-lg border border-borderSubtle bg-panel px-2.5 py-1.5 text-xs text-ink-primary"
                      >
                        <option value="">{et.authorizeForm.selectDecisionPlaceholder}</option>
                        {approvedDecisions.map((d) => (
                          <option key={d.id} value={d.id}>
                            {d.id} — {d.statement} ({d.lifecycle_state})
                          </option>
                        ))}
                      </select>
                    )}
                  </div>
                  <div className="grid gap-2 sm:grid-cols-2">
                    <input
                      type="text"
                      required
                      value={authRef}
                      onChange={(e) => setAuthRef(e.target.value)}
                      placeholder={et.authorizeForm.authRefPlaceholder}
                      className="rounded-lg border border-borderSubtle bg-panel px-2.5 py-1.5 text-xs text-ink-primary"
                    />
                    <input
                      type="text"
                      required
                      value={authorizedBy}
                      onChange={(e) => setAuthorizedBy(e.target.value)}
                      placeholder={et.authorizeForm.authorizedByPlaceholder}
                      className="rounded-lg border border-borderSubtle bg-panel px-2.5 py-1.5 text-xs text-ink-primary"
                    />
                  </div>
                  <input
                    type="text"
                    required
                    value={authRationale}
                    onChange={(e) => setAuthRationale(e.target.value)}
                    placeholder={et.authorizeForm.rationalePlaceholder}
                    className="w-full rounded-lg border border-borderSubtle bg-panel px-2.5 py-1.5 text-xs text-ink-primary"
                  />
                  <button
                    type="submit"
                    disabled={busy}
                    className="rounded-lg bg-cyan-600 px-3 py-1.5 text-xs font-semibold text-white transition hover:bg-cyan-500 disabled:opacity-50"
                  >
                    {et.authorizeForm.submitBtn}
                  </button>
                </form>
              )}

              {selectedEnvelope?.status === "authorized" && (
                <form
                  onSubmit={handleExecute}
                  className="space-y-2.5 rounded-lg border border-amber-500/40 bg-canvas/60 p-3.5"
                >
                  <div className="flex items-center gap-1.5 text-xs font-semibold text-amber-700 dark:text-amber-300">
                    <Play className="h-3.5 w-3.5" />
                    <span>{et.executeForm.title}</span>
                  </div>
                  <input
                    type="text"
                    required
                    value={repoRoot}
                    onChange={(e) => setRepoRoot(e.target.value)}
                    placeholder={et.executeForm.repoRootPlaceholder}
                    className="w-full rounded-lg border border-borderSubtle bg-panel px-2.5 py-1.5 font-mono text-xs text-ink-primary"
                  />
                  {projectSourceRoot?.trim() && (
                    <p className="text-[11px] text-ink-muted">{et.repoRootPreFilledHint}</p>
                  )}
                  <div className="grid gap-2 sm:grid-cols-2">
                    <input
                      type="text"
                      required
                      value={pythonArgs}
                      onChange={(e) => setPythonArgs(e.target.value)}
                      placeholder={et.executeForm.pythonArgsPlaceholder}
                      className="rounded-lg border border-borderSubtle bg-panel px-2.5 py-1.5 font-mono text-xs text-ink-primary"
                    />
                    <input
                      type="text"
                      required
                      value={execActor}
                      onChange={(e) => setExecActor(e.target.value)}
                      placeholder={et.executeForm.actorPlaceholder}
                      className="rounded-lg border border-borderSubtle bg-panel px-2.5 py-1.5 text-xs text-ink-primary"
                    />
                  </div>
                  <button
                    type="submit"
                    disabled={busy}
                    className="rounded-lg bg-amber-600 px-3 py-1.5 text-xs font-semibold text-white transition hover:bg-amber-500 disabled:opacity-50"
                  >
                    {et.executeForm.submitBtn}
                  </button>
                </form>
              )}
            </div>
          </div>
        )}
      </div>

      {/* Seção 2: Histórico e Detalhe de Execuções */}
      <div className="grid gap-4 lg:grid-cols-12">
        <div className="space-y-2 lg:col-span-5">
          <div className="text-xs font-semibold uppercase tracking-wider text-ink-muted">
            {et.executionsSection}
          </div>
          {loading ? (
            <div className="rounded-xl border border-borderSubtle bg-panel p-6 text-center text-xs text-ink-muted">
              {et.loading}
            </div>
          ) : executions.length === 0 ? (
            <div className="rounded-xl border border-borderSubtle bg-panel p-6 text-center text-xs text-ink-muted">
              {et.emptyExecutions}
            </div>
          ) : (
            executions.map((rec) => {
              const isSel = rec.id === selectedExecId;
              return (
                <button
                  key={rec.id}
                  type="button"
                  onClick={() => setSelectedExecId(rec.id)}
                  className={`w-full rounded-xl border p-3.5 text-left transition ${
                    isSel
                      ? "border-brand-500 bg-panel shadow-sm"
                      : "border-borderSubtle bg-panel/70 hover:border-borderStrong hover:bg-panel"
                  }`}
                >
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <span className="font-mono text-xs font-semibold text-ink-primary">
                      {rec.id}
                    </span>
                    <span
                      className={`rounded border px-1.5 py-0.5 text-[10px] font-medium ${statusBadgeClass(
                        rec.final_status
                      )}`}
                    >
                      {pt.envelopeStatus[rec.final_status]}
                    </span>
                  </div>
                  <div className="mt-1.5 flex flex-wrap gap-2 font-mono text-[11px] text-ink-secondary">
                    <span>{rec.termination_state}</span>
                    <span>exit={rec.exit_code ?? "—"}</span>
                    <span>
                      {et.detail.scopeAllowedLabel}: {rec.scope_allowed ? et.detail.yes : et.detail.no}
                    </span>
                  </div>
                  {rec.patch_discarded && (
                    <div className="mt-1.5 inline-flex items-center gap-1 rounded border border-rose-500/40 bg-rose-500/10 px-1.5 py-0.5 text-[10px] font-medium text-rose-700 dark:text-rose-300">
                      <AlertTriangle className="h-3 w-3" />
                      <span>{et.detail.patchDiscardedLabel}</span>
                    </div>
                  )}
                </button>
              );
            })
          )}
        </div>

        <div className="lg:col-span-7">
          {!selectedExecDetail ? (
            <div className="rounded-xl border border-borderSubtle bg-panel p-8 text-center text-xs text-ink-muted">
              {et.selectExecutionPrompt}
            </div>
          ) : (
            <div className="space-y-4 rounded-xl border border-borderSubtle bg-panel p-4">
              {/* Disclaimer Conclusão Técnica != Aceitação Humana */}
              <div className="rounded-lg border border-amber-500/40 bg-amber-500/5 p-3 text-xs">
                <div className="flex items-center gap-1.5 font-semibold text-amber-700 dark:text-amber-300">
                  <ShieldAlert className="h-4 w-4" />
                  <span>{et.detail.completionDisclaimerTitle}</span>
                </div>
                <p className="mt-1 text-ink-secondary">{et.detail.completionDisclaimerBody}</p>
              </div>

              {/* Metadados & Hashes */}
              <div className="grid gap-3 rounded-lg border border-borderSubtle bg-canvas/60 p-3 text-xs sm:grid-cols-2">
                <div>
                  <div className="text-[11px] text-ink-muted">{et.detail.baseCommitLabel}</div>
                  <div className="break-all font-mono text-[11px] text-ink-primary">
                    {selectedExecDetail.base_commit_sha}
                  </div>
                </div>
                <div>
                  <div className="text-[11px] text-ink-muted">{et.detail.resultHashLabel}</div>
                  <div className="break-all font-mono text-[11px] text-ink-primary">
                    {selectedExecDetail.result_state_hash || "—"}
                  </div>
                </div>
                <div>
                  <div className="text-[11px] text-ink-muted">{et.detail.terminationLabel}</div>
                  <div className="font-mono text-ink-primary">
                    {selectedExecDetail.termination_state}
                  </div>
                </div>
                <div>
                  <div className="text-[11px] text-ink-muted">{et.detail.exitCodeLabel}</div>
                  <div className="font-mono text-ink-primary">
                    {selectedExecDetail.exit_code ?? "—"}
                  </div>
                </div>
              </div>

              {/* Evidências */}
              <div className="space-y-1 text-xs">
                <div className="font-semibold text-ink-primary">{et.detail.evidencesTitle}</div>
                {selectedExecDetail.evidence_ids.length === 0 ? (
                  <p className="text-ink-muted">{et.detail.noEvidences}</p>
                ) : (
                  <div className="flex flex-wrap gap-1.5">
                    {selectedExecDetail.evidence_ids.map((eid) => (
                      <span
                        key={eid}
                        className="rounded border border-emerald-500/40 bg-emerald-500/10 px-2 py-0.5 font-mono text-[11px] text-emerald-700 dark:text-emerald-300"
                      >
                        {eid}
                      </span>
                    ))}
                  </div>
                )}
              </div>

              {/* Violações */}
              {selectedExecDetail.violations.length > 0 && (
                <div className="space-y-1.5 rounded-lg border border-rose-500/40 bg-rose-500/5 p-3 text-xs">
                  <div className="font-semibold text-rose-700 dark:text-rose-300">
                    {et.detail.violationsTitle}
                  </div>
                  <ul className="space-y-1 font-mono text-[11px] text-ink-primary">
                    {selectedExecDetail.violations.map((v, idx) => (
                      <li key={`${v.rel_path}-${idx}`}>
                        {v.rel_path}: {v.reason}
                      </li>
                    ))}
                  </ul>
                </div>
              )}

              {/* Checagens */}
              <div className="space-y-1.5 text-xs">
                <div className="font-semibold text-ink-primary">{et.detail.checksTitle}</div>
                {selectedExecDetail.check_results.length === 0 ? (
                  <p className="text-ink-muted">{et.detail.noChecks}</p>
                ) : (
                  <ul className="space-y-1.5">
                    {selectedExecDetail.check_results.map((chk, idx) => (
                      <li
                        key={`${chk.executable}-${idx}`}
                        className="rounded-lg border border-borderSubtle bg-canvas/50 px-3 py-2 font-mono text-[11px]"
                      >
                        <div className="flex items-center justify-between gap-2">
                          <span>
                            {chk.executable} {chk.argv.join(" ")}
                          </span>
                          <span
                            className={
                              chk.passed
                                ? "text-emerald-600 dark:text-emerald-400"
                                : "text-rose-600 dark:text-rose-400"
                            }
                          >
                            exit={chk.exit_code ?? "—"}
                          </span>
                        </div>
                      </li>
                    ))}
                  </ul>
                )}
              </div>

              {/* Stdout / Stderr sanitizados */}
              {(selectedExecDetail.stdout || selectedExecDetail.stderr) && (
                <div className="space-y-2 text-xs">
                  {selectedExecDetail.output_truncated && (
                    <span className="inline-block rounded border border-amber-500/40 bg-amber-500/10 px-2 py-0.5 text-[10px] font-medium text-amber-700 dark:text-amber-300">
                      {et.detail.truncatedBadge}
                    </span>
                  )}
                  {selectedExecDetail.stdout && (
                    <div>
                      <div className="mb-1 text-[11px] font-semibold text-ink-muted">
                        {et.detail.stdoutTitle}
                      </div>
                      <pre className="max-h-40 overflow-auto rounded-lg border border-borderSubtle bg-canvas p-2.5 font-mono text-[11px] text-ink-primary">
                        {selectedExecDetail.stdout}
                      </pre>
                    </div>
                  )}
                  {selectedExecDetail.stderr && (
                    <div>
                      <div className="mb-1 text-[11px] font-semibold text-ink-muted">
                        {et.detail.stderrTitle}
                      </div>
                      <pre className="max-h-40 overflow-auto rounded-lg border border-borderSubtle bg-canvas p-2.5 font-mono text-[11px] text-rose-600 dark:text-rose-300">
                        {selectedExecDetail.stderr}
                      </pre>
                    </div>
                  )}
                </div>
              )}

              {/* Visualizador somente-leitura de diff */}
              <div className="space-y-2 border-t border-borderSubtle pt-3 text-xs">
                <div className="flex items-center gap-1.5 font-semibold text-ink-primary">
                  <FileCode2 className="h-4 w-4 text-cyan-500" />
                  <span>{et.detail.diffTitle}</span>
                </div>
                {selectedExecDetail.patch_discarded ? (
                  <div className="rounded-lg border border-rose-500/40 bg-rose-500/10 px-3 py-2 text-xs text-rose-700 dark:text-rose-300">
                    {et.detail.discardedPatchBanner}
                  </div>
                ) : (
                  <div className="rounded-lg border border-cyan-500/40 bg-cyan-500/10 px-3 py-2 text-xs font-medium text-cyan-700 dark:text-cyan-300">
                    {et.detail.isolatedPatchBanner}
                  </div>
                )}
                {selectedExecDetail.diff_text ? (
                  <pre className="max-h-64 overflow-auto rounded-lg border border-borderSubtle bg-canvas p-3 font-mono text-[11px] text-ink-primary">
                    {selectedExecDetail.diff_text}
                  </pre>
                ) : (
                  <p className="text-ink-muted">{et.detail.noDiff}</p>
                )}
              </div>

              {/* Integração Governada no Repositório (Contrato 4.4) */}
              {selectedExecDetail.final_status === "completed" &&
                !selectedExecDetail.patch_discarded && (
                  <div className="space-y-3 border-t border-borderSubtle pt-3 text-xs">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <span className="font-semibold text-ink-primary">
                        {et.integration.title}
                      </span>
                      {integrationState?.integration && (
                        <span className="rounded border border-cyan-500/40 bg-cyan-500/10 px-2 py-0.5 font-mono text-[11px] text-cyan-700 dark:text-cyan-300">
                          {et.integration.statusLabels[integrationState.integration.status]}
                        </span>
                      )}
                    </div>
                    <p className="text-[11px] text-ink-muted">{et.integration.disclaimer}</p>

                    {integrationState?.integration?.error_message && (
                      <div className="rounded-lg border border-rose-500/40 bg-rose-500/10 px-3 py-2 text-xs text-rose-700 dark:text-rose-300">
                        {integrationState.integration.error_message}
                      </div>
                    )}

                    {(!integrationState?.integration ||
                      integrationState.integration.status === "held" ||
                      integrationState.integration.status === "drift_blocked") && (
                      <div className="space-y-2 rounded-lg border border-borderSubtle bg-canvas/60 p-3">
                        <div className="grid gap-2 sm:grid-cols-2">
                          <input
                            type="text"
                            value={intDecidedBy}
                            onChange={(e) => setIntDecidedBy(e.target.value)}
                            placeholder={et.integration.decidedByPlaceholder}
                            className="rounded-lg border border-borderSubtle bg-panel px-2.5 py-1.5 text-xs text-ink-primary"
                          />
                          <input
                            type="text"
                            value={intRationale}
                            onChange={(e) => setIntRationale(e.target.value)}
                            placeholder={et.integration.rationalePlaceholder}
                            className="rounded-lg border border-borderSubtle bg-panel px-2.5 py-1.5 text-xs text-ink-primary"
                          />
                        </div>
                        <input
                          type="text"
                          value={intRepoRoot}
                          onChange={(e) => setIntRepoRoot(e.target.value)}
                          placeholder={et.integration.repoRootPlaceholder}
                          className="w-full rounded-lg border border-borderSubtle bg-panel px-2.5 py-1.5 font-mono text-xs text-ink-primary"
                        />
                        {projectSourceRoot?.trim() && (
                          <p className="text-[11px] text-ink-muted">{et.repoRootPreFilledHint}</p>
                        )}
                        <div className="flex flex-wrap gap-2">
                          <button
                            type="button"
                            disabled={busy}
                            onClick={() => void handleIntegrate("accept_and_apply")}
                            className="rounded-lg bg-emerald-600 px-3 py-1.5 text-xs font-semibold text-white transition hover:bg-emerald-500 disabled:opacity-50"
                          >
                            {et.integration.acceptApplyBtn}
                          </button>
                          <button
                            type="button"
                            disabled={busy}
                            onClick={() => void handleIntegrate("hold_for_review")}
                            className="rounded-lg border border-amber-500/40 bg-amber-500/10 px-3 py-1.5 text-xs font-medium text-amber-700 transition hover:bg-amber-500/20 disabled:opacity-50 dark:text-amber-300"
                          >
                            {et.integration.holdBtn}
                          </button>
                          <button
                            type="button"
                            disabled={busy}
                            onClick={() => void handleIntegrate("reject_and_discard")}
                            className="rounded-lg border border-rose-500/40 bg-rose-500/10 px-3 py-1.5 text-xs font-medium text-rose-700 transition hover:bg-rose-500/20 disabled:opacity-50 dark:text-rose-300"
                          >
                            {et.integration.rejectBtn}
                          </button>
                        </div>
                      </div>
                    )}

                    {(integrationState?.integration?.status === "applying" ||
                      integrationState?.integration?.status === "apply_failed") && (
                      <button
                        type="button"
                        disabled={busy}
                        onClick={() => void handleReconcileIntegration()}
                        className="rounded-lg border border-amber-500/40 bg-amber-500/10 px-3 py-1.5 text-xs font-medium text-amber-700 transition hover:bg-amber-500/20 disabled:opacity-50 dark:text-amber-300"
                      >
                        {et.integration.reconcileIntegrationBtn}
                      </button>
                    )}

                    <div className="space-y-1.5">
                      <div className="text-[11px] font-semibold text-ink-muted">
                        {et.integration.eventsTitle}
                      </div>
                      {!integrationState || integrationState.events.length === 0 ? (
                        <p className="text-[11px] text-ink-muted">{et.integration.noEvents}</p>
                      ) : (
                        <ol className="space-y-1">
                          {integrationState.events.map((ev) => (
                            <li
                              key={ev.id}
                              className="rounded border border-borderSubtle bg-canvas/50 px-2.5 py-1.5 text-[11px]"
                            >
                              <div className="flex flex-wrap items-center justify-between gap-2 font-mono">
                                <span className="font-semibold text-ink-primary">
                                  #{ev.seq ?? "-"} {ev.action} ({ev.from_status ?? "—"} →{" "}
                                  {ev.to_status})
                                </span>
                                <span className="text-ink-muted">{ev.actor}</span>
                              </div>
                              <div className="mt-0.5 text-ink-secondary">{ev.rationale}</div>
                            </li>
                          ))}
                        </ol>
                      )}
                    </div>
                  </div>
                )}

              {/* Retroalimentação para Memória de Engenharia (4A) */}
              <div className="space-y-2.5 border-t border-borderSubtle pt-3 text-xs">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <span className="font-semibold text-ink-primary">{et.feedback.title}</span>
                  <button
                    type="button"
                    disabled={busy}
                    onClick={() => void handleLoadFeedbackDraft()}
                    className="rounded-lg border border-borderSubtle bg-canvas px-2.5 py-1 text-[11px] font-medium text-ink-secondary transition hover:border-brand-500/60 hover:text-ink-primary disabled:opacity-50"
                  >
                    {et.feedback.loadDraftBtn}
                  </button>
                </div>
                <p className="text-[11px] text-ink-muted">{et.feedback.notice}</p>

                {fbDraft && (
                  <form
                    onSubmit={handleRecordFeedback}
                    className="space-y-2.5 rounded-lg border border-borderSubtle bg-canvas/60 p-3"
                  >
                    <div className="grid gap-2 sm:grid-cols-2">
                      <label className="space-y-1">
                        <span className="text-[11px] text-ink-muted">
                          {et.feedback.typeLabel}
                        </span>
                        <select
                          aria-label={et.feedback.typeLabel}
                          value={fbType}
                          onChange={(e) => setFbType(e.target.value as EngineeringMemoryType)}
                          className="w-full rounded-lg border border-borderSubtle bg-panel px-2 py-1.5 text-xs text-ink-primary"
                        >
                          {(
                            [
                              "lesson_learned",
                              "execution_failure",
                              "regression",
                              "fix_pattern",
                              "verified_fact",
                              "hypothesis",
                              "recommendation",
                            ] as EngineeringMemoryType[]
                          ).map((k) => (
                            <option key={k} value={k}>
                              {t.memory.types[k]}
                            </option>
                          ))}
                        </select>
                      </label>
                      <label className="space-y-1">
                        <span className="text-[11px] text-ink-muted">
                          {et.feedback.scopeLabel}
                        </span>
                        <input
                          type="text"
                          value={fbScope}
                          onChange={(e) => setFbScope(e.target.value)}
                          className="w-full rounded-lg border border-borderSubtle bg-panel px-2.5 py-1.5 font-mono text-xs text-ink-primary"
                        />
                      </label>
                    </div>
                    <label className="block space-y-1">
                      <span className="text-[11px] text-ink-muted">{et.feedback.titleLabel}</span>
                      <input
                        type="text"
                        required
                        value={fbTitle}
                        onChange={(e) => setFbTitle(e.target.value)}
                        className="w-full rounded-lg border border-borderSubtle bg-panel px-2.5 py-1.5 text-xs text-ink-primary"
                      />
                    </label>
                    <label className="block space-y-1">
                      <span className="text-[11px] text-ink-muted">{et.feedback.summaryLabel}</span>
                      <textarea
                        required
                        rows={2}
                        value={fbSummary}
                        onChange={(e) => setFbSummary(e.target.value)}
                        className="w-full rounded-lg border border-borderSubtle bg-panel px-2.5 py-1.5 text-xs text-ink-primary"
                      />
                    </label>
                    <div className="space-y-1">
                      <div className="text-[11px] text-ink-muted">{et.feedback.evidencesLabel}</div>
                      {fbDraft.evidence_ids.length === 0 ? (
                        <p className="text-[11px] text-amber-600 dark:text-amber-400">
                          {et.feedback.noEvidences}
                        </p>
                      ) : (
                        <div className="flex flex-wrap gap-1.5">
                          {fbDraft.evidence_ids.map((eid) => (
                            <span
                              key={eid}
                              className="rounded border border-emerald-500/40 bg-emerald-500/10 px-2 py-0.5 font-mono text-[11px] text-emerald-700 dark:text-emerald-300"
                            >
                              {eid}
                            </span>
                          ))}
                        </div>
                      )}
                    </div>
                    <div className="flex flex-wrap items-center gap-2">
                      <input
                        type="text"
                        required
                        value={fbAuthor}
                        onChange={(e) => setFbAuthor(e.target.value)}
                        placeholder={et.feedback.authorPlaceholder}
                        className="flex-1 rounded-lg border border-borderSubtle bg-panel px-2.5 py-1.5 text-xs text-ink-primary"
                      />
                      <button
                        type="submit"
                        disabled={busy}
                        className="rounded-lg bg-brand-600 px-3 py-1.5 text-xs font-semibold text-white transition hover:bg-brand-500 disabled:opacity-50"
                      >
                        {et.feedback.submitBtn}
                      </button>
                    </div>
                  </form>
                )}
              </div>
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
