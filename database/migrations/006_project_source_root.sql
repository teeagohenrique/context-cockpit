-- Migration 006 (v5 -> v6):
-- Registra a pasta raiz autorizada (source_root) diretamente no projeto (ADR-014),
-- para que a leitura read-only use a pasta autorizada salva sem aceitar caminhos arbitrários a cada chamada.

ALTER TABLE projects ADD COLUMN source_root TEXT NULL;

PRAGMA user_version = 6;
