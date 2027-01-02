"""Focused regressions for the 0.4.9 panorama FAIL cluster."""

from __future__ import annotations

import pytest

from pulla.accounts.directory import tags
from pulla.accounts.paths import account_session_dir, account_shared_dir, ensure_account
from pulla.container.files import _LocalFiles
from pulla.schedule.cron import parse_schedule
from pulla.sessions.workspace import Workspace
from pulla.templates.connectors import capability
from pulla.templates.schema import normalize_draft
from pulla.work.declaration import parse_declaration_text


def test_unknown_routes_only_use_spa_when_mounted(tmp_path):
    from starlette.testclient import TestClient
    from pulla.server.app import create_app

    frontend = tmp_path / "web"
    frontend.mkdir()
    (frontend / "index.html").write_text("app-shell", encoding="utf-8")
    for static_dir in ("", frontend):
        client = TestClient(create_app(tmp_path, static_dir=static_dir, environ={}))
        assert client.get("/missing").status_code == (200 if static_dir else 404)
        assert client.head("/missing").status_code == (200 if static_dir else 404)
        for url in ("/api/missing", "/mcp/missing", "/assets/missing.js"):
            assert client.get(url).status_code == 404


def test_session_shared_symlink_lists_account_library(tmp_path):
    ensure_account(tmp_path, "alice")
    shared = account_shared_dir(tmp_path, "alice", create=True)
    (shared / "note.md").write_text("hi", encoding="utf-8")
    sess = account_session_dir(tmp_path, "alice", "s1", create=True)
    Workspace(sess)
    fs = _LocalFiles(tmp_path, "alice")
    virtual, host = fs._resolve(f"/pulla/sessions/{sess.name}/shared")
    # Windows/cross-platform fix keeps the requested virtual path and allows the host
    # resolve to land in another account mount (the library). Virtual remap to /pulla/files
    # is not required for listing to succeed.
    assert virtual == f"/pulla/sessions/{sess.name}/shared"
    assert host.resolve() == shared.resolve()
    listed = fs._list({"path": f"/pulla/sessions/{sess.name}/shared"})
    assert [item["name"] for item in listed["files"]] == ["note.md"]


def test_damaged_json_declaration_is_value_error():
    with pytest.raises(ValueError, match="JSON"):
        parse_declaration_text("{broken", format="json")
    with pytest.raises(ValueError, match="YAML"):
        parse_declaration_text("{broken", format="yaml")


def test_cron_out_of_range_message():
    with pytest.raises(ValueError, match="超出范围"):
        parse_schedule("99 99 * * *")


def test_tags_reject_more_than_eight():
    with pytest.raises(ValueError, match="最多 8 个标签"):
        tags([f"T{i}" for i in range(1, 11)])
    with pytest.raises(ValueError, match="最多 8 个标签"):
        normalize_draft({"title": "x", "tags": [f"T{i}" for i in range(1, 11)]})


def test_capability_timeout_range():
    system = {
        "slug": "demo",
        "credential_fields": [],
        "personal_credential_fields": [],
        "allowed_hosts": ["example.com"],
        "allow_insecure_http": False,
        "skip_tls_verify": False,
        "credential_slot": "demo",
    }
    body = {
        "name": "ping",
        "title": "Ping",
        "kind": "capture",
        "driver": "http",
        "default_output_file": "out.json",
        "param_schema": [],
        "spec": {
            "method": "GET",
            "url": "https://example.com/ping",
            "timeout_seconds": 999,
        },
    }
    with pytest.raises(ValueError, match="5–120"):
        capability(system, body)


def test_home_directory_listing_is_account_scoped(tmp_path):
    from pulla.container import layout

    ensure_account(tmp_path, "alice")
    ensure_account(tmp_path, "bob")
    home = layout.mounts(tmp_path, "alice")[layout.HOME]
    home.mkdir(parents=True, exist_ok=True)
    (home / "qa_b4.txt").write_text("home", encoding="utf-8")
    shared = account_shared_dir(tmp_path, "alice", create=True)
    (shared / "personal.txt").write_text("personal", encoding="utf-8")

    alice = _LocalFiles(tmp_path, "alice")
    listed = alice._list({"path": "/pulla/home"})
    assert listed["path"] == "/pulla/home"
    assert [item["name"] for item in listed["files"]] == ["qa_b4.txt"]
    assert listed["files"][0]["path"] == "/pulla/home/qa_b4.txt"

    personal = alice._list({"path": "/pulla/files"})
    assert [item["name"] for item in personal["files"]] == ["personal.txt"]

    bob = _LocalFiles(tmp_path, "bob")
    assert bob._list({"path": "/pulla/home"})["files"] == []
