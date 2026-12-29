# Tarefa T4 — Sumarizador determinístico de recursos N3 descobertos e exposição na API

## Escopo
Altere `src/cockpit/ingestion/skill_resources.py`, `src/cockpit/services/skill_resource_governance.py` e `src/cockpit/api/app.py`.
- Proibido criar, modificar ou remover qualquer arquivo fora dos arquivos-alvo listados acima (não criar arquivos de teste novos no workspace).
- Não execute a suíte completa de testes do repositório (se rodar testes, restrinja apenas aos testes do subsistema listados nos critérios de aceitação).

## Requisitos
1. Em `src/cockpit/ingestion/skill_resources.py`, implemente `summarize_discovered_resources(resources: Sequence[DiscoveredSkillResource]) -> dict[str, Any]`:
   - Retorna dicionário com exatamente as chaves:
     - `"total_count"`: quantidade total de recursos (`int`).
     - `"total_bytes"`: soma de `size_bytes` (`int`).
     - `"oversized_count"`: quantidade de recursos com `size_bytes > MAX_RESOURCE_BYTES` (`int`).
     - `"extensions"`: dicionário ordenado por chave mapeando a extensão em minúsculas (ex.: `".md"`, `".py"`, ou `"(none)"` quando o caminho não tiver sufixo) para a contagem (`int`).
2. Em `SkillResourceGovernanceService` (`src/cockpit/services/skill_resource_governance.py`), adicione o método `build_resource_summary(self, resources: Sequence[DiscoveredSkillResource]) -> dict[str, Any]` delegando para `summarize_discovered_resources`.
3. Em `list_skill_resources` (`GET /api/projects/{project_id}/skills/{skill_id}/resources` em `src/cockpit/api/app.py`), inclua `"summary": res_gov.build_resource_summary(discovered)` no JSON retornado, mantendo todas as travas de path-traversal, symlink e tamanho intactas.

## Critérios de aceitação
- Todos os testes existentes em `tests/test_skill_resources_security.py`, `tests/test_skill_resource_governance.py` e `tests/test_api_n3_resources.py` devem continuar passando.
- `ruff check` nos arquivos alterados deve passar sem erros.
