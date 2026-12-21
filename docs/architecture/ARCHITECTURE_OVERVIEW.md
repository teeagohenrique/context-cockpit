# Context Cockpit — Visão Arquitetural Consolidada

- **Base de referência verificada:** `main` @ `ddc939f` (`ddc939fd189998c4aea412ae626d3c1becdbe0a2`, pós-Etapa G, `PRAGMA user_version = 21`, Etapas 6.3, 6.4 e Governed Access Layer / MCP integradas)
- **Documentos relacionados:** [`docs/DOMAIN_MODEL.md`](../DOMAIN_MODEL.md), [`CONTRACTS.md`](CONTRACTS.md), [`CONTRATO_6_4B_PERSISTENCIA_TENTATIVAS.md`](CONTRATO_6_4B_PERSISTENCIA_TENTATIVAS.md), [`docs/CONTRATO_TECNICO_6_4D.md`](../CONTRATO_TECNICO_6_4D.md) e [`docs/PROJETO_INSTITUCIONAL_REINO.md`](../PROJETO_INSTITUCIONAL_REINO.md).

---

## 1. Cinco Papéis Arquiteturais (Responsabilidades, Não Módulos Físicos Únicos)

Os cinco papéis abaixo representam **responsabilidades arquiteturais** distribuídas pelos serviços do sistema — não cinco módulos físicos isolados:

| Papel Arquitetural | Responsabilidade | Principais Componentes Relacionados na `main` |
|---|---|---|
| **1. Control Plane** | Contexto determinístico, memória, epistemologia, decisões, políticas, autorizações, egresso 6.3 e observabilidade 6.4. | `database.py`, `store.py`, `compiler.py`, `governance.py`, `engineering_memory.py`, `planner.py`, `mission_envelope.py`, `egress_governance.py`, `observability_correlation.py`, `observability_summary.py`, `operational_signals.py`, `evolution_snapshots.py`, `api/*` |
| **2. Agent Gateway** | Contrato neutro de integração (`ExternalAgentAdapter`) em `proposal_only`, sem transferir autoridade de aprovação ou execução. | `agent_gateway.py`, `agent_proposal.py`, `l3_routes.py` (`/propose`) |
| **3. Harness / Agent** | Loop operacional externo de geração de propostas e métricas dentro dos limites delegados. | `opencode_adapter.py` (`OpenCodeAdapter`, parser NDJSON *fail-closed*) |
| **4. Execution Runtime** | Isolamento técnico de arquivos, processos, comandos e integração controlada na working tree. | `win_appcontainer.py`, `mission_executor.py`, `workspace_isolation.py`, `workspace_integration.py`, `repo_root_guard.py` |
| **5. Human Operator** | Direção, intenção, aprovação de decisões, autorizações de alto risco e resolução de exceções. | `session_auth.py` e rotas de aprovação/decisão/integração (`app.py`, `l2_routes.py`, `l3_routes.py`, `evolution_routes.py`) |

---

## 2. SQLite e Persistência Local-First (`PRAGMA user_version = 21`)

- **Infraestrutura central:** `data/cockpit.db` (SQLite local, ignorado pelo Git) é a fonte única de continuidade, memória, rastreabilidade e governança, operando a **custo operacional zero** no modo `LOCAL_ONLY`.
- **Concorrência e atomicidade:** `Database.transaction()` e `Database.immediate_transaction()` (`src/cockpit/repositories/database.py`) utilizam `BEGIN IMMEDIATE` para serializar escritas sem manter transações abertas durante chamadas lentas a agentes externos.
- **Migrações e integridade:** evoluções de schema seguem migrations sequenciais (`002`–`021`, `PRAGMA user_version = 21`, 34 tabelas). Existem **30 triggers** equivalentes entre `database/schema.sql` e `database/migrations/`: **28 triggers append-only** (14 `no_update` + 14 `no_delete` em `skill_resource_authorizations`, `skill_resource_revocations`, `mission_envelope_transitions`, `engineering_memory_events`, `workspace_integration_events`, `evolution_snapshots`, `operational_recommendation_decisions`, `egress_authorizations`, `egress_decisions`, `proposal_attempts`, `run_skill_usages`, `mcp_client_credentials`, `mcp_client_credential_revocations` e `mcp_audit_events`) e **2 triggers `BEFORE INSERT`** de validação referencial (`trg_pa_validate_egress_refs` e `trg_rsu_validate_links`).
- **Acesso mediado:** agentes não acessam o SQLite diretamente; recebem apenas o contexto compilado e autorizado pelo Control Plane após validação de políticas, segredos e `forbidden_paths`.

---

## 3. Cinco Invariantes de Governança e Princípios Complementares

### Cinco Invariantes Arquiteturais
1. `intervention_required = False` não implica `execution_authorized = True`.
2. `proposal_valid = True` não implica `patch_integrated = True`.
3. Descoberta ou relevância de informação não concede autoridade.
4. Autonomia operacional não significa permissão irrestrita.
5. Proposta válida não significa execução aprovada.

### Princípios Complementares
- **Autocorreção antes da escalada:** falhas técnicas recuperáveis devem ser tratadas dentro das permissões previamente autorizadas antes de escalar ao operador humano.
- **Autoaperfeiçoamento ≠ autogovernança:** o Cockpit pode identificar falhas e propor melhorias, mas nunca alterar autonomamente políticas, permissões ou autoridade.

---

## 4. Arco Operacional Transversal

**Intenção → Conhecimento / Epistemologia → Decisão → Autorização → Execução → Evidência / Resultado**

Cada etapa possui significado próprio e **nenhuma implica automaticamente a seguinte**: intenção não concede autoridade; conhecimento não aprova decisões; decisão não concede autorização; autorização não comprova execução; execução não comprova resultado.

---

## 5. Segurança, Isolamento e Fronteira de Execução

### Separação Obrigatória: Execution Runtime Windows vs. Subprocesso `OpenCodeAdapter`

| Camada / Fluxo | Mecanismos Implementados na `main` | Limites e Riscos Residuais Explícitos |
|---|---|---|
| **Execution Runtime** (`/execute`) | Windows-only: `AppContainer`, ACLs Win32 (`win_acl`), Win32 Job Objects, `CommandSpec` estruturado, `allowed_write_paths`, `WorkspaceIsolation` / `WorkspaceIntegration` com detecção de deriva. | Ambientes não-Windows retornam HTTP `503` intencional na rota de execução. |
| **Subprocesso `OpenCodeAdapter`** (`/propose`) | Opera em `proposal_only` (`patch_integrated = False`), com `opencode.json` (`deny_all`), diretório de trabalho vazio `_oc_work`, `_build_minimal_env`, parser NDJSON *fail-closed* e teardown via Win32 Job Object. | **Sem AppContainer, sem token restrito e sem bloqueio de rede em nível de SO** — riscos residuais documentados na Etapa 6.3 (processos sob mesma conta do usuário Windows e janela de TOCTOU). |
| **Governança Pré-Egresso (6.3)** | Default *fail-closed* `LOCAL_ONLY`; `CLOUD_ALLOWLISTED` exige allowlist, exclusão física de `forbidden_paths` antes da exposição do workspace, selo único (`egress_authorizations`) e auditoria append-only (`egress_decisions`). | Provedores cloud adicionais permanecem condicionados à validação prática atrás das barreiras da 6.3. |
| **Sessão Local e Auditoria** | Bind exclusivo em `127.0.0.1`, `bootstrap_code` único em memória → cookie `HttpOnly; SameSite=Strict`, validação de `Origin`/CORS e campos de auditoria (`SessionContext.to_audit_dict()`). | `human_confirmation_evidence = None` na sessão local enquanto não houver canal independente de confirmação humana. |

---

## 6. Epistemologia, Memória e Grafos

- **Distinção epistemológica:** o sistema separa `hard_fact` / `verified_fact` (fato observado), `hypothesis` (hipótese), `recommendation` / inferência, norma/restrição (`constraint`), decisão aprovada (`decisions` com `LifecycleState.APPROVED`) e evidência verificável (`evidence` + `context_item_evidence`). Descobertas read-only ficam isoladas em `discovered_candidates` (`ADR-013`, `ADR-014`).
- **Memória Governada vs. Modelo Vivo:** **Memória Governada** é o núcleo conceitual de conhecimento versionado e revisável (parcialmente implementado em `engineering_memory`, `decisions`, `evidence`). **Modelo Vivo** é a projeção atual do estado e necessidades do projeto (sem tabela própria; manifestado por `OperationalSignalService` e `EvolutionSnapshotService`).
- **Grafos em SQLite:** `context_relations` já persiste arestas L1 no SQLite; a expansão para um grafo mínimo de conhecimento e impacto em SQLite é **evolução condicional** sob regra invariante: **o grafo não determina verdade, não concede permissões e não substitui a governança**.

---

## 7. Observabilidade Real (Etapa 6.4A–D)

- **Persistência e correlação:** `proposal_attempts` (6 outcomes, `attempt_number` transacional, `duration_ms` monotônico, métricas NDJSON *fail-closed*), `run_skill_usages` (versão exata via `skill_commit_sha`/`skill_content_hash`) e handoff `/propose` ↔ `/execute` (`mission_executions.proposal_attempt_id`, `trace_id`).
- **Leituras, indicadores e snapshots:** leituras read-only em `store.py`, calculador puro `ObservabilitySummary` (`observability_summary.py`), rota `GET /api/projects/{project_id}/observability` (`evolution_routes.py`), sinais factuais/heurísticos provisórios em `operational_signals.py` e comparação anti-delta-falso em `evolution_snapshots.py`.
- **Fronteira semântica:** métricas operacionais verificáveis (`proposal_first_pass_rate`, taxas de sucesso técnico, latência, telemetria NDJSON) **nunca** equivalem a competência de agente ou qualidade final de engenharia.

---

## 8. Apresentação na UI: Modo Normal ↔ Modo Fantasia (*Reino da Inteligência*)

- **Modo Normal** (nomenclatura técnica) e **Modo Fantasia — *Reino da Inteligência*** (camada narrativa: ministérios, habitantes, diário) são **exclusivamente duas apresentações de interface**, planejadas para a Etapa 7.0.
- Compartilham **100% o mesmo backend técnico neutro**, APIs, políticas, permissões e tabelas SQLite. Metáforas narrativas nunca entram em schemas, contratos Pydantic ou regras de governança.

---

## 9. Rastreabilidade de ADRs e Horizonte Evolutivo

### ADRs Preservados (`docs/ADR/`)

| ADR | Status Documental no Arquivo | Situação na `main` (`4243d1a`) |
|---|---|---|
| [`ADR-002`](../ADR/ADR-002-interface-web-mapa-vivo.md) | Aceito | Incorporado (`FastAPI` + `React/Vite` + `Cytoscape.js`) |
| [`ADR-013`](../ADR/ADR-013-dois-grafos-separados.md) | Aceito | Incorporado (`discovered_candidates` separado de `context_relations`) |
| [`ADR-014`](../ADR/ADR-014-fronteira-read-only-e-antivies-automacao.md) | Aceito | Incorporado (`manifest_scanner.py` read-only + revisão individual) |
| [`ADR-015`](../ADR/ADR-015-escopo-local-e-exclusao-dora.md) | Aceito | Incorporado (escopo local-first; exclusão de métricas DORA) |
| [`ADR-016`](../ADR/ADR-016-revalidacao-evidencias-por-trecho.md) | **Proposto** *(status documental preservado)* | Migration `008` (`selector`, `excerpt_hash`, `revalidated_by`, `revalidated_at`, `previous_content_hash`) + `governance.py:confirm_item_evidence_revalidation` implementam o escopo de revalidação por trecho mantendo o ADR documentalmente como `Proposto` |
| [`ADR-017`](../ADR/ADR-017-fronteiras-revalidacao-e-sucessao.md) | Implementado | Incorporado (`test_adr017_boundaries.py`) |
| [`ADR-018`](../ADR/ADR-018-governanca-n3-e-autorizacao-recursos.md) | Implementado | Incorporado (migrations `009`–`010`, `skill_resource_governance.py`) |

### Maturidade Atual vs. Horizonte
- **Implementado na `main` (`ddc939f`, pós-Etapa G, `user_version = 21`):** L1–L4, N3 (`ADR-018`), Execution Runtime Windows (`5B`), `Agent Gateway` + `AgentProposalService` (`6.1–6.2`), Governança de Egresso Cloud (`6.3`, `user_version = 19`), Observabilidade (`6.4A–D`, `user_version = 20`) e Governed Access Layer / MCP read-only (Etapa G, PR #39, `user_version = 21`).
- **Planejado:** Etapas `6.5` (Experimentação e Evolução Governada), `6.6` (Eficiência e Destilação Determinística) e `7.0` (Observatório Real e UI Normal ↔ Fantasia).
- **Experimental / Condicional:** grafo mínimo em SQLite (read-only), colaboração progressiva estilo Swarm, segundo Harness externo, RAG e provedores cloud adicionais atrás da Etapa 6.3.
