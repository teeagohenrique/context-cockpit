import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { DecisionRoomView, generateApprovalIdempotencyKey } from "./DecisionRoomView";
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

describe("DecisionRoomView — geração criptográfica de Idempotency-Key", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("usa crypto.randomUUID() como caminho principal com prefixo apr_", () => {
    const randomUUID = vi.fn().mockReturnValue("11111111-2222-4333-8444-555555555555");
    vi.stubGlobal("crypto", { randomUUID });

    const key = generateApprovalIdempotencyKey();

    expect(randomUUID).toHaveBeenCalledTimes(1);
    expect(key).toBe("apr_11111111-2222-4333-8444-555555555555");
  });

  it("usa crypto.getRandomValues() em hex como fallback sem chamar Math.random()", () => {
    const mathRandomSpy = vi.spyOn(Math, "random");
    const getRandomValues = vi.fn((arr: Uint8Array) => {
      for (let i = 0; i < arr.length; i += 1) arr[i] = i;
      return arr;
    });
    vi.stubGlobal("crypto", { getRandomValues });

    const key = generateApprovalIdempotencyKey();

    expect(getRandomValues).toHaveBeenCalledTimes(1);
    expect(mathRandomSpy).not.toHaveBeenCalled();
    expect(key).toBe("apr_000102030405060708090a0b0c0d0e0f");
  });

  it("falha explicitamente quando nenhuma fonte criptográfica está disponível", () => {
    vi.stubGlobal("crypto", undefined);

    expect(() => generateApprovalIdempotencyKey()).toThrow(
      /Fonte criptográfica indisponível/i
    );
  });

  it("envia Idempotency-Key criptográfica no fluxo de aprovação e preserva a mesma chave em retry", async () => {
    const mathRandomSpy = vi.spyOn(Math, "random");
    const onApprove = vi.fn<ApproveFn>().mockResolvedValueOnce(false).mockResolvedValueOnce(true);
    renderRoom(onApprove);

    fireEvent.click(approveButton());
    await waitFor(() => expect(onApprove).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(approveButton()).toBeEnabled());

    fireEvent.click(approveButton());
    await waitFor(() => expect(onApprove).toHaveBeenCalledTimes(2));

    const firstKey = onApprove.mock.calls[0][3];
    const secondKey = onApprove.mock.calls[1][3];
    expect(firstKey).toMatch(/^apr_[0-9a-f-]+$/i);
    expect(secondKey).toBe(firstKey);
    expect(mathRandomSpy).not.toHaveBeenCalled();
  });
});
