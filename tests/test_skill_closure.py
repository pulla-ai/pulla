import json

import pytest
from starlette.testclient import TestClient

from pulla.server.app import create_app
from pulla.skills.distill import draft_from_order
from pulla.skills.parse import parse_skill
from pulla.templates.schema import draft_issues
from pulla.work.file_contract import require_capture_data
from pulla.work.ledger import Ledger
from test_supervisor_closure import ready_work


def test_archive_reads_the_latest_receipt(tmp_path):
    work, _, _, oid = ready_work(tmp_path)
    from pulla.templates.access import Access
    ledger = Ledger(work, Access(frozenset()))
    args = ("alice", "issue_triage", oid)
    preview = work.prepare_action(*args, "writeback", {"comment": "已处理"})
    work.submit_action(*args, "writeback", token=preview["token"], user_confirmed=True)
    action = ledger.archived(*args, allow_in_progress=True)["result_summary"]
    assert action.startswith("已执行「") and "已读回核验" not in action and "口述整理" not in action
    work.capture(*args, "verified")
    archived = ledger.archived(*args)["result_summary"]
    assert archived == action + "（已读回核验）"
    assert ledger.search("alice")["items"][0]["result_summary"] == archived


@pytest.mark.parametrize("source", ["slot_data", "slot_files"])
def test_all_routes_must_contain_earlier_binding_source(source):
    draft = {"slots": [{"id": "a"}, {"id": "b", "kind": "action", "label": "写入", "handler": "write"}],
             "routes": [{"id": "long", "steps": ["a", "b"]}, {"id": "short", "steps": ["b"]}],
             "forged_handlers": {"write": {"input_bindings": {"原件": {"from": source, "slot": "a"}}}}}
    errors = [e["message"] for e in draft_issues(draft) if e["code"].startswith("binding:")]
    assert len(errors) == 1 and all(key in errors[0] for key in ("a", "short", "原件", "写入"))


def test_capture_rejects_only_physical_emptiness():
    for empty in (None, "", [], {}, {"items": [None, {}]}, {"ok": True, "data": [], "total": 0},
                  {"ok": True, "status": 200, "data": None, "text": "null"}):
        with pytest.raises(ValueError, match="外部接口返回空数据"):
            require_capture_data(empty)
    for meaningful in (False, 0, {"count": 0}, {"data": False}, {"actual": "待补"}):
        require_capture_data(meaningful)


def test_description_metadata_and_file_agree(tmp_path):
    app = create_app(tmp_path)
    skills = app.state.harness.skills
    desc = json.dumps({"适用场景": "核对本次付款时使用。"}, ensure_ascii=False)
    body = f"---\nname: receipts\ndescription: {desc}\nwork_kinds: [\"payment\"]\n---\n\n## 方法\n核对金额"
    saved = skills.save_personal("lee", name="receipts", body=body, description=desc)
    assert saved["description"] == "核对本次付款时使用。" and desc not in saved["body"]
    assert parse_skill(saved["body"])["work_kinds"] == ["payment"]
    draft = draft_from_order({"order_id": "1", "kind": "payment", "title": "付款", "steps": []}, [])
    assert draft["description"] == parse_skill(draft["body"])["description"] == "办理「付款」同类工单时使用。"


def test_confirmation_timeout_is_a_resumable_pause(tmp_path, monkeypatch):
    app = create_app(tmp_path, model=object())
    svc = app.state.harness.sessions
    class WaitingRuntime:
        name = "test"
        def run(self, request, controller):
            assert controller.decide("approval-1", "Read", {}) == "deny"
            assert controller.stopped()
            return {"status": "stopped", "text": "", "tool_trace": []}
    monkeypatch.setattr(svc, "_runtime", lambda *_: WaitingRuntime())
    monkeypatch.setattr("pulla.sessions.service.PERMISSION_TIMEOUT", .01)
    sid = svc.create("lee")["id"]
    svc.turn("lee", sid, "核对后再继续")
    detail = svc.get("lee", sid)
    message = detail["messages"][-1]["body"]
    assert message["status"] == "paused" and message["error_code"] == "confirmation_pending"
    assert "暂挂" in message["text"] and not detail["pending_permissions"]


def test_continue_with_required_field_preserves_origin(tmp_path):
    from pulla.templates.access import Access
    app = create_app(tmp_path, access=Access(frozenset({"it"})))
    c = TestClient(app, headers={"X-Pulla-Actor": "lee"})
    templates = app.state.templates
    tid = templates.create("it")["id"]
    templates.save_draft("it", tid, {"kind": "purchase", "title": "采购核对",
        "slots": [{"id": "report", "label": "清单", "description": "提交清单", "expected_files": ["list.md"]}],
        "routes": [{"id": "full", "steps": ["report"]}], "goals": {"full": "收到清单"},
        "opening_fields": [{"name": "po_id", "label": "采购单号", "required": True}]})
    templates.publish("it", tid, confirmed=True)
    pack = app.state.work.pack("purchase")
    oid = app.state.work.open("lee", pack.kind, "上一张单", {"goal": "full", "po_id": "PO1"}, approved_goal="full")["order_id"]
    sid = c.post("/api/sessions", json={}).json()["id"]
    card = c.post("/api/work/open/continue", json={"session_id": sid, "order_id": oid, "kind": pack.kind}).json()
    assert card["kind"] == pack.kind and card["continues"]["order_id"] == oid and "id" not in card
    detail = c.get("/api/sessions/" + sid).json()
    assert detail["work_card"] == card and not detail["work_id"]
    assert c.post("/api/work/open/preview", json={"session_id": sid, "kind": pack.kind, "intent": card["intent"]}).status_code == 400
    opened = c.post("/api/work/open/preview", json={"session_id": sid, "kind": card["kind"], "scope": {"po_id": "PO2"},
                    "intent": card["intent"], "continues": oid, "continues_kind": pack.kind}).json()
    child = c.post("/api/work/open", json={"session_id": sid, "card_id": opened["id"]}).json()
    assert child["continues"]["order_id"] == oid
