# Tarefa T1 — Breakdown determinístico de tokens por seção no renderer

## Escopo
Altere exclusivamente `src/cockpit/export/renderer.py`.
- Proibido criar, modificar ou remover qualquer arquivo fora dos arquivos-alvo listados acima (não criar arquivos de teste novos no workspace).
- Não execute a suíte completa de testes do repositório (se rodar testes, restrinja apenas aos testes do subsistema listados nos critérios de aceitação).

## Requisitos
1. Implemente `compute_snapshot_section_token_breakdown(snapshot: dict[str, Any], estimator: TokenEstimator | None = None) -> dict[str, int]`:
   - Usa `CharDiv4Estimator()` quando `estimator` for `None`.
   - Mede exatamente as 6 seções canônicas do snapshot, nesta ordem:
     `"constraints"`, `"acceptance_criteria"`, `"hard_facts"`, `"narrative_summary"`, `"decisions"`, `"skills"`.
   - Para cada seção, serializa `snapshot.get(section, [])` com `json.dumps(..., sort_keys=True, ensure_ascii=False, separators=(",", ":"))` e conta os tokens com `estimator.count(...)`.
   - Inclui a chave `"total"` com a soma exata dos 6 valores inteiros.
   - Não muta `snapshot` nem altera o comportamento ou SHA-256 de `build_canonical_snapshot`.
2. Implemente `render_token_breakdown_markdown(breakdown: dict[str, int]) -> str`:
   - Gera uma tabela Markdown determinística com cabeçalho `| Section | Estimated Tokens |` e linhas na ordem canônica (`constraints`, `acceptance_criteria`, `hard_facts`, `narrative_summary`, `decisions`, `skills`, `total`).

## Critérios de aceitação
- Todos os testes existentes em `tests/test_renderer.py` e `tests/test_progressive_disclosure_contract.py` devem continuar passando.
- `ruff check src/cockpit/export/renderer.py` deve passar sem erros.
