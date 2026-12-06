"""Skills record method; they must not close a work-order slot."""

import pytest

from pulla.skill import SkillDraft, cannot_close_slot
from pulla.skill.flywheel import SkillJournal


def test_saving_a_skill_does_not_touch_a_work_order_and_cannot_close_a_slot():
    journal = SkillJournal()
    record = journal.save(
        SkillDraft(name="investigate-feedback", body="先读原单再写报告。", source_order_id="abc")
    )
    assert record.version == 1
    assert journal.current("investigate-feedback").body.startswith("先读原单")
    with pytest.raises(PermissionError, match="不能关闭"):
        cannot_close_slot()
