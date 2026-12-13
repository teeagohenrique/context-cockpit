import { act, fireEvent, render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ContextGraphView } from "./ContextGraphView";
import type { GraphNode, StageGraphResponse } from "../types";

const cy = vi.hoisted(() => ({
  handlers: [] as Array<{ event: string; selector: string | null; fn: (evt: unknown) => void }>,
}));

vi.mock("cytoscape", () => ({
  default: () => ({
    on: (event: string, a: unknown, b?: unknown) => {
      if (typeof a === "string") {
        cy.handlers.push({ event, selector: a, fn: b as (evt: unknown) => void });
      } else {
        cy.handlers.push({ event, selector: null, fn: a as (evt: unknown) => void });
      }
    },
    destroy: () => {},
    zoom: () => 1,
    fit: () => {},
    layout: () => ({ run: () => {} }),
  }),
}));

function makeNode(lifecycleState: string): GraphNode {
  return {
    id: "ctx_1",
    label: "TTL do token",
    nodeType: "hard_fact",
    lifecycleState,
    verificationState: "unverified",
    mandatory: false,
    selected: true,
    includedLevel: "full",
    reasonCode: "directly_relevant",
    reasonText: "Ligação direta com a etapa.",
    estimatedTokens: 40,
    details: {},
  };
}

function makeGraph(nodes: GraphNode[]): StageGraphResponse {
  return {
    stage: {
      id: "stg_1",
      project_id: "prj_1",
      parent_stage_id: null,
      title: "Etapa",
      objective: "Objetivo",
      scope: [],
      done_criteria: [],
      status: "active",
    },
    route: "focus",
    budgetLimit: 1200,
    estimatedTokens: 300,
    status: "ok",
    warnings: [],
    blockingReasons: [],
    nodes,
    edges: [],
    stats: { nodes: nodes.length, edges: 0 },
  };
}

function tapNode(node: GraphNode) {
  const handler = [...cy.handlers]
    .reverse()
    .find((h) => h.event === "tap" && h.selector === "node");
  if (!handler) throw new Error("handler de tap em nó não foi registrado");
  act(() => {
    handler.fn({ target: { data: (key: string) => (key === "raw" ? node : undefined) } });
  });
}

function renderView(graph: StageGraphResponse, onUpdateItemState = vi.fn()) {
  const props = {
    route: "focus" as const,
    budgetLimit: 1200,
    onRouteChange: vi.fn(),
    onBudgetChange: vi.fn(),
    onUpdateItemState,
  };
  const view = render(<ContextGraphView graph={graph} {...props} />);
  return {
    onUpdateItemState,
    rerenderWith: (next: StageGraphResponse) =>
      view.rerender(<ContextGraphView graph={next} {...props} />),
  };
}

describe("ContextGraphView — painel de detalhes", () => {
  beforeEach(() => {
    cy.handlers.length = 0;
  });

  it("mostra o estado novo do nó selecionado depois que o grafo é recarregado", () => {
    const before = makeNode("captured");
    const { onUpdateItemState, rerenderWith } = renderView(makeGraph([before]));

    tapNode(before);
    expect(screen.getByText("captured")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: /Aprovar/i }));
    expect(onUpdateItemState).toHaveBeenCalledWith("ctx_1", "approved");

    rerenderWith(makeGraph([makeNode("approved")]));

    expect(screen.getByText("approved")).toBeInTheDocument();
    expect(screen.queryByText("captured")).not.toBeInTheDocument();
  });

  it("volta ao estado vazio quando o nó selecionado some do grafo recarregado", () => {
    const node = makeNode("captured");
    const { rerenderWith } = renderView(makeGraph([node]));

    tapNode(node);
    expect(screen.getByText("TTL do token", { selector: "h3" })).toBeInTheDocument();

    rerenderWith(makeGraph([]));

    expect(screen.getByText(/Clique em qualquer nó do mapa/i)).toBeInTheDocument();
  });

  it("exibe botão Continua válido em review_required e mostra Antes/Depois quando trecho mudou", async () => {
    const node = makeNode("review_required");
    const onConfirmItemEvidence = vi.fn().mockResolvedValue({
      status: "conflict",
      message: "O trecho mudou. Substitua o item.",
      details: {
        before: 'requires-python = ">=3.11"',
        after: 'requires-python = ">=3.12"',
      },
    });
    render(
      <ContextGraphView
        graph={makeGraph([node])}
        route="focus"
        budgetLimit={1200}
        onRouteChange={vi.fn()}
        onBudgetChange={vi.fn()}
        onUpdateItemState={vi.fn().mockResolvedValue(undefined)}
        onConfirmItemEvidence={onConfirmItemEvidence}
      />
    );

    tapNode(node);
    const btn = screen.getByRole("button", { name: /Continua válido/i });
    fireEvent.click(btn);

    expect(onConfirmItemEvidence).toHaveBeenCalledWith("ctx_1");
    expect(await screen.findByText(/O trecho mudou\. Substitua o item\./i)).toBeInTheDocument();
    expect(screen.getByText(/requires-python = ">=3\.11"/i)).toBeInTheDocument();
    expect(screen.getByText(/requires-python = ">=3\.12"/i)).toBeInTheDocument();
  });

  it("permite aposentar item em review_required com justificativa pela tela", async () => {
    const node = makeNode("review_required");
    const onRetireItem = vi.fn().mockResolvedValue(undefined);
    render(
      <ContextGraphView
        graph={makeGraph([node])}
        route="focus"
        budgetLimit={1200}
        onRouteChange={vi.fn()}
        onBudgetChange={vi.fn()}
        onUpdateItemState={vi.fn().mockResolvedValue(undefined)}
        onConfirmItemEvidence={vi.fn().mockResolvedValue({ status: "conflict", message: "Removido" })}
        onRetireItem={onRetireItem}
      />
    );

    tapNode(node);
    fireEvent.click(screen.getByRole("button", { name: /Aposentar item/i }));
    fireEvent.change(screen.getByPlaceholderText(/Explique por que este item está sendo aposentado/i), {
      target: { value: "Trecho removido do pyproject.toml" },
    });
    fireEvent.click(screen.getByRole("button", { name: /Confirmar aposentadoria/i }));

    expect(onRetireItem).toHaveBeenCalledWith("ctx_1", "Trecho removido do pyproject.toml");
  });
});
