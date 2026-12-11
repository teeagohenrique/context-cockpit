# Migrações SQLite — Cockpit de Contexto

O versionamento do schema SQLite segue `PRAGMA user_version` (Seção 12.2 de `docs/PRODUCT_SPEC.md`):

- **v1 (baseline atual):** definida integralmente em `database/schema.sql` (`PRAGMA user_version = 1`).
- **Próximas alterações (`v2+`):** cada mudança estrutural deve ser adicionada como um arquivo numerado nesta pasta (ex.: `002_add_skill_relations.sql`), executada em transação atômica atualizando `PRAGMA user_version` e acompanhada de teste de migração em `tests/`.
