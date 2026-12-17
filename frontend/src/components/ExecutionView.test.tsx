import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { I18nProvider } from "../contexts/I18nContext";
import { ExecutionView } from "./ExecutionView";
import type { MissionEnvelope, MissionExecutionRecord } from "../types";

const mocks = vi.hoisted(() => ({
  listEnvelopes: vi.fn(),
  listProjectExecutions: vi.fn(),
  getExecution: vi.fn(),
  authorizeEnvelope: vi.fn(),
  executeEnvelope: vi.fn(),
  reconcileExecutions: vi.fn(),
  getExecutionIntegration: vi.fn(),
  integrateExecution: vi.fn(),
  reconcileExecutionIntegration: vi.fn(),
  getExecutionFeedbackDraft: vi.fn(),
  recordExecutionFeedback: vi.fn(),
  listDecisions: vi.fn(),
}));

vi.mock("../api", () => ({
  api: mocks,
}));

const envValidated: MissionEnvelope = {
  id: "env_val_1",
  mission_id: "msn_1",
  envelope_version: 1,
  supersedes_envelope_id: null,
  goal_id: "goal_3",
  project_id: "prj_1",
  base_ref: "HEAD",
  objective: "Validar alteração em src/app.py",
  package_id: null,
  context_hash: "sha256:ctx",
  decision_ids: [],
  check_rule_refs: [],
  assumptions: [],
  planning_verdict: "valid",
  knowledge_refs: [],
  allowed_read_paths: ["src"],
  allowed_write_paths: ["src"],
  forbidden_paths: [".git"],
  resource_budget: {},
  retry_budget: 1,
  acceptance_criteria: ["pytest pass"],
  required_checks: [],
  expected_evidence: [],
  stop_conditions: [],
  replan_rationale: null,
  status: "validated",
  authorized_by: null,
  authorized_at: null,
  authorization_ref: null,
  envelope_hash: "sha256:env1",
  created_at: "2026-12-16T10:00:00+00:00",
  updated_at: "2026-12-16T10:00:00+00:00",
};

const envAuthorized: MissionEnvelope = {
  ...envValidated,
  id: "env_auth_1",
  status: "authorized",
  authorized_by: "lead",
  authorization_ref: "dec_1",
};

const completedExec: MissionExecutionRecord = {
  id: "exe_ok_1",
  project_id: "prj_1",
  mission_id: "msn_1",
  envelope_id: "env_auth_1",
  base_commit_sha: "abc1234",
  result_state_hash: "sha256:state789",
  termination_state: "termination_confirmed",
  exit_code: 0,
  stdout: "OK\n",
  stderr: "",
  output_truncated: false,
  timed_out: false,
  scope_allowed: true,
  patch_discarded: false,
  diff_text: "--- a/src/app.py\n+++ b/src/app.py\n@@ -1 +1 @@\n+print('ok')",
  violations: [],
  check_results: [
    {
      executable: "python.exe",
      argv: ["-m", "pytest"],
      exit_code: 0,
      stdout: "1 passed",
      stderr: "",
      passed: true,
      result_state_hash: "sha256:state789",
    },
  ],
  evidence_ids: ["evd_1"],
  final_status: "completed",
  error_message: "",
  started_at: "2026-12-16T10:00:00+00:00",
  finished_at: "2026-12-16T10:00:05+00:00",
};

const discardedExec: MissionExecutionRecord = {
  ...completedExec,
  id: "exe_fail_1",
  result_state_hash: "",
  termination_state: "termination_confirmed",
  exit_code: 0,
  scope_allowed: false,
  patch_discarded: true,
  diff_text: "",
  violations: [{ rel_path: "README.md", reason: "forbidden_paths" }],
  evidence_ids: [],
  final_status: "interrupted",
  error_message: "Violação de escopo",
};

function renderView() {
  return render(
    <I18nProvider>
      <ExecutionView projectId="prj_1" />
    </I18nProvider>
  );
}

describe("ExecutionView", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mocks.listEnvelopes.mockResolvedValue([envValidated, envAuthorized]);
    mocks.listProjectExecutions.mockResolvedValue([completedExec, discardedExec]);
    mocks.getExecution.mockImplementation(async (id: string) =>
      id === "exe_fail_1" ? discardedExec : completedExec
    );
    mocks.authorizeEnvelope.mockResolvedValue({ ...envValidated, status: "authorized" });
    mocks.executeEnvelope.mockResolvedValue(completedExec);
    mocks.reconcileExecutions.mockResolvedValue([discardedExec]);
    mocks.getExecutionIntegration.mockResolvedValue({ integration: null, events: [] });
    mocks.integrateExecution.mockResolvedValue({
      integration: {
        id: "wsi_1",
        execution_id: "exe_ok_1",
        project_id: "prj_1",
        envelope_id: "env_auth_1",
        status: "applied",
        patch_hash: "sha256:p",
        expected_base_commit_sha: "abc1234",
        observed_head_sha: "abc1234",
        target_paths: ["src/app.py"],
        decided_by: "lead",
        decision_ref: null,
        rationale: "Aprovado",
        error_message: "",
        created_at: "2026-12-16T10:05:00+00:00",
        updated_at: "2026-12-16T10:05:00+00:00",
      },
      events: [
        {
          seq: 1,
          id: "wie_1",
          integration_id: "wsi_1",
          execution_id: "exe_ok_1",
          action: "applied_to_working_tree",
          from_status: "applying",
          to_status: "applied",
          actor: "lead",
          decision_ref: null,
          rationale: "Aprovado",
          observed_head_sha: "abc1234",
          recorded_at: "2026-12-16T10:05:00+00:00",
        },
      ],
    });
    mocks.getExecutionFeedbackDraft.mockResolvedValue({
      execution_id: "exe_ok_1",
      project_id: "prj_1",
      mission_id: "msn_1",
      envelope_id: "env_auth_1",
      memory_type: "lesson_learned",
      title: "[completed/applied] Atualizar app",
      summary: "Execução concluída com evidência real.",
      origin_kind: "mission_execution",
      origin_ref: "exe_ok_1",
      applicability_scope: ["src"],
      tags: ["operational_feedback"],
      evidence_ids: ["evd_1"],
      transient_env_failure: false,
      execution_status: "completed",
      integration_status: "applied",
    });
    mocks.recordExecutionFeedback.mockResolvedValue({
      id: "mem_fb_1",
      validity_status: "candidate",
      review_state: "unreviewed",
    });
  });

  it("exibe envelopes, execuções, result_state_hash, banner de patch isolado e violações", async () => {
    renderView();

    expect(await screen.findByText("exe_ok_1")).toBeInTheDocument();
    expect(await screen.findByText("sha256:state789")).toBeInTheDocument();
    expect(
      screen.getByText(/Patch isolado — não aplicado automaticamente ao repositório principal/i)
    ).toBeInTheDocument();
    expect(screen.getByText(/Conclusão Técnica != Aceitação Humana/i)).toBeInTheDocument();

    // Seleciona execução com patch descartado e violação
    fireEvent.click(screen.getByRole("button", { name: /exe_fail_1/i }));
    expect(await screen.findByText(/README\.md: forbidden_paths/i)).toBeInTheDocument();
    expect(
      screen.getByText(/Patch descartado integralmente por falha, violação de escopo/i)
    ).toBeInTheDocument();
  });

  it("executa autorização humana e exibe erro 409 inline", async () => {
    mocks.authorizeEnvelope.mockRejectedValueOnce(
      new Error('HTTP 409: {"detail": "Decisão autorizadora dec_bad não está APPROVED."}')
    );

    renderView();
    await screen.findByText("exe_ok_1");

    fireEvent.click(screen.getByRole("button", { name: /env_val_1/i }));
    fireEvent.change(screen.getByPlaceholderText(/Decisão rastreável/i), {
      target: { value: "dec_bad" },
    });
    fireEvent.change(screen.getByPlaceholderText(/Autorizador/i), {
      target: { value: "lead" },
    });
    fireEvent.change(screen.getByPlaceholderText(/Justificativa da autorização/i), {
      target: { value: "Aprovado" },
    });
    fireEvent.click(screen.getByRole("button", { name: /Autorizar execução/i }));

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent(/não está APPROVED/i);
  });

  it("trata HTTP 503 no despacho (Harness desligado) e permite despacho bem-sucedido + reconciliação", async () => {
    mocks.executeEnvelope.mockRejectedValueOnce(
      new Error('HTTP 503: {"detail": "AppContainer harness is disabled"}')
    );

    renderView();
    await screen.findByText("exe_ok_1");

    fireEvent.click(screen.getByRole("button", { name: /env_auth_1/i }));
    fireEvent.change(screen.getByPlaceholderText(/Caminho do repositório Git/i), {
      target: { value: "C:/repo" },
    });
    fireEvent.click(screen.getByRole("button", { name: /Executar no Harness/i }));

    const alert503 = await screen.findByRole("alert");
    expect(alert503).toHaveTextContent(/COCKPIT_HARNESS_ENABLED=1/i);

    // Segunda tentativa bem-sucedida
    fireEvent.click(screen.getByRole("button", { name: /Executar no Harness/i }));
    await waitFor(() =>
      expect(mocks.executeEnvelope).toHaveBeenLastCalledWith(
        "env_auth_1",
        expect.objectContaining({ repo_root: "C:/repo", python_args: ["-c", "pass"] })
      )
    );

    // Reconciliação
    fireEvent.click(screen.getByRole("button", { name: /Reconciliar abandonadas/i }));
    expect(await screen.findByRole("status")).toHaveTextContent(/Reconciliação concluída: 1/i);
  });

  it("permite decidir integração governada (aceitar/reter/rejeitar) e exibe ledger", async () => {
    renderView();
    await screen.findByText("exe_ok_1");

    fireEvent.change(screen.getByPlaceholderText(/Decisor humano/i), {
      target: { value: "lead" },
    });
    fireEvent.change(screen.getByPlaceholderText(/Justificativa obrigatória da decisão/i), {
      target: { value: "Aprovado" },
    });
    fireEvent.change(screen.getByPlaceholderText(/Caminho do repositório principal/i), {
      target: { value: "C:/repo" },
    });
    fireEvent.click(screen.getByRole("button", { name: /Aceitar e aplicar patch/i }));

    await waitFor(() =>
      expect(mocks.integrateExecution).toHaveBeenCalledWith(
        "exe_ok_1",
        expect.objectContaining({
          action: "accept_and_apply",
          decided_by: "lead",
          repo_root: "C:/repo",
        })
      )
    );
    expect(
      await screen.findByText(/Aplicado na working tree \(APPLIED — sem commit\)/i)
    ).toBeInTheDocument();
    expect(await screen.findByText(/#1 applied_to_working_tree/i)).toBeInTheDocument();
  });

  it("carrega rascunho de aprendizado 4A, registra CANDIDATE e exibe erro 409 inline", async () => {
    renderView();
    await screen.findByText("exe_ok_1");

    fireEvent.click(screen.getByRole("button", { name: /Carregar rascunho/i }));
    expect(await screen.findByDisplayValue("[completed/applied] Atualizar app")).toBeInTheDocument();

    fireEvent.change(screen.getByPlaceholderText(/Autor do aprendizado/i), {
      target: { value: "lead" },
    });
    fireEvent.click(screen.getByRole("button", { name: /Registrar como Candidato/i }));

    await waitFor(() =>
      expect(mocks.recordExecutionFeedback).toHaveBeenCalledWith(
        "exe_ok_1",
        expect.objectContaining({
          author: "lead",
          memory_type: "lesson_learned",
        })
      )
    );
    expect(await screen.findByRole("status")).toHaveTextContent(/mem_fb_1/i);

    // Erro 409 inline em duplicidade
    mocks.recordExecutionFeedback.mockRejectedValueOnce(
      new Error('HTTP 409: {"detail": "Candidato equivalente já registrado."}')
    );
    fireEvent.click(screen.getByRole("button", { name: /Carregar rascunho/i }));
    await screen.findByDisplayValue("[completed/applied] Atualizar app");
    fireEvent.click(screen.getByRole("button", { name: /Registrar como Candidato/i }));
    expect(await screen.findByRole("alert")).toHaveTextContent(/Candidato equivalente/i);
  });

  it("pré-preenche repo_root a partir de projectSourceRoot mantendo edição manual", async () => {
    mocks.listEnvelopes.mockResolvedValue([{ ...envValidated, status: "authorized", authorized_by: "lead" }]);
    render(
      <I18nProvider>
        <ExecutionView projectId="prj_1" projectSourceRoot={"C:\\repo\\piloto"} />
      </I18nProvider>
    );

    const repoInput = (await screen.findByPlaceholderText(
      /Caminho do repositório Git/i
    )) as HTMLInputElement;
    expect(repoInput.value).toBe("C:\\repo\\piloto");
    expect(screen.getAllByText(/Preenchido com source_root do projeto/i).length).toBeGreaterThan(0);

    fireEvent.change(repoInput, { target: { value: "C:\\repo\\outro" } });
    expect(repoInput.value).toBe("C:\\repo\\outro");
  });

  it("sugere apenas decisões aprovadas do mesmo projeto sem aprovar automaticamente", async () => {
    mocks.listDecisions.mockResolvedValue([
      {
        id: "dec_ok_p1",
        project_id: "prj_1",
        statement: "Decisão válida P1",
        rationale: "Segurança",
        lifecycle_state: "approved",
      },
      {
        id: "dec_rev_p1",
        project_id: "prj_1",
        statement: "Decisão revogada P1",
        rationale: "Obsoleta",
        lifecycle_state: "revoked",
      },
      {
        id: "dec_other_p2",
        project_id: "prj_2",
        statement: "Decisão outro projeto",
        rationale: "Isolada",
        lifecycle_state: "approved",
      },
    ]);

    renderView();
    const picker = (await screen.findByLabelText(
      /Decisões aprovadas do projeto/i
    )) as HTMLSelectElement;

    expect(picker.value).toBe("");
    expect(mocks.authorizeEnvelope).not.toHaveBeenCalled();

    const optionsText = Array.from(picker.options).map((o) => o.textContent);
    expect(optionsText.some((t) => t?.includes("dec_ok_p1"))).toBe(true);
    expect(optionsText.some((t) => t?.includes("dec_rev_p1"))).toBe(false);
    expect(optionsText.some((t) => t?.includes("dec_other_p2"))).toBe(false);

    fireEvent.change(picker, { target: { value: "dec_ok_p1" } });
    const authInput = screen.getByPlaceholderText(/Decisão rastreável/i) as HTMLInputElement;
    expect(authInput.value).toBe("dec_ok_p1");
    expect(mocks.authorizeEnvelope).not.toHaveBeenCalled();
  });

  it("oferece atalho contextual para Memória após registrar feedback", async () => {
    const onOpenMemory = vi.fn();
    render(
      <I18nProvider>
        <ExecutionView projectId="prj_1" onOpenMemory={onOpenMemory} />
      </I18nProvider>
    );
    await screen.findByText("exe_ok_1");

    fireEvent.click(screen.getByRole("button", { name: /Carregar rascunho/i }));
    await screen.findByDisplayValue("[completed/applied] Atualizar app");
    fireEvent.change(screen.getByPlaceholderText(/Autor do aprendizado/i), {
      target: { value: "lead" },
    });
    fireEvent.click(screen.getByRole("button", { name: /Registrar como Candidato/i }));

    const openBtn = await screen.findByRole("button", { name: /Abrir na Memória de Engenharia/i });
    fireEvent.click(openBtn);
    expect(onOpenMemory).toHaveBeenCalledWith("mem_fb_1");
  });
});
