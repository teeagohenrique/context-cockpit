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

    await waitFor(() => expect(tests.value).toBe(""));
  });
});
