-- Onda 2A (AUD-006): Grants MCP execution-bound e auditoria correlacionada (SQLite v23)

ALTER TABLE mcp_client_credentials
    ADD COLUMN grant_scope TEXT NOT NULL DEFAULT 'legacy_project'
    CHECK (grant_scope IN ('legacy_project', 'execution_bound'));
ALTER TABLE mcp_client_credentials ADD COLUMN mission_id TEXT NULL;
ALTER TABLE mcp_client_credentials
    ADD COLUMN envelope_id TEXT NULL REFERENCES mission_envelopes(id) ON DELETE RESTRICT;
ALTER TABLE mcp_client_credentials
    ADD COLUMN execution_id TEXT NULL REFERENCES mission_executions(id) ON DELETE RESTRICT;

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

ALTER TABLE mcp_audit_events ADD COLUMN mission_id TEXT NULL;
ALTER TABLE mcp_audit_events ADD COLUMN envelope_id TEXT NULL;
ALTER TABLE mcp_audit_events ADD COLUMN execution_id TEXT NULL;

CREATE INDEX IF NOT EXISTS idx_mcp_audit_mission_exec
    ON mcp_audit_events(mission_id, envelope_id, execution_id);

PRAGMA user_version = 23;
