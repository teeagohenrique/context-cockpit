-- Migration 005 (v4 -> v5):
-- 1. Adiciona source_root em evidence para resolução determinística de caminhos relativos (ADR-014).
-- 2. Cria tabela própria do Inventário Estrutural (discovered_candidates) separada de context_items (ADR-013),
--    guardando excerpt, excerpt_hash (para regra de dismissed por trecho) e was_edited (taxa de edição).

ALTER TABLE evidence ADD COLUMN source_root TEXT NULL;

CREATE TABLE IF NOT EXISTS discovered_candidates (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    source_root TEXT NOT NULL,
    relative_path TEXT NOT NULL,
    source_hash TEXT NOT NULL,
    excerpt TEXT NOT NULL DEFAULT '',
    excerpt_hash TEXT NOT NULL DEFAULT '',
    candidate_type TEXT NOT NULL DEFAULT 'hard_fact'
        CHECK (candidate_type IN ('hard_fact', 'narrative_summary', 'constraint', 'acceptance_criterion')),
    title TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    scope_json TEXT NOT NULL DEFAULT '[]',
    status TEXT NOT NULL DEFAULT 'suggested'
        CHECK (status IN ('suggested', 'promoted', 'dismissed')),
    was_edited INTEGER NOT NULL DEFAULT 0,
    promoted_item_id TEXT NULL REFERENCES context_items(id) ON DELETE SET NULL,
    evidence_id TEXT NULL REFERENCES evidence(id) ON DELETE SET NULL,
    discovered_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (project_id, relative_path, title)
);

CREATE INDEX IF NOT EXISTS idx_discovered_candidates_project ON discovered_candidates(project_id, status);

PRAGMA user_version = 5;
