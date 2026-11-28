"""SQL for the `companies` table (§3.2, §4.5)."""

from __future__ import annotations

import uuid
from collections.abc import Collection
from typing import TYPE_CHECKING

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from regthreads.db.models import Company, EventCompany
from regthreads.db.repo._common import WAS_INSERTED, SyncResult

if TYPE_CHECKING:  # config_loader imports this module for sync_to_db(); avoid the cycle at runtime
    from regthreads.config_loader import CompanyConfig

_SYNCED_COLUMNS = (
    "name",
    "aliases",
    "bse_scrip_code",
    "nse_symbol",
    "isin",
    "vertical",
    "regulated_as",
    "enabled",
)


def upsert_many(session: Session, configs: list[CompanyConfig]) -> SyncResult:
    """Upsert by `key`, never delete — same reasoning as `sources.upsert_many`.

    `newsroom_feed_url` is **not** synced: §4.3 has `regthreads sources discover-newsrooms` (Phase 4)
    write it at runtime by autodiscovery, so a sync from a file that never carries it would wipe the
    discovered value on every startup.
    """
    if not configs:
        return SyncResult(0, 0)

    rows = [
        {
            "key": c.key,
            "name": c.name,
            "aliases": c.aliases,
            "bse_scrip_code": c.bse_scrip_code,
            "nse_symbol": c.nse_symbol,
            "isin": c.isin,
            "vertical": c.vertical,
            "regulated_as": c.regulated_as,
            "enabled": c.enabled,
        }
        for c in configs
    ]
    stmt = insert(Company).values(rows)
    stmt = stmt.on_conflict_do_update(
        index_elements=[Company.key],
        set_={col: stmt.excluded[col] for col in _SYNCED_COLUMNS},
    )
    flags = session.execute(stmt.returning(WAS_INSERTED)).scalars().all()
    inserted = sum(1 for f in flags if f)
    return SyncResult(inserted=inserted, updated=len(flags) - inserted)


def get_by_key(session: Session, key: str) -> Company | None:
    return session.execute(select(Company).where(Company.key == key)).scalar_one_or_none()


def list_with_scrip_codes(session: Session) -> list[Company]:
    """Enabled companies that can actually be queried on BSE (§4.3)."""
    return list(
        session.execute(
            select(Company)
            .where(Company.enabled, Company.bse_scrip_code.isnot(None))
            .order_by(Company.key)
        ).scalars()
    )


def scrips(session: Session) -> list[dict[str, str | None]]:
    """Enabled watchlist companies that have a BSE scrip code, for the BSE adapter (F063: adapters read no tables)."""
    rows = session.execute(
        select(Company.key, Company.bse_scrip_code)
        .where(Company.enabled, Company.bse_scrip_code.is_not(None))
        .order_by(Company.key)
    ).all()
    return [{"key": k, "code": c} for k, c in rows]


def enabled(session: Session) -> list[Company]:
    return list(session.execute(select(Company).where(Company.enabled).order_by(Company.key)).scalars())


def link_event_company(
    session: Session, event_id: uuid.UUID, company_id: int, relation: str, confidence: float, evidence: str | None
) -> bool:
    """§6.4 `event_companies`: ``PRIMARY KEY (event_id, company_id, relation)``; a re-run never lowers a
    confidence. ``True`` if a row was created."""
    existed = session.execute(
        select(EventCompany.confidence).where(
            EventCompany.event_id == event_id, EventCompany.company_id == company_id, EventCompany.relation == relation
        )
    ).first()
    stmt = insert(EventCompany).values(
        event_id=event_id, company_id=company_id, relation=relation, confidence=confidence, evidence=evidence
    )
    session.execute(
        stmt.on_conflict_do_update(
            index_elements=[EventCompany.event_id, EventCompany.company_id, EventCompany.relation],
            set_={"confidence": func.greatest(EventCompany.confidence, stmt.excluded.confidence)},
        )
    )
    return existed is None


def companies_of(
    session: Session, event_ids: Collection[uuid.UUID]
) -> dict[uuid.UUID, list[tuple[Company, EventCompany]]]:
    out: dict[uuid.UUID, list[tuple[Company, EventCompany]]] = {}
    if not event_ids:
        return out
    rows = session.execute(
        select(Company, EventCompany)
        .join(EventCompany, EventCompany.company_id == Company.id)
        .where(EventCompany.event_id.in_(list(event_ids)))
        .order_by(EventCompany.confidence.desc(), Company.key)
    ).all()
    for company, link in rows:
        out.setdefault(link.event_id, []).append((company, link))
    return out
