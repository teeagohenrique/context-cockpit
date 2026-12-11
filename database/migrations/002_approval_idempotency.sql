-- Migração v2: tabela de idempotência persistida para aprovações de pacotes

PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS approval_idempotency (
    idempotency_key TEXT PRIMARY KEY,
    request_fingerprint TEXT NOT NULL,
    package_id TEXT NOT NULL REFERENCES packages(id) ON DELETE CASCADE,
    created_at TEXT NOT NULL
);

PRAGMA user_version = 2;
