import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import App from "./App";
import { SESSION_EXPIRED_MESSAGE, SessionAuthError } from "./api";

vi.mock("cytoscape", () => ({
  default: () => ({
    on: () => {},
    destroy: () => {},
    zoom: () => 1,
    fit: () => {},
    layout: () => ({ run: () => {} }),
  }),
}));

const mockProjects = [
  {
    id: "prj_1",
    name: "Projeto 1",
    north_star: "Objetivo",
    description: "",
    created_at: "2026-12-21T00:00:00Z",
    updated_at: "2026-12-21T00:00:00Z",
  },
];

const mockStages = [
  {
    id: "stg_1",
    project_id: "prj_1",
    parent_stage_id: null,
    title: "Etapa 1",
    objective: "Obj",
    scope: [],
    done_criteria: [],
    status: "active",
  },
];

vi.mock("./api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("./api")>();
  return {
    ...actual,
    api: {
      logout: vi.fn(),
      listProjects: vi.fn(),
      listStages: vi.fn(),
      getStageGraph: vi.fn(),
      compileStage: vi.fn(),
      listProjectSkills: vi.fn(),
      listPackages: vi.fn(),
      getProjectMetrics: vi.fn(),
      createProject: vi.fn(),
      createStage: vi.fn(),
    },
  };
});

import { api } from "./api";

describe("App session UX (Grupo 4)", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    window.localStorage.setItem("cockpit_guide_seen_v2", "1");
    vi.mocked(api.listProjects).mockResolvedValue(mockProjects);
    vi.mocked(api.listStages).mockResolvedValue(mockStages);
    vi.mocked(api.getStageGraph).mockResolvedValue({
      nodes: [],
      edges: [],
      stats: { nodes: 0, edges: 0 },
      warnings: [],
    } as never);
    vi.mocked(api.compileStage).mockResolvedValue({
      focus: { route: "focus", status: "ok", can_approve: true, budget_limit: 1200, fixed_tokens: 0, required_tokens: 0, available_tokens: 1200, estimated_tokens: 0, estimator: "heuristic", blocks: [] },
      coverage: { route: "coverage", status: "ok", can_approve: true, budget_limit: 1200, fixed_tokens: 0, required_tokens: 0, available_tokens: 1200, estimated_tokens: 0, estimator: "heuristic", blocks: [] },
    } as never);
    vi.mocked(api.listProjectSkills).mockResolvedValue([]);
    vi.mocked(api.listPackages).mockResolvedValue([]);
    vi.mocked(api.getProjectMetrics).mockResolvedValue({ status: "ok", message: "", data: null });
  });

  it("executa logout autenticado e limpa estado somente após HTTP 200", async () => {
    vi.mocked(api.logout).mockResolvedValue({ status: "logged_out" });
    render(<App />);

    await screen.findByText("Projeto 1");
    fireEvent.click(screen.getByRole("button", { name: /Encerrar sessão/i }));

    await waitFor(() => {
      expect(api.logout).toHaveBeenCalledTimes(1);
      expect(screen.getByText(SESSION_EXPIRED_MESSAGE)).toBeInTheDocument();
    });
  });

  it("não limpa estado nem exibe sucesso quando logout falha por CSRF (403) ou erro do servidor", async () => {
    vi.mocked(api.logout).mockRejectedValue(new Error("HTTP 403: Origem não permitida"));
    render(<App />);

    await screen.findByText("Projeto 1");
    fireEvent.click(screen.getByRole("button", { name: /Encerrar sessão/i }));

    await waitFor(() => {
      expect(screen.getByText("HTTP 403: Origem não permitida")).toBeInTheDocument();
    });
    expect(screen.queryByText(SESSION_EXPIRED_MESSAGE)).not.toBeInTheDocument();
    expect(screen.getByText("Projeto 1")).toBeInTheDocument();
  });

  it("trata SessionAuthError na criação de projeto sem unhandled rejection e mantém formulário", async () => {
    vi.mocked(api.createProject).mockRejectedValue(new SessionAuthError());
    render(<App />);

    await screen.findByText("Projeto 1");
    fireEvent.change(screen.getByLabelText(/Projeto Ativo/i), {
      target: { value: "__new__" },
    });
    fireEvent.click(screen.getByRole("button", { name: /Visão geral/i }));

    fireEvent.change(screen.getByPlaceholderText(/Nome do projeto/i), {
      target: { value: "Projeto Sem Sessão" },
    });
    fireEvent.change(screen.getByPlaceholderText(/Objetivo principal/i), {
      target: { value: "Estrela" },
    });
    fireEvent.click(screen.getByRole("button", { name: /Salvar Projeto/i }));

    await waitFor(() => {
      expect(screen.getByText(SESSION_EXPIRED_MESSAGE)).toBeInTheDocument();
    });
    expect(screen.getByDisplayValue("Projeto Sem Sessão")).toBeInTheDocument();
  });

  it("reconhece criação de projeto mesmo quando carregamento posterior (selectProjectById) falha", async () => {
    vi.mocked(api.createProject).mockResolvedValue({
      id: "prj_2",
      name: "Projeto Criado",
      north_star: "Estrela 2",
      description: "",
      created_at: "2026-12-21T00:00:00Z",
      updated_at: "2026-12-21T00:00:00Z",
    });
    render(<App />);
    await screen.findByText("Projeto 1");

    vi.mocked(api.listStages).mockRejectedValueOnce(new Error("HTTP 500: falha ao listar etapas"));
    fireEvent.change(screen.getByLabelText(/Projeto Ativo/i), {
      target: { value: "__new__" },
    });
    fireEvent.click(screen.getByRole("button", { name: /Visão geral/i }));

    fireEvent.change(screen.getByPlaceholderText(/Nome do projeto/i), {
      target: { value: "Projeto Criado" },
    });
    fireEvent.change(screen.getByPlaceholderText(/Objetivo principal/i), {
      target: { value: "Estrela 2" },
    });
    fireEvent.click(screen.getByRole("button", { name: /Salvar Projeto/i }));

    await waitFor(() => {
      expect(
        screen.getByText(/Projeto "Projeto Criado" criado, mas falhou ao carregar dados/i)
      ).toBeInTheDocument();
    });
    expect(screen.getByRole("option", { name: "Projeto Criado" })).toBeInTheDocument();
    expect(screen.queryByPlaceholderText(/Nome do projeto/i)).not.toBeInTheDocument();
  });

  it("reconhece criação de etapa mesmo quando carregamento posterior (loadStageData) falha", async () => {
    vi.mocked(api.createStage).mockResolvedValue({
      id: "stg_2",
      project_id: "prj_1",
      parent_stage_id: null,
      title: "Etapa Criada",
      objective: "Obj 2",
      scope: [],
      done_criteria: [],
      status: "active",
    });
    render(<App />);
    await screen.findByText("Projeto 1");

    vi.mocked(api.compileStage).mockRejectedValueOnce(new Error("HTTP 500: falha ao compilar etapa"));
    fireEvent.click(screen.getByRole("button", { name: /Visão geral/i }));
    fireEvent.click(await screen.findByRole("button", { name: /Nova Etapa/i }));

    fireEvent.change(screen.getByPlaceholderText(/Nome da etapa/i), {
      target: { value: "Etapa Criada" },
    });
    fireEvent.change(screen.getByPlaceholderText(/O que você quer resolver agora/i), {
      target: { value: "Obj 2" },
    });
    fireEvent.click(screen.getByRole("button", { name: /Salvar Etapa/i }));

    await waitFor(() => {
      expect(screen.getByText("HTTP 500: falha ao compilar etapa")).toBeInTheDocument();
    });
    expect(screen.getByRole("option", { name: "Etapa Criada" })).toBeInTheDocument();
    expect(screen.queryByPlaceholderText(/Nome da etapa/i)).not.toBeInTheDocument();
  });

  it("exibe orientação de bootstrap quando GET inicial (listProjects) falha com 401", async () => {
    vi.mocked(api.listProjects).mockRejectedValueOnce(new SessionAuthError());
    render(<App />);

    await waitFor(() => {
      expect(screen.getByText(SESSION_EXPIRED_MESSAGE)).toBeInTheDocument();
    });
  });

  it("exibe orientação de bootstrap quando GET de etapa (getStageGraph) falha com 401 após expiração", async () => {
    vi.mocked(api.getStageGraph).mockRejectedValueOnce(new SessionAuthError());
    render(<App />);

    await waitFor(() => {
      expect(screen.getByText(SESSION_EXPIRED_MESSAGE)).toBeInTheDocument();
    });
  });
});
