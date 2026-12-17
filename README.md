# Context Cockpit (`cockpit-context`)

[![CI](https://github.com/teeagohenrique/context-cockpit/actions/workflows/ci.yml/badge.svg)](https://github.com/teeagohenrique/context-cockpit/actions/workflows/ci.yml)
[![CodeQL](https://github.com/teeagohenrique/context-cockpit/actions/workflows/codeql.yml/badge.svg)](https://github.com/teeagohenrique/context-cockpit/actions/workflows/codeql.yml)
[![OpenSSF Scorecard](https://api.scorecard.dev/projects/github.com/teeagohenrique/context-cockpit/badge)](https://scorecard.dev/viewer/?uri=github.com/teeagohenrique/context-cockpit)

> **Autonomy by default. Continuous governance. Self-correction before escalation. Human intervention by exception.**

Context Cockpit is a **local-first engineering intelligence and context governance layer** for AI-assisted software development. It organizes verified project facts, architectural decisions (mini-ADRs), engineering memory, controlled mission plans, skill resources, and execution evidence in SQLite, compiles deterministic context routes (**Focus** vs. **Coverage**) under an explicit token budget, and enforces strict boundaries between context preparation, agent proposals, isolated execution, and human integration.

---

## Architecture & Flow Separation

The system separates five responsibilities — **Control Plane**, **Agent Gateway**, **Harness / Agent**, **Execution Runtime**, and **Human Operator** — and keeps **`proposal_only`** strictly isolated from **Windows execution**:

```mermaid
flowchart LR
  subgraph ControlPlane["Control Plane (Local-First Governance)"]
    ME["MissionEnvelope"]
    APS["AgentProposalService"]
    EV["Evidence (SQLite)"]
    ME --> APS
    APS --> EV
  end

  subgraph Gateway["Flow 1: Proposal Only (No Code Execution / No Patch Integration)"]
    AG["Agent Gateway (ExternalAgentAdapter)"]
    EXT["External Harness / Agent"]
    APS <--> AG
    AG <--> EXT
  end

  subgraph Runtime["Flow 2: Execution Runtime (Windows-Only)"]
    EXE["POST /api/envelopes/{id}/execute"]
    AC["AppContainer + win_acl + Win32 Job Objects"]
    INT["Human Integration Decision"]
    EXE --> AC --> INT
  end
```

- **Flow 1 (`proposal_only`):** `AgentProposalService` compiles governed context, delegates through the neutral `Agent Gateway` to an external harness/agent, validates scope/paths/secrets autonomously, and persists `Evidence`. External agents never call `AgentProposalService` directly, `proposal_only` never executes code, and `proposal_valid = True` never implies `patch_integrated = True`.
- **Flow 2 (Execution Runtime):** Effective code execution requires an explicitly authorized `MissionEnvelope` and runs inside Windows isolation controls (`AppContainer`, `win_acl`, Win32 Job Objects). On non-Windows platforms, the execution route intentionally returns HTTP `503`.

---

## Visual Walkthrough (Synthetic Demo Project)

| Engineering Memory & Decisions | Controlled Planning & MissionEnvelope | Signals & Evolution Snapshots |
| :---: | :---: | :---: |
| ![Engineering Memory and Decisions](docs/assets/01-memory-and-decisions.png) | ![Mission Envelope](docs/assets/02-mission-envelope.png) | ![Signals and Evolution](docs/assets/03-signals-evolution.png) |

---

## Quickstart (Local)

### 1. Install dependencies & build frontend
```bash
python -m pip install -e ".[api,dev]"
npm --prefix frontend ci
npm --prefix frontend run build
```

*(Optional: populate the synthetic `User Management API` demo project with `python examples/user-management-api/seed.py`.)*

### 2. Start the local server
```bash
python -m cockpit --open
```

- By default, the server binds exclusively to loopback (`127.0.0.1:8000`) and rejects non-loopback `--host` values.
- `--open` opens the temporary, **single-use** bootstrap URL (`http://127.0.0.1:8000/?bootstrap=<code>`) printed in the terminal to establish an authenticated browser session.
- Opening bare `http://127.0.0.1:8000` without the bootstrap URL or an active session cookie does **not** authenticate the browser; protected API routes fail closed with HTTP `401`.

---

## Security & Platform Boundaries

- **Local session trust boundary:** Ephemeral in-memory session manager, single-use `bootstrap_code`, `HttpOnly; SameSite=Strict` session cookie, logout revocation, CSRF/origin checks, loopback-only bind (`127.0.0.1`), and server-side audit fields. In the current local session mechanism, `human_confirmation_evidence` remains `None` (the session authenticates the local browser session, not independent physical human identity).
- **Path & repository containment:** L3 `/propose`, `/execute`, and `/integrate` routes validate `repo_root` against `project.source_root` stored in SQLite (`repo_root_guard.py`), rejecting path traversal, out-of-root paths, and symlinks.
- **Secret scanning:** `detect_secrets()` inspects outputs and payloads before persistence, without claiming full semantic data-classification coverage.
- **Transactional SQLite persistence:** State, envelopes, transitions, and append-only audit events are persisted in `data/cockpit.db` with atomic migrations (`database/migrations/001`–`018`).
- **Platform isolation scope:** `AppContainer`, `win_acl`, and Win32 Job Objects are **Windows-only** controls; non-Windows hosts intentionally return HTTP `503` on execution routes. Local OS isolation is defense-in-depth, not absolute, and cloud egress governance (`Stage 6.3`) is a future milestone.

---

## Maturity & Verification (`main` `6811bb8`)

Verified on Ubuntu CI (`main` `6811bb8`):
- **Backend:** `398` passed, `1` skipped (`83.83%` coverage, threshold `>= 80%`) via `pytest -v --cov=cockpit --cov-fail-under=80`
- **Lint:** `ruff check src tests examples`
- **Frontend:** `67` component tests (`17` test files) passed via `npm --prefix frontend test`, and `npm --prefix frontend run build` (`tsc && vite build`) passed

Current roadmap status (see [ROADMAP](docs/ROADMAP.md)):
- **Stage 5C (Local Comparative Evaluation):** Paused / Inconclusive due to local hardware limits.
- **Stage 6.3 (Cloud Egress Governance):** Future milestone (`local_only` vs. `cloud_allowlisted`, pre-egress classification, physical exclusion of `forbidden_paths`, `egress_authorization_ref` <-> `context_hash` audit).
- **Second harness / SQLite Knowledge Graph / RAG:** Future and conditional on empirical evidence from real-world usage.

---

## Documentation

- [Product Vision](docs/VISION.md)
- [Product Principles & Hypotheses](docs/PRINCIPIOS_HIPOTESES_PRODUTO.md)
- [Strategic Roadmap & Maturity Matrix](docs/ROADMAP.md)
- [Product & Engineering Spec](docs/PRODUCT_SPEC.md)
- [Domain Model & Contracts](docs/DOMAIN_MODEL.md)
- [Architecture Contracts](docs/architecture/CONTRACTS.md)
- [Architecture Decision Records (`docs/ADR/`)](docs/ADR/)
- [Security Policy](SECURITY.md)
- [Contributing Guide](CONTRIBUTING.md)
