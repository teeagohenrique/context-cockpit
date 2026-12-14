CREATE UNIQUE INDEX IF NOT EXISTS idx_srr_decision_unique
    ON skill_resource_revocations(decision_id);

PRAGMA user_version = 10;
