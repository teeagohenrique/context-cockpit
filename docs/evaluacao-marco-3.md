# Relatório de Avaliação — Marco 3

**Repositório:** `teeagohenrique/context-cockpit`  
**Branch:** `main`  
**Data:** 11 de dezembro de 2026  
**Status:** Plano de execução (preencher conforme as tarefas forem realizadas)

---

## 1. Objetivo

Validar o Cockpit de Contexto em tarefas reais de desenvolvimento, comparando o uso do pacote de contexto contra o baseline habitual (sem Cockpit). O Marco 3 consiste em:

1. Executar o cenário demonstrável **User Management API** (seed já existente).
2. Realizar **10 a 15 tarefas representativas** com um harness de IA real (Claude Code, Codex, Cursor, etc.).
3. Registrar o resultado de cada tarefa na tela **Resultado** do Cockpit.
4. Produzir este relatório de avaliação com as métricas de **Eficiência**, **Suficiência** e **Governança**.

---

## 2. Cenário base

| Item | Valor |
|------|-------|
| Projeto | `User Management API` |
| Estrela Norte | Construir uma API de gerenciamento de usuários estável, segura e sustentável. |
| Etapa | Corrigir a validação de recuperação de senha sem modificar o contrato público da API. |
| Escopo | `auth`, `password-recovery` |
| Banco | `data/cockpit.db` (seed populado: 1 projeto, 1 etapa, 9 context_items, 3 decisions, 5 skills, 2 evidence) |

**Seed:** `python examples/user-management-api/seed.py`

---

## 3. Plano de execução (10 a 15 tarefas)

Cada tarefa deve ser representativa do trabalho real de desenvolvimento no cenário. Exemplos possíveis:

| # | Tarefa exemplo | Harness | Rota usada | Status |
|---|----------------|---------|------------|--------|
| 1 | Corrigir comparação UTC vs horário local em tokens de reset | claude-code | Foco | [pendente] |
| 2 | Implementar rate limiting global de autenticação | claude-code | Cobertura | [pendente] |
| 3 | Ajustar política de força de senha (min 12 chars) | codex | Foco | [pendente] |
| 4 | Mapear erros legado ERR_PWD_01 para HTTP 400 | cursor | Cobertura | [pendente] |
| 5 | Adicionar teste de token expirado retornando 400 | claude-code | Foco | [pendente] |
| 6 | Verificar não vazamento de existência de e-mail | claude-code | Cobertura | [pendente] |
| 7 | Revisar contrato público POST /v1/auth/password-reset | codex | Foco | [pendente] |
| 8 | Implementar log estruturado sem token/e-mail em claro | cursor | Cobertura | [pendente] |
| 9 | Atualizar documentação OpenAPI v1 | claude-code | Foco | [pendente] |
| 10 | Testar compatibilidade retroativa mobile v1 | codex | Cobertura | [pendente] |
| 11 | Revisar dependência de expiração de token | cursor | Foco | [pendente] |
| 12 | Adicionar teste de single_use do token de reset | claude-code | Cobertura | [pendente] |
| 13 | Auditar headers de segurança na rota de reset | codex | Foco | [pendente] |
| 14 | Validar TTL de 15 minutos em ambiente Windows | cursor | Cobertura | [pendente] |
| 15 | Regressão: testes de integração de recuperação de senha | claude-code | Foco | [pendente] |

> Preencher conforme as tarefas forem realizadas. O importante é manter o mesmo repositório/cenário para todas, permitindo comparação com baseline.

---

## 4. Modelo de registro por tarefa

Para cada tarefa, registrar na tela **Resultado** do Cockpit (endpoint `POST /api/packages/{package_id}/outcomes`):

| Campo | Descrição | Exemplo |
|-------|-----------|---------|
| `package_id` | ID do pacote aprovado usado na tarefa | `pkg_xxxx` |
| `harness` | Nome do harness usado | `claude-code` |
| `result` | `success` \| `partial` \| `failed` \| `aborted` | `success` |
| `tests_summary` | Resumo dos testes executados | `18 passed` |
| `actual_tokens` | Consumo real informado pelo harness | `5100` |
| `measurement_source` | Fonte da medição | `claude_code_status` |
| `missing_context` | Informação ausente que precisou recuperar depois | `contrato OpenAPI desatualizado` |
| `unnecessary_context` | Conteúdo enviado que se mostrou desnecessário | `skill frontend-design` |
| `rework_notes` | Notas de retrabalho ou aprendizado | `precisou ajustar fuso horário` |

---

## 5. Métricas de validação

Conforme Seção 17 do `PRODUCT_SPEC.md`.

> **Nota metodológica:** a amostra de 10 a 15 tarefas é **descritiva** (não estatística). Os valores alvo abaixo foram registrados após a Tarefa #1 piloto e **antes** da execução das tarefas 2 a 15. **Definição operacional de "fato obrigatório perdido":** qualquer item com `mandatory = True` que tenha ficado fora do pacote entregue ou tenha sido truncado/resumido.

### 5.1 Eficiência (metas pré-registradas antes das tarefas 2–15)

| Métrica | Como coletar | Valor alvo (pré-registrado) | Real |
|---------|--------------|-----------------------------|------|
| Tokens estimados do pacote | `estimated_tokens` do pacote aprovado | <= 1.200 tok/tarefa (média) | 437 (Tarefa #1) |
| Tokens reais informados | `actual_tokens` do outcome | Redução >= 15% vs baseline sem Cockpit | [coletar nas tarefas 2–15] |
| Tempo humano de preparação | Cronometrado pelo desenvolvedor (min) | <= 3 min por tarefa | [coletar nas tarefas 2–15] |
| Número de ajustes manuais | Overrides aplicados na Sala de Decisão | <= 2 overrides/tarefa | 0 (Tarefa #1) |

### 5.2 Suficiência (metas pré-registradas)

| Métrica | Como coletar | Valor alvo (pré-registrado) | Real |
|---------|--------------|-----------------------------|------|
| Tarefa concluída | `result == success` ou `partial` | >= 90% | 100% (1/1) |
| Critérios de pronto cumpridos | Verificar `done_criteria` da etapa | >= 90% das tarefas | 100% (1/1) |
| Testes aprovados | `tests_summary` do outcome | 100% sem regressão | 100% (1/1) |
| Informação ausente recuperada depois | Campo `missing_context` não vazio | <= 15% das tarefas | 0% (0/1) |
| Retrabalho por contexto insuficiente | Campo `rework_notes` menciona contexto | <= 10% das tarefas | 0% (0/1) |
| Conteúdo desnecessário | Campo `unnecessary_context` não vazio | <= 20% das tarefas | 0% (0/1) |

### 5.3 Governança (metas pré-registradas)

| Métrica | Como coletar | Valor alvo (pré-registrado) | Real |
|---------|--------------|-----------------------------|------|
| Itens com origem conhecida | Evidências vinculadas (source_type != manual_note) | >= 80% | [consolidar ao final] |
| Itens em revisão | `lifecycle_state == review_required` | 0 obrigatórios aprovados sem revisão | 0 |
| Conflitos detectados | `contradicts` em context_relations | 100% bloqueados antes de aprovar | 100% |
| Conflitos resolvidos | Conflitos com resolução documentada | 100% | [consolidar ao final] |
| Decisões ligadas a evidências | `context_item_evidence` com `decision_id` | >= 70% | [consolidar ao final] |
| Pacotes reproduzidos | Mesmo `content_hash` em recompilação idêntica | 100% (Sim) | Sim |
| Overrides humanos | `overrides` não vazio no package | 100% registrados no snapshot | 100% |

---

## 6. Critérios de aceitação (Marco 3 considerado concluído)

- [ ] O cenário `User Management API` está populado via `seed.py`.
- [ ] Pelo menos 10 tarefas reais foram executadas com harness.
- [ ] Cada tarefa tem um `Outcome` registrado (separando `estimated_tokens` de `actual_tokens`).
- [ ] Todas as 5 telas do MVP foram utilizadas (Visão, Mapa Vivo, Sala de Decisão, Pacote Aprovado, Resultado).
- [ ] Pelo menos um pacote foi aprovado via Sala de Decisão com mini-ADR (justificativa preenchida).
- [x] Pelo menos um diff foi gerado entre duas versões de pacote na mesma etapa.
- [ ] Este relatório de avaliação está preenchido com dados reais.
- [ ] Comparação com baseline habitual foi documentada (se o Cockpit reduziu, manteve ou aumentou o esforço).

---

## 7. Relatório executivo (template)

Preencher após conclusão das tarefas.

### Resumo
Foram executadas **N** tarefas no cenário User Management API usando o Cockpit de Contexto.

### Eficiência
- Tokens estimados médios por pacote: X
- Tokens reais médios informados pelo harness: Y
- Diferença (estimado vs real): Z%
- Tempo médio de preparação por tarefa: W minutos
- Ajustes manuais médios por tarefa: V

### Suficiência
- Taxa de conclusão das tarefas: A%
- Critérios de pronto cumpridos: B de C tarefas
- Informação ausente recuperada depois: D tarefas
- Conteúdo desnecessário identificado: E tarefas
- Retrabalho atribuído a contexto insuficiente: F tarefas

### Governança
- Proporção de itens com origem conhecida: G%
- Conflitos detectados/resolvidos: H/I
- Decisões ligadas a evidências: J de K
- Pacotes reproduzidos com mesmo hash: L de M
- Overrides humanos aplicados: N

### Conclusão
O Cockpit [reduziu / manteve / aumentou] o esforço de preparação em comparação com o baseline habitual. [Justificativa qualitativa].

---

## 8. Checklist de conclusão

- [ ] `pip install -e ".[api,dev]"` executado com sucesso
- `python examples/user-management-api/seed.py` populou o banco (1 projeto, 1 etapa, 9 itens, 3 decisões, 5 skills, 2 evidências)
- [ ] Frontend buildado (`cd frontend && npm ci && npm run build`)
- [ ] API rodando em `http://127.0.0.1:8000`
- [ ] Pelo menos 10 Outcomes registrados
- [ ] Pelo menos 1 Package aprovado com mini-ADR
- [ ] Pelo menos 1 Diff gerado entre versões de pacote
- [ ] Métricas de Eficiência, Suficiência e Governança preenchidas
- [ ] Relatório executivo preenchido

---

---

## 9. Registro de Tarefas Reais Executadas (Dogfooding — `context-cockpit`)

### Tarefa Real #1 — Tipar `BlockingReason` e eliminar warning de `act(...)` no Vitest

| Campo | Valor |
| :--- | :--- |
| **Data** | 11 de dezembro de 2026 |
| **Projeto** | `context-cockpit` |
| **Etapa** | Tipar `BlockingReason` em `frontend/src/types.ts` e eliminar warnings de `act(...)` em `DecisionRoomView.test.tsx` |
| **Pacote aprovado** | `pkg_f0289332f784` (v1) |
| **Rota escolhida** | `focus` (`estimated_tokens = 437` vs `coverage = 438` sob `budget_limit = 1200`) |
| **content_hash** | `sha256:174b903d42a44d9e14f59bc62870aac6d619a079019c28202a712c6a1c715f01` |
| **Mini-ADR** | Rota de Foco suficiente: tarefa isolada em `types.ts` e `DecisionRoomView.test.tsx`. |
| **Outcome ID** | `out_9a4f9a4e19a6` |
| **Harness** | `antigravity-ide` |
| **Resultado** | `success` |
| **Testes executados** | `vitest run`: 2 passed (0 warnings de `act(...)`); `tsc && vite build`: `1.98s` |
| **actual_tokens** | Não informado pelo harness (`null`) |
| **measurement_source** | `not_reported_by_harness` |
| **missing_context** | Nenhum |
| **unnecessary_context** | Nenhum |
| **rework_notes** | Sem retrabalho; pacote Rota de Foco (437 tokens estimados) foi suficiente na primeira tentativa. |

### Tarefa Real #2 — Implementar taxa de suficiência contextual (`context_sufficiency`), Migration `v4` e revogação segura de decisões

| Campo | Valor |
| :--- | :--- |
| **Data** | 12 de dezembro de 2026 |
| **Projeto** | `context-cockpit` |
| **Etapa** | Implementar taxa de suficiência contextual observada no painel Resultado (`stg_79053394b061`) |
| **Versão do compilador** | `0.2.0` |
| **Rota escolhida** | `focus` (`estimated_tokens = 278` sob `budget_limit = 1200`) |
| **content_hash** | `sha256:87f6125ade1046d6bfb53f1c64982ddefaca6958af59b8dbc3b2c4f09828fc54` |
| **Tempo de preparação** | Não cronometrado (sessão exploratória de familiarização com a UI) |
| **Harness** | `antigravity-ide` |
| **Resultado** | `success` (commit `b63f1c7`) |
| **Suficiência contextual** | `sufficient` (escopo + objetivo + ADR-002 foram suficientes para implementar Migration `v4`, métricas e UI em cascata) |
| **Contexto ausente** | Nenhum |
| **Retrabalho** | Pequena rodada de consolidação de tipos no frontend após edições paralelas; zero regressão no backend (54 passed, 91,68% cobertura; 15 Vitest passed). |

### Tarefa Real #3 — Code-splitting do Cytoscape.js no Vite 8 (Rota de Cobertura + Diff v1 → v2)

| Campo | Valor |
| :--- | :--- |
| **Data** | 12 de dezembro de 2026 |
| **Projeto** | `context-cockpit` |
| **Etapa** | Code-splitting do Cytoscape.js no Vite para eliminar chunk > 500 kB (`stg_8b0877b56439`) |
| **Versão do compilador** | `0.2.0` |
| **Pacotes aprovados** | v1 `pkg_7da67fc6e8b2` (`367` tok) → v2 `pkg_09370fbfb3ed` (`500` tok) |
| **Diff v1 → v2** | `added: ['ctx_2168751e7b17', 'dec_78ea6215368e']`, `removed: []`, `changed_hash: []`, `level_changed: []` |
| **Rota escolhida** | `coverage` (`estimated_tokens = 500` sob `budget_limit = 1200`) |
| **content_hash (v2)** | `sha256:c00216192dd664170607b7f7da917662060bd5b80d438ac2481f5d2d79188f5f` |
| **compilation_fingerprint (v2)** | `sha256:2b27a20714af09a93bccf15a7a716dea43ad391ecabc5d0a847dbac186be6906` |
| **Tempo de preparação** | `2,0 min` |
| **Outcome ID** | `out_6bce6c49f162` |
| **Harness** | `antigravity-ide` |
| **Resultado** | `success` |
| **Testes executados** | `vitest run`: 16 passed (6 files); `tsc && vite build`: `2.36s` com 0 warnings (`index` 712,08 kB → 118,02 kB; `react-vendor` 151,85 kB; `cytoscape` 441,62 kB) |
| **actual_tokens** | Não informado pelo harness (`null`, `not_reported_by_harness`) |
| **Suficiência contextual** | `sufficient` (pacote v2 em Rota de Cobertura com fato da API Rolldown do Vite 8 foi suficiente na primeira tentativa) |
| **Contexto ausente** | Nenhum |
| **Retrabalho** | Sem retrabalho. |

### Tarefa Real #4 — Testes de integração de erro (404/422) e diff de pacotes na API FastAPI

| Campo | Valor |
| :--- | :--- |
| **Data** | 12 de dezembro de 2026 |
| **Projeto** | `context-cockpit` |
| **Etapa** | Ampliar testes de integração de erro e diff na API FastAPI (`stg_11990c91a8c6`) |
| **Versão do compilador** | `0.2.0` |
| **Pacote aprovado** | `pkg_38c4f881668b` (v1) |
| **Rota escolhida** | `focus` (`estimated_tokens = 397` sob `budget_limit = 1200`) |
| **content_hash** | `sha256:8990c685f28e788a9e2ea45d9d6436804a15ee4c32ef3788cf13093691de0dc2` |
| **compilation_fingerprint** | `sha256:6d42ef29543256463d2704156b21988cabd18661f158aea88337c32b1ec626f2` |
| **Tempo de preparação** | `1,5 min` |
| **Outcome ID** | `out_14c1efe826d7` |
| **Harness** | `antigravity-ide` |
| **Resultado** | `success` |
| **Testes executados** | `pytest --cov=cockpit --cov-fail-under=80`: 57 passed (`92,76%` cobertura total; `app.py` `90%`); `ruff check src tests`: `All checks passed!` |
| **actual_tokens** | Não informado pelo harness (`null`, `not_reported_by_harness`) |
| **Suficiência contextual** | `sufficient` (pacote Rota de Foco de `397` tokens foi suficiente na primeira tentativa) |
| **Contexto ausente** | Nenhum |
| **Retrabalho** | Sem retrabalho. |

### Tarefa Real #5 — Testes Vitest para `ProjectOverview.tsx` (Governança de Skills ativa + Rota de Cobertura)

| Campo | Valor |
| :--- | :--- |
| **Data** | 12 de dezembro de 2026 |
| **Projeto** | `context-cockpit` |
| **Etapa** | Testes Vitest para ProjectOverview e Central de Próximas Ações (`stg_74b186e09fdc`) |
| **Versão do compilador** | `0.2.0` |
| **Pacote aprovado** | `pkg_151ce1e846ec` (v1) |
| **Rota escolhida** | `coverage` (`estimated_tokens = 705` vs `focus = 1183` sob `budget_limit = 1200`) |
| **Skills avaliadas** | Habilitadas 4 skills no projeto (ADR-009): `test-driven-development` (`directly_relevant`), `frontend-design`, `verification-before-completion`, `security-audit-checklist`. Em `coverage`, todas rebaixadas para `N1` (`downgraded_for_coverage`, economizando `478` tok vs `focus`). |
| **content_hash** | `sha256:16f696a3f9f5ce0d7db090decc9ec770605b5c4ee1d2c336347ceb90c6344c45` |
| **compilation_fingerprint** | `sha256:58569276e4b99866116860a307fcc9278f49d71b36f413de10191597f89acbdb` |
| **Tempo de preparação** | `2,5 min` |
| **Outcome ID** | `out_84b45ae0db7b` |
| **Harness** | `antigravity-ide` |
| **Resultado** | `success` |
| **Testes executados** | `vitest run`: 18 passed (7 files); `tsc && vite build`: `2.58s` com 0 warnings |
| **actual_tokens** | Não informado pelo harness (`null`, `not_reported_by_harness`) |
| **Suficiência contextual** | `sufficient` |
| **Contexto ausente** | Nenhum |
| **Contexto desnecessário** | Skills sem match de tag (`frontend-design`, `verification-before-completion`, `security-audit-checklist`) entraram em `N1` na Rota de Cobertura — achado real para calibrar o tier de skills após o Marco 3. |
| **Retrabalho** | Ajuste menor de rótulos `pt-BR.ts` e campos `created_at`/`updated_at` no fixture `Project`. |

### Tarefa Real #6 — Testes Vitest para `PackageExportView.tsx` (Rota de Foco com Skills)

| Campo | Valor |
| :--- | :--- |
| **Data** | 12 de dezembro de 2026 |
| **Projeto** | `context-cockpit` |
| **Etapa** | Testes Vitest para PackageExportView (`stg_b804ad20d23c`) |
| **Versão do compilador** | `0.2.0` |
| **Pacote aprovado** | `pkg_cd9511dc1d26` (v1) |
| **Rota escolhida** | `focus` (`estimated_tokens = 1164` sob `budget_limit = 1200`) |
| **Skills avaliadas** | `test-driven-development` (`N2`, `directly_relevant`), `frontend-design` (`N2`, `included_for_coverage`), `verification-before-completion` (`N2`, `included_for_coverage`), `security-audit-checklist` (`excluded_budget`). |
| **content_hash** | `sha256:fcb45de358af5104ec8b88b358e71f7ebf5473bf3ffe34eac2e1e96d06585a8a` |
| **compilation_fingerprint** | `sha256:d6c476d9931bc8d18f4c4f599f3ffa2cfcd0d64f680a6dc41f1a0e882160808a` |
| **Tempo de preparação** | `1,5 min` |
| **Outcome ID** | `out_15223e5bdbec` |
| **Harness** | `antigravity-ide` |
| **Resultado** | `success` |
| **Testes executados** | `vitest run`: 20 passed (8 files); `tsc && vite build`: `2.03s` com 0 warnings |
| **actual_tokens** | Não informado pelo harness (`null`, `not_reported_by_harness`) |
| **Suficiência contextual** | `sufficient` |
| **Contexto ausente** | Nenhum |
| **Contexto desnecessário** | `frontend-design` e `verification-before-completion` entraram em `N2` por sobra de orçamento (confirma o padrão observado na Tarefa #5). |
| **Retrabalho** | Sem retrabalho; passou na primeira tentativa. |

### Tarefa Real #7 — Testes unitários do detector preventivo de segredos (`security.py`)

| Campo | Valor |
| :--- | :--- |
| **Data** | 12 de dezembro de 2026 |
| **Projeto** | `context-cockpit` |
| **Etapa** | Testes unitários do detector preventivo de segredos (`stg_d2d972ae984f`) |
| **Versão do compilador** | `0.2.0` |
| **Pacote aprovado** | `pkg_c242a46c7777` (v1) |
| **Rota escolhida** | `coverage` (`estimated_tokens = 701` sob `budget_limit = 1200`) |
| **Skills avaliadas** | `security-audit-checklist` (`N2`, `directly_relevant`), `test-driven-development` (`N1`, `downgraded_for_coverage`), `frontend-design` e `verification-before-completion` (`N1`, `downgraded_for_coverage`). |
| **content_hash** | `sha256:5853924dd8ed35b5fddd9ad62b57b4a9e722a1d0f2a69982486621a2977537a9` |
| **compilation_fingerprint** | `sha256:30bede005f86302b5adb94d43bc17834904ae9288445a4ed602fb5a9a6f95f4b` |
| **Tempo de preparação** | `1,5 min` |
| **Outcome ID** | `out_0239d92dc52e` |
| **Harness** | `antigravity-ide` |
| **Resultado** | `success` |
| **Testes executados** | `pytest --cov=cockpit --cov-fail-under=80`: 60 passed (`92,76%` cobertura; `security.py` `100%`); `ruff check src tests`: `All checks passed!` |
| **actual_tokens** | Não informado pelo harness (`null`, `not_reported_by_harness`) |
| **Suficiência contextual** | `sufficient` |
| **Contexto ausente** | Nenhum |
| **Contexto desnecessário** | `frontend-design` e `verification-before-completion` entraram em `N1` sem match de tag. |
| **Retrabalho** | Ajuste mínimo de import local de `compute_content_hash` no novo teste. |

### Tarefa Real #8 — Testes unitários do renderer de exportação (`renderer.py`)

| Campo | Valor |
| :--- | :--- |
| **Data** | 12 de dezembro de 2026 |
| **Projeto** | `context-cockpit` |
| **Etapa** | Testes unitários do renderer de exportação Markdown e JSON (`stg_5c5c666a3e59`) |
| **Versão do compilador** | `0.2.0` |
| **Pacote aprovado** | `pkg_82fe0e57f163` (v1) |
| **Rota escolhida** | `focus` (`estimated_tokens = 1157` sob `budget_limit = 1200`) |
| **Skills avaliadas** | `test-driven-development` (`N2`, `directly_relevant`), `frontend-design` e `verification-before-completion` (`N2`, `included_for_coverage`), `security-audit-checklist` (`excluded_budget`). |
| **content_hash** | `sha256:ca6005443b41136e581623704ee65acd05af2de4ce41d31f9b182a0d7037d0a3` |
| **compilation_fingerprint** | `sha256:b081dd6e8c1d0d9d11a9f27fa463f178bada3881b00712a464cc560a3ab29a0a` |
| **Tempo de preparação** | `1,5 min` |
| **Outcome ID** | `out_496451f9bb3d` |
| **Harness** | `antigravity-ide` |
| **Resultado** | `success` |
| **Testes executados** | `pytest --cov=cockpit --cov-fail-under=80`: 63 passed (`92,95%` cobertura; `renderer.py` `96%`); `ruff check src tests`: `All checks passed!` |
| **actual_tokens** | Não informado pelo harness (`null`, `not_reported_by_harness`) |
| **Suficiência contextual** | `sufficient` |
| **Contexto ausente** | Nenhum |
| **Contexto desnecessário** | `frontend-design` e `verification-before-completion` entraram em `N2` por sobra de orçamento. |
| **Retrabalho** | Sem retrabalho; passou na primeira tentativa. |

### Tarefa Real #9 — Hardening de segurança da API (`TrustedHostMiddleware`, filtro de segredos no cadastro e integridade Projeto↔Etapa)

| Campo | Valor |
| :--- | :--- |
| **Data** | 12 de dezembro de 2026 |
| **Projeto** | `context-cockpit` |
| **Etapa** | Hardening de segurança da API (`stg_f94082bd4630`) |
| **Versão do compilador** | `0.2.0` (intocado) |
| **Pacote aprovado** | `pkg_353418f199c4` (v1) |
| **Rota escolhida** | `coverage` (`estimated_tokens = 756` sob `budget_limit = 1200`) |
| **Skills avaliadas** | `security-audit-checklist` (`N2`, `directly_relevant`), `test-driven-development` (`N1`, `downgraded_for_coverage`), `frontend-design` e `verification-before-completion` (`N1`, `downgraded_for_coverage`). |
| **content_hash** | `sha256:b57f972e217528f1c45c45effacbaef9e812508ba1e1038e8f450ec0854fa575` |
| **compilation_fingerprint** | `sha256:57031cfa81a76b6ec0995d75799525427fdff125faa13eefe85e980ab62dd4bc` |
| **Tempo de preparação** | `2,0 min` |
| **Outcome ID** | `out_28e9d29d1067` |
| **Harness** | `antigravity-ide` |
| **Resultado** | `success` |
| **Testes executados** | `pytest --cov=cockpit --cov-fail-under=80`: 66 passed (`93,62%` cobertura; `app.py` `94%`); `ruff check src tests`: `All checks passed!` |
| **actual_tokens** | Não informado pelo harness (`null`, `not_reported_by_harness`) |
| **Suficiência contextual** | `sufficient` |
| **Contexto ausente** | Nenhum |
| **Contexto desnecessário** | `frontend-design` e `verification-before-completion` entraram em `N1` sem match de tag. |
| **Retrabalho** | Sem retrabalho; passou na primeira tentativa. |

### Tarefa Real #10 — Testes de regressão da Migration SQLite (`v3 -> v4`)

| Campo | Valor |
| :--- | :--- |
| **Data** | 12 de dezembro de 2026 |
| **Projeto** | `context-cockpit` |
| **Etapa** | Testes de regressão da Migration SQLite (`stg_9f3e22f73786`) |
| **Versão do compilador** | `0.2.0` (intocado) |
| **Pacote aprovado** | `pkg_292ba6601366` (v1) |
| **Rota escolhida** | `focus` (`estimated_tokens = 1155` sob `budget_limit = 1200`) |
| **Skills avaliadas** | `test-driven-development` (`N2`, `directly_relevant`), `frontend-design` e `verification-before-completion` (`N2`, `included_for_coverage`), `security-audit-checklist` (`excluded_budget`). |
| **content_hash** | `sha256:c30363d98cf647845f802a397de7425bd1125067bc110ef089b6cc742ef10b89` |
| **compilation_fingerprint** | `sha256:98119aa423ea162552ed51d848036daf07b93a6de7e6cee8b5963e222bb1b42e` |
| **Tempo de preparação** | `1,5 min` |
| **Outcome ID** | `out_5933917615af` |
| **Harness** | `antigravity-ide` |
| **Resultado** | `success` |
| **Testes executados** | `pytest --cov=cockpit --cov-fail-under=80`: 68 passed (`93,62%` cobertura; `database.py` `98%`); `ruff check src tests`: `All checks passed!` |
| **actual_tokens** | Não informado pelo harness (`null`, `not_reported_by_harness`) |
| **Suficiência contextual** | `sufficient` |
| **Contexto ausente** | Nenhum |
| **Contexto desnecessário** | `frontend-design` e `verification-before-completion` entraram em `N2` por sobra de orçamento. |
| **Retrabalho** | Sem retrabalho; passou na primeira tentativa. |

---

## 10. Perguntas de Análise Pós-Coleta (Obrigatório antes do Marco 4)

Após completar as 10–15 tarefas reais, responder objetivamente com base nos dados coletados antes de abrir qualquer funcionalidade do Marco 4:

1. O Cockpit reduziu o tempo de preparação do contexto?
2. As rotas propostas pelo compilador foram úteis?
3. O orçamento de tokens ajudou a tomar decisões?
4. As pessoas entenderam por que determinados fatos e decisões foram selecionados?
5. O sistema deixou passar informações importantes?
6. A aprovação humana realmente acrescentou controle?
7. O pacote gerado foi suficiente para orientar o trabalho da IA?

### 10.1. Regra de Decisão Pré-Registrada para o Marco 4

> **Registrada em 12 de dezembro de 2026, antes da execução das Tarefas Reais #3 a #10**, para evitar viés de confirmação pós-coleta. A visão estratégica completa em discussão pós-Marco 3 está documentada em `docs/VISION_ROADMAP_POST_M3.md` (congelada até o fechamento desta avaliação).

Ao consolidar os dados das 10–15 tarefas reais, o primeiro corte do **Marco 4** será definido pela evidência dominante observada:

| Evidência dominante no Marco 3 | Decisão para o primeiro corte do Marco 4 |
| :--- | :--- |
| Tempo médio de preparação `> 3 min` **ou** `missing_context` recorrente (`> 15%`) / atrito de cadastro manual | Priorizar **Marco 4A — Bootstrap Determinístico de Contexto** (Project Intelligence read-only para 1–2 stacks + herança entre etapas). |
| Tempo de preparação `<= 3 min` e pacote suficiente (`>= 90%`), mas falta visibilidade objetiva de riscos e maturidade do repositório | Avaliar **Marco 4B — Evidence Engine + primeiros 5 critérios calibrados** (com perfil de aplicabilidade e avaliação ortogonal). |
| Comparação Foco vs. Cobertura não ajuda a decidir ou gera retrabalho sem ganho claro | **Simplificar e corrigir o núcleo** antes de expandir para novas capacidades (conforme `docs/PRODUCT_SPEC.md`, Seção 2.5). |

---

**Fonte:** `docs/PRODUCT_SPEC.md` seções 17 (Métricas de validação) e 18 (Marco 3 — Primeira utilização real).
