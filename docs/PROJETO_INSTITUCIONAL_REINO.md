# Projeto Institucional — Reino da Inteligência v1

> **Documento de referência conceitual e técnica (pré-implementação).**  
> **Base de referência verificada:** `main` @ `7287373` (`728737359bb37e5e445bd0da0090e3435bead77c`), Release `v0.6.2`.  
> **Princípio-guia:** O Reino é a organização institucional e a experiência observável; o Context Cockpit continua sendo o motor de engenharia verificável que sustenta tudo sem simulação.

---

## 0. Base de Referência Verificada (Fase 0)

Antes de propor novas capacidades, os seguintes fatos foram verificados diretamente no repositório e no ambiente local:

| Dimensão | Estado Verificado em `7287373` |
|---|---|
| **Repositório e CI** | PR #20 (detecção de junctions/reparse points no Windows em `repo_root_guard.py`) e PR #21 (README bilíngue + docs) integrados na `main`; Release `v0.6.2` publicada; workflows `CI`, `CodeQL` e `OpenSSF Scorecard` (`7.1/10`) aprovados. |
| **Suítes de teste** | Backend: `405` itens no `pytest` (`403 passed, 2 skipped` no Windows; `>= 80%` cobertura no CI). Frontend: `17` suítes / `67` testes no Vitest. |
| **Hardware local medido** | CPU com `8` threads lógicas; `7,88 GB` de RAM total (`0,73 GB` livres na medição); GPU `NVIDIA GeForce MX110` (`2048 MiB` / `2 GB` VRAM). **Decisão do Soberano:** não usar LLMs locais (`OFF`) nem alternância `ON ↔ OFF`; toda inteligência generativa roda **exclusivamente `ON` (nuvem)**, enquanto o processamento local é 100% determinístico em Python. |
| **Autenticação local atual** | `api/session_auth.py` implementa `bootstrap_code` único em memória → cookie `HttpOnly; SameSite=Strict`, CSRF e `POST /api/session/logout`. `SessionContext.to_audit_dict()` (chamado em `api/app.py` e `api/l3_routes.py`) separa `declared_actor` e `authenticated_principal`, mantendo `human_confirmation_evidence = None` até haver canal independente de confirmação humana. |

---

## 1. Visão e Dupla Lente

**Context Cockpit — Reino da Inteligência** é uma sociedade híbrida de **serviços determinísticos locais** (0 LLM) e **agentes de IA em nuvem (`ON`)**, governada por uma autoridade humana soberana.

### Cinco Princípios de Concepção

1. **Identidade:** todo habitante possui nome, papel institucional e responsabilidades definidas.
2. **Competência:** cada habitante tem capacidades, modos suportados e limites conhecidos.
3. **Governo:** instituições, hierarquias e regras explícitas organizam a atuação.
4. **Trabalho real:** toda atividade executada usa mecanismos reais do sistema.
5. **Prestação de contas:** toda atividade relevante deixa registro e evidência verificável.

### Dupla Lente na Interface (sem duplicar código ou dados)

Os mesmos registros em SQLite alimentam duas apresentações na UI, alternáveis pelo usuário:

| Conceito | Modo Reino (uso diário) | Modo Engenharia (apresentação técnica) |
|---|---|---|
| Painel principal | Observatório Real | Execution Observatory |
| Lista de agentes/serviços | Censo do Reino | Agent & Service Registry |
| Estrutura de times | Organograma | Institutional & Delegation Graph |
| Linha do tempo | Diário do Reino | Audit & Event Log |
| Fila de decisões humanas | Gabinete do Soberano | Approval Gate |
| Modelos, recursos e custos | Infraestrutura do Reino | Runtime & Provider Infrastructure |
| Seleção de perfil / provedor `ON` | Central de Despacho | Execution Router |

**Regra de higiene arquitetural:** no código Python, nas tabelas SQLite, nos endpoints da API e nos contratos Pydantic, mantêm-se nomes técnicos limpos (`MissionEnvelope`, `AgentGateway`, `AgentRunEvent`, `ConstitutionPolicy`). A metáfora institucional vive na camada de apresentação e nas fichas em `agents/`.

---

## 2. População Híbrida, Identidade e Censo

Nem todo habitante é um LLM. Na v1 do Reino, descartamos LLMs locais e operamos exclusivamente com **duas naturezas** sob as mesmas regras constitucionais:

| Natureza | Como executa | Custo de LLM | Papel principal |
|---|---|---|---|
| **Habitantes Determinísticos (Locais)** | Serviços Python, analisadores estáticos, regras e validadores | Zero (0 tokens, 0 VRAM) | Validação de caminhos, sigilo, compilação de contexto, execução isolada, coleta de sinais e testes |
| **Agentes de IA (`ON` / Nuvem)** | Provedores/harnesses externos via API | Custo financeiro / cota externa | Exploração, síntese, arquitetura, implementação (`proposal_only`) e revisão — sempre **após** habilitação da barreira de egresso (Etapa 6.3) |

### Separação entre Identidade e Execução

Um mesmo papel institucional pode ser atendido por um serviço determinístico ou por um agente `ON` (com diferentes provedores/modelos `ON` autorizados), mantendo uma única identidade no Censo:

- **Habitante:** identidade institucional permanente (nome, cargo, ministério, equipe).
- **Implementação:** serviço determinístico ou adaptador de agente `ON` associado à identidade.
- **Perfil de execução:** configuração operacional (`deterministic`, `cloud_allowlisted`), provedor/modelo (quando `ON`) e limites de recursos.
- **Execução:** ocorrência concreta e auditável de trabalho, registrando qual implementação e modelo atuaram.

> **Regra de segurança:** a ficha do habitante (`AGENT.md` / `profile.yaml`) **declara** papel e ferramentas pretendidas, mas **nunca concede permissões**. Quem concede e aplica permissões é o Control Plane.

### Regras e Estados do Censo

`Registrado` → `Configurado` → `Disponível` → `Convocado` → `Ativo` → `Concluído` *(ou `Indisponível` / `Suspenso`)*.

1. **Sem figurantes:** só entra no Censo ativo quem tem implementação verificável no código. Cargos futuros ficam como **postos planejados** ("vagos").
2. **Rótulo explícito:** a UI deve exibir `Determinístico (local, 0 tokens)` na ficha de cada habitante determinístico.
3. **Reputação por contagem:** missões concluídas, aprovadas de primeira, rejeitadas e retrabalho; **sem nota numérica** enquanto a amostra for insuficiente (`amostra insuficiente` explícito).
4. **Declarado × Observado:** útil de verdade para agentes `ON` (para determinísticos é trivial e não deve ser vendido como diferencial).

---

## 3. Governo e Instituições (6 Ativas + 2 Postos Planejados)

```
SOBERANO (Você — autoridade humana suprema; sem figura fictícia separada na Coroa)
  └── PRIMEIRO-MINISTRO (Coordenação geral e despacho; sem autoridade soberana)
        ├── ATIVAS (operando via serviços determinísticos; nenhuma possui agentes ON residentes ainda)
        │     ├── 01. Casa Real (Constituição e Selo Real — sessão e confirmação humana)
        │     ├── 02. Governo e Coordenação (planejamento, envelope de missão e gateway)
        │     ├── 04. Conhecimento e Contexto (memória de engenharia e compilação)
        │     ├── 05. Segurança e Defesa (fronteiras, isolamento e recursos de skills)
        │     ├── 06. Justiça e Fiscalização (propostas, decisões, sinais e evolução)
        │     └── 07. Operações e Desenvolvimento (execução e integração — separados)
        └── POSTOS PLANEJADOS ("vagos" no organograma até existir implementação)
              ├── 03. Inteligência (função definida antes de criar especialistas: exploração, pesquisa arquitetural e diagnóstico em modo consultivo)
              └── 08. Infraestrutura e Recursos (vago; hoje só há banco, falta medidor de provedores/tokens/cota)
```

### Separação entre Hierarquia Institucional e Hierarquia Operacional

1. **Hierarquia Institucional:** define lotação administrativa permanente (ministério → departamento → equipe → superior institucional).
2. **Hierarquia Operacional:** define quem delegou uma tarefa a quem durante uma missão específica (`parent_event_id` / árvore de delegação).

Um especialista pode receber uma delegação operacional sem alterar sua lotação institucional.

---

## 4. Constituição Executável e Selo Real

Os 8 artigos abaixo traduzem e ampliam os 5 invariantes já publicados em [README.md](../README.md), devendo cada artigo possuir implementação e teste automatizado correspondente:

| Artigo | Princípio | Garantia técnica exigida |
|---|---|---|
| **I — Soberania** | Autoridade humana | Nenhum agente se autoautoriza; `intervention_required = False` nunca implica `execution_authorized = True`. |
| **II — Autonomia** | Autonomia por padrão | Leituras e ações previamente permitidas por política não exigem cliques repetitivos. |
| **III — Responsabilidade** | Separação de poderes | Propor, autorizar e executar são ações distintas (inclusive Executor e Integrador separados); `proposal_valid = True` nunca implica `patch_integrated = True`. |
| **IV — Transparência** | Evidência real | Nenhuma atividade aparece como real na UI sem evento gravado; sem pensamentos ou animações simuladas. |
| **V — Sigilo** | Proteção de contexto | Conteúdo classificado como restrito ou proibido não sai do ambiente autorizado (Etapa 6.3). |
| **VI — Proporcionalidade** | Custo e recursos | Missões respeitam teto de tokens, tempo e profundidade de delegação. |
| **VII — Integridade** | Escopo e validação | Resultados são validados por schema e escopo; silêncio ou timeout nunca significam aprovação. |
| **VIII — Prestação de contas** | Histórico auditável | Decisões, delegações e falhas permanecem rastreáveis em SQLite. |

### Selo Real Endurecido (`payload_hash` anti-TOCTOU)

Para decisões reservadas no **Gabinete do Soberano** (integração de patch, liberação de egresso `ON`, alteração de política), o fluxo previsto para preencher `human_confirmation_evidence` é:

1. O Control Plane prepara o pacote exato e calcula `payload_hash` (conteúdo, escopo e parâmetros).
2. O Gabinete exibe o pacote e o prefixo do `payload_hash` ao Soberano.
3. O Soberano confirma via sessão autenticada **digitando os primeiros caracteres do hash exibido na tela** — medida de **confirmação adicional contra clique reflexo**, e não prova criptográfica de identidade ou intenção.
4. O backend grava o Selo Real com **identificador de uso único**, **TTL curto**, vínculo à sessão e ao `payload_hash`.
5. Antes da execução, o Runtime revalida se o pacote mantém o mesmo `payload_hash`, se o selo não venceu e se ainda não foi consumido; qualquer divergência aborta com `409 Conflict`.

**Testes de aceite do Selo Real:** reutilizar um selo falha; selo vencido falha; alterar o pacote depois do selo falha.

---

## 5. Modelo de Execução (`Determinístico` + `ON` Cloud)

Sem complexidade de alternância `ON ↔ OFF`: todo raciocínio generativo acontece **`ON` (nuvem)** sob governança de egresso, sustentado por habitantes **determinísticos locais** em Python:

| Parâmetro | Execução Determinística (Local) | Agentes de IA (`ON` / `cloud_allowlisted`) |
|---|---|---|
| **Onde executa** | Máquina local (Python puro, 0 LLM) | Provedor externo autorizado |
| **Concorrência** | Execução local leve e imediata | Configurável conforme provedor, cota e orçamento |
| **Contexto** | Acesso local autorizado dentro do workspace | Controlado por `context_budget` e Câmaras de Sigilo |
| **Egresso externo** | Não aplicável (sem chamada externa) | Permitido apenas após inspeção e autorização da Etapa 6.3 |
| **Saída estruturada** | Tipagem/contrato Python determinístico | Schema validado (ex.: JSON Schema / Pydantic) |

### Câmaras de Sigilo (padrão *fail-closed* — Etapa 6.3)

A classificação deve ser aplicada **antes da coleta, da compilação de contexto e da transmissão** — não apenas no momento do envio final:

| Câmara | Regra de acesso |
|---|---|
| **Câmara Restrita (`deterministic_only` — padrão)** | **Todo conteúdo não classificado é tratado como Câmara Restrita.** Processado apenas por habitantes determinísticos locais; **nunca coletado para prompts nem enviado para LLMs `ON`**. |
| **Câmara Aberta** | Promoção exige decisão registrada com autor e data; compartilhável com agentes `ON` sob política e inspeção pré-egresso. *(Lembrete: a barreira de egresso só protege o que foi classificado corretamente.)* |
| **Cofre Proibido (`forbidden_paths`)** | Segredos, credenciais e caminhos proibidos; excluídos fisicamente do workspace e do contexto antes de qualquer execução. |

**Teste de aceite do Sigilo:** arquivo sem classificação nunca aparece em payload enviado a agente `ON`.

### Escalonamento de Topologia e Custo

1. **Nível 0 — Determinístico (padrão preferencial):** resolvido por serviços Python sem LLM.
2. **Nível 1 — Agente único `ON`:** apenas com justificativa registrada, teto de tokens e teto de tempo.
3. **Nível 2 — Orquestrador + especialistas `ON`:** decomposição com `SubtaskBrief` / `SubtaskResult` tipados e teto explícito de **profundidade de delegação**.
4. **Nível 3 — Revisão cruzada `ON`:** implementação e auditoria independente para mudanças críticas.

---

## 6. Censo Inicial do Reino (13 Habitantes Determinísticos na `main` `7287373`)

Natureza de todos abaixo: **Determinístico (local, 0 tokens)**.

| # | Habitante | Módulo real (`src/cockpit/`) | Instituição |
|---|---|---|---|
| 1 | **Chanceler da Sessão** | `api/session_auth.py` | 01. Casa Real |
| 2 | **Planejador do Gabinete** | `services/planner.py` + `services/mission_envelope.py` | 02. Governo e Coordenação |
| 3 | **Porteiro dos Agentes** | `services/agent_gateway.py` | 02. Governo e Coordenação |
| 4 | **Arquivista de Memória** | `services/engineering_memory.py` | 04. Conhecimento e Contexto |
| 5 | **Compilador Real** | `services/compiler.py` | 04. Conhecimento e Contexto |
| 6 | **Guardião das Fronteiras** | `services/repo_root_guard.py` | 05. Segurança e Defesa |
| 7 | **Construtor de Isolamento** | `services/workspace_isolation.py` | 05. Segurança e Defesa |
| 8 | **Curador de Recursos** | `services/skill_resource_governance.py` | 05. Segurança e Defesa |
| 9 | **Escrivão de Decisões** | `services/governance.py` | 06. Justiça e Fiscalização |
| 10 | **Verificador de Propostas** | `services/agent_proposal.py` | 06. Justiça e Fiscalização |
| 11 | **Auditor de Sinais** | `services/operational_signals.py` + `services/evolution_snapshots.py` | 06. Justiça e Fiscalização |
| 12 | **Executor** | `services/mission_executor.py` | 07. Operações e Desenvolvimento |
| 13 | **Integrador** | `services/workspace_integration.py` | 07. Operações e Desenvolvimento |

*(Executor e Integrador permanecem separados em obediência ao Art. III e às rotas distintas da API. Antes de instrumentar eventos na Fase 3, confirmar se cada um dos 13 módulos merece identidade individual ou se algum conjunto atua melhor como um único habitante funcional, evitando divisão artificial.)*

### Postos Planejados (sem implementação ativa ainda)
- **03. Inteligência:** função institucional definida antes da criação de qualquer especialista: exploração de código, pesquisa arquitetural, diagnóstico de riscos e recomendações técnicas em modo consultivo (`read-only` / `proposal_only`). Permanece vago até existir a primeira ficha `agents/` e adaptador `ON` correspondente.
- **08. Infraestrutura e Recursos:** vago até existir o medidor de cota diária por harness, provedores `ON` e consumo registrado (hoje existem apenas `repositories/database.py` e `repositories/store.py`).

---

## 7. Observabilidade Real e Registro à Prova de Adulteração

Hoje **nenhum** habitante emite `AgentRunEvent` (essa tabela/contrato ainda não existe no código). Proposta de contrato e garantias:

### Eventos previstos por habitante
- **Chanceler da Sessão:** `session.opened`, `session.revoked`, `seal.requested`, `seal.granted`, `seal.expired`
- **Planejador do Gabinete:** `plan.created`, `envelope.sealed`, `envelope.validated`
- **Porteiro dos Agentes:** `agent.invoked`, `agent.refused`, `egress.checked`
- **Arquivista de Memória:** `memory.recorded`, `memory.reviewed`, `memory.retired`
- **Compilador Real:** `context.compiled` (com hash)
- **Guardião das Fronteiras:** `boundary.checked`, `boundary.rejected`
- **Construtor de Isolamento:** `workspace.materialized`, `scope.validated`
- **Curador de Recursos:** `resource.authorized`, `resource.revoked`
- **Escrivão de Decisões:** `decision.approved`, `decision.disambiguated`, `secret.scanned`
- **Verificador de Propostas:** `proposal.verified`, `proposal.rejected` (motivo: hash, segredo, escopo)
- **Auditor de Sinais:** `signal.raised`, `snapshot.recorded`
- **Executor:** `execution.started`, `execution.finished`, `execution.failed`
- **Integrador:** `integration.requested`, `integration.done`, `integration.rejected`

### Garantias de integridade e métricas
- **Atomicidade transacional:** cada evento é gravado **na mesma transação SQLite** da mudança de estado que descreve. Se a mudança falha, o evento não existe; se o evento falha, a mudança não acontece.
- **Cadeia de hashes (detecção de adulteração e limites):** cada evento guarda o hash do evento anterior. Quebra na cadeia torna alterações isoladas **detectáveis** (detecta, não impede); na Fase 3 será necessário definir proteção/política contra **reescrita da cadeia inteira**, **truncamento** e **restauração de backups antigos**.
- **Tokens honestos:** quando um provedor `ON` não informar `tokens_in`/`tokens_out` (ou em habitantes determinísticos), gravar `null` com motivo `not_reported_by_provider` / `not_applicable` — **nunca `0`**.
- **Privacidade:** o histórico guarda referências, hashes e resumos sanitizados; nunca segredos ou prompts completos sensíveis.
- **Separação de memórias:** telemetria e contagens dos habitantes não entram na `EngineeringMemory` do projeto.

**Testes de aceite de `AgentRunEvent`:**
- Falha simulada no meio da transação não deixa evento órfão nem mudança sem evento.
- Alterar um evento antigo faz a verificação da cadeia falhar.
- Evento com `tokens_in`/`tokens_out = null` não é somado como zero nas métricas.

---

## 8. Critérios de Rigor e Percurso de Execução

### Regras de rigor
- Não usar `4×`/`15×` de tokens, `36,94%` de falhas ou `30%` de janela como constantes universais.
- Não citar referências bibliográficas sem conferência direta de URL/DOI.
- Não apresentar como ativo o que é posto planejado, nem confundir decodificação estruturada com correção semântica.

### Ordem de Execução Recomendada

| Fase | Foco | Critério de conclusão |
|---|---|---|
| **Fase 0–1 (atual)** | Base `7287373` verificada + revisão e aprovação deste documento (`PROJETO_INSTITUCIONAL_REINO.md`) | Visão, Constituição, Censo Real (13 determinísticos + 2 postos vagos) e lacunas alinhados |
| **Fase 2 — Segurança `ON` (Etapa 6.3)** | Câmaras de Sigilo (*fail-closed*: não classificado = Restrita), exclusão física de `forbidden_paths` e inspeção pré-egresso | Arquivo sem classificação nunca aparece em payload enviado a agente `ON` |
| **Fase 3 — Eventos e Selo Real** | `AgentRunEvent` atômico com cadeia de hashes, instrumentação dos 13 habitantes determinísticos e Selo Real (TTL, uso único, digitação do prefixo do hash) | Todos os testes de aceite de atomicidade, cadeia de hashes e Selo Real passando no `pytest` |
| **Fase 4 — Experiência do Reino (UI)** | Observatório Real, Censo, Organograma, Diário, Gabinete, Infraestrutura (com cota diária por harness) e Dupla Lente lendo apenas registros reais | Cada tela respondendo a uma pergunta clara sobre dados reais, sem duplicidade |
| **Fase 5 — Primeiros Agentes `ON` + Piloto Pareado** | Primeiras fichas `agents/` em modo `ON` + **piloto pareado (6 pares)** comparando agente único vs. delegação (tokens, retrabalho, sucesso), com metas/limiares pré-registrados e resultado possível `"inconclusivo"` | Piloto exploratório para estimar resultados e orientar experimentos maiores (não tratado como evidência estatística definitiva) |
