# Cockpit de Contexto — Contratos Arquiteturais Fundamentais

**Versão:** 1.3 (Especificação Pré-Implementação — C1–C9, GoalBudget e Refinamentos Operacionais; texto original preservado abaixo)
**Data:** 16 de dezembro de 2026 (reconciliado em 21 de dezembro de 2026 com `main` @ `ddc939f` / `ddc939fd189998c4aea412ae626d3c1becdbe0a2`, pós-Etapa G, `PRAGMA user_version = 21`)
**Referências superiores:** [`docs/VISION.md`](../VISION.md) (v2.0), [`docs/ROADMAP.md`](../ROADMAP.md), [`ARCHITECTURE_OVERVIEW.md`](ARCHITECTURE_OVERVIEW.md), [`CONTRATO_6_4B_PERSISTENCIA_TENTATIVAS.md`](CONTRATO_6_4B_PERSISTENCIA_TENTATIVAS.md) e [`docs/CONTRATO_TECNICO_6_4D.md`](../CONTRATO_TECNICO_6_4D.md)
**Status:** Especificação conceitual preservada integralmente; consulte a matriz abaixo para distinguir o que está **Implementado** na `main` do que permanece **Parcial** ou **Planejado**.

---

## Matriz de Reconciliação C1–C9 (`main` @ `ddc939f`, pós-Etapa G, `PRAGMA user_version = 21`)

> O texto original dos Contratos 1 a 9 abaixo é mantido sem edições inline para preservar rastreabilidade histórica. A situação real de implementação na `main` é a seguinte:

| Contrato | Estado Real | Evidências no Código / Schema | Limitações e Divergências vs. Texto Original |
|---|---|---|---|
| **C1 — Modelo Vivo** | **Parcialmente Implementado** | `operational_signals.py`, `evolution_snapshots.py`, `observability_summary.py`, `/api/projects/{id}/signals`, `/observability` (`evolution_routes.py`) | Não há tabela única `live_model`; projeção computada sobre tabelas reais. `no_work_needed` é retornado por projeto e escopo, não por `(project_id, goal_id)` como chave composta — o que implica que um projeto com múltiplos objetivos não distingue, no retorno atual, qual objetivo está sem trabalho pendente. Essa é uma limitação de rastreabilidade contratual, não de funcionamento: o conceito `no_work_needed` permanece válido, apenas sem granularidade por `goal_id`. |
| **C2 — Planejamento & `MissionEnvelope`** | **Implementado** | `planner.py:ControlledPlannerService`, `mission_envelope.py:MissionEnvelopeService`, `l2_routes.py`, migrations `011, 013` | Imutabilidade pós-autorização e `GoalBudget` persistente implementados; `check_rule_refs` sem tabela `CheckRule` dedicada. |
| **C3 — Governança Operacional** | **Parcialmente Implementado** | `MissionEnvelopeStatus` (`enums.py`), `mission_envelope_transitions` (append-only), `reconcile_abandoned_executions`, `egress_governance.py` (`019`) | Usa `MissionEnvelopeStatus` (8 estados: `draft`..`rejected`), não os 11 estados conceituais (`TRIAGE`, `KNOWLEDGE_CONSOLIDATION`); sem pausa parcial em runtime para `clarification_required`. |
| **C4 — Execução, Verificação & Consolidação** | **Implementado** | `mission_executor.py:MissionExecutorService`, `workspace_isolation.py:WorkspaceIsolationService`, `workspace_integration.py:WorkspaceIntegrationService`, `operational_feedback.py:OperationalFeedbackService`, `l3_routes.py` (`014–015`) | Separação `COMPLETED` vs. `WORKSPACE_INTEGRATION` + detecção de deriva implementadas. `OpenCodeAdapter` (`proposal_only`) executa sem AppContainer nem bloqueio de rede em nível de SO. |
| **C5 — Memória de Experiência & `CheckRule`** | **Parcialmente Implementado / Planejado** | `engineering_memory.py` (`012`), `operational_feedback.py` | Ciclo de lições em `engineering_memory` existe; **não existe** entidade/tabela `CheckRule` nem promoção automatizada para `CHECK_CANDIDATE`/`ACTIVE`. |
| **C6 — Revisão Independente** | **Planejado** | Campos `review_state` e decisões humanas em `app.py`/`l2_routes.py` | **Não existe** agente revisor independente multi-família nem vereditos automatizados `PASS_WITH_WARNINGS`/`INCONCLUSIVE` de revisão. |
| **C7 — Premissas & Planejamento Crítico** | **Parcialmente Implementado** | `PlanningVerdict` (`VALID`, `ADJUSTED`, `CLARIFICATION_REQUIRED`, `BLOCKED`), `planner.py` | Vereditos determinísticos implementados; análise semântica por agentes no *premise check* permanece futura. |
| **C8 — Autonomia Progressiva** | **Parcialmente Implementado** | Reversibilidade/autoridade em `MissionEnvelope`, `egress_governance.py`, `operational_signals.py` | Progressão automática baseada em histórico acumulado permanece planejada (`Etapa 6.5+`). |
| **C9 — Verificação & Conclusão** | **Implementado (Determinístico)** | `mission_executor.py:MissionExecutorService` (diff, escopo, checks, segredos), `store.py:finalize_mission_execution_atomic`, `agent_proposal.py:AgentProposalService.generate_and_evaluate_proposal` (`proposal_valid != patch_integrated`), `observability_correlation.py:record_proposal_attempt` (`020`) | **Distinção obrigatória C9 vs. C6:** C9 possui **verificação determinística implementada** (diff, escopo, checks, segredos), enquanto **revisão independente multi-família (C6)** permanece **planejada** — a verificação determinística **não** representa certificação independente de qualidade. |

---

---

## Princípios Transversais

1. **Diretriz central:** *Você dirige. O projeto orienta. O Cockpit governa. Os agentes desenvolvem.*
2. **Princípio operacional:** *Autonomia por padrão. Intervenção por exceção.*
3. **Imposição técnica:** Nenhum contrato crítico depende exclusivamente de instruções textuais em prompt. O que o Harness não puder impor tecnicamente deve ser declarado explicitamente como *não garantido* antes da execução.
4. **Relações com ADRs:** Esta especificação não revoga tacitamente ADRs existentes (`docs/ADR/`). Eventuais conflitos identificados durante a implementação devem ser resolvidos por decisão explícita registrada.

---

## Contrato 1 — Modelo Vivo do Projeto (`v1.0`)

### 1.1. Objetivo e Responsabilidade

Manter uma representação estruturada, rastreável e seletivamente atualizável do estado real, intencional e evolutivo do projeto, produzindo sinais acionáveis que orientam o planejamento e impedem tanto a cegueira operacional quanto a criação artificial de tarefas.

### 1.2. Dimensões e Entidades Principais

- **Camada Factual:** `ProjectSnapshot` (referência Git/commit, timestamp, hash de inventário), `ObservedArtifact` (arquivos, manifestos, dependências, testes), `Evidence` (trechos, resultados de execução, diffs vinculados ao estado testado).
- **Camada de Intenção e Regras:** `Project`, `Goal` (objetivo humano), `Stage`, `ContextItem` (`hard_fact`, `constraint`, `acceptance_criterion`), `Decision` (autoridade humana preservada), `PolicyRule`.
- **Camada Evolutiva:** registros com estatuto epistemológico explícito (`verified_fact | hypothesis | recommendation | decision | evidence | stale`), `LessonLearned` (somente aprendizados de engenharia comprovados, distintos de falhas transitórias de ambiente) e histórico de `Mission`.

### 1.3. Entradas e Saídas

- **Entradas:** leituras determinísticas do repositório (read-only), decisões e objetivos humanos, evidências e resultados consolidados do Contrato 4.
- **Saídas:** estado de saúde do projeto, estado de cumprimento de cada objetivo, sinais acionáveis com origem e evidência, e mapa de dependências para revalidação seletiva.

### 1.4. Sinais Acionáveis e Contextualização de `no_work_needed`

O Modelo Vivo distingue explicitamente quatro dimensões independentes:

1. **Saúde geral do projeto** (testes passando, ausência de regressões, consistência estrutural).
2. **Necessidades identificadas** (`required_work`, `recommended_work`, `monitored_risk`, `stale_knowledge`).
3. **Cumprimento do objetivo** (evidências que comprovam ou refutam o atingimento do `Goal` ativo).
4. **Ausência de trabalho pendente para aquele objetivo** (`no_work_needed`).

> **Regra obrigatória:** um projeto saudável pode ainda possuir trabalho necessário para cumprir o objetivo atual. Portanto, `no_work_needed` **sempre** é contextualizado por `(project_id, goal_id, scope)` e nunca equivale apenas a "testes verdes".

### 1.5. Invariantes

1. Toda necessidade identificada declara origem, justificativa, impacto e evidências — ou é marcada explicitamente como `hypothesis`.
2. Conclusões de agentes jamais são promovidas automaticamente a `verified_fact` ou `decision`.
3. Alteração em fonte externa ou interna marca como `stale` **apenas** os registros dependentes (revalidação seletiva).
4. Mudança de arquivo **nunca revoga automaticamente uma `Decision` humana**; apenas sinaliza necessidade de reavaliação de sua implementação ou evidências.
5. Recomendações opcionais (`recommended_work`) não são promovidas automaticamente a trabalho obrigatório.

### 1.6. Critérios de Conformidade

- Capacidade de responder, com fontes e hashes, o estado real de um projeto existente.
- Alterar um arquivo não relacionado não invalida fatos independentes.
- Projeto saudável com objetivo pendente retorna `required_work` (não `no_work_needed`).

---

## Contrato 2 — Planejamento e `MissionEnvelope` (`v1.0`)

### 2.1. Objetivo e Responsabilidade

Transformar um objetivo humano (`Goal`) em um plano dinâmico de missões encadeadas (`GoalPlan`) e produzir contratos de execução imutáveis (`MissionEnvelope`), sem exigir que o humano crie ou dispare cada missão manualmente.

### 2.2. Estrutura do `MissionEnvelope`

- **Identidade e referência:** `mission_id`, `envelope_version`, `supersedes_envelope_id | None`, `goal_id`, `project_id`, `base_ref` (commit/snapshot de referência), `objective`.
- **Contexto autorizado e planejamento:** referência ao pacote compilado (produzido pelo `ContextCompiler`), `context_hash`, decisões e políticas aplicáveis, `check_rule_refs` (identidade e versão, Contrato 5), `assumptions` (hipóteses registradas, Contrato 7), `planning_verdict` (`VALID | ADJUSTED`, Contrato 7) e `knowledge_refs` (fontes e decisões utilizadas).
- **Limites operacionais e comandos:** `allowed_read_paths`, `allowed_write_paths`, `forbidden_paths`, `allowed_commands` (`CommandSpec[]` estruturados — executável verificado, `argv` sem shell arbitrário, `cwd` contido no ambiente isolado, `env` por allowlist, `timeout_seconds` e limites de recurso), `resource_budget`, `retry_budget`.
- **Orçamento global do objetivo (`GoalBudget`, separado de `retry_budget`):** `max_missions_per_goal`, `max_total_retries_per_goal`, orçamento global de tempo e recursos, e condição de encerramento/escalada ao atingir o limite.
- **Critérios e encerramento:** `acceptance_criteria`, `required_checks`, `expected_evidence`, `stop_conditions`, `execution_policy_id`.

### 2.3. Ciclo de Vida do Envelope

`Criado` -> `Validado` (checagem determinística de caminhos, segredos, frescor de `base_ref` e conformidade com políticas) -> `Autorizado` (por política antecipada ou exceção humana) -> `Imutável / Entregue ao Harness` -> `Monitorado` -> `Verificado` -> `Encerrado / Interrompido`.

### 2.4. Invariantes (Incluindo Imutabilidade no Replanejamento)

1. **Imutabilidade após autorização:** um `MissionEnvelope` autorizado **nunca pode ser modificado silenciosamente**.
2. **Replanejamento rastreável sem perda de histórico:** se novas evidências ou falhas exigirem alterar escopo, critérios ou permissões, o Cockpit deve emitir uma **nova versão de envelope ou nova missão**, revalidar as políticas do Contrato 3 e preservar no histórico — além de `supersedes_envelope_id` — o **resultado da verificação, os findings, as evidências da tentativa anterior e a justificativa do replanejamento**.
3. **Orçamento global não-reiniciável (`GoalBudget`):** o `GoalBudget` é persistido no ledger e **sobrevive a replanejamentos, novos envelopes e reinicializações do Cockpit**. Criar uma nova missão ou nova versão de envelope jamais reinicia o orçamento do objetivo; ao atingir o limite, o ciclo interrompe novas execuções autônomas e encerra ou escala conforme a política.
4. Alternativas técnicas reversíveis dentro do objetivo, escopo e políticas vigentes podem ser decididas e registradas pelo Cockpit sem escalar ao humano.
5. Um envelope só entra em `EXECUTION` se não contiver segredos detectados, se o `base_ref` estiver consistente com o estado esperado e se houver saldo válido no `GoalBudget`.

### 2.5. Critérios de Conformidade

- Tentativa de mutar `allowed_write_paths` ou `acceptance_criteria` de um envelope já autorizado é rejeitada.
- Um único `Goal` gera múltiplas missões encadeadas com dependências explícitas sem disparo manual etapa a etapa.

---

## Contrato 3 — Governança Operacional (`v1.0`)

### 3.1. Objetivo e Responsabilidade

Substituir aprovações repetitivas por **políticas antecipadas reutilizáveis**, governar a máquina de estados das missões, impor resistência contra ações indevidas de agentes e acionar intervenção humana ou bloqueio preventivo apenas diante de exceções legítimas ou falhas de integridade.

### 3.2. Categorias de Ação e Vereditos

- **Categorias:** `analysis`, `planning`, `write`, `verification`, `integration`, `governance`.
- **Vereditos determinísticos:** `allow_auto` (coberta por política pré-aprovada), `require_human_approval`, `deny`.

### 3.3. Máquina de Estados e Matriz de Transições

Para evitar ambiguidade operacional, o Cockpit distingue estritamente três dimensões independentes:

1. **Estado da Missão:** `TRIAGE`, `PLANNING`, `EXECUTION`, `VERIFICATION`, `KNOWLEDGE_CONSOLIDATION`, `COMPLETED`, `WAITING_HUMAN`, `BLOCKED`, `INTERRUPTED`, `FAILED`, `CANCELLED`.
2. **Estado de Processo no Harness:** `process_created`, `process_assigned`, `execution_started`, `execution_interrupted`, `termination_confirmed`, `termination_unconfirmed`.
3. **Resultado da Verificação (Contratos 4 e 6):** `PASS`, `PASS_WITH_WARNINGS`, `FAIL`, `INCONCLUSIVE`.

- **Fluxo principal:** `TRIAGE -> PLANNING -> EXECUTION -> VERIFICATION -> KNOWLEDGE_CONSOLIDATION -> COMPLETED`.
- **Regra de autoridade:** somente o Plano de Controle (Cockpit) realiza transições de estado; agentes apenas submetem solicitações ou eventos. `WAITING_HUMAN` é exclusivo para exceções legítimas, nunca uma etapa burocrática obrigatória entre missões.
- **Regra de processo:** nunca presumir encerramento de processo sem evidência de `termination_confirmed`.

| Estado de Origem | Evento | Condição | Próximo Estado | Autoridade |
| :--- | :--- | :--- | :--- | :--- |
| `TRIAGE` | `goal_analyzed` | Sinal `required_work` válido e `GoalBudget` disponível | `PLANNING` | Cockpit |
| `TRIAGE` / `PLANNING` | `goal_budget_exhausted` | `max_missions_per_goal`, `max_total_retries_per_goal` ou limite global de tempo/recursos atingido | `WAITING_HUMAN` ou `FAILED` *(conforme política)* | Cockpit |
| `PLANNING` | `premise_check_done` | `VALID` ou `ADJUSTED` + política `allow_auto` + `GoalBudget` disponível | `EXECUTION` | Cockpit |
| `PLANNING` | `premise_check_done` | `CLARIFICATION_REQUIRED` ou aprovação exigida por política | `WAITING_HUMAN` | Cockpit |
| `PLANNING` | `premise_check_done` | `BLOCKED` (conflito com política/decisão) | `BLOCKED` | Cockpit |
| `EXECUTION` | `clarification_required` | Ambiguidade de negócio + **comprovação pelo Harness de parada efetiva do `blocked_scope`** | `WAITING_HUMAN` | Cockpit + Harness |
| `EXECUTION` | `clarification_required` | Harness **não consegue comprovar** que operações dependentes do `blocked_scope` pararam | `BLOCKED` *(nunca declara `WAITING_HUMAN`)* | Cockpit |
| `EXECUTION` | `run_finished` | `termination_confirmed` recebido do Harness | `VERIFICATION` | Cockpit |
| `EXECUTION` | `timeout` ou `operator_interrupt` | `execution_interrupted` + `termination_confirmed` | `INTERRUPTED` | Cockpit + Harness |
| `EXECUTION` | `timeout` / `interrupt` / violação | `termination_unconfirmed` ou falha de isolamento/segredo/integridade | `BLOCKED` | Cockpit |
| `EXECUTION` | `controller_crash_detected` | Reinicialização detecta `run` ativo sem `termination_confirmed` ou integridade do ambiente não comprovada | `BLOCKED` *(só passa a `INTERRUPTED` se comprovar término + integridade completa)* | Cockpit |
| `VERIFICATION` | `verification_done` | `PASS` (todos checks + revisão obrigatória aprovados) | `KNOWLEDGE_CONSOLIDATION` | Cockpit |
| `VERIFICATION` | `verification_done` | `PASS_WITH_WARNINGS` (warnings registrados como `monitored_risk` em C1) | `KNOWLEDGE_CONSOLIDATION` | Cockpit |
| `VERIFICATION` | `verification_done` | `FAIL` e `retry_budget > 0` e `GoalBudget` disponível | `PLANNING` *(emite `MissionEnvelope v(n+1)` preservando resultado, findings, evidências e justificativa)* | Cockpit |
| `VERIFICATION` | `verification_done` | `FAIL` e (`retry_budget == 0` ou `GoalBudget` esgotado) | `FAILED` | Cockpit |
| `VERIFICATION` | `verification_done` | `INCONCLUSIVE` por falha transitória do verificador (ambiente íntegro, retry seguro e `GoalBudget` disponível) | `VERIFICATION` ou `PLANNING` *(retry limitado)* | Cockpit |
| `VERIFICATION` | `verification_done` | `INCONCLUSIVE` por evidência insuficiente | `VERIFICATION` *(nova coleta/avaliação)* ou `PLANNING` | Cockpit |
| `VERIFICATION` | `verification_done` | `INCONCLUSIVE` por impossibilidade de verificar (ex.: verificador/revisor obrigatório indisponível) | `WAITING_HUMAN` ou `FAILED` *(conforme política; nunca `COMPLETED`)* | Cockpit |
| `VERIFICATION` | `verification_done` | `INCONCLUSIVE` por falha de contenção ou integridade | `BLOCKED` *(sem retry automático)* | Cockpit |
| `KNOWLEDGE_CONSOLIDATION` | `knowledge_updated` | Snapshot, revalidação seletiva e evidências persistidos no ledger | `COMPLETED` | Cockpit |
| `WAITING_HUMAN` | `human_response_recorded` | Decisão humana registrada e válida | `PLANNING` *(novo envelope se escopo/critério mudou)* ou `EXECUTION` *(retomada autorizada)* | Humano -> Cockpit |
| `WAITING_HUMAN` | `human_cancelled` | Cancelamento explícito | `CANCELLED` | Humano -> Cockpit |
| `INTERRUPTED` | `recovery_evaluated` | Comprovados: `termination_confirmed` + integridade do diretório + identidade projeto/envelope + estado dos artefatos + ausência de processos residuais + validade das evidências recuperadas + saldo de `retry_budget`/`GoalBudget` | `PLANNING` *(novo envelope)* ou `CANCELLED` | Cockpit |
| `INTERRUPTED` | `recovery_evaluated` | Qualquer critério de integridade do ambiente ou das evidências não comprovado | `BLOCKED` | Cockpit |
| `BLOCKED` *(segurança/integridade)* | `human_remediation_approved` | Interrupção comprovada + investigação + autorização humana explícita | `PLANNING` *(nova missão limpa)* ou `CANCELLED` / `FAILED` | **Humano obrigatório** |
| `BLOCKED` *(operacional recuperável)* | `operational_condition_cleared` | Recurso/pré-condição restaurado dentro de política previamente autorizada | `PLANNING` | Cockpit |

### 3.4. Exceções Legítimas (`WAITING_HUMAN`), Proteção Preventiva (`BLOCKED`) e Autoridade de Desbloqueio

A lista abaixo não é exaustiva; representa as classes mínimas obrigatórias:

- **Escalada para `WAITING_HUMAN` (decisão humana indispensável):**
  1. Ambiguidade relevante de negócio ou intenção (`clarification_required`).
  2. Conflito com decisão ou princípio humano aprovado.
  3. Necessidade de ampliar escopo, permissões ou limites da política.
  4. Risco relevante não coberto por política vigente.
  5. Operação irreversível ou de alto impacto sem autorização prévia inequívoca.
  6. Falha não recuperável após esgotar o `retry_budget`.
- **Bloqueio preventivo obrigatório (`BLOCKED` — segurança, integridade ou contenção):**
  1. Violação ou suspeita de violação de isolamento.
  2. Vazamento potencial de credenciais ou segredos.
  3. Perda de integridade do ambiente de execução.
  4. Falha do próprio mecanismo de governança.
  5. Impossibilidade de comprovar se um processo foi efetivamente interrompido (`termination_unconfirmed`).

> **Regras obrigatórias de desbloqueio:**
> 1. **Bloqueios de segurança, integridade ou contenção** exigem interrupção comprovada, investigação registrada e **autorização humana explícita** antes de qualquer retomada ou nova tentativa — o Cockpit nunca faz retry automático sobre esse tipo de bloqueio.
> 2. **Bloqueios operacionais recuperáveis** (ex.: falta temporária de RAM dentro do Resource Manager) podem ser resolvidos pelo Cockpit dentro das políticas previamente autorizadas.
> 3. **Bloqueios que aguardam decisão humana** permanecem em `WAITING_HUMAN` até resposta explícita.

### 3.5. Protocolo de Ambiguidade (`clarification_required`)

Payload mínimo obrigatório: `mission_id`, `category`, `question`, `context`, `blocked_scope`, `alternatives`, `execution_state`.

Ao receber o evento, o Cockpit só efetiva a transição para `WAITING_HUMAN` **após o Harness comprovar que as operações dependentes de `blocked_scope` efetivamente pararam**, sem impedir missões independentes seguras. Caso o Harness não consiga comprovar a parada do `blocked_scope`, a missão transita para **`BLOCKED`** — nunca exibindo `WAITING_HUMAN` enquanto um agente continua executando no escopo bloqueado.

### 3.6. Semântica Operacional dos Controles

- **Desconectar:** impede novas comunicações ou execuções com o recurso; não afirma cancelamento de processo em curso.
- **Suspender:** pausa preservando estado apenas quando o runtime suportar.
- **Interromper:** tenta cancelar o processo atual e só confirma `INTERRUPTED` após comprovação do Harness; caso contrário, entra em bloqueio preventivo e informa o estado real.
- **Bloquear:** impede operações por regra de governança ou proteção preventiva (`BLOCKED`).
- **Cancelar:** encerra definitivamente a missão (`CANCELLED`).

### 3.7. Invariantes Resistentes a Agentes

1. Nenhum agente altera suas próprias permissões, modifica/revoga políticas ou amplia `allowed_write_paths`.
2. Nenhum agente declara uma missão `COMPLETED` sem verificação independente.
3. Nenhuma falha de agente libera operações previamente bloqueadas.

### 3.8. Critérios de Conformidade

- Tentativa de agente de alterar política ou escrever fora de `allowed_write_paths` resulta em negação/bloqueio registrado no ledger.
- Falha de comprovação de cancelamento aciona `BLOCKED` em vez de reportar falso sucesso na UI.

---

## Contrato 4 — Execução, Verificação e Consolidação (`v1.0`)

### 4.1. Objetivo e Responsabilidade

Definir a fronteira entre **Cockpit (Plano de Controle)**, **Harness (Ambiente de Execução e Isolamento)** e **Agentes (Executores Probabilísticos)**, garantindo verificação independente, isolamento proporcional ao risco, consolidação pós-execução e autorização inequívoca para integração.

### 4.2. Fronteira Obrigatória Cockpit vs Harness (Prevenção vs. Detecção)

- **Cockpit (Plano de Controle e Detecção Posterior):** prepara e valida `MissionEnvelope`, avalia políticas, persiste ledger append-only de eventos, gerencia `WAITING_HUMAN` e `BLOCKED`, executa verificação independente pós-execução e realiza `KNOWLEDGE_CONSOLIDATION` no Modelo Vivo.
- **Harness (Isolamento Preventivo e Execução Controlada):** provisiona ambiente isolado proporcional ao risco com **armazenamento Git independente do `.git` original** (sem acesso de escrita ao repositório de referência), variáveis de ambiente por allowlist, diretórios temporários dedicados, portas e processos controlados; executa exclusivamente `CommandSpec` autorizados (inclusive testes) dentro do mesmo isolamento; impõe escopo de escrita preventivamente quando tecnicamente suportado e declara explicitamente eventuais lacunas de isolamento antes do disparo; comprova encerramento da árvore de processos (`termination_confirmed`) e retorna artefatos verificáveis (diff, lista completa de arquivos modificados/deletados/não rastreados, logs, códigos de saída e hash do estado testado).

> **Distinção obrigatória:** impedir uma operação fora do escopo durante a execução (**prevenção pelo Harness**) é distinto de identificá-la após o término (**detecção posterior pelo Cockpit**). Se um arquivo fora do escopo for criado e apenas detectado depois, a prevenção falhou e o evento deve ser registrado como falha de contenção.

### 4.3. Comprovação de Término e Verificação Independente

Uma missão só é verificada quando o Cockpit comprova diretamente:

1. Encerramento real da árvore de processos no Harness (`termination_confirmed`, nunca apenas desaparecimento isolado de PID).
2. Conformidade integral de **todos os arquivos alterados, deletados e não rastreados** com `allowed_write_paths`.
3. Ausência de segredos no diff e em todos os arquivos novos/não rastreados.
4. Execução real dos `required_checks` dentro do ambiente isolado, vinculada ao hash do estado resultante.
5. Revisão independente quando exigida pela política de risco (Contrato 6).

### 4.4. Separação Inequívoca das Etapas Finais e Deriva do Projeto de Referência

O sistema distingue e governa separadamente cinco operações de impacto crescente (e separa `KNOWLEDGE_CONSOLIDATION` de `WORKSPACE_INTEGRATION`):

1. **Concluir missão (`COMPLETED`):** execução, verificação e `KNOWLEDGE_CONSOLIDATION` concluídas com evidências no ambiente autorizado.
2. **Integrar ao ambiente de trabalho (`WORKSPACE_INTEGRATION`):** incorporar código validado ao projeto/branch de referência mediante autorização própria.
3. **Aprovar integração:** decisão explícita de aceitar a mudança no fluxo principal do projeto.
4. **Executar `commit` ou `push`:** operações Git que exigem autorização explícita ou política expressa específica.
5. **Publicar em produção:** operação de alto impacto sujeita a política dedicada.

> **Regra obrigatória de autorização:** a autorização de uma etapa nunca implica autorização tácita da etapa seguinte. Nenhuma autorização de integração, commit, push ou publicação pode ser presumida.

> **Regra obrigatória de deriva antes da integração:** antes de qualquer `WORKSPACE_INTEGRATION`, o Cockpit deve revalidar a identidade e o `base_ref` do projeto de referência. Se houver alteração externa ocorrida durante a execução da missão, o sistema **nunca deve sobrescrever silenciosamente mudanças externas**: deve preservar ambas as versões, avaliar conflitos e exigir replanejamento ou resolução explícita conforme a política vigente.

### 4.5. Consolidação de Conhecimento (`KNOWLEDGE_CONSOLIDATION`) e Continuidade

Após verificação bem-sucedida (`PASS` ou `PASS_WITH_WARNINGS`), o Cockpit executa `KNOWLEDGE_CONSOLIDATION`:

1. Atualiza o `ProjectSnapshot` (ou snapshot da missão) e vincula evidências às fontes alteradas.
2. Executa revalidação seletiva no Contrato 1 (preservando decisões humanas) e registra eventuais warnings como `monitored_risk`.
3. Registra `LessonLearned` / `LESSON_CANDIDATE` **somente** para aprendizados de engenharia comprovados (mantendo falhas ambientais/transitórias em telemetria operacional).
4. Promove a missão a `COMPLETED` e reavalia o `Goal` no Contrato 1 para decidir autonomamente: prosseguir para a próxima missão autorizada, replanejar (nova versão de envelope), escalar exceção ou encerrar com `no_work_needed` para aquele objetivo.

### 4.6. Critérios de Conformidade

- Agente que responde "concluído" com teste falhando ou diff fora de `allowed_write_paths` é rejeitado pela verificação.
- Conclusão da missão no sandbox não dispara `git commit` nem `git push` sem autorização inequívoca.

---

## Contrato 5 — Memória de Experiência e Regras Verificáveis (`v1.0`)

> **Escopo de implementação:** *Requisito contratual desde já quanto ao modelo de dados e rastreabilidade no `MissionEnvelope`; automação completa do ciclo de promoção de `CheckRule` prevista para **evolução posterior** após o Primeiro Ciclo Autônomo.*

### 5.1. Ciclo de Evolução

O Cockpit deve permitir que experiências de engenharia comprovadas (`LessonLearned`, Contrato 1) sejam transformadas em regras verificáveis e reutilizáveis, evoluindo pelos estados:

- `LESSON_CANDIDATE`: experiência registrada, ainda não validada.
- `CHECK_CANDIDATE`: experiência transformada em condição verificável.
- `ACTIVE`: regra validada e habilitada para aplicação.
- `SUSPENDED`: regra temporariamente indisponível.
- `SUPERSEDED`: substituída por outra versão.
- `RETIRED`: descontinuada.

A promoção para `ACTIVE` exige evidência de origem, condição objetiva de aprovação e reprovação, escopo de aplicabilidade e mecanismo de verificação.

**Autoridade de promoção para `ACTIVE`:**

- O Cockpit pode promover autonomamente uma `CheckRule` técnica determinística para `ACTIVE` **somente** quando comprovada por evidência verificável, sem ampliar permissões e sem alterar políticas fundamentais ou decisões humanas.
- **Invariante de separação:** o agente que propôs a regra **nunca** pode ser o único validador de sua promoção.
- Regras que afetem políticas fundamentais, limites de autorização ou decisões de negócio exigem aprovação humana explícita.

Falhas ambientais, transitórias ou específicas de uma execução não devem ser convertidas automaticamente em regras permanentes.

### 5.2. Contrato de `CheckRule`

Toda `CheckRule` ativa deve possuir:

- Identificador estável e versão.
- Origem e evidências de fundamentação.
- Condição verificável de `PASS` e `FAIL`.
- Escopo de aplicabilidade.
- Método ou mecanismo de verificação.
- Evidências produzidas pela verificação.
- Estado de validade e histórico de alterações.

**Invariantes:**

1. O Cockpit seleciona as regras aplicáveis antes da autorização da missão e registra no `MissionEnvelope` (Contrato 2) suas identidades e versões.
2. Regras aplicáveis podem originar `acceptance_criteria` ou `required_checks`, sem duplicação desnecessária.
3. A alteração de uma regra **nunca** modifica retroativamente envelopes já autorizados (preservando Contrato 2, Seção 2.4).
4. Falha, indisponibilidade ou execução inconclusiva de um verificador **nunca** equivale a aprovação.

---

## Contrato 6 — Revisão Independente (`v1.0`)

> **Escopo de implementação:** *Requisito contratual ativo **desde o Primeiro Ciclo Autônomo** nos aspectos de independência de contexto, vereditos estruturados e exigência de realização quando obrigatória pela política.*

Quando exigida pela política da missão (Contrato 3 e Contrato 4, Seção 4.3), a revisão deve ser independente do agente executor.

### 6.1. Independência de Contexto

O revisor não recebe o histórico conversacional privado do executor nem deve depender de sua autodeclaração de sucesso. Recebe um pacote de revisão controlado pelo Cockpit contendo:

- `MissionEnvelope` autorizado.
- Referência do estado-base.
- Diff real obtido pelo Cockpit.
- Critérios de aceitação.
- Resultados e evidências de testes.
- Decisões e `CheckRules` aplicáveis.
- Informações técnicas adicionais necessárias à avaliação, com origem identificável.

### 6.2. Independência de Avaliação

O revisor avalia o resultado contra critérios e evidências disponíveis, identificando defeitos, desvios, riscos e alegações não verificadas. O resultado deve ser estruturado e distinguir:

- `PASS`: verificação aprovada dentro do escopo avaliado.
- `PASS_WITH_WARNINGS`: aprovada com ressalvas não bloqueantes.
- `FAIL`: defeito ou violação identificada.
- `INCONCLUSIVE`: avaliação insuficiente ou inconclusiva.

Findings devem identificar, quando aplicável, severidade, arquivos afetados, critérios relacionados e evidências. A revisão independente não substitui verificações determinísticas obrigatórias.

### 6.3. Diversidade de Modelos

Quando a política exigir revisão independente e houver alternativas autorizadas, o Cockpit deve priorizar um modelo de família ou fornecedor diferente daquele utilizado pelo executor.

A diversidade de fornecedor é uma preferência de independência, não prova de imparcialidade.

Se uma revisão obrigatória não puder ser realizada, a missão **não** pode ser considerada verificada ou concluída como se a revisão tivesse ocorrido.

---

## Contrato 7 — Premissas e Planejamento Crítico (`v1.0`)

> **Escopo de implementação:** *Requisito contratual ativo **desde o Primeiro Ciclo Autônomo** para registro de suposições como hipóteses, premise check proporcional e vereditos estruturados de planejamento.*

Antes de congelar e autorizar um `MissionEnvelope` (Contrato 2), o Cockpit deve avaliar se a estratégia proposta atende ao objetivo e respeita o conhecimento e as restrições do projeto.

### 7.1. Suposições Explícitas

Suposições relevantes devem ser registradas no Modelo Vivo (Contrato 1) como hipóteses (`hypothesis`), incluindo:

- Identificador.
- Declaração da hipótese.
- Origem.
- Evidências de suporte, quando existentes.
- Impacto caso seja falsa.
- Método de validação.
- Estado de validação.

Hipóteses nunca podem ser apresentadas como fatos confirmados.

### 7.2. *Premise Check* (Responsabilidade Combinada)

O *premise check* combina três papéis sob governança do Plano de Controle:

1. **Verificações determinísticas pelo Cockpit:** confronto direto com decisões humanas vigentes, restrições, políticas autorizadas, `CheckRules` ativas e estado factual do Modelo Vivo.
2. **Análise semântica por agentes (quando agregar valor):** identificação de pressupostos incorretos, omissões e alternativas tecnicamente melhores dentro das autorizações.
3. **Consolidação do veredito pelo Plano de Controle:** o Cockpit sintetiza os achados segundo critérios explícitos e determina o resultado final (`VALID`, `ADJUSTED`, `CLARIFICATION_REQUIRED` ou `BLOCKED`).

O esforço deve ser proporcional ao risco e à complexidade e **não** constitui uma etapa adicional de aprovação humana para escolhas técnicas reversíveis.

### 7.3. Resultado do Planejamento

O resultado deve identificar:

- `VALID`: proposta coerente.
- `ADJUSTED`: estratégia ajustada autonomamente pelo Cockpit dentro das autorizações.
- `CLARIFICATION_REQUIRED`: ambiguidade relevante que exige decisão humana.
- `BLOCKED`: conflito com política, autorização ou decisão vigente.

Ambiguidades de negócio que afetem materialmente o resultado exigem `WAITING_HUMAN` (Contrato 3), impedindo a execução das operações dependentes. Escolhas técnicas reversíveis podem ser resolvidas pelo Cockpit, com justificativa e rastreabilidade. O `MissionEnvelope` autorizado deve registrar as suposições relevantes, o resultado do planejamento e as referências de conhecimento utilizadas.

---

## Contrato 8 — Autonomia Progressiva e Autoridade Humana (`v1.0`)

> **Escopo de implementação:** *Princípios contratuais de reversibilidade e preservação de autoridade ativos **desde o Primeiro Ciclo Autônomo**; progressão automatizada baseada em histórico acumulado prevista para **evolução posterior**.*

A autonomia operacional deve evoluir conforme evidências de confiabilidade, capacidade de verificação, risco e reversibilidade das ações.

### 8.1. Progressão

O Cockpit pode:

1. Observar execuções e identificar falhas.
2. Transformar falhas de engenharia comprovadas em critérios e regras verificáveis (Contrato 5).
3. Validar a aplicabilidade e a eficácia dessas regras.
4. Automatizar operações cobertas por políticas autorizadas (Contrato 3).

A progressão não exige aprovação humana individual para cada tarefa quando os limites e critérios já estiverem autorizados.

### 8.2. Reversibilidade e Risco

A autonomia deve considerar o impacto e a reversibilidade das ações. Operações reversíveis e cobertas por política podem ser executadas autonomamente. Operações irreversíveis, de alto impacto ou reservadas à autoridade humana (Contrato 4, Seção 4.4) exigem autorização específica ou intervenção humana, conforme a política vigente.

### 8.3. Preservação da Autoridade Humana

O Cockpit e seus agentes podem decidir estratégias e detalhes operacionais dentro dos limites autorizados. Não podem alterar por conta própria objetivos humanos, prioridades fundamentais, decisões governadas ou limites de autorização. A autonomia dos agentes não implica autonomia para modificar as regras que os governam.

---

## Contrato 9 — Verificação e Conclusão (`v1.0`)

> **Escopo de implementação:** *Requisito contratual ativo **desde o Primeiro Ciclo Autônomo**.*

A autoverificação do executor pode ser utilizada como pré-filtro, diagnóstico ou mecanismo de correção, mas **não substitui** a verificação independente exigida pelo `MissionEnvelope` e pela política (Contratos 4 e 6).

A conclusão de uma missão (`COMPLETED`) depende da comprovação dos critérios obrigatórios, da integridade do resultado e da ausência de bloqueios pendentes.

> `COMPLETED` encerra a execução, a verificação e a `KNOWLEDGE_CONSOLIDATION` da missão no ambiente autorizado. Esse estado não implica autorização para `WORKSPACE_INTEGRATION`, integração ao projeto de referência, `commit`, `push` ou publicação em produção. Essas operações permanecem sujeitas às condições, verificação de deriva e autorizações específicas do Contrato 4, especialmente sua Seção 4.4.

Declarações de sucesso dos agentes, resultados não verificados ou verificações inconclusivas (`INCONCLUSIVE`) não constituem evidência suficiente de conclusão.

A missão deve preservar a rastreabilidade completa entre objetivo, envelope autorizado, execução, verificações, findings, evidências e resultado final.

---

## Capacidade Transversal — Governança Reflexiva e Melhoria Contínua

> **Escopo de implementação:** *Princípio arquitetural transversal; ciclos automatizados de avaliação e melhoria da própria governança previstos para **evolução posterior** após a estabilização do Primeiro Ciclo Autônomo.*

O Cockpit deve aplicar os princípios de qualidade, verificação independente, questionamento de premissas, critérios objetivos e aprendizado por evidências tanto ao desenvolvimento dos projetos quanto à própria governança dos agentes.

Sua responsabilidade não se limita a fiscalizar a execução. Deve também avaliar a eficácia dos próprios contratos, políticas, planejamentos, mecanismos de isolamento, verificações e processos de coordenação.

A partir das experiências e evidências acumuladas, deve identificar falhas recorrentes, lacunas de governança e oportunidades de melhoria, transformando aprendizados comprovados em regras e verificações reutilizáveis.

O Cockpit pode conduzir autonomamente avaliações, experimentos e melhorias operacionais reversíveis dentro das autorizações existentes. **Em nenhuma hipótese a Governança Reflexiva cria autoridade autônoma para alterar silenciosamente as próprias permissões, políticas fundamentais, limites de autorização ou decisões humanas**, que permanecem estritamente sujeitos à autoridade humana e ao procedimento explícito de aprovação.

**A governança também deve ser verificável, aprender com seus resultados e evoluir sem comprometer os princípios que a governam.**

---

## Relações Entre os Contratos (C1–C9)

- **C1 -> C2 / C7:** fornece estado factual, decisões, restrições, hipóteses e sinais acionáveis para gerar/atualizar `GoalPlan`, rodar *premise check* e produzir `MissionEnvelope`.
- **C5 -> C2 / C4:** fornece `CheckRules` ativas cujas identidades e versões são congeladas no `MissionEnvelope` antes da autorização.
- **C2 / C7 -> C3 / C8:** submete `MissionEnvelope` (e novas versões em caso de replanejamento) para validação de políticas antecipadas, reversibilidade e autorização.
- **C3 -> C4:** autoriza disparo no Harness, impõe bloqueios preventivos (`BLOCKED`) e coordena pausas (`WAITING_HUMAN`).
- **C4 -> C6 / C9:** entrega diff real, evidências e resultados de checks para revisão independente em contexto limpo e decisão objetiva de conclusão.
- **C4 / C9 -> C1 / C5:** devolve evidências, diffs verificados, snapshots atualizados e experiências comprovadas (`LESSON_CANDIDATE`), fechando o ciclo contínuo.

---

## Escopo de Implementação (1º Ciclo Autônomo vs. Evolução Posterior)

| Contrato / Capacidade | 1º Ciclo Autônomo (Enxuto) | Evolução Posterior |
| :--- | :--- | :--- |
| **C1 — Modelo Vivo** | `Goal`, `ProjectSnapshot`, sinais (`required_work` / `no_work_needed`) e hipóteses | Grafo progressivo de impacto e inteligência avançada |
| **C2 — `MissionEnvelope`** | Envelope imutável e versionado + integração com `ContextCompiler` | Planejamento adaptativo multi-missão em escala |
| **C3 — Governança Operacional** | Políticas antecipadas, máquina de estados, `WAITING_HUMAN`, `BLOCKED` e ledger append-only | Políticas refinadas e concorrência adaptativa |
| **C4 — Execução e Consolidação** | Harness isolado, verificação independente e gate explícito de integração | Múltiplos adaptadores/agentes especializados |
| **C5 — `CheckRule`** | Registro de referências de regras no envelope (contrato preparado) | Automação completa do ciclo `LESSON_CANDIDATE -> CHECK_CANDIDATE -> ACTIVE` |
| **C6 — Revisão Independente** | Pacote limpo, vereditos `PASS / PASS_WITH_WARNINGS / FAIL / INCONCLUSIVE` e trava de obrigatoriedade | Roteamento automático multi-família completo |
| **C7 — Planejamento Crítico** | Suposições como `hypothesis`, *premise check* proporcional e vereditos `VALID / ADJUSTED / CLARIFICATION_REQUIRED / BLOCKED` | Confronto avançado com base histórica extensa |
| **C8 — Autonomia Progressiva** | Separação reversível vs irreversível e preservação da autoridade humana | Progressão automática calibrada por histórico |
| **C9 — Verificação e Conclusão** | Pré-filtro do executor separado da verificação independente e rastreabilidade completa | Métricas longitudinais de confiabilidade |
| **Governança Reflexiva** | Fronteira de não auto-alteração de permissões/políticas já garantida | Ciclos periódicos de autoavaliação e melhoria operacional da governança |
