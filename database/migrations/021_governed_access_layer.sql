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
    CHECK (substr(credential_hash, 1, 7) = 'sha256:' AND length(credential_hash) = 71),
    CHECK (replaces_token_id IS NULL OR replaces_token_id <> token_id)
);

CREATE INDEX IF NOT EXISTS idx_mcp_cred_hash ON mcp_client_credentials(credential_hash);
CREATE INDEX IF NOT EXISTS idx_mcp_cred_client ON mcp_client_credentials(client_id_institutional);
CREATE INDEX IF NOT EXISTS idx_mcp_cred_replaces ON mcp_client_credentials(replaces_token_id);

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
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_mcp_audit_event_type_seq ON mcp_audit_events(event_type, seq DESC);
CREATE INDEX IF NOT EXISTS idx_mcp_audit_client_seq ON mcp_audit_events(client_id_institutional, seq DESC);
CREATE INDEX IF NOT EXISTS idx_mcp_audit_project_seq ON mcp_audit_events(project_id, seq DESC);
CREATE INDEX IF NOT EXISTS idx_mcp_audit_token_seq ON mcp_audit_events(token_id, seq DESC);
CREATE INDEX IF NOT EXISTS idx_mcp_audit_request ON mcp_audit_events(request_id);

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

PRAGMA user_version = 21;
