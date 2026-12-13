# ADR-017 — Integridade das Fronteiras de Revalidação e Sucessão

- **Status:** Implementado (Fase GREEN concluída — aguardando revisão e aprovação de PR)
- **Data:** 13 de dezembro de 2026
- **Branch:** `fix/adr-017-revalidation-and-succession-boundaries` (a partir de `main` `138a441`)
- **Relacionado a:** `ADR-014`, `ADR-016`, `COMPILER_VERSION = "0.4.0"`, `__version__ = "0.4.2"`

---

## 1. Contexto e Problema

A auditoria complementar pós-merge do PR #14 (`138a441`, `ADR-016`) confirmou quatro lacunas concretas nas fronteiras de revalidação de evidências e de sucessão entre etapas:

1. **Seletor ausente ou ambíguo (`manifest_scanner_v1`):** em `GovernanceService.confirm_item_evidence_revalidation()`, quando uma evidência derivada de `manifest_scanner_v1` não tem `selector`/`excerpt_hash` preenchidos (por exemplo, após rescan pré-migração em item cujo título foi editado pelo humano) e `infer_manifest_selector()` retorna `None`, o código cai no fallback de hash do arquivo inteiro e confirma o item sem comprovar que o trecho original permanece igual.
2. **Concorrência (TOCTOU) e transição de estado na revalidação:**
   - A leitura do item/evidências e a validação em disco ocorrem fora da transação de `revalidate_item_evidence_atomic()`, que executa `UPDATE ... WHERE id = ?` sem verificar o estado esperado do item nem os hashes observados das evidências.
   - `confirm_item_evidence_revalidation()` apenas recusa `revoked` e `superseded`, permitindo que itens em `captured` ou `in_review` sejam promovidos diretamente para `approved` sem passar pelo fluxo normal de aprovação.
3. **Evidências locais sem `content_hash`:** `verify_local_sources()` ignora silenciosamente evidências `local_file` sem `content_hash` e devolve `status = OK` com a mensagem `"Todas as fontes locais verificadas estão íntegras."`, sem informar que houve fontes locais não verificadas.
4. **Sucessão entre etapas:**
   - `ContextCompiler.compile_route()` monta `superseded_with_approved_successor` sobre todos os itens do projeto antes de filtrar pela etapa compilada. Assim, um sucessor aprovado restrito à `Etapa 2` destrava silenciosamente um item obrigatório `superseded` da `Etapa 1` (ou global `stage_id = None`), deixando a etapa sem o requisito e sem o substituto no pacote.
   - Além disso, corrigir apenas o compilador sem prevenir a criação de substitutos incompatíveis e sem oferecer uma saída para dados já gravados criaria um bloqueio sem saída (pois `retire_context_item()` hoje retorna `CONFLICT` para itens já em `superseded`).

---

## 2. Invariantes e Decisões Arquiteturais

### 2.1. Ponto 1 — Seletor ausente ou ambíguo nunca cai no fallback integral (`manifest_scanner_v1`)
- **Invariante:** Uma evidência produzida por `manifest_scanner_v1` sem `selector`/`excerpt_hash` persistidos só pode ser confirmada em `confirm_item_evidence_revalidation()` se o trecho original (`Trecho extraído: ` ou `Trecho original: ` em `evidence.notes`) e o `selector` forem resolvidos deterministicamente **e** o trecho atual no arquivo for idêntico ao trecho original.
- **Falha segura:** Se `orig_excerpt is None` **ou** `infer_manifest_selector()` retornar `None`, `confirm_item_evidence_revalidation()` **deve retornar `ServiceStatus.CONFLICT`** com `details["reason"] = "selector_unresolvable"` (HTTP 409 na API), exigindo substituição ou aposentadoria.
- **Preservação:** Evidências manuais (`verification_method != "manifest_scanner_v1"`) sem `selector` preservam a revalidação por hash integral sob confirmação humana explícita.

### 2.2. Ponto 2 — Revalidação otimista (sem TOCTOU) e respeito ao estado de governança
- **Invariante de estado:** `confirm_item_evidence_revalidation()` não é uma rota alternativa de aprovação inicial. Ela **só aceita itens em `review_required` ou `approved`**; itens em `captured`, `in_review`, `revoked` ou `superseded` devem receber `ServiceStatus.CONFLICT`.
- **Invariante de concorrência:** `revalidate_item_evidence_atomic()` deve receber o `expected_item_state` e os hashes esperados (`expected_content_hash`, `expected_excerpt_hash`) de cada evidência lida na fase de verificação, aplicando atualizações condicionais dentro da mesma transação SQLite:
  - `UPDATE evidence ... WHERE id = ? AND content_hash IS ? AND excerpt_hash IS ?` (exigindo `rowcount == 1`);
  - `UPDATE context_items ... WHERE id = ? AND lifecycle_state = ?` (exigindo `rowcount == 1`).
- **Rollback atômico:** Se qualquer `rowcount != 1`, a transação inteira sofre rollback (nenhuma evidência e nenhum item é alterado) e `confirm_item_evidence_revalidation()` retorna `ServiceStatus.CONFLICT` com `details["reason"] = "concurrent_modification"`.
- **Limite residual conhecido (disco vs. SQLite):** Esta proteção garante consistência otimista atômica sobre as linhas do SQLite contra gravações concorrentes no banco. Como a leitura do arquivo em disco ocorre antes da transação SQLite, uma alteração externa no sistema de arquivos entre a leitura e o `COMMIT` não forma uma operação atômica única de sistema operacional.

### 2.3. Ponto 3 — Transparência explícita para evidências locais sem hash e fontes divergentes sem itens ativos
- **Decisão de contrato:** `verify_local_sources()` **mantém `status = ServiceStatus.OK`** apenas quando nenhuma fonte local verificável divergiu ou falhou na leitura (`flagged_item_ids`, `stale_evidence_ids` e `unverifiable_evidence_ids` vazios). Caso haja evidência divergente ou inverificável mesmo sem itens ativos afetados (por exemplo, vinculada apenas a itens `revoked`/`superseded` ou órfã), retorna `ServiceStatus.STALE_SOURCE` com mensagem explícita separando evidências afetadas de itens ativos. Quando a única pendência for a ausência de `content_hash`, mantém `status = ServiceStatus.OK` sem afirmar que todas as fontes locais estão íntegras.
- **Estrutura de `details`:** `verify_local_sources()` deve retornar explicitamente em `details`:
  - `verified_evidence_ids`: evidências locais verificadas e íntegras;
  - `stale_evidence_ids`: evidências locais cujo arquivo ou trecho divergiu do hash registrado;
  - `unverifiable_evidence_ids`: evidências locais com hash cujo arquivo não foi encontrado ou não pôde ser lido (continuam marcando itens ativos vinculados como `review_required`);
  - `unhashed_evidence_ids`: evidências `local_file` sem `content_hash`;
  - `non_local_count`: quantidade de evidências cujo `source_type != LOCAL_FILE`.
- **Mensagem e UI:** Quando `unhashed_evidence_ids` não estiver vazio e não houver divergências, a mensagem deve explicitar o aviso (ex.: informando quantas evidências locais sem hash não puderam ser verificadas). Na interface (`ProjectOverview` / `App.tsx`), `verifyMessage` já renderiza diretamente `res.message`; no GREEN, confirmaremos que esse aviso é exibido ao usuário.

### 2.4. Ponto 4 — Integridade da sucessão entre etapas (Defesa + Prevenção + Saída para dados legados)
- **Defesa no compilador (`ContextCompiler.compile_route()`):**
  - Um item obrigatório em estado `SUPERSEDED` na compilação da etapa `S` só é liberado se existir uma ponta `APPROVED` na sua cadeia de sucessão (`supersedes_id`, direta ou transitiva) que seja **aplicável à etapa `S`** (`successor.stage_id is None or successor.stage_id == S`).
  - Se o sucessor aprovado pertencer exclusivamente a outra etapa (`successor.stage_id != S`), ele não entra no pacote de `S` e **não libera** o item antigo na compilação de `S`.
- **Prevenção obrigatória (`GovernanceService.promote_candidate()`):**
  - Ao promover um candidato que substitui `prev_item` (`previous_item_id is not None`), o `stage_id` efetivo do novo item **não pode restringir** o escopo de etapas coberto por `prev_item`:
    - Se `prev_item.stage_id is None` (global): o substituto deve ser `None` (global). Tentar restringir para uma etapa específica (`stage_id = stg_1`) é recusado com `ServiceStatus.CONFLICT` (HTTP 409).
    - Se `prev_item.stage_id == stg_1`: omitir `stage_id` (`stage_id = None`) herda `prev_item.stage_id` (`stg_1`), preservando o escopo original; informar `stage_id == stg_1` também é aceito. Tentar substituir por outra etapa distinta (`stage_id = stg_2`) é recusado com `ServiceStatus.CONFLICT` (HTTP 409).
- **Imutabilidade de estado em `superseded`:** `PATCH /api/items/{item_id}/state` (via `GovernanceService.update_context_item_state`) recusa com `ServiceStatus.CONFLICT` (HTTP 409) qualquer transição direta a partir de `SUPERSEDED` (como `superseded -> approved`), e o `Mapa Vivo` desabilita os botões genéricos de estado para nós em `superseded`, garantindo que o único caminho para destravar dados legados seja a aposentadoria com justificativa ou a substituição.
- **Saída segura para dados já gravados (sem bloqueio sem saída):**
  - Se um banco existente já contiver um item `A` em estado `SUPERSEDED` cujo sucessor aprovado `B` pertença a outra etapa (deixando a etapa `S` bloqueada por `A`), `retire_context_item(item_id, rationale=..., actor=..., stage_id=...)` (e `POST /api/items/{item_id}/retire`) deve permitir aposentar `A` para a etapa desprotegida `S` (ou globalmente quando `stage_id=None` e `A` não possui sucessor global aprovado), criando um registro histórico de aposentadoria (`NARRATIVE_SUMMARY` com `retired_item_id=A.id`, `supersedes_id=A.id`, `stage_id=target_stage_id`) **sem alterar nem remover `B`**.
  - Na interface (`Mapa Vivo`), itens em estado `superseded` que estejam na lista de `blockingReasons` da etapa ativa devem expor o botão **`Aposentar item`** (com justificativa), permitindo destravar a etapa pela própria tela.
  - Se o item já estiver `REVOKED`, ou se já estiver `SUPERSEDED` e coberto por sucessor aprovado aplicável à etapa alvo, `retire_context_item()` continua retornando `ServiceStatus.CONFLICT` (HTTP 409).

---

## 3. Critérios de Aceitação

1. **Ponto 1:** Evidência `manifest_scanner_v1` sem `selector`/`excerpt_hash` com título editado ou `notes` sem marcador de trecho retorna `CONFLICT` (`selector_unresolvable`) em `confirm_item_evidence_revalidation()`.
2. **Ponto 2:**
   - Alteração concorrente de `lifecycle_state` do item ou de `content_hash`/`excerpt_hash` da evidência aborta `revalidate_item_evidence_atomic()` com rollback completo e retorna `CONFLICT`.
   - Itens em `captured` ou `in_review` recebem `CONFLICT` em `confirm_item_evidence_revalidation()`.
3. **Ponto 3:** `verify_local_sources()` retorna `status == OK` com `details` contendo as cinco chaves especificadas e mensagem clara quando há evidência local sem hash, sem afirmar que todas as fontes locais estão íntegras.
4. **Ponto 4:**
   - Compilador bloqueia etapa `S` quando o sucessor aprovado do item obrigatório pertence apenas a outra etapa (direta ou transitivamente), e libera quando o sucessor é global (`None`) ou da própria etapa `S`.
   - `promote_candidate()` recusa (HTTP 409 / `CONFLICT`) substituto que restrinja ou troque a etapa de forma incompatível.
   - Dados já gravados com substituto em outra etapa podem ser destravados via `POST /api/items/{item_id}/retire` (e botão no `Mapa Vivo`) sem perder o sucessor `B` na outra etapa e sem incluir o registro de aposentadoria no pacote compilado.
5. **Regressão:** Todos os testes existentes (Python e Vitest) permanecem intactos e verdes, sem afrouxamento de asserções.

---

## 4. Escopo Explícito

Este ciclo trata **exclusivamente** os quatro pontos acima (`ADR-017`). Continuam fora deste PR: `</UNTRUSTED_SKILL>` case-insensitive, separação visual `integrityState`/`verificationState` no Mapa Vivo, refatoração do SQL de backfill em `database.py`, `benchmarks/marco-5/runs.json` e `Pinned-Dependencies`.
