# Changelog

All notable changes to Pulla are documented in this file.

## [0.4.13] - 2027-01-02

### Highlights

- **Windows Upgrade No Longer Destroys the Old Install on Failure**: `install.ps1` and `pulla upgrade` now stop a running Pulla service first, then atomically rename the existing tool directory to a backup before installing. If another process still holds the install directory (so the rename fails), the upgrade aborts without deleting files and restarts the previous service when it had been running (`install.ps1`, `src/pulla/cli.py`, `tests/test_windows_0412_fixes.py`).
- **Windows Built-in Browser Can Open Pages Again**: Windows local mode defaults to headless Chromium, no longer points the AppContainer browser at an unreachable host-loopback account proxy, adds `--no-proxy-server` when the system proxy is a loopback address, and replaces `--in-process-gpu` with `--disable-gpu` so preview resize no longer crashes the page (`src/pulla/browser/local.py`, `src/pulla/container/egress.py`, `src/pulla/browser/worker/launch_environment.mjs`, `src/pulla/browser/worker/runtime.mjs`).
- **Browser Pane Status Matches the Real Page**: Opening a blank tab shows a blank-page status instead of “browser ready”; navigation errors clear stale ready state and surface `last_error` (`src/pulla/browser/session.py`, `src/pulla/browser/worker/worker.mjs`, `web/src/components/BrowserPane.vue`, `web/src/api.ts`, i18n).
- **Local-Mode Skills Stop Directing Agents to Missing `pulla-netcheck`**: Built-in browser/runtime-ops skills now state that `pulla-netcheck` exists only in Docker container mode (`src/pulla/skills/builtin/browser/SKILL.md`, `src/pulla/skills/builtin/runtime-ops/SKILL.md`).

## [0.4.12] - 2027-01-02

> Note: `v0.4.10` and `v0.4.11` were tagged on `main` but left unpublished due to `windows-local` CI failures; `v0.4.12` is the first published release since `v0.4.9` and includes all changes from both.

### Highlights

- **Windows Browser Worker in Account AppContainer**: Switched the Windows local browser worker from restricted tokens + inherited-pipe CDP to the account AppContainer with loopback DevTools (`pipe=False`, `--no-sandbox` inside the outer AppContainer matching macOS Seatbelt, `NO_PROXY=127.0.0.1,localhost,::1`, AppContainer `Packages/<name>/AC/Temp` provisioning, and resolved `python.exe` executable paths), passing all 5 CI jobs including `windows-local` (`src/pulla/container/windows_sandbox.py`, `src/pulla/container/software.py`, `src/pulla/browser/local.py`, `src/pulla/browser/worker/launch_environment.mjs`, `src/pulla/browser/worker/runtime.mjs`, `tests/test_account_sandbox.py`).
- **Includes All Changes from Unpublished `0.4.10` & `0.4.11`**: Carries forward the full Windows sandbox/workspace-links/browser fixes, cross-platform backend API validation fixes, and frontend UX polish originally prepared for `0.4.10` and `0.4.11`.

## [0.4.11] - 2027-01-02 (unreleased)

> Note: Tagged on `main` (`f63538b`) but not published as a GitHub Release due to `windows-local` CI failures in restricted-token browser child/Edge launch; superseded by `0.4.12`.

### Highlights

- **Windows Native Sandbox & Browser Install CI Fixes**: Fixed `CreateRestrictedToken` return typing and switched Windows browser worker isolation to a dedicated non-AppContainer restricted-token SID (`_browser_sid`), allowed metadata-only ancestor traverse grants on volume roots and `Users` so Node `fs.realpathSync` succeeds inside AppContainer, and updated browser install planning tests to match system-Chrome reuse behavior (`src/pulla/container/windows_sandbox.py`, `tests/test_account_sandbox.py`, `tests/test_browser_install.py`).
- **Includes All Changes from Unreleased `0.4.10`**: Carries forward the full Windows sandbox/workspace-links/browser fixes, cross-platform backend API validation fixes, and frontend UX polish originally prepared for `0.4.10`.

## [0.4.10] - 2027-01-02 (unreleased)

> Note: Tagged on `main` (`b48e258`) but not published as a GitHub Release due to `windows-local` CI failures (`CreateRestrictedToken` WinError 87, AppContainer `fs.realpathSync` EPERM, and `test_plan_install_reuses_system_chrome`); superseded by `0.4.11`.

### Highlights

- **Windows Native Sandbox, Workspace Links & Local Browser Fixes**: Hardened Windows native sandbox execution, egress/layout/file access handling, SDK host sandbox transport, workspace symlink/junction resolution, and local browser worker launch/runtime behavior, with native Windows symlink and sandbox regression tests wired into `windows-local` CI (`src/pulla/container/windows_sandbox.py`, `src/pulla/container/local_sandbox.py`, `src/pulla/container/egress.py`, `src/pulla/container/files.py`, `src/pulla/container/layout.py`, `src/pulla/sdkhost/sandbox_transport.py`, `src/pulla/sdkhost/runtime.py`, `src/pulla/browser/local.py`, `src/pulla/browser/worker/`, `src/pulla/sessions/workspace.py`, `tests/test_win_workspace_links.py`, `tests/test_account_sandbox.py`, `.github/workflows/ci.yml`).
- **Cross-Platform Backend & API Validation Fixes**: Fixed shared-library symlink resolution under account file spaces, returned 400 validation errors instead of 500 on malformed template JSON imports, enforced the 8-tag limit on template business tags, validated connector capability timeout bounds (5–120s), and improved invalid cron expression error reporting (`src/pulla/accounts/file_access.py`, `src/pulla/server/app.py`, `src/pulla/server/builder.py`, `src/pulla/server/workbench.py`, `src/pulla/templates/connectors.py`, `src/pulla/schedule/cron.py`, `src/pulla/work/declaration.py`, `tests/test_shared_symlink_resolve.py`, `tests/test_template_import_tags.py`, `tests/test_connector_timeout_validation.py`, `tests/test_cron_validation.py`, `tests/test_panorama_049_fixes.py`).
- **Frontend & UX QA Polish**: Added branded 404 handling, wired Esc dismissal for notification drawers, modals, and `@` file-mention popovers, enabled `?` / `Ctrl+/` shortcuts panel trigger, prevented viewport clipping on execution-mode menus, persisted selected model presets across refreshes, included enabled personal skills in `/` slash completions and home-directory files in `@` mentions, fixed Excel preview column widths and work-order conclusion clamping, cleared stale skill-publish error banners after success, surfaced browser launch conflict reasons, and completed English i18n for pending confirmation subtitles (`web/src/components/`, `web/src/i18n/locales/`, `web/src/styles.css`, `web/tests/work-components.test.mjs`).

## [0.4.9] - 2027-01-01

### Highlights

- **Connector Studio Single-Binding & Per-System Session Switching**: Switched connector sessions to single-binding on first system creation or assignment with guarded updates to prevent cross-system rebinding, enabled per-system historical session switching in Connector Studio, and ensured sessions with uploaded files are not treated as reusable empty sessions (`src/pulla/sessions/store.py`, `src/pulla/server/connectors.py`, `src/pulla/harness/work_tools.py`, `web/src/components/connectors/ConnectorStudio.vue`, `web/src/components/connectors/EnterpriseConnectors.vue`, `web/src/utils/connectorStudioEntry.ts`, `docs/CONNECTORS.md`).
- **Reply Deduplication by `turn_id` & Fast Follow-Up Guard**: Delayed SSE completion notification until the active turn lock is fully released so immediate follow-up prompts do not hit "still running" errors, and deduplicated assistant replies by `turn_id` on the frontend while preserving legacy fallback (`src/pulla/sessions/service.py`, `web/src/components/SessionPane.vue`, `web/src/utils/chatHistory.ts`, `tests/test_harness_reliability.py`, `web/tests/chat-history.test.mjs`).
- **Windows Read-Only Skill Copy Cleanup & CI Regression**: Handled read-only skill mirror cleanup failures on Windows by relaxing write permissions only on regular non-hardlinked files before retry, and added corresponding test coverage to Windows CI (`src/pulla/skills/service.py`, `tests/test_skill_folders.py`, `.github/workflows/ci.yml`).

## [0.4.8] - 2027-01-01

### Highlights

- **PostgreSQL `json_extract` Table-Alias Compatibility Fix**: Updated the PostgreSQL SQL translator (`src/pulla/pg.py`) to support table-qualified columns (such as `t.result`) in `json_extract(...)`, fixing `recent_turns` on PostgreSQL and adding cross-backend regression coverage (`tests/test_session_admin_flow.py`).
- **Agent Autonomy, Archive Projection & Browser Input (from unreleased 0.4.7)**: Includes the full agent autonomy audit and runtime discipline improvements (`docs/AGENT_AUTONOMY_AUDIT.md`, `src/pulla/harness/`, `src/pulla/sdkhost/`, `src/pulla/skills/`, `src/pulla/schedule/`), on-demand archive process projection and follow-ups (`src/pulla/work/process.py`, `web/src/components/work/ArchiveUpdates.vue`, `web/src/utils/replyFiles.ts`), browser worker preview and ordered input handling (`src/pulla/browser/worker/preview.mjs`, `web/src/utils/browserInput.ts`), and synced MCP server & MCP App cards (`src/pulla/mcp_server/`, `web/mcp-apps/`).

## [0.4.7] - 2027-01-01 (unreleased)

> Note: Tagged on `main` (`2d300b8`) but not published as a GitHub Release due to a PostgreSQL CI failure (`json_extract` on table-qualified column `t.result`); superseded by `0.4.8`.

### Highlights

- **Agent Autonomy & Runtime Discipline**: Completed the agent autonomy audit and tightened runtime defaults, evidence provenance, permission handling, stop/recovery behavior, bounded skill indexing, and non-interactive/unbound job verification (`docs/AGENT_AUTONOMY_AUDIT.md`, `src/pulla/harness/`, `src/pulla/sdkhost/`, `src/pulla/skills/`, `src/pulla/schedule/`, `tests/test_agent_autonomy.py`, `tests/test_2027_01_01v1.py`).
- **On-Demand Archive Projection & Follow-Ups**: Added on-demand archive process projection (`src/pulla/work/process.py`), archive follow-up updates (`web/src/components/work/ArchiveUpdates.vue`), and reply file utilities (`web/src/utils/replyFiles.ts`), alongside cleaner work-order, connector, template, and sub-order handling (`src/pulla/work/`, `src/pulla/templates/`, `src/pulla/mcp/`).
- **Browser Worker Preview & Input Ordering**: Added browser worker preview (`src/pulla/browser/worker/preview.mjs`) and ordered/safe browser input handling with wheel delta normalization (`web/src/utils/browserInput.ts`, `web/tests/browser-input.test.mjs`, `src/pulla/browser/`).
- **MCP Server, Cards & Workbench Polish**: Synced MCP server catalog, management, orders, protocol, skill docs, and bundled MCP App cards (`src/pulla/mcp_server/`, `web/mcp-apps/`) plus workbench UI/i18n refinements (`web/src/`).

## [0.4.6] - 2026-12-31

### Highlights

- **Strict File Contracts, Archive Honesty & Explicit Human Skip**: Enforced strict one-to-one file contract matching, order-independent sample matching, duplicate-filename rejection, and publish overlap warnings (`src/pulla/work/file_contract.py`, `src/pulla/templates/forge.py`, `web/src/utils/fileContract.ts`). Separated `protocol_error` archive honesty and reconciled HTTP 200 handling (`src/pulla/work/outcome.py`, `src/pulla/work/ledger.py`, `src/pulla/work/view.py`, `web/src/utils/orderOutcome.ts`), and required explicit human confirmation to skip required steps (`src/pulla/work/line.py`, `src/pulla/work/service.py`, `src/pulla/work/store.py`).
- **Harness Discipline & Produced-File Filtering**: Tightened agent harness prompts, bindings, adapter, and recent workspace produced-file filtering (`src/pulla/harness/prompts.py`, `src/pulla/harness/bindings.py`, `src/pulla/harness/adapter.py`, `src/pulla/sessions/service.py`, `src/pulla/server/workbench.py`).
- **MCP Server & MCP Apps Updates**: Updated MCP tool catalog, order cards, management endpoints, protocol, and skill docs (`src/pulla/mcp_server/{catalog,management,orders,protocol,tools}.py`, `docs/MCP_SERVER.md`, `skills/pulla/SKILL.md`, `src/pulla/mcp_server/assets/SKILL.md`) and rebuilt the four bundled MCP App cards (`web/mcp-apps/card.{ts,css}`, `src/pulla/mcp_server/assets/*.html`).
- **Workbench UI Polish & Regression Tests**: Refined `LampTrack.vue`, `LedgerPage.vue`, `ReceiptPanel.vue`, `OpeningCard.vue`, `ActionComparison.vue`, `StructuredValuePreview.vue`, `SessionPane.vue`, `EnterpriseConnectors.vue`, `FileManager.vue`, locales, and styles. Added `tests/test_2026_12_31v3.py` and expanded `tests/test_mcp_server.py`, `tests/test_work_inbox.py`, `web/tests/file-contract.test.mjs`, and `web/tests/work-components.test.mjs`.

## [0.4.5] - 2026-12-31

### Highlights

- **Async Dispatch Concurrency & Delivery Hardening**: Added `_async_dispatch_v045` schema upgrade and concurrency-safe async delivery/wake guards (`ASYNC_MAX_WAKES`) in `src/pulla/work/store.py`, redo guards in `src/pulla/work/service.py` and `src/pulla/work/line.py`, and PostgreSQL compatibility fixes in `src/pulla/pg.py`.
- **Session Relay, Runtime & MCP Client Reliability**: Hardened session relay and deferred relay flows in `src/pulla/sessions/service.py` and `src/pulla/sessions/store.py`, improved `HarnessApp` (`src/pulla/server/harness_api.py`), `SdkRuntime` (`src/pulla/sdkhost/runtime.py`), `StdioConnection` env handling (`src/pulla/mcp/client.py`), and work view/workbench cleanup (`src/pulla/work/view.py`, `src/pulla/server/workbench.py`).
- **Workbench, Chat History & Lamp Track UI Polish**: Refined `ChatPage.vue`, `SessionList.vue`, `SessionPane.vue`, `Settings.vue`, `TemplateList.vue`, `LampTrack.vue`, `LedgerPage.vue`, `ReceiptPanel.vue`, `TemplatePreview.vue`, `web/src/utils/chatHistory.ts`, `web/src/utils/workStepDisplay.ts`, `web/src/workApi.ts`, `web/src/styles.css`, and `work` locales.
- **Tests & CI**: Added `tests/test_2026_12_31v1.py` and `tests/test_2026_12_31v2.py`, expanded `tests/test_harness_reliability.py`, `tests/test_session_migrations.py`, `web/tests/chat-history.test.mjs`, and `web/tests/work-components.test.mjs`, and updated `.github/workflows/ci.yml`.

## [0.4.4] - 2026-12-31

### Highlights

- **Session Schema Migration Order Fix & v0.4.3 Repair**: Restored append-only migration ordering in `SessionStore.schema_upgrades` (`src/pulla/sessions/store.py`, `v2`–`v9`), added idempotent `repair_session_schema_v043` (`v10`) for databases upgraded through `0.4.3`, and documented the append-only invariant in `src/pulla/persist.py`. Added regression tests in `tests/test_session_migrations.py`.
- **Async Dispatch Persistence Hardening**: Added the missing `UNIQUE(work_kind,work_id,request)` constraint on `pulla_async_dispatch` in Postgres (`src/pulla/pg.py`) and replaced `db.executescript(ASYNC_DISPATCH_SCHEMA)` with per-statement `db.execute(stmt)` (`src/pulla/work/store.py`).
- **Workbench, Lamp Track & Ledger UI Polish**: Refreshed `LampTrack.vue`, `LedgerPage.vue`, `CloudComputer.vue`, `OpeningCard.vue`, `SessionPane.vue`, `Jobs.vue`, `NavIcon.vue`, `ReceiptPanel.vue`, `StepVerificationCard.vue`, `AppShell.vue`, `EnterprisePool.vue`, `EnterpriseConnectors.vue`, and `TemplateList.vue`; added `web/src/utils/workStepDisplay.ts`, updated `admin`/`chat`/`settings`/`work` locales, and expanded `web/tests/work-components.test.mjs`.
- **Docs & Showcase Assets**: Updated `README.md` / `README_CN.md`, optimized existing screenshots and GIFs under `docs/assets/`, and added six showcase screenshots under `docs/assets/showcase/`.

## [0.4.3] - 2026-12-31

### Highlights

- **De-Debugging, Human-Readable Receipts & Relay Separation**: Added `_clip_sentence` / `result_summary_with_step` (`src/pulla/work/ledger.py`), `_extract_external_ref` (`src/pulla/work/view.py`), starter human previews (`src/pulla/packs/starters/handlers.py`), `_BUILTIN_SYSTEM_NAMES` (`src/pulla/work/preview.py`), `sanitize_display_path` and `_history_without_current` (`src/pulla/sessions/service.py`), and refreshed receipt, action comparison, version diff, and lamp track UI (`ReceiptPanel.vue`, `ActionComparison.vue`, `VersionChanges.vue`, `LampTrack.vue`, `LedgerPage.vue`, `ArtifactPreview.vue`, `EvidenceTime.vue`, `web/src/utils/evidence.ts`).
- **Spreadsheet Table Headers & Search Highlighting**: Added `web/src/utils/sheetTable.ts` (`prepareSheetTable`, `splitHighlight`) and updated `src/pulla/tabular.py`, `src/pulla/accounts/files_api.py`, `SheetNavigation.vue`, `FileManager.vue`, and `FilePreview.vue`.
- **Unified Resultflow Terminology & MCP App Refresh**: Updated starter/issue-triage packs, locale dictionaries (`admin`, `chat`, `core`, `settings`, `studio`, `work`), and MCP App cards (`web/mcp-apps/card.ts`, `order-card.html`, `template-card.html`, rebuilt assets under `src/pulla/mcp_server/assets/`).
- **Tests**: Added `tests/test_2026_12_30v1.py` and expanded `web/tests/api.test.mjs`, `web/tests/i18n.test.mjs`, and `web/tests/work-components.test.mjs`.

## [0.4.2] - 2026-12-29

### Highlights

- **Async External Receipts & Session Wake-up**: Added async dispatch tracking (`async_dispatch` in `src/pulla/work/store.py` and `src/pulla/pg.py`) for capabilities that return later. External systems can post a receipt to `POST /api/webhooks/work/{dispatch_id}` with a per-dispatch callback token (stored only as a hash), and a background poller checks due open dispatches. `{{callback_url}}` can be interpolated for async actions in `http_declarative`, `mcp_sealed`, and `python_isolated` handlers (`src/pulla/work/sealed_runner.py`, `src/pulla/work/connector_worker.py`). A new receipt is recorded as an in-app `async_receipt` notification and delivered to the originating session when that session is still focused on the same open step; delivery is deferred while a turn is running, deduplicated, and recovered after restart (`src/pulla/sessions/service.py`, `src/pulla/sessions/store.py`, `src/pulla/server/workbench.py`, `src/pulla/server/harness_api.py`).
- **Chat Landing, Icons & Visual Polish**: Reworked the new-chat landing layout in `SessionPane.vue`, restyled user message bubbles, the execution-mode banner, composer menus and scrollbars in `web/src/styles.css`, and replaced text arrows, lock and redo glyphs, and close marks with shared `NavIcon` icons (`NavIcon.vue`, `AppShell.vue`, and related views). Updated matching labels in `web/src/i18n/locales/{admin,chat,settings,studio,work}.{en,zh}.ts`.
- **Resultflow Terminology in Docs**: Updated `README.md`, `README_CN.md`, `ROADMAP.md`, guides under `docs/`, `skills/pulla/SKILL.md`, and `src/pulla/mcp_server/assets/SKILL.md` to describe work orders as Resultflows (成果流) while keeping the existing work-order behavior.
- **Tests**: Added `tests/test_2026_12_29v1.py` for async receipt webhooks, polling, session wake-up, focus isolation, callback URL injection and redaction, and restart recovery.

## [0.4.1] - 2026-12-28

### Highlights

- **Shared Navigation Icons & Shell Polish**: Added `web/src/components/NavIcon.vue` and updated `AppShell.vue`, `Login.vue`, `SessionList.vue`, `SessionPane.vue`, `Workbench.vue`, and `web/src/styles.css` with collapsible rail navigation controls (`nav.collapseRail` / `nav.expandRail`) and refined layout styling.
- **Workbench, Lists & Short Timestamps**: Added `formatShortTime` in `web/src/api.ts` and refined visual polish across `Jobs.vue`, `UsagePanel.vue`, `EnterpriseConnectors.vue`, `TemplateList.vue`, `Onboarding.vue`, `LedgerPage.vue`, `LampTrack.vue`, `lamp-canvas.css`, `WorkSubject.vue`, `OpeningCard.vue`, `ActionComparison.vue`, `ReceiptPanel.vue`, `StepVerificationCard.vue`, `ExecutionModePicker.vue`, `ModelSwitcher.vue`, `MemberDirectory.vue`, `McpToolToggles.vue`, `Settings.vue`, and `EnterpriseSettings.vue`.
- **Localized Copy Refinements**: Updated `web/src/i18n/locales/chat.{en,zh}.ts` and `web/src/i18n/locales/core.{en,zh}.ts` (added `chat.landingTitle`, tightened `chat.landingLead` and `chat.composerPlaceholder`, added rail toggle labels).

## [0.4.0] - 2026-12-28

### Highlights

- Work orders surface the latest recorded conclusion, selected sources and outstanding work. Dispatch, receipt, adoption and manual verification are reported separately. Existing orders and originals remain readable.
- Independent queries on the same step can run together. Each source keeps its own parameters, file and receipt. Repeating a query flags an earlier receipt only when the latest valid repeat query returns different content; adopting the earlier receipt requires explicit confirmation (with an optional note).
- Excel previews support row and column paging, original row numbers and whole-sheet text search across work files, personal files, the assistant and MCP. A partial preview now identifies its limits.
- The server starts assistant follow-up after committing a user action. Users can resume interrupted follow-up without replaying that action. Pending opening confirmations are bound to a specific card.
- Template authors can check routes and file mappings and supply files during credentialed trials. Connector administrators can copy a capability, inspect ignored settings and compare test inputs with redacted requests.
- Updated web views, localized controls, the MCP tool catalog and all four bundled MCP Apps. See the [0.4 guide and verification cases](docs/RESULTS_040.md) and [MCP reference](docs/MCP_SERVER.md).

## [0.3.1] - 2026-12-26

### Highlights

- **Lamp Track Brand & Adaptive Assets**: Added the Lamp Track SVG logo (`web/src/components/BrandMark.vue`), inline and static favicon (`web/index.html`, `web/public/favicon.svg`), adaptive light/dark `<picture>` headers in `README.md` / `README_CN.md`, and brand assets under `docs/assets/brand/` (`AppShell.vue`, `Login.vue`, `styles.css`).
- **MCP Server, MCP Apps & Dynamic Versioning**: Expanded MCP catalog, order search, Excel sheet previews, `keep_open` / explicit step completion, and connector admin operations (`inspect_mcp_source`, `probe`, `batch_save`, `bind`) across `src/pulla/mcp_server/{catalog,management,orders,protocol,ui}.py`, `web/mcp-apps/{card.ts,card.css,host.ts}`, and rebuilt card assets; extracted shared `Connectors.public_system` and `Connectors.verified_tool_name` (`src/pulla/templates/connectors.py`, `src/pulla/harness/work_tools.py`); added revision checking to `revoke_step_auto` (`src/pulla/work/{service,store}.py`); unified runtime version resolution in `src/pulla/__init__.py` and `src/pulla/cli.py` with `__PULLA_VERSION__` injection for MCP App cards; updated `web/src/i18n/locales/settings.{en,zh}.ts` and `tests/test_mcp_server.py`.
- **Docs Reorganization & Pilot Case Assets**: Refreshed `README.md`, `README_CN.md`, `ROADMAP.md`, `CONTRIBUTING.md`, `docs/MCP_SERVER.md`, `docs/PHILOSOPHY.md`, and `skills/pulla/SKILL.md`; moved pilot/validation reports under `docs/reports/` and added SRM showcase screenshots, 3-column architecture diagrams, and `demo-green-lamps.gif` under `docs/assets/`.

## [0.3.0] - 2026-12-26

### Highlights

- **Cross-Platform Local Account OS Sandbox**: Enforced OS-level file and network isolation for local mode without Docker (`src/pulla/container/local_sandbox.py`, `windows_sandbox.py`, `egress.py`, `software.py`, `pulla-sandbox` entrypoint): macOS `sandbox-exec`, Linux `bubblewrap` (system `/usr/bin/bwrap` or bundled `bubblewrap-bin==0.11.0`), and Windows AppContainer + Job Objects with verified PortableGit bootstrap and local HTTP(S) egress outlet; removed legacy `src/pulla/accounts/grants.py` and updated `install.sh`, `install.ps1`, `docker-compose.yml`, `.github/workflows/ci.yml`, `README.md`, `README_CN.md`, `docs/CONTAINER_AND_SECURITY.md`, `docs/QUICKSTART.md`, `SECURITY.md`, and `THIRD_PARTY_NOTICES.md`.
- **Raw Receipts, Step Continuity & Version Diffs**: Added `ReceiptPanel.vue`, `VersionChanges.vue`, `web/src/utils/workStatus.ts` (`keepStepOpen`, `externalStateBadge`), `tests/receipt_support.py`, `tests/test_raw_receipts.py`, `tests/test_account_sandbox.py`, and frontend test suites (`browser-target.test.mjs`, `work-components.test.mjs`, `work-status.test.mjs`, `browser-performance.test.mjs`) covering external write/receipt separation, raw receipt inspection, and template version change comparison.

## [0.2.12] - 2026-12-23

### Highlights

- **Sealed Capability Discovery & Single-Step Batch Approval**: Surfaced sealed work-order capabilities in `format_catalogue` and discovery search (`src/pulla/harness/prompts.py`, `src/pulla/harness/bindings.py`, `src/pulla/work/service.py`); added single-step batch execution approval (`step_auto`) with fail-closed revocation boundaries (`src/pulla/work/store.py`, `src/pulla/work/sealed_runner.py`, `src/pulla/server/workbench.py`, `LampTrack.vue`, `LedgerPage.vue`).
- **Interactive Form/Question Free-Text Takeover**: Added `web/src/utils/interactiveSend.ts` (`isInteractiveQuestionCard`, `isInteractiveFormCard`, `findActiveInteractiveCard`, `resolveComposerSendMode`, `dispatchInteractiveFreeText`) allowing users to answer active interactive cards via free text directly from the composer (`SessionPane.vue`, `SessionList.vue`, `sessions/service.py`).
- **Overridable Scope Bindings & Preview Attribution**: Added `is_locked_binding` (`src/pulla/work/parameters.py`) so `scope` bindings remain overridable unless `locked: true` or `const`, and surfaced `overrode_scope` in `web/src/utils/actionPreview.ts` (`formatSourceLabel`).
- **Tests**: Added `tests/test_2026_12_23v1_experience.py` and `web/tests/interactive-send.test.mjs`, and expanded `web/tests/action-preview.test.mjs`.

## [0.2.11] - 2026-12-23

### Highlights

- **Multi-Capability Sealed Steps & Step-Bound Guidance**: Support multiple sealed capabilities per work-order step, repeatable unsealed executions with explicit `CompleteWorkStep`, and step-bound skill & preset prompt guidance (`src/pulla/work/declaration.py`, `src/pulla/work/pack.py`, `src/pulla/work/store.py`, `src/pulla/work/view.py`, `src/pulla/templates/board.py`, `src/pulla/templates/connectors.py`, `DesignBoard.vue`, `LampTrack.vue`).
- **Role-Scoped Workspace & Enterprise Admin Tools**: Added `ManageMyWorkspace` and RBAC-gated `ManageEnterprise` tools (`src/pulla/harness/workspace_admin_tools.py`: `enterprise_modules_for`, `_reject_plaintext_secrets`) for everyday chat sessions while blocking plaintext credentials or auth headers in tool arguments.
- **Client-Side Safe Connector Import**: Added `web/src/utils/connectorImport.ts` (`ParsedMcpImport`, `ParsedCurlImport`) to parse `mcpServers` JSON and cURL commands in memory, send extracted credentials directly to encrypted test credential slots, and emit redacted summaries to chat (`EnterpriseConnectors.vue`, `ConnectorStudio.vue`, `ConnectorSources.vue`, `ConnectorBinding.vue`).
- **Tests**: Added `tests/test_multi_cap_step_guidance_and_admin_chat.py` and `web/tests/connector-import.test.mjs`, and expanded `tests/test_chat_execution_modes.py` and `tests/test_connector_unblock_and_agent_authoring.py`.

## [0.2.10] - 2026-12-21

### Highlights

- **Prompt Isolation & Tool Schema Refinement**: Streamlined and isolated prompts across pure chat, bound work orders, template builder, and connector studio (`src/pulla/harness/prompts.py`, `src/pulla/harness/bindings.py`, `src/pulla/harness/chat.py`, `src/pulla/harness/adapter.py`, `src/pulla/harness/work_tools.py`, `src/pulla/server/builder.py`, `src/pulla/sdkhost/progress.py`).
- **MCP Catalog, Built-in Skills & Browser Runtime Updates**: Updated MCP server catalog, protocol, tools, and skill instructions (`src/pulla/mcp_server/catalog.py`, `src/pulla/mcp_server/protocol.py`, `src/pulla/mcp_server/tools.py`, `src/pulla/mcp_server/assets/SKILL.md`, `skills/pulla/SKILL.md`, `src/pulla/skill/__init__.py`, `src/pulla/skills/builtin/browser/SKILL.md`, `src/pulla/skills/builtin/files-and-code/SKILL.md`, `src/pulla/skills/distill.py`, `src/pulla/browser/runtime.py`).
- **Prompt Contract Tests**: Added `tests/test_prompt_contracts.py` to guard prompt isolation, tool schemas, and MCP surfaces.

## [0.2.9] - 2026-12-16

### Highlights

- **Delivery Consistency, Visibility & Composer Isolation**: Hardened concurrent Web/MCP submission locks, revision checks, and explicit visibility controls (`private` vs. `enterprise_archive`) across `work/store.py`, `work/service.py`, `work/sealed_runner.py`, `templates/schema.py` (`normalize_draft`), and `web/src/utils/actionPreview.ts`; added per-order composer draft isolation (`web/src/utils/composerDrafts.ts`: `draftKey`) and overlap-aware session history merging (`web/src/utils/chatHistory.ts`: `mergeHistory`, `chatSearchKey`) in `SessionPane.vue`.
- **Order Routing Hints, Paged Directories & Scale Optimization**: Added `OrderLocations` (`src/pulla/work/locations.py`) for SQLite routing hints without caching authorization or content, deduplicated unchanged markdown prefix indexing (`work/ledger.py`), added paged template/skill directory endpoints and scoped `whoami` counts (`mcp_server/catalog.py`, `mcp_server/orders.py`, `skills/service.py`, `skills/store.py`), moved slow capture calls outside DB write transactions, and initialized personal MCP connections concurrently (`mcp/service.py`).
- **Pilot Reports, Review & Scale Regression Tests**: Added the Hengrui and Qiheng pilot reports (`docs/HENGRUI_PILOT_REPORT.md`, `docs/QIHENG_PILOT_REPORT.md`), optimization review (`docs/PULLA_OPTIMIZATION_REVIEW.md`), MCP docs/card updates (`docs/MCP_SERVER.md`, `web/mcp-apps/card.ts`), and added `tests/test_delivery_consistency.py`, `tests/test_asset_scale.py`, `web/tests/action-preview.test.mjs`, `web/tests/chat-history.test.mjs`, and `web/tests/composer-drafts.test.mjs`.

## [0.2.8] - 2026-12-15

### Highlights

- **Live Order Links & Concurrency Guards**: Added `WorkLinks.vue` alongside `SessionStore.publish_work_links`, `SessionStore.work_context`, and `SessionStore.set_work(require_idle=True)` (`src/pulla/sessions/store.py`, `src/pulla/sessions/service.py`) so `SearchWorkLedger` surfaces clickable links back to active orders and ledger views during a turn while serializing queue/relay switches (`FOR UPDATE` locking on PostgreSQL).
- **One-Step Archived Original Import & Snapshot Versioning**: Added `src/pulla/server/work_imports.py` (`read_one`, `_copy`) to support `ReadArchivedWork(copy_files=true)` batch importing archived originals into `imports/` within `MAX_ARTIFACT` bounds and redirecting active-order lookups to `SearchWorkLedger(scope="mine")`; updated `src/pulla/harness/bindings.py`, `src/pulla/harness/work_tools.py`, and `src/pulla/work/view.py` (`snapshot_version`) for nested snapshot version lookup and explicit cross-tree switch guidance.
- **Documentation & Test Coverage**: Added `docs/POST_WORKFLOW.md` and updated `docs/PHILOSOPHY.md`, `skills/pulla/SKILL.md`, `src/pulla/mcp_server/assets/SKILL.md`, `tests/test_work_inbox.py`, `tests/test_work_provenance.py`, and `web/tests/api.test.mjs`.

## [0.2.7] - 2026-12-14

### Highlights

- **Template Preview, Work Inbox & Action Proposals**: Added `TemplatePreview.vue`, work inbox tests (`tests/test_work_inbox.py`), and `src/pulla/server/work_actions.py` (`options`, `available`, `propose`) to bind `finish` and `handoff` proposals to specific order revisions with explicit human HTTP confirmation; added personal active-order search (`scope=mine`), stale/cancelled opening-card rejection (`409`), and isolated retry recovery after return-step continuation failures (`docs/PULLA_EXPERIENCE_VALIDATION.md`).
- **File Contract Alternatives & Outcome Endpoints**: Extended `src/pulla/work/file_contract.py` (`alternatives`, `describe_files`, `sample_names`, `output_filename`, `require_capture_data`) and `web/src/utils/fileContract.ts` for single-choice filename alternatives (`|`) and capture payload validation; added `skill_completion` and `actual_endpoint` in `src/pulla/work/outcome.py` so early-closed orders report exact endpoints without unverified writeback claims and exclude unresolved, fallback, or zero-original orders from skill completion counts.
- **Turn Timing Breakdown, Workbench & Validation Reports**: Added `TurnTiming` (`src/pulla/sessions/timing.py`) to measure preparation, first feedback, model stream, tool execution, and wait durations without capturing user content; updated `workbench.py`, `SessionPane.vue`, `Workbench.vue`, `LampTrack.vue`, `LedgerPage.vue`, `OpeningCard.vue`, and MCP App bundles (`web/mcp-apps/card.ts`), and added `docs/PULLA_EXPERIENCE_VALIDATION.md` and `docs/SHENGCHANG_PILOT_REPORT.md`.

## [0.2.6] - 2026-12-13

### Highlights

- **Order Outcome & Receipt Attribution Hardening**: Added `src/pulla/work/outcome.py` (`summarize`, `details`, `archive_label`) along with web UI helpers and components (`orderOutcome.ts`, `OutcomeNotes.vue`, `EvidenceTime.vue`, `StepVerificationCard.vue`, `LampTrack.vue`, `LedgerPage.vue`) to surface qualified delivery vs. unresolved receipts, skipped steps, early closes, fallback notes, and child-order outcome flags; updated `src/pulla/work/preview.py` (`snapshot_slot`, `action_target`) and `src/pulla/work/view.py` (`_bound_preview`) to separate external receipts, manual portal verifications, and per-actor request conflicts cleanly.
- **Structured Manual Proposals & Wheel-Scroll Guard**: Added schema-driven manual proposal initialization and payload serialization (`hasStructuredProposalSchema`, `initManualProposalDraft`, `buildManualProposalPayload`, `retainManualProposalDrafts` in `web/src/utils/manualProposal.ts`) so manual step confirmations use the same parameter schema as agent-prepared previews, and updated `ParameterInput.vue` to blur numeric inputs on passive wheel events so scrolling does not accidentally alter numbers.
- **Session File Access, Harness & MCP App Updates**: Updated session-scoped file access checks (`src/pulla/accounts/file_access.py`), removed SDK turn/budget/tool-output caps that interrupted long runs while retaining cancellation, permission gates, container isolation, and timeouts, and refreshed session/MCP Apps views (`src/pulla/sessions/service.py`, `src/pulla/sdkhost/`, `web/mcp-apps/card.ts`).
- **Business Simulation Lab & Pilot Reports**: Added the offline business simulation service and judge (`lab/haiyue/`, `docs/fixtures/settlement-lab.connector.json`), blind-trial runbook and simulation plan (`docs/AGENT_BLIND_TRIAL_RUNBOOK.md`, `docs/AGENT_BUSINESS_SIMULATION_PLAN.md`), and the Haiyue and Xinghe pilot reports (`docs/HAIYUE_PILOT_REPORT.md`, `docs/XINGHE_PILOT_REPORT.md`).

## [0.2.5] - 2026-12-11

### Highlights

- **Nested Sub-Orders & Attached Order Snapshots**: Added `sub_order` nodes (`src/pulla/work/sub_orders.py`), cycle detection and graph audits (`templates/schema.py`, `templates/service.py`), version-pinned derived child orders (`pulla_open_sub_order` / `OpenSubOrder`), and immutable archived-order snapshot attachment (`pulla_attach_sub_order`) without cross-locking independent order owners; includes bidirectional parent/child lighting, upstream redo protection against ancestor external writes, and causal provenance preservation.
- **Workbench Tree, Sub-Order Cards & MCP Apps Support**: Added `SubOrderTree.vue`, `SubOrderCard.vue`, and `AttachSubOrderModal.vue` in the web workbench (`Workbench.vue`, `DesignBoard.vue`, `LampTrack.vue`, `LampCanvas.vue`, `MiniLampStrip.vue`, `LedgerPage.vue`), updated MCP server tools/orders (`src/pulla/mcp_server/`), MCP App cards (`web/mcp-apps/card.ts`), and `SKILL.md` (`pulla_skill_version: "2"`).

## [0.2.4] - 2026-12-10

### Highlights

- **Evidence Provenance & Safe Substitute Files**: Distinguished engine-issued external receipts (`system_issued`), human-verified resolutions (`manual_verified`), and agent/self-reported substitute submissions (`self_reported`, flagged via `is_fallback`) across `view.py`, `store.py`, `line.py`, `ledger.py`, `LampTrack.vue`, and `LedgerPage.vue`; prevents self-reported files from overwriting executed external receipts while allowing fallback files to be revised without falsely locking upstream redo.
- **Streamlined Full-Auto Consent & Model Switcher UI**: Simplified `FullAutoConsentModal` and `ExecutionSettings._valid_consent` to a two-step checkbox + terms acceptance flow without requiring a typed confirmation phrase, and polished `ModelSwitcher.vue`.
- **Work-Order Philosophy & Studio Refinements**: Clarified artifact existence vs. human trust boundaries in `README.md`, `README_CN.md`, and `docs/PHILOSOPHY.md`, alongside `TemplateStudio.vue` and `DesignBoard.vue` polish.

## [0.2.3] - 2026-12-09

### Highlights

- **Connector Binary Originals & Multipart Uploads**: Added `connector_files.py` and `connector_requests.py` so `http_declarative`, `python_isolated` (`ctx.http(..., raw=True, files=..., data=...)`), and MCP embedded resources/images can deliver and archive up to 20 binary/text originals (`_files`, 1 Byte–16 MiB per file, 64 MiB total, up to 16 MiB structured/MCP payloads) with SHA-256 digests and response-header filename resolution, plus multipart uploads referencing prior slot originals.
- **Host-Side Signing & Process-Local Connector Cache**: Added `ctx.sign(field, message, algo=..., encoding=...)` (`hmac-sha1/256/512`, `rsa-sha256` PEM PKCS#1 v1.5, `md5/sha256-prefix/suffix`; `hex`, `HEX`, `base64`, `base64url`) and bounded process-local session caching (`ctx.cache_get` / `ctx.cache_set` / `ctx.cache_delete` via `connector_cache.py`, 10–3600s TTL, isolated by slot/environment/actor).
- **Local Managed Stdio Connector MCP & Reconciliation Polish**: Added host-managed stdio execution under `<data>/sealed-mcp/<service>` for local-mode connector MCP sources with `PATH` and mapped `env` credentials, async reconciliation returning `_files` and HTTP 202 pending status, plus updated Connector Editor, Connector Sources, File Manager, and documentation (`docs/CONNECTORS.md`).

## [0.2.2] - 2026-12-08

### Highlights

- **Connector Authoring Studio & Dedicated MCP Sources**: Added the dedicated Connector Studio (`/api/connectors/studio`), agent-assisted connector authoring (`UpsertEnterpriseConnector`, `RegisterConnectorMcpSource`, `CheckCredentialSlot`, `RequestCredentialSlot`, `BindConnectorCapability`), and structured `structure_only` network inspection in the browser worker (`runtime.mjs`) so administrators can inspect request/response schemas and author connectors without exposing plaintext secrets (`connector_policy.py`, `reject_literals`, `redact_material`).
- **Per-Run Connector Cookie Jar & Common Scripts**: Added `common_source` shared helper modules (`from common import ...`), `session-auth-demo.connector.json` example pack, explicit TLS/HTTP system toggles (`allow_insecure_http`, `skip_tls_verify`), and isolated worker execution via `connector_worker.py`.
- **Chat Execution Modes & Full-Auto Consent**: Added per-session execution mode selection (`strict`, `default`, `permissive`, `full_auto`), enterprise `allow_full_auto` policy toggle with revision tracking, and explicit 3-step `FullAutoConsentModal` acknowledgment (`src/pulla/settings/execution.py`).
- **Token/Context Tracking & UI Improvements**: Improved per-request token usage deduplication and remembered model context windows (`sdkhost/runtime.py`), enhanced OpeningCard/Workbench/Ledger/CapabilityEditor/RequestPreview UX, and updated connector & skill documentation (`docs/CONNECTORS.md`, `skills/pulla/SKILL.md`).

## [0.2.1] - 2026-12-07

### Fixes & Improvements

- **Local Bash Scoping & Spreadsheet Support**: `command_pattern()` now strips leading `KEY=val` environment assignments and handles inline commands cleanly so session-scoped Bash approvals match the actual executable, while keeping explicit per-call confirmation (`explicit_confirm`) enforced for sensitive network, environment, and localhost probes; bundled `openpyxl>=3.1` in `server` and `dev` extras.
- **Turn Recovery & Timeout Tuning**: Increased default chat `max_turns` (`60` -> `100`), `FIRST_RESPONSE_SECONDS` (`90s` -> `120s`), and `STREAM_IDLE_SECONDS` (`180s` -> `300s`) with `PULLA_MAX_TURNS` / `PULLA_FIRST_RESPONSE_SECONDS` / `PULLA_STREAM_IDLE_SECONDS` overrides; read-only tool inspection turns are now treated as `retry_safe`, and interrupted/timed-out/budget turns expose a **Continue Execution** action alongside retry.
- **Attachments, Work-Order Safety & Responsive Layout**: Fixed file picker re-selection and uploaded draft tracking across turns, locked step redo once downstream external `action` steps have executed, suppressed redundant relay turns after goal completion, auto-collapsed the left sidebar on `<1440px` screens when opening the workbench panel, and wrapped composer toolbar controls to prevent overlap.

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
