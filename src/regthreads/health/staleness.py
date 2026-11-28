"""§8.2: how long a source has been quiet, in the hours that matter for it.

Regulators and exchanges publish on business days, so their quiet time counts only Mon-Fri 09:00-19:00 IST and
skips the dates in `config/holidays.yaml`. Every other source is measured in wall-clock hours. The same
computation feeds the hourly health run, `/api/v1/sources` and the `/sources` page, so the three never disagree.
An empty holiday list is legal and correct: it only means a public holiday is counted as a working day.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Collection
from dataclasses import dataclass

from regthreads.db.models import RunStatus, Source, SourceType
from regthreads.db.repo import sources as sources_repo
from regthreads.fetch.http import BREAKER_THRESHOLD
from regthreads.ist import IST, ist_midnight

OPEN_HOUR, CLOSE_HOUR = 9, 19
BUSINESS_TYPES = frozenset({SourceType.REGULATOR, SourceType.EXCHANGE})
#: §8.2: no good run for this many cadences is a fetch problem, whatever the source published.
OVERDUE_CADENCES = 3
#: A deadline further out than this is a configuration error, not a calendar: stop looking.
HORIZON_DAYS = 3650


def _window(day: dt.date, holidays: Collection[dt.date]) -> tuple[dt.datetime, dt.datetime] | None:
    if day.weekday() >= 5 or day in holidays:
        return None
    midnight = ist_midnight(day)
    return midnight.replace(hour=OPEN_HOUR), midnight.replace(hour=CLOSE_HOUR)


def business_hours_between(start: dt.datetime, end: dt.datetime, holidays: Collection[dt.date] = ()) -> float:
    """Hours of Mon-Fri 09:00-19:00 IST (holidays excluded) between two instants."""
    if end <= start:
        return 0.0
    lo_all, hi_all = start.astimezone(IST), end.astimezone(IST)
    total, day = 0.0, lo_all.date()
    while day <= hi_all.date():
        window = _window(day, holidays)
        if window:
            lo, hi = max(lo_all, window[0]), min(hi_all, window[1])
            if hi > lo:
                total += (hi - lo).total_seconds() / 3600
        day += dt.timedelta(days=1)
    return total


def business_deadline(start: dt.datetime, hours: float, holidays: Collection[dt.date] = ()) -> dt.datetime:
    """The instant by which ``hours`` of business time have elapsed since ``start`` (the inverse of the above)."""
    cursor, remaining = start.astimezone(IST), hours
    day = cursor.date()
    for _ in range(HORIZON_DAYS):
        window = _window(day, holidays)
        if window:
            lo = max(cursor, window[0])
            available = (window[1] - lo).total_seconds() / 3600
            if available > 0:
                if remaining <= available:
                    return lo + dt.timedelta(hours=remaining)
                remaining -= available
        day += dt.timedelta(days=1)
    return cursor + dt.timedelta(days=HORIZON_DAYS)


def quiet_deadline(source: Source, since: dt.datetime, holidays: Collection[dt.date] = ()) -> dt.datetime:
    """When a source that last had something new at ``since`` becomes stale."""
    gap = float(source.expected_max_gap_hours)
    if source.source_type in BUSINESS_TYPES:
        return business_deadline(since, gap, holidays)
    return since + dt.timedelta(hours=gap)


@dataclass(frozen=True)
class SourceStatus:
    stale: bool
    stale_since: dt.datetime | None
    quiet_hours: float | None
    consecutive_errors: int
    degraded_until: dt.datetime | None
    circuit_open: bool
    fetch_overdue: bool
    overdue_reason: str | None


def evaluate(health: sources_repo.SourceHealth, now: dt.datetime, holidays: Collection[dt.date] = ()) -> SourceStatus:
    """The §8.2 verdict on one source. A source that has never run is not stale: there is nothing to measure yet."""
    source = health.source
    failures, until = sources_repo.load_breaker(source)
    circuit_open = failures >= BREAKER_THRESHOLD or (until is not None and until > now)

    newest = health.last_new_item_at or health.last_run_at
    deadline = quiet_deadline(source, newest, holidays) if newest else None
    stale = bool(source.enabled and deadline is not None and now > deadline)
    if newest is None:
        quiet = None
    elif source.source_type in BUSINESS_TYPES:
        quiet = business_hours_between(newest, now, holidays)
    else:
        quiet = (now - newest).total_seconds() / 3600

    overdue, reason = False, None
    if source.enabled and health.last_run_at is not None:
        if health.last_success_at is None:
            if health.last_status is RunStatus.ERROR:
                overdue, reason = True, "it has never fetched successfully"
        elif now - health.last_success_at > dt.timedelta(minutes=OVERDUE_CADENCES * source.cadence_minutes):
            overdue, reason = (
                True,
                f"no successful fetch since {health.last_success_at.astimezone(IST):%d %b %H:%M} IST",
            )
    return SourceStatus(
        stale=stale,
        stale_since=deadline if stale else None,
        quiet_hours=quiet,
        consecutive_errors=failures,
        degraded_until=until,
        circuit_open=circuit_open,
        fetch_overdue=overdue,
        overdue_reason=reason,
    )
