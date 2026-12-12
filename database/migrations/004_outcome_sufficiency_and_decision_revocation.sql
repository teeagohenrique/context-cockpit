-- Migration 004 (v3 -> v4):
-- 1. Adiciona avaliação explícita de suficiência contextual (context_sufficiency)
--    e categorias de falta de contexto (missing_context_categories) em outcomes.
--    Registros históricos permanecem como 'not_assessed' (nunca inferidos como suficientes).
-- 2. Adiciona metadados de revogação segura (revocation_rationale, revoked_at) em decisions.

ALTER TABLE outcomes ADD COLUMN context_sufficiency TEXT NOT NULL DEFAULT 'not_assessed'
    CHECK (context_sufficiency IN ('sufficient', 'insufficient', 'not_assessed'));
ALTER TABLE outcomes ADD COLUMN missing_context_categories TEXT NOT NULL DEFAULT '[]';

ALTER TABLE decisions ADD COLUMN revocation_rationale TEXT NULL;
ALTER TABLE decisions ADD COLUMN revoked_at TEXT NULL;

PRAGMA user_version = 4;
