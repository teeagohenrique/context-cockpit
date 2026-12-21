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
  Ban,
  PanelLeft,
  PanelRight,
  ArrowRight,
  HelpCircle,
  ChevronDown,
  ChevronRight,
} from "lucide-react";
import type { GraphNode, StageGraphResponse } from "../types";
import { humanLifecycle, humanReason, humanStatus, humanVerification } from "../utils/labels";
import { useTheme } from "../contexts/ThemeContext";
import { useI18n } from "../contexts/I18nContext";

type StateFilter = "all" | "approved" | "pending" | "review_required" | "revoked" | "included";

interface Props {
  graph: StageGraphResponse | null;
  route: "focus" | "coverage";
  budgetLimit: number;
  initialSelectedNodeId?: string | null;
  onRouteChange: (route: "focus" | "coverage") => void;
  onBudgetChange: (limit: number) => void;
  onUpdateItemState: (itemId: string, state: string) => Promise<void>;
  onConfirmItemEvidence?: (itemId: string) => Promise<{
    status: string;
    message: string;
    details?: { before?: string; after?: string | null; reason?: string; selector?: string };
  }>;
  onRetireItem?: (itemId: string, rationale: string) => Promise<void>;
  onRevokeDecision?: (decisionId: string, rationale: string) => Promise<void>;
  onGoToDecisionRoom?: () => void;
}

const NODE_META: Record<
  GraphNode["nodeType"],
  { label: string; color: string; shape: string }
> = {
  stage: { label: "Etapa", color: "#facc15", shape: "star" },
  hard_fact: { label: "Fato", color: "#22d3ee", shape: "round-rectangle" },
  decision: { label: "Decisão", color: "#a78bfa", shape: "diamond" },
  constraint: { label: "Restrição", color: "#fb7185", shape: "octagon" },
  acceptance_criterion: { label: "Critério", color: "#38bdf8", shape: "round-octagon" },
  narrative_summary: { label: "Resumo", color: "#f472b6", shape: "ellipse" },
  skill: { label: "Skill", color: "#3b82f6", shape: "hexagon" },
  evidence: { label: "Evidência", color: "#34d399", shape: "triangle" },
};

const STATE_BORDER: Record<string, string> = {
  captured: "#6b7280",
  in_review: "#f59e0b",
  approved: "#22c55e",
  review_required: "#f59e0b",
  superseded: "#9ca3af",
  revoked: "#9ca3af",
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
  onConfirmItemEvidence,
  onRetireItem,
  onRevokeDecision,
  onGoToDecisionRoom,
}: Props) {
  const { theme } = useTheme();
  const { t } = useI18n();
  const containerRef = useRef<HTMLDivElement | null>(null);
  const cyRef = useRef<Core | null>(null);

  const [search, setSearch] = useState("");
  const [layoutMode, setLayoutMode] = useState<LayoutMode>("concentric");
  const [scopeMode, setScopeMode] = useState<"stage" | "all">("stage");
  const [showFilters, setShowFilters] = useState(true);
  const [showInspector, setShowInspector] = useState(true);
  const [categoryFilter, setCategoryFilter] = useState<"all" | GraphNode["nodeType"]>("all");
  const [stateFilter, setStateFilter] = useState<StateFilter>("all");
  const [selectedNodeId, setSelectedNodeId] = useState<string | null>(initialSelectedNodeId);
  const [revokingOpen, setRevokingOpen] = useState(false);
  const [revokeRationale, setRevokeRationale] = useState("");
  const [revokingBusy, setRevokingBusy] = useState(false);
  const [confirmBusy, setConfirmBusy] = useState(false);
  const [retireOpen, setRetireOpen] = useState(false);
  const [retireRationale, setRetireRationale] = useState("");
  const [retireBusy, setRetireBusy] = useState(false);
  const [revalFeedback, setRevalFeedback] = useState<{
    status: string;
    message: string;
    before?: string;
    after?: string | null;
  } | null>(null);
  const [showLegendGuide, setShowLegendGuide] = useState(false);

  useEffect(() => {
    setRevokingOpen(false);
    setRevokeRationale("");
    setRevalFeedback(null);
    setRetireOpen(false);
    setRetireRationale("");
  }, [selectedNodeId]);

  useEffect(() => {
    if (initialSelectedNodeId) {
      setSelectedNodeId(initialSelectedNodeId);
    }
  }, [initialSelectedNodeId]);

  const pendingNodes = useMemo(
    () =>
      (graph?.nodes ?? []).filter(
        (n) =>
          n.nodeType !== "evidence" &&
          n.nodeType !== "stage" &&
          (n.lifecycleState === "captured" ||
            n.lifecycleState === "in_review" ||
            n.lifecycleState === "review_required")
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
    const hasExplicitFilter =
      categoryFilter !== "all" || stateFilter !== "all" || q.length > 0;
    const nodes = graph.nodes.filter((n) => {
      if (
        scopeMode === "stage" &&
        !hasExplicitFilter &&
        n.nodeType !== "stage" &&
        !n.selected &&
        !n.details.stage_id &&
        n.id !== selectedNodeId
      ) {
        return false;
      }
      if (categoryFilter !== "all" && n.nodeType !== categoryFilter) return false;
      if (stateFilter === "approved" && n.lifecycleState !== "approved") return false;
      if (
        stateFilter === "pending" &&
        n.lifecycleState !== "captured" &&
        n.lifecycleState !== "in_review"
      ) {
        return false;
      }
      if (stateFilter === "review_required" && n.lifecycleState !== "review_required") return false;
      if (stateFilter === "revoked" && n.lifecycleState !== "revoked") return false;
      if (stateFilter === "included" && !n.selected) return false;
      if (q && !n.label.toLowerCase().includes(q) && !n.id.toLowerCase().includes(q)) return false;
      return true;
    });
    const visibleIds = new Set(nodes.map((n) => n.id));
    const edges = graph.edges.filter((e) => visibleIds.has(e.source) && visibleIds.has(e.target));
    return { nodes, edges };
  }, [graph, search, categoryFilter, stateFilter, scopeMode, selectedNodeId]);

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
          fullLabel: n.label,
          nodeType: n.nodeType,
          color: NODE_META[n.nodeType]?.color ?? "#94a3b8",
          shape: NODE_META[n.nodeType]?.shape ?? "ellipse",
          selectedFlag: n.selected ? "yes" : "no",
          reviewFlag:
            n.lifecycleState === "review_required" ||
            (n.nodeType !== "evidence" && n.lifecycleState === "captured")
              ? "yes"
              : "no",
          approvedFlag: n.lifecycleState === "approved" ? "yes" : "no",
          ringLevel: n.nodeType === "stage" ? 3 : n.selected ? 2 : 1,
          borderColor: STATE_BORDER[n.lifecycleState] ?? "#94a3b8",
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

    const isDark = theme === "dark";
    const labelColor = isDark ? "#f3f4f6" : "#111318";
    const pillBg = isDark ? "#101217" : "#ffffff";
    const borderBase = isDark ? "#0b0c10" : "#fafafb";
    const selectedBorder = isDark ? "#6366f1" : "#4f46e5";

    const layoutConfig =
      layoutMode === "concentric"
        ? {
            name: "concentric",
            animate: false,
            fit: true,
            padding: 52,
            minNodeSpacing: 64,
            avoidOverlap: true,
            concentric: (node: { data: (k: string) => number }) => node.data("ringLevel") ?? 1,
            levelWidth: () => 1,
          }
        : layoutMode === "cose"
        ? {
            name: "cose",
            animate: false,
            fit: true,
            padding: 52,
            idealEdgeLength: () => 140,
            nodeRepulsion: () => 14000,
            nodeOverlap: 40,
          }
        : {
            name: layoutMode,
            animate: false,
            fit: true,
            padding: 52,
            avoidOverlap: true,
          };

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
            color: labelColor,
            "font-size": "10px",
            "font-family": "Inter, system-ui, sans-serif",
            "text-valign": "bottom",
            "text-margin-y": 7,
            "text-max-width": "130px",
            "text-wrap": "ellipsis",
            width: 36,
            height: 36,
            "border-width": 2,
            "border-color": "data(borderColor)",
            "border-style": "data(borderStyle)" as cytoscape.Css.LineStyle,
            opacity: 0.95,
          },
        },
        {
          selector: 'node[nodeType = "stage"]',
          style: {
            width: 44,
            height: 44,
            "font-weight": "bold",
            "font-size": "11px",
            "border-width": 3,
            "border-color": selectedBorder,
          },
        },
        {
          selector: 'node[approvedFlag = "yes"]',
          style: {
            "border-width": 2.5,
            "border-color": isDark ? "#34d399" : "#059669",
          },
        },
        {
          selector: 'node[selectedFlag = "no"]',
          style: {
            opacity: 0.42,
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
          selector: "node.zoom-far",
          style: {
            "text-opacity": 0,
            "text-background-opacity": 0,
          },
        },
        {
          selector: "node:selected",
          style: {
            label: "data(fullLabel)",
            "text-wrap": "wrap",
            "text-max-width": "180px",
            "text-opacity": 1,
            "text-background-opacity": 0.96,
            "border-width": 3.5,
            "border-color": selectedBorder,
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
      layout: layoutConfig as cytoscape.LayoutOptions,
    });

    cy.on("zoom", () => {
      const isFar = cy.zoom() < 0.72;
      cy.nodes().forEach((n) => {
        if (n.data("nodeType") === "stage" || n.selected()) {
          n.removeClass("zoom-far");
        } else if (isFar) {
          n.addClass("zoom-far");
        } else {
          n.removeClass("zoom-far");
        }
      });
    });
    cy.on("tap", "node", (evt) => {
      const raw = evt.target.data("raw") as GraphNode;
      setSelectedNodeId(raw.id);
      setShowInspector(true);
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
  }, [filteredData, layoutMode, theme]);

  const handleConfirmRevoke = async () => {
    if (!selectedNode || !onRevokeDecision || !revokeRationale.trim()) return;
    setRevokingBusy(true);
    try {
      await onRevokeDecision(selectedNode.id, revokeRationale.trim());
      setRevokingOpen(false);
      setRevokeRationale("");
    } finally {
      setRevokingBusy(false);
    }
  };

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
    <div className="flex h-[calc(100vh-56px)] flex-col overflow-hidden bg-canvas">
      {/* Barra superior do Mapa Vivo: painéis recolhíveis + foco progressivo */}
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-borderSubtle bg-panel px-3.5 py-2 text-xs">
        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            onClick={() => setShowFilters((v) => !v)}
            aria-pressed={showFilters}
            aria-label={t.graph.filtersBtn}
            className="flex items-center gap-1.5 rounded-md border border-borderSubtle bg-canvas px-2.5 py-1 text-xs font-medium text-ink-secondary hover:border-borderStrong hover:text-ink-primary"
          >
            <PanelLeft className="h-3.5 w-3.5" /> {t.graph.filtersBtn}
          </button>
          <div className="inline-flex rounded-lg border border-borderSubtle bg-canvas p-0.5">
            <button
              type="button"
              onClick={() => setScopeMode("stage")}
              aria-pressed={scopeMode === "stage"}
              className={`rounded-md px-2.5 py-1 text-[11px] font-medium transition ${
                scopeMode === "stage"
                  ? "bg-brand-600 text-white"
                  : "text-ink-secondary hover:text-ink-primary"
              }`}
            >
              {t.graph.scopeStage}
            </button>
            <button
              type="button"
              onClick={() => setScopeMode("all")}
              aria-pressed={scopeMode === "all"}
              className={`rounded-md px-2.5 py-1 text-[11px] font-medium transition ${
                scopeMode === "all"
                  ? "bg-brand-600 text-white"
                  : "text-ink-secondary hover:text-ink-primary"
              }`}
            >
              {t.graph.scopeAll} ({graph?.nodes.length ?? 0})
            </button>
          </div>
        </div>

        <button
          type="button"
          onClick={() => setShowInspector((v) => !v)}
          aria-pressed={showInspector}
          className="flex items-center gap-1.5 rounded-md border border-borderSubtle bg-canvas px-2.5 py-1 text-xs font-medium text-ink-secondary hover:border-borderStrong hover:text-ink-primary"
        >
          <PanelRight className="h-3.5 w-3.5" /> {t.graph.inspectorBtn}
        </button>
      </div>

      <div className="flex min-h-0 flex-1 overflow-hidden">
        {/* Painel Esquerdo — Filtros, Pendentes, Rota, Orçamento e Layout */}
        {showFilters && (
        <aside className="flex w-60 shrink-0 flex-col gap-3.5 overflow-y-auto border-r border-borderSubtle bg-panel p-3.5">
          {pendingNodes.length > 0 && (
            <div className="rounded-lg border border-amber-500/40 bg-amber-500/10 p-2.5">
              <p className="mb-1.5 text-[11px] font-semibold uppercase tracking-wider text-amber-800 dark:text-amber-300">
                {t.graph.pendingTitle} ({pendingNodes.length})
              </p>
              <div className="space-y-1">
                {pendingNodes.map((n) => (
                  <button
                    key={n.id}
                    type="button"
                    onClick={() => {
                      setSelectedNodeId(n.id);
                      setShowInspector(true);
                    }}
                    className={`block w-full truncate rounded px-2 py-1 text-left text-[11px] transition ${
                      selectedNodeId === n.id
                        ? "bg-amber-500 font-semibold text-white"
                        : "bg-panel text-amber-900 hover:bg-panelHover dark:bg-canvas/70 dark:text-amber-200"
                    }`}
                  >
                    {n.label} ({n.lifecycleState})
                  </button>
                ))}
              </div>
            </div>
          )}
          <div>
            <p className="mb-2 text-xs font-semibold uppercase tracking-wider text-ink-muted">
              {t.graph.categoriesTitle}
            </p>
            <div className="flex flex-wrap gap-1.5">
              <button
                type="button"
                onClick={() => setCategoryFilter("all")}
                aria-pressed={categoryFilter === "all"}
                className={`rounded-md border px-2 py-1 text-[11px] font-medium transition ${
                  categoryFilter === "all"
                    ? "border-brand-500 bg-brand-600/15 text-brand-700 dark:bg-brand-500/20 dark:text-ink-primary"
                    : "border-borderSubtle bg-canvas text-ink-secondary hover:border-brand-500/40"
                }`}
              >
                {t.graph.allCategory}
              </button>
              {(
                [
                  "hard_fact",
                  "decision",
                  "constraint",
                  "acceptance_criterion",
                  "narrative_summary",
                  "skill",
                  "evidence",
                ] as const
              ).map((key) => {
                const meta = NODE_META[key];
                const active = categoryFilter === key;
                return (
                  <button
                    key={key}
                    type="button"
                    onClick={() => setCategoryFilter(active ? "all" : key)}
                    aria-pressed={active}
                    className={`flex items-center gap-1.5 rounded-md border px-2 py-1 text-[11px] font-medium transition ${
                      active
                        ? "border-brand-500 bg-brand-600/15 text-brand-700 dark:bg-brand-500/20 dark:text-ink-primary"
                        : "border-borderSubtle bg-canvas text-ink-secondary hover:border-brand-500/40"
                    }`}
                  >
                    <span
                      className="h-2 w-2 shrink-0 rounded-full"
                      style={{ backgroundColor: meta.color }}
                    />
                    <span>{t.graph.types[key]}</span>
                  </button>
                );
              })}
            </div>
          </div>

          <div>
            <p className="mb-2 text-xs font-semibold uppercase tracking-wider text-ink-muted">
              {t.graph.statesTitle}
            </p>
            <div className="flex flex-wrap gap-1.5">
              {(
                [
                  ["all", t.graph.stateAll],
                  ["approved", t.graph.stateApproved],
                  ["pending", t.graph.statePending],
                  ["review_required", t.graph.stateReviewRequired],
                  ["revoked", t.graph.stateRevoked],
                  ["included", t.graph.stateIncluded],
                ] as Array<[StateFilter, string]>
              ).map(([key, label]) => {
                const active = stateFilter === key;
                return (
                  <button
                    key={key}
                    type="button"
                    onClick={() => setStateFilter(key)}
                    aria-pressed={active}
                    className={`rounded-full border px-2.5 py-0.5 text-[11px] font-medium transition ${
                      active
                        ? "border-brand-500 bg-brand-600 text-white"
                        : "border-borderSubtle bg-canvas text-ink-secondary hover:border-brand-500/40"
                    }`}
                  >
                    {label}
                  </button>
                );
              })}
            </div>
          </div>

          <div>
            <label className="mb-1.5 flex items-center gap-1.5 text-[11px] font-semibold uppercase tracking-wider text-ink-muted">
              <Search className="h-3 w-3" /> {t.graph.searchTitle}
            </label>
            <input
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              placeholder={t.graph.searchPlaceholder}
              className="w-full rounded-lg border border-borderSubtle bg-canvas px-2.5 py-1.5 text-xs text-ink-primary placeholder-ink-muted focus:border-brand-500 focus:outline-none"
            />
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

          <div className="rounded-lg border border-borderSubtle bg-canvas/70 p-2.5 text-[11px] leading-relaxed text-ink-secondary">
            <p className="text-ink-primary">{t.graph.legendBright}</p>
            <p className="text-ink-muted">{t.graph.legendDim}</p>
            <p className="text-amber-600 dark:text-amber-300">{t.graph.legendAmber}</p>
            <button
              type="button"
              aria-expanded={showLegendGuide}
              onClick={() => setShowLegendGuide((v) => !v)}
              className="mt-2 flex w-full items-center gap-1 border-t border-borderSubtle pt-2 text-left text-[10px] font-medium text-brand-600 hover:underline dark:text-brand-400"
            >
              <HelpCircle className="h-3 w-3 shrink-0" />
              <span className="flex-1">{t.graph.legendGuideBtn}</span>
              {showLegendGuide ? (
                <ChevronDown className="h-3 w-3 shrink-0" />
              ) : (
                <ChevronRight className="h-3 w-3 shrink-0" />
              )}
            </button>
            {showLegendGuide && (
              <div className="mt-1.5 space-y-2 text-[10px] leading-relaxed text-ink-muted">
                <div>
                  <p className="font-semibold text-ink-primary">{t.graph.legendGuideSectionState}</p>
                  <ul className="mt-0.5 space-y-1">
                    <li>{t.graph.legendGuideSituation}</li>
                    <li>{t.graph.legendGuideVerification}</li>
                  </ul>
                </div>
                <div>
                  <p className="font-semibold text-ink-primary">{t.graph.legendGuideSectionVisual}</p>
                  <ul className="mt-0.5 space-y-1">
                    <li>{t.graph.legendGuideBright}</li>
                    <li>{t.graph.legendGuideDim}</li>
                    <li>{t.graph.legendGuideAmber}</li>
                  </ul>
                </div>
              </div>
            )}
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
        )}

        {/* Canvas Central — Cytoscape.js com dot-grid neutro */}
        <main className="graph-dot-grid relative h-full min-w-0 flex-1 overflow-hidden">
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
        {showInspector && (
        <aside className="flex w-72 shrink-0 flex-col justify-between overflow-y-auto border-l border-borderSubtle bg-panel p-4">
          <div>
            <p className="mb-3 text-xs font-semibold uppercase tracking-wider text-ink-muted">
              {t.graph.detailsTitle}
            </p>
            {!selectedNode ? (
              <div className="rounded-lg border border-dashed border-borderSubtle bg-canvas/60 p-6 text-center text-xs text-ink-muted">
                {t.graph.selectNodeHint}
              </div>
            ) : (
              <div className="space-y-3 text-xs">
                <div className="rounded-lg border border-borderSubtle bg-canvas p-3">
                  <div className="mb-1 flex items-center justify-between gap-2">
                    <span className="rounded bg-slate-800 px-2 py-0.5 font-mono text-[10px] text-cyan-300">
                      {selectedNode.nodeType}
                    </span>
                    <span className="font-mono text-[10px] text-slate-500">
                      {selectedNode.estimatedTokens} tok
                    </span>
                  </div>
                  <h3 className="text-sm font-semibold text-slate-100">{selectedNode.label}</h3>
                  <p className="mt-1 font-mono text-[10px] text-slate-500">{selectedNode.id}</p>
                </div>

                <div className="grid grid-cols-2 gap-2">
                  <div className="rounded-md border border-borderSubtle bg-canvas p-2">
                    <span className="block text-[10px] text-ink-muted">{t.graph.situation}</span>
                    <span className="font-medium text-ink-primary">
                      {humanLifecycle(selectedNode.lifecycleState)}
                    </span>
                    <span className="block font-mono text-[9px] text-ink-muted">
                      {selectedNode.lifecycleState}
                    </span>
                    <span className="mt-1 block text-[10px] leading-snug text-ink-muted">
                      {t.graph.situationHint}
                    </span>
                  </div>
                  <div className="rounded-md border border-borderSubtle bg-canvas p-2">
                    {selectedNode.nodeType === "evidence" && selectedNode.hashState ? (
                      <>
                        <span className="block text-[10px] text-ink-muted">
                          {t.graph.hashState}
                        </span>
                        <span className="font-medium text-ink-primary">
                          {t.graph.hashStateValues[selectedNode.hashState]}
                        </span>
                        <span className="mt-1 block text-[10px] leading-snug text-ink-muted">
                          {t.graph.hashStateHint}
                        </span>
                      </>
                    ) : (
                      <>
                        <span className="block text-[10px] text-ink-muted">
                          {t.graph.verification}
                        </span>
                        <span className="font-medium text-ink-primary">
                          {humanVerification(selectedNode.verificationState)}
                        </span>
                        <span className="mt-1 block text-[10px] leading-snug text-ink-muted">
                          {t.graph.verificationHint}
                        </span>
                      </>
                    )}
                  </div>
                </div>

                <div className="rounded-md border border-borderSubtle bg-canvas p-2.5">
                  <span className="block text-[10px] text-ink-muted">
                    {t.graph.reasonLabel}: {humanReason(selectedNode.reasonCode)}
                  </span>
                  <p className="mt-1 text-ink-primary">{selectedNode.reasonText}</p>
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
                        type="button"
                        disabled={
                          selectedNode.lifecycleState === "approved" ||
                          selectedNode.lifecycleState === "superseded"
                        }
                        onClick={() => onUpdateItemState(selectedNode.id, "approved")}
                        className="flex flex-1 items-center justify-center gap-1 rounded-md bg-emerald-500/20 py-1.5 text-emerald-300 hover:bg-emerald-500/30 disabled:opacity-50 dark:text-emerald-300"
                      >
                        <CheckCircle2 className="h-3.5 w-3.5" />
                        {selectedNode.lifecycleState === "approved"
                          ? t.graph.stateApproved
                          : t.graph.approveItem}
                      </button>
                      <button
                        type="button"
                        disabled={
                          selectedNode.lifecycleState === "review_required" ||
                          selectedNode.lifecycleState === "superseded"
                        }
                        onClick={() => onUpdateItemState(selectedNode.id, "review_required")}
                        className="flex flex-1 items-center justify-center gap-1 rounded-md bg-amber-500/20 py-1.5 text-amber-300 hover:bg-amber-500/30 disabled:opacity-50 dark:text-amber-300"
                      >
                        <AlertTriangle className="h-3.5 w-3.5" /> {t.graph.markReview}
                      </button>
                      <button
                        type="button"
                        disabled={
                          selectedNode.lifecycleState === "revoked" ||
                          selectedNode.lifecycleState === "superseded"
                        }
                        onClick={() => onUpdateItemState(selectedNode.id, "revoked")}
                        className="flex items-center justify-center gap-1 rounded-md bg-rose-500/15 px-2.5 py-1.5 text-rose-700 hover:bg-rose-500/25 disabled:opacity-50 dark:text-rose-300"
                      >
                        <Ban className="h-3.5 w-3.5" /> {t.graph.revokeItem}
                      </button>
                    </div>
                  )}

                {selectedNode.nodeType !== "stage" &&
                  selectedNode.nodeType !== "skill" &&
                  selectedNode.nodeType !== "evidence" &&
                  selectedNode.nodeType !== "decision" &&
                  selectedNode.lifecycleState === "review_required" &&
                  onConfirmItemEvidence && (
                    <div className="space-y-2 rounded-lg border border-brand-500/40 bg-brand-600/10 p-2.5 text-[11px]">
                      <button
                        type="button"
                        disabled={confirmBusy}
                        onClick={async () => {
                          setConfirmBusy(true);
                          setRevalFeedback(null);
                          try {
                            const res = await onConfirmItemEvidence(selectedNode.id);
                            setRevalFeedback({
                              status: res.status,
                              message: res.message,
                              before: res.details?.before,
                              after: res.details?.after,
                            });
                          } catch (err) {
                            setRevalFeedback({
                              status: "error",
                              message:
                                err instanceof Error
                                  ? err.message
                                  : "Erro inesperado ao confirmar evidência.",
                            });
                          } finally {
                            setConfirmBusy(false);
                          }
                        }}
                        className="flex w-full items-center justify-center gap-1.5 rounded-md bg-brand-600 px-3 py-1.5 text-xs font-semibold text-white transition hover:bg-brand-500 disabled:opacity-50"
                      >
                        <CheckCircle2 className="h-3.5 w-3.5" /> Continua válido
                      </button>
                      {revalFeedback && (
                        <div
                          className={`space-y-1.5 rounded-md border p-2 ${
                            revalFeedback.status === "ok"
                              ? "border-emerald-500/40 bg-emerald-500/10 text-emerald-800 dark:text-emerald-200"
                              : "border-amber-500/40 bg-amber-500/10 text-amber-900 dark:text-amber-200"
                          }`}
                        >
                          <p className="font-medium">{revalFeedback.message}</p>
                          {(revalFeedback.before !== undefined || revalFeedback.after !== undefined) && (
                            <div className="space-y-1 font-mono text-[10px]">
                              <div className="rounded bg-canvas p-1.5">
                                <span className="font-semibold text-ink-muted">Antes: </span>
                                <span className="text-ink-primary">{revalFeedback.before ?? "—"}</span>
                              </div>
                              <div className="rounded bg-canvas p-1.5">
                                <span className="font-semibold text-ink-muted">Depois: </span>
                                <span className="text-ink-primary">
                                  {revalFeedback.after ?? "Trecho removido do arquivo"}
                                </span>
                              </div>
                            </div>
                          )}
                        </div>
                      )}
                      {onRetireItem && (
                        <div className="border-t border-borderSubtle pt-2">
                          {!retireOpen ? (
                            <button
                              type="button"
                              onClick={() => setRetireOpen(true)}
                              className="flex w-full items-center justify-center gap-1.5 rounded-md border border-borderSubtle bg-canvas px-3 py-1.5 text-xs font-medium text-ink-primary hover:border-brand-500"
                            >
                              Aposentar item (trecho removido)
                            </button>
                          ) : (
                            <div className="space-y-1.5">
                              <textarea
                                value={retireRationale}
                                onChange={(e) => setRetireRationale(e.target.value)}
                                rows={2}
                                placeholder="Explique por que este item está sendo aposentado..."
                                className="w-full rounded-md border border-borderSubtle bg-canvas px-2 py-1.5 text-xs text-ink-primary focus:border-brand-500 focus:outline-none"
                              />
                              <div className="flex gap-1.5">
                                <button
                                  type="button"
                                  disabled={!retireRationale.trim() || retireBusy}
                                  onClick={async () => {
                                    setRetireBusy(true);
                                    try {
                                      await onRetireItem(selectedNode.id, retireRationale.trim());
                                      setRetireOpen(false);
                                      setRetireRationale("");
                                    } finally {
                                      setRetireBusy(false);
                                    }
                                  }}
                                  className="flex-1 rounded-md bg-brand-600 py-1.5 text-[11px] font-semibold text-white hover:bg-brand-500 disabled:opacity-40"
                                >
                                  Confirmar aposentadoria
                                </button>
                                <button
                                  type="button"
                                  onClick={() => {
                                    setRetireOpen(false);
                                    setRetireRationale("");
                                  }}
                                  className="rounded-md border border-borderSubtle bg-canvas px-2.5 py-1.5 text-xs text-ink-secondary"
                                >
                                  {t.common.cancel}
                                </button>
                              </div>
                            </div>
                          )}
                        </div>
                      )}
                    </div>
                  )}

                {selectedNode.nodeType !== "stage" &&
                  selectedNode.nodeType !== "skill" &&
                  selectedNode.nodeType !== "evidence" &&
                  selectedNode.nodeType !== "decision" &&
                  selectedNode.lifecycleState === "superseded" &&
                  onRetireItem &&
                  (graph?.blockingReasons ?? []).some((reason) => reason.includes(selectedNode.id)) && (
                    <div className="space-y-2 rounded-lg border border-amber-500/40 bg-amber-500/10 p-2.5 text-[11px]">
                      <p className="text-amber-900 dark:text-amber-200">
                        Este item substituído ainda bloqueia esta etapa (o sucessor pertence a outra etapa).
                        Aposente-o nesta etapa com justificativa para destravar sem alterar a outra etapa.
                      </p>
                      {!retireOpen ? (
                        <button
                          type="button"
                          onClick={() => setRetireOpen(true)}
                          className="flex w-full items-center justify-center gap-1.5 rounded-md border border-borderSubtle bg-canvas px-3 py-1.5 text-xs font-medium text-ink-primary hover:border-brand-500"
                        >
                          Aposentar item nesta etapa
                        </button>
                      ) : (
                        <div className="space-y-1.5">
                          <textarea
                            value={retireRationale}
                            onChange={(e) => setRetireRationale(e.target.value)}
                            rows={2}
                            placeholder="Explique por que este item está sendo aposentado nesta etapa..."
                            className="w-full rounded-md border border-borderSubtle bg-canvas px-2 py-1.5 text-xs text-ink-primary focus:border-brand-500 focus:outline-none"
                          />
                          <div className="flex gap-1.5">
                            <button
                              type="button"
                              disabled={!retireRationale.trim() || retireBusy}
                              onClick={async () => {
                                setRetireBusy(true);
                                try {
                                  await onRetireItem(selectedNode.id, retireRationale.trim());
                                  setRetireOpen(false);
                                  setRetireRationale("");
                                } finally {
                                  setRetireBusy(false);
                                }
                              }}
                              className="flex-1 rounded-md bg-brand-600 py-1.5 text-[11px] font-semibold text-white hover:bg-brand-500 disabled:opacity-40"
                            >
                              Confirmar aposentadoria
                            </button>
                            <button
                              type="button"
                              onClick={() => {
                                setRetireOpen(false);
                                setRetireRationale("");
                              }}
                              className="rounded-md border border-borderSubtle bg-canvas px-2.5 py-1.5 text-xs text-ink-secondary"
                            >
                              {t.common.cancel}
                            </button>
                          </div>
                        </div>
                      )}
                    </div>
                  )}

                {selectedNode.nodeType === "decision" &&
                  selectedNode.lifecycleState !== "revoked" &&
                  onRevokeDecision && (
                    <div className="space-y-2 rounded-lg border border-rose-500/30 bg-rose-500/5 p-2.5">
                      {!revokingOpen ? (
                        <button
                          type="button"
                          onClick={() => setRevokingOpen(true)}
                          className="flex w-full items-center justify-center gap-1.5 rounded-lg border border-borderSubtle bg-canvas px-3 py-1.5 text-xs font-medium text-rose-700 transition hover:bg-rose-500/25 dark:text-rose-300"
                        >
                          <Ban className="h-3.5 w-3.5" /> {t.graph.revokeDecisionBtn}
                        </button>
                      ) : (
                        <div className="space-y-2">
                          <p className="text-[11px] font-semibold text-rose-700">
                            {t.graph.revokeDecisionTitle}
                          </p>
                          <p className="text-[11px] text-ink-muted">
                            {t.graph.revokeDecisionDesc}
                          </p>
                          <textarea
                            value={revokeRationale}
                            onChange={(e) => setRevokeRationale(e.target.value)}
                            rows={2}
                            placeholder={t.graph.revokeRationalePlaceholder}
                            className="w-full rounded-md border border-borderSubtle bg-canvas px-2 py-1.5 text-xs text-ink-primary focus:border-rose-500 focus:outline-none"
                          />
                          <div className="flex gap-1.5">
                            <button
                              type="button"
                              disabled={!revokeRationale.trim() || revokingBusy}
                              onClick={handleConfirmRevoke}
                              className="flex-1 rounded-md bg-rose-600 py-1.5 text-[11px] font-semibold text-white hover:bg-rose-500 disabled:opacity-40"
                            >
                              {t.graph.revokeConfirmBtn}
                            </button>
                            <button
                              type="button"
                              onClick={() => {
                                setRevokingOpen(false);
                                setRevokeRationale("");
                              }}
                              className="rounded-md border border-borderSubtle bg-canvas px-2.5 py-1.5 text-xs text-ink-secondary"
                            >
                              {t.common.cancel}
                            </button>
                          </div>
                        </div>
                      )}
                    </div>
                  )}

                {selectedNode.nodeType === "decision" &&
                  selectedNode.lifecycleState === "revoked" &&
                  typeof selectedNode.details.revocation_rationale === "string" && (
                    <div className="rounded-md border border-rose-500/30 bg-rose-500/10 p-2.5 text-[11px]">
                      <span className="font-semibold text-rose-700 dark:text-rose-300">
                        {t.graph.revokedMetaLabel}:
                      </span>{" "}
                      <span className="text-ink-secondary">
                        {selectedNode.details.revocation_rationale}
                      </span>
                    </div>
                  )}

                <div className="rounded-md border border-borderSubtle bg-canvas p-2.5">
                  <span className="mb-1 block text-[10px] font-semibold uppercase tracking-wider text-ink-muted">
                    {t.graph.contentLabel}
                  </span>
                  {renderReadableContent(selectedNode)}
                </div>

                <details className="rounded-md border border-borderSubtle bg-canvas p-2.5">
                  <summary className="cursor-pointer text-[10px] text-ink-muted hover:text-ink-primary">
                    {t.graph.rawJson}
                  </summary>
                  <pre className="mt-2 max-h-48 overflow-auto whitespace-pre-wrap break-words font-mono text-[10px] text-ink-secondary">
                    {JSON.stringify(selectedNode.details, null, 2)}
                  </pre>
                </details>
              </div>
            )}
            </div>
          </aside>
        )}
      </div>
    </div>
  );
}