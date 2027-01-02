# Runtime, Container and Data Boundaries

The server authenticates account tokens and checks permissions on every business route. Login cookies are HttpOnly and SameSite=Lax. Use HTTPS and set `PULLA_SECURE_COOKIE=1` behind a reverse proxy. Cross-origin access requires explicit origins in `PULLA_CORS_ORIGINS`. Keep development header authentication disabled on a deployment.

## Mode Comparison: Local Mode vs. Docker Mode

| Dimension | Local Mode (`PULLA_RUNTIME=local`) | Docker Mode (`PULLA_RUNTIME=docker`) |
| :--- | :--- | :--- |
| **Intended use** | Personal desktops and small teams | Multi-user production & shared deployments requiring strong isolation |
| **Agent command execution** | Account file sandbox via Windows AppContainer, macOS Seatbelt or Linux bubblewrap | Runs inside per-account non-root Docker container with Landlock `file_guard` |
| **Account directories** | Only the active account’s work directories are writable by shell commands | Mounted exclusively into each account's own container (`/pulla/*`) |
| **Enterprise connectors** | `http_declarative`, `mcp_sealed`, and sandboxed `python_isolated` (credentials stay in host RPC bridge; disable via `PULLA_ALLOW_HOST_PYTHON_ISOLATED=0` or `config.json`) — only import trusted connector packs | Full support including disposable `--network=none` `python_isolated` containers |
| **Browser runtime** | Auto-bootstrapped portable Node + `playwright-core` + Chrome/Edge or bundled Chromium (`--no-browser` to skip) | Containerized Chromium + Xvfb + noVNC (`--with-browser`) or browser-free `:slim` |
| **Python packages** | Per-account Python packages over a read-only runtime | Isolated per-account `--user` site inside container |

## File access and chat permissions

Each account has one file space. Chat folders set the starting directory and keep uploads and output organized. A chat can read and write the same account’s personal files, projects, downloads and other chats’ work files. Deleting a chat retains its files. Delete unwanted files in the file manager. Chat history, runtime credentials and business access rules remain separate.

Full Auto skips permission prompts for enabled tools. Out-of-scope paths and disabled tools are denied. Requests for missing business information and reconciliation of an unknown write result still apply.

At startup Pulla checks that a process can write to its own folder and cannot read or overwrite a sibling file. The CLI, browser, shell and Python connectors require a successful check. The web app, Resultflows and archive ledger remain available if local execution is paused. Check `checks.sandbox` on `/readyz` for `preparing`, `ok` or `unavailable`. The authenticated `/readyz?deep=1` returns HTTP 503 when execution is unavailable.

- On macOS, Chromium inherits the outer Seatbelt profile and runs without an additional renderer sandbox. Use the Docker browser when that extra layer is required.
- On Linux, Pulla prefers the distribution's `/usr/bin/bwrap` and otherwise uses the binary installed with the harness. Bash and working user namespaces are required. Pulla leaves system security policy unchanged.
- On Windows 10/11 x64, commands use AppContainer. The browser uses a restricted desktop token for Edge and Chrome. Windows checks both the original identity and the restricting SIDs (the account, logon session, Restricted Code and local Users group). This allows the Windows loader to use system libraries. Files shared with Users may also be readable. Keep Pulla data in a private NTFS directory. Browser startup stops if the restricted token can list a private parent of a work directory. Pulla grants file access only on declared trees and leaves ancestor permissions unchanged. One-shot jobs remove their temporary grants from existing and newly created files on exit. A kill-on-close Job Object manages each process tree.

The shell uses a dedicated home, temporary directory and account variables. Pulla discovers standard software installations and shares their binaries and runtime libraries read-only. An account can install a different version of a Python dependency for its shell without replacing the service’s copy. Pulla does not import a login shell, arbitrary PATH folders, proxy passwords, SSH keys or personal browser profiles. GUI apps, drivers and per-user installations outside recognized directories may be unavailable. Account variables are visible to commands in Full Auto. Keep credentials that scripts must never see in sealed connectors.

### Local network access

- On Windows, the account shell and package installer use AppContainer networking directly. They receive `internetClient` and `privateNetworkClientServer`. Private-network access includes both directions, subject to Windows network classification, firewall rules and enterprise policy. The model CLI and sealed stdio MCP processes retain `internetClient` only. The SDK launcher skips desktop loopback proxies. A model on host loopback remains unavailable to the Windows SDK.
- On Windows the account launcher creates a hidden console for the worker and supplies a private pair of anonymous pipes for Chromium control. Only the worker and browser receive their respective pipe ends after launch. No DevTools TCP port or additional host folder permissions are required. Browser setup updates older Playwright drivers automatically.
- Windows Chrome and Edge use Pulla's temporary HTTP/HTTPS proxy for web traffic. The proxy allows remote enterprise sites and rejects host, loopback and link-local destinations. The browser token limits file access. Proxy settings are browser configuration and do not impose an OS firewall on the worker. Pulla installs no firewall rule or loopback exemption.
- On macOS and Linux, the built-in browser and shell can reach public websites and enterprise sites on other machines (RFC 1918 and IPv6 unique-local addresses) through a temporary HTTP/HTTPS proxy. The Pulla server must be able to reach the site. The proxy checks all DNS answers, connects to the checked address and blocks the host’s own addresses, loopback, link-local and metadata destinations. Desktop DNS proxies may return synthetic addresses in `198.18.0.0/15` for domain names. The DNS service is trusted for that mapping. Shell clients need HTTP proxy support. Local Chrome uses an inherited pipe for browser control.
- SearchWeb and FetchWeb remain public-web tools. The SDK model connection and enterprise connectors have separate network policies. Connectors still use their registered hosts. Isolated Python connectors have no network capability.

## Docker Mode Details

Each account gets a reusable runner. The active directory is under `/pulla/sessions`. Account files live in `/pulla/shared`, `/pulla/projects` and `/pulla/downloads`. Users can browse their own container and session files in the file manager. Browser profiles and agent runtime state use dedicated account mounts. The server performs Docker operations via its socket. That socket and other accounts’ mounts must stay out of the runner.

The server and Docker daemon need paths to the same files. Set `PULLA_HOST_DATA_DIR` to a writable absolute directory on the daemon host. The server maps it to `/data/pulla`. Compose keeps PostgreSQL on a private network; the default runner uses Docker's bridge for outbound calls. Publishing the server port on loopback limits access to the host until a reverse proxy is configured.

Keys for models, connector slots and MCP subscriptions are encrypted on disk. Preserve the deployment secret or the generated key under the data directory with your backup. Encrypted credentials cannot be recovered from the database alone. A host administrator or a process with Docker socket access is trusted. See [Security reporting](../SECURITY.md).

## Public & Shared Deployment Hardening

If you expose Pulla beyond loopback (`PULLA_BIND=127.0.0.1` by default) to a team VPC or public network, apply these three hardening controls:

1. **Docker socket isolation**: Prefer placing `tecnativa/docker-socket-proxy` (allowing `CONTAINERS`, `EXEC`, and `IMAGES` only) on an internal network and setting `PULLA_DOCKER_HOST=tcp://docker-proxy:2375` instead of mounting `/var/run/docker.sock` directly into the `pulla` container.
2. **Runner outbound allowlist & host isolation**: Keep `PULLA_RUNNER_NETWORK` isolated from the database network. Keep the default `PULLA_RUNNER_ALLOW_HOST_GATEWAY=0` so containers do not receive `--add-host host.docker.internal:host-gateway`. Use an outbound firewall or HTTP proxy to allow required business systems and block host services and cloud metadata. Configure `allowed_hosts` on every enterprise connector.
3. **Resource caps & TTLs**: Every account container starts with `--cap-drop ALL`, `--security-opt no-new-privileges`, memory/CPU caps, and `--pids-limit 256` (`PULLA_DOCKER_PIDS_LIMIT`). Idle containers stop automatically after `PULLA_DOCKER_IDLE_SECONDS=1800`; for shared demos, also set `PULLA_DOCKER_MAX_AGE_SECONDS=3600` to force hard container recycling.
