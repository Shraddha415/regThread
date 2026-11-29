"""§11.3 freshness: how long after publication did we have each RBI and NPCI document?

``capture_delay = created_at - published_at`` for every RBI/NPCI event in the window. Target: no event over 6 hours
and p95 at most 90 minutes. Source dates are IST midnight when the source gives no time, so a date-only item looks
up to a day "late" by construction; the report says so rather than hiding it.
"""

from __future__ import annotations

import datetime as dt
import math
from dataclasses import dataclass

from sqlalchemy.orm import Session

from regthreads.db.repo import stats as stats_repo

ISSUERS = ("RBI", "NPCI")
OVER = dt.timedelta(hours=6)
P95_LIMIT = dt.timedelta(minutes=90)


def percentile(sorted_values: list[float], q: float) -> float:
    """Nearest-rank percentile of an ascending list (q in 0..1). An empty list has none: the caller checks."""
    rank = max(1, math.ceil(q * len(sorted_values)))
    return sorted_values[rank - 1]


@dataclass(frozen=True)
class FreshnessReport:
    days: int
    delays: tuple[float, ...]  # seconds, ascending

    @property
    def empty(self) -> bool:
        return not self.delays

    @property
    def over_6h(self) -> int:
        return sum(d > OVER.total_seconds() for d in self.delays)

    @property
    def p95_seconds(self) -> float:
        return percentile(list(self.delays), 0.95)

    @property
    def passed(self) -> bool:
        return not self.empty and self.over_6h == 0 and self.p95_seconds <= P95_LIMIT.total_seconds()

    def render(self) -> str:
        head = f"freshness, last {self.days} day(s), {' + '.join(ISSUERS)} documents"
        if self.empty:
            return f"{head}\nno documents in the window: nothing to measure (this is not a pass)."
        values = list(self.delays)

        def mins(seconds: float) -> str:
            return f"{seconds / 60:.0f} min"

        return "\n".join(
            [
                head,
                f"documents: {len(values)}",
                f"p50: {mins(percentile(values, 0.5))}   p95: {mins(self.p95_seconds)}   max: {mins(values[-1])}",
                f"over 6 h: {self.over_6h} (target 0)   p95 target: 90 min",
                "result: " + ("PASS" if self.passed else "FAIL"),
                "Documents whose source gives only a date count from 00:00 IST, so they look late by construction.",
            ]
        )


def measure(session: Session, days: int, *, now: dt.datetime | None = None) -> FreshnessReport:
    since = (now or dt.datetime.now(dt.UTC)) - dt.timedelta(days=days)
    delays = sorted(max(0.0, d) for d in stats_repo.capture_delays(session, since, ISSUERS))
    return FreshnessReport(days, tuple(delays))
