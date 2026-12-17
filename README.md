<div align="right">

**English** | [Português (Brasil)](README.pt-BR.md)

</div>

# Context Cockpit

### Local-First Engineering Intelligence & Context Governance for Autonomous Coding Agents

[![CI](https://github.com/teeagohenrique/context-cockpit/actions/workflows/ci.yml/badge.svg)](https://github.com/teeagohenrique/context-cockpit/actions/workflows/ci.yml)
[![CodeQL](https://github.com/teeagohenrique/context-cockpit/actions/workflows/codeql.yml/badge.svg)](https://github.com/teeagohenrique/context-cockpit/actions/workflows/codeql.yml)
[![OpenSSF Scorecard](https://api.scorecard.dev/projects/github.com/teeagohenrique/context-cockpit/badge)](https://scorecard.dev/viewer/?uri=github.com/teeagohenrique/context-cockpit)

> **North Star:** Before spending tokens, decide what AI needs to know, enforce explicit boundaries, and keep every decision, proposal, and outcome traceable.

**Context Cockpit** is not another coding agent or generic RAG wrapper. It is a **local-first engineering intelligence and governance layer** that organizes versioned project memory, architectural decisions (ADRs), deterministic context compilation, mission boundaries, fail-closed proposal verification, and OS-level execution isolation.

> **Core Principle:** *Autonomy by default. Continuous governance. Self-correction before escalation. Human intervention by exception.*

![Context Cockpit — Engineering Memory & Decisions](docs/assets/01-memory-and-decisions.png)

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
| **Control Plane (Cockpit)** | Owns objectives, deterministic context, versioned memory, decision validity, mission policies, scope, and traceability. |
| **Agent Gateway** | Provides provider-neutral contracts (`ExternalAgentAdapter`) to integrate external agents without delegating policy or approval authority. |
| **Harness / Agent** | Runs the operational coding loop, selects strategies/tools, checks work, and recovers from technical errors within delegated limits. |
| **Execution Runtime** | Enforces technical limits on files, processes, resources, and network according to the authorized execution profile. |
| **Human Operator** | Sets intent, acceptance criteria, and risk boundaries; intervenes only on genuine human decisions, policy exceptions, or out-of-authority actions. |

### Non-Negotiable Invariants

1. **Operational autonomy never equals implicit approval.**
2. `intervention_required = False` does not imply `execution_authorized = True`.
3. `proposal_valid = True` does not imply `patch_integrated = True`.
4. Semantic relevance, discovery, or recommendation never grants authority.
5. Recoverable technical errors within policy should be handled autonomously before escalating to a human.

---

## Key Engineering Decisions & Trade-offs

| Area | Choice in Context Cockpit | Rationale & Explicit Trade-off |
|---|---|---|
| **Persistence** | Local SQLite + `BEGIN IMMEDIATE` + `PRAGMA user_version` | Zero external infrastructure and local-first ownership; enforces atomic transitions (`409 Conflict` on race/hash mismatch) without holding DB transactions open during slow external agent calls. |
| **Local Auth** | In-memory single-use `bootstrap_code` → `HttpOnly; SameSite=Strict` cookie | Blocks unauthenticated local processes on `127.0.0.1` without persisting secrets to disk; records `human_confirmation_evidence = None` until an independent confirmation channel exists. |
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
| **Uncontrolled agent output or orphan processes** | `AgentProposalService` enforces fail-closed validation (deterministic request/context/output hashes, `detect_secrets`, path scope); `OpenCodeAdapter` enforces fail-closed NDJSON parsing and deterministic Win32 Job Object teardown. | `OpenCodeAdapter` operates strictly in `proposal_only` mode (`patch_integrated = False`). |
| **Sensitive data egress to cloud LLM providers** | Planned for Milestone 6.3 (pre-egress policy, independent data classification, physical exclusion of `forbidden_paths` during workspace materialization, and Runtime network verification). | Not yet implemented as a cloud-security guarantee. Core Cockpit runs locally with zero LLM API keys required. |

---

## Interface Walkthrough

All captures below were taken from the running local application using synthetic demo data.

| Mission Envelope & Scope Governance (L3) | Operational Signals & Evolution (L4) |
|---|---|
| ![Mission Envelope](docs/assets/02-mission-envelope.png) | ![Operational Signals & Evolution](docs/assets/03-signals-evolution.png) |

---

## Current Maturity & Roadmap

> Milestones are not declared complete solely because code exists — completion requires automated tests, verified security boundaries, and documented evidence.

| Milestone / Capability | Scope | Current Status |
|---|---|---|
| **L1–L4 + N3 (ADR-018)** | Versioned Engineering Memory, ADRs, deterministic context compiler, Controlled Planning, `MissionEnvelope`, Operational Signals, Evolution Snapshots, React UI | Integrated on `main` |
| **5B — Runtime & OpenCode Adapter** | `MissionExecutorService`, `WorkspaceIsolation`, `WorkspaceIntegration`, Windows AppContainer / ACL / Job Object teardown, `OpenCodeAdapter` (`proposal_only`) | Integrated (Windows-native Runtime; non-Windows returns `503` intentionally on execution route) |
| **5C — Local Comparative Validation** | Blind A/B experimental protocol v1.0 and baselines (`init-t1`–`init-t4`) | Paused / Inconclusive (local execution environment limits; no conclusive A/B claim) |
| **6.2 — Gateway, HTTP Boundary & Guard Hardening** | Neutral `agent_gateway.py`, single-use bootstrap `HttpOnly` session, CSRF, atomic SQLite authorization, `AgentProposalService` (`resolution_kind`), canonical `repo_root_guard` with Windows junction/reparse-point detection (PR #20) | Integrated on `main` (`405` backend test items, `67` frontend tests, `>= 80%` CI coverage gate, CI & CodeQL passing, OpenSSF Scorecard `7.1/10`) |
| **6.3 — Cloud Egress Governance** | Pre-delegated egress policy, data classification, pre-egress inspection, physical exclusion of `forbidden_paths` before workspace exposure, effective Runtime network controls | Next milestone |
| **Practical Validation** | Real-world task evaluation comparing governed workflow against native harness workflows (`AGENTS.md` + `git worktree`) | Planned after Milestone 6.3 |
| **6.4+ — Conditional Evolution** | Second external harness, lightweight SQLite knowledge/impact graph (read-only for agents), semantic retrieval/RAG only if justified by measurable gaps | Planned (evidence-gated) |

---

## Tech Stack

- **Backend:** Python 3.11+ (CI validated on 3.12), FastAPI, Pydantic, SQLite (`PRAGMA user_version` migrations)
- **Frontend:** React, TypeScript, Vite, Vitest
- **Quality & Security:** Pytest (`405` items, `>= 80%` coverage gate in CI), Ruff, Vitest (`17` suites / `67` tests), GitHub Actions CI, CodeQL (Python + JS/TS), OpenSSF Scorecard (`7.1/10`)
- **Windows Runtime Isolation:** AppContainer, Win32 ACLs (`win_acl`), Job Objects, `FILE_ATTRIBUTE_REPARSE_POINT`

---

## Getting Started

### Requirements

- Python compatible with `pyproject.toml` (3.11+; tested on 3.12 in CI)
- Node.js & npm (for building and testing the React frontend)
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
- [Product & Engineering Specification](docs/PRODUCT_SPEC.md)
- [Domain Model](docs/DOMAIN_MODEL.md)
- [Architecture Contracts](docs/architecture/CONTRACTS.md)
- [Architecture Decision Records (ADRs)](docs/ADR/)
- [Security Policy](SECURITY.md)
- [Contributing Guide](CONTRIBUTING.md)
