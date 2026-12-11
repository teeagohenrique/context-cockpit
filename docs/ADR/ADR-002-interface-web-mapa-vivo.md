# ADR-002: Interface Web Local com FastAPI, React/Vite, Tailwind e Cytoscape.js

- **Status:** Aceito (substitui a proposta inicial de Streamlit + Plotly da v1.0)
- **Data:** 11 de dezembro de 2026
- **Decisores:** Copiloto (autor do projeto) + Engenharia
- **Princípios relacionados:** Princípio 8 (*Ver para entender*), ADR-003 (*Núcleo Python independente da UI*), ADR-011 (*Sem banco de grafos externo*)

---

## 1. Contexto

Na baseline v1.0, o ADR-002 propôs **Streamlit + Plotly** para acelerar a validação inicial do fluxo. Entretanto, durante a definição da experiência visual da **Tela 2 (Mapa Vivo de Contexto)** e da **Tela 3 (Sala de Decisão com padrão Approval/Rejection Board)**, ficou claro que a compreensão visual das relações de contexto é parte central da hipótese de produto, e não apenas decoração:

- O mapa precisa exibir um canvas dark-mode com nós diferenciados por **forma geométrica e cor**, arestas direcionadas sólidas e tracejadas, filtros em painel esquerdo (`Search`, tipos de entidade, relações, controle de orçamento/rota e layouts `Force / Circle / Radial / Grid`) e painel direito de detalhes/evidências ao clicar em qualquer nó.
- A Sala de Decisão precisa de comparação fluida lado a lado, simulador instantâneo de teto (`B_limit`) e ações rápidas de aprovar/rejeitar/comentar (inclusive com atalhos de teclado).

O modelo de execução por rerun completo do Streamlit e o foco estatístico do Plotly criam atrito relevante para esses dois requisitos centrais.

---

## 2. Decisão

Adotar, para a camada de interface local do MVP (Marco 2):
- **FastAPI + Uvicorn (local em `127.0.0.1`):** camada fina de API HTTP/JSON expondo os serviços do núcleo Python, sem nenhuma regra de negócio nas rotas.
- **React + Vite + TypeScript:** interface web local com layout persistente de 3 painéis, estado reativo e zero recarregamento de página ao inspecionar nós.
- **Tailwind CSS:** estilização consistente, limpa e dark-first.
- **Cytoscape.js:** motor de visualização de grafos de conhecimento (formas geométricas nativas, arestas tipadas, zoom/pan suave e layouts `Force`, `Circle`, `Radial` e `Grid`).

O **ADR-003 permanece inalterado e inviolável:** todo o Marco 1 (domínio, repositórios SQLite, compilador determinístico, exportadores e testes) continua 100% em Python puro e independente da camada `api/` e do `frontend/`.

---

## 3. Alternativas consideradas

1. **Streamlit + Plotly (v1.0 original):** descartada pela limitação de interatividade em grafos de conhecimento e atrito em layouts fixos de 3 painéis com atalhos rápidos.
2. **Streamlit + componente Cytoscape.js (`st.components.v2`):** melhoraria o grafo mantendo 100% Python, mas manteria o atrito de rerun no painel de detalhes e na Sala de Decisão.
3. **NiceGUI + Cytoscape.js:** boa alternativa 100% Python via WebSocket, porém com ecossistema menor que React/Tailwind para evoluir a UI como produto.

---

## 4. Consequências e mitigação de riscos

**Ganhos:**
- Fidelidade total à experiência visual do Mapa Vivo e à interação rápida da Sala de Decisão.
- Contratos HTTP documentados automaticamente via OpenAPI (gerado pelo Pydantic no FastAPI).
- Caminho natural para empacotamento local único (FastAPI servindo o build estático do Vite) ou futuro empacotamento desktop (ex.: Tauri).

**Custos aceitos e mitigação:**
- **Dois ambientes no repositório (Python + Node.js):** mitigado com script único de inicialização local e separação clara entre `src/cockpit/` e `frontend/`.
- **Mais componentes de UI para construir:** mitigado limitando estritamente o Marco 2 às **5 telas definidas na Seção 8.2** do `PRODUCT_SPEC.md`.
- **CI abrangendo duas stacks:** o workflow do GitHub Actions validará Ruff/Pytest no Python e typecheck/build no frontend.

---

## 5. Critério de reavaliação

Reavaliar esta decisão apenas se o esforço de manutenção do frontend em React/TypeScript comprometer a entrega dos Marcos 2 e 3 ou atrasar a validação com as 10 a 15 tarefas reais.
