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
} from "lucide-react";
import type { GraphNode, StageGraphResponse } from "../types";

interface Props {
  graph: StageGraphResponse | null;
  route: "focus" | "coverage";
  budgetLimit: number;
  onRouteChange: (route: "focus" | "coverage") => void;
  onBudgetChange: (limit: number) => void;
  onUpdateItemState: (itemId: string, state: string) => Promise<void>;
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
  onRouteChange,
  onBudgetChange,
  onUpdateItemState,
}: Props) {
  const containerRef = useRef<HTMLDivElement | null>(null);
  const cyRef = useRef<Core | null>(null);

  const [search, setSearch] = useState("");
  const [layoutMode, setLayoutMode] = useState<LayoutMode>("cose");
  const [enabledTypes, setEnabledTypes] = useState<Record<string, boolean>>(() =>
    Object.fromEntries(Object.keys(NODE_META).map((k) => [k, true]))
  );
  const [selectedNode, setSelectedNode] = useState<GraphNode | null>(null);

  useEffect(() => {
    if (!graph || !selectedNode) return;
    const updated = graph.nodes.find((n) => n.id === selectedNode.id) ?? null;
    setSelectedNode(updated);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [graph]);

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
        animate: true,
        padding: 40,
      },
    });

    cy.on("tap", "node", (evt) => {
      const raw = evt.target.data("raw") as GraphNode;
      setSelectedNode(raw);
    });
    cy.on("tap", (evt) => {
      if (evt.target === cy) setSelectedNode(null);
    });

    cyRef.current = cy;
    return () => {
      cy.destroy();
      cyRef.current = null;
    };
  }, [filteredData, layoutMode]);

  const toggleType = (key: string) =>
    setEnabledTypes((prev) => ({ ...prev, [key]: !prev[key] }));

  return (
    <div className="grid h-[calc(100vh-56px)] grid-cols-[270px_1fr_310px] overflow-hidden bg-canvas">
      {/* Painel Esquerdo — Filtros, Rota, Orçamento e Layout */}
      <aside className="flex flex-col gap-4 overflow-y-auto border-r border-borderSubtle bg-panel p-4">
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
            Rota e Orçamento (Ao Vivo)
          </p>
          <div className="mb-3 grid grid-cols-2 gap-1.5">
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
                {r === "focus" ? "Rota de Foco" : "Cobertura"}
              </button>
            ))}
          </div>
          <div className="flex items-center justify-between text-xs text-slate-300">
            <span>Teto (B_limit)</span>
            <span className="font-mono text-cyan-400">{budgetLimit} tok</span>
          </div>
          <input
            type="range"
            min={300}
            max={3000}
            step={50}
            value={budgetLimit}
            onChange={(e) => onBudgetChange(Number(e.target.value))}
            className="mt-1.5 w-full accent-cyan-400"
          />
          {graph && (
            <div className="mt-2 flex items-center justify-between text-[11px] text-slate-400">
              <span>Estimado: {graph.estimatedTokens} tok</span>
              <span
                className={
                  graph.status === "ok"
                    ? "text-emerald-400"
                    : graph.status === "needs_review"
                    ? "text-amber-400"
                    : "text-rose-400"
                }
              >
                {graph.status}
              </span>
            </div>
          )}
        </div>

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
                  <span className="block text-[10px] text-slate-500">Ciclo de vida</span>
                  <span className="font-medium text-slate-200">{selectedNode.lifecycleState}</span>
                </div>
                <div className="rounded-md border border-borderSubtle bg-canvas p-2">
                  <span className="block text-[10px] text-slate-500">Verificação</span>
                  <span className="font-medium text-slate-200">{selectedNode.verificationState}</span>
                </div>
              </div>

              <div className="rounded-md border border-borderSubtle bg-canvas p-2.5">
                <span className="block text-[10px] text-slate-500">
                  Decisão do compilador ({selectedNode.reasonCode})
                </span>
                <p className="mt-1 text-slate-200">{selectedNode.reasonText}</p>
                {selectedNode.includedLevel && (
                  <span className="mt-1.5 inline-block rounded bg-cyan-500/20 px-2 py-0.5 font-mono text-[10px] text-cyan-300">
                    Nível: {selectedNode.includedLevel}
                  </span>
                )}
              </div>

              {selectedNode.nodeType !== "stage" &&
                selectedNode.nodeType !== "evidence" &&
                selectedNode.nodeType !== "skill" &&
                selectedNode.nodeType !== "decision" && (
                  <div className="flex gap-2">
                    <button
                      onClick={() => onUpdateItemState(selectedNode.id, "approved")}
                      className="flex flex-1 items-center justify-center gap-1 rounded-md bg-emerald-500/20 py-1.5 text-emerald-300 hover:bg-emerald-500/30"
                    >
                      <CheckCircle2 className="h-3.5 w-3.5" /> Aprovar
                    </button>
                    <button
                      onClick={() => onUpdateItemState(selectedNode.id, "review_required")}
                      className="flex flex-1 items-center justify-center gap-1 rounded-md bg-amber-500/20 py-1.5 text-amber-300 hover:bg-amber-500/30"
                    >
                      <AlertTriangle className="h-3.5 w-3.5" /> Revisar
                    </button>
                  </div>
                )}

              <div className="rounded-md border border-borderSubtle bg-canvas p-2.5">
                <span className="mb-1 block text-[10px] text-slate-500">Dados brutos</span>
                <pre className="max-h-56 overflow-auto font-mono text-[10px] text-slate-300">
                  {JSON.stringify(selectedNode.details, null, 2)}
                </pre>
              </div>
            </div>
          )}
        </div>

        <div className="mt-4 border-t border-borderSubtle pt-3">
          <p className="mb-2 text-[11px] font-semibold uppercase tracking-wider text-slate-400">
            Legenda
          </p>
          <div className="grid grid-cols-2 gap-y-1.5 text-[11px] text-slate-300">
            {Object.values(NODE_META).map((m) => (
              <div key={m.label} className="flex items-center gap-1.5">
                <span className={`h-2.5 w-2.5 rounded-full ${m.dot}`} />
                <span>{m.label}</span>
              </div>
            ))}
          </div>
        </div>
      </aside>
    </div>
  );
}
