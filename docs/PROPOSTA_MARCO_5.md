# Proposta Fechada — Marco 5 (Maturidade Calibrada e Benchmark Comparativo)

- **Status:** Proposta fechada / baseline congelada para o pós-`v0.4.1` (nenhuma implementação iniciada antes de aprovação explícita)
- **Pré-requisito cumprido:** Encerramento validado do Marco 4A em `docs/evaluacao-marco-4a.md` + release técnica `v0.4.1`.
- **Invariantes preservados:** 100% local-first, independente de LLM obrigatório (`ADR-003`), dois grafos separados (`ADR-013`), aprovação humana explícita (`ADR-014`), exclusão de DORA no escopo local (`ADR-015`) e regra *"Do projeto aberto ao pacote aprovado sem rodar diagnóstico"*.

---

## 1. Problema que o Marco 5 Resolve

Até a `v0.4.1`, o Cockpit provou governança determinística de contexto (Marco 3) e eliminação do atrito manual de evidências (Marco 4A: `0%` -> `100%` de itens com evidência `SUPPORTS` no ensaio). Ainda restam duas lacunas concretas para provar valor econômico e maturidade contínua:

1. **Avaliação estrutural calibrada:** transformar evidências locais em um diagnóstico honesto, ortogonal e reproduzível (sem notas mágicas ou falsos positivos silenciosos).
2. **Prova comparativa ao longo do tempo:** medir em um benchmark reproduzível se pacotes aprovados pelo Cockpit reduzem retrabalho e consumo real de tokens (`actual_tokens`) frente a execuções sem Cockpit, além de transformar o histórico de `outcomes` em recomendações explícitas de calibração (sem alterar silenciosamente o compilador determinístico).

---

## 2. Escopo Fechado e Sequência de Entregas do Marco 5

> **Governança de execução:** **1 branch + 1 Pull Request por entrega pequena**, com ADR atualizado antes de qualquer mudança no modelo de dados ou compilador. Como o modelo de `outcomes` (`actual_tokens`, `measurement_source`, `missing_context`, `unnecessary_context`, `rework_notes`) e a coleta pós-execução na aba **`Resultados`** já existem na `v0.4.1`, o Marco 5 parte diretamente da camada de histórico comparável.

### Sequência ordenada de entregas
1. **Entrega 1 — Histórico comparável de `outcomes`:** consultas por etapa, rota, pacote e tipo de contexto + comparação `estimated_tokens` vs. `actual_tokens` e itens mais recorrentes em `unnecessary_context` / `missing_context_categories` (somente leitura sobre o compilador).
2. **Entrega 2 — Benchmark pareado reproduzível:** execução do protocolo **Com Cockpit vs. Sem Cockpit** com templates de tarefa e comandos versionados no repositório.
3. **Entrega 3 — Núcleo de Maturidade Calibrado (5 critérios):** avaliação ortogonal em 3 perguntas com `catalog_version`, snapshots versionados e benchmark nos 3 repositórios reais.
4. **Entrega 4 — Recomendações explicáveis (somente após validação):** sugestões aprovadas humanamente com base em evidências repetíveis — nunca ajuste automático silencioso do compilador ou de scores.

### 2.1. Núcleo de Indicadores de Maturidade Verificáveis (Exatamente 5 Critérios)
Estes 5 itens representam **indicadores de maturidade verificáveis** de forma determinística (e não garantia absoluta de qualidade comprovada). Cada critério responde separadamente às **3 perguntas ortogonais** (`VISION_ROADMAP_POST_M3.md`, Seção 4.1): *(1) Aplica-se ao perfil?* -> *(2) Há evidência suficiente?* -> *(3) Resultado (`atendido` / `parcial` / `não atendido`)*.

| # | Critério | Evidência Determinística Local (Read-only) | Origem Declarada |
| :---: | :--- | :--- | :--- |
| 1 | **Reprodutibilidade de ambiente e dependências** | Presença de manifesto (`pyproject.toml` / `package.json`) + versão de runtime declarada + lockfile | `cockpit_heuristic` |
| 2 | **Presença de suíte de testes automatizados** | Diretório/arquivos de teste + comando de teste declarado nos manifestos | `cockpit_heuristic` |
| 3 | **Higiene de segredos e exclusões locais** | `.gitignore` cobrindo `.env`/bancos locais + ausência de segredos detectados por `detect_secrets` | `cockpit_heuristic` |
| 4 | **Rastreabilidade de decisões arquiteturais** | Presença de ADRs em `docs/` ou decisões aprovadas no Cockpit vinculadas ao projeto | `cockpit_heuristic` |
| 5 | **Política de segurança e documentação mínima** | Presença de `README.md` com instruções de execução + `SECURITY.md` | `cockpit_heuristic` |

- **Perfil mínimo humano (2 perguntas):** estágio (`prototype`, `mvp`, `production`, `regulated`) e criticidade (`low`, `medium`, `high`).
- **Trava contra falsa precisão:** se a cobertura verificável ficar abaixo do limiar configurado, o sistema exibe *"Cobertura insuficiente para pontuar"* em vez de inventar nota numérica.
- **Feedback local separado:** `falso positivo` (erro do detector -> vira fixture de regressão) vs. `risco aceito` (decisão humana registrada; critério permanece `não atendido`).

### 2.2. Painel de Aprendizado Histórico de `outcomes` (Read-only sobre o compilador)
- Agregar `outcomes` por projeto/etapa para evidenciar:
  - Itens e skills mais recorrentes em `unnecessary_context`;
  - Categorias mais recorrentes em `missing_context_categories`;
  - Diferença média entre `estimated_tokens` e `actual_tokens` (quando informado pelo harness).
- **Restrição inegociável:** o painel **sugere** ajustes ao humano (ex.: desativar skill ruidosa ou ajustar escopo), mas **nunca altera silenciosamente o compilador determinístico**.

---

## 3. Trilha Congelada de Benchmark e Aceitação do Marco 5

Para validar o Marco 5 sem viés pós-coleta, ficam congelados os seguintes critérios **antes** de qualquer implementação:

### 3.1. Benchmark de Calibração dos 5 Critérios
- **Conjunto de teste:** 1 suíte de fixtures determinísticas (cobrindo `atendido`, `parcial`, `não atendido`, `evidência insuficiente` e `não aplicável`) **+** avaliação em **3 repositórios reais** (incluindo `context-cockpit`), avaliados previamente pelo humano antes de rodar os detectores.
- **Meta de precisão:** taxa de falsos positivos `<= 10%` nos 3 repositórios reais e `100%` de reprodutibilidade determinística (mesmo hash de avaliação em execuções repetidas e entre SOs).

### 3.2. Benchmark Comparativo de Valor (Com Cockpit vs. Sem Cockpit)
- **Protocolo pareado:** mínimo de **6 tarefas reais** executadas em harness que **comprovadamente informe `actual_tokens` reais** via telemetria/API (pré-requisito obrigatório antes de iniciar a coleta, pois no Marco 3 houve `0/10` medições). Serão 3 tarefas com pacote aprovado pelo Cockpit vs. 3 tarefas equivalentes sem Cockpit (pares A/B controlados).
- **Onde registrar o grupo "Sem Cockpit" e o retrabalho numérico:** como a tabela operacional `outcomes` exige `package_id TEXT NOT NULL`, as execuções pareadas (tanto *Com Cockpit* quanto *Sem Cockpit*) serão registradas em um artefato versionado e auditável no repositório (`benchmarks/marco-5/runs.json`), contendo obrigatoriamente `actual_tokens` (inteiro), `rework_rounds` (inteiro numérico de rodadas até todos os testes passarem), `missing_context`, `unnecessary_context` e `task_succeeded` (`bool`).
- **Limiar pré-registrado de sucesso, inconclusivo e falha honesta:**
  - **Ganho real comprovado:** exige `task_succeeded = true` em ambos os grupos pareados (sem piorar a taxa de conclusão) **e** (redução **`>= 20%`** na mediana de `actual_tokens` sem aumentar `rework_rounds` **ou** redução **`>= 30%`** em `rework_rounds` sem aumentar `actual_tokens`). Ganho em uma métrica só vale se a outra não piorar.
  - **Falha honesta (admitir que não economizou):** redução **`< 10%`** em `actual_tokens` (**incluindo qualquer aumento de tokens**) sem redução em `rework_rounds`, ou piora na taxa de `task_succeeded` com Cockpit. Nesse caso, o relatório registrará o resultado real sem maquiagem e redirecionará o roadmap.
  - **Inconclusivo:** qualquer resultado intermediário que não atenda aos critérios de ganho real nem aos de falha honesta (por exemplo, redução entre `10%` e `19,9%` em `actual_tokens` sem redução `>= 30%` em retrabalho, ou trade-off entre melhora em uma métrica e piora na outra), exigindo nova rodada com amostra maior antes de declarar conclusão.

---

## 4. Critérios Objetivos de Saída do Marco 5

O Marco 5 só poderá ser encerrado quando **todos** os critérios abaixo forem comprovados por evidência:

1. **5 critérios calibrados** implementados em modo estritamente read-only, com snapshot versionado (`catalog_version`) e `diff` entre avaliações.
2. **Precisão no benchmark de calibração:** `<= 10%` de falsos positivos nos 3 repositórios reais e `0` alterações de arquivos do repositório alvo.
3. **Sem funil obrigatório:** teste automatizado comprovando aprovação e exportação de pacote sem nunca executar avaliação de maturidade.
4. **Painel de aprendizado histórico:** agregação determinística de `outcomes` validada por testes unitários e de UI, sem mutação silenciosa do compilador.
5. **Benchmark comparativo registrado:** relatório `docs/evaluacao-marco-5.md` publicado com `actual_tokens` reais, retrabalho observado e decisão objetiva para o Marco 6.
6. **Qualidade técnica:** `pytest --cov=cockpit --cov-fail-under=80`, `ruff check`, `vitest`, `tsc && vite build` e smoke suite em Windows 100% verdes.
