# Contrato Técnico — Etapa 6.4B: Persistência Real das Tentativas

**Status:** Congelado para implementação na branch `feat/stage-6-4-observability`  
**Base de referência:** `main` @ `e2a5659` + Etapa 6.4A (`020_observability_correlation.sql`, `observability_correlation.py`)  
**Escopo relacionado:** `src/cockpit/services/agent_proposal.py`, `src/cockpit/api/l3_routes.py` (`/propose`), `src/cockpit/services/mission_executor.py` (`/execute`)

---

## 1. Objetivo e Escopo

Integrar `AgentProposalService.generate_and_evaluate_proposal` à camada de persistência `record_proposal_attempt` (Etapa 6.4A) para que toda tentativa de proposta que ultrapasse a pré-validação do envelope e da requisição seja registrada de forma auditável e append-only em `proposal_attempts`, expondo `(attempt_id, trace_id, attempt_number)` ao fluxo `/execute`.

### Fora de escopo (fronteiras explícitas)
- **Etapa 6.4A (congelada):** não alterar `database/migrations/020_observability_correlation.sql`, `database/schema.sql`, `observability_correlation.py` ou `mission_executions`.
- **Etapa 6.3 (protegida):** não alterar `egress_governance.py`, `egress_decisions`, `egress_authorizations` ou regras do Dispatch Gate.
- **Etapa 6.4C (futura):** não implementar parser NDJSON, extração/estimativa de tokens ou custos.
- **Etapa 6.4D / recuperação (futura):** não implementar leases, heartbeats, registros sintéticos ou recuperação de encerramento abrupto.

---

## 2. Fluxo Obrigatório e Fronteira de Persistência

1. **Pré-validações (sem registro em `proposal_attempts`):**
   - HTTP `/propose`: sessão, presença de `agent_adapter`, existência do envelope (`404`), `repo_root` confiável (`422`), política de egresso.
   - Serviço: existência do envelope, estado `VALIDATED` ou `AUTHORIZED`, integridade de `envelope_hash`, validação de `trace_id` (quando informado), `_build_compiled_context` e construção válida de `AgentProposalRequest`.
2. **Início efetivo da tentativa:**
   - Somente após as pré-validações acima, gerar `attempt_id = new_id("prp")` e resolver `effective_trace_id = clean_trace_id or new_id("trc")`.
   - Capturar `started_at = utc_now_iso()` e iniciar relógio monotônico (`time.monotonic_ns()`).
3. **Dispatch Gate (`EgressBlockedError`):**
   - Capturar `policy_dec` (`evaluate_egress_policy`) e `sealed` (`verify_sealed_egress`) assim que produzidos.
   - Em qualquer `EgressBlockedError`, persistir `ProposalAttemptRecord` via `record_proposal_attempt` (com `duration_ms` medido, `policy_egress_decision_id` e `sealed_egress_decision_id` quando existentes) **antes** de relançar `EgressBlockedError`.
4. **Chamada ao adaptador externo:**
   - Executar `self.adapter.generate_proposal(req)` **fora de qualquer transação SQLite**.
   - `TimeoutError` e `Exception` do adaptador continuam sendo capturados para classificação determinística (`ADAPTER_ERROR`).
5. **Revalidação concorrente e persistência pós-adaptador:**
   - Calcular `finished_at = utc_now_iso()` e `duration_ms` monotônico (`DurationSource.MEASURED`).
   - Se a revalidação do envelope detectar alteração concorrente (`ConcurrentModificationError`), persistir a tentativa em `proposal_attempts` **antes** de relançar `ConcurrentModificationError`.
   - Caso contrário, persistir `ProposalAttemptRecord` via `record_proposal_attempt` **antes** de retornar `ProposalEvaluationResult`, usando o `attempt_number` alocado atomicamente.
6. **Falha de persistência (fail-closed explícito):**
   - `record_proposal_attempt` deve rodar fora do `try/except` de execução do adaptador.
   - Qualquer falha de SQLite ou validação na persistência deve ser propagada explicitamente, **sem** classificá-la como `ADAPTER_ERROR`, **sem** retornar sucesso sem registro e **sem** repetir a chamada externa ao adaptador.

---

## 3. Validação de `trace_id`, Identidade do Adaptador e Contrato HTTP

- **`trace_id`:** opcional em `ProposeEnvelopeRequest` (`l3_routes.py`) e `AgentProposalService.generate_and_evaluate_proposal`. Quando informado, aplicar `.strip()` e exigir `1 <= len(trace_id) <= 128`, sem `\x00`, sem caracteres de controle (`\r`, `\n`, `\t` etc.) e sem espaços internos (`any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127)`). Se omitido (`None`), gerar `new_id("trc")`. `trace_id` é apenas chave de correlação, nunca mecanismo de autorização.
- **`adapter_name`:** utilizar `adapter_result.adapter_name` quando `adapter_result` estiver disponível; caso contrário, usar `getattr(self.adapter, "adapter_name", None)` (definido no protocolo `ExternalAgentAdapter`) com fallback técnico para `type(self.adapter).__name__` apenas se ausente ou vazio.
- **Saída (`ProposalEvaluationResult` e `/propose`):** incluir `trace_id: str` e `attempt_number: int`, preservando todos os campos existentes (`attempt_id`, `proposal_valid`, `resolution_kind`, `evidence_id`, etc.) sem alterar seus significados.
- **Handoff para `/execute`:** `attempt_id` retornado por `/propose` mapeia diretamente para `proposal_attempt_id` em `/execute`, acompanhado de `trace_id` quando aplicável.

---

## 4. Classificação dos Resultados (`AttemptOutcomeStatus` e `proposal_valid`)

| Situação observada | `outcome_status` | `proposal_valid` |
|---|---|---|
| Divergência de metadados/endpoint ou falha de materialização/integridade de workspace antes da conclusão dos gates | `BLOCKED_PRE_EGRESS` | `NULL` |
| Recusa de `evaluate_egress_policy` ou `verify_sealed_egress` | `EGRESS_DENIED` | `NULL` |
| `TimeoutError`/`Exception` no adaptador, `AGENT_FAILED`, `TIMED_OUT` | `ADAPTER_ERROR` | `NULL` |
| `INVALID_OUTPUT`, `output_truncated`, payload obrigatório ausente (sem violação de política) | `INVALID_OUTPUT` | `NULL` |
| Violação de política pós-adaptador (`SECRET_BLOCKED`, `PROJECT_MUTATION_DETECTED`, hashes divergentes, segredo detectado, paths fora do escopo, integridade do repo não verificada), `CANCELLED`, `TERMINATION_UNCONFIRMED`, `STOP_MISSION`, `REQUEST_HUMAN_DECISION` | `PROPOSAL_INVALID` | `False` (`0`) |
| `PROPOSAL_READY` sem violações de política ou erros técnicos | `PROPOSAL_VALID` | `True` (`1`) |

---

## 5. Fronteira com 6.4C e Lacuna de Encerramento Abrupto

- **Fronteira 6.4B / 6.4C:** na Etapa 6.4B, todas as tentativas são gravadas com `tokens_in = None`, `tokens_out = None`, `tokens_reasoning = None`, `tokens_cache_read = None`, `tokens_cache_write = None`, `tokens_source = MetricSource.UNAVAILABLE`, `cost_usd = None`, `cost_source = MetricSource.UNAVAILABLE` e `ndjson_step_count = 0`. O valor `ndjson_step_count = 0` indica ausência de etapas contabilizadas pelo parser (ainda não implementado na 6.4B), não comprovação de ausência de execução.
- **Encerramento abrupto:** caso o processo seja encerrado abruptamente (`SIGKILL`, queda de energia ou crash fatal) entre o início da chamada externa e a conclusão de `record_proposal_attempt`, nenhuma linha será gravada em `proposal_attempts` (eventuais registros prévios em `egress_decisions` permanecem imutáveis). Essa lacuna é assumida explicitamente na 6.4B sem criação de registros sintéticos, leases ou heartbeats.

---

## 6. Critérios Verificáveis de Aceitação

1. Todos os caminhos após pré-validação (`BLOCKED_PRE_EGRESS`, `EGRESS_DENIED`, `ADAPTER_ERROR`, `INVALID_OUTPUT`, `PROPOSAL_INVALID`, `PROPOSAL_VALID` e `ConcurrentModificationError`) gravam exatamente 1 registro em `proposal_attempts`.
2. `policy_egress_decision_id` e `sealed_egress_decision_id` são preservados quando produzidos pelos gates.
3. `trace_id` é validado quando informado, gerado com prefixo `trc_` quando omitido, e incrementa `attempt_number` sequencialmente para o mesmo `(envelope_id, trace_id)`.
4. `duration_ms >= 0` com `duration_source = MEASURED`; `tokens_*` e `cost_usd` são `NULL` com `*_source = UNAVAILABLE` e `ndjson_step_count = 0`.
5. Falha de persistência propaga erro explícito sem reexecutar o adaptador nem mascarar como `ADAPTER_ERROR`.
6. `/propose` retorna `attempt_id`, `trace_id` e `attempt_number`, compatíveis com o handoff `/execute`.
