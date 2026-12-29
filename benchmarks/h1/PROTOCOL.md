# Protocolo Pré-Registrado — Experimento Empírico A/B da H1 (`h1-v1.5`)

## 1. Parâmetros Congelados
- **`protocol_version`:** `h1-v1.5`
- **`base_sha`:** `f7b71d94c670dc3b573e82058273bfbb2a4a41eb` (`main`)
- **Modelo congelado:** `openrouter/anthropic/claude-sonnet-5.6` (executado via `opencode v2.3.0`)
- **MCP:** explicitamente **desligado** em ambos os braços (`{"mcp": {}}` em `opencode.json` isolado por XDG)
- **Ordem alternada das 5 tarefas (10 execuções):**
  - `T1` (Simples — 1 arquivo): `Sem Cockpit` → `Com Cockpit`
  - `T2` (Multi-arquivo — 3 arquivos): `Com Cockpit` → `Sem Cockpit`
  - `T3` (Multi-arquivo — 3 arquivos): `Sem Cockpit` → `Com Cockpit`
  - `T4` (Multi-arquivo — 3 arquivos): `Com Cockpit` → `Sem Cockpit`
  - `T5` (Multi-arquivo — 2 arquivos): `Sem Cockpit` → `Com Cockpit`
- **Isolamento de workspace, compilador e banco (`seed_f7b71d94.py`):**
  - Cada execução roda em cópia limpa de `base_sha` extraída em `%TEMP%\h1-runs\T<1..5>-<com|sem>-<run_id>`.
  - No braço **Com Cockpit**, utiliza-se `benchmarks/h1/seed_f7b71d94.py` para construir um banco SQLite descartável e limpo em `%TEMP%` (sem jamais abrir ou copiar o `data/cockpit.db` pessoal do usuário) e compilar o pacote via **Context Engine v2 da `main`** (`ContextCompiler.compile_route`), garantindo ausência de ruído pessoal/UI, ausência de vazamento de soluções de `T1..T5` e preservação estrita do `sys.path` do agente.
  - O verificador (`_verify_workspace`) executa `pytest` e `ruff` com ambiente por *allowlist* estrita (zero chaves de API no env), cópia do `test_oracle.py` isolada fora de `workspace_dir` com verificação de SHA-256 antes/depois do `pytest`, e fiscalização de escopo antes e novamente após `_verify_workspace`.
  - Tempo total registrado inclui `human_sec + compile_sec + agent_sec`.

## 2. Proxy de Diagnóstico, Credencial e Orçamento
- **Proxy HTTP de diagnóstico obrigatório (`benchmarks/h1/diagnostic_proxy.py`):**
  - Toda execução sob `openrouter` passa por `DiagnosticOpenRouterProxy` em `127.0.0.1:0` (fora da TCB).
  - A credencial real permanece apenas no processo confiável (resolvida e validada via `_resolve_trusted_provider_credential` + `_validate_provider_credential_format` de `cockpit.services.opencode_adapter`); o subprocesso `opencode` recebe apenas chave placeholder e `baseURL` local.
  - Qualquer divergência na conciliação 1:1 entre o tráfego HTTP bruto do proxy (`usage`, status HTTP 200, single-flight `max_concurrent_requests <= 1`, `parse_errors == ()`) e o NDJSON `step_finish` (`input == prompt_tokens - cached_tokens - cache_write_tokens`, `output == completion_tokens - reasoning_tokens`, `reasoning == reasoning_tokens`, `cache.read == cached_tokens`, `cache.write == cache_write_tokens`, `abs(cost - usage.cost) <= 1e-9`) marca `telemetry_reconciled = false` e força o veredito para `INCONCLUSIVO` (`telemetry_mismatch`).
- **Higiene operacional de credencial e piloto:**
  - Usar chave OpenRouter descartável com teto de **US$ 5,00** e sem outras credenciais legíveis no host (incluindo `opencode.db`) ou sob usuário Windows dedicado/VM durante a campanha LIVE.
  - Piloto de calibração obrigatório com `T1` A/B (`teto de US$ 0,80`) antes da campanha completa `T2..T5`.
- **Travamento de orçamento, piloto `T1` e cooldown:**
  - `max_cost_per_run = US$ 0,60` e `max_total_cost = US$ 5,00` (no runner e no proxy via `HTTP 402`) atuam como **circuit breakers pré-requisição** contabilizando sempre o maior valor entre NDJSON e custo observado pelo proxy (`max(cost_usd, proxy_cost_usd)`). O **teto financeiro rígido** contra uma requisição individual em voo é garantido no provedor pela chave OpenRouter descartável com limite de `US$ 5,00`.
  - Trava programática do piloto `T1`: qualquer execução de `T2..T5` é bloqueada (`run_status = "pilot_gate_blocked"`) até que o par completo `("T1", "without_cockpit")` e `("T1", "with_cockpit")` esteja validado em `runs.json` (`protocol_version = "h1-v1.5"`, `base_sha = BASE_SHA`, `model = FROZEN_MODEL`, `run_status = "completed"`, `scope_valid = true`, `tokens_source = "PROVIDER_REPORTED"`, `telemetry_reconciled = true`) com custo efetivo do par `<= US$ 0,80` (`T1_PILOT_MAX_COST_USD`).
  - Pausa inter-execução efetiva `>= 360s` aplicada por `_enforce_inter_run_cooldown` (`INTER_RUN_COOLDOWN_SECONDS = 360`).
- **Proteção contra travamento de processo:**
  - `stdin=subprocess.DEVNULL`, `encoding="utf-8", errors="replace"`, `--title f"h1-{task_id}-{arm}-r{round_idx}"`, detecção JSON estrutural de `step_finish` com `part.reason == "stop"`, período de graça `POST_STOP_GRACE_SECONDS = 10.0` e encerramento completo da árvore de processos (`taskkill /F /T /PID` no Windows; `os.killpg` em POSIX) sem jamais falsificar `returncode = 0` (`run_status = "post_stop_hang"` ou `"timeout"`).

## 3. Definição de Métricas (Telemetria Real e Sensibilidade)
- **`tokens_source`:** obrigatório `PROVIDER_REPORTED` e `telemetry_reconciled = true` (parser fail-closed multi-step sobre todos os eventos `step_finish` do NDJSON, exigindo `sessionID` obrigatório e único em todo `step_start`/`step_finish`, `part.id` obrigatório e sem duplicatas via `Counter` em todo `step_finish`, `step_start_count == step_finish_count` quando houver `step_start`, e ausência de eventos `type == "error"`).
- **Fórmula primária (`actual_tokens`):**
  `actual_tokens = input_uncached + cache_write + output + reasoning`
- **Análise de sensibilidade obrigatória (`total_tokens_with_cache`):**
  `total_tokens_with_cache = actual_tokens + cache_read`, reportada em paralelo via `median_total_tokens_with_cache_without`, `median_total_tokens_with_cache_with`, `total_tokens_with_cache_reduction_pct` e `median_paired_total_with_cache_diff`.
- **Campos paralelos obrigatórios em `benchmarks/h1/runs.json`:**
  `run_id`, `protocol_version`, `effective_order`, `run_status`, `scope_valid`, `telemetry_reconciled`, `telemetry_reconciliation_errors`, `proxy_summary`, `proxy_summaries`, `post_stop_hang`, `inter_run_cooldown_sec`, `observed_cooldown_sec`, `cache_read`, `total_tokens_with_cache`, `cost_usd`, `proxy_cost_usd`, `effective_cost_usd`, `step_count`, `rework_rounds`, `task_succeeded`, `missing_context`, `unnecessary_context`, `human_sec`, `human_sec_measured`, `compile_sec`, `agent_sec`, `prompt_sha256`, `oracle_sha256`, `diff_sha256`, `cleanup_verified`, `seed_version`, `compiled_context_sha256`, `compiled_estimated_tokens`, `compiled_item_count`, `db_copy_sha256`, `db_copy_bytes` e `db_copy_user_version`.
- **Teto de retrabalho:** máximo de **2 `rework_rounds`** por execução. O feedback entre rodadas contém exclusivamente a saída padronizada das falhas de `pytest`/`ruff`.
- **Fiscalização de escopo:** somente os arquivos listados em `TASK_SPECS[task_id]["targets"]` podem ser alterados pelo agente; qualquer modificação, criação ou remoção fora do escopo (antes ou após `_verify_workspace`) invalida a execução (`scope_valid = false`).

## 4. Regra de Veredito pela Mediana (`docs/PROPOSTA_MARCO_5.md:60-66`)
- **Separação de `startup_error` sem retry automático:** registros com `run_status = "startup_error"` só são separados em `excluded_startup_errors` quando `step_count == 0`, `actual_tokens is None`, `cost_usd in (None, 0.0)` e `proxy_cost_usd in (None, 0.0)`; qualquer `startup_error` com consumo parcial força o veredito para `INCONCLUSIVO`.
- **Proibição de parada antecipada:** é estritamente proibido encerrar a campanha antes dos 5 pares completos por resultado intermediário favorável.
- **Avaliação:** exige **exatamente 10 execuções válidas** (5 pares completos `T1..T5`, sem duplicatas, sem omissões, com `protocol_version = "h1-v1.5"`, `base_sha = BASE_SHA`, `model = FROZEN_MODEL`, `tokens_source = "PROVIDER_REPORTED"`, `telemetry_reconciled = true`, `scope_valid = true` e `run_status = "completed"`):
  1. **`GANHO_REAL_COMPROVADO`:** `task_succeeded = true` em todas as 10 execuções pareadas **e** (redução `>= 20%` na mediana de `actual_tokens` sem aumentar `rework_rounds`, **ou** redução `>= 30%` na mediana de `rework_rounds` sem aumentar `actual_tokens`).
  2. **`FALHA_HONESTA`:** redução `< 10%` na mediana de `actual_tokens` sem redução na mediana de `rework_rounds`, **ou** piora na taxa de `task_succeeded` com Cockpit.
  3. **`INCONCLUSIVO`:** resultado intermediário, trade-off entre métricas, amostra incompleta, divergência de proxy/telemetria (`telemetry_mismatch`) ou violação de escopo.

## 5. Emendas e Changelog
- **`h1-v1.1`:** substituição do modelo congelado para `google/gemini-3.5-flash-lite` após timeout de `google/gemini-3.8-flash` e `Request too large` de `groq/openai/gpt-oss-120b`.
- **`h1-v1.2`:** higiene de infraestrutura no `runner.py` (artefatos efêmeros, `PYTHONDONTWRITEBYTECODE=1`, limpeza `onexc`, sanitização de caminhos Windows).
- **`h1-v1.3`:** passagem via `--file` + `--`, sanitização de chaves e troca para `openrouter/anthropic/claude-sonnet-5.6` após limite TPM do Google Free Tier.
- **`h1-v1.5` (substitui `h1-v1.3` e a PR `#70` bloqueada):**
  - Integra `seed_f7b71d94.py` + Context Engine v2 da `main` em substituição ao `data/cockpit.db` pessoal e ao compilador obsoleto de `f7b71d94`;
  - Adiciona `DiagnosticOpenRouterProxy` com conciliação 1:1 fail-closed contra o NDJSON multi-step (baseada na fórmula validada 3/3 em loopback com o binário real `opencode v2.3.0`, com generalização ao Sonnet na OpenRouter real a ser verificada empiricamente no piloto `T1`: `input == prompt_tokens - cached_tokens - cache_write_tokens` e `output == completion_tokens - reasoning_tokens`);
  - Isola o verificador `_verify_workspace` (env por allowlist, `test_oracle.py` fora do workspace com checagem SHA-256, checagem pós-verify de escopo), elimina duplicação de parser de credenciais reutilizando `opencode_adapter.py`, implementa tree-kill + detecção estrutural de `post_stop_hang`, aplica circuit breakers pré-requisição de orçamento (`$0,60`/run, `$5,00` total, contabilizando `max(cost_usd, proxy_cost_usd)`) e trava programática do piloto T1 (`$0,80`) e cooldown de `360s`, adiciona análise de sensibilidade em `total_tokens_with_cache` e incorpora controle duplo automatizado em `T1..T5` na suíte do CI;
  - Corrige 3 defeitos pré-existentes de contrato descobertos pelo controle duplo automatizado nos oráculos/prompts de `T1`, `T2` e `T5` (com `runs: []`, antes de qualquer execução paga): `T1/test_oracle.py` (`Stage.scope` como `list[str]`), `T2/test_oracle.py` (`AttemptOutcomeStatus.PROPOSAL_VALID` / `ADAPTER_ERROR`) e `T5/test_oracle.py` + `T5/prompt.md` (campos reais de `PlannedStepSpec`: `step_key`, `objective`, `allowed_write_paths`, `acceptance_criteria`).
