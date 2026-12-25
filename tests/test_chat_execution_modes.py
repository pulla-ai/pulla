"""Execution mode consent, runtime policy and receipt provenance through the normal chat/work entry points."""

from receipt_support import adopt
from datetime import datetime

import pytest
from starlette.testclient import TestClient

from pulla.packs.issue_triage.backend import PersistentTicket
from pulla.sdkhost.sandbox import SandboxRoots, decide_tool, session_allow_key
from pulla.server.app import create_app
from pulla.templates.access import Access


CONSENT = {"terms_accepted": True, "confirm_steps": 2}
POLICY = "/api/settings/enterprise/execution"
PREFS = "/api/settings/execution"


def ok(response):
    assert response.is_success, response.text
    return response.json()


def switch(client, sid, mode, **extra):
    return client.patch(f"/api/sessions/{sid}/permission", json={"permission_level": mode, **extra})


def new(client):
    return ok(client.post("/api/sessions", json={}))["id"]


def state(client, sid):
    return ok(client.get(f"/api/sessions/{sid}/permission"))


@pytest.fixture
def app(tmp_path, backend):
    return create_app(tmp_path, access=Access(frozenset({"admin"})), environ={})


def client(app, actor):
    return TestClient(app, headers={"X-Pulla-Actor": actor})


def test_api_consent_defaults_ownership_and_revocation(app):
    alice, bob, admin = (client(app, actor) for actor in ("alice", "bob", "admin"))
    sid = new(alice)
    original = state(alice, sid)
    assert original["permission_level"] == "" and original["effective_permission_level"] == "default"
    assert original["allow_full_auto"] and not original["full_auto_accepted_at"]
    assert switch(alice, sid, "typo").status_code == 400
    assert alice.put(PREFS, json={"permission_level": "full_auto"}).status_code == 400
    for consent in (None, {}, {**CONSENT, "terms_accepted": False}, {**CONSENT, "terms_accepted": 1},
                    {**CONSENT, "confirm_steps": 1}, {**CONSENT, "confirm_steps": 2.0}):
        assert switch(alice, sid, "full_auto", full_auto_consent=consent).status_code == 400
        assert state(alice, sid) == original
    assert switch(bob, sid, "strict").status_code == 404
    assert bob.get(f"/api/sessions/{sid}/permission").status_code == 404
    assert alice.put(POLICY, json={"allow_full_auto": False}).status_code == 403
    assert admin.put(POLICY, json={"allow_full_auto": 0}).status_code == 400

    assert switch(alice, sid, "full_auto", make_default=True, full_auto_consent=CONSENT).status_code == 400
    active = ok(switch(alice, sid, "full_auto", full_auto_consent=CONSENT))
    assert datetime.fromisoformat(active["full_auto_accepted_at"]).utcoffset().total_seconds() == 0
    second = new(alice)
    assert state(alice, second)["effective_permission_level"] == "default"
    assert state(bob, new(bob))["effective_permission_level"] == "default"
    ok(alice.put(PREFS, json={"permission_level": "permissive"}))
    assert state(alice, second)["effective_permission_level"] == "permissive"
    assert state(alice, sid) == {**active, "default_permission_level": "permissive"}

    draft_consent = {**CONSENT, "policy_revision": ok(alice.post(PREFS + "/consent", json={"full_auto_consent": CONSENT}))["policy_revision"]}
    ok(admin.put(POLICY, json={"allow_full_auto": False}))
    assert switch(alice, sid, "full_auto", full_auto_consent=CONSENT).status_code == 403
    assert state(alice, sid)["permission_level"] == "default"
    assert state(alice, sid)["full_auto_accepted_at"] == ""
    ok(admin.put(POLICY, json={"allow_full_auto": True}))
    assert state(alice, sid)["effective_permission_level"] == "default"
    assert switch(alice, second, "full_auto", full_auto_consent=draft_consent).status_code == 403
    again = ok(switch(alice, sid, "full_auto", full_auto_consent=CONSENT))
    settings = app.state.harness.sessions.store.execution
    assert again["full_auto_accepted_at"] != active["full_auto_accepted_at"]
    assert settings.turn_level("alice", sid, active) == "default"
    ok(switch(alice, sid, "strict", make_default=True))
    assert state(alice, second)["effective_permission_level"] == "strict"
    assert settings.turn_level("alice", sid, again) == "strict"
    assert ok(switch(alice, sid, ""))["permission_level"] == ""
    assert ok(bob.get(PREFS))["default_permission_level"] == "default"


def test_tool_policy_and_directories(tmp_path):
    ws = tmp_path / "session"
    ws.mkdir()
    (ws / "shared").symlink_to(tmp_path)
    def tool(mode, name, args, **kwargs):
        return decide_tool(name, args, SandboxRoots(ws), allow_fs=True, allow_bash=True, permission_level=mode, **kwargs)

    remote = "mcp__pulla__mcp__calendar__update"
    for mode in ("strict", "default", "permissive", "full_auto"):
        assert tool(mode, "Read", {"file_path": "report.md"}).action == "allow"
        assert tool(mode, remote, {}, enterprise_readonly=True).action == "allow"
        assert tool(mode, "Write", {"file_path": "../another/file"}).action == "deny"
        for command in ("env", "sudo true"):
            result = tool(mode, "Bash", {"command": command}, session_allows={session_allow_key("Bash", {"command": command})})
            if mode == "full_auto":
                assert result.action == "deny"
            else:
                assert result.action == "deny" or (result.action == "confirm" and result.explicit_confirm)
    for mode in ("strict", "default", "permissive"):
        assert tool(mode, "RequestFileAccess", {"source": "shared"}).action == "deny"
        for command in ("ls ../another", "cat shared/elsewhere"):
            result = tool(mode, "Bash", {"command": command}, session_allows={session_allow_key("Bash", {"command": command})})
            assert result.action == "deny" or (result.action == "confirm" and result.explicit_confirm)
    # In full_auto, zero confirmation prompts exist anywhere.
    assert tool("full_auto", "RequestFileAccess", {"source": "shared"}).action == "deny"
    assert tool("full_auto", "BashOutput", {"bash_id": "1"}).action == "allow"
    assert tool("full_auto", "KillShell", {"shell_id": "1"}).action == "allow"
    assert tool("full_auto", "Read", {"file_path": "report.md"}, tool_policy={"Read": "confirm"}).action == "allow"
    assert tool("full_auto", "Read", {"file_path": "report.md"}, tool_policy={"Read": "deny"}).action == "deny"
    assert tool("strict", remote, {}, session_allows={remote}).explicit_confirm
    assert tool("strict", "Write", {"file_path": "report.md"}, session_allows={"Write"}).explicit_confirm
    assert tool("strict", "Bash", {"command": "pwd"}, container_envelope=True).explicit_confirm
    assert tool("default", remote, {}).action == "confirm"
    assert tool("default", "Bash", {"command": "curl https://example.test"}, container_envelope=True).action == "confirm"
    assert tool("default", "Bash", {"command": "python3 report.py"}, container_envelope=True).action == "allow"
    args = {"command": "python3 -c 'print(2 + 3)'"}
    for mode in ("default", "permissive"):
        assert tool(mode, "Bash", args).action == "confirm"
        assert tool(mode, "Bash", args, session_allows={session_allow_key("Bash", args)}).action == "allow"
    for mode in ("default", "permissive", "full_auto"):
        assert tool(mode, "Write", {"file_path": "report.md"}).action == "allow"
    for mode in ("permissive", "full_auto"):
        assert tool(mode, remote, {}).action == "allow"
    assert tool("full_auto", "Bash", args).action == "allow"
    ordinary = """python3 -c 'from pathlib import Path; Path("report.md").write_text("ready")'"""
    assert tool("full_auto", "Bash", {"command": ordinary}).action == "allow"

    # With no account scope, never permit paths outside the workspace.
    outside_file = tmp_path / "reference.txt"
    outside_file.write_text("ref", encoding="utf-8")
    for mode in ("strict", "default", "permissive"):
        assert tool(mode, "Read", {"file_path": str(outside_file)}).action == "deny"
        assert tool(mode, "Read", {"file_path": "shared/reference.txt"}).action == "deny"
    assert tool("full_auto", "Read", {"file_path": str(outside_file)}).action == "deny"
    assert tool("full_auto", "Read", {"file_path": "shared/reference.txt"}).action == "deny"
    for mode in ("strict", "default", "permissive", "full_auto"):
        assert tool(mode, "Write", {"file_path": str(outside_file)}).action == "deny"
        assert tool(mode, "Edit", {"file_path": str(outside_file)}).action == "deny"

    from pulla.accounts.paths import account_session_dir
    from pulla.accounts.file_access import FileAccess
    scoped = FileAccess(tmp_path, "alice", "s1", account_session_dir(tmp_path, "alice", "s1", create=True))
    for normal_cmd in (
        "python3 -c 'import csv, openpyxl; print(123)'",
        "python3 tools/reconcile.py",
        "ls -la | wc -l",
        "cat uploads/*.csv",
        'python3 -m pip install --quiet --target "$PWD/.pulla/libs" python-docx 2>&1 | tail -5',
        """python3 -c 'a = 1; set([1, 2]); env = "prod"; ss = "ok"; print("check env", ss)'""",
        "set -euo pipefail && export PYTHONPATH=.pulla/libs && chmod +x tools/build.sh && python3 tools/reconcile.py",
        "python3 - << 'EOF'\n# don't fail on apostrophes\nprint('it is ready')\nEOF",
        """which uv pip3 python3; ls /usr/bin/python3 2>/dev/null; /usr/bin/python3 -c "import docx" 2>&1 | head -2; uv --version 2>&1""",
        """which -a python3 python uv pip3 textutil cupsfilter 2>/dev/null; echo "---"; /usr/bin/python3 -c "import sys;print(sys.version)" 2>&1""",
        """ls /System/Library/Fonts/Supplemental/ 2>/dev/null | grep -iE "song|hei|pingfang" ; /Users/example/project/.venv/bin/python3 -m pip --version""",
        "ls ../another",
        "cat shared/elsewhere",
        "curl -s https://example.test",
    ):
        assert tool("full_auto", "Bash", {"command": normal_cmd}, file_access=scoped).action == "allow", normal_cmd

    # Even in full_auto, writing/deleting outside the session workspace is strictly denied (POSIX + Windows).
    for outside_write_cmd in (
        "cd /tmp && echo hi",
        "cat > /tmp/leak.txt",
        "echo hi >> ~/outside_note.txt",
        "echo hi > C:/temp/leak.txt",
        f"cp report.md {tmp_path}/out.md",
        f"mv {outside_file} ./copied.txt",
        f"rm {outside_file}",
        f"mkdir {tmp_path}/newdir",
        f"echo x | tee {tmp_path}/tee.txt",
        f"sed -i '' 's/a/b/' {outside_file}",
        f"python3 -m pip install --target {tmp_path}/libs python-docx",
        f"""python3 -c 'open("{tmp_path}/evil.txt", "w").write("x")'""",
        """python3 -c 'from pathlib import Path; Path("~/evil.txt").expanduser().write_text("x")'""",
        f"""python3 -c 'import os; os.remove("{outside_file}")'""",
    ):
        assert tool("full_auto", "Bash", {"command": outside_write_cmd}).action == "deny", outside_write_cmd


@pytest.mark.parametrize("scenario", ["manual", "done", "pending", "revoked", "rebound"])
def test_bound_turn_dispatch_and_archive(app, monkeypatch, scenario):
    alice = client(app, "alice")
    sess = app.state.harness.sessions
    sid = new(alice)
    preview = ok(alice.post("/api/work/open/preview", json={
        "session_id": sid, "kind": "issue_triage", "intent": "验收写回", "scope": {"ticket_id": "INC-MODE"}}))
    opened = ok(alice.post("/api/work/open", json={"session_id": sid, "card_id": preview["id"]}))
    oid = opened["order_id"]
    root = f"/api/work/issue_triage/{oid}"
    work = sess.work
    scope = ("alice", "issue_triage", oid)
    adopt(work, "alice", opened)
    work.put(*scope, "evidence", data={"summary": "已复核"}, uploads={"evidence.txt": b"evidence"})
    work.put(*scope, "report", data={"reply": "可以提交"}, uploads={"report.md": b"# Report"})
    level = "permissive" if scenario == "manual" else "full_auto"
    ok(switch(alice, sid, level, full_auto_consent=CONSENT))

    calls, results = [], []
    original_write = PersistentTicket.write
    def count_write(self, key, change, request):
        calls.append(request)
        return original_write(self, key, change, request)
    monkeypatch.setattr(PersistentTicket, "write", count_write)
    if scenario in ("revoked", "rebound"):
        original_prepare = work.prepare_action
        def prepare(*args, **kwargs):
            result = original_prepare(*args, **kwargs)
            if scenario == "revoked":
                sess.store.execution.set_enterprise(False)
            else:
                sess.store.set_work("alice", sid, None, None)
            return result
        monkeypatch.setattr(work, "prepare_action", prepare)

    class Agent:
        name = "local"
        def run(self, request, controller):
            assert request.permission_level == level
            prepare = next(tool.handler for tool in request.tools if tool.name == "PrepareWorkAction")
            with pytest.raises(ValueError, match="SwitchWorkOrder"):
                prepare({"kind": "other", "order_id": "unrelated", "step": "writeback"})
            results.append(prepare({"order_id": oid, "step": "writeback",
                                    "proposal": {"comment": "已归档", "simulate_pending": scenario == "pending"}}))
            return {"text": "已处理", "tool_trace": [], "model_configured": True, "runtime": self.name}

    monkeypatch.setattr(sess, "_runtime", lambda credential: Agent())
    turn = sess.turn("alice", sid, "按这张工单处理")
    assert results, turn
    if scenario in ("manual", "revoked", "rebound"):
        assert not calls and results[0]["token"]
        assert work.read(*scope)["preview"]["token"] == results[0]["token"]
        if scenario != "manual":
            return
        ok(alice.post(root + "/actions/writeback/submit", json={"token": results[0]["token"], "confirmation_mode": "full_auto"}))
    assert len(calls) == 1
    mode = "manual" if scenario == "manual" else "full_auto"
    if scenario == "pending":
        frozen = work.read(*scope)["frozen"]
        assert frozen["request"] == calls[0] and frozen["by"] == "alice" and frozen["confirmation_mode"] == mode
        assert "冻结" in results[0]["notice"]
        assert ok(alice.get("/api/ledger?scope=mine"))["items"][0]["confirmation_event"] == "sent"
        assert alice.post(root + "/actions/writeback/prepare", json={"proposal": {"comment": "重复"}}).status_code == 409
        ok(alice.post(root + "/actions/writeback/reconcile", json={}))
    assert work.read(*scope)["external_unadopted_count"] == 1
    adopt(work, "alice", work.read(*scope))
    completed = adopt(work, "alice", work.advance_captures(*scope))
    assert len(calls) == 1 and completed["goal_met"]
    step = next(s for s in completed["steps"] if s["id"] == "writeback")
    assert step["confirmed_by"] == "alice" and step["confirmation_mode"] == mode
    assert step["files"] and work.get_artifact(*scope, step["files"][0]["sha256"])
    row = ok(alice.get("/api/ledger?scope=mine"))["items"][0]
    assert (row["confirmed_by"], row["confirmation_mode"], row["confirmation_event"]) == ("alice", mode, "executed")
    events = work.history(*scope)
    for action in ("sent", "executed"):
        event = next(e for e in events if e["action"] == action)
        assert event["confirmation_mode"] == mode and event["by"] == "alice"


def test_full_auto_end_to_end_open_confirm_skip_and_credential_dismiss(app, monkeypatch):
    alice = client(app, "alice")
    admin = client(app, "admin")
    sess = app.state.harness.sessions
    sid = new(alice)
    ok(switch(alice, sid, "full_auto", full_auto_consent=CONSENT))

    # 1. Credential card dismiss via /api/work/open/cancel clears work_card cleanly.
    admin_sid = new(admin)
    board = sess.workbench
    card_res = board.request_credential_card("admin", admin_sid, slot="demo_slot", environment="test", keys=["access_token"])
    assert card_res["card_sent"] is True
    board.request_credential_card("admin", admin_sid, slot="demo_slot", environment="prod", keys=["access_token"])
    card = ok(admin.get(f"/api/sessions/{admin_sid}"))["work_card"]
    assert card["environment"] == "test" and card["pending_slots"][0]["environment"] == "prod"
    saved = ok(admin.put(f"/api/work/credentials/prod/demo_slot?session_id={admin_sid}", json={"access_token": "example-key"}))
    assert "example-key" not in str(saved)
    card = ok(admin.get(f"/api/sessions/{admin_sid}"))["work_card"]
    assert card["environment"] == "test" and not card["pending_slots"]
    ok(admin.post("/api/work/open/cancel", json={"session_id": admin_sid}))
    assert ok(admin.get(f"/api/sessions/{admin_sid}")).get("work_card") is None

    # 2. Single full_auto turn auto-opens ready work order, auto-skips optional step,
    #    and auto-confirms needs_confirm delivery step with confirmation_mode=full_auto.
    trace = {}

    class AutoAgent:
        name = "local"

        def run(self, request, controller):
            assert request.permission_level == "full_auto"
            tools = {t.name: t.handler for t in request.tools}
            opened = tools["OpenWork"]({"kind": "issue_triage", "intent": "全自动端到端闭环", "scope": {"goal": "report"}})
            trace["opened"] = opened
            oid = opened["order_id"]
            ws = sess.workspace("alice", sid)
            ws.write("report.md", b"# Final Report\nAll checked.")
            skipped = tools["SkipWorkStep"]({"order_id": oid, "step": "evidence", "reason": "已有完整排查依据"})
            trace["skipped"] = skipped
            delivered = tools["PutWorkSlot"]({
                "order_id": oid,
                "slot": "report",
                "data": {"summary": "排查报告已自动完成"},
                "workspace_files": ["report.md"],
            })
            trace["delivered"] = delivered
            return {"text": "已全自动办完并归档", "tool_trace": [], "model_configured": True, "runtime": self.name}

    monkeypatch.setattr(sess, "_runtime", lambda credential: AutoAgent())
    turn = sess.turn("alice", sid, "请帮我全自动开单并完成排查报告归档")
    assert turn["status"] == "done"
    assert trace["opened"]["auto_opened"] is True
    oid = trace["opened"]["order_id"]
    assert trace["delivered"]["goal_met"] is True
    final_view = sess.work.read("alice", "issue_triage", oid)
    assert final_view["goal_met"] is True
    report_step = next(s for s in final_view["steps"] if s["id"] == "report")
    assert report_step["state"] == "done"
    assert report_step["confirmed_by"] == "alice"
    assert report_step["confirmation_mode"] == "full_auto"
    ev_step = next(s for s in final_view["steps"] if s["id"] == "evidence")
    assert ev_step["state"] == "skipped"


def test_auto_shell_env_and_inline_in_account_sandbox(tmp_path):
    def decision(command, mode="full_auto", **limits):
        return decide_tool("Bash", {"command": command}, SandboxRoots(tmp_path), allow_fs=True,
                           allow_bash=True, permission_level=mode, **limits).action
    for limits in ({"file_access": object()}, {"container_envelope": True}):
        for cmd in ("env", "printenv", "export FOO=1", "set", "unset FOO", "echo $(printenv HOME)"):
            assert decision(cmd, **limits) == "allow"
        for cmd in ("sudo x", "rm -rf /", "dd if=a of=b"):
            assert decision(cmd, **limits) == "deny"
        assert decision('python3 -c "print(1)"', "permissive", **limits) == "allow"
    assert decision("env") == "deny"
    assert decision('python3 -c "print(1)"', "permissive") == "confirm"
