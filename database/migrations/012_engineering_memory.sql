CREATE TABLE IF NOT EXISTS engineering_memory (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    memory_type TEXT NOT NULL,
    title TEXT NOT NULL,
    summary TEXT NOT NULL,
    origin_kind TEXT NOT NULL,
    origin_ref TEXT NOT NULL,
    author TEXT NOT NULL,
    mission_id TEXT,
    envelope_id TEXT REFERENCES mission_envelopes(id) ON DELETE SET NULL,
    payload_json TEXT NOT NULL,
    tags_json TEXT NOT NULL DEFAULT '[]',
    scope_json TEXT NOT NULL DEFAULT '[]',
    evidence_ids_json TEXT NOT NULL DEFAULT '[]',
    transient_env_failure INTEGER NOT NULL DEFAULT 0 CHECK (transient_env_failure IN (0, 1)),
    validity_status TEXT NOT NULL,
    review_state TEXT NOT NULL,
    reviewed_by TEXT,
    reviewed_at TEXT,
    review_rationale TEXT,
    supersedes_memory_id TEXT REFERENCES engineering_memory(id) ON DELETE RESTRICT,
    version INTEGER NOT NULL DEFAULT 1 CHECK (version >= 1),
    content_hash TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_em_project ON engineering_memory(project_id);
CREATE INDEX IF NOT EXISTS idx_em_type ON engineering_memory(project_id, memory_type);
CREATE INDEX IF NOT EXISTS idx_em_validity ON engineering_memory(project_id, validity_status);
CREATE INDEX IF NOT EXISTS idx_em_review ON engineering_memory(project_id, review_state);
CREATE INDEX IF NOT EXISTS idx_em_envelope ON engineering_memory(envelope_id);

CREATE TABLE IF NOT EXISTS engineering_memory_events (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    id TEXT NOT NULL UNIQUE,
    memory_id TEXT NOT NULL REFERENCES engineering_memory(id) ON DELETE CASCADE,
    event_type TEXT NOT NULL,
    from_validity TEXT,
    to_validity TEXT NOT NULL,
    from_review TEXT,
    to_review TEXT NOT NULL,
    actor TEXT NOT NULL,
    rationale TEXT NOT NULL,
    recorded_at TEXT NOT NULL,
    CHECK (length(trim(actor)) > 0),
    CHECK (length(trim(rationale)) > 0)
);

CREATE INDEX IF NOT EXISTS idx_eme_memory_seq ON engineering_memory_events(memory_id, seq);

CREATE TRIGGER IF NOT EXISTS trg_eme_no_update
BEFORE UPDATE ON engineering_memory_events
BEGIN
    SELECT RAISE(ABORT, 'append_only_violation');
END;

CREATE TRIGGER IF NOT EXISTS trg_eme_no_delete
BEFORE DELETE ON engineering_memory_events
BEGIN
    SELECT RAISE(ABORT, 'append_only_violation');
END;

PRAGMA user_version = 12;
