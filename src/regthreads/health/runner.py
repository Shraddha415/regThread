"""The hourly health run (§8.2): look at every enabled source, the budget and the parse queue, raise what is wrong
(one alert per kind, source and IST date), then deliver whatever has not been sent."""

from __future__ import annotations

import datetime as dt
from collections.abc import Collection

from sqlalchemy.orm import Session

from regthreads import features
from regthreads.config_loader import load_holidays
from regthreads.db.models import AlertKind
from regthreads.db.repo import alerts as alerts_repo
from regthreads.db.repo import llm as llm_repo
from regthreads.db.repo import sources as sources_repo
from regthreads.db.repo import stats as stats_repo
from regthreads.digest import send
from regthreads.health import alerts as delivery
from regthreads.health import staleness
from regthreads.ist import IST, ist_midnight, to_ist_date
from regthreads.logging import get_logger
from regthreads.settings import Settings, get_settings
from regthreads.stage import StageReport

log = get_logger(__name__)

#: §8.2: warn when today's spend reaches this share of the daily cap.
BUDGET_WARN_SHARE = 0.8


def run(
    session: Session,
    *,
    settings: Settings | None = None,
    now: dt.datetime | None = None,
    holidays: Collection[dt.date] | None = None,
    email_sender: send.Sender | None = None,
    telegram_sender: send.Sender | None = None,
) -> StageReport:
    settings = settings or get_settings()
    now = now or dt.datetime.now(dt.UTC)
    if not features.is_enabled(session, "health_checks"):
        log.info("health.skipped", reason="feature 'health_checks' is switched off")
        # Switching the *checks* off must not silence alerts that already exist (merge_refused, digest_failure, ...).
        sent = delivery.deliver(session, settings, email_sender=email_sender, telegram_sender=telegram_sender, now=now)
        return StageReport("health", skipped=True, note="; ".join(sent.lines()) or "switched off")
    days = load_holidays().dates if holidays is None else holidays
    raised = 0

    def alert(kind: AlertKind, message: str, **kw: object) -> None:
        nonlocal raised
        if alerts_repo.raise_once(session, kind, message, now=now, **kw):  # type: ignore[arg-type]
            raised += 1

    for h in sources_repo.list_with_health(session):
        if not h.source.enabled:
            continue
        status = staleness.evaluate(h, now, days)
        name, sid = h.source.key, h.source.id
        if status.circuit_open:  # one alert at trip time (driver); this re-alerts once per IST day while open
            until = f" until {status.degraded_until.astimezone(IST):%d %b %H:%M} IST" if status.degraded_until else ""
            alert(
                AlertKind.CIRCUIT_OPEN,
                f"{name}: the breaker is open{until} after {status.consecutive_errors} failures",
                source_id=sid,
            )
        if status.fetch_overdue:
            alert(AlertKind.FETCH_ERROR, f"{name}: {status.overdue_reason}", source_id=sid)
        if status.stale and status.quiet_hours is not None:
            alert(
                AlertKind.STALENESS,
                f"{name}: nothing new for {status.quiet_hours:.0f} working hours "
                f"(allowed {h.source.expected_max_gap_hours})",
                source_id=sid,
            )

    cap = settings.llm_daily_budget_usd
    if cap > 0:
        spent = llm_repo.spend_since(session, ist_midnight(to_ist_date(now)).astimezone(dt.UTC))
        if spent >= cap:
            alert(
                AlertKind.BUDGET,
                f"today's LLM budget is spent (${spent:.2f} of ${cap:.2f})",
                key=alerts_repo.BUDGET_EXHAUSTED,
            )
        elif spent >= BUDGET_WARN_SHARE * cap:
            alert(AlertKind.BUDGET, f"today's LLM spend is ${spent:.2f} of ${cap:.2f}", key=alerts_repo.BUDGET_WARNING)

    failed = stats_repo.parse_failures(session)
    if failed:
        alert(AlertKind.PARSE_FAILURE, f"{failed} document(s) could not be read after three attempts", key="pipeline")

    sent = delivery.deliver(session, settings, email_sender=email_sender, telegram_sender=telegram_sender, now=now)
    return StageReport("health", counts={"alerts": raised}, note="; ".join(sent.lines()) or None)
