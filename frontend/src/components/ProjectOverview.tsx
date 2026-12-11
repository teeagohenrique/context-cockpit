import { useState } from "react";
import { ShieldCheck, RefreshCw, Plus } from "lucide-react";
import type { Project, ProjectSkillRecord, Stage, StageGraphResponse } from "../types";

interface Props {
  projects: Project[];
  stages: Stage[];
  project: Project | null;
  stage: Stage | null;
  graph: StageGraphResponse | null;
  skills: ProjectSkillRecord[];
  onSelectProject: (projectId: string) => Promise<void>;
  onSelectStage: (stageId: string) => Promise<void>;
  onCreateProject: (name: string, northStar: string) => Promise<void>;
  onCreateStage: (title: string, objective: string, scope: string[], doneCriteria: string[]) => Promise<void>;
  onCreateItem: (body: {
    item_type: "hard_fact" | "narrative_summary" | "constraint" | "acceptance_criterion";
    title: string;
    payload: Record<string, unknown>;
    scope: string[];
    mandatory: boolean;
  }) => Promise<string | null>;
  onCreateDecision: (statement: string, rationale: string) => Promise<void>;
  onToggleSkill: (skillId: string, enabled: boolean) => Promise<void>;
  onVerifySources: () => Promise<void>;
  verifyMessage: string | null;
}

export function ProjectOverview({
  projects,
  stages,
  project,
  stage,
  graph,
  skills,
  onSelectProject,
  onSelectStage,
  onCreateProject,
  onCreateStage,
  onCreateItem,
  onCreateDecision,
  onToggleSkill,
  onVerifySources,
  verifyMessage,
}: Props) {
  const [newPrjName, setNewPrjName] = useState("");
  const [newPrjStar, setNewPrjStar] = useState("");
  const [newStgTitle, setNewStgTitle] = useState("");
  const [newStgObj, setNewStgObj] = useState("");
  const [newStgScope, setNewStgScope] = useState("");

  const [itemType, setItemType] = useState<
    "hard_fact" | "narrative_summary" | "constraint" | "acceptance_criterion"
  >("hard_fact");
  const [itemTitle, setItemTitle] = useState("");
  const [itemBody, setItemBody] = useState("");
  const [itemMandatory, setItemMandatory] = useState(false);
  const [itemFeedback, setItemFeedback] = useState<string | null>(null);

  const [decStatement, setDecStatement] = useState("");
  const [decRationale, setDecRationale] = useState("");

  const handleAddItem = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!itemTitle.trim() || !itemBody.trim()) return;
    let payload: Record<string, unknown>;
    if (itemType === "hard_fact") {
      try {
        payload = JSON.parse(itemBody);
      } catch {
        setItemFeedback("Para Fato Rígido, informe um JSON válido (ex.: {\"ttl\": 900}).");
        return;
      }
    } else {
      payload = { text: itemBody.trim() };
    }
    const msg = await onCreateItem({
      item_type: itemType,
      title: itemTitle.trim(),
      payload,
      scope: stage?.scope ?? [],
      mandatory: itemMandatory,
    });
    setItemFeedback(
      msg ?? "Item cadastrado como CAPTURED. Aprove-o no Mapa Vivo para entrar nas compilações."
    );
    if (!msg) {
      setItemTitle("");
      setItemBody("");
      setItemMandatory(false);
    }
  };

  return (
    <div className="mx-auto max-w-6xl space-y-6 p-6">
      {/* Barra de Seleção de Projeto e Etapa */}
      <div className="grid grid-cols-1 gap-4 rounded-xl border border-borderSubtle bg-panel p-4 md:grid-cols-2">
        <div>
          <label className="mb-1 block text-xs font-semibold uppercase tracking-wider text-slate-400">
            Projeto Ativo
          </label>
          <select
            value={project?.id ?? ""}
            onChange={(e) => void onSelectProject(e.target.value)}
            className="w-full rounded-lg border border-borderSubtle bg-canvas px-3 py-2 text-xs text-slate-100"
          >
            {projects.map((p) => (
              <option key={p.id} value={p.id}>
                {p.name}
              </option>
            ))}
          </select>
        </div>
        <div>
          <label className="mb-1 block text-xs font-semibold uppercase tracking-wider text-slate-400">
            Etapa Ativa
          </label>
          <select
            value={stage?.id ?? ""}
            onChange={(e) => void onSelectStage(e.target.value)}
            className="w-full rounded-lg border border-borderSubtle bg-canvas px-3 py-2 text-xs text-slate-100"
          >
            {stages.map((s) => (
              <option key={s.id} value={s.id}>
                {s.title}
              </option>
            ))}
          </select>
        </div>
      </div>

      {project && (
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
      )}

      {/* Formulários de criação (Projeto e Etapa) */}
      <div className="grid grid-cols-1 gap-5 md:grid-cols-2">
        <form
          onSubmit={async (e) => {
            e.preventDefault();
            if (!newPrjName.trim() || !newPrjStar.trim()) return;
            await onCreateProject(newPrjName.trim(), newPrjStar.trim());
            setNewPrjName("");
            setNewPrjStar("");
          }}
          className="space-y-2.5 rounded-xl border border-borderSubtle bg-panel p-4"
        >
          <h3 className="flex items-center gap-1.5 text-xs font-semibold uppercase tracking-wider text-slate-400">
            <Plus className="h-3.5 w-3.5 text-cyan-400" /> Criar Novo Projeto
          </h3>
          <input
            value={newPrjName}
            onChange={(e) => setNewPrjName(e.target.value)}
            placeholder="Nome do projeto"
            className="w-full rounded-lg border border-borderSubtle bg-canvas px-3 py-2 text-xs text-slate-100"
          />
          <input
            value={newPrjStar}
            onChange={(e) => setNewPrjStar(e.target.value)}
            placeholder="Estrela Norte (objetivo duradouro)"
            className="w-full rounded-lg border border-borderSubtle bg-canvas px-3 py-2 text-xs text-slate-100"
          />
          <button
            type="submit"
            className="rounded-lg bg-cyan-500 px-3.5 py-1.5 text-xs font-semibold text-slate-950 hover:bg-cyan-400"
          >
            Criar Projeto
          </button>
        </form>

        <form
          onSubmit={async (e) => {
            e.preventDefault();
            if (!newStgTitle.trim() || !newStgObj.trim()) return;
            const scopes = newStgScope
              .split(",")
              .map((s) => s.trim())
              .filter(Boolean);
            await onCreateStage(newStgTitle.trim(), newStgObj.trim(), scopes, []);
            setNewStgTitle("");
            setNewStgObj("");
            setNewStgScope("");
          }}
          className="space-y-2.5 rounded-xl border border-borderSubtle bg-panel p-4"
        >
          <h3 className="flex items-center gap-1.5 text-xs font-semibold uppercase tracking-wider text-slate-400">
            <Plus className="h-3.5 w-3.5 text-cyan-400" /> Nova Etapa no Projeto Ativo
          </h3>
          <input
            value={newStgTitle}
            onChange={(e) => setNewStgTitle(e.target.value)}
            placeholder="Título da etapa"
            className="w-full rounded-lg border border-borderSubtle bg-canvas px-3 py-2 text-xs text-slate-100"
          />
          <input
            value={newStgObj}
            onChange={(e) => setNewStgObj(e.target.value)}
            placeholder="Objetivo da etapa"
            className="w-full rounded-lg border border-borderSubtle bg-canvas px-3 py-2 text-xs text-slate-100"
          />
          <input
            value={newStgScope}
            onChange={(e) => setNewStgScope(e.target.value)}
            placeholder="Escopo separado por vírgula (ex.: auth, billing)"
            className="w-full rounded-lg border border-borderSubtle bg-canvas px-3 py-2 text-xs text-slate-100"
          />
          <button
            type="submit"
            className="rounded-lg bg-cyan-500 px-3.5 py-1.5 text-xs font-semibold text-slate-950 hover:bg-cyan-400"
          >
            Criar Etapa
          </button>
        </form>
      </div>

      {/* Cadastro de Conhecimento (Item + Decisão) */}
      {project && stage && (
        <div className="grid grid-cols-1 gap-5 md:grid-cols-2">
          <form
            onSubmit={handleAddItem}
            className="space-y-2.5 rounded-xl border border-borderSubtle bg-panel p-4"
          >
            <h3 className="text-xs font-semibold uppercase tracking-wider text-slate-400">
              Capturar Novo Item de Contexto (entra como CAPTURED)
            </h3>
            <div className="grid grid-cols-2 gap-2">
              <select
                value={itemType}
                onChange={(e) => setItemType(e.target.value as typeof itemType)}
                className="rounded-lg border border-borderSubtle bg-canvas px-3 py-2 text-xs text-slate-100"
              >
                <option value="hard_fact">Fato Rígido (JSON)</option>
                <option value="constraint">Restrição (Negativo)</option>
                <option value="narrative_summary">Resumo Narrativo</option>
                <option value="acceptance_criterion">Critério de Aceite</option>
              </select>
              <label className="flex items-center gap-2 rounded-lg border border-borderSubtle bg-canvas px-3 py-2 text-xs text-slate-300">
                <input
                  type="checkbox"
                  checked={itemMandatory}
                  onChange={(e) => setItemMandatory(e.target.checked)}
                />
                Obrigatório na etapa
              </label>
            </div>
            <input
              value={itemTitle}
              onChange={(e) => setItemTitle(e.target.value)}
              placeholder="Título do item"
              className="w-full rounded-lg border border-borderSubtle bg-canvas px-3 py-2 text-xs text-slate-100"
            />
            <textarea
              value={itemBody}
              onChange={(e) => setItemBody(e.target.value)}
              rows={3}
              placeholder={
                itemType === "hard_fact"
                  ? '{"endpoint": "POST /v1/...", "ttl": 900}'
                  : "Texto do item de contexto..."
              }
              className="w-full rounded-lg border border-borderSubtle bg-canvas px-3 py-2 font-mono text-xs text-slate-100"
            />
            <button
              type="submit"
              className="rounded-lg bg-cyan-500 px-3.5 py-1.5 text-xs font-semibold text-slate-950 hover:bg-cyan-400"
            >
              Salvar como CAPTURED
            </button>
            {itemFeedback && <p className="text-xs text-amber-300">{itemFeedback}</p>}
          </form>

          <form
            onSubmit={async (e) => {
              e.preventDefault();
              if (!decStatement.trim() || !decRationale.trim()) return;
              await onCreateDecision(decStatement.trim(), decRationale.trim());
              setDecStatement("");
              setDecRationale("");
            }}
            className="space-y-2.5 rounded-xl border border-borderSubtle bg-panel p-4"
          >
            <h3 className="text-xs font-semibold uppercase tracking-wider text-slate-400">
              Registrar Nova Decisão Humana (Mini-ADR)
            </h3>
            <input
              value={decStatement}
              onChange={(e) => setDecStatement(e.target.value)}
              placeholder="Frase aprovada (ex.: Manter compatibilidade v1)"
              className="w-full rounded-lg border border-borderSubtle bg-canvas px-3 py-2 text-xs text-slate-100"
            />
            <textarea
              value={decRationale}
              onChange={(e) => setDecRationale(e.target.value)}
              rows={3}
              placeholder="Justificativa da decisão..."
              className="w-full rounded-lg border border-borderSubtle bg-canvas px-3 py-2 text-xs text-slate-100"
            />
            <button
              type="submit"
              className="rounded-lg bg-violet-500 px-3.5 py-1.5 text-xs font-semibold text-white hover:bg-violet-400"
            >
              Registrar Decisão
            </button>
          </form>
        </div>
      )}

      {/* Skills e Alertas */}
      <div className="rounded-xl border border-borderSubtle bg-panel p-5">
        <h2 className="mb-3 flex items-center gap-2 text-sm font-semibold uppercase tracking-wider text-slate-400">
          <ShieldCheck className="h-4 w-4 text-cyan-400" /> Catálogo de Skills do Projeto
        </h2>
        <div className="grid grid-cols-1 gap-2 md:grid-cols-2">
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
