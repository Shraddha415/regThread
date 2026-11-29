"""APScheduler process (§2.4).

Registers one fetch job per enabled RBI / SEBI source (every 30 min 08:00-22:00 IST, hourly otherwise)
and the pipeline tick (every ``PIPELINE_TICK_MINUTES``). NPCI, BSE, newsroom, editorial and Reddit jobs
arrive with their phases; a source with no registered adapter simply gets no job.

Every job body is the same service function the CLI calls (`fetch.service.fetch_source`,
`pipeline.tick`), so a manual run and a scheduled run are the same code path (§2.3). Jobs run on a
**single worker thread**: `PoliteClient` is not thread-safe and its per-host spacing (§4.2) only holds if
one client makes the requests one after another. `coalesce=True` collapses runs missed while the process
was down; `max_instances=1` stops a slow run overlapping itself.
"""

from __future__ import annotations

from datetime import tzinfo

from apscheduler.executors.pool import ThreadPoolExecutor
from apscheduler.schedulers.blocking import BlockingScheduler
from apscheduler.triggers.combining import OrTrigger
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger

from regthreads.config_loader import ConfigError, load_config
from regthreads.fetch.base import get_adapter
from regthreads.fetch.http import PoliteClient
from regthreads.ist import IST
from regthreads.logging import get_logger
from regthreads.settings import get_settings

log = get_logger(__name__)

JOB_DEFAULTS = {"coalesce": True, "max_instances": 1, "misfire_grace_time": 300}
#: Issuers whose sources are scheduled in Phase 1.
PHASE_1_ISSUERS = frozenset({"RBI", "SEBI", "NPCI"})  # NPCI sources ship disabled (V7), so no job is created yet

_client: PoliteClient | None = None


def _shared_client() -> PoliteClient:
    """One client for the process, created on first use (it needs a real CONTACT_EMAIL, NFR-4)."""
    global _client
    if _client is None:
        from regthreads.fetch.service import make_client

        _client = make_client()
    return _client


def fetch_job(source_key: str) -> None:
    from regthreads.fetch.service import fetch_source

    try:
        fetch_source(source_key, client=_shared_client())
    except Exception:  # a failing job must not stop the scheduler (§2.5)
        log.exception("scheduler.fetch_failed", source=source_key)


def digest_job() -> None:
    """§2.4: 08:00 IST daily. The same service function `regthreads digest` calls."""
    from regthreads.db.engine import session
    from regthreads.digest import service

    try:
        with session() as s:
            service.run(s)
    except Exception:
        log.exception("scheduler.digest_failed")


def run_requests_job() -> None:
    """`POST /sources/{key}/run` only records a request (§7); this poll, every 60 s, performs it."""
    from regthreads.db.engine import session
    from regthreads.db.repo import pipeline_state

    try:
        with session() as s:
            requests = pipeline_state.take_source_runs(s)
        for request in requests:
            fetch_job(request["key"])
    except Exception:
        log.exception("scheduler.run_requests_failed")


def health_job() -> None:
    """§2.4: hourly at :05. Source staleness, the breaker, the budget and parse failures, then alert delivery."""
    from regthreads.db.engine import session
    from regthreads.health import runner

    try:
        with session() as s:
            runner.run(s)
    except Exception:
        log.exception("scheduler.health_failed")


def prune_job() -> None:
    """§3.3: fetch history older than 90 days, daily at 03:30 IST."""
    from regthreads.db.engine import session
    from regthreads.maintenance import prune

    try:
        with session() as s:
            prune.run(s)
    except Exception:
        log.exception("scheduler.prune_failed")


def thread_refresh_job() -> None:
    """Daily: re-derive open threads so `settled` follows the calendar, not only membership changes."""
    from regthreads.db.engine import session
    from regthreads.link import threads

    try:
        with session() as s:
            threads.refresh_open(s)
    except Exception:
        log.exception("scheduler.thread_refresh_failed")


def tick_job() -> None:
    from regthreads import pipeline

    try:
        pipeline.tick(with_digest=True)  # catches up a digest the 08:00 job missed
    except Exception:
        log.exception("scheduler.tick_failed")


def fetch_trigger(timezone: str | tzinfo = IST) -> OrTrigger:
    """§2.4: every 30 min 08:00-22:00 IST, hourly otherwise.

    The zone is passed explicitly: APScheduler applies the *scheduler's* timezone only to triggers given
    as strings. A `CronTrigger` instance resolves its own zone at construction and silently falls back to
    the machine's local zone, so a container in UTC would fetch RBI 5.5 hours off its publishing hours.
    """
    return OrTrigger(
        [
            CronTrigger(hour="8-21", minute="0,30", timezone=timezone),
            CronTrigger(hour="22-23,0-7", minute="0", timezone=timezone),
        ]
    )


def npci_trigger(timezone: str | tzinfo = IST) -> OrTrigger:
    """§2.4: hourly 08:00-22:00 IST, every 3 hours otherwise."""
    return OrTrigger(
        [
            CronTrigger(hour="8-21", minute="0", timezone=timezone),
            CronTrigger(hour="23,2,5", minute="0", timezone=timezone),
        ]
    )


def bse_trigger(timezone: str | tzinfo = IST) -> OrTrigger:
    """§2.4: every 20 min 09:00-20:00 IST Mon-Fri, every 2 hours otherwise."""
    return OrTrigger(
        [
            CronTrigger(day_of_week="mon-fri", hour="9-19", minute="0,20,40", timezone=timezone),
            CronTrigger(hour="*/2", minute="0", timezone=timezone),
        ]
    )


def hourly_trigger(timezone: str | tzinfo = IST, every_hours: int = 1) -> CronTrigger:
    """§2.4: editorial and Reddit hourly, newsroom every 2 hours."""
    return CronTrigger(hour=f"*/{every_hours}" if every_hours > 1 else "*", minute="0", timezone=timezone)


def trigger_for(source: object, timezone: str | tzinfo) -> OrTrigger | CronTrigger:
    kind = getattr(source, "source_type", "")
    issuer = getattr(source, "issuer", "")
    if kind == "exchange":
        return bse_trigger(timezone)
    if kind == "company":
        return hourly_trigger(timezone, 2)
    if kind in ("editorial", "community"):
        return hourly_trigger(timezone)
    return npci_trigger(timezone) if issuer == "NPCI" else fetch_trigger(timezone)


def build_scheduler() -> BlockingScheduler:
    """The scheduler with §2.4's Phase 1 jobs registered (not started)."""
    settings = get_settings()
    # §13.4-10 / §2.4: every cron expression in the schedule is written in IST.
    scheduler = BlockingScheduler(
        timezone=settings.tz, job_defaults=JOB_DEFAULTS, executors={"default": ThreadPoolExecutor(1)}
    )
    try:
        sources = load_config().sources
    except ConfigError:
        log.exception("scheduler.config_invalid")
        sources = []
    for source in sources:
        if source.enabled and get_adapter(source.key) is not None:
            scheduler.add_job(fetch_job, trigger_for(source, settings.tz), args=[source.key], id=f"fetch:{source.key}")
    scheduler.add_job(
        digest_job,
        CronTrigger(hour=settings.digest_hour_ist, minute=0, timezone=settings.tz),
        id="digest",
        name="daily digest",
    )
    scheduler.add_job(
        health_job, CronTrigger(minute=5, timezone=settings.tz), id="health", name="health checks"
    )
    scheduler.add_job(
        prune_job, CronTrigger(hour=3, minute=30, timezone=settings.tz), id="prune", name="prune fetch history"
    )
    scheduler.add_job(
        thread_refresh_job,
        CronTrigger(hour=3, minute=45, timezone=settings.tz),
        id="thread_refresh",
        name="thread refresh",
    )
    scheduler.add_job(run_requests_job, IntervalTrigger(seconds=60), id="source.run_requests", name="run requests")
    scheduler.add_job(
        tick_job, IntervalTrigger(minutes=settings.pipeline_tick_minutes), id="pipeline.tick", name="pipeline tick"
    )
    return scheduler


def run() -> None:
    settings = get_settings()
    if not settings.scheduler_enabled:
        log.warning("scheduler.disabled", reason="SCHEDULER_ENABLED=false")
        return
    scheduler = build_scheduler()
    log.info("scheduler.starting", timezone=settings.tz, jobs=[j.id for j in scheduler.get_jobs()])
    try:
        scheduler.start()
    except (KeyboardInterrupt, SystemExit):  # pragma: no cover
        log.info("scheduler.stopped")
