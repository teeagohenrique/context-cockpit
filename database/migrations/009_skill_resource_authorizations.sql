-- Migration 009: Autorização granular append-only de recursos N3 (ADR-018)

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

CREATE INDEX IF NOT EXISTS idx_srr_decision ON skill_resource_revocations(decision_id);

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

PRAGMA user_version = 9;
