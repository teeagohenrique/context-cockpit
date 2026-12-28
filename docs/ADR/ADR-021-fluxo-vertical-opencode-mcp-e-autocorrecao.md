# ADR-021 — Fluxo Vertical OpenCode + MCP, Fronteira TCB/DI e Autocorreção Governada

- **Status:** Proposto (decisões arquiteturais da Onda 5; implementação fatiada em 5.2, 5.3 e 5.4)
- **Data:** 26 de dezembro de 2026
- **Relacionado a:** `ADR-019`, `ADR-020`, `docs/research/AUD-004-context-engine-v2.md`, `docs/research/otimizacao-contexto-pos-h1.md`, `database/schema.sql` (sem nova migration)

> **Nota normativa de abertura:** Este ADR formaliza a arquitetura de integração vertical da **Onda 5** do Context Cockpit sobre o estado verificado na `main`. Ele distingue explicitamente o que já está **Implementado**, o que está **Testado**, o que foi **Comprovado em runtime** e o que permanece **Não demonstrado**. Nenhuma assinatura isolada, fixture de teste ou declaração documental é tratada como prova de integração operacional ponta a ponta.

---

## 1. Contexto e Estado Verificado Pós-Pré-Onda 5

Após o encerramento das travas da Pré-Onda 5 (`R1`, `R2+R4`, `R5` e `Telemetria`), o repositório apresenta separação consolidada entre módulos da **Trusted Computing Base (`TRUSTED_TCB_PATHS`, `TCB_VERSION = "2026-12-24.v2"`)** e módulos externos de recuperação e composição. A auditoria literal da `main` estabelece a seguinte fronteira entre o que está comprovado e o que permanece desconectado:

| Área | Implementado e Testado | Comprovado em Runtime | Não Demonstrado / Desconectado |
| :--- | :--- | :--- | :--- |
| **Segurança de segredos (`R1`)** | `detect_secrets` e `redact_secrets` em `src/cockpit/domain/security.py` (TCB) endurecidos para JSON, JSON escapado, ANSI/ANSI split, escapes literais, prefixos/sufixos e idempotência. | Comprovado em suíte unitária e validação offline. | — |
| **Falhas e término (`R2` + `R4`)** | `build_failure_delta`, `to_external_candidate` e `validate_prunable_candidates` em `src/cockpit/services/failure_delta.py` (fora da TCB) com normalização de caminhos e classificação de `termination_unconfirmed`. | Validado em fixtures de teste e `offline_validation.py`. | **Zero chamadores em produção:** nenhum serviço em `src/cockpit/` invoca `build_failure_delta` ou `validate_prunable_candidates` fora de `retrieval/offline_validation.py`. |
| **Recuperação v2 (`R5`)** | `PackageFormat` (`v1`/`v2`), compilação e aprovação congelada em `compiler.py`/`governance.py`, `resolve_external_pointer_for_access` e `src/cockpit/mcp_entrypoint.py` (fora da TCB). | `GovernedAccessLayer` aplica `allowed_read_paths`, `forbidden_paths`, `project.source_root`, limites e `_sanitize_external_pointer_result` quando `external_pointer_resolver` é injetado. | **Desconectado no executor:** `launch_execution_mcp_server` (`src/cockpit/services/mission_executor.py`) inicia `cockpit.mcp.server` sem `external_pointer_resolver`, mantendo `external_evidence` negado fail-closed; além disso, a credencial MCP emitida pelo executor ainda não inclui `resolve_context_pointer` em `allowed_tools`. |
| **Telemetria NDJSON** | `stream_readers_finished` fail-closed (default `False`), `stream_complete` estrito, redação contextual de `stop_reason`, `error_code` pós-validação e cobertura por subcampo em `observability_summary.py`. | Validado por testes de adaptador, persistência e resumo. | **Multi-step (`ndjson_step_count > 1`) e semântica `input` vs `cache.read`:** mantidos fail-closed (`UNAVAILABLE`) até captura empírica de evento `step_finish` real em provedor ativo. |
| **Enforcement de `MissionEnvelope`** | `allowed_read_paths` e `forbidden_paths` aplicados em `materialize_isolated_workspace` e `GovernedAccessLayer`; `allowed_write_paths` e `forbidden_paths` aplicados em `agent_proposal.py`, `enforce_envelope_scope` e `workspace_integration.py`. | Comprovado no isolamento AppContainer e validação de diff. | Integração completa das 8 etapas em uma demonstração vertical única com recuperação externa e retry por `FailureDeltaRecord`. |
| **Benchmark `H1`** | Diretório `benchmarks/h1/` presente na `main` (`PROTOCOL.md`, `runner.py`, `runs.json`, `test_runner.py`, tarefas `T1`–`T5`). | — | Conteúdo da PR aberta para `benchmarks/h1/` ainda não auditado após as correções de compilador e telemetria. |

---

## 2. Decisão 1 — Injeção de Dependência do Runtime MCP no `MissionExecutorService` (Preservação da TCB)

Tanto `src/cockpit/services/mission_executor.py` quanto `src/cockpit/api/*` pertencem a `TRUSTED_TCB_PATHS` (`TCB_VERSION = "2026-12-24.v2"`). Por regra inviolável de fechamento do oráculo e fronteira TCB, **módulos dentro da TCB não podem importar `cockpit.mcp_entrypoint` nem `cockpit.retrieval.*`**.

Fica decidido o seguinte modelo de composição por **Injeção de Dependência (DI)**:

1. **Contrato de DI no `MissionExecutorService` e precedência com `mcp_session_runner`:**
   - Adicionar ao construtor de `MissionExecutorService` o parâmetro opcional keyword-only `mcp_server_launcher` com assinatura tipada exata (`Protocol`/`TypeAlias` compatível com `launch_execution_mcp_server`): `(mcp_env: Mapping[str, str], *, cwd: Path | None = None) -> subprocess.Popen[bytes]`.
   - O valor padrão permanece **fail-closed**: `launch_execution_mcp_server` executando `python -m cockpit.mcp.server` sem `external_pointer_resolver`, garantindo que qualquer instância direta sem composição externa continue negando `external_evidence`.
   - **Precedência explícita:** preserva-se a prioridade existente em `mission_executor.py` — se `mcp_session_runner is not None` (caminho de teste/sessão controlada), ele tem precedência; caso contrário, com `enable_mcp=True`, o executor aciona `self.mcp_server_launcher(dict(mcp_dedicated_env), cwd=repo_root)`. Falha no lançamento é tratada como falha controlada de execução (`INTERRUPTED`), sem bypass.
2. **Composition root exclusivamente fora da TCB (incluindo API L3):**
   - A injeção do launcher que executa `cockpit.mcp_entrypoint` ocorre exclusivamente em composition root fora de `TRUSTED_TCB_PATHS` (ex.: `src/cockpit/__main__.py` ou factory externa).
   - Em `src/cockpit/api/l3_routes.py`, `default_executor_svc = MissionExecutorService(repo)` permanece como fallback fail-closed, e `_get_executor` já consulta `request.app.state.l3_executor`. O composition root externo injeta `app_instance.state.l3_executor = MissionExecutorService(repo, mcp_server_launcher=...)` (ou repassa `mcp_server_launcher` opcional para `create_app`), sem que `src/cockpit/api/*` ou `mission_executor.py` importem `cockpit.mcp_entrypoint` ou `cockpit.retrieval.*`.
3. **Invariantes de segurança e separação em quatro camadas (`R5` no executor):**
   - **Conectividade:** o processo MCP recebe `external_pointer_resolver` exclusivamente pelo composition root externo (`cockpit.mcp_entrypoint`), via `mcp_server_launcher` injetado no `MissionExecutorService`. O executor constrói e limpa `mcp_dedicated_env` + token `EXECUTION_BOUND`, mantém o ciclo de vida do subprocesso e o encerramento em `_cleanup_mcp_session`/`finally`; o composition root não adquire autoridade adicional por injetar o launcher.
   - **Autorização (regra determinística na TCB):** a existência de decisão válida genérica para outra finalidade, de `allowed_read_paths` ou de `recoverable_pointers` indica apenas **disponibilidade de contexto**, nunca autoridade. A TCB somente poderá incluir `resolve_context_pointer` em `allowed_tools` quando **simultaneamente**: (a) existir decisão válida do mandato (verificada pela TCB via `validate_mandate_decisions`) cujo escopo autorize **expressamente** a recuperação de contexto externo, vinculada à missão, ao projeto e ao `MissionEnvelope` (e respectivo pacote v2) correspondentes, (b) o `mcp_server_launcher` externo estiver cabeado (não o default legado) e (c) o `MissionEnvelope` possuir contexto externo/escopo de leitura aplicável (`package_id` vinculado a snapshot v2 com `recoverable_pointers` ou `allowed_read_paths` não vazio). A finalidade `AccessPurpose.CONTEXT_POINTER_RESOLVE` deverá ser concedida exclusivamente como consequência dessa autorização específica (restringindo `allowed_purposes` ao mapeamento coerente das `allowed_tools` concedidas).
   - **Governança:** `GovernedAccessLayer` (TCB) permanece o único gatekeeper autoritativo, validando autenticação, `MissionEnvelope`, `allowed_read_paths`, `forbidden_paths`, `project.source_root`, limites de bytes/tokens e `_sanitize_external_pointer_result` antes de entregar qualquer payload (`context access != authority`).
   - **Ausência de integração:** sem launcher cabeado ou sem permissão explícita na credencial, a resolução de `external_evidence` continua resultando em negação fail-closed, nunca em fallback permissivo.

---

## 3. Decisão 2 — Fluxo Vertical Ponta a Ponta (8 Etapas) sob `MissionEnvelope`

O fluxo vertical completo da Onda 5 coordena os componentes existentes em 8 etapas sequenciais, preservando a fronteira entre TCB e camadas externas e a regra **`Verified Outcome ≠ Agent Claim`** (`task_succeeded`, determinado pelo oráculo, é o critério real de sucesso; `proposal_valid` é apenas um estado intermediário de admissibilidade de proposta e não substitui `task_succeeded`):

| Etapa | Papel no Fluxo Vertical | Componente Concreto | Fronteira TCB | Invariante / Saída |
| :--- | :--- | :--- | :--- | :--- |
| **1. Missão** | Registro do projeto, objetivo e raiz confiável (`source_root`). | `CockpitRepository` + `resolve_trusted_repo_root` (`repo_root_guard.py`) | Dentro da TCB | Nenhuma operação de disco aceita caminho fora de `project.source_root`. |
| **2. Planejamento** | Definição de metas, etapas, escopo (`allowed_read_paths`, `allowed_write_paths`, `forbidden_paths`) e decisões. | `PlannerService` (`planner.py`) | Fora da TCB | Sugestões do planner não concedem autoridade sem aprovação humana. |
| **3. Seleção** | Recuperação estrutural read-only e compilação v2 do contexto. | `ast_retriever.py` / `task_signals.py` (fora) + `ContextCompiler.compile_route` (TCB) | Mista (DI / sem import de `retrieval` na TCB) | Candidatos externos marcados `untrusted=True`; retenção obrigatória garantida para `CONSTRAINT`, `ACCEPTANCE_CRITERION`, `Decision(mandatory=True)` e `FAILURE_DELTA`. |
| **4. Autorização** | Aprovação humana e congelamento do pacote v2 + validação/autorização do `MissionEnvelope`. | `GovernanceService.approve_and_freeze_package` + `MissionEnvelopeService.authorize_envelope` | Dentro da TCB | Revalidação física de proveniência/hashes/trechos em disco; bloqueio de segredos e caminhos proibidos antes de persistir o pacote congelado. |
| **5. Execução OpenCode + MCP** | Geração de proposta (`proposal_only`) e/ou execução isolada com acesso sob demanda via MCP. | `OpenCodeAdapter` + `MissionExecutorService` + `win_appcontainer.py` + `mcp_entrypoint` (via DI) / `GovernedAccessLayer` | Executor/Adapter/GA na TCB; `mcp_entrypoint` e `pointer_resolver` fora | Workspace isolado materializa somente `allowed_read_paths` menos `forbidden_paths`; MCP entrega apenas trechos governados e sanitizados. |
| **6. Verificação** | Inspeção independente pós-execução, escopo de escrita, fechamento Oracle e `required_checks`. | `inspect_workspace_changes`, `enforce_envelope_scope`, `analyze_oracle_closure`, `_default_isolated_check_runner` | Dentro da TCB | `Verified Outcome ≠ Agent Claim`; qualquer alteração fora de `allowed_write_paths`, em `forbidden_paths` ou na TCB/oráculo descarta o patch. |
| **7. Evidências** | Persistência atômica de tentativa, telemetria, execução, evidências e transição de estado. | `record_proposal_attempt`, `finalize_mission_execution_atomic`, `Evidence` | Dentro da TCB | Métricas permanecem estritamente observabilidade; falhas técnicas ou de governança registram diagnóstico sanitizado sem vazar segredos. |
| **8. Próxima Ação** | Decisão determinística de conclusão, escalonamento humano ou retry com `FailureDeltaRecord`. | Orquestração externa (Onda 5.3) usando `build_failure_delta` + `to_external_candidate` + `WorkspaceIntegrationService` (TCB) | Derivação de delta fora da TCB; integração na TCB | Integração humana obrigatória para aplicar diff aprovado; em falha elegível a retry, gera `FailureDeltaRecord` para a próxima iteração. |

---

## 4. Decisão 3 — Autocorreção com `FailureDeltaRecord` e Separação do Pacote Congelado v2

Preserva-se integralmente a regra de integridade da `R5`: **`GovernanceService.approve_and_freeze_package` mantém sua allowlist estrita (`CODE_SYMBOL` e `CODE_EXCERPT` verificados fisicamente em disco contra `project.source_root`) e NÃO aceita candidatos de tipo `FAILURE_DELTA`.**

Para viabilizar a autocorreção governada na transição da Etapa 7 para a Etapa 8 sem contaminar o pacote institucional congelado:

1. **Derivação fora da TCB via repositório institucional:** um orquestrador de retry (fora de `TRUSTED_TCB_PATHS`) lê `ProposalAttemptRecord` e, quando existir, `MissionExecutionRecord` exclusivamente através da interface pública do `CockpitRepository` (`list_proposal_attempts`, `list_mission_executions` / `get_mission_execution` — sem SQL ad hoc e sem contornar a governança), e chama `build_failure_delta(..., repo_root=...)` seguido de `to_external_candidate(...)`.
2. **Injeção na recompilação de retry:** o `FAILURE_DELTA` é convertido em `ExternalContextCandidate` (modelo Pydantic v2 imutável, `extra="forbid"`, sem campo `mandatory`) via `to_external_candidate` e injetado exclusivamente em `ContextCompiler.compile_route(..., external_candidates=...)`. Sua retenção é garantida estruturalmente na Passagem 6B (`src/cockpit/services/compiler.py`), que ordena `FAILURE_DELTA` antes dos demais candidatos externos e o inclui mesmo acima do orçamento (sinalizando `BlockingCode.OVER_BUDGET`), sem gravar em `package_items`.
3. **Garantias da Passagem 6B e separação de persistência:**
   - A Passagem 6B do `ContextCompiler` garante retenção prioritária e fail-closed de `FAILURE_DELTA`, respeitando limites de orçamento (`OVER_BUDGET` quando excedido) e mantendo todo conteúdo sob `<untrusted_code_evidence>` sem vazar segredos.
   - O `FailureDeltaRecord` efêmero da tentativa não é gravado na tabela institucional `package_items` nem altera retrospectivamente o pacote congelado aprovado pela governança humana.

---

## 5. Decisão 4 — Barreira Obrigatória de Poda Automática (Critério `R3`)

Fica estabelecido como critério bloqueante da fatia 5.3 que **nenhum podador automático de contexto na Onda 5 pode descartar itens antes de submetê-los a `validate_prunable_candidates` (`src/cockpit/services/failure_delta.py`)**.

- Antes de qualquer poda automática, os candidatos passam obrigatoriamente por `validate_prunable_candidates` (`src/cockpit/services/failure_delta.py`), que protege estruturalmente `FAILURE_DELTA` (além de `ContextItem`, `Decision`, `Skill`, `CompilationCandidate` e objetos com `mandatory=True`) por allowlist estrita de `_PRUNABLE_EXTERNAL_TYPES` e rejeição fail-closed por `origin == "failure_delta"`, prefixos `failure_delta:` / `fdelta:` e `relevance_signals` de falha (`failure_class:` / `recommended_action:`).
- **Invariante de não-substituição:** `validate_prunable_candidates(...)` retorna `tuple[ExternalContextCandidate, ...]`; o podador automático na Fatia 5.3 só pode receber e descartar itens da tupla retornada diretamente por essa função, nunca da lista original pré-validação, sem reatribuição ou bypass.
- A aceitação da fatia 5.3 exige **teste de integração obrigatório** exercitando a cadeia real de poda após `validate_prunable_candidates` (incluindo falha explícita quando item protegido tenta entrar no conjunto podável).

---

## 6. Decisão 5 — Fatiamento Incremental da Onda 5 e Ponte Contratual para a Onda 6 (`H1`)

### Fatiamento da Onda 5
- **Fatia 5.1 (este ADR):** formalização da arquitetura vertical, fronteira TCB/DI, autocorreção por `FailureDeltaRecord`, barreira `R3` e critérios de aceite.
- **Fatia 5.2 (Wiring MCP no `MissionExecutorService`):** adição do parâmetro `mcp_server_launcher` no executor (default fail-closed), composição externa fora da TCB conectando `cockpit.mcp_entrypoint`, liberação condicionada de `resolve_context_pointer` na credencial `EXECUTION_BOUND` quando aplicável, e teste E2E real com resolução de `external_evidence` sob `MissionEnvelope`.
- **Fatia 5.3 (Autocorreção e Barreira `R3`):** integração de `build_failure_delta` e `to_external_candidate` no fluxo de retry (etapa 7→8) fora da TCB, conexão do podador automático pós-`validate_prunable_candidates` e teste de integração obrigatório da barreira `R3`.
- **Fatia 5.4 (Demo Vertical Ponta a Ponta):** execução controlada das 8 etapas completas em fluxo real integrado.

### Ponte obrigatória antes da Onda 6 (`H1`)
1. **Captura empírica de telemetria multi-step:** durante a execução controlada da Fatia 5.4 em provedor ativo, capturar evento NDJSON `step_finish` multi-step real para comprovar empiricamente (a) se `tokens` e `cost` são deltas por passo ou acumulados entre passos e (b) se `tokens.input` inclui ou exclui `tokens.cache.read`. Essa evidência viabilizará eventual PR cirúrgica de telemetria multi-step **antes** de congelar o baseline da `H1`.
2. **Auditoria prévia de `benchmarks/h1/` e PR #70:** antes de iniciar qualquer experimento da Onda 6, auditar integralmente `benchmarks/h1/` e o conteúdo da PR aberta para alinhar o `runner.py` e o `PROTOCOL.md` às restrições de `AUD-004` (amostra principal `single-step` caso multi-step não esteja comprovado, `termination_state == "termination_confirmed"`, `exit_code == 0`, `tokens_source == "PROVIDER_REPORTED"`, cobertura por subcampo sem coerção de `None` para zero e estratificação por `provider`/`model`).
3. **Critério de sucesso da `H1` (Onda 6):** metas pareadas com não-regressão — redução `>= 20%` em tokens sem aumentar retrabalho **ou** redução `>= 30%` em retrabalho sem aumentar tokens. O critério real de sucesso é `task_succeeded` determinado pelo oráculo (`proposal_valid` é apenas um resultado intermediário e não substitui `task_succeeded`), e as métricas de tokens e retrabalho são comparadas somente em execuções elegíveis com telemetria válida.

---

## 7. Não-Objetivos, Vetos Permanentes e Fronteira de Escopo

- **Zero migration SQLite** na Onda 5 (`database/schema.sql` e `user_version` permanecem inalterados).
- **Zero alteração de `TRUSTED_TCB_PATHS` ou `TCB_VERSION`** na Onda 5.
- **Vetos permanentes reafirmados** (conforme `docs/research/otimizacao-contexto-pos-h1.md`, Seção 3): vedada fusão por Jaccard/similaridade lexical, remoção de stopwords/negações, fusão automática de registros por arquivo/tipo, scanner regex para TypeScript/TSX, truncamento arbitrário por bytes que quebre contratos `mandatory`, e uso de benchmark offline como prova de economia real de tokens.
- **Fora do caminho crítico da Onda 5:** `v2.1` (Cross-Mission Memory / SWE Context Bench) e a PR de migração de frontend para Tailwind 4 permanecem fora do caminho crítico.

---

## 8. Critérios Verificáveis de Aceite da Onda 5

A conclusão da Onda 5 somente será considerada válida quando todos os critérios objetivos abaixo forem demonstrados por evidência reproduzível:

1. **Testes E2E reais sem atalhos:** resolução de `external_evidence` atravessando subprocesso MCP iniciado pelo `MissionExecutorService` (via composition root externo injetado) + `GovernedAccessLayer`, sem `INSERT` manual em `packages` e sem resolver fake, validando `allowed_read_paths`, `forbidden_paths` e negação fail-closed no default legado.
2. **Autocorreção e Barreira `R3` integradas:** retry real em falha gerando `FailureDeltaRecord` via `build_failure_delta` + `to_external_candidate`, retenção prioritária na Passagem 6B sem poluir `package_items`, e teste de integração comprovando que o podador automático falha fechado antes de descartar qualquer item protegido por `validate_prunable_candidates`.
3. **Integridade da fronteira TCB e Oracle:** `AST` sobre todos os arquivos de `TRUSTED_TCB_PATHS` com zero imports de `cockpit.retrieval.*` ou `cockpit.mcp_entrypoint`, e `analyze_oracle_closure` com `fail_closed_errors == ()`.
4. **Gates remotos de CI e segurança:** `ruff check`, suíte backend completa em Linux (Python 3.12 e 3.13 com `--cov-fail-under=80`), build/testes de frontend e `CodeQL` com zero alertas novos nas PRs de cada fatia.
