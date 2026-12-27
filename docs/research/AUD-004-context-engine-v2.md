# AUD-004 — Especificação Arquitetural do Context Engine v2 (MVP v2.0)

> **Status:** Especificação consolidada da Fase 4.1 (Matriz 4.1A + Arquitetura 4.1B), pronta para implementação incremental controlada a partir da Fatia 4.2a.
> **Restrição:** Este documento registra decisões arquiteturais e critérios de validação. Nenhuma migration SQLite (`user_version = 23` preservado) ou expansão automática de `TRUSTED_TCB_PATHS` está autorizada no MVP v2.0.

---

## 1. Reconciliação com `otimizacao-contexto-pos-h1.md`

Este documento reconcilia o roadmap atual da **Onda 4 (Context Engine v2)** com as diretrizes registradas em `docs/research/otimizacao-contexto-pos-h1.md`:

1. **Vedações técnicas preservadas integralmente (Seção 3 de `otimizacao-contexto-pos-h1.md`):**
   - Proibido usar Jaccard ou similaridade lexical para fusão de conhecimentos.
   - Proibido remover stopwords (especialmente negações).
   - Proibido fundir registros automaticamente por arquivo ou tipo.
   - Proibido usar scanner baseado em expressões regulares para extração estrutural de TypeScript/TSX.
   - Proibido truncamento arbitrário de pacotes por limite de bytes.
   - Proibido exigir banco vetorial nesta etapa.
   - Proibido apresentar benchmark offline como prova de economia real de tokens.
2. **Separação entre prova offline (Fase 4.4) e prova real (Onda 5 / H1):**
   - O roadmap atual posicionou a Onda 4 antes da Onda 5 (demo vertical) e da H1.
   - A Fase 4.4 valida apenas propriedades estruturais e determinísticas offline (retenção de restrições/fatos, precisão/recall em fixtures do repositório, estabilidade estrutural de prefixo e cobertura de ponteiros).
   - A comprovação real de economia de tokens, latência, custo e *prompt caching* com provedor permanece condicionada à Onda 5 e ao protocolo controlado da H1.

---

## 2. Matriz 4.1A — Decisão sobre os 7 Papers

> **Ressalva explícita:** resultados empíricos publicados nos artigos abaixo não garantem ganho equivalente no Context Cockpit e dependem de validação controlada nas condições reais do projeto.

| Paper | Problema no Cockpit | Hipótese | Evidência reportada | Limitação | Decisão | Módulo / Interface | Métrica |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `arXiv:2608.16370` — *What Does Context Compression Cost an Agent?* | Risco de encolher o pacote e gerar chamadas repetidas de recuperação. | Omissão sem ponteiros precisos aumenta o custo total de interação mesmo com conclusão intacta. | Compressão pode elevar chamadas de recuperação sem queda na taxa de conclusão. | Dependente de modelo e ferramentas avaliados no estudo. | **ADOTAR COMO REGRA DE AVALIAÇÃO (v2.0)** | Índice de omitidos recuperáveis + métricas da Fase 4.4 / H1. | Taxa de reaquisição, `ndjson_step_count`, `rework_rounds`. |
| `arXiv:2612.22551` — *Testing Context Compression for Long AI Agent Runs* | Risco de perder restrições e fatos decisivos ao condensar contexto. | Medir retenção de evidências separada da resposta final evita regressões silenciosas. | Separa sobrevivência de evidências da qualidade da resposta final. | Focado em execuções longas genéricas; não substitui contratos de governança. | **ADAPTAR (Fase 4.3 / 4.4)** | Suíte de avaliação offline de retenção de evidências. | Percentual de `mandatory`, `constraints`, `acceptance_criteria` e `decisions(mandatory=True)` retidos (100% exigido; ver Seção 4.3 item 6). |
| `arXiv:2602.05892` — *ContextBench* | `ContextCompiler` atual não seleciona código ou símbolos do repositório-alvo. | Recuperação estrutural determinística aumenta relevância do contexto entregue. | Define precisão, recall e eficiência de recuperação em repositórios de código. | Benchmark externo; precisão no Cockpit depende de AST e escopo próprios. | **ADOTAR MÉTRICAS + ADAPTAR RECUPERAÇÃO (Fase 4.2)** | Camada externa de Sinais + AST Python read-only + evals offline. | Precisão, recall e proporção de contexto útil em fixtures do repositório. |
| `arXiv:2607.01916` — *ContextSniper* | Itens omitidos hoje não possuem referência compacta recuperável sob demanda (além de skills N1–N3). | Pacotes compactos com ponteiros verificáveis permitem divulgação progressiva sem perder a fonte completa. | Evidências compactas combinadas com fonte completa recuperável sob demanda. | Ranking híbrido com embeddings/vetores contraria critério local-first atual. | **ADAPTAR SEM VETORES (Fase 4.2 / 4.3)** | Manifesto de omitidos recuperáveis no Context Package + recuperação MCP read-only. | Cobertura de ponteiros válidos (100%) e sucesso na recuperação sob demanda. |
| `arXiv:2509.09853` — *SWE-Effi* | Otimizar apenas tamanho de prompt ignora tempo, custo e falhas caras. | Eficiência deve combinar sucesso, tokens, tempo e limites operacionais. | Evidencia impacto de tentativas falhas caras no custo agregado. | Métricas reais completas dependem de execução com provedor (Onda 5 / H1). | **ADOTAR COMO CRITÉRIO DE EFICIÊNCIA (Fase 4.4 / H1)** | Critérios de aceite da Fase 4.4 e protocolo H1. | Combinação `task_succeeded` + tokens + `duration_ms` + custo de falhas. |
| `arXiv:2602.08316` — *SWE Context Bench* | `engineering_memory` existe, mas sem validação de atualidade pode contaminar missões. | Reaproveitar experiências entre tarefas relacionadas ajuda apenas com seleção e validade rigorosas. | Seleção incorreta de contexto histórico pode piorar resultados. | Alto risco de memória obsoleta (`STALE`) sem âncoras de versão. | **ADIAR PARA v2.1 (trazer só âncoras no v2.0)** | Âncoras `CURRENT \| STALE \| UNKNOWN` no v2.0; reuso cross-mission apenas em v2.1. | Taxa de detecção de `STALE` (100% quando hash/commit muda). |
| `arXiv:2510.00615` — *ACON* | Retentativas (`attempt_number > 1`) reenviam o mesmo contexto sem foco no erro. | Usar o diagnóstico da falha para podar ruído e focar na causa-raiz reduz retrabalho. | Condensação guiada por análise de falhas preserva sinais críticos. | Compressão via LLM adicionaria custo e não-determinismo. | **ADAPTAR DETERMINÍSTICO (Fase 4.3)** | Extrator determinístico de delta de falha + refoco no `ContextCompiler`. | Redução de ruído em `attempt_number > 1` mantendo 100% das evidências da falha. |

---

## 3. Especificação 4.1B — Arquitetura do Context Engine v2 (MVP v2.0)

### 3.1 Invariantes Inegociáveis

- `context access != authority`: recuperar código, memória ou saídas MCP jamais concede permissão de escrita, execução ou aprovação.
- `Verified Outcome != Agent Claim`: evidência recuperada é dado, nunca veredito de sucesso.
- **Banco protegido:** `user_version = 23` preservado no MVP v2.0 (nenhuma migration SQLite autorizada nesta etapa).

### 3.2 Fronteira de Confiança (TCB vs. Camada Externa Governada)

Para preservar `TRUSTED_TCB_PATHS` sem incorporar parser AST diretamente na TCB:

- **Núcleo Determinístico (`TRUSTED_TCB_PATHS` — preservado):** `compiler.py`, `compiler_selection.py`, `compiler_estimation.py` (com `renderer.py` no fechamento transitivo).
  - Regra dura: o `ContextCompiler` nunca lê o filesystem do repositório-alvo, nunca chama `ast.parse` e nunca importa módulos de recuperação.
  - Por inversão de dependência, o compilador passará a aceitar `external_candidates: Sequence[ExternalContextCandidate] = ()` já estruturados, aplicando orçamento, ordenação, delimitação de não confiabilidade e `compilation_fingerprint`.
- **Camada Externa de Sinais e Recuperação AST (fora de `TRUSTED_TCB_PATHS`, sob `GovernedAccessLayer`):**
  - **Escopo de leitura estrito:** somente caminhos relativos normalizados via `normalize_workspace_relpath` dentro de `repo_root`; recusa automática de caminhos fora da raiz, `forbidden_paths` do `MissionEnvelope`, symlinks/reparse points Win32 (`_is_reparse_point_win32`) e arquivos sensíveis (`.env*`, chaves, binários).
  - **Parser puro sem execução:** somente `ast.parse` sobre Python válido (zero `importlib`, `exec`, `eval` ou subprocesso); erro de sintaxe ou encoding resulta em degradação controlada (`SKIPPED_PARSE_ERROR`) registrada em proveniência.
  - **Limites duros (fail-closed):** limites explícitos configuráveis para tamanho máximo por arquivo, número máximo de arquivos/símbolos inspecionados, profundidade máxima de grafo de dependências e teto de tokens de candidatos entregues ao compilador.
  - **Marcação obrigatória de não confiabilidade:** todo candidato gerado sai com `untrusted=True`, `origin`, `locator` sanitizado, `commit_sha`, `file_hash` e `validity_state`.

### 3.3 Evolução do Context Package, Fingerprint e Âncoras de Validade

- **Contratos de dados aditivos (Fatia 4.2a):**
  - `ValidityState` (`CURRENT | STALE | UNKNOWN`) como enum dedicado a âncoras de validade de contexto externo/ponteiros, sem substituir nem colidir com `MemoryValidityStatus` (`candidate | active | stale | superseded | retired`).
  - `ExternalCandidateType` (`CODE_SYMBOL | CODE_EXCERPT | FAILURE_DELTA`).
  - `ExternalContextCandidate` e `RecoverablePointer` como modelos imutáveis Pydantic v2 (`ConfigDict(extra="forbid", frozen=True)`) com validação fail-closed.
- **Reordenação da renderização (`renderer.py`, Fatia 4.2b):**
  - **Bloco 1 — Prefixo Estável:** Projeto, Estrela Norte, Etapa, Objetivo, Critérios de Pronto, Restrições (Contexto Negativo), Critérios de Aceite, Fatos Rígidos, Decisões Aprovadas.
  - **Bloco 2 — Bloco Dinâmico:** Resumo Narrativo, Skills (`<untrusted_skill>` / `<untrusted_skill_resource>`), Evidências de Código/AST (`<untrusted_code_evidence ...>` com `html.escape` + `neutralize_untrusted_tag`) e Delta de Falha (`attempt_number > 1`).
  - **Bloco 3 — Rodapé Volátil + Índice de Recuperação:** Rota, Orçamento (`estimated_tokens / limit`), `content_hash`, resumo de validade das âncoras e Manifesto de Itens Omitidos Recuperáveis (`RecoverablePointer`).
- **Assinatura em `compilation_fingerprint` e `core_snapshot`:**
  - Quando `external_candidates` forem injetados, entram deterministicamente via `fingerprint_payload()` cobrindo todos os atributos que afetam seleção, orçamento, segurança, validade e conteúdo (`candidate_id`, `entity_type`, `locator`, `origin`, `content_hash`, `file_hash`, `commit_sha`, `validity_state`, `estimated_tokens`, `untrusted`, `relevance_signals`).
  - Quando `external_candidates == ()`, o snapshot e o fingerprint permanecem **100% idênticos bit-a-bit ao v1**.

### 3.4 Pendências Pré-Onda 5 / Pré-H1 Registradas (Fora do Escopo de Schema da 4.1/4.2)

1. **`opencode_adapter.py:827` (`step_count != 1`):** `parse_opencode_ndjson_metrics` atualmente retorna `NdjsonMetricsResult(ndjson_step_count=step_count)` com todos os tokens em `UNAVAILABLE` sempre que `step_count != 1`. Em execuções multi-passo com MCP (Onda 5 / H1), a telemetria real cairá em `UNAVAILABLE` se não for auditada e resolvida antes do H1.
2. **Semântica de `tokens_in` vs `tokens_cache_read`:** atualmente `NÃO DETERMINADO` apenas pelo código do parser (`_extract_tokens_block` lê `raw_tokens.get("input")` e `raw_cache.get("read")` sem normalização). Proibido derivar `input_uncached` por subtração antes de confirmar o comportamento real em captura do provedor/OpenCode.

---

## 4. Fechamento da Onda 4 com Lacunas Registradas (Fase 4.4)

> **Status:** Onda 4 encerrada com lacunas registradas.

### 4.1 Fatias entregues na Onda 4
- **Fatia 4.2a (PR `#86`):** contratos imutáveis `ExternalContextCandidate`, `RecoverablePointer`, `ValidityState` e `ExternalCandidateType`.
- **Fatia 4.2b (PR `#87`):** layout v2 em 3 blocos no `renderer.py` (prefixo estável, bloco dinâmico com `<untrusted_code_evidence>`, rodapé volátil e índice recuperável) preservando layout v1 byte-a-byte quando `external_candidates == ()`.
- **Fatia 4.2c (PR `#88`):** `TaskSignals` e recuperador AST Python read-only (`src/cockpit/retrieval/ast_retriever.py`) fora de `TRUSTED_TCB_PATHS`, sob `RetrievalScope` e proteção contra symlinks/reparse points.
- **Fatia 4.3a (PR `#89`):** `resolve_external_pointer` e ferramenta MCP `resolve_context_pointer` sob `GovernedAccessLayer` e injeção de dependência (recuperação de ponteiros ainda não funciona no fluxo real de aprovação/MCP; pendência unificada em R5).
- **Fatia 4.3b (PR `#90`):** `FailureDeltaRecord`, classificador determinístico `build_failure_delta`, conversão sanitizada `to_external_candidate`, barreira anti-poda `validate_prunable_candidates` e preservação prioritária/fail-closed de `FAILURE_DELTA` na Passagem 6B do `ContextCompiler`.
- **Fatia 4.4 (`feat/context-engine-v2-offline-validation`):** suíte de validação offline determinística em `src/cockpit/retrieval/offline_validation.py` e `tests/test_context_engine_v2_offline_validation.py`.

### 4.2 Limite epistêmico
A suíte offline da Fase 4.4 valida apenas invariantes estruturais e determinísticas em fixtures locais e SQLite temporário; **não comprova economia real de tokens, latência ou *prompt caching***, que permanecem condicionados ao protocolo controlado da **H1 (Onda 6)** e à integração vertical da Onda 5.

### 4.3 Travas obrigatórias pré-Onda 5
1. **R1 (PR TCB em `domain/security.py`) — RESOLVIDO:** `detect_secrets`/`redact_secrets` endurecidos para JSON (`{"password": "..."}`), JSON escapado, sequências ANSI (incluindo detecção fail-closed de ANSI split), escapes literais (`\n`, `\r`, `\t`, `\\n`), tokens prefixados (`TOKEN_ghp_...`) e sufixos (`_SUFFIX`/`-SUFFIX`), com idempotência e proteção linear contra ReDoS.
2. **R2 e R4 (`failure_delta.py`) — RESOLVIDO:** normalização textual de caminhos Windows (`src\a.py`), `./src/a.py`, prefixo `repo_root` para tracebacks absolutos e ponto final de frase (preservando separador `U+2028` e rejeitando falsos positivos como `.bak` ou `../`), além da classificação de `termination_state="termination_unconfirmed"` (em `attempt` ou `execution`) como `GOVERNANCE_OR_AUTH` com `REQUEST_HUMAN_INTERVENTION`. Nota: `build_failure_delta` ainda não possui chamador em produção (integração prevista na Onda 5).
3. **R3 (Critério de aceite da Onda 5):** o podador automático só pode operar após `validate_prunable_candidates`, com teste de integração obrigatório.
4. **Telemetria (`opencode_adapter.py`, `observability_summary.py`, `agent_proposal.py`) — RESOLVIDO COM RESTRIÇÃO EXPLÍCITA:**
   - `OpenCodeRawProcessResult.stream_readers_finished` possui default `False` (fail-closed) e só recebe `True` quando os leitores `stdout`/`stderr` encerram dentro do timeout de join; `stream_complete` exige `output_truncated is False`, `timed_out is False`, `cancelled is False`, `termination_state == "termination_confirmed"`, `exit_code == 0` e `stream_readers_finished is True`. Se `stream_readers_finished` for `False`, o adaptador também recusa a proposta como `INVALID_OUTPUT`.
   - `stop_reason` sanitizado com `extra_secrets=contextual_secrets` e suprimido (`None`) quando `status == SECRET_BLOCKED`.
   - `error_code` corrigido em `agent_proposal.py` para nunca persistir `"proposal_ready"` quando a pós-validação rejeita a proposta (`"policy_violation"` / `"invalid_output"`).
   - `observability_summary.py` expõe cobertura (`tokens_*_reported_count`) e médias (`tokens_*_avg`) por subcampo sem converter `None` em zero.
   - **Restrições explícitas para H1 (Onda 6):**
     - **Multi-step (`ndjson_step_count > 1`):** mantido estritamente fail-closed (`UNAVAILABLE` para tokens/custo, preservando `ndjson_step_count`) até comprovação empírica da semântica `step_finish` do provedor. Como `stream_complete` é um sinal em memória do `OpenCodeAdapter` (não uma coluna do schema SQLite), a completude da amostra H1 é garantida pelos campos efetivamente persistidos em `proposal_attempts` (`ndjson_step_count == 1`, `termination_state == "termination_confirmed"`, `exit_code == 0`, `tokens_source == "PROVIDER_REPORTED"`, `outcome_status == "PROPOSAL_VALID"`) combinados ao contrato de emissão das métricas (que só grava `tokens_source == "PROVIDER_REPORTED"` quando `stream_complete` foi `True`).
     - **Semântica `tokens_in` vs `tokens_cache_read`:** manter `tokens_in` sem renomear para `input_uncached` até evidência empírica.
     - **Custo zero (`cost_usd == 0.0`):** preservado quando reportado pelo provedor, não comprovando inexistência de custo econômico; H1 deve estratificar por `provider` e `model`.
     - **Duração (`duration_ms`):** representa duração end-to-end da tentativa governada (não `agent_sec` puro). `proposal_valid` não equivale a `task_succeeded`.
5. **R5 (Fiação v2 e recuperação de ponteiros — RESOLVIDO com delimitação de runtime):** `PackageFormat` (`v1`/`v2`), suporte a `package_format` e `external_candidates` em `ContextCompiler.compile_route` e `GovernanceService.approve_and_freeze_package` (com validação física de proveniência/hashes/trecho contra `project.source_root` na aprovação e inclusão determinística em `compilation_fingerprint` e `request_fingerprint`, preservando o caminho legado v1 byte-a-byte), adaptador `resolve_external_pointer_for_access` compatível com `GovernedAccessLayer` e composition root externo `cockpit.mcp_entrypoint` (`create_wired_mcp_server`/`main`) fora de `TRUSTED_TCB_PATHS`. Ponteiros institucionais funcionam de ponta a ponta inclusive no `MissionExecutorService`; por preservação da fronteira TCB, `mission_executor.py` permanece iniciando `cockpit.mcp.server` (fail-closed para `external_evidence` no subprocesso do executor) até decisão formal no ADR-021 da Onda 5.
6. **Garantia real de retenção no `ContextCompiler`:** conforme `compiler.py` (Passagem 2), o compilador garante retenção obrigatória apenas para `mandatory=True`, `CONSTRAINT`, `ACCEPTANCE_CRITERION` e `Decision(mandatory=True)`; `HARD_FACT` e `Decision(mandatory=False)` podem ser omitidos por orçamento caso não sejam marcados como `mandatory=True`.
7. **v2.1 (Cross-Mission Memory / SWE Context Bench):** mantido fora do caminho crítico da Onda 5.
