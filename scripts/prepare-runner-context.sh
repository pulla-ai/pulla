#!/bin/sh
# Usage: scripts/prepare-runner-context.sh OUT [amd64 arm64 ...]
set -eu
cd "$(dirname "$0")/.."
out=${1:?output directory required}
shift
[ "$#" -gt 0 ] || set -- amd64 arm64
mkdir -p "$out/browser-worker"
cp docker/runner/Dockerfile docker/runner/python-seed.txt "$out/"
cp docker/runner/entrypoint.sh docker/runner/doctor.py docker/runner/netcheck.py docker/runner/openbox-rc.xml "$out/"
mkdir -p "$out/chrome-extensions"
cp -R docker/runner/chrome-extensions/. "$out/chrome-extensions/"
cp src/pulla/browser/worker/*.mjs src/pulla/browser/worker/package*.json "$out/browser-worker/"
py=${PYTHON:-python3}
if ! "$py" -c 'import tomllib' 2>/dev/null; then py=python3.11; fi
"$py" - "$out" "$@" <<'PY'
import hashlib, os, shutil, sys, tempfile, tomllib, urllib.request, zipfile
from pathlib import Path
out = Path(sys.argv[1])
package = next(p for p in tomllib.loads(Path("uv.lock").read_text())["package"] if p["name"] == "claude-agent-sdk")
cache = Path("var/runner-build")
cache.mkdir(parents=True, exist_ok=True)
for arch in sys.argv[2:]:
    suffix = {"amd64":"x86_64","arm64":"aarch64"}[arch]
    wheel = next(w for w in package["wheels"] if "manylinux" in w["url"] and w["url"].endswith(suffix + ".whl"))
    archive = Path(os.environ.get("PULLA_RUNNER_WHEEL") or (cache / wheel["url"].split("/")[-1]))
    if not archive.exists():
        with tempfile.NamedTemporaryFile(dir=cache) as tmp, urllib.request.urlopen(wheel["url"], timeout=90) as res:
            shutil.copyfileobj(res, tmp)
            tmp.flush()
            os.link(tmp.name, archive)
    with archive.open("rb") as src:
        if hashlib.file_digest(src, "sha256").hexdigest() != wheel["hash"].split(":")[1]:
            sys.exit("SDK wheel checksum mismatch for " + arch)
    dest = out / arch
    dest.mkdir(exist_ok=True)
    with zipfile.ZipFile(archive) as z:
        with z.open("claude_agent_sdk/_bundled/claude") as src, (dest/"claude").open("wb") as target:
            shutil.copyfileobj(src, target)
        (dest/"claude.version").write_bytes(z.read("claude_agent_sdk/_bundled/claude.version"))
PY
