# Protocolo Pré-Registrado — Experimento Empírico A/B da H1 (`h1-v1.4`)

## 1. Parâmetros Congelados
- **`protocol_version`:** `h1-v1.4`
- **`base_sha`:** `f7b71d94c670dc3b573e82058273bfbb2a4a41eb` (`main`)
- **Modelo congelado:** `openrouter/anthropic/claude-sonnet-5.6` (executado via `opencode v2.3.0`)
- **MCP:** explicitamente **desligado** em ambos os braços (`{"mcp": {}}` em `opencode.json` isolado por XDG)
- **Ordem alternada das 5 tarefas (10 execuções):**
  - `T1` (Simples — 1 arquivo): `Sem Cockpit` → `Com Cockpit`
  - `T2` (Multi-arquivo — 3 arquivos): `Com Cockpit` → `Sem Cockpit`
  - `T3` (Multi-arquivo — 3 arquivos): `Sem Cockpit` → `Com Cockpit`
  - `T4` (Multi-arquivo — 3 arquivos): `Com Cockpit` → `Sem Cockpit`
  - `T5` (Multi-arquivo — 2 arquivos): `Sem Cockpit` → `Com Cockpit`
- **Isolamento de workspace e banco:**
  - Cada execução roda em cópia limpa de `base_sha` extraída em `%TEMP%\h1-runs\T<1..5>-<com|sem>`.
  - No braço **Com Cockpit**, utiliza-se uma cópia descartável de `data/cockpit.db` dentro do diretório temporário da execução, compilando o pacote de contexto do projeto `prj_ced2e27d0084` (`context-cockpit`) sem jamais abrir para escrita o `data/cockpit.db` original.
  - Tempo total registrado inclui `human_sec + compile_sec + agent_sec`.

## 2. Definição de Métricas (Telemetria Real)
- **`tokens_source`:** obrigatório `PROVIDER_REPORTED` (parser fail-closed multi-step sobre todos os eventos `step_finish` do NDJSON).
- **Fórmula primária (`actual_tokens`):**
  `actual_tokens = input_uncached + cache_write + output + reasoning`
- **Campos paralelos obrigatórios em `benchmarks/h1/runs.json`:**
  `run_id`, `effective_order`, `run_status`, `scope_valid`, `cache_read`, `total_tokens_with_cache`, `cost_usd`, `step_count`, `rework_rounds`, `task_succeeded`, `missing_context`, `unnecessary_context`, `human_sec` (`null` se não medido explicitamente via `--human-sec`), `human_sec_measured`, `compile_sec`, `agent_sec`, `prompt_sha256`, `oracle_sha256`, `diff_sha256`, `cleanup_verified` e, no braço *Com Cockpit*, `db_copy_sha256`, `db_copy_bytes` e `db_copy_user_version`.
- **Teto de retrabalho:** máximo de **2 `rework_rounds`** por execução. O feedback entre rodadas contém exclusivamente a saída padronizada das falhas de `pytest`/`ruff`.
- **Fiscalização de escopo:** somente os arquivos listados em `TASK_SPECS[task_id]["targets"]` podem ser alterados pelo agente; qualquer modificação, criação ou remoção fora do escopo invalida a execução (`scope_valid = false`).

## 3. Regra de Veredito pela Mediana (`docs/PROPOSTA_MARCO_5.md:60-66`)
A avaliação exige **exatamente 10 execuções válidas** (5 pares completos `T1..T5`, sem duplicatas, sem omissões, com `tokens_source = "PROVIDER_REPORTED"`, `scope_valid = true` e `run_status = "completed"`). Primeiro calculam-se as diferenças pareadas dentro de cada tarefa (`tokens_diff = sem - com`, `rework_diff = sem - com`); em seguida aplicam-se os limiares pré-registrados sobre as medianas dos braços:
1. **`GANHO_REAL_COMPROVADO`:**
   - `task_succeeded = true` em todas as 10 execuções pareadas (sem piora na taxa de conclusão) **e**:
     - redução `>= 20%` na mediana de `actual_tokens` sem aumentar a mediana de `rework_rounds`, **ou**
     - redução `>= 30%` na mediana de `rework_rounds` sem aumentar a mediana de `actual_tokens`.
2. **`FALHA_HONESTA`:**
   - redução `< 10%` (incluindo qualquer aumento) na mediana de `actual_tokens` sem redução na mediana de `rework_rounds`, **ou**
   - piora na taxa de `task_succeeded` com Cockpit.
3. **`INCONCLUSIVO`:**
   - qualquer resultado intermediário (ex.: redução de `10%` a `19,9%` na mediana de `actual_tokens` sem redução `>= 30%` em `rework_rounds`, ou trade-off com melhora em uma métrica e piora na outra), ou amostra incompleta / telemetria indisponível / violação de escopo.

## 4. Emendas e Changelog
- **`h1-v1.1` (substituição do modelo congelado para `google/gemini-3.5-flash-lite`):**
  - `h1-v1` (`google/gemini-3.8-flash`) abortou tecnicamente na Rodada 1 (`T1`, `without_cockpit`) por `timeout_after_300s` após 3 passos (~100s/passo), sem executar `with_cockpit` (zero contaminação A/B).
  - Na sonda diagnóstica multi-step (~15k tokens de contexto em `%TEMP%`), `groq/openai/gpt-oss-120b` falhou com `Request too large`.
  - Na mesma sonda de 4 passos, `google/gemini-3.5-flash-lite` concluiu em `18,27s` (`retry_count=0`, `test_passed=True`, `tokens_in=21155`, `cache_read=35895`, `cost=$0.007696`).
- **`h1-v1.2` (higiene de infraestrutura no `runner.py`):** ignora artefatos efêmeros não rastreados (`.pytest_cache`, `.ruff_cache`, `__pycache__`, `*.pyc`, `data/cockpit.db*`) em `check_workspace_scope`, adiciona `PYTHONDONTWRITEBYTECODE=1`, limpeza `onexc` para read-only em `%TEMP%` e sanitização de caminhos Windows com barras escapadas/duplas.
- **`h1-v1.3` (hardening do runner e troca para OpenRouter pago `openrouter/anthropic/claude-sonnet-5.6`):**
  - Hardening do runner: passagem segura de prompt via `--file` + `--`, captura sanitizada de `stderr`/NDJSON com redaction de `sk-or-v1-*`, parada imediata em `process_error`/`timeout` sem inflar `rework_rounds` e allowlist estrita de provedor com suporte a `openrouter`.
  - Troca de provedor/modelo após erro explícito retornado pela API do Google no dry-check de `T1` (`limit: 250000, model: gemini-3.5-flash-lite, description: Generate content input tokens per minute limit exceeded on Free Tier`; volume acumulado observado de `330.535` tokens em 12 passos), antes de qualquer dado pareado válido da H1 (`runs: []`).
- **`h1-v1.4` (correção de `ContextCompiler`, isolamento de imports e telemetria fail-closed):**
  - A coleta `h1-v1.3` foi interrompida com 2 registros (`run_ff5c9ca603b2`, `run_7e43189a6d82`), `0` pares válidos e veredito `INCONCLUSIVO`, preservada em `benchmarks/h1/archive/runs_h1_v1_3_aborted.json`.
  - `_compile_cockpit_context()` corrigido para `ContextCompiler(repo).compile_route(stages[0].id, RouteType.FOCUS, 8000)` + `markdown_render` + validação de `ServiceStatus.OK`, com isolamento de `sys.path` e `sys.modules` (`cockpit.*`).
  - Telemetria inicializada em `UNAVAILABLE` para `tokens_source` e `cost_source` (classificação independente; custo explícito `0.0` permanece `PROVIDER_REPORTED`).
  - Estratégia de Stage determinística preservada (`list_stages(project_id)[0]`), registrando `selected_stage_id` e `selected_stage_title`; limitação metodológica: a primeira Stage histórica de `prj_ced2e27d0084` não garante relevância semântica idêntica para todas as tarefas `T1..T5`.
  - Distinção explícita: `base_sha` (`f7b71d94c670dc3b573e82058273bfbb2a4a41eb`) permanece o baseline congelado do código de produto, distinto do `HEAD` de integração em `main`.
  - `h1-v1.4` inicia amostra limpa (`runs: []`) sem reutilizar os registros arquivados de `h1-v1.3`.
