import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { I18nProvider } from "../contexts/I18nContext";
import { PlanningView } from "./PlanningView";
import type { GoalPlan, MissionEnvelope, MissionEnvelopeTransition } from "../types";

const mocks = vi.hoisted(() => ({
  listPlans: vi.fn(),
  createPlan: vi.fn(),
  listEnvelopes: vi.fn(),
  listEnvelopeTransitions: vi.fn(),
  validateEnvelope: vi.fn(),
  replanStep: vi.fn(),
}));

vi.mock("../api", () => ({
  api: mocks,
}));

const samplePlan: GoalPlan = {
  id: "pln_1",
  project_id: "prj_1",
  goal_id: "goal_auth",
  objective: "Refatorar camada de autenticação",
  package_id: null,
  planning_verdict: "adjusted",
  verdict_reason: "Escopo ajustado para preservar módulo legado.",
  budget: {
    max_missions_per_goal: 4,
    max_total_retries_per_goal: 2,
    missions_created_count: 2,
    retries_used_count: 0,
  },
  status: "planned",
  steps: [
    {
      id: "gps_1",
      plan_id: "pln_1",
      step_order: 0,
      step_key: "step_api",
      mission_id: "msn_1",
      envelope_id: "env_1",
      depends_on_mission_ids: [],
      status: "draft",
    },
    {
      id: "gps_2",
      plan_id: "pln_1",
      step_order: 1,
      step_key: "step_ui",
      mission_id: "msn_2",
      envelope_id: "env_2",
      depends_on_mission_ids: ["msn_1"],
      status: "draft",
    },
  ],
  created_at: "2026-12-16T10:00:00+00:00",
  updated_at: "2026-12-16T10:00:00+00:00",
};

const envDraft: MissionEnvelope = {
  id: "env_1",
  mission_id: "msn_1",
  envelope_version: 1,
  supersedes_envelope_id: null,
  goal_id: "goal_auth",
  project_id: "prj_1",
  base_ref: "HEAD",
  objective: "Ajustar rotas L2",
  package_id: null,
  context_hash: "sha256:ctx",
  decision_ids: [],
  check_rule_refs: [],
  assumptions: ["[hypothesis] Cache pode reduzir latência"],
  planning_verdict: "adjusted",
  knowledge_refs: ["[verified_fact] Rota L2 exige 404 fail-closed"],
  allowed_read_paths: ["src/cockpit"],
  allowed_write_paths: ["src/cockpit/api"],
  forbidden_paths: [".git"],
  resource_budget: {},
  retry_budget: 1,
  acceptance_criteria: ["pytest pass"],
  required_checks: [],
  expected_evidence: [],
  stop_conditions: [],
  replan_rationale: null,
  status: "draft",
  authorized_by: null,
  authorized_at: null,
  authorization_ref: null,
  envelope_hash: "sha256:env1",
  created_at: "2026-12-16T10:00:00+00:00",
  updated_at: "2026-12-16T10:00:00+00:00",
};

const envValidated: MissionEnvelope = {
  ...envDraft,
  id: "env_2",
  mission_id: "msn_2",
  status: "validated",
  envelope_hash: "sha256:env2",
};

const sampleTransitions: MissionEnvelopeTransition[] = [
  {
    seq: 1,
    id: "met_1",
    envelope_id: "env_1",
    from_status: null,
    to_status: "draft",
    actor: "planner",
    decision_ref: null,
    reason: "Envelope criado em DRAFT.",
    recorded_at: "2026-12-16T10:00:00+00:00",
  },
];

function renderView() {
  return render(
    <I18nProvider>
      <PlanningView projectId="prj_1" />
    </I18nProvider>
  );
}

describe("PlanningView", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mocks.listPlans.mockResolvedValue([samplePlan]);
    mocks.listEnvelopes.mockResolvedValue([envDraft, envValidated]);
    mocks.listEnvelopeTransitions.mockResolvedValue(sampleTransitions);
    mocks.validateEnvelope.mockResolvedValue({ ...envDraft, status: "validated" });
    mocks.replanStep.mockResolvedValue({ plan: samplePlan, envelope: envDraft });
  });

  it("exibe planos com verdict_reason, GoalBudget, DAG, knowledge_refs vs assumptions e transições", async () => {
    renderView();

    expect(
      await screen.findByRole("heading", { name: "Refatorar camada de autenticação" })
    ).toBeInTheDocument();
    expect(screen.getAllByText(/Escopo ajustado para preservar módulo legado\./i).length).toBeGreaterThan(0);
    expect(screen.getByText(/Missões \(usadas \/ limite\): 2\/4/i)).toBeInTheDocument();
    expect(screen.getByText(/Retentativas \(usadas \/ limite\): 0\/2/i)).toBeInTheDocument();
    expect(screen.getByText(/Depende de: msn_1/i)).toBeInTheDocument();

    expect(await screen.findByText("[verified_fact] Rota L2 exige 404 fail-closed")).toBeInTheDocument();
    expect(screen.getByText("[hypothesis] Cache pode reduzir latência")).toBeInTheDocument();

    await waitFor(() => expect(mocks.listEnvelopeTransitions).toHaveBeenCalledWith("env_1"));
    expect(await screen.findByText(/Envelope criado em DRAFT\./i)).toBeInTheDocument();

    // Não expõe botões de autorização nem execução na L2
    expect(screen.queryByRole("button", { name: /Autorizar/i })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Executar/i })).not.toBeInTheDocument();
  });

  it("executa validação de envelope (DRAFT -> VALIDATED)", async () => {
    renderView();
    await screen.findByRole("heading", { name: "Refatorar camada de autenticação" });

    fireEvent.click(
      await screen.findByRole("button", { name: /Validar envelope \(DRAFT -> VALIDATED\)/i })
    );

    await waitFor(() => expect(mocks.validateEnvelope).toHaveBeenCalledWith("env_1", "validator"));
  });

  it("permite replanejar etapa validada e exibe erro 409 inline quando GoalBudget esgotar", async () => {
    mocks.replanStep.mockRejectedValueOnce(
      new Error('HTTP 409: {"detail": "GoalBudget de retentativas esgotado para este objetivo."}')
    );

    renderView();
    await screen.findByRole("heading", { name: "Refatorar camada de autenticação" });

    // Seleciona a etapa 2 cujo envelope está em VALIDATED
    fireEvent.click(screen.getByRole("button", { name: /#2 step_ui/i }));

    fireEvent.change(screen.getByPlaceholderText(/Justificativa obrigatória do replanejamento/i), {
      target: { value: "Ajustar critérios" },
    });
    fireEvent.click(screen.getByRole("button", { name: /Replanejar etapa/i }));

    await waitFor(() =>
      expect(mocks.replanStep).toHaveBeenCalledWith(
        "pln_1",
        "gps_2",
        expect.objectContaining({ replan_rationale: "Ajustar critérios" })
      )
    );
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent(/GoalBudget de retentativas esgotado/i);
  });
});
