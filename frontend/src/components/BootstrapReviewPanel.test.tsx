import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi, beforeEach } from "vitest";
import { BootstrapReviewPanel } from "./BootstrapReviewPanel";
import { api } from "../api";
import type { CandidateBatchResponse, Project, Stage } from "../types";

vi.mock("../api", () => ({
  api: {
    setProjectSourceRoot: vi.fn(),
    scanProjectCandidates: vi.fn(),
    listProjectCandidates: vi.fn(),
    promoteCandidate: vi.fn(),
    dismissCandidate: vi.fn(),
  },
}));

const project: Project = {
  id: "prj_1",
  name: "context-cockpit",
  north_star: "Governança determinística",
  description: "",
  source_root: "C:/repo",
  created_at: "2026-12-12T12:00:00Z",
  updated_at: "2026-12-12T12:00:00Z",
};

const stage: Stage = {
  id: "stg_1",
  project_id: "prj_1",
  parent_stage_id: null,
  title: "Etapa 1",
  objective: "Validar 4A",
  scope: ["python"],
  done_criteria: [],
  status: "active",
};

const sampleBatch: CandidateBatchResponse = {
  items: [
    {
      id: "cnd_1",
      project_id: "prj_1",
      source_root: "C:/repo",
      relative_path: "pyproject.toml",
      source_hash: "sha256:1234567890abcdef1234567890abcdef",
      excerpt: 'requires-python = ">=3.11"',
      excerpt_hash: "sha256:ex1",
      candidate_type: "constraint",
      title: "Restrição de runtime Python (pyproject.toml)",
      payload: { requires_python: ">=3.11" },
      scope: ["python"],
      status: "suggested",
      was_edited: false,
      promoted_item_id: null,
      evidence_id: null,
      discovered_at: "2026-12-12T12:00:00Z",
      updated_at: "2026-12-12T12:00:00Z",
    },
  ],
  remaining_in_status: 0,
  summary: { total: 1, suggested: 1, promoted: 0, dismissed: 0, edited_count: 0 },
};

describe("BootstrapReviewPanel (Marco 4A — revisão sem 'Aprovar tudo')", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(api.listProjectCandidates).mockResolvedValue({
      status: "ok",
      message: "ok",
      data: sampleBatch,
    });
    vi.mocked(api.promoteCandidate).mockResolvedValue({
      status: "ok",
      message: "ok",
      data: {},
      details: { was_edited: true },
    });
    vi.mocked(api.dismissCandidate).mockResolvedValue({
      status: "ok",
      message: "ok",
      data: null,
    });
  });

  it("mostra trecho antes da sugestão, exige 'Ver sugestão', não tem 'Aprovar tudo' e permite editar e promover", async () => {
    render(<BootstrapReviewPanel project={project} stage={stage} />);

    // Trecho e selo "Ainda não conferido" aparecem primeiro
    expect(await screen.findByText('requires-python = ">=3.11"')).toBeInTheDocument();
    expect(screen.getByText("Ainda não conferido")).toBeInTheDocument();

    // Sugestão ainda oculta e NENHUM botão "Aprovar tudo" existe
    expect(screen.queryByText(/Restrição de runtime Python/i)).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Aprovar tudo/i })).not.toBeInTheDocument();

    // Clica em "Ver sugestão" -> revela sugestão e ações individuais
    fireEvent.click(screen.getByRole("button", { name: /Ver sugestão/i }));
    expect(screen.getByText(/Restrição de runtime Python/i)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /^Promover$/i })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Descartar/i })).toBeInTheDocument();

    // Clica em "Editar e promover", ajusta título e confirma
    fireEvent.click(screen.getByRole("button", { name: /Editar e promover/i }));
    fireEvent.change(screen.getByLabelText(/Editar título do candidato/i), {
      target: { value: "Python >= 3.11 obrigatório" },
    });
    fireEvent.click(screen.getByRole("button", { name: /Salvar e promover/i }));

    await waitFor(() =>
      expect(api.promoteCandidate).toHaveBeenCalledWith(
        "cnd_1",
        expect.objectContaining({
          stage_id: null,
          title: "Python >= 3.11 obrigatório",
          payload: { requires_python: ">=3.11" },
          review_duration_seconds: expect.any(Number),
        })
      )
    );
  });

  it("permite descartar um candidato individualmente", async () => {
    render(<BootstrapReviewPanel project={project} stage={stage} />);
    expect(await screen.findByText('requires-python = ">=3.11"')).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: /Ver sugestão/i }));
    fireEvent.click(screen.getByRole("button", { name: /Descartar/i }));

    await waitFor(() =>
      expect(api.dismissCandidate).toHaveBeenCalledWith("cnd_1", expect.any(Number))
    );
  });
});
