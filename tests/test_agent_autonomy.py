"""Checks of the actual turn boundary, with no model or production service required."""
from concurrent.futures import ThreadPoolExecutor
import time

import pytest

from pulla.harness.prompts import RESULT_DISCIPLINE
from pulla.harness.runtime import PermissionRefusal
from pulla.server.app import create_app
from pulla.work.errors import Missing
from pulla.work.process import process_page


def test_verification_reaches_chat_and_unbound_jobs(tmp_path, monkeypatch):
    svc = create_app(tmp_path, model=object()).state.harness.sessions
    seen = []

    class Runtime:
        name = "test"
        def run(self, request, controller):
            seen.append((request.non_interactive, request.system_prompt.count(RESULT_DISCIPLINE)))
            return {"status": "done", "text": "库存待查", "tool_trace": []}

    monkeypatch.setattr(svc, "_runtime", lambda *_: Runtime())
    svc.turn("lee", svc.create("lee")["id"], "整理材料")
    sid, text = svc.run_job("lee", prompt="查明库存")
    assert seen == [(False, 1), (True, 1)]
    assert text == "库存待查"
    assert any(item["session_id"] == sid and text in item["body"]
               for item in svc.notifications("lee")["items"])


def test_permission_redirect_is_one_denial_not_a_new_turn(tmp_path, monkeypatch):
    svc = create_app(tmp_path, model=object()).state.harness.sessions
    sid = svc.create("lee")["id"]
    answers = []

    class Runtime:
        name = "test"
        def run(self, request, controller):
            answers.append(controller.decide("perm", "Bash", {"command": "ls"}))
            return {"status": "done", "text": "已改用现有资料", "tool_trace": []}

    monkeypatch.setattr(svc, "_runtime", lambda *_: Runtime())
    monkeypatch.setattr("pulla.sessions.service.PERMISSION_TIMEOUT", 3)
    instruction = "不要执行，改用现有资料"
    with ThreadPoolExecutor(max_workers=1) as pool:
        turn = pool.submit(svc.turn, "lee", sid, "看看还有什么")
        while not turn.done() and "perm" not in svc._permission_events:
            time.sleep(.01)
        svc.resolve_permission("lee", sid, "perm", "deny", free_text=instruction)
        turn.result(timeout=5)
    assert answers == [PermissionRefusal(instruction)]
    with pytest.raises(Missing):
        svc.resolve_permission("lee", sid, "perm", "allow")
    messages = svc.store.get("lee", sid)["messages"]
    assert [m["body"]["text"] for m in messages if m["role"] == "user"] == ["看看还有什么", instruction]


def test_long_history_can_be_read_in_full_without_selecting_a_best_excerpt():
    share = dict(order_id="a", kind="t", title="示例", subject="示例", intent="查", template_version=1,
                 revision=1, steps=[])
    text = "多次尝试后" * 9000 + "最后一条信息"
    dialogue = {"items": [{"role": "assistant", "text": text}], "archived": True}
    parts, offset = [], 0
    while offset is not None:
        page = process_page(share, dialogue, [], offset=offset, limit=50)
        parts.extend(row["text"] for row in page["items"])
        offset = page["next_offset"]
    assert len(parts) > 1 and "".join(parts) == text
    assert page["tool_records"] == "unavailable"
    assert 0 < page["previous_offset"] < page["offset"]


def test_stop_keeps_completed_calls_without_assuming_an_outcome_for_inflight(tmp_path):
    svc = create_app(tmp_path, model=object()).state.harness.sessions
    sid = svc.create("lee")["id"]
    svc.store.record_turn("lee", sid, "t")
    args = dict(name="CaptureWorkSlot", order_id="a", started_at="2026-01-01", arguments={"step": "read"})
    svc.store.append_event("t", "tool", dict(args, phase="start", index=0))
    svc.store.append_event("t", "tool", dict(phase="end", index=0, ok=False, error="参数缺失"))
    svc.store.append_event("t", "tool", dict(args, phase="start", index=1))
    svc.store.finish_turn("t", "stopped", {"text": ""}, preserve_stream=True)
    item = svc.store.get("lee", sid)
    trace = [m for m in svc._sanitize_dialogue(item, order_id="a") if m["role"] == "tool"]
    assert len(trace) == 1 and trace[0]["text"] == "参数缺失" and not trace[0]["ok"]
    assert not any(m["role"] == "tool" for m in svc._sanitize_dialogue(item, order_id="b"))
