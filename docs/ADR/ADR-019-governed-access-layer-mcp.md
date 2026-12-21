# ADR-019 — Governed Access Layer e Cockpit Context MCP

- **Status:** Aprovado (Etapas D, E, F e G implementadas e verificadas)
- **Data:** 18 de dezembro de 2026
- **Branch:** `docs/adr-governed-access-layer-mcp` (a partir de `main` `b1c642e`)
- **Relacionado a:** `ADR-014` (fronteira read-only), `ADR-016` (revalidação de evidências por trecho), `docs/DOMAIN_MODEL.md`, `docs/architecture/CONTRACTS.md`, `docs/architecture/ARCHITECTURE_OVERVIEW.md`, `pyproject.toml` (dependências atuais), `database/schema.sql` (`user_version = 21` apos migration 021)

> **Nota normativa de abertura:** A aprovacao deste ADR consolida a arquitetura e os principios de governanca abaixo. A Etapa D (Governed Access Layer) foi implementada e verificada (D0-D5). A Etapa E (servidor MCP stdio como adaptador fino da GA) foi implementada e verificada. O servidor MCP e uma porta de entrada para a GA, nao uma segunda implementacao de governanca. A autenticacao Windows e outras infraestruturas permanecem como etapas futuras, sujeitas a decisao humana explicita e validacao tecnica (Etapa F em diante).

---

## 1. Contexto, Problema e Evidências Reais

O Context Cockpit (`main @ b1c642e`, `PRAGMA user_version = 20`) opera local-first sobre SQLite transacional com 31 tabelas e 24 triggers (`database/schema.sql:5`, `DOMAIN_MODEL.md:4`, `ARCHITECTURE_OVERVIEW.md:26`). Ele já consolida inteligência institucional, governança de egresso (Etapa 6.3, `user_version = 19`) e observabilidade (Etapa 6.4, `user_version = 20`), mas não oferece ainda uma interface institucional de conhecimento consumível por agentes externos sem copiar e colar blocos de contexto.

Esta ADR estabelece a **Governed Access Layer** como fronteira institucional de reutilização por MCP (inicialmente via `stdio`) e futuros protocolos (HTTP, UI própria, outros harnesses). Não implementa servidor MCP, não adiciona dependências, não altera schema e não cria migrations. Toda afirmação sobre código, schema, migrations e testes cita `arquivo:linha` real.

---

## 2. Fronteira do ADR: O que Decide vs. O que Não Decide

### O que este ADR DECIDE (congela)

| Item | Classificação | Fundamento |
|---|---|---|
| 5 responsabilidades arquiteturais (`Control Plane` ≠ `Governed Access Layer` ≠ `MCP Server` ≠ `Serviços institucionais` ≠ `CockpitRepository + SQLite`) | `[DECISÃO ARQUITETURAL CONGELADA PARA ADR]` | `ARCHITECTURE_OVERVIEW.md:12-18` (5 papéis como responsabilidades) |
| `Governed Access Layer` é independente de protocolo, mas **não** é um segundo Control Plane | `[DECISÃO ARQUITETURAL CONGELADA PARA ADR]` | Separação conceitual já aprovada |
| Separação revelação (Decisão 1, controle do Cockpit) vs. egresso posterior (Decisão 2, fora do `stdio`) | `[DECISÃO ARQUITETURAL CONGELADA PARA ADR]` | `egress_governance.py:346` só em despacho (`agent_proposal.py:426-438`) |
| Auditoria própria append-only, sem `egress_decisions`, falha pré-entrega bloqueia revelação | `[DECISÃO ARQUITETURAL CONGELADA PARA ADR]` | `egress_decisions` exige `envelope_id` NOT NULL + `package_hash` NOT NULL (`schema.sql:696-698`) |
| `operational_authorization` orientada à finalidade com integridade individual | `[DECISÃO ARQUITETURAL CONGELADA PARA ADR]` | Separa autorização concedida vs. operacionalmente utilizável |
| `get_compiled_context` adiado para Etapa G | `[DECISÃO ARQUITETURAL CONGELADA PARA ADR]` | Maior risco de egresso transitivo; decisão de segurança na Etapa G |
| `get_approved_skill` adiado para pós-N3/L3 | `[DECISÃO ARQUITETURAL CONGELADA PARA ADR]` | Não há uso no runtime L3; investigação específica necessária |

### O que este ADR explicitamente NÃO decide

| Item | Classificação | Justificativa |
|---|---|---|
| Mecanismo de provisionamento de credencial no Windows (handshake vs. variável de ambiente vs. processo filho) | `[DECISÃO HUMANA PENDENTE]` | handshake vs. env var vs. processo filho não definido |
| Tabela concreta de auditoria de leitura (campos, nomes de triggers, migration futura) | `[DECISÃO HUMANA PENDENTE]` | Design da tabela própria ainda não definido |
| Adoção definitiva do SDK `mcp` | `[ADOTADO COMO EXTRA OPCIONAL NA ETAPA E]` | Extra opcional `mcp = ["mcp==2.3.0"]` em `pyproject.toml`, pinado com hashes em `requirements-ci.txt` |
| Contratos de resposta detalhados (campos opcionais vs. obrigatórios) | `[DECISÃO HUMANA PENDENTE]` | Detalhamento dos envelopes de resposta ainda em aberto |
| Política para múltiplos envelopes `AUTHORIZED` simultâneos | `[DECISÃO HUMANA PENDENTE]` | Lacuna documentada na matriz de estados; não coberta por teste existente |
| Mitigação de *prompt injection* | `[DECISÃO HUMANA PENDENTE]` | Classificada como não mitigada / pendente de projeto e validação |

---

## 3. Arquitetura Consolidada em 5 Responsabilidades

```
┌─────────────────────────────────────────────────────────────────────┐
│ 1. Control Plane — políticas, decisões, autorizações institucionais │
│  Única fonte de autoridade sobre o que pode ser acessado.            │
│  (planner.py, mission_envelope.py, egress_governance.py, store.py)  │
└──────────────────────┬──────────────────────────────────────────────┘
                       ▼
┌─────────────────────────────────────────────────────────────────────┐
│ 2. Governed Access Layer — fronteira institucional de aplicação     │
│  Aplica políticas do Control Plane ao pedido concreto de acesso.    │
│  Pode manter registros técnicos de clientes/credenciais locais,     │
│  mas NÃO inventa políticas próprias nem cria segunda fonte de       │
│  verdade para permissões.                                            │
│  (identidade, escopo, autorização, política de revelação,           │
│   proveniência, sanitização, limites, auditoria de acesso)          │
└──────────────────────┬──────────────────────────────────────────────┘
                       ▼
┌─────────────────────────────────────────────────────────────────────┐
│ 3. MCP Server — adaptador de transporte/protocolo                   │
│  SDK oficial `mcp`, stdio, contratos, ciclo de vida, JSON-RPC 2.0   │
│  NÃO conhece tipos de domínio do Cockpit, não acessa SQLite         │
└──────────────────────┬──────────────────────────────────────────────┘
                       ▼
┌─────────────────────────────────────────────────────────────────────┐
│ 4. Serviços institucionais (leitura read-only)                      │
│  Compiler, Mission Envelope, Governance, Observability, Project    │
│  Intelligence                                                        │
└──────────────────────┬──────────────────────────────────────────────┘
                       ▼
┌─────────────────────────────────────────────────────────────────────┐
│ 5. CockpitRepository + SQLite                                       │
│  Único gateway de leitura ao banco (`user_version = 21`);           │
│  registros de governança append-only                                │
└─────────────────────────────────────────────────────────────────────┘
```

**Invariante de dependência (ADR):** toda operação MCP que revele dados institucionais deve atravessar a `Governed Access Layer`. O MCP Server **não** chama diretamente `store.py`, `compiler.py`, `mission_envelope.py` ou qualquer serviço institucional para produzir respostas, contornando a camada governada. Isso vale para ferramentas iniciais e futuras.

---

## 4. Semântica Fechada das 3 Peças Críticas

### 4.1 Consulta de estado do envelope: `current_envelope`, `operational_authorization`, `envelope_integrity`

**Evidências na máquina de estados e testes (`arquivo:linha`):**

| Item | Evidência | Constatação |
|---|---|---|
| Estados do envelope | `src/cockpit/domain/enums.py:174-182` (`DRAFT`, `VALIDATED`, `AUTHORIZED`, `DISPATCHED`, `COMPLETED`, `INTERRUPTED`, `SUPERSEDED`, `REJECTED`) | Não existe status `ACTIVE` |
| Matriz de transições | `src/cockpit/services/mission_envelope.py:24-52` (`ALLOWED_TRANSITIONS`) | Terminais: `COMPLETED`, `INTERRUPTED`, `SUPERSEDED`, `REJECTED` (frozenset vazio) |
| Replanejamento | `src/cockpit/services/mission_envelope.py:424-563` (`replan_envelope`) | Cria novo `DRAFT` com `envelope_version+1` (linha 464) e `supersedes_envelope_id=current.id` (linha 465); marca anterior como `SUPERSEDED` (linha 538-546); `REPLAN_SOURCE_STATUSES = {VALIDATED, AUTHORIZED}` (linha 54-56) |
| Persistência atômica | `src/cockpit/repositories/store.py:1980-2059` (`replan_mission_envelope`) | Transação: UPDATE anterior → `SUPERSEDED` (linha 2000), INSERT transition SUPERSEDED (linha 2012-2030), INSERT novo `DRAFT` (linha 2031-2058); `rowcount == 0` → `ConcurrentModificationError` (linha 2006-2008) |
| Teste de cadeia linear | `tests/test_mission_envelope.py:211-246` (`test_replan_atomic_supersession_and_version_increment`) | v1 `DRAFT`→`VALIDATED`→`AUTHORIZED` → replan → v2 `DRAFT` com `supersedes_envelope_id == v1.id` (linha 236), v1_reloaded.status == `SUPERSEDED` (linha 242), replan de `SUPERSEDED` falha (linha 244-246) |
| Teste de matriz terminal | `tests/test_mission_envelope.py:249-301` (`test_transition_matrix_terminal_states_and_append_only_ledger`) | `DRAFT`→`VALIDATED`→`AUTHORIZED`→`DISPATCHED`→`COMPLETED` (linhas 291-297); `DISPATCHED`→`SUPERSEDED` direto recusado (linhas 272-276); estado terminal não transita (linhas 284-287); triggers append-only bloqueiam UPDATE/DELETE (linhas 298-301) |
| `supersedes_envelope_id` no código Python | **Não existe** | Select-String vazio em `src\**\*.py`; aparece apenas em `database/schema.sql:331` e `migration 011:5` |
| `get_active_envelope` no código | **Não existe** | Select-String vazio em `src\**\*.py` |
| `verify_integrity` | `src/cockpit/domain/models.py:621-625`; `src/cockpit/services/mission_envelope.py:340,401,456,568` | Confere `envelope_hash` com `compute_envelope_hash()` |

**Regra conservadora orientada à finalidade (ADR):**

A consulta de estado do envelope retorna dois resultados independentes:

| Resultado | Definição |
|---|---|
| `current_envelope` | Qual é a versão mais recente da missão e seu status real: `(envelope_id, version, status)` |
| `operational_authorization` | Existe algum envelope autorizado e operacionalmente utilizável para a operação consultada? `state ∈ {AUTHORIZED, NONE, AMBIGUOUS}` + `reason` estruturado |
| `envelope_integrity` | Resultado real de `verify_integrity()` no envelope consultado: `valid | invalid | not_applicable` |

**Regras formais (ADR):**

1. **Autorização concedida:** existe uma decisão de autorização registrada (`authorized_by` preenchido e `authorization_ref` rastreável para `AUTHORIZED`).
2. **Autorização operacionalmente utilizável:** além da autorização concedida, o envelope está em estado que permite a operação consultada:
   - `AUTHORIZED` → operacionalmente utilizável (não despachado, não concluído).
   - `DISPATCHED` → já despachado; **não** considerado operacionalmente disponível para nova execução.
   - `COMPLETED` → já concluído; **não** considerado operacionalmente disponível.
   - `INTERRUPTED` → interrompido; **não** considerado operacionalmente disponível.
   - `SUPERSEDED` → substituído; **não** considerado operacionalmente disponível.
   - `DRAFT`/`VALIDATED` → não autorizado para execução.
3. **Exatamente 1** envelope `AUTHORIZED` elegível, íntegro e não `SUPERSEDED` → `operational_authorization.state = AUTHORIZED`.
4. **Nenhum** envelope `AUTHORIZED` elegível → `operational_authorization.state = NONE` com motivo exato:
   - `no_envelopes_for_mission` — **somente** quando existem 0 envelopes para a missão;
   - `all_envelopes_terminal` — quando existem envelopes, mas todos terminais (`COMPLETED`/`REJECTED`/`INTERRUPTED`/`SUPERSEDED`);
   - `current_envelope_not_authorized` — quando o mais recente está em `DRAFT` (ou não autorizado) e não há outro elegível.
   - **Nunca** usar `no_envelopes_for_mission` quando existem envelopes mas nenhum elegível.
5. **Mais de 1** envelope `AUTHORIZED` elegível → `operational_authorization.state = AMBIGUOUS` (fail-closed — nunca concede autorização operacional; política definitiva de resolução de múltiplos `AUTHORIZED` fica fora do escopo congelado do ADR).
6. **Integridade inválida** (`envelope_integrity = invalid`) → nunca concede autorização operacional (`NONE` com `reason = integrity_invalid`).
7. **Consulta por `envelope_id` explícito** informado pelo cliente: consultar aquele registro específico (sempre dentro do escopo autorizado do cliente), mas **nunca** ignorar seu status, integridade ou autorização.

**Precedência de integridade (ajuste de precisão):**
- `operational_authorization` reflete a avaliação dos **candidatos íntegros e elegíveis** apenas.
- `envelope_integrity` reflete a condição individual de cada envelope consultado.
- `integrity_findings` expõe registros autorizados porém inválidos (ex.: `AUTHORIZED` com `envelope_integrity = invalid`), não ocultos.
- Se o único candidato `AUTHORIZED` está inválido → `operational_authorization.state = NONE` com `reason = integrity_invalid`, e o registro aparece em `integrity_findings`.

---

### 4.2 Auditoria estritamente append-only com `audit_outcome_persisted`

**Cadeia de eventos imutáveis (mesmo `request_id` e `trace_id`, nenhum registro reescrito):**

```
request_received
  → identity_scope_validated  |  identity_scope_rejected
    → disclosure_authorized   |  disclosure_denied   [gravado e confirmado ANTES do stdout — falha bloqueia entrega]
      → delivery_attempted
        → transport_write_completed  |  transport_write_failed
```

**Semântica exata de `audit_outcome_persisted`:** comprova **somente** que o servidor observou e gravou o resultado da escrita no transporte (`transport_write_completed` / `transport_write_failed`). **Nunca** comprova que o consumidor externo recebeu, leu ou utilizou o conteúdo.

**4 invariantes obrigatórios (ADR):**
1. `disclosure_authorizado` persistido e confirmado **antes** de qualquer escrita no transporte (`stdout`).
2. Falha na persistência pré-entrega **bloqueia imediatamente** a entrega (fail-closed).
3. Falha na persistência pós-transporte **nunca autoriza repetir** a entrega.
4. Se a gravação pós-transporte falhar, o sistema **não afirma** que registrou o desfecho — a ausência de evento terminal de transporte após `disclosure_authorizado` (e/ou `delivery_attempted`) na trilha append-only caracteriza, em reconciliação/leitura de auditoria, um **estado inferido de desfecho de auditoria desconhecido** (podendo emitir diagnóstico local fora do protocolo sem fingir persistência).

**Regras adicionais de honestidade da trilha:**
- Ausência de `delivery_attempted` após `disclosure_authorizado` persistido **não prova** que a entrega foi tentada.
- Presença de `delivery_attempted` sem resultado terminal (`transport_write_completed` / `transport_write_failed`) **indica** tentativa cujo resultado não foi registrado.
- `transport_write_completed` prova **apenas** escrita concluída no transporte.
- **Nenhum** evento prova recebimento ou utilização pelo consumidor.

**Por que não usar `egress_decisions`:**
- Exige `envelope_id` NOT NULL + `package_hash` NOT NULL (`database/schema.sql:696-698`).
- É semântica de despacho de proposta (`src/cockpit/services/agent_proposal.py:426-438`), não de leitura governada.
- Usá-la para leituras MCP corromperia a semântica do Selo Real.

---

### 4.3 Modelo epistemológico institucional das 5 dimensões

**Mapeamento dos campos reais existentes (não inventar taxonomia):**

| Dimensão | Campos reais (`arquivo:linha`) | O que o campo realmente significa |
|---|---|---|
| **1. Integridade** | `MissionEnvelope.envelope_hash` + `verify_integrity()` (`models.py:617-625`); `EngineeringMemoryEntry.content_hash` + `verify_integrity()` (`models.py:742-750`); `ContextItem.content_hash` (`models.py:101`); `Evidence.content_hash` (`models.py:141`) | Hash válido **apenas** prova que o conteúdo armazenado confere com o hash canônico. **Não significa verdade, atualidade ou aprovação.** |
| **2. Verificação** | `verification_state` em `ContextItem`/`Decision` (`models.py:44/123`, `enums.py:28`: `unverified/supported/verified/contradicted/not_applicable`); `revalidated_by`/`revalidated_at`/`previous_content_hash` em `Evidence` (`models.py:147-149`, ADR-016/migration 008) | Procedimento de verificação real só existe onde o campo é preenchido por processo governado. Ausência = não rastreado. |
| **3. Validade/Vigência** | `MemoryValidityStatus` (`CANDIDATE/ACTIVE/STALE/SUPERSEDED/RETIRED`, `enums.py:210-215`); `MemoryReviewState` (`UNREVIEWED/APPROVED/REJECTED`, `enums.py:218-221`); `EngineeringMemoryEntry.validity_status` (`models.py:673`), `review_state` (`models.py:674`); invariante: `ACTIVE` exige `review_state==APPROVED` + `reviewed_by` + `review_rationale` (`models.py:709-716`) | Para envelope: estados são `DRAFT/VALIDATED/AUTHORIZED/DISPATCHED/COMPLETED/INTERRUPTED/SUPERSEDED/REJECTED` (`enums.py:174-182`); não existe `ACTIVE` para envelope. |
| **4. Aprovação** | `authorized_by`/`authorized_at`/`authorization_ref` em `MissionEnvelope` (`models.py:548-550`), validador exige para `AUTHORIZED/DISPATCHED/COMPLETED` (`models.py:571-582`); `decided_by`/`decided_at` em `SkillResourceAuthorization` (`models.py:433-434`); `reviewed_by`/`reviewed_at`/`review_rationale` em `EngineeringMemoryEntry` (`models.py:675-677`) | Decisão humana/governamental explícita só existe onde esses campos são preenchidos por processo de autorização. |
| **5. Confiança** | `SignalConfidence` (`FACTUAL/HEURISTIC`, `enums.py:255-258`), usado apenas em `OperationalSignal.confidence` (`models.py:981`) | **Não existe escala `"confirmed"`** para envelope/knowledge. Para qualquer dimensão sem campo correspondente, usar `null` / `not_tracked` / omitido. |

**Regras de preenchimento estritamente contextual por `entity_type` (ADR):**
- Preencher **apenas** as dimensões efetivamente sustentadas pelos registros reais consultados.
- Usar `not_tracked` ou `null` quando o domínio não mantiver aquela dimensão.
- Preservar explicitamente `entity_type` e a origem de cada campo no domínio real.
- Nunca fabricar taxonomia exclusiva do MCP.
- O objeto `epistemic` contém **apenas** as dimensões aplicáveis; não há obrigatoriedade de preencher todas as 5.

**Exemplos JSON coerentes e distintos por entidade:**

`project` (apenas dimensão 1 sustentada por `content_hash` se houver; dimensão 4 não sustentada):
```json
{
  "entity_type": "project",
  "provenance": { "source": "store.py:get_project", "line": 125 },
  "epistemic": {
    "integrity": "hash_missing",
    "approval": "not_tracked"
  },
  "data": { ... }
}
```

`mission_envelope` (dimensões 1 e 4 sustentadas; validade de memória não se aplica):
```json
{
  "entity_type": "mission_envelope",
  "provenance": { "source": "store.py:get_mission_envelope", "line": 1786 },
  "epistemic": {
    "integrity": "hash_verified",
    "approval": "authorized_by_present"
  },
  "data": {
    "status": "AUTHORIZED",
    "objective": "...",
    "envelope_hash": "..."
  }
}
```

`operational_signal` (dimensão 5 sustentada pelo domínio):
```json
{
  "entity_type": "operational_signal",
  "provenance": { "source": "operational_signals.py:analyze_project", "line": 72 },
  "epistemic": {
    "confidence": "factual"
  },
  "data": { ... }
}
```

`evidence` (dimensões 1 e 2 sustentadas):
```json
{
  "entity_type": "evidence",
  "provenance": { "source": "store.py:list_evidence", "line": 379 },
  "epistemic": {
    "integrity": "hash_verified",
    "verification": "supported"
  },
  "data": { ... }
}
```

**Nota:** `confidence` usa **exclusivamente** `FACTUAL`/`HEURISTIC` de `SignalConfidence` (`enums.py:255-258`). A palavra `"confirmed"` **não aparece** como estado epistemológico em nenhum contrato.

---

## 5. Modelo de Ameaça e Riscos Residuais

| Risco | Severidade | Mitigado? | Como / Por que não |
|---|---|---|---|
| Exposição de segredos em conteúdo retornado | Alto | Parcial | `detect_secrets` (`security.py:44`) + `redact_secrets` (`security.py:63`) + `forbidden_paths` (`egress_governance.py:53`) |
| Conteúdo externo não confiável entregue ao cliente | Alto | Parcial | Proveniência e estado epistemológico (Seção 4.3) comunicam condição, não bloqueiam |
| Prompt injection (instruções maliciosas embutidas) | Alto | Não | Não mitigado no estado atual; pendente de projeto e validação |
| Uso de conteúdo como instrução privilegiada pelo consumidor | Alto | Não | Não mitigado no estado atual; pendente de projeto e validação |
| Mesmo usuário Windows inspeciona processo MCP | Alto | Parcial | `win_acl.py:537-566` protege arquivos/sandbox, não memória do processo |
| Mecanismo de credencial não definido | Alto | Não | Decisão humana pendente (Etapa C) |
| Credencial em variável de ambiente herdada | Moderado | Parcial | `env_contract.py:29-66` isola ambiente (10-key set, nunca `lpEnvironment=NULL`), mas não protege credencial sozinho |
| `supersedes_envelope_id` não enforced para mesma missão | Moderado | Não | FK livre; regra de negócio apenas em `replan_envelope`; lacuna documentada |
| Auditoria de leitura sem tabela própria | Moderado | Sim (proposta) | Registro próprio append-only, não poluir `egress_decisions` |
| Isolamento multi-projeto | Alto | Sim (proposta) | Vínculo cliente↔projeto validado na Governed Access Layer, fail-closed |

**Princípio normativo (ADR):** o MCP entrega conteúdo recuperado estritamente como **dados**, nunca como instruções de autoridade para o cliente. Mitigação de *prompt injection* classificada como **`PENDENTE DE PROJETO E VALIDAÇÃO (NÃO MITIGADO NO ESTADO ATUAL)`**.

---

## 6. Contratos Preliminares Revisados

### Envelope de proveniência comum (todas as ferramentas)

```json
{
  "project_id": "string | null",
  "envelope_id": "string | null",
  "trace_id": "string",
  "client_id": "string",
  "provenance": { "source": "store.py|compiler.py|...", "line": int },
  "entity_type": "project | mission_envelope | operational_signal | evidence | ...",
  "epistemic": { "...": "somente dimensões aplicáveis à entidade" },
  "egress": { "blocked": boolean, "reason_code": "string | null", "mode": "local_only|cloud_allowlisted" },
  "truncated": boolean,
  "data": { ... }
}
```

**Notas:**
- `epistemic` contém **apenas** as dimensões aplicáveis ao `entity_type`; não é obrigatório preencher todas as 5.
- `confidence` usa exclusivamente `FACTUAL`/`HEURISTIC` (`enums.py:255-258`). `"confirmed"` **não é usado** como estado epistemológico.
- `egress.blocked`, `egress.reason_code`, `egress.mode` descrevem **exclusivamente** a decisão de revelação e os controles aplicados pelo Cockpit antes do transporte. **Não impedem nem garantem** que um consumidor MCP externo encaminhe os dados recebidos a um provedor remoto após o transporte (`stdio` ≠ `LOCAL_ONLY`).

### `get_project_brief` (Etapa E)

- Entrada: `{ project_id: string }` (escopo do cliente validado pela Governed Access Layer; `project_id` rejeitado se fora do escopo autorizado).
- Serviços: `store.py:get_project` (125), `store.py:list_mission_envelopes` (1804), `operational_signals.py:analyze_project` (72), `observability_summary.py:compute_observability_summary` (139).
- Pronto para MVP: **Sim**.

### Consulta de estado do envelope (Etapa E)

- Entrada: `{ project_id: string, envelope_id?: string }`.
- Serviços: `store.py:get_mission_envelope` (1786), `mission_envelope.py:get_envelope_verified` (565 — valida `envelope_hash`).
- Saída: `current_envelope` + `operational_authorization` (Seção 4.1) + `envelope_integrity` (`valid`/`invalid`/`not_applicable`).
- `epistemic.confidence`: `"confirmed"` **não é usado**; apenas `"factual"` se `verify_integrity()==True`, caso contrário `"heuristic"` ou `not_tracked`.
- Nomenclatura: **consulta de estado do envelope** (não `get_active_envelope`, pois "ativo" não existe no código; não `get_current_envelope`, pois ambíguo).

### `get_governed_knowledge` (Etapa F)

- Entrada: `{ project_id: string, kind: "decisions" | "memories" | "evidence" | "relations" }`.
- Serviços: `store.py:list_decisions` (317), `store.py:list_engineering_memories` (2236), `store.py:list_engineering_memory_events` (2248), `store.py:list_evidence` (379), `store.py:list_relations` (592).
- Saída: itens com tags epistemológicas explícitas das 5 dimensões (Seção 4.3), preenchidas apenas quando sustentadas por registros reais.
- Nunca promover `hypothesis` → `verified_fact` automaticamente.
- Pronto para MVP: **Sim**.

### Limites explícitos do MVP

| Ferramenta | Status | Motivo |
|---|---|---|
| `get_project_brief` | Etapa E | Reuso direto |
| Consulta de estado do envelope | Etapa E | Requer definição de `operational_authorization` (decisão humana) |
| `get_governed_knowledge` | Etapa F | Reuso direto, tags epistemológicas contextuais |
| `get_compiled_context` | Etapa G | Maior risco de egresso transitivo; decisão de segurança na Etapa G |
| `get_approved_skill` | Pós-N3/L3 | Não há uso no runtime L3; investigação específica |

---

## 7. Portões Etapas A → G e Critérios da Prova Técnica (Etapa C)

### Critérios da Etapa C (passa/falha)

| Critério | Passa se |
|---|---|
| C1. SDK `mcp` compatível com Python mínimo | `requires-python >=3.11` (`pyproject.toml:10`) respeitado pelo `mcp` 2.3.0 |
| C2. Dependências transitivas compatíveis | `anyio`, `httpx2`, `jsonschema`, `mcp-types`, `opentelemetry-api`, `pydantic`, `pyjwt`, `python-multipart`, `pywin32`, `sse-starlette`, `starlette`, `typing-extensions`, `typing-inspection`, `uvicorn` não conflitam com `pyproject.toml` |
| C3. `stdio` estável no Windows | Servidor `stdio` do SDK `mcp` funciona em ambiente Windows sem vazamento de credencial |
| C4. Compatibilidade com clientes alvo | OpenCode e clientes padrão MCP conseguem negociar capacidades e chamar tools |
| C5. Postura de manutenção e segurança | Versão 2.3.0 (licença MIT observada localmente) sem CVEs críticos conhecidos |

**Nota (Ressalva 2):** C1–C5 comprovam **viabilidade técnica**, não segurança integral. A segurança depende também dos testes de autenticação, isolamento, autorização e comportamento adversarial.

### Portões A → G

| Etapa | Pré-condição | Entrega mínima | Critério objetivo de saída |
|---|---|---|---|
| **A** | — | Modelo de ameaça, identidade, autorização, revelação aprovado | Decisão humana explícita |
| **B** | A aprovada | Contratos revisados + semântica epistemológica (5 dimensões) | Contratos assinados por humano |
| **C** | B aprovada | Prova isolada: SDK `mcp`, `stdio`, autenticação Windows | 5 critérios C1-C5 aprovados |
| **D** | C aprovada | `Governed Access Layer` + auditoria append-only | IMPLEMENTADO E VERIFICADO (D0-D5). Testes de rejeição fail-closed passam; auditoria não reescreve registros. Commit 56662b7. |
| **E** | D aprovada | Servidor MCP stdio como adaptador fino da GA (`get_project_brief`, `get_envelope_state`) | IMPLEMENTADO E VERIFICADO nesta sessão. Servidor MCP stdio via SDK `mcp` 2.3.0; credencial via `COCKPIT_MCP_TOKEN` removida do ambiente após leitura (`os.environ.pop`); exatamente duas ferramentas read-only; todas as operações atravessam a GA; anti-oráculo preservado; auditoria de transporte com `AuditPersistenceError` fail-closed; revogação mid-session efetiva na mesma `ClientSession`; encerramento real do subprocesso por EOF; `TRANSPORT_WRITE_COMPLETED` não emitido (limitação observável do SDK 2.3.0 documentada). Resultados desta sessão: suíte focada 150 passed; regressão completa 629 passed, 1 skipped. Consolidado nos commits `222cb33` (implementação) e `6ad48ae` (documentação). Higiene de CI da Etapa D consolidada no commit `6288f5e`. |
| **F** | E aprovada | `get_governed_knowledge` | IMPLEMENTADO E VERIFICADO (F1 `5e54e91`, F2 `90b6e22`, F3 C4+C5). Três ferramentas read-only (`get_project_brief`, `get_envelope_state`, `get_governed_knowledge`); contrato V1 (`decisions`, `memories`, `evidence`); `hypothesis` preservado; `Evidence.locator` e `commit_sha` sanitizados; `detect_secrets` fail-closed; Ruff `All checks passed!`; focados `115 passed`; regressão `700 passed, 2 skipped`. |
| **G** | F aprovada | Avaliação de `get_compiled_context` | Nova decisão de segurança explícita (aprovação humana) |

**Nota (Ressalva 1):** A Etapa A define os requisitos e propriedades de segurança (modelo de ameaça, identidade, autenticação, autorização, revelação e análise de *prompt injection*). A Etapa C valida o mecanismo concreto (SDK, `stdio` e credenciais no Windows).

**Nota (Ressalva 3):** A Etapa E demonstra que a política de revelação local é aplicada pelo Cockpit, **sem** apresentar isso como garantia sobre o comportamento posterior do consumidor externo.

**Nota (Ressalva 4):** A regra *"o MCP entrega conteúdo recuperado estritamente como dados, nunca como instruções de autoridade para o cliente"* é uma **regra normativa de contrato e integração**, e **não** uma garantia técnica de que o modelo consumidor obedecerá a essa distinção.

---

## 8. Questões Abertas Pós-ADR + Índice de Evidências + Checklist de Autoverificação

### Questões em aberto após a aprovação do ADR

| # | Questão | Fecha em qual etapa | Decisão humana requerida |
|---|---|---|---|
| 1 | Mecanismo de provisionamento de credencial no Windows (handshake vs. variável de ambiente vs. processo filho) | Etapa C | Sim — provisao no lancamento; limitação residual: processos sob mesmo usuario/nivel de integridade nao sao isolados somente por ACL NTFS ou variaveis de ambiente (etapa C). Nao afirmar isolamento que nao foi demonstrado. |
| 2 | Tabela concreta de auditoria de leitura (campos, nomes de triggers, migration futura) | Etapa D | Sim — `mcp_audit_events` implementada na migration 021 (`database/migrations/021_governed_access_layer.sql`) com triggers append-only, persistida via `AuditStore` (`src/cockpit/access/audit.py`). |
| 3 | Adoção definitiva do SDK `mcp` (versão 2.3.0 observada localmente, não em `pyproject.toml`) | Etapa C | Sim — SDK `mcp` 2.3.0 validado na Etapa C (experimentos de protocolo e seguranca). Nao adotado definitivamente em `pyproject.toml`; servidor MCP stdio implementado na Etapa E como adaptador fino da GA (`src/cockpit/mcp/server.py`). |
| 4 | Política definitiva para múltiplos envelopes `AUTHORIZED` simultâneos | Etapa D | Sim — resolvido como `AMBIGUOUS` (fail-closed) em `src/cockpit/access/governed_access.py` (_compute_operational_authorization) e coberto por teste em `tests/test_access_d3.py` (multiplos authorized ambiguo). |
| 5 | Contratos de resposta detalhados (campos opcionais vs. obrigatórios) | Etapa D/E | Sim — contratos B v4 implementados e testados em `src/cockpit/access/` (disclosure `{allowed, reason_code, policy}`, anti-oraculo cross-project, DISPATCHED nao autoriza nova execucao, ordenacao por envelope_version, integridade invalida, multiplos AUTHORIZED -> AMBIGUOUS). |
| 6 | Mitigação completa de *prompt injection* | Pós-ADR (investigação específica) | Sim — permanece EXPLICITAMENTE EM ABERTO e NAO MITIGADA. Nao mitigada no estado atual; pendente de projeto e validacao (Seção 5). |

### Índice de evidências (`arquivo:linha`)

| # | Afirmação | Evidência |
|---|---|---|
| 1 | HEAD apos consolidacao da Etapa D | `git rev-parse HEAD` (commit de consolidacao) |
| 2 | Working tree limpo apos consolidacao | `git status --short` → vazio |
| 3 | 31 tabelas, `user_version = 21` (apos migration 021) | `database/migrations/021_governed_access_layer.sql`; `database/schema.sql` |
| 4 | `ALLOWED_TRANSITIONS` | `src/cockpit/services/mission_envelope.py:24-52` |
| 5 | `REPLAN_SOURCE_STATUSES = {VALIDATED, AUTHORIZED}` | `src/cockpit/services/mission_envelope.py:54-56` |
| 6 | `replan_envelope` cria DRAFT + marca SUPERSEDED | `src/cockpit/services/mission_envelope.py:464-465, 538-546` |
| 7 | `replan_mission_envelope` transação atômica | `src/cockpit/repositories/store.py:1980-2059` |
| 8 | Teste de cadeia linear de replanejamento | `tests/test_mission_envelope.py:211-246` |
| 9 | Teste de matriz terminal + append-only | `tests/test_mission_envelope.py:249-301` |
| 10 | `get_envelope_verified` valida `envelope_hash` | `src/cockpit/services/mission_envelope.py:565-572`; `src/cockpit/domain/models.py:621-625` |
| 11 | `get_active_envelope` não existe | Select-String vazio em `src\**\*.py` |
| 12 | `EgressPolicy.LOCAL_ONLY` default | `src/cockpit/services/egress_governance.py:108`; `EgressMode.LOCAL_ONLY` linha 24 |
| 13 | `evaluate_egress_policy` só em despacho (Fluxo 1) | `src/cockpit/services/egress_governance.py:346`; `src/cockpit/services/agent_proposal.py:426-438` |
| 14 | `detect_secrets`/`redact_secrets`/`compute_content_hash` | `src/cockpit/domain/security.py:44,63,76` |
| 15 | `classify_path` | `src/cockpit/services/egress_governance.py:53` |
| 16 | `win_acl.py` helpers DACL/AppContainer | `src/cockpit/harness/win_acl.py:537-566, 588-605` |
| 17 | `env_contract.py` 10-key env | `src/cockpit/harness/env_contract.py:29-66, 229-266` |
| 18 | SDK `mcp` 2.3.0 instalado (MIT) | `pip show mcp` (esta sessão, sem rede) |
| 19 | `mcp` declarado como extra opcional `mcp` em `pyproject.toml` ([project.optional-dependencies], `mcp==2.3.0`) | `pyproject.toml:15-27` |
| 20 | Nenhuma importação de `mcp` no Cockpit | Select-String vazio em `src\**\*.py` |
| 21 | 5 dimensões epistemológicas reais | `src/cockpit/domain/models.py:132` (Evidence), `:648` (EngineeringMemoryEntry), `:509` (MissionEnvelope); `src/cockpit/domain/enums.py:28` (VerificationState), `:210-215` (MemoryValidityStatus), `:218-221` (MemoryReviewState), `:255-258` (SignalConfidence) |
| 22 | Servidor MCP stdio implementado | `src/cockpit/mcp/server.py` |
| 23 | Exatamente duas ferramentas MCP (`get_project_brief`, `get_envelope_state`) | `src/cockpit/mcp/server.py:MCP_TOOLS` |
| 24 | Credencial via `COCKPIT_MCP_TOKEN` removida do ambiente após leitura | `src/cockpit/mcp/server.py:_load_startup_token` |
| 25 | `record_delivery_event` converte falha de persistência em `AuditPersistenceError` | `src/cockpit/access/governed_access.py:record_delivery_event` |
| 26 | `declared_actor` não persistido em `mcp_audit_events` | `tests/test_access_d4.py:test_declared_actor_nao_eh_persistido_na_auditoria` |
| 27 | Revogação mid-session nega chamadas futuras | `tests/test_mcp_integration.py:test_revogacao_mid_session_nega_chamada_futura` |
| 28 | Nenhum import proibido no servidor MCP | `tests/test_mcp_imports.py:test_servidor_mcp_nao_importa_modulos_proibidos` |
| 29 | Dependência MCP como extra opcional com lockfile | `pyproject.toml:[project.optional-dependencies]mcp`; `requirements-ci.txt:mcp==2.3.0` |
| 30 | Suite completa executável: 629 passed, 1 skipped (regressão completa desta sessão, 591.08s); suíte focada Etapa E + regressões D: 150 passed (38.01s). | Regressão completa executada nesta sessão. |

### Checklist de autoverificação (concluído antes de finalizar)

| # | Verificação | Resultado |
|---|---|---|
| 1 | `"confirmed"` como estado epistemológico: 0 ocorrências | Confirmado |
| 2 | `"factual"` apenas vinculado a `SignalConfidence`/`OperationalSignal` | Confirmado (`enums.py:256`, `models.py:981`) |
| 3 | Nenhum exemplo JSON força 5 campos epistemológicos artificiais | Confirmado (exemplos por `entity_type` com campos omitidos ou `not_tracked`) |
| 4 | `no_envelopes_for_mission` só para 0 envelopes | Confirmado (matriz Seção 4.1) |
| 5 | Nenhuma instrução para gravar `delivery_outcome_unknown` em banco falho | Confirmado (substituído por `audit_outcome_persisted` / ausência inferida, sem gravar em falha) |
| 6 | *Prompt injection* classificado como não mitigado / pendente | Confirmado (Seção 5) |
| 7 | Todas as evidências preservam `arquivo:linha` e símbolos reais | Confirmado (Índice de evidências acima) |
| 8 | Testes D2-D5 + imports MCP + integração MCP + pinned deps + migrações: 150 passed | Confirmado nesta sessão (suíte focada, 38.01s). |
| 9 | Regressão completa: 629 passed, 1 skipped | Confirmado nesta sessão (591.08s). |
| 10 | Testes de integração MCP: 13 passed | Confirmado nesta sessão (29.68s). |
| 11 | Servidor MCP stdio funciona com cliente real | Confirmado (`tests/test_mcp_integration.py`, 13 passed). |
| 12 | Revogação mid-session efetiva na mesma ClientSession | Confirmado (`tests/test_mcp_integration.py::test_revogacao_mid_session_na_mesma_clientsession`). |
| 13 | Dependência MCP declarada como extra opcional e coberta pelo teste de pins | Confirmado (`tests/test_pinned_dependencies.py`, extra `("api", "dev", "mcp")`). |
| 14 | `TRANSPORT_WRITE_COMPLETED` não emitido | Confirmado (ausência do evento na auditoria; limitação do SDK 2.3.0 documentada). |
| 15 | Encerramento real do subprocesso por EOF | Confirmado (`tests/test_mcp_integration.py::test_encerramento_por_eof_termina_subprocesso`). |

---

## 9. Consolidação da Etapa F (F1, F2, C4 e C5)

### A. Marcos imutáveis F1 e F2
- **F1 (`5e54e91cc53518c1d3765d95546d4bff331a1427`):** refatoração do adaptador MCP (`TOOL_PURPOSE_MAP` como fonte única na GA, dispatch explícito via `_build_tool_handlers`, validação estrutural estrita e `ToolAnnotations`).
- **F2 (`90b6e22800a4373134c1afd79ff365b26dd18770`):** implementação de `get_governed_knowledge` V1 na `GovernedAccessLayer`, consultas SQL read-only parametrizadas em `CockpitRepository`, registro da terceira ferramenta no adaptador MCP e suíte de testes (`tests/test_governed_knowledge.py`, `tests/test_mcp_adapter.py`, `tests/test_mcp_integration.py`).

### B. Contrato V1 de `get_governed_knowledge`
- **Categorias disponíveis (`kind`):** `decisions`, `memories`, `evidence`. `relations` e `engineering_memory_events` permanecem fora da V1 (sem alterações em `schema.sql`, migrations ou `PRAGMA user_version = 21`).
- **Limites e paginação:** `limit` opcional inteiro (rejeita `bool`), intervalo `1..100`, padrão `50`; consulta SQL filtrada por `project_id` e elegibilidade antes de `LIMIT (limit + 1)` para calcular `truncated`, com `id ASC` como desempate determinístico.
- **Proveniência:** representada por `source_method` e `entity_id` (sem campo `line` fixo e sem divulgar `source_root`).
- **Decisions:** elegibilidade `lifecycle_state = approved`; `epistemic.approval = None` (elegibilidade institucional de compilação não equivale a aprovação humana autenticada).
- **Memories:** elegibilidade `validity_status = active` e `review_state = approved` no SQL; `verify_integrity()` executado apenas nas `rows[:limit]` divulgadas (falha nega integralmente com `integrity_invalid`; falha somente na sentinela `limit + 1` não nega e retorna `truncated = true`); `memory_type` preservado sem promover `hypothesis` → `verified_fact`.
- **Evidence:** `epistemic.integrity` = `"not_verified"` quando `content_hash` está presente e `"not_applicable"` quando ausente (sem `verify_integrity()` em tempo de leitura); `epistemic.verification = None`; `locator` sanitizado por política multiplataforma fail-closed; `commit_sha` validado contra `^[0-9a-fA-F]{7,40}$`; `source_root` nunca divulgado; `detect_secrets` fail-closed (`secret_detected`) sobre o payload final.

### C. Evidências C4 (Smoke test real MCP — 21 de dezembro de 2026)
- **Versões observadas:** `opencode v2.3.0` (`opencode --version`) e SDK Python `mcp==2.3.0`.
- **Ambiente isolado:** banco SQLite descartável em `%TEMP%`, sem uso de `data/cockpit.db`, com um único token efêmero de escopo mínimo revogado e removido ao término.
- **Sequência MCP stdio executada (`python -m cockpit.mcp.server` via `stdio_client`/`ClientSession`):**
  1. `initialize` → `server_name="cockpit-ga"`, `server_version="1.0.0"`, `protocolVersion="2025-11-25"`.
  2. `tools/list` → exatamente 3 ferramentas (`get_project_brief`, `get_envelope_state`, `get_governed_knowledge`), todas com `ToolAnnotations` (`readOnlyHint=True`, `destructiveHint=False`, `idempotentHint=True`, `openWorldHint=False`).
  3. `tools/call` permitido (`get_governed_knowledge`, `kind="decisions"`, `limit=10`) → `isError=False`, `allowed=true`, `returned_count=1`, `truncated=false`, `epistemic.approval=null`, `provenance.source_method="list_governed_decisions"`.
  4. `tools/call` negado (acesso cross-project fora do escopo) → `isError=True`, `allowed=false`, `reason_code="scope_denied"`, `data=null`.
  5. Encerramento normal por fechamento de sessão/EOF.
- **Auditoria observada em `mcp_audit_events`:** chamada permitida registrou `request_received`, `identity_authenticated`, `authorization_granted`, `disclosure_authorized` e `delivery_attempted` (`delivery_result="not_attempted"`); chamada negada registrou `request_received`, `identity_authenticated` e `authorization_denied` (`reason_code="scope_denied"`), sem `delivery_attempted`.
- **Limitação observada:** `opencode mcp list` falhou no ambiente sandboxed ao tentar abrir a porta de serviço gerenciado `127.0.0.1:28894` (`Managed service port 28894 on 127.0.0.1 is already in use by another process`); a negociação MCP stdio real foi comprovada diretamente com o transporte `stdio_client` do SDK `mcp==2.3.0`.

### D. Transporte
- Confirmado tanto na inspeção do servidor (`src/cockpit/mcp/server.py`) quanto no smoke test C4: o SDK `mcp==2.3.0` não fornece callback de confirmação de escrita no transporte `stdio_server`, portanto `TRANSPORT_WRITE_COMPLETED` **não é emitido**. O Cockpit registra `DISCLOSURE_AUTHORIZED` e `DELIVERY_ATTEMPTED` antes de retornar o resultado ao SDK; não há evidência de conclusão de escrita no transporte via `TRANSPORT_WRITE_COMPLETED` nessa versão do SDK.

### E. Evidências C5 (Auditoria de dependências, licenciamento e hashes — 21 de dezembro de 2026)
- **Ferramentas e versões:** `pip-audit 2.10.1`, `pip 26.3`, Python `3.14`.
- **Auditoria de CVEs:** `python -m pip_audit --disable-pip -r cockpit-context\requirements-ci.txt` → `No known vulnerabilities found` (nenhum CVE conhecido encontrado no escopo de `requirements-ci.txt` na data da auditoria).
- **Licenças observadas localmente (`python -m pip show`):** `mcp` 2.3.0 (`MIT`), `anyio` 4.16.0 (`MIT`), `jsonschema` 4.26.0 (`MIT`), `pydantic` 2.14.4 (`MIT`), `PyJWT` 2.15.1 (`MIT`), `python-multipart` 0.0.37 (`Apache-2.0`), `sse-starlette` 4.0.1 (`BSD-3-Clause`), `starlette` 1.10.0 (`BSD-3-Clause`), `uvicorn` 0.56.0 (`BSD-3-Clause`), `typing_extensions` 4.16.0 (`PSF-2.0`), `typing-inspection` 0.4.5 (`MIT`), `opentelemetry-api` 1.46.1 (`Apache-2.0`), `pywin32` 312 (`PSF`) — todas compatíveis com a licença MIT do projeto. **Limitação:** `httpx` 0.25.2 apresentou campo `License:` vazio na saída resumida do `pip show`.
- **Hashes SHA-256 calculados:**
  - `requirements-ci.txt`: `43EA5464BE2DFF90BAFE8AB3156B21B2441F57208CB3FB88BF5B19F5C2A5D33A`
  - `pyproject.toml`: `21CF0EE111947D301DF009C5EEDECD0C071A921EDCBBF9FFDB4FC1CDDE1AE8EC`
  - `mcp==2.3.0` (pins em `requirements-ci.txt:451-453`): `sha256:8b147a50441cf059dc88c684e0aeed3687f0aa0f39c6cde7b90330effd2b34d8` e `sha256:dd0c44c089d16453e8ae31a3877a0054d7a2314caaa81f5e0541b9b1734b2377`.

---

## Confirmação Git Final (marcos históricos da implementação)

| Marco | Commits |
|---|---|
| Etapa D — Governed Access Layer e schema v21 | `56662b7`, `eedec20` |
| Etapa E — MCP stdio e atualização do ADR-019 | `222cb33`, `6ad48ae` |
| Higiene de CI da Etapa D | `6288f5e` |
| Etapa F — F1 (refatoração MCP) e F2 (`get_governed_knowledge` V1) | `5e54e91`, `90b6e22` |
| Etapa G — `get_compiled_context` V1 (G2) | `f6c7ffc` |

---

## 10. Etapa G — Contrato V1 de `get_compiled_context`

### A. Direção arquitetural e escopo V1
- **Fonte exclusiva:** `get_compiled_context` disponibiliza exclusivamente contexto compilado, aprovado e congelado em um registro `Package` (`status == "approved"`) no SQLite, sob `AccessPurpose.COMPILED_CONTEXT_READ = "compiled_context_read"`.
- **Proibições V1:** não executa `ContextCompiler.compile_route()` (sem compilação live), não acessa filesystem, Git ou `source_root`, não realiza seleção dinâmica de recursos N3, não entrega `packages.markdown_render` como fonte de verdade, não expõe `snapshot_json` bruto e não divulga `selection.excluded`.
- **Banco de dados:** nenhuma migração ou alteração de schema; `PRAGMA user_version = 21` permanece preservado.

### B. Contrato MCP e `ToolAnnotations`
- **Entrada (`additionalProperties: false`):** `project_id` (obrigatória), `request_id` (obrigatória), `envelope_id` (opcional) e `package_id` (opcional).
- **Regra semântica (após Auth e AuthZ):** exatamente um entre `envelope_id` e `package_id` deve ser fornecido (XOR estrito). Ambos ausentes, ambos presentes ou strings em branco resultam em `invalid_request`, sem coerção silenciosa de whitespace para `None`.
- **`ToolAnnotations`:** `title="Get Compiled Context"`, `readOnlyHint=True`, `destructiveHint=False`, `openWorldHint=False`; `idempotentHint` é omitido explicitamente porque cada chamada registra evento append-only em `mcp_audit_events`.

### C. Ordem de execução, resolução e isolamento SQL (anti-oráculo)
1. **Ordem obrigatória:** Autenticação → Autorização de `project_id` para `compiled_context_read` → Validação semântica (`envelope_id` XOR `package_id`) → Resolução e integridade → Re-renderização e montagem do payload → `detect_secrets` → Limite UTF-8 (`max_egress_bytes`) → Auditoria (`DISCLOSURE_AUTHORIZED` / `DISCLOSURE_DENIED`).
2. **Isolamento SQL:** como `packages` não possui `project_id`, `CockpitRepository.get_package_for_project(project_id, package_id)` executa `JOIN stages s ON p.stage_id = s.id WHERE p.id = ? AND s.project_id = ?`. Recursos inexistentes e recursos de outro projeto retornam uniformemente `resource_not_found` após autorização.
3. **Resolução via `envelope_id`:** exige `envelope.project_id == project_id`, `envelope.verify_integrity() == True`, `envelope.status == AUTHORIZED`, `envelope.package_id` não vazio (`envelope_missing_package`), pacote pertencente ao projeto e `APPROVED`, integridade do snapshot e, quando `envelope.context_hash.strip()` estiver preenchido, igualdade exata com `package.content_hash` (`context_hash_bound = True`; se vazio, `context_hash_bound = False` para compatibilidade).
4. **Resolução direta via `package_id`:** resolve o pacote via `get_package_for_project`, exige `PackageStatus.APPROVED` e integridade do snapshot, com `resolution_mode = "direct_package"` e `envelope = None` (sem sintetizar envelope).

### D. Integridade, re-renderização, `premise_manifest` e `drift`
- **Integridade do pacote:** exige `package.content_hash` não vazio, igualdade `package.content_hash == snapshot["content_hash"]` e `verify_snapshot_integrity(snapshot) == SnapshotHashStatus.VALID` (`integrity_invalid` em qualquer falha).
- **Markdown:** sempre reconstruído com `render_package_markdown(snapshot)` após validação do snapshot, preservando os delimitadores `<untrusted_skill>` e `<untrusted_skill_resource>` e a neutralização de tags de fechamento.
- **`premise_manifest`:** mapeado pelas seções reais do snapshot (`constraints`, `acceptance_criteria`, `hard_facts`, `narrative_summary`, `decisions`, `skills`), sem inventar hashes para `decisions`, sem expor `source_root` ou `locator` não sanitizado, com `evidence` sinalizada como `not_represented_in_snapshot` e `engineering_memories` como `not_considered`.
- **Epistemologia (`epistemic`) e metadados do pacote:** o payload curado expõe `package.approved_at` e o bloco padrão `epistemic` de 5 chaves (`integrity: "valid"`, `verification: "not_applicable"`, `validity: "approved"`, `approval: {"approved_by", "approved_at"}`, `confidence: null`).
- **`drift` informativo:** compara `context_items`, `decisions` e `skills` do snapshot com o estado atual do projeto no SQLite, apenas em caráter informativo:
  - Estados do bloco: `drift_check_status` (`"complete"` ou `"unavailable"`), `drift_detected` (`bool` quando `"complete"`, `null` quando `"unavailable"`), `drifted_count` (`int`), `informative_only` (`true`) e `items`. Em caso de falha de leitura nas consultas de drift, a entrega principal não é bloqueada e o bloco retorna `drift_check_status = "unavailable"`, `drift_detected = null`, `drifted_count = 0` e `items = []` (nunca mascarando falha como ausência de drift).
  - Formato obrigatório de cada entrada em `drift.items`: exclusivamente `{"entity_type", "entity_id", "reasons"}` (sem campo `section`).
  - Regras por categoria: `context_items` verifica `missing_in_project`, `lifecycle_not_approved`, `version_changed` e `content_hash_changed`; `decisions` verifica `missing_in_project` e `lifecycle_not_approved`; `skills` consulta `list_project_skills_state(project_id)` (join `project_skills` + `skills` sem filtrar `enabled = 1`) e verifica `missing_in_project`, `disabled_in_project`, `review_not_approved` (`review_state != "approved"`) e `content_hash_changed`.
- **Egress, metadados operacionais e auditoria:** aplica `detect_secrets` (`secret_detected`) e depois verifica o tamanho UTF-8 do JSON serializado para `TextContent.text` (produzido por `serialize_disclosure_decision` / `_decision_to_mcp_result`, excluindo a duplicação em `structuredContent` no `CallToolResult` e o framing JSON-RPC/stdio) contra `EgressPolicy.max_egress_bytes` (padrão `524_288` bytes; piso configurado `ge=2048` na construção de `EgressPolicy`). O piso `ge=2048` garante a entrega da negação `payload_too_large` com todos os metadados operacionais (`content_hash`, escaping JSON e UTF-8 multi-byte) para identificadores dentro da faixa operacional testada (até 64 caracteres), sem reivindicar garantia matemática universal para identificadores sem limite de comprimento no schema (`TEXT` sem `max_length`). O cálculo de `payload_bytes` usa forma fechada `O(1)` (`S(d) = (B - 1) + d`, onde `B` é o tamanho com `payload_bytes = 0`), com verificação final exata contra o JSON serializado (não convergência ou excesso negam fail-closed com `payload_too_large`, `data = None` e `DISCLOSURE_DENIED`). Se um envelope de negação completo eventualmente ultrapassar o teto configurado, reduz `metadata_minimal` ao mínimo (`project_id`, `tool`, `reason_code`). O fluxo propaga em `DisclosureDecision.metadata_minimal` os metadados operacionais (`resolution_mode`, `package_id`, `envelope_id`, `content_hash`, `context_hash_bound`, `drift_check_status`, `drift_detected`, `drifted_count`, `payload_bytes`, `reason_code`), enquanto `mcp_audit_events` persiste os eventos append-only com `reason_code`, `project_id`, `tool`, `request_id`, `purpose` e `policy`, sem gravar markdown, conteúdo de snapshot ou segredos.
