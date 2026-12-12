# Migrações SQLite — Cockpit de Contexto

O versionamento do schema SQLite segue `PRAGMA user_version` e é aplicado automaticamente pelo runner em `src/cockpit/repositories/database.py`:

- **Banco novo (`user_version == 0`):** aplica `database/schema.sql` inteiro (já nasce na versão atual).
- **Banco existente (`user_version > 0`):** executa em ordem crescente todos os arquivos `NNN_*.sql` desta pasta cujo número seja maior que `user_version`.

### Histórico de versões
- **v1:** 12 tabelas centrais iniciais.
- **v2 (`002_approval_idempotency.sql`):** adiciona a tabela `approval_idempotency` para idempotência persistida de aprovações.
- **v3 (`003_outcome_marco3_fields.sql` — atual):** adiciona `prep_time_minutes`, `task_label` e `alternative_route_note` em `outcomes` para instrumentação do Marco 3.
