import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { I18nProvider } from "../contexts/I18nContext";
import { ThemeProvider } from "../contexts/ThemeContext";
import { ProjectOverview } from "./ProjectOverview";
import type {
  CompiledRouteResult,
  OutcomeRecord,
  PackageRecord,
  Project,
  Stage,
  StageGraphResponse,
} from "../types";

const sampleProject: Project = {
  id: "prj_1",
  name: "context-cockpit",
  north_star: "Governar contexto de forma determinística antes de gastar tokens.",
  description: "",
  created_at: "2026-12-12T12:00:00Z",
  updated_at: "2026-12-12T12:00:00Z",
};

const sampleStage: Stage = {
  id: "stg_1",
  project_id: "prj_1",
  parent_stage_id: null,
  title: "Etapa ativa",
  objective: "Validar Central de Próximas Ações",
  scope: ["frontend", "testing"],
  done_criteria: ["Testes passando"],
  status: "active",
};

const makeCompiled = (hasBlocker: boolean): { focus: CompiledRouteResult; coverage: CompiledRouteResult } => {
  const base: CompiledRouteResult = {
    route: "focus",
    status: hasBlocker ? "conflict" : "ok",
    can_approve: !hasBlocker,
    budget_limit: 1200,
    fixed_tokens: 100,
    required_tokens: 100,
    available_tokens: 1000,
    estimated_tokens: 300,
    estimator: "heuristic_v1",
    precision: "estimated",
    candidates: [],
    warnings: [],
    blocking_reasons: hasBlocker ? ["Conflito ativo"] : [],
    blockers: hasBlocker
      ? [{ code: "conflict_unresolved", entity_type: "context_item", entity_id: "ctx_1", message: "Conflito ativo" }]
      : [],
    snapshot: {},
    markdown_render: "",
    content_hash: "sha256:abc",
    compilation_fingerprint: "sha256:fp",
  };
  return { focus: base, coverage: { ...base, route: "coverage" } };
};

const sampleGraphWithPending: StageGraphResponse = {
  stage: sampleStage,
  route: "focus",
  budgetLimit: 1200,
  estimatedTokens: 300,
  status: "needs_review",
  warnings: [],
  blockingReasons: [],
  nodes: [
    {
      id: "ctx_pending_1",
      label: "Fato pendente",
      nodeType: "hard_fact",
      lifecycleState: "review_required",
      verificationState: "unverified",
      mandatory: false,
      selected: false,
      reasonCode: "review_required",
      reasonText: "Precisa revisar",
      estimatedTokens: 40,
      details: {},
    },
  ],
  edges: [],
  stats: { nodes: 1, edges: 0 },
};

const samplePackage: PackageRecord = {
  id: "pkg_1",
  stage_id: "stg_1",
  version: 1,
  route: "coverage",
  budget_limit: 1200,
  estimated_tokens: 705,
  estimator: "heuristic_v1",
  precision: "estimated",
  status: "approved",
  snapshot: {},
  markdown_render: "# Snapshot",
  content_hash: "sha256:pkg",
  approved_by: "human",
  approved_at: "2026-12-12T12:00:00Z",
  approval_rationale: "OK",
  overrides: [],
  created_at: "2026-12-12T12:00:00Z",
};

const sampleOutcome: OutcomeRecord = {
  id: "out_1",
  package_id: "pkg_1",
  harness: "antigravity-ide",
  result: "success",
  tests_summary: "16 passed",
  actual_tokens: null,
  measurement_source: "not_reported_by_harness",
  missing_context: "",
  unnecessary_context: "",
  rework_notes: "",
  recorded_at: "2026-12-12T12:10:00Z",
};

function renderOverview(overrides: Partial<React.ComponentProps<typeof ProjectOverview>> = {}) {
  window.localStorage.removeItem("cockpit_locale");
  const defaults: React.ComponentProps<typeof ProjectOverview> = {
    project: sampleProject,
    stage: sampleStage,
    graph: null,
    skills: [],
    compiled: null,
    packages: [],
    outcomes: [],
    onNavigate: vi.fn(),
    onCreateProject: vi.fn().mockResolvedValue(undefined),
    onCreateStage: vi.fn().mockResolvedValue(undefined),
    onCreateItem: vi.fn().mockResolvedValue({ createdId: "ctx_new" }),
    onJumpToNode: vi.fn(),
    onCreateDecision: vi.fn().mockResolvedValue(undefined),
    onToggleSkill: vi.fn().mockResolvedValue(undefined),
    onVerifySources: vi.fn().mockResolvedValue(undefined),
    verifyMessage: null,
    openNewProjectNonce: 0,
  };
  const props = { ...defaults, ...overrides };
  const renderResult = render(
    <ThemeProvider>
      <I18nProvider>
        <ProjectOverview {...props} />
      </I18nProvider>
    </ThemeProvider>
  );
  return { ...props, ...renderResult };
}

describe("ProjectOverview e Central de Próximas Ações", () => {
  it("prioriza bloqueios, itens pendentes e registro de resultado na Central de Próximas Ações", () => {
    const props = renderOverview({
      compiled: makeCompiled(true),
      graph: sampleGraphWithPending,
      packages: [samplePackage],
      outcomes: [],
    });

    // 1. Bloqueio -> navega para Sala de Decisão
    fireEvent.click(screen.getByRole("button", { name: /Ver na Sala de Decisão/i }));
    expect(props.onNavigate).toHaveBeenCalledWith("decision");

    // 2. Item pendente -> salta direto para o nó no Mapa Vivo
    fireEvent.click(screen.getByRole("button", { name: /Revisar no Mapa Vivo/i }));
    expect(props.onJumpToNode).toHaveBeenCalledWith("ctx_pending_1");

    // 3. Pacote aprovado sem resultado -> navega para Resultados
    fireEvent.click(screen.getByRole("button", { name: /Registrar em Resultados/i }));
    expect(props.onNavigate).toHaveBeenCalledWith("outcomes");
  });

  it("permite criar nova etapa pelo formulário expansível", async () => {
    const props = renderOverview({
      project: sampleProject,
      packages: [samplePackage],
      outcomes: [sampleOutcome],
    });

    // Abre formulário de Nova Etapa
    fireEvent.click(
      screen.getByRole("button", { name: /^Nova Etapa$/ })
    );
    fireEvent.change(screen.getByPlaceholderText(/Nome da etapa/i), {
      target: { value: "Etapa 2" },
    });
    fireEvent.change(screen.getByPlaceholderText(/O que você quer resolver agora/i), {
      target: { value: "Aumentar cobertura" },
    });
    fireEvent.change(screen.getByPlaceholderText(/Assuntos/i), {
      target: { value: "frontend, testing" },
    });
    fireEvent.click(screen.getByRole("button", { name: /Salvar etapa/i }));

    await waitFor(() =>
      expect(props.onCreateStage).toHaveBeenCalledWith(
        "Etapa 2",
        "Aumentar cobertura",
        ["frontend", "testing"],
        []
      )
    );
  });

  it("exibe o cartão de Início Rápido estilo VS Code quando não há projeto cadastrado", () => {
    renderOverview({ project: null, stage: null });

    expect(screen.getByText(/Comece por aqui/i)).toBeTruthy();
    const cta = screen.getByRole("button", { name: /Criar Novo Projeto/i });
    fireEvent.click(cta);

    expect(screen.getByPlaceholderText(/Nome do projeto/i)).toBeTruthy();
  });

  it("destaca a criação da primeira etapa quando há projeto mas ainda sem etapa", () => {
    renderOverview({ project: sampleProject, stage: null });

    expect(screen.getByText(/Projeto criado: context-cockpit/i)).toBeTruthy();
    const cta = screen.getByRole("button", { name: /Criar Primeira Etapa/i });
    fireEvent.click(cta);

    expect(screen.getByPlaceholderText(/Nome da etapa/i)).toBeTruthy();
  });

  it("abre o formulário de novo projeto automaticamente quando acionado pelo atalho global", () => {
    renderOverview({ openNewProjectNonce: 1 });

    expect(screen.getByPlaceholderText(/Nome do projeto/i)).toBeTruthy();
  });

  it("não exibe botão redundante de Novo Projeto quando não há projeto ativo", () => {
    renderOverview({ project: null, stage: null });

    expect(screen.getByRole("button", { name: /Criar Novo Projeto/i })).toBeTruthy();
    expect(screen.queryByRole("button", { name: /^Novo projeto$/i })).toBeNull();
  });

  it("orienta selecionar projeto existente quando há projetos cadastrados mas nenhum ativo (Estado 2)", () => {
    renderOverview({ project: null, stage: null, hasProjects: true });

    expect(
      screen.getByText(/Selecione um projeto existente no seletor acima para continuar/i)
    ).toBeTruthy();
    expect(screen.queryByRole("button", { name: /Criar Novo Projeto/i })).toBeNull();
  });

  it("abre o formulário de nova etapa pelo CTA da Central de Próximas Ações", () => {
    renderOverview({
      project: sampleProject,
      packages: [samplePackage],
      outcomes: [sampleOutcome],
    });

    fireEvent.click(screen.getByRole("button", { name: /Criar Nova Etapa/i }));
    expect(screen.getByPlaceholderText(/Nome da etapa/i)).toBeTruthy();
  });

  it("abre formulário de novo projeto quando recebe solicitação externa via nonce", () => {
    const props = renderOverview({
      project: sampleProject,
      packages: [samplePackage],
      outcomes: [sampleOutcome],
      openNewProjectNonce: 1,
    });

    expect(screen.getByPlaceholderText(/Nome do projeto/i)).toBeTruthy();
    expect(props.onCreateProject).not.toHaveBeenCalled();
  });

  it("encaminha os dados do novo projeto para onCreateProject quando aberto via nonce", async () => {
    const props = renderOverview({
      project: sampleProject,
      packages: [samplePackage],
      outcomes: [sampleOutcome],
      openNewProjectNonce: 1,
    });

    fireEvent.change(screen.getByPlaceholderText(/Nome do projeto/i), {
      target: { value: "Novo Projeto Teste" },
    });
    fireEvent.change(screen.getByPlaceholderText(/Objetivo principal/i), {
      target: { value: "Testar criação via seletor" },
    });
    fireEvent.click(screen.getByRole("button", { name: /Salvar projeto/i }));

    await waitFor(() =>
      expect(props.onCreateProject).toHaveBeenCalledWith(
        "Novo Projeto Teste",
        "Testar criação via seletor"
      )
    );
  });
});
