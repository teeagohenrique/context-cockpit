CREATE TABLE IF NOT EXISTS evolution_snapshots (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    version INTEGER NOT NULL CHECK (version >= 1),
    label TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    actor TEXT NOT NULL,
    captured_at TEXT NOT NULL,
    snapshot_hash TEXT NOT NULL,
    metrics_json TEXT NOT NULL,
    state_json TEXT NOT NULL,
    UNIQUE (project_id, version),
    CHECK (length(trim(actor)) > 0)
);

CREATE INDEX IF NOT EXISTS idx_evs_project_version ON evolution_snapshots(project_id, version DESC);

CREATE TRIGGER IF NOT EXISTS trg_evs_no_update
BEFORE UPDATE ON evolution_snapshots
BEGIN
    SELECT RAISE(ABORT, 'append_only_violation');
END;

CREATE TRIGGER IF NOT EXISTS trg_evs_no_delete
BEFORE DELETE ON evolution_snapshots
BEGIN
    SELECT RAISE(ABORT, 'append_only_violation');
END;

PRAGMA user_version = 16;
