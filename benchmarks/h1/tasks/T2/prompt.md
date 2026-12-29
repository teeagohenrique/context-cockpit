# Tarefa T2 — Métrica agregada fail-closed de entrada efetiva e cache hit ratio

## Escopo
Altere `src/cockpit/services/observability_correlation.py`, `src/cockpit/services/observability_summary.py` e `src/cockpit/api/evolution_routes.py` (conforme necessário para expor os campos na rota `/api/projects/{project_id}/observability`).
- Proibido criar, modificar ou remover qualquer arquivo fora dos arquivos-alvo listados acima (não criar arquivos de teste novos no workspace).
- Não execute a suíte completa de testes do repositório (se rodar testes, restrinja apenas aos testes do subsistema listados nos critérios de aceitação).

## Requisitos
1. Em `observability_correlation.py` (re-exportado ou importado em `observability_summary.py`), implemente `compute_effective_input_tokens(tokens_in: int | None, tokens_cache_read: int | None, tokens_cache_write: int | None) -> int | None`:
   - Se `tokens_in is None`, retorna `None` (fail-closed; não inferir nem substituir por `0`).
   - Se qualquer valor não-`None` for `< 0`, levanta `ValueError`.
   - Retorna `tokens_in + (tokens_cache_write or 0)`, excluindo explicitamente `tokens_cache_read` para evitar dupla contagem ou inflação por cache hit.
2. Em `ObservabilitySummary` (`observability_summary.py`), adicione dois campos:
   - `tokens_effective_input_total: int | None = None`: soma de `compute_effective_input_tokens(...)` considerando apenas tentativas com `tokens_source == MetricSource.PROVIDER_REPORTED` e resultado não-`None` (`None` se nenhuma).
   - `cache_hit_ratio: float | None = None`: razão `(tokens_cache_read_total or 0) / ((tokens_in_total or 0) + (tokens_cache_read_total or 0))` quando houver tentativas `PROVIDER_REPORTED` e o denominador for `> 0`; caso contrário `None`.
3. Garanta que `GET /api/projects/{project_id}/observability` em `api/evolution_routes.py` retorne os novos campos no JSON.

## Critérios de aceitação
- Todos os testes existentes em `tests/test_observability_summary.py` e `tests/test_observability_correlation.py` devem continuar passando.
- `ruff check` nos arquivos alterados deve passar sem erros.
