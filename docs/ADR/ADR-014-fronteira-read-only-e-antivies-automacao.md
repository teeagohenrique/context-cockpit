# ADR-014: Fronteira Read-Only do Project Intelligence e Mitigação de Viés de Automação

- **Status:** Proposto *(aguardando leitura e aprovação humana antes do Passo 5 / Marco 4A)*
- **Data:** 12 de dezembro de 2026
- **Decisores:** Copiloto (autor do projeto) + Engenharia
- **Princípios relacionados:** Princípio 3 (*O humano decide; o software explica*), Princípio 7 (*Origem rastreável*), Princípio 16 (*Segurança antes de conveniência*), `ADR-003`, `ADR-010`, `ADR-012`
- **Revisão explícita de fronteira:** atualiza a interpretação da Seção 3.2 de `docs/PRODUCT_SPEC.md` (*"não é um scanner completo de arquitetura de código"*), delimitando exatamente o escopo permitido.

---

## 1. Contexto

O Marco 3 demonstrou duas realidades complementares:
1. **Lacuna de evidências (`0%`):** sem descoberta determinística local, o desenvolvedor não cadastra evidências e hashes manualmente para cada item/decisão.
2. **Risco de viés de automação:** em 11 pacotes aprovados houve `0` overrides humanos, mesmo quando `6/10` tarefas continham skills desnecessárias. Quando o Bootstrap passar a sugerir dezenas de candidatos de fatos e evidências, qualquer atalho de aprovação em massa transformaria a governança humana em mera formalidade.

---

## 2. Decisão

### 2.1. Fronteira Estritamente Read-Only (Sem Reinventar Analisadores Especializados)
O módulo `src/cockpit/ingestion/` (Project Intelligence / Bootstrap Determinístico):
- **DEVE** operar estritamente em modo **somente leitura** sobre diretórios explicitamente autorizados pelo usuário.
- **NÃO DEVE** executar código do projeto alvo, instalar dependências, invocar subcomandos silenciosamente ou modificar arquivos do repositório analisado.
- **NÃO DEVE** competir com analisadores estáticos especializados (SonarQube, Semgrep, CodeQL, Ruff, ESLint, Trivy, OpenSSF Scorecard). Seu papel é ler manifestos declarativos (primeira fatia: `pyproject.toml` e `package.json`) e, em fases futuras, consumir relatórios padronizados já produzidos localmente (ex.: SARIF, `coverage.xml`, `lcov.info`).
- **DEVE** passar todo candidato sugerido pelo filtro preventivo `detect_secrets` antes de qualquer persistência.
- **Limites rígidos de sistema de arquivos:**
  - Armazenar a **pasta raiz autorizada** do projeto e registrar os `locator`s de evidência como **caminhos relativos** a essa raiz (evitando dependência do diretório de trabalho `cwd` do servidor em verificações futuras).
  - **Recusar symlinks/links** cujo destino resolvido escape da pasta raiz autorizada (proteção contra *path traversal*).
  - **Ignorar explicitamente** arquivos `.env` e `.env.*`, além de diretórios de artefatos/ambiente (`.git/`, `node_modules/`, `.venv/`, `dist/`).

### 2.2. Mitigação de Viés de Automação (Design de Fatores Humanos)
- **Proibição de botão "Aprovar tudo":** a interface de revisão de candidatos descobertos **NÃO DEVE** oferecer ação de aprovação em massa sem inspeção individual.
- **Lotes pequenos priorizados pela etapa ativa:** remover "Aprovar tudo" não evita fadiga de cliques se 40 candidatos aparecerem de uma vez. A revisão **DEVE** apresentar poucos candidatos por vez (lote curto/paginado), priorizando primeiro os que se conectam ao escopo da etapa ativa.
- **Evidência lado a lado com limite epistêmico explícito:** cada candidato sugerido pelo Bootstrap **DEVE** exibir, ao lado da proposta, o arquivo de origem (`locator` relativo), o trecho/campo exato que o fundamentou e o `content_hash` (SHA-256) calculado no momento da leitura.
- **Tabela própria até promoção + hash não prova veracidade da conclusão:** o candidato nasce em tabela própria do Inventário Estrutural (`suggested`, fora de `context_items` — ver `ADR-013`). O SHA-256 comprova apenas integridade/imutabilidade do arquivo de origem, **nunca** que a interpretação ou conclusão extraída dele é verdadeira ou relevante. Ao ser promovido pelo humano, o item entra em `context_items` como `approved`, porém com **`verification_state = unverified` (*Ainda não conferido*)** — nunca `verified` automaticamente.

### 2.3. Meta Pré-Registrada para a Primeira Fatia do Marco 4A (Passo 5)
Antes de implementar a leitura de `pyproject.toml` e `package.json`, fica pré-registrada a meta objetiva de validação (protegida contra inflação artificial):
- **Meta de proveniência (denominador explícito):** **`>= 80%` dos itens aprovados durante o ensaio do Passo 5** com evidência vinculada (`evidence` com `source_type = local_file`, caminho relativo e `content_hash` SHA-256), mantendo `0` aprovações automáticas silenciosas.
- **Métricas de controle obrigatórias em conjunto:** acompanhar também (a) **taxa de candidatos rejeitados ou editados** pelo humano (indicador de revisão real, não carimbo) e (b) **tempo humano de preparação** (garantindo que a revisão em lotes pequenos não inviabilize o fluxo).

---

## 3. Consequências

- **Ganhos:** ataca diretamente o `0%` de evidências do Marco 3 com baixo custo de manutenção, preserva segurança local-first e transforma a revisão humana em controle real (não carimbo automático).
- **Custos aceitos:** a revisão inicial de candidatos exige alguns cliques individuais extras, custo deliberadamente aceito para combater o viés de automação.
