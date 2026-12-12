# Cockpit de Contexto — Modelo de Domínio e Contratos (Marco 0)

- **Versão:** 1.0 (alinhada a `docs/PRODUCT_SPEC.md` v1.1)
- **Data:** 11 de dezembro de 2026
- **Objetivo:** Definir com precisão todas as entidades, enums, relacionamentos, invariantes e a lógica determinística do compilador que serão implementados no Marco 1 (`database/schema.sql`, `src/cockpit/domain/` e `src/cockpit/services/`).

---

## 1. Visão Geral das Entidades (14 Tabelas SQLite — Schema v7 / Marco 4A)

O domínio separa claramente **conhecimento governado** (`context_items`), **decisões humanas** (`decisions`), **evidências** (`evidence`), **habilidades externas** (`skills`), **snapshots imutáveis** (`packages`), **consequências observadas** (`outcomes`), **idempotência de aprovação** (`approval_idempotency`, v2) e o **inventário estrutural descoberto em modo somente leitura** (`discovered_candidates`, v5 / `ADR-013`, mantido separado do grafo governado).

### 1.1. Enums Canônicos

| Enum | Valores permitidos | Uso |
| :--- | :--- | :--- |
| `StageStatus` | `draft`, `active`, `completed`, `archived` | Estado da etapa de desenvolvimento |
| `ContextItemType` | `hard_fact`, `narrative_summary`, `constraint`, `acceptance_criterion` | Tipo de elemento em `context_items` |
| `LifecycleState` | `captured`, `in_review`, `approved`, `review_required`, `superseded`, `revoked` | Autorização humana e ciclo temporal |
| `VerificationState` | `unverified`, `supported`, `verified`, `contradicted`, `not_applicable` | Comprovação técnica/evidencial |
| `EvidenceSourceType` | `local_file`, `git_commit`, `url`, `test_run`, `manual_note`, `document` | Origem da evidência |
| `EvidenceRelationType` | `supports`, `derived_from`, `contradicts`, `verifies` | Papel da evidência perante um item/decisão |
| `ContextRelationType` | `depends_on`, `contradicts`, `supersedes`, `related_to`, `accepted_as` | Relação tipada no grafo de contexto |
| `SkillLevel` | `N1`, `N2`, `N3` | Profundidade de inclusão de uma skill |
| `RouteType` | `focus`, `coverage` | Rota de compilação sob o mesmo teto |
| `PackageStatus` | `draft`, `approved`, `superseded` | Estado do pacote compilado |
| `SelectionDecision` | `included`, `excluded` | Resultado da seleção de um candidato |
| `ReasonCode` | `required_by_stage`, `directly_relevant`, `dependency_of_selected_item`, `included_for_coverage`, `downgraded_for_coverage`, `excluded_low_relevance`, `excluded_budget`, `not_approved`, `review_required`, `conflict_unresolved`, `incompatible_skill`, `duplicate_or_superseded` | Motivo explicável da seleção/exclusão |
| `ServiceStatus` | `ok`, `needs_review`, `conflict`, `over_budget`, `approval_required`, `stale_source`, `invalid_input`, `ambiguous`, `not_found` | Envelope de retorno estruturado dos serviços |
| `OutcomeResult` | `success`, `partial`, `failed`, `aborted` | Resultado da execução no harness |

---

## 2. Definição das Entidades

### 2.1. `projects`
Unidade raiz persistente.
- `id` (TEXT PK, ex.: `prj_<uuid>`)
- `name` (TEXT NOT NULL)
- `north_star` (TEXT NOT NULL)
- `description` (TEXT NOT NULL DEFAULT `''`)
- `created_at` (TEXT ISO-8601 UTC NOT NULL)
- `updated_at` (TEXT ISO-8601 UTC NOT NULL)

### 2.2. `stages`
Unidade de trabalho onde pacotes são compilados.
- `id` (TEXT PK, ex.: `stg_<uuid>`)
- `project_id` (TEXT NOT NULL FK -> `projects.id`)
- `parent_stage_id` (TEXT NULL FK -> `stages.id`) — permite rastrear herança entre etapas
- `title` (TEXT NOT NULL)
- `objective` (TEXT NOT NULL)
- `scope_json` (TEXT JSON array de strings NOT NULL, ex.: `["auth", "password-recovery"]`)
- `done_criteria_json` (TEXT JSON array de strings NOT NULL)
- `status` (TEXT NOT NULL, `StageStatus`, default `active`)
- `created_at`, `updated_at` (TEXT ISO-8601 UTC NOT NULL)

### 2.3. `context_items`
Elementos de conhecimento governados (exceto `decisions` e `skills`).
- `id` (TEXT PK, ex.: `ctx_<uuid>`)
- `project_id` (TEXT NOT NULL FK -> `projects.id`)
- `stage_id` (TEXT NULL FK -> `stages.id`) — `NULL` significa aplicável ao projeto inteiro; preenchido significa específico da etapa
- `item_type` (TEXT NOT NULL, `ContextItemType`)
- `title` (TEXT NOT NULL)
- `payload_json` (TEXT JSON NOT NULL) — para `hard_fact`, preserva estrutura JSON exata; para textos, `{"text": "..."}`
- `scope_json` (TEXT JSON array de módulos/tags NOT NULL DEFAULT `'[]'`)
- `lifecycle_state` (TEXT NOT NULL, `LifecycleState`, default `captured`)
- `verification_state` (TEXT NOT NULL, `VerificationState`, default `unverified`)
- `mandatory` (INTEGER BOOLEAN NOT NULL DEFAULT `0`)
- `author` (TEXT NOT NULL DEFAULT `'human'`)
- `version` (INTEGER NOT NULL DEFAULT `1`)
- `supersedes_id` (TEXT NULL FK -> `context_items.id`)
- `content_hash` (TEXT NOT NULL) — SHA-256 canônico do payload
- `created_at`, `updated_at` (TEXT ISO-8601 UTC NOT NULL)

### 2.4. `decisions`
Registro humano de decisões aceitas / mini-ADRs (entidade separada de `context_items`, eliminando duplicidade).
- `id` (TEXT PK, ex.: `dec_<uuid>`)
- `project_id` (TEXT NOT NULL FK -> `projects.id`)
- `stage_id` (TEXT NULL FK -> `stages.id`)
- `statement` (TEXT NOT NULL) — frase aprovada que entra na Trilha de Frases
- `rationale` (TEXT NOT NULL) — justificativa humana
- `scope_json` (TEXT JSON array NOT NULL DEFAULT `'[]'`)
- `author` (TEXT NOT NULL DEFAULT `'human'`)
- `lifecycle_state` (TEXT NOT NULL, `LifecycleState`, default `approved`)
- `verification_state` (TEXT NOT NULL, `VerificationState`, default `not_applicable`)
- `mandatory` (INTEGER BOOLEAN NOT NULL DEFAULT `0`)
- `approved_at` (TEXT ISO-8601 UTC NOT NULL)
- `supersedes_id` (TEXT NULL FK -> `decisions.id`)
- `package_id` (TEXT NULL FK -> `packages.id`) — preenchido quando a decisão registra aprovação de um pacote

### 2.5. `evidence`
Fontes e provas que sustentam itens ou decisões.
- `id` (TEXT PK, ex.: `evd_<uuid>`)
- `project_id` (TEXT NOT NULL FK -> `projects.id`)
- `source_type` (TEXT NOT NULL, `EvidenceSourceType`)
- `locator` (TEXT NOT NULL) — caminho local, URL, ID de teste ou referência documental
- `commit_sha` (TEXT NULL)
- `content_hash` (TEXT NULL) — SHA-256 observado da fonte (permite detectar desatualização via verificação manual)
- `observed_at` (TEXT ISO-8601 UTC NOT NULL)
- `verification_method` (TEXT NOT NULL DEFAULT `'manual_inspection'`)
- `notes` (TEXT NOT NULL DEFAULT `''`)

### 2.6. `context_item_evidence`
Tabela de associação explícita ligando `evidence` a `context_items` ou `decisions`.
- `id` (TEXT PK)
- `evidence_id` (TEXT NOT NULL FK -> `evidence.id`)
- `context_item_id` (TEXT NULL FK -> `context_items.id`)
- `decision_id` (TEXT NULL FK -> `decisions.id`)
- `relation_type` (TEXT NOT NULL, `EvidenceRelationType`)
- `created_at` (TEXT ISO-8601 UTC NOT NULL)
- **Invariante SQL:** exatamente um entre `context_item_id` e `decision_id` deve ser não nulo.

### 2.7. `context_relations`
Arestas tipadas entre elementos do grafo de conhecimento (usadas pelo compilador e renderizadas no Cytoscape.js).
- `id` (TEXT PK, ex.: `rel_<uuid>`)
- `project_id` (TEXT NOT NULL FK -> `projects.id`)
- `from_entity_type` (TEXT NOT NULL: `context_item` ou `decision`)
- `from_entity_id` (TEXT NOT NULL)
- `to_entity_type` (TEXT NOT NULL: `context_item` ou `decision`)
- `to_entity_id` (TEXT NOT NULL)
- `relation_type` (TEXT NOT NULL, `ContextRelationType`)
- `created_by` (TEXT NOT NULL DEFAULT `'human'`)
- `created_at` (TEXT ISO-8601 UTC NOT NULL)
- **Invariante:** não permitir auto-relação (`from_entity_id != to_entity_id`) nem duplicata exata da mesma tripla `(from, to, relation_type)`.

### 2.8. `skills`
Catálogo local de skills revisadas (formato Agent Skills).
- `id` (TEXT PK, ex.: `skl_<uuid>`)
- `name` (TEXT NOT NULL UNIQUE) — `kebab-case`
- `description` (TEXT NOT NULL) — usado no N1
- `body_markdown` (TEXT NOT NULL) — corpo integral de `SKILL.md` (usado no N2)
- `resources_json` (TEXT JSON NOT NULL DEFAULT `'[]'`) — metadados/conteúdo de recursos autorizados (N3)
- `tags_json` (TEXT JSON array NOT NULL DEFAULT `'[]'`)
- `compatible_harnesses_json` (TEXT JSON array NOT NULL DEFAULT `'[]'`)
- `repo_url` (TEXT NOT NULL)
- `skill_path` (TEXT NOT NULL)
- `commit_sha` (TEXT NOT NULL)
- `license` (TEXT NOT NULL)
- `content_hash` (TEXT NOT NULL)
- `permissions_declared_json` (TEXT JSON array NOT NULL DEFAULT `'[]'`)
- `review_state` (TEXT NOT NULL, `LifecycleState`, default `in_review`)
- `risk_notes` (TEXT NOT NULL DEFAULT `''`)
- `reviewed_by` (TEXT NULL)
- `reviewed_at` (TEXT NULL)

### 2.9. `project_skills`
Perfil de skills habilitadas por projeto (sempre começa vazio).
- `project_id` (TEXT NOT NULL FK -> `projects.id`)
- `skill_id` (TEXT NOT NULL FK -> `skills.id`)
- `enabled` (INTEGER BOOLEAN NOT NULL DEFAULT `0`)
- `approved_by` (TEXT NOT NULL)
- `approved_at` (TEXT ISO-8601 UTC NOT NULL)
- **PK composta:** `(project_id, skill_id)`.

### 2.10. `packages`
Snapshot imutável de um pacote compilado e/ou aprovado.
- `id` (TEXT PK, ex.: `pkg_<uuid>`)
- `stage_id` (TEXT NOT NULL FK -> `stages.id`)
- `version` (INTEGER NOT NULL) — sequencial por etapa
- `route` (TEXT NOT NULL, `RouteType`)
- `schema_version` (TEXT NOT NULL DEFAULT `'1.0'`)
- `compiler_version` (TEXT NOT NULL)
- `budget_limit` (INTEGER NOT NULL)
- `fixed_tokens` (INTEGER NOT NULL)
- `required_tokens` (INTEGER NOT NULL)
- `estimated_tokens` (INTEGER NOT NULL)
- `estimator` (TEXT NOT NULL)
- `precision` (TEXT NOT NULL: `exact` ou `estimated`)
- `status` (TEXT NOT NULL, `PackageStatus`)
- `snapshot_json` (TEXT JSON NOT NULL) — congelado na aprovação
- `markdown_render` (TEXT NOT NULL) — projeção congelada na aprovação
- `content_hash` (TEXT NOT NULL) — SHA-256 do JSON canônico
- `approved_by` (TEXT NULL)
- `approved_at` (TEXT NULL)
- `approval_rationale` (TEXT NULL)
- `overrides_json` (TEXT JSON NOT NULL DEFAULT `'[]'`) — ajustes manuais feitos pelo humano na Sala de Decisão
- `created_at` (TEXT ISO-8601 UTC NOT NULL)

### 2.11. `package_items`
Explicabilidade linha a linha de cada candidato avaliado na compilação.
- `id` (TEXT PK)
- `package_id` (TEXT NOT NULL FK -> `packages.id`)
- `entity_type` (TEXT NOT NULL: `context_item`, `decision`, `skill`)
- `entity_id` (TEXT NOT NULL)
- `decision` (TEXT NOT NULL, `SelectionDecision`: `included` ou `excluded`)
- `included_level` (TEXT NULL: `full`, `compact`, `N1`, `N2`, `N3`)
- `reason_code` (TEXT NOT NULL, `ReasonCode`)
- `reason_text` (TEXT NOT NULL)
- `estimated_tokens` (INTEGER NOT NULL)

### 2.12. `outcomes`
Registro pós-execução para aprendizado sem presumir causalidade.
- `id` (TEXT PK, ex.: `out_<uuid>`)
- `package_id` (TEXT NOT NULL FK -> `packages.id`)
- `harness` (TEXT NOT NULL)
- `result` (TEXT NOT NULL, `OutcomeResult`)
- `tests_summary` (TEXT NOT NULL DEFAULT `''`)
- `actual_tokens` (INTEGER NULL) — `harness_usage`, separado de `estimated_tokens`
- `measurement_source` (TEXT NULL) — ex.: `claude_code_status`, `manual_log`, `api_response`
- `missing_context` (TEXT NOT NULL DEFAULT `''`)
- `unnecessary_context` (TEXT NOT NULL DEFAULT `''`)
- `rework_notes` (TEXT NOT NULL DEFAULT `''`)
- `recorded_at` (TEXT ISO-8601 UTC NOT NULL)

---

## 3. Regras de Integridade e Invariantes do Núcleo

1. **Preservação de fatos rígidos:** `hard_fact` nunca é resumido, reescrito ou truncado; ou entra integralmente, ou bloqueia (se obrigatório) / é excluído com `excluded_budget` (se opcional).
2. **Proibição de aprovação silenciosa:** qualquer conflito não resolvido (`contradicts`), fonte desatualizada (`review_required`) em item **obrigatório**, segredo detectado ou `B_available < 0` impede a aprovação e retorna o status estruturado correspondente (`conflict`, `stale_source`, `invalid_input`, `over_budget`). Quando apenas itens **opcionais** estão em `review_required`, eles já são excluídos pela Passagem 1 e o compilador retorna `needs_review` com alerta explícito, permitindo aprovação humana consciente.
3. **Imutabilidade de snapshot:** após `packages.status == 'approved'`, `snapshot_json`, `markdown_render` e `content_hash` nunca podem ser alterados. Qualquer edição gera um novo pacote com `version + 1`.
4. **Perfil de skills vazio:** uma skill só é elegível se `skills.review_state == 'approved'` E existir registro em `project_skills` com `enabled == 1`.
5. **Segredos bloqueados:** o detector preventivo de segredos roda antes de salvar e antes de exportar; em caso positivo, retorna `invalid_input` indicando o campo afetado sem gravar o valor secreto em logs.
6. **Desambiguação sem mutação:** se uma operação de busca/atualização por nome ou locator retornar mais de um candidato, o serviço retorna `ambiguous` com a lista de opções e não altera nenhum registro.

---

## 4. Especificação Determinística do Compilador (Foco vs Cobertura)

Para garantir que o compilador seja 100% reproduzível e que **Rota de Foco** e **Rota de Cobertura** produzam alternativas genuinamente comparáveis sob o mesmo `B_limit`:

### 4.1. Classificação determinística de candidatos opcionais (Passagem 3)
Cada candidato elegível (não obrigatório) recebe uma **camada de proximidade** (`tier`):
- **Tier 1 (Direto):** `stage_id == stage.id` OU compartilha escopo exato com `stage.scope_json` OU é dependência direta (`depends_on`) de um item obrigatório.
- **Tier 2 (Adjacente):** `stage_id IS NULL` (nível de projeto) com interseção parcial de escopo OU ligado por `depends_on` / `related_to` / `accepted_as` a um item do Tier 1 OU decisão antecedente aprovada do projeto.
- **Tier 3 (Periférico):** elegível no projeto, mas sem ligação direta ou de 2º grau com a etapa ativa.

Critério de desempate dentro do mesmo tier (100% determinístico):
1. `verification_state` (`verified` > `supported` > `not_applicable` > `unverified`);
2. menor `estimated_tokens`;
3. `updated_at` mais recente;
4. `id` lexicográfico (garante determinismo absoluto).

### 4.2. Diferença algorítmica entre as rotas (Passagem 5)
Ambas partem da **mesma Base Obrigatória** (`B_required`) e do **mesmo `B_available = B_limit - B_fixed - B_required`**:

- **Rota de Foco (`focus`):**
  1. Seleciona candidatos do **Tier 1** em ordem determinística na **profundidade integral** (`full` para itens/decisões; `N2` para skills elegíveis).
  2. Só inclui candidatos do **Tier 2** se todos os itens do Tier 1 já tiverem sido incluídos e ainda houver saldo em `B_available`.
  3. Não rebaixa skills do Tier 1 de `N2` para `N1` para abrir espaço para itens de Tier 2; se uma skill do Tier 1 não couber em `N2`, tenta em `N1` marcando `downgraded_for_coverage` / explicação clara de que o corpo não foi enviado.
  4. Itens de Tier 3 são excluídos com `excluded_low_relevance`.

- **Rota de Cobertura (`coverage`):**
  1. Reserva até **40% do `B_available`** para candidatos de **Tier 2** (decisões antecedentes e relações adjacentes relevantes) quando existirem candidatos de Tier 2 elegíveis.
  2. Prioriza incluir o maior número de itens relevantes de **Tier 1 + Tier 2**: para skills opcionais, prefere incluir em **`N1`** (`downgraded_for_coverage`, declarando explicitamente que o corpo `N2` não foi enviado) para preservar orçamento para fatos/decisões adjacentes; se sobrar orçamento após cobrir Tier 1 e Tier 2, promove skills prioritárias de `N1` para `N2`.
  3. Registra cada item adicional de Tier 2 com `reason_code = included_for_coverage`.

### 4.3. Diff entre Pacotes
Ao compilar uma nova etapa (ou nova versão na mesma etapa), o serviço `diff_packages(previous_package, current_package)` compara os IDs e `content_hash` dos itens incluídos e retorna:
- `added`: itens novos;
- `removed`: itens que saíram;
- `changed_hash`: itens presentes cujo conteúdo/hash mudou;
- `level_changed`: itens/skills que mudaram de profundidade (`N2` <-> `N1`).
