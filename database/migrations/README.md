# Migrações SQLite — Cockpit de Contexto

O versionamento do schema SQLite segue `PRAGMA user_version` (Seção 12.2 de `docs/PRODUCT_SPEC.md`):

- **v1 (baseline inicial):** 12 tabelas centrais definidas em `database/schema.sql`.
- **v2 (atual):** `002_approval_idempotency.sql` — adiciona a tabela `approval_idempotency` para idempotência persistida de aprovações (`PRAGMA user_version = 2`), também incorporada em `database/schema.sql` para instalações limpas.
- **Próximas alterações (`v3+`):** cada mudança estrutural deve ser adicionada como arquivo numerado nesta pasta (ex.: `003_...sql`), executada em transação atômica atualizando `PRAGMA user_version` e acompanhada de teste em `tests/`.
