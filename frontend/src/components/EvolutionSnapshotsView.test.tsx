import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { I18nProvider } from "../contexts/I18nContext";
import { EvolutionSnapshotsView } from "./EvolutionSnapshotsView";
import type { EvolutionComparison, EvolutionSnapshot } from "../types";

const mocks = vi.hoisted(() => ({
  listEvolutionSnapshots: vi.fn(),
  captureEvolutionSnapshot: vi.fn(),
  compareEvolutionSnapshots: vi.fn(),
}));

vi.mock("../api", () => ({
  api: mocks,
}));

const snapV1: EvolutionSnapshot = {
  id: "evs_1",
  project_id: "prj_1",
  version: 1,
  label: "Inicial",
  notes: "Base",
  actor: "lead",
  captured_at: "2026-12-16T10:00:00+00:00",
  snapshot_hash: "sha256:hash1",
  metrics: {
    decisions_approved: 0,
    memories_active: 0,
    executions_completed: 0,
    integrations_applied: 0,
  },
  state: {},
};

const snapV2: EvolutionSnapshot = {
  id: "evs_2",
  project_id: "prj_1",
  version: 2,
  label: "Após revisão",
  notes: "",
  actor: "lead",
  captured_at: "2026-12-16T11:00:00+00:00",
  snapshot_hash: "sha256:hash2",
  metrics: {
    decisions_approved: 1,
    memories_active: 1,
    executions_completed: 1,
    integrations_applied: 0,
  },
  state: {},
};

const comparisonResult: EvolutionComparison = {
  project_id: "prj_1",
  from_snapshot_id: "evs_1",
  to_snapshot_id: "evs_2",
  from_version: 1,
  to_version: 2,
  summary_deltas: {
    decisions_approved: 1,
    memories_active: 1,
  },
  dimensions: {
    decisions: { added: ["dec_1"], removed: [], changed: [] },
    engineering_memories: { added: ["mem_1"], removed: [], changed: [] },
    goal_plans: { added: [], removed: [], changed: [] },
    mission_envelopes: { added: [], removed: [], changed: [] },
    mission_executions: { added: [], removed: [], changed: [] },
    workspace_integrations: { added: [], removed: [], changed: [] },
  },
  improvements: ["Decisões aprovadas: dec_1"],
  regressions: [],
};

describe("EvolutionSnapshotsView", () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it("exibe aviso quando não há projeto selecionado", () => {
    render(
      <I18nProvider>
        <EvolutionSnapshotsView projectId={null} />
      </I18nProvider>
    );
    expect(
      screen.getByText(/Selecione ou crie um projeto para capturar e comparar snapshots/i)
    ).toBeTruthy();
  });

  it("captura novo snapshot e compara dois snapshots exibindo avanços e deltas", async () => {
    mocks.listEvolutionSnapshots.mockResolvedValue([snapV1]);
    mocks.captureEvolutionSnapshot.mockResolvedValue(snapV2);
    mocks.compareEvolutionSnapshots.mockResolvedValue(comparisonResult);

    render(
      <I18nProvider>
        <EvolutionSnapshotsView projectId="prj_1" />
      </I18nProvider>
    );

    await waitFor(() => {
      expect(screen.getByText(/sha256:hash1/)).toBeTruthy();
    });

    fireEvent.change(screen.getByPlaceholderText(/ex\.: lead/i), {
      target: { value: "lead" },
    });
    fireEvent.change(screen.getByPlaceholderText(/Após revisão de segurança/i), {
      target: { value: "Após revisão" },
    });
    fireEvent.click(screen.getByRole("button", { name: /Capturar Snapshot/i }));

    await waitFor(() => {
      expect(mocks.captureEvolutionSnapshot).toHaveBeenCalledWith("prj_1", {
        actor: "lead",
        label: "Após revisão",
        notes: "",
      });
      expect(screen.getByText(/sha256:hash2/)).toBeTruthy();
    });

    fireEvent.click(screen.getByRole("button", { name: /^Comparar$/i }));

    await waitFor(() => {
      expect(mocks.compareEvolutionSnapshots).toHaveBeenCalledWith("prj_1", "evs_1", "evs_2");
      expect(screen.getByText(/Decisões aprovadas: dec_1/)).toBeTruthy();
      expect(screen.getByText(/decisions_approved: \+1/)).toBeTruthy();
    });
  });

  it("exibe erro inline role=alert quando a captura falha por segredo", async () => {
    mocks.listEvolutionSnapshots.mockResolvedValue([]);
    mocks.captureEvolutionSnapshot.mockRejectedValue(
      new Error("Segredo detectado em metadados do snapshot")
    );

    render(
      <I18nProvider>
        <EvolutionSnapshotsView projectId="prj_1" />
      </I18nProvider>
    );

    await waitFor(() => {
      expect(mocks.listEvolutionSnapshots).toHaveBeenCalledWith("prj_1");
    });

    fireEvent.change(screen.getByPlaceholderText(/ex\.: lead/i), {
      target: { value: "lead" },
    });
    fireEvent.click(screen.getByRole("button", { name: /Capturar Snapshot/i }));

    await waitFor(() => {
      const alert = screen.getByRole("alert");
      expect(alert.textContent).toContain("Segredo detectado");
    });
  });

  it("aciona atalho contextual para Sinais & Recomendações", async () => {
    const onOpenSignals = vi.fn();
    mocks.listEvolutionSnapshots.mockResolvedValue([]);
    render(
      <I18nProvider>
        <EvolutionSnapshotsView projectId="prj_1" onOpenSignals={onOpenSignals} />
      </I18nProvider>
    );

    const btn = await screen.findByRole("button", { name: /Ir para Sinais & Recomendações/i });
    fireEvent.click(btn);
    expect(onOpenSignals).toHaveBeenCalledTimes(1);
  });
});
