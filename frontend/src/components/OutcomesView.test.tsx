import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { OutcomesView } from "./OutcomesView";
import type { PackageRecord } from "../types";

const pkg: PackageRecord = {
  id: "pkg_1",
  stage_id: "stg_1",
  version: 1,
  route: "focus",
  budget_limit: 1200,
  estimated_tokens: 450,
  estimator: "chars-div-4-v1",
  precision: "estimated",
  status: "approved",
  snapshot: {},
  markdown_render: "# Pacote",
  content_hash: "sha256:abc",
  approved_by: "human",
  approved_at: "2026-12-11T10:00:00+00:00",
  approval_rationale: "ok",
  overrides: [],
  created_at: "2026-12-11T10:00:00+00:00",
};

type RecordOutcomeFn = Parameters<typeof OutcomesView>[0]["onRecordOutcome"];

function renderView(onRecordOutcome: RecordOutcomeFn) {
  render(
    <OutcomesView
      activePackage={pkg}
      outcomes={[]}
      metrics={null}
      onRecordOutcome={onRecordOutcome}
    />
  );
  const tests = screen.getByPlaceholderText(/Resumo de testes/i) as HTMLInputElement;
  fireEvent.change(tests, { target: { value: "18 passed" } });
  return tests;
}

describe("OutcomesView — formulário de resultado", () => {
  it("mantém os campos quando o registro falha (onRecordOutcome resolve false)", async () => {
    const onRecordOutcome = vi.fn<RecordOutcomeFn>().mockResolvedValue(false);
    const tests = renderView(onRecordOutcome);

    fireEvent.click(screen.getByRole("button", { name: /Salvar Resultado/i }));

    await waitFor(() => expect(onRecordOutcome).toHaveBeenCalledTimes(1));
    expect(tests.value).toBe("18 passed");
  });

  it("limpa os campos quando o registro tem sucesso (onRecordOutcome resolve true)", async () => {
    const onRecordOutcome = vi.fn<RecordOutcomeFn>().mockResolvedValue(true);
    const tests = renderView(onRecordOutcome);

    fireEvent.click(screen.getByRole("button", { name: /Salvar Resultado/i }));

    await waitFor(() => expect(onRecordOutcome).toHaveBeenCalledTimes(1));
    expect(tests.value).toBe("");
  });

  it("exibe cascata condicional somente quando marca 'Não, faltou contexto' e envia categorias", async () => {
    const onRecordOutcome = vi.fn<RecordOutcomeFn>().mockResolvedValue(true);
    render(
      <OutcomesView
        activePackage={pkg}
        outcomes={[]}
        metrics={{
          efficiency: {
            packages_approved: 1,
            avg_package_estimated_tokens: 450,
            measured_outcomes_count: 0,
            avg_harness_actual_tokens: null,
            total_human_overrides: 0,
          },
          sufficiency: {
            outcomes_recorded: 1,
            success_count: 1,
            partial_count: 0,
            missing_context_reports: 0,
            unnecessary_context_reports: 0,
            sufficient_count: 0,
            insufficient_count: 0,
            not_assessed_count: 1,
            assessed_count: 0,
            sufficiency_rate_pct: null,
          },
          governance: {
            total_context_items: 4,
            review_required_items: 0,
            pending_items: 1,
            conflicts_count: 0,
            total_decisions: 2,
            total_evidence: 1,
          },
        }}
        onRecordOutcome={onRecordOutcome}
      />
    );

    expect(screen.getByText(/Ainda sem avaliações de suficiência/i)).toBeInTheDocument();
    expect(screen.queryByText(/O que fez falta\?/i)).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: /Não, faltou contexto/i }));
    expect(screen.getByText(/O que fez falta\?/i)).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: /Arquivo ou schema/i }));
    fireEvent.click(screen.getByRole("button", { name: /Salvar Resultado/i }));

    await waitFor(() => expect(onRecordOutcome).toHaveBeenCalledTimes(1));
    expect(onRecordOutcome).toHaveBeenCalledWith(
      expect.objectContaining({
        context_sufficiency: "insufficient",
        missing_context_categories: ["file_or_schema"],
      })
    );
  });
});
