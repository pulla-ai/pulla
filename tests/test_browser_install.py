"""Tests for self-contained local browser installer and portable runtime discovery."""

from __future__ import annotations

import hashlib
import io
import tarfile
import zipfile

import pytest

from pulla.browser import install as binst
from pulla.browser import local as blocal


def test_platform_target_and_node_archive_spec():
    for sys_name, mach, expected in [
        ("Darwin", "arm64", ("darwin", "arm64")),
        ("Darwin", "x86_64", ("darwin", "x64")),
        ("Linux", "x86_64", ("linux", "x64")),
        ("Linux", "aarch64", ("linux", "arm64")),
        ("Windows", "AMD64", ("windows", "x64")),
    ]:
        assert binst.platform_target(sys_name, mach) == expected
        spec = binst.node_archive_spec(sys_name, mach, mirror="global")
        assert spec is not None
        assert len(spec["sha256"]) == 64
        assert spec["url"].startswith("https://nodejs.org/dist/")
        cn_spec = binst.node_archive_spec(sys_name, mach, mirror="cn")
        assert cn_spec["url"].startswith("https://npmmirror.com/mirrors/node/")

    assert binst.platform_target("Windows", "ARM64") is None
    assert binst.platform_target("Linux", "armv7l") is None
    assert binst.node_archive_spec("Windows", "ARM64") is None
    # Linux uses .tar.gz (no lzma runtime requirement)
    assert binst.node_archive_spec("Linux", "x86_64")["filename"].endswith(".tar.gz")
    assert binst.node_archive_spec("Linux", "aarch64")["filename"].endswith(".tar.gz")


@pytest.mark.parametrize(
    "rel_path",
    [
        "chromium-1200/chrome-linux64/chrome",
        "chromium-1200/chrome-linux/chrome",
        "chromium-1200/chrome-mac-arm64/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing",
        "chromium-1200/chrome-win64/chrome.exe",
        "chromium_headless_shell-1200/chrome-headless-shell-linux64/chrome-headless-shell",
        "chromium_headless_shell-1200/chrome-headless-shell-mac-arm64/chrome-headless-shell",
        "chromium_headless_shell-1200/chrome-headless-shell-win64/chrome-headless-shell.exe",
    ],
)
def test_find_bundled_chromium_all_platforms(tmp_path, rel_path):
    browsers_dir = tmp_path / "browsers"
    exe = browsers_dir / rel_path
    exe.parent.mkdir(parents=True, exist_ok=True)
    exe.write_text("", encoding="utf-8")
    assert binst.find_bundled_chromium(browsers_dir) == str(exe)


def test_plan_install_force_repairs_bundled_chromium(tmp_path, monkeypatch):
    monkeypatch.setattr(blocal, "MAC_CHROME", ())
    monkeypatch.setattr(blocal, "LINUX_CHROME", ())
    monkeypatch.setattr(blocal, "_windows_chrome_candidates", lambda env: ())
    home = tmp_path / "pulla-home"
    root = home / "browser"
    chrome = root / "browsers" / "chromium-1200" / "chrome-linux64" / "chrome"
    chrome.parent.mkdir(parents=True, exist_ok=True)
    chrome.write_text("corrupt", encoding="utf-8")
    plan = binst.plan_install(home, environ={"PULLA_HOME": str(home), "PATH": ""}, force=True)
    assert plan["need_chromium"] is True


def test_install_chromium_passes_force_and_no_shell(tmp_path, monkeypatch):
    from types import SimpleNamespace

    pw_dir = tmp_path / "pw"
    pw_dir.mkdir()
    (pw_dir / "cli.js").write_text("", encoding="utf-8")
    root = tmp_path / "browser"
    exe = root / "browsers" / "chromium-1200" / "chrome-linux64" / "chrome"
    exe.parent.mkdir(parents=True, exist_ok=True)
    exe.write_text("", encoding="utf-8")

    seen = []
    monkeypatch.setattr(binst, "_host_reachable", lambda url, **kw: True)
    monkeypatch.setattr(
        binst.subprocess,
        "run",
        lambda cmd, **kw: (seen.append(cmd), SimpleNamespace(returncode=0, stdout="", stderr=""))[1],
    )
    out = binst._install_chromium(tmp_path / "node", pw_dir, root, mirror="global", force=True, log=lambda _: None)
    assert out == str(exe)
    assert "--no-shell" in seen[0] and "--force" in seen[0]


def test_offline_reachability_fails_fast(tmp_path, monkeypatch):
    monkeypatch.setattr(binst, "_host_reachable", lambda url, **kw: False)
    with pytest.raises(binst.BrowserInstallError, match="网络不可达"):
        binst._install_portable_node(tmp_path, mirror="global", log=lambda _: None)


def test_ensure_browser_env_catches_plan_errors(tmp_path, monkeypatch):
    monkeypatch.setattr(binst, "plan_install", lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("boom")))
    res = binst.ensure_browser_env(tmp_path, environ={"PULLA_HOME": str(tmp_path)}, log=lambda _: None)
    assert res["ok"] is False and "boom" in res["error"]


def test_plan_install_fast_path_and_self_heal(tmp_path, monkeypatch):
    monkeypatch.setattr(blocal, "MAC_CHROME", ())
    monkeypatch.setattr(blocal, "LINUX_CHROME", ())
    monkeypatch.setattr(blocal, "_windows_chrome_candidates", lambda env: ())
    home = tmp_path / "pulla-home"
    root = home / "browser"
    node = binst.portable_node_path(root)
    node.parent.mkdir(parents=True, exist_ok=True)
    node.write_text("#!/bin/sh\n", encoding="utf-8")

    pw = root / "node_modules" / "playwright-core"
    pw.mkdir(parents=True, exist_ok=True)
    (pw / "package.json").write_text('{"name":"playwright-core","version":"1.65.1"}', encoding="utf-8")

    chrome = root / "browsers" / "chromium-1200" / "chrome-linux" / "chrome"
    chrome.parent.mkdir(parents=True, exist_ok=True)
    chrome.write_text("", encoding="utf-8")

    binst.write_state(
        {
            "node_path": str(node),
            "node_version": binst.NODE_VERSION,
            "playwright_path": str(pw),
            "playwright_version": binst.PLAYWRIGHT_VERSION,
            "chrome_path": str(chrome),
            "chrome_source": "bundled",
            "browsers_dir": str(root / "browsers"),
        },
        home,
    )

    env = {"PULLA_HOME": str(home), "PATH": ""}
    plan = binst.plan_install(home, environ=env)
    assert plan["ready"] is True
    assert not plan["need_node"] and not plan["need_playwright"] and not plan["need_chromium"]
    assert blocal.find_node(env) == str(node)
    assert blocal.find_chrome(env) == str(chrome)
    assert blocal.find_playwright(env) == str(pw)

    # Deleting bundled Chromium triggers self-heal in plan_install
    chrome.unlink()
    plan2 = binst.plan_install(home, environ=env)
    assert plan2["ready"] is False
    assert plan2["need_chromium"] is True
    assert plan2["need_node"] is False and plan2["need_playwright"] is False


@pytest.mark.parametrize("worker_has_playwright", [False, True])
def test_plan_install_reuses_system_chrome(tmp_path, monkeypatch, worker_has_playwright):
    # The Edge integration job installs Playwright in the checkout before pytest.
    # Exercise both fresh and already provisioned worker trees on every runner.
    worker = tmp_path / "worker"
    monkeypatch.setattr(blocal, "WORKER_DIR", worker)
    playwright = worker / "node_modules" / "playwright-core"
    if worker_has_playwright:
        playwright.mkdir(parents=True)
        (playwright / "package.json").write_text('{"version":"1.65.1"}', encoding="utf-8")
    home = tmp_path / "pulla-home"
    fake_chrome = tmp_path / "Chrome"
    fake_chrome.write_text("", encoding="utf-8")
    env = {"PULLA_HOME": str(home), "PATH": "", "PULLA_CHROME": str(fake_chrome)}
    plan = binst.plan_install(home, environ=env)
    assert plan["need_chromium"] is False
    assert plan["chrome"] == str(fake_chrome)
    assert plan["chrome_source"] == "system"
    assert plan["need_node"] is True
    assert plan["need_playwright"] is (not worker_has_playwright)
    assert plan["playwright"] == (str(playwright) if worker_has_playwright else None)


def test_windows_install_upgrades_only_outdated_pipe_driver(tmp_path, monkeypatch):
    monkeypatch.setattr(binst.sys, "platform", "win32")
    monkeypatch.setattr(blocal, "WORKER_DIR", tmp_path / "empty")
    pw = tmp_path / "browser" / "node_modules" / "playwright-core"
    pw.mkdir(parents=True)
    package = pw / "package.json"
    package.write_text('{"version":"1.57.0"}')
    node, edge = tmp_path / "node.exe", tmp_path / "msedge.exe"
    node.touch()
    edge.touch()
    env = {"PULLA_NODE": str(node), "PULLA_CHROME": str(edge), "PULLA_PLAYWRIGHT_MODULE": str(pw)}
    binst.write_state({"node_path": str(node), "playwright_path": str(pw), "chrome_path": str(edge)}, tmp_path)
    plan = binst.plan_install(tmp_path, environ=env)
    assert not plan["ready"] and plan["need_playwright"]
    assert not plan["need_node"] and not plan["need_chromium"]
    package.write_text('{"version":"1.65.1"}')
    assert binst.plan_install(tmp_path, environ=env)["ready"]


def test_download_with_sha256_verifies_and_rejects_bad_hash(tmp_path):
    src = tmp_path / "payload.bin"
    data = b"pulla-node-test-archive"
    src.write_bytes(data)
    good_hash = hashlib.sha256(data).hexdigest()

    dest = tmp_path / "out.bin"
    binst._download_with_sha256(src.as_uri(), dest, good_hash)
    assert dest.read_bytes() == data

    dest2 = tmp_path / "bad.bin"
    with pytest.raises(binst.BrowserInstallError, match="SHA256"):
        binst._download_with_sha256(src.as_uri(), dest2, "0" * 64)
    assert not dest2.exists()


def test_extract_stripped_archive_tar_and_zip_and_traversal_guard(tmp_path):
    # .tar.gz extraction stripping top-level dir
    tgz = tmp_path / "node-test.tar.gz"
    with tarfile.open(tgz, "w:gz") as tf:
        raw = b"#!/bin/sh\necho ok\n"
        info = tarfile.TarInfo("node-v22.14.0-darwin-arm64/bin/node")
        info.size = len(raw)
        info.mode = 0o755
        tf.addfile(info, io.BytesIO(raw))
    out_tar = tmp_path / "extracted_tar"
    binst._extract_stripped_archive(tgz, out_tar)
    assert (out_tar / "bin" / "node").read_bytes() == raw

    # .zip extraction stripping top-level dir
    zpath = tmp_path / "node-test.zip"
    with zipfile.ZipFile(zpath, "w") as zf:
        zf.writestr("node-v22.14.0-win-x64/node.exe", b"MZ-fake")
    out_zip = tmp_path / "extracted_zip"
    binst._extract_stripped_archive(zpath, out_zip)
    assert (out_zip / "node.exe").read_bytes() == b"MZ-fake"

    # Path traversal is blocked
    evil_zip = tmp_path / "evil.zip"
    with zipfile.ZipFile(evil_zip, "w") as zf:
        zf.writestr("top/../../escape.txt", b"boom")
    with pytest.raises(binst.BrowserInstallError, match="非法路径"):
        binst._extract_stripped_archive(evil_zip, tmp_path / "evil_out")


def test_ensure_browser_env_disabled_and_non_fatal_failure(tmp_path, monkeypatch):
    home = tmp_path / "pulla-home"
    skipped = binst.ensure_browser_env(home, environ={"PULLA_HOME": str(home), "PULLA_BROWSER": "off"})
    assert skipped["skipped"] is True and skipped["reason"] == "disabled"

    monkeypatch.setattr(binst, "_install_portable_node", lambda *a, **kw: (_ for _ in ()).throw(binst.BrowserInstallError("offline")))
    logs = []
    res = binst.ensure_browser_env(home, environ={"PULLA_HOME": str(home), "PATH": ""}, log=logs.append)
    assert res["ok"] is False and "offline" in res["error"]
    assert any("继续启动" in line for line in logs)


def test_linux_headless_auto_default(tmp_path, monkeypatch):
    monkeypatch.setattr(blocal.sys, "platform", "linux")
    b1 = blocal.LocalBrowser(tmp_path, environ={"PATH": "", "PULLA_HOME": str(tmp_path)})
    assert b1.headless is True

    b2 = blocal.LocalBrowser(tmp_path, environ={"PATH": "", "PULLA_HOME": str(tmp_path), "DISPLAY": ":0"})
    assert b2.headless is False

    b3 = blocal.LocalBrowser(tmp_path, environ={"PATH": "", "PULLA_HOME": str(tmp_path), "PULLA_BROWSER_HEADLESS": "0"})
    assert b3.headless is False
