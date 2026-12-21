# Changelog

Todas as mudanças notáveis do **Cockpit de Contexto** (`context-cockpit`) são documentadas neste arquivo com base no histórico real da `main`.

## [Hardening do Control Plane] — PR #40 (`f7ea9da`)

Integrado na `main` em `f7ea9da` (commit `f8987d3`):

- **38/38 rotas mutáveis/executáveis protegidas por `require_session`:** inclusão de `POST /api/harness/execute-python` (avaliada antes de `COCKPIT_HARNESS_ENABLED`), `POST /api/executions/{execution_id}/integration/reconcile` e todas as rotas `POST`/`PUT`/`PATCH`/`DELETE` em `app.py`, `l2_routes.py`, `l3_routes.py` e `evolution_routes.py`; remoção de chamada duplicada a `call_next` em `reject_cross_origin_writes`.
- **`LocalSessionManager` obrigatório nos routers:** removido o fallback silencioso em `create_l2_router`, `create_l3_router` e `create_evolution_router`, exigindo a instância compartilhada da aplicação.
- **Guarda introspectiva de rotas (`tests/test_session_auth.py`):** `_iter_effective_api_routes(app)` confronta as rotas descobertas com `EXPECTED_ROUTE_CLASSIFICATION` e valida `require_session`. Executada efetivamente com `fastapi==0.168.0` (local e CI); a versão mínima `0.115.12` da faixa declarada `>=0.115.12,<1.0` não foi executada.
- **Frontend (`frontend/src/api.ts` e `ContextGraphView.tsx`):** `fetchWithSession` impõe `credentials: "include"` sem sobrescrita e lança `SessionAuthError` em HTTP `401`, com captura e exibição visível na confirmação de evidência.

## [Etapa G — Compiled Context MCP] — PR #39 (`d98ca3b`)

Integrado na `main` em `d98ca3b` (commits `f6c7ffc`, `4a50b90`):

- **`get_compiled_context` V1:** disponibiliza contexto exclusivamente a partir de `Package` aprovado e congelado no SQLite (sem compilação ao vivo nem acesso a disco/Git), com verificação de integridade de snapshot/pacote e re-renderização do Markdown a partir do snapshot validado.
- **`premise_manifest` e `drift` informativo:** anexa manifesto de premissas e indicador não autorizativo de divergência pós-aprovação (`drift_check_status`: `complete` / `unavailable`, `drift_detected`).
- **`EgressPolicy.max_egress_bytes`:** cálculo determinístico de tamanho aplicado ao conteúdo serializado de `TextContent.text` nas respostas de `get_compiled_context`, com piso configurado de `2.048` bytes (`ge=2048`); não representa um limite sobre o frame JSON-RPC/stdio completo, não inclui o `structuredContent` duplicado e não se aplica uniformemente a todas as ferramentas MCP.

## [Integridade de Evidências e Neutralização N3] — PR #38 (`3528b64`)

Integrado na `main` em `3528b64` (commit `3e2a2c8`):

- **Endurecimento de `neutralize_untrusted_tag` (`src/cockpit/export/renderer.py`):** cobertura idempotente para variantes com espaços, quebras de linha, atributos e barra adicional sem colisão entre `untrusted_skill` e `untrusted_skill_resource`.
- **Separação epistêmica em evidências:** distinção explícita entre `hashState` (`hashed` / `unhashed`) e `verificationState` (`not_applicable`). Esta entrega substituiu a abordagem anterior da PR #17 (encerrada como substituída, não integrada).

## [Etapa F — Governed Knowledge MCP] — PR #37 (`f58b055`)

Integrado na `main` em `f58b055` (commits `5e54e91`, `90b6e22`, `1f06e32`):

- **`get_governed_knowledge` V1:** consulta governada de `decisions`, `memories` e `evidence` sobre a Governed Access Layer, com `TOOL_PURPOSE_MAP` unificado, validação estrutural estrita, `ToolAnnotations` e auditoria em `mcp_audit_events`.
- **Verificações C4/C5 e ressalva:** `pip-audit` sem vulnerabilidades conhecidas (C5) e smoke test de protocolo C4 validado via Python SDK sobre MCP stdio; a validação ponta a ponta com cliente agente real (ex.: OpenCode) permanece pendente.

## [Etapas D–E — Governed Access Layer e MCP Inicial] — PR #36 (`39c94ef`)

Integrado na `main` em `39c94ef` (`PRAGMA user_version = 21`):

- **Governed Access Layer e servidor MCP stdio (`ADR-019`):** camada central de autorização, auditoria (`mcp_audit_events`, migration `021`) e adaptador fino MCP stdio com as ferramentas iniciais `get_project_brief` e `get_envelope_state`.

## [Etapa 6.4 (6.4A–D)] — 2026-12-18 (Observabilidade, Correlação e Métricas)

Integrado na `main` em `2cdd5ff` (PR #33, `PRAGMA user_version = 20`):

- **6.4A — Correlação e Infraestrutura (`ef3a4bf`):** migration `020_observability_correlation.sql`, tabelas append-only `proposal_attempts` e `run_skill_usages`, alocação transacional de `attempt_number`, `classify_execution_correlation` e handoff `/execute` com `proposal_attempt_id`/`trace_id`.
- **6.4B — Persistência de Tentativas (`ef3a4bf`):** contrato em `docs/architecture/CONTRATO_6_4B_PERSISTENCIA_TENTATIVAS.md`, persistência dos 6 outcomes em `AgentProposalService` + `/propose` com `duration_ms` monotônico e `decision_id`s reais, sem retry automático.
- **6.4C — Parser NDJSON (`dc244ee`):** `parse_opencode_ndjson_metrics` puro e *fail-closed* exigindo stream completo e `termination_confirmed`.
- **6.4D — Indicadores, Sinais e Snapshots (`8c902bd`):** calculador puro `ObservabilitySummary`, leituras read-only em `CockpitRepository`, `GET /api/projects/{project_id}/observability`, novos sinais em `OperationalSignalService` sem falsos positivos e comparação anti-delta-falso em `EvolutionSnapshotService`.
- **Proveniência dos testes:** no commit `8c902bd` (integrado pelo PR #33), a suíte completa apresentou `485 passed, 2 skipped, 0 failed` na validação/CI do PR; na `main` pós-merge (`2cdd5ff`), foram confirmados `487` itens coletados e `14` testes direcionados aprovados (sem reexecução integral local pós-merge).

## [Etapa 6.3] — 2026-12-18 (Governança de Egresso Cloud)

Integrado na `main` em `e2a5659` (PR #23, `PRAGMA user_version = 19`):

- **Barreira pré-egresso *fail-closed*:** modos `LOCAL_ONLY` vs. `CLOUD_ALLOWLISTED`, classificação pré-egresso, exclusão física de `forbidden_paths` na materialização do workspace, selo de uso único (`package_hash` + `human_confirmation_evidence`) e tabelas append-only `egress_authorizations` / `egress_decisions`.
- **Limitações documentadas:** `OpenCodeAdapter` executa sem AppContainer nem bloqueio de rede em nível de SO (apoiado em `opencode.json` `deny_all`, `_oc_work` vazio, `_build_minimal_env` e Win32 Job Object).

## [v0.6.2 / Etapas 6.1–6.2] — 2026-12-16 a 2026-12-17 (Adapter, Gateway Neutro e Contenção)

Integrado na `main` em `6811bb8` (PR #19), `5765369` (PR #20), `7287373` (PR #21) e `aaace12` (PR #22):

- **Marco 6.1 (`72c7f43`, `774e940`, `c87efe3`):** `OpenCodeAdapter` em modo `proposal_only`, suporte ao stream NDJSON e teardown determinístico via Win32 Job Object.
- **Marco 6.2 (PR #19 — `88e4f1e`, `4b2cd99`, `2fb8d05`, `6811bb8`):** extração do contrato neutro `ExternalAgentAdapter` (`agent_gateway.py`), sessão local via `bootstrap_code` + cookie `HttpOnly; SameSite=Strict` + CSRF, `AgentProposalService` (`resolution_kind`) e contenção de `project.source_root`.
- **Hardening de caminhos (PR #20 — `678c946`, `5765369`):** detecção de NTFS junctions/reparse points em `repo_root_guard.py`.
- **Documentação e censo inicial (PR #21 — `7287373`, PR #22 — `aaace12`):** `README.md` / `README.pt-BR.md` bilíngues e `docs/PROJETO_INSTITUCIONAL_REINO.md`.

## [Etapas L1–L4, N3 (ADR-018) e 5B] — 2026-12-14 a 2026-12-16

- **N3 / `ADR-018` (`dbeec22`, `251e6ad`, `fa2e53a`, `2026-12-14`):** governança N3 de recursos e skills, revogação atômica (`migration 010`) e interface de autorização.
- **5B — Execution Runtime Windows (`4c5a2f6`, `0210a6b`, `d3097d0`, `80ac5af`, `0b6e081`, `40692b0`, `2eb38ea`, `2026-12-16`):** harness Windows (`AppContainer`, `win_acl`, Win32 Job Objects, `503` fora do Windows), `WorkspaceIsolation`, `WorkspaceIntegration` (`migrations 014–015`) e `MissionExecutorService`.
- **L1–L4 (`a985637`, `d01e711`, `51c501d`, `d60aba8`, `777ceb4`, `2f421e1`, `4b6476e`, `2026-12-16`):** `MissionEnvelope` (`migration 011`), `EngineeringMemory` (`migration 012`), `ControlledPlannerService` (`migration 013`), `EvolutionSnapshotService`, `OperationalSignalService` e UI em 7 áreas.

## [v0.4.2] — Marco 5 e Hardening Local

### Corrigido e Endurecido
- **Validação estrita de `Origin` e CORS na API local:** middleware explícito e `CORSMiddleware` aceitam apenas origens locais nas portas `5173`, `8000` e a porta definida em `--port` (`COCKPIT_PORT`), além de requisições sem `Origin`; origens externas (com ou sem `Content-Type`) e outras portas locais recebem `403`.
- **Bloqueio estrito de `--host` não-local no CLI (`python -m cockpit`):** recusa qualquer bind fora de loopback (`127.0.0.1`, `localhost`, `::1`) com código de saída `2` (a API local não possui autenticação).
- **Leitura única de bytes e SHA-256 em `manifest_scanner.py`:** elimina janela de leitura dupla entre parsing e cálculo de hash de `pyproject.toml` e `package.json`.
- **Versão sincronizada para `0.4.2`:** alinhada entre `pyproject.toml`, `src/cockpit/__init__.py`, `frontend/package.json` e `SECURITY.md`.
- **Critérios pré-registrados do Marco 5 (`docs/PROPOSTA_MARCO_5.md`):** adicionados `benchmarks/marco-5/runs.json` (grupo *Sem Cockpit* + `rework_rounds` numérico), exigência de `task_succeeded` nos dois grupos, proteção contra piora cruzada de métricas e classificação explícita **`Inconclusivo`**.
- **Clareza no relatório do Marco 4A (`docs/evaluacao-marco-4a.md`):** métrica explicitamente descrita como *"promovidos sem edição com vínculo `SUPPORTS` (`unverified`)"*.

## [v0.4.1] — 2026-12-12 (Release Técnica do Marco 4A)

Primeira release técnica oficial, encerrando o **Marco 4A — Bootstrap Determinístico de Contexto** (`ADR-013`, `ADR-014`, `ADR-015`) com integridade transacional auditada, smoke suite validada em Windows e fluxo completo de adoção local.

### Adicionado
- **Descoberta de Contexto Read-only (Marco 4A):** scanner somente-leitura (`src/cockpit/ingestion/manifest_scanner.py`) para `pyproject.toml` e `package.json`, com proteção contra symlinks externos, exclusão de `.env` e filtro preventivo de segredos.
- **Inventário Separado e Revisão Humana Individual (`ADR-013` / `ADR-014`):** tabela `discovered_candidates` (Migrations `v5`–`v7`), painel `BootstrapReviewPanel.tsx` com fluxo **"pensar primeiro"** (`Ver sugestão` -> `Promover`, `Editar e promover` ou `Descartar`, sem botão *"Aprovar tudo"*) e cronômetro individual por candidato (`revealedAtById`).
- **Compilador `0.3.0`:** classificação de skills sem interseção com `stage.scope` em Tier 3 (`excluded_low_relevance`), preservando overrides manuais e compatibilidade de snapshots `0.1.0`/`0.2.0`.
- **Experiência de Entrada e Ciclo Contínuo:** Termo Inicial de Boas-Vindas (`OnboardingGuide.tsx`), painel **`Comece por aqui`** estilo VS Code + botão global **`Novo Projeto`** no cabeçalho, refresh automático do **`Mapa Vivo`** após promoção e cartão de **`Próximo passo do ciclo contínuo`** na aba **`Pacotes`**.
- **Inicialização em 1 comando e Saúde Comunitária:** `python -m cockpit --open` (`src/cockpit/__main__.py`), `CONTRIBUTING.md`, `CODE_OF_CONDUCT.md`, templates de Issue/PR e guia de backup/restauração SQLite no Windows (`README.md`).
- **Relatórios Oficiais:** `docs/evaluacao-marco-3.md` e `docs/evaluacao-marco-4a.md` (`5/5` = `100%` com evidência `SUPPORTS`, superando a meta `>= 80%` do `ADR-014`).
- **Proposta Fechada do Marco 5:** `docs/PROPOSTA_MARCO_5.md` com trilha congelada de benchmark e critérios objetivos de saída.

### Corrigido e Endurecido
- **Atomicidade Transacional Real:** `promote_candidate_atomic()` em `store.py` (todas as gravações da promoção em uma única transação SQLite) e migrações atômicas (`BEGIN IMMEDIATE` / `ROLLBACK`) em `database.py`, cobertas por testes de falha intermediária e rollback.
- **Segurança Local e CI:** `TrustedHostMiddleware`, detecção de segredos (`url_credentials` + todos os cadastros), validação Projeto↔Etapa, HTTP 404 em entidades inexistentes e menor privilégio por job em `.github/workflows/codeql.yml`.

### Evidências de Validação da Release (`v0.4.1`)
- **Backend:** `82 passed` (`pytest`), `ruff check src tests` limpo.
- **Frontend:** `27 passed` (`vitest`), `tsc && vite build` limpo.
- **Smoke Suite em Windows:** CLI `python -m cockpit --help`, seed `User Management API`, servidor HTTP real, frontend em `/`, compilação + aprovação de pacote, exportação Markdown/JSON e ciclo completo de backup/restauração SQLite — **7/7 passos aprovados sem bloqueadores**.
