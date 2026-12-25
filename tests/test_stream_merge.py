"""Delta and snapshot are protocol events, never guesses based on the prose."""

import pytest

from pulla.execution import ToolFailure
from pulla.sdkhost.runtime import _consume
from pulla.sdkhost.tools import _as_result


def play(messages):
    parts, events, state = [], [], {}
    for message in messages:
        _consume(message, parts, [], lambda name, **data: events.append((name, data)), None, state)
    return state["visible"], parts, events


def delta(text, index=0):
    return {"type": "stream_event", "event": {
        "type": "content_block_delta", "index": index, "delta": {"type": "text_delta", "text": text},
    }}


def snapshot(*texts):
    return {"type": "assistant", "content": [{"type": "text", "text": t} for t in texts]}


@pytest.mark.parametrize("chunks", [
    ["合计 10", "0 元"], ["0", "0", "0"], ["第一项", "第一项"], ["你好", "你好！"],
    ["比如：", "比如：资料"], ["收据 1001", "1001"], ["🙂", "🙂"],
])
def test_all_delta_characters_survive_even_before_a_snapshot(chunks):
    visible, parts, events = play(map(delta, chunks))
    assert visible == "".join(chunks)
    assert not parts
    assert all(kind == "text_delta" for kind, data in events)
    assert "".join(data["text"] for _, data in events) == visible


def test_complete_blocks_replace_their_streamed_text_and_can_repeat():
    visible, parts, events = play([
        delta("合计 10"), delta("0 元"), delta("第二项", 2),
        snapshot("合计 100 元", "第二项已核对"), snapshot("第二项已核对"),
    ])
    assert parts == ["合计 100 元", "第二项已核对", "第二项已核对"]
    assert visible == "\n\n".join(parts)


def test_shorter_complete_block_replaces_only_its_own_text():
    visible, parts, events = play([snapshot("OK, 已付款。"), delta("暂定 1000"), snapshot("100")])
    assert visible == "OK, 已付款。\n\n100"
    assert events[-1] == ("text", {"text": visible})


@pytest.mark.parametrize("failure", [False, True])
def test_trace_uses_the_protocol_flag_not_supplier_keys(failure):
    data = {"rejected": True, "error": "未付款", "ok": False, "status": "failed"}
    result = _as_result(ToolFailure(data) if failure else data)
    trace = [{"_id": "call", "name": "mcp__vendor__check"}]
    _consume({"type": "user", "content": [{"type": "tool_result", "tool_use_id": "call", **result}]},
             [], trace, lambda *args, **kwargs: None, None)
    assert trace[0]["ok"] is (not failure)


def test_message_start_resets_indexes_without_losing_incomplete_text():
    start = {"type": "stream_event", "event": {"type": "message_start"}}
    visible, parts, _ = play([start, delta("已付 100"), start, delta("尚欠 0"), snapshot("尚欠 0")])
    assert visible == "已付 100\n\n尚欠 0"
    assert parts == ["已付 100", "尚欠 0"]


def test_no_business_failure_inferred_from_runtime_text_or_nested_image_fields():
    from pulla.harness.failures import classify
    from pulla.harness.sanitize import sanitize_tool_result
    from pulla.sdkhost.runtime import _summarize_tool_output

    assert classify("file does not exist") == "internal"
    assert classify({"status_code": 401, "message": "timeout"}) == "auth"
    data = {"raw_body": {"type": "image", "data": "original"}}
    assert sanitize_tool_result(data) == data
    assert _summarize_tool_output("TestConnectorCapability", {"ok": True, "http_status": 403}) == "已收到返回 · HTTP 403"
