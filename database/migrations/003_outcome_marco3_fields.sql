-- Migração v3: campos de instrumentação do Marco 3 em outcomes
-- (tempo humano de preparação, rótulo da tarefa e avaliação da rota alternativa)

PRAGMA foreign_keys = ON;

ALTER TABLE outcomes ADD COLUMN prep_time_minutes REAL NULL;
ALTER TABLE outcomes ADD COLUMN task_label TEXT NOT NULL DEFAULT '';
ALTER TABLE outcomes ADD COLUMN alternative_route_note TEXT NOT NULL DEFAULT '';

PRAGMA user_version = 3;
