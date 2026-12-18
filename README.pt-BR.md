<div align="right">

[English](README.md) | **Português (Brasil)**

</div>

# Context Cockpit

### Inteligência de Engenharia e Governança de Contexto Local-First para Agentes de Código Autônomos

[![CI](https://github.com/teeagohenrique/context-cockpit/actions/workflows/ci.yml/badge.svg)](https://github.com/teeagohenrique/context-cockpit/actions/workflows/ci.yml)
[![CodeQL](https://github.com/teeagohenrique/context-cockpit/actions/workflows/codeql.yml/badge.svg)](https://github.com/teeagohenrique/context-cockpit/actions/workflows/codeql.yml)
[![OpenSSF Scorecard](https://api.scorecard.dev/projects/github.com/teeagohenrique/context-cockpit/badge)](https://scorecard.dev/viewer/?uri=github.com/teeagohenrique/context-cockpit)

> **Estrela Guia:** Antes de gastar tokens, decidir o que a IA precisa saber, impor fronteiras explícitas e manter cada decisão, proposta e resultado rastreável.

O **Context Cockpit** é um **ambiente local-first de inteligência de engenharia e governança** orientado a projetos. Ele conecta **Intenção → Conhecimento e Epistemologia → Decisão → Autorização → Execução → Evidência e Resultado**, organizando memória técnica versionada, decisões arquiteturais (ADRs), compilação determinística de contexto, limites de missão, governança pré-egresso *fail-closed* (Etapa 6.3), observabilidade e métricas (Etapa 6.4) e execução isolada. Cada etapa possui significado próprio e nenhuma implica automaticamente a seguinte: intenção não concede autoridade; conhecimento não aprova decisões; decisão não concede autorização; autorização não comprova execução; execução não comprova resultado.

> **Princípio Central:** *Autonomia por padrão. Governança contínua. Autocorreção antes da escalada. Intervenção humana por exceção. Autoaperfeiçoamento nunca equivale a autogovernança.*

---

## Por que o Context Cockpit existe?

Agentes de código geram alterações e executam comandos com rapidez, mas a engenharia confiável falha quando a governança depende apenas do texto do prompt:

1. **Contexto sem validade verificada:** agentes raramente sabem quais decisões arquiteturais estão ativas, substituídas ou sustentadas por evidências.
2. **Fronteiras frágeis:** instruir um agente em texto a não tocar em um diretório não é uma barreira real do sistema operacional.
3. **Autoridade misturada:** a saída de um agente é frequentemente confundida com permissão implícita para executar ou integrar patches.
4. **Perda de memória entre sessões:** decisões, restrições, falhas técnicas e evidências de validação desaparecem entre conversas e ferramentas.

O Context Cockpit separa **o que uma missão pode saber e fazer (Control Plane)**, **como agentes externos propõem trabalho (Agent Gateway)** e **como execuções autorizadas são isoladas e verificadas (Execution Runtime)**.

---

## Arquitetura

```mermaid
flowchart TB
  H["Operador Humano<br/>Intenção · Limites de Risco · Exceções"]
  UI["Interface Web Local<br/>React · TypeScript"]

  subgraph CP["Control Plane (Python · FastAPI · SQLite)"]
    AUTH["Sessão Local & Fronteira HTTP<br/>Bootstrap Único · Cookie HttpOnly · CSRF"]
    MEM["Engineering Memory & ADRs<br/>Validade · Versão · Governança N3"]
    PLN["Controlled Planner & Context Compiler<br/>Seleção Determinística de Contexto"]
    ME["MissionEnvelope<br/>allowed/forbidden paths · Hash de Integridade"]
    DB[("SQLite Local<br/>Transações Atômicas · PRAGMA user_version")]
  end

  subgraph GW["Fluxo 1 — Agent Gateway (proposal_only)"]
    PS["AgentProposalService<br/>Autoverificação Fail-Closed · resolution_kind"]
    AD["ExternalAgentAdapter<br/>Contrato Neutro de Provedor"]
    AG["Harness / Agente Externo<br/>OpenCodeAdapter (e futuros adapters)"]
  end

  subgraph RT["Fluxo 2 — Execution Runtime (Isolado no Windows)"]
    EX["MissionExecutorService<br/>Apenas Execução Autorizada"]
    ISO["WorkspaceIsolation & Integration<br/>Escopo · Drift · Repo Root Guard"]
    WIN["Isolamento Windows<br/>AppContainer · Win32 ACL · Job Objects"]
  end

  EV["Evidence · Operational Signals · Evolution Snapshots"]

  H --> UI --> AUTH --> CP
  CP <--> DB
  MEM --> PLN --> ME
  ME -- "VALIDATED / AUTHORIZED" --> PS
  PS <--> AD
  AD <--> AG
  PS -- "patch_integrated = False" --> EV
  ME -- "Execução Explicitamente Autorizada" --> EX
  EX --> ISO --> WIN --> EV
  EV -. "Retorno rastreável para próximas missões" .-> MEM
```

### Modelo de Governança em Cinco Papéis

| Papel | Responsabilidade |
|---|---|
| **Control Plane (Cockpit)** | Estabelece objetivos, contexto determinístico, memória versionada, epistemologia, validade de decisões, políticas, governança de egresso, escopo e rastreabilidade. |
| **Agent Gateway** | Fornece contratos neutros (`ExternalAgentAdapter`) para integrar agentes externos sem transferir autoridade para ampliar permissões ou aprovar a própria entrega. |
| **Harness / Agente** | Conduz o ciclo operacional de desenvolvimento, escolhe estratégias/ferramentas, verifica resultados e corrige falhas técnicas dentro dos limites delegados. |
| **Execution Runtime** | Aplica controles técnicos de acesso a arquivos, processos, recursos e rede conforme o perfil autorizado. |
| **Operador Humano** | Define intenção, critérios de aceitação e fronteiras de risco; é acionado apenas diante de decisões genuinamente humanas, exceções à política ou operações fora da autoridade delegada. |

### Cinco Invariantes Arquiteturais

1. `intervention_required = False` não implica `execution_authorized = True`.
2. `proposal_valid = True` não implica `patch_integrated = True`.
3. Descoberta ou relevância de informação não concede autoridade.
4. Autonomia operacional não significa permissão irrestrita.
5. Proposta válida não significa execução aprovada.

### Princípios Complementares de Governança

- **Autocorreção antes da escalada**, exclusivamente dentro das permissões previamente autorizadas.
- **Autoaperfeiçoamento não significa autogovernança.**
- O Cockpit pode identificar falhas e propor melhorias, mas não redefinir autonomamente políticas, permissões ou autoridade.

### Conhecimento, Epistemologia e Modos de Apresentação na UI

- **Epistemologia e Memória Governada:** Distingue fatos observados, inferências, hipóteses, normas estabelecidas, decisões aprovadas e evidências. Conceitualmente, a **Memória Governada** é o núcleo versionado do conhecimento e o **Mapa Vivo** é uma projeção do estado do projeto (não uma fonte primária de verdade).
- **Modos Normal e Fantasia (Planejados para a Etapa 7.0):** A interface oferecerá **Modo Normal** (nomenclatura técnica) e **Modo Fantasia — Reino da Inteligência** (camada narrativa) sobre **100% o mesmo backend neutro, APIs e banco SQLite**.

---

## Principais Decisões de Engenharia e Trade-offs

| Área | Escolha no Context Cockpit | Motivação e Trade-off Assumido |
|---|---|---|
| **Persistência** | SQLite local (`PRAGMA user_version = 20`) + `BEGIN IMMEDIATE` | Infraestrutura central de continuidade, memória, auditoria e governança a custo operacional zero (`LOCAL_ONLY`); garante transições atômicas (`409 Conflict` em corrida ou divergência de hash) sem manter transação aberta durante chamadas lentas a agentes externos. |
| **Autenticação Local** | `bootstrap_code` único em memória → cookie `HttpOnly; SameSite=Strict` | Bloqueia processos locais não autenticados em `127.0.0.1` sem gravar segredos em disco; registra `human_confirmation_evidence = None` enquanto não houver canal independente de confirmação humana. |
| **Integração de Agentes** | Contrato neutro `ExternalAgentAdapter` em `proposal_only` + `resolution_kind` tipado | Separa verificação de proposta de autoridade de execução e substitui aprovações manuais repetitivas por escalada por exceção (`CONTINUE_AUTONOMOUSLY`, `RETRY_AUTONOMOUSLY`, `BLOCK_EFFECT`, `REQUEST_HUMAN_DECISION`, `STOP_MISSION`). |
| **Contenção de Filesystem e Processos** | `repo_root_guard` canônico (`FILE_ATTRIBUTE_REPARSE_POINT` / `is_junction` no Windows) + `dir_fd` / `O_NOFOLLOW` (POSIX) + Win32 Job Objects | Bloqueia directory junctions NTFS, symlinks, path traversal e processos filhos órfãos na camada do SO, sem confiar em instruções textuais no prompt. |
| **Recuperação de Contexto** | Compilação determinística (ADRs, memória aprovada, hashes) em vez de RAG obrigatório | Relevância semântica não equivale a validade ou autorização; evita complexidade de banco vetorial antes de lacunas comprovadas por evidência. |

---

## Modelo de Ameaças e Fronteiras de Segurança

> Os controles são complementares — nenhum hash, validador, sandbox ou análise estática garante segurança isoladamente.

| Ameaça / Vetor | Controle Implementado | Fronteira / Limitação Explícita |
|---|---|---|
| **Processo local se autoautorizando via API em loopback** | Bind restrito a `127.0.0.1`; `bootstrap_code` único e atômico (`threading.Lock` + `hmac.compare_digest` + TTL); sessão em memória via cookie `HttpOnly; SameSite=Strict` + proteção CSRF + `POST /api/session/logout`; auditoria server-side (`human_confirmation_evidence = None`). | Processos sob a mesma conta de usuário do SO compartilham a fronteira de confiança do usuário; isolamento pleno exige executar agentes externos sob AppContainer ou conta padrão separada. |
| **Escape via path traversal, symlink ou junction NTFS** | `repo_root_guard` impõe contenção estrita sob `project.source_root` (`os.path.realpath`, prefixo canônico, `Path.is_symlink()`, além de `Path.is_junction()` e `FILE_ATTRIBUTE_REPARSE_POINT` no Windows). Separadamente, a leitura POSIX de recursos em `skill_resources.py` usa `dir_fd` + `O_NOFOLLOW` + `O_DIRECTORY` + `fstat`/`S_ISREG` (e `workspace_isolation.py` usa `O_NOFOLLOW` + `S_ISREG`). | `repo_root_guard` valida caminhos `repo_root` contra `project.source_root`; as guardas POSIX com `dir_fd`/`O_NOFOLLOW` aplicam-se às operações de leitura de arquivos em `skill_resources.py` e `workspace_isolation.py`. |
| **Saída malformada ou processos órfãos do agente** | `AgentProposalService` aplica verificação *fail-closed* (hashes determinísticos de requisição/contexto/saída, `detect_secrets`, escopo de caminhos); `OpenCodeAdapter` aplica parser NDJSON *fail-closed* e teardown via Win32 Job Objects. O Execution Runtime no Windows usa AppContainer, ACLs Win32 e Job Objects (`503` fora do Windows). | `OpenCodeAdapter` opera em `proposal_only` (`patch_integrated = False`) e possui riscos residuais documentados na Etapa 6.3: executa sem AppContainer, token restrito ou bloqueio de rede em nível de SO (apoiado em `opencode.json` `deny_all`, `_oc_work` vazio, `_build_minimal_env` e Win32 Job Object). |
| **Vazamento de dados sensíveis para modelos em nuvem** | **Implementado na Etapa 6.3 (`main`):** política pré-egresso *fail-closed* (`LOCAL_ONLY` vs. `CLOUD_ALLOWLISTED`), tabelas append-only `egress_authorizations`/`egress_decisions`, exclusão física de `forbidden_paths` antes da exposição do workspace e selo de uso único (`package_hash` + `human_confirmation_evidence`). | O núcleo roda 100% local em `LOCAL_ONLY` com custo zero e sem exigir API key de LLM. Provedores externos adicionais seguem condicionados à validação prática atrás das barreiras da Etapa 6.3. |

---

## Maturidade Atual e Roadmap

> Nenhum marco é declarado concluído apenas pela existência de código — a conclusão exige testes automatizados, fronteiras de segurança verificadas e evidências registradas. Capturas de tela da interface foram omitidas intencionalmente até a estabilização do novo layout da Etapa 7.0.

| Marco / Capacidade | Escopo | Estado Atual |
|---|---|---|
| **L1–L4 + N3 (ADR-018)** | Memória de Engenharia versionada, ADRs, compilador determinístico de contexto, Planejamento Controlado, `MissionEnvelope`, Sinais Operacionais, Snapshots de Evolução e UI React | **Implementado na `main`** |
| **5B — Runtime e OpenCode Adapter** | `MissionExecutorService`, `WorkspaceIsolation`, `WorkspaceIntegration`, Runtime Windows (AppContainer, ACL, Job Objects), `OpenCodeAdapter` (`proposal_only`) | **Implementado na `main`** (Runtime nativo Windows; não-Windows retorna `503` na rota de execução) |
| **5C — Validação Comparativa Local** | Protocolo experimental A/B cego v1.0 e baselines (`init-t1`–`init-t4`) | **Pausado / Inconclusivo** (limitações do ambiente local) |
| **6.2 — Gateway, Fronteira HTTP e Contenção de Caminhos** | Contrato neutro `agent_gateway.py`, sessão `HttpOnly` com bootstrap único, CSRF, autorização atômica em SQLite, `AgentProposalService`, `repo_root_guard` canônico (PR #20) | **Implementado na `main`** |
| **6.3 — Governança de Egresso para Nuvem** | Política *fail-closed* `LOCAL_ONLY` / `CLOUD_ALLOWLISTED`, classificação de dados, exclusão física de `forbidden_paths`, selo de uso único e auditoria append-only (`user_version = 19`) | **Implementado na `main`** (com riscos residuais documentados no `OpenCodeAdapter`) |
| **6.4 (6.4A–D) — Observabilidade, Correlação e Métricas** | `proposal_attempts`, `run_skill_usages`, correlação `/propose` ↔ `/execute`, parser NDJSON *fail-closed*, `ObservabilitySummary` puro, `/observability`, sinais e snapshots sem delta falso (`user_version = 20`) | **Implementado na `main`** (`2cdd5ff`; suíte completa `485 passed, 2 skipped, 0 failed` validada em `8c902bd` / CI do PR #33; `487` itens coletados e `14` testes direcionados confirmados pós-merge em `2cdd5ff`; `67` testes frontend) |
| **6.5–6.6 — Experimentação e Destilação Determinística** | Experimentação condicionada a evidências, evolução governada, eficiência e destilação determinística | **Planejado** |
| **7.0 — Observatório Real e Modos Normal / Fantasia** | Interface unificada **Modo Normal ↔ Modo Fantasia (*Reino da Inteligência*)** sobre o mesmo backend neutro | **Planejado** |
| **Horizonte Experimental / Condicional** | Grafo mínimo de conhecimento e impacto em SQLite (somente leitura; nunca concede autoridade), especialização progressiva estilo Swarm, segundo harness externo, RAG e provedores cloud adicionais atrás da 6.3 | **Experimental / Condicional** (condicionado a evidências) |

---

## Stack Tecnológica

- **Backend:** Python 3.11+ (validado em 3.12 no CI), FastAPI, Pydantic, SQLite (migrações via `PRAGMA user_version = 20`)
- **Frontend:** React, TypeScript, Vite, Vitest
- **Qualidade e Segurança:** Pytest (`487` itens coletados em `2cdd5ff`; suíte completa `485 passed, 2 skipped, 0 failed` validada em `8c902bd` / CI do PR #33, piso de cobertura `>= 80%` no CI), Ruff, Vitest (`17` suítes / `67` testes), GitHub Actions CI, CodeQL (Python + JS/TS), OpenSSF Scorecard (`7.1/10`)
- **Isolamento no Runtime Windows:** AppContainer, Win32 ACLs (`win_acl`), Job Objects, `FILE_ATTRIBUTE_REPARSE_POINT`

---

## Como Executar Localmente

### Requisitos

- Python compatível com `pyproject.toml` (3.11+; testado em 3.12 no CI)
- Node.js e npm (para build e testes do frontend React)
- Git
- Windows 10/11 (necessário apenas para execução isolada via Win32 AppContainer / Job Objects; Control Plane, API, frontend e testes de domínio rodam em Linux e Windows)

### 1. Instalação

```bash
python -m pip install -e ".[api,dev]"
npm --prefix frontend ci
npm --prefix frontend run build
```

### 2. Iniciar o Cockpit

```bash
python -m cockpit --open
```

O servidor sobe restrito exclusivamente a `127.0.0.1` e exibe uma URL única de bootstrap (`http://127.0.0.1:8000/?bootstrap=<code>`) para estabelecer o cookie de sessão `HttpOnly` em memória e redirecionar para `/`. Nenhuma API key de LLM é necessária para executar o núcleo do Cockpit.

> Não exponha o servidor local diretamente a uma rede externa.

### 3. Executar Testes e Lint

```bash
pytest -q
ruff check src tests examples
npm --prefix frontend test
npm --prefix frontend run build
```

---

## Dados Locais e Backup

Todos os projetos, memórias, decisões, envelopes e evidências ficam em um único arquivo SQLite ignorado pelo Git: `data/cockpit.db`. As migrações de schema são aplicadas automaticamente de forma atômica via `PRAGMA user_version`.

Backup (PowerShell — encerre o servidor antes com `Ctrl+C`):

```powershell
Copy-Item data\cockpit.db "data\cockpit-backup-$(Get-Date -Format yyyyMMdd-HHmm).db"
```

Para restaurar, encerre o servidor e substitua `data\cockpit.db` pela cópia desejada.

---

## Documentação

As especificações técnicas e registros históricos ficam organizados em `docs/`:

- [Visão do Produto](docs/VISION.md)
- [Princípios e Hipóteses do Produto](docs/PRINCIPIOS_HIPOTESES_PRODUTO.md)
- [Roadmap do Produto](docs/ROADMAP.md)
- [Especificação de Produto e Engenharia (Baseline Histórica do MVP)](docs/PRODUCT_SPEC.md)
- [Projeto Institucional — Reino da Inteligência (Modos Normal / Fantasia)](docs/PROJETO_INSTITUCIONAL_REINO.md)
- [Modelo de Domínio](docs/DOMAIN_MODEL.md)
- [Contratos de Arquitetura](docs/architecture/CONTRACTS.md)
- [Architecture Decision Records (ADRs)](docs/ADR/)
- [Política de Segurança](SECURITY.md)
- [Guia de Contribuição](CONTRIBUTING.md)
