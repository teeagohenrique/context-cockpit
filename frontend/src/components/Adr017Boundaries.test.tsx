import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { I18nProvider } from "../contexts/I18nContext";
import { ThemeProvider } from "../contexts/ThemeContext";
import { ContextGraphView } from "./ContextGraphView";
import { ProjectOverview } from "./ProjectOverview";
import type { GraphNode, Project, Stage, StageGraphResponse } from "../types";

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

const sampleProject: Project = {
  id: "prj_1",
  name: "context-cockpit",
  north_star: "Governar contexto de forma determinística.",
  description: "",
  created_at: "2026-12-13T00:00:00Z",
  updated_at: "2026-12-13T00:00:00Z",
};

const sampleStage: Stage = {
  id: "stg_2",
  project_id: "prj_1",
  parent_stage_id: null,
  title: "Etapa 2",
  objective: "Validar fronteiras ADR-017",
  scope: ["frontend"],
  done_criteria: [],
  status: "active",
};

describe("ADR-017 — Fronteiras na Interface", () => {
  beforeEach(() => {
    cy.handlers.length = 0;
  });

  it("exibe na Visão geral o aviso transparente quando há evidência local sem hash (Ponto 3)", () => {
    const warningMsg =
      "Fontes locais verificáveis íntegras; atenção: 1 evidência(s) local(is) sem hash não puderam ser verificadas.";

    render(
      <ThemeProvider>
        <I18nProvider>
          <ProjectOverview
            project={sampleProject}
            stage={sampleStage}
            graph={null}
            skills={[]}
            compiled={null}
            packages={[]}
            outcomes={[]}
            verifyMessage={warningMsg}
            onNavigate={vi.fn()}
            onCreateProject={vi.fn()}
            onCreateStage={vi.fn()}
            onCreateItem={vi.fn()}
            onCreateDecision={vi.fn()}
            onToggleSkill={vi.fn()}
            onVerifySources={vi.fn()}
            onJumpToNode={vi.fn()}
          />
        </I18nProvider>
      </ThemeProvider>
    );

    expect(screen.getByText(warningMsg)).toBeInTheDocument();
  });

  it("permite aposentar pela tela um item legado superseded que bloqueia a etapa ativa (Ponto 4)", async () => {
    const legacyBlockedNode: GraphNode = {
      id: "ctx_legacy_global",
      label: "Restrição global legada",
      nodeType: "constraint",
      lifecycleState: "superseded",
      verificationState: "unverified",
      mandatory: true,
      selected: false,
      includedLevel: null,
      reasonCode: "duplicate_or_superseded",
      reasonText: "Substituído por versão posterior.",
      estimatedTokens: 30,
      details: {},
    };

    const graph: StageGraphResponse = {
      stage: sampleStage,
      route: "focus",
      budgetLimit: 1200,
      estimatedTokens: 200,
      status: "conflict",
      warnings: [],
      blockingReasons: [
        "Item obrigatório 'Restrição global legada' (ctx_legacy_global) está em estado 'superseded'.",
      ],
      nodes: [legacyBlockedNode],
      edges: [],
      stats: { nodes: 1, edges: 0 },
    };

    const onRetireItem = vi.fn().mockResolvedValue(undefined);

    render(
      <ThemeProvider>
        <I18nProvider>
          <ContextGraphView
            graph={graph}
            route="focus"
            budgetLimit={1200}
            onRouteChange={vi.fn()}
            onBudgetChange={vi.fn()}
            onUpdateItemState={vi.fn()}
            onRetireItem={onRetireItem}
          />
        </I18nProvider>
      </ThemeProvider>
    );

    const tapHandler = [...cy.handlers]
      .reverse()
      .find((h) => h.event === "tap" && h.selector === "node");
    if (!tapHandler) throw new Error("handler de tap em nó não registrado");
    act(() => {
      tapHandler.fn({ target: { data: (key: string) => (key === "raw" ? legacyBlockedNode : undefined) } });
    });

    // Controles genéricos de estado ficam desabilitados para item superseded (impede bypass da aposentadoria)
    expect(screen.getByRole("button", { name: /Aprovar/i })).toBeDisabled();

    fireEvent.click(screen.getByRole("button", { name: /Aposentar item nesta etapa/i }));
    fireEvent.change(
      screen.getByPlaceholderText(/Explique por que este item está sendo aposentado nesta etapa/i),
      { target: { value: "Substituído apenas na Etapa 1; não se aplica à Etapa 2." } }
    );
    fireEvent.click(screen.getByRole("button", { name: /Confirmar aposentadoria/i }));

    await waitFor(() => {
      expect(onRetireItem).toHaveBeenCalledWith(
        "ctx_legacy_global",
        "Substituído apenas na Etapa 1; não se aplica à Etapa 2."
      );
    });
  });
});
