# Contrato Técnico Consolidado — Etapa 6.4D (Observabilidade, Sinais e Snapshots)

> **Status:** `IMPLEMENTADO E VALIDADO LOCALMENTE (485 passed, 2 skipped, 0 failed; cobertura 6.4D 94%; Ruff e git diff --check limpos) — AGUARDANDO PUSH, CHECKS DO GITHUB E MERGE`
> **Base exata verificada:** `feat/stage-6-4-observability` @ `dc244ee724799e053845534af7a6a65d75b879de` (PR #33 aberto sobre `main` @ `e2a5659`)
> **Schema:** `PRAGMA user_version = 20` (zero migration; `database/schema.sql`, Etapa 6.3 e contratos 6.4A–C inalterados)
> **Fronteira semântica explícita:** métricas operacionais verificáveis (`proposal_first_pass_rate`, taxas técnicas, latência, egresso, telemetria NDJSON) **não** equivalem a competência de agente ou qualidade final de engenharia.

---

## 1. Responsabilidades e limites de cada camada

| Camada / Módulo | Responsabilidade na 6.4D | Limites explícitos |
|---|---|---|
| `CockpitRepository` (`src/cockpit/repositories/store.py:82-86`) | Leituras SQLite read-only de `proposal_attempts`, `egress_decisions`, `run_skill_usages` e `mission_executions`. | Zero alteração de schema (`user_version = 20`), zero escrita em `data/cockpit.db`. |
| `src/cockpit/services/observability_summary.py` *(novo)* | Calculador puro (`compute_observability_summary`) que agrega listas em `ObservabilitySummary`. | Sem I/O, sem acesso a banco/rede, sem retry e sem inferência de competência. |
| `OperationalSignalService` (`src/cockpit/services/operational_signals.py:62-530`) | Consome `ObservabilitySummary` em `analyze_project` para emitir sinais factuais e heurísticas operacionais provisórias. | Não duplicar regras 1–5 (`171-396`) e não penalizar `"rejected"` humano. |
| `EvolutionSnapshotService` (`src/cockpit/services/evolution_snapshots.py:189-373`) | Captura contadores `int` + estado canônico seguro das 3 novas tabelas e compara snapshots sem deltas falsos. | Sem serviço paralelo de snapshots; `verify_snapshot` intacto para `016`. |
| `evolution_routes.py` (`src/cockpit/api/evolution_routes.py:65-144`) | Expõe `GET /api/projects/{project_id}/observability` e preserva as 5 rotas existentes via `.model_dump()`. | Sem rotas duplicadas de snapshots/sinais. |

---

## 2. Assinaturas e modelos propostos

### 2.1 Repositório (`src/cockpit/repositories/store.py`)
- `list_proposal_attempts(self, project_id: str, *, envelope_id: str | None = None) -> list[ProposalAttemptRecord]`
- `list_egress_decisions(self, project_id: str, *, envelope_id: str | None = None) -> list[EgressDecision]`
- `list_run_skill_usages(self, project_id: str, *, envelope_id: str | None = None) -> list[RunSkillUsageRecord]`
- Reutilização direta de `list_mission_executions(project_id)` (`store.py:3030-3055`), cujo `_row_to_mission_execution` (`2688-2722`) já retorna `proposal_attempt_id` e `trace_id`.

### 2.2 Calculador puro (`src/cockpit/services/observability_summary.py`)
- Função pura:
  ```python
  def compute_observability_summary(
      *,
      project_id: str,
      attempts: Sequence[ProposalAttemptRecord],
      egress_decisions: Sequence[EgressDecision],
      executions: Sequence[MissionExecutionRecord],
      integrations: Sequence[WorkspaceIntegrationRecord],
      skill_usages: Sequence[RunSkillUsageRecord],
  ) -> ObservabilitySummary: ...
  ```
- Modelos Pydantic (`ConfigDict(extra="forbid", frozen=True)`):
  - `SkillUsageSummaryItem`: `skill_id: str`, `skill_name: str`, `skill_commit_sha: str`, `skill_content_hash: str`, `usage_source: SkillUsageSource`, `count: int`.
  - `ObservabilitySummary`:
    - Identificação: `project_id: str`.
    - Propostas: `attempts_total: int`, `attempts_attempt_1_total: int`, `attempts_attempt_1_eligible: int`, `attempts_attempt_1_valid: int`, `attempts_attempt_1_policy_blocked: int`, `proposal_first_pass_rate: float | None`.
    - Execuções (por linhagem + consolidado): `exec_completed_total: int`, `exec_interrupted_total: int`, `exec_dispatched_total: int`, `execution_success_rate: float | None`, `exec_correlated_count: int`, `exec_uncorrelated_direct_count: int`, `exec_legacy_pre_020_count: int`, `execution_success_rate_correlated: float | None`, `execution_success_rate_uncorrelated_direct: float | None`, `execution_success_rate_legacy_pre_020: float | None`.
    - Integrações: `int_applied_total: int`, `int_rejected_total: int`, `int_apply_failed_total: int`, `int_drift_blocked_total: int`, `int_outcome_unknown_total: int`, `int_applying_total: int`, `int_held_total: int`, `integration_success_rate: float | None`, `integration_human_rejection_rate: float | None`.
    - Latência: `latency_measured_count: int`, `latency_unavailable_count: int`, `latency_p50_ms: int | None`, `latency_p95_ms: int | None`, `latency_avg_ms: float | None`.
    - Egresso 6.3: `egress_allowed_count: int`, `egress_denied_count: int`, `blocked_pre_egress_count: int`, `egress_orphan_post_egress_count: int`.
    - Telemetria NDJSON (4 categorias): `ndjson_no_external_call_count: int`, `ndjson_adapter_error_count: int`, `ndjson_invalid_or_multistep_count: int`, `ndjson_clean_exec_reported_count: int`, `ndjson_clean_exec_unavailable_count: int`.
    - Tokens e custo (`PROVIDER_REPORTED` apenas): `tokens_in_total: int | None`, `tokens_out_total: int | None`, `tokens_reasoning_total: int | None`, `tokens_cache_read_total: int | None`, `tokens_cache_write_total: int | None`, `tokens_reported_count: int`, `tokens_unavailable_count: int`, `cost_usd_total: float | None`, `cost_reported_count: int`, `cost_unavailable_count: int`.
    - Skills: `skill_usage_count: int`, `skill_usages: list[SkillUsageSummaryItem]`.

### 2.3 Evolução (`src/cockpit/domain/models.py:950-964`)
- Em `EvolutionComparison`, adicionar campo aditivo: `uncomparable_metric_keys: list[str] = Field(default_factory=list)`.

---

## 3. Regras matemáticas, populações e os 4 esclarecimentos de integridade

1. **`proposal_first_pass_rate`:**
   - **Unidade:** ciclo único `(envelope_id, trace_id)` com `attempt_number == 1` **elegível** (`outcome_status NOT IN ('BLOCKED_PRE_EGRESS', 'EGRESS_DENIED')`).
   - **Fórmula:** `attempts_attempt_1_valid / attempts_attempt_1_eligible`, onde numerador exige `outcome_status == AttemptOutcomeStatus.PROPOSAL_VALID`; retorna `None` se denominador `== 0`.
   - **População bloqueada:** tentativas `attempt_number == 1` com `BLOCKED_PRE_EGRESS` ou `EGRESS_DENIED` ficam fora do denominador e são contabilizadas em `attempts_attempt_1_policy_blocked`.
   - **Integridade fail-closed:** o schema impõe `UNIQUE (envelope_id, trace_id, attempt_number)` (`database/schema.sql:790`). Se o calculador puro receber duplicata inconsistente de `(envelope_id, trace_id)` em `attempt_number == 1`, deve lançar `ValueError` sem inflar numerador ou denominador.

2. **`execution_success_rate` (populações separadas por linhagem):**
   - **Unidade:** `mission_executions` terminais (`final_status IN ('completed', 'interrupted')`), excluindo o estado transitório `"dispatched"` (`src/cockpit/services/mission_executor.py:270,427,478,507,536,572`).
   - **Fórmula:** `completed / (completed + interrupted)`; `None` se denominador `== 0`.
   - **Separação obrigatória:** calcular separadamente por linhagem via `classify_execution_correlation` (`src/cockpit/services/observability_correlation.py:51-57`) — `CORRELATED`, `UNCORRELATED_DIRECT`, `LEGACY_PRE_020` — além do consolidado, sem misturar populações legadas com correlacionadas.

3. **`integration_success_rate` (técnico) e `integration_human_rejection_rate`:**
   - **`integration_success_rate`:** unidade = `workspace_integrations` terminais técnicas (`"applied"`, `"apply_failed"`, `"drift_blocked"`, `"outcome_unknown"`), excluindo `"applying"`, `"held"` e `"rejected"` humano (`src/cockpit/services/workspace_integration.py:254,256,326,425,450,474,533`). Numerador = `"applied"`; `None` se denominador `== 0`.
   - **`integration_human_rejection_rate`:** unidade = `workspace_integrations` terminais resolvidas (`"applied"`, `"rejected"`, `"apply_failed"`, `"drift_blocked"`, `"outcome_unknown"`), excluindo `"applying"` e `"held"`. Numerador = `"rejected"`; `None` se denominador `== 0`.

4. **Latência reproduzível:**
   - **Fonte:** `duration_ms INTEGER NULL` (milissegundos) e `duration_source` (`MEASURED` / `UNAVAILABLE`) conforme `database/schema.sql:775-776,797-800` e `observability_correlation.py:89-90,139-143`.
   - **Validação defensiva fail-closed:** para `duration_source == DurationSource.MEASURED`, exigir `isinstance(d, int) and not isinstance(d, bool) and d >= 0`; valores `None`, negativos, booleanos ou não inteiros lançam `ValueError`.
   - **Fórmula determinística:** sobre `sorted_vals` de tamanho `n >= 1` (`None` se `n == 0`), usar nearest-rank `sorted_vals[math.ceil(p * n) - 1]` com `p = 0.50` (`latency_p50_ms`) e `p = 0.95` (`latency_p95_ms`), e `sum(sorted_vals) / n` para `latency_avg_ms`.

5. **Egresso 6.3 e órfãos pós-egresso:**
   - `egress_allowed_count` (`allowed == 1`), `egress_denied_count` (`allowed == 0`), `blocked_pre_egress_count` (`outcome_status == BLOCKED_PRE_EGRESS`).
   - **`egress_orphan_post_egress_count`:** contagem de **`execution_ref` distintos** não nulos/não vazios com `allowed == 1` cujo par `(envelope_id, execution_ref)` não existe em `{(a.envelope_id, a.attempt_id) for a in attempts if a.project_id == project_id}`.
   - Garante: (a) isolamento por `project_id` e `envelope_id`, impedindo correlação cruzada; (b) `execution_ref` nulo/vazio nunca conta como órfão; (c) 2 decisões `allowed == 1` do mesmo `execution_ref` (fluxo de 2 gates da 6.3: `evaluate_egress_policy` + `verify_sealed_egress`) contam como **1 único órfão**.

6. **Telemetria NDJSON (4 categorias distintas) e somas:**
   - **(a) Sem chamada externa:** `outcome_status IN ('BLOCKED_PRE_EGRESS', 'EGRESS_DENIED')` ou `adapter_name is None` (excluídos do denominador de disponibilidade NDJSON).
   - **(b) Erro de execução:** `outcome_status == 'ADAPTER_ERROR'`.
   - **(c) Recusa/incompatibilidade fail-closed:** `outcome_status == 'INVALID_OUTPUT'` ou `ndjson_step_count > 1`.
   - **(d) Execução limpa (`PROPOSAL_VALID` ou `PROPOSAL_INVALID` com `ndjson_step_count <= 1`):** separada em `tokens_source == MetricSource.PROVIDER_REPORTED` (`ndjson_clean_exec_reported_count`) vs. `tokens_source == MetricSource.UNAVAILABLE` (`ndjson_clean_exec_unavailable_count`).
   - **Tokens:** `tokens_in_total`, `tokens_out_total`, `tokens_reasoning_total`, `tokens_cache_read_total`, `tokens_cache_write_total` são `int | None` somando apenas registros `tokens_source == MetricSource.PROVIDER_REPORTED` onde o subcampo não é `None` (retornando `None` se nenhum registro informar o subcampo; nunca `0` nem `tokens_total` sintético).
   - **Custo:** `cost_usd_total` é `float | None` somando apenas `cost_source == MetricSource.PROVIDER_REPORTED` e `cost_usd is not None` (preservando `0.0` válido vs. `None` ausente).

7. **Skills:**
   - `skill_usage_count` e `skill_usages` agregados estritamente de `run_skill_usages` por `(skill_id, skill_name, skill_commit_sha, skill_content_hash, usage_source)`, sem inferência ou fabricação.

---

## 4. Classificações dos sinais (`src/cockpit/services/operational_signals.py`)

- **Sinais existentes preservados (`171-396`):** `integration_blocked_or_uncertain`, `execution_failures_or_scope_violations`, `pending_human_decisions`, `stale_engineering_memories`, `unreviewed_candidate_memories`, `snapshot_regressions_detected`, `no_work_needed`.
- **Governança normal vs. anomalia:** `egress_denied_count` e `blocked_pre_egress_count` são **indicadores operacionais** da 6.3 operando normalmente e **não** geram `MONITORED_RISK`.
- **Novos sinais em `analyze_project`:**
  1. `egress_orphan_post_egress_detected` (`SignalCategory.REQUIRED_WORK`, `SignalSeverity.HIGH`, `SignalConfidence.FACTUAL`): dispara quando `egress_orphan_post_egress_count > 0` (anomalia real).
  2. `low_proposal_first_pass_rate` (`SignalCategory.MONITORED_RISK`, `SignalSeverity.MEDIUM`, `SignalConfidence.HEURISTIC` — `src/cockpit/domain/enums.py:255-257`): dispara quando `attempts_attempt_1_eligible >= 3` e `proposal_first_pass_rate < 0.5`. Explicitado como **heurística operacional provisória** para evitar ruído com 1–2 amostras, nunca medida de competência do agente.
  3. `ndjson_telemetry_unavailable_high` (`SignalCategory.MONITORED_RISK`, `SignalSeverity.LOW`, `SignalConfidence.FACTUAL`): sobre amostra limpa `(ndjson_clean_exec_reported_count + ndjson_clean_exec_unavailable_count) >= 3` (excluindo sem-chamada, erro, `INVALID_OUTPUT` e `ndjson_step_count > 1`), dispara quando `ndjson_clean_exec_unavailable_count / amostra_limpa > 0.5`. Explicitado como **limitação de observabilidade**, nunca falha ou incompetência do agente.
- **Anti-duplicação:** `apply_failed`, `drift_blocked` e `outcome_unknown` continuam tratados exclusivamente por `integration_blocked_or_uncertain` (`171-202`), `"rejected"` humano não é penalizado e `no_work_needed` (`376-396`) permanece intacto em projeto vazio (com novas chaves aditivas em `coverage`, `84-92`).

---

## 5. Consultas SQL, relacionamentos e filtros

- `proposal_attempts` (`database/schema.sql:737-810`): possui `project_id` (`740`) e `envelope_id` (`743`). Filtro direto `WHERE project_id = ? [AND envelope_id = ?] ORDER BY started_at DESC, attempt_number DESC, attempt_id ASC`.
- `egress_decisions` (`database/schema.sql:693-717`): **não** possui `project_id` nem coluna `decision`; utiliza `allowed INTEGER IN (0, 1)` (`707`, `egress_governance.py:299`) e `reason_code TEXT` (`708`). Filtro por projeto via `INNER JOIN mission_envelopes me ON me.id = ed.envelope_id WHERE me.project_id = ? [AND ed.envelope_id = ?] ORDER BY ed.seq DESC`.
- `run_skill_usages` (`database/schema.sql:849-877`): sem `project_id` direto; filtro via `INNER JOIN mission_envelopes me ON me.id = rsu.envelope_id WHERE me.project_id = ? [AND rsu.envelope_id = ?] ORDER BY rsu.recorded_at DESC, rsu.id ASC`.
- `mission_executions`: `list_mission_executions(project_id)` (`store.py:3030-3055`) já projeta `proposal_attempt_id` e `trace_id` (`2716-2721`).

---

## 6. Snapshots, transação, privacidade e compatibilidade

- **Transação única (`store.py:3348-3408`):** `capture_evolution_snapshot_atomic` executa em `with self.db.immediate_transaction() as conn:` (`BEGIN IMMEDIATE`); as leituras de `proposal_attempts`, `egress_decisions` e `run_skill_usages` devem ocorrer dentro dessa mesma transação das 6 entidades atuais.
- **Allowlist estrita no `state_json` (`_build_canonical_state`, `evolution_snapshots.py:108-186`):** proibido incluir `sanitized_error`, `endpoint`, `authenticated_principal`, payloads ou erros brutos:
  - `proposal_attempts`: `attempt_id`, `trace_id`, `envelope_id`, `attempt_number`, `outcome_status`, `duration_source`, `tokens_source`, `cost_source`, `ndjson_step_count`.
  - `egress_decisions`: `decision_id`, `envelope_id`, `mode`, `allowed`, `reason_code`, `execution_ref`.
  - `run_skill_usages`: `id`, `trace_id`, `envelope_id`, `attempt_id`, `execution_id`, `skill_id`, `skill_commit_sha`, `skill_content_hash`, `usage_source`.
- **Métricas (`_compute_metrics`, `47-105`):** manter `EvolutionSnapshot.metrics` (`models.py:928`) e `EvolutionComparison.summary_deltas` (`960`) estritamente `dict[str, int]` (zero `float`/`None`), adicionando apenas contadores inteiros aditivos (`attempts_total`, `attempts_attempt_1_eligible`, `attempts_attempt_1_valid`, `egress_allowed_total`, `egress_denied_total`, `egress_orphan_post_egress_total`, `exec_correlated_total`, `exec_uncorrelated_direct_total`, `exec_legacy_pre_020_total`, `skill_usages_total`).
- **Anti-delta-falso em `compare_snapshots` (`264-373`):**
  - Validar `isinstance(v, int) and not isinstance(v, bool)` em todas as entradas de `metrics` de ambos os snapshots (lançando `SnapshotIntegrityError` em `None`/bool/malformado para impedir `TypeError`).
  - Calcular `summary_deltas` apenas sobre a interseção `sorted(set(from_snap.metrics) & set(to_snap.metrics))` e preencher `uncomparable_metric_keys` com `sorted(set(from_snap.metrics) ^ set(to_snap.metrics))`.
  - Iterar dimensões de `state_json` apenas quando `dim in from_snap.state and dim in to_snap.state` (não tratar dimensão ausente em snapshot legado como `[]`).
- **Compatibilidade retroativa:** `verify_snapshot` (`254-262`) e `EvolutionSnapshot.canonical_payload` (`models.py:931-939`) permanecem intactos para snapshots legados da `016`.

---

## 7. Contratos HTTP (`src/cockpit/api/evolution_routes.py:65-144`)

- **Nova rota:** `GET /api/projects/{project_id}/observability` retornando `ObservabilitySummary.model_dump()` (`404` se projeto não existir).
- **Preservação das 5 rotas existentes (`71-142`):** `GET/POST .../evolution-snapshots`, `GET .../evolution-snapshots/compare`, `GET .../signals` e `POST .../recommendations/{recommendation_key}/decide` mantêm assinaturas e serialização via `.model_dump()` (com campos/chaves estritamente aditivos).

---

## 8. Critérios de aceitação e matriz de testes

Todos os testes devem usar `tmp_path` (zero acesso a `data/cockpit.db`), atingir cobertura `>= 80%` nos módulos novos/alterados da 6.4D e passar em `ruff check`:
1. **Repositório read-only:** `list_proposal_attempts`, `list_egress_decisions` (join `mission_envelopes`, `allowed`/`reason_code`), `list_run_skill_usages`, filtro `envelope_id`, projeto vazio e isolamento entre projetos.
2. **Calculador puro (`ObservabilitySummary`):** denominadores separados por população/linhagem; exclusão de `"dispatched"`, `"applying"`, `"held"`, `"rejected"` e bloqueios pré-egresso; `ValueError` em duplicata de `attempt_number == 1` ou `duration_ms` inválido; nearest-rank `p50`/`p95`; deduplicação de órfãos por `(envelope_id, execution_ref)` (2 gates = 1 órfão, nulo ignorado, outro projeto ignorado); 4 categorias NDJSON; `tokens_*_total` `int | None`; `cost_usd_total` `0.0` vs. `None`; skills sem fabricação.
3. **Sinais (`OperationalSignalService`):** `egress_denied`/`blocked_pre_egress` sem `MONITORED_RISK`; órfão disparando `HIGH`; heurística `>= 3` em `low_proposal_first_pass_rate`; limitação NDJSON `>= 3` excluindo `ndjson_step_count > 1`; `no_work_needed` em projeto vazio; não regressão das regras 1–5.
4. **Snapshots e compatibilidade:** captura em `BEGIN IMMEDIATE` sem campos privados no `state_json`; `verify_snapshot` em snapshot `016`; `SnapshotIntegrityError` para `metrics` com `None`/bool; `compare_snapshots` legado vs. novo com `uncomparable_metric_keys` e sem falso delta de dimensão ausente.
5. **API HTTP:** `GET /api/projects/{project_id}/observability` (`200` e `404`) e compatibilidade `.model_dump()` das 5 rotas existentes.

---

## 9. Arquivos alvo na futura implementação (6.4D)

- **Criar:** `src/cockpit/services/observability_summary.py`, `tests/test_observability_summary.py`, `tests/test_observability_6_4d_integration.py`.
- **Alterar:** `src/cockpit/repositories/store.py`, `src/cockpit/domain/models.py`, `src/cockpit/services/operational_signals.py`, `src/cockpit/services/evolution_snapshots.py`, `src/cockpit/api/evolution_routes.py`.
