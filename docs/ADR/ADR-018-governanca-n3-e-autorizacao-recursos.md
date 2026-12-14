# ADR-018 — Governança do N3 e Autorização de Recursos de Skill

- **Status:** Aceito para 1ª Entrega N3 *(Decisões bloqueadoras fechadas em 14/12/2026; aguardando aprovação do plano de TDD antes de iniciar implementação)*
- **Data:** 13 de dezembro de 2026
- **Branch:** `docs/adr-018-governanca-n3` (a partir de `main` `131c633`)
- **Relacionado a:** `docs/PRODUCT_SPEC.md` (Seções 5, 9.4, 10.2 e 10.3), `ADR-014`, `ADR-016`, `ADR-017`, `docs/PROPOSTA_MARCO_5.md`, baseline isolada em `test/progressive-disclosure-contract` (`86f8f90`, `tests/test_progressive_disclosure_contract.py`), `COMPILER_VERSION = "0.4.0"`, `__version__ = "0.4.2"`

---

## Princípio Orientador

> **O Cockpit nunca deve confundir o que uma skill declara precisar, o que o humano autoriza, o que o compilador seleciona e o que o pacote efetivamente entrega.**

Este princípio estende a Estrela Norte do projeto (*"Antes de gastar tokens, decidir o que a IA precisa saber e mostrar ao humano, em um mapa vivo, o caminho que ele pode escolher"*) para o nível `N3` da divulgação progressiva de skills.

---

## 1. Contexto, Problema e Evidências Reais

A inspeção estática de conformidade entre `docs/PRODUCT_SPEC.md` e o código atual (`main` em `131c633`) identificou que o nível `N3` está apenas parcialmente esboçado nos enums e no serializador JSON, sem governança de origem, autorização humana, seleção determinística, estimativa de orçamento nem projeção em Markdown.

A síntese das cinco pendências identificadas na auditoria de `131c633` e sua relação com a suíte de contrato (`tests/test_progressive_disclosure_contract.py`, versionada isoladamente em `test/progressive-disclosure-contract` commit `86f8f90`, **sem resultados de execução reivindicados nesta auditoria documental**) é:

| ID | Lacuna confirmada por inspeção | Origem da constatação e evidência (`131c633`) | Impacto |
| :---: | :--- | :--- | :--- |
| **A** | Compilador nunca seleciona `N3` | **Caracterizada na suíte** (`test_current_compiler_selects_only_n1_or_n2_pending_adr018`, sem `xfail`) + inspeção: `IncludedLevel.N3` existe em `src/cockpit/domain/enums.py:64,72` e `src/cockpit/export/renderer.py:55,64-65`, porém `src/cockpit/services/compiler.py` seleciona apenas `N2` e `N1` (`L395, L409, L597-598, L794, L815, L831, L906, L969, L1011`). | O nível `N3` previsto na especificação é inalcançável via compilação. |
| **B** | Recursos N3 não chegam ao Markdown | **Contrato `xfail`** (`test_markdown_delivers_same_resources_as_json_snapshot_for_n3`, `@pytest.mark.xfail(strict=True, raises=AssertionError)`) + inspeção: `format_skill_payload()` (`src/cockpit/export/renderer.py:64-65`) inclui `base["resources"]` no snapshot JSON em `N3`, mas `render_package_markdown()` (`L302-320`) renderiza apenas `description`, `notice` ou `body_markdown`. | Divergência estrutural entre JSON e Markdown (o teste ainda precisará ser reformulado para equivalência semântica de `selected_resources`). |
| **C** | Inexistência de autorização granular por recurso | **Achado exclusivo de inspeção estática** (não coberto diretamente pela suíte atual): `Skill` (`src/cockpit/domain/models.py:180-225`) armazena `resources`, `permissions_declared` (`L195`) e `risk_notes` (`L197`), mas o compilador valida apenas `skl.review_state == LifecycleState.APPROVED` (`compiler.py:385`) e `compatible_harnesses` (`L400-413`). | Aprovar uma skill não distingue aprovação do `SKILL.md` de autorização individual de recurso, e `permissions_declared` não constitui permissão humana. |
| **D** | Estimador de orçamento ignora recursos N3 | **Contrato `xfail`** (`test_estimator_counts_resources_when_level_is_n3`, `@pytest.mark.xfail(strict=True, raises=AssertionError)`) + inspeção: `_estimate_skill()` (`src/cockpit/services/compiler.py:1160-1176`) monta o bloco de medição usando apenas `description` e `body_markdown` quando `body_included` é verdadeiro. | Pela leitura do código, `N3` teria a mesma estimativa que `N2`, impedindo controle orçamentário. Nota: `CharDiv4Estimator` (`renderer.py:45`, `ceil(len(text)/4)`) gera estimativa aproximada (`PrecisionType.ESTIMATED`, `models.py:266`), não consumo real medido pelo harness (`Outcome.actual_tokens`, `models.py:286-287`). |
| **E** | Motivo de rebaixamento na Rota de Foco é impreciso | **Contrato `xfail`** (`test_focus_budget_downgrade_does_not_claim_coverage_reason`, `@pytest.mark.xfail(strict=True, raises=AssertionError)`) + inspeção: em `src/cockpit/services/compiler.py:827-839`, grava `ReasonCode.DOWNGRADED_FOR_COVERAGE` mesmo com o texto `"Skill rebaixada para N1 (corpo N2 não enviado) para caber no orçamento."`. Na UI, `frontend/src/utils/labels.ts:25` também traduz `downgraded_for_coverage` como `"Versão resumida para caber no limite"`. | Mistura rebaixamento por orçamento com estratégia da Rota de Cobertura no backend e na interface. **Independente de N3** (pode ser corrigida em entrega própria). |

### Auditoria de `Evidence.content_hash` (constatação confirmada, fora do escopo de N3)
A inspeção direta de `src/cockpit/domain/models.py:118-136` confirma que `Evidence.content_hash` (`L127`), `excerpt_hash` (`L132`) e `previous_content_hash` (`L135`) são declarados como `str | None = None`, sem `@field_validator` de formato `sha256:...`. Esse ponto **não** pertence à governança de `N3` e permanece explicitamente fora do escopo deste ADR, tratado como PR de higiene separado (Seção 10.2).

---

## 2. Contrato dos Níveis (`N1` / `N2` / `N3`)

Consolidando `docs/PRODUCT_SPEC.md`, os três níveis progressivos de uma skill passam a ter o contrato abaixo:

| Nível | Papel | Conteúdo exato entregue (JSON e Markdown) | Garantias e fronteiras |
| :---: | :--- | :--- | :--- |
| **`N1` — Descoberta** | Reconhecimento mínimo com custo mínimo | `id`, `name`, `description`, `included_level = "N1"`, `body_included = false`, `repo_url`, `commit_sha`, `content_hash` e aviso explícito de que o corpo integral `N2` não foi enviado. | **Não pode vazar** `body_markdown` nem `resources` em nenhum formato. Não abre `<untrusted_skill name=...>`. |
| **`N2` — Ativação** | Instrução operacional completa da skill | Tudo de `N1` + `body_markdown` integral (`body_included = true`), delimitado em `<untrusted_skill name="...">...</untrusted_skill>`. | **Não pode incluir** `resources`. Qualquer fechamento `</untrusted_skill>` no corpo é neutralizado de forma case-insensitive. |
| **`N3` — Recursos** | Instrução + anexos específicos autorizados | Tudo de `N2` + **subconjunto selecionado de recursos individuais** (`selected_resources`), na mesma ordem, com caminho relativo e `sha256` individual correspondentes, delimitados como conteúdo não confiável. | **Nunca carrega todos os arquivos por padrão.** Só inclui recursos que sejam simultaneamente: **de origem verificável**, **autorizados**, **íntegros**, **elegíveis pelo contrato de seleção** e **comportados no orçamento**. |

### Regra de seleção de `N3`
- **`N3` não é automaticamente preferível a `N2`.** Um recurso desnecessário consome orçamento útil sem agregar suficiência ao pacote e pode piorar a relação sinal/ruído.
- A unidade de descoberta, autorização, estimativa, seleção e exportação do `N3` é o **recurso individual**, nunca o diretório completo da skill.

---

## 3. Governança dos Recursos (Origem, Autorização, Representação e Seleção)

### 3.1. Separação ortogonal de quatro decisões
O Cockpit distingue quatro decisões independentes:
1. **Declaração da skill (`permissions_declared`, `risk_notes`, `resources`):** informa o que o autor da skill declara precisar e os riscos declarados. É **dado informativo de entrada**, nunca concessão de poder nem definição de raiz confiável.
2. **Autorização humana do recurso:** responde *"o Cockpit tem permissão para considerar este recurso específico neste projeto?"*
3. **Seleção determinística pelo compilador:** responde *"para esta etapa, rota e orçamento, este recurso autorizado deve entrar neste pacote?"*
4. **Exportação efetiva:** responde *"o conteúdo efetivamente aberto e validado em memória entrou de forma equivalente no JSON e no Markdown?"*

**Invariante inviolável:** aprovar uma skill (`Skill.review_state = LifecycleState.APPROVED` ou habilitá-la em `ProjectSkill`) autoriza apenas o uso de `N1`/`N2` da skill; **não autoriza automaticamente nenhum recurso `N3`**.

### 3.2. Autoridade e origem dos recursos *(Decisão fechada: `O1(a)`)*
- **Evidência atual no schema:**
  - `projects` possui `source_root TEXT NULL` (`database/schema.sql:12`).
  - `evidence` possui `source_root TEXT NULL`, `locator` e `commit_sha` (`database/schema.sql:114-116`).
  - `skills` possui `repo_url`, `skill_path`, `commit_sha` e `resources_json` (`database/schema.sql:170, 173-175`), mas **não possui coluna nem vínculo verificável de raiz local no sistema de arquivos**.
- **Lacuna bloqueadora:** afirmar que um caminho relativo está "contido na raiz da skill" é insuficiente se não estiver definido **como o Cockpit determina, registra e preserva a identidade do diretório local correspondente à versão da skill (`authorized_skill_commit_sha` / `observed_skill_commit_sha`)**, e quem tem autoridade para definir essa raiz (nunca a própria skill).

Comparação das alternativas para definir autoridade de origem antes de qualquer implementação:

| Alternativa de origem | Autoridade que define a raiz | Base formal de resolução de `<resource_path>` e relação com `skill_path` | Implicações para skills locais, externas e compartilhadas |
| :--- | :--- | :--- | :--- |
| **O1 — Relativo à raiz do projeto (`projects.source_root`)** | O humano ao configurar `projects.source_root` (`ADR-014`). | Exige definir explicitamente entre: **(a)** relativo à pasta da skill dentro do projeto (`projects.source_root / dirname(skill_path) / <resource_path>`, contido tanto em `dirname(skill_path)` quanto em `projects.source_root`), ou **(b)** diretamente relativo à raiz do projeto (`projects.source_root / <resource_path>`, exigindo vínculo explícito com `skill_path` para evitar colisão entre skills). | Autoridade única por projeto, sem nova coluna de raiz em `skills`. **Limitação:** não atende skills compartilhadas ou instaladas fora do repositório do projeto. |
| **O2 — Diretório local da skill explicitamente registrado pelo humano** | Ação humana explícita no cadastro/vínculo da skill (ex.: `local_skill_root` validado, nunca autodeclarado pela skill). | Relativo ao diretório raiz da skill registrado pelo humano (`<local_skill_root> / <resource_path>`, onde `<local_skill_root>` corresponde a `dirname(skill_path)` no layout local), contido estritamente em `<local_skill_root>` e com precedência explícita frente a `projects.source_root`. | Suporta skills autocontidas e compartilhadas fora do projeto. **Risco:** cria uma segunda raiz além de `projects.source_root`, exigindo regra rígida de precedência e contenção sem ambiguidade. |
| **O3 — Checkout local auditável mapeado a `repo_url` + `commit_sha`** | Registro local de checkout/espelho controlado pelo usuário, conferido contra `repo_url` e `commit_sha`. | Relativo à pasta da skill dentro do checkout verificado (`<checkout_local_verificado> / dirname(skill_path) / <resource_path>`), contido tanto em `dirname(skill_path)` quanto na raiz do checkout. | Forte vínculo criptográfico entre versão declarada (`commit_sha`) e árvore local para skills externas. **Custo:** exige resolução/descoberta offline de checkouts locais sem introduzir dependência de rede durante a compilação. |

**Critério operacional adicional:** a escolha entre O1, O2 e O3 deve ponderar também o **custo operacional** (descoberta offline, manutenção de checkouts locais, portabilidade do projeto e ergonomia de configuração para o usuário), e não apenas a segurança em tese. Uma alternativa segura que torne o N3 impraticável também contraria o propósito do Cockpit.

**Decisão fechada (`O1(a)`):** adotar **O1(a)** (`projects.source_root / dirname(skill_path) / <resource_path>`), mantendo tudo autocontido na pasta da skill dentro do repositório do projeto, sem alterar o schema de raiz em `skills` nesta 1ª entrega. Ignorar na descoberta artefatos não-fonte/cache como `.git`, `__pycache__` e `.pyc`.

**Dependência direta (`2a`):** na 1ª entrega, a persistência opera por **referência local em disco (*fail-closed* se ausente/alterado)** + hash SHA-256, preservando o conteúdo congelado em `packages.snapshot_json` e `packages.markdown_render` (Seção 8.3).

### 3.3. Escopo da autorização (`projeto` vs. `etapa` vs. `harness`)
- **Evidência atual no código:**
  - `ProjectSkill` (`src/cockpit/domain/models.py:228-235`) habilita skills no nível de **`project_id`**.
  - Compatibilidade técnica de harness fica em `Skill.compatible_harnesses` (`models.py:189`, filtrada na compilação em `src/cockpit/services/compiler.py:400-413`).
- **Padrão proposto:**
  - **Autorização humana no escopo do projeto:** uma vez autorizada no projeto e dentro dos critérios de identidade e integridade definidos na Seção 3.5/3.6, a decisão vale para as etapas daquele projeto sem transbordar para outros projetos.
  - **Seleção no escopo da compilação (etapa + rota + `target_harness`):** autorizar um recurso no projeto **não** o coloca automaticamente no pacote.
- **Justificativa:** evita fadiga de cliques entre etapas sucessivas do mesmo projeto (mitigando viés de automação) e preserva isolamento entre projetos.

### 3.4. Identidade humana e limitações atuais
- **Evidência atual no código:** em `src/cockpit/api/app.py:282` a rota de revalidação fixa `actor="human"`, e em `src/cockpit/domain/models.py:167,234` campos de ator (`created_by`, `approved_by`) são strings livres com padrão `"human"`. Não há autenticação, sessão ou identidade criptográfica implementada.
- **Limitação documentada:** no modelo local-first atual (loopback-only `127.0.0.1`), `decided_by` registra apenas um **rótulo declarativo de ator** (padrão `"human"`), **não** uma prova autenticada de identidade multiusuário. Se o Cockpit passar a operar em modo multiusuário, a autoria confiável dependerá de camada própria de autenticação.

### 3.5. Identidade criptográfica, exigência de versão verificável e máquina de estados
Cada registro de autorização vincula-se à proveniência verificável da skill e ao conteúdo exato do recurso no projeto:
- **Regra para identidade de versão (`authorized_skill_commit_sha` / `observed_skill_commit_sha`) ausente ou não verificável:** **não autorizar `N3` sem identidade de versão verificável**. O `content_hash` de um arquivo identifica apenas seus bytes, não substitui a identidade da origem e da versão da skill. Uma skill local sem commit Git verificável **não deve receber identidade de versão inventada** — regra aplicável de forma compatível a qualquer alternativa de origem (`O1`, `O2` ou `O3`). **Implicação explícita (pendente de confirmação na Seção 10.3):** sob esta regra estrita, o nível `N3` fica indisponível para projetos ou skills sem versão Git verificável, salvo se for definida uma identidade alternativa de origem verificável sem inventar commits.
- **Identidade, proveniência e metadados (nomenclatura padronizada):** a autorização guarda `authorized_skill_commit_sha` (proveniência verificável da revisão da skill no momento da aprovação humana), e cada compilação registra `observed_skill_commit_sha` (proveniência verificável observada naquela compilação). `content_hash` (`sha256:<64 hex>`) identifica os bytes exatos do recurso. Permanecem registrados na autorização: `project_id`, `skill_id`, `authorized_skill_commit_sha`, `resource_path` (caminho relativo canônico), `content_hash`, `authorization_state`, `decided_by`, `decided_at` (UTC) e `rationale` (obrigatória ao negar ou revogar, recomendada ao autorizar). Se uma divergência entre `observed_skill_commit_sha` e `authorized_skill_commit_sha` invalida a autorização quando `content_hash` permanece idêntico é governado pela decisão aberta `V1` vs. `V2` (Seção 3.6).

| Estado | Significado | Elegível para seleção N3? | Transições permitidas (ação humana explícita) |
| :--- | :--- | :---: | :--- |
| `not_reviewed` | Recurso descoberto ou referenciado ainda não inspecionado | **Não** | `-> pending`, `-> authorized`, `-> denied` |
| `pending` | Marcado para decisão humana antes do uso | **Não** | `-> authorized`, `-> denied` |
| `authorized` | Humano autorizou explicitamente a inclusão deste conteúdo (`content_hash`) como contexto | **Sim** | `-> revoked` (ou invalidado por divergência de hash) |
| `denied` | Humano decidiu que este recurso não deve ser enviado à IA | **Não** | `-> pending`, `-> authorized` (nova decisão explícita) |
| `revoked` | Autorização anterior foi retirada; deixa de ser elegível imediatamente | **Não** | `-> pending` (nova revisão explícita antes de eventual retorno a `authorized`, preservando o histórico da revogação; **nunca** reativação implícita) |

### 3.6. Invalidação por alteração, movimentação, renomeação ou mudança de commit *(Decisão fechada: `V2`)*
- **Conteúdo alterado (mesmo `resource_path`, novo `content_hash`):** **princípio fechado** — invalida imediatamente a elegibilidade da autorização anterior; o compilador recusa incluir e registra `excluded_integrity_mismatch`, exigindo nova decisão humana.
- **Recurso movido ou renomeado (novo `resource_path`, mesmo `content_hash`):** nasce como `not_reviewed`. A UI pode exibir sugestão informativa (*"mesmo SHA-256 anteriormente autorizado em `<caminho_antigo>`"*), sem promover automaticamente.
- **Decisão fechada (`V2` — Validade por conteúdo com registro de proveniência histórica e observada):** quando `observed_skill_commit_sha != authorized_skill_commit_sha` e `resource_path` + `content_hash` permanecem idênticos, a autorização vigente é preservada sem exigir reaprovação:
  - A autorização original preserva imutavelmente **`authorized_skill_commit_sha`** como proveniência histórica de quando foi aprovada (**nunca** reescrita nem atribuída retroativamente a commits posteriores).
  - Na compilação atual, o pacote/snapshot registra explicitamente **`observed_skill_commit_sha`** (proveniência verificada da execução atual) **junto à referência da autorização anterior reutilizada**, demonstrando de forma auditável que houve reutilização por igualdade de conteúdo.
  - **Risco documentado aceito em `V2`:** uma alteração no `SKILL.md` entre commits pode mudar a interpretação de um recurso cujos bytes permanecem idênticos; a igualdade de hash, isoladamente, não comprova que o contexto interpretativo se manteve. Esse risco fica explicitamente registrado para acompanhamento empírico no Marco 5.

### 3.7. Alternativas consideradas para autorização
| Alternativa | Prós | Contras | Decisão |
| :--- | :--- | :--- | :--- |
| **A1 — Derivar autorização de `permissions_declared`** | Zero atrito inicial | Skill não confiável concederia permissões a si mesma; viola fronteira de segurança. | **Rejeitada** |
| **A2 — Aprovar a skill autoriza todos os recursos** | Fluxo único | Inclui arquivos não inspecionados junto com o `SKILL.md`; impede granularidade. | **Rejeitada** |
| **A3 — Autorização humana individual por recurso vinculada a `resource_path` + `content_hash` com proveniência verificável (`authorized_skill_commit_sha` na autorização e `observed_skill_commit_sha` na compilação)** | Impede auto-permissão, detecta alteração e audita cada decisão, mantendo aberta a política de validade entre commits (`V1` vs. `V2`). | Acrescenta decisão humana por recurso desejado em `N3`. | **Recomendada** |

### 3.8. Representação de dados em 4 camadas e convivência com `Skill.resources` inline *(Decisão fechada: `R2` + `2b` rejeição de inline)*
Para não misturar dados de origem, governança e histórico, o modelo deve distinguir quatro camadas:
1. **Recurso descoberto na origem:** inventário observável da skill no projeto (caminho relativo, tamanho, `content_hash` observado e estado de descoberta).
2. **Autorização humana do recurso:** persistida em tabela dedicada no nível de projeto (ex.: `skill_resource_authorizations`), sem duplicar `skills` ou `project_skills`.
3. **Seleção de recurso em uma compilação (`Decisão fechada: R2`):** adotar **R2 — Decisões de recurso estruturadas nos metadados do candidato da skill e nos artefatos imutáveis `snapshot_json` e `markdown_render`**, evitando recriação/alteração da tabela `package_items` nesta 1ª entrega.
4. **Cópia exata entregue no pacote congelado:** preservada de forma imutável em `packages.snapshot_json` e `packages.markdown_render` (`database/schema.sql:73-74`).

**Convivência com `Skill.resources` / `skills.resources_json` inline (`database/schema.sql:170`, `models.py:187`) — Decisão fechada (`2b`):**
- Entradas inline em `Skill.resources` / `skills.resources_json` são **explicitamente rejeitadas em N3 na 1ª entrega** (nunca recebem autorização automática e não possuem autoridade de caminho em disco verificável sob `O1(a)`).

### 3.9. Contrato de relevância e seleção determinística *(Decisão fechada: `S1` + `B-skip`)*
- **Evidência atual no compilador:** em `src/cockpit/services/compiler.py:587-608`, a única classificação de relevância existente para skills verifica se `stage.scope` intersecta `skill.tags` (`tier = 1` se houver interseção; `tier = 3` caso contrário), ordenando candidatos por `(tier, verification_rank, tokens_full, entity_id)`. **Não existe sinal de relevância por recurso individual.**
- **Princípio inegociável:** não utilizar LLM, embeddings ou busca vetorial para selecionar recursos. Se ainda não houver sinal automático confiável por recurso, **não simular um algoritmo de relevância**: assumir explicitamente seleção humana assistida na etapa.

**Contrato mínimo proposto (separação explícita entre relevância, prioridade, custo e desempate):**
1. **Elegibilidade prévia:** somente recursos em estado `authorized`, com identidade de versão verificável e integridade validada na compilação atual, pertencentes a uma skill já selecionada ao menos em `N2`.
2. **Separação estrita dos quatro papéis na seleção (sem substituir relevância por menor custo):**
   - **Relevância:** indicada explicitamente pelo humano na etapa (ou por sinal determinístico aprovado);
   - **Prioridade:** ordenação explícita definida pelo humano (ou regra de prioridade aprovada) entre os recursos marcados como relevantes para a etapa — o compilador **não** deve transformar menor custo em maior prioridade;
   - **Custo:** estimativa aproximada (`estimated_resource_tokens`) usada exclusivamente para verificar se o próximo recurso priorizado cabe no saldo restante de orçamento;
   - **Desempate:** critério determinístico aplicado **somente quando relevância e prioridade explícitas forem iguais** (`estimated_resource_tokens` crescente, seguido de `resource_path` lexicográfico).
3. **Decisão fechada para a 1ª entrega N3 (`S1` + `B-skip`):**
   - **S1 — Seleção humana assistida com prioridade explícita na etapa:** o humano marca quais recursos autorizados entram na etapa e define sua prioridade relativa; o compilador aplica orçamento, desempate e rastreabilidade sem simular relevância automática inexistente.
   - **B-skip — Comportamento de fila quando o próximo recurso prioritário não cabe no saldo:** excluir o item excedente com `excluded_budget` (e aviso explícito de que um recurso mais prioritário não coube) e continuar avaliando os itens seguintes na ordem de prioridade humana para maximizar o aproveitamento do `budget_limit`.
4. **Explicabilidade obrigatória:** todo recurso elegível registra qual sinal/prioridade motivou sua inclusão (`resource_included`) ou qual regra motivou sua exclusão (`excluded_not_authorized`, `excluded_low_relevance`, `excluded_budget`, `excluded_integrity_mismatch`, `excluded_secret_suspected`).

---

## 4. Recursos Obrigatórios *(Escopo Futuro — Excluído da 1ª Entrega N3)*

> **Escopo explícito:** conforme decidido na Seção 10.2, **recursos obrigatórios NÃO fazem parte da primeira entrega do `N3`**. A primeira entrega implementará exclusivamente recursos `N3` opcionais. O contrato abaixo documenta apenas a fronteira futura condicional, caso essa necessidade seja aprovada após a validação empírica no Marco 5.

- **Regra anti-bloqueio arbitrário:** uma skill **nunca** poderá declarar unilateralmente um de seus próprios recursos como obrigatório para bloquear compilação ou pressionar aprovação humana.
- **Fonte legítima futura (segunda fatia condicional):** apenas uma decisão humana explícita vinculada ao projeto/etapa poderá marcar um recurso específico como obrigatório, sujeita então a `BlockingCode` explícito se estiver sem autorização, com falha de integridade/segredo ou acima de `budget_limit`.

---

## 5. Orçamento e Estimativa de Recursos N3

### 5.1. Comportamento atual observado por inspeção (`src/cockpit/services/compiler.py`)
1. **`fixed_tokens`** (`compiler.py:484`, `_estimate_fixed_header` em `L1120-1143`): mede `render_package_markdown(empty_snapshot)` somado à string fixa `section_headers` (`L1135-1142`), que pré-reserva todos os 5 cabeçalhos de seção possíveis e o aviso de `<untrusted_skill>`.
2. **`required_tokens`** (`L488-535`): soma `_estimate_context_item` e `_estimate_decision` dos itens e decisões obrigatórios.
3. **`available_tokens`** (`L537-542`): `budget_limit - fixed_tokens - required_tokens`; entregue a `_select_optional_entries()` (`L612-616`).
4. **`estimated_tokens`** (`L684-686`): contado após a renderização diretamente sobre `markdown_render` (`self.estimator.count(markdown_render)`). Como `render_package_markdown()` omite seções vazias (`renderer.py:259-320`), `fixed_tokens + required_tokens` inclui uma margem estrutural acima de `estimated_tokens` quando há seções vazias, e `L697-701` aplica a conferência dura final (`estimated_total > budget_limit`).

### 5.2. Estimativa seletiva de recursos N3 vs. consumo real
- **Distinção obrigatória:** `CharDiv4Estimator` (`renderer.py:45`) calcula `max(1, math.ceil(len(text) / 4))`. Portanto, `estimated_tokens` (`PrecisionType.ESTIMATED`, `models.py:266`) é uma **estimativa local aproximada para controle de orçamento**, e **nunca** consumo real medido por um harness (`Outcome.actual_tokens`, `models.py:286-287`).
- **Regra para corrigir a Pendência D:** antes de habilitar `N3`, o estimador deve usar uma função compartilhada de formatação de bloco de recurso que:
  1. Meça **exclusivamente os recursos efetivamente selecionados** (`selected_resources`), nunca todos os arquivos declarados na skill;
  2. Meça o **formato exato exportado** em Markdown (cabeçalhos, `path`, `sha256`, delimitadores `<untrusted_skill_resource ...>...</untrusted_skill_resource>` e conteúdo já neutralizado);
  3. Mantenha a trava dura pós-renderização (`compiler.py:697-701`) garantindo `estimated_tokens <= budget_limit` sempre que `can_approve == True`.

### 5.3. Reserva estrutural de cabeçalhos (`B_fixed`) — faseamento encaminhado
- Na **primeira entrega N3**, corrigir o cálculo por recurso selecionado mantendo o modelo atual de `B_fixed` (estendendo apenas se necessário para o cabeçalho de subseção de recursos quando houver N3), evitando regressões acopladas a valores exatos em testes existentes.
- A migração de `B_fixed` para reserva estrutural dinâmica sob demanda fica **adiada para PR dedicado posterior**.

---

## 6. Renderização e Coerência JSON vs. Markdown

Para corrigir a Pendência B quando o `N3` for implementado:

1. **Fonte única de verdade (`selected_resources`):** `format_skill_payload()` (`src/cockpit/export/renderer.py:48-66`) e `build_canonical_snapshot()` (`L69-199`) devem receber e serializar apenas `selected_resources` efetivamente autorizados e selecionados na compilação, preservando retrocompatibilidade para chamadas legadas `N1`/`N2`.
2. **Equivalência semântica obrigatória JSON == Markdown:** o snapshot JSON e o artefato Markdown renderizado por `render_package_markdown()` (`L302-320`) devem entregar **exatamente os mesmos recursos selecionados, na mesma ordem, com caminhos relativos e hashes SHA-256 correspondentes**.
3. **Formato em Markdown e neutralização:** para cada recurso selecionado, renderizar bloco explícito:
   ```markdown
   <untrusted_skill_resource skill="nome-da-skill" path="references/checklist.md" sha256="sha256:...">
   ...conteúdo neutralizado...
   </untrusted_skill_resource>
   ```
   aplicando neutralização case-insensitive de fechamentos tanto para `</untrusted_skill>` quanto para `</untrusted_skill_resource>` (em linha com o padrão tratado na branch de higiene do PR #17 em `renderer.py:317`).
4. **Integridade canônica e retrocompatibilidade:** `_hash_snapshot_core()` (`renderer.py:202-212`) passa a cobrir deterministicamente `selected_resources`, preservando a verificação de snapshots históricos (`0.1.0` a `0.4.0`) em `verify_snapshot_integrity()` (`renderer.py:221-237`).

---

## 7. Explicabilidade e Bloqueio de Override no Backend

### 7.1. Taxonomia de `ReasonCode`
| Categoria | Situação | `ReasonCode` | Escopo |
| :--- | :--- | :--- | :--- |
| **Rebaixamento (orçamento)** | Skill reduzida `N2 -> N1` por falta de orçamento | `downgraded_budget` *(proposto)* | Corrige **Pendência E** em `compiler.py:832` e separa rótulos em `labels.ts:25` (independente de N3). |
| **Rebaixamento (estratégia)** | Skill reduzida `N2 -> N1` pela Rota de Cobertura | `downgraded_for_coverage` *(existente)* | Restrito às linhas de cobertura (`compiler.py:907,970`). |
| **Inclusão (recurso N3)** | Recurso autorizado e selecionado | `resource_included` *(proposto)* | Registra o sinal explícito de seleção e custo estimado. |
| **Exclusão (autorização)** | Recurso sem autorização válida (`not_reviewed`/`pending`/`denied`/`revoked`) | `excluded_not_authorized` *(proposto)* | **Proibido override manual.** |
| **Exclusão (integridade)** | Hash divergente, arquivo inacessível ou falha de validação do handle/reparse | `excluded_integrity_mismatch` *(proposto)* | **Proibido override manual.** |
| **Exclusão (segurança heurística)** | Possível segredo detectado por `detect_secrets()` em recurso autorizado | `excluded_secret_suspected` *(proposto)* | **Proibido override manual.** Distingue suspeita de segredo (sujeita a falso positivo) de alteração de integridade. |
| **Exclusão (relevância / orçamento)** | Recurso autorizado fora do sinal da etapa ou além do saldo | `excluded_low_relevance` / `excluded_budget` *(existentes)* | Mantém transparência do motivo real. |

### 7.2. Fronteira obrigatória contra bypass por override humano
- **Regra de backend:** em `src/cockpit/services/compiler.py:789-805`, o compilador **DEVE recusar qualquer `SelectionDecision.INCLUDED` via override humano** quando a causa for ausência de autorização válida (`excluded_not_authorized`), divergência de integridade/handle (`excluded_integrity_mismatch`), suspeita de segredo (`excluded_secret_suspected`) ou skill não aprovada/incompatível.
- **Papel da interface:** ocultar ou desabilitar botões em `frontend/src/components/DecisionRoomView.tsx:240` é apenas ergonomia visual — **não substitui** a trava no compilador/backend.

---

## 8. Segurança dos Recursos N3 (Leitura Segura, Limites e Fronteiras Reais)

> **Escopo documental:** os requisitos abaixo definem **exigências arquiteturais de projeto**, e não evidência de uma implementação segura já existente no repositório atual.

### 8.1. Propriedade verificável de abertura, TOCTOU e particularidades de plataforma
Verificar `is_symlink()` e `stat()` sobre o caminho antes da abertura **não garante**, isoladamente, que o arquivo aberto seja o mesmo que foi verificado entre operações no sistema de arquivos. Além disso, primitivas como `O_NOFOLLOW`, `fstat` e resolução de caminho não produzem automaticamente uma garantia uniforme entre POSIX e Windows (especialmente diante de *junctions*, *mount points* e outros *reparse points* no Windows).

Por isso, este ADR exige explicitamente a seguinte **propriedade verificável** em vez de prometer garantia genérica abstrata:
> **O conteúdo exportado deve ser exatamente o conteúdo lido do objeto de arquivo cuja identidade e localização foram validadas contra a autoridade de origem, sem reabrir o caminho entre validação e exportação.**

**Requisitos obrigatórios para cada plataforma suportada (POSIX e Windows):**
1. **Demonstração explícita por plataforma e critério verificável:** antes de habilitar recursos locais em uma plataforma, a implementação deve especificar e testar como satisfaz essa propriedade no respectivo sistema operacional (incluindo tratamento concreto de *symlinks*, *junctions*, *mount points* e `FILE_ATTRIBUTE_REPARSE_POINT` no Windows). **Não basta testar apenas a rejeição de caminhos conhecidos de symlink/reparse point: a suíte de cada plataforma precisa demonstrar que o conteúdo exportado veio do mesmo objeto de arquivo efetivamente validado e aberto, sem reabrir o caminho entre validação e exportação.** Se a plataforma ou o mecanismo não conseguir comprovar essa propriedade de forma verificável, deve falhar de modo fechado (*fail-closed*) e recusar a inclusão em `N3`.
2. **Pré-validação sintática e de segmentos:** rejeitar caminho absoluto, `..`, letra de unidade/UNC, caractere NUL e qualquer segmento intermediário identificado como link/reparse point.
3. **Validação no objeto efetivamente aberto + leitura limitada:** validar arquivo regular e contenção sobre o descritor/handle já aberto e ler no máximo `MAX_RESOURCE_BYTES + 1` bytes **diretamente do mesmo handle/stream aberto** (sem depender apenas de `stat` prévio e sem reabrir o caminho para leitura).
4. **Uso único do buffer validado em memória (`raw_bytes`):** decodificar estritamente em UTF-8 (rejeitar binário), conferir SHA-256 sobre `raw_bytes`, executar `detect_secrets()`, formatar com escape case-insensitive e reutilizar **exatamente essa string em memória** na estimativa de tokens, no snapshot JSON e no Markdown final.

*(Permanece documentada a limitação conhecida de que o sistema de arquivos local e o `COMMIT` posterior no SQLite não formam transação atômica única no SO.)*

### 8.2. Comportamento diante de segredo detectado e limites reais de segurança
O ADR não trata mecanismos técnicos como garantias absolutas e define explicitamente a ação operacional quando `detect_secrets()` sinaliza conteúdo suspeito:
- **Política operacional diante de segredo detectado em recurso N3 (na 1ª entrega opcional):**
  1. Se `detect_secrets()` (`src/cockpit/domain/security.py:44-60`) identificar padrão suspeito no recurso autorizado durante a pré-validação em memória, **excluir somente aquele recurso** com `excluded_secret_suspected` e justificativa explícita indicando regra/campo sem vazar o conteúdo secreto (preservando a distinção frente a erro de integridade e reconhecendo que o scanner heurístico pode gerar falsos positivos);
  2. **Proibido override manual** no backend/compilador para incluir recurso sinalizado por detecção de segredo;
  3. **Remoção antes de estimativa e renderização:** o recurso excluído deve ser descartado de `selected_resources` **antes** da estimativa final de tokens, da montagem do snapshot JSON e da renderização em Markdown — nunca apenas sinalizado na UI;
  4. A varredura do Markdown final (`compiler.py:689-695`) continua gerando `BlockingCode.SECRET_DETECTED` no pacote inteiro caso algum padrão apareça no artefato composto. Política mais restritiva que bloqueie a compilação inteira já na detecção em recurso isolado pode ser definida separadamente se houver necessidade.
- **Separação entre integridade, detecção heurística e confiança:**
  - **Integridade (`sha256`):** comprova correspondência byte a byte com uma versão específica revisada; **não** comprova confiança, segurança ou intenção benigna.
  - **Detecção heurística (`detect_secrets`):** usa expressões regulares (`_SECRET_PATTERNS`) em três momentos (pré-autorização, validação do buffer lido e varredura do Markdown final). Reduz risco de vazamento acidental, mas é **heurística sujeita a falsos negativos** e não garante detecção exaustiva.
  - **Delimitadores (`<untrusted_skill>` e `<untrusted_skill_resource>`):** demarcam proveniência externa com neutralização de tags de fechamento, mas **não impedem por si sós** *prompt injection* no modelo consumidor.
  - **Proibição de execução:** autorizar ou exportar um recurso entrega apenas texto estático; o Cockpit **nunca** executa scripts contidos em skills.

### 8.3. Persistência de recursos, limites numéricos e auditabilidade histórica
- **Snapshots congelados preservados:** pacotes aprovados já gravam `snapshot_json` e `markdown_render` imutáveis em `packages` (`database/schema.sql:73-74`), mantendo auditoria histórica independente da permanência do arquivo no disco.
- **Estratégia fechada para novas compilações (`2a`):** leitura única da raiz verificada em disco (`O1(a)`), com comportamento *fail-closed* (`excluded_integrity_mismatch`) se o arquivo sumir ou divergir do `content_hash` autorizado.
- **Limites numéricos fechados (`2c`, baseados em inventário real de skills):**
  - `MAX_RESOURCE_BYTES = 65536` (64 KB por arquivo — comporta com margem o maior recurso real medido de `55.301` bytes e barra dumps acidentais);
  - `MAX_SELECTED_RESOURCES_PER_SKILL = 5` (cobre integralmente skills modulares de 1 a 4 recursos e contém skills extensas como `frontend-slides`);
  - Descoberta ignora diretórios e artefatos não-fonte/cache como `.git`, `__pycache__` e `.pyc`.

---

## 9. Validação Técnica e Alinhamento ao Protocolo Aprovado do Marco 5

### 9.1. Critérios de aceitação técnica (pré-habilitação do N3)
1. **Pendência E (entrega independente de N3):** novo `ReasonCode.DOWNGRADED_BUDGET`, atualização do compilador/consumidores/rótulos em `labels.ts`, testes RED -> GREEN e remoção do marcador `xfail` correspondente quando integrada à baseline de contrato.
2. **Contratos D e B reformulados (removendo `xfail` apenas após implementar N3):**
   - Teste D valida estimativa aproximada apenas dos `selected_resources` no formato exatamente exportado, distinguindo explicitamente `estimated_tokens` de consumo real do harness.
   - Teste B valida **equivalência semântica** entre snapshot JSON e Markdown: mesmos recursos selecionados, mesma ordem, caminhos relativos e hashes correspondentes.
3. **Contrato de governança e segurança:** testes positivos e negativos cobrindo `revoked -> pending -> authorized`, invalidação por alteração de 1 byte, bloqueio de override manual no backend para `excluded_not_authorized`, `excluded_integrity_mismatch` e `excluded_secret_suspected`, remoção pré-estimativa/pré-renderização diante de segredo suspeito, leitura limitada por handle aberto, *reparse points*/symlinks e neutralização case-insensitive de `</untrusted_skill_resource>`, além de **demonstração verificável por plataforma (POSIX e Windows) de que o conteúdo exportado veio exatamente do mesmo objeto de arquivo validado e aberto (não bastando testar somente rejeição de caminhos conhecidos)**.

### 9.2. Avaliação experimental de valor compatível com o Marco 5
Qualquer avaliação empírica do benefício do `N3` **subordina-se integralmente** à proposta congelada em `docs/PROPOSTA_MARCO_5.md` (Seção 3.2) e ao protocolo refinado aprovado para o Marco 5 — **sem alterar seus limiares congelados e sem criar amostra oficial paralela sem aprovação humana específica**:
- **Separação de hipóteses:** distinguir **H1** (redução de incerteza sobre o contexto) de **H2** (benefício mensurável no resultado do trabalho).
- **Métricas objetivas, invariantes e expansão pré-registrada:** registrar `prepared_context_invariants`, `accessed_context_invariants`, `actual_tokens` (telemetria real verificável do harness, nunca `estimated_tokens`), `task_succeeded`, `rework_rounds` e `time_to_success_seconds`, respeitando a regra pré-registrada de expansão de **6 para 12 tarefas** caso o resultado inicial seja inconclusivo. **Permanece explícito que a definição formal da unidade de contagem e do pareamento experimental continua pendente de resolução no protocolo do Marco 5**, remetendo à definição congelada em `docs/PROPOSTA_MARCO_5.md` sem pressupor nova interpretação neste ADR.
- **Camada observacional de Failure Avoidance:** registrar `critical_failure_occurred` e indicadores de violações de forma estritamente observacional, classificando `critical_failure_occurred` **exclusivamente contra invariantes críticos definidos antes de cada execução** (sem alterar os critérios congelados de ganho real, falha honesta ou inconclusivo do Marco 5).
- **Métricas subjetivas como exploratórias:** `pre_run_uncertainty` e `exclusion_comprehension` permanecem estritamente exploratórias.
- **Decisão de adoção do N3 (distinta dos critérios do Marco 5):** economia isolada de tokens não comprova benefício; manter o `N3` como recomendação padrão é uma decisão de adoção da funcionalidade condicionada a melhora líquida sem regressão em sucesso e retrabalho — **sem substituir nem acrescentar novo critério de sucesso congelado ao Marco 5**.

---

## 10. Separação de Decisões, Escopo Fora e Bloqueadores Pendentes

### 10.1. Consequências e limites fora de escopo
- **Custos aceitos:** maior atrito de aprovação individual para recursos N3 (em linha com a `ADR-014`), necessidade futura de Migration `009` e incremento de `COMPILER_VERSION` (`0.4.0` -> `0.5.0`) preservando leitura de snapshots históricos em `renderer.py:221-237`.
- **Fora de escopo:** seleção automática por LLM, embeddings ou busca vetorial; execução de scripts; carregamento em massa automático de pastas de skill; qualquer alteração de código, schema, PR #17 ou banco antes da aprovação formal deste ADR.

### 10.2. Matriz de separação (Princípios vs. Faseamento vs. Bloqueadores)

| Tema | Classificação | Posição registrada |
| :--- | :--- | :--- |
| Separação entre declaração, autorização, seleção e exportação | **Princípio fechado** | Mantido como invariante central. |
| Aprovar skill (`N1`/`N2`) não autoriza recursos `N3` | **Princípio fechado** | Mantido. |
| Exigência de proveniência verificável (`authorized_skill_commit_sha` na autorização e `observed_skill_commit_sha` na compilação, sem inventar versão) e invalidação por alteração de `content_hash` | **Princípio fechado** | A proveniência verificável é obrigatória para N3 e `content_hash` identifica os bytes do recurso; **essa exigência de proveniência não pré-determina `V1`**. Alteração de `content_hash` invalida imediatamente e `revoked -> pending` exige nova revisão. |
| Bloqueio de override humano no compilador/backend para estados não autorizados, integridade inválida ou segredo suspeito | **Princípio fechado** | Mantido como trava de backend para `excluded_not_authorized`, `excluded_integrity_mismatch` e `excluded_secret_suspected` (com remoção pré-renderização/estimativa; UI é secundária). |
| Propriedade verificável de abertura por plataforma e separação entre integridade, heurística de segredos e confiança | **Princípio fechado** | Fail-closed se a plataforma não comprovar a propriedade; sem falsas garantias absolutas. |
| Pendência E (`ReasonCode.DOWNGRADED_BUDGET` + rótulos UI) | **Entrega independente** | Pode avançar sem esperar N3 nem migration. |
| Recursos obrigatórios em skills | **Faseamento encaminhado** | **Excluído da 1ª entrega N3** (segunda fatia condicional). |
| Reserva estrutural dinâmica de orçamento (`B_fixed`) | **Faseamento encaminhado** | Adiada para PR dedicado após N3 opcional. |
| Validação de formato em `Evidence.content_hash` | **Faseamento encaminhado** | PR de higiene separado, fora do ADR-018. |
| Autoridade e origem dos recursos (`O1` vs. `O2` vs. `O3`) | **Decisão fechada (`O1(a)`)** | `projects.source_root / dirname(skill_path) / <resource_path>`, autocontido na pasta da skill no projeto; ignora `.git`, `__pycache__`, `.pyc`. |
| Persistência (`disco` vs. `SQLite`), `Skill.resources` inline e limites numéricos | **Decisão fechada (`2a` disco, `2b` rejeitar inline, `2c` limites)** | Referência local em disco (*fail-closed*), inline rejeitado em N3 na 1ª entrega, `MAX_RESOURCE_BYTES = 65536` e `MAX_SELECTED_RESOURCES_PER_SKILL = 5` (derivados de inventário real). |
| Representação de seleção/autorizações no banco (`R1` vs. `R2`) | **Decisão fechada (`R2`)** | `selected_resources` estruturados no candidato da skill e em `snapshot_json`/`markdown_render` (sem recriar `package_items` agora); tabela dedicada para autorizações humanas no projeto. |
| Contrato inicial de relevância, prioridade e fila (`S1` vs. `S2`, `B-strict` vs. `B-skip`) | **Decisão fechada (`S1` + `B-skip`)** | Seleção humana assistida com prioridade explícita (`S1`) e `B-skip` (excluir excedente com `excluded_budget` + aviso e tentar o próximo item). |
| Versão verificável (`5a`) e validade entre commits (`V1` vs. `V2`) | **Decisão fechada (`5a` fail-closed + `V2`)** | Exigir versão Git verificável (`5a`); `V2` preserva validade com mesmo `resource_path` e `content_hash`, registrando `authorized_skill_commit_sha` e `observed_skill_commit_sha` (risco de mudança no `SKILL.md` documentado na Seção 3.6). |

### 10.3. Resumo das decisões fechadas para a 1ª entrega N3 *(aprovadas em 14/12/2026)*
**Justificativa da substituição de `V1`/`R1`/`B-strict` por `V2`/`R2`/`B-skip`:** priorizar baixo atrito operacional e economia de tokens na 1ª entrega enxuta — evitando reaprovar arquivos estáticos a cada ajuste de texto (`V2`), evitando recriar a tabela `package_items` antes de validar o fluxo (`R2`) e aproveitando melhor o `budget_limit` ao pular itens excedentes em vez de travar a fila (`B-skip`).
1. **Autoridade de origem:** **`O1(a)`** (`projects.source_root / dirname(skill_path) / <resource_path>`).
2. **Persistência, inline e limites (`2a`/`2b`/`2c`):** referência local em disco (*fail-closed*), rejeição explícita de `Skill.resources` inline em N3, **`MAX_RESOURCE_BYTES = 65536`** e **`MAX_SELECTED_RESOURCES_PER_SKILL = 5`**, ignorando `.git`, `__pycache__` e `.pyc`.
3. **Representação no pacote:** **`R2`** (`selected_resources` no candidato da skill e em `snapshot_json`/`markdown_render`, mantendo `package_items` sem recriação nesta entrega).
4. **Seleção e orçamento:** **`S1`** (prioridade humana explícita) + **`B-skip`** (pular item excedente com `excluded_budget` e continuar a fila).
5. **Versão verificável e validade entre commits:** **`5a`** (*fail-closed* sem versão Git verificável) + **`V2`** (validade por `resource_path` + `content_hash`, registrando `authorized_skill_commit_sha` e `observed_skill_commit_sha`, com risco do `SKILL.md` documentado).
