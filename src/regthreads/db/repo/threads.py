"""SQL for `threads` and `thread_members` (§6.6, §7): reads for the UI and API, writes for threading."""

from __future__ import annotations

import datetime as dt
import uuid
from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass
from typing import Any

from sqlalchemy import and_, case, delete, func, literal, or_, select, update
from sqlalchemy.dialects.postgresql import JSONB, insert
from sqlalchemy.orm import Session, aliased

from regthreads.db.models import (
    DocKind,
    Event,
    EventLink,
    ExtractionStatus,
    LinkType,
    LlmCall,
    MemberRole,
    SourceType,
    Thread,
    ThreadMember,
    ThreadMerge,
    ThreadStatus,
)

#: §6.6: edges of these types never make a strong edge.
WEAK_TYPES = (LinkType.SIMILAR, LinkType.DISCUSSES, LinkType.REPORTS_ON)
MASTER_KINDS = (DocKind.MASTER_DIRECTION, DocKind.MASTER_CIRCULAR)
#: Fact events from these sources respond to a regulatory thread rather than form one (F098).
ATTACHER_TYPES = (SourceType.EXCHANGE, SourceType.COMPANY)
_THREADABLE = (ExtractionStatus.RULES_DONE, ExtractionStatus.LLM_DONE, ExtractionStatus.REVIEWED)


# ===========================================================================  reads
def get(session: Session, thread_id: uuid.UUID) -> Thread | None:
    return session.get(Thread, thread_id)


def by_ids(session: Session, ids: set[uuid.UUID]) -> dict[uuid.UUID, Thread]:
    if not ids:
        return {}
    return {t.id: t for t in session.execute(select(Thread).where(Thread.id.in_(ids))).scalars()}


def members(session: Session, thread_id: uuid.UUID) -> list[tuple[ThreadMember, Event, EventLink | None]]:
    """A thread's timeline, oldest first, each member with the edge that attached it."""
    stmt = (
        select(ThreadMember, Event, EventLink)
        .join(Event, ThreadMember.event_id == Event.id)
        .outerjoin(EventLink, ThreadMember.attached_via_link_id == EventLink.id)
        .where(ThreadMember.thread_id == thread_id)
        .order_by(Event.published_at, Event.id)
    )
    return [(m, e, link) for m, e, link in session.execute(stmt).all()]


@dataclass(frozen=True)
class ThreadFilter:
    since: dt.datetime | None = None  # on last_event_at, inclusive (UTC instant)
    until: dt.datetime | None = None  # exclusive
    status: str | None = None
    issuer: str | None = None  # any member
    vertical: str | None = None
    min_members: int = 1


def api_list(
    session: Session, f: ThreadFilter, *, before: tuple[dt.datetime, uuid.UUID] | None, limit: int
) -> list[Thread]:
    """Newest activity first, cursor on ``(last_event_at, id)``."""
    stmt = select(Thread).where(Thread.member_count >= f.min_members, Thread.last_event_at.is_not(None))
    if f.since is not None:
        stmt = stmt.where(Thread.last_event_at >= f.since)
    if f.until is not None:
        stmt = stmt.where(Thread.last_event_at < f.until)
    if f.status:
        stmt = stmt.where(Thread.status == f.status)
    if f.issuer:
        stmt = stmt.where(Thread.issuers.contains([f.issuer]))
    if f.vertical:
        stmt = stmt.where(Thread.verticals.contains([f.vertical]))
    if before is not None:
        from sqlalchemy import tuple_

        stmt = stmt.where(tuple_(Thread.last_event_at, Thread.id) < tuple_(literal(before[0]), literal(before[1])))
    return list(session.execute(stmt.order_by(Thread.last_event_at.desc(), Thread.id.desc()).limit(limit)).scalars())


# ===========================================================================  strong edges (§6.6)
@dataclass(frozen=True)
class Edge:
    id: int
    src: uuid.UUID
    dst: uuid.UUID
    link_type: LinkType
    confidence: float
    src_published: dt.datetime
    dst_published: dt.datetime


def strong_edges(session: Session, min_confidence: float, event_ids: Collection[uuid.UUID] | None = None) -> list[Edge]:
    """§6.6 *strong edge*: ``confidence >= min``, a type that is not similar/discusses/reports_on, both ends
    fact events, not a master document's ``supersedes``, and not suppressed by an operator's split (F085).
    Deterministic order: ``(src published_at, src id, dst id, link id)``."""
    src, dst = aliased(Event), aliased(Event)
    stmt = (
        select(
            EventLink.id,
            EventLink.src_event_id,
            EventLink.dst_event_id,
            EventLink.link_type,
            EventLink.confidence,
            src.published_at,
            dst.published_at,
        )
        .join(src, src.id == EventLink.src_event_id)
        .join(dst, dst.id == EventLink.dst_event_id)
        .where(
            EventLink.confidence >= min_confidence,
            EventLink.link_type.not_in(WEAK_TYPES),
            src.is_fact_source,
            dst.is_fact_source,
            src.source_type.not_in(ATTACHER_TYPES),  # F098: a filing attaches, it never merges threads
            dst.source_type.not_in(ATTACHER_TYPES),
            func.coalesce(EventLink.evidence["suppressed"].astext, "false") != "true",
            ~and_(EventLink.link_type == LinkType.SUPERSEDES, src.doc_kind.in_(MASTER_KINDS)),
        )
        .order_by(src.published_at, EventLink.src_event_id, EventLink.dst_event_id, EventLink.id)
    )
    if event_ids is not None:
        ids = list(event_ids)
        if not ids:
            return []
        stmt = stmt.where(or_(EventLink.src_event_id.in_(ids), EventLink.dst_event_id.in_(ids)))
    return [Edge(*row) for row in session.execute(stmt).all()]


def leaf_edges(session: Session, event_id: uuid.UUID) -> list[tuple[EventLink, uuid.UUID, dt.datetime]]:
    """Edges from a non-fact event to fact events that already have a thread: ``(link, thread_id, target
    published_at)``."""
    rows = session.execute(
        select(EventLink, Event.thread_id, Event.published_at)
        .join(Event, Event.id == EventLink.dst_event_id)
        .where(EventLink.src_event_id == event_id, Event.is_fact_source, Event.thread_id.is_not(None))
    ).all()
    return [(link, tid, pub) for link, tid, pub in rows]


def thread_candidates(session: Session, watermark: dt.datetime | None, limit: int) -> list[Event]:
    """§2.2 *thread*: fact events with no thread, events at either end of an edge created after the
    watermark, and unthreaded non-fact events that have an edge. Oldest first, ties by id."""
    has_edge = select(EventLink.src_event_id).union(select(EventLink.dst_event_id))
    touched = has_edge
    if watermark is not None:
        touched = (
            select(EventLink.src_event_id)
            .where(EventLink.created_at > watermark)
            .union(select(EventLink.dst_event_id).where(EventLink.created_at > watermark))
        )
    stmt = (
        select(Event)
        .where(
            Event.extraction_status.in_(_THREADABLE),
            or_(
                and_(Event.is_fact_source, Event.thread_id.is_(None)),
                Event.id.in_(touched),
                and_(~Event.is_fact_source, Event.thread_id.is_(None), Event.id.in_(has_edge)),
            ),
        )
        .order_by(Event.published_at, Event.id)
        .limit(limit)
    )
    return list(session.execute(stmt).scalars())


def newest_edge_time(session: Session) -> dt.datetime | None:
    return session.execute(select(func.max(EventLink.created_at))).scalar_one_or_none()


def implements_sources(session: Session, event_ids: Iterable[uuid.UUID]) -> set[uuid.UUID]:
    ids = list(event_ids)
    if not ids:
        return set()
    return set(
        session.execute(
            select(EventLink.src_event_id).where(
                EventLink.link_type == LinkType.IMPLEMENTS, EventLink.src_event_id.in_(ids)
            )
        ).scalars()
    )


def all_fact_events(session: Session) -> list[Event]:
    return list(
        session.execute(
            select(Event)
            .where(Event.is_fact_source, Event.extraction_status.in_(_THREADABLE))
            .order_by(Event.published_at, Event.id)
        ).scalars()
    )


def leaves_with_edges(session: Session, thread_ids: Collection[uuid.UUID] | None = None) -> list[Event]:
    """Non-fact events that have an outgoing edge (all of them, or those currently in the given threads)."""
    stmt = select(Event).where(~Event.is_fact_source, Event.id.in_(select(EventLink.src_event_id)))
    if thread_ids is not None:
        stmt = stmt.where(
            Event.id.in_(select(ThreadMember.event_id).where(ThreadMember.thread_id.in_(list(thread_ids))))
        )
    return list(session.execute(stmt.order_by(Event.published_at, Event.id)).scalars())


# ===========================================================================  writes
def create(session: Session, title: str, root_event_id: uuid.UUID) -> Thread:
    thread = Thread(title=title, root_event_id=root_event_id)
    session.add(thread)
    session.flush()
    return thread


def member_rows(session: Session, thread_id: uuid.UUID) -> list[tuple[ThreadMember, Event]]:
    rows = session.execute(
        select(ThreadMember, Event)
        .join(Event, Event.id == ThreadMember.event_id)
        .where(ThreadMember.thread_id == thread_id)
        .order_by(Event.published_at, Event.id)
    ).all()
    return [(m, e) for m, e in rows]


def member_count(session: Session, thread_id: uuid.UUID) -> int:
    return int(
        session.execute(
            select(func.count()).select_from(ThreadMember).where(ThreadMember.thread_id == thread_id)
        ).scalar_one()
    )


def open_thread_ids(session: Session) -> list[uuid.UUID]:
    return list(session.execute(select(Thread.id).where(Thread.status == ThreadStatus.OPEN)).scalars())


def memberships(session: Session, event_id: uuid.UUID) -> list[ThreadMember]:
    return list(session.execute(select(ThreadMember).where(ThreadMember.event_id == event_id)).scalars())


def put_member(
    session: Session,
    thread_id: uuid.UUID,
    event_id: uuid.UUID,
    role: MemberRole,
    confidence: float,
    via_link_id: int | None,
) -> None:
    """Insert or update a membership; on conflict the higher confidence and its attaching link win (F081)."""
    stmt = insert(ThreadMember).values(
        thread_id=thread_id, event_id=event_id, role=role, confidence=confidence, attached_via_link_id=via_link_id
    )
    better = stmt.excluded.confidence > ThreadMember.confidence
    session.execute(
        stmt.on_conflict_do_update(
            index_elements=[ThreadMember.thread_id, ThreadMember.event_id],
            set_={
                "role": stmt.excluded.role,
                "confidence": func.greatest(stmt.excluded.confidence, ThreadMember.confidence),
                "attached_via_link_id": case(
                    (better, stmt.excluded.attached_via_link_id), else_=ThreadMember.attached_via_link_id
                ),
            },
        )
    )


def replace_memberships(
    session: Session, event_id: uuid.UUID, targets: Sequence[tuple[uuid.UUID, MemberRole, float, int | None]]
) -> None:
    """F081: a full replace of one event's memberships; ``events.thread_id`` follows the first target."""
    session.execute(delete(ThreadMember).where(ThreadMember.event_id == event_id))
    for thread_id, role, confidence, via in targets:
        session.add(
            ThreadMember(
                thread_id=thread_id, event_id=event_id, role=role, confidence=confidence, attached_via_link_id=via
            )
        )
    session.flush()
    session.execute(update(Event).where(Event.id == event_id).values(thread_id=targets[0][0] if targets else None))
    session.expire_all()


def set_role(
    session: Session, thread_id: uuid.UUID, event_id: uuid.UUID, role: MemberRole, confidence: float, via: int | None
) -> bool:
    row = session.get(ThreadMember, (thread_id, event_id))
    if row is None or (row.role, round(row.confidence, 4), row.attached_via_link_id) == (
        role,
        round(confidence, 4),
        via,
    ):
        return False
    row.role, row.confidence, row.attached_via_link_id = role, confidence, via
    session.flush()
    return True


def move_members(session: Session, from_thread: uuid.UUID, to_thread: uuid.UUID) -> list[uuid.UUID]:
    """Merge: every member of ``from_thread`` goes to ``to_thread`` (conflicts keep the higher confidence)."""
    moved: list[uuid.UUID] = []
    for member, _event in member_rows(session, from_thread):
        put_member(session, to_thread, member.event_id, member.role, member.confidence, member.attached_via_link_id)
        moved.append(member.event_id)
    session.execute(delete(ThreadMember).where(ThreadMember.thread_id == from_thread))
    if moved:
        session.execute(
            update(Event).where(Event.id.in_(moved), Event.thread_id == from_thread).values(thread_id=to_thread)
        )
    session.expire_all()
    return moved


def delete_thread(session: Session, thread_id: uuid.UUID) -> None:
    session.execute(delete(Thread).where(Thread.id == thread_id))
    session.expire_all()


def log_merge(session: Session, survivor: uuid.UUID, absorbed: uuid.UUID, reason: dict[str, Any]) -> None:
    session.add(ThreadMerge(survivor_id=survivor, absorbed_id=absorbed, reason=reason))
    session.flush()


REFUSED = ThreadMerge.reason["refused"].astext == "true"


def log_refused_merge(session: Session, survivor: uuid.UUID, absorbed: uuid.UUID, reason: dict[str, Any]) -> bool:
    """§6.6 / D-070 / F078: a merge the guardrail refused is a `thread_merges` row with ``reason.refused = true``
    (no new table), once per pair, so the backtest can count it. ``True`` if the row is new."""
    if session.execute(
        select(ThreadMerge.id).where(
            ThreadMerge.survivor_id == survivor, ThreadMerge.absorbed_id == absorbed, REFUSED
        ).limit(1)
    ).first():
        return False
    session.add(ThreadMerge(survivor_id=survivor, absorbed_id=absorbed, reason={**reason, "refused": True}))
    session.flush()
    return True


def count_refused_merges(session: Session) -> int:
    return int(session.execute(select(func.count()).select_from(ThreadMerge).where(REFUSED)).scalar_one())


def update_thread(session: Session, thread: Thread, values: dict[str, Any]) -> bool:
    """Write only the fields that differ, so recomputing an unchanged thread changes nothing (§13.4-8)."""
    changed = {k: v for k, v in values.items() if getattr(thread, k) != v}
    if changed:
        for key, value in changed.items():
            setattr(thread, key, value)
        thread.updated_at = dt.datetime.now(dt.UTC)
        session.flush()
    return bool(changed)


def suppress_edges_between(session: Session, left: Collection[uuid.UUID], right: Collection[uuid.UUID]) -> int:
    """F085: record a split's decision on the edges that crossed it, so neither assign nor rebuild re-merges."""
    a, b = list(left), list(right)
    if not a or not b:
        return 0
    result = session.execute(
        update(EventLink)
        .where(
            or_(
                and_(EventLink.src_event_id.in_(a), EventLink.dst_event_id.in_(b)),
                and_(EventLink.src_event_id.in_(b), EventLink.dst_event_id.in_(a)),
            )
        )
        .values(evidence=EventLink.evidence.op("||")(literal({"suppressed": True}, type_=JSONB)))
    )
    return int(getattr(result, "rowcount", 0) or 0)


def merges_for(session: Session, survivor: uuid.UUID) -> list[ThreadMerge]:
    return list(
        session.execute(
            select(ThreadMerge).where(ThreadMerge.survivor_id == survivor, ~REFUSED)  # refusals are not merges
        ).scalars()
    )


# ===========================================================================  summaries (§5.7)
def stale_for_summary(session: Session, day_start: dt.datetime, limit: int) -> list[Thread]:
    """Threads with ``summary_stale`` that have not had a successful summary call since ``day_start`` (at most
    one regeneration per thread per day). Threads with >= 2 issuers first, then newest activity."""
    done_today = select(LlmCall.thread_id).where(
        LlmCall.purpose == "thread_summary", LlmCall.status.in_(("ok", "schema_invalid")),
        LlmCall.created_at >= day_start,
        LlmCall.thread_id.is_not(None),
    )  # fmt: skip
    stmt = (
        select(Thread)
        .where(Thread.summary_stale, Thread.id.not_in(done_today))
        .order_by((func.cardinality(Thread.issuers) >= 2).desc(), Thread.last_event_at.desc(), Thread.id)
        .limit(limit)
    )
    return list(session.execute(stmt).scalars())


def write_summary(session: Session, thread_id: uuid.UUID, summary: str) -> None:
    session.execute(
        update(Thread)
        .where(Thread.id == thread_id)
        .values(summary=summary, summary_version=Thread.summary_version + 1, summary_stale=False)
    )
    session.expire_all()


# ===========================================================================  backtest report (§11.4)
def multi_issuer_threads(session: Session, since: dt.datetime) -> list[tuple[Thread, dt.datetime]]:
    """Threads with >= 2 distinct issuers among their fact members whose root was published on/after ``since``."""
    root = aliased(Event)
    rows = session.execute(
        select(Thread, root.published_at)
        .join(root, root.id == Thread.root_event_id)
        .where(func.cardinality(Thread.issuers) >= 2, root.published_at >= since)
        .order_by(root.published_at, Thread.id)
    ).all()
    return [(t, p) for t, p in rows]


def oversized(session: Session, over: int) -> list[Thread]:
    return list(
        session.execute(select(Thread).where(Thread.member_count > over).order_by(Thread.member_count.desc())).scalars()
    )
