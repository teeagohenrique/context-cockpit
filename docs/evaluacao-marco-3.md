# Relatório de Avaliação — Marco 3

**Repositório:** `teeagohenrique/context-cockpit`  
**Branch:** `main`  
**Data:** 12 de dezembro de 2026  
**Status:** Concluído (10 tarefas reais executadas, consolidadas e analisadas sob `COMPILER_VERSION = "0.2.0"`)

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

| Métrica | Como coletar | Valor alvo (pré-registrado) | Real (consolidado `data/cockpit.db`, 10 tarefas) |
|---------|--------------|-----------------------------|--------------------------------------------------|
| Tokens estimados do pacote | `estimated_tokens` do pacote aprovado | <= 1.200 tok/tarefa (média) | **692,5 tok** (11 pacotes aprovados; meta atendida) |
| Tokens reais informados | `actual_tokens` do outcome | Redução >= 15% vs baseline sem Cockpit | **Não verificável** (`0/10` medições; harness `antigravity-ide` não reporta `actual_tokens`) |
| Tempo humano de preparação | Cronometrado pelo desenvolvedor (min) | <= 3 min por tarefa | **1,75 min** (média sobre as 8 tarefas cronometradas #3–#10; meta atendida) |
| Número de ajustes manuais | Overrides aplicados na Sala de Decisão | <= 2 overrides/tarefa | **0** (`0` overrides em 11 pacotes; meta atendida) |

### 5.2 Suficiência (metas pré-registradas)

| Métrica | Como coletar | Valor alvo (pré-registrado) | Real (consolidado `data/cockpit.db`, 10 tarefas) |
|---------|--------------|-----------------------------|--------------------------------------------------|
| Tarefa concluída | `result == success` ou `partial` | >= 90% | **100% (10/10 `success`)** |
| Critérios de pronto cumpridos | Verificar `done_criteria` da etapa | >= 90% das tarefas | **100% (10/10)** |
| Testes aprovados | `tests_summary` do outcome | 100% sem regressão | **100% (68 pytest `93,62%` cov; 20 Vitest; build `0` warnings)** |
| Taxa de suficiência contextual | `sufficient / assessed` (Migration `v4`) | Observacional | **100,0% (9/9 avaliadas; 1 histórica `not_assessed`)** |
| Informação ausente recuperada depois | Campo `missing_context` não vazio | <= 15% das tarefas | **0% (0/10)** |
| Retrabalho por contexto insuficiente | Campo `rework_notes` menciona contexto | <= 10% das tarefas | **0% (0/10)** |
| Conteúdo desnecessário | Campo `unnecessary_context` não vazio | <= 20% das tarefas | **60% (6/10 — acima da meta)** — skills sem match de tag entraram em Tier 2 (#5–#10) |

### 5.3 Governança (metas pré-registradas)

| Métrica | Como coletar | Valor alvo (pré-registrado) | Real (consolidado `data/cockpit.db`) |
|---------|--------------|-----------------------------|--------------------------------------|
| Itens com origem conhecida | Evidências vinculadas (`source_type != manual_note`) | >= 80% | **0% no projeto `context-cockpit` (`0` evidências para `21` itens)** — abaixo da meta; atrito de cadastro manual |
| Itens em revisão | `lifecycle_state == review_required` | 0 obrigatórios aprovados sem revisão | **0** (meta atendida) |
| Conflitos detectados | `contradicts` em `context_relations` | 100% bloqueados antes de aprovar | **100%** (validado em suíte + bloqueios ativos) |
| Conflitos resolvidos | Conflitos com resolução documentada | 100% | **100% (`0` conflitos abertos)** |
| Decisões ligadas a evidências | `context_item_evidence` com `decision_id` | >= 70% | **0% (`0/13` decisões no `context-cockpit`)** — abaixo da meta; reforça necessidade de Bootstrap automático |
| Pacotes reproduzidos | Mesmo `content_hash` em recompilação idêntica | 100% (Sim) | **100% (Sim)** |
| Overrides humanos | `overrides` não vazio no package | 100% registrados no snapshot | **100% (`0` overrides aplicados)** |

---

## 6. Critérios de aceitação (Marco 3 considerado concluído)

- [x] O cenário `User Management API` está populado via `seed.py`.
- [x] Pelo menos 10 tarefas reais foram executadas com harness (10 tarefas reais em dogfooding no `context-cockpit`, onde há código e suítes executáveis).
- [x] Cada tarefa tem um `Outcome` registrado (separando `estimated_tokens` de `actual_tokens`).
- [x] Todas as 5 telas do MVP foram utilizadas (Visão, Mapa Vivo, Sala de Decisão, Pacote Aprovado, Resultado) — e todas as 5 telas possuem testes Vitest dedicados.
- [x] Pelo menos um pacote foi aprovado via Sala de Decisão com mini-ADR (justificativa preenchida).
- [x] Pelo menos um diff foi gerado entre duas versões de pacote na mesma etapa (`pkg_7da67fc6e8b2` → `pkg_09370fbfb3ed` na Tarefa Real #3).
- [x] Este relatório de avaliação está preenchido com dados reais.
- [ ] Comparação com baseline habitual foi documentada — **baseline não medido** (não houve medição quantitativa sem o Cockpit nesta rodada; limitações de `actual_tokens`, `unnecessary_context` e `evidence` registradas de forma transparente).

---

## 7. Relatório executivo (consolidado — 12/12/2026)

### Resumo
Foram executadas **10 tarefas reais** em dogfooding contínuo no repositório `context-cockpit` usando o Cockpit de Contexto sob `COMPILER_VERSION = "0.2.0"` congelado (enquanto `User Management API` permaneceu populado em `data/cockpit.db` para demonstração e testes de integração).

### Eficiência
- Tokens estimados médios por pacote: **692,5 tokens** (11 pacotes aprovados; meta `<= 1.200 tok`).
- Tokens reais médios informados pelo harness: **não verificável (`null`)** — o harness `antigravity-ide` não expõe telemetria de consumo real.
- Diferença (estimado vs real): **não mensurável nesta rodada** (preservando o princípio de não inventar medições).
- Tempo médio de preparação por tarefa: **1,75 minutos** (8 tarefas cronometradas #3–#10; meta `<= 3 min`).
- Ajustes manuais médios por tarefa: **0 overrides**.

### Suficiência
- Taxa de conclusão das tarefas: **100% (10/10 `success`)**.
- Critérios de pronto cumpridos: **10 de 10 tarefas**.
- Taxa de suficiência contextual (avaliadas): **100% (9/9 `sufficient`; 1 histórica `not_assessed`)**.
- Informação ausente recuperada depois: **0 tarefas**.
- Conteúdo desnecessário identificado: **6 tarefas (`60%`)** — todas após habilitar 4 skills no projeto (#5–#10), revelando que skills sem match de tag entram em Tier 2 no compilador `0.2.0`.
- Retrabalho atribuído a contexto insuficiente: **0 tarefas**.

### Governança
- Proporção de itens com evidência vinculada (`context-cockpit`): **0% (`0` evidências para `21` itens)** — principal lacuna de atrito manual identificada.
- Conflitos detectados/resolvidos: **0 abertos (`100%` bloqueados por design)**.
- Decisões ligadas a evidências: **0 de 13** (mesma causa raiz do cadastro manual de evidências).
- Pacotes reproduzidos com mesmo hash: **11 de 11 (`100%`)**.
- Overrides humanos aplicados: **0**.

### Conclusão
O Cockpit **manteve baixo o esforço de preparação (`1,75 min/tarefa`) e entregou `100%` de suficiência contextual** sem regressão (suíte cresceu de 54 → 68 testes Python com `93,62%` de cobertura e de 15 → 20 testes Vitest). Entretanto, a coleta real revelou **duas lacunas objetivas** que o baseline habitual não exporia: (1) **atrito alto para cadastrar evidências manualmente** (`0%` de evidências vinculadas no uso diário) e (2) **classificação permissiva de skills sem match de tag** no compilador `0.2.0` (`60%` de `unnecessary_context` nas tarefas com skills ativas).

---

## 8. Checklist de conclusão

- [x] `pip install -e ".[api,dev]"` executado com sucesso
- [x] `python examples/user-management-api/seed.py` populou o banco (1 projeto, 1 etapa, 9 itens, 3 decisões, 5 skills, 2 evidências)
- [x] Frontend buildado (`cd frontend && npm ci && npm run build`)
- [x] API rodando em `http://127.0.0.1:8000`
- [x] Pelo menos 10 Outcomes registrados (10 outcomes no projeto `context-cockpit`)
- [x] Pelo menos 1 Package aprovado com mini-ADR (11 pacotes aprovados com justificativa)
- [x] Pelo menos 1 Diff gerado entre versões de pacote (`pkg_7da67fc6e8b2` → `pkg_09370fbfb3ed`)
- [x] Métricas de Eficiência, Suficiência e Governança preenchidas
- [x] Relatório executivo preenchido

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

## 10. Perguntas de Análise Pós-Coleta (Respondidas com base nos dados reais — 12/12/2026)

1. **O Cockpit reduziu o tempo de preparação do contexto?**  
   **Parcialmente.** O preparo programático/focado ficou rápido (`1,75 min/tarefa`, abaixo da meta de `3 min`), mas o teste exploratório manual na UI e o índice de `0%` de evidências vinculadas mostraram que cadastrar fatos, evidências e hashes manualmente ainda impõe atrito real no fluxo humano diário.
2. **As rotas propostas pelo compilador foram úteis?**  
   **Sim, com um ajuste necessário identificado.** A diferença entre `focus` e `coverage` ficou nítida quando skills entraram no jogo (ex.: Tarefa #5: `705 tok` em `coverage` vs `1183 tok` em `focus`, economizando `478 tok` via rebaixamento `N2 → N1`). Porém, na `0.2.0`, skills sem match de tag entram como Tier 2 em vez de Tier 3, gerando `60%` de `unnecessary_context` — ajuste direto para uma futura `0.3.0`.
3. **O orçamento de tokens ajudou a tomar decisões?**  
   **Sim para controle do pacote (`692,5 tok` de média sob teto de `1200`), mas ainda incompleto para custo total.** Como o harness utilizado não reporta `actual_tokens`, o orçamento protegeu o tamanho do artefato exportado, mas ainda não permitiu medir economia percentual real no turno do LLM.
4. **As pessoas entenderam por que determinados fatos e decisões foram selecionados?**  
   **Melhorou após o teste ao vivo, mas exigiu ajuste explícito de UX.** O teste exploratório revelou confusão entre *Situação* (`lifecycle_state`) e *Conferência* (`verification_state`) e falta de explicação dos indicadores — corrigidos no commit `84848da`/`7c02359`. Ainda falta uma linha do tempo sequencial clara de etapas e decisões.
5. **O sistema deixou passar informações importantes?**  
   **Não na compilação (`0/10` de `missing_context`), mas sim na segurança de entrada antes da Tarefa #9.** O compilador preservou `100%` dos fatos obrigatórios, porém a auditoria externa revelou que segredos podiam ser salvos em Projeto/Etapa/Decisão/Outcome e que faltava validação de pertencimento Projeto↔Etapa — ambos corrigidos na Tarefa #9 (`6ed8e97`).
6. **A aprovação humana realmente acrescentou controle?**  
   **Sim.** O fluxo de snapshot imutável, `compilation_fingerprint`, `Idempotency-Key` e mini-ADR garantiu rastreabilidade total (`11/11` hashes reproduzíveis) e permitiu comparar versões (`diff v1 → v2` na Tarefa #3).
7. **O pacote gerado foi suficiente para orientar o trabalho da IA?**  
   **Sim (`100%` de suficiência nas 9 tarefas avaliadas e `10/10` de conclusão sem regressão).**

### 10.1. Regra de Decisão Pré-Registrada para o Marco 4 — Resultado Aplicado

> **Registrada em 12 de dezembro de 2026, antes da execução das Tarefas Reais #3 a #10**, para evitar viés de confirmação pós-coleta. A visão estratégica completa em discussão pós-Marco 3 está documentada em `docs/VISION_ROADMAP_POST_M3.md`.

| Evidência dominante no Marco 3 | Decisão para o primeiro corte do Marco 4 |
| :--- | :--- |
| Tempo médio de preparação `> 3 min` **ou** `missing_context` recorrente (`> 15%`) / **atrito de cadastro manual** | Priorizar **Marco 4A — Bootstrap Determinístico de Contexto** (Project Intelligence read-only para 1–2 stacks + herança entre etapas). |
| Tempo de preparação `<= 3 min` e pacote suficiente (`>= 90%`), mas falta visibilidade objetiva de riscos e maturidade do repositório | Avaliar **Marco 4B — Evidence Engine + primeiros 5 critérios calibrados** (com perfil de aplicabilidade e avaliação ortogonal). |
| Comparação Foco vs. Cobertura não ajuda a decidir ou gera retrabalho sem ganho claro | **Simplificar e corrigir o núcleo** antes de expandir para novas capacidades (conforme `docs/PRODUCT_SPEC.md`, Seção 2.5). |

**Decisão objetiva derivada dos dados (12/12/2026):**
1. **Calibração pontual do compilador (`0.2.0 → 0.3.0`) como pré-passo enxuto:** classificar skills habilitadas sem interseção de tag com `stage.scope` em `Tier 3` (`excluded_low_relevance`), atacando diretamente os `60%` de `unnecessary_context` observados nas Tarefas #5–#10.
2. **Abrir o Marco 4 pelo corte 4A — Bootstrap Determinístico de Contexto (Project Intelligence read-only para Python + TypeScript/JS + Grafo Estrutural separado + vínculo automático de `evidence` com SHA-256 + herança entre etapas):** diretamente justificado pela lacuna de **`0%` de evidências vinculadas** no dogfooding diário e pelo atrito manual observado no teste ao vivo.
3. **Formalizar antes de codificar o Marco 4:** revisar `docs/PRODUCT_SPEC.md` (Seções 3.2, 18 e 23) e registrar os novos ADRs listados na Seção 6 de `docs/VISION_ROADMAP_POST_M3.md` (dois grafos separados, fronteira read-only e exclusão de DORA no escopo local inicial).

---

**Fonte:** `docs/PRODUCT_SPEC.md` seções 17 (Métricas de validação) e 18 (Marco 3 — Primeira utilização real).
