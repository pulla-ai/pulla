"""Template assistant sessions cannot publish, open work, or run sealed capabilities."""

import pytest

from pulla.harness.adapter import TOOL_SPECS
from pulla.harness.session import ModelTurn, ScriptedModel, ToolCall, ToolDenied
from pulla.harness.template_assistant import (
    SEALED_OR_FORBIDDEN_TOOLS,
    TEMPLATE_TOOLS,
    after_template_compaction,
    bind_session,
    template_profile,
)
from pulla.templates.access import Access
from pulla.templates.service import TemplateService
from pulla.work import HandlerRegistry, Registry, WorkService
from pulla.work.pack import ActionResult


class _Write:
    def prepare(self, doc, proposal):
        raise AssertionError("sealed action must not run")

    def execute(self, doc, prepared, request):
        raise AssertionError("sealed action must not run")

    def reconcile(self, doc, request):
        raise AssertionError("sealed action must not run")


def _setup(tmp_path):
    handlers = HandlerRegistry()
    handlers.register_action("finance.write_review", _Write(), description="写回")
    registry = Registry()
    work = WorkService(tmp_path / "work", registry)
    templates = TemplateService(
        tmp_path / "templates.sqlite",
        access=Access(admins=frozenset({"admin"})),
        handlers=handlers,
        registry=registry,
        work_service=work,
    )
    created = templates.create("admin", title="发票复核")
    return templates, work, created["id"]


def test_profile_does_not_include_work_or_publish_or_handler_tools():
    profile = template_profile()
    assert profile.allowed_tools == TEMPLATE_TOOLS
    assert profile.allowed_tools.isdisjoint(TOOL_SPECS)
    assert profile.allowed_tools.isdisjoint(SEALED_OR_FORBIDDEN_TOOLS)
    assert "PublishTemplate" not in profile.allowed_tools
    assert "finance.write_review" not in profile.allowed_tools


def test_session_refuses_publish_and_does_not_publish(tmp_path):
    templates, _, template_id = _setup(tmp_path)
    model = ScriptedModel(
        [
            ModelTurn(tool_calls=[ToolCall("PublishTemplate", {"confirmed": True})]),
            ModelTurn(text="我不能自己发布。"),
        ]
    )
    session = bind_session(templates, template_id, "admin", model=model)
    result = session.turn("请直接发布")
    denied = [item for item in result["tool_trace"] if item["name"] == "PublishTemplate"]
    assert denied and denied[0]["ok"] is False
    detail = templates.get("admin", template_id)
    assert detail["status"] == "draft"
    assert detail["current_version"] is None


def test_session_refuses_work_order_tools_and_sealed_handlers(tmp_path):
    templates, work, template_id = _setup(tmp_path)
    model = ScriptedModel(
        [
            ModelTurn(
                tool_calls=[
                    ToolCall("OpenWork", {"kind": "invoice_review", "intent": "开单"}),
                    ToolCall("PutWorkSlot", {"slot": "invoice"}),
                    ToolCall("finance.write_review", {"comment": "不该执行"}),
                    ToolCall("ExecuteHandler", {"name": "finance.write_review"}),
                ]
            ),
            ModelTurn(text="这些能力不属于我。"),
        ]
    )
    session = bind_session(templates, template_id, "admin", model=model)
    result = session.turn("帮我开单并写回")
    names = {item["name"] for item in result["tool_trace"]}
    assert names == {"OpenWork", "PutWorkSlot", "finance.write_review", "ExecuteHandler"}
    assert all(item["ok"] is False for item in result["tool_trace"])
    for name in ("OpenWork", "PutWorkSlot", "finance.write_review"):
        with pytest.raises(ToolDenied):
            session.invoke(name, {})
    assert work.registry.kinds() == []


def test_session_can_update_a_draft_and_list_handlers(tmp_path):
    templates, _, template_id = _setup(tmp_path)
    model = ScriptedModel(
        [
            ModelTurn(tool_calls=[ToolCall("ListHandlers", {})]),
            ModelTurn(
                tool_calls=[
                    ToolCall(
                        "UpdateTemplateDraft",
                        {
                            "kind": "invoice_review",
                            "title": "发票复核",
                            "slots": [
                                {
                                    "id": "invoice",
                                    "label": "原始发票",
                                    "description": "能看清金额",
                                    "kind": "delivery",
                                }
                            ],
                            "routes": [],
                            "goals": {},
                        },
                    )
                ]
            ),
            ModelTurn(text="先确认结束时必定留下原始发票。还没有路线。"),
        ]
    )
    session = bind_session(templates, template_id, "admin", model=model)
    result = session.turn("我们做发票复核，结束时要留下原始发票。")
    assert result["tool_trace"][0]["ok"] is True
    names = [item["name"] for item in result["tool_trace"][0]["output"]["handlers"]]
    assert "finance.write_review" in names
    detail = templates.get("admin", template_id)
    assert detail["draft"]["body"]["kind"] == "invoice_review"
    assert detail["draft"]["body"]["slots"][0]["id"] == "invoice"
    pulled = after_template_compaction(templates, "admin", template_id)
    assert "还缺" in pulled["attention"]


def test_direct_invoke_cannot_publish_via_draft_fields(tmp_path):
    templates, _, template_id = _setup(tmp_path)
    session = bind_session(templates, template_id, "admin")
    with pytest.raises(ToolDenied, match="不能发布"):
        session.invoke("UpdateTemplateDraft", {"draft": {"title": "x"}, "status": "published"})
