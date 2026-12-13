# Runtime, Container and Data Boundaries

The server authenticates account tokens and checks permissions on every business route. Login cookies are HttpOnly and SameSite=Lax. Use HTTPS and set `PULLA_SECURE_COOKIE=1` behind a reverse proxy. Cross-origin access requires explicit origins in `PULLA_CORS_ORIGINS`. Keep development header authentication disabled on a deployment.

## Mode Comparison: Local Mode vs. Docker Mode

| Dimension | Local Mode (`PULLA_RUNTIME=local`) | Docker Mode (`PULLA_RUNTIME=docker`) |
| :--- | :--- | :--- |
| **Intended use** | Personal desktops & trusted small teams (no strict isolation) | Multi-user production & shared deployments requiring strong isolation |
| **Agent command execution** | Runs directly under the host OS user (same host permissions) | Runs inside per-account non-root Docker container with Landlock `file_guard` |
| **Account directories** | Separated by folder (`accounts/<actor>/`) — **organizational only, not an isolation boundary** | Mounted exclusively into each account's own container (`/pulla/*`) |
| **Enterprise connectors** | `http_declarative`, `mcp_sealed`, and host-subprocess `python_isolated` (credentials stay in host RPC bridge; disable via `PULLA_ALLOW_HOST_PYTHON_ISOLATED=0` or `config.json`) — only import trusted connector packs | Full support including disposable `--network=none` `python_isolated` containers |
| **Browser runtime** | Auto-bootstrapped portable Node + `playwright-core` + Chrome/Edge or bundled Chromium (`--no-browser` to skip) | Containerized Chromium + Xvfb + noVNC (`--with-browser`) or browser-free `:slim` |
| **Python packages** | Shared local venv (core Pulla/server packages protected from UI overwrite) | Isolated per-account `--user` site inside container |

## File access and chat permissions

Full Auto applies to one authorized chat. It does not grant access to other chats’ files. In local mode, Pulla checks file tools and recognizable paths in shell commands. Request read access to personal or other session files before inspecting or copying them into the current workspace. A script still runs with the host OS user's permissions. Use Docker mode when you need OS-enforced separation.

## Docker Mode Details

Each account gets a reusable runner. The active directory is under `/pulla/sessions`. Account files live in `/pulla/shared`, `/pulla/projects` and `/pulla/downloads`. Agent access outside a session requires approval. Users can browse their own container and session files in the file manager. Browser profiles and agent runtime state use dedicated account mounts. The server performs Docker operations via its socket. That socket and other accounts’ mounts must stay out of the runner.

The server and Docker daemon need paths to the same files. Set `PULLA_HOST_DATA_DIR` to a writable absolute directory on the daemon host. The server maps it to `/data/pulla`. Compose keeps PostgreSQL on a private network; the default runner uses Docker's bridge for outbound calls. Publishing the server port on loopback limits access to the host until a reverse proxy is configured.

Keys for models, connector slots and MCP subscriptions are encrypted on disk. Preserve the deployment secret or the generated key under the data directory with your backup. Encrypted credentials cannot be recovered from the database alone. A host administrator or a process with Docker socket access is trusted. See [Security reporting](../SECURITY.md).

## Public & Shared Deployment Hardening

If you expose Pulla beyond loopback (`PULLA_BIND=127.0.0.1` by default) to a team VPC or public network, apply these three hardening controls:

1. **Docker socket isolation**: Prefer placing `tecnativa/docker-socket-proxy` (allowing `CONTAINERS`, `EXEC`, and `IMAGES` only) on an internal network and setting `PULLA_DOCKER_HOST=tcp://docker-proxy:2375` instead of mounting `/var/run/docker.sock` directly into the `pulla` container.
2. **Runner outbound allowlist & host isolation**: Keep `PULLA_RUNNER_NETWORK` isolated from the database network. Set `PULLA_RUNNER_ALLOW_HOST_GATEWAY=0` so containers do not receive `--add-host host.docker.internal:host-gateway`, attach an outbound firewall or allowlisted HTTP proxy (blocking `169.254.169.254` cloud metadata and RFC1918 LAN ranges), and rely on `allowed_hosts` on every enterprise connector.
3. **Resource caps & TTLs**: Every account container starts with `--cap-drop ALL`, `--security-opt no-new-privileges`, memory/CPU caps, and `--pids-limit 256` (`PULLA_DOCKER_PIDS_LIMIT`). Idle containers stop automatically after `PULLA_DOCKER_IDLE_SECONDS=1800`; for shared demos, also set `PULLA_DOCKER_MAX_AGE_SECONDS=3600` to force hard container recycling.
