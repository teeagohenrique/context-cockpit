# COCKPIT DE CONTEXTO

## Documentação Mestre de Produto e Engenharia — v1.1

- **Baseline:** **Especificação Histórica do MVP / v1** (preservada para rastreabilidade das fases L1–L4)
- **Data de referência:** 11 de dezembro de 2026
- **Status:** **Documento Histórico do MVP / v1** — delimitado ao escopo inicial L1–L4; a visão vigente e o roadmap atualizados (incluindo Etapas 6.2–6.4 implementadas e horizonte 6.5–7.0) constam em [`docs/VISION.md`](VISION.md) e [`docs/ROADMAP.md`](ROADMAP.md).
- **Natureza:** Aplicação local-first, visual, independente de harness e com aprovação humana
- **Documento-fonte:** Esta versão Markdown deve ser mantida no repositório em `docs/PRODUCT_SPEC.md` e atualizada junto com decisões arquiteturais relevantes.
- **Estrela Guia:** *Antes de gastar tokens, decidir o que a IA precisa saber e mostrar ao humano, em um mapa vivo, o caminho que ele pode escolher.*
- **Pergunta operacional:** *Qual é o menor contexto suficiente para resolver esta etapa sem afastar o projeto da Estrela Norte, e qual é o custo e a consequência de cada caminho?*

---

## 0. Como usar esta documentação

Este documento é a referência principal do Cockpit de Contexto. Ele consolida visão de produto, decisões de arquitetura, política de governança, experiência visual, critérios de qualidade e plano de implementação. Não é uma lista aberta de ideias: funcionalidades que não estejam no escopo do MVP devem permanecer no roadmap até que exista evidência para incluí-las.

### 0.1. Linguagem normativa
- **DEVE / NÃO DEVE:** requisito obrigatório para a versão especificada.
- **DEVERIA / NÃO DEVERIA:** recomendação forte; qualquer exceção deve ser justificada.
- **PODE:** opção permitida, mas não necessária.
- **HIPÓTESE:** afirmação que precisa ser testada antes de ser tratada como resultado.
- **DECISÃO:** escolha adotada para reduzir ambiguidade durante a implementação.

### 0.2. Hierarquia de decisão
Quando surgir uma ideia nova, avaliar nesta ordem:
1. Ela fortalece a missão central de governar contexto por etapa?
2. Resolve um problema observado no fluxo real de desenvolvimento?
3. Preserva segurança, proveniência, integridade e autoridade humana?
4. Cabe na arquitetura local-first e no escopo atual?
5. Existe evidência de que vale mais do que o custo de implementação e manutenção?

Se não atender aos critérios, registrar no backlog ou rejeitar. Não ampliar o MVP apenas porque uma tecnologia ou skill parece interessante.

### 0.3. Decisões consolidadas nesta baseline (v1.1)
- O núcleo do MVP será determinístico e não dependerá de chamadas a LLM.
- A unidade de trabalho é a **Etapa de Desenvolvimento**.
- O resultado principal é um **Pacote de Contexto aprovado, versionado e reproduzível**.
- As rotas **Foco** e **Cobertura** usam o mesmo teto de orçamento e regras determinísticas distintas de profundidade vs amplitude.
- Fatos estruturados, resumo narrativo, decisões humanas e skills permanecem separados.
- O mapa vivo é uma visualização interativa (Cytoscape.js) de relações armazenadas em SQLite; não exige banco de grafos externo.
- A interface local do MVP será construída em **React/Vite + Tailwind + Cytoscape.js** comunicando-se com o núcleo Python via **FastAPI local** (ver `docs/ADR/ADR-002-interface-web-mapa-vivo.md`), preservando o núcleo Python 100% desacoplado da UI (ADR-003).
- O MVP é local e de uso individual; entrega ao harness será manual.
- Cada projeto começa com perfil de skills vazio.
- Skills externas são tratadas como conteúdo não confiável até revisão.
- O Cockpit mede o próprio pacote; consumo total do harness só é registrado quando uma fonte confiável o informar.

---

## 1. Resumo executivo

### 1.1. Definição do produto
O **Cockpit de Contexto** é uma camada local de governança do conhecimento de um projeto de software. Ele organiza informações estruturadas e narrativas, relaciona-as a uma etapa de desenvolvimento, verifica sua elegibilidade e proveniência, compara alternativas de seleção sob um orçamento comum, solicita aprovação humana e exporta um pacote de contexto para um harness de IA.

Depois da execução, permite registrar resultado, consumo informado, lacunas e retrabalho. Assim, no escopo histórico do MVP v1, conecta preparação, decisão, entrega e avaliação sem se tornar um agente de programação ou um orquestrador de modelos *(escopo expandido posteriormente na `VISION.md` v2.0 com coordenação governada)*.

### 1.2. Problema
No desenvolvimento assistido por IA, contexto relevante costuma ficar disperso entre arquivos, documentos, instruções, decisões, skills, conversas e registros do harness. Isso favorece repetição, inclusão de conteúdo periférico, perda de decisões, uso de skills inadequadas e dificuldade de compreender por que determinada informação foi fornecida ao agente.

O Cockpit não presume que contexto grande seja sempre ruim nem que contexto pequeno seja sempre melhor. Seu propósito é tornar a seleção explícita, explicável, rastreável e avaliável.

### 1.3. Proposta de valor
O Cockpit ajuda o desenvolvedor a decidir, antes do próximo turno, qual conjunto de informações deve orientar uma etapa, por que cada elemento participa, quanto custa o pacote e quais riscos ou lacunas permanecem.

### 1.4. Hipótese central a validar
Se o desenvolvedor puder comparar duas rotas sob o mesmo orçamento, inspecionar origem e validade dos elementos em um mapa vivo e aprovar um pacote reproduzível, então poderá reduzir ruído e repetição sem perder informações obrigatórias nem aumentar excessivamente o esforço de preparação.

Essa é uma hipótese de produto, não um benefício já comprovado. O MVP precisa medir suficiência, esforço e resultado das tarefas, não apenas tokens.

### 1.5. O que o produto entrega
1. Um registro governado do conhecimento relevante do projeto.
2. Uma visão visual interativa das relações entre objetivo, etapa, fatos, decisões, restrições, evidências e skills.
3. Duas alternativas de composição de contexto sob o mesmo teto.
4. Explicações de inclusão, exclusão, nível de detalhe e custo estimado.
5. Uma decisão humana registrada (mini-ADR).
6. Um pacote exportável em JSON e Markdown.
7. Um registro posterior do resultado da execução.

---

## 2. Usuário, tarefas e posicionamento

### 2.1. Usuário principal
Desenvolvedor individual que trabalha com um ou mais agentes de programação e deseja preservar continuidade entre etapas, reduzir repetição, compreender o contexto enviado, manter decisões rastreáveis e controlar o que será entregue ao harness.

O MVP prioriza uma pessoa e um ambiente local. Trabalho em equipe, permissões remotas, sincronização e gestão multiusuário não fazem parte do primeiro corte.

### 2.2. Tarefas que o usuário precisa realizar
- Criar um projeto e declarar sua Estrela Norte.
- Definir uma etapa com objetivo, escopo, critério de conclusão e restrições (podendo herdar itens ativos da etapa anterior).
- Registrar ou revisar informações que podem orientar o agente.
- Identificar a origem e a validade de cada informação.
- Comparar opções de contexto (inclusive simulando variações de teto `B_limit`).
- Aprovar, rejeitar ou ajustar uma proposta.
- Exportar e utilizar o pacote no harness escolhido.
- Registrar o resultado para avaliar se o pacote foi suficiente.

### 2.3. Posicionamento correto
O Cockpit não deve ser divulgado como o primeiro compilador de contexto, o primeiro sistema visual de memória, o primeiro mecanismo de aprovação humana ou o primeiro sistema de orçamento de tokens. Essas capacidades já aparecem em ferramentas e protocolos públicos.

A oportunidade do Cockpit é oferecer uma **sala de decisão visual por etapa**, conectando a escolha entre rotas, o estado de validade do conhecimento, a trilha de decisões e a avaliação posterior da utilidade do pacote.

### 2.4. Análise de soluções próximas
A análise abaixo é uma leitura de documentação pública, não uma auditoria exaustiva de todo o GitHub, produtos privados ou implementações não documentadas.

| Projeto | Sobreposição observada | Implicação para o Cockpit |
| :--- | :--- | :--- |
| Context Engineering Protocol `[R12]` | Pacotes atribuídos a fontes, detecção de lacunas/conflitos/desatualização e aprovação humana antes da geração. | Concorrente conceitual direto. Não alegar inovação em proveniência ou aprovação isoladamente. Diferenciar pela experiência de decisão visual, comparação de rotas sob orçamento comum e ciclo de consequências. |
| Agent Bridge `[R13]` | Memória local, tarefas, decisões, compilação de contexto por agente, orçamento de tokens, grafo, dashboard, skills e hooks de harness. | Concorrente funcional amplo. Evitar reconstruir orquestração, execução de agentes e integrações no MVP. Nota: a página consultada não declara licença; não reutilizar código sem licença explícita. |
| ContextOS `[R14]` | Varredura de repositório, seleção de arquivos por tarefa, dependências, orçamento, redação de segredos e exportação para agentes. | Seleção de arquivos e geração de pacote não são diferenciais suficientes. O Cockpit deve governar conhecimento e decisões, não competir como scanner de repositório. |
| ContextViz `[R15]` | Inspeção de contexto efetivamente usado em sessões Claude Code, composição por turno, redundância, custos e visualização. | Observabilidade pós-turno já existe para um harness. O Cockpit concentra-se na decisão pré-turno e não deve prometer telemetria que não possui. |

#### 2.4.1. Diferenciação a perseguir
A diferenciação deve ser tratada como hipótese a testar, não como exclusividade comprovada:
1. **Comparação de decisões:** duas rotas com o mesmo orçamento e apresentação explícita do que se ganha e perde em cada uma.
2. **Governança visual temporal:** o mapa destaca validade, aprovação, fonte, escopo, diff entre etapas e histórico dos elementos, em vez de mostrar apenas relações técnicas.
3. **Trilha decisória navegável:** frase aprovada <-> elemento de conhecimento <-> evidência <-> pacote em que foi usada.
4. **Ciclo de consequência:** a escolha é ligada ao resultado observado, sem presumir causalidade.
5. **Independência de harness:** o núcleo não é desenhado para um provedor ou agente específico.

### 2.5. Critério de continuidade do produto
Após o MVP, continuar investindo somente se testes com tarefas reais mostrarem que usuários compreendem as alternativas, conseguem preparar pacotes com esforço aceitável e preservam a qualidade das entregas. Se a comparação entre rotas não produzir decisões úteis, simplificar ou reposicionar o produto antes de ampliar a arquitetura.

---

## 3. Fronteiras e não objetivos

### 3.1. O Cockpit é
- Uma ferramenta local-first de governança de contexto.
- Um registro estruturado do conhecimento de projeto.
- Um compilador determinístico de pacotes por etapa.
- Uma interface visual interativa para explorar relações, comparar e aprovar alternativas.
- Um registro de decisões, proveniência, snapshots e resultados.
- Uma camada de handoff independente do harness.

### 3.2. O Cockpit não é
- Um chat ou agente autônomo de programação.
- Um substituto de Codex, Claude Code, Cursor ou outros harnesses.
- Um roteador de modelos ou gateway de inferência.
- Um scanner completo de arquitetura de código (a inspeção read-only de manifestos e evidências locais é delimitada por `ADR-013` e `ADR-014`, sem competir com analisadores estáticos especializados).
- Um orquestrador multiagente *(delimitação histórica do MVP v1; a coordenação governada de agentes especializados na evolução pós-6.4 segue `VISION.md` v2.0 e `ROADMAP.md`)*.
- Um banco de grafos distribuído.
- Um instalador automático e irrestrito de skills.
- Um sistema capaz de conhecer o contexto total do harness sem telemetria específica.
- Uma ferramenta que promete reduzir tokens em toda tarefa.

### 3.3. Limite de observabilidade
O Cockpit controla o conteúdo que compila e exporta. O harness pode acrescentar prompt de sistema, ferramentas, resultados de ferramentas, histórico, instruções locais, MCP e outros componentes internos.

O sistema DEVE distinguir:
- `package_budget`: teto configurado para o artefato de contexto exportado;
- `package_estimate`: tokens estimados/calculados para o artefato;
- `harness_usage`: consumo total informado por telemetria ou registro confiável;
- `estimate_method`: tokenizador/modelo de estimativa usado;
- `measurement_source`: origem do consumo real, quando disponível.

Nunca chamar estimativa do pacote de "consumo total do turno".

---

## 4. Princípios inegociáveis

1. **Contexto é orçamento, não depósito.** A seleção deve ser intencional.
2. **Fatos estruturados não viram resumo.** Schemas, caminhos, contratos e valores preservam a forma original.
3. **O humano decide; o software explica.** A recomendação não é autoridade.
4. **Estimar é permitido; afirmar exige medir.** Estimativas e medições são identificadas separadamente.
5. **Começar pequeno e local.** SQLite e execução local são suficientes para o MVP.
6. **Projeto começa sem skills habilitadas.** Catálogo disponível não significa contexto ativo.
7. **Origem rastreável.** Informação aprovada deve apontar para fonte, autor ou captura conhecida.
8. **Ver para entender.** A interface visual é parte do produto, não decoração.
9. **Toda informação possui ciclo de vida.** Desuso não significa invalidez; mudança de fonte pode exigir revisão.
10. **Aprovação não é comprovação.** Decisão humana e validação técnica são estados distintos.
11. **Restrições também são contexto.** O que não deve ser feito deve ser explicitado.
12. **Pacote aprovado é reproduzível.** O conteúdo exato entregue deve ser recuperável.
13. **Resultado alimenta avaliação.** O sistema registra consequência, mas não inventa causalidade.
14. **Fato obrigatório não é descartado silenciosamente.** Insuficiência de orçamento bloqueia a aprovação.
15. **A ferramenta reduz trabalho cognitivo.** O usuário não deve manter manualmente um segundo sistema complexo.
16. **Segurança antes de conveniência.** Conteúdo externo, inclusive skills, é dado não confiável.

---

## 5. Vocabulário do domínio

| Termo | Definição no Cockpit |
| :--- | :--- |
| Projeto | Unidade persistente que contém Estrela Norte, conhecimento e etapas. |
| Estrela Norte | Objetivo duradouro que orienta decisões do projeto. |
| Etapa | Unidade de trabalho com objetivo, escopo, critérios de pronto e restrições. |
| Context Item | Elemento de conhecimento governado que pode participar de pacotes: fato rígido, resumo narrativo, restrição ou critério de aceite. |
| Fato rígido | Informação estruturada que deve ser preservada fielmente. |
| Resumo narrativo | Descrição textual do estado ou histórico; pode ser revisada, mas não substitui fatos. |
| Skill | Pacote especializado de instruções e recursos para um tipo de tarefa. |
| Evidência | Referência que sustenta, localiza ou contextualiza uma afirmação ou decisão. |
| Decisão | Registro humano aprovado (frase aceita / mini-ADR) com autor, justificativa, escopo, data e histórico de substituição. Mantida em entidade própria (`decisions`), separada de `context_items`. |
| Relação | Ligação tipada entre itens, decisões, etapas ou evidências. |
| Pacote | Snapshot imutável do contexto compilado para uma etapa. |
| Rota de Foco | Seleção priorizada para resolver a etapa imediata e dependências diretas com máxima profundidade. |
| Rota de Cobertura | Seleção que preserva mais relações adjacentes e decisões antecedentes sob o mesmo orçamento, podendo usar menor profundidade. |
| Resultado | Avaliação registrada após a execução do pacote no harness. |
| N1/N2/N3 | Níveis progressivos de divulgação de uma skill: metadados, instruções completas e recursos referenciados. |

---

## 6. Modelo de conhecimento e ciclo de vida

### 6.1. Tipos de Context Item
Para evitar duplicidade de fonte de verdade entre `context_items` e `decisions` (decisão consolidada na v1.1), `context_items` armazena 4 tipos de conhecimento:

| Tipo | Exemplo | Regra de tratamento |
| :--- | :--- | :--- |
| `hard_fact` | Schema JSON, contrato de API, caminho, variável ou configuração | Payload estruturado preservado; nunca resumir ou truncar. |
| `narrative_summary` | Estado atual do módulo e histórico relevante | Conteúdo textual com versão e data; deve ser revisável. |
| `constraint` | "Não modificar o contrato público." | Regra negativa explícita; incluir quando aplicável. |
| `acceptance_criterion` | "Os testes de recuperação de senha passam." | Condição verificável para encerrar a etapa. |

**Separação explícita:**
- **Skills** são armazenadas na entidade `skills` como artefatos especializados, não dentro de `context_items`.
- **Decisões humanas** (frases aceitas / mini-ADRs) são armazenadas na entidade `decisions` (com `statement`, `rationale`, `author`, `approved_at`, `lifecycle_state`, `supersedes_id`) e podem se ligar a itens e pacotes via relações explícitas.

### 6.2. Dois eixos independentes: ciclo de vida e confiança
Não misturar aprovação humana e validação técnica.

**Ciclo de vida (`lifecycle_state`):**
- `captured`: capturado, ainda não aprovado;
- `in_review`: aguardando revisão;
- `approved`: autorizado para uso, dentro do escopo;
- `review_required`: fonte mudou, validade incerta ou revisão necessária;
- `superseded`: substituído por versão/decisão posterior;
- `revoked`: revogado e excluído de novas compilações.

**Estado de verificação (`verification_state`):**
- `unverified`: sem validação técnica registrada;
- `supported`: há evidência associada;
- `verified`: validado por procedimento identificado (ex.: teste, inspeção ou fonte oficial);
- `contradicted`: existe evidência conflitante;
- `not_applicable`: não se aplica ao tipo de item.

### 6.3. Regras de validade
- Desuso não invalida automaticamente fatos.
- TTL pode sinalizar revisão de skills ou resumos operacionais, mas não apagar fatos rígidos.
- Mudança de hash da fonte (detectada por verificação manual de fontes locais) marca o item como `review_required`; não reescreve silenciosamente o conteúdo aprovado.
- Informação substituída permanece no histórico e não entra em novos pacotes.
- Revogação exclui o item de compilações futuras, preservando rastros necessários aos pacotes anteriores.

### 6.4. Relações permitidas
Relações tipadas suportadas no MVP (detalhadas em `docs/DOMAIN_MODEL.md`):
- `supports` — evidência sustenta item/decisão;
- `contradicts` — item contradiz item;
- `supersedes` — novo item/decisão substitui anterior;
- `depends_on` — item depende de outro;
- `derived_from` — item foi derivado de uma fonte;
- `applies_to` — item/decisão é aplicável a projeto/etapa;
- `accepted_as` — decisão humana aprovada está ligada a elemento governado;
- `used_in` — item/decisão/skill participou de pacote.

Não inferir que qualquer par de informações diferente é contraditório. Contradições automáticas por semântica ficam fora do MVP; conflitos explícitos ou detectáveis por identidade/versão são sinalizados.

---

## 7. Skills: formato, catálogo e política de uso

### 7.1. Formato de referência
Adotar o formato aberto Agent Skills como padrão de interoperabilidade `[R1]`. Uma skill é um diretório com `SKILL.md` contendo, no mínimo, metadados `name` e `description`, podendo incluir `scripts/`, `references/` e `assets/`.

O Cockpit mapeia divulgação progressiva como:
- **N1 — descoberta:** `name`, `description`, tags, compatibilidade, fonte e resumo de permissões;
- **N2 — ativação:** corpo completo de `SKILL.md`;
- **N3 — recursos:** arquivos referenciados em `references/`, `scripts/` e `assets/`, quando necessários e autorizados.

### 7.2. Perfil de skills
- O catálogo local pode conter skills revisadas.
- Cada projeto começa com perfil vazio.
- Habilitar uma skill no projeto significa torná-la elegível, não ativá-la em todas as etapas.
- O compilador recomenda apenas skills compatíveis com a tarefa e com risco aceitável.
- No MVP, importação é manual e revisão é humana; não haverá busca nem instalação automática.

### 7.3. Política de confiança e importação
Antes de aprovar uma skill externa, registrar:
1. URL do repositório e caminho exato do `SKILL.md`;
2. `commit SHA` ou tag imutável;
3. hash dos arquivos importados;
4. licença declarada e obrigações relevantes;
5. data da revisão e responsável;
6. compatibilidade com harnesses;
7. dependências, scripts, acesso à rede e efeitos colaterais declarados;
8. riscos identificados e estado da revisão.

**Regra obrigatória:** skills são instruções externas e devem ser tratadas como conteúdo não confiável até revisão. O Cockpit não executa scripts importados automaticamente, não concede permissões ao harness e não permite que texto de uma skill altere políticas de segurança do produto.

### 7.4. Curadoria recomendada para o desenvolvimento do Cockpit
Esta lista é uma curadoria para tarefas de construção do próprio Cockpit; não é um conjunto de skills que todos os projetos receberão por padrão.

| Referência | Uso recomendado | Decisão |
| :--- | :--- | :--- |
| Superpowers — `test-driven-development` `[R2]` | Implementação de regras e serviços do núcleo com ciclo RED-GREEN-REFACTOR. | Candidata prioritária; revisar conteúdo e fixar versão (MIT). |
| Superpowers — `systematic-debugging` `[R2]` | Diagnóstico por causa-raiz em falhas reproduzíveis. | Candidata prioritária em tarefas de depuração. |
| Superpowers — `verification-before-completion` `[R2]` | Exigir evidência de testes/execução antes de declarar conclusão. | Candidata prioritária em revisão e finalização. |
| Anthropic Skills — `frontend-design` `[R3]` | Direção visual e implementação das telas do Cockpit. | Usar somente em tarefas de interface; verificar versão e licença. |
| Trail of Bits Skills `[R4]` | Revisão de segurança, análise de vulnerabilidades e práticas de auditoria. | Fonte de referência para revisões pontuais (CC BY-SA 4.0). |
| `FuturizeRush/fact-check-skill` `[R5]` | Revisar afirmações técnicas e informação possivelmente desatualizada. | Candidata experimental; revisar conteúdo e evidências antes de importar. |
| `alirezarezvani/claude-skills` `[R6]` | Descobrir skills de engenharia, produto e documentação. | Catálogo para pesquisa, não pacote a importar em massa. |

#### 7.4.1. Referências não selecionadas para o núcleo
- **Prompt Optimizer:** útil em formulação de instruções, não é dependência do compilador.
- **Humanizer Academic `[R16]`:** especializado em escrita acadêmica médica; fora do fluxo central.
- **Anti-defensive-writing `[R17]`:** voltado a escrita persuasiva; não é requisito de engenharia.
- **Frontend Slides `[R18]`:** especializado em apresentações; fora do escopo funcional.
- **Find Skills `[R19]`:** capacidade futura de catálogo/descoberta, não skill enviada ao agente por etapa.
- **AR Board `[R20]`:** padrão de interface de aprovação/rejeição humana. O Cockpit implementa sua própria interação nativa no frontend React.

### 7.5. Seleção contextual de skills
No MVP, a seleção é assistida por filtros determinísticos e revisão humana, nesta ordem:
1. skill aprovada e com versão/hash conhecidos;
2. compatibilidade com tarefa e harness;
3. aderência declarada na descrição e tags;
4. permissões e riscos aceitáveis;
5. custo N1/N2/N3 dentro do orçamento;
6. conflitos com instruções e restrições do projeto.

Se o corpo N2 não for incluído, o pacote deve declarar isso explicitamente.

---

## 8. Experiência e fluxo do usuário

### 8.1. Fluxo de ponta a ponta
1. O usuário cria ou abre um projeto.
2. Define ou revisa a Estrela Norte.
3. Cria uma etapa com objetivo, escopo, critério de pronto e restrições (com opção de herdar itens ativos da etapa anterior).
4. O Cockpit recupera itens elegíveis, decisões aplicáveis e skills habilitadas.
5. O compilador prepara **Rota de Foco** e **Rota de Cobertura** sob o mesmo teto (e permite simular variações de `B_limit` em tempo real).
6. A interface explica diferenças, custos, lacunas, alertas e o **diff em relação ao último pacote aprovado**.
7. O usuário inspeciona fontes no Mapa Vivo e altera itens opcionais.
8. O usuário aprova a rota e registra uma justificativa curta (mini-ADR).
9. O Cockpit congela o snapshot e gera JSON/Markdown.
10. O usuário entrega o pacote manualmente ao harness.
11. Após a execução, registra resultado, testes, consumo informado e lacunas.

### 8.2. Telas do MVP

| Tela | Objetivo | Elementos principais |
| :--- | :--- | :--- |
| 1. Visão do projeto | Orientação | Estrela Norte, etapa ativa, alertas, botão de verificação de hashes locais e estado geral do conhecimento. |
| 2. Mapa vivo de contexto | Compreensão de relações | Canvas Cytoscape.js (dark mode) com nós por forma/cor, arestas tipadas sólidas/tracejadas, painel esquerdo de filtros (`Search`, tipos, relações, orçamento/rota, layouts `Force / Circle / Radial / Grid`) e painel direito de detalhes/evidências. |
| 3. Sala de decisão | Comparação | Duas rotas lado a lado (Foco vs Cobertura), simulador de teto `B_limit`, diff desde o pacote anterior, itens incluídos/excluídos com `reason_code`, profundidade e ações rápidas de aprovar/rejeitar/comentar. |
| 4. Pacote aprovado | Inspeção e exportação | Snapshot imutável, hash, versão, conteúdo integral e botões de copiar/baixar JSON e Markdown. |
| 5. Resultado | Aprendizado | Resultado da tarefa, testes, consumo real informado (`harness_usage`), lacunas e retrabalho. |

### 8.3. Divulgação progressiva
- **Nível 1 — Visão geral:** objetivo, etapa, orçamento e estado.
- **Nível 2 — Mapa:** relações relevantes para a etapa ativa; itens periféricos permanecem atenuados.
- **Nível 3 — Evidências:** painel lateral direito com origem, versão, hash, conteúdo integral, validação e histórico.

### 8.4. Interação inspirada em Approval/Rejection Board
A interface deve permitir aprovar, rejeitar, comentar e comparar itens de forma rápida. Atalhos de teclado devem ter sempre alternativa acessível por mouse e indicação textual do estado. Fatos obrigatórios e restrições mandatórias não podem ser removidos sem alterar explicitamente a definição da etapa, seguida de nova compilação e registro.

---

## 9. Requisitos funcionais

### 9.1. Projetos e etapas
- **FR-001:** criar, editar e listar projetos com nome, descrição e Estrela Norte.
- **FR-002:** criar etapas vinculadas a um projeto, com opção de herdar itens/decisões elegíveis da etapa anterior.
- **FR-003:** cada etapa deve possuir objetivo, escopo, critérios de pronto e restrições.
- **FR-004:** permitir marcar contexto/decisão como aplicável a um projeto inteiro ou a uma etapa específica.

### 9.2. Conhecimento e proveniência
- **FR-005:** cadastrar fatos rígidos com payload estruturado validado.
- **FR-006:** cadastrar resumos narrativos separadamente dos fatos.
- **FR-007:** cadastrar decisões humanas (mini-ADRs), restrições e critérios de pronto.
- **FR-008:** registrar origem, autor, caminho/identificador da fonte e versão/hash (com cálculo automático de SHA-256 para fontes locais e botão manual de verificação de integridade).
- **FR-009:** manter estado de ciclo de vida e estado de verificação separados.
- **FR-010:** permitir revisar, substituir e revogar itens/decisões sem apagar silenciosamente a história de pacotes anteriores.

### 9.3. Skills
- **FR-011:** manter catálogo local de skills revisadas.
- **FR-012:** permitir habilitar/desabilitar skills por projeto; novo projeto começa com perfil vazio.
- **FR-013:** armazenar metadados, origem, commit/tag, hash, licença, compatibilidade e permissões declaradas.
- **FR-014:** permitir incluir N1, N2 ou N3 quando aplicável e registrar precisamente o conteúdo entregue.
- **FR-015:** não executar scripts de skills nem instalar conteúdo externo automaticamente no MVP.

### 9.4. Compilação e orçamento
- **FR-016:** compilar contexto de uma etapa sem depender de LLM.
- **FR-017:** identificar itens obrigatórios antes da classificação de relevância.
- **FR-018:** calcular estimativa sobre o artefato efetivamente exportado.
- **FR-019:** gerar Rota de Foco e Rota de Cobertura sob o mesmo orçamento usando regras determinísticas documentadas.
- **FR-020:** mostrar explicação (`reason_code` e `reason_text`) para cada inclusão e exclusão.
- **FR-021:** bloquear aprovação quando o conteúdo obrigatório exceder o orçamento.
- **FR-022:** sinalizar conflitos não resolvidos, fontes desatualizadas e dependências ausentes.

### 9.5. Aprovação, pacote e resultado
- **FR-023:** permitir que o humano aprove uma rota ou ajuste itens opcionais.
- **FR-024:** registrar decisor, data, rota, justificativa e alterações manuais.
- **FR-025:** gerar snapshot imutável e hash do pacote aprovado.
- **FR-026:** exportar JSON e Markdown.
- **FR-027:** permitir recuperar pacote antigo exatamente como aprovado e exibir diff em relação ao pacote anterior.
- **FR-028:** registrar resultado manual após a execução.
- **FR-029:** separar tokens estimados do consumo real informado.

---

## 10. Compilador de contexto

### 10.1. Decisão de implementação
O compilador do MVP será determinístico, explicável e testável sem API de IA.

### 10.2. Pipeline de compilação (6 passagens)
1. **Passagem 1 — Elegibilidade:** filtrar por projeto/escopo, `lifecycle_state == approved`, verificação/alertas, compatibilidade de skill, permissão e ausência de revogação. Itens em `review_required` não entram silenciosamente; geram alerta explícito.
2. **Passagem 2 — Base obrigatória:** montar a base que não disputa orçamento opcional (objetivo da etapa, critérios de pronto, restrições aplicáveis, fatos marcados como `mandatory`, dependências mandatórias). Conflito ou revogação em item obrigatório bloqueia a aprovação.
3. **Passagem 3 — Relevância e dependências:** classificar candidatos opcionais em camadas determinísticas (detalhadas em `docs/DOMAIN_MODEL.md`): (1) ligação direta à etapa; (2) dependência de item já selecionado; (3) mesmo módulo/escopo; (4) decisão antecedente aplicável ao projeto; (5) atualidade, verificação e menor custo de tokens.
4. **Passagem 4 — Orçamento e profundidade:** cada skill pode entrar em N1, N2 ou N3; resumos podem entrar completos ou em forma compacta quando aplicável. Rebaixar para N1 significa que o corpo integral não foi enviado e isso deve ficar explícito.
5. **Passagem 5 — Rotas comparáveis (regra determinística v1.1):** ambas compartilham a mesma base obrigatória, o mesmo `B_limit` e o mesmo estimador:
   - **Rota de Foco:** prioriza estritamente itens de 1º grau (ligados diretamente à etapa e suas dependências imediatas) na **maior profundidade útil** (ex.: skills em N2). Evita itens de 2º grau (adjacentes/históricos) se eles exigirem rebaixar profundidade dos itens diretos.
   - **Rota de Cobertura:** maximiza amplitude de contexto relevante sob o mesmo teto — reserva espaço para decisões antecedentes e relações adjacentes de 2º grau, aplicando **rebaixamento explícito de profundidade** (ex.: skills opcionais de N2 → N1) antes de descartar itens relevantes por orçamento.
   - A interface apresenta o trade-off de forma neutra (e sinaliza claramente se o orçamento folgado fizer ambas convergirem).
6. **Passagem 6 — Explicabilidade:** cada item/skill recebe `decision` (`included` ou `excluded`), `reason_code`, `reason_text`, `included_level`, `estimated_tokens` e `origin`.

**`reason_code` mínimos:**
`required_by_stage`, `directly_relevant`, `dependency_of_selected_item`, `included_for_coverage`, `downgraded_for_coverage`, `excluded_low_relevance`, `excluded_budget`, `not_approved`, `review_required`, `conflict_unresolved`, `incompatible_skill`, `duplicate_or_superseded`.

### 10.3. Orçamento
- `B_limit`: teto definido pelo usuário;
- `B_fixed`: metadados e estrutura obrigatória do artefato de handoff;
- `B_required`: conteúdo obrigatório da etapa;
- `B_available = B_limit - B_fixed - B_required`.

Se `B_available < 0`, bloquear aprovação (`over_budget`) e explicar quais elementos obrigatórios excedem o teto. Nunca truncar fato rígido ou restrição silenciosamente. A contagem reflete o artefato efetivamente enviado ao harness.

### 10.4. Estimativa de tokens
Preferir tokenizador específico quando houver suporte confiável offline; registrar `estimator` e `precision` (`exact` ou `estimated`); nunca comparar rotas calculadas com estimadores diferentes; nunca somar overhead desconhecido do harness como se fosse medido pelo Cockpit.

### 10.5. Conflitos e desatualização no MVP
Detectáveis deterministicamente:
- dois itens ligados por `contradicts`;
- item/decisão `superseded` ainda selecionado;
- hash da fonte local diferente do hash registrado;
- dependência obrigatória ausente;
- decisão com escopo incompatível.

---

## 11. Pacote da etapa e contratos

### 11.1. Artefatos de saída
- `context_pack.json`: snapshot canônico e estruturado para auditoria e reprodutibilidade.
- `context_pack.md`: projeção fiel legível para handoff ao harness (fatos rígidos em bloco estruturado, sem paráfrase).

### 11.2. Reprodutibilidade e hash
- Snapshot aprovado é imutável; qualquer alteração gera nova versão.
- O `content_hash` (`sha256`) é calculado sobre JSON canônico estável (chaves ordenadas, UTF-8, exclusão de campos voláteis documentados).
- Guarda o conteúdo selecionado integralmente no snapshot, não apenas caminhos de arquivos.

### 11.3. Estados de retorno estruturados
Serviços do núcleo retornam envelopes estruturados com `status`:
`ok`, `needs_review`, `conflict`, `over_budget`, `approval_required`, `stale_source`, `invalid_input`, `ambiguous`, `not_found`.

---

## 12. Modelo de domínio e persistência

O contrato completo de tabelas, chaves estrangeiras, enums e invariantes está formalizado em [`docs/DOMAIN_MODEL.md`](DOMAIN_MODEL.md).

Resumo das 14 entidades SQLite (schema v7 / Marco 4A):
`projects`, `stages`, `context_items`, `decisions`, `evidence`, `context_item_evidence`, `context_relations`, `skills`, `project_skills`, `packages`, `package_items`, `outcomes`, `approval_idempotency` (v2) e `discovered_candidates` (v5 / `ADR-013`).

Regras de persistência:
- SQLite local como fonte de verdade, com `PRAGMA foreign_keys = ON` e versionamento via `PRAGMA user_version`.
- Transações atômicas para aprovação e criação de snapshot.
- Exclusão lógica/revogação preferível quando houver histórico relevante.

---

## 13. Arquitetura técnica

### 13.1. Stack do MVP (atualizada na v1.1 conforme ADR-002)

| Tecnologia | Camada / Uso | Decisão |
| :--- | :--- | :--- |
| Python 3.11+ | Núcleo de domínio, regras e compilador | Adotar |
| Pydantic v2 | Validação de entradas, domínio e contratos JSON | Adotar |
| SQLite (`sqlite3`) | Persistência local e migrações SQL explícitas | Adotar |
| FastAPI + Uvicorn | API local fina expondo os serviços do núcleo | Adotar (ADR-002 v1.1) |
| React + Vite + TypeScript | Interface local reativa (5 telas do MVP) | Adotar (ADR-002 v1.1) |
| Tailwind CSS | Estilização dark-first limpa e consistente | Adotar (ADR-002 v1.1) |
| Cytoscape.js | Mapa vivo de contexto (Tela 2) com layouts `Force / Circle / Radial / Grid` | Adotar (ADR-002 v1.1) |
| Pytest + Ruff | Testes unitários/integração, lint e formatação Python | Adotar |

**Invariante permanente (ADR-003):** o núcleo (`domain/`, `services/`, `repositories/`, `export/`) NÃO pode depender de FastAPI nem de React. A API local apenas traduz HTTP/JSON para chamadas aos serviços do núcleo.

### 13.2. Camadas lógicas
- `domain/`: entidades, enums, estados e invariantes;
- `services/`: elegibilidade, relações, conflitos, compilação, orçamento, aprovação, diff e verificação de hash;
- `repositories/`: persistência SQLite e migrações;
- `ingestion/`: scanner estritamente read-only de manifestos (`manifest_scanner.py`, Marco 4A) que alimenta `discovered_candidates` sem promover itens automaticamente;
- `export/`: canonicalização JSON, SHA-256 e projeção Markdown;
- `api/`: rotas FastAPI locais (camada fina sem regra de negócio);
- `frontend/`: aplicação React/Vite/Tailwind com Cytoscape.js.

### 13.3. Estrutura de repositório proposta
```text
cockpit-context/
├── README.md
├── pyproject.toml
├── .gitignore
├── .env.example
├── SECURITY.md
├── LICENSE
├── .github/
│   └── workflows/
│       ├── ci.yml
│       ├── codeql.yml
│       └── scorecard.yml
├── src/
│   └── cockpit/
│       ├── domain/
│       ├── services/
│       ├── repositories/
│       ├── ingestion/
│       ├── export/
│       └── api/
├── frontend/
│   ├── package.json
│   ├── vite.config.ts
│   └── src/
├── database/
│   ├── schema.sql
│   └── migrations/
├── tests/
│   ├── unit/
│   ├── integration/
│   └── fixtures/
├── docs/
│   ├── PRODUCT_SPEC.md
│   ├── DOMAIN_MODEL.md
│   ├── CONTEXT_POLICY.md
│   ├── SKILL_GOVERNANCE.md
│   ├── ENGINEERING_STANDARDS.md
│   └── ADR/
└── examples/
    └── user-management-api/
```

### 13.4. O que não adicionar ao núcleo no MVP
Não adicionar Neo4j, LangGraph, ADK, Redis, Celery, microsserviços, embeddings, busca vetorial ou chamadas de LLM obrigatórias no MVP.

---

## 14. Segurança e privacidade

- **Local-first:** dados e banco permanecem na máquina; sem telemetria externa nem sincronização remota no MVP; servidor local escuta apenas em `127.0.0.1`.
- **Skills externas:** conteúdo não confiável; sem execução automática de scripts; sem alteração de políticas pela skill.
- **Ações humanas:** leitura não altera estado; revogações, substituições e exclusões exigem confirmação explícita; operações ambíguas retornam `ambiguous` sem mutação.
- **Segredos:** filtro preventivo detecta padrões de credenciais/tokens e bloqueia exportação ou exige correção; nunca grava o valor secreto em logs.

---

## 15. Qualidade de engenharia e badges do repositório

### 15.1. Práticas aproveitadas de `trello-task-agent-adk` `[R7]`
Separar leitura e mutação; confirmar ação destrutiva; desambiguar sem mutar; retornar envelopes estruturados; aplicar guardrails determinísticos antes de exportar; isolar adaptadores fora do núcleo; testar com mocks e sem serviço externo. Cobertura de testes é métrica, não prova de ausência de defeitos.

### 15.2. Badges desejados (publicar apenas após o workflow estar ativo)
1. **GitHub Actions CI `[R8]`:** Ruff, Pytest, validação de schema e build/typecheck do frontend.
2. **Codecov `[R9]`:** cobertura reprodutível da suíte.
3. **CodeQL `[R10]`:** análise estática de segurança (Python e JavaScript/TypeScript).
4. **OpenSSF Scorecard `[R11]`:** cadeia de suprimentos e permissões mínimas (`permissions: read-all`).
5. **Release:** somente após primeira tag SemVer real.

---

## 16. Testes e critérios de aceitação

### 16.1. Cenários mínimos de teste (17 cenários)
1. Criar projeto, Estrela Norte e etapa.
2. Incluir fato rígido e verificar preservação exata.
3. Separar resumo narrativo de fato estruturado.
4. Identificar item sem aprovação e excluí-lo da compilação normal.
5. Identificar item revogado e impedir nova inclusão.
6. Marcar fonte alterada como `review_required`.
7. Sinalizar conflito explicitamente registrado.
8. Bloquear aprovação se item obrigatório exceder orçamento.
9. Gerar duas rotas diferentes sob o mesmo teto (quando houver candidatos opcionais/adjacentes sob restrição de orçamento).
10. Mostrar razão (`reason_code` e `reason_text`) de cada inclusão/exclusão.
11. Rebaixar skill N2 para N1 e declarar que o corpo não foi enviado.
12. Registrar override humano de item opcional.
13. Congelar snapshot, calcular hash e recuperar pacote antigo.
14. Recompilar o mesmo snapshot com a mesma versão e obter conteúdo determinístico.
15. Registrar resultado sem misturar estimativa e consumo real.
16. Impedir exportação de segredo detectado.
17. Retornar `ambiguous` sem mutação quando a fonte ou o item não for identificado com segurança.

### 16.2. Critérios de aceite do MVP
O MVP só está pronto para validação externa quando o fluxo completo (projeto -> etapa -> itens/decisões/skills -> compilação Foco/Cobertura -> Mapa Vivo + Sala de Decisão -> aprovação com mini-ADR e snapshot imutável -> exportação JSON/Markdown -> uso em tarefa real -> registro de resultado) funcionar ponta a ponta com todos os 17 cenários passando.

---

## 17. Métricas de validação
- **Eficiência:** tokens estimados do pacote, tokens reais informados pelo harness, tempo humano de preparação e número de ajustes manuais.
- **Suficiência:** tarefa concluída, critérios de pronto cumpridos, testes aprovados, informação ausente recuperada depois, retrabalho atribuído a contexto insuficiente e conteúdo desnecessário.
- **Governança:** proporção de itens com origem conhecida, itens em revisão, conflitos detectados/resolvidos, decisões ligadas a evidências, pacotes reproduzidos e overrides humanos.
- **Plano mínimo:** testar 10 a 15 tarefas representativas em um mesmo repositório, comparando com o baseline habitual.

---

## 18. Roadmap por marcos de evidência

- **Marco 0 — Especificação e contratos:** `PRODUCT_SPEC.md` v1.1, `ADR-002`, `DOMAIN_MODEL.md`, políticas e schemas validados.
- **Marco 1 — Núcleo determinístico:** `pyproject.toml`, `schema.sql`, modelos Pydantic, repositórios SQLite, compilador de 6 passagens, exportadores JSON/Markdown, diff e suíte Pytest com os 17 cenários passando.
- **Marco 2 — API local e fatia visual:** FastAPI local (`127.0.0.1`) + React/Vite/Tailwind + Cytoscape.js entregando as 5 telas (com Mapa Vivo e Sala de Decisão).
- **Marco 3 — Primeira utilização real:** cenário demonstrável (`User Management API`) + 10 a 15 tarefas reais com harness, registro de resultado e relatório de avaliação.
- **Marco 4 — Bootstrap Determinístico de Contexto (Marco 4A):** leitura read-only de manifestos locais (`pyproject.toml`, `package.json`), tabela própria de candidatos (`ADR-013`), evidências com caminho relativo + SHA-256 sem aprovação em massa (`ADR-014`) e herança entre etapas.
- **Marco 5 — Integrações e automação:** adaptadores opcionais para telemetria/JSONL e experimentos opcionais assistidos por IA (sempre com fallback determinístico).

---

## 19. Primeiro cenário demonstrável
- **Projeto:** `User Management API` (repositório fictício ou sandbox).
- **Estrela Norte:** construir uma API de gerenciamento de usuários estável, segura e sustentável.
- **Etapa:** corrigir a validação de recuperação de senha sem modificar o contrato público da API.
- **Conjunto inicial:** 5 fatos rígidos, 3 decisões anteriores, 2 resumos narrativos, 2 restrições, 5 skills candidatas no catálogo (perfil inicial vazio), pelo menos 1 fonte alterada (`review_required`) e 1 dependência explícita entre itens.

---

## 20. Riscos e mitigação

| Risco | Consequência | Mitigação |
| :--- | :--- | :--- |
| Cockpit exigir mais trabalho do que economiza | Baixa adoção | Herança entre etapas, cálculo automático de hash/tokens e medição do tempo de preparação. |
| Contexto menor prejudicar qualidade | Retrabalho ou regressão | Fatos obrigatórios, dependências, critérios de pronto e avaliação pós-execução. |
| Concorrentes já cobrirem partes relevantes | Diferenciação fraca | Posicionamento honesto e validação da experiência visual comparativa. |
| Estimativa confundida com consumo real | Decisões equivocadas | Separar `package_estimate`, `harness_usage` e overhead desconhecido. |
| Skill maliciosa ou incompatível | Instrução ou execução perigosa | Revisão humana, hash/commit, licença, permissões e sem execução automática. |
| Fato desatualizado permanecer ativo | Contexto incorreto | Evidência, hash SHA-256, botão de verificação local e estado `review_required`. |
| Mapa ficar complexo | Sobrecarga cognitiva | Foco na etapa ativa, filtros laterais e divulgação progressiva (N1/N2/N3). |
| Heurística virar caixa-preta | Baixa confiança | Regras determinísticas, `reason_code` e testes. |
| Escopo crescer antes de provar valor | Atraso e manutenção | Roadmap com gates e não objetivos explícitos. |

---

## 21. Decisões arquiteturais registradas

| ID | Decisão | Motivo | Reavaliar quando |
| :--- | :--- | :--- | :--- |
| ADR-001 | SQLite local no MVP | Uso individual, portabilidade e simplicidade. | Colaboração ou volume justificar outro banco. |
| ADR-002 | FastAPI local + React/Vite + Tailwind + Cytoscape.js (atualizado na v1.1) | Entregar Mapa Vivo interativo (layouts Force/Circle/Radial/Grid) e Sala de Decisão fluida sem limitações de rerun. | Custo de manutenção do frontend superar benefício validado. |
| ADR-003 | Núcleo Python independente da UI | Evitar acoplamento e permitir evolução. | Não reavaliar; princípio permanente. |
| ADR-004 | Compilador determinístico | Explicabilidade e testabilidade. | Evidência justificar sugestões assistidas por LLM. |
| ADR-005 | Rotas Foco/Cobertura sob o mesmo teto | Comparação justa com trade-off explícito. | Estudos mostrarem que a metáfora não ajuda usuários. |
| ADR-006 | JSON canônico + Markdown de handoff | Separar estrutura e leitura humana. | Novo harness exigir formato adicional. |
| ADR-007 | Snapshot imutável | Reproduzir pacote usado. | Não reavaliar; requisito de integridade. |
| ADR-008 | Agent Skills como formato de referência | Interoperabilidade e divulgação progressiva. | Padrão mudar de forma incompatível. |
| ADR-009 | Catálogo de skills começa vazio por projeto | Evitar ativação desnecessária. | Não reavaliar sem evidência forte. |
| ADR-010 | Sem execução automática de scripts de skills | Reduzir risco da cadeia de suprimentos. | Só com sandbox e modelo de permissão explícito. |
| ADR-011 | Sem Neo4j/Graph Engine no MVP | Relações pequenas podem viver em SQLite e renderizar em Cytoscape.js. | Consultas/volume excederem a capacidade prática. |
| ADR-012 | Sem LLM obrigatório no compilador | Integridade e orçamento devem ser previsíveis. | Apenas para funções auxiliares com fallback determinístico. |
| ADR-013 | Dois grafos separados (Estrutural vs. Governado) | Proteger o Mapa Vivo de ruído e impedir aprovação silenciosa de descobertas (`docs/ADR/ADR-013-dois-grafos-separados.md`). | Reavaliar apenas se o volume estrutural exigir novo motor. |
| ADR-014 | Fronteira read-only + anti-viés de automação | Reduzir atrito de evidências sem executar código, sem botão "aprovar tudo", com caminhos relativos e bloqueio de `.env`/symlinks (`docs/ADR/ADR-014-fronteira-read-only-e-antivies-automacao.md`). | Ajustar tamanho de lote/regras conforme uso real no Marco 4A. |
| ADR-015 | Escopo local individual e exclusão de DORA | Evitar telemetria remota prematura e avaliações sem lastro local (`docs/ADR/ADR-015-escopo-local-e-exclusao-dora.md`). | Apenas pós-Marco 6 com adaptadores explícitos autorizados. |

---

## 22. Referências e base de pesquisa

- `[R1]` Agent Skills — https://github.com/agentskills/agentskills (Apache-2.0)
- `[R2]` `obra/superpowers` — https://github.com/obra/superpowers (MIT)
- `[R3]` Anthropic Skills (`frontend-design`) — https://github.com/anthropics/skills/tree/main/skills/frontend-design
- `[R4]` Trail of Bits Skills — https://github.com/trailofbits/skills (CC BY-SA 4.0)
- `[R5]` `FuturizeRush/fact-check-skill` — https://github.com/FuturizeRush/fact-check-skill (MIT)
- `[R6]` `alirezarezvani/claude-skills` — https://github.com/alirezarezvani/claude-skills
- `[R7]` Trello Task Agent ADK — https://github.com/teeagohenrique/trello-task-agent-adk
- `[R8]` GitHub Actions status badges — https://docs.github.com/en/actions/how-tos/monitor-workflows/add-a-status-badge
- `[R9]` Codecov coverage configuration — https://docs.codecov.com/docs/coverage-configuration
- `[R10]` GitHub CodeQL code scanning — https://docs.github.com/en/code-security/concepts/code-scanning/codeql/codeql-code-scanning
- `[R11]` OpenSSF Scorecard — https://scorecard.dev/ e https://github.com/ossf/scorecard
- `[R12]` Context Engineering Protocol — https://github.com/linkpranay-ai/context-engineering-protocol (Apache-2.0)
- `[R13]` Agent Bridge — https://github.com/teeho88/agent-bridge
- `[R14]` ContextOS — https://github.com/Rohithmatham12/ContextOS
- `[R15]` ContextViz — https://github.com/last-brain-cell/ContextViz (MIT)
- `[R16]` Humanizer Academic — https://github.com/matsuikentaro1/humanizer_academic (MIT)
- `[R17]` Anti-defensive-writing Skill — https://github.com/Adkid-Zephyr/anti-defensive-writing-skill (MIT)
- `[R18]` Frontend Slides — https://github.com/zarazhangrui/frontend-slides (MIT)
- `[R19]` Awesome Claude Code Skills Collections — https://github.com/zhuyansen/awesome-claude-code-skills-collections
- `[R20]` Human approval loop de referência — https://github.com/davila7/claude-code-templates/blob/main/cli-tool/components/loops/evaluation/human-approval-loop.md

---

## 23. Regra de proteção do escopo

O núcleo do Cockpit não é a quantidade de skills nem a integração com muitos harnesses. É o modelo de governança que conecta projeto, etapa, conhecimento, evidências, decisão humana, pacote e resultado.

**Regra final:** toda funcionalidade nova deve ajudar o desenvolvedor a compreender, decidir ou governar melhor o contexto. Se não atender a pelo menos uma dessas funções, não pertence ao núcleo do Cockpit.
