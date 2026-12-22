# H0 — Matriz Técnica de Garantias, Evidências e Limitações

Este documento consolida o estado técnico da fundação de engenharia **H0** do Context Cockpit (`H0.0`, `H0.1`, `Etapa 3 — Harness Windows`, `H0.2a` e `H0.2b`), integrada na `main`, com separação estrita entre resultados de execução real documentados (sem artefato primário versionado no repositório), o que está coberto por testes automatizados, o que possui limites conhecidos, o que permanece não validado e os riscos residuais conscientemente aceitos nesta fase.

---

## A. Execução real em ambiente Windows (registro secundário documentado; sem artefato primário versionado)

| Capacidade | Origem | Evidência e natureza do registro | Escopo exato documentado |
|---|---|---|---|
| **Verificação independente em 2º AppContainer real encadeado (O6) e runtime `run_python_in_appcontainer`** | `H0.2b` (exercitando também `H0.0` / `Etapa 3` no Windows) | Execução real em ambiente Windows via script externo `prove_h0_2b_o6.py` (fora do repositório), sobre `MissionExecutorService` (`../src/cockpit/services/mission_executor.py`) e `run_python_in_appcontainer` (`../src/cockpit/harness/win_appcontainer.py`), documentada por registro secundário apresentado durante a auditoria; o repositório não contém o script nem o log bruto versionados para inspeção independente | Dois AppContainers reais encadeados (AC1 -> snapshot pré-hasheado -> AC2), com `profile_name` e `work_root` distintos, `HASHES_EQUAL=True`, importação de módulo dentro de `ac2.work_root`, `AC1_TERMINATION=termination_confirmed`, `AC2_TERMINATION=termination_confirmed`, `AC1_CLEANUP=verified`, `AC2_CLEANUP=verified`, diretórios removidos (`AC1_WORK_ROOT_EXISTS=False`, `AC2_WORK_ROOT_EXISTS=False`) e `ORPHAN_PROCS=0`. |
| **Cenário O6 `A_BUGGY` (falha funcional verificada)** | `H0.2b` | Execução O6 `A_BUGGY` no host Windows (registro secundário documentado na auditoria; sem artefato primário versionado no repositório) | `CHECK_EXIT_CODE=1`, `CHECK_PASSED=False`, `FINAL_STATUS=interrupted`, `GOVERNANCE_VERDICT=deny`, `PATCH_DISCARDED=True`, `EVIDENCE_COUNT=0`, `HASHES_EQUAL=True`, `AC1_CLEANUP=verified`, `AC2_CLEANUP=verified`, `ORPHAN_PROCS=0`. |
| **Cenário O6 `B_FIXED` (aprovação verificada)** | `H0.2b` | Execução O6 `B_FIXED` no host Windows (registro secundário documentado na auditoria; sem artefato primário versionado no repositório) | `CHECK_EXIT_CODE=0`, `CHECK_PASSED=True`, `FINAL_STATUS=completed`, `GOVERNANCE_VERDICT=allow`, `PATCH_DISCARDED=False`, `EVIDENCE_COUNT=1`, `HASHES_EQUAL=True`, `AC1_CLEANUP=verified`, `AC2_CLEANUP=verified`, `ORPHAN_PROCS=0`. |

> **Regra de escopo e preservação:** Os resultados de `A_BUGGY` e `B_FIXED` refletem a execução real ocorrida no host Windows conforme o registro apresentado na auditoria, mas o repositório não contém o artefato primário (`prove_h0_2b_o6.py` e log bruto) para reprodução ou inspeção independente, e esses resultados não devem ser generalizados para cenários não exercitados.

### Evidências históricas sem registro preservado no repositório (`H0.0` isolada e `H0.2a`)

- **`H0.0` (provas isoladas de `ACCESS_DENIED` fora da DACL, bloqueio de rede externa e encerramento de filhos pelo Job Object) e `H0.2a` (prova real no Windows associada ao PR #60):** não existem logs, relatórios brutos ou scripts dedicados preservados no repositório (`docs/` ou `scratch/`) para inspeção independente.
- **Classificação aplicada:** sem registro primário preservado, essas provas isoladas **não** são apresentadas na tabela A; permanecem classificadas como **evidência histórica não recuperável no repositório**, enquanto os respectivos mecanismos de código estão cobertos pelos testes automatizados listados na Seção B (e `run_python_in_appcontainer` foi exercitado em runtime real na prova O6 da `H0.2b`).

---

## B. Comprovado em teste automatizado

> Testes automatizados (muitos usando stubs ou mocks de processo/AppContainer) comprovam contratos de código e regressões; não equivalem a provas de execução real de isolamento pelo sistema operacional.

| Capacidade | Origem | Código / Mecanismo | Testes literais completos |
|---|---|---|---|
| **Integridade contínua da decisão de mandato (autorização, despacho e pré-integração)** | `H0.1` | `MissionEnvelopeService.authorize_envelope`, `MissionExecutorService._validate_preconditions`, `WorkspaceIntegrationService.decide_and_integrate` | `tests/test_mission_envelope.py::test_authorize_enforces_typed_mandate_decisions_without_free_string_fallback`; `tests/test_mission_envelope.py::test_authorize_rejects_approved_decision_with_revocation_or_supersession_metadata_and_storage_fail_closed`; `tests/test_mission_executor.py::test_execute_envelope_revalidates_mandate_decisions_and_storage_fail_closed`; `tests/test_workspace_integration.py::test_post_dispatch_mandate_invalidation_blocks_apply_without_git_and_preserves_reject_hold` |
| **Drain pós-terminação, retry de cleanup `WinError` e bloqueio de `chmod` em links/junctions** | `Etapa 3` | `_poll_job_drained`, `_rmtree_with_retry` em `../src/cockpit/harness/win_appcontainer.py` | `tests/test_harness_win_contract.py::test_t1_post_termination_drain_confirmed_allows_cleanup_only_after_confirm`; `tests/test_harness_win_contract.py::test_t2_unconfirmed_termination_blocks_cleanup_and_preserves_work_root`; `tests/test_harness_win_contract.py::test_t3_query_information_exception_blocks_cleanup_and_records_error`; `tests/test_harness_win_contract.py::test_t4_finally_exception_path_handles_started_and_not_started_process`; `tests/test_harness_win_contract.py::test_i1_rmtree_with_retry_recovers_from_transient_winerrors`; `tests/test_harness_win_contract.py::test_i2_rmtree_with_retry_fails_immediately_on_non_transient_and_succeeds_if_missing`; `tests/test_harness_win_contract.py::test_i3_rmtree_with_retry_respects_six_attempt_limit_and_propagates_final_error`; `tests/test_harness_win_contract.py::test_i4_readonly_cleanup_removes_regular_file_and_never_chmods_links_or_outside_paths`; `tests/test_harness_win_contract.py::test_i4b_reparse_point_detection_exercises_isjunction_and_win32_attr`; `tests/test_harness_win_contract.py::test_i4c_real_windows_junction_blocks_chmod` |
| **Rejeição fail-closed de globs (`*`, `?`, `[`) em regras de caminho e `cwd_rel`** | `H0.2a` | `MissionEnvelopeService` / `normalize_workspace_relpath` | `tests/test_mission_envelope.py::test_m1_rejects_globs_in_literal_mandate_paths` |
| **Materialização positiva por `allowed_read_paths`, precedência `forbidden > restricted > allowed_read` e diff sem falsos deletes** | `H0.2a` | `materialize_isolated_workspace` em `../src/cockpit/services/workspace_isolation.py` | `tests/test_workspace_isolation.py::test_m2_materialize_positive_allowed_read_paths_in_real_filesystem`; `tests/test_workspace_isolation.py::test_m3_precedence_forbidden_over_restricted_over_allowed_read_paths`; `tests/test_workspace_isolation.py::test_m4_partial_materialization_diff_no_false_deletes_and_rejects_outside_create` |
| **Detecção de hardlinks no workspace** | `H0.2a` | `_assert_not_link_or_reparse` / `_read_regular_file_no_follow` em `../src/cockpit/services/workspace_isolation.py` | `tests/test_workspace_isolation.py::test_m5_inspect_and_integrity_reject_real_hardlink_inside_cwd` |
| **Enforcement estruturado de `allowed_commands`, `retry_budget`/`stop_conditions` e desacoplamento de egress no Fluxo 2** | `H0.2a` | `MissionExecutorService._match_allowed_command`, `_resolve_and_validate_egress_policy` em `../src/cockpit/services/mission_executor.py` | `tests/test_mission_executor.py::test_m3_executor_propagates_egress_policy_to_materialize`; `tests/test_mission_executor.py::test_m6_execute_envelope_enforces_exact_allowed_commands_and_timeout`; `tests/test_mission_executor.py::test_m7_execute_envelope_rejects_unmatched_check_commands_fail_closed`; `tests/test_mission_executor.py::test_m8_and_m9_reject_unsupported_retry_budget_and_stop_conditions`; `tests/test_mission_executor.py::test_m10_flow2_rejects_cloud_allowlisted_and_accepts_local_only`; `tests/test_mission_executor.py::test_m6_m7_reject_different_python_paths_sharing_basename` |
| **Snapshot pré-hasheado, divergência pós-check e execução Python com `-I -B` (sem `__pycache__`)** | `H0.2b` | `compute_workspace_state_hash`, `materialize_verification_snapshot`, `hash_verification_workspace`, `_default_isolated_check_runner` | `tests/test_h0_2b_isolated_verification.py::test_group1_snapshot_delivered_to_second_appcontainer_with_matching_hashes`; `tests/test_h0_2b_isolated_verification.py::test_group2_hash_divergence_and_post_check_mutations_fail_to_verify`; `tests/test_h0_2b_isolated_verification.py::test_group7_python_check_with_dash_b_does_not_create_pycache` |
| **Bloqueio de symlinks, junctions, hardlinks e componentes reservados (`.git`, `_sb_localappdata` na raiz e em `sub/`)** | `H0.2b` | `_is_reserved_component`, `_collect_workspace_files`, `_write_regular_file_exclusive` em `../src/cockpit/services/workspace_isolation.py` | `tests/test_h0_2b_isolated_verification.py::test_group3_rejects_links_hardlinks_reserved_dirs_and_nonempty_dest`; `tests/test_h0_2b_isolated_verification.py::test_group3_windows_junction_rejected_in_verification_workspace`; `tests/test_h0_2b_isolated_verification.py::test_group10_check_timeout_multicheck_dedup_nested_reserved_and_primary_cleanup` |
| **Detecção de alteração direta no oráculo (`self_modified_oracle`), deduplicação case-insensitive e short-circuit `ESCALATE`** | `H0.2b` | `detect_self_modified_oracle`, `TRUSTED_CHECK_PATHS`, `TRUSTED_CHECK_FILENAMES` | `tests/test_h0_2b_isolated_verification.py::test_group5_self_modified_oracle_short_circuits_checks_and_escalates`; `tests/test_h0_2b_isolated_verification.py::test_group10_check_timeout_multicheck_dedup_nested_reserved_and_primary_cleanup` |
| **Persistência SQLite v21, bloqueio na integração e distinção no feedback operacional** | `H0.2b` | `WorkspaceIntegrationService._validate_execution_and_patch`, `OperationalFeedbackService.build_feedback_draft` | `tests/test_h0_2b_isolated_verification.py::test_group6_persistence_roundtrip_legacy_contradictory_and_integration_block`; `tests/test_h0_2b_isolated_verification.py::test_group8_operational_feedback_distinguishes_scope_and_oracle_violations` |
| **Classificação `GovernanceVerdict` fail-closed, contratos de comando e ciclo `PENDING -> VERIFIED/FAILED`** | `H0.2b` | `GovernanceVerdict`, `classify_interrupted_verdict`, `MissionExecutionRecord._validate_governance_verdict`, `MissionExecutorService.execute_envelope` | `tests/test_h0_2b_isolated_verification.py::test_group4_timeout_unconfirmed_cleanup_and_command_contracts`; `tests/test_h0_2b_isolated_verification.py::test_group9_verdict_precedence_for_pre_post_hook_failures_and_checks`; `tests/test_h0_2b_isolated_verification.py::test_group10_check_timeout_multicheck_dedup_nested_reserved_and_primary_cleanup`; `tests/test_h0_2b_isolated_verification.py::test_o6_regression_lifecycle_pending_in_hook_then_verified_in_runner` |

---

## C. Mitigação com limites conhecidos

1. **Cobertura direta vs. indireta de `detect_self_modified_oracle` (`H0.2b`):**
   - `detect_self_modified_oracle` (`../src/cockpit/services/workspace_isolation.py`) detecta apenas alterações diretas (`added ∪ modified ∪ deleted`) nos caminhos e nomes protegidos por `TRUSTED_CHECK_PATHS` e `TRUSTED_CHECK_FILENAMES`.
   - Não fecha todas as possibilidades de alteração indireta em código de produção, fixtures indiretas ou dependências capazes de influenciar o comportamento dos checks sem tocar esses caminhos.
2. **Ausência de `CapabilityCount` numérico em `AppContainerResult` (`H0.0` / `H0.2b`):**
   - Embora `win_appcontainer.py` configure `SECURITY_CAPABILITIES` com zero capabilities ao lançar o processo, `AppContainerResult` não expõe numericamente o `CapabilityCount` do token Win32 no objeto de retorno. Nenhuma inspeção numérica em runtime é afirmada além do que está no dataclass.

---

## D. Não validado ainda

1. **Compatibilidade com Python 3.13 em CI/Linux:** atualmente `.github/workflows/ci.yml` executa a matriz backend apenas em Python `3.12`.
2. **Demonstração vertical ponta a ponta do fluxo operacional integrado:** prevista pós-H0 em [ADR-020-autonomia-governada.md](ADR/ADR-020-autonomia-governada.md) (Seção 6, item 6) antes da `ADR-021`.
3. **Experimento A/B da H1:** o desenho aprovado para execução futura consiste em **cinco tarefas reais pareadas** (uma tarefa simples e quatro tarefas multi-arquivo; cinco pares, dez execuções no total: cinco com Cockpit e cinco sem Cockpit). O experimento ainda **não foi iniciado**.
   - *Diferença em relação à proposta histórica:* [PROPOSTA_MARCO_5.md](PROPOSTA_MARCO_5.md) (Seção 3.2) previa inicialmente um mínimo de seis tarefas reais (três pares); o desenho aprovado para a execução do H1 fixa cinco tarefas pareadas (cinco pares / dez execuções), preservando os mesmos limiares de sucesso e falha honesta.

---

## E. Risco residual aceito nesta fase

1. **`H0.0` — Bind/listen em loopback (`127.0.0.1:0`):** o isolamento de rede em AppContainer 0-capability bloqueia rede externa, mas não deve ser apresentado como ausência absoluta de qualquer comunicação local em loopback.
2. **`H0.2b` — Persistência SQLite em `PRAGMA user_version = 21` sem coluna `primary_cleanup_status`:**
   - O schema v21 ([database/schema.sql](../database/schema.sql)) e `CockpitRepository._row_to_mission_execution` ([store.py](../src/cockpit/repositories/store.py)) não possuem coluna dedicada para `primary_cleanup_status`.
   - A migração `user_version = 22` foi conscientemente adiada antes do experimento H1 para evitar risco desnecessário ao banco e ao experimento.

| Situação | Comportamento |
|---|---|
| Falha isolada de cleanup do AC1 | `VERIFY` reconstruído |
| Falha de cleanup do AC1 + outra violação determinística | `VERIFY` em memória; pode reconstruir `DENY` após reload |
| Migração v22 | Adiada conscientemente nesta fase |
