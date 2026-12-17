CREATE TABLE IF NOT EXISTS mission_executions (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    mission_id TEXT NOT NULL,
    envelope_id TEXT NOT NULL REFERENCES mission_envelopes(id) ON DELETE RESTRICT,
    base_commit_sha TEXT NOT NULL,
    result_state_hash TEXT NOT NULL DEFAULT '',
    termination_state TEXT NOT NULL,
    exit_code INTEGER,
    stdout TEXT NOT NULL DEFAULT '',
    stderr TEXT NOT NULL DEFAULT '',
    output_truncated INTEGER NOT NULL DEFAULT 0 CHECK (output_truncated IN (0, 1)),
    timed_out INTEGER NOT NULL DEFAULT 0 CHECK (timed_out IN (0, 1)),
    scope_allowed INTEGER NOT NULL DEFAULT 0 CHECK (scope_allowed IN (0, 1)),
    patch_discarded INTEGER NOT NULL DEFAULT 1 CHECK (patch_discarded IN (0, 1)),
    diff_text TEXT NOT NULL DEFAULT '',
    violations_json TEXT NOT NULL DEFAULT '[]',
    check_results_json TEXT NOT NULL DEFAULT '[]',
    evidence_ids_json TEXT NOT NULL DEFAULT '[]',
    final_status TEXT NOT NULL,
    error_message TEXT NOT NULL DEFAULT '',
    started_at TEXT NOT NULL,
    finished_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_me_project ON mission_executions(project_id, started_at DESC);
CREATE INDEX IF NOT EXISTS idx_me_envelope ON mission_executions(envelope_id);
CREATE INDEX IF NOT EXISTS idx_me_status ON mission_executions(final_status);

PRAGMA user_version = 14;
