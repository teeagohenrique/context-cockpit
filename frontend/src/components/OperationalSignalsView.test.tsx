import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { I18nProvider } from "../contexts/I18nContext";
import { OperationalSignalsView } from "./OperationalSignalsView";
import type { ProjectSignalsReport } from "../types";

const mocks = vi.hoisted(() => ({
  getProjectSignals: vi.fn(),
  decideRecommendation: vi.fn(),
}));

vi.mock("../api", () => ({
  api: mocks,
}));

const reportWithPlanRec: ProjectSignalsReport = {
  project_id: "prj_1",
  coverage: {
    decisions_evaluated: 1,
    memories_evaluated: 0,
    plans_evaluated: 0,
    envelopes_evaluated: 1,
    executions_evaluated: 1,
    integrations_evaluated: 0,
    snapshots_evaluated: 0,
  },
  signals: [
    {
      signal_id: "sig_1",
      signal_code: "execution_failures_or_scope_violations",
      category: "required_work",
      severity: "high",
      title: "Falhas de execução ou violações de contenção",
      explanation: "Execução interrompida por violação de escopo.",
      frequency: 1,
      recurrence: 1,
      impact: "Patch descartado",
      confidence: "factual",
      related_ids: ["exe_1"],
    },
  ],
  recommendations: [
    {
      recommendation_key: "rec_1",
      signal_id: "sig_1",
      signal_code: "execution_failures_or_scope_violations",
      action_kind: "create_draft_plan",
      proposed_title: "Plano corretivo para execuções falhas",
      proposed_objective: "Corrigir causa raiz",
      proposed_steps: [],
      target_area: "planning",
      related_ids: ["exe_1"],
      current_decision: null,
      decided_by: null,
      decision_rationale: null,
      created_plan_id: null,
      decided_at: null,
    },
  ],
  decision_history: [],
};

const cleanReport: ProjectSignalsReport = {
  project_id: "prj_1",
  coverage: {
    decisions_evaluated: 1,
    executions_evaluated: 1,
  },
  signals: [
    {
      signal_id: "sig_clean",
      signal_code: "no_work_needed",
      category: "no_work_needed",
      severity: "info",
      title: "Nenhuma pendência operacional detectada no escopo avaliado",
      explanation: "Escopo avaliado sem pendências.",
      frequency: 0,
      recurrence: 0,
      impact: "Sem trabalho corretivo obrigatório identificado neste recorte.",
      confidence: "factual",
      related_ids: [],
    },
  ],
  recommendations: [],
  decision_history: [],
};

describe("OperationalSignalsView", () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it("renderiza estado no_work_needed quando não há recomendações", async () => {
    mocks.getProjectSignals.mockResolvedValue(cleanReport);

    render(
      <I18nProvider>
        <OperationalSignalsView projectId="prj_1" />
      </I18nProvider>
    );

    await waitFor(() => {
      expect(screen.getByText(/Sem trabalho pendente \(no_work_needed\)/i)).toBeTruthy();
      expect(screen.getByText(/Nenhuma ação recomendada para este recorte/i)).toBeTruthy();
    });
  });

  it("permite modificar e aceitar recomendação enviando decisão e recarregando relatório", async () => {
    const updatedReport: ProjectSignalsReport = {
      ...reportWithPlanRec,
      recommendations: [
        {
          ...reportWithPlanRec.recommendations[0],
          current_decision: "modified_and_accepted",
          decided_by: "lead",
          decision_rationale: "Criar DRAFT",
          created_plan_id: "pln_draft_1",
        },
      ],
    };

    mocks.getProjectSignals
      .mockResolvedValueOnce(reportWithPlanRec)
      .mockResolvedValueOnce(updatedReport);
    mocks.decideRecommendation.mockResolvedValue({
      id: "ord_1",
      project_id: "prj_1",
      recommendation_key: "rec_1",
      action_kind: "create_draft_plan",
      decision: "modified_and_accepted",
      actor: "lead",
      rationale: "Criar DRAFT",
      modifications: { objective: "Objetivo ajustado" },
      created_plan_id: "pln_draft_1",
      related_ids: ["exe_1"],
      recorded_at: "2026-12-16T12:00:00+00:00",
    });

    render(
      <I18nProvider>
        <OperationalSignalsView projectId="prj_1" />
      </I18nProvider>
    );

    await waitFor(() => {
      expect(screen.getByText(/Falhas de execução ou violações de contenção/i)).toBeTruthy();
    });

    fireEvent.change(screen.getByPlaceholderText(/ex\.: lead/i), {
      target: { value: "lead" },
    });
    fireEvent.change(screen.getByPlaceholderText(/Explique o motivo da decisão/i), {
      target: { value: "Criar DRAFT" },
    });
    fireEvent.change(screen.getByPlaceholderText(/Corrigir causa raiz/i), {
      target: { value: "Objetivo ajustado" },
    });
    fireEvent.click(screen.getByRole("button", { name: /Modificar e aceitar/i }));

    await waitFor(() => {
      expect(mocks.decideRecommendation).toHaveBeenCalledWith("prj_1", "rec_1", {
        decision: "modified_and_accepted",
        actor: "lead",
        rationale: "Criar DRAFT",
        modifications: { objective: "Objetivo ajustado" },
      });
      expect(screen.getByText(/pln_draft_1/)).toBeTruthy();
    });
  });

  it("exibe erro inline role=alert quando a decisão falha", async () => {
    mocks.getProjectSignals.mockResolvedValue(reportWithPlanRec);
    mocks.decideRecommendation.mockRejectedValue(new Error("Recomendação já possui decisão terminal"));

    render(
      <I18nProvider>
        <OperationalSignalsView projectId="prj_1" />
      </I18nProvider>
    );

    await waitFor(() => {
      expect(screen.getByText(/Plano corretivo/i)).toBeTruthy();
    });

    fireEvent.change(screen.getByPlaceholderText(/ex\.: lead/i), {
      target: { value: "lead" },
    });
    fireEvent.change(screen.getByPlaceholderText(/Explique o motivo da decisão/i), {
      target: { value: "Rejeitar" },
    });
    fireEvent.click(screen.getByRole("button", { name: /^Rejeitar$/i }));

    await waitFor(() => {
      const alert = screen.getByRole("alert");
      expect(alert.textContent).toContain("decisão terminal");
    });
  });
});
