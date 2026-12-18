# RFC Estratégica — Visão e Roadmap Pós-Marco 3

- **Repositório:** `teeagohenrique/context-cockpit`
- **Data:** 12 de dezembro de 2026
- **Status:** **Documento Histórico — Parcialmente Absorvido / Substituído** por [`docs/VISION.md`](VISION.md) (v2.0) e pelas entregas `6.2`–`6.4` na `main` (`user_version = 20`). Preservado apenas para rastreabilidade conceitual pós-Marco 3.
- **Pré-requisito obrigatório:** Conclusão da validação do Marco 3 em `docs/evaluacao-marco-3.md` (10–15 tarefas reais + 7 Perguntas de Análise Pós-Coleta + Regra de Decisão Pré-Registrada).
- **Restrição ativa:** Durante o Marco 3, `COMPILER_VERSION = "0.2.0"`, `docs/PRODUCT_SPEC.md` (baseline v1.1), o núcleo em `src/cockpit/` e o banco `data/cockpit.db` permanecem congelados quanto a novas funcionalidades.

---

## 1. Reposicionamento e Identidade

O **Cockpit de Contexto** nasceu como uma aplicação local-first de governança determinística de contexto para desenvolvimento assistido por IA. Sua **Estrela Norte** permanece inalterada:

> *"Antes de gastar tokens, decidir o que a IA precisa saber e mostrar ao humano, em um mapa vivo, o caminho que ele pode escolher."*

Esta RFC consolida a evolução de posicionamento para o pós-Marco 3:

- **Posicionamento alvo:** evoluir para um **sistema local-first de inteligência, avaliação e evolução de projetos de software, com governança determinística de contexto como núcleo de execução e diferencial central**.
- **Pergunta norteadora:** *"Como ajudar um desenvolvedor a tomar decisões melhores sobre seu projeto, com evidências, clareza e o menor custo possível, sem retirar dele o controle?"*
- **Valor independente de LLM:** antes de qualquer modelo de linguagem participar, o Cockpit deve entregar diagnóstico estrutural consistente, reproduzível, explicável e rastreável. O uso de LLMs permanece opcional e complementar.

---

## 2. Arquitetura Conceitual: Cinco Capacidades sem Funil Obrigatório

O produto futuro organiza-se em cinco capacidades complementares em que **a inteligência descoberta alimenta a governança — nunca a substitui**:

```text
Entrada do Projeto (pasta, objetivo, perfil mínimo, permissões)
        ↓
1. Project Intelligence (inventário read-only e Grafo Estrutural)
        ↓
   Evidence Engine (detectores nativos leves + adaptadores de relatórios locais)
        ↓
2. Maturity Assessment (critérios, aplicabilidade, cobertura, aderência, confiança, gates)
        ↓
3. Recommendation Intelligence (prioridades, alternativas, impacto/esforço observável)
        ↓  [Decisão Humana — Mini-ADR]
4. Context Governance (etapas, Grafo Governado, rotas Foco/Cobertura, snapshots imutáveis)
        ↓
5. Continuous Evolution (outcomes, diff de pacotes e diff de avaliações versionadas)
```

### Critério de Aceite Inegociável (Sem Funil Obrigatório)
- **Regra:** *"Do projeto aberto ao pacote aprovado sem rodar diagnóstico."*
- O fluxo de **Governança de Contexto** (criar etapa, selecionar itens, compilar Foco/Cobertura, aprovar snapshot e exportar) deve continuar sendo um caminho direto e independente, sem obrigar o desenvolvedor a executar diagnósticos prévios.

---

## 3. Princípios Estruturantes Consolidados

### 3.1. Dois Grafos Separados
Para proteger a clareza do Mapa Vivo, a performance do SQLite/Cytoscape.js e o princípio de aprovação explícita, o sistema deve manter duas estruturas separadas:

| Dimensão | Grafo Estrutural | Grafo de Conhecimento Governado |
| :--- | :--- | :--- |
| **Origem** | Descoberto automaticamente (read-only) | Curado e aprovado pelo humano |
| **Conteúdo** | Diretórios, arquivos, manifestos, módulos, imports, dependências | Objetivos, fatos rígidos, decisões, evidências, etapas, restrições |
| **Papel** | Representar o que existe no repositório | Orientar decisões e compilar pacotes de contexto |
| **Fronteira** | Gera apenas candidatos (`captured`) e evidências com `content_hash` | Nenhum item entra como `approved` silenciosamente |

### 3.2. Evidence Engine (Não Reinventar Analisadores Especializados)
O Cockpit não deve competir com ferramentas consolidadas de análise estática (SonarQube, Semgrep, CodeQL, Ruff, ESLint, Trivy, OpenSSF Scorecard). Seu papel é **interpretar, contextualizar e transformar evidências técnicas em decisões**:
- **Detectores nativos leves (read-only):** estrutura de diretórios, manifestos (`pyproject.toml`, `package.json`, `Dockerfile`, `.github/workflows/`), lockfiles, presença de testes, documentação e ADRs. Sem execução silenciosa de código ou instalação de dependências.
- **Adaptadores de evidências:** leitura autorizada de relatórios padronizados locais (ex.: SARIF, `coverage.xml`, `lcov.info`, saída JSON de linters/testes), normalizados para o modelo interno de evidências do Cockpit.

### 3.3. Limite de Observabilidade de Tokens
Preserva-se integralmente a distinção de `docs/PRODUCT_SPEC.md` (Seção 3.3):
- Sem medições reais calibradas de `actual_tokens` por harness, o Cockpit **não deve prometer faixas de consumo total de execução com IA** nas recomendações.
- As estimativas determinísticas aplicam-se ao tamanho do **pacote de contexto gerado** (`package_estimate`), apresentadas sempre como intervalos aproximados e nunca como garantia de custo total do turno.

---

## 4. Modelo de Maturidade, Perfil e Base de Conhecimento

### 4.1. Avaliação Ortogonal em Três Perguntas
Para não misturar qualidade da evidência com resultado de conformidade, cada critério avaliado responde separadamente a três perguntas:

1. **Aplica-se ao perfil do projeto?** (`sim` / `não`)
2. **Há evidência suficiente para concluir?** (`sim` / `não`)
3. **Se há evidência suficiente, qual o resultado?** (`atendido` / `parcial` / `não atendido`)

*"É preferível admitir que não sabe a produzir uma avaliação tecnicamente infundada."*

### 4.2. Cobertura, Aderência, Confiança e Gates
- **Cobertura:** proporção de critérios aplicáveis que puderam ser verificados.
- **Aderência:** distribuição (`atendido` / `parcial` / `não atendido`) apenas sobre os critérios verificados.
- **Confiança:** grau de lastro (evidência determinística verificável vs. declaração humana).
- **Trava contra falsa precisão:** se a cobertura de uma dimensão estiver abaixo do limiar mínimo configurado, nenhuma nota numérica é exibida (*"Cobertura insuficiente para pontuar"*).
- **Gates de maturidade:** uma nota alta em uma dimensão não compensa uma falha crítica em outra. Níveis de maturidade exigem pré-requisitos explícitos; nota geral é opcional e condicional.

### 4.3. Perfil de Avaliação do Projeto
Para evitar atrito de formulário na abertura:
- **Inferido automaticamente com evidência:** tecnologias, tipo provável (API, CLI, web, biblioteca), configurações de execução/CI — exibidos para **confirmação explícita** do humano.
- **Mínimo humano obrigatório (2 perguntas):** *estágio* (`prototype`, `mvp`, `production`, `regulated`) e *criticidade*.
- **Regra de segurança epistêmica:** se uma inferência não for confirmada, critérios que dependam dela permanecem com `evidência insuficiente`.

### 4.4. Calibração da Base de Conhecimento e Feedback Local
Cada critério da base versionada (`catalog_version`) deve declarar explicitamente sua origem (`standard_reference` com versão e cláusula exata vs. `cockpit_heuristic` interna — nunca alegando certificação formal) e manter dois ciclos distintos de qualidade:
- **Calibração do catálogo (no repositório do Cockpit):** suíte de fixtures (atendido, parcial, não atendido, não verificável, não aplicável) **somada a benchmark em repositórios reais avaliados previamente pelo humano** antes de rodar a regra.
- **Feedback local (no banco do usuário):** separação estrita entre:
  - **`falso positivo`:** erro do detector; deve virar nova fixture de regressão.
  - **`risco aceito`:** acerto do detector com decisão humana consciente (justificativa registrada); o critério **continua como `não atendido`** para preservar a honestidade do diagnóstico.

### 4.5. Recomendações e Dívida Técnica
- Cada recomendação responde a: *(1) o que foi identificado, (2) como sabemos disso, (3) por que importa, (4) alternativas viáveis*.
- Prioridades distinguem problema de melhoria: `crítica`, `alta`, `média`, `baixa` e `oportunidade`.
- **Impacto e esforço:** expressos em faixas qualitativas (`baixo` / `médio` / `alto`) com **critério objetivo e sinal observável documentado no catálogo** (ex.: número de arquivos ou módulos acoplados no grafo estrutural), evitando fórmulas opacas.
- **Dívida técnica:** indicadores estruturais (duplicação, acoplamento, complexidade) são tratados como *sinais*, não conclusões automáticas; evoluem apenas após a validação dos detectores iniciais.

---

## 5. Achados de UX do Teste Exploratório Real (12/12/2026)

Durante o teste ao vivo da interface em `http://127.0.0.1:8000/`, foram registrados quatro pontos concretos de experiência que devem orientar tanto ajustes pontuais de UX (sem alterar o compilador `0.2.0`) quanto o desenho pós-Marco 3:

1. **Situação (`lifecycle_state`) vs. Conferência (`verification_state`):** clicar em *Aprovar* altera apenas a autorização humana, mantendo *Conferência: Ainda não conferido*. A UI precisa explicar claramente a diferença entre os dois eixos no painel de detalhes.
2. **Tela inicial orientada à ação (estilo VS Code):** tornar evidente, logo na abertura, o ponto de partida de um projeto (criar projeto / futuramente abrir pasta local + definir primeira etapa).
3. **Linha do tempo sequencial do projeto:** criar uma visão clara e cronológica que conecte *Etapa -> Decisões -> Pacote Aprovado -> Resultado -> Evolução*.
4. **Explicação contextual dos indicadores:** detalhar com clareza o significado de cada indicador exibido e de onde ele vem no projeto/código.

---

## 6. Tensões Arquiteturais a Formalizar via ADR antes do Marco 4

Nenhuma implementação pós-Marco 3 deve começar sem resolver formalmente estas cinco tensões com a baseline atual:

1. **Fronteira de scanner (`PRODUCT_SPEC.md`, Seção 3.2 e Seção 2.4):** a v1.1 afirma que o Cockpit *"não é um scanner completo de arquitetura de código"*. Novo ADR deve delimitar a fronteira exata entre inspeção read-only para evidência/contexto e análise estática profunda.
2. **Regra de proteção do escopo (`PRODUCT_SPEC.md`, Seção 23):** revisar ou estender a regra formal para alinhar o diagnóstico determinístico à governança de contexto.
3. **Separação dos dois grafos (`ADR-011` e `DOMAIN_MODEL.md`, Seção 2.7):** definir schema SQLite dedicado para inventário/grafo estrutural separado de `context_items` e `context_relations`.
4. **Exclusão de DORA no escopo local inicial (`PRODUCT_SPEC.md`, Seção 2.1 e Seção 14):** métricas DORA exigem telemetria de CI/CD, deploys e incidentes fora do ambiente local individual; ficam fora do diagnóstico determinístico local (ou marcadas como `evidência insuficiente` sem integração explícita).
5. **Reconciliação do roadmap do Marco 4 (`PRODUCT_SPEC.md`, Seção 18):** decidir a prioridade real do Marco 4 com base nos dados coletados no Marco 3 (ver Seção 10.1 de `docs/evaluacao-marco-3.md`).

---

## 7. Sequência Ordenada Proposta Pós-Marco 3

Esta sequência é uma hipótese de planejamento condicionada ao resultado do Marco 3:

1. **Marco 4 — Project Intelligence enxuto ("Bootstrap de Contexto"):** scanner estritamente read-only para 1–2 stacks iniciais (Python + TypeScript/JS, validado em dogfooding no próprio `context-cockpit`), alimentando o Grafo Estrutural separado e sugerindo candidatos de `context_items` + `evidence` com hash SHA-256 (junto com herança entre etapas).
2. **Marco 5 — Núcleo de Maturidade Calibrado (5 critérios excelentes):** iniciar com um conjunto mínimo de **5 critérios altamente confiáveis e balanceados** (não apenas higiene de CI/GitHub já coberta pelo OpenSSF Scorecard, mas incluindo sinais ligados a testes/evidências e decisões arquiteturais), com perfil de aplicabilidade, avaliação ortogonal em 3 perguntas, gates e benchmark em repositórios reais.
3. **Marco 6 — Recomendações Acionáveis e Evolução Contínua:** conectar alternativas recomendadas à geração assistida de `Stages` prontas para a Sala de Decisão + snapshots imutáveis de avaliação (`diff_assessments`) versionados por `catalog_version`.
