# ADR-015: Escopo Local-First Individual e Exclusão de Métricas DORA no Diagnóstico Local

- **Status:** Proposto *(aguardando leitura e aprovação humana antes do Passo 5 / Marco 4A)*
- **Data:** 12 de dezembro de 2026
- **Decisores:** Copiloto (autor do projeto) + Engenharia
- **Princípios relacionados:** Princípio 4 (*Estimar é permitido; afirmar exige medir*), Princípio 5 (*Começar pequeno e local*), `PRODUCT_SPEC.md` Seção 2.1 (*Uso individual local*) e Seção 14 (*Sem telemetria externa*)

---

## 1. Contexto

Na visão estratégica pós-Marco 3 (`docs/VISION_ROADMAP_POST_M3.md`), foram listadas cinco referências de engenharia para inspirar o futuro Diagnóstico de Maturidade (Marco 5): ISO/IEC 25010, OWASP ASVS, NIST SSDF, OpenSSF Scorecard e **DORA**.

Entretanto, as quatro métricas DORA (*Deployment Frequency*, *Lead Time for Changes*, *Change Failure Rate* e *Time to Restore Service*) dependem de telemetria de pipelines de CI/CD, histórico de deploys em produção e gestão de incidentes — informações que **não existem** em um repositório local individual sem integrações remotas.

---

## 2. Decisão

1. **Excluir métricas DORA do escopo do diagnóstico determinístico local** (Marcos 4 e 5).
2. Preservar a honestidade epistêmica do Cockpit: qualquer critério que dependa de telemetria de produção, incidentes ou sistemas externos fora do diretório local deve ser classificado explicitamente como **`evidência insuficiente` (não verificado)** — nunca inferido nem pontuado por estimativa.
3. Reavaliar a inclusão de sinais DORA somente se, em fase futura pós-Marco 6, existirem adaptadores explícitos e autorizados pelo usuário para consumir dados de entrega/incidentes.

---

## 3. Consequências

- **Ganhos:** evita integrações remotas prematuras, impede falsas avaliações de maturidade e mantém o foco do Marco 4A e do Marco 5 em critérios 100% verificáveis localmente com evidência reproduzível.
- **Custos aceitos:** o diagnóstico local não cobrirá desempenho operacional de entrega em produção nesta fase — limitação declarada de forma transparente na UI e na documentação.
