# Pesquisa — Otimização de Contexto e Destilação (Pós-H1)

> **Status:** Documento estritamente não normativo (pesquisa, hipóteses candidatas e direcionamento futuro). Nenhuma implementação, migração de banco de dados ou alteração de contrato está autorizada por este documento antes da conclusão do Experimento A/B da **H1** e de aprovação humana explícita.

---

## 1. Decisão Consolidada e Pré-Condição

Este registro preserva a avaliação técnica sobre Token Merging, Vocabulary Pruning, compressão latente, destilação determinística e otimização de contexto para agentes, vinculada às futuras **Etapas 6.5 e 6.6** descritas no [ROADMAP](../ROADMAP.md).

- **Escopo atual:** fonte exclusiva de hipóteses para investigação após a **H1**.
- **Pré-condição obrigatória:** conclusão da consolidação da **H0**, validação de compatibilidade com Python 3.13, demonstração vertical e análise dos resultados reais do **Experimento A/B da H1**.
- **Reserva da `ADR-021`:** a `ADR-021` permanece reservada à **Inteligência de Realização**.

---

## 2. Hipóteses Candidatas para Avaliação Pós-H1 (Não Aprovadas para Implementação)

Cada hipótese deverá ser avaliada isoladamente, apenas se houver gargalo efetivamente observado no Experimento A/B da H1:

1. **Deduplicação exata:** identificação de conteúdos idênticos por SHA-256, preservando integralmente a proveniência, os identificadores e os registros originais.
2. **Contexto estrutural:** investigação de AST Python e Progressive Disclosure, respeitando o contrato arquitetural já existente (`test_progressive_disclosure_contract.py`).
3. **Redução de redundância operacional:** investigação da seleção de stack traces, logs e schemas de ferramentas conforme as necessidades e permissões de cada missão.
4. **Estabilidade de prefixo:** investigação de estratégias para preservar Prompt Caching, considerando dados reais de `cache_read`, `cache_write` e `input_uncached`.

---

## 3. Propostas Definitivamente Descartadas

Fica vedada a reintrodução das propostas abaixo sem uma nova avaliação técnica independente:

- Fusão de conhecimentos por Jaccard ou similaridade lexical (risco de perda de precisão semântica).
- Remoção de stopwords, especialmente negações (risco de inversão de restrições e decisões).
- Fusão automática de registros por mesmo arquivo ou tipo (destrói rastreabilidade e temporalidade).
- Scanner baseado em expressões regulares para extração estrutural de TypeScript/TSX (frágil perante sintaxe real).
- Truncamento arbitrário de pacotes por limite de bytes (quebra invariantes de completude e contratos de `mandatory`).
- Migração SQLite `user_version = 22` e router FastAPI `/observability` apresentados na proposta externa descartada.
- Benchmark offline apresentado como evidência de economia real de tokens.
- Extrapolação de resultados de compressão de tokens visuais, embeddings ou pesos de modelos para o contexto textual de agentes externos.

---

## 4. Pré-Requisitos de Telemetria Real e Critérios para Experimentos Futuros

Qualquer experimento de otimização pós-H1 deverá:

- Preservar decisões, negações, conflitos, temporalidade e proveniência.
- Respeitar contratos, ADRs, permissões e políticas existentes.
- Ser determinístico quando essa propriedade for exigida pela arquitetura.
- Medir **tokens reais** reportados pelo provedor (`actual_tokens`), diferenciando `input_uncached`, `cache_read`, `cache_write` e tokens de saída sempre que disponíveis.
- Avaliar custo financeiro, latência, taxa de sucesso das tarefas (`task_succeeded`) e rodadas de retrabalho (`rework_rounds`).
- Comparar baseline e variante experimental sob condições controladas, demonstrando que a redução de contexto não prejudicou qualidade nem segurança.
- **Regra de evidência:** redução de bytes, isoladamente, não comprova economia real de tokens nem melhoria operacional.

---

## 5. Direcionamento de Evals para a Futura ADR-021 (Não Implementado)

> **Aviso de escopo:** esta seção registra apenas o direcionamento arquitetural para discussão e formalização na futura **ADR-021**. Nenhuma infraestrutura de Evals está implementada ou autorizada nesta fase.

### Três avaliadores ortogonais

1. **Motor determinístico** (testes, linters, hashes, contratos de escopo e governança).
2. **Avaliador semântico somente-leitura** (análise consultiva de qualidade sem poder de decisão).
3. **Avaliação humana** (decisão soberana sobre exceções, aceitação e promoção de conhecimento).

### Separação rigorosa entre qualidade e governança

- A avaliação de **qualidade** e a conformidade de **governança** são eixos independentes.
- Uma avaliação positiva de qualidade **nunca** anula uma violação de governança, **nunca** concede `ALLOW` e **nunca** substitui `DENY`, `VERIFY` ou `ESCALATE`.
- Um avaliador não aprova a própria execução.

### Aprendizado e epistemologia

- Utilizar `human_correction_diff` como fonte de aprendizado controlado.
- Exigir aprovação humana explícita para promover qualquer aprendizado a conhecimento institucional.
- Uma `hypothesis` nunca se autopromove a `verified_fact`.
- Preservar estritamente `Verified Outcome ≠ Agent Claim`.

### Segurança do avaliador semântico

- Aplicar obrigatoriamente `EgressPolicy` antes de qualquer envio externo.
- Aplicar `redact_secrets` ao pacote enviado ao avaliador.
- Não conceder acesso de escrita nem autoridade de governança ao avaliador semântico.

---

## 6. Critério Arquitetural Local-First

Critérios de evolução preservados para o Context Cockpit:

- **Monólito modular** como estrutura inicial.
- **Ports & Adapters** apenas quando houver necessidade concreta de desacoplamento (evitar abstração especulativa antes do segundo adaptador real ou de uma fronteira de isolamento que a justifique).
- **Arquitetura model-agnostic** com provedores e modelos intercambiáveis, sem transferência de autoridade para agentes ou modelos.
- **Observabilidade e auditoria** como capacidades estruturais.
- **Persistência local-first** em SQLite.
- **Evitar nesta etapa:** microsserviços, Kubernetes, event sourcing completo, banco vetorial obrigatório e complexidade arquitetural sem problema concreto que a justifique.

---

## 7. Auditoria de Estabilidade de Prefixo (`renderer.py`) e Referências Científicas Pós-H1 / ADR-021

### Comportamento verificado em `src/cockpit/export/renderer.py`

- `render_package_markdown` **não** inclui `timestamp`, `created_at`, `uuid` ou `package_id` antes das seções estáticas.
- O cabeçalho contém `estimated_tokens` e `content_hash` do snapshot, permanecendo determinístico para o mesmo snapshot congelado; a reavaliação de separação entre pacotes distintos fica condicionada ao pós-H1, caso os dados experimentais da H1 evidenciem gargalo de *prompt caching*.

### Referências científicas verificadas para avaliação Pós-H1 e `ADR-021`

- `arXiv:2601.06007` — economia de `41%–80%` em custo de entrada e redução de `13%–31%` em TTFT via estabilidade de prefixo em agentes.
- `arXiv:2607.15516` — *CAPC* (estratégias de *prompt caching* cientes de custo e prefixo).
- Workshop NeurIPS — *Prefix Stability for Prompt Caching in LLM Agents*.
- `arXiv:2604.11839` — governança de escopo mínimo de capacidades (como proposta determinística, nunca auto-aprovação).
- `arXiv:2604.23049` e `arXiv:2608.23642` — HITL desacoplado e autonomia por exceção para prevenir fadiga/atrofia de supervisão humana.
- `arXiv:2612.34382` e `arXiv:2604.16790` — calibração e mitigação de viés em *LLM-as-a-Judge* para a futura `ADR-021` (4 saídas explícitas `PASS | WARN | FAIL | ABSTAIN`, sempre subordinado à régua determinística).
- `arXiv:2612.06948` — *SoK* de benchmarking de segurança para agentes autônomos.
