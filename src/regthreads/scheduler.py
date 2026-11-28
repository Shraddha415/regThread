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
from regthreads.fetch.base import registered_keys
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


def tick_job() -> None:
    from regthreads import pipeline

    try:
        pipeline.tick()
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
    adapters = set(registered_keys())
    for source in sources:
        if source.enabled and source.issuer in PHASE_1_ISSUERS and source.key in adapters:
            trigger = npci_trigger(settings.tz) if source.issuer == "NPCI" else fetch_trigger(settings.tz)
            scheduler.add_job(fetch_job, trigger, args=[source.key], id=f"fetch:{source.key}")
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
