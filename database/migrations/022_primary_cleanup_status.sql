-- Onda 1C (AUD-005): persiste primary_cleanup_status em mission_executions para
-- reconstrucao fiel de GovernanceVerdict.VERIFY vs DENY apos restart.

ALTER TABLE mission_executions ADD COLUMN primary_cleanup_status TEXT NULL
    CHECK (primary_cleanup_status IS NULL OR primary_cleanup_status IN ('verified', 'failed'));

PRAGMA user_version = 22;
