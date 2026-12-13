-- Migration 008: Granularidade por trecho e auditoria de revalidação em evidence (ADR-016)
ALTER TABLE evidence ADD COLUMN selector TEXT NULL;
ALTER TABLE evidence ADD COLUMN excerpt_hash TEXT NULL;
ALTER TABLE evidence ADD COLUMN revalidated_by TEXT NULL;
ALTER TABLE evidence ADD COLUMN revalidated_at TEXT NULL;
ALTER TABLE evidence ADD COLUMN previous_content_hash TEXT NULL;

-- Backfill conservador: preenche selector e excerpt_hash apenas quando há registro confiável
-- em discovered_candidates vinculado à evidência (sem ler nem assumir o arquivo atual no disco).
UPDATE evidence
SET
    selector = CASE
        WHEN EXISTS (
            SELECT 1 FROM discovered_candidates dc
            WHERE dc.evidence_id = evidence.id AND dc.excerpt LIKE 'requires-python = %'
        ) THEN 'pyproject.requires-python'
        WHEN EXISTS (
            SELECT 1 FROM discovered_candidates dc
            WHERE dc.evidence_id = evidence.id AND dc.excerpt LIKE 'dependencies = %'
        ) THEN 'pyproject.dependencies'
        WHEN EXISTS (
            SELECT 1 FROM discovered_candidates dc
            WHERE dc.evidence_id = evidence.id AND dc.title LIKE 'Configuração de testes e lint Python%'
        ) THEN 'pyproject.quality'
        WHEN EXISTS (
            SELECT 1 FROM discovered_candidates dc
            WHERE dc.evidence_id = evidence.id AND dc.title LIKE 'Comandos de teste e build%'
        ) THEN 'package.scripts'
        WHEN EXISTS (
            SELECT 1 FROM discovered_candidates dc
            WHERE dc.evidence_id = evidence.id AND dc.title LIKE 'Dependências principais JS/TS%'
        ) THEN 'package.dependencies'
        ELSE NULL
    END,
    excerpt_hash = (
        SELECT dc.excerpt_hash FROM discovered_candidates dc
        WHERE dc.evidence_id = evidence.id
        LIMIT 1
    )
WHERE EXISTS (SELECT 1 FROM discovered_candidates dc WHERE dc.evidence_id = evidence.id);

-- Preserva incerteza: se não foi possível determinar o selector, não mantém excerpt_hash.
UPDATE evidence SET excerpt_hash = NULL WHERE selector IS NULL;

PRAGMA user_version = 8;
