<div align="right">

**English** | [Português (Brasil)](README.pt-BR.md)

</div>

# Context Cockpit

### Local-First Engineering Intelligence & Context Governance for Autonomous Coding Agents

[![CI](https://github.com/teeagohenrique/context-cockpit/actions/workflows/ci.yml/badge.svg)](https://github.com/teeagohenrique/context-cockpit/actions/workflows/ci.yml)
[![CodeQL](https://github.com/teeagohenrique/context-cockpit/actions/workflows/codeql.yml/badge.svg)](https://github.com/teeagohenrique/context-cockpit/actions/workflows/codeql.yml)
[![OpenSSF Scorecard](https://api.scorecard.dev/projects/github.com/teeagohenrique/context-cockpit/badge)](https://scorecard.dev/viewer/?uri=github.com/teeagohenrique/context-cockpit)

> **North Star:** Before spending tokens, decide what AI needs to know, enforce explicit boundaries, and keep every decision, proposal, and outcome traceable.

**Context Cockpit** is a **local-first engineering intelligence and governance environment** oriented to projects. It connects **Intent → Knowledge & Epistemology → Decision → Authorization → Execution → Evidence & Outcome**, organizing versioned project memory, architectural decisions (ADRs), deterministic context compilation, mission boundaries, fail-closed cloud egress governance (Stage 6.3), observability & analytics (Stage 6.4), and isolated execution. Each stage has its own meaning and never automatically implies the next: intent does not grant authority; knowledge does not approve decisions; a decision does not grant authorization; authorization does not prove execution; execution does not prove an outcome.

> **Core Principle:** *Autonomy by default. Continuous governance. Self-correction before escalation. Human intervention by exception. Self-improvement never equals self-governance.*

---

## Why Context Cockpit?

Coding agents can generate code and run commands quickly, but reliable engineering breaks down when governance lives only inside prompt text:

1. **Unverified context:** agents rarely know which architectural decisions are active, superseded, or backed by evidence.
2. **Soft scope boundaries:** instructing an agent in prose not to touch a directory is not an OS security boundary.
3. **Conflated authority:** agent output is frequently treated as implicit permission to execute or integrate patches.
4. **Session amnesia:** decisions, constraints, failed attempts, and validation evidence vanish between chats and harnesses.

Context Cockpit separates **what a mission is allowed to know and do (Control Plane)**, **how external agents propose work (Agent Gateway)**, and **how authorized work is isolated and verified (Execution Runtime)**.

---

## Architecture

```mermaid
flowchart TB
  H["Human Operator<br/>Intent · Risk Boundaries · Exceptions"]
  UI["Local Web UI<br/>React · TypeScript"]

  subgraph CP["Control Plane (Python · FastAPI · SQLite)"]
    AUTH["Local Session & HTTP Boundary<br/>Single-Use Bootstrap · HttpOnly Cookie · CSRF"]
    MEM["Engineering Memory & ADRs<br/>Validity · Versioning · N3 Governance"]
    PLN["Controlled Planner & Context Compiler<br/>Deterministic Context Selection"]
    ME["MissionEnvelope<br/>allowed/forbidden paths · Integrity Hash"]
    DB[("Local SQLite<br/>Atomic Transactions · PRAGMA user_version")]
  end

  subgraph GW["Flow 1 — Agent Gateway (proposal_only)"]
    PS["AgentProposalService<br/>Fail-Closed Verification · resolution_kind"]
    AD["ExternalAgentAdapter<br/>Provider-Neutral Contract"]
    AG["External Harness / Agent<br/>OpenCodeAdapter (and future adapters)"]
  end

  subgraph RT["Flow 2 — Execution Runtime (Windows-Isolated)"]
    EX["MissionExecutorService<br/>Authorized Execution Only"]
    ISO["WorkspaceIsolation & Integration<br/>Scope · Drift · Repo Root Guard"]
    WIN["Windows Isolation<br/>AppContainer · Win32 ACL · Job Objects"]
  end

  EV["Evidence · Operational Signals · Evolution Snapshots"]

  H --> UI --> AUTH --> CP
  CP <--> DB
  MEM --> PLN --> ME
  ME -- "VALIDATED / AUTHORIZED" --> PS
  PS <--> AD
  AD <--> AG
  PS -- "patch_integrated = False" --> EV
  ME -- "Explicitly Authorized Execution" --> EX
  EX --> ISO --> WIN --> EV
  EV -. "Traceable feedback for future missions" .-> MEM
```

### Five-Role Governance Model

| Role | Responsibility |
|---|---|
| **Control Plane (Cockpit)** | Owns objectives, deterministic context, versioned memory, epistemology, decision validity, mission policies, egress governance, and traceability. |
| **Agent Gateway** | Provides provider-neutral contracts (`ExternalAgentAdapter`) to integrate external agents without delegating policy or approval authority. |
| **Harness / Agent** | Runs the operational coding loop, selects strategies/tools, checks work, and recovers from technical errors within delegated limits. |
| **Execution Runtime** | Enforces technical limits on files, processes, resources, and network according to the authorized execution profile. |
| **Human Operator** | Sets intent, acceptance criteria, and risk boundaries; intervenes only on genuine human decisions, policy exceptions, or out-of-authority actions. |

### Five Architectural Invariants

1. `intervention_required = False` does not imply `execution_authorized = True`.
2. `proposal_valid = True` does not imply `patch_integrated = True`.
3. Discovery or relevance of information never grants authority.
4. Operational autonomy never means unrestricted permission.
5. A valid proposal never means approved execution.

### Complementary Governance Principles

- **Self-correction before escalation**, strictly within previously authorized permissions.
- **Self-improvement never equals self-governance.**
- The Cockpit may identify failures and propose improvements, but cannot autonomously redefine policies, permissions, or authority.

### Knowledge, Epistemology & Dual UI Presentation

- **Epistemology & Governed Memory:** Distinguishes observed facts, inferences, hypotheses, established norms, approved decisions, and supporting evidence. Conceptually, **Governed Memory** is the versioned core of knowledge and the **Live Map** is a projection of project state (not an independent source of truth).
- **Dual UI Modes (Planned for Stage 7.0):** The interface will support **Normal Mode** (technical terminology) and **Fantasy Mode — Reino da Inteligência** (narrative presentation) over **100% the same neutral backend, APIs, and SQLite data**.

---

## Key Engineering Decisions & Trade-offs

| Area | Choice in Context Cockpit | Rationale & Explicit Trade-off |
|---|---|---|
| **Persistence** | Local SQLite (`PRAGMA user_version = 21`) + `BEGIN IMMEDIATE` | Core continuity, memory, auditability, and governance infrastructure at zero operational cost (`LOCAL_ONLY`); enforces atomic transitions (`409 Conflict` on race/hash mismatch) without holding DB transactions open during slow external agent calls. |
| **Local Auth** | In-memory single-use `bootstrap_code` → `HttpOnly; SameSite=Strict` cookie | Blocks unauthenticated local processes on `127.0.0.1` for 38/38 mutable/executable HTTP routes (`require_session`) without persisting secrets to disk; local `GET` routes remain unauthenticated at this stage, and `human_confirmation_evidence = None` is recorded until an independent confirmation channel exists. |
| **Agent Integration** | Neutral `ExternalAgentAdapter` in `proposal_only` + typed `resolution_kind` | Decouples proposal verification from execution authority and replaces repetitive human click-approvals with exception-based escalation (`CONTINUE_AUTONOMOUSLY`, `RETRY_AUTONOMOUSLY`, `BLOCK_EFFECT`, `REQUEST_HUMAN_DECISION`, `STOP_MISSION`). |
| **Filesystem & Process Containment** | Canonical `repo_root_guard` (`FILE_ATTRIBUTE_REPARSE_POINT` / `is_junction` on Windows) + POSIX `dir_fd` / `O_NOFOLLOW` + Win32 Job Objects | Defends against NTFS directory junctions, symlinks, path traversal, and orphaned child processes at the OS layer rather than trusting prompt instructions. |
| **Context Retrieval** | Deterministic compilation (ADRs, approved memory, hashes) instead of mandatory RAG | Semantic similarity is not validity or authorization; avoids vector-DB complexity until empirical gaps justify hybrid/semantic retrieval. |

---

## Threat Model & Security Boundaries

> Security controls are complementary — no single hash, validator, sandbox, or static analysis pass makes a system secure on its own.

| Threat / Vector | Implemented Control | Explicit Boundary / Limitation |
|---|---|---|
| **Local process self-authorizing via loopback API** | Bind restricted to `127.0.0.1`; single-use atomic `bootstrap_code` (`threading.Lock` + `hmac.compare_digest` + TTL); in-memory `HttpOnly; SameSite=Strict` session + CSRF checks + `POST /api/session/logout`; server-side audit fields (`human_confirmation_evidence = None`). | Processes running under the same OS user account share user-level OS trust boundaries; full process isolation requires running external agents under AppContainer or a separate low-privilege account. |
| **Path traversal, symlink, or NTFS junction escape** | `repo_root_guard` enforces strict containment under `project.source_root` (`os.path.realpath`, canonical prefix, `Path.is_symlink()`, plus `Path.is_junction()` and `FILE_ATTRIBUTE_REPARSE_POINT` on Windows). Separately, POSIX resource reading in `skill_resources.py` uses `dir_fd` + `O_NOFOLLOW` + `O_DIRECTORY` + `fstat`/`S_ISREG` (and `workspace_isolation.py` uses `O_NOFOLLOW` + `S_ISREG`). | `repo_root_guard` validates `repo_root` paths against `project.source_root`; POSIX `dir_fd`/`O_NOFOLLOW` guards apply to file-reading operations in `skill_resources.py` and `workspace_isolation.py`. |
| **Uncontrolled agent output or orphan processes** | `AgentProposalService` enforces fail-closed validation (deterministic request/context/output hashes, `detect_secrets`, path scope); `OpenCodeAdapter` enforces fail-closed NDJSON parsing and deterministic Win32 Job Object teardown. Execution Runtime on Windows uses AppContainer, Win32 ACLs, and Job Objects (`503` on non-Windows). | `OpenCodeAdapter` (`opencode v2.3.0`) operates in `proposal_only` (`patch_integrated = False`) and has been validated with provider-scoped credentials under `CLOUD_ALLOWLISTED` (`LOCAL_ONLY` sealed); it runs without AppContainer or OS-level network block (relying on `opencode.json` `deny_all`, empty `_oc_work`, `_build_minimal_env`, and Win32 Job Object), with residual risks and the post-H1 *Local Credential-Injecting Egress Proxy* plan documented in [H0 Guarantees & Limitations](docs/H0_GARANTIAS_E_LIMITACOES.md). |
| **Sensitive data egress to cloud LLM providers** | **Implemented in Stage 6.3 (`main`):** fail-closed pre-egress policy (`LOCAL_ONLY` vs. `CLOUD_ALLOWLISTED`), append-only `egress_authorizations`/`egress_decisions`, physical exclusion of `forbidden_paths` before workspace exposure, and single-use `package_hash` seal (`human_confirmation_evidence`). | Core Cockpit runs 100% local in `LOCAL_ONLY` with zero LLM API keys or cloud costs. Additional external cloud providers remain gated behind Stage 6.3 controls and future practical validation. |

---

## Governed Access Layer & Cockpit Context MCP (ADR-019)

The **Governed Access Layer (GA)** and the thin **MCP stdio** adapter ([ADR-019](docs/ADR/ADR-019-governed-access-layer-mcp.md), Stages D–G) expose read-only institutional context over SQLite without granting write or execution authority:

- **`get_project_brief`** — project summary, active stages, and governance state.
- **`get_envelope_state`** — current state and integrity metadata of `MissionEnvelope` records.
- **`get_governed_knowledge`** — V1 read access for `decisions`, `memories`, and `evidence` with explicit epistemic metadata (`integrity`, `verification`, `validity`, `approval`, `confidence`).
- **`get_compiled_context`** — serves exclusively approved and frozen `Package` snapshots from SQLite (never live compilation), verifying snapshot/package integrity, re-rendering Markdown from the validated snapshot, and attaching `premise_manifest` and indicative `drift`.

All four tools are **read-only over domain data** (`readOnlyHint=True`; `readOnlyHint` is descriptive metadata, not an authorization boundary). Accesses are recorded in the append-only `mcp_audit_events` table, and `get_compiled_context` responses are bounded by `EgressPolicy.max_egress_bytes` (default `524,288` bytes, configured floor `2,048` bytes) applied to the serialized `TextContent.text` payload. Neither `premise_manifest`, `drift`, `EgressPolicy`, nor audit logging grants operational authority.

### Five Explicit Security Boundaries

1. **MCP reading is not authorization:** Delivering governed context never authorizes an agent to modify files, run commands, or perform project operations.
2. **CI is not real runtime:** Contracts D–G and session hardening are validated by automated suites and CI, and the Stage F C4 smoke test validated MCP stdio protocol calls via the Python SDK; end-to-end validation with a real external **MCP stdio** client/agent and the **H1 A/B experiment** remain **pending**.
3. **Local threat model:** `38/38` mutable/executable HTTP routes enforce `require_session`, whereas local `GET` routes remain unauthenticated at this stage. Local session auth does not protect against direct access to the SQLite file by processes under the same OS user account, and authentication does not equal mandate-based authorization.
4. **Path and command enforcement:** `allowed_write_paths`, `forbidden_paths`, positive `allowed_read_paths` materialization, and structured `allowed_commands` matching are enforced in Flow 2 (`H0.2a`), alongside pre-hashed verification snapshots in a second AppContainer (`H0.2b`). See [H0 Guarantees & Limitations](docs/H0_GARANTIAS_E_LIMITACOES.md) for the exact boundaries and residual risks.
5. **Local harness:** `POST /api/harness/execute-python` (1) requires a valid local session (`require_session`), (2) remains disabled by default via `COCKPIT_HARNESS_ENABLED`, (3) uses AppContainer on Windows (not an absolute isolation guarantee on its own), and (4) does not yet have mandate-based autonomy governance.
6. **Execution MCP server:** Disabled by default in the local entrypoint; enabled only when `COCKPIT_MCP_ENABLED` is `"1"` or `"true"`. Requires the optional `.[mcp]` extra (`pip install -e .[mcp]`); if `COCKPIT_MCP_ENABLED` is set without `mcp` installed, startup fails fast before serving requests.

---

## Current Maturity & Roadmap

> Milestones are not declared complete solely because code exists — completion requires automated tests, verified security boundaries, and documented evidence. UI screenshots are intentionally omitted until the Stage 7.0 layout stabilizes.

| Milestone / Capability | Scope | Current Status |
|---|---|---|
| **L1–L4 + N3 (ADR-018)** | Versioned Engineering Memory, ADRs, deterministic context compiler, Controlled Planning, `MissionEnvelope`, Operational Signals, Evolution Snapshots, React UI | **Implemented on `main`** |
| **5B — Runtime & OpenCode Adapter** | `MissionExecutorService`, `WorkspaceIsolation`, `WorkspaceIntegration`, Windows Runtime (AppContainer / ACL / Job Object), `OpenCodeAdapter` (`proposal_only`) | **Implemented on `main`** (Windows-native Runtime; non-Windows returns `503` on execution route) |
| **5C — Local Comparative Validation** | Blind A/B experimental protocol v1.0 and baselines (`init-t1`–`init-t4`) | **Paused / Inconclusive** (local execution environment limits) |
| **6.2 — Gateway, HTTP Boundary & Guard Hardening** | Neutral `agent_gateway.py`, single-use bootstrap `HttpOnly` session, CSRF, atomic SQLite authorization, `AgentProposalService`, canonical `repo_root_guard` (PR #20) | **Implemented on `main`** |
| **6.3 — Cloud Egress Governance** | Fail-closed `LOCAL_ONLY` / `CLOUD_ALLOWLISTED` policy, data classification, physical exclusion of `forbidden_paths`, single-use seal, append-only egress audit (`user_version = 19`) | **Implemented on `main`** (with documented `OpenCodeAdapter` residual risks) |
| **6.4 (6.4A–D) — Observability, Correlation & Analytics** | `proposal_attempts`, `run_skill_usages`, `/propose` ↔ `/execute` correlation, fail-closed NDJSON metrics parser, pure `ObservabilitySummary`, `/observability`, signals & anti-false-delta snapshots (`user_version = 20`) | **Implemented on `main`** (PR #33) |
| **D–G — Governed Access Layer & Context MCP (`ADR-019`)** | Read-only GA + MCP stdio server (`get_project_brief`, `get_envelope_state`, `get_governed_knowledge`, `get_compiled_context`), `mcp_audit_events`, `premise_manifest`, indicative `drift`, `EgressPolicy.max_egress_bytes` (floor `2048`), `user_version = 21`, plus N3/evidence integrity hardening (PR #38) | **Implemented on `main`** (PRs #36–#39; C4 protocol smoke test via Python SDK/stdio; real agent runtime validation pending) |
| **Control Plane Session Hardening** | `38/38` mutable/executable HTTP routes protected by `require_session`, mandatory `LocalSessionManager` in routers, `fetchWithSession` + `401` UI feedback, introspective route guard | **Implemented on `main`** (PR #40; introspective guard executed on `fastapi==0.168.0`; `>=0.115.12,<1.0` minimum `0.115.12` not executed) |
| **H0 — Governed Autonomy Foundation (`ADR-020`)** | Continuous mandate decision revalidation (`H0.1`), Windows AppContainer/ACL/Job Object containment and cleanup retry (`H0.0`, Stage 3), positive read materialization, `allowed_commands` and egress decoupling (`H0.2a`), independent 2nd-AppContainer verification with pre-hashed snapshots and `self_modified_oracle` (`H0.2b`), plus Etapa 2 real Windows end-to-end vertical demonstration (AppContainer #1 + #2 `H0.2b` + `APPLIED` integration) and `PROVIDER_REPORTED` telemetry validation on `opencode v2.3.0` (`tokens_in == input_uncached`) | **Implemented on `main`** (with explicit scope boundaries and residual risks documented in [H0 Guarantees & Limitations](docs/H0_GARANTIAS_E_LIMITACOES.md)) |
| **6.5–6.6 — Experimentation & Deterministic Distillation** | Evidence-gated experimentation, governed evolution, efficiency and deterministic distillation | **Planned** (post-H1) |
| **7.0 — Real Observatory & Dual UI Modes** | Unified **Normal Mode** ↔ **Fantasy Mode (*Reino da Inteligência*)** UI over the same neutral backend | **Planned** |
| **Upcoming Horizon (Pre-H1 & H1)** | Next active gate under Feature Freeze: **Controlled H1 A/B Experiment** (5 paired real tasks / 10 runs) before `ADR-021` (external MCP stdio client validation also pending) | **Next Gate / In Preparation** |

---

## Tech Stack

- **Backend:** Python 3.11+ (CI/Linux matrix validated on `3.12` and `3.13` behind the required `backend` gate), FastAPI (`>=0.115.12,<1.0`; CI and introspective route guard validated on `fastapi==0.168.0`, minimum `0.115.12` not executed), Pydantic, SQLite (`PRAGMA user_version = 21` migrations)
- **Frontend:** React, TypeScript, Vite, Vitest
- **Quality & Security:** Continuous verification via `pytest` (`>= 80%` backend coverage gate in CI), `Vitest`, `Ruff`, TypeScript (`tsc`), Vite production build, GitHub Actions CI, CodeQL (Python + JS/TS), and OpenSSF Scorecard
- **Windows Runtime Isolation:** AppContainer, Win32 ACLs (`win_acl`), Job Objects, `FILE_ATTRIBUTE_REPARSE_POINT`

---

## Getting Started

### Requirements

- Python compatible with `pyproject.toml` (3.11+; tested on `3.12` and `3.13` in Linux CI)
- Node.js 24 LTS (>= 24.15.0, < 25) & npm (for building and testing the React frontend)
- Git
- Windows 10/11 (required only for Win32 AppContainer / Job Object execution; Control Plane, API, frontend, and domain tests run on both Linux and Windows)

### 1. Install

```bash
python -m pip install -e ".[api,dev]"
npm --prefix frontend ci
npm --prefix frontend run build
```

### 2. Run Locally

```bash
python -m cockpit --open
```

The server binds exclusively to `127.0.0.1` and prints a single-use bootstrap URL (`http://127.0.0.1:8000/?bootstrap=<code>`) to establish your in-memory `HttpOnly` session cookie before redirecting to `/`. No LLM API key is required to run the core Cockpit.

> Do not expose the local development server directly to an external network.

### 3. Run Verification Suites

```bash
pytest -q
ruff check src tests examples
npm --prefix frontend test
npm --prefix frontend run build
```

---

## Local Data & Backups

All local projects, memories, decisions, envelopes, and evidence live in a single SQLite file ignored by Git: `data/cockpit.db`. Schema upgrades run atomically via `PRAGMA user_version`.

Backup (PowerShell — stop the server first with `Ctrl+C`):

```powershell
Copy-Item data\cockpit.db "data\cockpit-backup-$(Get-Date -Format yyyyMMdd-HHmm).db"
```

To restore, stop the server and replace `data\cockpit.db` with your backup copy.

---

## Documentation

Supporting specifications and architectural records live in `docs/` (some internal design documents are maintained in Portuguese):

- [Product Vision](docs/VISION.md)
- [Product Principles & Hypotheses](docs/PRINCIPIOS_HIPOTESES_PRODUTO.md)
- [Product Roadmap](docs/ROADMAP.md)
- [Product & Engineering Specification (Historical MVP Baseline)](docs/PRODUCT_SPEC.md)
- [Reino da Inteligência Institutional Project (Fantasy / Normal UI Modes)](docs/PROJETO_INSTITUCIONAL_REINO.md)
- [Domain Model](docs/DOMAIN_MODEL.md)
- [Architecture Contracts](docs/architecture/CONTRACTS.md)
- [Architecture Decision Records (ADRs)](docs/ADR/)
- [ADR-019: Governed Access Layer & Cockpit Context MCP](docs/ADR/ADR-019-governed-access-layer-mcp.md)
- [ADR-020: Autonomia Governada — Mandato, Execução, Verificação e Integração](docs/ADR/ADR-020-autonomia-governada.md)
- [H0 Guarantees & Limitations](docs/H0_GARANTIAS_E_LIMITACOES.md)
- [Security Policy](SECURITY.md)
- [Contributing Guide](CONTRIBUTING.md)
