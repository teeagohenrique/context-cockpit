import { useMemo, useState } from "react";
import { Check, X, ShieldAlert, CheckCircle2 } from "lucide-react";
import type { CompiledRouteResult } from "../types";
import { humanReason, humanStatus } from "../utils/labels";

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
}

export function DecisionRoomView({
  focus,
  coverage,
  budgetLimit,
  overrides,
  onBudgetChange,
  onToggleOverride,
  onApprove,
}: Props) {
  const [selectedRoute, setSelectedRoute] = useState<"focus" | "coverage">("focus");
  const [rationale, setRationale] = useState("");
  const [submitting, setSubmitting] = useState(false);

  const activeRouteData = selectedRoute === "focus" ? focus : coverage;
  const canApproveActive = Boolean(activeRouteData?.can_approve);

  // UUID único por intenção de aprovação (mantido em retries da mesma intenção; renovado ao mudar rota/fingerprint/justificativa)
  const idempotencyKey = useMemo(() => {
    const uid =
      typeof crypto !== "undefined" && typeof crypto.randomUUID === "function"
        ? crypto.randomUUID()
        : `${Date.now()}-${Math.random().toString(16).slice(2)}`;
    return `apr_${uid}`;
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [selectedRoute, activeRouteData?.compilation_fingerprint, rationale]);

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
            <span>
              Base fixa+obrigatória: {data.fixed_tokens + data.required_tokens} tok
            </span>
          </div>
          <div className="h-2 w-full overflow-hidden rounded-full bg-canvas">
            <div
              className={`h-full transition-all ${
                data.available_tokens < 0 ? "bg-rose-500" : "bg-cyan-400"
              }`}
              style={{ width: `${pct}%` }}
            />
          </div>
        </div>

        {data.blocking_reasons.length > 0 && (
          <div className="mb-3 rounded-lg border border-rose-500/40 bg-rose-500/10 p-2.5 text-xs text-rose-200">
            <div className="mb-1 flex items-center gap-1.5 font-semibold">
              <ShieldAlert className="h-4 w-4" /> Bloqueios ativos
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
    <div className="mx-auto max-w-7xl space-y-5 p-6">
      <div className="flex flex-wrap items-center justify-between gap-4 rounded-xl border border-borderSubtle bg-panel p-4">
        <div>
          <h2 className="text-lg font-semibold text-slate-100">Sala de Decisão — Foco vs Cobertura</h2>
          <p className="text-xs text-slate-400">
            Compare as duas rotas sob o mesmo teto. Ajuste o simulador de orçamento ou aplique overrides em itens opcionais.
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
        {renderRouteCard("Rota de Foco (Profundidade Direta)", focus, "focus")}
        {renderRouteCard("Rota de Cobertura (Amplitude Adjacente)", coverage, "coverage")}
      </div>

      <div className="rounded-xl border border-borderSubtle bg-panel p-4">
        <h3 className="mb-2 text-sm font-semibold text-slate-100">
          Aprovação Humana e Mini-ADR (Rota selecionada:{" "}
          <span className="text-cyan-400">{selectedRoute === "focus" ? "Foco" : "Cobertura"}</span>)
        </h3>
        <div className="flex flex-col gap-3 sm:flex-row">
          <input
            value={rationale}
            onChange={(e) => setRationale(e.target.value)}
            placeholder="Justificativa curta da escolha (ex.: Cobertura inclui decisão mobile v1 mantendo o mesmo teto)..."
            className="flex-1 rounded-lg border border-borderSubtle bg-canvas px-3 py-2 text-sm text-slate-100 placeholder-slate-500 focus:border-cyan-500 focus:outline-none"
          />
          <button
            disabled={!rationale.trim() || !canApproveActive || submitting}
            onClick={handleApprove}
            className="flex items-center justify-center gap-2 rounded-lg bg-cyan-500 px-5 py-2 text-sm font-semibold text-slate-950 transition hover:bg-cyan-400 disabled:opacity-40"
          >
            <CheckCircle2 className="h-4 w-4" />
            {!canApproveActive
              ? "Aprovação bloqueada"
              : submitting
              ? "Congelando..."
              : "Aprovar e Congelar Snapshot"}
          </button>
        </div>
      </div>
    </div>
  );
}
