import { useState } from "react";
import { ShieldCheck, RefreshCw, Plus, ArrowRight, FolderPlus, ListPlus } from "lucide-react";
import type { Project, ProjectSkillRecord, Stage, StageGraphResponse } from "../types";

interface Props {
  project: Project | null;
  stage: Stage | null;
  graph: StageGraphResponse | null;
  skills: ProjectSkillRecord[];
  onCreateProject: (name: string, northStar: string) => Promise<void>;
  onCreateStage: (title: string, objective: string, scope: string[], doneCriteria: string[]) => Promise<void>;
  onCreateItem: (body: {
    item_type: "hard_fact" | "narrative_summary" | "constraint" | "acceptance_criterion";
    title: string;
    payload: Record<string, unknown>;
    scope: string[];
    mandatory: boolean;
  }) => Promise<{ error?: string; createdId?: string }>;
  onJumpToNode: (nodeId: string) => void;
  onCreateDecision: (statement: string, rationale: string) => Promise<void>;
  onToggleSkill: (skillId: string, enabled: boolean) => Promise<void>;
  onVerifySources: () => Promise<void>;
  verifyMessage: string | null;
}

export function ProjectOverview({
  project,
  stage,
  graph,
  skills,
  onCreateProject,
  onCreateStage,
  onCreateItem,
  onJumpToNode,
  onCreateDecision,
  onToggleSkill,
  onVerifySources,
  verifyMessage,
}: Props) {
  const [showNewProject, setShowNewProject] = useState(false);
  const [showNewStage, setShowNewStage] = useState(false);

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
  const [lastCreatedId, setLastCreatedId] = useState<string | null>(null);

  const [decStatement, setDecStatement] = useState("");
  const [decRationale, setDecRationale] = useState("");

  const handleAddItem = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!itemTitle.trim() || !itemBody.trim()) return;
    setLastCreatedId(null);

    let payload: Record<string, unknown>;
    if (itemType === "hard_fact") {
      // Aceita texto comum (sem exigir JSON na mão); se o usuário colar JSON válido, preserva estruturado
      const raw = itemBody.trim();
      if (raw.startsWith("{") && raw.endsWith("}")) {
        try {
          payload = JSON.parse(raw);
        } catch {
          payload = { regra: raw };
        }
      } else {
        payload = { regra: raw };
      }
    } else {
      payload = { text: itemBody.trim() };
    }

    const res = await onCreateItem({
      item_type: itemType,
      title: itemTitle.trim(),
      payload,
      scope: stage?.scope ?? [],
      mandatory: itemMandatory,
    });
    if (res.error) {
      setItemFeedback(res.error);
      return;
    }
    setLastCreatedId(res.createdId ?? null);
    setItemFeedback("Salvo como Rascunho! Clique ao lado para aprovar no Mapa Visual.");
    setItemTitle("");
    setItemBody("");
    setItemMandatory(false);
  };

  return (
    <div className="mx-auto max-w-5xl space-y-5 p-6">
      {/* Faixa guia */}
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-cyan-500/30 bg-cyan-500/5 px-4 py-3 text-xs text-slate-200">
        <span>
          <strong className="text-cyan-300">Passo 1 — Meu Projeto:</strong> escreva aqui o que a IA
          precisa saber nesta etapa (regras, limites e decisões), em linguagem normal.
        </span>
        <div className="flex items-center gap-2">
          <button
            onClick={() => {
              setShowNewProject((v) => !v);
              setShowNewStage(false);
            }}
            className="flex items-center gap-1 rounded-lg border border-borderSubtle bg-panel px-2.5 py-1.5 text-xs text-slate-200 hover:border-cyan-500"
          >
            <FolderPlus className="h-3.5 w-3.5 text-cyan-400" /> Novo Projeto
          </button>
          <button
            onClick={() => {
              setShowNewStage((v) => !v);
              setShowNewProject(false);
            }}
            className="flex items-center gap-1 rounded-lg border border-borderSubtle bg-panel px-2.5 py-1.5 text-xs text-slate-200 hover:border-cyan-500"
          >
            <ListPlus className="h-3.5 w-3.5 text-cyan-400" /> Nova Etapa
          </button>
        </div>
      </div>

      {/* Formulários expansíveis (só aparecem quando o usuário clica) */}
      {showNewProject && (
        <form
          onSubmit={async (e) => {
            e.preventDefault();
            if (!newPrjName.trim() || !newPrjStar.trim()) return;
            await onCreateProject(newPrjName.trim(), newPrjStar.trim());
            setNewPrjName("");
            setNewPrjStar("");
            setShowNewProject(false);
          }}
          className="space-y-2.5 rounded-xl border border-cyan-500/40 bg-panel p-4"
        >
          <h3 className="flex items-center gap-1.5 text-xs font-semibold text-cyan-300">
            <Plus className="h-3.5 w-3.5" /> Criar Novo Projeto
          </h3>
          <div className="grid grid-cols-1 gap-2.5 md:grid-cols-2">
            <input
              value={newPrjName}
              onChange={(e) => setNewPrjName(e.target.value)}
              placeholder="Nome do projeto (ex.: Meu Site de Vendas)"
              className="rounded-lg border border-borderSubtle bg-canvas px-3 py-2 text-xs text-slate-100"
            />
            <input
              value={newPrjStar}
              onChange={(e) => setNewPrjStar(e.target.value)}
              placeholder="Objetivo principal do projeto (Estrela Norte)"
              className="rounded-lg border border-borderSubtle bg-canvas px-3 py-2 text-xs text-slate-100"
            />
          </div>
          <button
            type="submit"
            className="rounded-lg bg-cyan-500 px-4 py-1.5 text-xs font-semibold text-slate-950 hover:bg-cyan-400"
          >
            Salvar Projeto
          </button>
        </form>
      )}

      {showNewStage && (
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
            setShowNewStage(false);
          }}
          className="space-y-2.5 rounded-xl border border-cyan-500/40 bg-panel p-4"
        >
          <h3 className="flex items-center gap-1.5 text-xs font-semibold text-cyan-300">
            <Plus className="h-3.5 w-3.5" /> Criar Nova Etapa em {project?.name}
          </h3>
          <div className="grid grid-cols-1 gap-2.5 md:grid-cols-3">
            <input
              value={newStgTitle}
              onChange={(e) => setNewStgTitle(e.target.value)}
              placeholder="Nome da etapa (ex.: Criar página de login)"
              className="rounded-lg border border-borderSubtle bg-canvas px-3 py-2 text-xs text-slate-100"
            />
            <input
              value={newStgObj}
              onChange={(e) => setNewStgObj(e.target.value)}
              placeholder="O que você quer resolver agora?"
              className="rounded-lg border border-borderSubtle bg-canvas px-3 py-2 text-xs text-slate-100"
            />
            <input
              value={newStgScope}
              onChange={(e) => setNewStgScope(e.target.value)}
              placeholder="Assuntos/palavras-chave (ex.: login, senha)"
              className="rounded-lg border border-borderSubtle bg-canvas px-3 py-2 text-xs text-slate-100"
            />
          </div>
          <button
            type="submit"
            className="rounded-lg bg-cyan-500 px-4 py-1.5 text-xs font-semibold text-slate-950 hover:bg-cyan-400"
          >
            Salvar Etapa
          </button>
        </form>
      )}

      {/* Resumo do Projeto */}
      {project && (
        <div className="rounded-xl border border-borderSubtle bg-panel p-5">
          <div className="flex flex-wrap items-start justify-between gap-4">
            <div>
              <span className="text-[11px] font-semibold uppercase tracking-wider text-cyan-400">
                Objetivo do Projeto (Estrela Norte)
              </span>
              <h1 className="mt-1 text-xl font-bold text-slate-100">{project.name}</h1>
              <p className="mt-1.5 max-w-3xl text-sm text-slate-300">{project.north_star}</p>
              {stage && (
                <p className="mt-2 text-xs text-slate-400">
                  <strong className="text-slate-200">Etapa atual:</strong> {stage.title} —{" "}
                  {stage.objective}
                </p>
              )}
            </div>
            <button
              onClick={onVerifySources}
              className="flex items-center gap-1.5 rounded-lg border border-borderSubtle bg-canvas px-3 py-2 text-xs text-slate-200 hover:border-cyan-500"
            >
              <RefreshCw className="h-3.5 w-3.5" /> Conferir arquivos vinculados
            </button>
          </div>
          {verifyMessage && (
            <p className="mt-3 rounded-md bg-canvas px-3 py-2 text-xs text-cyan-300">
              {verifyMessage}
            </p>
          )}
        </div>
      )}

      {/* Cadastro principal — simples e sem exigir JSON */}
      {project && stage && (
        <div className="grid grid-cols-1 gap-5 md:grid-cols-2">
          <form
            onSubmit={handleAddItem}
            className="space-y-3 rounded-xl border border-borderSubtle bg-panel p-5"
          >
            <div>
              <h3 className="text-sm font-semibold text-slate-100">
                Adicionar informação para a IA
              </h3>
              <p className="mt-0.5 text-xs text-slate-400">
                Escreva em português normal. O item entra como Rascunho para você aprovar antes de enviar.
              </p>
            </div>

            <div className="grid grid-cols-2 gap-2">
              <select
                value={itemType}
                onChange={(e) => setItemType(e.target.value as typeof itemType)}
                className="rounded-lg border border-borderSubtle bg-canvas px-3 py-2 text-xs text-slate-100"
              >
                <option value="hard_fact">Regra exata / Dado fixo</option>
                <option value="constraint">O que a IA NÃO pode fazer</option>
                <option value="narrative_summary">História / Contexto</option>
                <option value="acceptance_criterion">Como saber se ficou pronto</option>
              </select>
              <label className="flex items-center gap-2 rounded-lg border border-borderSubtle bg-canvas px-3 py-2 text-xs text-slate-300">
                <input
                  type="checkbox"
                  checked={itemMandatory}
                  onChange={(e) => setItemMandatory(e.target.checked)}
                />
                Sempre obrigatório
              </label>
            </div>

            <input
              value={itemTitle}
              onChange={(e) => setItemTitle(e.target.value)}
              placeholder="Título curto (ex.: Tempo de expiração da senha)"
              className="w-full rounded-lg border border-borderSubtle bg-canvas px-3 py-2 text-xs text-slate-100"
            />
            <textarea
              value={itemBody}
              onChange={(e) => setItemBody(e.target.value)}
              rows={3}
              placeholder="Escreva a informação em texto normal (ou cole um JSON se preferir)..."
              className="w-full rounded-lg border border-borderSubtle bg-canvas px-3 py-2 text-xs text-slate-100"
            />
            <button
              type="submit"
              className="rounded-lg bg-cyan-500 px-4 py-2 text-xs font-semibold text-slate-950 hover:bg-cyan-400"
            >
              Salvar Rascunho
            </button>

            {itemFeedback && (
              <div
                className={`mt-2 flex flex-wrap items-center justify-between gap-2 rounded-lg border p-2.5 text-xs ${
                  lastCreatedId
                    ? "border-emerald-500/40 bg-emerald-500/10 text-emerald-200"
                    : "border-amber-500/40 bg-amber-500/10 text-amber-200"
                }`}
              >
                <span>{itemFeedback}</span>
                {lastCreatedId && (
                  <button
                    type="button"
                    onClick={() => onJumpToNode(lastCreatedId)}
                    className="flex items-center gap-1 rounded-md bg-emerald-400 px-2.5 py-1 font-semibold text-slate-950 hover:bg-emerald-300"
                  >
                    Abrir no Mapa e Aprovar <ArrowRight className="h-3.5 w-3.5" />
                  </button>
                )}
              </div>
            )}
          </form>

          <form
            onSubmit={async (e) => {
              e.preventDefault();
              if (!decStatement.trim() || !decRationale.trim()) return;
              await onCreateDecision(decStatement.trim(), decRationale.trim());
              setDecStatement("");
              setDecRationale("");
            }}
            className="space-y-3 rounded-xl border border-borderSubtle bg-panel p-5"
          >
            <div>
              <h3 className="text-sm font-semibold text-slate-100">
                Registrar uma decisão já tomada
              </h3>
              <p className="mt-0.5 text-xs text-slate-400">
                Guarde combinados importantes para a IA nunca desfazer o que você já decidiu.
              </p>
            </div>
            <input
              value={decStatement}
              onChange={(e) => setDecStatement(e.target.value)}
              placeholder="O que foi decidido? (ex.: Manter o visual escuro)"
              className="w-full rounded-lg border border-borderSubtle bg-canvas px-3 py-2 text-xs text-slate-100"
            />
            <textarea
              value={decRationale}
              onChange={(e) => setDecRationale(e.target.value)}
              rows={3}
              placeholder="Por que tomamos essa decisão?"
              className="w-full rounded-lg border border-borderSubtle bg-canvas px-3 py-2 text-xs text-slate-100"
            />
            <button
              type="submit"
              className="rounded-lg bg-violet-500 px-4 py-2 text-xs font-semibold text-white hover:bg-violet-400"
            >
              Guardar Decisão
            </button>
          </form>
        </div>
      )}

      {/* Skills */}
      <div className="rounded-xl border border-borderSubtle bg-panel p-5">
        <h2 className="mb-1 flex items-center gap-2 text-sm font-semibold text-slate-100">
          <ShieldCheck className="h-4 w-4 text-cyan-400" /> Manuais prontos para a IA (Skills)
        </h2>
        <p className="mb-3 text-xs text-slate-400">
          Ative apenas os manuais úteis para este projeto. O Cockpit só envia quando fizer sentido para a etapa.
        </p>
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
                {skl.enabled ? "Ativado" : "Desligado"}
              </button>
            </div>
          ))}
        </div>
      </div>

      {graph && graph.warnings.length > 0 && (
        <div className="rounded-xl border border-amber-500/40 bg-amber-500/10 p-4 text-xs text-amber-200">
          <p className="mb-1 font-semibold">Pontos que pedem sua atenção</p>
          {graph.warnings.map((w, i) => (
            <p key={i}>• {w}</p>
          ))}
        </div>
      )}
    </div>
  );
}
