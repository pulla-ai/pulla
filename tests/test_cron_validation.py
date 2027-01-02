"""Regression tests for cron validation error accuracy (TC-420)."""

import pytest

from pulla.schedule.cron import parse_schedule


def test_out_of_range_cron_reports_range_not_empty():
    with pytest.raises(ValueError) as exc:
        parse_schedule("99 99 * * *")
    msg = str(exc.value)
    assert "超出范围" in msg
    assert "是空的" not in msg


def test_invalid_token_cron_reports_friendly_format():
    with pytest.raises(ValueError) as exc:
        parse_schedule("abc def * * *")
    assert "格式不正确" in str(exc.value) or "超出范围" in str(exc.value)

    with pytest.raises(ValueError) as exc2:
        parse_schedule("not a cron")
    assert "cron" in str(exc2.value)


def test_valid_cron_still_parses():
    s = parse_schedule("30 23 * * *")
    assert s.kind == "cron"
