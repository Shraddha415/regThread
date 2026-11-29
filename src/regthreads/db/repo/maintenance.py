"""SQL for upkeep (§3.3): trimming fetch history."""

from __future__ import annotations

import datetime as dt

from sqlalchemy import Select, delete, select, union
from sqlalchemy.orm import Session

from regthreads.db.models import FetchRun, RunStatus

GOOD = (RunStatus.OK, RunStatus.PARTIAL, RunStatus.SKIPPED)


def _newest_per_source(*where: object) -> Select[tuple[int]]:
    return (
        select(FetchRun.id)
        .distinct(FetchRun.source_id)
        .where(*where)  # type: ignore[arg-type]
        .order_by(FetchRun.source_id, FetchRun.started_at.desc(), FetchRun.id.desc())
    )


def prune_fetch_runs(session: Session, cutoff: dt.datetime) -> int:
    """Delete fetch runs older than ``cutoff`` - except the rows the next run still reads: each source's latest run,
    the latest run with HTTP validators (`last_validators`) and the latest good run with a listing hash
    (`last_listing_hash`). Deleting those would silently turn every source's next fetch into an unconditional one."""
    keep = union(
        _newest_per_source(),
        _newest_per_source(FetchRun.status.in_(GOOD), FetchRun.etag.is_not(None) | FetchRun.last_modified.is_not(None)),
        _newest_per_source(FetchRun.status.in_((RunStatus.OK, RunStatus.SKIPPED)), FetchRun.listing_hash.is_not(None)),
    ).subquery()
    result = session.execute(
        delete(FetchRun).where(FetchRun.started_at < cutoff, FetchRun.id.not_in(select(keep.c.id)))
    )
    return int(getattr(result, "rowcount", 0) or 0)
