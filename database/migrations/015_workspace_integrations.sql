CREATE TABLE IF NOT EXISTS workspace_integrations (
    id TEXT PRIMARY KEY,
    execution_id TEXT NOT NULL UNIQUE REFERENCES mission_executions(id) ON DELETE RESTRICT,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    envelope_id TEXT NOT NULL REFERENCES mission_envelopes(id) ON DELETE RESTRICT,
    status TEXT NOT NULL,
    patch_hash TEXT NOT NULL,
    expected_base_commit_sha TEXT NOT NULL,
    observed_head_sha TEXT NOT NULL DEFAULT '',
    target_paths_json TEXT NOT NULL DEFAULT '[]',
    decided_by TEXT NOT NULL,
    decision_ref TEXT,
    rationale TEXT NOT NULL,
    error_message TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    CHECK (length(trim(decided_by)) > 0),
    CHECK (length(trim(rationale)) > 0)
);

CREATE INDEX IF NOT EXISTS idx_wi_project ON workspace_integrations(project_id);
CREATE INDEX IF NOT EXISTS idx_wi_status ON workspace_integrations(status);
CREATE UNIQUE INDEX IF NOT EXISTS idx_wi_exec_terminal_lock
    ON workspace_integrations(execution_id)
    WHERE status IN ('applying', 'applied', 'rejected', 'apply_failed', 'outcome_unknown');

CREATE TABLE IF NOT EXISTS workspace_integration_events (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    id TEXT NOT NULL UNIQUE,
    integration_id TEXT NOT NULL REFERENCES workspace_integrations(id) ON DELETE CASCADE,
    execution_id TEXT NOT NULL REFERENCES mission_executions(id) ON DELETE RESTRICT,
    action TEXT NOT NULL,
    from_status TEXT,
    to_status TEXT NOT NULL,
    actor TEXT NOT NULL,
    decision_ref TEXT,
    rationale TEXT NOT NULL,
    observed_head_sha TEXT NOT NULL DEFAULT '',
    recorded_at TEXT NOT NULL,
    CHECK (length(trim(actor)) > 0),
    CHECK (length(trim(rationale)) > 0)
);

CREATE INDEX IF NOT EXISTS idx_wie_integration_seq ON workspace_integration_events(integration_id, seq);
CREATE INDEX IF NOT EXISTS idx_wie_execution_seq ON workspace_integration_events(execution_id, seq);

CREATE TRIGGER IF NOT EXISTS trg_wie_no_update
BEFORE UPDATE ON workspace_integration_events
BEGIN
    SELECT RAISE(ABORT, 'append_only_violation');
END;

CREATE TRIGGER IF NOT EXISTS trg_wie_no_delete
BEFORE DELETE ON workspace_integration_events
BEGIN
    SELECT RAISE(ABORT, 'append_only_violation');
END;

PRAGMA user_version = 15;
