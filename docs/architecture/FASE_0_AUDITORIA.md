# Fase 0 — Fotografia Histórica da Auditoria Arquitetural

**Data da auditoria:** 16 de dezembro de 2026  
**Versão do código analisada:** `0.4.2` (`pyproject.toml`, linha 7)  
**Branch de referência:** `docs/adr-018-governanca-n3`  
**Commit `HEAD` analisado:** `49ae127` (`feat(frontend): unify project creation in selector and add cancel flow`)  
**Natureza deste documento:** Fotografia histórica do estado observado no momento da auditoria. **Não** constitui descrição permanentemente atualizada do código após este ponto, nem transforma recomendações em decisões arquiteturais aprovadas.

---

## 1. Estado do Repositório no Momento da Auditoria (Fatos Observados)

- **Estado versionado (`HEAD` `49ae127`):** núcleo Python de governança de contexto, compilador determinístico v0.4, governança N3 (ADR-018) e frontend React/Vite (Entrega 1 commitada).
- **Alterações locais pendentes no momento da auditoria (Entrega 2 — Playground SQLite, não commitada):**
  - `M src/cockpit/api/app.py` (uso de `resolve_db_path`)
  - `?? src/cockpit/config.py`
  - `?? scripts/playground.py`
  - `?? tests/test_playground.py`
- **Bancos SQLite locais (inspecionados em modo somente leitura `mode=ro`):**
  - `data/cockpit.db`: `user_version = 10`, `journal_mode = delete`, `450.560` bytes.
  - `data/cockpit-playground.db`: `user_version = 10`, `journal_mode = delete`, `241.664` bytes.

---

## 2. Escopo Efetivamente Investigado e Metodologia

Auditoria realizada em modo estritamente somente leitura com base em **Trail of Bits (`audit-context-building`)** e **Matt Pocock (`improve-codebase-architecture`)**.

### Componentes e arquivos examinados

- **Persistência e domínio:** `database/schema.sql` (317 linhas, 16 tabelas, `user_version = 10`, 4 triggers append-only em tabelas N3), `src/cockpit/repositories/database.py` (173 linhas), `src/cockpit/repositories/store.py` (1.617 linhas), `src/cockpit/domain/enums.py` (171 linhas), `src/cockpit/domain/models.py` (449 linhas), `src/cockpit/domain/security.py` (81 linhas).
- **Serviços, ingestão e exportação:** `src/cockpit/services/governance.py` (1.413 linhas), `src/cockpit/services/compiler.py` (1.337 linhas), `src/cockpit/services/skill_resource_governance.py` (287 linhas), `src/cockpit/ingestion/manifest_scanner.py` (382 linhas), `src/cockpit/ingestion/skill_resources.py` (500 linhas), `src/cockpit/export/renderer.py` (373 linhas).
- **API, CLI e configuração:** `src/cockpit/api/app.py` (1.136 linhas, 34 rotas), `src/cockpit/__main__.py` (88 linhas), `src/cockpit/config.py` (56 linhas, pendente).
- **Frontend:** `frontend/src/App.tsx` (613 linhas), `frontend/src/api.ts` (293 linhas) e mapeamento estrutural dos componentes em `frontend/src/components/`.
- **Documentação e ADRs:** `docs/PRODUCT_SPEC.md`, `docs/DOMAIN_MODEL.md`, `docs/PRINCIPIOS_HIPOTESES_PRODUTO.md`, `docs/VISION_ROADMAP_POST_M3.md`, `docs/PROPOSTA_MARCO_5.md`, `docs/ADR/ADR-002` e `ADR-013` a `ADR-018`.

---

## 3. Evidências Principais Encontradas

1. **Governança atual cobre conhecimento, não execução de agentes:**
   - Existem guardrails reais para compilação determinística (`compiler.py:114-785`), bloqueio de segredos (`security.py:20-60`), aprovação atômica/idempotente (`governance.py:634-840`), revalidação seletiva por `selector + excerpt_hash` (`governance.py:244-351`) e governança append-only N3 (`skill_resource_governance.py:72-287`, `schema.sql:295-317`).
   - O único uso de `subprocess.run` no backend é `_run_git` somente leitura em `skill_resources.py:123-133`. Não há Harness, adaptador de agente, isolamento de escrita, fila de missões ou gerenciador de recursos para 8 GB de RAM.
2. **Acoplamentos e atritos técnicos observados:**
   - `app.py:1136` executa `app = create_app()` no import do módulo, abrindo/migrando SQLite imediatamente.
   - `models.py:422` importa `cockpit.ingestion.skill_resources.validate_resource_path` dentro da camada `domain`.
   - `app.py:534-744` (descoberta/validação N3) e `app.py:746-927` (construção do grafo) concentram lógica de domínio na camada HTTP.
   - Em `store.py`, 55 de 56 métodos usam `db.transaction()` (incluindo leituras) e apenas 1 (`L1561`) usa `immediate_transaction()`. `verify_local_sources()` (`governance.py:244-314`) atualiza itens em transações separadas no loop.
   - `context_relations` (`schema.sql:148-161`) e `package_items` (`schema.sql:195-205`) usam referências polimórficas sem FK SQLite.
   - No frontend, `App.tsx` dispara `loadStageData` em duplicidade na seleção/criação de etapa (`L144-145`, `L174-178`, `L401-402`, `L468-469`) e omite `resourceSelections` em 10 callbacks de recarga (`L475-L600`).
3. **Hardware verificado na máquina local:** `8 GB` RAM (`7.88 GB` utilizáveis), Intel UHD 620 (`1 GB`) + NVIDIA MX110 (`2 GB` VRAM), Ollama com `qwen2.5-coder:3b` e OpenCode CLI instalado.

---

## 4. Limitações Explícitas da Auditoria

- **Sem execução de testes nesta auditoria:** o inventário identificou estaticamente 16 arquivos backend (`195` funções `def test_*`) e 12 arquivos frontend (`44` casos `it/test`), mas nenhuma suíte foi executada durante a Fase 0 para preservar o modo somente leitura.
- **Não é auditoria de segurança completa:** a avaliação de segurança mapeou superfícies de risco arquitetural para execução futura, sem testes ofensivos ou análise exaustiva de dependências.
- **Frontend analisado em nível estrutural e de fluxos centrais:** componentes extensos como `ContextGraphView.tsx` (1.163 linhas) e `OutcomesView.tsx` (545 linhas) não foram auditados linha a linha.

---

## 5. Reconciliação Documental e Relação com ADRs

| Documento Existente | Situação Observada | Classificação Proposta |
| :--- | :--- | :--- |
| `docs/VISION.md` (v2.0) | Nova visão e identidade | Referência superior permanente |
| `docs/ROADMAP.md` (v2.0) | Direcionamento estratégico e evolução | Referência estratégica subordinada a `VISION.md` |
| `docs/architecture/CONTRACTS.md` | Quatro contratos arquiteturais consolidados | Especificação técnica de contratos |
| `docs/DOMAIN_MODEL.md` (v1.0) | Desatualizado frente ao código (cita 14 tabelas / v7; código está em 16 tabelas / v10) | Atualizar e reconciliar após fechamento dos contratos |
| `docs/PRODUCT_SPEC.md` (v1.1) | Baseline do MVP de contexto (Estrela Guia anterior) | Atualizar ou manter subordinada ao subsistema de compilação |
| `docs/VISION_ROADMAP_POST_M3.md`, `docs/PROPOSTA_MARCO_5.md`, `docs/PRINCIPIOS_HIPOTESES_PRODUTO.md` | Materiais da fase anterior | Preservar como referência histórica (sem concorrer com v2.0) |
| `docs/ADR/ADR-002`, `ADR-013` a `ADR-018` | Decisões técnicas aprovadas e implementadas | Preservar; **não** revogadas tacitamente pela v2.0. Só criar ADR complementar (ex: fronteira de escrita vs `ADR-014`) se a implementação demonstrar conflito real |

---

## 6. Lacunas Identificadas e Decisões Ainda Não Tomadas

### Principais lacunas frente à visão v2.0
- Inexistência de Modelo Vivo com sinais acionáveis e consciência de `no_work_needed` por objetivo.
- Inexistência de `Goal`, `GoalPlan`, `MissionEnvelope` imutável e motor de políticas antecipadas por categoria.
- Inexistência de camada de execução/Harness, isolamento proporcional ao risco, protocolo operacional de `WAITING_HUMAN`/`BLOCKED`, controle real de processos no Windows e consolidação automática pós-execução.

### Decisões explicitamente mantidas em aberto (não aprovadas nesta auditoria)
- **Escolha de Harness e adaptadores:** adiada até validação prática contra `docs/architecture/CONTRACTS.md`.
- **Adoção de `PRAGMA journal_mode = WAL` e arquitetura de concorrência:** mantida como hipótese até comprovação de necessidade e testes de backup/bloqueio no Windows.
- **Organização física final de diretórios do código:** adiada até validação das fronteiras dos contratos.
- **Destino da Entrega 2 (Playground SQLite):** preservada localmente sem commit até decisão independente.
- **Necessidade de ADR complementar ao ADR-014:** avaliar somente se surgir conflito real entre Inteligência read-only e Execução governada.
