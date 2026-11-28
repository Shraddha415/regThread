"""Citation resolution (§6.2): exact, trigram+date, pending, typed edges, watermark, idempotency."""

from __future__ import annotations

import datetime as dt

import pytest
from sqlalchemy import Engine, func, select
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from regthreads.cli import app
from regthreads.config_loader import CitationThresholds, load_linking
from regthreads.db.models import (
    ChangeType,
    Event,
    EventLink,
    ExtractionStatus,
    LinkType,
    PendingReference,
    ReferenceAlias,
)
from regthreads.db.repo import pipeline_state
from regthreads.link import citations
from tests.integration.factories import make_event, make_source

pytestmark = pytest.mark.integration

DAY = dt.timedelta(days=1)
BASE = dt.datetime(2026, 9, 1, 12, 0, tzinfo=dt.UTC)


def alias(s: Session, event: Event, *names: str) -> None:
    for name in names:
        s.add(ReferenceAlias(alias=name, event_id=event.id, kind="top_level"))
    s.flush()


def citer(s: Session, source: object, refs: list[tuple[str, str | None]], **kw: object) -> Event:
    """A rules_done event citing ``refs`` as ``(canonical, iso date)``."""
    return make_event(
        s,
        source,  # type: ignore[arg-type]
        status=ExtractionStatus.RULES_DONE,
        references_out=[r for r, _ in refs],
        extraction_meta={"citations": [{"ref": r, "raw": r, "issuer": "RBI", "date": d} for r, d in refs]},
        **kw,
    )


def edges(s: Session) -> list[tuple[str, str, str, float]]:
    rows = s.execute(select(EventLink).order_by(EventLink.id)).scalars()
    return [(str(link.src_event_id), str(link.dst_event_id), link.link_type.value, link.confidence) for link in rows]


def test_an_exact_alias_makes_a_cites_edge_at_point_nine_five(clean_db: Engine) -> None:
    with Session(bind=clean_db) as s:
        source = make_source(s)
        target = make_event(s, source, status=ExtractionStatus.RULES_DONE, published_at=BASE)
        alias(s, target, "RBI/2025-26/148")
        source_event = citer(s, source, [("RBI/2025-26/148", None)], published_at=BASE + 10 * DAY)
        report = citations.run(s)
        assert report.counts["edges"] == 1 and report.counts["pending"] == 0
        assert edges(s) == [(str(source_event.id), str(target.id), "cites", 0.95)]
        link = s.execute(select(EventLink)).scalar_one()
        assert link.origin.value == "rule" and link.evidence["ref"] == "RBI/2025-26/148"


def test_an_unknown_reference_waits_in_pending_references(clean_db: Engine) -> None:
    with Session(bind=clean_db) as s:
        source = make_source(s)
        citing = citer(s, source, [("RBI/2024-25/9", "2024-08-01")])
        citations.run(s)
        pending = s.execute(select(PendingReference)).scalar_one()
        assert pending.citing_event_id == citing.id and pending.cited_ref == "RBI/2024-25/9"
        assert pending.cited_date == dt.date(2024, 8, 1) and pending.issuer_hint == "RBI"
        assert pending.resolved_event_id is None
        assert edges(s) == []


def test_the_cited_document_arriving_later_resolves_the_pending_citation(clean_db: Engine) -> None:
    with Session(bind=clean_db) as s:
        source = make_source(s)
        citing = citer(s, source, [("RBI/2024-25/9", None)], published_at=BASE + 20 * DAY)
        citations.run(s)
        assert edges(s) == []

        arrived = make_event(s, source, status=ExtractionStatus.RULES_DONE, published_at=BASE)
        alias(s, arrived, "RBI/2024-25/9")
        s.execute(Event.__table__.update().where(Event.id == arrived.id).values(updated_at=dt.datetime.now(dt.UTC)))
        report = citations.run(s)
        assert report.counts["resolved"] == 1
        assert edges(s) == [(str(citing.id), str(arrived.id), "cites", 0.95)]
        pending = s.execute(select(PendingReference)).scalar_one()
        assert pending.resolved_event_id == arrived.id and pending.resolved_at is not None


def test_a_departmental_alias_resolves_too(clean_db: Engine) -> None:
    """F046: only because the departmental number was stored as an alias."""
    with Session(bind=clean_db) as s:
        source = make_source(s)
        target = make_event(s, source, status=ExtractionStatus.RULES_DONE, published_at=BASE)
        alias(s, target, "RBI/2025-26/148", "DOR.RET.REC.354/12.01.001/2025-26")
        citing = citer(s, source, [("DOR.RET.REC.354/12.01.001/2025-26", "2025-12-11")], published_at=BASE + DAY)
        citations.run(s)
        assert edges(s) == [(str(citing.id), str(target.id), "cites", 0.95)]


def test_a_fuzzy_alias_needs_the_cited_date_to_agree(clean_db: Engine) -> None:
    """§6.1: trigram >= 0.9 *and* the cited date within 3 days of the target's published date -> 0.85."""
    near = "DOR.RET.REC.354/12.01.001/2025-26"
    ocr_garbled = "DOR.RET.REC.354/12.01.00/2025-26"  # pg_trgm similarity 0.93: a dropped digit
    with Session(bind=clean_db) as s:
        source = make_source(s)
        target = make_event(s, source, status=ExtractionStatus.RULES_DONE, published_at=dt.datetime(2025, 12, 11, 8, tzinfo=dt.UTC))
        alias(s, target, near)
        good = citer(s, source, [(ocr_garbled, "2025-12-12")], published_at=BASE)
        no_date = citer(s, source, [(ocr_garbled, None)], published_at=BASE + DAY)
        wrong_date = citer(s, source, [(ocr_garbled, "2025-06-01")], published_at=BASE + 2 * DAY)
        citations.run(s)
        assert edges(s) == [(str(good.id), str(target.id), "cites", 0.85)]
        assert {p.citing_event_id for p in s.execute(select(PendingReference)).scalars()} == {no_date.id, wrong_date.id}
        assert s.execute(select(EventLink)).scalar_one().evidence["match"] == "trigram"


@pytest.mark.parametrize(
    ("change_type", "link_type"),
    [
        (ChangeType.AMENDMENT, LinkType.AMENDS),
        (ChangeType.EXTENSION, LinkType.EXTENDS),
        (ChangeType.WITHDRAWAL, LinkType.WITHDRAWS),
        (ChangeType.CLARIFICATION, LinkType.CLARIFIES),
    ],
)
def test_a_modifier_gets_a_typed_edge_to_the_latest_cited_document_of_its_issuer(
    clean_db: Engine, change_type: ChangeType, link_type: LinkType
) -> None:
    with Session(bind=clean_db) as s:
        rbi = make_source(s)
        npci = make_source(s, "npci_upi", issuer="NPCI")
        old = make_event(s, rbi, status=ExtractionStatus.RULES_DONE, published_at=BASE)
        newer = make_event(s, rbi, status=ExtractionStatus.RULES_DONE, published_at=BASE + 5 * DAY)
        foreign = make_event(s, npci, status=ExtractionStatus.RULES_DONE, published_at=BASE + 9 * DAY)
        alias(s, old, "RBI/2025-26/1")
        alias(s, newer, "RBI/2025-26/2")
        alias(s, foreign, "NPCI/UPI/OC-1/2025-26")
        modifier = citer(
            s, rbi, [("RBI/2025-26/1", None), ("RBI/2025-26/2", None), ("NPCI/UPI/OC-1/2025-26", None)],
            change_type=change_type, published_at=BASE + 30 * DAY,
        )  # fmt: skip
        citations.run(s)
        got = {(link_type_, dst) for _, dst, link_type_, _ in edges(s)}
        assert (link_type.value, str(newer.id)) in got  # most recent *same-issuer* cited document
        assert (link_type.value, str(old.id)) not in got
        assert (link_type.value, str(foreign.id)) not in got
        assert {(t, d) for t, d in got if t == "cites"} == {("cites", str(x.id)) for x in (old, newer, foreign)}
        assert modifier.id  # `cites` goes to all cited documents (§6.1)


def test_a_new_document_gets_no_typed_edge(clean_db: Engine) -> None:
    with Session(bind=clean_db) as s:
        source = make_source(s)
        target = make_event(s, source, status=ExtractionStatus.RULES_DONE, published_at=BASE)
        alias(s, target, "RBI/2025-26/1")
        citer(s, source, [("RBI/2025-26/1", None)], change_type=ChangeType.NEW, published_at=BASE + DAY)
        citations.run(s)
        assert [e[2] for e in edges(s)] == ["cites"]


def test_a_document_never_cites_itself(clean_db: Engine) -> None:
    with Session(bind=clean_db) as s:
        source = make_source(s)
        event = citer(s, source, [("RBI/2025-26/1", None)])
        alias(s, event, "RBI/2025-26/1")
        citations.run(s)
        assert edges(s) == []


def test_running_twice_creates_nothing_and_the_watermark_advances(clean_db: Engine) -> None:
    with Session(bind=clean_db) as s:
        source = make_source(s)
        target = make_event(s, source, status=ExtractionStatus.RULES_DONE, published_at=BASE)
        alias(s, target, "RBI/2025-26/1")
        citer(s, source, [("RBI/2025-26/1", None), ("RBI/2024-25/9", None)], published_at=BASE + DAY)
        first = citations.run(s)
        assert first.counts["events"] == 2 and first.counts["edges"] == 1 and first.counts["pending"] == 1
        mark = pipeline_state.get(s, pipeline_state.LINK_WATERMARK_KEY)
        assert mark and mark["citations"]

        again = citations.run(s)
        assert again.counts == {"events": 0, "edges": 0, "pending": 0, "resolved": 0}
        assert s.execute(select(func.count()).select_from(EventLink)).scalar_one() == 1
        assert s.execute(select(func.count()).select_from(PendingReference)).scalar_one() == 1

        # even with the watermark reset, the unique constraints make a re-read harmless
        s.execute(pipeline_state.PipelineState.__table__.delete().where(pipeline_state.PipelineState.key == pipeline_state.LINK_WATERMARK_KEY))  # type: ignore[attr-defined]
        replay = citations.run(s)
        assert replay.counts["events"] == 2 and replay.counts["edges"] == 0 and replay.counts["pending"] == 0
        assert s.execute(select(func.count()).select_from(EventLink)).scalar_one() == 1


def test_events_that_have_not_been_through_the_rules_are_ignored(clean_db: Engine) -> None:
    with Session(bind=clean_db) as s:
        source = make_source(s)
        make_event(s, source, status=ExtractionStatus.PENDING, references_out=["RBI/2025-26/1"])
        assert citations.run(s).counts["events"] == 0


def test_resolve_pending_retries_every_open_citation(clean_db: Engine) -> None:
    with Session(bind=clean_db) as s:
        source = make_source(s)
        citing = citer(s, source, [("RBI/2024-25/9", None)])
        citations.run(s)
        assert edges(s) == []
        target = make_event(s, source, status=ExtractionStatus.RULES_DONE)
        alias(s, target, "RBI/2024-25/9")  # added without bumping updated_at: only resolve-pending can see it
        report = citations.resolve_pending(s)
        assert report.counts["resolved"] == 1
        assert edges(s) == [(str(citing.id), str(target.id), "cites", 0.95)]
        assert citations.resolve_pending(s).counts == {"edges": 0, "pending": 0, "resolved": 0}


def test_resolve_pending_cli(clean_db: Engine) -> None:
    with Session(bind=clean_db) as s:
        source = make_source(s)
        citer(s, source, [("RBI/2024-25/9", None)])
        citations.run(s)
        target = make_event(s, source, status=ExtractionStatus.RULES_DONE)
        alias(s, target, "RBI/2024-25/9")
        s.commit()
    result = CliRunner().invoke(app, ["link", "resolve-pending"])
    assert result.exit_code == 0, result.output
    assert "resolved=1" in result.output


def test_thresholds_come_from_config_linking_yaml(clean_db: Engine) -> None:
    cfg = load_linking().citations
    assert (cfg.exact_confidence, cfg.trigram_confidence, cfg.trigram_min_similarity, cfg.cited_date_tolerance_days) == (
        0.95, 0.85, 0.90, 3,
    )  # fmt: skip
    with Session(bind=clean_db) as s:
        source = make_source(s)
        target = make_event(s, source, status=ExtractionStatus.RULES_DONE)
        alias(s, target, "RBI/2025-26/1")
        citer(s, source, [("RBI/2025-26/1", None)])
        citations.run(s, cfg=CitationThresholds(exact_confidence=0.5))
        assert edges(s)[0][3] == 0.5
