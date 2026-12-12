-- Migration 007 (v6 -> v7):
-- 1. Persiste review_duration_seconds em discovered_candidates (ADR-014 — tempo real de revisão).
-- 2. Persiste payload_edited em discovered_candidates para excluir edições de conteúdo da meta SUPPORTS.

ALTER TABLE discovered_candidates ADD COLUMN payload_edited INTEGER NOT NULL DEFAULT 0;
ALTER TABLE discovered_candidates ADD COLUMN review_duration_seconds REAL NULL;

PRAGMA user_version = 7;
