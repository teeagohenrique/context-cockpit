# Avaliação do Marco 4A — Bootstrap Determinístico de Contexto (`ADR-013` / `ADR-014`)

- **Repositório:** `teeagohenrique/context-cockpit`
- **Data do ensaio:** 12 de dezembro de 2026
- **Commit avaliado:** `0346674` (inclui `13f10f5` + correções de atomicidade e cronômetro individual em `de9b326`)
- **Versão do compilador:** `0.3.0` (`PRAGMA user_version = 7`)
- **Projeto alvo do dogfooding:** `context-cockpit` (`prj_ced2e27d0084`, pasta autorizada `C:\Users\thms\Documents\1-COMPUTER\Cockpit\cockpit-context`)

---

## 1. Objetivo e Critério Pré-Registrado (`ADR-014`)

No Marco 3 (`docs/evaluacao-marco-3.md`), o dogfooding diário apresentou **`0%` de itens com evidência vinculada**, devido ao atrito de cadastrar manualmente caminhos, trechos e hashes SHA-256.

O **Marco 4A** introduziu um scanner estritamente **read-only** (`src/cockpit/ingestion/manifest_scanner.py`) para `pyproject.toml` e `package.json`, alimentando uma tabela separada (`discovered_candidates`, `ADR-013`), com revisão humana individual no painel `BootstrapReviewPanel.tsx` (fluxo **"pensar primeiro"**: trecho real + selo `Ainda não conferido` -> `Ver sugestão` -> `Promover`, `Editar e promover` ou `Descartar`, sem botão *"Aprovar tudo"*).

- **Meta pré-registrada (`ADR-014`):** `>= 80%` dos itens aprovados durante o ensaio vinculados a uma evidência real com relação `SUPPORTS` (edições de `payload` passam a `DERIVED_FROM` e não entram nesse numerador).

---

## 2. Resultados Reais Extraídos do `data/cockpit.db`

| Métrica | Meta / Referência | Resultado Observado |
| :--- | :---: | :---: |
| Candidatos extraídos (read-only) | `pyproject.toml` + `frontend/package.json` | **5** (`3` Python + `2` JS/TS) |
| Candidatos promovidos | Revisão individual (sem aprovação em massa) | **5 / 5 (`100%`)** |
| Promovidos sem edição com vínculo `SUPPORTS` (`unverified`) | **`>= 80%` (`ADR-014`)** | **5 / 5 (`100%`) — Meta de proveniência atingida** |
| Taxa de edição (`was_edited` / `payload_edited`) | Observada | `0 / 5` (`0%`) |
| Taxa de descarte (`dismissed`) | Observada | `0 / 5` (`0%`) |
| Tempo médio individual de revisão | Cronômetro por candidato (`Ver sugestão` -> decisão) | **`4,86 s`** (mín. `2,3 s`, máx. `8,0 s`, total `24,3 s`) |
| Separação `Situação` vs. `Conferência` | `approved` + `unverified` | **`5 / 5`** preservados corretamente |
| Arquivos alterados no repositório pelo scanner | `0` (read-only estrito) | **`0`** |

### 2.1. Registro Individual dos Candidatos (`discovered_candidates` + `context_item_evidence`)

| ID do Candidato | Arquivo Relativo | Tipo | Título Promovido | Status | Relação da Evidência | Tempo Individual |
| :--- | :--- | :--- | :--- | :--- | :--- | :---: |
| `cnd_56184c71412d` | `pyproject.toml` | `constraint` | Restrição de runtime Python (`pyproject.toml`) | `promoted` (`ctx_5e366ef261cb`) | `supports` (`evd_c5307acd1cb0`) | `2,7 s` |
| `cnd_57229059a2e4` | `pyproject.toml` | `hard_fact` | Dependências principais Python (`pyproject.toml`) | `promoted` (`ctx_907d4d4a58b5`) | `supports` (`evd_07dd352dfec6`) | `4,7 s` |
| `cnd_e51b87bb6b02` | `pyproject.toml` | `hard_fact` | Configuração de testes e lint Python (`pyproject.toml`) | `promoted` (`ctx_cd498f528304`) | `supports` (`evd_b025c5018594`) | `2,3 s` |
| `cnd_61e767991d47` | `frontend/package.json` | `hard_fact` | Comandos de teste e build (`frontend/package.json`) | `promoted` (`ctx_19c211f63015`) | `supports` (`evd_604bc5293e9a`) | `8,0 s` |
| `cnd_120c0fc79b19` | `frontend/package.json` | `hard_fact` | Dependências principais JS/TS (`frontend/package.json`) | `promoted` (`ctx_574d272506a5`) | `supports` (`evd_ae87a8fa67a3`) | `6,6 s` |

---

## 3. Análise Honesta e Ressalvas Metodológicas

1. **Salto real de proveniência:** o projeto saiu de **`0%`** de itens com evidência vinculada no Marco 3 para **`5/5` (`100%`)** de itens promovidos com evidência real (caminho relativo + SHA-256) em **`24,3 segundos`** totais, com refresh imediato no **`Mapa Vivo`**.
2. **Ressalva sobre amostra pequena, definição da métrica e viés de automação:** o índice de `5/5` (`100%`) mede **itens promovidos sem edição de payload com vínculo automático `SUPPORTS`** (mantidos em `verification_state = unverified`), e **não** significa que a conferência técnica (`verified`) foi concluída. Além disso, a amostra teve `n = 5` com **`0%` de edição e `0%` de descarte** (tempos entre `2,3 s` e `8,0 s`). Em repositórios maiores ou com manifestos mais ruidosos, será necessário monitorar separadamente a taxa de conferência técnica e a taxa de descarte/edição — evitando que a facilidade da revisão vire aprovação mecânica.
3. **Integridade transacional validada antes do ensaio:** tanto `promote_candidate_atomic()` quanto o runner de migrações SQLite (`BEGIN IMMEDIATE` / `ROLLBACK`) foram auditados e cobertos por testes de falha intermediária (`82` testes Python, `27` testes Vitest, `ruff` e `vite build` limpos).

---

## 4. Veredito e Próximos Passos

- **Marco 4A:** **Concluído e validado** contra a meta do `ADR-014`.
- **Próximo foco imediato (adoção e confiança operacional):** reduzir atrito de inicialização (comando único `python -m cockpit`), elevar saúde comunitária do repositório (`CONTRIBUTING.md`, `CODE_OF_CONDUCT.md`, templates de Issue/PR) e documentar backup/restauração do SQLite local.
- **Próximo marco de produto:** evoluir para avaliação de maturidade calibrada (Marco 5) e benchmark comparativo reproduzível com medição real de tokens e retrabalho.
