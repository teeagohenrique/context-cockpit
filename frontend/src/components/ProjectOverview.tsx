import { ShieldCheck, RefreshCw } from "lucide-react";
import type { Project, ProjectSkillRecord, Stage, StageGraphResponse } from "../types";

interface Props {
  project: Project | null;
  stage: Stage | null;
  graph: StageGraphResponse | null;
  skills: ProjectSkillRecord[];
  onToggleSkill: (skillId: string, enabled: boolean) => Promise<void>;
  onVerifySources: () => Promise<void>;
  verifyMessage: string | null;
}

export function ProjectOverview({
  project,
  stage,
  graph,
  skills,
  onToggleSkill,
  onVerifySources,
  verifyMessage,
}: Props) {
  if (!project || !stage) return null;

  return (
    <div className="mx-auto max-w-6xl space-y-6 p-6">
      <div className="rounded-xl border border-borderSubtle bg-panel p-5">
        <div className="flex flex-wrap items-start justify-between gap-4">
          <div>
            <span className="text-xs font-semibold uppercase tracking-wider text-cyan-400">
              Estrela Norte
            </span>
            <h1 className="mt-1 text-2xl font-bold text-slate-100">{project.name}</h1>
            <p className="mt-2 max-w-3xl text-sm text-slate-300">{project.north_star}</p>
          </div>
          <button
            onClick={onVerifySources}
            className="flex items-center gap-2 rounded-lg border border-borderSubtle bg-canvas px-3.5 py-2 text-xs font-medium text-slate-200 hover:border-cyan-500"
          >
            <RefreshCw className="h-3.5 w-3.5" /> Verificar hashes de fontes locais
          </button>
        </div>
        {verifyMessage && (
          <p className="mt-3 rounded-md bg-canvas px-3 py-2 text-xs text-cyan-300">
            {verifyMessage}
          </p>
        )}
      </div>

      <div className="grid grid-cols-1 gap-5 md:grid-cols-2">
        <div className="rounded-xl border border-borderSubtle bg-panel p-5">
          <h2 className="text-sm font-semibold uppercase tracking-wider text-slate-400">
            Etapa Ativa
          </h2>
          <p className="mt-2 text-base font-semibold text-slate-100">{stage.title}</p>
          <p className="mt-1 text-sm text-slate-300">{stage.objective}</p>
          <div className="mt-3 flex flex-wrap gap-1.5">
            {stage.scope.map((s) => (
              <span
                key={s}
                className="rounded-full bg-cyan-500/15 px-2.5 py-0.5 font-mono text-xs text-cyan-300"
              >
                {s}
              </span>
            ))}
          </div>
          <h3 className="mt-4 text-xs font-semibold uppercase tracking-wider text-slate-400">
            Critérios de Pronto
          </h3>
          <ul className="mt-2 space-y-1.5 text-xs text-slate-300">
            {stage.done_criteria.map((c, idx) => (
              <li key={idx}>• {c}</li>
            ))}
          </ul>
        </div>

        <div className="rounded-xl border border-borderSubtle bg-panel p-5">
          <h2 className="mb-3 flex items-center gap-2 text-sm font-semibold uppercase tracking-wider text-slate-400">
            <ShieldCheck className="h-4 w-4 text-cyan-400" /> Catálogo de Skills do Projeto
          </h2>
          <p className="mb-3 text-xs text-slate-400">
            Habilitar uma skill a torna elegível para o compilador (nunca executa scripts automaticamente).
          </p>
          <div className="space-y-2">
            {skills.map((skl) => (
              <div
                key={skl.id}
                className="flex items-center justify-between rounded-lg border border-borderSubtle bg-canvas p-3"
              >
                <div className="pr-3">
                  <p className="font-mono text-xs font-semibold text-slate-100">{skl.name}</p>
                  <p className="mt-0.5 text-[11px] text-slate-400">{skl.description}</p>
                </div>
                <button
                  onClick={() => onToggleSkill(skl.id, !skl.enabled)}
                  className={`shrink-0 rounded-md px-3 py-1 text-xs font-medium transition ${
                    skl.enabled
                      ? "bg-cyan-500 text-slate-950"
                      : "border border-borderSubtle bg-panel text-slate-300 hover:bg-panelHover"
                  }`}
                >
                  {skl.enabled ? "Habilitada" : "Desligada"}
                </button>
              </div>
            ))}
          </div>
        </div>
      </div>

      {graph && graph.warnings.length > 0 && (
        <div className="rounded-xl border border-amber-500/40 bg-amber-500/10 p-4 text-xs text-amber-200">
          <p className="mb-1 font-semibold">Alertas de Governança</p>
          {graph.warnings.map((w, i) => (
            <p key={i}>• {w}</p>
          ))}
        </div>
      )}
    </div>
  );
}
