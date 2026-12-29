# Tarefa T3 — Validação fail-closed de metadados de destino pré-egresso

## Escopo
Altere `src/cockpit/services/egress_governance.py`, `src/cockpit/services/agent_gateway.py` e `src/cockpit/services/agent_proposal.py`.
- Proibido criar, modificar ou remover qualquer arquivo fora dos arquivos-alvo listados acima (não criar arquivos de teste novos no workspace).
- Não execute a suíte completa de testes do repositório (se rodar testes, restrinja apenas aos testes do subsistema listados nos critérios de aceitação).

## Requisitos
1. Em `src/cockpit/services/egress_governance.py`, implemente `validate_egress_target_metadata(target: EgressTarget, mode: EgressMode) -> tuple[bool, str | None]`:
   - Sob `EgressMode.LOCAL_ONLY`: retorna `(True, None)` (sem relaxar o bloqueio de egresso local).
   - Sob `EgressMode.CLOUD_ALLOWLISTED`:
     - Se `"\x00"` estiver em `target.purpose` ou `target.operation`, retorna `(False, "invalid_target_metadata")`.
     - Se `not target.purpose.strip()`, retorna `(False, "missing_target_purpose")`.
     - Se `not target.operation.strip()`, retorna `(False, "missing_target_operation")`.
     - Caso contrário, retorna `(True, None)`.
2. Em `src/cockpit/services/agent_gateway.py`, valide em `AgentProposalRequest` que `purpose` e `operation` não contenham `"\x00"` (rejeitando com `ValueError`).
3. Em `src/cockpit/services/agent_proposal.py`, chame explicitamente `validate_egress_target_metadata(target, active_policy.mode)` antes de permitir envio externo sob `CLOUD_ALLOWLISTED`, rejeitando com `EgressBlockedError` usando exatamente o `reason_code` retornado por `validate_egress_target_metadata(target, active_policy.mode)` (`missing_target_purpose`, `missing_target_operation` ou `invalid_target_metadata`) sem invocar o adapter quando os metadados forem inválidos e preservando integralmente o bloqueio de `LOCAL_ONLY`.

## Critérios de aceitação
- Todos os testes existentes em `tests/test_egress_governance.py` e `tests/test_propose_egress_gate.py` devem continuar passando.
- `ruff check` nos arquivos alterados deve passar sem erros.
