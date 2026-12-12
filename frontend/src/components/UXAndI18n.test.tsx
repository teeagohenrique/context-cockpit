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
import type { StageGraphResponse } from "../types";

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
});
