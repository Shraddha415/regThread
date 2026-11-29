"""Thread assignment (§6.6): assign, recompute, rebuild and split.

Definitions: a **strong edge** has confidence >= 0.8 (config), is not `similar`/`discusses`/`reports_on`,
joins two fact events, and is not a master document's `supersedes`. A thread is a connected component of
fact events over strong edges; non-fact events (editorial, community) never root or merge a thread, they
attach as leaves.

Resolutions of spec findings (all in decision.md):

* **Root** (F082, F080): the earliest-published *addressed* fact member (circular, master direction/circular,
  notification, draft), else the earliest fact member; ties on `published_at` break on the event id. It is
  recomputed on every membership change, and exactly one member has role `root`.
* **Merge survivor** (F080): the thread whose root sorts first, not "oldest by created_at".
* **current_effective_date** (F071): an ordered fold over fact members by `(published_at, id)`; a `withdrawal`
  clears it (a withdrawn requirement must not keep advertising a dead deadline), a root/amendment/extension with
  a usable date sets it. `settled` also fires when the date is NULL.
* **Leaves** (F081, F088): a full replace of the event's memberships; the attach threshold is per link type
  in `config/linking.yaml` (community 0.35, the rest 0.45).
* **Split** (F085): the edges that crossed the split are marked suppressed, so neither `assign` nor `rebuild`
  re-merges what a person separated.

Every write goes through `db/repo/threads.py` and writes only fields that differ, so running a stage twice
changes nothing (§13.4-8).
"""

from __future__ import annotations

import datetime as dt
import uuid
from collections.abc import Iterable
from dataclasses import dataclass, field

from sqlalchemy.orm import Session

from regthreads import features
from regthreads.config_loader import LinkingFile, ThreadThresholds, load_linking
from regthreads.db.models import (
    AlertKind,
    ChangeType,
    DocKind,
    Event,
    MemberRole,
    SourceType,
    Thread,
    ThreadStatus,
    Vertical,
)
from regthreads.db.repo import alerts as alerts_repo
from regthreads.db.repo import pipeline_state
from regthreads.db.repo import threads as repo
from regthreads.ist import to_ist_date
from regthreads.logging import get_logger
from regthreads.stage import StageReport

log = get_logger(__name__)

ADDRESSED = frozenset(
    {DocKind.CIRCULAR, DocKind.MASTER_DIRECTION, DocKind.MASTER_CIRCULAR, DocKind.NOTIFICATION, DocKind.DRAFT}
)
ROLE_BY_CHANGE = {
    ChangeType.EXTENSION: MemberRole.EXTENSION,
    ChangeType.AMENDMENT: MemberRole.AMENDMENT,
    ChangeType.WITHDRAWAL: MemberRole.WITHDRAWAL,
    ChangeType.CLARIFICATION: MemberRole.CLARIFICATION,
}
DATE_ROLES = (MemberRole.ROOT, MemberRole.AMENDMENT, MemberRole.EXTENSION)
NO_DATE_KINDS = ("unknown", "not_applicable")
THREAD_WATERMARK_KEY = "thread.watermark"


def order_key(event: Event) -> tuple[dt.datetime, str]:
    """The one total order used everywhere (F080): published_at, then id."""
    return event.published_at, str(event.id)


def pick_root(fact_events: Iterable[Event]) -> Event:
    events = sorted(fact_events, key=order_key)
    addressed = [e for e in events if e.doc_kind in ADDRESSED]
    return (addressed or events)[0]


def role_for(event: Event, root_id: uuid.UUID, implementers: set[uuid.UUID]) -> MemberRole:
    if event.id == root_id:
        return MemberRole.ROOT
    if event.change_type in ROLE_BY_CHANGE:
        return ROLE_BY_CHANGE[event.change_type]
    if event.doc_kind == DocKind.PRESS_RELEASE:
        return MemberRole.ANNOUNCEMENT
    if event.issuer == "NPCI" and event.id in implementers:
        return MemberRole.IMPLEMENTATION
    if event.source_type in (SourceType.EXCHANGE, SourceType.COMPANY):
        return MemberRole.COMPANY_RESPONSE
    return MemberRole.RELATED


@dataclass(frozen=True)
class DateState:
    date: dt.date | None
    source_event_id: uuid.UUID | None


def effective_fold(
    members: Iterable[tuple[MemberRole, Event]],
) -> tuple[DateState, list[tuple[dt.date, uuid.UUID, dt.datetime]]]:
    """F071: fold over fact members by (published_at, id). Returns the final state and the history of dates
    that were set (``(date, set_by_event_id, set_at)``, derived rather than stored: F074/F079)."""
    state = DateState(None, None)
    history: list[tuple[dt.date, uuid.UUID, dt.datetime]] = []
    for role, event in sorted(members, key=lambda m: order_key(m[1])):
        if role == MemberRole.WITHDRAWAL:
            state = DateState(None, None)
        elif (
            role in DATE_ROLES
            and event.effective_date is not None
            and event.effective_date_kind.value not in NO_DATE_KINDS
        ):
            state = DateState(event.effective_date, event.id)
            history.append((event.effective_date, event.id, event.published_at))
    return state, history


# --------------------------------------------------------------------------- recompute
def recompute(session: Session, thread_id: uuid.UUID, cfg: ThreadThresholds, *, today: dt.date | None = None) -> bool:
    """Bring one thread's derived fields and its members' roles in line with its membership. ``True`` if any
    stored value changed. A thread with no members is deleted."""
    thread = repo.get(session, thread_id)
    if thread is None:
        return False
    rows = repo.member_rows(session, thread_id)
    if not rows:
        repo.delete_thread(session, thread_id)
        return True
    fact = [e for _m, e in rows if e.is_fact_source]
    everyone = [e for _m, e in rows]
    if not fact:  # a thread of leaves only has lost its facts; it cannot exist
        for _m, e in rows:
            repo.replace_memberships(session, e.id, [])
        repo.delete_thread(session, thread_id)
        return True

    root = pick_root(fact)
    fact_ids = {e.id for e in fact}
    implementers = repo.implements_sources(session, [e.id for e in fact if e.issuer == "NPCI"])
    best: dict[uuid.UUID, tuple[float, int]] = {}
    for edge in repo.strong_edges(session, cfg.strong_min_confidence, fact_ids):
        if edge.src in fact_ids and edge.dst in fact_ids:
            for endpoint in (edge.src, edge.dst):
                cur = best.get(endpoint)
                if cur is None or (edge.confidence, -edge.id) > (cur[0], -cur[1]):
                    best[endpoint] = (edge.confidence, edge.id)

    changed = False
    roles: dict[uuid.UUID, MemberRole] = {}
    for member, event in rows:
        if not event.is_fact_source:
            continue
        role = role_for(event, root.id, implementers)
        roles[event.id] = role
        conf, via = (
            (1.0, None) if event.id == root.id else best.get(event.id, (member.confidence, member.attached_via_link_id))
        )
        changed |= repo.set_role(session, thread_id, event.id, role, conf, via)

    state, _history = effective_fold([(roles[e.id], e) for e in fact])
    last = max(e.published_at for e in everyone)
    first = min(e.published_at for e in everyone)
    today = today or to_ist_date(dt.datetime.now(dt.UTC))
    quiet = to_ist_date(last) < today - dt.timedelta(days=cfg.settled_after_days)
    dead = state.date is None or state.date < today - dt.timedelta(days=cfg.settled_after_days)
    order = {v: i for i, v in enumerate(Vertical)}
    verticals = sorted({v for e in everyone for v in e.verticals}, key=lambda v: order[v])
    values = {
        "title": root.title,
        "root_event_id": root.id,
        "member_count": len(rows),
        "issuers": sorted({e.issuer for e in fact}),
        "verticals": verticals,
        "first_event_at": first,
        "last_event_at": last,
        "current_effective_date": state.date,
        "current_effective_date_source_event_id": state.source_event_id,
        "status": ThreadStatus.SETTLED if (quiet and dead) else ThreadStatus.OPEN,
    }
    stale_if = ("title", "root_event_id", "member_count", "current_effective_date", "last_event_at")
    if any(getattr(thread, k) != values[k] for k in stale_if):
        values["summary_stale"] = True
    return repo.update_thread(session, thread, values) or changed


# --------------------------------------------------------------------------- assign
def _thread_root_key(session: Session, thread_id: uuid.UUID) -> tuple[dt.datetime, str]:
    thread = repo.get(session, thread_id)
    root = session.get(Event, thread.root_event_id) if thread else None
    return order_key(root) if root else (dt.datetime.max.replace(tzinfo=dt.UTC), str(thread_id))


def _strongest_neighbour_thread(
    session: Session, event: Event, edges: list[repo.Edge], neighbours: dict[uuid.UUID, Event]
) -> uuid.UUID | None:
    """The thread of the neighbour joined by the highest-confidence strong edge (ties: earliest root, then id)."""
    ranked = []
    for e in edges:
        other = neighbours.get(e.dst if e.src == event.id else e.src)
        if other is not None and other.thread_id is not None:
            ranked.append(
                (-e.confidence, _thread_root_key(session, other.thread_id), str(other.thread_id), other.thread_id)
            )
    return min(ranked)[3] if ranked else None


def assign_fact(session: Session, event: Event, cfg: LinkingFile) -> set[uuid.UUID]:
    """§6.6, fact branch. Returns the ids of the threads touched."""
    t = cfg.threads
    edges = repo.strong_edges(session, t.strong_min_confidence, [event.id])
    neighbour_ids = {x for e in edges for x in (e.src, e.dst)} - {event.id}
    neighbours = {n.id: n for n in (session.get(Event, i) for i in sorted(neighbour_ids, key=str)) if n is not None}
    own = event.thread_id
    candidate_threads = {n.thread_id for n in neighbours.values() if n.thread_id is not None}
    if own is not None:
        candidate_threads.add(own)

    if not candidate_threads:
        thread = repo.create(session, event.title, event.id)
        repo.replace_memberships(session, event.id, [(thread.id, MemberRole.ROOT, 1.0, None)])
        recompute(session, thread.id, t)
        return {thread.id}

    ordered = sorted(candidate_threads, key=lambda tid: _thread_root_key(session, tid))
    survivor = ordered[0]
    touched = set(ordered)
    target = survivor
    if len(ordered) > 1:
        total = sum(repo.member_count(session, tid) for tid in ordered) + (0 if own in candidate_threads else 1)
        if total > t.max_members:
            # §6.6: refuse; keep separate. The event stays where it is, or joins its strongest neighbour's thread.
            alerts_repo.raise_once(
                session,
                AlertKind.MERGE_REFUSED,
                f"merging {len(ordered)} threads would give {total} members (cap {t.max_members}); "
                f"triggered by event {event.id}",
                key="-".join(str(x)[:8] for x in ordered),
            )
            repo.log_refused_merge(
                session, survivor, ordered[1], {"total": total, "cap": t.max_members, "event_id": str(event.id)}
            )
            log.warning("threads.merge_refused", event_id=str(event.id), total=total)
            if own is not None:
                target = own
            else:
                target = _strongest_neighbour_thread(session, event, edges, neighbours) or survivor
        else:
            via = edges[0].id if edges else None
            for absorbed in ordered[1:]:
                moved = repo.move_members(session, absorbed, survivor)
                repo.log_merge(
                    session, survivor, absorbed, {"via_link_id": via, "moved_event_ids": [str(m) for m in moved]}
                )
                repo.delete_thread(session, absorbed)
    memberships = repo.memberships(session, event.id)
    if not any(m.thread_id == target for m in memberships) or len(memberships) != 1:
        conf = max((e.confidence for e in edges), default=1.0)
        via_id = max(edges, key=lambda e: (e.confidence, -e.id)).id if edges else None
        repo.replace_memberships(session, event.id, [(target, MemberRole.RELATED, conf, via_id)])
    for tid in touched:
        recompute(session, tid, t)
    return touched


def assign_leaf(session: Session, event: Event, cfg: LinkingFile) -> set[uuid.UUID]:
    """§6.6, leaf branch with F081's full replace and F088's per-type thresholds."""
    t = cfg.threads
    before = {m.thread_id for m in repo.memberships(session, event.id)}
    best: dict[uuid.UUID, float] = {}
    for link, thread_id, _pub in repo.leaf_edges(session, event.id):
        if link.confidence >= t.leaf_threshold(link.link_type.value):
            best[thread_id] = max(best.get(thread_id, 0.0), link.confidence)
    ranked = sorted(best.items(), key=lambda kv: (-kv[1], _thread_root_key(session, kv[0]), str(kv[0])))
    targets: list[tuple[uuid.UUID, MemberRole, float, int | None]] = []
    role = MemberRole.COMMUNITY if event.source_type == SourceType.COMMUNITY else MemberRole.EDITORIAL
    for rank, (thread_id, conf) in enumerate(ranked[:2]):
        if rank == 0 or conf >= t.second_thread_min_confidence:  # top-1 always, top-2 only if strong enough
            targets.append((thread_id, role, conf, None))
    current = {m.thread_id for m in repo.memberships(session, event.id)}
    if {x[0] for x in targets} != current or event.thread_id != (targets[0][0] if targets else None):
        repo.replace_memberships(session, event.id, targets)
    touched = before | {x[0] for x in targets}
    for tid in touched:
        recompute(session, tid, t)
    return touched


def is_attacher(event: Event) -> bool:
    return event.is_fact_source and event.source_type in repo.ATTACHER_TYPES


def assign_attacher(session: Session, event: Event, cfg: LinkingFile) -> set[uuid.UUID]:
    """F098: an exchange filing or company post is a fact event, but its edges (`company_response` 0.55-0.75, `cites`)
    are leaf-strength. It attaches to the thread of the regulatory document it responds to - at the per-type
    threshold, best edge first - and never merges two threads. With nothing to respond to it roots a thread of its
    own."""
    t = cfg.threads
    before = {m.thread_id for m in repo.memberships(session, event.id)}
    best: tuple[float, uuid.UUID] | None = None
    for link, thread_id, _pub in repo.leaf_edges(session, event.id):
        if link.confidence >= t.leaf_threshold(link.link_type.value) and (
            best is None or (link.confidence, str(thread_id)) > (best[0], str(best[1]))
        ):
            best = (link.confidence, thread_id)
    if best is not None:
        if {m.thread_id for m in repo.memberships(session, event.id)} != {best[1]}:
            repo.replace_memberships(session, event.id, [(best[1], MemberRole.COMPANY_RESPONSE, best[0], None)])
    elif not before:
        thread = repo.create(session, event.title, event.id)
        repo.replace_memberships(session, event.id, [(thread.id, MemberRole.ROOT, 1.0, None)])
        before = {thread.id}
    touched = before | ({best[1]} if best else set())
    for tid in touched:
        recompute(session, tid, t)
    return touched


def recompute_for_event(session: Session, event: Event, cfg: LinkingFile | None = None) -> int:
    """A reviewer's correction or a re-extraction changed this event's date or kind; the threads it belongs to
    follow (review §6.6: they used to be recomputed only when their membership changed). Returns how many."""
    session.flush()
    session.refresh(event)  # a core UPDATE (write_llm) leaves the loaded object stale
    ids = {m.thread_id for m in repo.memberships(session, event.id)}
    thresholds = (cfg or load_linking()).threads
    for thread_id in ids:
        recompute(session, thread_id, thresholds)
    return len(ids)


def refresh_open(session: Session, *, today: dt.date | None = None, cfg: LinkingFile | None = None) -> int:
    """Re-derive every open thread. `settled` depends on the date, not only on membership, so a thread that simply
    went quiet is never revisited by the incremental stage; the daily job calls this. Returns how many changed."""
    thresholds = (cfg or load_linking()).threads
    return sum(recompute(session, tid, thresholds, today=today) for tid in repo.open_thread_ids(session))


def assign(session: Session, event: Event, cfg: LinkingFile | None = None) -> set[uuid.UUID]:
    cfg = cfg or load_linking()
    if is_attacher(event):
        return assign_attacher(session, event, cfg)
    return assign_fact(session, event, cfg) if event.is_fact_source else assign_leaf(session, event, cfg)


def run(session: Session, *, cfg: LinkingFile | None = None, limit: int = 500) -> StageReport:
    """The incremental *thread* stage (§2.2)."""
    if not features.is_enabled(session, "threading"):
        log.info("threads.skipped", reason="feature 'threading' is switched off")
        return StageReport("thread", skipped=True)
    cfg = cfg or load_linking()
    state = pipeline_state.get(session, THREAD_WATERMARK_KEY) or {}
    mark = dt.datetime.fromisoformat(state["edges"]) if state.get("edges") else None
    newest = repo.newest_edge_time(session)
    batch = repo.thread_candidates(session, mark, limit)
    touched: set[uuid.UUID] = set()
    for event in batch:
        touched |= assign(session, event, cfg)
    if newest is not None and len(batch) < limit:
        pipeline_state.set_(session, THREAD_WATERMARK_KEY, {"edges": newest.isoformat()})
    return StageReport("thread", counts={"events": len(batch), "threads_touched": len(touched)})


# --------------------------------------------------------------------------- rebuild
class _UnionFind:
    def __init__(self) -> None:
        self.parent: dict[uuid.UUID, uuid.UUID] = {}
        self.size: dict[uuid.UUID, int] = {}

    def add(self, x: uuid.UUID) -> None:
        self.parent.setdefault(x, x)
        self.size.setdefault(x, 1)

    def find(self, x: uuid.UUID) -> uuid.UUID:
        while self.parent[x] != x:
            self.parent[x] = self.parent[self.parent[x]]
            x = self.parent[x]
        return x

    def union(self, a: uuid.UUID, b: uuid.UUID, cap: int) -> bool:
        ra, rb = self.find(a), self.find(b)
        if ra == rb:
            return True
        if self.size[ra] + self.size[rb] > cap:
            return False
        # deterministic: the smaller id becomes the representative
        keep, drop = (ra, rb) if str(ra) < str(rb) else (rb, ra)
        self.parent[drop] = keep
        self.size[keep] += self.size[drop]
        return True


def rebuild(
    session: Session, *, cfg: LinkingFile | None = None, thread_ids: Iterable[uuid.UUID] | None = None
) -> StageReport:
    """Recompute threads from strong edges (F084). Components are found with union-find over strong edges in a
    deterministic order, then **reconciled** with the existing threads: a component keeps the existing thread that
    holds its root (else the one sharing most members), so thread ids and summaries survive and a second rebuild
    changes nothing. With ``thread_ids`` only the members of those threads are considered."""
    cfg = cfg or load_linking()
    t = cfg.threads
    scope = set(thread_ids) if thread_ids is not None else None
    every = repo.all_fact_events(session)
    if scope is not None:
        every = [e for e in every if e.thread_id in scope]
    attachers = [e for e in every if is_attacher(e)]
    events = [e for e in every if not is_attacher(e)]
    by_id = {e.id: e for e in events}
    uf = _UnionFind()
    for e in events:
        uf.add(e.id)
    refused = 0
    for edge in repo.strong_edges(session, t.strong_min_confidence, list(by_id) or None):
        if edge.src in by_id and edge.dst in by_id and not uf.union(edge.src, edge.dst, t.max_members):
            refused += 1
            src_thread, dst_thread = by_id[edge.src].thread_id, by_id[edge.dst].thread_id
            if src_thread and dst_thread and src_thread != dst_thread:
                repo.log_refused_merge(
                    session, src_thread, dst_thread, {"rebuild": True, "edge_id": edge.id, "cap": t.max_members}
                )
            alerts_repo.raise_once(
                session, AlertKind.MERGE_REFUSED, f"rebuild: edge {edge.id} would exceed {t.max_members} members",
                key=f"edge{edge.id}",
            )  # fmt: skip
    components: dict[uuid.UUID, list[Event]] = {}
    for e in events:
        components.setdefault(uf.find(e.id), []).append(e)

    touched: set[uuid.UUID] = set()
    old_threads: set[uuid.UUID] = {e.thread_id for e in events if e.thread_id}
    ordered = sorted(components.values(), key=lambda c: order_key(pick_root(c)))
    existing_of: list[dict[uuid.UUID, int]] = []
    for comp in ordered:
        existing: dict[uuid.UUID, int] = {}
        for e in comp:
            if e.thread_id:
                existing[e.thread_id] = existing.get(e.thread_id, 0) + 1
        existing_of.append(existing)
    homes: list[uuid.UUID | None] = [None] * len(ordered)
    claimed: set[uuid.UUID] = set()
    # pass 1: a component keeps the existing thread whose root it still has
    for i, comp in enumerate(ordered):
        root = pick_root(comp)
        for tid in sorted(existing_of[i], key=str):
            thread = repo.get(session, tid)
            if tid not in claimed and thread is not None and thread.root_event_id == root.id:
                homes[i] = tid
                claimed.add(tid)
                break
    # pass 2: otherwise an unclaimed thread it shares members with (most members first), otherwise a new one
    for i, comp in enumerate(ordered):
        if homes[i] is not None:
            continue
        free = [tid for tid in existing_of[i] if tid not in claimed]
        if free:
            homes[i] = sorted(free, key=lambda tid: (-existing_of[i][tid], _thread_root_key(session, tid), str(tid)))[0]
        else:
            root = pick_root(comp)
            homes[i] = repo.create(session, root.title, root.id).id
        claimed.add(homes[i])  # type: ignore[arg-type]
    for i, comp in enumerate(ordered):
        home = homes[i]
        assert home is not None
        moved_from = {e.id: e.thread_id for e in comp}
        for e in comp:
            current = repo.memberships(session, e.id)
            if len(current) != 1 or current[0].thread_id != home:
                repo.replace_memberships(session, e.id, [(home, MemberRole.RELATED, 1.0, None)])
        for other in existing_of[i]:
            if other != home and len(existing_of[i]) > 1:
                repo.log_merge(
                    session,
                    home,
                    other,
                    {"rebuild": True, "moved_event_ids": [str(eid) for eid, old in moved_from.items() if old == other]},
                )
        touched.add(home)

    for filing in attachers:  # after the components exist, so there is a thread to respond to
        touched |= assign_attacher(session, filing, cfg)
    for leaf in repo.leaves_with_edges(session, scope):
        touched |= assign_leaf(session, leaf, cfg)
    for tid in sorted(touched | old_threads, key=str):
        recompute(session, tid, t)  # deletes a thread that lost every member
    return StageReport("thread_rebuild", counts={"events": len(events), "threads": len(touched), "refused": refused})


# --------------------------------------------------------------------------- split
class SplitError(ValueError):
    pass


def split(
    session: Session, thread_id: uuid.UUID, event_ids: Iterable[uuid.UUID], *, cfg: LinkingFile | None = None
) -> Thread:
    """Move events into a new thread rooted on the earliest fact event among them (§7). The edges that crossed
    the split are suppressed (F085) so the next tick or rebuild does not undo it."""
    cfg = cfg or load_linking()
    wanted = set(event_ids)
    rows = repo.member_rows(session, thread_id)
    moving = [e for m, e in rows if e.id in wanted]
    staying = [e for m, e in rows if e.id not in wanted]
    moving_fact = [e for e in moving if e.is_fact_source]
    if not moving_fact:
        raise SplitError("no fact event among the given ids")
    if not staying or not any(e.is_fact_source for e in staying):
        raise SplitError("a split must leave at least one fact event in the original thread")
    root = pick_root(moving_fact)
    new = repo.create(session, root.title, root.id)
    repo.suppress_edges_between(session, [e.id for e in moving_fact], [e.id for e in staying if e.is_fact_source])
    for e in moving:
        repo.replace_memberships(session, e.id, [(new.id, MemberRole.RELATED, 1.0, None)])
    recompute(session, new.id, cfg.threads)
    recompute(session, thread_id, cfg.threads)
    return new


# --------------------------------------------------------------------------- backtest (§11.4)
@dataclass
class BacktestReport:
    by_month: dict[str, list[Thread]]
    pending_references: int
    merges_refused: int
    oversized: list[Thread]
    confirmed: dict[str, str] = field(default_factory=dict)

    def render(self, since: dt.date) -> str:
        lines = [f"thread backtest since {since}"]
        if not self.by_month:
            lines.append("no thread with two or more issuers among its fact members.")
        months_met = 0
        for month, found in sorted(self.by_month.items()):
            done = sum(str(t.id) in self.confirmed for t in found)
            months_met += done > 0
            lines.append(f"{month}: {len(found)} multi-issuer thread(s), {done} confirmed by a person")
            lines += [
                f"    {t.id}  {'+'.join(t.issuers)}  {t.member_count} members  "
                f"{'confirmed' if str(t.id) in self.confirmed else 'UNCONFIRMED'}  {t.title[:60]}"
                for t in found
            ]
        lines.append(f"months with at least one confirmed cross-regulator thread: {months_met} of {len(self.by_month)}")
        lines.append(f"pending references unresolved: {self.pending_references}")
        lines.append(f"merges refused (thread_merges rows): {self.merges_refused}")
        lines.append(f"threads over 20 members (over-merging candidates): {len(self.oversized)}")
        lines += [f"    {t.id}  {t.member_count} members  {t.title[:60]}" for t in self.oversized]
        lines.append("Confirm a thread with `regthreads threads confirm <id>` after reading it against its sources.")
        return "\n".join(lines)


def backtest(session: Session, since: dt.date) -> BacktestReport:
    from regthreads.db.repo import citations as citations_repo
    from regthreads.ist import ist_midnight

    by_month: dict[str, list[Thread]] = {}
    for thread, published in repo.multi_issuer_threads(session, ist_midnight(since).astimezone(dt.UTC)):
        by_month.setdefault(to_ist_date(published).strftime("%Y-%m"), []).append(thread)
    refused = repo.count_refused_merges(session)
    return BacktestReport(
        by_month, citations_repo.count_open_pending(session), refused, repo.oversized(session, 20),
        pipeline_state.confirmed_threads(session),
    )  # fmt: skip
