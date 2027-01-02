"""Folder skills, fork, ZIP/Git import, make-skill drafts and review back to the enterprise pool."""

import io
import os
import stat
import zipfile

import pytest

pytest.importorskip("starlette")
pytest.importorskip("httpx")

from starlette.testclient import TestClient

from pulla.harness.session import ModelTurn
from pulla.server.app import create_app
from pulla.skills import bundle
from pulla.skills.distill import mask_secrets
from pulla.templates.access import Access


class FakeModel:
    model = "fake"
    base_url = "http://fake"

    def __init__(self, text):
        self.text = text
        self.prompts = []

    def complete(self, messages, *, system, tools):
        self.prompts.append(messages[0]["content"])
        return ModelTurn(text=self.text)


def _app(tmp_path, model=None):
    return create_app(tmp_path, access=Access(admins=frozenset({"admin"})), include_issue_triage=False, environ={}, model=model)


def _zip(entries: dict) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, data in entries.items():
            z.writestr(name, data)
    return buf.getvalue()


def test_fork_enterprise_folder_skill_and_edit_files(tmp_path, backend):
    app = _app(tmp_path)
    admin = TestClient(app, headers={"X-Pulla-Actor": "admin"})
    alice = TestClient(app, headers={"X-Pulla-Actor": "alice"})
    data = _zip({"brief/SKILL.md": "---\nname: brief\ntitle: 简报\n---\n# 简报\n先读 references/guide.md", "brief/references/guide.md": "指南"})
    imported = admin.post("/api/skills/import", files={"file": ("brief.zip", data, "application/zip")})
    assert imported.status_code == 201, imported.text
    assert [f["path"] for f in imported.json()["files"]] == ["references/guide.md"]
    # admin submits own revision -> approve -> enterprise v1 with files
    sub = admin.post("/api/skills/brief/submit", json={"note": "首发"}).json()
    assert sub["status"] == "pending"
    approved = admin.post(f"/api/enterprise/skill-submissions/{sub['id']}/approve", json={}).json()
    assert approved["status"] == "approved" and approved["published_version"] == 1
    ent = admin.get("/api/enterprise/skills/brief").json()
    assert ent["files"][0]["path"] == "references/guide.md"

    forked = alice.post("/api/skills/brief/fork", json={"new_name": "my-brief"})
    assert forked.status_code == 201, forked.text
    item = forked.json()
    assert item["source"] == "personal" and item["forked_from"] == "brief/1" and item["editable"]
    assert "name: my-brief" in item["body"]
    assert alice.post("/api/skills/brief/fork", json={"new_name": "my-brief"}).status_code == 409

    put = alice.put("/api/skills/my-brief/files/references/extra.md", json={"content": "补充"})
    assert put.status_code == 200
    assert {f["path"] for f in put.json()["files"]} == {"references/guide.md", "references/extra.md"}
    assert alice.get("/api/skills/my-brief/files/references/extra.md").json()["content"] == "补充"
    assert alice.put("/api/skills/my-brief/files/run.sh", json={"content": "echo"}).status_code == 400
    assert alice.put("/api/skills/my-brief/files/../evil.md", json={"content": "x"}).status_code in {400, 404}
    assert alice.delete("/api/skills/my-brief/files/references/extra.md").status_code == 200
    # editing keeps fork lineage
    saved = alice.put("/api/skills/my-brief", json={"body": "---\nname: my-brief\n---\n改过"}).json()
    assert saved["forked_from"] == "brief/1"

    exported = alice.get("/api/skills/my-brief/export")
    assert exported.status_code == 200
    names = zipfile.ZipFile(io.BytesIO(exported.content)).namelist()
    assert "my-brief/SKILL.md" in names and "my-brief/references/guide.md" in names

    # submit alice's revision back, admin sees it targeting brief
    sub = alice.post("/api/skills/my-brief/submit", json={"note": "补了一步"}).json()
    assert sub["target_name"] == "brief" and sub["base_version"] == 1
    assert alice.post("/api/skills/my-brief/submit", json={}).status_code == 409
    assert alice.get("/api/enterprise/skill-submissions").status_code == 403
    queue = admin.get("/api/enterprise/skill-submissions?status=pending").json()["submissions"]
    assert [q["id"] for q in queue] == [sub["id"]]
    rejected = admin.post(f"/api/enterprise/skill-submissions/{sub['id']}/reject", json={"note": "再补充例子"}).json()
    assert rejected["status"] == "rejected"
    assert alice.get("/api/skill-submissions").json()["submissions"][0]["review_note"] == "再补充例子"


def test_installed_enterprise_skill_materializes_helper_files(tmp_path):
    app = _app(tmp_path)
    harness = app.state.harness
    harness.skills.publish("admin", name="guide", body="# 指南\n看 references/a.md", files={"references/a.md": b"A"})
    harness.skills.install("alice", "guide")
    from pulla.sessions.workspace import Workspace

    ws = Workspace(tmp_path / "ws")
    snap = harness.skills.materialize("alice", ws)
    assert (tmp_path / "ws" / ".pulla" / "skills" / "guide" / "references" / "a.md").read_text() == "A"
    assert snap[0]["files"] == ["references/a.md"]
    harness.skills.materialize("alice", ws)  # read-only copies are replaced cleanly


def test_followup_turn_refreshes_readonly_skills(tmp_path, monkeypatch):
    model = FakeModel("收到")
    h = _app(tmp_path, model).state.harness
    h.skills.publish("admin", name="guide", body="# 指南", files={"references/a.md": b"A"}, mandatory=True)
    sid = h.sessions.create("alice")["id"]
    root = h.sessions.workspace("alice", sid).root / ".pulla" / "skills" / "guide"
    if os.name != "nt":
        # Windows exercises the actual filesystem. POSIX otherwise permits unlinking a read-only file.
        unlink = os.unlink

        def windows_unlink(path, **kwargs):
            if str(path).endswith(("SKILL.md", "a.md")) and not os.lstat(path, **kwargs).st_mode & stat.S_IWRITE:
                denied = PermissionError("read-only copy")
                denied.winerror = 5
                raise denied
            unlink(path, **kwargs)

        monkeypatch.setattr(os, "unlink", windows_unlink)
    for question in ("你好", "你能做什么", "你好"):
        reply = h.sessions.turn("alice", sid, question)
        assert reply["status"] == "done" and reply["text"] == "收到"
        for rel in ("SKILL.md", "references/a.md"):
            assert not (root / rel).stat().st_mode & stat.S_IWRITE
    assert len(model.prompts) == 3


def test_readonly_skill_cleanup_leaves_hardlinked_original_untouched(tmp_path):
    from pulla.skills.service import _remove_readonly_copy

    original, copy = tmp_path / "original", tmp_path / "SKILL.md"
    original.write_text("shared")
    os.link(original, copy)
    original.chmod(0o444)
    error = PermissionError("access denied")
    error.winerror = 5
    try:
        with pytest.raises(PermissionError):
            _remove_readonly_copy(os.unlink, copy, (PermissionError, error, None))
        assert copy.exists() and not original.stat().st_mode & stat.S_IWRITE
    finally:
        original.chmod(0o644)


def test_zip_import_guards(tmp_path):
    app = _app(tmp_path)
    alice = TestClient(app, headers={"X-Pulla-Actor": "alice"})

    def up(entries, **form):
        return alice.post("/api/skills/import", files={"file": ("x.zip", _zip(entries), "application/zip")}, data=form)

    assert up({"../SKILL.md": "x"}).status_code == 400
    assert up({"/abs/SKILL.md": "x"}).status_code == 400
    assert up({"readme.md": "x"}).status_code == 400  # no SKILL.md
    ok = up({"pack/SKILL.md": "# 包", "pack/run.py": "print(1)", "pack/__MACOSX/x": "y", "pack/docs/a.txt": "a"}, name="pack")
    assert ok.status_code == 201, ok.text
    body = ok.json()
    assert [s["path"] for s in body["skipped"]] == ["run.py"]
    assert [f["path"] for f in body["files"]] == ["docs/a.txt"]
    duplicate = up({"SKILL.md": "# 新包", "docs/a.txt": "changed"}, name="Pack")
    assert duplicate.status_code == 409
    assert alice.get("/api/skills/pack/files/docs/a.txt").json()["content"] == "a"
    replacement = up({"SKILL.md": "# 新包"}, name="pack", overwrite="1")
    assert replacement.status_code == 201 and replacement.json()["files"] == []
    assert alice.post("/api/skills/import", files={"file": ("x.zip", b"not zip", "application/zip")}).status_code == 400
    with pytest.raises(bundle.BundleError):
        bundle.normalize_files({"a/SKILL.md": b"x", "b/SKILL.md": b"y"})


def test_import_rolls_back_body_and_files_together(tmp_path, backend, monkeypatch):
    service = _app(tmp_path).state.harness.skills
    service.import_files("alice", {"SKILL.md": b"# Original", "one.txt": b"original"}, name="brief")

    def interrupted(*args):
        raise OSError("storage unavailable")

    monkeypatch.setattr(service.store, "_write_file", interrupted)
    with pytest.raises(OSError, match="storage unavailable"):
        service.import_files("alice", {"SKILL.md": b"# Replacement", "two.txt": b"other"},
                             name="brief", overwrite=True)
    assert "# Original" in service.detail("alice", "brief")["body"]
    assert service.store.files("account", "alice", "brief") == {"one.txt": b"original"}


def test_git_import_validates_url_and_reads_subdir(tmp_path):
    app = _app(tmp_path)
    harness = app.state.harness
    alice = TestClient(app, headers={"X-Pulla-Actor": "alice"})
    assert alice.post("/api/skills/import-git", json={"url": "file:///etc"}).status_code == 400
    assert alice.post("/api/skills/import-git", json={"url": "http://example.com/x.git"}).status_code == 400
    assert alice.post("/api/skills/import-git", json={"url": "https://127.0.0.1/x.git"}).status_code == 400
    assert alice.post("/api/skills/import-git", json={"url": "https://u:tok@example.com/x.git"}).status_code == 400

    def fake_clone(cmd, env, dest):
        assert "--depth" in cmd and env["GIT_TERMINAL_PROMPT"] == "0"
        (dest / "skills" / "demo" / "references").mkdir(parents=True)
        (dest / "skills" / "demo" / "SKILL.md").write_text("---\nname: demo\n---\n# 演示")
        (dest / "skills" / "demo" / "references" / "r.md").write_text("r")
        (dest / "skills" / "demo" / "link.md").symlink_to("/etc/hosts")

    import pulla.skills.bundle as b

    b.check_git_url = lambda url: url  # no DNS in tests
    try:
        result = harness.skills.import_git("alice", "https://example.com/repo.git", subdir="skills/demo", runner=fake_clone)
    finally:
        import importlib

        importlib.reload(b)
    assert result["name"] == "demo"
    assert [f["path"] for f in result["files"]] == ["references/r.md"]
    with pytest.raises(bundle.BundleError):
        bundle.clone_skill("https://example.com/x.git", subdir="../..", runner=lambda *a: None)


def test_make_skill_draft_from_session(tmp_path):
    model = FakeModel("```markdown\n---\nname: weekly-report\ntitle: 周报整理\ndescription: 写周报时用\n---\n## 步骤\n1. 汇总\n```")
    app = _app(tmp_path, model=model)
    harness = app.state.harness
    alice = TestClient(app, headers={"X-Pulla-Actor": "alice"})
    session = alice.post("/api/sessions", json={"title": "周报"}).json()
    harness.sessions.store.append("alice", session["id"], "user", {"text": "帮我写周报，api_key=sk" "-abcdefghijklmnopqrstuvwxyz"})
    harness.sessions.store.append("alice", session["id"], "assistant", {"text": "好的，先汇总本周事项。"})
    draft = alice.post(f"/api/sessions/{session['id']}/make-skill", json={}).json()
    assert draft["name"] == "weekly-report" and draft["source"] == "model"
    assert draft["body"].startswith("---\nname: weekly-report")
    assert ("sk" + "-abcdefghijklmnop") not in model.prompts[0]
    # draft is not saved until the user confirms
    assert alice.get("/api/skills").json()["skills"] == []
    assert alice.post("/api/skills", json={"name": draft["name"], "body": draft["body"]}).status_code == 201
    other = TestClient(app, headers={"X-Pulla-Actor": "bob"})
    assert other.post(f"/api/sessions/{session['id']}/make-skill", json={}).status_code == 404


def test_make_skill_without_model_uses_template(tmp_path):
    app = _app(tmp_path)
    harness = app.state.harness
    harness.settings.build_model = lambda override=None: None
    alice = TestClient(app, headers={"X-Pulla-Actor": "alice"})
    session = alice.post("/api/sessions", json={"title": "整理"}).json()
    harness.sessions.store.append("alice", session["id"], "user", {"text": "整理会议纪要"})
    draft = alice.post(f"/api/sessions/{session['id']}/make-skill", json={"title": "会议纪要"}).json()
    assert draft["source"] == "template" and draft["warning"]
    assert "## 参考方法" in draft["body"]
    assert "整理会议纪要" not in draft["body"]
    assert mask_secrets("token: abc123") == "[已隐藏]"


def test_fork_to_session_workspace_draft(tmp_path):
    app = _app(tmp_path)
    harness = app.state.harness
    harness.skills.publish("admin", name="guide", body="# 指南", files={"references/a.md": b"A"})
    alice = TestClient(app, headers={"X-Pulla-Actor": "alice"})
    session = alice.post("/api/sessions", json={"title": "x"}).json()
    res = alice.post("/api/skills/guide/fork", json={"target": "workspace", "session_id": session["id"]})
    assert res.status_code == 201, res.text
    detail = alice.get(f"/api/sessions/{session['id']}").json()
    assert any(s["name"] == "guide" and s.get("override") == "workspace" for s in detail["skills"])
