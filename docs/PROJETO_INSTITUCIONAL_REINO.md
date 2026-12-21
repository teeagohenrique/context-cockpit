# Projeto Institucional — Reino da Inteligência v1

> **Documento de referência conceitual e de apresentação (alinhado pós-Etapa G).**
> **Base de referência verificada:** `main` @ `ddc939f` (`ddc939fd189998c4aea412ae626d3c1becdbe0a2`, pós-Etapa G), `PRAGMA user_version = 21` (Etapas 6.3, 6.4 e Governed Access Layer / MCP integradas).
> **Princípio-guia:** **O Modo Fantasia (*Reino da Inteligência*) e o Modo Normal são exclusivamente duas apresentações de interface (UI) sobre 100% a mesma plataforma, backend técnico neutro, APIs e banco SQLite.** Primeiro existe a capacidade técnica real; depois escolhemos como apresentá-la na UI.

---

## 0. Base de Referência Verificada (Fase 0)

Antes de propor novas capacidades, os seguintes fatos foram verificados diretamente no repositório e no ambiente local:

| Dimensão | Estado Verificado em `7287373` |
|---|---|
| **Repositório e CI** | PRs #20–#22 (`v0.6.2`), PR #23 (Etapa 6.3 — Governança de Egresso Cloud, `user_version = 19`) e PR #33 (Etapa 6.4A–D — Observabilidade, `user_version = 20`) integrados na `main` (`2cdd5ff`). |
| **Suítes de teste** | Backend: `487` itens no `pytest` (`485 passed, 2 skipped` no Windows; `>= 80%` cobertura no CI). Frontend: `17` suítes / `67` testes no Vitest. |
| **Hardware local medido** | CPU com `8` threads lógicas; `7,88 GB` de RAM total (`0,73 GB` livres na medição); GPU `NVIDIA GeForce MX110` (`2048 MiB` / `2 GB` VRAM). **Decisão operacional atual:** o Cockpit utiliza agentes generativos `ON` (nuvem) e processamento local determinístico. O suporte à execução de LLMs locais está fora do escopo atual, mas poderá ser reavaliado em fases futuras, mediante análise de viabilidade técnica, segurança e custos. Não existe fallback automático entre os modos `ON` e `OFF`; qualquer mudança de modalidade exige nova avaliação e autorização. |
| **Autenticação local atual** | `api/session_auth.py` implementa `bootstrap_code` único em memória → cookie `HttpOnly; SameSite=Strict`, CSRF e `POST /api/session/logout`. `SessionContext.to_audit_dict()` (chamado em `api/app.py` e `api/l3_routes.py`) separa `declared_actor` e `authenticated_principal`, mantendo `human_confirmation_evidence = None` até haver canal independente de confirmação humana. |

> *Nota de atualização (pós-Etapa G):* posteriormente à medição acima, a Etapa G (Governed Access Layer / MCP read-only, PR #39, `PRAGMA user_version = 21`) foi integrada na `main`. A tabela acima preserva integralmente o registro histórico da Fase 0.

---

## 1. Visão, Escopo de Apresentação e Dupla Lente

**Context Cockpit — Reino da Inteligência** organiza na interface uma sociedade híbrida de **serviços determinísticos locais** (0 LLM) e **agentes de IA em nuvem (`ON`)**, governada por uma autoridade humana soberana.

### Separação entre Motor Técnico e Camada do Reino

- **No backend, banco SQLite, APIs e contratos Pydantic:** permanecem exclusivamente nomes e conceitos de engenharia (`MissionEnvelope`, `AgentGateway`, `AgentRunEvent`, `ConstitutionPolicy`). Não se introduzem nomes monárquicos em tabelas ou contratos técnicos.
- **Na interface (UI) e em futuras fichas conceituais `agents/` (estrutura futura, ainda inexistente na `main`):** o Reino apresenta os mesmos dados reais de forma intuitiva:
  - *Primeiro-Ministro* = representação visual do orquestrador;
  - *Ministérios* = agrupamentos de responsabilidades na UI;
  - *Habitantes* = representação visual de serviços ou agentes reais;
  - *Censo* = registro técnico de serviços e agentes;
  - *Diário do Reino* = linha do tempo de eventos reais;
  - *Gabinete do Soberano* = fila de decisões que exigem autorização humana.
- **Regra de ouro:** nunca construir funcionalidades só para embelezar a metáfora.

### Cinco Princípios de Concepção

1. **Identidade:** todo habitante possui nome, papel institucional e responsabilidades definidas.
2. **Competência:** cada habitante tem capacidades, modos suportados e limites conhecidos.
3. **Governo:** instituições, hierarquias e regras explícitas organizam a atuação.
4. **Trabalho real:** toda atividade executada usa mecanismos reais do sistema.
5. **Prestação de contas:** toda atividade relevante deixa registro e evidência verificável.

### Dupla Lente na Interface: Modo Fantasia ↔ Modo Normal (sem duplicar código ou dados)

> **Regra oficial de produto e UX:** **Modo Fantasia (*Reino da Inteligência*)** e **Modo Normal** não são dois produtos, duas arquiteturas nem dois conjuntos de dados. São duas apresentações da mesma plataforma sobre o mesmo SQLite e backend técnico neutro.

| Conceito | Modo Fantasia — *Reino da Inteligência* | Modo Normal (técnico) |
|---|---|---|
| Painel principal | Observatório Real | Execution Observatory |
| Lista de agentes/serviços | Censo do Reino | Agent & Service Registry |
| Estrutura de times | Organograma | Institutional & Delegation Graph |
| Linha do tempo | Diário do Reino | Audit & Event Log |
| Fila de decisões humanas | Gabinete do Soberano | Approval Gate |
| Modelos, recursos e custos | Infraestrutura do Reino | Runtime & Provider Infrastructure |
| Seleção de perfil / provedor `ON` | Central de Despacho | Execution Router |

---

## 2. População Híbrida, Identidade e Censo

Nem todo habitante é um LLM. No escopo operacional atual, operamos exclusivamente com **duas naturezas** sob as mesmas regras constitucionais (com possibilidade futura de reavaliar LLMs locais, sem compromisso de implementação agora):

| Natureza | Como executa | Custo de LLM | Papel principal |
|---|---|---|---|
| **Habitantes Determinísticos (Locais)** | Serviços Python, analisadores estáticos, regras e validadores | Zero (0 tokens, 0 VRAM) | Validação de caminhos, sigilo, compilação de contexto, execução isolada, coleta de sinais e testes |
| **Agentes de IA (`ON` / Nuvem)** | Provedores/harnesses externos via API | Custo financeiro / cota externa | Exploração, síntese, arquitetura, implementação (`proposal_only`) e revisão — sempre **após** habilitação da barreira de egresso (Etapa 6.3) |

### Separação entre Identidade e Execução

- **Habitante:** identidade institucional na UI (nome, cargo, ministério, equipe).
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

## 3. Governo e Organograma

A **Casa Real** representa a autoridade soberana, a Constituição e os mecanismos de confirmação humana. As pastas técnicas ficam subordinadas à coordenação do **Primeiro-Ministro**, evitando confundir autoridade política com execução técnica:

```
SOBERANO (Você — autoridade humana suprema)
  ├── CASA REAL (Autoridade soberana, Constituição e Selo Real — sessão e confirmação humana)
  └── PRIMEIRO-MINISTRO (Representação visual do orquestrador; coordenação técnica sem autoridade soberana)
        ├── PASTAS TÉCNICAS ATIVAS (operando via serviços determinísticos; sem agentes ON residentes ainda)
        │     ├── Governo e Coordenação (planejamento, envelope de missão e gateway)
        │     ├── Conhecimento e Contexto (memória de engenharia e compilação)
        │     ├── Segurança e Defesa (fronteiras, isolamento e proteção de recursos/skills)
        │     ├── Justiça e Fiscalização (verificação de propostas, sinais e evolução)
        │     └── Operações e Desenvolvimento (execução e integração — separados)
        └── POSTOS PLANEJADOS ("vagos" no organograma até existir implementação)
              ├── Inteligência (função definida antes de criar especialistas: exploração, pesquisa arquitetural e diagnóstico em modo consultivo)
              └── Infraestrutura e Recursos (vago; hoje só há banco, falta medidor de provedores/tokens/cota)
```

### Separação entre Hierarquia Institucional e Hierarquia Operacional

1. **Hierarquia Institucional:** define lotação na UI (ministério → equipe → superior institucional).
2. **Hierarquia Operacional:** define quem delegou uma tarefa a quem durante uma missão específica (`parent_event_id` / árvore de delegação).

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
4. O backend grava o Selo Real com **identificador de uso único**, **TTL curto**, vínculo ao **pacote completo**, à **sessão autenticada**, à **operação autorizada**, ao **seu escopo** e ao **`payload_hash`**.
5. A verificação ocorre **imediatamente antes da execução ou integração**: o Runtime revalida se o pacote mantém o mesmo `payload_hash`, escopo e operação autorizada, se o selo não venceu e se ainda não foi consumido; qualquer divergência aborta com `409 Conflict`.

**Testes de aceite do Selo Real:** reutilizar um selo falha; selo vencido falha; alterar o pacote depois do selo falha.

---

## 5. Modelo de Execução (`Determinístico` + `ON` Cloud)

No escopo atual, todo raciocínio generativo acontece **`ON` (nuvem)** sob governança de egresso, sustentado por processamento **determinístico local** em Python. Não existe fallback automático entre os modos `ON` e `OFF`; qualquer mudança de modalidade futura exigirá nova avaliação e autorização:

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

## 6. Censo Inicial do Reino (Mapeamento Histórico de 11 Unidades Funcionais em `7287373`)

Natureza de todas abaixo: **Determinístico (local, 0 tokens)**. *Nota histórica: este mapeamento inicial foi realizado sobre o commit `7287373` (anterior às integrações `6.3` e `6.4` na `main` `2cdd5ff`).*

> **Nota de rigor:** o fato de cada unidade abaixo estar associada a um módulo Python existente **não** comprova que ela já opere como unidade independente com ciclo de vida ou eventos próprios. Trata-se de **11 unidades funcionais determinísticas mapeadas** por responsabilidade, a serem confirmadas na Fase 3 antes de qualquer instrumentação individual.

| # | Habitante | Módulo real (`src/cockpit/`) | Instituição |
|---|---|---|---|
| 1 | **Chanceler da Sessão** | `api/session_auth.py` | Casa Real |
| 2 | **Planejador do Gabinete** | `services/planner.py` + `services/mission_envelope.py` | Governo e Coordenação |
| 3 | **Porteiro dos Agentes** | `services/agent_gateway.py` | Governo e Coordenação |
| 4 | **Arquivista de Memória** | `services/engineering_memory.py` | Conhecimento e Contexto |
| 5 | **Compilador Real** | `services/compiler.py` | Conhecimento e Contexto |
| 6 | **Guardião das Fronteiras** | `services/repo_root_guard.py` | Segurança e Defesa |
| 7 | **Construtor de Isolamento** | `services/workspace_isolation.py` | Segurança e Defesa |
| 8 | **Verificador de Propostas** | `services/agent_proposal.py` | Justiça e Fiscalização |
| 9 | **Auditor de Sinais** | `services/operational_signals.py` + `services/evolution_snapshots.py` | Justiça e Fiscalização |
| 10 | **Executor** | `services/mission_executor.py` | Operações e Desenvolvimento |
| 11 | **Integrador** | `services/workspace_integration.py` | Operações e Desenvolvimento |

- **Incorporado:** `services/skill_resource_governance.py` atua como capacidade interna de **Segurança e Defesa**, sem identidade independente no Censo.
- **Componente compartilhado:** `services/governance.py` permanece como biblioteca compartilhada de regras (aprovação, desambiguação, diff, hashes e segredos), sem ocupar posição artificial no Censo.
- **Separação preservada:** `Arquivista de Memória` e `Compilador Real` permanecem distintos (guardar memória ≠ compilar contexto para uma missão), assim como `Executor` e `Integrador` (Art. III). Antes de instrumentar eventos na Fase 3, confirmar se cada uma das 11 unidades funcionais mapeadas realmente opera como unidade distinta e observável.

### Postos Planejados (sem implementação ativa ainda)
- **Inteligência:** função institucional definida antes da criação de qualquer especialista: exploração de código, pesquisa arquitetural, diagnóstico de riscos e recomendações técnicas em modo consultivo (`read-only` / `proposal_only`). Permanece vago até existir a primeira ficha `agents/` e adaptador `ON` correspondente.
- **Infraestrutura e Recursos:** vago até existir o medidor de cota diária por harness, provedores `ON` e consumo registrado (hoje existem apenas `repositories/database.py` e `repositories/store.py`).

---

## 7. Observabilidade Real, Trajetória-Alvo e Registro de Eventos

Hoje **nenhum** habitante emite `AgentRunEvent` (essa tabela/contrato ainda não existe no código).

### Trajetória completa de 1 missão — **Fluxo-Alvo Futuro**

> **Aviso de escopo:** o traçado abaixo é um **cenário de referência (fluxo-alvo)** para a camada narrativa da UI. A barreira pré-egresso da Etapa 6.3, a correlação/observabilidade da Etapa 6.4 e a Governed Access Layer read-only (Etapa G) já estão implementadas na `main`, enquanto a apresentação unificada **Modo Fantasia ↔ Modo Normal** permanece planejada para a Etapa 7.0.

1. `session.opened` → `mission.received` (Chanceler da Sessão → Orquestrador / Primeiro-Ministro)
2. `boundary.checked` → `envelope.sealed` (Guardião das Fronteiras → Planejador do Gabinete)
3. `context.compiled` → `egress.checked` (Compilador Real → barreira pré-egresso da Etapa 6.3)
4. `agent.invoked` → `proposal.created` (Porteiro dos Agentes → Especialista `ON` em `proposal_only`)
5. `proposal.verified` *(ou `proposal.rejected`)* (Verificador de Propostas)
6. `seal.requested` → `seal.granted` *(ou `seal.expired`)* (Casa Real / Gabinete do Soberano)
7. `workspace.materialized` → `execution.started` → `execution.finished` → `integration.done` (Construtor de Isolamento → Executor → Integrador)
8. `snapshot.recorded` → `mission.completed` (Auditor de Sinais → fechamento formal)

### Eventos de arco e regra de conclusão

- **Eventos de arco da missão:** `mission.received`, `proposal.created`, `mission.completed`, `mission.failed`, além de eventos específicos para desfechos distintos (`mission.rejected`, `mission.cancelled`, `mission.intervention_required`) — sem mascarar rejeição ou cancelamento como `mission.failed`.
- **Regra de `mission.completed`:** `mission.completed` **não** significa que o agente terminou de responder; só ocorre quando o resultado real da missão foi atingido conforme os critérios (ex.: patch integrado e verificações concluídas). Proposta não aprovada ou integração rejeitada encerra como missão **não integrada**, não como `mission.completed`.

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

## 8. Critérios de Rigor e Sequência de Trabalho

### Regras de rigor
- Não usar `4×`/`15×` de tokens, `36,94%` de falhas ou `30%` de janela como constantes universais.
- Não citar referências bibliográficas sem conferência direta de URL/DOI.
- Não apresentar como ativo o que é posto planejado, nem confundir decodificação estruturada com correção semântica.

### Sequência de Trabalho (planejamento futuro — não substitui o Roadmap técnico)

> **Aviso de escopo:** a sequência abaixo registra apenas a **direção futura** para o Reino; **não** substitui o `ROADMAP.md` técnico do Context Cockpit nem autoriza antecipar a implementação de código ou a criação de agentes. O projeto continua seguindo seu planejamento técnico normal.

| Fase | Foco | Critério de conclusão |
|---|---|---|
| **Fase 0–1 (concluída)** | Base verificada + consolidação inicial (`PROJETO_INSTITUCIONAL_REINO.md`, PR #22) | Visão UI-only, Constituição e mapeamento funcional |
| **Fase 2 — Segurança `ON` (Etapa 6.3)** | **Implementado na `main` (PR #23, `user_version = 19`):** política pré-egresso *fail-closed*, exclusão física de `forbidden_paths`, Selo Real e auditoria append-only (com riscos residuais documentados no `OpenCodeAdapter`) | Arquivo `forbidden_paths` excluído antes de exposição ao agente `ON` |
| **Fase 3 — Observabilidade (Etapa 6.4A–D)** | **Implementado na `main` (PR #33, `2cdd5ff`, `user_version = 20`):** `proposal_attempts`, `run_skill_usages`, correlação, métricas NDJSON *fail-closed*, `ObservabilitySummary`, sinais e snapshots | Telemetria rastreável pronta para alimentar a UI futura |
| **Fase 4 — Experiência Normal ↔ Fantasia (Etapa 7.0)** | **Planejado:** alternância oficial **Modo Normal ↔ Modo Fantasia (*Reino da Inteligência*)** no frontend sobre 100% o mesmo backend neutro | Cada tela respondendo sobre dados reais sem alterar a arquitetura |
| **Fase 5 — Primeiros Agentes `ON` + Piloto Pareado** | Primeiras fichas conceituais `agents/` (estrutura futura, ainda inexistente na `main`) em modo `ON` + **piloto pareado (6 pares)** comparando agente único vs. delegação (tokens, retrabalho, sucesso), com metas/limiares pré-registrados e resultado possível `"inconclusivo"` | Piloto exploratório para estimar resultados e orientar experimentos maiores (não tratado como evidência estatística definitiva) |
