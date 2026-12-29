# Reporting a vulnerability

Use the repository’s **Security → Report a vulnerability** form when enabled. Otherwise contact a maintainer through the repository owner's published private contact channel. Include the affected version, deployment type, impact and a minimal description using synthetic data. Share sensitive details only in private. Maintainers will confirm receipt, coordinate a fix and agree on disclosure timing.

## Runtime & Installation Trust Boundaries

Pulla supports two runtime modes with distinct security boundaries:

- **Local mode** enforces an account file boundary with Windows AppContainer, macOS Seatbelt or Linux bubblewrap. Shared system libraries are readable. Local execution stays disabled until the startup sandbox check succeeds. The web service can still serve Resultflows and the archive ledger. Chats within the same account share files. On macOS the account sandbox covers Chrome and its children, with the inner Chromium sandbox disabled. Only import trusted connector packs. Set PULLA_ALLOW_HOST_PYTHON_ISOLATED=0 to disable local Python connectors. See [runtime limits](docs/CONTAINER_AND_SECURITY.md).
- **Docker Mode (`PULLA_RUNTIME=docker`, required for teams & production)**: Each account runs inside an isolated non-root container (`--cap-drop ALL`, `no-new-privileges`, Landlock `file_guard`). The Docker socket gives the trusted server control over the Docker host; run it on a dedicated machine/VM or behind `docker-socket-proxy`.
- **Installer scripts & browser bootstrap (`install.sh` / `install.ps1` / `pulla start`)**: One-line installers fetch `uv` and GitHub Release wheels over HTTPS without pinned checksums (`MIRROR=cn` additionally uses Aliyun PyPI mirror and `ghfast.top` for standalone Python/wheel downloads unless overridden). On first local start (unless `--no-browser` is passed), Pulla also downloads a SHA256-verified portable Node LTS archive (`nodejs.org` / `npmmirror.com`), `playwright-core` from npm, and—if no system Chrome/Edge is detected—Chromium from the Playwright CDN. Security-sensitive environments should audit scripts, pass `--mirror global` / `--no-browser`, build from source, or pin Docker image digests.

Treat host administrators, container images, and model providers as trust boundaries. Keep credentials and database backups protected. See [Runtime & Container Security](docs/CONTAINER_AND_SECURITY.md).
