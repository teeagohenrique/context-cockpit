-- Cockpit de Contexto — Schema SQLite v1 (Marco 1)
-- Alinhado a docs/DOMAIN_MODEL.md v1.0 e docs/PRODUCT_SPEC.md v1.1

PRAGMA foreign_keys = ON;
PRAGMA user_version = 23;

CREATE TABLE IF NOT EXISTS projects (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    north_star TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    source_root TEXT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS stages (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE RESTRICT,
    parent_stage_id TEXT NULL REFERENCES stages(id) ON DELETE SET NULL,
    title TEXT NOT NULL,
    objective TEXT NOT NULL,
    scope_json TEXT NOT NULL DEFAULT '[]',
    done_criteria_json TEXT NOT NULL DEFAULT '[]',
    status TEXT NOT NULL DEFAULT 'active'
        CHECK (status IN ('draft', 'active', 'completed', 'archived')),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_stages_project_id ON stages(project_id);

CREATE TABLE IF NOT EXISTS context_items (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE RESTRICT,
    stage_id TEXT NULL REFERENCES stages(id) ON DELETE SET NULL,
    item_type TEXT NOT NULL
        CHECK (item_type IN ('hard_fact', 'narrative_summary', 'constraint', 'acceptance_criterion')),
    title TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    scope_json TEXT NOT NULL DEFAULT '[]',
    lifecycle_state TEXT NOT NULL DEFAULT 'captured'
        CHECK (lifecycle_state IN ('captured', 'in_review', 'approved', 'review_required', 'superseded', 'revoked')),
    verification_state TEXT NOT NULL DEFAULT 'unverified'
        CHECK (verification_state IN ('unverified', 'supported', 'verified', 'contradicted', 'not_applicable')),
    mandatory INTEGER NOT NULL DEFAULT 0 CHECK (mandatory IN (0, 1)),
    author TEXT NOT NULL DEFAULT 'human',
    version INTEGER NOT NULL DEFAULT 1,
    supersedes_id TEXT NULL REFERENCES context_items(id) ON DELETE SET NULL,
    content_hash TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_context_items_project ON context_items(project_id);
CREATE INDEX IF NOT EXISTS idx_context_items_stage ON context_items(stage_id);
CREATE INDEX IF NOT EXISTS idx_context_items_state ON context_items(lifecycle_state);

CREATE TABLE IF NOT EXISTS packages (
    id TEXT PRIMARY KEY,
    stage_id TEXT NOT NULL REFERENCES stages(id) ON DELETE RESTRICT,
    version INTEGER NOT NULL,
    route TEXT NOT NULL CHECK (route IN ('focus', 'coverage')),
    schema_version TEXT NOT NULL DEFAULT '1.0',
    compiler_version TEXT NOT NULL,
    budget_limit INTEGER NOT NULL,
    fixed_tokens INTEGER NOT NULL,
    required_tokens INTEGER NOT NULL,
    estimated_tokens INTEGER NOT NULL,
    estimator TEXT NOT NULL,
    precision TEXT NOT NULL CHECK (precision IN ('exact', 'estimated')),
    status TEXT NOT NULL DEFAULT 'draft' CHECK (status IN ('draft', 'approved', 'superseded')),
    snapshot_json TEXT NOT NULL,
    markdown_render TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    approved_by TEXT NULL,
    approved_at TEXT NULL,
    approval_rationale TEXT NULL,
    overrides_json TEXT NOT NULL DEFAULT '[]',
    declared_actor TEXT NULL,
    authenticated_principal TEXT NULL,
    auth_mechanism TEXT NULL,
    human_confirmation_evidence TEXT NULL,
    created_at TEXT NOT NULL,
    UNIQUE (stage_id, version)
);

CREATE INDEX IF NOT EXISTS idx_packages_stage ON packages(stage_id);

CREATE TABLE IF NOT EXISTS decisions (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE RESTRICT,
    stage_id TEXT NULL REFERENCES stages(id) ON DELETE SET NULL,
    statement TEXT NOT NULL,
    rationale TEXT NOT NULL,
    scope_json TEXT NOT NULL DEFAULT '[]',
    author TEXT NOT NULL DEFAULT 'human',
    lifecycle_state TEXT NOT NULL DEFAULT 'approved'
        CHECK (lifecycle_state IN ('captured', 'in_review', 'approved', 'review_required', 'superseded', 'revoked')),
    verification_state TEXT NOT NULL DEFAULT 'not_applicable'
        CHECK (verification_state IN ('unverified', 'supported', 'verified', 'contradicted', 'not_applicable')),
    mandatory INTEGER NOT NULL DEFAULT 0 CHECK (mandatory IN (0, 1)),
    approved_at TEXT NOT NULL,
    supersedes_id TEXT NULL REFERENCES decisions(id) ON DELETE SET NULL,
    package_id TEXT NULL REFERENCES packages(id) ON DELETE SET NULL,
    revocation_rationale TEXT NULL,
    revoked_at TEXT NULL
);

CREATE INDEX IF NOT EXISTS idx_decisions_project ON decisions(project_id);
CREATE INDEX IF NOT EXISTS idx_decisions_stage ON decisions(stage_id);

CREATE TABLE IF NOT EXISTS evidence (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE RESTRICT,
    source_type TEXT NOT NULL
        CHECK (source_type IN ('local_file', 'git_commit', 'url', 'test_run', 'manual_note', 'document')),
    locator TEXT NOT NULL,
    source_root TEXT NULL,
    commit_sha TEXT NULL,
    content_hash TEXT NULL,
    observed_at TEXT NOT NULL,
    verification_method TEXT NOT NULL DEFAULT 'manual_inspection',
    notes TEXT NOT NULL DEFAULT '',
    selector TEXT NULL,
    excerpt_hash TEXT NULL,
    revalidated_by TEXT NULL,
    revalidated_at TEXT NULL,
    previous_content_hash TEXT NULL
);

CREATE INDEX IF NOT EXISTS idx_evidence_project ON evidence(project_id);

CREATE TABLE IF NOT EXISTS context_item_evidence (
    id TEXT PRIMARY KEY,
    evidence_id TEXT NOT NULL REFERENCES evidence(id) ON DELETE CASCADE,
    context_item_id TEXT NULL REFERENCES context_items(id) ON DELETE CASCADE,
    decision_id TEXT NULL REFERENCES decisions(id) ON DELETE CASCADE,
    relation_type TEXT NOT NULL
        CHECK (relation_type IN ('supports', 'derived_from', 'contradicts', 'verifies')),
    created_at TEXT NOT NULL,
    CHECK (
        (context_item_id IS NOT NULL AND decision_id IS NULL)
        OR (context_item_id IS NULL AND decision_id IS NOT NULL)
    )
);

CREATE INDEX IF NOT EXISTS idx_cie_evidence ON context_item_evidence(evidence_id);
CREATE INDEX IF NOT EXISTS idx_cie_item ON context_item_evidence(context_item_id);
CREATE INDEX IF NOT EXISTS idx_cie_decision ON context_item_evidence(decision_id);

CREATE TABLE IF NOT EXISTS context_relations (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE RESTRICT,
    from_entity_type TEXT NOT NULL CHECK (from_entity_type IN ('context_item', 'decision')),
    from_entity_id TEXT NOT NULL,
    to_entity_type TEXT NOT NULL CHECK (to_entity_type IN ('context_item', 'decision')),
    to_entity_id TEXT NOT NULL,
    relation_type TEXT NOT NULL
        CHECK (relation_type IN ('depends_on', 'contradicts', 'supersedes', 'related_to', 'accepted_as')),
    created_by TEXT NOT NULL DEFAULT 'human',
    created_at TEXT NOT NULL,
    CHECK (NOT (from_entity_type = to_entity_type AND from_entity_id = to_entity_id)),
    UNIQUE (project_id, from_entity_type, from_entity_id, to_entity_type, to_entity_id, relation_type)
);

CREATE INDEX IF NOT EXISTS idx_relations_project ON context_relations(project_id);

CREATE TABLE IF NOT EXISTS skills (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    description TEXT NOT NULL,
    body_markdown TEXT NOT NULL,
    resources_json TEXT NOT NULL DEFAULT '[]',
    tags_json TEXT NOT NULL DEFAULT '[]',
    compatible_harnesses_json TEXT NOT NULL DEFAULT '[]',
    repo_url TEXT NOT NULL,
    skill_path TEXT NOT NULL,
    commit_sha TEXT NOT NULL,
    license TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    permissions_declared_json TEXT NOT NULL DEFAULT '[]',
    review_state TEXT NOT NULL DEFAULT 'in_review'
        CHECK (review_state IN ('captured', 'in_review', 'approved', 'review_required', 'superseded', 'revoked')),
    risk_notes TEXT NOT NULL DEFAULT '',
    reviewed_by TEXT NULL,
    reviewed_at TEXT NULL
);

CREATE TABLE IF NOT EXISTS project_skills (
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    skill_id TEXT NOT NULL REFERENCES skills(id) ON DELETE CASCADE,
    enabled INTEGER NOT NULL DEFAULT 0 CHECK (enabled IN (0, 1)),
    approved_by TEXT NOT NULL,
    approved_at TEXT NOT NULL,
    PRIMARY KEY (project_id, skill_id)
);

CREATE TABLE IF NOT EXISTS package_items (
    id TEXT PRIMARY KEY,
    package_id TEXT NOT NULL REFERENCES packages(id) ON DELETE CASCADE,
    entity_type TEXT NOT NULL CHECK (entity_type IN ('context_item', 'decision', 'skill')),
    entity_id TEXT NOT NULL,
    decision TEXT NOT NULL CHECK (decision IN ('included', 'excluded')),
    included_level TEXT NULL CHECK (included_level IN ('full', 'compact', 'N1', 'N2', 'N3')),
    reason_code TEXT NOT NULL,
    reason_text TEXT NOT NULL,
    estimated_tokens INTEGER NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_package_items_pkg ON package_items(package_id);

CREATE TABLE IF NOT EXISTS outcomes (
    id TEXT PRIMARY KEY,
    package_id TEXT NOT NULL REFERENCES packages(id) ON DELETE RESTRICT,
    harness TEXT NOT NULL,
    result TEXT NOT NULL CHECK (result IN ('success', 'partial', 'failed', 'aborted')),
    tests_summary TEXT NOT NULL DEFAULT '',
    actual_tokens INTEGER NULL,
    measurement_source TEXT NULL,
    prep_time_minutes REAL NULL,
    task_label TEXT NOT NULL DEFAULT '',
    alternative_route_note TEXT NOT NULL DEFAULT '',
    context_sufficiency TEXT NOT NULL DEFAULT 'not_assessed'
        CHECK (context_sufficiency IN ('sufficient', 'insufficient', 'not_assessed')),
    missing_context_categories TEXT NOT NULL DEFAULT '[]',
    missing_context TEXT NOT NULL DEFAULT '',
    unnecessary_context TEXT NOT NULL DEFAULT '',
    rework_notes TEXT NOT NULL DEFAULT '',
    recorded_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_outcomes_package ON outcomes(package_id);

CREATE TABLE IF NOT EXISTS approval_idempotency (
    idempotency_key TEXT PRIMARY KEY,
    request_fingerprint TEXT NOT NULL,
    package_id TEXT NOT NULL REFERENCES packages(id) ON DELETE CASCADE,
    created_at TEXT NOT NULL
);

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
    payload_edited INTEGER NOT NULL DEFAULT 0,
    review_duration_seconds REAL NULL,
    promoted_item_id TEXT NULL REFERENCES context_items(id) ON DELETE SET NULL,
    evidence_id TEXT NULL REFERENCES evidence(id) ON DELETE SET NULL,
    discovered_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (project_id, relative_path, title)
);

CREATE INDEX IF NOT EXISTS idx_discovered_candidates_project ON discovered_candidates(project_id, status);

CREATE TABLE IF NOT EXISTS skill_resource_authorizations (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    id TEXT NOT NULL UNIQUE,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    skill_id TEXT NOT NULL REFERENCES skills(id) ON DELETE CASCADE,
    resource_path TEXT NOT NULL,
    authorized_skill_commit_sha TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    state TEXT NOT NULL CHECK (state IN ('not_reviewed', 'pending', 'authorized', 'denied')),
    decided_by TEXT NOT NULL DEFAULT 'human',
    decided_at TEXT NOT NULL,
    rationale TEXT NOT NULL DEFAULT '',
    declared_actor TEXT NULL,
    authenticated_principal TEXT NULL,
    auth_mechanism TEXT NULL,
    human_confirmation_evidence TEXT NULL,
    CHECK (state != 'denied' OR length(trim(rationale)) > 0)
);

CREATE INDEX IF NOT EXISTS idx_sra_identity
    ON skill_resource_authorizations(project_id, skill_id, resource_path, content_hash, seq);

CREATE TABLE IF NOT EXISTS skill_resource_revocations (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    id TEXT NOT NULL UNIQUE,
    decision_id TEXT NOT NULL REFERENCES skill_resource_authorizations(id) ON DELETE RESTRICT,
    revoked_by TEXT NOT NULL DEFAULT 'human',
    revoked_at TEXT NOT NULL,
    rationale TEXT NOT NULL,
    CHECK (length(trim(rationale)) > 0)
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_srr_decision_unique ON skill_resource_revocations(decision_id);

CREATE TRIGGER IF NOT EXISTS trg_sra_no_update
BEFORE UPDATE ON skill_resource_authorizations
BEGIN
    SELECT RAISE(ABORT, 'append_only_violation');
END;

CREATE TRIGGER IF NOT EXISTS trg_sra_no_delete
BEFORE DELETE ON skill_resource_authorizations
BEGIN
    SELECT RAISE(ABORT, 'append_only_violation');
END;

CREATE TRIGGER IF NOT EXISTS trg_srr_no_update
BEFORE UPDATE ON skill_resource_revocations
BEGIN
    SELECT RAISE(ABORT, 'append_only_violation');
END;

CREATE TRIGGER IF NOT EXISTS trg_srr_no_delete
BEFORE DELETE ON skill_resource_revocations
BEGIN
    SELECT RAISE(ABORT, 'append_only_violation');
END;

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
    declared_actor TEXT NULL,
    authenticated_principal TEXT NULL,
    auth_mechanism TEXT NULL,
    human_confirmation_evidence TEXT NULL,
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
    finished_at TEXT,
    declared_actor TEXT NULL,
    authenticated_principal TEXT NULL,
    auth_mechanism TEXT NULL,
    human_confirmation_evidence TEXT NULL,
    proposal_attempt_id TEXT NULL REFERENCES proposal_attempts(attempt_id) ON DELETE RESTRICT,
    trace_id TEXT NULL,
    primary_cleanup_status TEXT NULL
        CHECK (primary_cleanup_status IS NULL OR primary_cleanup_status IN ('verified', 'failed'))
);

CREATE INDEX IF NOT EXISTS idx_me_project ON mission_executions(project_id, started_at DESC);
CREATE INDEX IF NOT EXISTS idx_me_envelope ON mission_executions(envelope_id);
CREATE INDEX IF NOT EXISTS idx_me_status ON mission_executions(final_status);
CREATE INDEX IF NOT EXISTS idx_me_proposal_attempt ON mission_executions(proposal_attempt_id);
CREATE INDEX IF NOT EXISTS idx_me_trace ON mission_executions(trace_id);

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
    declared_actor TEXT NULL,
    authenticated_principal TEXT NULL,
    auth_mechanism TEXT NULL,
    human_confirmation_evidence TEXT NULL,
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

CREATE TABLE IF NOT EXISTS egress_authorizations (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    authorization_ref TEXT NOT NULL UNIQUE,
    envelope_id TEXT NOT NULL,
    package_hash TEXT NOT NULL,
    provider TEXT NOT NULL,
    model TEXT NOT NULL,
    endpoint TEXT NOT NULL,
    purpose TEXT NOT NULL,
    operation TEXT NOT NULL,
    declared_actor TEXT NULL,
    authenticated_principal TEXT NULL,
    auth_mechanism TEXT NULL,
    human_confirmation_evidence TEXT NULL,
    expires_at TEXT NOT NULL,
    created_at TEXT NOT NULL,
    CHECK (length(trim(authorization_ref)) > 0),
    CHECK (length(trim(envelope_id)) > 0),
    CHECK (length(trim(package_hash)) > 0),
    CHECK (length(trim(provider)) > 0),
    CHECK (length(trim(model)) > 0),
    CHECK (length(trim(endpoint)) > 0),
    CHECK (length(trim(purpose)) > 0),
    CHECK (length(trim(operation)) > 0)
);

CREATE INDEX IF NOT EXISTS idx_ea_envelope_created
    ON egress_authorizations(envelope_id, created_at DESC);

CREATE TRIGGER IF NOT EXISTS trg_ea_no_update
BEFORE UPDATE ON egress_authorizations
BEGIN
    SELECT RAISE(ABORT, 'append_only_violation');
END;

CREATE TRIGGER IF NOT EXISTS trg_ea_no_delete
BEFORE DELETE ON egress_authorizations
BEGIN
    SELECT RAISE(ABORT, 'append_only_violation');
END;

CREATE TABLE IF NOT EXISTS egress_decisions (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    decision_id TEXT NOT NULL UNIQUE,
    envelope_id TEXT NOT NULL,
    authorization_ref TEXT NULL,
    package_hash TEXT NOT NULL,
    expected_package_hash TEXT NULL,
    mode TEXT NOT NULL CHECK (mode IN ('local_only', 'cloud_allowlisted')),
    provider TEXT NOT NULL,
    model TEXT NOT NULL,
    endpoint TEXT NOT NULL,
    purpose TEXT NOT NULL,
    operation TEXT NOT NULL,
    authenticated_principal TEXT NULL,
    allowed INTEGER NOT NULL CHECK (allowed IN (0, 1)),
    reason_code TEXT NOT NULL,
    excluded_paths_json TEXT NOT NULL DEFAULT '[]',
    secret_findings_count INTEGER NOT NULL DEFAULT 0 CHECK (secret_findings_count >= 0),
    execution_ref TEXT NULL,
    created_at TEXT NOT NULL,
    CHECK (length(trim(decision_id)) > 0),
    CHECK (length(trim(envelope_id)) > 0),
    CHECK (length(trim(package_hash)) > 0),
    CHECK (length(trim(reason_code)) > 0)
);

CREATE INDEX IF NOT EXISTS idx_ed_envelope_seq
    ON egress_decisions(envelope_id, seq DESC);

CREATE INDEX IF NOT EXISTS idx_ed_auth_seq
    ON egress_decisions(authorization_ref, seq DESC);

CREATE TRIGGER IF NOT EXISTS trg_ed_no_update
BEFORE UPDATE ON egress_decisions
BEGIN
    SELECT RAISE(ABORT, 'append_only_violation');
END;

CREATE TRIGGER IF NOT EXISTS trg_ed_no_delete
BEFORE DELETE ON egress_decisions
BEGIN
    SELECT RAISE(ABORT, 'append_only_violation');
END;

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

-- Etapa D (Marco 6.3): Governed Access Layer — credenciais, revogações e auditoria MCP
-- Aditivo e imutável. Não altera tabelas institucionais existentes.

CREATE TABLE IF NOT EXISTS mcp_client_credentials (
    token_id TEXT PRIMARY KEY CHECK (length(trim(token_id)) > 0),
    credential_hash TEXT NOT NULL UNIQUE CHECK (length(trim(credential_hash)) > 0),
    client_id_institutional TEXT NOT NULL CHECK (length(trim(client_id_institutional)) > 0),
    allowed_purposes TEXT NOT NULL DEFAULT '[]',
    allowed_projects TEXT NOT NULL DEFAULT '[]',
    allowed_tools TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL,
    expires_at TEXT NULL,
    replaces_token_id TEXT NULL REFERENCES mcp_client_credentials(token_id) ON DELETE RESTRICT,
    grant_scope TEXT NOT NULL DEFAULT 'legacy_project'
        CHECK (grant_scope IN ('legacy_project', 'execution_bound')),
    mission_id TEXT NULL,
    envelope_id TEXT NULL REFERENCES mission_envelopes(id) ON DELETE RESTRICT,
    execution_id TEXT NULL REFERENCES mission_executions(id) ON DELETE RESTRICT,
    CHECK (substr(credential_hash, 1, 7) = 'sha256:' AND length(credential_hash) = 71),
    CHECK (replaces_token_id IS NULL OR replaces_token_id <> token_id)
);

CREATE INDEX IF NOT EXISTS idx_mcp_cred_hash ON mcp_client_credentials(credential_hash);
CREATE INDEX IF NOT EXISTS idx_mcp_cred_client ON mcp_client_credentials(client_id_institutional);
CREATE INDEX IF NOT EXISTS idx_mcp_cred_replaces ON mcp_client_credentials(replaces_token_id);
CREATE INDEX IF NOT EXISTS idx_mcp_cred_scope ON mcp_client_credentials(grant_scope);
CREATE INDEX IF NOT EXISTS idx_mcp_cred_mission_exec
    ON mcp_client_credentials(mission_id, envelope_id, execution_id);

CREATE TRIGGER IF NOT EXISTS trg_mcp_cred_validate_scope
BEFORE INSERT ON mcp_client_credentials
BEGIN
    SELECT CASE
        WHEN NEW.grant_scope = 'legacy_project'
             AND (
                 NEW.mission_id IS NOT NULL
                 OR NEW.envelope_id IS NOT NULL
                 OR NEW.execution_id IS NOT NULL
             )
        THEN RAISE(ABORT, 'legacy_project_must_not_bind_mission')
        WHEN NEW.grant_scope = 'execution_bound'
             AND (
                 NEW.mission_id IS NULL OR TRIM(NEW.mission_id) = ''
                 OR NEW.envelope_id IS NULL OR TRIM(NEW.envelope_id) = ''
                 OR NEW.execution_id IS NULL OR TRIM(NEW.execution_id) = ''
                 OR NEW.expires_at IS NULL OR TRIM(NEW.expires_at) = ''
                 OR json_valid(NEW.allowed_projects) != 1
                 OR json_type(NEW.allowed_projects) != 'array'
                 OR json_array_length(NEW.allowed_projects) != 1
                 OR json_type(NEW.allowed_projects, '$[0]') != 'text'
                 OR TRIM(json_extract(NEW.allowed_projects, '$[0]')) = ''
                 OR NOT EXISTS (
                     SELECT 1 FROM mission_envelopes me
                     JOIN mission_executions mx ON mx.id = NEW.execution_id
                     WHERE me.id = NEW.envelope_id
                       AND me.mission_id = NEW.mission_id
                       AND mx.mission_id = NEW.mission_id
                       AND mx.envelope_id = NEW.envelope_id
                       AND me.project_id IS NOT NULL AND TRIM(me.project_id) != ''
                       AND mx.project_id IS NOT NULL AND TRIM(mx.project_id) != ''
                       AND me.project_id = mx.project_id
                       AND json_extract(NEW.allowed_projects, '$[0]') = me.project_id
                 )
             )
        THEN RAISE(ABORT, 'execution_bound_scope_violation')
    END;
END;

CREATE TABLE IF NOT EXISTS mcp_client_credential_revocations (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    revocation_id TEXT NOT NULL UNIQUE CHECK (length(trim(revocation_id)) > 0),
    token_id TEXT NOT NULL REFERENCES mcp_client_credentials(token_id) ON DELETE RESTRICT CHECK (length(trim(token_id)) > 0),
    revoked_by TEXT NOT NULL CHECK (length(trim(revoked_by)) > 0),
    revoked_at TEXT NOT NULL,
    rationale TEXT NOT NULL CHECK (length(trim(rationale)) > 0),
    replaced_by_token_id TEXT NULL REFERENCES mcp_client_credentials(token_id) ON DELETE RESTRICT,
    CHECK (replaced_by_token_id IS NULL OR replaced_by_token_id <> token_id),
    UNIQUE(token_id)
);

CREATE INDEX IF NOT EXISTS idx_mcp_rev_token ON mcp_client_credential_revocations(token_id);
CREATE INDEX IF NOT EXISTS idx_mcp_rev_seq ON mcp_client_credential_revocations(seq DESC);

CREATE TRIGGER IF NOT EXISTS trg_mcp_cred_rev_no_update
BEFORE UPDATE ON mcp_client_credential_revocations
BEGIN
    SELECT RAISE(ABORT, 'append_only_violation');
END;

CREATE TRIGGER IF NOT EXISTS trg_mcp_cred_rev_no_delete
BEFORE DELETE ON mcp_client_credential_revocations
BEGIN
    SELECT RAISE(ABORT, 'append_only_violation');
END;

CREATE TABLE IF NOT EXISTS mcp_audit_events (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id TEXT NOT NULL UNIQUE CHECK (length(trim(event_id)) > 0),
    event_type TEXT NOT NULL CHECK (event_type IN (
        'request_received', 'identity_authenticated', 'identity_rejected',
        'authorization_granted', 'authorization_denied',
        'disclosure_authorized', 'disclosure_denied',
        'delivery_attempted', 'transport_write_completed', 'transport_write_failed'
    )),
    timestamp TEXT NOT NULL,
    token_id TEXT NULL REFERENCES mcp_client_credentials(token_id) ON DELETE RESTRICT,
    client_id_institutional TEXT NULL,
    project_id TEXT NULL,
    tool TEXT NULL,
    request_id TEXT NULL,
    purpose TEXT NULL,
    decision TEXT NOT NULL CHECK (decision IN (
        'received', 'authenticated', 'rejected',
        'granted', 'denied', 'authorized',
        'attempted', 'completed', 'failed'
    )),
    reason_code TEXT NULL,
    policy TEXT NULL,
    delivery_result TEXT NULL CHECK (delivery_result IN ('completed', 'failed', 'not_attempted')),
    created_at TEXT NOT NULL,
    mission_id TEXT NULL,
    envelope_id TEXT NULL,
    execution_id TEXT NULL
);

CREATE INDEX IF NOT EXISTS idx_mcp_audit_event_type_seq ON mcp_audit_events(event_type, seq DESC);
CREATE INDEX IF NOT EXISTS idx_mcp_audit_client_seq ON mcp_audit_events(client_id_institutional, seq DESC);
CREATE INDEX IF NOT EXISTS idx_mcp_audit_project_seq ON mcp_audit_events(project_id, seq DESC);
CREATE INDEX IF NOT EXISTS idx_mcp_audit_token_seq ON mcp_audit_events(token_id, seq DESC);
CREATE INDEX IF NOT EXISTS idx_mcp_audit_request ON mcp_audit_events(request_id);
CREATE INDEX IF NOT EXISTS idx_mcp_audit_mission_exec
    ON mcp_audit_events(mission_id, envelope_id, execution_id);

CREATE TRIGGER IF NOT EXISTS trg_mcp_audit_no_update
BEFORE UPDATE ON mcp_audit_events
BEGIN
    SELECT RAISE(ABORT, 'append_only_violation');
END;

CREATE TRIGGER IF NOT EXISTS trg_mcp_audit_no_delete
BEFORE DELETE ON mcp_audit_events
BEGIN
    SELECT RAISE(ABORT, 'append_only_violation');
END;

CREATE TRIGGER IF NOT EXISTS trg_mcp_cred_no_update
BEFORE UPDATE ON mcp_client_credentials
BEGIN
    SELECT RAISE(ABORT, 'append_only_violation');
END;

CREATE TRIGGER IF NOT EXISTS trg_mcp_cred_no_delete
BEFORE DELETE ON mcp_client_credentials
BEGIN
    SELECT RAISE(ABORT, 'append_only_violation');
END;

