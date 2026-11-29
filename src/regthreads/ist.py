"""IST boundary helpers (§13.4-10, finding F053).

Every IST calendar date is converted at the boundary to the half-open UTC interval
``[date 00:00 IST, date+1 00:00 IST)`` and compared against a ``timestamptz`` column, so an index is still
usable; every IST date derived from a stored timestamp goes through :func:`to_ist_date`. Source dates
with no zone are *interpreted* as Asia/Kolkata (:func:`ist_midnight`, :func:`localize_ist`).
"""

from __future__ import annotations

import datetime as dt
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")


def localize_ist(value: dt.datetime) -> dt.datetime:
    """A naive datetime is read as IST; an aware one is returned unchanged."""
    return value.replace(tzinfo=IST) if value.tzinfo is None else value


def ist_midnight(day: dt.date) -> dt.datetime:
    """00:00 IST on ``day`` as an aware datetime."""
    return dt.datetime(day.year, day.month, day.day, tzinfo=IST)


def ist_day_bounds(day: dt.date) -> tuple[dt.datetime, dt.datetime]:
    """``[start, end)`` of an IST calendar day, as UTC instants."""
    start = ist_midnight(day)
    return start.astimezone(dt.UTC), (start + dt.timedelta(days=1)).astimezone(dt.UTC)


def to_ist_date(stamp: dt.datetime) -> dt.date:
    """The IST calendar date of an instant. A naive value is taken to be UTC (how we store them)."""
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=dt.UTC)
    return stamp.astimezone(IST).date()
