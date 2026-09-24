"""Deterministic run ids: one id per digest per schedule period.

A retry of the same period (EventBridge redelivery, Lambda async retry, an
operator re-running it by hand the same day) must land on the same run id,
so the sent-log can skip recipients who already got it.

    run_id = "<digest_key>:<schedule>:<period>"
    e.g.     "weekly-ledger:daily:2026-09-24"

The period comes from the *scheduled* time, not the wall clock: an
EventBridge scheduled event carries it in `time`, and redeliveries of the
same event carry the same value. Without a scheduled time the current time
is used, which still maps every same-period retry to the same id.
"""
import re
from datetime import datetime, timezone
from typing import Any, Dict, Optional
from zoneinfo import ZoneInfo

# schedule -> strftime pattern that names the period containing a moment.
PERIOD_FORMATS = {
    "hourly": "%Y-%m-%dT%H",
    "daily": "%Y-%m-%d",
    "weekly": "%G-W%V",   # ISO week: Monday-based, stable across year ends
    "monthly": "%Y-%m",
}


def slugify(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    return slug or "digest"


def period_key(schedule: str, when: datetime, tz: str = "UTC") -> str:
    """Name the schedule period that contains `when`, in timezone `tz`."""
    try:
        fmt = PERIOD_FORMATS[schedule]
    except KeyError:
        raise ValueError(f"unknown schedule {schedule!r}; "
                         f"use one of {sorted(PERIOD_FORMATS)}") from None
    if when.tzinfo is None:
        raise ValueError("`when` must be timezone-aware")
    return when.astimezone(ZoneInfo(tz)).strftime(fmt)


def make_run_id(digest_key: str, schedule: str, when: datetime,
                tz: str = "UTC") -> str:
    return f"{slugify(digest_key)}:{schedule}:{period_key(schedule, when, tz)}"


def scheduled_time(event: Optional[Dict[str, Any]],
                   now: Optional[datetime] = None) -> datetime:
    """The moment this run is for: the event's `time`, else now (UTC)."""
    raw = (event or {}).get("time")
    if raw:
        when = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
        return when if when.tzinfo else when.replace(tzinfo=timezone.utc)
    return now or datetime.now(timezone.utc)
