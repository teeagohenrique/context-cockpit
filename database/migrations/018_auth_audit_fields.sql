-- Entrega 6.2 (Commit 3): campos aditivos de auditoria de sessão/autorização (sem reescrever histórico)

ALTER TABLE mission_envelope_transitions ADD COLUMN declared_actor TEXT;
ALTER TABLE mission_envelope_transitions ADD COLUMN authenticated_principal TEXT;
ALTER TABLE mission_envelope_transitions ADD COLUMN auth_mechanism TEXT;
ALTER TABLE mission_envelope_transitions ADD COLUMN human_confirmation_evidence TEXT;

ALTER TABLE mission_executions ADD COLUMN declared_actor TEXT;
ALTER TABLE mission_executions ADD COLUMN authenticated_principal TEXT;
ALTER TABLE mission_executions ADD COLUMN auth_mechanism TEXT;
ALTER TABLE mission_executions ADD COLUMN human_confirmation_evidence TEXT;

ALTER TABLE workspace_integration_events ADD COLUMN declared_actor TEXT;
ALTER TABLE workspace_integration_events ADD COLUMN authenticated_principal TEXT;
ALTER TABLE workspace_integration_events ADD COLUMN auth_mechanism TEXT;
ALTER TABLE workspace_integration_events ADD COLUMN human_confirmation_evidence TEXT;

ALTER TABLE skill_resource_authorizations ADD COLUMN declared_actor TEXT;
ALTER TABLE skill_resource_authorizations ADD COLUMN authenticated_principal TEXT;
ALTER TABLE skill_resource_authorizations ADD COLUMN auth_mechanism TEXT;
ALTER TABLE skill_resource_authorizations ADD COLUMN human_confirmation_evidence TEXT;

ALTER TABLE packages ADD COLUMN declared_actor TEXT;
ALTER TABLE packages ADD COLUMN authenticated_principal TEXT;
ALTER TABLE packages ADD COLUMN auth_mechanism TEXT;
ALTER TABLE packages ADD COLUMN human_confirmation_evidence TEXT;

PRAGMA user_version = 18;
