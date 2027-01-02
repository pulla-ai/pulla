<div align="center">

<h1>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/brand/pulla-lockup-dark.svg" />
    <source media="(prefers-color-scheme: light)" srcset="docs/assets/brand/pulla-lockup-light.svg" />
    <img src="docs/assets/brand/pulla-lockup-light.svg" alt="Pulla" width="236" />
  </picture>
</h1>

### From Workflow to Resultflow.<br/>We must assume everything in an enterprise is chaos.

*Self-hosted, source-available Pull-based enterprise AI workbench — define a Resultflow and let Pulla run it: free reasoning for the harness, backed by attention pull-back, sealed capabilities, Resultflow flywheel, and skill flywheel.*

[![Release](https://img.shields.io/github/v/release/pulla-ai/pulla?style=flat-square&color=256c42)](https://github.com/pulla-ai/pulla/releases)
[![License](https://img.shields.io/badge/license-Source--Available-2F5D42?style=flat-square)](LICENSE)
[![Python](https://img.shields.io/badge/python-3.11%2B-1C1917?style=flat-square)](pyproject.toml)
[![MCP](https://img.shields.io/badge/MCP-Server%20%2B%20Apps-8a4b12?style=flat-square)](docs/MCP_SERVER.md)
[![CI](https://img.shields.io/badge/CI-checks-2F5D42?style=flat-square)](.github/workflows/ci.yml)

**English** · [简体中文](README_CN.md)

[Why Pulla](#why-pulla) · [End-to-End Run](#end-to-end-run-10-step-supplier-onboarding-resultflow) · [Quick Start](#quick-start) · [Core Mechanisms](#four-core-mechanisms) · [Personal Agent (MCP)](#bring-your-own-agent-via-mcp) · [Docs](#documentation)

</div>

---

![Pulla live run: harness explores freely on the left while green lamps light up on the right](docs/assets/demo-green-lamps.gif)

*The harness explores freely on the left while Resultflow anchors attention to what is still missing on the right — lighting green lamps as real originals land, and unlocking sealed external tools only when prerequisites are complete.*

---

## Why Pulla?

X is enterprise **responsibility** (control, compounding assets, flywheel); Y is agent **efficiency** (autonomous solving). All four common paths sit inside one first quadrant — `Workflow` is brittle yet indispensable, `Open Harness` flies solo yet floats unanchored, `Locked Harness` drags both down, and only **Resultflow** in the top-right corner holds both high efficiency and high responsibility.

![First Quadrant: Responsibility vs Efficiency (Workflow, Open Harness, Locked Harness, and Pulla Resultflow)](docs/assets/quadrant-responsibility-efficiency-en.png)

> **First principle for enterprise AI in the Agent era**: because everything is chaos, hand everything that can belong to the agent back to the agent — enumerating cases in workflows or code can never keep up with reality. Give problem-solving freedom to intelligence, and leave **control, compounding assets, and the flywheel** to the system.

![Conventional Workflow DAG vs Harness + Giant Skill vs Pulla Resultflow](docs/assets/architecture-vs-workflow-3col-en.png)

| | Conventional Workflow DAG (Push) | Harness + Giant Skill / Hook Cage | Pulla Resultflow (Pull) |
| :--- | :--- | :--- | :--- |
| **What you design** | Branches, loops, and exception patches | 10k-word `SKILL.md` prompts or heavy Hook/HITL cages | Business intent, required files, and external capability gates |
| **Who solves the task** | Flowchart author ahead of time | Relies on models never forgetting, or stalls on prompts | Operator and harness explore freely |
| **During long-run drift** | Breaks on unscripted exceptions | Compaction drops rules; open write tools risk misfires | Engine rejects missing files and pulls attention right back |
| **What survives** | Logs and scattered chat | Hard-to-audit transcripts | Reusable archive ledger, raw receipts, and team skills |

---

## End-to-End Run: 10-Step Supplier Onboarding Resultflow

An end-to-end 10-step supplier onboarding run against a procurement master-data / SRM backend — **the harness solves freely (dedup checks, master creation, tier matching, read-back verification) while lighting green lamps and sealing real originals & receipts along the Resultflow**:

> Pre-flight checks green → harness advances 10 / 10 steps autonomously (real originals per step, human-confirmed external writes) → 11 originals archived with honest gap disclosure → persisted & verified in the procurement backend

<table>
  <tr>
    <td width="50%" align="center">
      <img src="docs/assets/cases/srm/01_preflight_all_green.png" alt="Pre-flight checks passed" /><br/>
      <sub><b>1. Pre-flight green</b> · Structure, capability bindings, and trial checks passed before publishing an immutable version</sub>
    </td>
    <td width="50%" align="center">
      <img src="docs/assets/cases/srm/02_order_running_4of10.png" alt="Resultflow running step 4 of 10" /><br/>
      <sub><b>2. Long run in progress (4/10)</b> · First 4 steps lit green with lightweight system event bars and plain-language tool steps</sub>
    </td>
  </tr>
  <tr>
    <td width="50%" align="center">
      <img src="docs/assets/cases/srm/03_order_archived_10of10.png" alt="10/10 archived" /><br/>
      <sub><b>3. 10/10 archived</b> · 11 originals sealed on disk, master records read back &amp; verified, open items stated honestly</sub>
    </td>
    <td width="50%" align="center">
      <img src="docs/assets/cases/srm/04_srm_backend_verified.png" alt="Procurement backend verification" /><br/>
      <sub><b>4. Backend verification</b> · Local simulated procurement portal reflecting newly onboarded supplier <code>SUP1001</code></sub>
    </td>
  </tr>
</table>

<details>
<summary><b>More product screenshots</b> (external-write preview, receipt review, archive ledger, spreadsheet search, connectors &amp; files)</summary>

<table>
  <tr>
    <td width="50%" align="center">
      <img src="docs/assets/showcase/action-confirm-preview.png" alt="External write confirmation preview" /><br/>
      <sub><b>External write preview &amp; confirmation</b> · Human-readable business parameters reviewed before engine-proxied execution</sub>
    </td>
    <td width="50%" align="center">
      <img src="docs/assets/showcase/receipt-review.png" alt="External receipt review" /><br/>
      <sub><b>Receipt review &amp; anti-duplicate guard</b> · System event bar + business receipt ref, tucking risky retry triggers away</sub>
    </td>
  </tr>
  <tr>
    <td width="50%" align="center">
      <img src="docs/assets/showcase/archived-originals.png" alt="Archived originals and audit drawer" /><br/>
      <sub><b>Archived originals &amp; audit drawer</b> · Deliverables take center stage while full audit receipts live one click away</sub>
    </td>
    <td width="50%" align="center">
      <img src="docs/assets/showcase/ledger-archive-detail.png" alt="Enterprise ledger archive detail" /><br/>
      <sub><b>Enterprise archive ledger</b> · Colleagues inspect conclusions, originals, and system receipts by template access</sub>
    </td>
  </tr>
  <tr>
    <td width="50%" align="center">
      <img src="docs/assets/showcase/history-revisions.png" alt="Revision history and read-only snapshots" /><br/>
      <sub><b>Revision history &amp; snapshots</b> · Internal state ticks folded automatically; any business milestone opens as a read-only snapshot</sub>
    </td>
    <td width="50%" align="center">
      <img src="docs/assets/showcase/spreadsheet-search.png" alt="Wide spreadsheet preview with row numbers and search highlight" /><br/>
      <sub><b>Wide spreadsheet preview &amp; search</b> · Preserves header row and original row numbers with highlighted search hits</sub>
    </td>
  </tr>
  <tr>
    <td width="50%" align="center">
      <img src="docs/assets/work-order.png" alt="Resultflow Center" /><br/>
      <sub><b>Resultflow Center</b> · Browse templates by tag &amp; domain with step-type legends for system read/write, confirmation, and deliverables</sub>
    </td>
    <td width="50%" align="center">
      <img src="docs/assets/cases/srm/05_template_v2_cleanup.png" alt="Resultflow Templates management" /><br/>
      <sub><b>Resultflow Templates</b> · Manage published versions, access scopes, next-version drafts, and the visual design board</sub>
    </td>
  </tr>
  <tr>
    <td width="50%" align="center">
      <img src="docs/assets/connector-review.png" alt="Enterprise Connectors" /><br/>
      <sub><b>Enterprise Connectors</b> · Isolated from daily chat; shows verified read/write status cleanly with protocol details collapsed</sub>
    </td>
    <td width="50%" align="center">
      <img src="docs/assets/file-manager.png" alt="My Files and inline preview" /><br/>
      <sub><b>My Files &amp; inline preview</b> · Real deliverables on disk organized by session with live Markdown and spreadsheet previews</sub>
    </td>
  </tr>
</table>

</details>

---

## Quick Start

### One-Line Local Install (No Docker Required)

Supports **macOS 11+, Linux (glibc x86_64 / arm64), and Windows 10/11 x64**:

```sh
# macOS / Linux
curl -fsSL https://raw.githubusercontent.com/pulla-ai/pulla/main/install.sh | sh
pulla start
```

```powershell
# Windows (PowerShell)
irm https://raw.githubusercontent.com/pulla-ai/pulla/main/install.ps1 | iex
```

Open **`http://localhost:8780`**, create your first admin account, add a model API key, and run your first Resultflow. Both local and Docker modes enforce per-account isolation (see [Container & Security](docs/CONTAINER_AND_SECURITY.md)).

### Team / Production Deployment (Docker)

Ships **Pulla**, **PostgreSQL 16**, and a lightweight **`:slim` Sandbox Runner** (add `--with-browser` for containerized Chromium):

```sh
curl -fsSL https://raw.githubusercontent.com/pulla-ai/pulla/main/install.sh | sh -s -- --docker
```

<details>
<summary><strong>CLI commands, browser runtime notes, and source setup</strong></summary>

```sh
pulla start            # start in background (http://localhost:8780; --no-browser skips browser setup)
pulla status           # runtime mode, PID, and health checks
pulla logs -f          # stream logs
pulla stop             # stop service
pulla doctor           # check runtime, browser, and account isolation
pulla setup-browser    # repair or reinstall browser runtime (--force)
pulla upgrade          # upgrade to the latest release
```

- First `pulla start` prepares a local browser runtime when needed (~40–90s if Chrome/Edge exists; ~2–4 min if downloading Chromium; subsequent starts skip in <1 ms).
- Local account isolation uses `sandbox-exec` on macOS and `bubblewrap` on Linux. Windows uses AppContainer for commands, an account-restricted token for the browser and Job Objects for process cleanup. Docker mode runs one container per account.
- **From source (zero-config SQLite):**
  ```sh
  uv sync --extra server --extra harness --extra dev
  npm --prefix web ci && npm --prefix web run build && npm --prefix web run build:mcp-apps
  uv run --no-sync pulla start -f
  ```

See [docs/QUICKSTART.md](docs/QUICKSTART.md) for upgrades, backups, and hardening.

</details>

---

## Four Core Mechanisms

**Free process. Anchored results.**

- **Attention Pull-Back** — Resultflow state lives outside the conversation in an independent engine. Even after noisy long runs or context compaction, compact focus views and structured rejections (naming the exact missing file) pull harness attention back to objective gaps.
- **Sealed Capabilities** — Enterprise connectors (`HTTP`, `MCP`, `Python`) stay physically separated from daily chat MCP tools. High-risk external tools stay hidden in the backend until prerequisites exist, then preview parameters for confirmation, execute through the Resultflow engine proxy, and store raw receipts.
- **Resultflow Flywheel** — Completed Resultflows archive real originals (SHA-256 digests, cross-department template isolation) into the enterprise ledger so future runs start from verified evidence; real redo/skip/rejection friction guides template iteration instead of subjective scoring.
- **Skill Flywheel** — Once process rules leave `SKILL.md` for the Resultflow, the enterprise skill pool returns to pure domain craft; refined personal skills can be submitted back into the shared pool, compounding team know-how across real runs.

<details>
<summary><b>Expand engineering details for all four mechanisms</b></summary>

- **Attention Pull-Back**
  - **Source of truth outside chat**: required files, names, and extensions live in the engine instead of hoping the model remembers SOPs.
  - **Structured rejections**: wrong files, missing artifacts, or verbal summaries trigger explicit errors that snap attention back immediately.
  - **Compact focus views**: each turn feeds only open gaps and essential context, keeping long-running windows clean and sharp.
- **Sealed Capabilities**
  - **Physical pool isolation**: exploratory chat tools and high-risk enterprise writes live in separate pools so drifted agents cannot misfire.
  - **Prerequisite-gated unlock**: sealed tools stay invisible until real originals land; once unlocked, exact parameters are previewed before proxy execution.
  - **Isolated slots & raw receipts**: per-user encrypted credentials with test/prod separation; every external call archives its raw response.
- **Resultflow Flywheel**
  - **Verified originals in the ledger**: every completed Resultflow seals SHA-256-hashed deliverables with template-level isolation across departments.
  - **Reusable into the next run**: past archived outputs can be pulled directly into new sessions as grounded evidence.
  - **Friction-driven iteration**: tracks real redo, skip, and rejection counts objectively to guide the next template version.
- **Skill Flywheel**
  - **Skills return to craft**: stop stuffing step-by-step control flow into brittle 10k-word prompts — Resultflows hold boundaries, skills hold judgment.
  - **Personal refinements flow back**: proven edits and scripts discovered during real runs can be submitted into the shared enterprise pool.
  - **Co-evolves with templates**: removing or editing a node lets the agent scan and clean leftover references inside paired skills automatically.

</details>

---

## Bring Your Own Agent via MCP

Pulla includes a built-in **MCP Server + 4 MCP Apps** so engineers keep using the tools they love:

- **Works with Cursor, Claude Code, Codex, and Antigravity** — Generate a personal config in **Settings → External Agent Access (MCP)**.
- **Inline confirmation cards** — Compatible hosts render live progress and approval cards right inside chat; terminal clients receive direct links to the same Resultflow.
- **Built-in Resultflow skill** — Install `pulla://skill/SKILL.md` so external agents naturally follow Pull-based delivery instead of turning tasks into rigid flows.
- **Per-user credentials** — Connectors run with encrypted enterprise slots or personal credentials without leaking shared admin keys.

👉 [Personal Agent (MCP) Setup Guide](docs/MCP_SERVER.md)

---

## Scope & Boundaries

- **Best fit**: Complex, divergent work whose deliverables can be named ahead of time (supplier onboarding, month-end close, cross-system reconciliation, release bundles).
- **Not built to replace**: Legally mandated sequential OA approval chains, or purely open-ended creative exploration where deliverables cannot be named up front.

For the full product philosophy (artifacts vs receipts, upstream revisions, and honest exception handling), see [docs/PHILOSOPHY.md](docs/PHILOSOPHY.md).

---

## Documentation

| Guide | What's inside |
| :--- | :--- |
| [Product Philosophy](docs/PHILOSOPHY.md) | From Workflow to Resultflow, assume everything is chaos, and boundaries |
| [Post-Workflow Essay (ZH)](docs/POST_WORKFLOW.md) | Why existing enterprise agent approaches stall, plus Q&A |
| [Quick Start & Ops](docs/QUICKSTART.md) | Deployment, upgrades, backups, and health probes |
| [Personal Agent (MCP)](docs/MCP_SERVER.md) | Connecting Cursor / Claude Code / Codex / Antigravity + MCP Apps cards |
| [0.4 Resultflow Guide & Handoff (Chinese)](docs/RESULTS_040.md) | Sources, concurrent reads, write verification and upgrade checks |
| [Enterprise Connectors](docs/CONNECTORS.md) | Host allowlists, encrypted credential slots, and `.connector.json` packs |
| [Accounts & Permissions](docs/ACCOUNTS_AND_PERMISSIONS.md) | 5 combinable admin roles, flat groups, and cross-department isolation |
| [Container & Security](docs/CONTAINER_AND_SECURITY.md) | Local & Docker account isolation, socket proxy, and limitations |
| [System Architecture](docs/ARCHITECTURE.md) | Dual SQLite/PostgreSQL storage, harness boundary, and extension design |
| [Release Notes](CHANGELOG.md) | Version history and release highlights |

### Contributing

The fastest way to contribute is submitting a zero-secret **Enterprise Connector Pack** (`*.connector.json`) under [`examples/connectors/`](examples/connectors/README.md). See [CONTRIBUTING.md](CONTRIBUTING.md).

---

## Why I Built Pulla

Over the past two years rolling out AI in e-commerce and supply-chain operations, I hit almost every wall: workflows tangled into spaghetti the moment exceptions appeared; giant Skills drifted right after context compaction; state-machine harnesses reduced smart models into glorified form-fillers.

Yet anyone who has used a personal harness knows how explosive that productivity is. **I refuse to believe enterprises only get two choices** — let it run wild, or tie its hands back to a flowchart.

Pulla is a simple bet: define a Resultflow that turns "what real outputs must exist, and when external tools unlock" into a hard lamp track outside the chat — and hand every bit of problem-solving freedom right back to intelligence. It is still being honed inside real business runs. If brittle workflows or forgetful long runs have burned you too, spin it up on one real task and tell me what broke on [Issues](https://github.com/pulla-ai/pulla/issues).

*— Minjian Meng · Creator of Pulla*

---

## License & Upstream Notices

Pulla is **Source-Available** (not an OSI-approved open-source license) under the [Pulla Community License, version 1.0](LICENSE) — based on Apache 2.0 with conditions restricting multi-tenant commercial hosting / managed SaaS resale. Self-hosting and internal enterprise use are free.

- **Upstream SDK & Container Redistribution**: The agent runtime and pre-built `pulla-runner` container images bundle `claude-agent-sdk` and the Linux Claude Code CLI binary, whose use and redistribution remain subject to Anthropic's SDK terms and [Anthropic Commercial Terms of Service](https://www.anthropic.com/legal/commercial-terms). Operators self-hosting or redistributing images must review and comply with upstream terms.
- **Third-Party Dependencies**: Full component attribution and upstream license terms are listed in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
