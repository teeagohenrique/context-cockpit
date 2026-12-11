import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import App from "./App";

vi.mock("cytoscape", () => ({
  default: () => ({
    on: () => {},
    destroy: () => {},
    zoom: () => 1,
    fit: () => {},
    layout: () => ({ run: () => {} }),
  }),
}));

const h = vi.hoisted(() => {
  const project = {
    id: "prj_1",
    name: "Projeto Demo",
    north_star: "Estrela Norte",
    description: "",
    created_at: "2026-12-11T10:00:00+00:00",
    updated_at: "2026-12-11T10:00:00+00:00",
  };
  const stage = (id: string, title: string) => ({
    id,
    project_id: "prj_1",
    parent_stage_id: null,
    title,
    objective: "Objetivo",
    scope: [],
    done_criteria: [],
    status: "active",
  });
  const stageA = stage("stg_a", "Etapa A");
  const stageB = stage("stg_b", "Etapa B");

  const compiled = (route: "focus" | "coverage") => ({
    route,
    status: "ok",
    can_approve: true,
    budget_limit: 1200,
    fixed_tokens: 120,
    required_tokens: 200,
    available_tokens: 880,
    estimated_tokens: 450,
    estimator: "chars-div-4-v1",
    precision: "estimated",
    candidates: [
      {
        entity_type: "decision",
        entity_id: "dec_opt",
        title: "Decisão opcional",
        decision: "included",
        included_level: "full",
        reason_code: "included_for_coverage",
        reason_text: "Adjacente à etapa.",
        estimated_tokens: 30,
        origin: "human",
      },
    ],
    warnings: [],
    blocking_reasons: [],
    snapshot: {},
    markdown_render: "# Pacote",
    content_hash: `sha256:hash-${route}`,
    compilation_fingerprint: `sha256:fp-${route}`,
  });

  const graph = (stg: typeof stageA) => ({
    stage: stg,
    route: "focus",
    budgetLimit: 1200,
    estimatedTokens: 300,
    status: "ok",
    warnings: [],
    blockingReasons: [],
    nodes: [],
    edges: [],
    stats: { nodes: 0, edges: 0 },
  });

  const metrics = {
    efficiency: {
      packages_approved: 0,
      avg_package_estimated_tokens: 0,
      measured_outcomes_count: 0,
      avg_harness_actual_tokens: null,
      total_human_overrides: 0,
    },
    sufficiency: {
      outcomes_recorded: 0,
      success_count: 0,
      partial_count: 0,
      missing_context_reports: 0,
      unnecessary_context_reports: 0,
    },
    governance: {
      total_context_items: 0,
      review_required_items: 0,
      total_decisions: 0,
      total_evidence: 0,
    },
  };

  const api = {
    listProjects: vi.fn(async () => [project]),
    listStages: vi.fn(async (_projectId: string) => [stageA, stageB]),
    getStageGraph: vi.fn(async (stageId: string, _limit: number, _route: string) =>
      graph(stageId === "stg_b" ? stageB : stageA)
    ),
    compileStage: vi.fn(
      async (_stageId: string, _limit: number, _overrides: Record<string, string>) => ({
        focus: compiled("focus"),
        coverage: compiled("coverage"),
      })
    ),
    listProjectSkills: vi.fn(async (_projectId: string) => []),
    listPackages: vi.fn(async (_stageId: string) => []),
    getProjectMetrics: vi.fn(async (_projectId: string) => ({ data: metrics })),
    listOutcomes: vi.fn(async (_packageId: string) => []),
    diffPackages: vi.fn(async (_a: string, _b: string) => ({ data: null })),
    approveStage: vi.fn(async () => ({
      status: "ok",
      message: "ok",
      data: null as unknown,
      details: {} as Record<string, unknown>,
    })),
  };

  return { api };
});

vi.mock("./api", () => ({ api: h.api }));

const compileCallsFor = (stageId: string) =>
  h.api.compileStage.mock.calls.filter((call) => call[0] === stageId);

async function openDecisionRoom() {
  await waitFor(() => expect(h.api.compileStage).toHaveBeenCalled());
  fireEvent.click(screen.getByRole("button", { name: /Sala de Decisão/i }));
  await screen.findByText(/Sala de Decisão — Foco vs Cobertura/i);
}

describe("App", () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it("não aplica overrides de uma etapa na compilação de outra etapa", async () => {
    render(<App />);
    await openDecisionRoom();

    const excludeButtons = await screen.findAllByTitle("Excluir manualmente");
    fireEvent.click(excludeButtons[0]);
    await waitFor(() => {
      const last = compileCallsFor("stg_a").at(-1);
      expect(last?.[2]).toEqual({ dec_opt: "excluded" });
    });

    fireEvent.click(screen.getByRole("button", { name: /Visão/i }));
    const stageSelect = await screen.findByDisplayValue("Etapa A");
    fireEvent.change(stageSelect, { target: { value: "stg_b" } });
    await screen.findByDisplayValue("Etapa B");

    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 50));
    });

    const callsForB = compileCallsFor("stg_b");
    expect(callsForB.length).toBeGreaterThan(0);
    for (const call of callsForB) {
      expect(call[2]).toEqual({});
    }
  });

  it("mantém a justificativa e mostra o erro quando a aprovação é recusada (409)", async () => {
    h.api.approveStage.mockResolvedValueOnce({
      status: "stale_source",
      message: "As fontes mudaram.",
      data: null,
      details: {},
    });
    render(<App />);
    await openDecisionRoom();

    const input = screen.getByPlaceholderText(/Justificativa curta/i) as HTMLInputElement;
    fireEvent.change(input, { target: { value: "Minha justificativa" } });
    fireEvent.click(screen.getByRole("button", { name: /Aprovar e Congelar Snapshot/i }));

    await screen.findByText(/As fontes mudaram/i);
    await waitFor(() =>
      expect(screen.getByRole("button", { name: /Aprovar e Congelar Snapshot/i })).toBeEnabled()
    );
    expect(input.value).toBe("Minha justificativa");
  });

  it("mostra o erro e mantém a justificativa quando a API lança exceção (HTTP 500)", async () => {
    h.api.approveStage.mockRejectedValueOnce(new Error("HTTP 500: falha interna"));
    render(<App />);
    await openDecisionRoom();

    const input = screen.getByPlaceholderText(/Justificativa curta/i) as HTMLInputElement;
    fireEvent.change(input, { target: { value: "Outra justificativa" } });
    fireEvent.click(screen.getByRole("button", { name: /Aprovar e Congelar Snapshot/i }));

    await screen.findByText(/HTTP 500/i);
    expect(input.value).toBe("Outra justificativa");
  });
});
