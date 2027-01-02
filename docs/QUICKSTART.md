# Install and operate Pulla

## Local mode on Windows, macOS and Linux

On Linux Pulla uses the system bubblewrap if installed. The runtime dependencies supply a portable copy and public CA certificates on both fresh installs and upgrades. Local execution needs working user namespaces and Bash. On minimal systems the installer can add a missing Bash when run as root. It never requests sudo or changes kernel policy.

```sh
# macOS / Linux
curl -fsSL https://raw.githubusercontent.com/pulla-ai/pulla/main/install.sh | sh
# China mirror
curl -fsSL https://raw.githubusercontent.com/pulla-ai/pulla/main/install.sh | MIRROR=cn sh
```

On Windows, run PowerShell as your regular user. At startup Pulla reuses Git for Windows or prepares a verified portable copy under `~/.pulla/tools/git` in the background. No Docker, WSL, extra Windows user or firewall exception is required. From a source checkout, use `.\install.ps1 -Local`. To install the published build, run

```powershell
irm https://raw.githubusercontent.com/pulla-ai/pulla/main/install.ps1 | iex
```

Manage the service with `pulla start`, `pulla stop`, `pulla restart`, `pulla status`, `pulla logs -f`, `pulla open`, `pulla doctor`, `pulla setup-browser`, `pulla upgrade`, and `pulla uninstall`. Data lives in `~/.pulla/data` (SQLite) by default.

- **Supported platforms** include macOS 11+ with sandbox-exec, glibc Linux with bubblewrap and native Windows 10/11 x64. On Windows, use a local NTFS data directory you own outside Program Files. Pulla can open the account library even when Windows disallows creating symbolic links. Docker and WSL are optional.
- **Built-in browser (automatic on first `pulla start`)**: Local mode automatically downloads a verified portable Node LTS (`~/.pulla/browser/node`, `.tar.gz`/`.zip`), installs `playwright-core`, reuses system Chrome/Edge if present (total footprint ~600 MB with Pulla), or downloads Chromium with `--no-shell` into `~/.pulla/browser/browsers` (total footprint ~900 MB–1 GB). Subsequent starts skip in <1 ms. Use `--no-browser` (or `"browser": "off"` in `~/.pulla/config.json`) to skip, or `pulla setup-browser --force` to repair/reinstall. On headless Linux (no `DISPLAY`/`WAYLAND_DISPLAY`), Pulla automatically runs headless Chromium; minimal Linux servers missing shared libraries (`libnss3`, `libgbm1`, etc.) may need `sudo ~/.pulla/browser/node/bin/node ~/.pulla/browser/node_modules/playwright-core/cli.js install-deps chromium`.
- **Account isolation** is checked on local startup, including after `pulla upgrade` from 0.2.12. Resultflows and the archive ledger stay available during setup. Local agent execution starts only after the check passes. If the check fails, use `pulla doctor` for the reason and `pulla restart` to retry. See [file access, browser isolation and connector settings](CONTAINER_AND_SECURITY.md).

## Docker Compose (Team / Multi-User Production)

Install Docker Engine with Compose v2 or newer, or a compatible desktop distribution. Docker mode deploys Pulla with PostgreSQL 16 and per-account container isolation, defaulting to the lightweight `:slim` runner image (add `--with-browser` to include containerized Chromium):

```sh
sh install.sh --docker
# China mirror (ACR):
MIRROR=cn sh install.sh --docker
# With containerized Chromium:
sh install.sh --docker --with-browser
```

- **Linux tips**: Non-root Linux users may need `sudo usermod -aG docker $USER && newgrp docker`. For rootless Docker, set `PULLA_DOCKER_SOCK=$XDG_RUNTIME_DIR/docker.sock` in `.env`. On SELinux-enforcing hosts (Fedora/RHEL), verify bind-mount labeling for `PULLA_HOST_DATA_DIR`.
- **Upgrading v0.1.0 Docker installs**: Rerunning `install.sh` automatically detects existing Docker deployments and preserves your `.env` runner image flavor unless `--slim` or `--with-browser` is passed explicitly.

Open `http://localhost:8780`, create the first administrator and follow the onboarding guide. Verify one model, import the two local example Resultflows, then configure a real enterprise template or connector. Examples can be tried before adding a model. The deployment directory contains the Compose file, a private `.env` (with `PULLA_RUNTIME=docker`) and the mounted data directory. A first deployment on a shared network should be initialized locally before opening remote access.

### Windows with Docker Desktop

Published images include both `linux/amd64` and `linux/arm64`, so Windows x86_64 and ARM64 also support Docker mode via PowerShell (`install.ps1 -Docker`) or WSL2 (`sh install.sh --docker`).

## Source checkout

```sh
uv sync --extra server --extra harness --extra dev
npm --prefix web ci && npm --prefix web run build && npm --prefix web run build:mcp-apps
# Local mode (no Docker):
uv run --no-sync pulla start -f
# Or Docker mode:
INSTALL_BROWSER=1 docker/runner/build.sh
PULLA_RUNTIME=docker PULLA_DOCKER_IMAGE=pulla-runner:latest uv run --no-sync pulla-server --data var/pulla --static web/dist
```

Local development defaults to SQLite. Set `PULLA_DATABASE_URL` for PostgreSQL 16. Switching to a fresh database creates an empty instance. For frontend development, run `npm --prefix web run dev` with the backend running. Port 5173 is the Vite development server. The packaged application is served on 8780.

## Backup, upgrade and recovery

In the installation directory, stop writes with `docker compose stop pulla`, run `docker compose exec -T postgres pg_dump -U pulla -Fc pulla > pulla.dump`, back up the data directory and deployment secret together, then start the service. For SQLite, stop the server and copy its entire data directory including database sidecars. Restore into an isolated instance first and open a real archived file. The database dump alone cannot restore delivery files.

Retain the .env and mount path. Select a published version and rerun the installer, or update the images with Compose after pulling the matching runner. Probe `/healthz` for the process and `/readyz` for database, Docker and runner availability. Missing runner images or a CLI/SDK mismatch stop startup with a diagnostic. Use `docker compose logs pulla postgres` and the request ID to investigate failures.
