from datetime import datetime, timezone

import pytest

from digest.runid import make_run_id, period_key, scheduled_time


def utc(*a):
    return datetime(*a, tzinfo=timezone.utc)


def test_same_period_same_run_id():
    first = make_run_id("Weekly Ledger", "daily", utc(2026, 9, 24, 7, 0))
    retry = make_run_id("Weekly Ledger", "daily", utc(2026, 9, 24, 19, 45))
    assert first == retry == "weekly-ledger:daily:2026-09-24"


def test_next_period_new_run_id():
    assert (make_run_id("d", "daily", utc(2026, 9, 24, 23, 59))
            != make_run_id("d", "daily", utc(2026, 9, 25, 0, 0)))


@pytest.mark.parametrize("schedule,expected", [
    ("hourly", "2026-09-24T07"),
    ("daily", "2026-09-24"),
    ("weekly", "2026-W39"),
    ("monthly", "2026-09"),
])
def test_period_formats(schedule, expected):
    assert period_key(schedule, utc(2026, 9, 24, 7, 30)) == expected


def test_weekly_uses_iso_week_across_year_end():
    # 2026-12-31 (Thu) and 2027-01-01 (Fri) are the same ISO week.
    assert period_key("weekly", utc(2026, 12, 31, 12)) == period_key("weekly", utc(2027, 1, 1, 12))


def test_timezone_moves_the_day_boundary():
    late_utc = utc(2026, 9, 25, 2, 0)  # 22:00 on the 24th in New York
    assert period_key("daily", late_utc) == "2026-09-25"
    assert period_key("daily", late_utc, "America/New_York") == "2026-09-24"


def test_unknown_schedule_rejected():
    with pytest.raises(ValueError):
        period_key("fortnightly", utc(2026, 9, 24))


def test_scheduled_time_prefers_eventbridge_time():
    now = utc(2026, 9, 25, 3, 0)
    assert scheduled_time({"time": "2026-09-24T12:00:00Z"}, now) == utc(2026, 9, 24, 12)
    assert scheduled_time({}, now) == now
    assert scheduled_time(None, now) == now
