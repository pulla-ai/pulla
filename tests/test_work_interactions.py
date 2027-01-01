"""Work-order interactions and evidence regressions:
1. Atomic whole-board template tool (ApplyLampBoard) compiles complete board in 1 call without draft_no collisions.
2. Shedding claude_code coding priors by default + scoped Bash session_allows (blocking curl/lsof/localhost/env).
3. Unique approval holder (owner blocked while reviewer holds approval; withdrawing reviewer restores owner right).
4. Source dialogue follows order visibility and survives chat deletion.
5. Authoritative export header + immutable evidence notice + explicit +08:00 timezone timestamps.
"""

from __future__ import annotations

from receipt_support import adopt_web
import pytest
from starlette.testclient import TestClient

from pulla.sdkhost.sandbox import (
    SandboxRoots,
    bash_requires_explicit_confirm,
    decide_tool,
    session_allow_key,
)
from pulla.server.app import create_app
from pulla.templates.access import Access
from pulla.templates.board import operate
from pulla.work.declaration import load_pack


def _setup(tmp_path):
    app = create_app(tmp_path, access=Access(frozenset({"admin"})), environ={})
    admin = TestClient(app, headers={"X-Pulla-Actor": "admin"})
    alice = TestClient(app, headers={"X-Pulla-Actor": "alice"})
    chen = TestClient(app, headers={"X-Pulla-Actor": "chen_expert"})
    return app, admin, alice, chen


def _ok(res):
    assert res.is_success, f"{res.status_code}: {res.text}"
    return res.json()


def _open(client, sid, intent="示例工单", kind="issue_triage", **scope):
    card = _ok(
        client.post(
            "/api/work/open/preview",
            json={"session_id": sid, "kind": kind, "intent": intent, "scope": scope},
        )
    )
    view = _ok(client.post("/api/work/open", json={"session_id": sid, "card_id": card["id"]}))
    if kind == "issue_triage":
        view = adopt_web(client, view)
    return f"/api/work/{kind}/{view['order_id']}", view


def test_apply_lamp_board_declares_complete_template_atomically(tmp_path):
    app, admin, alice, _ = _setup(tmp_path)
    created = _ok(admin.post("/api/templates", json={"title": "未命名工单", "kind": "vendor_onboard", "domain": "finance"}))
    tid = created["id"]
    draft_no = created["draft"]["draft_no"]

    # Guardrail: object-shaped expected_files MUST be rejected at both board-edit and pack-load layers
    # (never silently coerced via str(dict), which would permanently lock out order delivery).
    bad_slots = [
        {
            "id": "qualification",
            "label": "资质与证照核验",
            "kind": "delivery",
            "description": "核对营业执照与开户许可证",
            "expected_files": [{"label": "营业执照扫描件", "required": True}],
        }
    ]
    with pytest.raises(ValueError, match="expected_files|文件名或文件格式后缀"):
        operate(
            app.state.templates,
            "admin",
            tid,
            "ApplyLampBoard",
            {"draft_no": draft_no, "kind": "vendor_onboard", "title": "供应商准入核验", "slots": bad_slots},
            editor="assistant",
        )
    with pytest.raises(ValueError, match="expected_files|文件名或文件格式后缀"):
        operate(
            app.state.templates,
            "admin",
            tid,
            "UpsertLamp",
            {"draft_no": draft_no, "lamp": bad_slots[0]},
            editor="assistant",
        )
    with pytest.raises(ValueError, match="expected_files|文件名或文件格式后缀"):
        load_pack(
            {
                "kind": "vendor_onboard",
                "title": "供应商准入核验",
                "slots": bad_slots,
                "routes": [{"id": "standard", "label": "标准路线", "steps": ["qualification"]}],
                "goals": {"standard": "完成"},
            }
        )

    res = operate(
        app.state.templates,
        "admin",
        tid,
        "ApplyLampBoard",
        {
            "draft_no": draft_no,
            "kind": "vendor_onboard",
            "title": "供应商准入核验",
            "domain": "finance",
            "trigger_hint": "新供应商入库或银行账户变更时发起",
            "opening_fields": [
                {"key": "vendor_name", "label": "供应商全称", "required": True},
                {"key": "tax_id", "label": "统一社会信用代码", "required": True},
            ],
            "slots": [
                {
                    "id": "qualification",
                    "label": "资质与证照核验",
                    "kind": "delivery",
                    "description": "核对营业执照与开户许可证",
                    "expected_files": ["*.pdf"],
                },
                {
                    "id": "risk_review",
                    "label": "合规风险评估与拍板",
                    "kind": "delivery",
                    "description": "汇总尽调风险与准入建议",
                    "expected_files": ["risk_report.md"],
                    "confirm": True,
                },
            ],
            "routes": [
                {"id": "standard", "label": "标准准入路线", "steps": ["qualification", "risk_review"]},
            ],
            "goals": ["risk_review"],
            "select": {"default": "standard"},
        },
        editor="assistant",
    )

    draft = res["draft"]
    body = draft["body"]
    assert draft["draft_no"] == draft_no + 1
    assert body["kind"] == "vendor_onboard"
    assert body["title"] == "供应商准入核验"
    assert body["domain"] == "finance"
    assert [s["id"] for s in body["slots"]] == ["qualification", "risk_review"]
    assert body["slots"][0]["expected_files"] == ["*.pdf"]
    assert body["slots"][1]["confirm"] is True
    assert body["routes"] == [
        {"id": "standard", "label": "标准准入路线", "steps": ["qualification", "risk_review"], "confirm": ["risk_review"]}
    ]
    assert "standard" in body["goals"]
    assert "risk_review" in body["goals"]
    # Zero leftover probe/placeholder lamps and ready to publish immediately without issues.
    assert res["ready"] is True, res["issues"]
    assert not res["issues"]

    # Full end-to-end verification: publish -> open -> deliver (*.pdf) -> confirm -> goal_met!
    pub = _ok(admin.post(f"/api/templates/{tid}/publish", json={"draft_no": draft["draft_no"], "confirmed": True}))
    assert pub["version"] == 1

    sid = _ok(alice.post("/api/sessions", json={}))["id"]
    root, view = _open(
        alice,
        sid,
        intent="示例企业供应商准入",
        kind="vendor_onboard",
        vendor_name="星河供应链有限公司",
        tax_id="91310000MA1TEST01X",
    )
    assert view["kind"] == "vendor_onboard"
    assert next(s["id"] for s in view["steps"] if s["state"] == "todo") == "qualification"

    # Uploading a non-PDF file fails the *.pdf window cleanly; uploading license.pdf passes!
    txt_sha = _ok(alice.post(root + "/artifacts", content=b"plain text"))["sha256"]
    bad_deliver = alice.post(
        root + "/steps/qualification/deliver",
        json={"data": {"summary": "仅上传文本"}, "files": [{"filename": "notes.txt", "sha256": txt_sha}]},
    )
    assert bad_deliver.status_code == 400
    assert "*.pdf" in bad_deliver.text

    pdf_sha = _ok(alice.post(root + "/artifacts", content=b"%PDF-1.4 mock license"))["sha256"]
    lit1 = _ok(
        alice.post(
            root + "/steps/qualification/deliver",
            json={"data": {"summary": "营业执照与开户许可已核验"}, "files": [{"filename": "license.pdf", "sha256": pdf_sha}]},
        )
    )
    assert next(s["id"] for s in lit1["steps"] if s["state"] == "todo") == "risk_review"

    risk_sha = _ok(alice.post(root + "/artifacts", content=b"# Risk Review\nLow risk.\n"))["sha256"]
    delivered2 = _ok(
        alice.post(
            root + "/steps/risk_review/deliver",
            json={"data": {"summary": "合规低风险，建议准入"}, "files": [{"filename": "risk_report.md", "sha256": risk_sha}]},
        )
    )
    assert any(s["id"] == "risk_review" and s["waiting_confirm"] for s in delivered2["steps"])
    done = _ok(alice.post(root + "/confirm", json={"step": "risk_review", "revision": delivered2["revision"]}))
    assert done["goal_met"] is True


def test_scoped_bash_session_allows_and_sensitive_probe_blocking(tmp_path):
    roots = SandboxRoots(workspace=tmp_path)

    # Approving a python3 command produces a scoped key, never blanket "Bash".
    py_key = session_allow_key("Bash", {"command": "python3 calc.py"})
    assert py_key.startswith("cmd:Bash:")
    assert py_key != "Bash"

    # With py_key in session_allows, another python3 invocation is allowed,
    # but a different non-readonly command (e.g. node) still requires confirmation.
    d_py = decide_tool(
        "Bash",
        {"command": "python3 report.py"},
        roots,
        allow_bash=True,
        allow_fs=True,
        session_allows=frozenset({py_key}),
    )
    assert d_py.action == "allow"

    # Local-mode inline `python3 -c` and env-prefixed `PYTHONPATH=. python3 ...`
    # require confirmation on the first call, but honor explicit session_allows
    # once approved — while never auto-running without session_allows.
    d_inline_first = decide_tool(
        "Bash",
        {"command": "python3 -c 'import csv; print(123)'"},
        roots,
        allow_bash=True,
        allow_fs=True,
    )
    assert d_inline_first.action == "confirm"
    assert d_inline_first.explicit_confirm is False

    inline_key = session_allow_key("Bash", {"command": "python3 -c 'import csv; print(123)'"})
    env_key = session_allow_key("Bash", {"command": "PYTHONPATH=. python3 tools/reconcile.py"})
    assert inline_key == py_key == env_key == "cmd:Bash:python3"

    for approved_cmd in (
        "python3 -c 'import openpyxl; print(1)'",
        "PYTHONPATH=tools python3 -c 'print(42)'",
        "PYTHONPATH=. python3 tools/reconcile.py",
    ):
        d_ok = decide_tool(
            "Bash",
            {"command": approved_cmd},
            roots,
            allow_bash=True,
            allow_fs=True,
            session_allows=frozenset({inline_key}),
        )
        assert d_ok.action == "allow", f"expected session-allowed for: {approved_cmd}"

    d_other = decide_tool(
        "Bash",
        {"command": "node build_report.js"},
        roots,
        allow_bash=True,
        allow_fs=True,
        session_allows=frozenset({py_key}),
    )
    assert d_other.action == "confirm"

    # Sensitive network / port / env / localhost probes NEVER inherit session_allows
    # (not even a legacy blanket "Bash" or matching prefix), and surface explicit_confirm=True.
    sensitive_cmds = [
        "curl -s http://127.0.0.1:8780/api/auth/setup",
        "lsof -i :8780",
        "printenv",
        "python3 -c 'import os; print(os.environ)'",
        "python3 -c 'import urllib.request; urllib.request.urlopen(\"http://localhost:8780\")'",
        "cat /etc/hosts",
    ]
    for cmd in sensitive_cmds:
        assert bash_requires_explicit_confirm(cmd), f"expected explicit confirm for: {cmd}"
        d_probe = decide_tool(
            "Bash",
            {"command": cmd},
            roots,
            allow_bash=True,
            allow_fs=True,
            session_allows=frozenset({"Bash", py_key, session_allow_key("Bash", {"command": cmd})}),
        )
        if cmd == "cat /etc/hosts":
            assert d_probe.action == "deny"
            continue
        assert d_probe.action == "confirm", f"probe should not auto-allow: {cmd}"
        assert d_probe.explicit_confirm is True, f"expected explicit_confirm=True for: {cmd}"


def test_delete_preserves_only_the_origin_and_retries_a_failed_snapshot(tmp_path, monkeypatch):
    app, _, alice, _ = _setup(tmp_path)
    sessions = app.state.harness.sessions
    source = _ok(alice.post("/api/sessions", json={}))["id"]
    root, order = _open(alice, source, intent="核对退款", ticket_id="INC-435")
    oid = order["order_id"]
    sessions.store.append("alice", source, "user", {"text": "开单资料"})
    other = _ok(alice.post("/api/sessions", json={}))["id"]
    sessions.store.append("alice", other, "user", {"text": "其他对话"})
    sessions.store.set_work("alice", other, oid, "issue_triage")
    _ok(alice.delete(f"/api/sessions/{other}"))
    assert sessions.work.read_dialogue_snapshot("issue_triage", oid) is None
    save = sessions.work.save_dialogue_snapshot

    def partial_failure(*args):
        save(*args)
        raise OSError("storage unavailable")

    with monkeypatch.context() as patch:
        patch.setattr(sessions.work, "save_dialogue_snapshot", partial_failure)
        assert alice.delete(f"/api/sessions/{source}").status_code == 409
    sessions.store.append("alice", source, "assistant", {"text": "补充结论"})
    path = f"/api/ledger/issue_triage/{oid}/dialogue"
    live = _ok(alice.get(path))
    assert not live["archived"] and [m["text"] for m in live["items"]] == ["开单资料", "补充结论"]
    _ok(alice.delete(f"/api/sessions/{source}"))
    saved = _ok(alice.get(path))
    assert saved["archived"] and saved["items"] == live["items"]


def test_honest_archive_dialogue_visibility_and_authoritative_export(tmp_path, monkeypatch):
    app, admin, alice, chen = _setup(tmp_path)
    sid = _ok(alice.post("/api/sessions", json={}))["id"]
    app.state.harness.sessions.store.append("alice", sid, "user", {"text": "开单前的问题"})
    root, view = _open(alice, sid, intent="核心账务退款核验", ticket_id="INC-401")
    oid = view["order_id"]

    # Record a chat turn in Alice's session so raw dialogue exists.
    app.state.harness.sessions.store.append("alice", sid, "user", {"text": "请帮我核对 INC-401 退款口径"})
    app.state.harness.sessions.store.append("alice", sid, "assistant", {"text": "已核对日志并起草结论。"})

    svc = app.state.harness.sessions
    from pulla.harness.prompts import RESULT_DISCIPLINE

    class TrialRuntime:
        name = "test"
        def run(self, request, controller):
            assert RESULT_DISCIPLINE in request.system_prompt
            name = "mcp__pulla__PutWorkSlot"
            args = {"step": "evidence"}
            controller.emit("tool", phase="start", name=name, index=0, arguments=args)
            controller.emit("tool", phase="start", name="Bash", index=1, arguments={})
            return {"status": "done", "text": "继续办理", "tool_trace": [
                {"name": name, "arguments": args, "ok": False, "error": "未附日志原件"},
                {"name": "Bash", "output": "personal-shell-history"},
            ]}

    monkeypatch.setattr(svc, "_model_override", object())
    monkeypatch.setattr(svc, "_runtime", lambda *_: TrialRuntime())
    svc.turn("alice", sid, "请继续办理")
    proc = f"/api/ledger/issue_triage/{oid}/dialogue?view=process"
    assert chen.get(proc).status_code == 404

    # Deliver evidence & report and prepare external writeback preview.
    log_sha = _ok(alice.post(root + "/artifacts", content=b"refund timeout raw log"))["sha256"]
    _ok(
        alice.post(
            root + "/steps/evidence/deliver",
            json={"data": {"summary": "原始日志已留档"}, "files": [{"filename": "evidence.log", "sha256": log_sha}]},
        )
    )
    rep_sha = _ok(alice.post(root + "/artifacts", content=b"# report\nfinal"))["sha256"]
    rep_view = _ok(
        alice.post(
            root + "/steps/report/deliver",
            json={"data": {"summary": "核定退款 ¥1,280.00"}, "files": [{"filename": "report.md", "sha256": rep_sha}]},
        )
    )
    mid_rev = rep_view["revision"]
    prep = _ok(alice.post(root + "/actions/writeback/prepare", json={"proposal": {"comment": "确认退款写回"}}))

    # In-progress order is strictly isolated to owner; colleague cannot view it yet.
    assert chen.get(f"/api/ledger/issue_triage/{oid}/share?include_in_progress=1").status_code == 404
    assert chen.get(f"/api/ledger/issue_triage/{oid}/dialogue").status_code == 404

    # Owner submits final writeback -> archived to enterprise ledger.
    submitted = adopt_web(alice, adopt_web(alice, _ok(alice.post(root + "/actions/writeback/submit", json={"token": prep["token"]}))))
    assert submitted["goal_met"] is True

    # Completed enterprise_archive order + dialogue are honestly visible to colleagues (no anti-thief switch).
    chen_share = _ok(chen.get(f"/api/ledger/issue_triage/{oid}/share"))
    assert chen_share["has_dialogue"] is True
    app.state.harness.sessions.store.append("alice", sid, "assistant", {"text": "归档后补充"})
    dl_ok = _ok(chen.get(f"/api/ledger/issue_triage/{oid}/dialogue"))
    assert not dl_ok["archived"]
    assert dl_ok["items"][0]["text"] == "开单前的问题"
    assert dl_ok["items"][-1]["text"] == "归档后补充"

    # Only the work trace is shared. The original dialogue and its existing API keep their shape.
    assert all(row["role"] != "tool" for row in dl_ok["items"])
    first = _ok(chen.get(proc + "&limit=2"))
    assert first["next_offset"] == 2 and first["read_only"] and first["dialogue"] == "live"
    peer_sid = svc.create("chen_expert")["id"]
    def page(offset=0, **extra):
        return svc.workbench.card("chen_expert", peer_sid, "ReadArchivedWork",
                                  {"kind": "issue_triage", "order_id": oid, "view": "process",
                                   "offset": offset, "limit": 2, **extra})
    def all_rows():
        rows, offset = [], 0
        while offset is not None:
            data = page(offset)
            rows.extend(data["items"])
            offset = data["next_offset"]
        assert len(rows) == data["total"]
        return rows
    assert page() == first
    rows = all_rows()
    assert "personal-shell-history" not in str(rows)
    assert any(r["role"] == "tool" and r["step"] == "evidence" and r["ok"] is False
               and r["text"] == "未附日志原件" for r in rows)
    assert any(r["role"] == "receipt" for r in rows)
    assert log_sha in str(rows)
    assert all(r["step"] == "report" for r in page(step="report")["items"])
    svc.store.set_work("alice", sid, "unrelated", "issue_triage")
    svc.store.append("alice", sid, "user", {"text": "另一笔业务的信息"})
    assert all_rows() == rows
    svc.delete("alice", sid)
    assert page()["dialogue"] == "snapshot" and all_rows() == rows

    # A single clean export contains delivery summaries and filenames only.
    report = chen.get(f"{root}/export")
    assert report.status_code == 200
    assert "report.md" in report.text and "核定退款" in report.text
    assert "当前权威状态" not in report.text and "<details>" not in report.text
    assert log_sha not in report.text
    hist = chen.get(f"{root}/export?revision={mid_rev}").text
    assert f"历史修订 r{mid_rev}" in hist
    assert "writeback_receipt.json" not in hist
