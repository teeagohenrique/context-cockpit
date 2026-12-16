CREATE TABLE IF NOT EXISTS mission_envelopes (
    id TEXT PRIMARY KEY,
    mission_id TEXT NOT NULL,
    envelope_version INTEGER NOT NULL CHECK (envelope_version >= 1),
    supersedes_envelope_id TEXT REFERENCES mission_envelopes(id) ON DELETE RESTRICT,
    goal_id TEXT NOT NULL,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    base_ref TEXT NOT NULL,
    objective TEXT NOT NULL,
    contract_json TEXT NOT NULL,
    status TEXT NOT NULL,
    envelope_hash TEXT NOT NULL,
    authorized_by TEXT,
    authorized_at TEXT,
    authorization_ref TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (mission_id, envelope_version)
);

CREATE INDEX IF NOT EXISTS idx_me_project ON mission_envelopes(project_id);
CREATE INDEX IF NOT EXISTS idx_me_mission ON mission_envelopes(mission_id);
CREATE INDEX IF NOT EXISTS idx_me_goal ON mission_envelopes(goal_id);
CREATE INDEX IF NOT EXISTS idx_me_status ON mission_envelopes(status);

CREATE TABLE IF NOT EXISTS mission_envelope_transitions (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    id TEXT NOT NULL UNIQUE,
    envelope_id TEXT NOT NULL REFERENCES mission_envelopes(id) ON DELETE CASCADE,
    from_status TEXT,
    to_status TEXT NOT NULL,
    actor TEXT NOT NULL,
    decision_ref TEXT,
    reason TEXT NOT NULL,
    recorded_at TEXT NOT NULL,
    CHECK (length(trim(actor)) > 0),
    CHECK (length(trim(reason)) > 0)
);

CREATE INDEX IF NOT EXISTS idx_met_envelope_seq ON mission_envelope_transitions(envelope_id, seq);

CREATE TRIGGER IF NOT EXISTS trg_met_no_update
BEFORE UPDATE ON mission_envelope_transitions
BEGIN
    SELECT RAISE(ABORT, 'append_only_violation');
END;

CREATE TRIGGER IF NOT EXISTS trg_met_no_delete
BEFORE DELETE ON mission_envelope_transitions
BEGIN
    SELECT RAISE(ABORT, 'append_only_violation');
END;

PRAGMA user_version = 11;
