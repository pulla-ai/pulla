"""Run the web service as the same non-root UID that owns sandbox files."""

import os
import sys
from pathlib import Path

if os.getuid() == 0:
    if not os.environ.get("DOCKER_HOST"):
        os.environ.pop("DOCKER_HOST", None)
    data = Path("/data/pulla")
    data.mkdir(parents=True, exist_ok=True)
    uid = int(os.environ.get("PULLA_RUNNER_UID") or 1000)
    gid = int(os.environ.get("PULLA_RUNNER_GID") or 1000)
    if uid <= 0 or gid <= 0:
        sys.exit("Configure a positive non-root runner UID and GID")
    if data.stat().st_uid != uid and (data.stat().st_uid == 0 or not any(data.iterdir())):
        try:
            os.chown(data, uid, gid)
        except OSError:
            pass  # Windows 9p/DrvFs and some network mounts ignore or forbid chown.
    socket = Path("/var/run/docker.sock")
    os.setgroups([socket.stat().st_gid] if socket.exists() else [])
    os.setgid(gid)
    os.setuid(uid)
    os.environ["HOME"] = str(data)
os.execvp("pulla-server", ["pulla-server", *sys.argv[1:]])
