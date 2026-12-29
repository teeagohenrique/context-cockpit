# Tarefa T5 — Agrupamento topológico determinístico em ondas no planner e estimador de passos no compiler

## Escopo
Altere `src/cockpit/services/planner.py` e `src/cockpit/services/compiler.py`.
- Proibido criar, modificar ou remover qualquer arquivo fora dos arquivos-alvo listados acima (não criar arquivos de teste novos no workspace).
- Não execute a suíte completa de testes do repositório (se rodar testes, restrinja apenas aos testes do subsistema listados nos critérios de aceitação).

## Requisitos
1. Em `src/cockpit/services/planner.py`, implemente `compute_dag_execution_waves(steps: Sequence[PlannedStepSpec]) -> list[list[str]]`:
   - Reutiliza `validate_step_dag(steps)` (propagando `PlanningValidationError` para lista vazia, `step_key` duplicada, dependência inexistente, auto-dependência ou ciclo).
   - Agrupa as `step_key` em ondas topológicas onde a onda `0` contém as etapas sem dependências e a onda `k` contém as etapas cujas dependências pertencem exclusivamente às ondas `< k`.
   - Ordena lexicograficamente as `step_key` dentro de cada onda para garantir determinismo total.
2. Em `src/cockpit/services/compiler.py`, implemente `estimate_plan_steps_token_footprint(steps: Sequence[PlannedStepSpec], estimator: TokenEstimator | None = None) -> dict[str, Any]`:
   - Usa `CharDiv4Estimator()` quando `estimator` for `None`.
   - Retorna `{"step_count": len(steps), "estimated_tokens": total, "per_step": {step.step_key: tokens, ...}}`, onde cada etapa tem seus tokens estimados de forma determinística a partir de `step_key`, `objective`, `allowed_write_paths` e `acceptance_criteria`.

## Critérios de aceitação
- Todos os testes existentes em `tests/test_controlled_planning.py` e `tests/test_compiler_v03.py` devem continuar passando.
- `ruff check` nos arquivos alterados deve passar sem erros.
