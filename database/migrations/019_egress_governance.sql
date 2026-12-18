-- Etapa 6.3 (Micro-commit 1): tabelas aditivas e imutáveis de governança pré-egresso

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

PRAGMA user_version = 19;
