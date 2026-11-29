"""§6.6 thread assignment: one test per rule, plus rebuild/split/idempotency. Edges are written directly."""

from __future__ import annotations

import datetime as dt

import pytest
from sqlalchemy import Engine, func, select
from sqlalchemy.orm import Session

from regthreads import features
from regthreads.config_loader import LinkingFile, ThreadThresholds, load_linking
from regthreads.db.models import (
    Alert,
    AlertKind,
    ChangeType,
    DocKind,
    EffectiveDateKind,
    Event,
    EventLink,
    ExtractionStatus,
    LinkOrigin,
    LinkType,
    MemberRole,
    SourceType,
    Thread,
    ThreadMember,
    ThreadMerge,
    ThreadStatus,
)
from regthreads.db.repo import citations as citations_repo
from regthreads.db.repo import threads as repo
from regthreads.link import threads as th
from tests.integration.factories import make_event, make_source

pytestmark = pytest.mark.integration

BASE = dt.datetime(2026, 9, 1, 6, 0, tzinfo=dt.UTC)
TODAY = dt.date(2026, 10, 15)


def fact(s: Session, source: object, title: str, day: int, **kw: object) -> Event:
    kw.setdefault("status", ExtractionStatus.RULES_DONE)
    return make_event(s, source, title=title, published_at=BASE + dt.timedelta(days=day), **kw)  # type: ignore[arg-type]


def link(s: Session, a: Event, b: Event, kind: LinkType = LinkType.CITES, conf: float = 0.95) -> None:
    citations_repo.upsert_link(s, a.id, b.id, kind, conf, LinkOrigin.RULE, {})


def thread_of(s: Session, e: Event) -> Thread:
    s.refresh(e)
    assert e.thread_id is not None
    t = s.get(Thread, e.thread_id)
    assert t is not None
    return t


def roles(s: Session, t: Thread) -> dict[str, str]:
    rows = s.execute(select(ThreadMember, Event).join(Event).where(ThreadMember.thread_id == t.id)).all()
    return {e.title: m.role.value for m, e in rows}


def snapshot(s: Session) -> list[tuple[object, ...]]:
    s.expire_all()
    members = s.execute(
        select(ThreadMember.thread_id, ThreadMember.event_id, ThreadMember.role, ThreadMember.confidence)
        .order_by(ThreadMember.event_id)
    ).all()
    threads = s.execute(
        select(Thread.id, Thread.root_event_id, Thread.member_count, Thread.current_effective_date, Thread.status,
               Thread.summary_stale, Thread.updated_at).order_by(Thread.id)
    ).all()  # fmt: skip
    return [tuple(m) for m in members] + [tuple(t) for t in threads]


def assert_one_root(s: Session, t: Thread) -> None:
    """F080: exactly one member has role=root and it is threads.root_event_id."""
    root_rows = s.execute(select(ThreadMember).where(ThreadMember.thread_id == t.id, ThreadMember.role == MemberRole.ROOT)).scalars().all()
    assert [r.event_id for r in root_rows] == [t.root_event_id]


@pytest.fixture
def world(clean_db: Engine):  # type: ignore[no-untyped-def]
    with Session(bind=clean_db) as s:
        yield s, make_source(s), make_source(s, "sebi_rss", issuer="SEBI"), make_source(s, "npci_upi", issuer="NPCI")


# --------------------------------------------------------------------------- the rules
def test_a_fact_event_with_no_neighbours_starts_a_thread(world) -> None:  # type: ignore[no-untyped-def]
    s, rbi, *_ = world
    a = fact(s, rbi, "Alone", 0)
    assert th.run(s).counts == {"events": 1, "threads_touched": 1}
    t = thread_of(s, a)
    assert (t.root_event_id, t.title, t.member_count) == (a.id, "Alone", 1) and roles(s, t) == {"Alone": "root"}
    assert_one_root(s, t)
    assert t.status == ThreadStatus.OPEN and t.summary_stale is True


def test_a_strong_edge_makes_it_join_the_neighbours_thread_with_the_right_role(world) -> None:  # type: ignore[no-untyped-def]
    s, rbi, *_ = world
    a = fact(s, rbi, "Original", 0)
    b = fact(s, rbi, "Amendment", 2, change_type=ChangeType.AMENDMENT)
    c = fact(s, rbi, "Clarification", 4, change_type=ChangeType.CLARIFICATION)
    link(s, b, a, LinkType.AMENDS)
    link(s, c, b, LinkType.CLARIFIES)
    th.run(s)
    t = thread_of(s, a)
    assert thread_of(s, b).id == thread_of(s, c).id == t.id and t.member_count == 3
    assert roles(s, t) == {"Original": "root", "Amendment": "amendment", "Clarification": "clarification"}
    assert_one_root(s, t)
    assert s.execute(select(func.count()).select_from(Thread)).scalar_one() == 1


def test_an_event_that_bridges_two_threads_merges_them_into_the_earlier_rooted_one(world) -> None:  # type: ignore[no-untyped-def]
    s, rbi, *_ = world
    a = fact(s, rbi, "A root", 0)
    b = fact(s, rbi, "B root", 1)
    th.run(s)
    assert thread_of(s, a).id != thread_of(s, b).id
    survivor_id, absorbed_id = thread_of(s, a).id, thread_of(s, b).id
    c = fact(s, rbi, "Bridge", 5)
    link(s, c, a)
    link(s, c, b)
    th.run(s)
    t = thread_of(s, c)
    assert thread_of(s, a).id == thread_of(s, b).id == t.id == survivor_id  # F080: the root that sorts first survives
    assert t.member_count == 3 and s.get(Thread, absorbed_id) is None
    assert_one_root(s, t)
    assert roles(s, t)["B root"] != "root"  # the absorbed root is demoted
    (merge,) = s.execute(select(ThreadMerge)).scalars().all()
    assert (merge.survivor_id, merge.absorbed_id) == (survivor_id, absorbed_id)
    assert merge.reason["moved_event_ids"] == [str(b.id)] and merge.reason["via_link_id"] is not None


def test_a_merge_that_would_exceed_the_cap_is_refused_and_alerted(world) -> None:  # type: ignore[no-untyped-def]
    s, rbi, *_ = world
    cap3 = LinkingFile(threads=ThreadThresholds(max_members=3))
    assert load_linking().threads.max_members == 60  # the shipped cap
    a1, a2 = fact(s, rbi, "A1", 0), fact(s, rbi, "A2", 1)
    b1, b2 = fact(s, rbi, "B1", 2), fact(s, rbi, "B2", 3)
    link(s, a2, a1)
    link(s, b2, b1)
    th.run(s, cfg=cap3)
    ta, tb = thread_of(s, a1).id, thread_of(s, b1).id
    assert ta != tb
    bridge = fact(s, rbi, "Bridge", 9)
    link(s, bridge, a1)
    link(s, bridge, b1, conf=0.85)
    th.run(s, cfg=cap3)
    assert {thread_of(s, e).id for e in (a1, a2)} == {ta} and {thread_of(s, e).id for e in (b1, b2)} == {tb}  # kept separate
    assert thread_of(s, bridge).id == ta  # joined its strongest neighbour (0.95 > 0.85)
    (alert,) = s.execute(select(Alert)).scalars().all()
    assert alert.kind == AlertKind.MERGE_REFUSED and "cap 3" in alert.message
    assert s.execute(select(func.count()).select_from(ThreadMerge)).scalar_one() == 1  # the refusal, logged (D-156)
    assert repo.count_refused_merges(s) == 1 and repo.merges_for(s, ta) == []  # ... and it is not a merge
    th.run(s, cfg=cap3)  # a re-run neither merges nor duplicates the alert or the refusal row
    assert s.execute(select(func.count()).select_from(Alert)).scalar_one() == 1
    assert repo.count_refused_merges(s) == 1


def test_an_extension_moves_the_current_date_but_never_the_roots_own(world) -> None:  # type: ignore[no-untyped-def]
    s, rbi, *_ = world
    root = fact(s, rbi, "Original", 0, effective_date=dt.date(2026, 10, 1), effective_date_kind=EffectiveDateKind.EXPLICIT)
    ext = fact(s, rbi, "Extension", 20, change_type=ChangeType.EXTENSION, effective_date=dt.date(2027, 1, 1),
               effective_date_kind=EffectiveDateKind.EXPLICIT)  # fmt: skip
    link(s, ext, root, LinkType.EXTENDS)
    th.run(s)
    t = thread_of(s, root)
    assert (t.current_effective_date, t.current_effective_date_source_event_id) == (dt.date(2027, 1, 1), ext.id)
    s.refresh(root)
    assert root.effective_date == dt.date(2026, 10, 1)  # history is preserved


def test_a_withdrawal_clears_the_current_date_so_no_dead_deadline_is_advertised(world) -> None:  # type: ignore[no-untyped-def]
    s, rbi, *_ = world
    root = fact(s, rbi, "Original", 0, effective_date=dt.date(2026, 11, 1), effective_date_kind=EffectiveDateKind.EXPLICIT)
    th.run(s)
    assert thread_of(s, root).current_effective_date == dt.date(2026, 11, 1)
    gone = fact(s, rbi, "Withdrawn", 5, change_type=ChangeType.WITHDRAWAL)
    link(s, gone, root, LinkType.WITHDRAWS)
    th.run(s)
    t = thread_of(s, root)
    assert (t.current_effective_date, t.current_effective_date_source_event_id) == (None, None)
    assert roles(s, t)["Withdrawn"] == "withdrawal"


def test_a_leaf_attaches_to_the_top_thread_and_a_second_only_when_strong_enough(world) -> None:  # type: ignore[no-untyped-def]
    s, rbi, sebi, _ = world
    editorial = make_source(s, "editorial_x", issuer="Pub", source_type=SourceType.EDITORIAL, is_fact_source=False)
    a, b, c = fact(s, rbi, "Thread A", 0), fact(s, rbi, "Thread B", 1), fact(s, sebi, "Thread C", 2)
    story = fact(s, editorial, "Story", 6, doc_kind=DocKind.ARTICLE)
    link(s, story, a, LinkType.REPORTS_ON, 0.65)
    link(s, story, b, LinkType.REPORTS_ON, 0.62)
    link(s, story, c, LinkType.REPORTS_ON, 0.55)  # below 0.6: not a second thread
    th.run(s)
    s.refresh(story)
    members = s.execute(select(ThreadMember).where(ThreadMember.event_id == story.id).order_by(ThreadMember.confidence.desc())).scalars().all()
    assert [m.thread_id for m in members] == [thread_of(s, a).id, thread_of(s, b).id]  # top-1 always, top-2 at >= 0.6
    assert story.thread_id == thread_of(s, a).id and all(m.role == MemberRole.EDITORIAL for m in members)
    assert s.execute(select(func.count()).select_from(Thread)).scalar_one() == 3  # the story merged nothing


def test_community_posts_attach_at_0_35_but_editorial_needs_0_45(world) -> None:  # type: ignore[no-untyped-def]
    """F088: a `discusses` edge is created at 0.35, below the old flat 0.45."""
    s, rbi, *_ = world
    editorial = make_source(s, "editorial_x", issuer="Pub", source_type=SourceType.EDITORIAL, is_fact_source=False)
    community = make_source(s, "reddit_x", issuer="r", source_type=SourceType.COMMUNITY, is_fact_source=False)
    a = fact(s, rbi, "Thread A", 0)
    post = fact(s, community, "A post", 3, doc_kind=DocKind.POST)
    weak = fact(s, editorial, "Weak story", 3, doc_kind=DocKind.ARTICLE)
    link(s, post, a, LinkType.DISCUSSES, 0.35)
    link(s, weak, a, LinkType.REPORTS_ON, 0.40)
    th.run(s)
    assert thread_of(s, post).id == thread_of(s, a).id and roles(s, thread_of(s, a))["A post"] == "community"
    s.refresh(weak)
    assert weak.thread_id is None and s.execute(select(ThreadMember).where(ThreadMember.event_id == weak.id)).first() is None


def test_a_master_documents_supersedes_edge_does_not_merge_threads(world) -> None:  # type: ignore[no-untyped-def]
    s, rbi, *_ = world
    old = fact(s, rbi, "Old circular", 0)
    other = fact(s, rbi, "Other circular", 1)
    master = fact(s, rbi, "Master Direction", 10, doc_kind=DocKind.MASTER_DIRECTION)
    link(s, master, old, LinkType.SUPERSEDES, 0.90)
    link(s, master, other, LinkType.SUPERSEDES, 0.90)
    th.run(s)
    assert len({thread_of(s, e).id for e in (old, other, master)}) == 3  # rescinding a list is not a story
    ordinary = fact(s, rbi, "Ordinary supersession", 12)
    link(s, ordinary, old, LinkType.SUPERSEDES, 0.90)
    th.run(s)
    assert thread_of(s, ordinary).id == thread_of(s, old).id  # the same edge from a non-master document *does* merge


def test_a_similar_edge_never_merges_however_confident(world) -> None:  # type: ignore[no-untyped-def]
    s, rbi, *_ = world
    a, b = fact(s, rbi, "A", 0), fact(s, rbi, "B", 1)
    link(s, a, b, LinkType.SIMILAR, 0.99)
    th.run(s)
    assert thread_of(s, a).id != thread_of(s, b).id


def test_non_fact_events_never_root_or_merge_a_thread(world) -> None:  # type: ignore[no-untyped-def]
    s, rbi, *_ = world
    editorial = make_source(s, "editorial_x", issuer="Pub", source_type=SourceType.EDITORIAL, is_fact_source=False)
    lone = fact(s, editorial, "Lone story", 0, doc_kind=DocKind.ARTICLE)
    th.run(s)
    s.refresh(lone)
    assert lone.thread_id is None and s.execute(select(func.count()).select_from(Thread)).scalar_one() == 0  # never a root
    a, b = fact(s, rbi, "A", 1), fact(s, rbi, "B", 2)
    story = fact(s, editorial, "Covers both", 3, doc_kind=DocKind.ARTICLE)
    link(s, story, a, LinkType.REPORTS_ON, 0.9)  # even a 0.9 edge from a leaf
    link(s, story, b, LinkType.REPORTS_ON, 0.9)
    th.run(s)
    assert thread_of(s, a).id != thread_of(s, b).id  # a leaf bridging two threads does not merge them


def test_the_root_is_recomputed_when_an_earlier_addressed_document_arrives(world) -> None:  # type: ignore[no-untyped-def]
    """F082: root = earliest-published addressed fact member, recomputed on every change."""
    s, rbi, *_ = world
    pr = fact(s, rbi, "Press release", 5, doc_kind=DocKind.PRESS_RELEASE)
    th.run(s)
    assert thread_of(s, pr).root_event_id == pr.id
    circular = fact(s, rbi, "The circular", 6)
    link(s, pr, circular, LinkType.ANNOUNCES, 0.85)
    th.run(s)
    t = thread_of(s, pr)
    assert t.root_event_id == circular.id and t.title == "The circular"  # an addressed document outranks an earlier press release
    assert roles(s, t) == {"The circular": "root", "Press release": "announcement"}
    assert_one_root(s, t)


def test_equal_timestamps_are_deterministic(world) -> None:  # type: ignore[no-untyped-def]
    s, rbi, *_ = world
    x, y = fact(s, rbi, "X", 3), fact(s, rbi, "Y", 3)
    link(s, x, y)
    th.run(s)
    t = thread_of(s, x)
    assert t.root_event_id == min(x.id, y.id, key=str)


def test_settled_means_quiet_for_90_days_and_a_dead_or_missing_date(world) -> None:  # type: ignore[no-untyped-def]
    s, rbi, *_ = world
    cfg = load_linking().threads
    old = fact(s, rbi, "Old", 0, effective_date=dt.date(2026, 9, 15), effective_date_kind=EffectiveDateKind.EXPLICIT)
    undated = fact(s, rbi, "Undated", 0)
    th.run(s)
    far = dt.date(2027, 1, 20)
    th.recompute(s, thread_of(s, old).id, cfg, today=far)
    th.recompute(s, thread_of(s, undated).id, cfg, today=far)  # F071: settled also fires when the date is NULL
    assert thread_of(s, old).status == ThreadStatus.SETTLED and thread_of(s, undated).status == ThreadStatus.SETTLED
    th.recompute(s, thread_of(s, old).id, cfg, today=dt.date(2026, 10, 1))
    assert thread_of(s, old).status == ThreadStatus.OPEN


def test_the_thread_stage_honours_its_switch(world) -> None:  # type: ignore[no-untyped-def]
    s, rbi, *_ = world
    a = fact(s, rbi, "A", 0)
    features.set_enabled(s, "threading", False)
    assert th.run(s).skipped
    s.refresh(a)
    assert a.thread_id is None


# --------------------------------------------------------------------------- idempotency, rebuild, split
def build_story(s: Session, rbi: object, sebi: object) -> list[Event]:
    root = fact(s, rbi, "Original", 0, effective_date=dt.date(2026, 11, 1), effective_date_kind=EffectiveDateKind.EXPLICIT)
    ext = fact(s, rbi, "Extension", 10, change_type=ChangeType.EXTENSION, effective_date=dt.date(2027, 1, 1),
               effective_date_kind=EffectiveDateKind.EXPLICIT)  # fmt: skip
    pr = fact(s, rbi, "Press note", 11, doc_kind=DocKind.PRESS_RELEASE)
    other = fact(s, sebi, "Unrelated SEBI", 2)
    link(s, ext, root, LinkType.EXTENDS)
    link(s, pr, ext, LinkType.ANNOUNCES, 0.85)
    return [root, ext, pr, other]


def test_a_second_run_creates_nothing_and_changes_no_thread(world) -> None:  # type: ignore[no-untyped-def]
    s, rbi, sebi, _ = world
    build_story(s, rbi, sebi)
    th.run(s)
    before = snapshot(s)
    again = th.run(s)
    assert again.counts["events"] == 0
    assert snapshot(s) == before
    th.run(s)
    assert snapshot(s) == before


def test_rebuild_twice_gives_the_identical_result_and_keeps_thread_ids(world) -> None:  # type: ignore[no-untyped-def]
    s, rbi, sebi, _ = world
    root, _ext, _pr, other = build_story(s, rbi, sebi)
    th.run(s)
    ids_before = {e.title: thread_of(s, e).id for e in (root, other)}
    th.rebuild(s)
    first = snapshot(s)
    th.rebuild(s)
    assert snapshot(s) == first  # (thread_id, event_id, role, root) identical, including updated_at
    assert {e.title: thread_of(s, e).id for e in (root, other)} == ids_before  # reconciled, not recreated
    assert roles(s, thread_of(s, root)) == {"Original": "root", "Extension": "extension", "Press note": "announcement"}


def test_rebuild_from_nothing_reproduces_the_incremental_grouping(world) -> None:  # type: ignore[no-untyped-def]
    s, rbi, sebi, _ = world
    events = build_story(s, rbi, sebi)
    th.run(s)
    grouping = {frozenset(e.id for e in events if thread_of(s, e).id == tid) for tid in {thread_of(s, e).id for e in events}}
    s.execute(ThreadMember.__table__.delete())
    s.execute(Event.__table__.update().values(thread_id=None))
    s.execute(Thread.__table__.delete())
    s.commit()  # expire what the bulk deletes made stale
    th.rebuild(s)
    assert {frozenset(e.id for e in events if thread_of(s, e).id == tid) for tid in {thread_of(s, e).id for e in events}} == grouping
    for t in s.execute(select(Thread)).scalars():
        assert_one_root(s, t)


def test_rebuild_applies_the_cap_deterministically(world) -> None:  # type: ignore[no-untyped-def]
    s, rbi, *_ = world
    cap3 = LinkingFile(threads=ThreadThresholds(max_members=3))
    chain = [fact(s, rbi, f"C{i}", i) for i in range(5)]
    for a, b in zip(chain[1:], chain, strict=False):
        link(s, a, b)
    th.rebuild(s, cfg=cap3)
    first = snapshot(s)
    sizes = sorted(t.member_count for t in s.execute(select(Thread)).scalars())
    assert max(sizes) <= 3 and sum(sizes) == 5
    th.rebuild(s, cfg=cap3)
    assert snapshot(s) == first
    assert s.execute(select(func.count()).select_from(Alert).where(Alert.kind == AlertKind.MERGE_REFUSED)).scalar_one() >= 1


def test_split_moves_events_into_a_new_thread_and_the_next_run_does_not_undo_it(world) -> None:  # type: ignore[no-untyped-def]
    s, rbi, sebi, _ = world
    root, ext, pr, _other = build_story(s, rbi, sebi)
    th.run(s)
    original = thread_of(s, root)
    new = th.split(s, original.id, [ext.id, pr.id])
    assert new.root_event_id == ext.id and thread_of(s, pr).id == new.id and thread_of(s, root).id == original.id
    assert roles(s, new) == {"Extension": "root", "Press note": "announcement"}
    assert original.member_count == 1 and original.current_effective_date == dt.date(2026, 11, 1)
    th.run(s)
    th.rebuild(s)
    assert thread_of(s, ext).id == new.id != thread_of(s, root).id  # F085: the crossing edge is suppressed
    crossing = s.execute(select(EventLink).where(EventLink.src_event_id == ext.id, EventLink.dst_event_id == root.id)).scalar_one()
    assert crossing.evidence["suppressed"] is True


def test_split_needs_a_fact_event_and_must_leave_one_behind(world) -> None:  # type: ignore[no-untyped-def]
    s, rbi, sebi, _ = world
    root, ext, pr, _ = build_story(s, rbi, sebi)
    editorial = make_source(s, "editorial_x", issuer="Pub", source_type=SourceType.EDITORIAL, is_fact_source=False)
    story = fact(s, editorial, "Story", 12, doc_kind=DocKind.ARTICLE)
    link(s, story, root, LinkType.REPORTS_ON, 0.7)
    th.run(s)
    t = thread_of(s, root)
    with pytest.raises(th.SplitError, match="no fact event"):
        th.split(s, t.id, [story.id])
    with pytest.raises(th.SplitError, match="at least one fact"):
        th.split(s, t.id, [root.id, ext.id, pr.id])


def test_deleting_a_link_and_rebuilding_splits_the_thread(world) -> None:  # type: ignore[no-untyped-def]
    s, rbi, *_ = world
    a, b = fact(s, rbi, "A", 0), fact(s, rbi, "B", 1)
    link(s, b, a)
    th.run(s)
    t = thread_of(s, a)
    s.execute(EventLink.__table__.delete())
    th.rebuild(s, thread_ids=[t.id])
    assert thread_of(s, a).id != thread_of(s, b).id
    for e in (a, b):
        assert_one_root(s, thread_of(s, e))
    assert s.execute(select(func.count()).select_from(Thread)).scalar_one() == 2


def test_the_backtest_report_counts_multi_issuer_threads_and_oversized_ones(world) -> None:  # type: ignore[no-untyped-def]
    s, rbi, sebi, _ = world
    a, b = fact(s, rbi, "RBI part", 0), fact(s, sebi, "SEBI part", 2)
    link(s, b, a)
    fact(s, rbi, "Lonely", 40)
    th.run(s)
    report = th.backtest(s, dt.date(2026, 8, 1))
    assert list(report.by_month) == ["2026-09"] and report.by_month["2026-09"][0].issuers == ["RBI", "SEBI"]
    text = report.render(dt.date(2026, 8, 1))
    assert "2026-09: 1 multi-issuer thread(s)" in text and "pending references unresolved: 0" in text
    assert "UNCONFIRMED" in text and "months with at least one confirmed cross-regulator thread: 0 of 1" in text
    assert th.backtest(s, dt.date(2027, 1, 1)).by_month == {}


# --------------------------------------------------------------------------- F098: exchange/company attachers (Phase 4)
def test_a_filing_attaches_to_the_thread_it_responds_to_and_never_merges_two(clean_db: Engine) -> None:
    with Session(bind=clean_db) as s:
        rbi = make_source(s)
        bse = make_source(s, "bse_announcements", issuer="BSE", source_type=SourceType.EXCHANGE, is_fact_source=True)
        a, b = fact(s, rbi, "Circular A", 0), fact(s, rbi, "Circular B", 1)
        th.run(s)
        filing = fact(s, bse, "Intimation about the circular", 3, doc_kind=DocKind.EXCHANGE_FILING)
        link(s, filing, a, LinkType.COMPANY_RESPONSE, 0.75)
        link(s, filing, b, LinkType.COMPANY_RESPONSE, 0.6)
        th.run(s)
        assert thread_of(s, filing).id == thread_of(s, a).id != thread_of(s, b).id  # best edge wins; no merge
        assert roles(s, thread_of(s, a))["Intimation about the circular"] == "company_response"
        assert s.execute(select(func.count()).select_from(Thread)).scalar_one() == 2


def test_a_filing_with_nothing_to_respond_to_roots_a_thread_of_its_own_and_a_weak_edge_does_not_attach(
    clean_db: Engine,
) -> None:
    with Session(bind=clean_db) as s:
        rbi = make_source(s)
        bse = make_source(s, "bse_announcements", issuer="BSE", source_type=SourceType.EXCHANGE, is_fact_source=True)
        circular = fact(s, rbi, "Circular", 0)
        th.run(s)
        lone = fact(s, bse, "Unrelated filing", 2, doc_kind=DocKind.EXCHANGE_FILING)
        weak = fact(s, bse, "Weakly related filing", 2, doc_kind=DocKind.EXCHANGE_FILING)
        link(s, weak, circular, LinkType.COMPANY_RESPONSE, 0.40)  # below the 0.55 leaf threshold
        th.run(s)
        assert thread_of(s, lone).id != thread_of(s, circular).id
        assert thread_of(s, weak).id != thread_of(s, circular).id


def test_rebuild_keeps_attachers_out_of_the_strong_components_and_is_stable(clean_db: Engine) -> None:
    with Session(bind=clean_db) as s:
        rbi = make_source(s)
        bse = make_source(s, "bse_announcements", issuer="BSE", source_type=SourceType.EXCHANGE, is_fact_source=True)
        a, b = fact(s, rbi, "Circular A", 0), fact(s, rbi, "Circular B", 1)
        filing = fact(s, bse, "Filing about both", 3, doc_kind=DocKind.EXCHANGE_FILING)
        link(s, filing, a, LinkType.COMPANY_RESPONSE, 0.75)
        link(s, filing, b, LinkType.COMPANY_RESPONSE, 0.75)  # would bridge A and B if it counted as a strong edge
        th.run(s)
        th.rebuild(s)
        assert thread_of(s, a).id != thread_of(s, b).id
        assert thread_of(s, filing).id in {thread_of(s, a).id, thread_of(s, b).id}
        first = snapshot(s)
        th.rebuild(s)
        assert snapshot(s) == first
