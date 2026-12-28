# ADR-020 — Autonomia Governada: Mandato, Execução, Verificação e Integração

- **Status:** Proposto (decisões arquiteturais consolidadas; implementação prevista na PR documental, correção cirúrgica de `reconcile`, H0.0, H0.1, H0.2 e pós-H0)
- **Data:** 21 de dezembro de 2026
- **Relacionado a:** `ADR-014` (fronteira read-only), `ADR-016` (revalidação de evidências por trecho), `ADR-017` (fronteiras, revalidação e sucessão), `ADR-018` (governança N3 e autorização de recursos), `ADR-019` (Governed Access Layer e MCP), `docs/DOMAIN_MODEL.md`, `docs/architecture/CONTRACTS.md`, `docs/architecture/ARCHITECTURE_OVERVIEW.md`, `database/schema.sql` (`user_version = 21`)

> **Nota normativa de abertura:** Este ADR formaliza a arquitetura de **Autonomia Governada** do Context Cockpit. Ele distingue explicitamente o que já está **Implementado**, o que está **Testado**, o que foi **Comprovado em runtime** e o que permanece **Não demonstrado**. Nenhuma garantia declarada em modelos de domínio ou configurações de cliente é assumida como imposta pelo sistema operacional sem comprovação verificável.

---

## 1. Contexto, Problema e Evidências Reais

O Context Cockpit consolida persistência transacional em SQLite (`database/schema.sql`, `user_version = 21`), governança de acesso via MCP (`ADR-019`), isolamento de workspace (`src/cockpit/services/workspace_isolation.py`), sandbox Windows via AppContainer (`src/cockpit/harness/win_appcontainer.py`), adaptador externo (`src/cockpit/services/opencode_adapter.py`), orquestração de execução (`src/cockpit/services/mission_executor.py`) e integração controlada (`src/cockpit/services/workspace_integration.py`).

A auditoria estática do código e a validação em runtime real identificaram uma assimetria estrutural: **o Cockpit declara contratos ricos de mandato no `MissionEnvelope`, mas nem todas as restrições incluídas no `envelope_hash` possuem enforcement efetivo em cada caminho de execução, verificação e integração.** Especificamente:

1. `MissionExecutorService._validate_preconditions` (`src/cockpit/services/mission_executor.py:619-635`), `authorize_envelope` (`src/cockpit/api/l3_routes.py:320-327`) e `MissionEnvelopeService.authorize_envelope` (`src/cockpit/services/mission_envelope.py:345-353`) condicionam a busca da decisão ao prefixo `dec_` — e `MissionEnvelopeService.authorize_envelope` sequer valida `lifecycle_state == APPROVED` — permitindo bypass por string não tipada.
2. `materialize_isolated_workspace` (`src/cockpit/services/workspace_isolation.py:346-464`) lê `envelope.forbidden_paths` (e `egress_policy.restricted_paths` quando `egress_policy` é passada explicitamente em `EgressMode.CLOUD_ALLOWLISTED`), mas não consulta `allowed_read_paths` (filtragem positiva prevista para H0.2).
3. `allowed_commands`, `retry_budget` e `stop_conditions` integram `MissionEnvelope.contract_payload()` (`src/cockpit/domain/models.py:584-615`), mas não possuem enforcement em `mission_executor.py`.
4. `_default_isolated_check_runner` (`src/cockpit/services/mission_executor.py:137-157`) executa em um segundo AppContainer de 0 capacidades, mas ignora `workspace_dir` e `cmd.cwd_rel`, rodando sobre um diretório `repo` vazio.
5. `reconcile_execution_integration` (`src/cockpit/api/l3_routes.py:570`) aceita `Path(body.repo_root)` sem `_resolve_trusted_repo_root`, permitindo inspeção Git fora de `project.source_root` e transição terminal para `OUTCOME_UNKNOWN` (`src/cockpit/services/workspace_integration.py:532-559`).
6. `OpenCodeAdapter` (`src/cockpit/services/opencode_adapter.py:176-199, 348-388`) aplica restrição de ferramentas via `opencode.json` (política declarativa do cliente) e Job Object apenas para `KILL_ON_JOB_CLOSE`, executando com o token do usuário Windows sem AppContainer.

**Pergunta central:** Como o Cockpit transforma um mandato humano em limites efetivos de execução, verifica independentemente o resultado e permite sua integração segura, mantendo evidências verificáveis em cada fronteira?

---

## 2. Taxonomia Formal de Vereditos

Todo gate de governança (despacho, egresso, verificação, integração e recuperação) deve produzir exatamente um dos quatro vereditos abaixo, mantendo separação estrita entre **veredito de governança** e **estado de execução**:

| Veredito | Regra determinística |
| :--- | :--- |
| **`ALLOW`** | Mandato válido, premissas críticas verificadas, evidências íntegras e runtime comprovadamente capaz de impor os limites exigidos pela operação. |
| **`VERIFY`** | Evidência ou condição obrigatória ainda não comprovada (ex.: check pendente, garantia de runtime ainda não demonstrada ou estado intermediário sem prova suficiente). |
| **`ESCALATE`** | Decisão exige autoridade ou julgamento humano (ex.: `self_modified_oracle = true`, recuperação de `OUTCOME_UNKNOWN`, autorização explícita de egresso ou divergência de premissa). |
| **`DENY`** | Operação viola o mandato, uma regra obrigatória, a integridade criptográfica ou a fronteira de raiz confiável. |

> **Cláusula obrigatória — Operação ingovernável ≠ `ALLOW`:** Se a intenção estiver autorizada no mandato, mas o runtime selecionado não conseguir impor as restrições exigidas (ex.: campo obrigatório sem enforcement no executor ou ausência de fronteira de SO quando requerida), a operação **não pode** ser executada. Violações estruturais de contrato ou escopo resultam em **`DENY`**; situações que demandam decisão explícita de risco, exceção autorizada ou confirmação de estado ambíguo resultam em **`ESCALATE`**.

---

## 3. Princípios Arquiteturais Consolidados

1. **Imutabilidade e integridade do mandato:** `MissionEnvelope` é o registro imutável do mandato originalmente autorizado (`envelope_hash` sobre `contract_payload()`).
2. **Validade contínua das premissas críticas:** Autorização inicial não é permanente; revogação ou substituição de decisão crítica invalida despacho e integração.
3. **Leitura mínima e positiva:** O workspace isolado materializa exclusivamente o subconjunto permitido por `allowed_read_paths`, com precedência absoluta de `forbidden_paths` e `restricted_paths`.
4. **Escrita contida:** Escritas ocorrem apenas no workspace isolado e são validadas por `enforce_envelope_scope` antes de qualquer verificação ou integração.
5. **Comandos explícitos e verificáveis:** `allowed_commands` governa estruturalmente executáveis, argumentos e `cwd_rel`, sem shell.
6. **Honestidade sobre garantias do runtime:** Controles declarativos de cliente (como `opencode.json`) nunca são apresentados como contenção de sistema operacional.
7. **Verificação independente:** `Verified Outcome ≠ Agent Claim`; o agente executor não certifica a própria entrega.
8. **Raiz confiável única:** Nenhuma rota ou serviço opera Git em `repo_root` sem validação contra `project.source_root` via `_resolve_trusted_repo_root`.
9. **Recuperação auditável:** `OUTCOME_UNKNOWN` proíbe reaplicação cega e exige evidências verificáveis mais confirmação humana para resolução.
10. **Governabilidade composta:** Governabilidade é propriedade da tríade `(mandato + runtime + operação)`, nunca apenas do texto do mandato.
11. **Recomendação não equivale a autorização:** Sugestões de agentes ou do planner exigem aprovação explícita antes de gerar mandato.
12. **Aprendizado não equivale a conhecimento aprovado:** Memórias ou achados em runtime não adquirem autoridade normativa sem revisão.
13. **Descobertas não autorizam automaticamente novos objetivos:** Achados fora do escopo do envelope exigem novo mandato ou replanejamento aprovado.

---

## 4. Arquitetura em Quatro Fronteiras Coordenadas

Uma etapa bem-sucedida em uma fronteira **não autoriza automaticamente** a seguinte. Cada fronteira possui pré-condições, enforcement próprio e evidências persistidas.

```
[01. MANDATO] ──(gates pré-despacho)──▶ [02. EXECUÇÃO] ──(diff + hash)──▶ [03. VERIFICAÇÃO] ──(evidência independente)──▶ [04. INTEGRAÇÃO]
```

### Fronteira 01 — Mandato (*O que o agente está autorizado a fazer?*)

#### 4.1 `MissionEnvelope`
- **Decisão:** Preservar `MissionEnvelope` (`src/cockpit/domain/models.py`) como entidade única do mandato, sem criar entidades paralelas.
- **Invariante de hash:** Nenhum campo incluído em `contract_payload()` (`models.py:584-615`) pode ser silenciosamente ignorado no despacho.
- **Integridade vs. Enforcement:** `verify_integrity()` (`models.py:621-625`) comprova apenas que os campos não foram adulterados após criação; não comprova que o runtime impôs seus limites.
- **Imutabilidade:** Alterações em escopo de leitura/escrita, comandos, política de egress, orçamento ou premissas críticas exigem criação de nova versão do envelope (`supersedes_envelope_id`) e nova autorização humana.

#### 4.2 `authorization_ref`
- **Lacuna atual:** `l3_routes.py:321` e `mission_executor.py:622` aplicam consulta ao repositório apenas quando `auth_ref.startswith("dec_")`, e `MissionEnvelopeService.authorize_envelope` (`src/cockpit/services/mission_envelope.py:345-353`) também restringe a verificação de existência a `dec_` sem validar `lifecycle_state == APPROVED`, permitindo bypass por string arbitrária.
- **Decisão fechada:**
  - `authorization_ref` deve resolver obrigatoriamente para um registro de decisão persistido e verificável (`CockpitRepository.get_decision`).
  - A decisão deve pertencer ao mesmo `project_id` do envelope, estar em `LifecycleState.APPROVED` e não estar revogada, substituída ou invalidada.
  - É proibido fallback para string livre não tipada.
  - Centralizar a regra em um **único validador compartilhado** na camada de domínio/serviço, invocado obrigatoriamente nas três operações: autorização do envelope (`MissionEnvelopeService.authorize_envelope`), despacho da execução (`MissionExecutorService._validate_preconditions`) e integração (`WorkspaceIntegrationService.decide_and_integrate`).

#### 4.3 `decision_ids` e validade do mandato
- **Decisão fechada:**
  - Todas as decisões listadas em `envelope.decision_ids` (além de `authorization_ref`) devem existir no mesmo `project_id`, permanecer em estado `APPROVED` e não ter sofrido substituição/revogação.
  - A checagem ocorre em **dois checkpoints obrigatórios**: antes do despacho (`_validate_preconditions`) e no gate pré-integração.
  - Alterações em registros não vinculados às decisões/premissas do mandato não bloqueiam a missão; revogação ou drift de premissa crítica associada ao mandato gera `DENY` ou `ESCALATE` conforme a fase.

#### 4.4 `allowed_read_paths`
- **Lacuna atual:** `materialize_isolated_workspace` (`workspace_isolation.py:346-464`) não lê `envelope.allowed_read_paths`.
- **Decisão fechada:**
  - `allowed_read_paths` atua como **allowlist positiva** sobre os arquivos existentes em `base_commit_sha`, com as seguintes declarações explícitas:

    | Declaração | Semântica obrigatória |
    | :--- | :--- |
    | `[]` (ou ausente) | Nenhum caminho autorizado; falhar fechado (`DENY`), sem materializar o repositório inteiro. |
    | `["."]` | Repositório inteiro explicitamente autorizado, respeitando `forbidden_paths` e, quando aplicável à operação, `restricted_paths`. |
    | `["src/*.py"]` (contendo `*`, `?` ou `[`) | Rejeitado explicitamente (*fail-closed*: sintaxe de glob não suportada em `_path_matches_rule`, em vez de interpretação como nome literal). |

  - `forbidden_paths` é restrição própria do `MissionEnvelope`; `restricted_paths` é restrição da política de egress (`EgressPolicy`) e deve ser aplicada quando essa política for aplicável ao modo efetivo da operação (ex.: `EgressMode.CLOUD_ALLOWLISTED`), não constituindo filtro universal independente da política de egress.
  - A materialização futura (H0.2) deve receber e aplicar todas as restrições pertinentes ao modo efetivo da operação, preservando a precedência obrigatória: `forbidden_paths > restricted_paths (quando aplicável) > allowed_read_paths`.
  - Normalização via `normalize_workspace_relpath`, rejeitando traversal (`..`), caminhos absolutos, bytes NUL, `.git`, symlinks, hardlinks, reparse points e caracteres de glob (`*`, `?`, `[`), com detecção de colisão case-insensitive para Windows (`casefold()`).
  - Qualquer entrada em `allowed_read_paths` que não corresponda a nenhum arquivo existente em `base_commit_sha` falha explicitamente (enquanto a criação de arquivos novos é governada por `allowed_write_paths`).
  - Diretórios-pai vazios necessários para criação de arquivos em `allowed_write_paths` podem ser criados no workspace sem extrair arquivos irmãos não listados em `allowed_read_paths`.

#### 4.5 `allowed_write_paths`
- **Decisão fechada:** O escopo de escrita é imposto sobre o workspace isolado pós-execução via `inspect_workspace_changes` e `enforce_envelope_scope` (`mission_executor.py:323-329`), descartando o patch em modo *fail-closed* caso qualquer arquivo criado, modificado ou removido esteja fora de `allowed_write_paths` ou incida em `forbidden_paths`. Na integração (`workspace_integration.py:307`), os caminhos-alvo extraídos do diff são revalidados contra traversal e symlinks antes de `git apply`.

#### 4.6 `allowed_commands`
- **Lacuna atual:** `allowed_commands` não é confrontado em `mission_executor.py`.
- **Decisão fechada:**
  - `allowed_commands` governa todos os comandos de verificação (`check_commands`) e comandos de execução disparados pelo envelope, sem permitir que `check_commands` contorne `allowed_commands`.
  - Correspondência determinística de `CommandSpec` (sem autorização genérica por prefixo, template amplo ou argumentos posicionais não tipados):
    - `executable` deve corresponder exatamente ao executável autorizado;
    - `argv` deve corresponder à estrutura declarada no `CommandSpec` autorizado em `envelope.allowed_commands`, com flags e subcomandos pertencentes a uma lista fechada, rejeitando argumentos adicionais não declarados (incluindo `-c` ou `-m` quando não explicitamente contemplados pelo `CommandSpec` correspondente, seja em execução ou em `check_commands`);
    - valores variáveis só podem ser aceitos quando representados por campos tipados e regras explícitas no contrato;
    - `cwd_rel` normalizado, `env_profile` e limites de execução aplicáveis (`timeout_seconds`) devem ser confrontados com os valores autorizados;
    - `shell=False` é obrigatório.
  - Comandos não declarados em `envelope.allowed_commands` recebem **`DENY`** antes do lançamento de qualquer processo.
  - A auditoria deve registrar distintamente: (1) **comando declarado** no envelope, (2) **comando solicitado** na chamada e (3) **comando efetivamente executado**.
  - **Ressalva explícita sobre `python -I -c` (controles esperados vs. garantias comprovadas):** O nome do executável (`python.exe`) não garante segurança porque `-c` executa código dinâmico arbitrário. Quando utilizado como payload de execução primária (sem confundir o payload primário com os comandos de verificação de `check_commands`), AppContainer 0-capability, DACLs, Job Object e escopo materializado são **controles de contenção esperados** — sua eficácia real depende de comprovação empírica em runtime (`H0.0` para as propriedades do isolamento Windows; `H0.2` para enforcement de escopo e integração com verificação independente). A presença de chamadas de AppContainer no código não constitui, isoladamente, prova de contenção efetiva, e nenhuma garantia ainda não demonstrada pode ser classificada como comprovada.

#### 4.7 `retry_budget` e `stop_conditions`
- **Regra vigente de `retry_budget`:**
  - `retry_budget = 0`: tentativa inicial única, sem follow-up permitido.
  - `retry_budget = 1`: tentativa inicial única, com possibilidade de até um follow-up governado pós-execução (`v2`).
  - O follow-up `v2` obrigatoriamente recebe `retry_budget = 0` (`type(...) is int`), bloqueando `v3` e reutilização do orçamento.
  - Valores diferentes de `0` e `1` — incluindo `bool` e negativos — são rejeitados fail-closed no executor com `ExecutionPreconditionError` (**`DENY`**).
  - Nenhum envelope pode ser executado duas vezes (transições terminais `COMPLETED`/`INTERRUPTED`).
- **Regra vigente de `stop_conditions`:** enquanto não houver avaliador para `stop_conditions` não vazias, envelopes com `stop_conditions` não suportadas continuam falhando fechado no executor (**`DENY`**).
- **Histórico:**
  1. **Restrição original provisória (`ADR-020`):** `retry_budget = 0` (default em `models.py:536`) era o único valor aceito pelo executor; enquanto não havia orquestrador de retry compatível, `retry_budget > 0` era bloqueado sem exceção humana.
  2. **Onda 5.3b:** introduziu o follow-up governado pós-execução com `retry_budget = 0` obrigatório em `v2`, mantendo a trava legada no executor.
  3. **Onda 5.4-TCB:** atualizou o guard em `MissionExecutorService._validate_preconditions` para aceitar `{0, 1}` (`type(...) is int`), preservando tentativa única por envelope.

#### 4.8 `EgressMode` e `EgressPolicy`
- **Estado atual:** `egress_governance.py` implementa `EgressPolicy`, `EgressPackage`, `EgressAuthorization` (com `envelope_id`, `package_hash`, `expires_at`) e `EgressDecision`.
- **Decisão fechada:** Preservar a separação entre `MissionEnvelope` e `EgressPolicy`, exigindo vínculo verificável no momento do egresso: `verify_sealed_egress` deve confirmar que `EgressAuthorization` pertence ao mesmo `envelope_id` (e missão associada), possui `package_hash` idêntico, não está expirada e foi confirmada por ator autenticado quando `EgressMode == CLOUD_ALLOWLISTED`. Divergência entre mandato e política de egress resulta em **`DENY`**.

---

### Fronteira 02 — Execução (*O runtime consegue impor as restrições do mandato?*)

#### Caminhos reais mapeados
- **`POST /api/harness/execute-python`** e **`POST /api/envelopes/{id}/execute`** (`l3_routes.py:378+`): exigem `COCKPIT_HARNESS_ENABLED` e executam `run_python_in_appcontainer` (`win_appcontainer.py:419-809`) com perfil AppContainer 0-capability, DACLs (`work_root:(RX)`, `cwd:(OI)(CI)M`), Job Object (`KILL_ON_JOB_CLOSE`, memória, processos ativos, timeout) e env mínimo de 10 chaves.
- **`POST /api/envelopes/{id}/propose`** (`l3_routes.py:230+`): aciona `OpenCodeAdapter.generate_proposal` (`opencode_adapter.py:852+`) via `subprocess.Popen` anexado a Job Object (`KILL_ON_JOB_CLOSE`), `XDG_*` isolado e snapshot Git pré/pós.
- **Materialização:** `materialize_isolated_workspace` exporta `git archive` sem `.git` para `cwd/repo`.
- **Integração:** `workspace_integration.py` aplica patch validado no repositório local via `git apply`.

#### 4.9 AppContainer e garantias Windows
- **Decisão:** A ADR-020 separa explicitamente o que está **implementado no código** (`win_appcontainer.py:493-615`) do que está **comprovado em runtime**.
- **Pré-requisito obrigatório da PoC H0.0:** antes de autorizar qualquer execução autônoma real em Windows, comprovar empiricamente em runtime:
  1. `ACCESS_DENIED` efetivo para leitura/escrita fora da DACL concedida ao perfil AppContainer;
  2. bloqueio efetivo de rede sob perfil 0-capability (`CapabilityCount = 0`);
  3. encerramento garantido de processos descendentes pelo Job Object ao expirar timeout ou fechar o handle.

#### 4.10 OpenCode `proposal_only`
- **Decisão:** Registrar formalmente que `_build_restrictive_opencode_config` (`opencode_adapter.py:176-199`) é uma **política declarativa enviada ao cliente** (`opencode.json` + `--agent cockpit_proposal_only`), não uma fronteira de segurança do sistema operacional.
- **Garantias reais existentes:** filtragem de segredos na entrada (`detect_secrets`), `context_bundle.md` em modo `0o444`, `_build_minimal_env` redirecionando `USERPROFILE`/`HOME`/`XDG_*`/`TEMP`, Job Object com `KILL_ON_JOB_CLOSE` e detecção pós-execução via `_capture_git_snapshot`.
- **Garantia ausente:** o processo `opencode` executa com o token Windows do usuário pai, sem AppContainer e sem DACL restritiva de filesystem/rede. Portanto, `proposal_only` **não equivale** a execução isolada pelo SO.

#### 4.11 Credencial MCP efêmera
- **Problema transferido do Marco 4:** `opencode mcp add --env` pode persistir `COCKPIT_MCP_TOKEN` em texto claro em `opencode.json`.
- **Decisão arquitetural (implementação pós-H0):**
  - Credenciais MCP para execução autônoma devem ser **efêmeras**, vinculadas a `(mission_id, envelope_id)`, com escopo mínimo (`allowed_projects`, `allowed_purposes`), TTL curto, revogação imediata no encerramento da execução e revalidação no SQLite a cada chamada (`governed_access.py`).
  - É proibida a persistência do token bruto em `opencode.json` ou arquivos de configuração em disco.
  - **Alternativas de provisionamento avaliadas:**
    - *Injeção via variável de ambiente em memória por processo wrapper efêmero* (validada no Marco 4 Bloco 1, sem escrita em `opencode.json`, mantendo a ressalva de que o processo filho lê seu próprio ambiente): **adotada como linha base** para clientes CLI que suportam `stdio` com herança controlada de ambiente em memória.
    - *Persistência em `opencode.json` (`--env`)*: **rejeitada** por exposição em disco.

---

### Fronteira 03 — Verificação (*O resultado satisfaz o mandato sem confiar no executor?*)

Classificação obrigatória de artefatos na verificação:
1. **Código e artefatos produzidos pelo agente:** não confiáveis.
2. **Checks de origem confiável do projeto:** candidatos à certificação independente.
3. **Checks propostos ou modificados pelo agente:** evidências auxiliares, nunca suficientes por si sós para certificação independente.

#### 4.12 `check_runner`
- **Decisão:** Corrigir `_default_isolated_check_runner` (`mission_executor.py:137-157`) na fase H0.2 para que:
  1. gere uma cópia controlada do workspace pós-execução (após `inspect_workspace_changes` e `enforce_envelope_scope`);
  2. registre e valide o hash do workspace de entrada antes dos checks;
  3. entregue a cópia controlada ao **segundo AppContainer 0-capability** (via `pre_execution_hook`, respeitando `cmd.cwd_rel`), mantendo diretórios temporários graváveis separados dos arquivos sob verificação quando necessário;
  4. recalcule o hash pós-checks para detectar qualquer mutação indevida no workspace de verificação;
  5. registre `stdout`, `stderr` sanitizados, `exit_code` e hashes como evidência reproduzível.

#### 4.13 `self_modified_oracle`
- **Regra objetiva:** Calcular `modified_paths ∩ trusted_check_paths` (cobrindo `tests/`, `conftest.py`, `pyproject.toml`, configurações de linter e configurações de runner).
- Se a interseção for não vazia: marcar `self_modified_oracle = true`, negar certificação automática independente e exigir **`ESCALATE`** humano.
- **Ressalva obrigatória:** A interseção vazia **não prova** independência absoluta do oráculo, pois o agente pode alterar código de produção, fixtures indiretas ou dependências importadas pelos testes. Por isso, origem confiável e integridade dos checks constituem requisitos separados.

#### 4.14 Resultado verificado (`Verified Outcome ≠ Agent Claim`)
- A conclusão do agente executor (`exit_code == 0`) é apenas uma alegação (`Agent Claim`). A promoção para `Verified Outcome` exige: hash do diff íntegro, `enforce_envelope_scope` aprovado, checks confiáveis aprovados em isolamento sem mutação posterior, `self_modified_oracle == false` e rastreabilidade completa do verificador e dos hashes.

---

### Fronteira 04 — Integração (*O resultado pode ser incorporado ao projeto real?*)

#### 4.15 Raiz confiável
- **Correção cirúrgica prioritária:** Corrigir `reconcile_execution_integration` (`l3_routes.py:570`) e `WorkspaceIntegrationService.reconcile_integration` para que **todo** `repo_root` informado passe por `_resolve_trusted_repo_root(envelope.project_id, body.repo_root)` antes de qualquer acesso ao filesystem ou comando Git, rejeitando caminhos inválidos com HTTP 4xx sem contaminar o registro de integração com `OUTCOME_UNKNOWN`.

#### 4.16 Revalidação pré-integração
- Antes de aplicar qualquer patch no repositório real, o gate de integração deve revalidar: integridade do `MissionEnvelope`, `authorization_ref` e `decision_ids` críticos ainda `APPROVED` (sem revogação/substituição durante `DISPATCHED` ou `HELD`), premissas críticas, `expected_base_commit_sha`, working tree limpa nos alvos, `patch_hash`, `enforce_envelope_scope` e evidências de verificação. Revogação ou drift de decisão crítica gera **`DENY`** ou **`ESCALATE`**, nunca aplicação automática.

#### 4.17 Recuperação auditável de `OUTCOME_UNKNOWN`
- **Decisão:** Manter `OUTCOME_UNKNOWN` bloqueado contra reaplicação cega em `decide_and_integrate`.
- **Contrato de recuperação (pós-H0):** Definir procedimento auditável em duas etapas:
  1. **Coleta de evidências obrigatórias:** `observed_head_sha`, `git status --porcelain -- <target_paths>`, comparação do working tree atual com o `patch_hash` e `execution.diff_text`, histórico de `WorkspaceIntegrationEvent` e estado persistido.
  2. **Resolução determinística com confirmação humana:**
     - **Patch não aplicado (`→ HELD` com confirmação humana):** quando `HEAD == expected_base_commit_sha`, `target_paths` estiverem limpos (`git status --porcelain -- <target_paths>` vazio) e `git apply --check -` com `execution.diff_text` retornar `0`, permitir transição auditada para `HELD` com registro de evento e `human_confirmation_evidence`.
     - **Patch integralmente aplicado (`→ APPLIED` sem reexecutar `git apply`):** quando `HEAD == expected_base_commit_sha`, `git apply --reverse --check -` retornar `0` **e** for verificado que as alterações observadas nos `target_paths` correspondem integralmente ao patch esperado (`patch_hash`), sem modificações não relacionadas nesses alvos, registrar resolução auditada para `APPLIED`.
     - **Aplicação parcial, divergência de `HEAD` ou evidência insuficiente:** exigir intervenção manual (**`ESCALATE`**), sem reaplicação automática.

---

## 5. Matriz de Implementação, Garantias e Evidências

| Requisito / Controle | Comportamento atual | Lacuna identificada | Decisão arquitetural (ADR-020) | Evidência de código | Classificação atual | Fase prevista |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **`reconcile` raiz confiável** | Usa `Path(body.repo_root)` direto | Sem `_resolve_trusted_repo_root`; risco de inspeção fora do projeto e `OUTCOME_UNKNOWN` | Validar `repo_root` contra `project.source_root` na rota e serviço | `l3_routes.py:570`; `workspace_integration.py:510` | **Não implementado** (em `integrate` está implementado/testado) | **Correção cirúrgica prioritária** |
| **AppContainer 0-capability + Job Object** | Configura `CreateAppContainerProfile`, DACLs, Job Object e env mínimo | Faltam provas empíricas em runtime de acesso negado, rede e filhos | Exigir bateria de prova real no Windows como pré-requisito da PoC | `win_appcontainer.py:419-809` | **Implementado**; prova de runtime real **Não demonstrada** | **H0.0** |
| **`authorization_ref` e `decision_ids`** | Valida decisão `APPROVED` só em `l3_routes`/`mission_executor` para `dec_`; `MissionEnvelopeService` nem checa `APPROVED` | Aceita string livre fora de `dec_`; não revalida `decision_ids` no despacho/integração | Validador único compartilhado em `authorize_envelope`, despacho e `decide_and_integrate` | `mission_executor.py:619-635`; `l3_routes.py:320-327`; `mission_envelope.py:345-353` | **Implementado parcialmente** | **H0.1** |
| **`allowed_read_paths`** | Campo no hash, mas não lido na materialização | Materializa todo o repo (exceto `forbidden_paths`) | Allowlist positiva fail-closed com precedência `forbidden > restricted > allowed_read` | `workspace_isolation.py:346-464` | **Não demonstrado / Não implementado** | **H0.2** |
| **`allowed_write_paths`** | `enforce_envelope_scope` valida diff pós-execução | — | Manter fail-closed no workspace isolado e pré-integração | `mission_executor.py:326-329`; `workspace_integration.py:307` | **Implementado e Testado** | Mantido |
| **`allowed_commands`** | Validado apenas na criação do modelo; executor só checa `python` em `check_commands` | Sem comparação estruturada de `argv` contra o envelope | Enforcement estruturado de `argv`/`cwd_rel` com `shell=False` e auditoria em 3 níveis | `models.py:534`; `mission_executor.py:595-602` | **Não implementado** | **H0.2** |
| **`retry_budget` e `stop_conditions`** | Campos no hash, ignorados no executor | Executa sem impor limites declarados | Falhar fechado (`DENY`) enquanto não houver suporte | `models.py:536, 541, 607, 611` | **Não implementado** | **H0.2** |
| **`check_runner` isolado** | Segundo AppContainer 0-capability roda em `repo` vazio | Ignora `workspace_dir` e `cmd.cwd_rel` | Entregar cópia pré-hasheada do workspace pós-execução e revalidar hash após checks | `mission_executor.py:137-157` | **Implementado (desconectado)** | **H0.2** |
| **`self_modified_oracle`** | Inexistente no código | Agente pode modificar testes em `allowed_write_paths` | Calcular `modified_paths ∩ trusted_check_paths` e exigir `ESCALATE` | — | **Não implementado** | **H0.2** |
| **`OpenCode proposal_only`** | `opencode.json` (`deny`) + Job Object `KILL_ON_JOB_CLOSE` | Sem AppContainer/DACL no SO | Classificar como controle declarativo de cliente, não contenção de SO | `opencode_adapter.py:176-199, 348-388` | **Implementado (declarativo)** | Documentado / Pós-H0 |
| **Credencial MCP efêmera** | Token via `COCKPIT_MCP_TOKEN` único no startup | Risco de persistência em `opencode.json` via `--env` | Credencial efêmera `(mission_id, envelope_id)` sem persistência em disco | `mcp/server.py:327-344` | **Parcial (startup)**; efêmero por missão **Não implementado** | **Pós-H0** |
| **Recuperação de `OUTCOME_UNKNOWN`** | Estado terminal bloqueante | Sem procedimento de resolução | Recuperação auditável por evidências + confirmação humana | `workspace_integration.py:532-559` | **Não implementado** | **Pós-H0** |

---

## 6. Plano de Implementação e Critérios de Aceitação

As fases são sequenciais nas dependências de segurança, permitindo que documentação e observabilidade evoluam sem antecipar enforcement não provado:

1. **PR documental (este ADR-020):**
   - *Critério:* aprovação humana e revisão técnica sem alterações de código de produção.
2. **PR cirúrgica prioritária (`reconcile_execution_integration`):**
   - *Critério:* validar `body.repo_root` com `_resolve_trusted_repo_root`, rejeitar caminho fora de `project.source_root` com HTTP 4xx antes de invocar Git, e teste de regressão provando que o registro não é contaminado com `OUTCOME_UNKNOWN`.
3. **H0.0 — Prova de runtime Windows (pré-requisito de execução autônoma):**
   - *Critério:* testes reais no Windows comprovando `ACCESS_DENIED` fora da DACL, bloqueio de rede em 0-capability e encerramento de processos filhos pelo Job Object.
4. **H0.1 — Integridade contínua do mandato:**
   - *Critério:* `authorization_ref` obrigatório para decisão persistida `APPROVED` (sem bypass não-`dec_`), revalidação de `decision_ids` e drift crítico antes do despacho e antes da integração.
5. **H0.2 — Enforcement e verificação independente (depende de H0.0 e H0.1):**
   - *Critério:* materialização positiva por `allowed_read_paths`, enforcement estruturado de `allowed_commands`, bloqueio fail-closed de `retry_budget`/`stop_conditions` não suportados, cópia pré-hasheada para o segundo AppContainer e detecção `self_modified_oracle` com `ESCALATE`.
6. **Pós-H0 (independente da PoC H0, após H0.1/H0.2):**
   - Teste vertical ponta a ponta, recuperação auditável de `OUTCOME_UNKNOWN`, credenciais MCP efêmeras por `(mission_id, envelope_id)`, evolução da API de observabilidade, ADR-021 e primeira fatia vertical do frontend.

---

## 7. Relação com o Frontend e a Visão do Cockpit

Esta ADR não especifica telas ou componentes de UI, mas congela os contratos que a futura interface deve consumir sem distorção:
- Expor literalmente os vereditos `ALLOW`, `VERIFY`, `ESCALATE`, `DENY`, estados reais de missão/execução/integração, decisões, premissas, drift, hashes, escopo de leitura/escrita, `EgressMode`, estado de verificação (`self_modified_oracle`) e limitações declaradas do runtime (ex.: `proposal_only` sem isolamento de SO).
- **Fronteira de apresentação:** `Modo Normal` e `Modo Fantasia` pertencem exclusivamente à camada de apresentação do frontend e não podem alterar nomes de estados, vereditos, contratos de API ou persistência no domínio.

---

## 8. Alternativas Consideradas e Rejeitadas

1. **Confiar em `opencode.json` como isolamento de segurança:** Rejeitada porque o próprio processo cliente controla/interpreta a configuração e executa com o token do usuário Windows.
2. **Permitir transição livre de saída de `OUTCOME_UNKNOWN` para `HELD`:** Rejeitada pelo risco de reaplicação dupla de patches parcialmente aplicados; substituída por recuperação baseada em evidências e confirmação humana.
3. **Executar checks no mesmo AppContainer ou sem copiar o workspace:** Rejeitada; o mesmo container mistura executor e verificador, e o container vazio atual impede verificar o código produzido.
4. **Aceitar `python.exe` como sinônimo de comando seguro sem validar `argv`:** Rejeitada porque `python -I -c` executa código dinâmico arbitrário; o nome do binário não substitui contenção de SO nem contrato explícito de `allowed_commands`.

---

## 9. Nota de Status (Consolidação da H0)

- As entregas **`H0.0`** a **`H0.2b`** estão integradas na `main`.
- A consolidação das garantias comprovadas, limitações conhecidas e riscos residuais da H0 está documentada em [H0_GARANTIAS_E_LIMITACOES.md](../H0_GARANTIAS_E_LIMITACOES.md).
- A demonstração vertical ponta a ponta e o experimento A/B da **H1** precedem a futura **`ADR-021`**.
