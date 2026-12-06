#!/bin/sh
set -eu
cd "$(dirname "$0")/../.."
docker_cmd() {
  if [ -n "${PULLA_DOCKER_CONTEXT:-}" ]; then docker --context "$PULLA_DOCKER_CONTEXT" "$@"; else docker "$@"; fi
}
arch=$(docker_cmd version --format '{{.Server.Arch}}')
case "$arch" in arm64|aarch64) arch=arm64;; amd64|x86_64) arch=amd64;; *) exit 1;; esac
ctx=var/runner-build/release-context
scripts/prepare-runner-context.sh "$ctx" "$arch"
build() {
  docker_cmd build -t "$1" --build-arg "INSTALL_BROWSER=$2" \
    --build-arg "APT_MIRROR=${APT_MIRROR:-}" --build-arg "TARGETARCH=$arch" \
    --build-arg "PIP_INDEX_URL=${PIP_INDEX_URL:-https://pypi.org/simple}" \
    --build-arg "NPM_REGISTRY=${NPM_REGISTRY:-https://registry.npmjs.org}" "$ctx"
}
case "${INSTALL_BROWSER:-both}" in
  both) build "${PULLA_DOCKER_IMAGE:-pulla-runner:latest}" 1; build "${PULLA_SLIM_IMAGE:-pulla-runner:slim}" 0;;
  1) build "${PULLA_DOCKER_IMAGE:-pulla-runner:latest}" 1;;
  0) build "${PULLA_DOCKER_IMAGE:-pulla-runner:slim}" 0;;
  *) exit 2;;
esac
