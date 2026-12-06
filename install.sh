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
mirror=${MIRROR:-auto}
case "${1:-}" in --mirror) mirror=${2:?select cn or global};; "") :;; *) echo "usage: sh install.sh [--mirror cn|global]" >&2; exit 2;; esac
if ! command -v docker >/dev/null || ! docker compose version >/dev/null 2>&1 || ! docker info >/dev/null 2>&1; then
  case "$host_os" in
    Darwin) echo "Start Docker Desktop, OrbStack or Colima." ;;
    MINGW*|MSYS*|CYGWIN*) echo "Start Docker Desktop for Windows with the WSL2 backend enabled." ;;
    *) echo "Start Docker Engine and install the Docker Compose plugin." ;;
  esac
  echo "Check docker info and docker compose version, then run the installer again." >&2; exit 1
fi
dir=${PULLA_DIR:-./pulla}
mkdir -p "$dir"
dir=$(cd "$dir" && pwd -P)
source_dir=
case "$0" in install.sh|*/install.sh) source_dir=$(cd "$(dirname "$0")" && pwd -P);; esac
DEFAULT_REPO="pulla-ai/pulla"
DEFAULT_CN_REGISTRY="crpi-2lcw25yiy0oboodr.cn-hangzhou.personal.cr.aliyuncs.com/pulla-ai"
repo=${PULLA_REPOSITORY:-$DEFAULT_REPO}
cn_registry=${PULLA_CN_REGISTRY:-$DEFAULT_CN_REGISTRY}
version=${PULLA_VERSION:-latest}
if [ ! -s "$dir/docker-compose.yml" ] || [ -n "$repo" ] || { [ -n "$source_dir" ] && [ -f "$source_dir/docker-compose.yml" ]; }; then
  stage=$(mktemp "$dir/.compose.XXXXXX")
  trap 'rm -f "$stage"' EXIT
  if { [ -n "$source_dir" ] && [ -f "$source_dir/docker-compose.yml" ]; }; then
    cp "$source_dir/docker-compose.yml" "$stage"
  else
    : "${repo:?Set PULLA_REPOSITORY=owner/pulla for the release you are installing}"
    curl -fsSL --retry 2 --max-time 40 "https://raw.githubusercontent.com/$repo/${PULLA_REF:-main}/docker-compose.yml" -o "$stage"
  fi
  mv "$stage" "$dir/docker-compose.yml"
fi
cd "$dir"
if [ ! -f .env ]; then
  registry=${PULLA_IMAGE_REGISTRY:-}
  if [ -z "$registry" ]; then registry="ghcr.io/${repo%/*}"; [ -n "$repo" ] || { echo "Set PULLA_REPOSITORY or PULLA_IMAGE_REGISTRY." >&2; exit 2; }; fi
  use_cn=0
  if [ "$mirror" = cn ]; then
    use_cn=1
  elif [ "$mirror" = auto ] && [ -n "$cn_registry" ] && ! curl -sS --max-time 4 https://ghcr.io/v2/ -o /dev/null; then
    use_cn=1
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
PULLA_IMAGE_REGISTRY=$registry
PULLA_VERSION=$version
POSTGRES_IMAGE=$postgres_image
PULLA_HOST_DATA_DIR='$host_data_dir'
PULLA_SECRET_KEY=$secret_key
POSTGRES_PASSWORD=$database_password
PULLA_RUNNER_UID=$uid
PULLA_RUNNER_GID=$gid
PULLA_PORT=${PULLA_PORT:-8780}
EOF
  mv "$env_tmp" .env
fi
docker compose config -q
runner=$(docker compose config | awk '$1 == "PULLA_DOCKER_IMAGE:" {print $2; exit}')
docker pull "$runner"
docker compose pull
docker compose up -d
port=$(docker compose port pulla 8780 | awk -F: '{print $NF}')
attempt=0
until curl -fsS --max-time 4 "http://127.0.0.1:$port/readyz" >/dev/null 2>&1; do
  attempt=$((attempt+1))
  [ "$attempt" -lt 60 ] || { echo "Readiness timed out. Inspect docker compose logs pulla postgres in $dir" >&2; exit 1; }
  sleep 2
done
echo "Pulla is ready at http://localhost:$port"
echo "Installation directory: $dir. Logs: docker compose logs -f. Stop: docker compose stop. Upgrade: rerun this installer."
