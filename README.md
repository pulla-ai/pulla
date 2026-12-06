<div align="center">

# Pulla

### Enterprises need AI — not "clever people" pre-defining workflows.

*Self-hosted, source-available pull-based AI work orders — real file deliverables, sealed enterprise connectors, human confirmation, and native MCP access.*

[![License](https://img.shields.io/badge/license-Pulla%20Community%20(Source--Available)-2F5D42?style=flat-square)](LICENSE)
[![Python](https://img.shields.io/badge/python-3.11%2B-1C1917?style=flat-square)](pyproject.toml)
[![Docker](https://img.shields.io/badge/Docker-Compose-1C1917?style=flat-square)](docker-compose.yml)
[![MCP](https://img.shields.io/badge/MCP-Server%20%2B%20Apps-2F5D42?style=flat-square)](docs/MCP_SERVER.md)
[![CI](https://img.shields.io/badge/CI-checks-2F5D42?style=flat-square)](.github/workflows/ci.yml)

**English** · [简体中文](README_CN.md)

[Quick Start](#quick-start) · [Why Pulla](#why-pulla) · [How It Works](#how-a-work-order-runs-in-30-seconds) · [Personal Agent (MCP)](#bring-your-own-agent-via-mcp) · [Screenshots](#screenshots) · [Docs](#documentation)

</div>

---

![Conventional workflow DAG vs Pulla work order](docs/assets/architecture-vs-workflow.png)

![Pulla demo](docs/assets/demo.gif)

## Quick Start

### One-Line Docker Install (Recommended)

Includes **Pulla**, **PostgreSQL 16**, and the pre-built **Sandbox Runner** image — no local builds required.

```sh
curl -fsSL https://raw.githubusercontent.com/pulla-ai/pulla/main/install.sh | sh
# China mirror (ACR acceleration):
curl -fsSL https://raw.githubusercontent.com/pulla-ai/pulla/main/install.sh | MIRROR=cn sh
```

### Your First 3 Minutes

1. Open **`http://localhost:8780`** and create the first Super Administrator (switch between **EN / 中文** right from the top corner).
2. Click **"Import & try demo orders"** — **works immediately even before configuring a model API key**:
   - **Release Delivery Demo**: deliver files from two bundled sources, revise step 1, and watch downstream steps reset automatically.
   - **Expense Booking Demo**: inspect a simulated budget, confirm a 128 CNY write action, and open the verified receipt.
3. Connect your model provider (DeepSeek / OpenAI / Anthropic / OpenRouter / Ollama), then design your first template or import a ready-made connector pack from [`examples/connectors/`](examples/connectors/README.md).

<details>
<summary><strong>Standard Docker Compose or Local Source Development</strong></summary>

**Docker Compose:**
```sh
git clone https://github.com/pulla-ai/pulla.git && cd pulla
cp .env.example .env
docker compose up -d
```

**Local Source (defaults to zero-config SQLite):**
```sh
uv sync --extra server --extra harness --extra postgres --extra dev
npm --prefix web ci && npm --prefix web run build && npm --prefix web run build:mcp-apps
INSTALL_BROWSER=1 docker/runner/build.sh
PULLA_DOCKER_IMAGE=pulla-runner:latest uv run --no-sync pulla-server --data var/pulla --static web/dist
```

See [docs/QUICKSTART.md](docs/QUICKSTART.md) for upgrades, backups, hardening, and PostgreSQL configuration.

</details>

---

## Why Pulla?

Real company work is messy. When teams try to tame messy operations by wiring fragile flowcharts and 100 edge-case rules, the rules themselves amplify the chaos — and drain the AI's intelligence into obeying brittle SOPs.

**Pulla flips enterprise AI from Push to Pull.** Instead of hard-coding every branch and retry path, a Pulla work order declares only three objective boundaries:

1. **The business intent** — what outcome this order exists to achieve.
2. **Real file deliverables** — which openable original files each step must leave behind.
3. **Human confirmation boundaries** — which external system writes require a real person to inspect and approve.

Everything in between stays open for the person and the agent to explore freely.

| | Conventional Workflow DAG | Pulla Work Order |
| :--- | :--- | :--- |
| **What you design** | Hard-coded calls, branches, and JSON glue | Intent, required file deliverables, and confirmation boundaries |
| **Who solves the problem** | The flowchart author ahead of time | The operator and the agent exploring together |
| **When upstream facts change** | Fragile manual replay logic | Editing an upstream file automatically resets affected downstream steps |
| **What survives for colleagues** | Ephemeral chat text or execution logs | Versioned orders, original files (SHA-256), and verified external receipts |

---

## How a Work Order Runs in 30 Seconds

Whether it is a 50-step month-end financial close, procurement payout, or release bundle:

1. **Start from a template** — Open an order directly in the Pulla workbench (or let your personal agent suggest a matching published template).
2. **Work freely, deliver real files** — Explore data, run scripts, or browse internal portals inside an isolated per-account sandbox container. Every step requires real, openable files — never hand-wavy chat summaries.
3. **Revise freely without breaking state** — Spot an error in step 1? Upload a new revision; Pulla preserves the old snapshot and resets only the affected downstream steps.
4. **Confirm external writes & archive** — Before touching ERP, CRM, GitHub, or Feishu, Pulla renders a **Before → After** proposal. A human approves execution, stores the real external receipt, and archives the originals for teammates to continue from.

---

## Bring Your Own Agent via MCP

Don't force engineers or analysts to abandon the tools they already love. Pulla ships a built-in **MCP Server + MCP Apps** layer alongside its own web workbench:

- **Works with Cursor, Claude Code, Codex, and Antigravity** — Generate a personal config in **Settings → External Agent Access (MCP)** and paste it directly into your client.
- **Inline confirmation cards** — MCP Apps-compatible hosts render live work-order progress and **human confirmation cards** right inside the chat; terminal clients receive direct links to the exact same order.
- **Built-in philosophy skill** — Clients that support local skills can install `pulla://skill/SKILL.md` in one step so your agent naturally follows Pull-based delivery instead of turning tasks into rigid workflows.
- **Per-user system credentials** — External connectors authenticate using encrypted enterprise slots or the operator's own personal credentials, never leaking shared admin secrets.

👉 [Connect your Personal Agent (MCP Setup Guide)](docs/MCP_SERVER.md)

---

## Built for Real Teams

- **File Iron Law** — Every step (`delivery`, `capture`, `action`) archives real files with content digests and revision history. No empty placeholders, no audit-theater boilerplate.
- **Enterprise Connectors (Isolated from Daily MCP)** — Organize external systems with host allowlists, encrypted test/prod credentials, typed custom parameter bindings (`HTTP`, `MCP`, `Python`), and zero-secret `.connector.json` packs. Daily chat MCP tools stay cleanly separated from work-order connectors.
- **Irreversible Write Safety** — Human-confirmed dispatch with idempotency keys. If an external API times out with an unknown outcome, Pulla enters read-only reconciliation instead of blindly double-sending.
- **Lightweight Enterprise Governance** — Combine 5 module admin roles (`Super`, `Template`, `Connector`, `Skill`, `MCP`), organize teams with flat groups, tag templates, and enforce **strict cross-department archive isolation** (if you cannot access a template, you cannot see colleagues' orders or files under it).
- **Per-Account Sandbox Containers & Bilingual UI** — Every user gets an isolated Docker sandbox (`/pulla/*` virtual workspace + Chromium profile) and one-click **English / 简体中文** UI switching.

> **Runs reliably on affordable models — no frontier lock-in.**
> Start with cost-effective models like `deepseek-v4.1-flash` (multi-model per provider card supported). In a reproducible local benchmark, `deepseek-v4.1-flash` generated, cross-checked (source ID + closing balance), and delivered **50 sequential reconciliation originals in 97.6 seconds** with 100% engine acceptance. [Reproduce the check →](scripts/check-long-order.py)

## Screenshots

**Work order delivery & verified external receipt**
![Work order delivery workbench](docs/assets/work-order.png)

**Enterprise connectors — host allowlists, encrypted credential slots, and typed capabilities**
![Enterprise connector and human confirmation](docs/assets/connector-review.png)

**Pull work-order template studio — real files & human confirmation boundaries**
![Template studio and enterprise archive](docs/assets/file-manager.png)

---

## Documentation

| Guide | What's inside |
| :--- | :--- |
| [Product Philosophy](docs/PHILOSOPHY.md) | Why Pull beats Push workflows, File Iron Law, and human accountability |
| [Quick Start & Ops](docs/QUICKSTART.md) | Docker Compose, source install, backups, upgrades, and health probes |
| [Personal Agent (MCP)](docs/MCP_SERVER.md) | Connecting Cursor / Claude Code / Codex / Antigravity + MCP Apps cards |
| [Enterprise Connectors](docs/CONNECTORS.md) | Sealed credentials, typed inputs, and authoring `.connector.json` packs |
| [Accounts & Permissions](docs/ACCOUNTS_AND_PERMISSIONS.md) | 5 combinable admin roles, flat groups, and cross-department archive isolation |
| [Container & Security](docs/CONTAINER_AND_SECURITY.md) | Per-account Docker sandboxes, virtual `/pulla/*` paths, socket isolation, and TTLs |
| [System Architecture](docs/ARCHITECTURE.md) | Dual SQLite/PostgreSQL storage, harness runtime, and extension boundaries |
| [Release Notes](CHANGELOG.md) | Version history and release highlights |

### Contributing

The fastest way to contribute is submitting a zero-secret **Enterprise Connector Pack** (`*.connector.json`) under [`examples/connectors/`](examples/connectors/README.md). Read [CONTRIBUTING.md](CONTRIBUTING.md) to get started.

---

## License & Upstream Notices

Pulla is **Source-Available** (not an OSI-approved open-source license) under the [Pulla Community License, version 1.0](LICENSE) — based on Apache 2.0 with conditions restricting multi-tenant commercial hosting / managed SaaS resale. Self-hosting and internal enterprise use are free.

- **Upstream SDK & Container Redistribution**: The agent runtime and pre-built `pulla-runner` container images bundle `claude-agent-sdk` and the Linux Claude Code CLI binary, whose use and redistribution remain subject to Anthropic's SDK terms and [Anthropic Commercial Terms of Service](https://www.anthropic.com/legal/commercial-terms). Operators self-hosting or redistributing images must review and comply with upstream terms.
- **Third-Party Dependencies**: Full component attribution and upstream license terms are listed in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
