-- Etapa 6.4A: correlação persistente de proposal_attempts, run_skill_usages e handoff em mission_executions

CREATE TABLE IF NOT EXISTS proposal_attempts (
    attempt_id TEXT PRIMARY KEY,
    trace_id TEXT NOT NULL,
    project_id TEXT NOT NULL,
    goal_id TEXT NULL,
    mission_id TEXT NOT NULL,
    envelope_id TEXT NOT NULL REFERENCES mission_envelopes(id) ON DELETE RESTRICT,
    attempt_number INTEGER NOT NULL CHECK (attempt_number >= 1),
    policy_egress_decision_id TEXT NULL REFERENCES egress_decisions(decision_id) ON DELETE RESTRICT,
    sealed_egress_decision_id TEXT NULL REFERENCES egress_decisions(decision_id) ON DELETE RESTRICT,
    authorization_ref TEXT NULL,
    egress_mode TEXT NULL,
    adapter_name TEXT NULL,
    provider TEXT NULL,
    model TEXT NULL,
    outcome_status TEXT NOT NULL CHECK (
        outcome_status IN (
            'BLOCKED_PRE_EGRESS',
            'EGRESS_DENIED',
            'ADAPTER_ERROR',
            'INVALID_OUTPUT',
            'PROPOSAL_INVALID',
            'PROPOSAL_VALID'
        )
    ),
    proposal_valid INTEGER NULL CHECK (
        (outcome_status = 'PROPOSAL_VALID' AND proposal_valid = 1)
        OR (outcome_status = 'PROPOSAL_INVALID' AND proposal_valid = 0)
        OR (outcome_status NOT IN ('PROPOSAL_VALID', 'PROPOSAL_INVALID') AND proposal_valid IS NULL)
    ),
    governance_action TEXT NULL,
    exit_code INTEGER NULL,
    termination_state TEXT NULL,
    stop_reason TEXT NULL,
    error_code TEXT NULL,
    sanitized_error TEXT NULL,
    started_at TEXT NOT NULL,
    finished_at TEXT NOT NULL,
    duration_ms INTEGER NULL,
    duration_source TEXT NOT NULL CHECK (duration_source IN ('MEASURED', 'UNAVAILABLE')),
    tokens_in INTEGER NULL CHECK (tokens_in IS NULL OR tokens_in >= 0),
    tokens_out INTEGER NULL CHECK (tokens_out IS NULL OR tokens_out >= 0),
    tokens_reasoning INTEGER NULL CHECK (tokens_reasoning IS NULL OR tokens_reasoning >= 0),
    tokens_cache_read INTEGER NULL CHECK (tokens_cache_read IS NULL OR tokens_cache_read >= 0),
    tokens_cache_write INTEGER NULL CHECK (tokens_cache_write IS NULL OR tokens_cache_write >= 0),
    tokens_source TEXT NOT NULL CHECK (
        tokens_source IN ('PROVIDER_REPORTED', 'ESTIMATED', 'MANUAL', 'UNAVAILABLE')
    ),
    cost_usd REAL NULL CHECK (cost_usd IS NULL OR cost_usd >= 0),
    cost_source TEXT NOT NULL CHECK (
        cost_source IN ('PROVIDER_REPORTED', 'ESTIMATED', 'MANUAL', 'UNAVAILABLE')
    ),
    ndjson_step_count INTEGER NOT NULL DEFAULT 0 CHECK (ndjson_step_count >= 0),
    UNIQUE (envelope_id, trace_id, attempt_number),
    CHECK (sealed_egress_decision_id IS NULL OR policy_egress_decision_id IS NOT NULL),
    CHECK (
        policy_egress_decision_id IS NULL
        OR sealed_egress_decision_id IS NULL
        OR policy_egress_decision_id != sealed_egress_decision_id
    ),
    CHECK (
        (duration_source = 'MEASURED' AND duration_ms IS NOT NULL AND duration_ms >= 0)
        OR (duration_source = 'UNAVAILABLE' AND duration_ms IS NULL)
    ),
    CHECK (
        tokens_source != 'UNAVAILABLE'
        OR (
            tokens_in IS NULL
            AND tokens_out IS NULL
            AND tokens_reasoning IS NULL
            AND tokens_cache_read IS NULL
            AND tokens_cache_write IS NULL
        )
    ),
    CHECK (cost_source != 'UNAVAILABLE' OR cost_usd IS NULL),
    CHECK (
        length(trim(attempt_id)) > 0
        AND length(trim(trace_id)) > 0
        AND length(trim(project_id)) > 0
        AND length(trim(mission_id)) > 0
    )
);

CREATE INDEX IF NOT EXISTS idx_pa_envelope_trace
    ON proposal_attempts(envelope_id, trace_id, attempt_number);

CREATE TRIGGER IF NOT EXISTS trg_pa_validate_egress_refs
BEFORE INSERT ON proposal_attempts
BEGIN
    SELECT CASE
        WHEN NEW.policy_egress_decision_id IS NOT NULL AND NOT EXISTS (
            SELECT 1 FROM egress_decisions
            WHERE decision_id = NEW.policy_egress_decision_id
              AND execution_ref = NEW.attempt_id
              AND envelope_id = NEW.envelope_id
        ) THEN RAISE(ABORT, 'invalid_policy_egress_ref')
    END;
    SELECT CASE
        WHEN NEW.sealed_egress_decision_id IS NOT NULL AND NOT EXISTS (
            SELECT 1 FROM egress_decisions
            WHERE decision_id = NEW.sealed_egress_decision_id
              AND execution_ref = NEW.attempt_id
              AND envelope_id = NEW.envelope_id
        ) THEN RAISE(ABORT, 'invalid_sealed_egress_ref')
    END;
END;

CREATE TRIGGER IF NOT EXISTS trg_pa_no_update
BEFORE UPDATE ON proposal_attempts
BEGIN
    SELECT RAISE(ABORT, 'append_only_violation');
END;

CREATE TRIGGER IF NOT EXISTS trg_pa_no_delete
BEFORE DELETE ON proposal_attempts
BEGIN
    SELECT RAISE(ABORT, 'append_only_violation');
END;

CREATE TABLE IF NOT EXISTS run_skill_usages (
    id TEXT PRIMARY KEY,
    trace_id TEXT NOT NULL,
    envelope_id TEXT NOT NULL REFERENCES mission_envelopes(id) ON DELETE RESTRICT,
    attempt_id TEXT NULL REFERENCES proposal_attempts(attempt_id) ON DELETE RESTRICT,
    execution_id TEXT NULL REFERENCES mission_executions(id) ON DELETE RESTRICT,
    skill_id TEXT NOT NULL REFERENCES skills(id) ON DELETE RESTRICT,
    skill_name TEXT NOT NULL,
    skill_commit_sha TEXT NOT NULL,
    skill_content_hash TEXT NOT NULL,
    usage_source TEXT NOT NULL CHECK (usage_source IN ('EXPLICIT_REQUEST', 'PACKAGE_RESOLVED')),
    recorded_at TEXT NOT NULL,
    CHECK (attempt_id IS NOT NULL OR execution_id IS NOT NULL),
    CHECK (
        length(trim(id)) > 0
        AND length(trim(trace_id)) > 0
        AND length(trim(skill_name)) > 0
        AND length(trim(skill_commit_sha)) > 0
        AND length(trim(skill_content_hash)) > 0
    )
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_rsu_attempt_skill
    ON run_skill_usages(attempt_id, skill_id)
    WHERE execution_id IS NULL;

CREATE UNIQUE INDEX IF NOT EXISTS idx_rsu_exec_skill
    ON run_skill_usages(execution_id, skill_id)
    WHERE attempt_id IS NULL;

CREATE UNIQUE INDEX IF NOT EXISTS idx_rsu_both_skill
    ON run_skill_usages(attempt_id, execution_id, skill_id)
    WHERE attempt_id IS NOT NULL AND execution_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_rsu_attempt ON run_skill_usages(attempt_id);
CREATE INDEX IF NOT EXISTS idx_rsu_execution ON run_skill_usages(execution_id);

CREATE TRIGGER IF NOT EXISTS trg_rsu_validate_links
BEFORE INSERT ON run_skill_usages
BEGIN
    SELECT CASE
        WHEN NEW.attempt_id IS NOT NULL AND NOT EXISTS (
            SELECT 1 FROM proposal_attempts
            WHERE attempt_id = NEW.attempt_id
              AND envelope_id = NEW.envelope_id
              AND trace_id = NEW.trace_id
        ) THEN RAISE(ABORT, 'invalid_skill_usage_attempt_link')
    END;
    SELECT CASE
        WHEN NEW.execution_id IS NOT NULL AND NOT EXISTS (
            SELECT 1 FROM mission_executions
            WHERE id = NEW.execution_id
              AND envelope_id = NEW.envelope_id
              AND trace_id = NEW.trace_id
              AND (NEW.attempt_id IS NULL OR proposal_attempt_id = NEW.attempt_id)
        ) THEN RAISE(ABORT, 'invalid_skill_usage_execution_link')
    END;
END;

CREATE TRIGGER IF NOT EXISTS trg_rsu_no_update
BEFORE UPDATE ON run_skill_usages
BEGIN
    SELECT RAISE(ABORT, 'append_only_violation');
END;

CREATE TRIGGER IF NOT EXISTS trg_rsu_no_delete
BEFORE DELETE ON run_skill_usages
BEGIN
    SELECT RAISE(ABORT, 'append_only_violation');
END;

ALTER TABLE mission_executions
    ADD COLUMN proposal_attempt_id TEXT NULL REFERENCES proposal_attempts(attempt_id) ON DELETE RESTRICT;

ALTER TABLE mission_executions
    ADD COLUMN trace_id TEXT NULL;

CREATE INDEX IF NOT EXISTS idx_me_proposal_attempt ON mission_executions(proposal_attempt_id);
CREATE INDEX IF NOT EXISTS idx_me_trace ON mission_executions(trace_id);

PRAGMA user_version = 20;
