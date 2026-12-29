# ADR-022: Decisões Arquiteturais da Onda 5.4 — Demo Vertical Ponta a Ponta

- **Status:** Aprovada (Onda 5.4.0 — decisão arquitetural pré-implementação)
- **Base verificada:** `main` (`96a8db7778f514d3ee0a6dcffcae18570d6069d6`), `TCB_VERSION = "2026-12-24.v2"`
- **Relacionadas:** `ADR-019`, `ADR-020`, `ADR-021`

---

## 1. Contexto e Separação Epistêmica

A Onda 5.3 encerrou na `main` a autocorreção governada (`5.3a`, `5.3b-1`, `5.3b-2`). Esta ADR trava as cinco decisões arquiteturais necessárias antes da construção e execução da demo vertical da Onda 5.4.

Para evitar confusão entre intenção arquitetural e garantias já implementadas, cada decisão abaixo distingue explicitamente:
- **(a) Fato comprovado no código**;
- **(b) Decisão arquitetural**;
- **(c) Requisito ainda a comprovar / não implementado na Onda 5.4**.

---

## 2. As Cinco Decisões Arquiteturais

### Decisão 1 — Ponte Proposta → Execução e Vínculo Prévio de `python_args` (Opção A)

- **Fato comprovado no código:** `AgentProposalResult` (`src/cockpit/services/agent_gateway.py`) é `proposal_only` (`mission_completed=False`, `patch_integrated=False`) e devolve `proposed_plan`, `proposed_patch_summary`, `proposed_files`, `request_hash` e `output_hash` (sem diff executável). `MissionExecutorService.execute_envelope` (`src/cockpit/services/mission_executor.py`) recebe `python_args`, valida e persiste `proposal_attempt_id` (`proposal_valid == 1`), `trace_id`, `envelope_id` e `auth_audit` em `MissionExecutionRecord` (`src/cockpit/domain/models.py`), que não possui colunas próprias para `python_args` ou `authorization_ref`.
- **Decisão arquitetural:** adotar **preparação humana/operador declarada dos `python_args`** na Onda 5.4, sem criar migration nem aplicador automático de patches na TCB. Nenhuma proposta válida, isoladamente, concede autoridade de execução (`Verified Outcome != Agent Claim`). O recibo da demo registra `envelope_id`, `envelope_hash`, `proposal_attempt_id`, `output_hash`, identidade do operador, `python_args`, SHA-256 dos `python_args` e `MissionExecutionRecord.id` como **evidência posterior de auditoria** (nunca confundida com autorização prévia).
- **Requisito bloqueante a comprovar na Onda 5.4:** antes de executar a demo, verificar no código se os mecanismos atuais vinculam e validam previamente os `python_args` efetivamente executados contra o conteúdo autorizado (sem assumir previamente que `envelope.allowed_commands` já executa validação completa dos argumentos). Caso o mecanismo atual não garanta esse vínculo prévio, a demo deve falhar/bloquear explicitamente até existir solução governada, sem contornar a governança.

### Decisão 2 — Topologia e Dois Limites de Confiança

- **Fato comprovado no código:** `MissionExecutorService._resolve_and_validate_egress_policy` recusa `CLOUD_ALLOWLISTED` no Fluxo 2 sem broker de runtime; `OpenCodeAdapter` roda o OpenCode no host com ambiente mínimo sanitizado e permissões locais negadas (`"*": "deny"`).
- **Decisão arquitetural:** manter dois limites de confiança explícitos, sem broker de runtime na Onda 5:
  - **Fronteira A (Fluxo 1 — Proposta):** `OpenCodeAdapter` via `AgentProposalService` roda **fora do Windows AppContainer**, com egresso em nuvem explicitamente autorizado e selado.
  - **Fronteira B (Fluxo 2 — Execução e Verificação):** `MissionExecutorService` roda `python_args` e `check_commands` **dentro do Windows AppContainer**, em modo `local_only`, sem rede.
  - A documentação e a demo jamais afirmam que o agente gerador (OpenCode/LLM) roda isolado no AppContainer.
- **Requisito a comprovar na Onda 5.4:** recibo reproduzível local no Windows comprovando token, capabilities observadas, escrita fora de escopo negada e rede negada no AppContainer (não baseado em autorrelato dos componentes).

### Decisão 3 — Ciclo de Vida de Egresso por Fase no Mesmo Envelope

- **Fato comprovado no código:** `MissionExecutorService._resolve_and_validate_egress_policy` (`src/cockpit/services/mission_executor.py`) consulta `egress_authorizations` vigentes (`check_egress_authorization_validity(...) is None` em `src/cockpit/services/egress_governance.py`). Após consumo do selo no Fluxo 1 (`egress_decisions` com `allowed = 1` e `reason_code = 'seal_verified_consumed'`), a autorização retorna `egress_authorization_already_consumed` e deixa de contar como vigente no Fluxo 2.
- **Decisão arquitetural:** utilizar esse ciclo de vida existente no mesmo envelope (`execution_policy_id="local_only"`), sem reutilização entre fases e sem confundir autorização consumida com autorização renovada: uma nova chamada de proposta (ex.: follow-up v2) exige emissão de nova autorização independente.
- **Requisito a comprovar na Onda 5.4:** testes reais (positivos e negativos) cobrindo os três estados:
  1. autorização cloud não consumida bloqueando o Fluxo 2;
  2. autorização cloud consumida no Fluxo 1 liberando o Fluxo 2 `local_only` no mesmo envelope;
  3. tentativa de reutilização de autorização consumida bloqueada fail-closed.

### Decisão 4 — Fronteira OpenCode / MCP e Preservação da TCB (Opção 4B — Zero TCB)

- **Fato comprovado no código:** `OpenCodeAdapter` (`src/cockpit/services/opencode_adapter.py`, pertencente à TCB) chama `sanitize_non_mcp_env(env)`, grava configuração restritiva com todas as permissões em `"deny"` sem bloco `"mcp"` e não passa parâmetros MCP ao `opencode run`. O `MissionExecutorService` inicializa o servidor MCP real separadamente em ambiente dedicado com `COCKPIT_MCP_REQUIRE_EXECUTION_BOUND="1"` (via DI fora da TCB).
- **Decisão arquitetural (Opção 4B — Zero TCB):** manter `opencode_adapter.py` 100% intocado, sem suporte MCP adicional no OpenCode na Onda 5.4, preservando `TRUSTED_TCB_PATHS`, `TCB_VERSION = "2026-12-24.v2"` e a separação estrita entre geração de proposta (Fluxo 1, contexto compilado v2 entregue via `--file`) e acesso MCP real `execution-bound` no Fluxo 2 (`MissionExecutorService`, sem doubles de MCP). Eventual integração de MCP `proposal-scoped` diretamente no OpenCode fica fora da Onda 5.4 e exigirá decisão e PR cirúrgica TCB dedicada no futuro.
- **Adendo (Onda 5.4-TCB):** `opencode_adapter.py`, `TRUSTED_TCB_PATHS` e `TCB_VERSION` (`"2026-12-24.v2"`) permanecem integralmente intocados; apenas `src/cockpit/services/mission_executor.py` recebeu uma alteração TCB cirúrgica isolada (`retry_budget in {0, 1}` com `type(...) is int`), com justificativa e auditoria próprias, para encerrar o deadlock legado da `ADR-020` e viabilizar a Decisão 5.
- **Adendo (Onda 5.4-TCB-2):** extensão cirúrgica em `src/cockpit/services/mission_executor.py` para executar a inspeção pós-execução de escopo e oráculo também quando `exit_code != 0` com término confirmado (sem disparar `check_commands`), preservando `patch_discarded=True`, `INTERRUPTED`, falha fechada em inspeção incompleta ou cleanup inseguro (`primary_cleanup_status="failed"` bloqueando retry automático em `failure_delta.py`) e mantendo `opencode_adapter.py` em Zero TCB.
- **Adendo (Onda 5.4-TCB-3 — PR #105):** ajuste cirúrgico em `src/cockpit/services/agent_gateway.py` para cálculo canônico e determinístico de `request_hash` sobre `AgentProposalRequest`.
- **Adendo (Onda 5.4-TCB-4 — PR #106):** endurecimento cirúrgico em `src/cockpit/services/mission_executor.py`, `src/cockpit/repositories/_execution_mixin.py` e `src/cockpit/access/governed_access.py` para validação de integridade do pacote vinculado e claim atômico anti-TOCTOU no Fluxo 2.
- **Adendo (Onda 5.4-TCB-5 — PR #107):** declaração explícita do contrato de tipos JSON no prompt de `src/cockpit/services/opencode_adapter.py`, preservando `_validate_proposal_dict` estrito e mantendo o OpenCode com zero integração MCP.
- **Adendo (Onda 5.4-TCB-6 — PR #108):** sem alterar `opencode_adapter.py`, `TRUSTED_TCB_PATHS`, `TCB_VERSION` (`"2026-12-24.v2"`), o schema SQLite ou `data/cockpit.db` neste PR, foi extraída a validação compartilhada `validate_bound_package_integrity` em `src/cockpit/services/mission_envelope.py` (reutilizada por `mission_executor.py` e `agent_proposal.py`), exigindo isolamento por projeto, status `APPROVED`, integridade do snapshot, consistência de `content_hash`/`envelope.context_hash` e re-renderização canônica (`render_package_markdown(snapshot)`) em `AgentProposalService._build_compiled_context`, com falha fechada (`EnvelopeIntegrityError`) antes de qualquer egresso ou chamada ao adaptador.
- **Adendo (Onda 5.4-TCB-7):** em `src/cockpit/services/opencode_adapter.py`, formalização da precedência oficial de credenciais sob `cloud_allowlisted` (`scoped_env`/`host_env` > `opencode.db` ativo > `auth.json` legado) com validação estrutural fail-fast (`_validate_provider_credential_format`) antes de instanciar `LocalCredentialEgressProxy`, sem fallback silencioso em credencial malformada e sem alterar `egress_proxy.py`, `TRUSTED_TCB_PATHS`, `TCB_VERSION`, o schema SQLite ou `data/cockpit.db`.
- **Adendo (Onda 5.4-TCB-8):** endurecimento cirúrgico fail-closed em `src/cockpit/services/opencode_adapter.py` (**TCB em `TRUSTED_TCB_PATHS`**) — falha fechada diante de `opencode.db` corrompido ou linha `active = 1` inválida (BLOB, vazio, JSON truncado/escalar/lista ou objeto sem `key`), `auth.json` com `UnicodeDecodeError` e variável presente e vazia/inválida em `scoped_env`/`host_env`, além de preenchimento com cache de `OpenCodeRawProcessResult.cli_version` e `--title cockpit-proposal` em `opencode run` — combinado ao endurecimento de `budget.estimated_tokens` (`type(...) is int and >= 0`) em `src/cockpit/export/renderer.py` (**superfície crítica de integridade fora de `TRUSTED_TCB_PATHS`**), preservando integralmente `egress_proxy.py`, `TRUSTED_TCB_PATHS`, `TCB_VERSION` (`"2026-12-24.v2"`), `database/schema.sql`, `benchmarks/h1/*` e `data/cockpit.db`.
- **Requisito a comprovar na Onda 5.4:** provar a integração real ponta a ponta dos dois fluxos (OpenCode real no Fluxo 1 + `MissionExecutorService` com servidor e cliente MCP reais no Fluxo 2, sem doubles de MCP), demonstrando continuidade de identidade entre os fluxos em vez de componentes isolados.

### Decisão 5 — Alcance da Recuperação Governada (Retry) e Comportamento em Falhas

- **Fato comprovado no código:** `retry_context_sha256` e a orquestração de retry (`self_correction.py` + `agent_proposal.py` + `mission_envelope.py`) atuam exclusivamente na geração/despacho de proposta (`execution_authorized=False`, `task_succeeded=False`, `retry_budget=0` no follow-up); `mission_executor.py` não referencia `retry_context_sha256`. A trava pré-commit de uso único em `AgentProposalService` é intra-processo (`--workers 1` é requisito operacional externo).
- **Decisão arquitetural:** a recuperação governada na Onda 5.4 é **recuperação governada da proposta**, encerrando-se na nova proposta do follow-up autorizado; a execução subsequente segue o Fluxo 2 padrão. Jamais aceitar `FailureDelta` produzido pelo agente.
- **Comportamento obrigatório diante de falhas e efeitos colaterais:**
  - Negação/falha de egresso (`EgressBlockedError`, incluindo padrão `LOCAL_ONLY`): zero chamadas ao adaptador, tentativa `EGRESS_DENIED` persistida, follow-up de uso único consumido.
  - Falha do OpenCode (`TimeoutError`/erro de subprocesso/limpeza): `proposal_valid=False`, tentativa `ADAPTER_ERROR` persistida, zero efeito no repositório autorizado e sem avanço ao Fluxo 2.
  - Falha no arranque do servidor MCP (`mcp_process.poll() != None`): aborta execução fail-closed antes do harness.
  - Interrupção ou término não confirmado (`INTERRUPTED` / `termination_unconfirmed`): nunca classificado como `task_succeeded`.
- **Requisito a comprovar na Onda 5.4:** demonstrar recuperação governada da proposta v2 e ao menos um cenário real de interrupção compatível com os contratos atuais, verificando ausência de efeitos colaterais indevidos nos testes negativos.

---

## 3. Separação: Construção vs. Demonstração (Onda 5.4)

- **Construção (100% fora da TCB, zero schema/migration):** verificação do vínculo prévio de `python_args` ao conteúdo autorizado (e parada/escalada se exigir mudança fora do escopo), harness reproduzível da demo vertical, testes dos 3 estados de egresso por fase, testes negativos com negação verificável (comprovando ausência de efeitos colaterais no disco/DB/chamadas) e cenário de interrupção compatível com contratos existentes.
- **Demonstração (sem doubles de MCP):** execução vertical real ponta a ponta (Pacote v2 → Envelope v1 autorizado → Proposta OpenCode real com egresso cloud autorizado/consumido → ponte humana declarada para `python_args` vinculados ao conteúdo autorizado → Execução `MissionExecutorService` no Windows AppContainer `local_only` com servidor MCP real → oráculo independente → recibo reproduzível Windows → recuperação governada da proposta v2).

---

## 4. Critérios de Aceitação da Onda 5.4 e Ponte Obrigatória para H1

Critérios objetivos necessários para comprovar a Onda 5.4 (distinguindo o que já existe na `main` do que precisa ser demonstrado pela demo):

1. Continuidade verificável (`mission_id`, `envelope_id`, `proposal_attempt_id`, `trace_id`, `egress_decisions`, `MissionExecutionRecord`) entre Fluxo 1 e Fluxo 2 reais, sem doubles de MCP.
2. Vínculo prévio comprovado dos `python_args` executados ao conteúdo autorizado (critério bloqueante da demo).
3. Isolamento Windows AppContainer comprovado por recibo local reproduzível (SHA, versão, comandos, token, capabilities, acesso e rede negados), jamais baseado em autorrelato.
4. Oráculo 100% independente cobrindo positivos e negativos com negação verificável (sem autorização, egresso negado/não consumido/reutilizado, contexto/envelope adulterado, comando não autorizado, escrita fora de escopo, interrupção/`termination_unconfirmed`, reuso de envelope de retry).
5. **Ponte obrigatória antes da Onda 6 (H1):** captura empírica de `step_finish` multi-step real (verificando deltas vs acumulados, `tokens.input` vs `cache.read` e possível sobreposição `reasoning`/`output`), separando tokens reportados, tokens contabilizados pela fórmula H1 e custo, mais auditoria de `benchmarks/h1/` e PR #70 (`h1-v1.4` vs `h1-v1.3`).
6. Zero alteração em `TRUSTED_TCB_PATHS`, `TCB_VERSION`, `opencode_adapter.py`, schema SQLite ou `data/cockpit.db`.

---

## 5. Registro Editorial de Encerramento da Onda 5.4 e Hardening Pós-5.4

- **Encerramento formal da Onda 5.4:** os Critérios de Aceitação 1 a 4 da Seção 4 foram comprovados na `main` com as demonstrações verticais reais em Windows (`5.4B-3` e `5.4B-4` LIVE aprovadas). O Critério 5 permanece aberto como **Ponte H1 obrigatória** antes da Onda 6.
- **Preservação de fronteira TCB e dados:** `TRUSTED_TCB_PATHS`, `TCB_VERSION` (`"2026-12-24.v2"`), `database/schema.sql`, `data/cockpit.db` e `src/cockpit/services/egress_proxy.py` permanecem integralmente preservados.
- **Histórico consolidado de exceções cirúrgicas TCB:** `Onda 5.4-TCB` (`#102`), `Onda 5.4-TCB-2` (`#103`), `Onda 5.4-TCB-3` (`#105`), `Onda 5.4-TCB-4` (`#106`), `Onda 5.4-TCB-5` (`#107`), `Onda 5.4-TCB-6` (`#108`), `Onda 5.4-TCB-7` (`#109`) e `Onda 5.4-TCB-8`.
- **Precedência oficial de credenciais (`cloud_allowlisted`):** `scoped_env` / `host_env` > `opencode.db` ativo (`active = 1`, `ORDER BY time_updated DESC`) > `auth.json` legado, com falha fechada antes de `LocalCredentialEgressProxy` e sem fallback silencioso diante de credencial malformada.
