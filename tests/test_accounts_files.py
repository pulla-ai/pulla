"""Account-level file space: layout, read-only shared mount, migration, 「我的文件」 API."""

import os
import sqlite3
from pathlib import Path

import pytest

pytest.importorskip("starlette")
pytest.importorskip("httpx")

from starlette.testclient import TestClient

from pulla.accounts.migrate import manifest, migrate
from pulla.accounts.paths import (
    account_browser_dir,
    account_env_path,
    account_root,
    account_session_dir,
    account_shared_dir,
    actor_dirname,
    removable_session_dir,
)
from pulla.sdkhost.sandbox import SandboxRoots, decide_tool
from pulla.server.app import create_app
from pulla.sessions.workspace import Workspace, WorkspaceError
from pulla.templates.access import Access


def _app(tmp_path, environ=None):
    return create_app(
        tmp_path,
        access=Access(admins=frozenset({"admin"})),
        include_issue_triage=False,
        environ={} if environ is None else environ,
    )


def test_actor_dirname_is_safe_and_stable():
    assert actor_dirname("admin") == "admin"
    zh = actor_dirname("孟敏健")
    assert zh.startswith("_") and "/" not in zh and zh == actor_dirname(" 孟敏健 ")
    assert actor_dirname("Admin") != "admin"  # case-insensitive file systems stay apart
    assert actor_dirname("../x").startswith("_")
    for bad in ("", "   "):
        with pytest.raises(ValueError):
            actor_dirname(bad)


def test_layout_helpers(tmp_path):
    root = account_root(tmp_path, "孟敏健", create=True)
    assert (root / ".actor").read_text(encoding="utf-8") == "孟敏健"
    assert account_shared_dir(tmp_path, "孟敏健") == root / "shared"
    assert account_browser_dir(tmp_path, "孟敏健") == root / "browser"
    assert account_env_path(tmp_path, "孟敏健") == root / "config" / "env.json"
    assert account_session_dir(tmp_path, "孟敏健", "abc-1") == root / "sessions" / "abc-1"
    with pytest.raises(ValueError):
        account_session_dir(tmp_path, "admin", "../../etc")


def test_session_sees_shared_read_only(tmp_path):
    shared = account_shared_dir(tmp_path, "admin", create=True)
    (shared / "手册.md").write_text("共享", encoding="utf-8")
    ws = Workspace(account_session_dir(tmp_path, "admin", "s1"))
    assert (ws.root / "shared").is_symlink()
    names = {item["path"]: item for item in ws.list()}
    assert names["shared"]["readonly"] is True
    assert [i["path"] for i in ws.list("shared")] == ["shared/手册.md"]
    assert ws.read("shared/手册.md")["text"] == "共享"
    with pytest.raises(WorkspaceError):
        ws.write("shared/new.txt", "x")
    with pytest.raises(WorkspaceError):
        ws.delete("shared/手册.md")
    with pytest.raises(WorkspaceError):
        ws.delete("shared")
    with pytest.raises(WorkspaceError):
        ws.read("shared/../../sessions/s1/x")
    ws.write("own.txt", "mine")
    assert (ws.root / "own.txt").exists()


def test_sandbox_allows_reading_shared_but_not_writing(tmp_path):
    shared = account_shared_dir(tmp_path, "admin", create=True)
    (shared / "a.txt").write_text("a")
    ws = Workspace(account_session_dir(tmp_path, "admin", "s1"))
    roots = SandboxRoots(workspace=ws.root, data_root=tmp_path, readonly=(shared,))
    read = decide_tool("Read", {"file_path": "shared/a.txt"}, roots, allow_bash=False, allow_fs=True)
    assert read.action == "confirm" and read.explicit_confirm
    write = decide_tool("Write", {"file_path": "shared/b.txt"}, roots, allow_bash=False, allow_fs=True)
    assert write.action == "deny"
    other = decide_tool("Read", {"file_path": str(tmp_path / "accounts" / "admin" / "browser" / "x")}, roots, allow_bash=False, allow_fs=True)
    assert other.action == "deny"


def test_delete_session_keeps_shared(tmp_path):
    client = TestClient(_app(tmp_path), headers={"X-Pulla-Actor": "admin"})
    created = client.post("/api/sessions", json={}).json()
    root = Path(created["workspace"])
    assert root == account_session_dir(tmp_path, "admin", created["id"])
    up = client.post("/api/files/shared", files={"file": ("lib.txt", b"keep me")})
    assert up.status_code == 201, up.text
    client.post(f"/api/sessions/{created['id']}/files", files={"file": ("tmp.txt", b"x")})
    assert client.delete(f"/api/sessions/{created['id']}").status_code == 200
    assert not root.exists()
    assert (account_shared_dir(tmp_path, "admin") / "lib.txt").read_bytes() == b"keep me"
    assert not removable_session_dir(account_shared_dir(tmp_path, "admin"), tmp_path)


def test_my_files_api(tmp_path):
    app = _app(tmp_path)
    admin = TestClient(app, headers={"X-Pulla-Actor": "admin"})
    bob = TestClient(app, headers={"X-Pulla-Actor": "bob"})
    sid = admin.post("/api/sessions", json={}).json()["id"]
    admin.post(f"/api/sessions/{sid}/files", files={"file": ("报告.md", "# 报告".encode())})
    imported = admin.post("/api/files/shared-import", json={"session_id": sid, "path": "报告.md"})
    assert imported.status_code == 201, imported.text
    assert admin.post("/api/files/shared-mkdir", json={"path": "模板"}).status_code == 201
    listing = admin.get("/api/files/shared").json()["files"]
    assert {i["path"] for i in listing} == {"报告.md", "模板"}
    assert admin.get("/api/files/shared/报告.md").json()["text"] == "# 报告"
    assert admin.get("/api/files/shared/报告.md?download=1").content == "# 报告".encode()
    over = admin.get("/api/files").json()
    assert over["shared"]["files"] == 1
    assert any(row["id"] == sid and row["files"] == 1 for row in over["sessions"])
    # the session sees the library under shared/
    seen = admin.get(f"/api/sessions/{sid}/files", params={"subdir": "shared"}).json()["files"]
    assert {i["path"] for i in seen} == {"shared/报告.md", "shared/模板"}
    # other accounts see neither
    assert bob.get("/api/files/shared").json()["files"] == []
    assert bob.post("/api/files/shared-import", json={"session_id": sid, "path": "报告.md"}).status_code in {403, 404}
    assert admin.get("/api/files/shared/../secrets/x").status_code in {400, 404}
    assert admin.delete("/api/files/shared/报告.md").status_code == 200
    assert [i["path"] for i in admin.get("/api/files/shared").json()["files"]] == ["模板"]


def _legacy_fixture(tmp_path, rel_paths=False):
    db = tmp_path / "harness.sqlite"
    con = sqlite3.connect(db)
    con.execute(
        "CREATE TABLE chat_session (id TEXT PRIMARY KEY, actor TEXT NOT NULL, kind TEXT NOT NULL, title TEXT NOT NULL DEFAULT '',"
        " created_at TEXT NOT NULL, updated_at TEXT NOT NULL, workspace TEXT NOT NULL, last_freeze TEXT)"
    )
    rows = []
    for sid, actor in (("s-keep", "admin"), ("s-zh", "孟敏健"), ("s-empty", "admin")):
        old = tmp_path / "sessions" / sid
        (old / ".pulla" / "skills").mkdir(parents=True)
        if sid != "s-empty":
            (old / "docs").mkdir()
            (old / "docs" / "a.bin").write_bytes(os.urandom(4096))
            (old / "笔记.md").write_text("内容", encoding="utf-8")
        ws = f"sessions/{sid}" if rel_paths else str(old)
        rows.append((sid, actor, "chat", "t", "2026", "2026", ws))
    custom = tmp_path / "elsewhere"
    custom.mkdir()
    rows.append(("s-custom", "admin", "chat", "t", "2026", "2026", str(custom)))
    con.executemany("INSERT INTO chat_session VALUES (?,?,?,?,?,?,?,NULL)", rows)
    con.commit()
    con.close()
    (tmp_path / "sessions" / "orphan").mkdir()
    return db


@pytest.mark.parametrize("rel_paths", [False, True])
def test_migration_moves_and_verifies_and_is_idempotent(tmp_path, rel_paths):
    db = _legacy_fixture(tmp_path, rel_paths)
    before = {sid: manifest(tmp_path / "sessions" / sid) for sid in ("s-keep", "s-zh", "s-empty")}
    report = migrate(tmp_path, db_path=db, cwd=tmp_path)
    assert not report["failed"]
    assert {m["id"] for m in report["moved"]} == {"s-keep", "s-zh", "s-empty"}
    assert report["orphans"] == [str(tmp_path / "sessions" / "orphan")]
    con = sqlite3.connect(db)
    paths = dict(con.execute("SELECT id, workspace FROM chat_session").fetchall())
    con.close()
    for sid, actor in (("s-keep", "admin"), ("s-zh", "孟敏健"), ("s-empty", "admin")):
        new = account_session_dir(tmp_path, actor, sid)
        assert paths[sid] == str(new)
        assert manifest(new) == before[sid]
        assert not (tmp_path / "sessions" / sid).exists()
    assert paths["s-custom"] == str(tmp_path / "elsewhere")
    again = migrate(tmp_path, db_path=db, cwd=tmp_path)
    assert again["moved"] == [] and not again["failed"]


def test_legacy_path_falls_back_to_migrated_copy(tmp_path):
    new = account_session_dir(tmp_path, "admin", "s1", create=True)
    (new / "x.txt").write_text("x")
    ws = Workspace(tmp_path / "sessions" / "s1")
    assert ws.root == new.resolve()
    assert not (tmp_path / "sessions" / "s1").exists()


def test_delete_cannot_escape_or_reach_library_through_shared_mount(tmp_path):
    from urllib.parse import quote

    client = TestClient(_app(tmp_path), headers={"X-Pulla-Actor": "admin"})
    sid = client.post("/api/sessions", json={}).json()["id"]
    root = account_session_dir(tmp_path, "admin", sid)
    library = account_shared_dir(tmp_path, "admin")
    (library / "keep.md").write_text("库", encoding="utf-8")
    outside = tmp_path / "secret.txt"
    outside.write_text("keep me", encoding="utf-8")
    ws = Workspace(root)
    for rel in ("shared", "shared/keep.md", "shared/../../shared/keep.md", "../secret.txt", "shared/../../../../secret.txt"):
        with pytest.raises(WorkspaceError):
            ws.delete(rel)
        resp = client.delete(f"/api/sessions/{sid}/files/{quote(rel, safe='')}")
        assert resp.status_code == 400, (rel, resp.text)
    assert (root / "shared").is_symlink()
    assert (library / "keep.md").read_text(encoding="utf-8") == "库"
    assert outside.read_text(encoding="utf-8") == "keep me"
    # with a non-empty library the only thing left in the session is the read-only mount
    listed = client.get(f"/api/sessions/{sid}/files").json()["files"]
    assert [(i["path"], i.get("readonly")) for i in listed] == [("shared", True)]


def test_browser_usage_splits_login_state_from_cache(tmp_path):
    from pulla.accounts.usage import browser_usage, disk_breakdown

    browser = tmp_path / "accounts" / "admin" / "browser"
    profile = browser / "profile"
    default = profile / "Default"
    (default / "Cookies").parent.mkdir(parents=True)
    (default / "Cookies").write_bytes(b"c" * 100)
    (default / "Cookies-journal").write_bytes(b"j" * 20)
    (default / "Login Data").write_bytes(b"l" * 40)
    (default / "Local Storage" / "leveldb").mkdir(parents=True)
    (default / "Local Storage" / "leveldb" / "x").write_bytes(b"s" * 50)
    (default / "Service Worker" / "Database").mkdir(parents=True)
    (default / "Service Worker" / "Database" / "reg").write_bytes(b"r" * 8)
    (default / "Service Worker" / "CacheStorage").mkdir(parents=True)
    (default / "Service Worker" / "CacheStorage" / "blob").write_bytes(b"k" * 400)
    (default / "Cache" / "f").parent.mkdir(parents=True)
    (default / "Cache" / "f").write_bytes(b"x" * 2000)
    (default / "History").write_bytes(b"h" * 80)
    (profile / "Local State").write_text("{}", encoding="utf-8")
    (profile / "component_crx_cache" / "a").parent.mkdir(parents=True)
    (profile / "component_crx_cache" / "a").write_bytes(b"m" * 5000)
    (profile / "GraphiteDawnCache" / "b").parent.mkdir(parents=True)
    (profile / "GraphiteDawnCache" / "b").write_bytes(b"g" * 3000)
    (browser / "storage.json").write_bytes(b"z" * 30)
    (browser / "tabs.json").write_bytes(b"t" * 10)
    (browser / "scratch").mkdir()

    state, cache = browser_usage(browser)
    assert state["bytes"] == 100 + 20 + 40 + 50 + 8 + 2 + 30 + 10  # Local State is "{}" = 2 bytes
    assert cache["bytes"] == 400 + 2000 + 80 + 5000 + 3000
    assert state["bytes"] < cache["bytes"]
    # cookies/storage counted as login state, not cache
    assert state["bytes"] >= 100 + 40 + 50 + 30


def test_overview_and_container_status_share_disk_categories(tmp_path):
    admin = TestClient(_app(tmp_path, environ={"PULLA_RUNTIME": "docker"}), headers={"X-Pulla-Actor": "admin"})
    admin.post("/api/files/shared", files={"file": ("note.txt", b"hello")})
    sid = admin.post("/api/sessions", json={}).json()["id"]
    admin.post(f"/api/sessions/{sid}/files", files={"file": ("a.txt", b"session-data")})
    browser = account_browser_dir(tmp_path, "admin")
    (browser / "storage.json").write_bytes(b"s" * 25)
    (browser / "profile" / "Default").mkdir(parents=True)
    (browser / "profile" / "Default" / "Cookies").write_bytes(b"c" * 40)
    (browser / "profile" / "Default" / "Cache").mkdir()
    (browser / "profile" / "Default" / "Cache" / "x").write_bytes(b"k" * 800)
    (tmp_path / "sdk-state" / "docker" / "admin" / "home" / "pip").mkdir(parents=True)
    (tmp_path / "sdk-state" / "docker" / "admin" / "home" / "pip" / "c.whl").write_bytes(b"e" * 120)

    over = admin.get("/api/files").json()
    status = admin.get("/api/runtime/container").json()
    assert "PULLA_RUNTIME" not in (status.get("enable_hint") or "")
    disk = status["container"]["disk"]
    for key in ("shared", "sessions_total", "browser_state", "browser_cache", "env_cache", "total"):
        assert over[key]["bytes"] == disk[key]["bytes"], (key, over[key], disk[key])
        if key != "total":
            assert over[key]["files"] == disk[key]["files"], (key, over[key], disk[key])
    assert over["browser_state"]["bytes"] == 25 + 40
    assert over["browser"]["bytes"] == over["browser_state"]["bytes"]
    assert over["browser_cache"]["bytes"] == 800
    assert over["shared"]["bytes"] == len(b"hello")
    assert over["sessions_total"]["bytes"] == len(b"session-data")
    assert over["env_cache"]["bytes"] >= 120
    assert over["total"]["bytes"] == (
        over["shared"]["bytes"]
        + over["sessions_total"]["bytes"]
        + over["browser_state"]["bytes"]
        + over["browser_cache"]["bytes"]
        + over["env_cache"]["bytes"]
        + over["container"]["bytes"]
    )
    assert disk["container_bytes"] == over["container"]["bytes"]
    # do not lump the whole account into one "账号文件" bucket
    assert "account_bytes" not in disk


def test_shared_mkdir_creates_folder_at_library_root(tmp_path):
    admin = TestClient(_app(tmp_path), headers={"X-Pulla-Actor": "admin"})
    created = admin.post("/api/files/shared-mkdir", json={"path": "临时目录"})
    assert created.status_code == 201, created.text
    assert created.json()["path"] == "临时目录"
    names = [i["path"] for i in admin.get("/api/files/shared").json()["files"]]
    assert "临时目录" in names
    assert admin.delete("/api/files/shared/临时目录").status_code == 200
    assert [i["path"] for i in admin.get("/api/files/shared").json()["files"]] == []
