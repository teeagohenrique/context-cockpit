# COCKPIT DE CONTEXTO

## Visão e Identidade do Produto

**Versão:** 2.0  
**Data:** 21 de dezembro de 2026  
**Status:** Nova versão de referência — substitui a versão 1.0

---

## 1. O que é o Cockpit

O Cockpit é um ambiente pessoal de inteligência e engenharia autônoma, orientado a projetos, que compreende o estado de cada projeto, preserva seu conhecimento, identifica suas necessidades, planeja sua evolução, coordena agentes especializados, governa suas ações e verifica seus resultados.

Seu propósito é permitir que uma pessoa transforme intenções e objetivos em projetos reais, utilizando agentes para realizar o trabalho de engenharia sem precisar coordenar manualmente cada tarefa, ferramenta, especialização ou etapa de desenvolvimento.

O Cockpit não é apenas uma ferramenta para preparar prompts, organizar contexto ou executar agentes.

É o ambiente que conecta a intenção humana à evolução efetiva dos projetos.

O humano define a direção e os limites. O projeto fornece o contexto e orienta as necessidades. O Cockpit governa o processo. Os agentes realizam o trabalho.

## 2. A ideia central

O desenvolvimento de software com agentes ainda exige que as pessoas assumam uma grande parte do trabalho de coordenação:

- Explicar repetidamente o projeto.
- Preparar e distribuir contexto.
- Escolher agentes e ferramentas.
- Formular tarefas.
- Organizar a sequência de execução.
- Acompanhar o trabalho.
- Verificar alterações.
- Executar e interpretar testes.
- Revisar resultados.
- Corrigir falhas.
- Atualizar documentação.
- Preservar decisões e histórico.
- Determinar manualmente o próximo passo.

Isso limita o potencial dos agentes.

O problema não é apenas a capacidade de um agente executar uma tarefa. É a ausência de um ambiente que compreenda o projeto de maneira persistente, coordene o trabalho e governe sua execução ao longo do tempo.

O Cockpit existe para assumir essa responsabilidade.

Em vez de transformar o humano em gerente de agentes, o Cockpit deve permitir que ele se concentre naquilo que realmente precisa decidir: o que deseja construir, por que deseja construir e quais limites devem ser respeitados.

## 3. Estrela Norte

> Antes de gastar tokens, compreender o projeto, identificar o que precisa ser feito e governar como isso será executado — acompanhando cada mudança até que seu resultado seja comprovado.

A Estrela Norte representa três compromissos:

1. **Compreender antes de agir:** nenhuma execução deve depender de contexto presumido quando o estado real do projeto pode ser investigado.
2. **Governar antes de delegar:** toda execução deve respeitar objetivos, permissões, políticas e critérios verificáveis.
3. **Comprovar antes de concluir:** nenhuma declaração de um agente substitui a verificação independente do resultado.

## 4. Princípio operacional

> **Autonomia por padrão. Intervenção por exceção.**

O Cockpit deve assumir as decisões técnicas e operacionais que estiverem dentro dos objetivos, políticas e autorizações estabelecidos.

Não deve solicitar aprovação humana para cada escolha de implementação, ferramenta, agente, sequência de testes ou estratégia técnica quando puder resolver a questão com evidências e critérios existentes.

A intervenção humana deve ser reservada às situações que realmente exigem autoridade humana, como:

- Mudança de objetivos ou prioridades fundamentais.
- Ambiguidade relevante de negócio ou intenção.
- Alteração de princípios ou decisões humanas aprovadas.
- Ampliação de permissões e limites.
- Riscos relevantes não cobertos pelas políticas.
- Operações irreversíveis ou de alto impacto não autorizadas.
- Falhas que não possam ser recuperadas com segurança.

A autonomia não significa ausência de controle. Significa transferir a execução e as decisões operacionais para um sistema governado, preservando a autoridade humana.

## 5. A relação entre humano, projeto, Cockpit e agentes

A identidade do produto é expressa pela seguinte formulação:

> **Você dirige. O projeto orienta. O Cockpit governa. Os agentes desenvolvem.**

### O humano dirige

Define intenções, objetivos, prioridades e limites fundamentais.

Não precisa acompanhar cada operação nem decidir cada detalhe técnico.

Mantém a autoridade sobre decisões que alteram a direção do projeto, seus princípios, suas permissões e suas consequências relevantes.

### O projeto orienta

É o centro de compreensão e evolução.

Seu estado real, objetivos, arquitetura, decisões, evidências, histórico e necessidades determinam o contexto e orientam o trabalho.

O projeto não é apenas um conjunto de arquivos: é uma realidade técnica e evolutiva que precisa ser continuamente compreendida.

### O Cockpit governa

É o plano de controle e inteligência do desenvolvimento.

Compreende o projeto, identifica necessidades, planeja, distribui missões, seleciona agentes, aplica políticas, acompanha recursos, controla a execução, verifica resultados e consolida conhecimento.

Também determina quando prosseguir, quando aguardar e quando o objetivo foi alcançado.

### Os agentes desenvolvem

São executores especializados.

Podem analisar, projetar, programar, testar, revisar, documentar e corrigir.

São recursos substituíveis e não autoridades sobre o projeto, suas políticas ou suas decisões humanas.

## 6. As seis capacidades fundamentais

O Cockpit reúne seis capacidades integradas.

### 6.1. Inteligência de Projeto

Compreender o projeto continuamente.

Inclui:

- Estrutura e tecnologias.
- Código e arquitetura.
- Dependências e relações.
- Objetivos e requisitos.
- Decisões e restrições.
- Testes e resultados.
- Histórico e alterações.
- Riscos, lacunas e pendências.
- Impactos de mudanças.

O Cockpit deve distinguir o que foi observado, o que foi verificado e o que permanece como hipótese.

### 6.2. Memória de Engenharia

Preservar o conhecimento acumulado.

Inclui fatos, hipóteses, recomendações, decisões, evidências, experiências, problemas recorrentes e lições aprendidas.

A memória deve possuir origem e rastreabilidade.

Conhecimento desatualizado precisa ser identificado e revalidado, sem invalidar indiscriminadamente tudo o que foi aprendido.

### 6.3. Planejamento e Missões

Transformar objetivos em trabalho organizado e verificável.

O Cockpit deve conseguir decompor uma intenção em múltiplas missões, determinar dependências, estabelecer critérios de aceitação e conduzir sua execução até o objetivo ser alcançado.

O usuário não deve precisar formular e disparar manualmente cada missão.

### 6.4. Governança Operacional

Estabelecer e impor as regras que controlam a atuação dos agentes.

Inclui:

- Permissões e limites.
- Políticas de execução.
- Escopo de leitura e escrita.
- Recursos autorizados.
- Isolamento.
- Critérios de segurança e qualidade.
- Interrupção e recuperação.
- Regras de integração e publicação.
- Auditoria e rastreabilidade.

A governança deve permitir autorizações antecipadas e reutilizáveis, evitando aprovações repetitivas.

### 6.5. Execução e Verificação

Coordenar agentes e ambientes de execução.

Inclui:

- Seleção de agentes e especializações.
- Harnesses e adaptadores.
- Controle de processos.
- Isolamento proporcional ao risco.
- Monitoramento de recursos.
- Testes e revisões.
- Tratamento de falhas.
- Interrupção efetiva.
- Coleta de evidências.
- Verificação independente.

O Cockpit não considera uma missão concluída apenas porque um agente declarou que terminou.

### 6.6. Criação e Evolução de Projetos

Permitir criar projetos novos e incorporar projetos existentes.

O usuário deve poder apresentar uma intenção e receber ajuda do Cockpit para estruturar o projeto, compreender requisitos, escolher tecnologias, estabelecer regras e iniciar o desenvolvimento.

O mesmo ambiente deve acompanhar o projeto ao longo de sua evolução.

## 7. O princípio de desenvolvimento contínuo

O Cockpit não deve funcionar apenas como um executor de tarefas isoladas.

Deve conduzir ciclos de desenvolvimento orientados por objetivos.

O funcionamento esperado é:

**Compreender → Identificar necessidades → Planejar → Governar → Executar → Verificar → Consolidar → Reavaliar.**

Após cada ciclo, o Cockpit avalia se existe trabalho necessário para alcançar o objetivo.

Se existir, prossegue dentro das autorizações vigentes.

Se não existir, reconhece que o projeto está em um estado satisfatório para aquele objetivo e encerra o ciclo.

Não deve inventar tarefas para manter agentes ocupados.

Não deve confundir melhorias opcionais com requisitos obrigatórios.

Não deve transformar recomendações em decisões aprovadas automaticamente.

## 8. Confiança e autoridade

O Cockpit deve ser autônomo sem depender da confiança cega em agentes.

A confiança deve vir da combinação de:

- Políticas determinísticas.
- Limites tecnicamente impostos.
- Evidências rastreáveis.
- Verificações independentes.
- Critérios de aceitação.
- Controle de estados.
- Registro de operações.
- Recuperação segura.
- Autoridade humana preservada.

Nenhum agente pode alterar suas próprias permissões, modificar políticas ou declarar unilateralmente o sucesso de uma missão.

O Cockpit deve governar os agentes mesmo quando suas respostas forem incorretas, incompletas ou incompatíveis com o objetivo.

## 9. Experiência desejada

O usuário deve poder abrir o Cockpit, selecionar um projeto e expressar o que deseja alcançar.

A partir daí, o Cockpit assume a condução operacional.

A experiência deve oferecer:

- Conversação orientada a objetivos.
- Compreensão persistente dos projetos.
- Planejamento e acompanhamento de missões.
- Visibilidade do trabalho dos agentes.
- Monitoramento de recursos e consumo.
- Logs, alterações e evidências.
- Notificações de exceções.
- Interrupção e suspensão efetivas.
- Revisão dos resultados.
- Aprovação das operações que exigem autoridade humana.

O usuário deve poder acompanhar o trabalho sem precisar administrá-lo.

A experiência deve ser integrada, simples, responsiva e utilizável tanto no desktop quanto no celular.

## 10. O que o Cockpit não é

O Cockpit não deve ser confundido com:

- Um simples gerador de prompts.
- Um painel que apenas exibe agentes.
- Um despachante de tarefas sem compreensão do projeto.
- Um repositório de documentos sem inteligência operacional.
- Um executor que confia cegamente nas respostas dos agentes.
- Uma plataforma que exige aprovação humana para cada operação.
- Um sistema que toma decisões humanas por conta própria.
- Uma ferramenta dependente de um único modelo, agente ou fornecedor.

Seu valor não está em possuir um agente específico.

Está em compreender, preservar e governar o conhecimento e a evolução dos projetos, utilizando os melhores recursos disponíveis dentro das políticas estabelecidas.

## 11. Princípios permanentes

1. O projeto é o centro; agentes e ferramentas são recursos.
2. Compreender antes de executar.
3. Autonomia por padrão; intervenção por exceção.
4. Autorizações antecipadas devem substituir aprovações repetitivas.
5. A governança deve ser determinística e tecnicamente imposta.
6. Agentes não possuem autoridade sobre as próprias permissões.
7. Evidências são necessárias para comprovar resultados.
8. Hipóteses não são fatos.
9. Decisões humanas aprovadas não podem ser revogadas automaticamente.
10. Conhecimento deve ser rastreável e revalidável.
11. Recuperação deve ocorrer dentro de limites seguros.
12. O Cockpit deve reconhecer quando não há trabalho necessário para o objetivo avaliado.
13. O humano deve controlar a direção, não microgerenciar a execução.
14. A arquitetura deve permitir substituir agentes, modelos, ferramentas e harnesses.
15. A experiência pessoal, local-first e prática deve ser prioridade; serviços externos podem ser usados quando autorizados, mas não são dependência obrigatória da identidade do produto.

## 11A. Arquitetura Conceitual Consolidada (Pós-Etapa G)

- **Arco transversal:** *Intenção → Conhecimento e Epistemologia → Decisão → Autorização → Execução → Evidência e Resultado*, sustentado pelo **SQLite local-first** (`BEGIN IMMEDIATE`, `PRAGMA user_version = 21`) como infraestrutura central de continuidade, memória e governança a custo operacional zero em `LOCAL_ONLY`. Cada etapa possui significado próprio e nenhuma implica automaticamente a seguinte: intenção não concede autoridade; conhecimento não aprova decisões; decisão não concede autorização; autorização não comprova execução; execução não comprova resultado.
- **Cinco papéis e cinco invariantes:** separa `Control Plane`, `Agent Gateway`, `Harness/Agent`, `Execution Runtime` e `Human Operator`, preservando os invariantes (`intervention_required=False != execution_authorized=True`, `proposal_valid=True != patch_integrated=True`, descoberta não concede autoridade, autonomia não concede permissão irrestrita, proposta válida não aprova execução), *autocorreção antes da escalada* e **autoaperfeiçoamento ≠ autogovernança**.
- **Epistemologia, Memória Governada e Modelo Vivo:** distingue formalmente fato observado, inferência, hipótese, norma, decisão aprovada e evidência. Conceitualmente, a **Memória Governada** é o núcleo versionado do conhecimento e o **Modelo Vivo** é uma projeção do estado do projeto (não uma fonte primária autônoma).
- **Modos de apresentação na UI (Etapa 7.0, planejada):** **Modo Normal** (nomenclatura técnica) e **Modo Fantasia (*Reino da Inteligência*)** compartilham **100% o mesmo backend neutro**, APIs e banco SQLite.
- **Horizonte experimental/condicional (não implementado):** grafos mínimos em SQLite (grafo nunca determina verdade nem concede permissão), especialização progressiva estilo **Swarm**, segundo Harness externo, RAG e provedores cloud adicionais atrás da barreira da Etapa 6.3.

## 12. Definição oficial resumida

O Cockpit é um ambiente pessoal de inteligência e engenharia autônoma que compreende projetos, preserva seu conhecimento, identifica necessidades, planeja sua evolução, coordena agentes especializados, governa suas ações e verifica seus resultados.

Seu propósito é permitir que o humano dirija seus projetos sem precisar gerenciar cada tarefa, agente ou decisão técnica.

**Você dirige. O projeto orienta. O Cockpit governa. Os agentes desenvolvem.**
