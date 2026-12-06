"""Declarative packs load without executing declaration content and match handwritten Issue Triage."""

import json
from pathlib import Path

import pytest

from pulla.packs.issue_triage import DECLARATION_PATH, MemoryTicket, issue_triage_handlers, issue_triage_pack, issue_triage_pack_from_declaration
from pulla.work import Conflict, HandlerRegistry, Registry, WorkService, dump_declaration, load_pack
from pulla.work.declaration import structural_fingerprint


def _same_structure(left, right):
    assert structural_fingerprint(left) == structural_fingerprint(right)


def test_handwritten_issue_triage_matches_declaration_file():
    ticket = MemoryTicket()
    hand = issue_triage_pack(ticket)
    declared = issue_triage_pack_from_declaration(ticket)
    _same_structure(hand, declared)
    assert [s.id for s in declared.slots] == [s.id for s in hand.slots]
    assert [s.kind for s in declared.slots] == [s.kind for s in hand.slots]
    assert [s.handler for s in declared.slots] == [s.handler for s in hand.slots]
    assert [s.tool for s in declared.slots] == [s.tool for s in hand.slots]
    assert [(r.id, r.steps, r.confirm) for r in declared.routes] == [
        (r.id, r.steps, r.confirm) for r in hand.routes
    ]
    assert declared.goals == hand.goals
    assert declared.route_labels == hand.route_labels
    assert set(declared.captures) == set(hand.captures) == {"snapshot", "verified"}
    assert set(declared.actions) == set(hand.actions) == {"writeback"}


def test_declared_issue_triage_opens_the_same_lines_as_the_handwritten_pack(tmp_path):
    ticket = MemoryTicket()
    ticket.ensure("INC-1", summary="客户问题")
    hand_svc = WorkService(tmp_path / "hand", Registry([issue_triage_pack(ticket)]))
    declared_svc = WorkService(tmp_path / "decl", Registry([issue_triage_pack_from_declaration(ticket)]))
    scope = {"goal": "verified", "ticket_id": "INC-1", "with_fix": True}
    hand = hand_svc.open("alice", "issue_triage", "处理反馈", scope, approved_goal="verified", request_id="h")
    declared = declared_svc.open(
        "alice", "issue_triage", "处理反馈", scope, approved_goal="verified", request_id="d"
    )
    assert [s["id"] for s in hand["steps"]] == [s["id"] for s in declared["steps"]]
    local_hand = hand_svc.open(
        "alice",
        "issue_triage",
        "只调查",
        {"goal": "report"},
        approved_goal="report",
        request_id="lh",
    )
    local_declared = declared_svc.open(
        "alice",
        "issue_triage",
        "只调查",
        {"goal": "report"},
        approved_goal="report",
        request_id="ld",
    )
    assert [s["id"] for s in local_hand["steps"]] == ["evidence", "report"]
    assert [s["id"] for s in local_declared["steps"]] == ["evidence", "report"]
    assert local_declared["steps"][1]["needs_confirm"] is True


def test_declaration_file_is_json_and_mentions_handlers_by_name_only():
    raw = DECLARATION_PATH.read_text(encoding="utf-8")
    data = json.loads(raw)
    assert data["kind"] == "issue_triage"
    assert data["hooks"]["normalize"] == "issue_triage.normalize"
    text = raw.lower()
    for needle in ("def ", "lambda ", "__import__", "exec(", "eval("):
        assert needle not in text


def test_declaration_does_not_execute_embedded_strings():
    registry = HandlerRegistry()
    # A hostile string must stay a label, not be evaluated.
    pack = load_pack(
        {
            "kind": "safe",
            "title": "__import__('os').system('true')",
            "goals": {"only": "完成"},
            "slots": [
                {"expected_files": ["report"],
                    "id": "only",
                    "label": "唯一槽",
                    "description": "exec('raise Exception')",
                    "kind": "delivery",
                }
            ],
            "routes": [{"id": "default", "label": "默认", "steps": ["only"]}],
        },
        handlers=registry,
    )
    assert pack.title.startswith("__import__")
    assert "exec(" in pack.slot("only").description


def test_select_must_be_declarative_rules_not_code():
    with pytest.raises(ValueError, match="声明式"):
        load_pack(
            {
                "kind": "safe",
                "title": "示例",
                "goals": {"only": "完成"},
                "slots": [{"expected_files": ["report"], "id": "only", "label": "槽", "description": "说明", "kind": "delivery"}],
                "routes": [{"id": "default", "label": "默认", "steps": ["only"]}],
                "select": "lambda scope: 'default'",
            }
        )


def test_declarative_select_and_available_when():
    pack = load_pack(
        {
            "kind": "invoice_review",
            "title": "发票复核",
            "goals": {"report": "交付复核结论", "write_back": "结论已写回"},
            "slots": [
                {"expected_files": ["report"], "id": "invoice", "label": "原始发票", "description": "能看清金额", "kind": "delivery"},
                {"expected_files": ["report"], "id": "conclusion", "label": "复核结论", "description": "一致或不一致", "kind": "delivery"},
            ],
            "routes": [
                {
                    "id": "report",
                    "label": "只出报告",
                    "steps": ["invoice", "conclusion"],
                    "confirm": ["conclusion"],
                    "available_when": {"falsy": "write_back"},
                },
                {
                    "id": "write_back",
                    "label": "写回",
                    "steps": ["invoice", "conclusion"],
                    "confirm": ["conclusion"],
                    "available_when": {"truthy": "write_back"},
                },
            ],
            "select": [
                {"when": {"truthy": "write_back"}, "route": "write_back"},
                {"route": "report"},
            ],
        }
    )
    assert [r.id for r in pack.routes_for({})] == ["report"]
    assert [r.id for r in pack.routes_for({"write_back": True})] == ["write_back"]
    assert pack.variant({"write_back": True, "goal": "conclusion"}) == "write_back"
    assert pack.variant({"goal": "conclusion"}) == "report"
    steps, confirm, _ = pack.path({"goal": "conclusion"})
    assert steps == ["invoice", "conclusion"]
    assert confirm == {"conclusion"}


def test_missing_handler_blocks_loading_when_required():
    with pytest.raises(ValueError, match="缺少处理器"):
        load_pack(
            {
                "kind": "invoice_review",
                "title": "发票复核",
                "goals": {"ledger": "台账"},
                "slots": [
                    {"expected_files": ["receipt.json"],
                        "id": "ledger",
                        "label": "台账记录",
                        "description": "从财务系统读出台账",
                        "kind": "capture",
                        "handler": "finance.read_ledger",
                    }
                ],
                "routes": [{"id": "default", "label": "默认", "steps": ["ledger"]}],
            },
            handlers=HandlerRegistry(),
        )
    pack = load_pack(
        {
            "kind": "invoice_review",
            "title": "发票复核",
            "goals": {"ledger": "台账"},
            "slots": [
                {"expected_files": ["receipt.json"],
                    "id": "ledger",
                    "label": "台账记录",
                    "description": "从财务系统读出台账",
                    "kind": "capture",
                    "handler": "finance.read_ledger",
                }
            ],
            "routes": [{"id": "default", "label": "默认", "steps": ["ledger"]}],
        },
        handlers=HandlerRegistry(),
        require_handlers=False,
    )
    assert pack.captures == {}


def test_yaml_declaration_roundtrip_when_pyyaml_is_installed():
    yaml = pytest.importorskip("yaml")
    hand = issue_triage_pack()
    from pulla.work.declaration import parse_declaration_text

    yaml_path = Path(DECLARATION_PATH).with_suffix(".yaml")
    data = parse_declaration_text(yaml_path.read_text(encoding="utf-8"), format="yaml")
    declared = load_pack(data, handlers=issue_triage_handlers())
    _same_structure(hand, declared)
    dumped = yaml.safe_dump(dump_declaration(declared), allow_unicode=True)
    again = load_pack(yaml.safe_load(dumped), handlers=issue_triage_handlers(), require_handlers=True)
    _same_structure(declared, again)
