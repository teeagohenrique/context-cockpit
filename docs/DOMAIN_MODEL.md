# Context Cockpit — Modelo de Domínio Implementado (`PRAGMA user_version = 21`)

- **Base de referência verificada:** `main` após a Etapa G (`PRAGMA user_version = 21`, migrations `002`–`021`); o SHA da `main` não é fixado neste documento para evitar uma referência que envelhece a cada integração.
- **Escopo:** **34 tabelas SQLite** e **30 triggers** (28 triggers append-only — 14 `no_update` + 14 `no_delete` — e 2 triggers `BEFORE INSERT` de validação referencial em `proposal_attempts` e `run_skill_usages`), agrupados por domínio funcional sem duplicar o DDL literal de `database/schema.sql`.
- **Documentos relacionados:** [`docs/ADR/ADR-018-governanca-n3-e-autorizacao-recursos.md`](ADR/ADR-018-governanca-n3-e-autorizacao-recursos.md), [`docs/ADR/ADR-019-governed-access-layer-mcp.md`](ADR/ADR-019-governed-access-layer-mcp.md) e [`docs/CONTRATO_TECNICO_6_4D.md`](CONTRATO_TECNICO_6_4D.md).

---

## 1. Visão Geral das 34 Tabelas Implementadas (`user_version = 21`)

| Grupo Funcional | Migrations | Tabelas | Papel no Sistema |
|---|---|---|---|
| **L1 — Núcleo, Contexto, ADRs & Compilador** | `001`–`008` | `projects`, `stages`, `context_items`, `packages`, `decisions`, `evidence`, `context_item_evidence`, `context_relations`, `skills`, `project_skills`, `package_items`, `outcomes`, `approval_idempotency`, `discovered_candidates` | Projeto (`source_root`), etapas, fatos/restrições, decisões humanas, evidências por trecho (`008`), grafo básico `context_relations`, skills, pacotes imutáveis e candidatos read-only (`ADR-013`). |
| **N3 — Recursos de Skills (`ADR-018`)** | `009`–`010` | `skill_resource_authorizations`, `skill_resource_revocations` | Autorização e revogação append-only de recursos N3 de skills por projeto (`trg_sra_*`, `trg_srr_*`). |
| **L2 — Memória, Planos & `MissionEnvelope`** | `011`–`013`, `018` | `mission_envelopes`, `mission_envelope_transitions`, `engineering_memory`, `engineering_memory_events`, `goal_plans`, `goal_plan_steps` | Contratos de missão versionados, ledger append-only de transições (`trg_met_*`), memória de engenharia com histórico append-only (`trg_eme_*`) e planos com `GoalBudget`. |
| **L3–L4 — Execução, Integração & Evolução** | `014`–`018` | `mission_executions`, `workspace_integrations`, `workspace_integration_events`, `evolution_snapshots`, `operational_recommendation_decisions` | Execuções isoladas no Windows Runtime, integração de patches com eventos append-only (`trg_wie_*`), snapshots imutáveis (`trg_evs_*`) e decisões humanas sobre recomendações (`trg_ord_*`). |
| **Etapa 6.3 — Governança de Egresso Cloud** | `019` | `egress_authorizations`, `egress_decisions` | Selo real de uso único (`package_hash` + `human_confirmation_evidence`) e trilha append-only de decisões pré-egresso (`trg_ea_*`, `trg_ed_*`). |
| **Etapa 6.4 — Observabilidade & Correlação** | `020` | `proposal_attempts`, `run_skill_usages` (+ colunas `proposal_attempt_id`, `trace_id` em `mission_executions`) | Registro append-only de tentativas de proposta (`trg_pa_*`), métricas NDJSON *fail-closed* e uso versionado de skills (`trg_rsu_*`). |
| **Etapa G — Governed Access Layer / MCP** | `021` | `mcp_client_credentials`, `mcp_client_credential_revocations`, `mcp_audit_events` | Credenciais de clientes MCP armazenadas por hash, revogações append-only e auditoria append-only de autenticação, autorização, disclosure e entrega. As quatro tools MCP expostas permanecem read-only; acesso MCP não autoriza execução. |

### 1.1. Enums Canônicos Principais (`src/cockpit/domain/enums.py`)

| Enum | Valores permitidos | Uso |
|---|---|---|
| `StageStatus` | `draft`, `active`, `completed`, `archived` | Estado da etapa de desenvolvimento |
| `ContextItemType` | `hard_fact`, `narrative_summary`, `constraint`, `acceptance_criterion` | Tipo de elemento em `context_items` |
| `LifecycleState` | `captured`, `in_review`, `approved`, `review_required`, `superseded`, `revoked` | Autorização humana e ciclo temporal |
| `VerificationState` | `unverified`, `supported`, `verified`, `contradicted`, `not_applicable` | Comprovação técnica/evidencial |
| `EvidenceSourceType` / `EvidenceRelationType` | `local_file`, `git_commit`, `url`, `test_run`, `manual_note`, `document` / `supports`, `derived_from`, `contradicts`, `verifies` | Origem e papel da evidência |
| `ContextRelationType` | `depends_on`, `contradicts`, `supersedes`, `related_to`, `accepted_as` | Relação tipada em `context_relations` |
| `SkillLevel` / `RouteType` / `PackageStatus` | `N1`, `N2`, `N3` / `focus`, `coverage` / `draft`, `approved`, `superseded` | Compilação determinística de pacotes |
| `MissionEnvelopeStatus` | `draft`, `validated`, `authorized`, `dispatched`, `completed`, `interrupted`, `superseded`, `rejected` | Ciclo de vida do `MissionEnvelope` |
| `PlanningVerdict` / `GoalPlanStatus` | `valid`, `adjusted`, `clarification_required`, `blocked` / `planned`, `waiting_human`, `blocked`, `completed`, `exhausted` | Planejamento controlado e `GoalBudget` |
| `EngineeringMemoryType` / `MemoryValidityStatus` | `verified_fact`, `hypothesis`, `recommendation`, `lesson_learned`, `execution_failure`, `regression`, `fix_pattern` / `candidate`, `active`, `stale`, `superseded`, `retired` | Estatuto epistemológico e validade da memória |
| `IntegrationStatus` | `held`, `rejected`, `drift_blocked`, `applying`, `applied`, `apply_failed`, `outcome_unknown` | Ciclo de integração de patches na working tree |
| `AttemptOutcomeStatus` | `BLOCKED_PRE_EGRESS`, `EGRESS_DENIED`, `ADAPTER_ERROR`, `INVALID_OUTPUT`, `PROPOSAL_INVALID`, `PROPOSAL_VALID` | Desfechos terminais de `proposal_attempts` |
| `DurationSource` / `MetricSource` | `MEASURED`, `UNAVAILABLE` / `PROVIDER_REPORTED`, `ESTIMATED`, `MANUAL`, `UNAVAILABLE` | Proveniência estrita de latência, tokens e custo |

---

## 2. Entidades, Relações, Estados Persistidos e Triggers Append-Only

### 2.1. Núcleo L1 (`projects`, `stages`, `context_items`, `decisions`, `evidence`, `context_relations`, `skills`, `packages`, `outcomes`, `discovered_candidates`)
- `projects` (`PK id`, `source_root` obrigatório desde `006`) é a entidade raiz (`1:N` para `stages`, `context_items`, `decisions`, `evidence`, `packages`, `discovered_candidates`, `goal_plans`, `mission_envelopes`, `engineering_memory`, `evolution_snapshots`).
- `context_items` (`PK id`, `FK project_id`, `FK stage_id NULL`) e `decisions` (`PK id`, `FK project_id`) separam conhecimento técnico de autoridade humana e vinculam-se `N:M` a `evidence` via `context_item_evidence` (`target_type`, `target_id`, `evidence_id`, `relation_type`).
- `context_relations` (`FK project_id`, `source_type`/`source_id` → `target_type`/`target_id`) persiste o grafo básico L1; `discovered_candidates` (`005`, `007`) mantém descobertas read-only separadas até revisão humana individual (`ADR-013`, `ADR-014`).
- `skills` (`PK id`, `commit_sha`, `content_hash`) vincula-se `N:M` a `projects` via `project_skills` (`enabled`, `0/1`); `packages` (`PK id`, `version`, `status`, `content_hash`) registra itens incluídos/excluídos em `package_items` (`1:N`), aprovações idempotentes em `approval_idempotency` e consequências em `outcomes`.

### 2.2. Governança N3 (`skill_resource_authorizations`, `skill_resource_revocations`)
- Ambas vinculadas a `(project_id, skill_id)` com PK própria e **triggers append-only** (`trg_sra_no_update`, `trg_sra_no_delete`, `trg_srr_no_update`, `trg_srr_no_delete`), impedindo alteração ou exclusão de autorizações/revogações de recursos. `010` impõe unicidade de revogação por decisão.

### 2.3. Planejamento, Memória e `MissionEnvelope` (`goal_plans`, `goal_plan_steps`, `mission_envelopes`, `mission_envelope_transitions`, `engineering_memory`, `engineering_memory_events`)
- `goal_plans` (`PK id`, `FK project_id`, `max_missions_per_goal`, `missions_created_count`, `retries_used_count`) compõe `1:N` `goal_plan_steps` (`PK id`, `FK plan_id`).
- `mission_envelopes` (`PK id`, `FK project_id`, `envelope_version`, `supersedes_envelope_id`) tem ciclo `draft → validated → authorized → dispatched → completed | interrupted` (ou `superseded` / `rejected`). Toda transição é gravada no ledger append-only `mission_envelope_transitions` (`trg_met_no_update`, `trg_met_no_delete`), incluindo campos de auditoria (`declared_actor`, `authenticated_principal`, `auth_mechanism`, `human_confirmation_evidence`, migration `018`).
- `engineering_memory` (`PK id`, `FK project_id`, `version`, `memory_type`, `validity_status`, `review_state`, `content_hash`) possui histórico append-only em `engineering_memory_events` (`trg_eme_no_update`, `trg_eme_no_delete`).

### 2.4. Execução, Integração e Evolução (`mission_executions`, `workspace_integrations`, `workspace_integration_events`, `evolution_snapshots`, `operational_recommendation_decisions`)
- `mission_executions` (`PK id`, `FK project_id`, `FK envelope_id`, + `proposal_attempt_id` FK opcional → `proposal_attempts.attempt_id` e `trace_id` da `020`): em todos os caminhos de escrita de `mission_executor.py` (`270,427,478,507,536,572`), `store.py:2838` (`finalize_mission_execution_atomic`) e `store.py:2951` (`create_mission_execution`), e reconciliação (`reconcile_abandoned_executions`, `mission_executor.py:555-589`), `final_status` grava exclusivamente `"dispatched"` (claim inicial), `"completed"` (sucesso) ou `"interrupted"` (falha/exceção/abrupta/reconciliada).
- `workspace_integrations` (`PK id`, `FK project_id`, `FK execution_id`, `FK envelope_id`): persiste os 7 estados de `IntegrationStatus` (`"held"`, `"rejected"`, `"applying"`, `"applied"`, `"drift_blocked"`, `"apply_failed"`, `"outcome_unknown"`), com histórico append-only em `workspace_integration_events` (`trg_wie_no_update`, `trg_wie_no_delete`).
- `evolution_snapshots` (`PK id`, `FK project_id`, `UNIQUE (project_id, version)`, `metrics_json`, `state_json`, `snapshot_hash`): protegido por `trg_evs_no_update`/`trg_evs_no_delete`.
- `operational_recommendation_decisions` (`PK seq` + `id`, `FK project_id`, `recommendation_key`, `decision`, `created_plan_id`): protegido por `trg_ord_no_update`/`trg_ord_no_delete`.

### 2.5. Etapa 6.3 — Governança de Egresso (`egress_authorizations`, `egress_decisions`)
- `egress_authorizations` (`PK authorization_ref`, `package_hash`, `human_confirmation_evidence`, `consumed_at`): autorização pré-delegada e selo de uso único, append-only (`trg_ea_no_update`, `trg_ea_no_delete`).
- `egress_decisions` (`PK seq` + `decision_id`, `envelope_id`, `authorization_ref`, `mode`, `allowed INTEGER IN (0, 1)`, `reason_code`, `execution_ref`): não possui `project_id` direto (relaciona-se ao projeto via `mission_envelopes.id`); append-only (`trg_ed_no_update`, `trg_ed_no_delete`).

### 2.6. Etapa 6.4 — Observabilidade e Correlação (`proposal_attempts`, `run_skill_usages`)
- `proposal_attempts` (`PK attempt_id`, `FK envelope_id` `ON DELETE RESTRICT`, `FK policy_egress_decision_id`, `FK sealed_egress_decision_id`, `UNIQUE (envelope_id, trace_id, attempt_number)`):
  - `proposal_valid` é **tri-state** (`1` apenas para `PROPOSAL_VALID`, `0` apenas para `PROPOSAL_INVALID`, `NULL` nos demais 4 outcomes).
  - `duration_ms` exige `>= 0` quando `duration_source == 'MEASURED'` e `NULL` quando `'UNAVAILABLE'`.
  - Protegido por `trg_pa_validate_egress_refs` (valida referência cruzada em `egress_decisions`) e `trg_pa_no_update`/`trg_pa_no_delete`.
- `run_skill_usages` (`PK id`, `FK skill_id`, `attempt_id` e/ou `execution_id`, `skill_commit_sha`, `skill_content_hash`, `usage_source`): protegido por `trg_rsu_validate_links` (consistência com `proposal_attempts`/`mission_executions`) e `trg_rsu_no_update`/`trg_rsu_no_delete`.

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

O pipeline do compilador é executado em **6 passagens determinísticas**, todas sob o mesmo teto de orçamento (`B_limit`):

1. **Passagem 1 — Elegibilidade** (`compiler.py:262`): filtra itens e decisões exigidos pela etapa que devem estar aprovados.
2. **Passagem 2 — Base obrigatória e detecção de conflitos** (`compiler.py:433`): inclui itens e decisões obrigatórios, calcula `B_fixed` e `B_required`, e detecta conflitos não resolvidos.
3. **Passagem 3 — Classificação determinística em Tiers** (`compiler.py:561`): atribui camada de proximidade (Tier 1 direto, Tier 2 adjacente, Tier 3 periférico) aos candidatos opcionais.
4. **Passagens 4 e 5 — Seleção por orçamento segundo Rota** (`compiler.py:627`): seleciona candidatos opcionais respeitando o saldo de `B_available`, com comportamento distinto entre Rota de Foco e Rota de Cobertura.
5. **Passagem 6 — Seleção N3** (`compiler.py:655`): seleciona recursos de skill (S1 + B-skip + R2 + trava de override).

### 4.1. Classificação determinística de candidatos opcionais (Passagem 3)
Cada candidato elegível (não obrigatório) recebe uma **camada de proximidade** (`tier`):
- **Tier 1 (Direto):** `stage_id == stage.id` OU compartilha escopo exato com `stage.scope_json` OU é dependência direta (`depends_on`) de um item obrigatório.
- **Tier 2 (Adjacente):** `stage_id IS NULL` (nível de projeto) com interseção parcial de escopo OU ligado por `depends_on` / `related_to` / `accepted_as` a um item do Tier 1 OU decisão antecedente aprovada do projeto.
- **Tier 3 (Periférico):** elegível no projeto, mas sem ligação direta ou de 2º grau com a etapa ativa.

Critério de desempate implementado dentro do mesmo tier (`src/cockpit/services/compiler.py:622-624`, 100% determinístico):
1. `verification_state` (`verification_rank`);
2. menor `estimated_tokens` (`tokens_full`);
3. `entity_id` lexicográfico.

### 4.2. Diferença algorítmica entre as rotas (`src/cockpit/services/compiler.py:841-1045`)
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

### 4.3. Diff entre Pacotes (`src/cockpit/services/governance.py:848`)
Ao comparar pacotes (`GovernanceService.diff_packages`), o serviço compara os IDs e `content_hash` dos itens incluídos e retorna:
- `added`: itens novos;
- `removed`: itens que saíram;
- `changed_hash`: itens presentes cujo conteúdo/hash mudou;
- `level_changed`: itens/skills que mudaram de profundidade (`N2` <-> `N1`).

---

## 5. Entidades Persistidas vs. Conceitos e Projeções Não-Tabela

| Item | Situação na `main` (`user_version = 21`) | Observação |
|---|---|---|
| **34 tabelas SQLite** (`projects` .. `mcp_audit_events`) | **Persistido em `database/schema.sql` e migrations até `021`** | Fonte de verdade transacional (`BEGIN IMMEDIATE`). |
| **`ObservabilitySummary`** | **Projeção pura em memória** (`observability_summary.py`) | Calculado em tempo de leitura sobre `proposal_attempts`, `egress_decisions`, `mission_executions`, `workspace_integrations` e `run_skill_usages`. |
| **Modelo Vivo** | **Projeção conceitual** (sem tabela `live_model`) | Manifesta-se parcialmente via `OperationalSignalService` + `EvolutionSnapshotService`. |
| **Memória Governada (evolução)** | **Parcialmente implementada** (`engineering_memory`, `decisions`, `evidence`) | Evolução epistemológica unificada permanece direção conceitual. |
| **`CheckRule` (C5) & Revisor Independente (C6)** | **Não persistidos / Planejados** | Sem tabela `check_rules` nem serviço de agente revisor multi-família. |
| **Grafo mínimo expandido em SQLite, Swarm, `agents/` e UI Normal↔Fantasia** | **Não persistidos / Planejados ou Experimentais** | `context_relations` cobre apenas o grafo básico L1; UI atual é técnica L1–L4. |
