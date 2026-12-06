# Changelog

All notable changes to Pulla are documented in this file.

## [0.1.0] - 2026-12-06

### Highlights

- **Pull-Based Work Orders**: Replace brittle pre-wired workflow DAGs with three objective boundaries — business intent, required file deliverables, and human confirmation gates. Editing an upstream file preserves prior snapshots and automatically resets affected downstream steps.
- **File Iron Law & Bilingual Workbench**: Every `delivery`, `capture`, and `action` step archives real openable files with SHA-256 digests and revision history (`v1`..`#N`). Supports one-click **English / 简体中文** switching across login, onboarding, templates, connectors, and ledger views.
- **Sealed Enterprise Connectors**: Isolate work-order external integrations (`HTTP`, `MCP`, `Python`) from daily chat MCP tools, with host allowlists, encrypted test/production credential slots, per-user personal credential fields, Before → After confirmation cards, idempotency keys, and read-only reconciliation on unknown outcomes.
- **Per-Account Sandbox Containers**: Isolated non-root Docker runners (`amd64` / `arm64`) with virtual `/pulla/*` workspaces, embedded Chromium + noVNC desktop (`pulla-runner:latest`) or browser-free `slim` image, `--cap-drop ALL`, `no-new-privileges`, configurable PIDs/idle/hard-age TTLs, and optional Docker socket proxy support.
- **Personal Agent Interop (MCP Server + MCP Apps)**: Connect Cursor, Claude Code, Codex, or Antigravity via personal MCP credentials, render inline confirmation cards inside MCP Apps hosts, and share the bundled `pulla://skill/SKILL.md` guide.
- **Dual Storage & One-Line Deployment**: Zero-config SQLite for local development and PostgreSQL 16 + Compose (`install.sh`) for team deployment, with GHCR and Aliyun ACR multi-arch mirror support.
- **Bundled Onboarding Demos**: Try the interactive Release Delivery and Expense Booking (128 CNY confirmation → verified receipt) demos before configuring any model API key.
