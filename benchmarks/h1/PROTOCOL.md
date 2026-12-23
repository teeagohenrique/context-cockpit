# Protocolo Pré-Registrado — Experimento Empírico A/B da H1

## 1. Parâmetros Congelados
- **`base_sha`:** `f7b71d94c670dc3b573e82058273bfbb2a4a41eb` (`main`)
- **Modelo congelado:** `google/gemini-3.8-flash` (executado via `opencode v2.3.0`)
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
  `cache_read`, `total_tokens_with_cache`, `cost_usd`, `step_count`, `rework_rounds`, `task_succeeded`, `missing_context`, `unnecessary_context`, `human_sec`, `compile_sec`, `agent_sec`.
- **Teto de retrabalho:** máximo de **2 `rework_rounds`** por execução. O feedback entre rodadas contém exclusivamente a saída padronizada das falhas de `pytest`/`ruff`.

## 3. Regra de Veredito pela Mediana (`docs/PROPOSTA_MARCO_5.md:60-66`)
1. **`GANHO_REAL_COMPROVADO`:**
   - `task_succeeded = true` em todas as execuções pareadas (sem piora na taxa de conclusão) **e**:
     - redução `>= 20%` na mediana de `actual_tokens` sem aumentar a mediana de `rework_rounds`, **ou**
     - redução `>= 30%` na mediana de `rework_rounds` sem aumentar a mediana de `actual_tokens`.
2. **`FALHA_HONESTA`:**
   - redução `< 10%` (incluindo qualquer aumento) na mediana de `actual_tokens` sem redução na mediana de `rework_rounds`, **ou**
   - piora na taxa de `task_succeeded` com Cockpit.
3. **`INCONCLUSIVO`:**
   - qualquer resultado intermediário (ex.: redução de `10%` a `19,9%` na mediana de `actual_tokens` sem redução `>= 30%` em `rework_rounds`, ou trade-off com melhora em uma métrica e piora na outra).
