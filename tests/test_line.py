"""The line is the whole rule: earlier steps first, a change clears what follows."""

import pytest

from pulla.work import line as ln

LINE = ["brief", "accept", "scripts", "publish", "release", "hive"]
LABELS = dict(
    brief="委托", accept="样本认可", scripts="脚本", publish="预发布", release="正式上线", hive="Hive 表"
)


def order():
    return ln.new_order(LINE, {"brief", "accept"}, {"publish", "release", "hive"})


def done(doc, *steps):
    for step in steps:
        if step in doc["actions"]:
            ln.begin(doc, LABELS, step, "req-" + step)
            ln.finish(doc, LABELS, step, {"data": step})
            continue
        ln.put(doc, LABELS, step, {"data": step})
        if step in doc["needs_confirm"]:
            ln.confirm(doc, LABELS, step, "alice")


def test_nothing_is_accepted_before_the_brief():
    doc = order()
    with pytest.raises(ln.Blocked, match="先办「委托」"):
        ln.put(doc, LABELS, "scripts", {"data": 1})
    assert ln.states(doc)["brief"] == ln.TODO
    assert set(ln.states(doc).values()) == {ln.TODO, ln.GREY}


def test_an_unconfirmed_brief_still_blocks_everything_after_it():
    doc = order()
    ln.put(doc, LABELS, "brief", {"data": "要采百度热搜"})
    assert ln.states(doc)["brief"] == ln.TODO
    with pytest.raises(ln.Blocked, match="等你在确认卡上核对"):
        ln.put(doc, LABELS, "accept", {"data": 1})


def test_the_sample_comes_before_the_scripts():
    doc = order()
    done(doc, "brief")
    with pytest.raises(ln.Blocked, match="先办「样本认可」"):
        ln.put(doc, LABELS, "scripts", {"data": 1})
    done(doc, "accept", "scripts")
    assert ln.states(doc) == dict(
        brief="done", accept="done", scripts="done", publish="todo", release="grey", hive="grey"
    )


def test_changing_the_scripts_clears_what_follows_but_keeps_brief_and_sample():
    doc = order()
    done(doc, "brief", "accept", "scripts", "publish", "release")
    with pytest.raises(ln.Conflict, match="预发布"):
        ln.put(doc, LABELS, "scripts", {"data": "fixed"})
    assert ln.states(doc)["release"] == ln.DONE
    assert doc["slots"]["scripts"]["data"] == "scripts"


def test_changing_the_sample_clears_the_scripts_too():
    doc = order()
    done(doc, "brief", "accept", "scripts")
    assert ln.put(doc, LABELS, "accept", {"data": "新样本"}) == ["scripts"]
    assert ln.states(doc)["accept"] == ln.TODO


def test_putting_identical_content_clears_nothing_and_keeps_the_confirmation():
    doc = order()
    done(doc, "brief", "accept", "scripts")
    assert ln.put(doc, LABELS, "accept", {"data": "accept"}) == []
    assert ln.states(doc)["accept"] == ln.DONE


def test_changing_the_brief_clears_everything_after_it():
    doc = order()
    done(doc, "brief", "accept", "scripts")
    ln.put(doc, LABELS, "brief", {"data": "新需求"})
    assert ln.states(doc)["brief"] == ln.TODO
    assert ln.states(doc)["accept"] == ln.GREY


def test_redo_removes_the_step_and_what_follows():
    doc = order()
    done(doc, "brief", "accept", "scripts")
    assert ln.redo(doc, LABELS, "accept") == ["accept", "scripts"]
    assert ln.states(doc)["accept"] == ln.TODO


def test_a_step_that_needs_no_confirmation_cannot_be_confirmed():
    doc = order()
    done(doc, "brief", "accept")
    ln.put(doc, LABELS, "scripts", {"data": 1})
    with pytest.raises(ln.Blocked, match="不需要确认"):
        ln.confirm(doc, LABELS, "scripts", "alice")


def test_an_action_without_an_answer_freezes_the_whole_order():
    doc = order()
    done(doc, "brief", "accept", "scripts")
    ln.begin(doc, LABELS, "publish", "req-1")
    for attempt in (
        lambda: ln.put(doc, LABELS, "scripts", {"data": "改"}),
        lambda: ln.put(doc, LABELS, "brief", {"data": "改"}),
        lambda: ln.confirm(doc, LABELS, "accept", "alice"),
        lambda: ln.begin(doc, LABELS, "publish", "req-2"),
        lambda: ln.redo(doc, LABELS, "scripts"),
        lambda: ln.redo(doc, LABELS, "publish"),
    ):
        with pytest.raises(ln.Frozen, match="结果未知"):
            attempt()
    assert doc["slots"].keys() == {"brief", "accept", "scripts"}  # nothing moved on its own
    # Closing the pending step moves it off the line and archives req-1 into unresolved_receipts.
    ln.close_step(doc, LABELS, "publish")
    assert doc["pending"] is None
    assert any(u["request"] == "req-1" and u["status"] == "unresolved" for u in doc["unresolved_receipts"])
    # Restoring the step while req-1 is still unresolved MUST be refused.
    with pytest.raises(ln.Frozen, match="未决外部请求"):
        ln.restore_step(doc, LABELS, "publish")


def test_redoing_the_waiting_step_unfreezes_and_keeps_the_request_in_history():
    """Thermodynamic irreversibility: redo is refused while pending; closing archives to unresolved_receipts."""
    doc = order()
    done(doc, "brief", "accept", "scripts")
    ln.begin(doc, LABELS, "publish", "req-1")
    with pytest.raises(ln.Frozen, match="不能直接重做并重发"):
        ln.redo(doc, LABELS, "publish")
    ln.close_step(doc, LABELS, "publish")
    assert doc["pending"] is None
    assert any(h.get("closed") == "req-1" for h in doc["history"])
    assert any(u["request"] == "req-1" and u["status"] == "unresolved" for u in doc["unresolved_receipts"])
    ln.put(doc, LABELS, "scripts", {"data": "改脚本"})  # upstream on remaining line is editable again


def test_an_answer_becomes_the_step_content_and_the_line_moves_on():
    doc = order()
    done(doc, "brief", "accept", "scripts")
    ln.begin(doc, LABELS, "publish", "req-1")
    ln.finish(doc, LABELS, "publish", {"data": {"definition_id": 1}})
    assert ln.states(doc)["publish"] == ln.DONE and ln.states(doc)["release"] == ln.TODO
    assert doc["pending"] is None


def test_only_outside_actions_can_wait_for_an_answer():
    doc = order()
    done(doc, "brief", "accept")
    with pytest.raises(ln.Blocked, match="不是对外动作"):
        ln.begin(doc, LABELS, "scripts", "req")


def test_the_785c0159_story():
    """点亮 Hive 表运行不亮、降范围被拒、预发布失败——这些在直线上都不存在。"""
    doc = order()
    done(doc, "brief", "accept", "scripts", "publish")
    with pytest.raises(ln.Blocked, match="先办「正式上线」"):
        ln.begin(doc, LABELS, "hive", "req")
    done(doc, "release", "hive")
    assert set(ln.states(doc).values()) == {ln.DONE}
    with pytest.raises(ln.Conflict, match="新建后续工单"):
        ln.put(doc, LABELS, "scripts", {"data": "报错了，改代码"})
    assert set(ln.states(doc).values()) == {ln.DONE}


def test_redo_is_allowed_while_frozen_and_closes_the_waiting_action_with_it():
    """Thermodynamic irreversibility: redo is blocked while pending; only reconcile/close/manual resolve can exit."""
    doc = order()
    done(doc, "brief", "accept", "scripts")
    ln.begin(doc, LABELS, "publish", "req-1")
    with pytest.raises(ln.Frozen, match="不能直接重做并重发"):
        ln.redo(doc, LABELS, "accept")
    assert doc["pending"]["request"] == "req-1"


def test_closing_a_step_shortens_the_line_and_the_rest_being_done_makes_the_order_done():
    doc = order()
    done(doc, "brief", "accept", "scripts", "publish")
    assert ln.current(doc) == "release"
    left = ln.close_step(doc, LABELS, "release")
    assert left == ["release", "hive"]
    assert doc["line"] == ["brief", "accept", "scripts", "publish"]
    assert ln.current(doc) is None  # everything left on the line is done


def test_closing_an_upstream_step_greys_nothing_it_removes_the_downstream_from_the_line():
    doc = order()
    done(doc, "brief", "accept", "scripts", "publish")
    ln.close_step(doc, LABELS, "scripts")
    assert doc["line"] == ["brief", "accept"] and ln.current(doc) is None
    # what was removed is kept, not lost
    assert {h["step"] for h in doc["history"] if "value" in h} == {"scripts", "publish"}


def test_closing_a_step_closes_an_unanswered_action_that_sat_on_it():
    doc = order()
    done(doc, "brief", "accept", "scripts")
    ln.begin(doc, LABELS, "publish", "req-1")
    ln.close_step(doc, LABELS, "publish")
    assert doc["pending"] is None
    assert any(h.get("closed") == "req-1" for h in doc["history"])


def test_closing_works_on_a_step_that_was_never_done_and_even_the_first_one():
    doc = order()
    ln.close_step(doc, LABELS, "brief")
    assert doc["line"] == [] and ln.current(doc) is None


def test_a_closed_step_can_be_put_back_and_it_comes_back_as_todo_with_what_was_before_it():
    doc = order()
    done(doc, "brief", "accept", "scripts", "publish")
    ln.close_step(doc, LABELS, "accept")
    assert doc["line"] == ["brief"]
    back = ln.restore_step(doc, LABELS, "scripts")
    assert back == ["accept", "scripts"]
    assert doc["line"] == ["brief", "accept", "scripts"]
    assert ln.states(doc)["accept"] == ln.TODO and ln.states(doc)["scripts"] == ln.GREY
    with pytest.raises(ln.Blocked, match="已经在线上"):
        ln.restore_step(doc, LABELS, "scripts")


def test_you_can_still_change_a_step_on_a_shortened_line():
    doc = order()
    done(doc, "brief", "accept", "scripts", "publish")
    ln.close_step(doc, LABELS, "publish")
    assert ln.put(doc, LABELS, "scripts", {"data": "改了"}) == []  # nothing after it any more
    assert ln.current(doc) is None


def test_an_order_saved_before_the_plan_was_stored_still_works():
    """Orders opened by the previous version have no `plan`. They must still be readable."""
    doc = order()
    doc.pop("plan")
    done(doc, "brief", "accept", "scripts")
    assert ln.states(doc)["scripts"] == ln.DONE
    left = ln.close_step(doc, LABELS, "scripts")
    assert left == ["scripts", "publish", "release", "hive"]
    # what it was opened to is all it can come back to; nothing is lost
    assert ln.restore_step(doc, LABELS, "scripts") == ["scripts"]
