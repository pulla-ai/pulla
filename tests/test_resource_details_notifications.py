"""Resource readers and inbox deletion preserve ownership and source records."""

from starlette.testclient import TestClient

from pulla.server.app import create_app
from pulla.templates.access import Access


def make_app(path):
    return create_app(path, access=Access(admins=frozenset({"admin", "second-admin"})), include_issue_triage=False, environ={})


def test_enterprise_files_can_be_read_without_installing_and_respect_version_visibility(tmp_path):
    app = make_app(tmp_path)
    skills = app.state.harness.skills
    skills.publish("admin", name="guide", body="# 第一版", files={"references/notes.md": b"version one"})
    skills.publish("admin", name="guide", body="# 第二版", files={"references/notes.md": b"version two", "references/file.png": b"\x89PNG\x00\xff"})
    member = TestClient(app, headers={"X-Pulla-Actor": "alice"})
    admin = TestClient(app, headers={"X-Pulla-Actor": "admin"})
    root = "/api/enterprise/skills/guide/files/"
    before = member.get("/api/skills").json()
    assert member.get(root + "references/notes.md").json()["content"] == "version two"
    assert member.get(root + "references/notes.md?version=1").json()["content"] == "version one"
    assert "第一版" in member.get(root + "SKILL.md?version=1").json()["content"]
    assert member.get(root + "references/file.png").json()["text"] is False
    assert member.get(root + "missing.md").status_code == 404
    assert member.get(root + "references/notes.md?version=999").status_code == 404
    assert member.get(root + "%2E%2E/private.md").status_code in {400, 404}
    assert member.get("/api/skills").json() == before
    skills.disable("admin", "guide")
    assert member.get(root + "references/notes.md?version=1").status_code == 404
    assert admin.get(root + "references/notes.md").json()["content"] == "version two"


def test_dismiss_notifications_is_persistent_actor_scoped_and_keeps_source(tmp_path):
    app = make_app(tmp_path)
    harness = app.state.harness
    store = harness.sessions.store
    session = store.create("alice", title="任务结果", workspace=str(tmp_path / "workspace"), source="job")
    store.record_turn("alice", session["id"], "finished-job")
    store.finish_turn("finished-job", "done", {"text": "原结果"})
    alice = TestClient(app, headers={"X-Pulla-Actor": "alice"})
    bob = TestClient(app, headers={"X-Pulla-Actor": "bob"})
    notice_id = "turn:finished-job"
    assert alice.get("/api/notifications").json()["unread"] == 1
    assert bob.post("/api/notifications/dismiss", json={"ids": [notice_id]}).status_code == 200
    assert alice.get("/api/notifications").json()["unread"] == 1
    assert alice.post("/api/notifications/dismiss", json={"ids": [notice_id]}).json() == {"items": [], "unread": 0}
    assert store.get("alice", session["id"])["title"] == "任务结果"
    assert store.get_turn("alice", session["id"], "finished-job")["status"] == "done"
    reopened = TestClient(make_app(tmp_path), headers={"X-Pulla-Actor": "alice"})
    assert reopened.get("/api/notifications").json() == {"items": [], "unread": 0}
    assert alice.post("/api/notifications/dismiss", json={"ids": [123]}).status_code == 400

    # An urgent notification is only an inbox shortcut: dismissing it must not resolve the request.
    harness.sessions._permission_meta["req-detail"] = {"request_id": "req-detail", "session_id": session["id"], "tool": "Bash"}
    alice.post("/api/notifications/dismiss", json={"ids": ["perm:req-detail"]})
    assert "req-detail" in harness.sessions._permission_meta
    assert alice.get("/api/notifications").json()["items"] == []

    # Both admins receive the same review; one admin's dismissal does not hide the other's.
    harness.skills.save_personal("alice", name="method", body="# 工作方法")
    submission = harness.skills.submit("alice", "method", note="供团队复用")
    review_id = f"skill_review:{submission['id']}"
    admin = TestClient(app, headers={"X-Pulla-Actor": "admin"})
    second = TestClient(app, headers={"X-Pulla-Actor": "second-admin"})
    admin.post("/api/notifications/dismiss", json={"ids": [review_id]})
    assert admin.get("/api/notifications").json()["items"] == []
    assert second.get("/api/notifications").json()["items"][0]["id"] == review_id
    assert harness.skills.review_queue("admin")[0]["status"] == "pending"
