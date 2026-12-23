# COCKPIT DE CONTEXTO

## Direcionamento Estratégico e Evolução do Produto

**Versão:** 2.0  
**Data:** 21 de dezembro de 2026  
**Status:** Nova versão de referência — substitui a versão 1.0

---

## 1. Objetivo deste documento

Este documento estabelece como o Cockpit deve ser concebido, organizado e desenvolvido para concretizar sua visão de ambiente pessoal de inteligência e engenharia autônoma (`docs/VISION.md`).

A prioridade não é simplesmente ampliar as funcionalidades existentes.

É construir um sistema capaz de compreender projetos, identificar necessidades, planejar seu desenvolvimento, coordenar agentes, governar operações e verificar resultados com o mínimo possível de intervenção humana.

A arquitetura deve ser avaliada pela capacidade de tornar esse comportamento real, seguro e sustentável.

## 2. Diretriz estratégica central

> **Autonomia por padrão. Intervenção por exceção.**

O Cockpit deve receber objetivos humanos e assumir a responsabilidade operacional por sua execução.

O humano não deve precisar:

- Escolher agentes para cada tarefa.
- Formular manualmente todas as missões.
- Definir cada sequência técnica.
- Preparar repetidamente o contexto.
- Coordenar transferências entre agentes.
- Aprovar operações já cobertas por políticas.
- Acompanhar cada comando.
- Decidir como recuperar falhas técnicas comuns.

O Cockpit deve resolver essas questões autonomamente quando estiverem dentro dos limites autorizados.

A intervenção humana deve ser solicitada quando houver necessidade real de autoridade, esclarecimento ou ampliação de permissões.

**A governança deve reduzir a necessidade de supervisão operacional, e não criar mais etapas de aprovação.**

## 3. Modelo de responsabilidades

### 3.1. Humano — direção e autoridade

Responsabilidades:

- Definir objetivos.
- Estabelecer prioridades.
- Definir políticas e limites fundamentais.
- Aprovar mudanças que alterem princípios ou decisões humanas.
- Resolver ambiguidades que dependam de julgamento humano.
- Autorizar operações de alto impacto não previamente cobertas.
- Manter autoridade sobre integração e publicação conforme as políticas.

O humano não é o coordenador cotidiano dos agentes.

### 3.2. Cockpit — inteligência e governança

Responsabilidades:

- Compreender o projeto.
- Identificar necessidades reais.
- Avaliar impactos e riscos.
- Planejar e replanejar.
- Criar e encadear missões.
- Selecionar especializações.
- Distribuir trabalho.
- Aplicar políticas.
- Controlar recursos.
- Acompanhar execuções.
- Tratar falhas recuperáveis.
- Verificar resultados.
- Consolidar conhecimento.
- Determinar próximos passos.
- Reconhecer quando o objetivo foi alcançado.

### 3.3. Agentes — execução especializada

Responsabilidades:

- Analisar.
- Projetar.
- Implementar.
- Testar.
- Revisar.
- Documentar.
- Corrigir.
- Investigar problemas.
- Apresentar resultados e evidências.

Os agentes são executores probabilísticos e substituíveis. Não são autoridades de governança.

### 3.4. Harness — imposição operacional

Responsabilidades:

- Executar agentes e processos.
- Aplicar limites técnicos.
- Controlar comandos.
- Isolar ambientes.
- Impor escopo de leitura e escrita quando possível.
- Capturar eventos e resultados.
- Controlar processos e recursos.
- Implementar pausa, interrupção e cancelamento.
- Fornecer evidências verificáveis de execução.

O Cockpit governa; o Harness aplica tecnicamente as restrições do ambiente de execução.

## 4. Princípios arquiteturais

### 4.1. Projeto como centro

O estado compreendido do projeto deve ser a referência principal para planejamento e execução.

Agentes, modelos, CLIs, ferramentas e harnesses são recursos substituíveis.

O Cockpit não deve depender da memória individual de um agente para compreender um projeto.

### 4.2. Determinismo na governança

Modelos e agentes são probabilísticos.

Políticas, permissões, estados, limites, critérios de aceitação e transições de governança devem ser determinísticos.

A IA pode interpretar, propor e recomendar.

O Cockpit deve validar e impor o que foi autorizado.

### 4.3. Autonomia por políticas antecipadas

Autorizações devem ser definidas de maneira reutilizável.

Operações recorrentes dentro de políticas aprovadas não devem gerar solicitações repetitivas.

Uma política pode autorizar categorias de trabalho, ferramentas, escopos e limites, mantendo bloqueios explícitos para operações não autorizadas.

### 4.4. Evidência antes de conclusão

A conclusão de uma missão deve depender de critérios e evidências.

Uma resposta textual de agente não constitui prova suficiente.

### 4.5. Recuperação limitada

O Cockpit deve conseguir reagir a falhas e tentar abordagens alternativas dentro de limites preestabelecidos.

Não deve repetir indefinidamente operações, consumir recursos sem controle ou ampliar permissões para superar bloqueios.

### 4.6. Evolução incremental sem limitar a visão

A implementação deve entregar capacidades progressivamente.

Entretanto, a arquitetura não deve ser artificialmente limitada pelo código existente ou por decisões anteriores que já não atendam ao objetivo.

Componentes devem ser preservados quando forem úteis, reformulados quando necessário e substituídos quando houver justificativa técnica.

## 5. Arquitetura conceitual: seis capacidades integradas

As seis capacidades abaixo representam responsabilidades arquiteturais. Não exigem seis aplicações ou serviços independentes.

### 5.1. Inteligência de Projeto e Modelo Vivo

O Modelo Vivo representa o estado compreendido e evolutivo de cada projeto.

Deve integrar três dimensões:

**Camada factual**

- Arquivos e artefatos.
- Estrutura.
- Tecnologias e dependências.
- Relações entre componentes.
- Histórico Git.
- Testes e resultados.
- Estado de execução.
- Evidências verificáveis.

**Camada de intenção e governança**

- Objetivos.
- Requisitos.
- Restrições.
- Decisões.
- Políticas.
- Critérios de aceitação.
- Prioridades.

**Camada evolutiva**

- Missões.
- Alterações.
- Resultados.
- Hipóteses.
- Revisões.
- Experiências.
- Lições aprendidas.
- Pendências.
- Próximas necessidades.

#### Sinais acionáveis do projeto

O Modelo Vivo deve permitir identificar:

- Trabalho necessário.
- Implementação incompleta.
- Regressão.
- Dependência desatualizada.
- Decisão pendente.
- Evidência insuficiente.
- Risco relevante.
- Informação que precisa de revalidação.
- Objetivo alcançado.
- Ausência de trabalho necessário para o objetivo e escopo avaliados.

Cada sinal deve apresentar origem, justificativa, impacto e estado de validação.

Não criar missões automaticamente a partir de toda observação ou recomendação.

O Cockpit deve distinguir saúde geral do projeto, necessidades identificadas, cumprimento do objetivo e ausência de trabalho pendente para aquele objetivo.

#### Inteligência progressiva

A compreensão deve começar com mecanismos determinísticos:

- Estrutura de diretórios.
- Manifestos.
- Hashes.
- Git.
- Análise sintática.
- Referências e dependências.
- Testes.
- Resultados observáveis.

A interpretação semântica por IA deve complementar essa base, com hipóteses identificadas como tais.

A profundidade da análise deve crescer conforme a necessidade, sem exigir um grafo universal de linguagens desde o início.

### 5.2. Memória de Engenharia

A memória deve preservar o conhecimento necessário para que o projeto evolua sem perder decisões e experiências.

Separar claramente:

- Fato verificado.
- Hipótese.
- Recomendação.
- Decisão.
- Evidência.
- Lição aprendida.
- Informação desatualizada.

Cada registro relevante deve manter origem, referências, data, estado de verificação e vínculos com evidências.

#### Memória de experiência

O Cockpit deve aprender com:

- Falhas de execução.
- Problemas recorrentes.
- Regressões.
- Correções.
- Decisões que evitaram problemas.
- Estratégias de desenvolvimento que funcionaram.
- Estratégias que falharam.

Uma falha transitória de ambiente não deve ser transformada automaticamente em uma lição permanente.

Lições precisam de contexto, causa, correção, evidência e aplicabilidade.

A memória não pode modificar decisões humanas aprovadas.

### 5.3. Planejamento e Missões

O planejamento transforma objetivos em ciclos de trabalho executáveis.

O Cockpit deve produzir planos dinâmicos, com missões encadeadas, dependências, prioridades e critérios verificáveis.

#### MissionEnvelope

Cada missão deve possuir um contrato formal com:

- Identificador.
- Projeto.
- Objetivo.
- Estado de referência.
- Contexto autorizado.
- Hashes e referências relevantes.
- Decisões e políticas aplicáveis.
- Escopo de leitura.
- Escopo de escrita.
- Comandos autorizados.
- Limites de recursos.
- Critérios de aceitação.
- Verificações obrigatórias.
- Evidências esperadas.
- Condições de interrupção.
- Regras de recuperação.
- Política de execução.

O `MissionEnvelope` é imutável após autorizado e não pode ser apenas um prompt ou objeto informativo.

Se o replanejamento exigir alterar escopo, critérios ou permissões, deve gerar uma nova versão ou missão, revalidar políticas e preservar o histórico.

O Harness deve impor os limites tecnicamente sempre que possível e declarar explicitamente o que não consegue garantir.

#### Planejamento autônomo

Um objetivo pode originar várias missões.

O Cockpit determina:

- Quais missões são necessárias.
- Quais dependem de outras.
- Quais podem ser executadas independentemente.
- Quais especializações são necessárias.
- Quando replanejar.
- Quando continuar.
- Quando encerrar.

O usuário não deve precisar disparar cada missão manualmente.

### 5.4. Governança Operacional

A governança é a camada responsável por autorizar, limitar, acompanhar e validar as operações.

Deve cobrir categorias como:

- Análise.
- Planejamento.
- Escrita.
- Verificação.
- Integração.
- Governança.

#### Políticas

Cada política deve definir, conforme o contexto:

- Ações permitidas.
- Ações condicionadas.
- Ações proibidas.
- Escopos autorizados.
- Ferramentas e recursos.
- Limites de consumo.
- Condições de segurança.
- Critérios de verificação.
- Regras de interrupção.
- Requisitos de aprovação.

A política pode representar:

- Autorização automática dentro de limites.
- Necessidade de aprovação humana.
- Proibição explícita.

As políticas devem ser versionadas, rastreáveis e protegidas contra alterações pelos agentes.

#### Matriz de autoridade

| Situação | Responsável |
| :--- | :--- |
| Escolha de abordagem técnica reversível | Cockpit |
| Seleção de agente e especialização | Cockpit |
| Organização de missões | Cockpit |
| Escolha de ferramentas autorizadas | Cockpit |
| Testes e correções dentro do escopo | Cockpit e agentes |
| Recuperação limitada de falhas | Cockpit |
| Mudança de objetivo humano | Humano |
| Alteração de princípios aprovados | Humano |
| Ampliação de permissões | Autoridade definida pela política, normalmente humano |
| Ambiguidade relevante de negócio | Humano |
| Operação irreversível não autorizada | Humano |
| Conclusão da missão | Cockpit, após verificação |
| Integração, commit, push e publicação | Conforme política e autorização inequívoca (nunca presumida) |

Não escalar decisões técnicas apenas porque existem alternativas.

O Cockpit deve escolher, justificar e registrar a alternativa mais adequada quando estiver dentro de sua autoridade.

#### Máquina de estados

Estados possíveis:

- `TRIAGE`
- `PLANNING`
- `EXECUTION`
- `VERIFICATION`
- `WAITING_HUMAN`
- `CONSOLIDATION`
- `BLOCKED`
- `INTERRUPTED`
- `FAILED`
- `CANCELLED`
- `COMPLETED`

As transições devem ser controladas pelo Cockpit.

`WAITING_HUMAN` deve representar uma exceção legítima, não uma aprovação obrigatória entre etapas.

Situações críticas de segurança ou integridade do ambiente (violação de isolamento, vazamento potencial de credenciais, perda de integridade do ambiente, falha da governança ou impossibilidade de comprovar término de processo) devem acionar bloqueio preventivo (`BLOCKED`), nunca ser ignoradas em nome da autonomia.

#### Resistência a agentes

Nenhum agente pode:

- Alterar suas permissões.
- Modificar políticas.
- Ampliar escopo.
- Aprovar a própria execução.
- Declarar unilateralmente uma missão concluída.
- Transformar hipóteses em decisões humanas.

O Harness deve impor essas restrições tecnicamente.

### 5.5. Execução, Harness e Verificação

O Cockpit precisa de uma camada de execução que permita utilizar agentes e ferramentas sem depender de um fornecedor específico.

#### Contrato de execução

Antes de escolher um Harness, definir o contrato mínimo de integração:

- Iniciar e encerrar execuções.
- Informar identidade e estado.
- Aplicar contexto e permissões.
- Autorizar comandos.
- Impor escopo de escrita.
- Coletar eventos.
- Comunicar dúvidas estruturadas.
- Pausar e interromper.
- Capturar resultados.
- Coletar métricas.
- Comprovar término.
- Permitir recuperação controlada.

A arquitetura deve aceitar Harness externo, próprio ou híbrido.

A escolha concreta deve decorrer de evidências e compatibilidade com esse contrato.

#### Isolamento

O isolamento deve ser proporcional ao risco da missão.

Considerar:

- Git worktrees.
- Diretórios temporários.
- Bancos isolados ou cópias controladas.
- Processos identificados.
- Portas específicas.
- Variáveis de ambiente controladas.
- Credenciais limitadas.
- Acesso externo condicionado.
- Proteção de segredos.

Um worktree isola código, mas não isola automaticamente bancos, processos, portas, segredos ou serviços externos.

#### Verificação

A verificação pode incluir:

- Testes automatizados.
- Lint.
- Type checking.
- Análise de segurança.
- Integridade do diff.
- Conformidade com `allowed_paths`.
- Critérios de aceitação.
- Revisão independente conforme o risco.

A evidência de sucesso deve estar vinculada ao estado específico do código e ao ambiente em que foi verificado.

#### Interrupção efetiva

Interromper não pode ser apenas alterar um indicador visual.

O Harness deve conseguir controlar os processos e impedir a continuidade de operações bloqueadas.

Distinguir com semântica técnica verdadeira:

- **Desconectar:** impedir novas comunicações ou execuções com o recurso.
- **Suspender:** pausar e preservar o estado quando o runtime permitir.
- **Interromper:** cancelar a execução atual; se não for possível comprovar término, bloquear novas operações e informar o estado real.
- **Bloquear:** impedir operações por regra de governança ou proteção preventiva.
- **Cancelar:** encerrar definitivamente uma missão impedindo retomada.

A interface nunca deve apresentar uma operação como interrompida, suspensa ou bloqueada sem confirmação correspondente do ambiente responsável.

### 5.6. Criação e Evolução de Projetos

O Cockpit deve suportar dois caminhos:

**Criar projeto novo**

O usuário descreve sua intenção.

O Cockpit ajuda a compreender o objetivo, identificar requisitos, propor tecnologias, organizar a estrutura inicial, definir critérios e iniciar o desenvolvimento.

**Incorporar projeto existente**

O Cockpit analisa o repositório, identifica tecnologias, estrutura, dependências, decisões, testes, documentação e estado atual.

Nos dois casos, deve construir o Modelo Vivo e iniciar o acompanhamento governado.

Perfis reutilizáveis de tecnologia podem acelerar o processo, mas não devem impor estruturas rígidas.

Decisões específicas de um projeto não devem ser copiadas automaticamente para outro.

## 6. Ciclo operacional completo

O ciclo principal do Cockpit deve ser:

### Etapa 1 — Intenção

O humano apresenta o objetivo.

### Etapa 2 — Compreensão

O Cockpit consulta o Modelo Vivo e investiga o estado real.

### Etapa 3 — Diagnóstico

Identifica necessidades, lacunas, dependências, riscos e informações desatualizadas.

### Etapa 4 — Planejamento

Define as missões, dependências, critérios e estratégias.

### Etapa 5 — Governança

Aplica políticas, verifica permissões e prepara os limites de execução.

### Etapa 6 — Preparação

Seleciona agentes, especializações, Harness e ambiente.

### Etapa 7 — Execução

Agentes realizam o trabalho sob controle do Cockpit.

### Etapa 8 — Tratamento de exceções

O Cockpit resolve problemas recuperáveis dentro dos limites.

Quando uma decisão humana for indispensável, bloqueia a parte dependente e solicita intervenção estruturada.

### Etapa 9 — Verificação

Confirma resultados com evidências independentes.

### Etapa 10 — Consolidação

Atualiza o Modelo Vivo, revalida conhecimentos afetados e registra experiências.

### Etapa 11 — Reavaliação

Determina se existe trabalho adicional necessário para alcançar o objetivo.

### Etapa 12 — Continuação ou encerramento

Prossegue autonomamente quando autorizado ou encerra quando o objetivo estiver comprovadamente alcançado.

## 7. Protocolo de ambiguidade e intervenção

Quando um agente encontrar uma dúvida que realmente dependa de decisão humana, deverá emitir um evento estruturado, por exemplo:

`clarification_required`

O evento deve conter:

- Identificador da missão.
- Categoria da dúvida.
- Pergunta objetiva.
- Contexto e evidências.
- Alternativas conhecidas.
- Consequências.
- Escopo bloqueado.
- Estado da execução.

O Cockpit deve controlar a transição para `WAITING_HUMAN`.

O Harness precisa efetivamente interromper as operações dependentes.

Não basta solicitar ao agente que aguarde.

O sistema não deve bloquear missões independentes que possam continuar com segurança.

## 8. Planejamento de recursos e capacidade

A arquitetura deve considerar uma máquina pessoal com 8 GB de RAM.

Isso é uma condição de projeto, não um limite para a ambição do produto.

O Resource Manager deve acompanhar:

- Memória disponível.
- Consumo por processo.
- Uso de CPU.
- Recursos de GPU, quando aplicável.
- Custo e consumo de modelos externos.
- Cotas e disponibilidade.
- Concorrência.
- Tempo de execução.

A estratégia inicial pode priorizar execução serial de missões pesadas.

A concorrência deve evoluir conforme medições e necessidades reais.

O roteamento entre recursos locais e externos deve considerar:

- Disponibilidade.
- Custo.
- Privacidade.
- Qualidade.
- Latência.
- Autorização.
- Limites de uso.

Não presumir que serviços externos oferecem disponibilidade ou cotas gratuitas ilimitadas.

Se não houver recurso autorizado, o sistema deve aguardar ou solicitar intervenção quando necessário, sem comprometer a estabilidade da máquina.

## 9. Arquitetura técnica de referência

A arquitetura deve começar como um núcleo modular local.

Tecnologias de referência:

- Backend Python.
- SQLite.
- API local.
- Frontend React e TypeScript.
- Git.
- Análise estática por linguagem.
- Adaptadores para agentes e modelos.
- Harness integrado ou externo.
- Persistência de eventos, logs e evidências.

Essas tecnologias são referências de implementação, não dogmas.

As fronteiras arquiteturais devem ser definidas pelos contratos e responsabilidades.

Evitar microsserviços prematuros.

Evitar dependência obrigatória de nuvem.

Evitar exigir banco vetorial ou LLM interno.

Não desenvolver um Harness completo do zero sem demonstrar sua necessidade.

## 10. Modelo de dados e rastreabilidade

Os registros do Cockpit devem manter relações entre:

- Projeto.
- Objetivo.
- Snapshot.
- Artefato.
- Fonte.
- Evidência.
- Conhecimento.
- Decisão.
- Política.
- Missão.
- Execução.
- Agente.
- Resultado.
- Lição aprendida.

Cada informação importante deve possuir origem identificável.

Hashes demonstram integridade de referências, mas não comprovam validade semântica.

Testes aprovados comprovam que determinados testes passaram em um estado e ambiente específicos, não que todo o sistema esteja livre de defeitos.

O sistema deve preservar essa distinção.

## 11. Deriva e revalidação seletiva

O Cockpit deve detectar mudanças no projeto e identificar quais informações podem ter sido afetadas.

Pontos de verificação:

- Ao abrir o projeto.
- Antes de iniciar uma missão.
- Após uma execução.
- Após integração autorizada.
- Quando houver alteração externa identificada.

A revalidação deve ser seletiva.

Uma alteração em determinado arquivo não deve invalidar todo o conhecimento do projeto.

Decisões humanas também não devem ser revogadas automaticamente porque um arquivo mudou.

O sistema deve distinguir a origem de uma decisão, as fontes de implementação e as evidências que sustentam sua validade.

## 12. Interface e experiência de uso

O Cockpit deve oferecer uma experiência única e integrada.

Áreas conceituais:

1. **Chat e Missões:** entrada de objetivos e acompanhamento da condução.
2. **Central de Operações:** execuções, agentes, processos, recursos e eventos.
3. **Revisão e Aprovação:** resultados, diffs, evidências, exceções e operações que exigem autoridade humana.
4. **Inteligência dos Projetos:** Modelo Vivo, diagnóstico, arquitetura, decisões e evolução.
5. **Agentes e Especializações:** recursos disponíveis, conexões, capacidades e estado.

A interface deve priorizar:

- Clareza.
- Poucas decisões.
- Visibilidade operacional.
- Evidências acessíveis.
- Interrupção confiável.
- Notificações úteis.
- Continuidade entre desktop e celular.

Uma aplicação responsiva e PWA pode ser investigada como direção de implementação.

Acesso remoto deve utilizar uma solução privada, com autenticação e segurança apropriadas. Não expor diretamente a API local à internet.

## 13. Preservação e evolução do patrimônio existente

O Cockpit já possui componentes, decisões, documentação, mecanismos de governança e dados acumulados.

Esse patrimônio deve ser avaliado antes de qualquer substituição.

Diretrizes:

- Preservar capacidades úteis.
- Reutilizar mecanismos comprovados.
- Corrigir fronteiras arquiteturais inadequadas.
- Substituir componentes que não atendam à visão.
- Preservar dados e histórico.
- Utilizar migrações incrementais quando adequadas.
- Evitar mudanças destrutivas sem justificativa e recuperação.
- Não manter estruturas apenas porque já foram implementadas.
- Não descartar alterações locais ou documentos de referência sem autorização explícita.
- Não executar operações Git de integração ou automatizar `push` apenas porque os testes passaram; autorização de integração, commit, push e publicação nunca deve ser presumida.

A arquitetura futura não deve ser prisioneira da arquitetura atual.

### Governança documental

A documentação deve separar:

- Visão e identidade (`docs/VISION.md`).
- Direcionamento estratégico (`docs/ROADMAP.md`).
- Decisões arquiteturais aprovadas (`docs/ADR/`).
- Contratos e especificações (`docs/architecture/CONTRACTS.md`, `docs/DOMAIN_MODEL.md`, `docs/PRODUCT_SPEC.md`).
- Documentação de implementação e fotografias históricas (`docs/architecture/FASE_0_AUDITORIA.md`).
- Registros históricos (`docs/VISION_ROADMAP_POST_M3.md`, `docs/PROPOSTA_MARCO_5.md`, `docs/PRINCIPIOS_HIPOTESES_PRODUTO.md`).

ADRs registram decisões técnicas aprovadas e suas justificativas.

A visão define identidade e princípios, mas não revoga automaticamente ADRs.

Conflitos devem ser identificados e resolvidos explicitamente, por decisão registrada.

## 14. Fases de evolução

As fases abaixo organizam a evolução do produto. Não devem se transformar em uma sequência burocrática de pré-requisitos rígidos.

### Fase 0 — Consolidação e fundação arquitetural

Objetivo: estabelecer a direção e compreender o patrimônio existente.

Entregas:

- Reconciliação documental.
- Auditoria arquitetural fundamentada.
- Contratos fundamentais.
- Fronteiras e responsabilidades.
- Critérios de governança.
- Identificação de lacunas e riscos.

### Fase 1 — Modelo Vivo e Inteligência de Projeto

Objetivo: compreender o estado real dos projetos.

Entregas:

- Snapshot estruturado.
- Ingestão de informações.
- Evidências e rastreabilidade.
- Estado de conhecimento.
- Detecção de deriva.
- Revalidação seletiva.
- Sinais acionáveis.
- Reconhecimento de ausência de trabalho necessário para o objetivo avaliado.

### Fase 2 — Memória e Planejamento Autônomo

Objetivo: transformar compreensão em desenvolvimento organizado.

Entregas:

- Memória de Engenharia.
- Experiências e lições.
- MissionEnvelope.
- Planejamento de múltiplas missões.
- Dependências e critérios.
- Replanejamento controlado.

### Fase 3 — Primeiro Ciclo de Execução Governada

Objetivo: realizar um ciclo real de desenvolvimento com agentes.

Entregas:

- Contrato de Harness.
- Adaptador inicial.
- Ambiente de execução.
- Isolamento proporcional.
- Escopo imposto.
- Testes.
- Verificação independente.
- Interrupção efetiva.
- Evidências e consolidação.

### Fase 4 — Autonomia Operacional

Objetivo: reduzir o microgerenciamento e permitir continuidade entre missões.

Entregas:

- Roteamento de agentes.
- Especializações dinâmicas.
- Recuperação limitada.
- Planejamento adaptativo.
- Políticas reutilizáveis.
- Gestão de recursos.
- Gestão por exceção.
- Continuidade de objetivos.

### Fase 5 — Criação de Projetos e Experiência Unificada

Objetivo: tornar o Cockpit o ambiente cotidiano de desenvolvimento.

Entregas:

- Bootstrap de projetos.
- Incorporação de repositórios.
- Perfis reutilizáveis.
- Interface integrada.
- Experiência responsiva.
- Acompanhamento móvel.
- Acesso remoto privado, quando validado.

### Fase 6 — Inteligência Avançada e Evolução Contínua

Objetivo: aprofundar a capacidade de compreender e orientar projetos.

Entregas possíveis:

- Análise de impacto mais profunda.
- Relações semânticas.
- Diagnóstico de maturidade.
- Recomendações contextuais.
- Identificação de riscos emergentes.
- Aprendizado com experiências.
- Melhorias de planejamento e roteamento.

As fases devem produzir valor utilizável desde o início. Não é necessário esperar a conclusão de toda a arquitetura para começar a desenvolver projetos com o Cockpit.

## 15. Critérios de sucesso do produto

A evolução deve ser avaliada pelo comportamento efetivamente entregue.

Indicadores importantes:

### Autonomia

- Quantas tarefas operacionais são realizadas sem intervenção humana.
- Quantas aprovações repetitivas foram eliminadas.
- Quantos objetivos podem ser conduzidos por múltiplas missões.

### Qualidade

- Taxa de sucesso dos objetivos.
- Regressões introduzidas.
- Falhas detectadas na revisão.
- Resultados comprovados por evidências.

### Governança

- Conformidade com políticas.
- Tentativas de ultrapassar escopo bloqueadas.
- Integridade de permissões.
- Efetividade de interrupção.
- Precisão das escaladas humanas.

### Eficiência

- Tempo total para alcançar objetivos.
- Consumo de recursos.
- Custo por objetivo.
- Recuperação de falhas.
- Redução do trabalho manual.

### Inteligência

- Precisão na identificação de necessidades.
- Qualidade dos sinais acionáveis.
- Relevância das recomendações.
- Capacidade de reconhecer objetivos cumpridos.
- Capacidade de evitar tarefas desnecessárias.

Uma arquitetura não deve ser considerada bem-sucedida apenas porque consegue executar agentes. Deve demonstrar que consegue conduzir objetivos com segurança, qualidade e pouca intervenção humana.

## 16. Diretrizes para decisões futuras

Toda decisão arquitetural deve ser avaliada por:

1. Contribuição para a autonomia operacional.
2. Fortalecimento da governança.
3. Redução de trabalho manual.
4. Capacidade de compreender projetos.
5. Rastreabilidade e verificabilidade.
6. Segurança e recuperação.
7. Simplicidade de uso.
8. Custo e consumo de recursos.
9. Reversibilidade.
10. Compatibilidade com a evolução futura.

Quando houver várias alternativas técnicas válidas, o responsável pela análise deve recomendar e selecionar a melhor, considerando esses critérios.

Não encaminhar ao humano decisões técnicas reversíveis que possam ser resolvidas com evidências e políticas existentes.

Não adotar tecnologias por popularidade ou antecipação.

Não manter componentes apenas por investimento anterior.

Não confundir uma hipótese arquitetural com uma decisão aprovada.

## 17. Definição do resultado pretendido

O Cockpit estará concretizando sua proposta quando eu puder:

1. Criar ou abrir um projeto.
2. Descrever o que desejo alcançar.
3. Permitir que o Cockpit compreenda o estado real.
4. Deixar que ele determine o trabalho necessário.
5. Deixar que coordene os agentes e execute as missões.
6. Acompanhar o trabalho sem microgerenciar.
7. Ser consultado somente quando houver uma exceção legítima.
8. Receber resultados verificados e rastreáveis.
9. Permitir que o Cockpit prossiga para as próximas etapas autorizadas.
10. Encerrar o objetivo quando seu cumprimento estiver comprovado.

Quero desenvolver projetos, não administrar agentes.

Quero controlar a direção, não cada operação.

Quero que o Cockpit assuma o trabalho de engenharia dentro de uma governança confiável.

## 18. Diretriz final

O Cockpit deve evoluir para ser o ambiente em que a intenção humana se transforma em desenvolvimento governado e verificável.

A inteligência compreende o projeto.

A memória preserva o conhecimento.

O planejamento determina o trabalho.

A governança estabelece os limites.

O Harness impõe as regras de execução.

Os agentes desenvolvem.

A verificação comprova.

A consolidação atualiza o projeto e orienta sua continuidade.

O humano permanece no comando sem precisar administrar cada detalhe.

**O objetivo não é construir um painel melhor para acompanhar agentes. É construir um ambiente no qual os agentes possam desenvolver projetos sob uma inteligência de engenharia e uma governança confiável.**

---

## 19. Matriz de maturidade — Estado de implementação documentado após a Etapa G (`PRAGMA user_version = 21`)

| Capacidade / Etapa | Estado atual | Evidência / Observação |
| --- | --- | --- |
| Núcleo SQLite (`BEGIN IMMEDIATE`, `user_version = 21`), Memória de Engenharia e Compilador Determinístico | **Implementado na `main`** | Infraestrutura local-first; métricas de testes são consultadas nos workflows atuais, não congeladas neste documento |
| Planejamento Controlado (`GoalPlan`), `MissionEnvelope` (append-only) e Isolamento/Integração de Workspace | **Implementado na `main`** | Fluxo governado em `l2_routes.py`, `l3_routes.py` e serviços L3 |
| Execution Runtime Windows (`AppContainer`, `win_acl`, Win32 Job Objects) | **Implementado na `main` (Windows-only)** | Plataformas não-Windows retornam HTTP `503` intencional na rota de execução |
| Governança N3 de Recursos e Skills | **Implementado na `main`** | `ADR-018`, validação por segmento/handle seguro e catálogo O1(a) |
| Snapshots de Evolução e Sinais Operacionais | **Implementado na `main`** | `evolution_routes.py` e views correspondentes |
| Entrega 5C — Validação Comparativa Local | **Pausado / Inconclusivo** | Pausado por limitação do ambiente local e ausência de resultados conclusivos |
| Etapa 6.2 — `Agent Gateway` neutro, sessão local efêmera, `AgentProposalService` e `repo_root_guard` (PR #19, PR #20) | **Implementado na `main`** | Fluxo `proposal_only`, `human_confirmation_evidence = None` na sessão local, detecção de junctions/reparse points no Windows |
| Etapa 6.3 — Governança de Egresso para Nuvem (PR #23, `user_version = 19`) | **Implementado na `main`** | Política *fail-closed* `LOCAL_ONLY` vs. `CLOUD_ALLOWLISTED`, exclusão física de `forbidden_paths`, Selo Real de uso único e auditoria append-only. **Risco residual documentado:** `OpenCodeAdapter` executa sem AppContainer nem bloqueio de rede em nível de SO (`opencode.json` `deny_all`, `_oc_work` vazio, `_build_minimal_env`, Win32 Job Object) |
| Etapa 6.4 (6.4A–D) — Observabilidade, Correlação e Métricas (PR #33) | **Implementado na `main`** | `proposal_attempts`, `run_skill_usages`, correlação `/propose` ↔ `/execute`, parser NDJSON *fail-closed*, `ObservabilitySummary` puro, `GET /observability`, sinais sem falso positivo e snapshots sem delta falso |
| Etapa G — Governed Access Layer e MCP read-only (PR #39, `user_version = 21`) | **Implementado na `main`** | Quatro tools MCP read-only, acesso a contexto governado e pacote aprovado/congelado, autenticação/autorização, auditoria append-only e controles de disclosure; MCP não concede autorização de execução |
| Fundação H0 — Autonomia Governada (`ADR-020`, `H0.0`, `H0.1`, `Etapa 3 Harness`, `H0.2a`, `H0.2b`) | **Implementado e integrado na `main`** | Contratos de mandato e revalidação contínua (`H0.1`), contenção AppContainer/ACL/Job Object e retry de cleanup (`H0.0`/`Etapa 3`), materialização positiva e `allowed_commands`/egress (`H0.2a`), e verificação independente em 2º AppContainer com snapshot pré-hasheado e `self_modified_oracle` (`H0.2b`). **Garantias, limites conhecidos e riscos residuais:** ver [H0_GARANTIAS_E_LIMITACOES.md](H0_GARANTIAS_E_LIMITACOES.md) |

---

## 20. Horizonte Pós-6.4 (Planejamento, Direção e Experimentação Condicional)

> **Regra de separação:** itens abaixo **não** estão implementados na `main`; distinguem explicitamente planejamento de produto, direção conceitual e experimentação condicionada a evidências, preservando *autoaperfeiçoamento ≠ autogovernança* e o arco *Intenção → Conhecimento/Epistemologia → Decisão → Autorização → Execução → Evidência/Resultado*.

| Etapa / Frente | Classificação | Escopo e Critério |
| --- | --- | --- |
| **Etapa 6.5 — Experimentação e Evolução Governada** | **Planejado** | Comparação controlada de estratégias, skills versionadas e prompts/parâmetros usando `ObservabilitySummary` e `EvolutionComparison`, sem alterar políticas automaticamente |
| **Etapa 6.6 — Eficiência e Destilação Determinística** | **Planejado** | Redução de custo/latência e transformação de padrões verificados em regras determinísticas locais (`0` tokens) |
| **Etapa 7.0 — Observatório Real e Laboratório Normal ↔ Fantasia** | **Planejado** | Interface unificada com **Modo Normal** (nomenclatura técnica) e **Modo Fantasia (*Reino da Inteligência*)** sobre 100% o mesmo backend técnico neutro; capturas de tela retornam após estabilização |
| **Grafo mínimo em SQLite (conhecimento e impacto)** | **Experimental / Condicional** | Descoberta de relações e impactos sobre SQLite (sem Neo4j); **grafo nunca determina verdade nem concede autoridade** |
| **Agentes especializados estilo Swarm & Segundo Harness** | **Experimental / Condicional** | Colaboração especializada com autonomia governada (5 papéis, 5 invariantes, autocorreção antes da escalada) e segundo adapter neutro, condicionados a validação prática |
| **RAG e provedores cloud adicionais atrás da 6.3** | **Experimental / Condicional** | Busca semântica apenas se justificada por lacunas mensuráveis; novos provedores externos sempre sob barreira *fail-closed* da Etapa 6.3 |

---

## 21. Pesquisa Pós-H1 e Sequência até a ADR-021

O registro técnico completo sobre otimização de contexto, destilação determinística, hipóteses candidatas, propostas descartadas e direcionamento de Evals para a futura `ADR-021` foi consolidado em [docs/research/otimizacao-contexto-pos-h1.md](research/otimizacao-contexto-pos-h1.md) (documento estritamente não normativo).

### 21.1. Sequência congelada até o Experimento H1

1. **[Concluído]** Consolidação documental da **H0** (este registro e [H0_GARANTIAS_E_LIMITACOES.md](H0_GARANTIAS_E_LIMITACOES.md)).
2. **[Concluído]** Validação de compatibilidade com **Python 3.13** em CI/Linux.
3. **[Concluído]** Demonstração vertical ponta a ponta do fluxo operacional integrado (AppContainer #1 + AppContainer #2 `H0.2b` + integração `APPLIED`).
4. **[Em andamento — próximo passo imediato]** Validação da telemetria real `PROVIDER_REPORTED` concluída (`opencode v2.3.0`, `tokens_in == input_uncached`); falta apenas o congelamento do protocolo/baseline e seleção das 5 tarefas pareadas em `benchmarks/h1/`.
5. Experimento A/B da **H1**: cinco tarefas reais pareadas (uma simples e quatro multi-arquivo; dez execuções no total).
6. Análise pós-H1 e eventual formalização da **ADR-021** (Inteligência de Realização).
