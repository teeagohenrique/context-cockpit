import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

vi.mock("cytoscape", () => ({
  default: vi.fn(() => ({
    on: vi.fn(),
    destroy: vi.fn(),
    zoom: vi.fn(() => 1),
    fit: vi.fn(),
    layout: vi.fn(() => ({ run: vi.fn() })),
  })),
}));
import { BrandLogo } from "./BrandLogo";
import { ThemeProvider, useTheme } from "../contexts/ThemeContext";
import { I18nProvider, useI18n } from "../contexts/I18nContext";
import { ContextGraphView } from "./ContextGraphView";
import { OutcomesView } from "./OutcomesView";
import type { PackageRecord, ProjectMetrics, StageGraphResponse } from "../types";

function ControlsHarness() {
  const { theme, toggleTheme } = useTheme();
  const { locale, setLocale, t } = useI18n();
  return (
    <div>
      <BrandLogo variant="horizontal" />
      <span data-testid="theme">{theme}</span>
      <span data-testid="nav-label">{t.nav.decision}</span>
      <button onClick={toggleTheme}>toggle-theme</button>
      <button onClick={() => setLocale(locale === "pt-BR" ? "en" : "pt-BR")}>toggle-lang</button>
    </div>
  );
}

describe("Identidade visual, temas Dark/Light, i18n e revogação de decisão", () => {
  it("renderiza BrandLogo, alterna tema Dark/Light e alterna idioma PT-BR/EN sem reload", () => {
    window.localStorage.removeItem("cockpit_theme");
    window.localStorage.removeItem("cockpit_locale");

    render(
      <ThemeProvider>
        <I18nProvider>
          <ControlsHarness />
        </I18nProvider>
      </ThemeProvider>
    );

    expect(screen.getByText("COCKPIT")).toBeInTheDocument();
    expect(screen.getByText("CONTEXT GOVERNANCE")).toBeInTheDocument();
    expect(screen.getByTestId("theme").textContent).toBe("dark");
    expect(screen.getByTestId("nav-label").textContent).toBe("Sala de decisão");

    fireEvent.click(screen.getByText("toggle-theme"));
    expect(screen.getByTestId("theme").textContent).toBe("light");
    expect(document.documentElement.classList.contains("light")).toBe(true);
    expect(window.localStorage.getItem("cockpit_theme")).toBe("light");

    fireEvent.click(screen.getByText("toggle-lang"));
    expect(screen.getByTestId("nav-label").textContent).toBe("Decision Room");
    expect(window.localStorage.getItem("cockpit_locale")).toBe("en");
  });

  it("exige justificativa humana para revogar decisão no Mapa Vivo", async () => {
    window.localStorage.removeItem("cockpit_locale");
    const onRevokeDecision = vi.fn().mockResolvedValue(undefined);
    const graph: StageGraphResponse = {
      stage: {
        id: "stg_1",
        project_id: "prj_1",
        parent_stage_id: null,
        title: "Etapa",
        objective: "Obj",
        scope: [],
        done_criteria: [],
        status: "active",
      },
      route: "focus",
      budgetLimit: 1200,
      estimatedTokens: 200,
      status: "ok",
      warnings: [],
      blockingReasons: [],
      nodes: [
        {
          id: "dec_1",
          label: "Decisão antiga",
          nodeType: "decision",
          lifecycleState: "approved",
          verificationState: "not_applicable",
          mandatory: false,
          selected: true,
          reasonCode: "directly_relevant",
          reasonText: "Aprovada",
          estimatedTokens: 40,
          details: { statement: "Decisão antiga", rationale: "Original" },
        },
      ],
      edges: [],
      stats: { nodes: 1, edges: 0 },
    };

    render(
      <ThemeProvider>
        <I18nProvider>
          <ContextGraphView
            graph={graph}
            route="focus"
            budgetLimit={1200}
            initialSelectedNodeId="dec_1"
            onRouteChange={vi.fn()}
            onBudgetChange={vi.fn()}
            onUpdateItemState={vi.fn().mockResolvedValue(undefined)}
            onRevokeDecision={onRevokeDecision}
          />
        </I18nProvider>
      </ThemeProvider>
    );

    fireEvent.click(screen.getByRole("button", { name: /Revogar decisão/i }));
    const confirmBtn = screen.getByRole("button", { name: /Confirmar revogação/i });
    expect(confirmBtn).toBeDisabled();

    fireEvent.change(screen.getByPlaceholderText(/Explique por que esta decisão não vale mais/i), {
      target: { value: "Substituída por nova arquitetura" },
    });
    expect(confirmBtn).toBeEnabled();
    fireEvent.click(confirmBtn);

    await waitFor(() =>
      expect(onRevokeDecision).toHaveBeenCalledWith("dec_1", "Substituída por nova arquitetura")
    );
  });

  it("explica Situação vs Conferência e abre guia dos indicadores no Mapa Vivo e em Resultados", () => {
    window.localStorage.removeItem("cockpit_locale");
    const graph: StageGraphResponse = {
      stage: {
        id: "stg_1",
        project_id: "prj_1",
        parent_stage_id: null,
        title: "Etapa",
        objective: "Obj",
        scope: [],
        done_criteria: [],
        status: "active",
      },
      route: "focus",
      budgetLimit: 1200,
      estimatedTokens: 200,
      status: "ok",
      warnings: [],
      blockingReasons: [],
      nodes: [
        {
          id: "ctx_1",
          label: "Fato em revisão",
          nodeType: "hard_fact",
          lifecycleState: "review_required",
          verificationState: "unverified",
          mandatory: false,
          selected: false,
          reasonCode: "review_required",
          reasonText: "Excluído automaticamente: item marcado como review_required.",
          estimatedTokens: 40,
          details: {},
        },
      ],
      edges: [],
      stats: { nodes: 1, edges: 0 },
    };

    const pkg: PackageRecord = {
      id: "pkg_1",
      stage_id: "stg_1",
      version: 1,
      route: "focus",
      budget_limit: 1200,
      estimated_tokens: 300,
      estimator: "heuristic_v1",
      precision: "estimated",
      status: "approved",
      snapshot: {},
      markdown_render: "# Snapshot",
      content_hash: "sha256:abc",
      approved_by: "human",
      approved_at: "2026-12-12T12:00:00Z",
      approval_rationale: "Teste",
      overrides: [],
      created_at: "2026-12-12T12:00:00Z",
    };

    const metrics: ProjectMetrics = {
      efficiency: {
        packages_approved: 1,
        avg_package_estimated_tokens: 300,
        measured_outcomes_count: 0,
        avg_harness_actual_tokens: null,
        avg_prep_time_minutes: 2,
        total_human_overrides: 0,
      },
      sufficiency: {
        outcomes_recorded: 1,
        success_count: 1,
        partial_count: 0,
        assessed_count: 1,
        sufficient_count: 1,
        insufficient_count: 0,
        not_assessed_count: 0,
        sufficiency_rate_pct: 100,
        missing_context_reports: 0,
        unnecessary_context_reports: 0,
      },
      governance: {
        total_context_items: 1,
        pending_items: 1,
        review_required_items: 1,
        conflicts_count: 0,
        total_decisions: 0,
        total_evidence: 0,
      },
    };

    render(
      <ThemeProvider>
        <I18nProvider>
          <ContextGraphView
            graph={graph}
            route="focus"
            budgetLimit={1200}
            initialSelectedNodeId="ctx_1"
            onRouteChange={vi.fn()}
            onBudgetChange={vi.fn()}
            onUpdateItemState={vi.fn().mockResolvedValue(undefined)}
          />
          <OutcomesView
            activePackage={pkg}
            outcomes={[]}
            metrics={metrics}
            onRecordOutcome={vi.fn().mockResolvedValue(true)}
          />
        </I18nProvider>
      </ThemeProvider>
    );

    expect(
      screen.getByText(/Autorização humana — muda ao clicar em Aprovar/i)
    ).toBeInTheDocument();
    expect(
      screen.getByText(/Comprovação técnica por evidência ou teste — não muda ao aprovar/i)
    ).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: /Como ler os indicadores do mapa/i }));
    expect(
      screen.getByText(/Nós brilhantes foram selecionados pelo compilador/i)
    ).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: /Como esses indicadores são calculados/i }));
    expect(
      screen.getByText(/Média estimada \(Cockpit\): calculada pelo compilador/i)
    ).toBeInTheDocument();
  });
});
