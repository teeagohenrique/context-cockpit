import { useState } from "react";
import type { OutcomeRecord, PackageRecord, ProjectMetrics } from "../types";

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
    missing_context: string;
    unnecessary_context: string;
    rework_notes: string;
  }) => Promise<boolean>;
}

export function OutcomesView({ activePackage, outcomes, metrics, onRecordOutcome }: Props) {
  const [harness, setHarness] = useState("claude-code");
  const [result, setResult] = useState<"success" | "partial" | "failed" | "aborted">("success");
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
      <div className="mx-auto max-w-4xl p-8 text-center text-sm text-slate-400">
        Aprove um pacote primeiro para registrar o resultado da execução na IA.
      </div>
    );
  }

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    try {
      const parsedTokens = actualTokens ? Number(actualTokens) : null;
      const ok = await onRecordOutcome({
        harness,
        result,
        tests_summary: testsSummary,
        actual_tokens: parsedTokens,
        measurement_source: parsedTokens !== null ? (source.trim() || "manual_log") : (source.trim() || null),
        prep_time_minutes: prepTime ? Number(prepTime) : null,
        task_label: taskLabel.trim(),
        alternative_route_note: altRouteNote.trim(),
        missing_context: missing,
        unnecessary_context: unnecessary,
        rework_notes: rework,
      });
      if (ok) {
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

  return (
    <div className="mx-auto max-w-5xl space-y-6 p-6">
      {metrics && (
        <div className="grid grid-cols-1 gap-3 md:grid-cols-3">
          <div className="rounded-xl border border-borderSubtle bg-panel p-4 text-xs">
            <p className="font-semibold uppercase tracking-wider text-cyan-400">Eficiência</p>
            <p className="mt-2 text-slate-300">
              Pacotes aprovados: <strong>{metrics.efficiency.packages_approved}</strong>
            </p>
            <p className="text-slate-300">
              Média estimada (Cockpit): <strong>{metrics.efficiency.avg_package_estimated_tokens} tok</strong>
            </p>
            <p className="text-slate-300">
              Média real (IA):{" "}
              <strong>{metrics.efficiency.avg_harness_actual_tokens ?? "sem medição"}</strong>
            </p>
            {metrics.efficiency.avg_prep_time_minutes != null && (
              <p className="text-slate-300">
                Tempo médio de preparo: <strong>{metrics.efficiency.avg_prep_time_minutes} min</strong>
              </p>
            )}
          </div>
          <div className="rounded-xl border border-borderSubtle bg-panel p-4 text-xs">
            <p className="font-semibold uppercase tracking-wider text-emerald-400">Suficiência</p>
            <p className="mt-2 text-slate-300">
              Resultados registrados: <strong>{metrics.sufficiency.outcomes_recorded}</strong>
            </p>
            <p className="text-slate-300">
              Sucesso / Parcial: <strong>{metrics.sufficiency.success_count}</strong> /{" "}
              <strong>{metrics.sufficiency.partial_count}</strong>
            </p>
            <p className="text-slate-300">
              Relatos de falta de contexto: <strong>{metrics.sufficiency.missing_context_reports}</strong>
            </p>
          </div>
          <div className="rounded-xl border border-borderSubtle bg-panel p-4 text-xs">
            <p className="font-semibold uppercase tracking-wider text-violet-400">Governança</p>
            <p className="mt-2 text-slate-300">
              Itens de contexto: <strong>{metrics.governance.total_context_items}</strong> (em revisão:{" "}
              <strong>{metrics.governance.review_required_items}</strong>)
            </p>
            <p className="text-slate-300">
              Decisões (mini-ADRs): <strong>{metrics.governance.total_decisions}</strong>
            </p>
            <p className="text-slate-300">
              Evidências: <strong>{metrics.governance.total_evidence}</strong>
            </p>
          </div>
        </div>
      )}

      {outcomes.length > 0 && (
        <div className="space-y-2.5">
          <h3 className="text-xs font-semibold uppercase tracking-wider text-slate-400">
            Resultados Registrados ({outcomes.length})
          </h3>
          {outcomes.map((o) => (
            <div key={o.id} className="rounded-xl border border-borderSubtle bg-panel p-4 text-xs">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <span className="font-semibold text-slate-100">
                  {o.harness} — <span className="text-cyan-400">{o.result}</span>
                </span>
                <span className="font-mono text-slate-400">
                  Consumo real: {o.actual_tokens ?? "não informado"} ({o.measurement_source ?? "n/a"})
                </span>
              </div>
              {o.tests_summary && <p className="mt-1 text-slate-300">Testes: {o.tests_summary}</p>}
              {o.missing_context && <p className="mt-1 text-amber-300">Faltou: {o.missing_context}</p>}
              {o.rework_notes && <p className="mt-1 text-slate-400">Notas: {o.rework_notes}</p>}
            </div>
          ))}
        </div>
      )}

      <div className="rounded-xl border border-borderSubtle bg-panel p-5">
        <h2 className="text-lg font-semibold text-slate-100">
          Como a IA se saiu com a Versão {activePackage.version}?
        </h2>
        <p className="mt-1 text-xs text-slate-400">
          Tamanho estimado pelo Cockpit: <strong>{activePackage.estimated_tokens} tokens</strong>.
          Registre abaixo se a tarefa funcionou e o que faltou ou sobrou.
        </p>

        <form onSubmit={handleSubmit} className="mt-4 grid grid-cols-1 gap-3 md:grid-cols-2">
          <input
            value={taskLabel}
            onChange={(e) => setTaskLabel(e.target.value)}
            placeholder="Nome curto da tarefa (ex.: Tarefa #2 — Corrigir login)"
            className="rounded-lg border border-borderSubtle bg-canvas px-3 py-2 text-xs text-slate-100"
          />
          <input
            value={prepTime}
            onChange={(e) => setPrepTime(e.target.value)}
            type="number"
            step="0.5"
            min="0"
            placeholder="Tempo que você levou preparando (em minutos)"
            className="rounded-lg border border-borderSubtle bg-canvas px-3 py-2 text-xs text-slate-100"
          />
          <input
            value={harness}
            onChange={(e) => setHarness(e.target.value)}
            placeholder="Qual IA você usou? (ex.: ChatGPT, Claude, Cursor, Gemini)"
            className="rounded-lg border border-borderSubtle bg-canvas px-3 py-2 text-xs text-slate-100"
          />
          <select
            value={result}
            onChange={(e) => setResult(e.target.value as typeof result)}
            className="rounded-lg border border-borderSubtle bg-canvas px-3 py-2 text-xs text-slate-100"
          >
            <option value="success">Sucesso</option>
            <option value="partial">Parcial</option>
            <option value="failed">Falhou</option>
            <option value="aborted">Abortado</option>
          </select>
          <input
            value={actualTokens}
            onChange={(e) => setActualTokens(e.target.value)}
            type="number"
            placeholder="Consumo real informado pelo harness (opcional)"
            className="rounded-lg border border-borderSubtle bg-canvas px-3 py-2 text-xs text-slate-100"
          />
          <input
            value={source}
            onChange={(e) => setSource(e.target.value)}
            placeholder="Fonte da medição (ex.: claude_code_status, manual_log)"
            className="rounded-lg border border-borderSubtle bg-canvas px-3 py-2 text-xs text-slate-100"
          />
          <input
            value={testsSummary}
            onChange={(e) => setTestsSummary(e.target.value)}
            placeholder="Resumo de testes (ex.: 18 passed)"
            className="rounded-lg border border-borderSubtle bg-canvas px-3 py-2 text-xs text-slate-100 md:col-span-2"
          />
          <input
            value={missing}
            onChange={(e) => setMissing(e.target.value)}
            placeholder="Informação ausente que precisou recuperar depois"
            className="rounded-lg border border-borderSubtle bg-canvas px-3 py-2 text-xs text-slate-100"
          />
          <input
            value={unnecessary}
            onChange={(e) => setUnnecessary(e.target.value)}
            placeholder="Conteúdo enviado que se mostrou desnecessário"
            className="rounded-lg border border-borderSubtle bg-canvas px-3 py-2 text-xs text-slate-100"
          />
          <input
            value={altRouteNote}
            onChange={(e) => setAltRouteNote(e.target.value)}
            placeholder="A outra rota (Foco ou Cobertura) teria mudado o resultado? (opcional)"
            className="rounded-lg border border-borderSubtle bg-canvas px-3 py-2 text-xs text-slate-100 md:col-span-2"
          />
          <textarea
            value={rework}
            onChange={(e) => setRework(e.target.value)}
            rows={2}
            placeholder="Notas de retrabalho ou aprendizado para a próxima etapa..."
            className="rounded-lg border border-borderSubtle bg-canvas px-3 py-2 text-xs text-slate-100 md:col-span-2"
          />
          <button
            type="submit"
            className="rounded-lg bg-cyan-500 px-4 py-2 text-xs font-semibold text-slate-950 hover:bg-cyan-400 md:col-span-2"
          >
            Salvar Resultado
          </button>
        </form>
      </div>
    </div>
  );
}
