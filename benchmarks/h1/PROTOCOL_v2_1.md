# Protocolo h1-v2.1a (congelado)

Status: congelado antes de qualquer execução LIVE. Implementação: `benchmarks/h1/runner_v2_1.py`.
Suíte offline: `tests/test_h1_runner_v2_1.py`. Fora da TCB (`TRUSTED_TCB_PATHS`).

## 1. Fronteira epistêmica

1. `h1-v2.1a` mede exclusivamente o efeito de `instruction_only` (B) versus `control` (A) em tarefas
   locais de código (`T3`, `T5`), com o modelo congelado de `benchmarks/h1/runner.py` (`FROZEN_MODEL`).
2. É PROIBIDO apresentar resultados de `h1-v2.1a` como evidência a favor ou contra MCP Progressive
   Disclosure (M1 ou M2) ou contra/a favor do conhecimento governado do Context Cockpit. Esses
   temas ficam reservados para `h1-v2.1b`. Todo relatório carrega o campo
   `"scope_boundary": "instruction_only_vs_control_not_mcp"`.
3. Os arquivos `benchmarks/h1/runs_v1_5.json`, `benchmarks/h1/runs_v1_6.json` (`FALHA_HONESTA`) e
   `benchmarks/h1/runs_v2_0.json` (`INCOMPLETE`) permanecem estritamente imutáveis. O runner recusa
   gravar neles (`validate_runs_output_path`). A saída de `h1-v2.1a` é `benchmarks/h1/runs_v2_1a.json`
   (configurável por `--output`).
4. Nenhum dado de `runs_v2_0.json` entra na avaliação de `h1-v2.1a`.

## 2. Braços congelados

| Braço | Prompt enviado ao agente |
|---|---|
| `control` (A) | Conteúdo literal de `benchmarks/h1/tasks/<task>/prompt.md`, sem acréscimos. |
| `instruction_only` (B) | `SHORT_INSTRUCTION` + `\n\n---\n\n` + prompt base. |

`SHORT_INSTRUCTION` é a constante literal de `e5033c8:benchmarks/h1/runner_v2_0.py` (L61-L67):

> Eficiência de leitura: evite ler arquivos extensos por completo quando precisar apenas de
> símbolos ou trechos específicos. Use `grep` para localizar rapidamente funções, classes ou
> linhas relevantes e leia apenas os intervalos necessários com `read` usando `offset` e
> `limit`. Você continua livre para consultar qualquer trecho do código original sempre que
> necessário para garantir correção total.

Sem AST upfront, sem MCP, sem pacote estático de contexto. O módulo `ast_outline` não é importado.

## 3. Estrutura: 2 subfases, 3 repetições pareadas por tarefa

Chave de slot: `(task_id, rep, arm)`. Execução estritamente serializada (um slot por vez, sem
concorrência na mesma chave). Cooldown entre execuções: `INTER_RUN_COOLDOWN_SECONDS = 360`
(preservado de `benchmarks/h1/runner.py`).

Subfase 1 (kill-gate, 4 execuções, `rep=1`):

1. `("T3", 1, "instruction_only")`
2. `("T3", 1, "control")`
3. `("T5", 1, "control")`
4. `("T5", 1, "instruction_only")`

Subfase 2 (confirmação, +8 execuções com `rep=2,3`; total acumulado de 12 execuções):

- `rep=2`: `("T3", 2, "control")`, `("T3", 2, "instruction_only")`, `("T5", 2, "instruction_only")`, `("T5", 2, "control")`
- `rep=3`: `("T3", 3, "instruction_only")`, `("T3", 3, "control")`, `("T5", 3, "control")`, `("T5", 3, "instruction_only")`

`--phase 1` executa a Subfase 1. `--phase 2` executa a agenda de 12 slots; slots já válidos em
`runs_v2_1a.json` são pulados (resume idempotente por `(task_id, rep, arm)`). Slot existente
inválido (não concluído, não reconciliado ou telemetria de ferramentas inválida) bloqueia a retomada
automática (`INVALID_EXISTING_SLOT_BLOCKING_RESUME`) até decisão humana explícita.

Em `--phase 2`, antes de consultar rede ou executar qualquer slot de `rep=2/3`, o runner avalia
obrigatoriamente `evaluate_v2_1_report(runs, phase=1)`. Se `verdict != "GO_SUBPHASE_2"` (cobrindo
`INCOMPLETE`, `NO_GO_KILL_GATE`, `NO_GO_QUALITY_REGRESSION`, `INCONCLUSIVE_COMPARATOR_FAILED` e
`INVALID_DUPLICATE_SLOTS`), aborta fail-closed com `PHASE_2_BLOCKED_BY_SUBPHASE_1_GATE: verdict=<...>`
e código de saída `4`.

## 4. Política financeira e pré-voo de headroom

### 4.1 Reserva por chamada

`PER_CALL_MAX_TOKENS_RESERVE_USD = 1.28` (`128000 tokens x US$ 10/M`). É a reserva conservadora
máxima que a API OpenRouter exige por chamada (observada como `You requested up to 128000 tokens`
no erro HTTP 402). NÃO é o custo efetivo por chamada.

Essa reserva depende do limite de `128.000` tokens (`RESERVE_MAX_TOKENS`) e da tarifa máxima vigente
de `US$ 10/M` (`RESERVE_MAX_OUTPUT_RATE_USD_PER_M`) aplicável ao `FROZEN_MODEL`
(`RESERVE_BOUND_MODEL`). A função `validate_reserve_compatibility` valida em runtime apenas a
consistência interna desses parâmetros congelados declarados no protocolo (modelo, limite de tokens
e tarifa declarada), sem consulta dinâmica de preços ao provedor — não constituindo garantia
universal ou permanente da API OpenRouter.

### 4.2 Consulta fail-closed `GET /api/v1/key`

Implementada em `query_openrouter_key_headroom` (somente stdlib `urllib.request`) usando
exclusivamente o endpoint fixo `OPENROUTER_KEY_URL` (`https://openrouter.ai/api/v1/key`), com
cabeçalho `Authorization: Bearer <key>`. Campos lidos: `data.limit`, `data.limit_remaining`,
`data.usage`.

Escopo real do endpoint: `GET /api/v1/key` informa apenas o limite e o saldo da CHAVE (`limit` /
`limit_remaining`), e NÃO o saldo total de créditos da conta OpenRouter. Antes de rodar `--live`,
o operador deve conferir os créditos da conta no painel OpenRouter.

| Situação | Resultado |
|---|---|
| HTTP diferente de 200, timeout, erro de rede | `PREFLIGHT_KEY_CHECK_FAILED` |
| JSON malformado ou payload sem `data` objeto | `PREFLIGHT_KEY_CHECK_FAILED` |
| `limit` presente e `limit_remaining` ausente | `PREFLIGHT_KEY_CHECK_FAILED` |
| `limit` ausente e `limit_remaining` presente (inconsistente) | `PREFLIGHT_KEY_CHECK_FAILED` |
| Campo numérico inválido (bool, NaN, inf, texto ou `< 0`) | `PREFLIGHT_KEY_CHECK_FAILED` |
| `limit_remaining > limit` (`inconsistent_limit_remaining`) | `PREFLIGHT_KEY_CHECK_FAILED` |
| `limit is None and limit_remaining is None` (chave sem teto) | recusada por padrão (`PREFLIGHT_UNLIMITED_KEY_UNVERIFIED`); aceita apenas com `--allow-unlimited-key` |
| `limit_remaining` abaixo do exigido | `PREFLIGHT_INSUFFICIENT_HEADROOM` |

A chave, URLs de chave e `user_id` nunca são impressos nem gravados. Falha de pré-voo aborta com
código de saída `3` antes de disparar o agente e não grava registro de run.

### 4.3 Exigências

- Antes da campanha: `limit_remaining >= remaining_cost_cap + PER_CALL_MAX_TOKENS_RESERVE_USD`.
- Antes de cada slot (dentro do bloco protegido, imediatamente antes de disparar o agente, após
  reconciliar o gasto efetivo acumulado e cumprir o cooldown):
  `limit_remaining >= max(min(remaining_cost_cap, MAX_SINGLE_RUN_ESTIMATE_USD) + 1.28, 1.28 + PER_SLOT_FLOOR_USD)`,
  com `MAX_SINGLE_RUN_ESTIMATE_USD = 0.30` e `PER_SLOT_FLOOR_USD = 0.20`.

### 4.4 Orçamento estimado (`~US$ 0,20` por run)

`--cost-cap` é SEMPRE cumulativo sobre o arquivo `--output`. Ao retomar `--phase 2` sobre a
Subfase 1 já salva em `runs_v2_1a.json` (`~US$ 0,80`), use `--cost-cap 3.00`, deixando `~US$ 2,20`
restantes (pré-voo inicial `>= US$ 3,48`).

| Escopo | Runs | Custo estimado (`~US$ 0,20/run`) | `--cost-cap` recomendado (cumulativo, com folga) | Saldo livre exigido pelo pré-voo (`--cost-cap + US$ 1,28`) |
|---|---|---|---|---|
| Subfase 1 | 4 | ~US$ 0,80 | `--cost-cap US$ 1,20` | >= US$ 2,48 |
| Subfase 2 isolada (retomada sobre Subfase 1) | 8 | ~US$ 1,60 | `--cost-cap US$ 3,00` (restante ~US$ 2,20) | >= US$ 3,48 |
| Campanha completa | 12 | ~US$ 2,40 | `--cost-cap US$ 3,00` | >= US$ 4,28 |

### 4.5 Limites declarados honestamente

- `GET /api/v1/key` verifica apenas o teto da chave (`limit` / `limit_remaining`), não o saldo
  geral de créditos da conta OpenRouter. Uma chave sem teto (`limit=None`) é recusada por padrão
  (`PREFLIGHT_UNLIMITED_KEY_UNVERIFIED`) e só pode ser usada com `--allow-unlimited-key`, após
  conferência manual dos créditos da conta no painel OpenRouter.
- A execução serializada impede concorrência dentro do runner, mas NÃO elimina a possibilidade de
  outro consumidor externo alterar o saldo da mesma chave entre o pré-voo e a chamada.
- Nenhuma trava local impede que uma chamada já em voo ultrapasse `--cost-cap`. O teto é verificado
  entre execuções (antes e depois de cada run) e repassado ao proxy como `max_spend_usd`, que só
  bloqueia a próxima requisição.
- HTTP 402 com gasto parcial é registrado nos campos `unreconciled_proxy_cost_usd`,
  `unreconciled_ndjson_partial_tokens` e `unreconciled_ndjson_partial_cost_usd`, e é descontado do
  orçamento efetivo (`_effective_run_spend_usd` via `math.fsum`). O run continua inválido para fins
  de veredito.

## 5. Métricas e telemetria obrigatória

- `actual_tokens = input + cache_write + output + reasoning` (volume SEM `cache_read`). É reportado
  separadamente de `cost_usd`, que é o custo financeiro integral informado pelo provedor
  (inclui `input`, `cache_write`, `cache_read`, `output` e `reasoning`).
- Quebra completa por run: `input_tokens`, `cache_write_tokens`, `cache_read_tokens`,
  `output_tokens`, `reasoning_tokens`, `actual_tokens`, `total_tokens_with_cache`.
- Telemetria dupla de leitura:
  - `target_*`: leituras dos arquivos-alvo da tarefa (`target_full_reads_count`,
    `target_partial_reads_count`, `target_unknown_reads_count`, `target_read_output_chars`).
  - `all_*`: todas as leituras, inclusive testes e auxiliares (`all_full_reads_count`,
    `all_partial_reads_count`, `all_unknown_reads_count`, `all_read_output_chars`).
  - `grep_calls_count` e `all_grep_output_chars` (grep não é filtrado por alvo).
  - `target_line_counts` e `all_line_counts` (sobre todos os arquivos de texto/código de
    `before_snap`) são capturados do worktree limpo ANTES da execução do agente.
  - Classificação em 3 estados sem heurística `limit >= 2000`:
    - `offset not in (None, 0, 1)` -> `"partial"`
    - `limit is None` -> `"full"`
    - `line_count is not None` -> `"full"` se `limit >= line_count`, senão `"partial"`
    - `line_count is None` (com `offset in (None, 0, 1)` e `limit is not None`) -> `"unknown"`
      (nunca classificado como `"full"` sem conhecer o tamanho do arquivo).
- Telemetria temporal separada: `agent_elapsed_sec`, `pytest_elapsed_sec`, `ruff_elapsed_sec`,
  `mission_elapsed_sec` (relógio monotônico ponta a ponta, sem o cooldown).
- Qualquer linha NDJSON não decodificável marca `step_finish_valid=False` e
  `tool_telemetry_valid=False` (fail-closed).
- O NDJSON é arquivado fora do repositório somente após `sanitize_ndjson_text` (redação estrutural de
  URLs de chave OpenRouter e `user_id`, sem alterar identificadores como `user_input`/`user_data`).

## 6. Critérios operacionais de decisão (pré-registrados)

Run válido: `protocol_version == PROTOCOL_VERSION`, `base_sha == BASE_SHA`, `model == FROZEN_MODEL`,
`prompt_sha256` idêntico ao esperado para `(task_id, arm)`, `run_status == completed`,
`telemetry_reconciled`, `tool_telemetry_valid`, `step_finish_valid` e `drift == 0`, com
`actual_tokens` inteiro e `cost_usd` numérico finito.

Qualidade de um run: `scope_valid=True`, `task_succeeded=True`, `oracle_tampered=False`,
`pytest_rc=0`, `ruff_rc=0`.

Redução pareada por `(task_id, rep)`:

- `R_tokens = ((A.actual_tokens - B.actual_tokens) / A.actual_tokens) * 100`
- `R_cost = ((A.cost_usd - B.cost_usd) / A.cost_usd) * 100`

Agregação: mediana por tarefa sobre as repetições pareadas (Subfase 1: 1 par; Subfase 2: 3 pares) e,
depois, mediana entre tarefas (com 2 tarefas, a média dos dois valores).

Ordem de avaliação (ambas as subfases):

1. Slots duplicados nas chaves esperadas: `INVALID_DUPLICATE_SLOTS`.
2. Algum slot esperado ausente ou não válido: `INCOMPLETE`.
3. Algum run de A sem qualidade: `INCONCLUSIVE_COMPARATOR_FAILED`.
4. Algum run de B sem qualidade: `NO_GO_QUALITY_REGRESSION`.
5. Redução impossível de calcular (`A.actual_tokens <= 0` ou `A.cost_usd <= 0`): `INCONCLUSIVE_COMPARATOR_FAILED`.
6. Regras da subfase.

Todas as métricas oficiais são `None` quando o veredito é `INCOMPLETE` ou `INVALID_DUPLICATE_SLOTS`.

### Subfase 1 (nunca declara GO final)

- `GO_SUBPHASE_2`: em AMBAS as tarefas, `R_tokens > 0` e `R_cost > 0`.
- `NO_GO_KILL_GATE`: caso contrário (B regrediu ou não reduziu `actual_tokens` ou `cost_usd` em
  alguma tarefa).

### Subfase 2 (12 slots completos e reconciliados)

`GO_INSTRUCTION_BASELINE` exige simultaneamente:

- (a) qualidade 100% em todos os slots de B e comparadores válidos de A (passos 3 e 4 acima);
- (b) telemetria 100% reconciliada (`drift == 0`, `step_finish_valid=True`,
  `tool_telemetry_valid=True`; garantida pela validade dos 12 slots);
- (c) mediana por tarefa `> 0%` em `T3` e `T5`, tanto em `actual_tokens` quanto em `cost_usd`;
- (d) mediana agregada entre tarefas `>= 10.0%` em `actual_tokens` E `>= 10.0%` em `cost_usd`;
- (e) nenhum par individual com `R_tokens < -5.0%` ou `R_cost < -5.0%`.

Se (c), (d) ou (e) falharem, o veredito é `NO_GO_INSUFFICIENT_GAIN`, com a lista
`failed_criteria` e `severe_regression_detected` no relatório. Isso cobre: tokens `>= 10%` com custo
`< 10%` (e vice-versa), uma tarefa que mascara regressão na outra no agregado, e regressão severa.

`min_reduction` (menor `R` entre os pares) e `max_regression` (magnitude da pior regressão; `0` se
não houver) são reportados para tokens e custo. Com `N=3` por tarefa, são guardrails descritivos
contra regressões extremas, não prova estatística de variância.

## 7. Operação

- `--dry-run`: 100% offline; imprime agenda, tamanhos de prompt e a tabela de orçamento.
- `--report-only`: avalia o arquivo de runs e imprime o relatório JSON; sem rede.
- `--live`: exige `--cost-cap > 0` finito (sempre cumulativo sobre `--output`) E `--confirm-live`; faz o pré-voo antes de cada slot.
- `--allow-unlimited-key`: libera uso explícito de chave OpenRouter sem teto (`limit=None`).
- Códigos de saída: `0` sucesso, `1` slot inválido/duplicado/run inválido, `2` teto de custo,
  `3` pré-voo reprovado, `4` Subfase 2 bloqueada pelo kill-gate da Subfase 1.
- Nenhum retry automático. Nenhum run é repetido sem decisão humana explícita.

## 8. Emendas de robustez do runner (sem alteração metodológica)

As travas operacionais abaixo reforçam a segurança de execução de `benchmarks/h1/runner_v2_1.py` mantendo inalterados todos os prompts (`SHORT_INSTRUCTION`, `load_base_prompt`, `compose_arm_prompt`), `TASK_SPECS`, `BASE_SHA`, `FROZEN_MODEL`, fórmulas de métricas e critérios de decisão da Seção 6:

1. **Normalização de `--output` para nomes proibidos no Windows:** `validate_runs_output_path` normaliza `runs_path.name.rstrip(" .").casefold()` contra `FORBIDDEN_RUNS_FILENAMES` em `casefold()`, bloqueando variações de maiúsculas/minúsculas ou sufixos finais de ponto/espaço.
2. **Persistência write-ahead (`started` / `error`):** imediatamente após o pré-voo do slot aprovar e antes de invocar `_run_opencode_agent`, o runner grava atomicamente o slot com `run_status="started"`, `cost_usd=None`, `telemetry_reconciled=False` e `finished_at=None`, atualizando esse mesmo índice in-place para `completed` ao concluir ou para `error` (com `error_type=type(exc).__name__`, sem mensagem de exceção, e preservação de eventuais custos parciais `unreconciled_*`) em caso de `BaseException`.
3. **Cooldown mínimo em `--live`:** `run_live_campaign` e a CLI `--live` rejeitam fail-closed qualquer `cooldown_sec` booleano, não inteiro ou menor que `INTER_RUN_COOLDOWN_SECONDS` (`360s`).
4. **Cooldown considerando `started_at`:** `_enforce_v2_1_inter_run_cooldown` considera o instante mais recente entre `finished_at` e `started_at`, impedindo que um run interrompido em `started` anule a pausa inter-execução; `benchmarks/h1/runner.py` permanece inalterado.
