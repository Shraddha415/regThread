"""SQL for the `sources` table (§3.2, §4.4).

Sync semantics, which no section of the design states outright (finding F09): **upsert by `key`, never
delete**, and `enabled` is owned by `config/sources.yaml`. Deleting rows absent from the YAML would
break the foreign keys in `fetch_runs`, `raw_documents`, `events` and `alerts`; leaving stale rows
enabled would keep fetching a source someone deliberately removed. Upsert-never-delete keeps history
intact, and a source is retired by setting `enabled: false` in the file.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from sqlalchemy import Text, cast, func, literal, select, update
from sqlalchemy.dialects.postgresql import JSONB, insert
from sqlalchemy.orm import Session

from regthreads.db.models import FetchRun, RunStatus, Source
from regthreads.db.repo._common import WAS_INSERTED, SyncResult

if TYPE_CHECKING:  # config_loader imports this module for sync_to_db(); avoid the cycle at runtime
    from regthreads.config_loader import SourceConfig

#: Keys inside `sources.config` written at run time, not declared in YAML (§4.2). A sync preserves
#: them; everything else in `config` is replaced from the file.
_RUNTIME_CONFIG_KEYS = ("degraded_until", "consecutive_failures")

_SYNCED_COLUMNS = (
    "name",
    "source_type",
    "issuer",
    "fetch_kind",
    "url",
    "cadence_minutes",
    "expected_max_gap_hours",
    "retention",
    "is_fact_source",
    "enabled",
)


def upsert_many(session: Session, configs: list[SourceConfig]) -> SyncResult:
    """Insert or update one row per config entry, keyed on `sources.key`. Never deletes."""
    if not configs:
        return SyncResult(0, 0)

    rows = [
        {
            "key": c.key,
            "name": c.name,
            "source_type": c.source_type,
            "issuer": c.issuer,
            "fetch_kind": c.fetch_kind,
            "url": c.url,
            "cadence_minutes": c.cadence_minutes,
            "expected_max_gap_hours": c.expected_max_gap_hours,
            "retention": c.retention,
            "is_fact_source": c.is_fact_source,
            "enabled": c.enabled,
            "config": c.config,
        }
        for c in configs
    ]
    stmt = insert(Source).values(rows)
    # `config` is the one column with two owners: §4.4 fills it from YAML (selectors, params, product)
    # while §4.2 has the circuit breaker write `degraded_until` into the same jsonb at run time. A plain
    # `config = excluded.config` therefore erases a live breaker on the next sync — a source degraded
    # ten minutes ago silently comes back. The YAML value wins for every key it declares, and the
    # runtime keys are carried across.
    preserved_runtime = func.jsonb_strip_nulls(
        func.jsonb_build_object(*[
            arg for key in _RUNTIME_CONFIG_KEYS for arg in (key, Source.config[key])
        ])
    )
    # `robots_allowed` is deliberately not in _SYNCED_COLUMNS for the same reason: it is discovered at
    # fetch time, not declared in YAML, so a sync must not clear it.
    stmt = stmt.on_conflict_do_update(
        index_elements=[Source.key],
        set_={col: stmt.excluded[col] for col in _SYNCED_COLUMNS}
        | {
            "config": stmt.excluded.config.op("||")(preserved_runtime),
            "updated_at": dt.datetime.now(dt.UTC),
        },
    )
    flags = session.execute(stmt.returning(WAS_INSERTED)).scalars().all()
    inserted = sum(1 for f in flags if f)
    return SyncResult(inserted=inserted, updated=len(flags) - inserted)


def get_by_key(session: Session, key: str) -> Source | None:
    return session.execute(select(Source).where(Source.key == key)).scalar_one_or_none()


def list_all(session: Session) -> list[Source]:
    return list(session.execute(select(Source).order_by(Source.key)).scalars())


def list_enabled(session: Session) -> list[Source]:
    return list(session.execute(select(Source).where(Source.enabled).order_by(Source.key)).scalars())


@dataclass(frozen=True)
class SourceHealth:
    """One source with what its fetch history says (§7 `SourceHealth`, the parts the UI shows)."""

    source: Source
    last_run_at: dt.datetime | None
    last_status: RunStatus | None
    last_error: str | None
    last_success_at: dt.datetime | None
    last_new_item_at: dt.datetime | None


def list_with_health(session: Session) -> list[SourceHealth]:
    """Every source, fact sources first, with its latest run and its last good run."""
    good = FetchRun.status.in_((RunStatus.OK, RunStatus.SKIPPED, RunStatus.PARTIAL))
    marks = {
        source_id: (success, new)
        for source_id, success, new in session.execute(
            select(
                FetchRun.source_id,
                func.max(FetchRun.started_at).filter(good),
                func.max(FetchRun.started_at).filter(FetchRun.items_new > 0),
            ).group_by(FetchRun.source_id)
        )
    }
    latest = {
        run.source_id: run
        for run in session.execute(
            select(FetchRun).distinct(FetchRun.source_id).order_by(FetchRun.source_id, FetchRun.started_at.desc())
        ).scalars()
    }
    out = []
    for s in session.execute(
        select(Source).order_by(Source.is_fact_source.desc(), Source.issuer, Source.name)
    ).scalars():
        run = latest.get(s.id)
        success, new = marks.get(s.id, (None, None))
        out.append(
            SourceHealth(
                source=s,
                last_run_at=run.started_at if run else None,
                last_status=run.status if run else None,
                last_error=run.error if run else None,
                last_success_at=success,
                last_new_item_at=new,
            )
        )
    return out


def load_breaker(source: Source) -> tuple[int, dt.datetime | None]:
    """The circuit-breaker state the last run persisted: ``(consecutive_failures, degraded_until)`` (D-042)."""
    raw = source.config.get("degraded_until")
    try:
        until = dt.datetime.fromisoformat(str(raw).replace("Z", "+00:00")) if raw else None
    except ValueError:
        until = None
    return int(source.config.get("consecutive_failures", 0) or 0), until


def save_breaker(session: Session, source_id: int, failures: int, degraded_until: dt.datetime | None) -> None:
    """Write the breaker into `sources.config` without touching the YAML-owned keys (D-066)."""
    patch: dict[str, object] = {"consecutive_failures": failures}
    base: Any = Source.config
    if degraded_until is not None:
        patch["degraded_until"] = degraded_until.astimezone(dt.UTC).isoformat()
    else:
        base = base.op("-")(cast("degraded_until", Text))
    session.execute(
        update(Source).where(Source.id == source_id).values(config=base.op("||")(literal(patch, type_=JSONB)))
    )
