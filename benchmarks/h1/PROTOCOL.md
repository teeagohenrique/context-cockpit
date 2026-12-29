# Protocolo Pré-Registrado — Experimento Empírico A/B da H1 (`h1-v1.6`)

## 1. Parâmetros Congelados
- **`protocol_version`:** `h1-v1.6`
- **`base_sha`:** `f7b71d94c670dc3b573e82058273bfbb2a4a41eb` (`main`)
- **Modelo congelado:** `openrouter/anthropic/claude-sonnet-5.6` (executado via `opencode v2.3.0`)
- **MCP:** explicitamente **desligado** em ambos os braços (`{"mcp": {}}` em `opencode.json` isolado por XDG)
- **Ordem alternada das 5 tarefas (10 execuções):**
  - `T1` (Simples — 1 arquivo): `Sem Cockpit` → `Com Cockpit`
  - `T2` (Multi-arquivo — 3 arquivos): `Com Cockpit` → `Sem Cockpit`
  - `T3` (Multi-arquivo — 3 arquivos): `Sem Cockpit` → `Com Cockpit`
  - `T4` (Multi-arquivo — 3 arquivos): `Com Cockpit` → `Sem Cockpit`
  - `T5` (Multi-arquivo — 2 arquivos): `Sem Cockpit` → `Com Cockpit`
- **Arquivo de resultados da campanha `h1-v1.6`:** `benchmarks/h1/runs_v1_6.json` (`default` de `--runs-file`). O arquivo legado `benchmarks/h1/runs.json` foi aposentado e substituído por `benchmarks/h1/runs_v1_5.json` (arquivo imutável da `v1.5`) e `benchmarks/h1/runs_v1_6.json` (registro ativo da `v1.6`).
- **Isolamento de workspace, compilador e banco (`seed_f7b71d94.py`):**
  - Cada execução roda em cópia limpa de `base_sha` extraída em `%TEMP%\h1-runs\T<1..5>-<com|sem>-<run_id>`.
  - No braço **Com Cockpit**, utiliza-se `benchmarks/h1/seed_f7b71d94.py` (`seed_version = "f7b71d94-clean-v1"`) para construir um banco SQLite descartável e limpo em `%TEMP%` (sem jamais abrir ou copiar o `data/cockpit.db` pessoal do usuário) e compilar o pacote via **Context Engine v2 da `main`** (`ContextCompiler.compile_route`), garantindo ausência de ruído pessoal/UI, ausência de vazamento de soluções de `T1..T5` e preservação estrita do `sys.path` do agente.
  - Observações transparentes e limitações conhecidas do seed congelado (`f7b71d94-clean-v1`): o seed extrai apenas manifestos de `pyproject.toml` e fatos/decisões globais dos 9 ADRs reais de `f7b71d94`, sem menções diretas às tarefas ou dicas de implementação, mas possui duas limitações conhecidas registradas sem alteração retroativa do seed: (a) `ctx_seed_codebase_map` lista os pacotes principais que coincidem com as áreas de `T1..T5`, e (b) `ctx_seed_fail_closed` gera tensão nominal com `"(x or 0)"` em `T2` visível apenas no braço `Com Cockpit`.
  - O verificador (`_verify_workspace`) executa `pytest` (timeout `600s`) e `ruff` (timeout `60s`) com encerramento garantido da árvore de processos em timeout, ambiente por *allowlist* estrita (zero chaves de API no env, `APPDATA`, `LOCALAPPDATA` e `PSModuleAnalysisCachePath` isolados em `verifier_dir`), cópia do `test_oracle.py` isolada fora de `workspace_dir` com verificação de SHA-256 antes/depois do `pytest`, e fiscalização de escopo antes e novamente após `_verify_workspace`.
  - Tempo total registrado inclui `human_sec + compile_sec + agent_sec`.

## 2. Proxy de Diagnóstico, Credencial e Orçamento
- **Proxy HTTP de diagnóstico obrigatório (`benchmarks/h1/diagnostic_proxy.py`):**
  - Toda execução sob `openrouter` passa por `DiagnosticOpenRouterProxy` em `127.0.0.1:0` (fora da TCB).
  - A credencial real permanece apenas no processo confiável (resolvida e validada via `_resolve_trusted_provider_credential` + `_validate_provider_credential_format` de `cockpit.services.opencode_adapter`); o subprocesso `opencode` recebe apenas chave placeholder e `baseURL` local.
  - Qualquer divergência na conciliação 1:1 entre o tráfego HTTP bruto do proxy (`usage`, status HTTP 200, single-flight `max_concurrent_requests <= 1`, `parse_errors == ()`) e o NDJSON `step_finish` (`input == prompt_tokens - cached_tokens - cache_write_tokens`, `output == completion_tokens - reasoning_tokens`, `reasoning == reasoning_tokens`, `cache.read == cached_tokens`, `cache.write == cache_write_tokens`, `abs(cost - usage.cost) <= 1e-9`) marca `telemetry_reconciled = false` e força o veredito para `INCONCLUSIVO` (`telemetry_mismatch`).
- **Higiene operacional de credencial e piloto:**
  - Usar chave OpenRouter descartável com teto externo de **US$ 3,50** (`US$ 0,279` acumulados anteriormente) e sem outras credenciais legíveis no host (incluindo `opencode.db`) ou sob usuário Windows dedicado/VM durante a campanha LIVE.
  - O limite externo da chave OpenRouter é configuração operacional do usuário no painel do provedor, **não verificável programaticamente pelo runner**; o teto local é reforçado apenas pelo circuit breaker pré-requisição (`MAX_TOTAL_COST_USD = 3.00`) e pelo teto de proxy por execução (`MAX_COST_PER_RUN_USD = 0.60`).
  - Piloto de calibração obrigatório com `T1` A/B (`teto de US$ 0,80`) antes da campanha completa `T2..T5` na `h1-v1.6`.
- **Travamento de orçamento, piloto `T1`, ordem e cooldown:**
  - `max_cost_per_run = US$ 0,60` e `max_total_cost = US$ 3,00` (configurado abaixo do teto externo da chave OpenRouter de `US$ 3,50` com `US$ 0,279` acumulados anteriormente). Atuam como **circuit breakers pré-requisição** contabilizando `max(cost_usd, proxy_cost_usd)`.
  - Travas pré-gasto sem poluição de `runs_v1_6.json`: a CLI recusa com código de saída `1` e **não persiste** registro em `runs_v1_6.json` quando houver `duplicate_run`, `order_violation` (tentativa de executar o 2º braço de `TASK_SPECS[task_id]["order"]` antes do 1º braço válido), `pilot_gate_blocked` ou `budget_cap_reached` pré-execução.
  - Pausa inter-execução efetiva `>= 360s` aplicada por `_enforce_inter_run_cooldown` (`INTER_RUN_COOLDOWN_SECONDS = 360`), medindo o tempo real decorrido após o sono.
- **Proteção contra travamento de processo, cache PowerShell e logs diagnósticos:**
  - `DEFAULT_TIMEOUT_SECONDS = 900` (ampliado de `300s` após o timeout em `T2` na `v1.5`).
  - `stdin=subprocess.DEVNULL`, `encoding="utf-8", errors="replace"`, `--title f"h1-{task_id}-{arm}-r{round_idx}"`, detecção JSON estrutural de `step_finish` com `part.reason == "stop"`, período de graça `POST_STOP_GRACE_SECONDS = 10.0` e encerramento completo da árvore de processos (`taskkill /F /T /PID` no Windows; `os.killpg` em POSIX) sem jamais falsificar `returncode = 0` (`run_status = "post_stop_hang"` ou `"timeout"`).
  - Ambiente Windows em `_run_opencode_agent`: cria `xdg_dir/AppData/Local` e `xdg_dir/AppData/Roaming` e define explicitamente `APPDATA`, `LOCALAPPDATA` e `PSModuleAnalysisCachePath` em `xdg_dir/localappdata/ps_module_analysis_cache` (fora de `workspace_dir`). Esse isolamento é uma mitigação defensiva documentada pela Microsoft para o cache de módulos PowerShell, cuja causa exata do ocorrido em `run_029235b2bab8` não foi reproduzida em isolamento no sandbox.
  - Precedência de status: se `proc.status != "completed"`, preserva `proc.status` como `run_status` (nunca sobrescrevendo `timeout` por `scope_violation`), registrando eventual violação de escopo em `scope_valid`/`unauthorized_files`/`error_detail`.
  - Logs diagnósticos sanitizados por rodada salvos em `%TEMP%/h1-diagnostics/<run_id>/` (`round_<idx>.ndjson` com `elapsed_sec`, `ts` e `raw` sanitizado; `round_<idx>.stderr.txt`), gravando em `runs_v1_6.json` apenas `diagnostic_dir_name` e `diagnostic_logs_saved` (zero caminhos pessoais).

## 3. Definição de Métricas (Telemetria Real e Sensibilidade)
- **`tokens_source`:** obrigatório `PROVIDER_REPORTED` e `telemetry_reconciled = true` (parser fail-closed multi-step sobre todos os eventos `step_finish` do NDJSON, exigindo `sessionID` obrigatório e único em todo `step_start`/`step_finish`, `part.id` obrigatório e sem duplicatas via `Counter` em todo `step_finish`, `step_start_count == step_finish_count` quando houver `step_start`, e ausência de eventos `type == "error"`).
- **Fórmula primária (`actual_tokens`):**
  `actual_tokens = input_uncached + cache_write + output + reasoning`
- **Análise de sensibilidade obrigatória (`total_tokens_with_cache`):**
  `total_tokens_with_cache = actual_tokens + cache_read`, reportada em paralelo via `median_total_tokens_with_cache_without`, `median_total_tokens_with_cache_with`, `total_tokens_with_cache_reduction_pct` e `median_paired_total_with_cache_diff`.
- **Campos paralelos obrigatórios em `benchmarks/h1/runs_v1_6.json`:**
  `run_id`, `protocol_version`, `effective_order`, `run_status`, `scope_valid`, `telemetry_reconciled`, `telemetry_reconciliation_errors`, `proxy_summary`, `proxy_summaries`, `post_stop_hang`, `inter_run_cooldown_sec`, `observed_cooldown_sec`, `cache_read`, `total_tokens_with_cache`, `cost_usd`, `proxy_cost_usd`, `effective_cost_usd`, `step_count`, `rework_rounds`, `task_succeeded`, `missing_context`, `unnecessary_context`, `human_sec`, `human_sec_measured`, `compile_sec`, `agent_sec`, `prompt_sha256` (normalizado LF), `oracle_sha256` (normalizado LF), `diff_sha256`, `cleanup_verified`, `diagnostic_dir_name`, `diagnostic_logs_saved`, `seed_version`, `compiled_context_sha256`, `compiled_estimated_tokens`, `compiled_item_count`, `db_copy_sha256`, `db_copy_bytes` e `db_copy_user_version`.
- **Teto de retrabalho:** máximo de **2 `rework_rounds`** por execução. O feedback entre rodadas contém exclusivamente a saída padronizada das falhas de `pytest`/`ruff`.
- **Fiscalização de escopo:** qualquer modificação, criação ou remoção fora de `TASK_SPECS[task_id]["targets"]` (antes ou após `_verify_workspace`) invalida a execução (`scope_valid = false`); além disso, é proibido criar arquivos novos (inclusive arquivos de teste) fora dos alvos declarados.

## 4. Regra de Veredito pela Mediana (`docs/PROPOSTA_MARCO_5.md:60-66`)
- **Separação de `startup_error` sem retry automático:** registros com `run_status = "startup_error"` só são separados em `excluded_startup_errors` quando `step_count == 0`, `actual_tokens is None`, `cost_usd in (None, 0.0)` e `proxy_cost_usd in (None, 0.0)`; qualquer `startup_error` com consumo parcial força o veredito para `INCONCLUSIVO`.
- **Proibição de parada antecipada:** é estritamente proibido encerrar a campanha antes dos 5 pares completos por resultado intermediário favorável.
- **Avaliação:** exige **exatamente 10 execuções válidas** (5 pares completos `T1..T5`, sem duplicatas, sem omissões, com `protocol_version = "h1-v1.6"`, `base_sha = BASE_SHA`, `model = FROZEN_MODEL`, `tokens_source = "PROVIDER_REPORTED"`, `telemetry_reconciled = true`, `scope_valid = true` e `run_status = "completed"`):
  1. **`GANHO_REAL_COMPROVADO`:** `task_succeeded = true` em todas as 10 execuções pareadas **e** (redução `>= 20%` na mediana de `actual_tokens` sem aumentar `rework_rounds`, **ou** redução `>= 30%` na mediana de `rework_rounds` sem aumentar `actual_tokens`).
  2. **`FALHA_HONESTA`:** redução `< 10%` na mediana de `actual_tokens` sem redução na mediana de `rework_rounds`, **ou** piora na taxa de `task_succeeded` com Cockpit.
  3. **`INCONCLUSIVO`:** resultado intermediário, trade-off entre métricas, amostra incompleta, divergência de proxy/telemetria (`telemetry_mismatch`) ou violação de escopo.

## 5. Emendas e Changelog
- **`h1-v1.1`:** substituição do modelo congelado para `google/gemini-3.5-flash-lite` após timeout de `google/gemini-3.8-flash` e `Request too large` de `groq/openai/gpt-oss-120b`.
- **`h1-v1.2`:** higiene de infraestrutura no `runner.py` (artefatos efêmeros, `PYTHONDONTWRITEBYTECODE=1`, limpeza `onexc`, sanitização de caminhos Windows).
- **`h1-v1.3`:** passagem via `--file` + `--`, sanitização de chaves e troca para `openrouter/anthropic/claude-sonnet-5.6` após limite TPM do Google Free Tier.
- **`h1-v1.5` (encerrada como `INCONCLUSIVO`, 3 execuções preservadas em `benchmarks/h1/runs_v1_5.json`, gasto total `$0,2764898`):**
  - Integrou `seed_f7b71d94.py` + Context Engine v2 da `main`, `DiagnosticOpenRouterProxy` com conciliação 1:1, verificador isolado, tree-kill e trava do piloto `T1`;
  - Piloto `T1` A/B passou integralmente (`run_a5fa889e5de7` e `run_e0cf4cc9c34e`, `$0,1401255`), mas a primeira execução da `T2` (`run_029235b2bab8`, `$0,1363643`) atingiu o timeout de `300s` e sofreu poluição do workspace por `Microsoft/Windows/PowerShell/ModuleAnalysisCache`.
- **`h1-v1.6` (substitui `h1-v1.5`, novo registro limpo em `benchmarks/h1/runs_v1_6.json`):**
  - Isola `APPDATA`, `LOCALAPPDATA` e `PSModuleAnalysisCachePath` em `_run_opencode_agent` e `_verify_workspace` fora de `workspace_dir`;
  - Adiciona gravação de logs diagnósticos sanitizados por rodada em `%TEMP%/h1-diagnostics/<run_id>/`;
  - Amplia `DEFAULT_TIMEOUT_SECONDS` para `900s`, adiciona timeouts de `600s`/`60s` com tree-kill em `_verify_workspace` (`pytest`/`ruff`) e corrige a precedência de `run_status` para nunca mascarar `timeout`/`process_error`/`post_stop_hang` por `scope_violation`;
  - Adiciona travas pré-gasto sem poluição de `runs_v1_6.json` (`order_violation`, `duplicate_run`, `pilot_gate_blocked`, `budget_cap_reached`), cooldown medido em tempo real, contagem parcial real de `valid_pairs_count` e hashes LF normalizados (`_sha256_text_lf`);
  - Endurece oráculos de `T3` e `T4` para cobrir o Requisito 3, esclarece o Requisito 3 em `T3/prompt.md`, proíbe criação de arquivos novos e execução da suíte completa nos 5 prompts, ajusta `MAX_TOTAL_COST_USD` para `US$ 3,00` e exige novo piloto `T1` sob `h1-v1.6`.
