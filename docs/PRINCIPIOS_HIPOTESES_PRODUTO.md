# Princípios e Hipóteses do Produto — Cockpit de Contexto

**Status:** Documento estratégico vigente (reconciliado com `VISION.md` v2.0 e `main` @ `ddc939f` / `ddc939fd189998c4aea412ae626d3c1becdbe0a2`, pós-Etapa G, `user_version = 21`)
**Natureza:** Princípios, hipóteses, invariantes de governança e critérios de evolução do produto
**Escopo:** Orientação estratégica; integra os 5 papéis, 5 invariantes, *autocorreção antes da escalada*, *autoaperfeiçoamento ≠ autogovernança* e modos **Modo Normal ↔ Modo Fantasia (*Reino da Inteligência*)** apenas na UI. Não constitui autorização automática de implementação de itens experimentais.

---

## 1. Identidade do produto

### 1.1. Declaração central

> **O Cockpit deve ser o lugar em que uma pessoa consegue compreender e decidir qual conhecimento autorizar para orientar uma IA em uma tarefa — e ter razões concretas para voltar quando surgir a próxima tarefa.**

Esta é a declaração central de identidade do Cockpit.

Ela expressa duas dimensões complementares:

- **Valor na tarefa atual:** ajudar a pessoa a compreender, selecionar, justificar e autorizar o conhecimento que deverá orientar uma IA.
- **Valor ao longo do tempo:** oferecer razões concretas para que a pessoa escolha utilizar novamente o Cockpit em outra tarefa relevante.

A segunda dimensão não pressupõe uso diário. A hipótese é que a pessoa retorne quando surgir uma nova necessidade relevante de preparar e governar contexto.

A possibilidade de retorno integra a ambição de valor de longo prazo do Cockpit, mas sua ocorrência efetiva permanece uma hipótese de produto, representada por P6. A identidade pretendida não deve ser confundida com retenção já demonstrada.

### 1.2. Posicionamento

O Cockpit é um sistema de governança de contexto para trabalho assistido por IA.

Seu propósito é permitir que uma pessoa descubra, compreenda, selecione, justifique, autorize e prepare conhecimento para uma tarefa específica, preservando as decisões tomadas e a possibilidade de acompanhar sua evolução.

O Cockpit não é, em sua essência:

- um agente de programação;
- um roteador de modelos;
- um orquestrador genérico sem governança (coordenação governada de agentes especializados dentro de limites autorizados integra a evolução do produto, sem transferir autoridade humana);
- um simples gerador de prompts;
- um substituto para documentação ou ferramentas de desenvolvimento.

Modelos, agentes e runtimes são destinos possíveis. A governança do contexto é a responsabilidade central do produto.

### 1.3. Problema que acreditamos resolver

Ao trabalhar com IA em projetos complexos, uma pessoa precisa decidir quais informações são relevantes, quais restrições devem ser respeitadas e quais decisões anteriores não podem ser ignoradas.

Esse conhecimento pode estar distribuído entre código, documentação, ADRs, decisões, instruções e outros artefatos.

A preparação desse contexto pode ser manual, repetitiva, incompleta e difícil de justificar.

A hipótese do Cockpit é que tornar esse processo explícito, compreensível e rastreável pode melhorar a experiência de trabalho assistido por IA.

Essa hipótese ainda precisa de validação empírica.

---

## 2. Unidade de valor e experiência

### 2.1. Unidade de valor

A unidade de valor do Cockpit não é simplesmente o pacote exportado.

É a decisão sobre qual conhecimento deve orientar uma tarefa específica, acompanhada de justificativas, autorizações e evidências.

O pacote aprovado é a materialização dessa decisão e a fronteira de entrega entre o Cockpit e o agente.

### 2.2. Experiência central

A experiência desejada é uma sala de decisão visual que permita à pessoa:

1. Descobrir conhecimento potencialmente relevante.
2. Compreender relações entre informações.
3. Identificar inclusões, exclusões e lacunas.
4. Avaliar justificativas e evidências.
5. Selecionar e autorizar o contexto.
6. Preparar e exportar um pacote reproduzível.
7. Recuperar decisões anteriores e acompanhar mudanças.

O mapa visual deve ajudar a compreender e decidir. Não deve existir apenas como elemento decorativo ou como navegação obrigatória.

A expressão "sala de decisão visual" representa uma direção desejada para a experiência, não um requisito arquitetural nem uma capacidade cuja utilidade já tenha sido validada.

A experiência deve responder a uma pergunta por etapa e orientar uma ação clara.

### 2.3. Retorno ao uso

O Cockpit não precisa criar um hábito diário.

A hipótese é que a pessoa retornará quando surgir outra tarefa em que compreender e governar o contexto possa oferecer valor.

A recorrência deve ser observada pelo comportamento, não presumida a partir de satisfação declarada.

---

## 3. Princípios do produto

### Princípio 1 — Autonomia por padrão, governança contínua e separação de responsabilidades

> **Frase-guia:** *Autonomy by default. Continuous governance. Self-correction before escalation. Human intervention by exception.*

O núcleo do produto permanece independente de modelos, agentes e runtimes específicos, separando explicitamente cinco responsabilidades:

1. **Control Plane:** governança da missão, memória de engenharia, compilação determinística de contexto, políticas, decisões e trilha de evidências.
2. **Agent Gateway:** contrato neutro de delegação e verificação autônoma de propostas (`AgentProposalService`, `ExternalAgentAdapter`), desacoplado de harnesses específicos.
3. **Harness / Agent:** executor probabilístico e substituível que propõe mudanças ou executa tarefas dentro do escopo delegado.
4. **Execution Runtime:** imposição operacional e isolamento de execução (no estado atual, AppContainer, `win_acl` e Win32 Job Objects no Windows; retorno intencional `503` para execução em plataformas não-Windows).
5. **Human Operator:** direção estratégica, definição de políticas/limites e intervenção por exceção para decisões genuinamente humanas e integração final.

Esta separação preserva cinco invariantes inegociáveis:

- Autonomia operacional não equivale a aprovação implícita.
- `intervention_required = False` não implica `execution_authorized = True`.
- `proposal_valid = True` não implica `patch_integrated = True`.
- Relevância, descoberta e recomendações não concedem autoridade.
- Problemas técnicos corrigíveis com segurança dentro da política devem ser tratados autonomamente antes da escalada.

A execução local e a execução por API são destinos possíveis; nenhuma deve ser requisito obrigatório para utilizar as capacidades centrais de governança.

### Princípio 2 — O Cockpit registra decisões, não presume execução

O produto pode registrar o que descobriu, selecionou, autorizou, congelou e exportou.

Não deve afirmar que um agente leu ou utilizou determinado conteúdo sem evidência fornecida pelo ambiente de execução.

### Princípio 3 — Toda inclusão deve ser justificável

O usuário deve conseguir compreender por que determinado conhecimento foi considerado relevante e incluído.

A justificativa deve distinguir evidência observada, regra aplicada e inferência.

### Princípio 4 — Toda exclusão deve ser explicável

O produto deve preservar, quando disponível, os motivos pelos quais um item não foi incluído.

A explicação deve permitir compreender a decisão sem inventar impactos, riscos ou certezas.

### Princípio 5 — Ausência de evidência é informação

O Cockpit deve revelar quando não encontrou evidência suficiente.

Não encontrar uma informação nas fontes examinadas não significa que ela não exista.

O produto deve distinguir fontes não examinadas, indisponíveis, desatualizadas e situações em que não foi encontrada evidência.

### Princípio 6 — Integrações são substituíveis; governança é central

O Cockpit não deve depender de um agente ou modelo específico.

Integrações podem ampliar a conveniência, mas não devem determinar a identidade nem a autonomia do núcleo do produto.

### Princípio 7 — Toda explicação distingue fato, regra e hipótese

As explicações devem deixar claro:

- **Fato observado:** informação efetivamente encontrada ou registrada.
- **Regra aplicada:** critério utilizado para tomar uma decisão.
- **Hipótese ou inferência:** interpretação que ainda não possui comprovação suficiente.

O produto não deve apresentar inferências como fatos.

---

## 4. Mapa de hipóteses do produto

Todas as hipóteses abaixo começam com estado **não validado**. Sua inclusão neste documento não significa que sejam capacidades implementadas ou benefícios comprovados.

| ID | Hipótese | Evidência necessária |
|---|---|---|
| P1 | O contexto governado ajuda a pessoa a tomar decisões melhores sobre uma tarefa. | Comparação adequada entre experiências e avaliação da qualidade das decisões e dos resultados. O significado de "melhor decisão" deve ser definido em cada domínio experimental, considerando critérios observáveis e adequados à tarefa. Não existe uma definição universal presumida pelo produto. |
| P2 | As pessoas compreendem e consideram úteis as justificativas de inclusão, exclusão e autorização. | Observação de uso, compreensão das explicações, utilidade percebida das justificativas e capacidade de identificar quando uma justificativa está errada ou insuficiente. Compreensão e utilidade são avaliadas como resultados distintos. |
| P3 | O Cockpit descobre informações relevantes que a pessoa não teria selecionado espontaneamente. | Registro de itens inesperados, avaliação de relevância e decisão posterior do usuário. |
| P4 | O Cockpit ajuda a identificar lacunas de conhecimento antes da entrega do contexto. | Casos observáveis de lacunas identificadas e avaliação de sua utilidade. |
| P5 | As pessoas consideram útil registrar decisões sobre contexto para consulta e evolução. | Uso posterior do histórico, recuperação de decisões e percepção de utilidade. |
| P6 | Após uma experiência útil, a pessoa escolhe utilizar novamente o Cockpit em outra tarefa relevante. | Retorno espontâneo em novas tarefas e identificação dos motivos da escolha. |

### 4.1. Indicadores exploratórios

**Descoberta e surpresa**

Perguntas possíveis:

- Qual item selecionado você não teria incluído sozinho?
- Qual informação esperada não apareceu?
- O item inesperado foi considerado útil, removido, ignorado ou investigado?

A surpresa isolada não demonstra relevância.

**Compreensão**

Observar se a pessoa consegue explicar por que determinado item foi incluído, excluído ou autorizado.

**Lacunas**

Registrar o tipo de limitação encontrada e quais fontes foram efetivamente examinadas.

**Retorno**

Observar se a pessoa escolhe utilizar o Cockpit novamente quando aparece outra tarefa relevante, sem confundir intenção declarada com comportamento observado.

### 4.2. Separação dos experimentos

As hipóteses de produto P1–P6 não substituem nem renomeiam as hipóteses H1 e H2 já definidas no protocolo do Marco 5.

Este documento não altera os identificadores H1/H2, os critérios nem os limiares do Marco 5. A unidade experimental e o pareamento permanecem sujeitos à formalização no protocolo, antes de qualquer avaliação que dependa deles.

Usabilidade, descoberta, recorrência e conveniência da automação podem ser investigadas separadamente.

Um piloto exploratório manual pode fornecer evidências sobre compreensão e uso, mas não deve ser apresentado automaticamente como prova de melhoria no resultado de uma tarefa.

---

## 5. Limites e decisões de escopo

### 5.1. O que permanece central

- Descoberta de conhecimento relevante para uma tarefa.
- Organização e compreensão das relações entre informações.
- Justificativas de inclusão e exclusão.
- Identificação de lacunas e limites de evidência.
- Seleção e autorização humana.
- Integridade e rastreabilidade dos pacotes.
- Histórico de decisões e evolução do contexto.
- Portabilidade entre agentes e modelos.

A aprovação humana de pacotes pertence à direção atual do produto. Formas mais granulares de autorização, incluindo recursos de skills no nível N3, permanecem sujeitas às decisões técnicas e arquiteturais ainda abertas no ADR-018.

### 5.2. O que não deve ser antecipado

As seguintes possibilidades não constituem escopo aprovado:

- Orquestração multiagente.
- Dependência de Antigravity ou de outro framework.
- Integrações obrigatórias com MCP ou IDEs.
- Automação de execução de tarefas.
- Governança genérica de todas as decisões humanas.
- Expansão imediata para auditoria, compliance ou gestão corporativa do conhecimento.
- Novas estruturas de banco de dados sem lacuna demonstrada.
- Novas entidades ou telas apenas para representar conceitos interessantes.

Essas possibilidades poderão ser reconsideradas quando houver evidência de necessidade e benefício.

### 5.3. Independência de execução

O núcleo de governança deve continuar útil sem exigir uma API paga.

Execução local e execução por API são possibilidades de destino, não responsabilidades que definem o núcleo.

O experimento inicial com Ollama e Qwen é uma condição experimental, não uma dependência arquitetural do produto.

A integração automática somente deve ser considerada quando seu benefício operacional justificar a complexidade e a nova fronteira de confiança.

### 5.4. Sinais de valor e sinais de alerta

Esta seção apresenta observações exploratórias, sem métricas nem limiares arbitrários. Não constituem critérios automáticos de sucesso ou fracasso, apenas sinais que podem orientar investigações.

**Sinais de valor:**
- A pessoa consegue tomar decisões mais conscientes sobre o contexto.
- Compreende as razões de inclusão e exclusão.
- Identifica informações inesperadas ou lacunas relevantes.
- Consegue recuperar decisões anteriores quando necessário.
- Escolhe retornar diante de outra tarefa relevante.

**Sinais de alerta:**
- As justificativas são ignoradas ou não compreendidas.
- A pessoa utiliza apenas o pacote exportado, sem perceber valor no processo de decisão.
- As informações descobertas não são consideradas relevantes.
- O histórico não ajuda a recuperar decisões.
- A experiência introduz complexidade sem benefício percebido.

---

## 6. Critérios para evolução do produto

Uma nova capacidade ou expansão deve responder:

1. Qual problema concreto do usuário pretende resolver?
2. Qual hipótese de produto está relacionada?
3. Que evidência demonstra que o problema existe?
4. Como a utilidade será observada ou medida?
5. Qual complexidade, risco ou custo será introduzido?
6. A capacidade preserva a governança independente de agentes e modelos?
7. Existe uma forma mais simples de validar a hipótese antes de implementar?

A ausência de evidência suficiente deve permitir adiar uma decisão.

Uma proposta interessante não é, por si só, justificativa para ampliar o escopo.

---

## 7. Classificação do conhecimento sobre o produto

Toda documentação estratégica e avaliação futura deve distinguir cinco estados:

| Estado | Significado |
|---|---|
| Decidido | Direção escolhida conscientemente. |
| Implementado | Existe no produto e pode ser demonstrado no código ou na experiência. |
| Validado | Existe evidência empírica suficiente para sustentar uma afirmação delimitada. |
| Hipótese | Afirmação que ainda precisa ser testada. |
| Proposta | Sugestão em discussão, ainda sem aprovação. |

Essas classificações representam dimensões distintas e não são mutuamente exclusivas. Um mesmo tema pode receber mais de uma classificação, conforme seu estágio de decisão, implementação e validação.

Uma capacidade pode estar implementada sem estar validada como geradora de valor.

Uma decisão estratégica pode estar tomada sem que sua implementação tenha começado.

Uma proposta pode ser tecnicamente interessante sem ter sido aprovada.

---

## 8. Relação com os documentos técnicos e experimentais

Este documento organiza a identidade, os princípios e as hipóteses do produto.

Ele não substitui nem altera:

- ADRs e decisões arquiteturais.
- Contratos de implementação e testes.
- O protocolo do Marco 5.
- Critérios de segurança, integridade e autorização.
- Evidências técnicas ou resultados experimentais.

Em particular:

- As decisões abertas do ADR-018 continuam abertas até aprovação explícita.
- Recomendações como O1, R1 e V1 permanecem propostas enquanto não forem deliberadas.
- Os limiares e identificadores H1/H2 do Marco 5 permanecem preservados.
- Este documento não autoriza alterações de código, banco de dados, ADRs ou protocolos.

---

## 9. Direção de evolução

A sequência estratégica recomendada é:

1. Demonstrar valor em uma tarefa real por meio de um piloto manual.
2. Observar compreensão, descoberta, justificativas e limitações da experiência.
3. Investigar se o usuário considera a experiência suficientemente útil para retornar.
4. Resolver as decisões técnicas necessárias, mantendo seus próprios critérios de aprovação.
5. Implementar capacidades autorizadas e verificar seu funcionamento.
6. Avaliar os resultados conforme protocolos previamente definidos.
7. Considerar novas integrações e expansões somente quando houver justificativa observável.

A ambição do produto deve permanecer maior do que a implementação atual, mas sua expansão deve ser orientada por evidências.

---

## 10. Declaração final

O Cockpit não existe simplesmente para entregar mais contexto a uma IA.

Ele existe para tornar compreensível e governável a decisão sobre qual conhecimento deve orientar uma tarefa.

Seu valor deverá aparecer na qualidade da experiência de descoberta e decisão, na clareza das justificativas, na preservação das autorizações e na utilidade percebida ao longo de diferentes tarefas.

**O Cockpit deve ser o lugar em que uma pessoa consegue compreender e decidir qual conhecimento autorizar para orientar uma IA em uma tarefa — e ter razões concretas para voltar quando surgir a próxima tarefa.**

Essa declaração orienta a evolução do produto, mas não antecipa resultados que ainda precisam ser demonstrados.
