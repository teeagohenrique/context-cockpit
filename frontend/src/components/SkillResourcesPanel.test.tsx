import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { I18nProvider } from "../contexts/I18nContext";
import { SkillResourcesPanel } from "./SkillResourcesPanel";
import type { ResourceSelectionInput, SkillResourceCatalogResponse } from "../types";

const catalogSample: SkillResourceCatalogResponse = {
  project_id: "prj_1",
  skill_id: "skl_1",
  skill_name: "auth-skill",
  observed_commit_sha: "abc1234567890",
  max_resource_bytes: 65536,
  max_selected_per_skill: 5,
  resources: [
    {
      resource_path: "references/checklist.md",
      size_bytes: 240,
      estimated_tokens: 60,
      origin_type: "O1(a)",
      observed_commit_sha: "abc1234567890",
      skill_tree_oid: "tree111",
      blob_git_oid: "blob111",
      content_hash: "sha256:chk1",
      effective_state: "not_reviewed",
      latest_decision_id: null,
      authorized_skill_commit_sha: null,
      preview: "# Checklist de Autenticação",
      preview_truncated: false,
      preview_status: "ok",
      error_code: null,
      status_note: "",
    },
    {
      resource_path: "references/guide.md",
      size_bytes: 320,
      estimated_tokens: 80,
      origin_type: "O1(a)",
      observed_commit_sha: "abc1234567890",
      skill_tree_oid: "tree111",
      blob_git_oid: "blob222",
      content_hash: "sha256:gui2",
      effective_state: "authorized",
      latest_decision_id: "dec_auth_2",
      authorized_skill_commit_sha: "abc1234567890",
      preview: "# Guia OAuth",
      preview_truncated: false,
      preview_status: "ok",
      error_code: null,
      status_note: "",
    },
    {
      resource_path: "references/secret.md",
      size_bytes: 128,
      estimated_tokens: null,
      origin_type: "O1(a)",
      observed_commit_sha: "abc1234567890",
      skill_tree_oid: "tree111",
      blob_git_oid: "blob333",
      content_hash: "sha256:sec3",
      effective_state: "not_reviewed",
      latest_decision_id: null,
      authorized_skill_commit_sha: null,
      preview: null,
      preview_truncated: false,
      preview_status: "blocked_secret",
      error_code: "secret_suspected",
      status_note: "Prévia bloqueada: possível segredo detectado no recurso.",
    },
  ],
};

describe("SkillResourcesPanel (Governança N3 e seleção S1)", () => {
  it("exibe catálogo O1(a), preview seguro, tokens e bloqueia Autorizar quando preview_status != ok", () => {
    render(
      <I18nProvider>
        <SkillResourcesPanel
          catalog={catalogSample}
          selections={[]}
          onAuthorize={vi.fn()}
          onRevoke={vi.fn()}
          onSelectionsChange={vi.fn()}
        />
      </I18nProvider>
    );

    expect(screen.getByText("references/checklist.md")).toBeTruthy();
    expect(screen.getAllByText(/O1\(a\)/i).length).toBeGreaterThan(0);
    expect(screen.getAllByText(/abc1234/i).length).toBeGreaterThan(0);
    expect(screen.getByText(/60 tokens/i)).toBeTruthy();
    expect(screen.getByText("# Checklist de Autenticação")).toBeTruthy();
    expect(screen.getByText(/dec_auth_2/i)).toBeTruthy();

    const authorizeButtons = screen.getAllByRole("button", { name: /^Autorizar$/i });
    expect(authorizeButtons[0]).toBeEnabled();
    expect(authorizeButtons[1]).toBeDisabled();
  });

  it("exige justificativa não vazia ao Negar e ao Revogar", async () => {
    const onAuthorize = vi.fn().mockResolvedValue(undefined);
    const onRevoke = vi.fn().mockResolvedValue(undefined);
    render(
      <I18nProvider>
        <SkillResourcesPanel
          catalog={catalogSample}
          selections={[]}
          onAuthorize={onAuthorize}
          onRevoke={onRevoke}
          onSelectionsChange={vi.fn()}
        />
      </I18nProvider>
    );

    // Negar o primeiro recurso (checklist.md)
    fireEvent.click(screen.getAllByRole("button", { name: /^Negar$/i })[0]);
    const confirmDeny = screen.getByRole("button", { name: /Confirmar negação/i });
    expect(confirmDeny).toBeDisabled();

    const denyInput = screen.getByPlaceholderText(/Justificativa obrigatória/i);
    fireEvent.change(denyInput, { target: { value: "   " } });
    expect(confirmDeny).toBeDisabled();

    fireEvent.change(denyInput, { target: { value: "Não necessário nesta etapa" } });
    expect(confirmDeny).toBeEnabled();
    fireEvent.click(confirmDeny);

    await waitFor(() =>
      expect(onAuthorize).toHaveBeenCalledWith(
        "references/checklist.md",
        "denied",
        "Não necessário nesta etapa"
      )
    );

    // Revogar o segundo recurso (guide.md, com latest_decision_id="dec_auth_2")
    fireEvent.click(screen.getByRole("button", { name: /^Revogar$/i }));
    const confirmRevoke = screen.getByRole("button", { name: /Confirmar revogação/i });
    expect(confirmRevoke).toBeDisabled();

    const revokeInput = screen.getByPlaceholderText(/Motivo da revogação/i);
    fireEvent.change(revokeInput, { target: { value: "Arquivo desatualizado" } });
    fireEvent.click(confirmRevoke);

    await waitFor(() =>
      expect(onRevoke).toHaveBeenCalledWith("dec_auth_2", "Arquivo desatualizado")
    );
  });

  it("seleciona recursos autorizados e ordena prioridade S1", () => {
    const twoAuthorized: SkillResourceCatalogResponse = {
      ...catalogSample,
      resources: [
        { ...catalogSample.resources[0], effective_state: "authorized", latest_decision_id: "dec_1" },
        catalogSample.resources[1],
      ],
    };
    const selections: ResourceSelectionInput[] = [
      { resource_path: "references/checklist.md", priority: 0, observed_commit_sha: "abc1234567890" },
      { resource_path: "references/guide.md", priority: 1, observed_commit_sha: "abc1234567890" },
    ];
    const onSelectionsChange = vi.fn();

    render(
      <I18nProvider>
        <SkillResourcesPanel
          catalog={twoAuthorized}
          selections={selections}
          onAuthorize={vi.fn()}
          onRevoke={vi.fn()}
          onSelectionsChange={onSelectionsChange}
        />
      </I18nProvider>
    );

    const moveUpButtons = screen.getAllByRole("button", { name: /Subir prioridade/i });
    fireEvent.click(moveUpButtons[1]);

    expect(onSelectionsChange).toHaveBeenCalledWith([
      { resource_path: "references/guide.md", priority: 0, observed_commit_sha: "abc1234567890" },
      { resource_path: "references/checklist.md", priority: 1, observed_commit_sha: "abc1234567890" },
    ]);
  });
});
