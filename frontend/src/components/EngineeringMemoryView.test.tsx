import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { I18nProvider } from "../contexts/I18nContext";
import { EngineeringMemoryView } from "./EngineeringMemoryView";
import type { EngineeringMemory, MemoryEvent } from "../types";

const mocks = vi.hoisted(() => ({
  listMemories: vi.fn(),
  listMemoryEvents: vi.fn(),
  recordMemory: vi.fn(),
  reviewMemory: vi.fn(),
  markMemoryStale: vi.fn(),
  retireMemory: vi.fn(),
  supersedeMemory: vi.fn(),
}));

vi.mock("../api", () => ({
  api: mocks,
}));

const candMemory: EngineeringMemory = {
  id: "mem_cand_1",
  project_id: "prj_1",
  memory_type: "hypothesis",
  title: "Falha intermitente no runner",
  summary: "Possível timeout de rede transitório no ambiente.",
  origin_kind: "test_run",
  origin_ref: "run-99",
  author: "alice",
  mission_id: null,
  envelope_id: null,
  context_text: "",
  cause_text: "",
  fix_text: "",
  applicability_scope: ["src/cockpit/api"],
  tags: ["flaky"],
  evidence_ids: ["evd_1"],
  transient_env_failure: true,
  validity_status: "candidate",
  review_state: "unreviewed",
  reviewed_by: null,
  reviewed_at: null,
  review_rationale: null,
  supersedes_memory_id: null,
  version: 1,
  content_hash: "sha256:cand123",
  created_at: "2026-12-16T10:00:00+00:00",
  updated_at: "2026-12-16T10:00:00+00:00",
};

const activeMemory: EngineeringMemory = {
  ...candMemory,
  id: "mem_act_1",
  memory_type: "verified_fact",
  title: "Rota L2 exige 404 fail-closed",
  summary: "IDs inexistentes nunca retornam lista vazia.",
  transient_env_failure: false,
  validity_status: "active",
  review_state: "approved",
  reviewed_by: "lead",
  reviewed_at: "2026-12-16T11:00:00+00:00",
  review_rationale: "Conferido em testes.",
  content_hash: "sha256:act456",
};

const staleMemory: EngineeringMemory = {
  ...activeMemory,
  id: "mem_stale_1",
  title: "Regra antiga obsoleta",
  validity_status: "stale",
};

const sampleEvents: MemoryEvent[] = [
  {
    id: "mev_1",
    memory_id: "mem_cand_1",
    seq: 1,
    event_type: "recorded",
    from_validity: null,
    to_validity: "candidate",
    from_review: null,
    to_review: "unreviewed",
    actor: "alice",
    rationale: "Registro inicial.",
    recorded_at: "2026-12-16T10:00:00+00:00",
  },
];

function renderView() {
  return render(
    <I18nProvider>
      <EngineeringMemoryView projectId="prj_1" />
    </I18nProvider>
  );
}

describe("EngineeringMemoryView", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mocks.listMemories.mockImplementation(async (_prjId: string, params?: { include_historical?: boolean }) =>
      params?.include_historical ? [candMemory, activeMemory, staleMemory] : [candMemory, activeMemory]
    );
    mocks.listMemoryEvents.mockResolvedValue(sampleEvents);
    mocks.recordMemory.mockResolvedValue({ ...candMemory, id: "mem_new_1", title: "Nova lição" });
    mocks.reviewMemory.mockResolvedValue({
      ...candMemory,
      validity_status: "active",
      review_state: "approved",
    });
  });

  it("carrega memórias iniciais, destaca transient_env_failure e carrega ledger de eventos", async () => {
    renderView();

    expect(
      await screen.findByRole("heading", { name: "Falha intermitente no runner" })
    ).toBeInTheDocument();
    expect(screen.getByText("Rota L2 exige 404 fail-closed")).toBeInTheDocument();
    expect(screen.queryByText("Regra antiga obsoleta")).not.toBeInTheDocument();

    expect(
      screen.getByText(/Falha transitória de ambiente \(promoção a ACTIVE bloqueada\)/i)
    ).toBeInTheDocument();

    await waitFor(() => expect(mocks.listMemoryEvents).toHaveBeenCalledWith("mem_cand_1"));
    expect(await screen.findByText(/#1 recorded/i)).toBeInTheDocument();
  });

  it("ativa o toggle include_historical para exibir memórias históricas", async () => {
    renderView();
    await screen.findByRole("heading", { name: "Falha intermitente no runner" });

    const toggle = screen.getByRole("checkbox", {
      name: /Incluir histórico/i,
    });
    fireEvent.click(toggle);

    expect(await screen.findByText("Regra antiga obsoleta")).toBeInTheDocument();
    expect(mocks.listMemories).toHaveBeenLastCalledWith(
      "prj_1",
      expect.objectContaining({ include_historical: true })
    );
  });

  it("permite registrar nova memória em CANDIDATE", async () => {
    renderView();
    await screen.findByRole("heading", { name: "Falha intermitente no runner" });

    fireEvent.click(screen.getByRole("button", { name: /Registrar memória/i }));
    fireEvent.change(screen.getByPlaceholderText(/Resumo curto/i), {
      target: { value: "Nova lição" },
    });
    fireEvent.change(screen.getByPlaceholderText(/Descreva o fato/i), {
      target: { value: "Sempre validar caminho." },
    });
    fireEvent.change(screen.getByPlaceholderText(/ex\.: PR#42/i), {
      target: { value: "PR#77" },
    });
    fireEvent.change(screen.getByPlaceholderText(/ex\.: engenheiro/i), {
      target: { value: "bob" },
    });

    fireEvent.click(screen.getByRole("button", { name: /Salvar como Candidata/i }));

    await waitFor(() =>
      expect(mocks.recordMemory).toHaveBeenCalledWith(
        "prj_1",
        expect.objectContaining({
          title: "Nova lição",
          origin_ref: "PR#77",
          author: "bob",
        })
      )
    );
  });

  it("exibe erro 409 inline ao tentar aprovar memória com falha transitória", async () => {
    mocks.reviewMemory.mockRejectedValueOnce(
      new Error(
        'HTTP 409: {"detail": "Falha transitória de ambiente (transient_env_failure=True) não pode ser promovida a ACTIVE."}'
      )
    );

    renderView();
    await screen.findByRole("heading", { name: "Falha intermitente no runner" });

    fireEvent.change(screen.getByPlaceholderText(/Seu nome \/ identificador/i), {
      target: { value: "lead" },
    });
    fireEvent.change(screen.getByPlaceholderText(/Justificativa obrigatória da decisão/i), {
      target: { value: "Tentativa de aprovação" },
    });
    fireEvent.click(screen.getByRole("button", { name: /Aprovar e ativar/i }));

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent(/transient_env_failure=True/i);
  });
});
