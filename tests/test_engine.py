"""Persistent engine: opening, delivery, confirmation, freeze, snapshots, hot-plug."""

import pytest

from pulla.work import (
    BusinessPack,
    Conflict,
    Missing,
    OpeningConfirmationRequired,
    Registry,
    Route,
    SlotSpec,
    WorkService,
)


def toy_pack():
    return BusinessPack(
        kind="toy",
        title="示例办理",
        slots=(
            SlotSpec("brief", "委托", "请说明要办的事。", kind="delivery", expected_files=("*.md",)),
            SlotSpec("accept", "样本认可", "请放入样本。", kind="delivery", expected_files=("*.txt",)),
            SlotSpec("scripts", "脚本", "请放入脚本。", kind="delivery", expected_files=("*.py",)),
        ),
        routes=(Route("default", "默认", ("brief", "accept", "scripts"), confirm=frozenset({"brief", "accept"})),),
        goals={"scripts": "完成脚本", "accept": "样本认可", "brief": "只留委托"},
    )


def service(tmp_path, pack=None):
    pack = pack or toy_pack()
    return WorkService(tmp_path, Registry([pack])), pack


def open_order(svc, goal="scripts", **scope):
    scope = {"goal": goal, **scope}
    return svc.open("alice", "toy", "要采一份公开数据", scope, approved_goal=goal, request_id="req-1")


def test_opening_is_a_human_decision(tmp_path):
    svc, _ = service(tmp_path)
    with pytest.raises(OpeningConfirmationRequired):
        svc.open("alice", "toy", "intent", {"goal": "scripts"}, approved_goal=None)
    preview = svc.preview_opening("toy", "intent", {"goal": "scripts"})
    assert preview["choices"][0]["value"] in {"scripts", "accept", "brief"}
    view = open_order(svc)
    assert view["steps"][0]["state"] == "todo"
    assert [s["id"] for s in view["steps"]] == ["brief", "accept", "scripts"]


def test_same_request_is_idempotent(tmp_path):
    svc, _ = service(tmp_path)
    first = open_order(svc)
    again = open_order(svc)
    assert first["order_id"] == again["order_id"]
    assert again["revision"] == first["revision"]


def test_put_confirm_and_changing_upstream_clears_the_rest(tmp_path):
    svc, _ = service(tmp_path)
    view = open_order(svc)
    oid = view["order_id"]
    with pytest.raises(Conflict, match="先办「委托」"):
        svc.put("alice", "toy", oid, "scripts", data={"body": "too soon"})
    svc.put("alice", "toy", oid, "brief", data={"body": "要采公开数据"}, uploads={"brief.md": b"# brief"})
    assert svc.read("alice", "toy", oid)["steps"][0]["state"] == "todo"
    confirmed = svc.confirm("alice", "toy", oid, "brief", revision=svc.read("alice", "toy", oid)["revision"])
    assert confirmed["steps"][0]["state"] == "done"
    svc.put("alice", "toy", oid, "accept", data={"body": "样本"}, uploads={"sample.txt": b"hello"})
    svc.confirm("alice", "toy", oid, "accept", revision=svc.read("alice", "toy", oid)["revision"])
    svc.put("alice", "toy", oid, "scripts", data={"body": "v1"}, uploads={"run.py": b"print(1)"})
    assert svc.read("alice", "toy", oid)["goal_met"]
    changed = svc.put("alice", "toy", oid, "brief", data={"body": "改了需求"}, uploads={"brief_v2.md": b"# v2"})
    assert changed["cleared"] == ["accept", "scripts"]
    assert changed["states"]["brief"] == "todo"
    # Previous content is still in the history; artifacts stay.
    events = svc.history("alice", "toy", oid)
    assert any(e["action"] == "slot_changed" and e.get("cleared") == ["accept", "scripts"] for e in events)
    assert svc.read("alice", "toy", oid)["revision"] >= 2


def test_artifact_is_addressed_by_sha_and_survives_a_cleared_step(tmp_path):
    svc, _ = service(tmp_path)
    oid = open_order(svc, goal="accept")["order_id"]
    result = svc.put("alice", "toy", oid, "brief", uploads={"note.md": b"keep-me"})
    assert result["states"]["brief"] == "todo"
    view = svc.read("alice", "toy", oid)
    sha = view["steps"][0]["files"][0]["sha256"]
    assert svc.get_artifact("alice", "toy", oid, sha) == b"keep-me"
    svc.confirm("alice", "toy", oid, "brief", revision=view["revision"])
    # Closing the later step does not drop the archived bytes.
    assert svc.get_artifact("alice", "toy", oid, sha) == b"keep-me"


def test_unknown_pack_or_foreign_order_is_missing(tmp_path):
    svc, _ = service(tmp_path)
    with pytest.raises(Missing):
        svc.template("nope")
    oid = open_order(svc)["order_id"]
    with pytest.raises(Missing):
        svc.read("bob", "toy", oid)


def test_a_second_pack_can_be_hot_plugged(tmp_path):
    svc, _ = service(tmp_path)
    other = BusinessPack(
        kind="other",
        title="另一包",
        slots=(SlotSpec("only", "唯一槽", "放内容即可。", expected_files=("out.txt",)),),
        routes=(Route("default", "默认", ("only",)),),
        goals={"only": "完成"},
    )
    svc.registry.register(other)
    view = svc.open("alice", "other", "另一件事", {"goal": "only"}, approved_goal="only")
    assert view["kind"] == "other"
    svc.put("alice", "other", view["order_id"], "only", data={"ok": True}, uploads={"out.txt": b"ok"})
    assert svc.read("alice", "other", view["order_id"])["goal_met"]
    # The toy pack is unaffected.
    toy = open_order(svc)
    assert toy["kind"] == "toy" and not toy["goal_met"]
