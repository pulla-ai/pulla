"""Skill enterprise and account pools. This is not the work-order flywheel."""

import pytest

pytest.importorskip("starlette")
pytest.importorskip("httpx")

from starlette.testclient import TestClient

from pulla.server.app import create_app
from pulla.skill import cannot_close_slot
from pulla.templates.access import Access


def _app(tmp_path):
    return create_app(tmp_path, access=Access(admins=frozenset({"admin"})), include_issue_triage=False, environ={})


def test_admin_publishes_and_account_follows_or_pins(tmp_path, backend):
    app = _app(tmp_path)
    admin = TestClient(app, headers={"X-Pulla-Actor": "admin"})
    alice = TestClient(app, headers={"X-Pulla-Actor": "alice"})
    assert alice.post("/api/enterprise/skills", json={"name": "brief", "body": "v1"}).status_code == 403
    v1 = admin.post("/api/enterprise/skills", json={"name": "brief", "title": "简报", "body": "第一版说明。"}).json()
    assert v1["version"] == 1
    alice.post("/api/skills/brief/install", json={"follow": True})
    v2 = admin.post("/api/enterprise/skills", json={"name": "brief", "title": "简报", "body": "第二版说明。"}).json()
    assert v2["version"] == 2
    followed = alice.get("/api/skills").json()["skills"][0]
    assert followed["version"] == 2
    assert "第二版" in followed["body"]
    alice.post("/api/skills/brief/install", json={"version": 1})
    pinned = alice.get("/api/skills").json()["skills"][0]
    assert pinned["version"] == 1
    assert pinned["follow_latest"] is False
    assert "第一版" in pinned["body"]


def test_personal_skill_and_fork_on_edit(tmp_path):
    app = _app(tmp_path)
    admin = TestClient(app, headers={"X-Pulla-Actor": "admin"})
    alice = TestClient(app, headers={"X-Pulla-Actor": "alice"})
    admin.post("/api/enterprise/skills", json={"name": "brief", "body": "企业正文"})
    alice.post("/api/skills/brief/install", json={"follow": True})
    saved = alice.put("/api/skills/brief", json={"body": "我改过的个人版。", "title": "我的简报"}).json()
    assert saved["source"] == "personal"
    assert saved["forked_from"].startswith("brief/")
    assert "我改过的个人版" in saved["body"]


def test_shebang_scripts_are_rejected_and_skills_cannot_close_slots(tmp_path):
    app = _app(tmp_path)
    admin = TestClient(app, headers={"X-Pulla-Actor": "admin"})
    refused = admin.post(
        "/api/enterprise/skills",
        json={"name": "hack", "body": "#!/usr/bin/env python3\nprint('no')\n"},
    )
    assert refused.status_code == 400
    with pytest.raises(PermissionError, match="不能关闭"):
        cannot_close_slot()


def test_disabled_enterprise_skill_is_not_in_the_public_catalog(tmp_path):
    app = _app(tmp_path)
    admin = TestClient(app, headers={"X-Pulla-Actor": "admin"})
    alice = TestClient(app, headers={"X-Pulla-Actor": "alice"})
    admin.post("/api/enterprise/skills", json={"name": "brief", "body": "说明"})
    admin.post("/api/enterprise/skills/brief/disable")
    catalog = alice.get("/api/catalog/skills").json()["skills"]
    assert catalog == []
    assert admin.get("/api/enterprise/skills").json()["skills"][0]["status"] == "disabled"
