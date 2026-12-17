CREATE TABLE IF NOT EXISTS goal_plans (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    goal_id TEXT NOT NULL,
    objective TEXT NOT NULL,
    package_id TEXT REFERENCES packages(id) ON DELETE SET NULL,
    planning_verdict TEXT NOT NULL,
    verdict_reason TEXT NOT NULL DEFAULT '',
    max_missions_per_goal INTEGER NOT NULL CHECK (max_missions_per_goal >= 1),
    max_total_retries_per_goal INTEGER NOT NULL CHECK (max_total_retries_per_goal >= 0),
    missions_created_count INTEGER NOT NULL DEFAULT 0 CHECK (missions_created_count >= 0),
    retries_used_count INTEGER NOT NULL DEFAULT 0 CHECK (retries_used_count >= 0),
    status TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_gp_project ON goal_plans(project_id);
CREATE INDEX IF NOT EXISTS idx_gp_goal ON goal_plans(project_id, goal_id);

CREATE TABLE IF NOT EXISTS goal_plan_steps (
    id TEXT PRIMARY KEY,
    plan_id TEXT NOT NULL REFERENCES goal_plans(id) ON DELETE CASCADE,
    step_order INTEGER NOT NULL CHECK (step_order >= 0),
    step_key TEXT NOT NULL,
    mission_id TEXT NOT NULL,
    envelope_id TEXT NOT NULL REFERENCES mission_envelopes(id) ON DELETE RESTRICT,
    depends_on_json TEXT NOT NULL DEFAULT '[]',
    status TEXT NOT NULL,
    UNIQUE (plan_id, step_order),
    UNIQUE (plan_id, step_key)
);

CREATE INDEX IF NOT EXISTS idx_gps_plan ON goal_plan_steps(plan_id, step_order);

PRAGMA user_version = 13;
