# Install and operate Pulla

## Docker Compose

Install Docker Engine with Compose v2 or newer, or a compatible desktop distribution. The host needs disk space for two application images, database storage and account files. For a published release, set `PULLA_REPOSITORY` to its GitHub owner and repository. Example commands from a release checkout:

```sh
export PULLA_REPOSITORY=pulla-ai/pulla
PULLA_DIR=./pulla-install sh install.sh
# For a release also published on ACR:
MIRROR=cn PULLA_DIR=./pulla-cn sh install.sh
```

Open `http://localhost:8780`, create the first administrator and follow the guide in the work-order lobby. Verify one model, import the two local example orders, then configure a real enterprise template or connector. Examples can be tried before adding a model. The deployment directory contains the Compose file, a private .env and the mounted data directory. A first deployment on a shared network should be initialized locally before opening remote access.

### Windows (x86_64 and ARM64)

Published images include both `linux/amd64` and `linux/arm64`, so Windows x86_64 and ARM64 run natively under **Docker Desktop with the WSL2 backend**:

1. Run `wsl --update` in PowerShell (so the WSL2 Linux kernel is 6.6+ with Landlock enabled), then start Docker Desktop.
2. Run the one-line installer in a **WSL2 terminal** (Ubuntu/Debian, recommended for best filesystem performance) or **Git Bash** (the installer automatically converts the Windows data path and sets `MSYS_NO_PATHCONV=1`).
3. Keep the installation inside Docker Compose; running the Python server directly on bare Windows without Docker is not supported.

## Source checkout

```sh
uv sync --extra server --extra harness --extra postgres --extra dev
npm --prefix web ci && npm --prefix web run build
INSTALL_BROWSER=1 docker/runner/build.sh
PULLA_DOCKER_IMAGE=pulla-runner:latest uv run --no-sync pulla-server --data var/pulla --static web/dist
```

Local development defaults to SQLite. Set `PULLA_DATABASE_URL` for PostgreSQL 16. Switching to a fresh database creates an empty instance. For frontend development, run `npm --prefix web run dev` with the backend running. Port 5173 is the Vite development server. The packaged application is served on 8780.

## Backup, upgrade and recovery

In the installation directory, stop writes with `docker compose stop pulla`, run `docker compose exec -T postgres pg_dump -U pulla -Fc pulla > pulla.dump`, back up the data directory and deployment secret together, then start the service. For SQLite, stop the server and copy its entire data directory including database sidecars. Restore into an isolated instance first and open a real archived file. The database dump alone cannot restore delivery files.

Retain the .env and mount path. Select a published version and rerun the installer, or update the images with Compose after pulling the matching runner. Probe `/healthz` for the process and `/readyz` for database, Docker and runner availability. Missing runner images or a CLI/SDK mismatch stop startup with a diagnostic. Use `docker compose logs pulla postgres` and the request ID to investigate failures.
