"""APScheduler process (§2.4).

Phase 0 registers no jobs: the fetch adapters and the pipeline tick arrive in Phase 1. The process
exists now because `docker-compose.yml` runs it, and because starting empty proves the container,
the settings and the database connection are wired before any job depends on them.

Every job body will be the same service function the CLI calls, so a manual run and a scheduled run are
the same code path (§2.3). `coalesce=True` collapses runs missed while the process was down instead of
firing them all at once; `max_instances=1` stops a slow run overlapping itself.
"""

from __future__ import annotations

from apscheduler.schedulers.blocking import BlockingScheduler

from regthreads.logging import get_logger
from regthreads.settings import get_settings

log = get_logger(__name__)

JOB_DEFAULTS = {"coalesce": True, "max_instances": 1, "misfire_grace_time": 300}


def build_scheduler() -> BlockingScheduler:
    """The scheduler with §2.4's jobs registered. Phase 0: none yet."""
    settings = get_settings()
    # §13.4-10 / §2.4: every cron expression in the schedule is written in IST.
    scheduler = BlockingScheduler(timezone=settings.tz, job_defaults=JOB_DEFAULTS)
    return scheduler


def run() -> None:
    settings = get_settings()
    if not settings.scheduler_enabled:
        log.warning("scheduler.disabled", reason="SCHEDULER_ENABLED=false")
        return
    scheduler = build_scheduler()
    log.info("scheduler.starting", timezone=settings.tz, jobs=len(scheduler.get_jobs()))
    try:
        scheduler.start()
    except (KeyboardInterrupt, SystemExit):  # pragma: no cover
        log.info("scheduler.stopped")
