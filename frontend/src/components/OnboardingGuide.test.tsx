import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { I18nProvider } from "../contexts/I18nContext";
import { OnboardingGuide } from "./OnboardingGuide";

describe("OnboardingGuide (Termo Inicial de Boas-Vindas)", () => {
  it("exibe para que serve, Descoberta Read-only, Categorias, Filtros por estado, Foco vs Cobertura e fecha ao clicar em OK", () => {
    window.localStorage.removeItem("cockpit_locale");
    const onClose = vi.fn();

    render(
      <I18nProvider>
        <OnboardingGuide open={true} onClose={onClose} />
      </I18nProvider>
    );

    expect(screen.getByText(/Termo de Uso do Context Cockpit/i)).toBeInTheDocument();
    expect(screen.getByText(/Descoberta de Contexto \(Read-only/i)).toBeInTheDocument();
    expect(screen.getByText(/Categorias do grafo/i)).toBeInTheDocument();
    expect(screen.getByText(/Filtros por estado \(Situação vs\. Conferência\)/i)).toBeInTheDocument();
    expect(screen.getByText(/Rota de Foco \(Profundidade\)/i)).toBeInTheDocument();
    expect(screen.getByText(/Rota de Cobertura \(Amplitude\)/i)).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: /OK, entendi/i }));
    expect(onClose).toHaveBeenCalledTimes(1);
  });
});
