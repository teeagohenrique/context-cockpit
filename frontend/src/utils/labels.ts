/** Tradução humana de termos técnicos do domínio para quem não programa. */

export const LIFECYCLE_LABELS: Record<string, string> = {
  captured: "Rascunho (aguardando aprovação)",
  in_review: "Em revisão",
  approved: "Aprovado",
  review_required: "Precisa revisar",
  superseded: "Substituído",
  revoked: "Revogado",
};

export const VERIFICATION_LABELS: Record<string, string> = {
  unverified: "Ainda não conferido",
  supported: "Com fonte vinculada",
  verified: "Conferido",
  contradicted: "Conflito com outra fonte",
  not_applicable: "Não se aplica",
};

export const REASON_LABELS: Record<string, string> = {
  required_by_stage: "Obrigatório nesta etapa",
  directly_relevant: "Essencial para esta etapa",
  dependency_of_selected_item: "Necessário para outro item",
  included_for_coverage: "Contexto complementar",
  downgraded_for_coverage: "Versão resumida para ampliar cobertura",
  downgraded_budget: "Versão resumida para caber no limite",
  human_included: "Incluído por você",
  human_excluded: "Removido por você",
  excluded_low_relevance: "Menos relevante agora",
  excluded_budget: "Ficou fora do limite de tamanho",
  not_approved: "Aguardando sua aprovação",
  review_required: "Precisa ser revisado antes",
  conflict_unresolved: "Conflito com outro item",
  incompatible_skill: "Skill incompatível com esta IA",
  duplicate_or_superseded: "Desativado ou substituído",
  excluded_not_authorized: "Recurso N3 não autorizado",
  excluded_integrity_mismatch: "Divergência de integridade ou caminho inválido",
  excluded_secret_suspected: "Suspeita de segredo no recurso",
  excluded_not_processed: "Recurso não processado nesta compilação",
  excluded_tree_invalidated: "Árvore da skill alterada (requer nova autorização)",
  excluded_skill_not_included: "Skill não incluída na etapa",
  excluded_selection_limit: "Limite de recursos por skill atingido",
};

export const RESOURCE_STATE_LABELS: Record<string, string> = {
  not_reviewed: "Não revisado",
  pending: "Pendente",
  authorized: "Autorizado",
  denied: "Negado",
  revoked: "Revogado",
};

export const STATUS_LABELS: Record<string, string> = {
  ok: "Pronto para usar",
  needs_review: "Pronto (com alertas)",
  conflict: "Bloqueado: há conflito",
  over_budget: "Bloqueado: passou do limite",
  approval_required: "Bloqueado: falta aprovar item obrigatório",
  stale_source: "Bloqueado: fonte alterada",
  invalid_input: "Bloqueado: revise os dados",
};

function lookupLabel(table: Record<string, string>, key: string): string {
  return Object.hasOwn(table, key) ? table[key] : key;
}

export function humanLifecycle(state: string): string {
  return lookupLabel(LIFECYCLE_LABELS, state);
}

export function humanVerification(state: string): string {
  return lookupLabel(VERIFICATION_LABELS, state);
}

export function humanReason(code: string): string {
  return lookupLabel(REASON_LABELS, code);
}

export function humanStatus(status: string): string {
  return lookupLabel(STATUS_LABELS, status);
}

export function humanResourceState(state: string): string {
  return lookupLabel(RESOURCE_STATE_LABELS, state);
}
