# ADR-013: Separação entre Grafo Estrutural Descoberto e Grafo de Conhecimento Governado

- **Status:** Aceito *(aprovado em 12 de dezembro de 2026 para abertura do Marco 4A)*
- **Data:** 12 de dezembro de 2026
- **Decisores:** Copiloto (autor do projeto) + Engenharia
- **Princípios relacionados:** Princípio 3 (*O humano decide; o software explica*), Princípio 15 (*Reduzir trabalho cognitivo*), `ADR-003` (*Núcleo Python independente da UI*), `ADR-011` (*SQLite + Cytoscape.js sem Graph Engine externo*)
- **Referência empírica:** `docs/evaluacao-marco-3.md` (`0%` de evidências vinculadas no dogfooding diário por atrito de cadastro manual) e `docs/VISION_ROADMAP_POST_M3.md` (Seção 3.1).

---

## 1. Contexto

Na avaliação do Marco 3, os 21 itens de contexto e 13 decisões cadastrados no projeto `context-cockpit` ficaram com **`0` evidências vinculadas** devido ao atrito de cadastrar manualmente arquivos e hashes SHA-256. Para resolver isso no Marco 4A (*Bootstrap Determinístico de Contexto*), o Cockpit passará a inspecionar manifestos e arquivos do repositório local de forma read-only.

Entretanto, misturar diretamente dezenas ou centenas de arquivos, módulos e dependências descobertos automaticamente nas tabelas `context_items` e `context_relations` violaria duas premissas centrais:
1. **Clareza cognitiva do Mapa Vivo (Cytoscape.js):** poluiria o grafo decisório com ruído estrutural de baixo nível.
2. **Autoridade humana explícita:** diluiria a fronteira entre *o que foi encontrado no disco* e *o que o humano aprovou como conhecimento governado*.

---

## 2. Decisão

Manter **dois grafos/inventários estritamente separados** no domínio e na persistência:

| Dimensão | Grafo / Inventário Estrutural | Grafo de Conhecimento Governado |
| :--- | :--- | :--- |
| **Origem** | Descoberto automaticamente (read-only) a partir do repositório local | Curado e aprovado explicitamente pelo humano |
| **Conteúdo** | Manifestos (`pyproject.toml`, `package.json`), diretórios, módulos, dependências declaradas e evidências brutas (`content_hash`) | Objetivos, fatos rígidos, restrições, critérios de aceite, decisões (mini-ADRs), evidências vinculadas e relações semânticas |
| **Tabelas / Persistência** | Tabela própria do Inventário Estrutural (ex.: `discovered_candidates`, com estados `suggested` / `promoted` / `dismissed`), separada de `context_items` e `context_relations` | Tabelas já existentes (`context_items`, `decisions`, `evidence`, `context_relations`) |
| **Ponte entre os dois** | Gera apenas candidatos `suggested` em tabela própria, com evidência e SHA-256 anexados | Só entra em `context_items` (como `approved`, `verification_state = unverified`, com `evidence` vinculada) no momento da promoção explícita pelo humano |

### Regra de Ciclo de Vida de Candidatos Descartados (`dismissed`)
- Um candidato marcado como **`dismissed`** pelo humano **não volta a ser sugerido** em re-varreduras futuras enquanto o **`excerpt_hash` (SHA-256 do trecho extraído)** permanecer igual (mantendo o `content_hash` do arquivo inteiro na evidência).
- Ele só retorna como novo candidato `suggested` se o **`excerpt_hash` do trecho mudar**, evitando fadiga de rejeição repetida quando outra parte não relacionada do arquivo é editada.

### Critério de Aceite Inegociável (Sem Funil Obrigatório)
- **Regra:** *"Do projeto aberto ao pacote aprovado sem rodar diagnóstico."*
- O fluxo de **Governança de Contexto** (criar etapa → compilar Foco/Cobertura → aprovar snapshot → exportar) permanece 100% operacional e independente, sem exigir que o usuário rode inspeção estrutural antes de trabalhar.

---

## 3. Alternativas Consideradas

1. **Gravar tudo descoberto direto em `context_items` como `captured`:** descartada porque inflaria `context_items` e o Mapa Vivo, dificultando a revisão humana e pressionando `ADR-011`.
2. **Adotar banco de grafos dedicado (ex.: Neo4j):** descartada por quebrar o princípio local-first simples (`ADR-001` e `ADR-011`).

---

## 4. Consequências

- **Ganhos:** preserva o Mapa Vivo limpo, protege o compilador determinístico de ruído estrutural e mantém `ADR-011` válido em SQLite.
- **Custos aceitos:** exige uma camada explícita de "promoção de candidato" entre o inventário estrutural e o grafo governado.
