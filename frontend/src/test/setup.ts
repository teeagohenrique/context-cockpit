import "@testing-library/jest-dom";

// Evita abrir o modal de boas-vindas durante os testes unitários
if (typeof window !== "undefined" && window.localStorage) {
  window.localStorage.setItem("cockpit_guide_seen", "1");
}
