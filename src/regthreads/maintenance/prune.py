"""The prune job (§3.3): fetch history older than 90 days goes. Raw documents are never touched here - in particular
the ones a gold item is pinned to (§11.1) - because `fetch_runs` holds no reference to them."""

from __future__ import annotations

import datetime as dt

from sqlalchemy.orm import Session

from regthreads import features
from regthreads.db.repo import maintenance as repo
from regthreads.logging import get_logger
from regthreads.stage import StageReport

log = get_logger(__name__)

RETENTION_DAYS = 90


def run(session: Session, *, now: dt.datetime | None = None) -> StageReport:
    if not features.is_enabled(session, "prune"):
        log.info("prune.skipped", reason="feature 'prune' is switched off")
        return StageReport("prune", skipped=True)
    cutoff = (now or dt.datetime.now(dt.UTC)) - dt.timedelta(days=RETENTION_DAYS)
    deleted = repo.prune_fetch_runs(session, cutoff)
    log.info("prune.done", fetch_runs_deleted=deleted)
    return StageReport("prune", counts={"fetch_runs_deleted": deleted})
