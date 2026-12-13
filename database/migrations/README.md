# Migrações SQLite — Cockpit de Contexto

O versionamento do schema SQLite segue `PRAGMA user_version` e é aplicado automaticamente pelo runner em `src/cockpit/repositories/database.py`:

- **Banco novo (`user_version == 0`):** aplica `database/schema.sql` inteiro (já nasce na versão atual).
- **Banco existente (`user_version > 0`):** executa em ordem crescente todos os arquivos `NNN_*.sql` desta pasta cujo número seja maior que `user_version`.

### Histórico de versões
- **v1:** 12 tabelas centrais iniciais.
- **v2 (`002_approval_idempotency.sql`):** adiciona a tabela `approval_idempotency` para idempotência persistida de aprovações.
- **v3 (`003_outcome_marco3_fields.sql`):** adiciona `prep_time_minutes`, `task_label` e `alternative_route_note` em `outcomes` para instrumentação do Marco 3.
- **v4 (`004_outcome_sufficiency_and_decision_revocation.sql`):** adiciona `context_sufficiency` e `missing_context_categories` em `outcomes`, além de `revocation_rationale` e `revoked_at` em `decisions`.
- **v5 (`005_discovered_candidates.sql`):** cria a tabela `discovered_candidates` para o inventário estrutural read-only separado (`ADR-013`).
- **v6 (`006_project_source_root.sql`):** adiciona `source_root` em `projects` para persistir a pasta raiz autorizada pelo usuário (`ADR-014`).
- **v7 (`007_candidate_review_duration.sql`):** adiciona `review_duration_seconds` e `payload_edited` em `discovered_candidates` para métricas do ensaio do Marco 4A.
- **v8 (`008_evidence_excerpt_and_revalidation.sql` — atual):** adiciona `selector`, `excerpt_hash`, `revalidated_by`, `revalidated_at` e `previous_content_hash` em `evidence` com backfill conservador a partir de `discovered_candidates` (`ADR-016`).
