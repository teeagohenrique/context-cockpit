import { act, fireEvent, render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ContextGraphView } from "./ContextGraphView";
import { SESSION_EXPIRED_MESSAGE, SessionAuthError } from "../api";
import { I18nProvider } from "../contexts/I18nContext";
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

  it("captura falha 401 (SessionAuthError) na confirmação de evidência, exibe mensagem de sessão expirada e libera busy", async () => {
    const node = makeNode("review_required");
    const onConfirmItemEvidence = vi.fn().mockRejectedValue(new SessionAuthError());
    const unhandledRejections: unknown[] = [];
    const onUnhandled = (event: PromiseRejectionEvent) => {
      unhandledRejections.push(event.reason);
    };
    window.addEventListener("unhandledrejection", onUnhandled);

    try {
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

      expect(await screen.findByText(SESSION_EXPIRED_MESSAGE)).toBeInTheDocument();
      expect(btn).not.toBeDisabled();
      await Promise.resolve();
      expect(unhandledRejections).toHaveLength(0);
    } finally {
      window.removeEventListener("unhandledrejection", onUnhandled);
    }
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

  it("exibe Hash da fonte (Hash SHA-256 registrado / Sem hash) em vez de Conferido para nós de evidência", () => {
    const evHashed: GraphNode = {
      id: "evd_hashed",
      label: "Ev: pyproject.toml",
      nodeType: "evidence",
      lifecycleState: "captured",
      verificationState: "not_applicable",
      hashState: "hashed",
      mandatory: false,
      selected: true,
      reasonCode: "supports",
      reasonText: "Fonte (local_file): pyproject.toml",
      estimatedTokens: 0,
      details: {},
    };
    const evUnhashed: GraphNode = {
      ...evHashed,
      id: "evd_unhashed",
      label: "Ev: README.md",
      hashState: "unhashed",
      reasonText: "Fonte (local_file): README.md",
    };

    renderView(makeGraph([evHashed, evUnhashed]));

    tapNode(evHashed);
    expect(screen.getByText("Hash da fonte")).toBeInTheDocument();
    expect(screen.getByText("Hash SHA-256 registrado")).toBeInTheDocument();
    expect(
      screen.getByText(/não valida o arquivo atual nem confere o conteúdo/i)
    ).toBeInTheDocument();
    expect(screen.queryByText("Conferido")).not.toBeInTheDocument();
    expect(screen.queryByText("hashed")).not.toBeInTheDocument();

    tapNode(evUnhashed);
    expect(screen.getByText("Hash da fonte")).toBeInTheDocument();
    expect(screen.getByText("Sem hash registrado")).toBeInTheDocument();
    expect(screen.queryByText("Conferido")).not.toBeInTheDocument();
    expect(screen.queryByText("unhashed")).not.toBeInTheDocument();
  });

  it("mantém o bloco Conferência quando hashState é null em nó de evidência", () => {
    const ev: GraphNode = {
      id: "evd_null",
      label: "Ev: legado",
      nodeType: "evidence",
      lifecycleState: "captured",
      verificationState: "not_applicable",
      hashState: null,
      mandatory: false,
      selected: true,
      reasonCode: "supports",
      reasonText: "Fonte (local_file): legado",
      estimatedTokens: 0,
      details: {},
    };

    renderView(makeGraph([ev]));
    tapNode(ev);

    expect(screen.queryByText("Hash da fonte")).not.toBeInTheDocument();
    expect(screen.queryByText("Hash SHA-256 registrado")).not.toBeInTheDocument();
    expect(screen.queryByText("Sem hash registrado")).not.toBeInTheDocument();
    expect(screen.getByText("Não se aplica")).toBeInTheDocument();
    expect(screen.getByText(/Comprovação técnica por evidência ou teste/i)).toBeInTheDocument();
  });

  it("mantém o bloco Conferência quando a propriedade hashState está ausente em nó de evidência", () => {
    const ev: GraphNode = {
      id: "evd_absent",
      label: "Ev: legado sem campo",
      nodeType: "evidence",
      lifecycleState: "captured",
      verificationState: "not_applicable",
      mandatory: false,
      selected: true,
      reasonCode: "supports",
      reasonText: "Fonte (local_file): sem hashState",
      estimatedTokens: 0,
      details: {},
    };
    expect("hashState" in ev).toBe(false);

    renderView(makeGraph([ev]));
    tapNode(ev);

    expect(screen.queryByText("Hash da fonte")).not.toBeInTheDocument();
    expect(screen.queryByText("Hash SHA-256 registrado")).not.toBeInTheDocument();
    expect(screen.queryByText("Sem hash registrado")).not.toBeInTheDocument();
    expect(screen.getByText("Não se aplica")).toBeInTheDocument();
    expect(screen.getByText(/Comprovação técnica por evidência ou teste/i)).toBeInTheDocument();
  });

  it("exibe Source hash com valores e explicação em inglês quando o idioma é en", () => {
    const previousLocale = window.localStorage.getItem("cockpit_locale");
    const previousLang = document.documentElement.getAttribute("lang");
    const evHashed: GraphNode = {
      id: "evd_hashed_en",
      label: "Ev: pyproject.toml",
      nodeType: "evidence",
      lifecycleState: "captured",
      verificationState: "not_applicable",
      hashState: "hashed",
      mandatory: false,
      selected: true,
      reasonCode: "supports",
      reasonText: "Source (local_file): pyproject.toml",
      estimatedTokens: 0,
      details: {},
    };
    const evUnhashed: GraphNode = { ...evHashed, id: "evd_unhashed_en", hashState: "unhashed" };

    try {
      window.localStorage.setItem("cockpit_locale", "en");
      render(
        <I18nProvider>
          <ContextGraphView
            graph={makeGraph([evHashed, evUnhashed])}
            route="focus"
            budgetLimit={1200}
            onRouteChange={vi.fn()}
            onBudgetChange={vi.fn()}
            onUpdateItemState={vi.fn()}
          />
        </I18nProvider>
      );

      tapNode(evHashed);
      expect(screen.getByText("Source hash")).toBeInTheDocument();
      expect(screen.getByText("SHA-256 hash recorded")).toBeInTheDocument();
      expect(screen.getByText(/does not validate the current file or verify content/i)).toBeInTheDocument();
      expect(screen.queryByText("Hash SHA-256 registrado")).not.toBeInTheDocument();
      expect(screen.queryByText("hashed")).not.toBeInTheDocument();

      tapNode(evUnhashed);
      expect(screen.getByText("No hash recorded")).toBeInTheDocument();
      expect(screen.queryByText("Sem hash registrado")).not.toBeInTheDocument();
      expect(screen.queryByText("unhashed")).not.toBeInTheDocument();
    } finally {
      if (previousLocale === null) {
        window.localStorage.removeItem("cockpit_locale");
      } else {
        window.localStorage.setItem("cockpit_locale", previousLocale);
      }
      if (previousLang === null) {
        document.documentElement.removeAttribute("lang");
      } else {
        document.documentElement.setAttribute("lang", previousLang);
      }
    }
  });
});
