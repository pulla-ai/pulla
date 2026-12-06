#!/usr/bin/env python3
"""Local, non-networked capability report for a Pulla cloud-computer container.

Never prints environment secrets, proxy URLs, or credentials.
"""

from __future__ import annotations

import importlib.util
import json
import os
import platform
import shutil
import subprocess
import sys
from pathlib import Path


def report() -> dict:
    modules = [
        "httpx",
        "requests",
        "curl_cffi",
        "bs4",
        "lxml",
        "pandas",
        "openpyxl",
        "pypdf",
        "docx",
        "PIL",
    ]
    commands = [
        "python3",
        "uv",
        "node",
        "npm",
        "curl",
        "wget",
        "git",
        "sqlite3",
        "jq",
        "rg",
        "file",
        "tree",
        "zip",
        "unzip",
        "pdftotext",
        "pdfinfo",
        "pdftoppm",
        "pulla-netcheck",
        "Xvfb",
        "openbox",
        "dbus-daemon",
        "xprop",
        "x11vnc",
    ]
    browser_binary = (
        shutil.which("chromium")
        or shutil.which("chromium-browser")
        or shutil.which("google-chrome-stable")
        or shutil.which("google-chrome")
    )
    browser_version = None
    if browser_binary:
        try:
            browser_version = subprocess.check_output(
                [browser_binary, "--version"],
                text=True,
                timeout=5,
                stderr=subprocess.STDOUT,
            ).strip()
        except (OSError, subprocess.SubprocessError):
            browser_version = None
    stealth_manifest = Path("/opt/pulla/chrome-extensions/stealth/manifest.json")
    worker_path = Path("/opt/pulla/browser/worker.mjs")
    return {
        "python": sys.executable,
        "architecture": platform.machine(),
        "workspace": str(Path.cwd()),
        "in_container": os.environ.get("PULLA_IN_CONTAINER") == "1",
        "display": os.environ.get("DISPLAY") or None,
        "commands": {cmd: shutil.which(cmd) for cmd in commands},
        "python_modules": {mod: importlib.util.find_spec(mod) is not None for mod in modules},
        "browser": {
            "entrypoint": "Browser / BrowserExecute",
            "worker": str(worker_path) if worker_path.is_file() else None,
            "chromium": browser_binary,
            "chromium_version": browser_version,
            "official_chrome": browser_binary,
            "official_chrome_version": browser_version,
            "window_manager": shutil.which("openbox"),
            "stealth_extension": str(stealth_manifest.parent) if stealth_manifest.is_file() else None,
            "live_check": "Use the built-in Browser / BrowserExecute tools; do not launch a second browser.",
        },
        "network": {
            "proxy_configured": any(
                os.environ.get(name)
                for name in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "ALL_PROXY")
            ),
            "live_check": "Run pulla-netcheck when downloads, pip/npm, or web access fail.",
        },
        "writable": {
            "cwd": os.access(str(Path.cwd()), os.W_OK),
            "home": os.access(os.environ.get("HOME", "/tmp"), os.W_OK),
            "tmp": os.access(os.environ.get("TMPDIR", "/tmp"), os.W_OK),
        },
    }


if __name__ == "__main__":
    print(json.dumps(report(), ensure_ascii=False, indent=2))
