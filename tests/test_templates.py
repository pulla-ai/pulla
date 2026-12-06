"""Template store: drafts, immutable published versions, admin access, hot-plug."""

import pytest

from pulla.templates.access import Access, Forbidden
from pulla.templates.service import TemplateService
from pulla.work import Conflict, HandlerRegistry, Missing, Registry, WorkService
from pulla.work.pack import ActionResult


class _Capture:
    def capture(self, doc):
        return {"ok": True, "from": "ledger"}


class _Write:
    def prepare(self, doc, proposal):
        return {"comment": proposal.get("comment") or "写回"}

    def execute(self, doc, prepared, request):
        return ActionResult(status="done", request=request, data={"receipt": "R1", **prepared})

    def reconcile(self, doc, request):
        return ActionResult(status="done", request=request, data={"receipt": "R1"})


def handlers():
    registry = HandlerRegistry()
    registry.register_capture("finance.read_ledger", _Capture(), description="读财务台账")
    registry.register_action("finance.write_review", _Write(), description="写回复核结论")
    return registry


def ready_draft(with_write=True):
    slots = [
        {"id": "invoice", "label": "原始发票", "description": "能看清金额、税号、开票日期", "kind": "delivery", "expected_files": ["*.pdf"]},
        {"expected_files": ["receipt.json"],
            "id": "ledger",
            "label": "台账记录",
            "description": "工单从财务系统读出的对应台账条目",
            "kind": "capture",
            "handler": "finance.read_ledger",
        },
        {"id": "conclusion", "label": "复核结论", "description": "一致或不一致，以及差异项", "kind": "delivery", "expected_files": ["report.md"]},
    ]
    routes = [
        {"id": "report", "label": "只出报告", "steps": ["invoice", "ledger", "conclusion"], "confirm": ["conclusion"]}
    ]
    goals = {"conclusion": "交付复核结论"}
    if with_write:
        slots.append(
            {"expected_files": ["receipt.json"],
                "id": "write_back",
                "label": "写回财务系统",
                "description": "由工单把结论写回，并拿到系统回执",
                "kind": "action",
                "handler": "finance.write_review",
            }
        )
        routes.append(
            {
                "id": "write_back",
                "label": "写回",
                "steps": ["invoice", "ledger", "conclusion", "write_back"],
                "confirm": ["conclusion", "write_back"],
            }
        )
        goals["write_back"] = "结论已写回财务系统"
    return {
        "kind": "invoice_review",
        "title": "发票复核",
        "goals": goals,
        "slots": slots,
        "routes": routes,
        "select": [{"when": {"truthy": "write_back"}, "route": "write_back"}, {"route": "report"}],
        "sources": {"invoice": [{"turn": 1, "note": "管理员口述"}]},
    }


def service(tmp_path, admins=("admin",)):
    registry = Registry()
    access = Access(admins=frozenset(admins))
    work = WorkService(tmp_path / "work", registry)
    templates = TemplateService(
        tmp_path / "templates.sqlite",
        access=access,
        handlers=handlers(),
        registry=registry,
        work_service=work,
        reserved_kinds=frozenset({"issue_triage"}),
    )
    return templates, work, registry


def test_non_admin_is_refused(tmp_path):
    templates, _, _ = service(tmp_path)
    with pytest.raises(Forbidden):
        templates.list("bob")
    with pytest.raises(Forbidden):
        templates.create("bob")


def test_draft_cannot_be_used_to_open_a_work_order(tmp_path):
    templates, work, registry = service(tmp_path)
    created = templates.create("admin", title="发票复核")
    templates.save_draft("admin", created["id"], ready_draft())
    assert "invoice_review" not in registry
    with pytest.raises(Missing, match="没有这个工单模块"):
        work.open(
            "alice",
            "invoice_review",
            "复核一张发票",
            {"goal": "conclusion"},
            approved_goal="conclusion",
        )


def test_missing_handler_cannot_be_published(tmp_path):
    templates, _, _ = service(tmp_path)
    created = templates.create("admin")
    draft = ready_draft()
    draft["slots"][1]["handler"] = "finance.missing"
    templates.save_draft("admin", created["id"], draft)
    detail = templates.get("admin", created["id"])
    assert detail["ready"] is False
    assert any("还没有接入" in item["message"] for item in detail["issues"])
    with pytest.raises(Conflict, match="还不能发布"):
        templates.publish("admin", created["id"], confirmed=True)


def test_publish_requires_human_confirmation_and_is_immutable(tmp_path):
    templates, work, registry = service(tmp_path)
    created = templates.create("admin")
    templates.save_draft("admin", created["id"], ready_draft())
    with pytest.raises(Conflict, match="请在设计台确认发布"):
        templates.publish("admin", created["id"], confirmed=False)
    published = templates.publish("admin", created["id"], confirmed=True)
    assert published["ref"] == "invoice_review/1"
    assert "invoice_review" in registry
    pack = registry.get("invoice_review")
    assert pack.version == 1
    view = work.open(
        "alice",
        "invoice_review",
        "复核一张发票",
        {"goal": "conclusion"},
        approved_goal="conclusion",
        request_id="o1",
    )
    assert [s["id"] for s in view["steps"]] == ["invoice", "ledger", "conclusion"]
    assert view["steps"][1]["kind"] == "capture"
    work.put("alice", "invoice_review", view["order_id"], "invoice", data={"file": "发票.pdf"}, uploads={"发票.pdf": b"%PDF-1.4"})
    # Capture steps do not block manual delivery when expected files are present; only missing files are pulled back.
    with pytest.raises(ValueError, match="还没放"):
        work.put("alice", "invoice_review", view["order_id"], "ledger", data={"ok": True})
    work.put("alice", "invoice_review", view["order_id"], "ledger", uploads={"receipt.json": b'{"ok":true}'})
    # A second publish is a new immutable version; the open order stays on v1.
    draft = ready_draft()
    draft["title"] = "发票复核（修订）"
    draft["slots"].append(
        {"id": "note", "label": "补充说明", "description": "可选说明", "kind": "delivery", "expected_files": ["*.md"]}
    )
    draft["routes"][0]["steps"] = ["invoice", "ledger", "note", "conclusion"]
    templates.save_draft("admin", created["id"], draft)
    second = templates.publish("admin", created["id"], confirmed=True)
    assert second["ref"] == "invoice_review/2"
    current = work.open(
        "bob",
        "invoice_review",
        "新单走第二版",
        {"goal": "conclusion"},
        approved_goal="conclusion",
        request_id="o2",
    )
    assert [s["id"] for s in current["steps"]] == ["invoice", "ledger", "note", "conclusion"]
    old = work.read("alice", "invoice_review", view["order_id"])
    assert [s["id"] for s in old["steps"]] == ["invoice", "ledger", "conclusion"]
    versions = templates.versions("admin", created["id"])
    assert [item["ref"] for item in versions] == ["invoice_review/2", "invoice_review/1"]
    counts = {item["ref"]: item["order_count"] for item in versions}
    assert counts["invoice_review/1"] == 1
    assert counts["invoice_review/2"] == 1


def test_reserved_kind_cannot_be_published(tmp_path):
    templates, _, _ = service(tmp_path)
    created = templates.create("admin")
    draft = ready_draft()
    draft["kind"] = "issue_triage"
    templates.save_draft("admin", created["id"], draft)
    with pytest.raises(Conflict, match="内置示例"):
        templates.publish("admin", created["id"], confirmed=True)


def test_text_materials_are_archived_by_hash_and_images_are_rejected(tmp_path):
    templates, _, _ = service(tmp_path)
    created = templates.create("admin")
    first = templates.upload_material("admin", created["id"], "notes.txt", "工作记录：月底复核发票。".encode())
    again = templates.upload_material("admin", created["id"], "notes.txt", "工作记录：月底复核发票。".encode())
    assert first["sha256"] == again["sha256"]
    stored = templates.material("admin", created["id"], first["sha256"])
    assert "月底复核发票" in stored["text"]
    with pytest.raises(ValueError, match="文本"):
        templates.upload_material("admin", created["id"], "shot.png", b"\x89PNG\r\n\x1a\n" + b"\x00" * 16)
    with pytest.raises(Forbidden):
        templates.material("bob", created["id"], first["sha256"])


def test_draft_history_is_kept(tmp_path):
    templates, _, _ = service(tmp_path)
    created = templates.create("admin")
    templates.save_draft("admin", created["id"], {"title": "一", "kind": "invoice_review"})
    templates.save_draft("admin", created["id"], {"title": "二", "kind": "invoice_review"})
    detail = templates.get("admin", created["id"])
    assert detail["draft"]["body"]["title"] == "二"
    assert detail["draft"]["draft_no"] >= 3


def test_enabled_template_titles_are_unique_but_drafts_and_revisions_are_allowed(tmp_path):
    from pulla.packs.issue_triage import issue_triage_pack
    templates, _, registry = service(tmp_path)
    builtin = issue_triage_pack()
    registry.register(builtin)
    first = templates.create('admin')
    body = ready_draft()
    templates.save_draft('admin', first['id'], body)
    templates.publish('admin', first['id'], confirmed=True)
    templates.publish('admin', first['id'], confirmed=True)  # Same title, same template.
    second = templates.create('admin')
    body['kind'] = 'invoice_alternative'
    templates.save_draft('admin', second['id'], body)  # Duplicate drafts remain editable.
    with pytest.raises(Conflict, match='已有启用'):
        templates.publish('admin', second['id'], confirmed=True)
    body['title'] = builtin.title
    templates.save_draft('admin', second['id'], body)
    with pytest.raises(Conflict, match='已有启用'):
        templates.publish('admin', second['id'], confirmed=True)
    body['title'] = '发票复核'
    templates.save_draft('admin', second['id'], body)
    templates.disable('admin', first['id'])
    templates.publish('admin', second['id'], confirmed=True)
    with pytest.raises(Conflict, match='已有启用'):
        templates.enable('admin', first['id'])
    with templates.store.tx(False) as db:
        assert templates.store.get(db, first['id'])['status'] == 'disabled'
