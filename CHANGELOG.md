# Changelog

All notable changes to Pulla are documented in this file.

## [0.2.0] - 2026-12-07

### Highlights

- **Docker-Free Lightweight Local Runtime (Personal & Trusted Small Teams)**: Run Pulla directly on macOS 11+, Linux (glibc), and native Windows x86_64 (no Docker or WSL required) with zero-config SQLite, in-process `/pulla/*` account file manager, local Python package inspection/installation (with core dependency protection), automatic local browser runtime setup on first `pulla start` (portable SHA256-verified Node LTS + `playwright-core` + system Chrome/Edge reuse or bundled Chromium, opt-out via `--no-browser`), and default-enabled host `python_isolated` execution via the credential-isolating host RPC bridge (opt-out via `PULLA_ALLOW_HOST_PYTHON_ISOLATED=0` or `config.json`).
- **Unified `pulla` CLI**: Manage both local and Docker Compose deployments with `pulla start`, `stop`, `restart`, `status`, `logs -f`, `open`, `doctor`, `upgrade`, and `uninstall`.
- **Pre-Built Wheel & Native Windows Installer**: GitHub Releases now publish a self-contained wheel (`pulla-0.2.0-py3-none-any.whl`) bundling the compiled web UI (`static_dist`) alongside `install.sh` (macOS/Linux) and `install.ps1` (native Windows PowerShell).
- **Lighter Docker Mode & Safe Upgrades**: Fresh `--docker` installs default to the browser-free `:slim` runner image (`--with-browser` opts into Chromium); upgrading existing v0.1.0 Docker installations automatically preserves `.env` runner flavor and syncs `PULLA_RUNTIME=docker` / `PULLA_VERSION`.
- **Clearer Security Documentation**: Explicitly documents the trust boundary between single-user local mode and multi-user Docker container isolation across `README.md`, `SECURITY.md`, and `docs/CONTAINER_AND_SECURITY.md`.

## [0.1.0] - 2026-12-06

### Highlights

- **Pull-Based Work Orders**: Replace brittle pre-wired workflow DAGs with three objective boundaries — business intent, required file deliverables, and human confirmation gates. Editing an upstream file preserves prior snapshots and automatically resets affected downstream steps.
- **File Iron Law & Bilingual Workbench**: Every `delivery`, `capture`, and `action` step archives real openable files with SHA-256 digests and revision history (`v1`..`#N`). Supports one-click **English / 简体中文** switching across login, onboarding, templates, connectors, and ledger views.
- **Sealed Enterprise Connectors**: Isolate work-order external integrations (`HTTP`, `MCP`, `Python`) from daily chat MCP tools, with host allowlists, encrypted test/production credential slots, per-user personal credential fields, Before → After confirmation cards, idempotency keys, and read-only reconciliation on unknown outcomes.
- **Per-Account Sandbox Containers**: Isolated non-root Docker runners (`amd64` / `arm64`) with virtual `/pulla/*` workspaces, embedded Chromium + noVNC desktop (`pulla-runner:latest`) or browser-free `slim` image, `--cap-drop ALL`, `no-new-privileges`, configurable PIDs/idle/hard-age TTLs, and optional Docker socket proxy support.
- **Personal Agent Interop (MCP Server + MCP Apps)**: Connect Cursor, Claude Code, Codex, or Antigravity via personal MCP credentials, render inline confirmation cards inside MCP Apps hosts, and share the bundled `pulla://skill/SKILL.md` guide.
- **Dual Storage & One-Line Deployment**: Zero-config SQLite for local development and PostgreSQL 16 + Compose (`install.sh`) for team deployment, with GHCR and Aliyun ACR multi-arch mirror support.
- **Bundled Onboarding Demos**: Try the interactive Release Delivery and Expense Booking (128 CNY confirmation → verified receipt) demos before configuring any model API key.
