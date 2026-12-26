<div align="center">

<h1>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/brand/pulla-lockup-dark.svg" />
    <source media="(prefers-color-scheme: light)" srcset="docs/assets/brand/pulla-lockup-light.svg" />
    <img src="docs/assets/brand/pulla-lockup-light.svg" alt="Pulla" width="236" />
  </picture>
</h1>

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

### One-Line Install — No Docker Required (Personal & Small Trusted Teams)

Installs Pulla into an isolated `uv` environment with pre-built UI, `pulla` CLI, built-in browser automation, and enterprise connectors on **macOS 11+ (Apple Silicon / Intel), Linux (glibc x86_64 / arm64) and Windows 10/11 x64**.

> On first `pulla start`, Pulla automatically prepares its local browser environment (40–90s / ~80–120 MB disk when Chrome/Edge is already installed, or 2–4 min / ~350–450 MB disk if downloading Chromium with `--no-shell`; subsequent starts skip in <1 ms). Pass `--no-browser` if you do not need browser tools.
> Local installs and `pulla upgrade` use the same account isolation check. macOS uses sandbox-exec. Linux uses the system bubblewrap or a bundled copy, and requires Bash and working user namespaces. Windows uses AppContainer and Job Objects without Docker or WSL. Pulla reuses Git Bash or prepares a verified portable copy in the background. If isolation is unavailable, you can still open work orders and the ledger. Run `pulla doctor` for details.

```sh
# macOS / Linux:
curl -fsSL https://raw.githubusercontent.com/pulla-ai/pulla/main/install.sh | sh
# China mirror:
curl -fsSL https://raw.githubusercontent.com/pulla-ai/pulla/main/install.sh | MIRROR=cn sh
```

Windows PowerShell

```powershell
irm https://raw.githubusercontent.com/pulla-ai/pulla/main/install.ps1 | iex
```

Daily lifecycle commands:

```sh
pulla start            # start in background (http://localhost:8780; add --no-browser to skip browser)
pulla status           # show runtime mode, PID, and health checks
pulla logs -f          # stream service logs
pulla stop             # stop service
pulla doctor           # verify Python, SDK CLI, browser, and python_isolated policy
pulla setup-browser    # repair or force-reinstall local browser runtime (--force)
pulla upgrade          # upgrade to the latest release
```

> **Account isolation** applies to both runtimes. Chats start in their own working folders and can use files from any chat in the same account. Deleting a chat keeps its files. Full Auto skips permission prompts and still enforces account boundaries. See [runtime requirements and limitations](docs/CONTAINER_AND_SECURITY.md).

### Your First 3 Minutes

1. Open **`http://localhost:8780`** and create the first administrator account on the login page.
2. Open **Admin → Settings → Models** (or **My Settings**) to add a model API key and verify connectivity.
3. Start a chat, design your first enterprise work-order template, or connect your own Cursor / Claude Code / Codex agent via MCP.

### Team / Production Docker Mode

Includes **Pulla**, **PostgreSQL 16**, and the lightweight **`:slim` Sandbox Runner** by default (add `--with-browser` to include containerized Chromium).

```sh
curl -fsSL https://raw.githubusercontent.com/pulla-ai/pulla/main/install.sh | sh -s -- --docker
# China mirror (ACR acceleration):
curl -fsSL https://raw.githubusercontent.com/pulla-ai/pulla/main/install.sh | MIRROR=cn sh -s -- --docker
# Include containerized Chromium browser:
curl -fsSL https://raw.githubusercontent.com/pulla-ai/pulla/main/install.sh | sh -s -- --docker --with-browser
```

<details>
<summary><strong>Standard Docker Compose or Local Source Development</strong></summary>

**Docker Compose (from a cloned repo):**
```sh
git clone https://github.com/pulla-ai/pulla.git && cd pulla
# Recommended: auto-generates secrets and a writable ./pulla/data directory
sh install.sh --docker
# Or configure manually: copy .env.example -> .env, set PULLA_HOST_DATA_DIR=$PWD/data,
# PULLA_SECRET_KEY=$(openssl rand -hex 32), and POSTGRES_PASSWORD=$(openssl rand -hex 32), then:
docker compose up -d
```

**Local Source (defaults to zero-config SQLite + local mode, no Docker needed):**
```sh
uv sync --extra server --extra harness --extra dev
npm --prefix web ci && npm --prefix web run build && npm --prefix web run build:mcp-apps
uv run --no-sync pulla start -f
```

See [docs/QUICKSTART.md](docs/QUICKSTART.md) for upgrades, backups, hardening, and PostgreSQL configuration.

</details>

---

## Why Pulla?

**Workflows constrain how you act; Pulla constrains only the objective existence of results.** The model solves the problem autonomously; the system makes sure what the company actually needs lands on disk.

In messy real-world operations, hard-coding fragile flowcharts and 100 edge-case rules turns the rules themselves into more chaos — draining the AI's intelligence into obeying brittle SOPs. **Pulla flips enterprise AI from Push to Pull** with just three objective boundaries:

1. **The business intent** — what outcome and stopping goal this order exists to achieve.
2. **Real file deliverables** — which openable original files each milestone must leave behind (distinguishing agent deliverables from engine-issued external system receipts).
3. **Confirmation boundaries** — External writes require individual approval by default. When enabled by the enterprise, the owner can authorize Full Auto for one chat. Pulla protects completed external writes from silent upstream rollback.

Everything in between stays open for the person and the agent to explore freely. Pulla does not pretend to replace human judgment — **the system guarantees the required artifacts are present; humans guarantee they are trustworthy** (see [docs/PHILOSOPHY.md](docs/PHILOSOPHY.md) for the full philosophy and scope).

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
2. **Work freely, deliver files** — Investigate data, run scripts, or browse portals and deliver the agreed files. Docker mode runs an isolated container per account. Local mode uses an OS sandbox for account files.
3. **Revise with history** — Revising upstream material resets affected downstream steps. Pulla protects irreversible writes that have already taken effect.
4. **Review writes and share results** — By default, review the change before dispatch. Archives identify early closure, skipped steps, self-reported substitutes and unresolved receipts. Authorized readers can view the originals and all user and assistant text in the source chat, including later messages. See [Accounts and permissions](docs/ACCOUNTS_AND_PERMISSIONS.md).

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

- **File deliverables** — Pulla keeps files, digests, revision history and the source of external evidence. A generated summary for a sub-order without files does not count as an original deliverable.
- **Enterprise Connectors (Isolated from Daily MCP)** — Organize external systems with host allowlists, encrypted test/prod credentials, typed custom parameter bindings (`HTTP`, `MCP`, `Python`), and zero-secret `.connector.json` packs. Daily chat MCP tools stay cleanly separated from work-order connectors.
- **Irreversible writes** — Full Auto dispatches are labeled separately from individual approvals. Reconcile an unknown outcome using the original request ID, even after removing the step. Preventing duplicate external effects also requires the receiving system to honor idempotency keys.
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
