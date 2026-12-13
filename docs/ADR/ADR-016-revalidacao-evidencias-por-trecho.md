# ADR-016 — Granularidade por Trecho, Revalidação Permanente e Sucessão de Evidências

- **Status:** Proposto para implementação (Marco 4A — Hotfix de Ciclo de Vida)
- **Data:** 12 de dezembro de 2026
- **Branch:** `fix/evidence-revalidation-and-excerpt-hash`
- **Relacionado a:** `ADR-013`, `ADR-014`, `COMPILER_VERSION = "0.4.0"`, Migration `008`

---

## 1. Contexto e Problema

Na baseline `0.3.0` (`user_version = 7`), evidências locais derivadas de manifestos (`pyproject.toml`, `package.json`) armazenavam apenas o SHA-256 do **arquivo inteiro** (`evidence.content_hash`). Isso produzia um travamento permanente em cascata:

1. Alterar um campo não relacionado no manifesto (por exemplo, `version = "0.4.2"` em `pyproject.toml`) mudava o hash do arquivo e marcava `Restrição de runtime Python` como `review_required`.
2. Reaprovar manualmente o item não atualizava o hash da evidência; na próxima chamada de `approve_and_freeze_package()`, `verify_local_sources()` rodava novamente e revertia o item para `review_required` em loop infinito.
3. Mesmo promovendo um item sucessor (marcando o antigo como `superseded`), `ContextCompiler` continuava emitindo `MANDATORY_REVOKED` para o item antigo em estado `superseded`, mantendo a aprovação do pacote bloqueada.

---

## 2. Decisões Arquiteturais

### 2.1. Separação estrita entre hash do arquivo e hash do trecho (Migration `008`)
A tabela `evidence` passa a guardar, além de `content_hash` (hash SHA-256 do arquivo-fonte inteiro), os campos opcionais:
- `selector TEXT NULL`: identificador determinístico do trecho extraído (ex.: `pyproject.requires-python`, `pyproject.dependencies`, `pyproject.quality`, `package.scripts`, `package.dependencies`).
- `excerpt_hash TEXT NULL`: hash canônico do trecho/payload específico selecionado.
- Campos de auditoria de revalidação humana: `revalidated_by TEXT NULL`, `revalidated_at TEXT NULL`, `previous_content_hash TEXT NULL`.

Assim, o sistema responde separadamente a duas perguntas:
1. **O arquivo inteiro mudou?** (`current_file_hash != evidence.content_hash`)
2. **O trecho específico que fundamenta esta evidência mudou?** (`current_excerpt_hash != evidence.excerpt_hash`)

### 2.2. Regras de `verify_local_sources()`
- **Evidência com `selector` e `excerpt_hash`:** reextrai deterministicamente o trecho daquele `selector` no arquivo atual.
  - Se o `excerpt_hash` continuar **igual** (mesmo que o arquivo inteiro tenha mudado, ex.: alteração de `version`), a evidência **não** marca os itens como `review_required`.
  - Se o trecho **mudar** ou o `selector` **não encontrar mais o trecho** (removido/ambíguo), a evidência marca apenas itens vinculados em estado **ativo** (`lifecycle_state NOT IN ('revoked', 'superseded')`) como `review_required`.
- **Evidência sem `selector` (arquivo inteiro):** preserva integralmente a verificação por `content_hash` do arquivo inteiro, marcando apenas itens ativos.
- Itens já `revoked` ou `superseded` **nunca** são revertidos para `review_required`.

### 2.3. Regra de confirmação humana ("Continua válido") vs. Substituição
- A operação atômica `confirm_item_evidence_revalidation(item_id, actor="human")`:
  - **Só permite confirmação simples quando o trecho selecionado for igual** (ou para evidências de arquivo inteiro sem `selector`, sob confirmação humana explícita).
  - **Se o trecho selecionado mudou ou sumiu:** recusa com `ServiceStatus.CONFLICT`, retornando explicitamente `before` e `after` (ou indicação de trecho ausente) e exigindo **substituição** (novo item aprovado com `supersedes_id = old_item.id`) para preservar a verdade factual e o histórico.
  - **Evidências compartilhadas:** atualizar a evidência e restaurar o item alvo **nunca** aprova silenciosamente outros itens vinculados à mesma evidência.
  - **Atomicidade e auditoria:** registra `revalidated_by`, `revalidated_at` e `previous_content_hash`, atualiza `content_hash` e restaura o item em uma **única transação SQLite** (rollback integral em caso de falha).

### 2.4. Item `superseded` com sucessor aprovado no Compilador (`COMPILER_VERSION = "0.4.0"`)
- No `ContextCompiler` (Passagem 1 — Elegibilidade), um item obrigatório ou `constraint`/`acceptance_criterion` em estado `SUPERSEDED` **não gera `MANDATORY_REVOKED`** quando existir um item sucessor em estado `APPROVED` apontando para ele (`supersedes_id == item.id`, direta ou transitivamente).
- Itens `REVOKED` sem sucessor aprovado continuam bloqueando conforme o contrato existente.
- Como essa regra altera o comportamento de bloqueio da compilação, `COMPILER_VERSION` sobe de `"0.3.0"` para `"0.4.0"`.

### 2.5. Backfill seguro na Migration `008` (bancos `v7` existentes)
- Para evidências já existentes de `manifest_scanner_v1`, a Migration `008` preenche `selector` e `excerpt_hash` a partir dos registros históricos já persistidos em `discovered_candidates` / `evidence.notes` — **sem assumir que o arquivo atual no disco esteja íntegro**.
- Caso não seja possível derivar o `selector`/`excerpt_hash` com segurança, os campos permanecem `NULL` e o comportamento seguro de revisão por arquivo inteiro é mantido.

---

## 3. Escopo explícito deste PR
Este PR trata **exclusivamente** o ciclo de vida de evidências, a Migration `008` e a regra de `superseded` no compilador (`0.4.0`). Demais itens (`runs.json`, `</UNTRUSTED_SKILL>`, `verificationState` no Mapa Vivo) permanecem fora deste PR para manter entregas pequenas e auditáveis.
