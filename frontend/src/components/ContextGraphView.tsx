import { useEffect, useMemo, useRef, useState } from "react";
import cytoscape, { type Core } from "cytoscape";
import {
  Maximize2,
  RotateCcw,
  Search,
  ZoomIn,
  ZoomOut,
  CheckCircle2,
  AlertTriangle,
  ArrowRight,
} from "lucide-react";
import type { GraphNode, StageGraphResponse } from "../types";
import { humanLifecycle, humanReason, humanStatus, humanVerification } from "../utils/labels";

interface Props {
  graph: StageGraphResponse | null;
  route: "focus" | "coverage";
  budgetLimit: number;
  initialSelectedNodeId?: string | null;
  onRouteChange: (route: "focus" | "coverage") => void;
  onBudgetChange: (limit: number) => void;
  onUpdateItemState: (itemId: string, state: string) => Promise<void>;
  onGoToDecisionRoom?: () => void;
}

const NODE_META: Record<
  GraphNode["nodeType"],
  { label: string; color: string; shape: string; dot: string }
> = {
  stage: { label: "Etapa Ativa", color: "#facc15", shape: "star", dot: "bg-yellow-400" },
  hard_fact: { label: "Fato Rígido", color: "#22d3ee", shape: "round-rectangle", dot: "bg-cyan-400" },
  decision: { label: "Decisão", color: "#a78bfa", shape: "diamond", dot: "bg-violet-400" },
  constraint: { label: "Restrição", color: "#fb7185", shape: "octagon", dot: "bg-rose-400" },
  acceptance_criterion: { label: "Critério", color: "#38bdf8", shape: "round-octagon", dot: "bg-sky-400" },
  narrative_summary: { label: "Resumo", color: "#f472b6", shape: "ellipse", dot: "bg-pink-400" },
  skill: { label: "Skill", color: "#3b82f6", shape: "hexagon", dot: "bg-blue-500" },
  evidence: { label: "Evidência", color: "#34d399", shape: "triangle", dot: "bg-emerald-400" },
};

type LayoutMode = "cose" | "circle" | "concentric" | "grid";

export function ContextGraphView({
  graph,
  route,
  budgetLimit,
  initialSelectedNodeId = null,
  onRouteChange,
  onBudgetChange,
  onUpdateItemState,
  onGoToDecisionRoom,
}: Props) {
  const containerRef = useRef<HTMLDivElement | null>(null);
  const cyRef = useRef<Core | null>(null);

  const [search, setSearch] = useState("");
  const [layoutMode, setLayoutMode] = useState<LayoutMode>("cose");
  const [enabledTypes, setEnabledTypes] = useState<Record<string, boolean>>(() =>
    Object.fromEntries(Object.keys(NODE_META).map((k) => [k, true]))
  );
  const [selectedNodeId, setSelectedNodeId] = useState<string | null>(initialSelectedNodeId);

  useEffect(() => {
    if (initialSelectedNodeId) {
      setSelectedNodeId(initialSelectedNodeId);
    }
  }, [initialSelectedNodeId]);

  const pendingNodes = useMemo(
    () =>
      (graph?.nodes ?? []).filter(
        (n) =>
          n.lifecycleState === "captured" ||
          n.lifecycleState === "in_review" ||
          n.lifecycleState === "review_required"
      ),
    [graph]
  );

  const selectedNode = useMemo<GraphNode | null>(() => {
    if (!graph || !selectedNodeId) return null;
    return graph.nodes.find((n) => n.id === selectedNodeId) ?? null;
  }, [graph, selectedNodeId]);

  const filteredData = useMemo(() => {
    if (!graph) return { nodes: [], edges: [] };
    const q = search.trim().toLowerCase();
    const nodes = graph.nodes.filter((n) => {
      if (!enabledTypes[n.nodeType]) return false;
      if (q && !n.label.toLowerCase().includes(q) && !n.id.toLowerCase().includes(q)) return false;
      return true;
    });
    const visibleIds = new Set(nodes.map((n) => n.id));
    const edges = graph.edges.filter((e) => visibleIds.has(e.source) && visibleIds.has(e.target));
    return { nodes, edges };
  }, [graph, search, enabledTypes]);

  useEffect(() => {
    if (!containerRef.current) return;
    if (cyRef.current) {
      cyRef.current.destroy();
      cyRef.current = null;
    }

    const elements = [
      ...filteredData.nodes.map((n) => ({
        data: {
          id: n.id,
          label: n.label,
          nodeType: n.nodeType,
          color: NODE_META[n.nodeType]?.color ?? "#94a3b8",
          shape: NODE_META[n.nodeType]?.shape ?? "ellipse",
          selectedFlag: n.selected ? "yes" : "no",
          reviewFlag: n.lifecycleState === "review_required" ? "yes" : "no",
          raw: n,
        },
      })),
      ...filteredData.edges.map((e) => ({
        data: {
          id: e.id,
          source: e.source,
          target: e.target,
          relationType: e.relationType,
          lineStyle: e.dashed ? "dashed" : "solid",
          edgeColor:
            e.relationType === "contradicts"
              ? "#fb7185"
              : e.relationType === "depends_on"
              ? "#22d3ee"
              : e.relationType === "supports" || e.relationType === "verifies"
              ? "#34d399"
              : "#64748b",
        },
      })),
    ];

    const cy = cytoscape({
      container: containerRef.current,
      elements,
      style: [
        {
          selector: "node",
          style: {
            "background-color": "data(color)",
            shape: "data(shape)" as cytoscape.Css.NodeShape,
            label: "data(label)",
            color: "#e2e8f0",
            "font-size": "10px",
            "text-valign": "bottom",
            "text-margin-y": 6,
            "text-max-width": "120px",
            "text-wrap": "ellipsis",
            width: 30,
            height: 30,
            "border-width": 2,
            "border-color": "#0b0d14",
            opacity: 0.95,
          },
        },
        {
          selector: 'node[nodeType = "stage"]',
          style: {
            width: 42,
            height: 42,
            "font-weight": "bold",
            "font-size": "11px",
          },
        },
        {
          selector: 'node[selectedFlag = "no"]',
          style: {
            opacity: 0.35,
          },
        },
        {
          selector: 'node[reviewFlag = "yes"]',
          style: {
            "border-width": 3,
            "border-style": "dashed",
            "border-color": "#f59e0b",
          },
        },
        {
          selector: "node:selected",
          style: {
            "border-width": 3,
            "border-color": "#ffffff",
            opacity: 1,
          },
        },
        {
          selector: "edge",
          style: {
            width: 1.6,
            "line-color": "data(edgeColor)",
            "target-arrow-color": "data(edgeColor)",
            "target-arrow-shape": "triangle",
            "curve-style": "bezier",
            "line-style": "data(lineStyle)" as cytoscape.Css.LineStyle,
            opacity: 0.72,
          },
        },
      ],
      layout: {
        name: layoutMode,
        animate: false,
        fit: true,
        padding: 45,
      },
    });

    cy.on("tap", "node", (evt) => {
      const raw = evt.target.data("raw") as GraphNode;
      setSelectedNodeId(raw.id);
    });
    cy.on("tap", (evt) => {
      if (evt.target === cy) setSelectedNodeId(null);
    });

    cyRef.current = cy;
    return () => {
      try {
        cy.destroy();
      } catch {
        // Ignora cleanup tardio do Cytoscape ao desmontar
      }
      cyRef.current = null;
    };
  }, [filteredData, layoutMode]);

  const toggleType = (key: string) =>
    setEnabledTypes((prev) => ({ ...prev, [key]: !prev[key] }));

  const renderReadableContent = (node: GraphNode) => {
    const payload = node.details.payload as Record<string, unknown> | undefined;
    if (payload && typeof payload.text === "string") {
      return <p className="text-xs leading-relaxed text-slate-200">{payload.text}</p>;
    }
    if (payload) {
      return (
        <pre className="max-h-40 overflow-auto whitespace-pre-wrap break-words font-mono text-[11px] text-cyan-200">
          {JSON.stringify(payload, null, 2)}
        </pre>
      );
    }
    if (typeof node.details.statement === "string") {
      return (
        <div className="space-y-1 text-xs text-slate-200">
          <p className="font-medium">{node.details.statement}</p>
          {typeof node.details.rationale === "string" && (
            <p className="text-slate-400">Justificativa: {node.details.rationale}</p>
          )}
        </div>
      );
    }
    if (typeof node.details.description === "string") {
      return <p className="text-xs text-slate-200">{node.details.description}</p>;
    }
    if (typeof node.details.objective === "string") {
      return <p className="text-xs text-slate-200">{node.details.objective}</p>;
    }
    return null;
  };

  return (
    <div className="grid h-[calc(100vh-56px)] grid-cols-[235px_1fr_280px] overflow-hidden bg-canvas">
      {/* Painel Esquerdo — Filtros, Pendentes, Rota, Orçamento e Layout */}
      <aside className="flex flex-col gap-3.5 overflow-y-auto border-r border-borderSubtle bg-panel p-3.5">
        {pendingNodes.length > 0 && (
          <div className="rounded-lg border border-amber-500/40 bg-amber-500/10 p-2.5">
            <p className="mb-1.5 text-[11px] font-semibold uppercase tracking-wider text-amber-300">
              Pendentes de aprovação ({pendingNodes.length})
            </p>
            <div className="space-y-1">
              {pendingNodes.map((n) => (
                <button
                  key={n.id}
                  onClick={() => setSelectedNodeId(n.id)}
                  className={`block w-full truncate rounded px-2 py-1 text-left text-[11px] transition ${
                    selectedNodeId === n.id
                      ? "bg-amber-400 text-slate-950 font-semibold"
                      : "bg-canvas/70 text-amber-100 hover:bg-canvas"
                  }`}
                >
                  {n.label} ({n.lifecycleState})
                </button>
              ))}
            </div>
          </div>
        )}
        <div>
          <label className="mb-1.5 flex items-center gap-1.5 text-xs font-semibold uppercase tracking-wider text-slate-400">
            <Search className="h-3.5 w-3.5" /> Busca
          </label>
          <input
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            placeholder="Filtrar nós por nome ou ID..."
            className="w-full rounded-lg border border-borderSubtle bg-canvas px-3 py-2 text-xs text-slate-100 placeholder-slate-500 focus:border-cyan-500 focus:outline-none"
          />
        </div>

        <div>
          <p className="mb-2 text-xs font-semibold uppercase tracking-wider text-slate-400">
            Tipos de Entidade
          </p>
          <div className="grid grid-cols-2 gap-1.5">
            {Object.entries(NODE_META).map(([key, meta]) => {
              const active = enabledTypes[key];
              return (
                <button
                  key={key}
                  onClick={() => toggleType(key)}
                  className={`flex items-center gap-2 rounded-md border px-2 py-1.5 text-left text-[11px] transition ${
                    active
                      ? "border-cyan-500/40 bg-canvas text-slate-100"
                      : "border-borderSubtle bg-panel text-slate-500 opacity-60"
                  }`}
                >
                  <span className={`h-2.5 w-2.5 shrink-0 rounded-full ${meta.dot}`} />
                  <span className="truncate">{meta.label}</span>
                </button>
              );
            })}
          </div>
        </div>

        <div className="rounded-lg border border-borderSubtle bg-canvas p-3">
          <p className="mb-2 text-xs font-semibold uppercase tracking-wider text-slate-400">
            Caminho e Tamanho do Pacote
          </p>
          <div className="mb-2.5 grid grid-cols-2 gap-1.5">
            {(["focus", "coverage"] as const).map((r) => (
              <button
                key={r}
                onClick={() => onRouteChange(r)}
                className={`rounded-md py-1.5 text-xs font-medium transition ${
                  route === r
                    ? "bg-cyan-500 text-slate-950"
                    : "bg-panel text-slate-300 hover:bg-panelHover"
                }`}
              >
                {r === "focus" ? "Foco" : "Cobertura"}
              </button>
            ))}
          </div>
          <div className="mb-2 grid grid-cols-3 gap-1">
            {[
              ["Enxuto", 700],
              ["Médio", 1200],
              ["Completo", 2200],
            ].map(([label, val]) => (
              <button
                key={label}
                onClick={() => onBudgetChange(val as number)}
                className={`rounded py-1 text-[10px] font-medium ${
                  budgetLimit === val
                    ? "bg-cyan-500/25 text-cyan-300"
                    : "bg-panel text-slate-400 hover:text-slate-200"
                }`}
              >
                {label}
              </button>
            ))}
          </div>
          <div className="flex items-center justify-between text-[11px] text-slate-300">
            <span>Limite</span>
            <span className="font-mono text-cyan-400">{budgetLimit} tok</span>
          </div>
          <input
            type="range"
            min={300}
            max={3000}
            step={50}
            value={budgetLimit}
            onChange={(e) => onBudgetChange(Number(e.target.value))}
            className="mt-1 w-full accent-cyan-400"
          />
          {graph && (
            <div className="mt-2 flex items-center justify-between text-[11px] text-slate-400">
              <span>Usado: {graph.estimatedTokens} tok</span>
              <span
                className={
                  graph.status === "ok"
                    ? "text-emerald-400"
                    : graph.status === "needs_review"
                    ? "text-amber-400"
                    : "text-rose-400"
                }
              >
                {humanStatus(graph.status)}
              </span>
            </div>
          )}
        </div>

        <div className="rounded-lg border border-borderSubtle bg-canvas/70 p-2.5 text-[11px] leading-relaxed text-slate-400">
          <span className="text-slate-200">Brilhante</span> = vai para a IA
          <br />
          <span className="text-slate-500">Apagado</span> = ficou de fora
          <br />
          <span className="text-amber-300">Borda amarela</span> = precisa revisar
        </div>

        {onGoToDecisionRoom && (
          <button
            onClick={onGoToDecisionRoom}
            className="flex items-center justify-center gap-1.5 rounded-lg bg-cyan-500 py-2 text-xs font-semibold text-slate-950 hover:bg-cyan-400"
          >
            Próximo: Escolher Caminho <ArrowRight className="h-3.5 w-3.5" />
          </button>
        )}

        <div>
          <p className="mb-2 text-xs font-semibold uppercase tracking-wider text-slate-400">
            Layout do Grafo
          </p>
          <div className="grid grid-cols-2 gap-1.5">
            {(
              [
                ["cose", "Force"],
                ["circle", "Circle"],
                ["concentric", "Radial"],
                ["grid", "Grid"],
              ] as const
            ).map(([mode, label]) => (
              <button
                key={mode}
                onClick={() => setLayoutMode(mode)}
                className={`rounded-md py-1.5 text-xs font-medium transition ${
                  layoutMode === mode
                    ? "bg-cyan-500 text-slate-950"
                    : "border border-borderSubtle bg-canvas text-slate-300 hover:bg-panelHover"
                }`}
              >
                {label}
              </button>
            ))}
          </div>
        </div>
      </aside>

      {/* Canvas Central — Cytoscape.js */}
      <main className="relative h-full w-full overflow-hidden">
        <div ref={containerRef} className="h-full w-full" />

        {/* Controles flutuantes */}
        <div className="absolute bottom-4 right-4 flex flex-col gap-1.5 rounded-lg border border-borderSubtle bg-panel/90 p-1.5 backdrop-blur">
          <button
            title="Zoom in"
            onClick={() => cyRef.current?.zoom(cyRef.current.zoom() * 1.2)}
            className="rounded p-1.5 text-slate-300 hover:bg-panelHover"
          >
            <ZoomIn className="h-4 w-4" />
          </button>
          <button
            title="Zoom out"
            onClick={() => cyRef.current?.zoom(cyRef.current.zoom() * 0.8)}
            className="rounded p-1.5 text-slate-300 hover:bg-panelHover"
          >
            <ZoomOut className="h-4 w-4" />
          </button>
          <button
            title="Centralizar"
            onClick={() => cyRef.current?.fit(undefined, 40)}
            className="rounded p-1.5 text-slate-300 hover:bg-panelHover"
          >
            <Maximize2 className="h-4 w-4" />
          </button>
          <button
            title="Recalcular layout"
            onClick={() =>
              cyRef.current?.layout({ name: layoutMode, animate: true, padding: 40 }).run()
            }
            className="rounded p-1.5 text-slate-300 hover:bg-panelHover"
          >
            <RotateCcw className="h-4 w-4" />
          </button>
        </div>
      </main>

      {/* Painel Direito — Nível 3 (Detalhes e Evidências) + Legenda */}
      <aside className="flex flex-col justify-between overflow-y-auto border-l border-borderSubtle bg-panel p-4">
        <div>
          <p className="mb-3 text-xs font-semibold uppercase tracking-wider text-slate-400">
            Detalhes (Nível 3)
          </p>
          {!selectedNode ? (
            <div className="rounded-lg border border-dashed border-borderSubtle bg-canvas/60 p-6 text-center text-xs text-slate-400">
              Clique em qualquer nó do mapa para inspecionar origem, estado de validação, motivo de
              seleção e conteúdo integral.
            </div>
          ) : (
            <div className="space-y-3 text-xs">
              <div className="rounded-lg border border-borderSubtle bg-canvas p-3">
                <div className="mb-1 flex items-center justify-between gap-2">
                  <span className="rounded bg-slate-800 px-2 py-0.5 font-mono text-[10px] text-cyan-300">
                    {selectedNode.nodeType}
                  </span>
                  <span className="font-mono text-[10px] text-slate-400">
                    {selectedNode.estimatedTokens} tok
                  </span>
                </div>
                <h3 className="text-sm font-semibold text-slate-100">{selectedNode.label}</h3>
                <p className="mt-1 font-mono text-[10px] text-slate-500">{selectedNode.id}</p>
              </div>

              <div className="grid grid-cols-2 gap-2">
                <div className="rounded-md border border-borderSubtle bg-canvas p-2">
                  <span className="block text-[10px] text-slate-500">Situação</span>
                  <span className="font-medium text-slate-200">
                    {humanLifecycle(selectedNode.lifecycleState)}
                  </span>
                  <span className="block font-mono text-[9px] text-slate-500">
                    {selectedNode.lifecycleState}
                  </span>
                </div>
                <div className="rounded-md border border-borderSubtle bg-canvas p-2">
                  <span className="block text-[10px] text-slate-500">Conferência</span>
                  <span className="font-medium text-slate-200">
                    {humanVerification(selectedNode.verificationState)}
                  </span>
                </div>
              </div>

              <div className="rounded-md border border-borderSubtle bg-canvas p-2.5">
                <span className="block text-[10px] text-slate-500">
                  Por que entrou ou saiu: {humanReason(selectedNode.reasonCode)}
                </span>
                <p className="mt-1 text-slate-200">{selectedNode.reasonText}</p>
                {selectedNode.includedLevel && (
                  <span className="mt-1.5 inline-block rounded bg-cyan-500/20 px-2 py-0.5 font-mono text-[10px] text-cyan-300">
                    Detalhe: {selectedNode.includedLevel}
                  </span>
                )}
              </div>

              {selectedNode.nodeType !== "stage" &&
                selectedNode.nodeType !== "evidence" &&
                selectedNode.nodeType !== "skill" &&
                selectedNode.nodeType !== "decision" && (
                  <div className="flex gap-2">
                    <button
                      disabled={selectedNode.lifecycleState === "approved"}
                      onClick={() => onUpdateItemState(selectedNode.id, "approved")}
                      className="flex flex-1 items-center justify-center gap-1 rounded-md bg-emerald-500/20 py-1.5 text-emerald-300 hover:bg-emerald-500/30 disabled:opacity-50"
                    >
                      <CheckCircle2 className="h-3.5 w-3.5" />
                      {selectedNode.lifecycleState === "approved" ? "Aprovado" : "Aprovar"}
                    </button>
                    <button
                      disabled={selectedNode.lifecycleState === "review_required"}
                      onClick={() => onUpdateItemState(selectedNode.id, "review_required")}
                      className="flex flex-1 items-center justify-center gap-1 rounded-md bg-amber-500/20 py-1.5 text-amber-300 hover:bg-amber-500/30 disabled:opacity-50"
                    >
                      <AlertTriangle className="h-3.5 w-3.5" /> Revisar
                    </button>
                  </div>
                )}

              <div className="rounded-md border border-borderSubtle bg-canvas p-2.5">
                <span className="mb-1 block text-[10px] font-semibold uppercase tracking-wider text-slate-400">
                  Conteúdo
                </span>
                {renderReadableContent(selectedNode)}
              </div>

              <details className="rounded-md border border-borderSubtle bg-canvas p-2.5">
                <summary className="cursor-pointer text-[10px] text-slate-400 hover:text-slate-200">
                  Dados brutos (JSON)
                </summary>
                <pre className="mt-2 max-h-48 overflow-auto whitespace-pre-wrap break-words font-mono text-[10px] text-slate-300">
                  {JSON.stringify(selectedNode.details, null, 2)}
                </pre>
              </details>
            </div>
          )}
        </div>
      </aside>
    </div>
  );
}
