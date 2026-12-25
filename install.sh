#!/bin/sh
set -eu
umask 077

host_os=$(uname -s)
is_windows_sh=0
case "$host_os" in
  MINGW*|MSYS*|CYGWIN*)
    is_windows_sh=1
    export MSYS_NO_PATHCONV=1
    export MSYS2_ARG_CONV_EXCL="*"
    ;;
esac

DEFAULT_REPO="pulla-ai/pulla"
DEFAULT_CN_REGISTRY="crpi-2lcw25yiy0oboodr.cn-hangzhou.personal.cr.aliyuncs.com/pulla-ai"
CN_PYPI_INDEX="https://mirrors.aliyun.com/pypi/simple/"
CN_GH_PROXY="https://ghfast.top"

mode="local"
mode_explicit=0
with_browser=0
explicit_slim=0
no_browser=0
no_start=0
mirror=${MIRROR:-auto}
version=${PULLA_VERSION:-}
port=${PULLA_PORT:-8780}
repo=${PULLA_REPOSITORY:-$DEFAULT_REPO}
cn_registry=${PULLA_CN_REGISTRY:-$DEFAULT_CN_REGISTRY}

while [ $# -gt 0 ]; do
  case "$1" in
    --docker) mode="docker"; mode_explicit=1; shift ;;
    --local) mode="local"; mode_explicit=1; shift ;;
    --with-browser) with_browser=1; explicit_slim=0; shift ;;
    --slim) explicit_slim=1; with_browser=0; shift ;;
    --no-browser) no_browser=1; shift ;;
    --no-start) no_start=1; shift ;;
    --mirror) mirror=${2:?select auto, cn or global}; shift 2 ;;
    --version) version=${2:?provide a version tag like v0.2.0}; shift 2 ;;
    --port) port=${2:?provide a port number}; shift 2 ;;
    -h|--help)
      cat <<'HELP'
Usage: sh install.sh [options]

Options:
  --local                  Install lightweight local runtime (default on fresh install, no Docker required)
  --docker                 Install or upgrade Docker Compose stack (PostgreSQL + per-account containers)
  --with-browser           With --docker: use full runner image with Chromium
  --slim                   With --docker: use browser-free :slim runner image (default on fresh install)
  --no-browser             With --local: skip automatic browser environment setup on first start
  --mirror auto|cn|global  Select mirror source (or set MIRROR=cn)
  --version vX.Y.Z         Install or upgrade to a specific release tag
  --port PORT              Listen port (default: 8780)
  --no-start               Install without starting immediately
HELP
      exit 0
      ;;
    *)
      echo "Unknown option: $1 (run with --help)" >&2
      exit 2
      ;;
  esac
done

source_dir=
case "$0" in install.sh|*/install.sh) source_dir=$(cd "$(dirname "$0")" && pwd -P);; esac
pulla_home=${PULLA_HOME:-"$HOME/.pulla"}

# Auto-detect existing v0.1.0 / Docker Compose installations when mode is not explicitly chosen
# so rerunning `install.sh` upgrades Docker in place instead of silently creating an empty local install.
if [ "$mode_explicit" = 0 ]; then
  existing_cfg="$pulla_home/config.json"
  if [ -f "$existing_cfg" ] && grep -q '"mode"[[:space:]]*:[[:space:]]*"docker"' "$existing_cfg" 2>/dev/null; then
    mode="docker"
    saved_compose=$(sed -n 's/.*"compose_dir"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' "$existing_cfg" | head -n 1)
    if [ -n "$saved_compose" ] && [ -z "${PULLA_DIR:-}" ]; then
      PULLA_DIR="$saved_compose"
    fi
    echo "Detected existing Docker installation in $existing_cfg; upgrading in Docker mode (pass --local to install local mode separately)."
  elif [ -f "${PULLA_DIR:-./pulla}/docker-compose.yml" ] && [ -f "${PULLA_DIR:-./pulla}/.env" ] && grep -q '^PULLA_IMAGE_REGISTRY=' "${PULLA_DIR:-./pulla}/.env" 2>/dev/null; then
    mode="docker"
    echo "Detected existing Docker installation in ${PULLA_DIR:-./pulla}; upgrading in Docker mode (pass --local to install local mode separately)."
  elif [ -z "${PULLA_DIR:-}" ] && [ -f "./docker-compose.yml" ] && [ -f "./.env" ] && grep -q '^PULLA_IMAGE_REGISTRY=' "./.env" 2>/dev/null && [ ! -f "./pyproject.toml" ]; then
    mode="docker"
    PULLA_DIR="."
    echo "Detected existing Docker installation in current directory; upgrading in Docker mode (pass --local to install local mode separately)."
  fi
fi

detect_cn() {
  if [ "$mirror" = cn ]; then
    echo 1
  elif [ "$mirror" = global ]; then
    echo 0
  elif ! curl -sS --max-time 4 https://ghcr.io/v2/ -o /dev/null 2>&1; then
    echo 1
  else
    echo 0
  fi
}

write_pulla_config() {
  cfg_mode=$1
  cfg_compose_dir=$2
  cfg_data_dir=$3
  cfg_mirror=$4
  cfg_browser=${5:-auto}
  mkdir -p "$pulla_home/logs"
  if [ "$cfg_mode" = "local" ]; then
    mkdir -p "$cfg_data_dir"
  fi
  cat > "$pulla_home/config.json" <<EOF
{
  "mode": "$cfg_mode",
  "host": "127.0.0.1",
  "port": $port,
  "data_dir": "$cfg_data_dir",
  "compose_dir": "$cfg_compose_dir",
  "browser": "$cfg_browser",
  "mirror": "$cfg_mirror",
  "repo": "$repo"
}
EOF
}

ensure_uv() {
  export PATH="$HOME/.local/bin:$HOME/.cargo/bin:$PATH"
  if command -v uv >/dev/null 2>&1; then
    return 0
  fi
  echo "Installing uv (Python package & runtime manager)..."
  curl -LsSf https://astral.sh/uv/install.sh | sh
  export PATH="$HOME/.local/bin:$HOME/.cargo/bin:$PATH"
  if ! command -v uv >/dev/null 2>&1; then
    echo "Failed to install uv. Install it manually from https://docs.astral.sh/uv/ and rerun." >&2
    exit 1
  fi
}

# Prefer the distribution AppArmor profile. The harness also bundles bwrap.
ensure_linux_bash() (
  [ -x /bin/bash ] && [ -x /usr/bin/bwrap ] && return 0
  [ "$(id -u)" = 0 ] || { [ -x /bin/bash ]; return; }
  umask 022
  install_system_package() {
    if command -v apt-get >/dev/null 2>&1; then
      apt-get install -y --no-install-recommends "$1"
    elif command -v dnf >/dev/null 2>&1; then
      dnf install -y "$1"
    elif command -v yum >/dev/null 2>&1; then
      yum install -y "$1"
    elif command -v zypper >/dev/null 2>&1; then
      zypper --non-interactive install "$1"
    elif command -v pacman >/dev/null 2>&1; then
      pacman -S --needed --noconfirm "$1"
    fi
  }
  if command -v apt-get >/dev/null 2>&1; then apt-get update || :; fi
  [ -x /bin/bash ] || install_system_package bash || :
  [ -x /usr/bin/bwrap ] || install_system_package bubblewrap || :
  [ -x /bin/bash ]
) </dev/null

check_local_platform_support() {
  case "$host_os" in
    Darwin)
      mac_major=$(sw_vers -productVersion 2>/dev/null | awk -F. '{print $1}')
      if [ -n "$mac_major" ] && [ "$mac_major" -lt 11 ] 2>/dev/null; then
        echo "Local mode requires macOS 11 or newer (claude-agent-sdk ships macOS 11+ wheels)." >&2
        echo "Please use Docker mode instead: sh install.sh --docker" >&2
        exit 1
      fi
      ;;
    Linux)
      arch=$(uname -m)
      case "$arch" in
        x86_64|amd64|aarch64|arm64) : ;;
        *)
          echo "Local mode on Linux requires x86_64 or arm64 (detected $arch; claude-agent-sdk has no wheel for $arch)." >&2
          echo "Please use Docker mode instead: sh install.sh --docker" >&2
          exit 1
          ;;
      esac
      if [ -f /etc/alpine-release ] || (ldd --version 2>&1 | grep -qi musl); then
        echo "Local mode requires glibc Linux (Alpine/musl is not supported by claude-agent-sdk wheels)." >&2
        echo "Please use Docker mode instead: sh install.sh --docker" >&2
        exit 1
      fi
      ensure_linux_bash || echo "Bash is unavailable. Local agent execution requires /bin/bash." >&2
      ;;
  esac
}

resolve_wheel_url() {
  use_cn_flag=$1
  raw_url=""
  if [ -n "${PULLA_WHEEL_URL:-}" ]; then
    printf '%s\n' "$PULLA_WHEEL_URL"
    return 0
  fi
  if [ -n "$version" ]; then
    ver_num=$(printf '%s' "$version" | sed 's/^v//')
    raw_url="https://github.com/$repo/releases/download/$version/pulla-${ver_num}-py3-none-any.whl"
  else
    api_json=$(curl -fsSL --retry 2 --max-time 20 "https://api.github.com/repos/$repo/releases/latest" || true)
    raw_url=$(printf '%s' "$api_json" | sed -n 's/.*"browser_download_url"[[:space:]]*:[[:space:]]*"\([^"]*pulla-[^"]*\.whl\)".*/\1/p' | head -n 1)
  fi
  if [ -z "$raw_url" ]; then
    return 1
  fi
  gh_proxy=${PULLA_GH_PROXY:-}
  if [ -z "$gh_proxy" ] && [ "$use_cn_flag" = 1 ]; then
    gh_proxy="$CN_GH_PROXY"
  fi
  if [ -n "$gh_proxy" ]; then
    printf '%s/%s\n' "${gh_proxy%/}" "$raw_url"
  else
    printf '%s\n' "$raw_url"
  fi
}

if [ "$mode" = "local" ]; then
  check_local_platform_support
  use_cn=$(detect_cn)
  ensure_uv
  if [ "$use_cn" = 1 ]; then
    export UV_DEFAULT_INDEX="$CN_PYPI_INDEX"
    export UV_PYTHON_INSTALL_MIRROR="${UV_PYTHON_INSTALL_MIRROR:-${CN_GH_PROXY}/https://github.com/astral-sh/python-build-standalone/releases/download}"
  fi

  install_spec=""
  staged_static=""
  cleanup_stage() {
    if [ -n "$staged_static" ] && [ -d "$staged_static" ]; then
      rm -rf "$staged_static"
    fi
  }
  trap cleanup_stage EXIT

  if [ -z "${PULLA_WHEEL_URL:-}" ] && [ -z "$version" ] && [ -n "$source_dir" ] && [ -f "$source_dir/pyproject.toml" ] && [ -f "$source_dir/src/pulla/cli.py" ]; then
    need_web_build=0
    if [ ! -f "$source_dir/web/dist/index.html" ] || [ "${PULLA_REBUILD_WEB:-0}" = "1" ]; then
      need_web_build=1
    elif [ -d "$source_dir/web/src" ] && [ -n "$(find "$source_dir/web/src" -type f -newer "$source_dir/web/dist/index.html" 2>/dev/null | head -n 1)" ]; then
      need_web_build=1
    fi
    if [ "$need_web_build" = 1 ]; then
      if command -v npm >/dev/null 2>&1; then
        echo "Building web UI from local checkout..."
        npm --prefix "$source_dir/web" ci
        npm --prefix "$source_dir/web" run build
        npm --prefix "$source_dir/web" run build:mcp-apps
      else
        echo "Warning: web/dist is missing or stale and npm is unavailable; Web UI may be unavailable or outdated." >&2
      fi
    fi
    if [ -f "$source_dir/web/dist/index.html" ]; then
      staged_static="$source_dir/src/pulla/server/static_dist"
      rm -rf "$staged_static"
      cp -r "$source_dir/web/dist" "$staged_static"
    fi
    install_spec="${source_dir}[server,harness]"
    echo "Installing Pulla from local checkout: $source_dir"
  else
    wheel_url=$(resolve_wheel_url "$use_cn") || {
      echo "Could not find a published wheel for $repo." >&2
      echo "Pass PULLA_WHEEL_URL=... or --version v0.2.0, or run with --docker instead." >&2
      exit 1
    }
    install_spec="pulla[server,harness] @ $wheel_url"
    echo "Installing Pulla (local mode, no Docker required)..."
  fi

  uv tool install --force --python 3.12 "$install_spec"
  cleanup_stage
  staged_static=""
  uv tool update-shell >/dev/null 2>&1 || true
  effective_mirror="$mirror"
  if [ "$effective_mirror" = "auto" ] && [ "$use_cn" = 1 ]; then
    effective_mirror="cn"
  fi
  browser_cfg="auto"
  if [ "$no_browser" = 1 ]; then
    browser_cfg="off"
  fi
  write_pulla_config "local" "" "$pulla_home/data" "$effective_mirror" "$browser_cfg"

  pulla_bin=$(command -v pulla || printf '%s' "$HOME/.local/bin/pulla")
  if [ "$no_start" = 0 ]; then
    if [ "$no_browser" = 1 ]; then
      "$pulla_bin" start --port "$port" --no-browser
    else
      echo "Starting Pulla (first launch automatically prepares the local browser environment; this may take 40s-3min once, pass --no-browser to skip)..."
      "$pulla_bin" start --port "$port"
    fi
  else
    echo "Pulla installed. Run 'pulla start' to launch (first start will also prepare the local browser environment unless --no-browser is passed)."
  fi
  case ":$PATH:" in
    *":$HOME/.local/bin:"*) : ;;
    *)
      echo "Note: add ~/.local/bin to your shell PATH (e.g. export PATH=\"\$HOME/.local/bin:\$PATH\") to run 'pulla' from any terminal."
      ;;
  esac
  exit 0
fi

# -- Docker Compose mode (--docker) ------------------------------------------
if ! command -v docker >/dev/null || ! docker compose version >/dev/null 2>&1 || ! docker info >/dev/null 2>&1; then
  case "$host_os" in
    Darwin) echo "Start Docker Desktop, OrbStack or Colima." ;;
    MINGW*|MSYS*|CYGWIN*) echo "Start Docker Desktop for Windows with the WSL2 backend enabled." ;;
    *)
      if command -v docker >/dev/null 2>&1; then
        echo "Start Docker Engine and ensure your user can access the Docker socket (e.g. sudo usermod -aG docker \$USER && newgrp docker)."
      else
        echo "Install and start Docker Engine with the Docker Compose plugin."
      fi
      ;;
  esac
  echo "Check docker info and docker compose version, then run the installer again." >&2
  exit 1
fi

dir=${PULLA_DIR:-./pulla}
mkdir -p "$dir"
dir=$(cd "$dir" && pwd -P)
compose_version=${version:-latest}
compose_version=$(printf '%s' "$compose_version" | sed 's/^v//')
calc_runner_tag() {
  ver=$1
  want_full=$2
  if [ "$want_full" = 1 ]; then
    printf '%s\n' "$ver"
  elif [ "$ver" = "latest" ]; then
    printf 'slim\n'
  else
    printf '%s-slim\n' "$ver"
  fi
}
runner_tag=$(calc_runner_tag "$compose_version" "$with_browser")

set_env_var() {
  key=$1
  val=$2
  tmp=$(mktemp .env.XXXXXX)
  if grep -q "^${key}=" .env 2>/dev/null; then
    awk -v k="$key" -v v="$val" 'index($0, k "=") == 1 { print k "=" v; next } { print }' .env > "$tmp"
  else
    cat .env > "$tmp"
    printf '%s=%s\n' "$key" "$val" >> "$tmp"
  fi
  mv "$tmp" .env
}

get_env_var() {
  key=$1
  awk -v k="$key" 'index($0, k "=") == 1 { print substr($0, length(k) + 2); exit }' .env 2>/dev/null || true
}

if [ ! -s "$dir/docker-compose.yml" ] || [ -n "$repo" ] || { [ -n "$source_dir" ] && [ -f "$source_dir/docker-compose.yml" ]; }; then
  stage=$(mktemp "$dir/.compose.XXXXXX")
  trap 'rm -f "$stage"' EXIT
  if { [ -n "$source_dir" ] && [ -f "$source_dir/docker-compose.yml" ]; }; then
    cp "$source_dir/docker-compose.yml" "$stage"
  else
    : "${repo:?Set PULLA_REPOSITORY=owner/pulla for the release you are installing}"
    compose_ref=${PULLA_REF:-${version:-main}}
    curl -fsSL --retry 2 --max-time 40 "https://raw.githubusercontent.com/$repo/$compose_ref/docker-compose.yml" -o "$stage"
  fi
  mv "$stage" "$dir/docker-compose.yml"
fi

cd "$dir"
use_cn=$(detect_cn)
if [ ! -f .env ]; then
  registry=${PULLA_IMAGE_REGISTRY:-}
  if [ -z "$registry" ]; then
    registry="ghcr.io/${repo%/*}"
    [ -n "$repo" ] || { echo "Set PULLA_REPOSITORY or PULLA_IMAGE_REGISTRY." >&2; exit 2; }
  fi
  if [ "$use_cn" = 1 ]; then
    registry=${cn_registry:?Set PULLA_CN_REGISTRY to the published ACR namespace}
    postgres_image=${POSTGRES_IMAGE:-$registry/postgres:16-alpine}
  else
    postgres_image=${POSTGRES_IMAGE:-postgres:16-alpine}
  fi
  mkdir -p data
  host_data_dir="$dir/data"
  if [ "$is_windows_sh" = 1 ]; then
    if command -v cygpath >/dev/null 2>&1; then
      host_data_dir=$(cygpath -m "$dir/data")
    fi
    uid=1000; gid=1000
  else
    uid=$(id -u); gid=$(id -g); [ "$uid" != 0 ] || uid=1000; [ "$gid" != 0 ] || gid=1000
  fi
  gen_secret() {
    if command -v openssl >/dev/null 2>&1; then
      openssl rand -hex 32
    elif command -v python3 >/dev/null 2>&1; then
      python3 -c "import secrets; print(secrets.token_hex(32))"
    else
      od -An -tx1 -N32 /dev/urandom | tr -d ' \n'
    fi
  }
  secret_key=$(gen_secret)
  database_password=$(gen_secret)
  env_tmp=$(mktemp .env.XXXXXX)
  cat > "$env_tmp" <<EOF
PULLA_RUNTIME=docker
PULLA_IMAGE_REGISTRY=$registry
PULLA_VERSION=$compose_version
PULLA_RUNNER_TAG=$runner_tag
POSTGRES_IMAGE=$postgres_image
PULLA_HOST_DATA_DIR='$host_data_dir'
PULLA_SECRET_KEY=$secret_key
POSTGRES_PASSWORD=$database_password
PULLA_RUNNER_UID=$uid
PULLA_RUNNER_GID=$gid
PULLA_PORT=$port
EOF
  mv "$env_tmp" .env
else
  # Existing Docker installation upgrade/migration: never silently switch v0.1.0 full-browser installs to :slim.
  if [ -z "$(get_env_var PULLA_RUNTIME)" ]; then
    set_env_var PULLA_RUNTIME docker
  fi
  existing_version=$(get_env_var PULLA_VERSION)
  existing_runner_tag=$(get_env_var PULLA_RUNNER_TAG)
  effective_version=${existing_version:-latest}
  if [ -n "$version" ]; then
    effective_version="$compose_version"
    set_env_var PULLA_VERSION "$effective_version"
  fi
  if [ "$with_browser" = 1 ]; then
    runner_tag=$(calc_runner_tag "$effective_version" 1)
    set_env_var PULLA_RUNNER_TAG "$runner_tag"
  elif [ "$explicit_slim" = 1 ]; then
    runner_tag=$(calc_runner_tag "$effective_version" 0)
    set_env_var PULLA_RUNNER_TAG "$runner_tag"
  elif [ -z "$existing_runner_tag" ]; then
    runner_tag=$(calc_runner_tag "$effective_version" 1)
    set_env_var PULLA_RUNNER_TAG "$runner_tag"
    echo "Preserved full runner image (PULLA_RUNNER_TAG=$runner_tag) for existing installation. Pass --slim to switch to the browser-free runner."
  elif [ -n "$version" ]; then
    case "$existing_runner_tag" in
      *slim) runner_tag=$(calc_runner_tag "$effective_version" 0) ;;
      *) runner_tag=$(calc_runner_tag "$effective_version" 1) ;;
    esac
    set_env_var PULLA_RUNNER_TAG "$runner_tag"
  else
    runner_tag="$existing_runner_tag"
  fi
fi

effective_mirror="$mirror"
if [ "$effective_mirror" = "auto" ] && [ "$use_cn" = 1 ]; then
  effective_mirror="cn"
fi
write_pulla_config "docker" "$dir" "$dir/data" "$effective_mirror"

# Best-effort: install lightweight 0-dependency pulla CLI when uv is present so `pulla status/logs/stop` works in Docker mode too.
export PATH="$HOME/.local/bin:$HOME/.cargo/bin:$PATH"
if ! command -v pulla >/dev/null 2>&1 && command -v uv >/dev/null 2>&1; then
  cli_spec=""
  if [ -n "$source_dir" ] && [ -f "$source_dir/pyproject.toml" ] && [ -f "$source_dir/src/pulla/cli.py" ]; then
    cli_spec="$source_dir"
  else
    cli_wheel=$(resolve_wheel_url "$use_cn" || true)
    if [ -n "$cli_wheel" ]; then
      cli_spec="pulla @ $cli_wheel"
    fi
  fi
  if [ -n "$cli_spec" ]; then
    if uv tool install --force "$cli_spec" >/dev/null 2>&1; then
      uv tool update-shell >/dev/null 2>&1 || true
    fi
  fi
fi

docker compose config -q
runner=$(docker compose config | awk '$1 == "PULLA_DOCKER_IMAGE:" {print $2; exit}')
docker pull "$runner"
docker compose pull
if [ "$no_start" = 0 ]; then
  docker compose up -d
  actual_port=$(docker compose port pulla 8780 | awk -F: '{print $NF}')
  attempt=0
  until curl -fsS --max-time 4 "http://127.0.0.1:$actual_port/readyz" >/dev/null 2>&1; do
    attempt=$((attempt+1))
    [ "$attempt" -lt 60 ] || { echo "Readiness timed out. Inspect docker compose logs pulla postgres in $dir" >&2; exit 1; }
    sleep 2
  done
  echo "Pulla is ready at http://localhost:$actual_port (mode=docker, runner=$runner_tag)"
fi
echo "Installation directory: $dir. Logs: docker compose logs -f (or pulla logs -f). Stop: docker compose stop. Upgrade: rerun install.sh --docker."
