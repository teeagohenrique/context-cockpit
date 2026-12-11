import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { DecisionRoomView } from "./DecisionRoomView";
import type { CompiledRouteResult } from "../types";

function makeRoute(route: "focus" | "coverage"): CompiledRouteResult {
  return {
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
    candidates: [],
    warnings: [],
    blocking_reasons: [],
    snapshot: {},
    markdown_render: "# Pacote",
    content_hash: `sha256:hash-${route}`,
    compilation_fingerprint: `sha256:fp-${route}`,
  };
}

type ApproveFn = (
  route: "focus" | "coverage",
  rationale: string,
  expectedCompilationFingerprint: string,
  idempotencyKey: string
) => Promise<boolean>;

function renderRoom(onApprove: ApproveFn) {
  render(
    <DecisionRoomView
      focus={makeRoute("focus")}
      coverage={makeRoute("coverage")}
      budgetLimit={1200}
      overrides={{}}
      onBudgetChange={vi.fn()}
      onToggleOverride={vi.fn()}
      onApprove={onApprove}
    />
  );
  const input = screen.getByPlaceholderText(/Justificativa curta/i) as HTMLInputElement;
  fireEvent.change(input, { target: { value: "Minha justificativa" } });
  return input;
}

const approveButton = () => screen.getByRole("button", { name: /Aprovar e Congelar Snapshot/i });

describe("DecisionRoomView — justificativa após aprovação", () => {
  it("mantém a justificativa quando a aprovação falha (onApprove resolve false)", async () => {
    const onApprove = vi.fn<ApproveFn>().mockResolvedValue(false);
    const input = renderRoom(onApprove);

    fireEvent.click(approveButton());

    await waitFor(() => expect(onApprove).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(approveButton()).toBeEnabled());
    expect(input.value).toBe("Minha justificativa");
  });

  it("limpa a justificativa só quando a aprovação tem sucesso (onApprove resolve true)", async () => {
    const onApprove = vi.fn<ApproveFn>().mockResolvedValue(true);
    const input = renderRoom(onApprove);

    fireEvent.click(approveButton());

    await waitFor(() => expect(input.value).toBe(""));
  });

  it("mantém a justificativa e não deixa rejeição solta quando onApprove lança erro", async () => {
    const onApprove = vi.fn<ApproveFn>().mockRejectedValue(new Error("HTTP 500"));
    const input = renderRoom(onApprove);

    fireEvent.click(approveButton());

    await waitFor(() => expect(onApprove).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(approveButton()).toBeEnabled());
    expect(input.value).toBe("Minha justificativa");
  });
});
