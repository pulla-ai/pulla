#!/usr/bin/env python3
"""Network reachability report for a Pulla cloud-computer container.

Prints ok/fail + latency per target, proxy usage summary, and active package
mirrors. Never prints credentials, proxy URLs, or model gateway URLs.
"""

from __future__ import annotations

import json
import os
import subprocess
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor

TIMEOUT_S = float(os.environ.get("PULLA_NETCHECK_TIMEOUT_S", "6"))

PUBLIC_TARGETS = [
    ("pypi_official", "https://pypi.org/simple/pip/"),
    ("pypi_tuna", "https://pypi.tuna.tsinghua.edu.cn/simple/pip/"),
    ("pypi_aliyun", "https://mirrors.aliyun.com/pypi/simple/pip/"),
    ("npm_official", "https://registry.npmjs.org/-/ping"),
    ("npm_npmmirror", "https://registry.npmmirror.com/-/ping"),
    ("github", "https://github.com/"),
    ("web_baidu", "https://www.baidu.com/"),
    ("web_example", "https://example.com/"),
    ("web_google", "https://www.google.com/generate_204"),
]


def _host(url: str) -> str:
    try:
        return urllib.parse.urlsplit(url).hostname or ""
    except ValueError:
        return ""


def _probe(name: str, url: str) -> dict:
    started = time.monotonic()
    # urllib's socket timeout is per address/read, so a 6s probe used to take
    # over a minute with multiple unreachable addresses. curl enforces a whole
    # request deadline; the process deadline also covers resolver stalls.
    try:
        result = subprocess.run([
            "curl", "--silent", "--location", "--max-time", str(TIMEOUT_S),
            "--connect-timeout", str(TIMEOUT_S), "--output", "/dev/null",
            "--write-out", "%{http_code}", "--user-agent", "pulla-netcheck", url,
        ], capture_output=True, text=True, timeout=TIMEOUT_S + 1)
        if result.returncode:
            return {"target": name, "ok": False,
                    "latency_ms": round((time.monotonic() - started) * 1000),
                    "error": "request_timeout" if result.returncode == 28 else f"curl_exit_{result.returncode}"}
        status = int(result.stdout.strip())
    except (subprocess.TimeoutExpired, OSError, ValueError) as exc:
        return {"target": name, "ok": False,
                "latency_ms": round((time.monotonic() - started) * 1000),
                "error": "request_timeout" if isinstance(exc, subprocess.TimeoutExpired) else type(exc).__name__}
    return {
        "target": name,
        "ok": status < 500,
        "status": status,
        "latency_ms": round((time.monotonic() - started) * 1000),
    }


def _proxy_summary() -> dict:
    names = ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy")
    configured = {name: bool(os.environ.get(name)) for name in names}
    value = next((os.environ[name] for name in names if os.environ.get(name)), "")
    return {
        "in_use": bool(value),
        "scheme": urllib.parse.urlsplit(value).scheme if value else None,
        "via_host_gateway": "host.docker.internal" in value if value else False,
        "variables_set": sorted(name for name, ok in configured.items() if ok),
        "no_proxy_set": bool(os.environ.get("NO_PROXY") or os.environ.get("no_proxy")),
    }


def report() -> dict:
    targets = list(PUBLIC_TARGETS)
    gateway = (os.environ.get("ANTHROPIC_BASE_URL") or "").strip()
    if gateway:
        targets.insert(0, ("model_gateway", gateway))
    with ThreadPoolExecutor(max_workers=len(targets)) as pool:
        results = list(pool.map(lambda item: _probe(*item), targets))
    by_name = {item["target"]: item for item in results}

    def ok(name: str) -> bool:
        return bool(by_name.get(name, {}).get("ok"))

    detected = "global" if ok("web_google") and ok("pypi_official") else "cn"
    hints = []
    if gateway and not ok("model_gateway"):
        hints.append("model gateway unreachable: check host proxy/VPN or NO_PROXY")
    if not ok("pypi_official") and not ok("pypi_tuna") and not ok("pypi_aliyun"):
        hints.append("no Python index reachable: pip/uv installs will fail")
    if not ok("github") and detected == "cn":
        hints.append("github unreachable: prefer mirrors (pypi/npm mirrors)")
    return {
        "region_detected": detected,
        "proxy": _proxy_summary(),
        "mirrors": {
            "pip_index": _host(os.environ.get("PIP_INDEX_URL", "")) or "default",
            "uv_default_index": _host(os.environ.get("UV_DEFAULT_INDEX", "")) or "default",
            "npm_registry": _host(os.environ.get("npm_config_registry", "")) or "default",
        },
        "targets": results,
        "hints": hints,
    }


if __name__ == "__main__":
    print(json.dumps(report(), ensure_ascii=False, indent=2))
