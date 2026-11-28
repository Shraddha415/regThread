"""SQL for `alerts` (§8.2)."""

from __future__ import annotations

import datetime as dt

from sqlalchemy import select
from sqlalchemy.orm import Session

from regthreads.db.models import Alert, AlertKind
from regthreads.ist import to_ist_date

#: D-070 / D-151: the 80% warning and the exhausted alert are different conditions, so they get different
#: fingerprints and both can fire on the same IST day.
BUDGET_WARNING = "warning"
BUDGET_EXHAUSTED = "exhausted"


def fingerprint(kind: AlertKind, source_id: int | str | None, day: dt.date) -> str:
    """§3.2: ``kind:source:yyyy-mm-dd`` - one alert per day per condition."""
    return f"{kind.value}:{source_id if source_id is not None else '-'}:{day.isoformat()}"


def raise_once(
    session: Session,
    kind: AlertKind,
    message: str,
    *,
    source_id: int | None = None,
    key: str | None = None,
    now: dt.datetime | None = None,
) -> bool:
    """Insert the alert unless today's fingerprint already exists (IST day). ``True`` if it was created."""
    day = to_ist_date(now or dt.datetime.now(dt.UTC))
    fp = fingerprint(kind, key if key is not None else source_id, day)  # `key`: any other condition id
    if session.execute(select(Alert.id).where(Alert.fingerprint == fp).limit(1)).first():
        return False
    session.add(Alert(kind=kind, source_id=source_id, message=message[:1000], fingerprint=fp))
    session.flush()
    return True


def list_recent(session: Session, kind: AlertKind | None = None, limit: int = 50) -> list[Alert]:
    stmt = select(Alert).order_by(Alert.created_at.desc(), Alert.id.desc()).limit(limit)
    if kind is not None:
        stmt = stmt.where(Alert.kind == kind)
    return list(session.execute(stmt).scalars())


def unsent(session: Session, limit: int = 200) -> list[Alert]:
    return list(session.execute(select(Alert).where(Alert.sent_at.is_(None)).order_by(Alert.id).limit(limit)).scalars())


def mark_sent(session: Session, alerts: list[Alert], when: dt.datetime) -> None:
    for alert in alerts:
        alert.sent_at = when
    session.flush()


def open_circuit_alert_ids(session: Session) -> list[int]:
    """Alerts of kind ``circuit_open`` not yet resolved (health resolves them once the breaker closes)."""
    return list(
        session.execute(
            select(Alert.id).where(Alert.kind == AlertKind.CIRCUIT_OPEN, Alert.resolved_at.is_(None))
        ).scalars()
    )
