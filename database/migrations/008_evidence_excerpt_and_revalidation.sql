-- Migration 008: Granularidade por trecho e auditoria de revalidação em evidence (ADR-016)
ALTER TABLE evidence ADD COLUMN selector TEXT NULL;
ALTER TABLE evidence ADD COLUMN excerpt_hash TEXT NULL;
ALTER TABLE evidence ADD COLUMN revalidated_by TEXT NULL;
ALTER TABLE evidence ADD COLUMN revalidated_at TEXT NULL;
ALTER TABLE evidence ADD COLUMN previous_content_hash TEXT NULL;

PRAGMA user_version = 8;
