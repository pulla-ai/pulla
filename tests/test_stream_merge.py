
"""Visible stream text must stay a prefix of the final reply."""

from pulla.harness.stream import merge_text_delta


def play(chunks):
    visible = ""
    prefixes = []
    for chunk in chunks:
        visible = merge_text_delta(visible, chunk)
        prefixes.append(visible)
    return visible, prefixes


def test_increments_append():
    final, prefixes = play(["你好！有什么", "需要我帮忙的？", "\n\n比如：整理材料"])
    assert final == "你好！有什么需要我帮忙的？\n\n比如：整理材料"
    for item in prefixes:
        assert final.startswith(item)


def test_snapshot_does_not_duplicate():
    # Regression: a snapshot of the sentence so far was appended twice.
    final, prefixes = play(["你好！有什么", "你好！有什么需要我帮忙的？"])
    assert final == "你好！有什么需要我帮忙的？"
    assert "你好！有什么你好" not in final
    for item in prefixes:
        assert final.startswith(item)


def test_overlapping_paragraph_snapshot():
    first = "比如：整理这场对话里的材料、起草一份文档。"
    second = first + "你说说想做什么。"
    final, prefixes = play([first, first, second])
    assert final == second
    assert final.count("比如：") == 1
    for item in prefixes:
        assert final.startswith(item)


def test_stale_shorter_snapshot_is_ignored():
    final, prefixes = play(["你好！有什么需要我帮忙的？", "你好！有什么"])
    assert final == "你好！有什么需要我帮忙的？"
    for item in prefixes:
        assert final.startswith(item)


def test_overlap_on_tail_only():
    final, _ = play(["ABChello", "hello, world"])
    assert final == "ABChello, world"


def test_empty_and_identical():
    assert merge_text_delta("", "你好") == "你好"
    assert merge_text_delta("你好", "") == "你好"
    assert merge_text_delta("你好", "你好") == "你好"


def test_mid_character_revision_is_not_appended():
    # r4 / r5: the model first closed the sentence without 你, then sent the
    # complete snapshot. Neither string is a prefix of the other.
    early = "你好，很高兴见到。"
    later = "你好，很高兴见到你。"
    final, prefixes = play(["你好，很高兴", "见到", "。", later])
    assert final == later
    assert final.count("你好") == 1
    assert any("见到。" in item and "见到你" not in item for item in prefixes)
    for item in prefixes:
        assert "见到。你好" not in item
        assert item.count("很高兴") <= 1


def test_emoji_greeting_revision_on_second_turn():
    early = "你好！很高兴见到 😊 需要做点什么，随时说。"
    later = "你好！很高兴见到你 😊 需要做点什么，随时说。"
    final, prefixes = play([early, later])
    assert final == later
    assert "随时说。你好" not in final
    for item in prefixes:
        assert "随时说。你好" not in item
        assert item.count("很高兴") <= 1


def test_shorter_stale_revision_is_kept_as_complete():
    complete = "你好，很高兴见到你。"
    stale = "你好，很高兴见到。"
    final, _ = play([complete, stale])
    assert final == complete


def test_following_paragraph_is_still_appended():
    first = "你好！有什么我可以帮忙的吗？"
    second = "比如整理这场对话里的材料。"
    final, prefixes = play([first, "\n\n" + second])
    assert final == first + "\n\n" + second
    for item in prefixes:
        assert final.startswith(item)


def test_narration_detector():
    from pulla.harness.stream import is_process_narration

    assert is_process_narration("I'll start by checking what materials and draft state already exist.")
    assert is_process_narration("Let me look at the draft.")
    assert is_process_narration("我先看看已有材料。")
    assert not is_process_narration("草稿已按请假申请写好，要交齐三项。")
    assert not is_process_narration("The draft is ready with all three required deliverables.")
    assert not is_process_narration("我先按最常见的请假申请来理解，" + "要交齐请假时间、事由和交接说明。" * 10)
