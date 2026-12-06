#!/bin/sh
# Build the complete local product. Docker must already be running.
set -eu
cd "$(dirname "$0")/.."
command -v node >/dev/null
command -v npm >/dev/null
(cd web && npm ci && npm run build)
./docker/runner/build.sh
