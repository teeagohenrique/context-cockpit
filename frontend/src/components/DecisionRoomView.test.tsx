import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { DecisionRoomView } from "./DecisionRoomView";
import type { CompiledRouteResult } from "../types";

function makeRoute(
  route: "focus" | "coverage",
  canApprove: boolean,
  fingerprint: string
): CompiledRouteResult {
  return {
    route,
    status: canApprove ? "ok" : "conflict",
    can_approve: canApprove,
    budget_limit: 1200,
    fixed_tokens: 120,
    required_tokens: 200,
    available_tokens: 880,
    estimated_tokens: 450,
    estimator: "chars-div-4-v1",
    precision: "estimated",
    candidates: [],
    warnings: [],
    blocking_reasons: canApprove ? [] : ["Bloqueio ativo na rota."],
    snapshot: {},
    markdown_render: "# Pacote",
    content_hash: `sha256:hash-${route}`,
    compilation_fingerprint: fingerprint,
  };
}

describe("DecisionRoomView", () => {
  it("disables approval when selected route has can_approve=false and enables when switching to valid route", async () => {
    const onApprove = vi.fn().mockResolvedValue(undefined);
    render(
      <DecisionRoomView
        focus={makeRoute("focus", false, "sha256:fp-focus")}
        coverage={makeRoute("coverage", true, "sha256:fp-coverage")}
        budgetLimit={1200}
        overrides={{}}
        onBudgetChange={vi.fn()}
        onToggleOverride={vi.fn()}
        onApprove={onApprove}
      />
    );

    const input = screen.getByPlaceholderText(/Justificativa curta/i);
    fireEvent.change(input, { target: { value: "Rota validada pelo humano" } });

    // Foco (padrão) está bloqueada -> botão desabilitado
    const blockedBtn = screen.getByRole("button", { name: /Aprovação bloqueada/i });
    expect(blockedBtn).toBeDisabled();

    // Seleciona Cobertura (can_approve=true) -> botão habilitado
    fireEvent.click(screen.getByText(/Rota de Cobertura/i));
    const approveBtn = screen.getByRole("button", { name: /Aprovar e Congelar Snapshot/i });
    expect(approveBtn).toBeEnabled();

    fireEvent.click(approveBtn);
    await waitFor(() => {
      expect(onApprove).toHaveBeenCalledTimes(1);
      expect(input).toHaveValue("");
    });
    expect(onApprove).toHaveBeenCalledWith(
      "coverage",
      "Rota validada pelo humano",
      "sha256:fp-coverage",
      expect.stringContaining("apr_coverage_")
    );
  });

  it("enables approval for focus=true and disables when switching to coverage=false", () => {
    const onApprove = vi.fn().mockResolvedValue(undefined);
    render(
      <DecisionRoomView
        focus={makeRoute("focus", true, "sha256:fp-focus-ok")}
        coverage={makeRoute("coverage", false, "sha256:fp-coverage-bad")}
        budgetLimit={1200}
        overrides={{}}
        onBudgetChange={vi.fn()}
        onToggleOverride={vi.fn()}
        onApprove={onApprove}
      />
    );

    const input = screen.getByPlaceholderText(/Justificativa curta/i);
    fireEvent.change(input, { target: { value: "Foco suficiente para etapa" } });

    const approveBtn = screen.getByRole("button", { name: /Aprovar e Congelar Snapshot/i });
    expect(approveBtn).toBeEnabled();

    // Alterna para Cobertura (can_approve=false) -> botão desabilitado
    fireEvent.click(screen.getByText(/Rota de Cobertura/i));
    const blockedBtn = screen.getByRole("button", { name: /Aprovação bloqueada/i });
    expect(blockedBtn).toBeDisabled();
  });
});
