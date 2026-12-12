import { useCallback, useEffect, useState } from "react";
import {
  CheckCircle2,
  Eye,
  FileSearch,
  FolderOpen,
  Pencil,
  Trash2,
} from "lucide-react";
import { api } from "../api";
import type { CandidateBatchResponse, DiscoveredCandidateRecord, Project, Stage } from "../types";

interface Props {
  project: Project;
  stage: Stage | null;
  onChanged?: () => Promise<void> | void;
}

export function BootstrapReviewPanel({ project, stage, onChanged }: Props) {
  const [sourceRootInput, setSourceRootInput] = useState(project.source_root ?? "");
  const [savedRoot, setSavedRoot] = useState<string | null>(project.source_root ?? null);
  const [batch, setBatch] = useState<CandidateBatchResponse | null>(null);
  const [busy, setBusy] = useState(false);
  const [feedback, setFeedback] = useState<string | null>(null);

  // Insight anti-viés: mostra o trecho primeiro; revela a sugestão sob clique ("Ver sugestão")
  const [revealedIds, setRevealedIds] = useState<Record<string, boolean>>({});
  const [revealedAtById, setRevealedAtById] = useState<Record<string, number>>({});
  const [editingId, setEditingId] = useState<string | null>(null);
  const [editTitle, setEditTitle] = useState("");
  const [editPayloadText, setEditPayloadText] = useState("");

  useEffect(() => {
    setSourceRootInput(project.source_root ?? "");
    setSavedRoot(project.source_root ?? null);
  }, [project.id, project.source_root]);

  const loadBatch = useCallback(async () => {
    try {
      const res = await api.listProjectCandidates(project.id, stage?.id ?? null, 5);
      if (res.data) {
        setBatch(res.data);
      }
    } catch {
      // Silencioso no carregamento inicial caso a API ainda não tenha sido escaneada
    }
  }, [project.id, stage?.id]);

  useEffect(() => {
    void loadBatch();
  }, [loadBatch]);

  const handleSaveRoot = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!sourceRootInput.trim()) return;
    setBusy(true);
    setFeedback(null);
    try {
      const updated = await api.setProjectSourceRoot(project.id, sourceRootInput.trim());
      setSavedRoot(updated.source_root ?? sourceRootInput.trim());
      setFeedback("Pasta autorizada salva. Clique em 'Ler manifestos' para inspecionar.");
    } catch (err) {
      setFeedback(err instanceof Error ? err.message : "Erro ao salvar pasta autorizada.");
    } finally {
      setBusy(false);
    }
  };

  const handleScan = async () => {
    setBusy(true);
    setFeedback(null);
    try {
      const res = await api.scanProjectCandidates(project.id);
      setFeedback(res.message);
      setRevealedIds({});
      setRevealedAtById({});
      setEditingId(null);
      await loadBatch();
    } catch (err) {
      setFeedback(err instanceof Error ? err.message : "Erro ao ler manifestos.");
    } finally {
      setBusy(false);
    }
  };

  const openEdit = (cand: DiscoveredCandidateRecord) => {
    setEditingId(cand.id);
    setEditTitle(cand.title);
    setEditPayloadText(JSON.stringify(cand.payload, null, 2));
  };

  const handlePromote = async (cand: DiscoveredCandidateRecord, edited: boolean) => {
    setBusy(true);
    setFeedback(null);
    try {
      let parsedPayload: Record<string, unknown> | undefined;
      if (edited) {
        try {
          parsedPayload = JSON.parse(editPayloadText);
        } catch {
          setFeedback("Payload JSON inválido. Corrija antes de promover.");
          setBusy(false);
          return;
        }
      }
      const startedAt = revealedAtById[cand.id];
      const durationSec = startedAt
        ? Math.max(0.1, Number(((Date.now() - startedAt) / 1000).toFixed(1)))
        : null;
      // Fatos de manifesto valem para o projeto inteiro (stage_id = null)
      const res = await api.promoteCandidate(cand.id, {
        stage_id: null,
        title: edited ? editTitle.trim() : undefined,
        payload: edited ? parsedPayload : undefined,
        review_duration_seconds: durationSec,
      });
      setEditingId(null);
      setRevealedAtById((prev) => {
        const next = { ...prev };
        delete next[cand.id];
        return next;
      });
      setFeedback(
        res.details?.payload_edited
          ? "Candidato promovido com conteúdo editado (DERIVED_FROM — fora da meta SUPPORTS)."
          : edited
            ? "Candidato editado e promovido para todo o projeto (ainda não conferido)."
            : "Candidato promovido para todo o projeto com evidência vinculada (ainda não conferido)."
      );
      await loadBatch();
      await onChanged?.();
    } catch (err) {
      setFeedback(err instanceof Error ? err.message : "Erro ao promover candidato.");
    } finally {
      setBusy(false);
    }
  };

  const handleDismiss = async (cand: DiscoveredCandidateRecord) => {
    setBusy(true);
    setFeedback(null);
    try {
      const startedAt = revealedAtById[cand.id];
      const durationSec = startedAt
        ? Math.max(0.1, Number(((Date.now() - startedAt) / 1000).toFixed(1)))
        : null;
      await api.dismissCandidate(cand.id, durationSec);
      if (editingId === cand.id) setEditingId(null);
      setRevealedAtById((prev) => {
        const next = { ...prev };
        delete next[cand.id];
        return next;
      });
      setFeedback("Candidato descartado (só reaparece se o trecho mudar).");
      await loadBatch();
    } catch (err) {
      setFeedback(err instanceof Error ? err.message : "Erro ao descartar candidato.");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="rounded-xl border border-borderSubtle bg-panel p-5 shadow-card">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h2 className="flex items-center gap-2 font-display text-sm font-semibold text-ink-primary">
            <FileSearch className="h-4 w-4 text-brand-600 dark:text-brand-400" />
            Descoberta de Contexto (Read-only · Marco 4A)
          </h2>
          <p className="mt-0.5 text-xs text-ink-muted">
            Lê <code>pyproject.toml</code> e <code>package.json</code> sem aprovação automática. Até 5 candidatos por lote, priorizados pela etapa ativa.
          </p>
        </div>
        {batch && (
          <div className="flex flex-wrap gap-2 text-[11px] tabular-nums text-ink-secondary">
            <span className="rounded-md bg-canvas px-2 py-1">Pendentes: {batch.summary.suggested}</span>
            <span className="rounded-md bg-canvas px-2 py-1">Promovidos: {batch.summary.promoted}</span>
            <span className="rounded-md bg-canvas px-2 py-1">Editados: {batch.summary.edited_count}</span>
            <span className="rounded-md bg-canvas px-2 py-1">Descartados: {batch.summary.dismissed}</span>
            {batch.summary.avg_review_seconds != null && (
              <span className="rounded-md bg-canvas px-2 py-1">
                Média revisão: {batch.summary.avg_review_seconds}s
              </span>
            )}
          </div>
        )}
      </div>

      {/* Registro único da pasta autorizada + botão Ler manifestos */}
      <form onSubmit={handleSaveRoot} className="mt-4 flex flex-wrap items-center gap-2">
        <div className="flex min-w-[260px] flex-1 items-center gap-2 rounded-lg border border-borderSubtle bg-canvas px-3 py-1.5">
          <FolderOpen className="h-3.5 w-3.5 shrink-0 text-ink-muted" />
          <input
            value={sourceRootInput}
            onChange={(e) => setSourceRootInput(e.target.value)}
            placeholder="Pasta raiz autorizada do projeto (ex.: C:/projetos/meu-app)"
            className="w-full bg-transparent text-xs text-ink-primary focus:outline-none"
          />
        </div>
        <button
          type="submit"
          disabled={busy || !sourceRootInput.trim()}
          className="rounded-lg border border-borderSubtle bg-canvas px-3 py-1.5 text-xs font-medium text-ink-primary hover:border-brand-500 disabled:opacity-50"
        >
          Salvar pasta
        </button>
        <button
          type="button"
          disabled={busy || !savedRoot}
          onClick={handleScan}
          className="rounded-lg bg-brand-600 px-3.5 py-1.5 text-xs font-semibold text-white hover:bg-brand-500 disabled:opacity-50"
        >
          Ler manifestos
        </button>
      </form>

      {feedback && (
        <p className="mt-3 rounded-md border border-borderSubtle bg-canvas px-3 py-2 text-xs text-brand-700 dark:text-accent-cyan">
          {feedback}
        </p>
      )}

      {/* Lote de até 5 candidatos — SEM botão "Aprovar tudo" */}
      {batch && batch.items.length > 0 && (
        <div className="mt-4 space-y-3">
          {batch.items.map((cand) => {
            const isRevealed = Boolean(revealedIds[cand.id]);
            const isEditing = editingId === cand.id;
            return (
              <div
                key={cand.id}
                className="space-y-2.5 rounded-lg border border-borderSubtle bg-canvas p-3.5 text-xs"
              >
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex items-center gap-2">
                    <span className="rounded bg-panel px-2 py-0.5 font-mono text-[10px] text-ink-primary">
                      {cand.relative_path}
                    </span>
                    <span className="rounded bg-amber-500/15 px-2 py-0.5 text-[10px] font-medium text-amber-700 dark:text-amber-300">
                      Ainda não conferido
                    </span>
                  </div>
                  <span className="font-mono text-[10px] text-ink-muted">
                    {cand.source_hash.slice(0, 19)}…
                  </span>
                </div>

                {/* Trecho primeiro (pensar antes de ver a sugestão) */}
                <div>
                  <p className="text-[10px] font-semibold uppercase tracking-wider text-ink-muted">
                    Trecho extraído da fonte
                  </p>
                  <pre className="mt-1 overflow-x-auto rounded-md border border-borderSubtle bg-panel p-2 font-mono text-[11px] text-ink-primary">
                    {cand.excerpt}
                  </pre>
                </div>

                {!isRevealed ? (
                  <div className="flex items-center justify-between gap-2 pt-1">
                    <span className="text-[11px] text-ink-muted">
                      Leia o trecho acima e pense no que ele muda para a IA antes de abrir a sugestão.
                    </span>
                    <button
                      type="button"
                      onClick={() => {
                        setRevealedIds((prev) => ({ ...prev, [cand.id]: true }));
                        setRevealedAtById((prev) =>
                          prev[cand.id] ? prev : { ...prev, [cand.id]: Date.now() }
                        );
                      }}
                      className="flex shrink-0 items-center gap-1 rounded-md border border-brand-500/50 bg-brand-600/15 px-3 py-1.5 text-xs font-semibold text-ink-primary hover:bg-brand-600 hover:text-white"
                    >
                      <Eye className="h-3.5 w-3.5 text-brand-600 dark:text-brand-400" /> Ver sugestão
                    </button>
                  </div>
                ) : (
                  <div className="space-y-2.5 border-t border-borderSubtle pt-2.5">
                    {!isEditing ? (
                      <>
                        <div>
                          <p className="text-[10px] font-semibold uppercase tracking-wider text-ink-muted">
                            Sugestão ({cand.candidate_type})
                          </p>
                          <p className="mt-0.5 font-semibold text-ink-primary">{cand.title}</p>
                        </div>
                        <div className="flex flex-wrap gap-2">
                          <button
                            type="button"
                            disabled={busy}
                            onClick={() => handlePromote(cand, false)}
                            className="flex items-center gap-1 rounded-md bg-emerald-600 px-3 py-1.5 text-xs font-semibold text-white hover:bg-emerald-500 disabled:opacity-50"
                          >
                            <CheckCircle2 className="h-3.5 w-3.5" /> Promover
                          </button>
                          <button
                            type="button"
                            disabled={busy}
                            onClick={() => openEdit(cand)}
                            className="flex items-center gap-1 rounded-md border border-borderSubtle bg-panel px-3 py-1.5 text-xs font-medium text-ink-primary hover:border-brand-500 disabled:opacity-50"
                          >
                            <Pencil className="h-3.5 w-3.5" /> Editar e promover
                          </button>
                          <button
                            type="button"
                            disabled={busy}
                            onClick={() => handleDismiss(cand)}
                            className="flex items-center gap-1 rounded-md border border-rose-500/30 bg-rose-500/10 px-3 py-1.5 text-xs font-medium text-rose-700 hover:bg-rose-500/20 disabled:opacity-50 dark:text-rose-300"
                          >
                            <Trash2 className="h-3.5 w-3.5" /> Descartar
                          </button>
                        </div>
                      </>
                    ) : (
                      <div className="space-y-2">
                        <input
                          value={editTitle}
                          onChange={(e) => setEditTitle(e.target.value)}
                          aria-label="Editar título do candidato"
                          className="w-full rounded-md border border-borderSubtle bg-panel px-2.5 py-1.5 text-xs text-ink-primary focus:border-brand-500 focus:outline-none"
                        />
                        <textarea
                          value={editPayloadText}
                          onChange={(e) => setEditPayloadText(e.target.value)}
                          rows={4}
                          aria-label="Editar payload JSON do candidato"
                          className="w-full rounded-md border border-borderSubtle bg-panel px-2.5 py-1.5 font-mono text-[11px] text-ink-primary focus:border-brand-500 focus:outline-none"
                        />
                        <div className="flex gap-2">
                          <button
                            type="button"
                            disabled={busy || !editTitle.trim()}
                            onClick={() => handlePromote(cand, true)}
                            className="rounded-md bg-emerald-600 px-3 py-1.5 text-xs font-semibold text-white hover:bg-emerald-500 disabled:opacity-50"
                          >
                            Salvar e promover
                          </button>
                          <button
                            type="button"
                            onClick={() => setEditingId(null)}
                            className="rounded-md border border-borderSubtle bg-panel px-3 py-1.5 text-xs text-ink-secondary"
                          >
                            Cancelar
                          </button>
                        </div>
                      </div>
                    )}
                  </div>
                )}
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}
