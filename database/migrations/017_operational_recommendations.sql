CREATE TABLE IF NOT EXISTS operational_recommendation_decisions (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    id TEXT NOT NULL UNIQUE,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    recommendation_key TEXT NOT NULL,
    action_kind TEXT NOT NULL,
    decision TEXT NOT NULL CHECK (decision IN ('accepted', 'modified_and_accepted', 'rejected', 'deferred')),
    actor TEXT NOT NULL,
    rationale TEXT NOT NULL,
    modifications_json TEXT NOT NULL DEFAULT '{}',
    created_plan_id TEXT REFERENCES goal_plans(id) ON DELETE SET NULL,
    related_ids_json TEXT NOT NULL DEFAULT '[]',
    recorded_at TEXT NOT NULL,
    CHECK (length(trim(recommendation_key)) > 0),
    CHECK (length(trim(action_kind)) > 0),
    CHECK (length(trim(actor)) > 0),
    CHECK (length(trim(rationale)) > 0)
);

CREATE INDEX IF NOT EXISTS idx_ord_project_seq
    ON operational_recommendation_decisions(project_id, seq DESC);

CREATE INDEX IF NOT EXISTS idx_ord_project_key_seq
    ON operational_recommendation_decisions(project_id, recommendation_key, seq DESC);

CREATE UNIQUE INDEX IF NOT EXISTS idx_ord_terminal_lock
    ON operational_recommendation_decisions(project_id, recommendation_key)
    WHERE decision IN ('accepted', 'modified_and_accepted', 'rejected');

CREATE TRIGGER IF NOT EXISTS trg_ord_no_update
BEFORE UPDATE ON operational_recommendation_decisions
BEGIN
    SELECT RAISE(ABORT, 'append_only_violation');
END;

CREATE TRIGGER IF NOT EXISTS trg_ord_no_delete
BEFORE DELETE ON operational_recommendation_decisions
BEGIN
    SELECT RAISE(ABORT, 'append_only_violation');
END;

PRAGMA user_version = 17;
