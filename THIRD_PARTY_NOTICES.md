# Third-Party Notices

Pulla incorporates or distributes the following major third-party open-source components and runtime dependencies. Each component remains subject to its own copyright notice and license terms.

## Upstream SDK & CLI Notice

- **Anthropic Claude Agent SDK (`claude-agent-sdk`) and bundled Claude Code CLI**
  - Pulla's containerized agent harness depends on `claude-agent-sdk` and executes the matching Linux Claude Code CLI binary inside per-account runner containers.
  - Use and redistribution of `claude-agent-sdk` and the Claude Code CLI are governed by Anthropic's applicable SDK license and the [Anthropic Commercial Terms of Service](https://www.anthropic.com/legal/commercial-terms). Operators and users self-hosting or redistributing Pulla images must independently review and comply with Anthropic's upstream terms.

## Backend & Container Python Dependencies

| Component | License | Project / Notes |
| --- | --- | --- |
| Starlette | BSD-3-Clause | ASGI web framework |
| Uvicorn | BSD-3-Clause | ASGI server |
| cryptography | Apache-2.0 / BSD-3-Clause | Authenticated encryption for secrets & credentials |
| psycopg (`psycopg[binary,pool]`) | LGPL-3.0-only | Optional PostgreSQL 16 driver and connection pool |
| websockets | BSD-3-Clause | WebSocket transport for live browser VNC bridge |
| python-multipart | Apache-2.0 | Multipart form/file upload parsing |
| httpx | BSD-3-Clause | HTTP client |
| certifi | MPL-2.0 | Public CA certificates for sandboxed commands on macOS and Linux |
| [bubblewrap-bin](https://pypi.org/project/bubblewrap-bin/) | LGPL-2.0-or-later | Portable [bubblewrap](https://github.com/containers/bubblewrap) for Linux hosts without a system installation |
| PyYAML | MIT | YAML pack/configuration parsing |
| uv | Apache-2.0 / MIT | Python package installer in runner image |
| pandas / openpyxl / pypdf / python-docx / Pillow / beautifulsoup4 / lxml / requests / curl_cffi | BSD-3-Clause / MIT / Apache-2.0 / HPND | Pre-installed runner container office and data libraries |

## Frontend & Browser Worker Dependencies

| Component | License | Project / Notes |
| --- | --- | --- |
| Vue (`vue`, `vue-router`) | MIT | Web workbench UI |
| Marked | MIT | Markdown rendering |
| DOMPurify | Apache-2.0 / MPL-2.0 | HTML sanitization |
| noVNC (`@novnc/novnc`) | MPL-2.0 | Live interactive browser display in the web workbench |
| Playwright Core (`playwright-core`) | Apache-2.0 | Browser automation protocol driver |
| Model Context Protocol SDK (`@modelcontextprotocol/client`, `@modelcontextprotocol/ext-apps`) | MIT | MCP Apps card host and protocol types |
| Vite / TypeScript / Zod | MIT | Frontend build toolchain and validation |

## Runner Container Browser, Desktop & Fonts

| Component | License | Project / Notes |
| --- | --- | --- |
| Debian Chromium (`chromium`) | BSD-3-Clause (and Chromium component licenses) | Open-source browser installed uniformly on `amd64` and `arm64` runner images |
| `puppeteer-extra-plugin-stealth` (evasions, v2.11.2) | MIT | Bundled at `docker/runner/chrome-extensions/stealth/` with original `LICENSE` and `SOURCE.txt` |
| Xvfb / x11-utils / xauth | MIT (X.Org) | Virtual X11 display (`:99`) |
| Openbox | GPL-2.0-or-later | Minimal window manager inside the runner container |
| x11vnc | GPL-2.0-or-later | Localhost-only VNC server bridged into the workbench |
| D-Bus (`dbus-x11`) / `libnss-wrapper` / `tini` | AFL-2.1 or GPL-2.0+ / BSD-3-Clause / MIT | Session bus, non-root UID resolution, and PID 1 signal reaping |
| Noto Fonts (`fonts-noto-core`, `fonts-noto-cjk`, `fonts-noto-color-emoji`) & Liberation Fonts (`fonts-liberation`) | SIL OFL-1.1 | CJK, Latin, and emoji typography in container browser |
| Poppler (`poppler-utils`), `ripgrep`, `jq`, `git`, `curl`, `wget`, `sqlite3` | GPL-2.0 / MIT / Unlicense / curl / Public Domain | Standard CLI utilities in Debian-based runner image |

---

For full license texts of system packages installed from Debian repositories inside the container images, see `/usr/share/doc/*/copyright` inside the corresponding image.
