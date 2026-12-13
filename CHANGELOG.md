# Changelog

Todas as mudanças notáveis do **Cockpit de Contexto** (`context-cockpit`) são documentadas neste arquivo.

## [v0.4.2] — Em preparação (Hardening Local e Critérios do Marco 5)

### Corrigido e Endurecido
- **Validação estrita de `Origin` e CORS na API local:** middleware explícito e `CORSMiddleware` aceitam apenas origens locais nas portas `5173`, `8000` e a porta definida em `--port` (`COCKPIT_PORT`), além de requisições sem `Origin`; origens externas (com ou sem `Content-Type`) e outras portas locais recebem `403`.
- **Bloqueio estrito de `--host` não-local no CLI (`python -m cockpit`):** recusa qualquer bind fora de loopback (`127.0.0.1`, `localhost`, `::1`) com código de saída `2` (a API local não possui autenticação).
- **Leitura única de bytes e SHA-256 em `manifest_scanner.py`:** elimina janela de leitura dupla entre parsing e cálculo de hash de `pyproject.toml` e `package.json`.
- **Versão sincronizada para `0.4.2`:** alinhada entre `pyproject.toml`, `src/cockpit/__init__.py`, `frontend/package.json` e `SECURITY.md`.
- **Critérios pré-registrados do Marco 5 (`docs/PROPOSTA_MARCO_5.md`):** adicionados `benchmarks/marco-5/runs.json` (grupo *Sem Cockpit* + `rework_rounds` numérico), exigência de `task_succeeded` nos dois grupos, proteção contra piora cruzada de métricas e classificação explícita **`Inconclusivo`**.
- **Clareza no relatório do Marco 4A (`docs/evaluacao-marco-4a.md`):** métrica explicitamente descrita como *"promovidos sem edição com vínculo `SUPPORTS` (`unverified`)"*.

## [v0.4.1] — 2026-12-12 (Release Técnica do Marco 4A)

Primeira release técnica oficial, encerrando o **Marco 4A — Bootstrap Determinístico de Contexto** (`ADR-013`, `ADR-014`, `ADR-015`) com integridade transacional auditada, smoke suite validada em Windows e fluxo completo de adoção local.

### Adicionado
- **Descoberta de Contexto Read-only (Marco 4A):** scanner somente-leitura (`src/cockpit/ingestion/manifest_scanner.py`) para `pyproject.toml` e `package.json`, com proteção contra symlinks externos, exclusão de `.env` e filtro preventivo de segredos.
- **Inventário Separado e Revisão Humana Individual (`ADR-013` / `ADR-014`):** tabela `discovered_candidates` (Migrations `v5`–`v7`), painel `BootstrapReviewPanel.tsx` com fluxo **"pensar primeiro"** (`Ver sugestão` -> `Promover`, `Editar e promover` ou `Descartar`, sem botão *"Aprovar tudo"*) e cronômetro individual por candidato (`revealedAtById`).
- **Compilador `0.3.0`:** classificação de skills sem interseção com `stage.scope` em Tier 3 (`excluded_low_relevance`), preservando overrides manuais e compatibilidade de snapshots `0.1.0`/`0.2.0`.
- **Experiência de Entrada e Ciclo Contínuo:** Termo Inicial de Boas-Vindas (`OnboardingGuide.tsx`), painel **`Comece por aqui`** estilo VS Code + botão global **`Novo Projeto`** no cabeçalho, refresh automático do **`Mapa Vivo`** após promoção e cartão de **`Próximo passo do ciclo contínuo`** na aba **`Pacotes`**.
- **Inicialização em 1 comando e Saúde Comunitária:** `python -m cockpit --open` (`src/cockpit/__main__.py`), `CONTRIBUTING.md`, `CODE_OF_CONDUCT.md`, templates de Issue/PR e guia de backup/restauração SQLite no Windows (`README.md`).
- **Relatórios Oficiais:** `docs/evaluacao-marco-3.md` e `docs/evaluacao-marco-4a.md` (`5/5` = `100%` com evidência `SUPPORTS`, superando a meta `>= 80%` do `ADR-014`).
- **Proposta Fechada do Marco 5:** `docs/PROPOSTA_MARCO_5.md` com trilha congelada de benchmark e critérios objetivos de saída.

### Corrigido e Endurecido
- **Atomicidade Transacional Real:** `promote_candidate_atomic()` em `store.py` (todas as gravações da promoção em uma única transação SQLite) e migrações atômicas (`BEGIN IMMEDIATE` / `ROLLBACK`) em `database.py`, cobertas por testes de falha intermediária e rollback.
- **Segurança Local e CI:** `TrustedHostMiddleware`, detecção de segredos (`url_credentials` + todos os cadastros), validação Projeto↔Etapa, HTTP 404 em entidades inexistentes e menor privilégio por job em `.github/workflows/codeql.yml`.

### Evidências de Validação da Release (`v0.4.1`)
- **Backend:** `82 passed` (`pytest`), `ruff check src tests` limpo.
- **Frontend:** `27 passed` (`vitest`), `tsc && vite build` limpo.
- **Smoke Suite em Windows:** CLI `python -m cockpit --help`, seed `User Management API`, servidor HTTP real, frontend em `/`, compilação + aprovação de pacote, exportação Markdown/JSON e ciclo completo de backup/restauração SQLite — **7/7 passos aprovados sem bloqueadores**.
