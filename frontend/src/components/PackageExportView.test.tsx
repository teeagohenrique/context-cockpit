import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { I18nProvider } from "../contexts/I18nContext";
import { PackageExportView } from "./PackageExportView";
import type { PackageDiff, PackageRecord } from "../types";

const pkgV1: PackageRecord = {
  id: "pkg_v1",
  stage_id: "stg_1",
  version: 1,
  route: "focus",
  budget_limit: 1200,
  estimated_tokens: 420,
  estimator: "heuristic_v1",
  precision: "estimated",
  status: "approved",
  snapshot: { schema_version: "1.0", route: "focus", items: ["ctx_1"] },
  markdown_render: "# Pacote v1\n\nConteúdo congelado v1.",
  content_hash: "sha256:hash_v1_abc123",
  approved_by: "human",
  approved_at: "2026-12-12T12:00:00Z",
  approval_rationale: "Rota de Foco inicial",
  overrides: [],
  created_at: "2026-12-12T12:00:00Z",
};

const pkgV2: PackageRecord = {
  ...pkgV1,
  id: "pkg_v2",
  version: 2,
  route: "coverage",
  estimated_tokens: 510,
  snapshot: { schema_version: "1.0", route: "coverage", items: ["ctx_1", "ctx_2"] },
  markdown_render: "# Pacote v2\n\nConteúdo congelado v2.",
  content_hash: "sha256:hash_v2_def456",
  approval_rationale: "Rota de Cobertura com fato adicional",
};

const sampleDiff: PackageDiff = {
  previous_package_id: "pkg_v1",
  current_package_id: "pkg_v2",
  added: ["ctx_2"],
  removed: [],
  changed_hash: [],
  level_changed: [{ entity_id: "skl_1", from_level: "N2", to_level: "N1" }],
};

describe("PackageExportView (exportação imutável, hash e diff)", () => {
  it("exibe estado vazio quando não há pacotes aprovados", () => {
    window.localStorage.removeItem("cockpit_locale");
    render(
      <I18nProvider>
        <PackageExportView
          packages={[]}
          activePackage={null}
          diff={null}
          onSelectPackage={vi.fn()}
        />
      </I18nProvider>
    );

    expect(screen.getByText(/Nenhum pacote aprovado ainda/i)).toBeInTheDocument();
  });

  it("alterna entre Markdown e JSON, exibe hash SHA-256, diff e troca versão selecionada", () => {
    window.localStorage.removeItem("cockpit_locale");
    const onSelectPackage = vi.fn();
    render(
      <I18nProvider>
        <PackageExportView
          packages={[pkgV1, pkgV2]}
          activePackage={pkgV2}
          diff={sampleDiff}
          onSelectPackage={onSelectPackage}
        />
      </I18nProvider>
    );

    // Exibe justificativa, hash SHA-256 e diff
    expect(screen.getByText(/Rota de Cobertura com fato adicional/i)).toBeInTheDocument();
    expect(screen.getByText("sha256:hash_v2_def456")).toBeInTheDocument();
    expect(screen.getByText(/ctx_2/)).toBeInTheDocument();
    expect(screen.getByText(/skl_1 \(N2->N1\)/)).toBeInTheDocument();

    // Por padrão exibe Markdown
    expect(screen.getByText(/Conteúdo congelado v2\./)).toBeInTheDocument();

    // Alterna para visualização JSON do snapshot canônico
    fireEvent.click(screen.getByRole("button", { name: /^JSON$/i }));
    expect(screen.getByText(/"schema_version": "1.0"/)).toBeInTheDocument();

    // Seleciona versão anterior no dropdown
    fireEvent.change(screen.getByRole("combobox"), { target: { value: "pkg_v1" } });
    expect(onSelectPackage).toHaveBeenCalledWith(pkgV1);
  });

  it("exibe botões de continuação do ciclo contínuo (Resultados e Próxima Etapa)", () => {
    window.localStorage.removeItem("cockpit_locale");
    const onGoToOutcomes = vi.fn();
    const onGoToNextStage = vi.fn();
    render(
      <I18nProvider>
        <PackageExportView
          packages={[pkgV1]}
          activePackage={pkgV1}
          diff={null}
          onSelectPackage={vi.fn()}
          onGoToOutcomes={onGoToOutcomes}
          onGoToNextStage={onGoToNextStage}
        />
      </I18nProvider>
    );

    fireEvent.click(screen.getByRole("button", { name: /Registrar em Resultados/i }));
    expect(onGoToOutcomes).toHaveBeenCalledTimes(1);

    fireEvent.click(screen.getByRole("button", { name: /Criar próxima etapa/i }));
    expect(onGoToNextStage).toHaveBeenCalledTimes(1);
  });
});
