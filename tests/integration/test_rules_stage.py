"""The rules stage (§5.0-§5.5): provenance, identity and re-keying, merge on conflict, reviewed rows."""

from __future__ import annotations

import datetime as dt

import pytest
from sqlalchemy import Engine, func, select
from sqlalchemy.orm import Session

from regthreads.db.models import DocKind, Event, ExtractionStatus, RawDocument, ReferenceAlias
from regthreads.extract.rules import runner
from tests.integration.factories import PUBLISHED, make_event, make_raw

pytestmark = pytest.mark.integration

PAD = "Background paragraph that pads the document past the header region. " * 12
CIRCULAR = (
    "RBI/2026-2027/300\nDOR.AML.REC.300/14.01.001/2026-27\nSeptember 22, 2026\n\n"
    "All Scheduled Commercial Banks (excluding Regional Rural Banks)\nAll Payment System Operators\n\nMadam/Sir\n\n"
    f"UPI payment aggregator KYC norms.\n{PAD}\n"
    "In supersession of RBI/2025-26/148 dated December 11, 2025. With effect from April 1, 2027, banks shall comply.\n"
)


@pytest.fixture
def synced(synced_db: Engine) -> Engine:
    return synced_db


def regulator(s: Session) -> tuple[object, object]:
    from regthreads.db.repo import sources as sources_repo

    source = sources_repo.get_by_key(s, "rbi_notifications")
    assert source is not None
    return source, source


def meta_conf(event: Event, field: str) -> float:
    return float(event.extraction_meta[field]["confidence"])


def test_every_field_is_written_with_provenance(synced: Engine) -> None:
    with Session(bind=synced) as s:
        source, _ = regulator(s)
        event = make_event(s, source, title="Know your customer norms", text=CIRCULAR)  # type: ignore[arg-type]
        report = runner.run(s)
        assert report.counts == {"extracted": 1, "duplicates": 0, "errors": 0}
        s.refresh(event)

        assert event.extraction_status == ExtractionStatus.RULES_DONE
        assert event.reference_number == "RBI/2026-27/300"
        assert event.dedup_key == "RBI:RBI/2026-27/300"
        assert event.reference_aliases == ["RBI/2026-27/300", "DOR.AML.REC.300/14.01.001/2026-27"]
        assert event.references_out == ["RBI/2025-26/148"]
        assert event.applies_to == ["SCB", "PSO"] and event.applies_to_exclusions == ["RRB"]
        assert event.effective_date == dt.date(2027, 4, 1) and event.effective_date_kind.value == "explicit"
        # "in supersession of" is one of §5.4's amendment cues (0.60 from the body); it cites a target, so
        # the modifier-without-target flag is not raised
        assert event.change_type is not None and event.change_type.value == "amendment"
        assert meta_conf(event, "change_type") == 0.60
        assert [v.value for v in event.verticals] == ["payments"] and event.relevance_score >= 0.4
        assert event.needs_review is False

        meta = event.extraction_meta
        for field in ("reference_number", "effective_date", "applies_to", "change_type", "verticals"):
            assert set(meta[field]) >= {"source", "confidence", "alt"}, field
            assert meta[field]["source"] == "rules"
        assert meta["effective_date"]["confidence"] == 0.90
        assert meta["citations"] == [
            {"ref": "RBI/2025-26/148", "raw": "RBI/2025-26/148", "issuer": "RBI", "date": "2025-12-11"}
        ]
        # reference_aliases rows exist for both own identifiers (§6.2 resolves through them)
        rows = {a.alias: a.kind for a in s.execute(select(ReferenceAlias)).scalars()}
        assert rows == {"RBI/2026-27/300": "top_level", "DOR.AML.REC.300/14.01.001/2026-27": "departmental"}


def test_a_second_run_does_nothing(synced: Engine) -> None:
    with Session(bind=synced) as s:
        source, _ = regulator(s)
        make_event(s, source, text=CIRCULAR)  # type: ignore[arg-type]
        runner.run(s)
        before = s.execute(select(Event.updated_at, Event.extraction_meta)).all()
        again = runner.run(s)
        assert again.counts == {"extracted": 0, "duplicates": 0, "errors": 0}
        assert s.execute(select(Event.updated_at, Event.extraction_meta)).all() == before


def test_the_index_metadata_is_authoritative(synced: Engine) -> None:
    with Session(bind=synced) as s:
        source, _ = regulator(s)
        event = make_event(
            s, source, title="Notice", text="Body with no addressee.",  # type: ignore[arg-type]
            extraction_meta={"fetch": {"circular_number": "RBI/2026-2027/263\nFMRD.DIRD.No.04/14.03.066/2026-27",
                                       "meant_for": "All NBFCs", "department": "Department of Regulation"}},
        )  # fmt: skip
        runner.run(s)
        s.refresh(event)
        assert event.reference_number == "RBI/2026-27/263"
        assert "FMRD.DIRD.NO.04/14.03.066/2026-27" in event.reference_aliases
        assert event.applies_to == ["NBFC"] and event.applies_to_raw == "All NBFCs"
        assert event.extraction_meta["applies_to"]["block"] == "index"
        assert event.extraction_meta["fetch"]["department"] == "Department of Regulation"  # merged, not replaced


def test_a_duplicate_is_merged_into_the_older_event(synced: Engine) -> None:
    """§5.0 / F050: same document reached by two paths -> the older row survives, the newer is dropped."""
    with Session(bind=synced) as s:
        source, _ = regulator(s)
        older = make_event(s, source, text=CIRCULAR, dedup_key="rbi_notifications:https://x.invalid/a")  # type: ignore[arg-type]
        raw_newer = make_raw(s, source, CIRCULAR)  # type: ignore[arg-type]
        newer = make_event(
            s, source, raw=raw_newer, dedup_key="rbi_circular_index:https://x.invalid/b",  # type: ignore[arg-type]
            published_at=PUBLISHED + dt.timedelta(minutes=5),
        )
        older_id, newer_id, newer_url = older.id, newer.id, newer.url
        s.execute(
            Event.__table__.update().where(Event.id == newer_id).values(created_at=older.created_at + dt.timedelta(seconds=5))
        )
        s.commit()

        report = runner.run(s)
        assert report.counts["duplicates"] == 1 and report.counts["extracted"] == 1
        survivors = list(s.execute(select(Event)).scalars())
        assert [e.id for e in survivors] == [older_id]
        assert survivors[0].dedup_key == "RBI:RBI/2026-27/300"
        assert newer_url in survivors[0].extraction_meta["duplicate_urls"]
        # the dropped event's raw document stays, so the fetch driver still recognises its URL
        assert s.execute(select(func.count()).select_from(RawDocument)).scalar_one() == 2
        assert s.get(Event, newer_id) is None
        # and re-running creates nothing
        assert runner.run(s).counts == {"extracted": 0, "duplicates": 0, "errors": 0}


def test_a_processed_holder_survives_even_when_the_current_event_is_older(synced: Engine) -> None:
    """Review §5.0: the *current* event is older, but the one holding the reference is already past the rules stage
    (maybe a thread's root), so it is the survivor; the old rule deleted it and could hit a foreign key."""
    with Session(bind=synced) as s:
        source, _ = regulator(s)
        holder = make_event(s, source, text=CIRCULAR, dedup_key="RBI:RBI/2026-27/300", reference_number="RBI/2026-27/300",
                            status=ExtractionStatus.RULES_DONE)  # type: ignore[arg-type]  # fmt: skip
        current = make_event(s, source, text=CIRCULAR)  # type: ignore[arg-type]
        s.execute(Event.__table__.update().where(Event.id == holder.id).values(created_at=current.created_at + dt.timedelta(seconds=9)))
        current_id, holder_id = current.id, holder.id
        s.commit()

        assert runner.run(s).counts == {"extracted": 0, "duplicates": 1, "errors": 0}
        assert [e.id for e in s.execute(select(Event)).scalars()] == [holder_id]
        assert s.get(Event, current_id) is None


def test_a_reviewed_event_is_never_touched_and_always_survives(synced: Engine) -> None:
    """§13.4-3."""
    with Session(bind=synced) as s:
        source, _ = regulator(s)
        reviewed = make_event(
            s, source, text=CIRCULAR, status=ExtractionStatus.REVIEWED,  # type: ignore[arg-type]
            dedup_key="RBI:RBI/2026-27/300", reference_number="RBI/2026-27/300", summary="Hand-written.",
        )
        pending = make_event(s, source, text=CIRCULAR)  # type: ignore[arg-type]
        s.execute(Event.__table__.update().where(Event.id == pending.id).values(created_at=reviewed.created_at - dt.timedelta(days=1)))
        snapshot = (reviewed.summary, reviewed.extraction_status, reviewed.applies_to, reviewed.updated_at)
        reviewed_id = reviewed.id
        s.commit()

        runner.run(s)  # the pending one is *older* but loses to the reviewed row
        s.expire_all()
        survivor = s.get(Event, reviewed_id)
        assert survivor is not None
        assert (survivor.summary, survivor.extraction_status, survivor.applies_to, survivor.updated_at) == snapshot
        assert s.execute(select(func.count()).select_from(Event)).scalar_one() == 1


def test_the_repo_write_refuses_a_reviewed_row_even_if_asked(synced: Engine) -> None:
    from regthreads.db.repo import extraction as repo

    with Session(bind=synced) as s:
        source, _ = regulator(s)
        reviewed = make_event(s, source, status=ExtractionStatus.REVIEWED, summary="Hand-written.")  # type: ignore[arg-type]
        repo.write_rules(s, reviewed.id, {"summary": "overwritten", "relevance_score": 0.9}, {"x": 1})
        s.refresh(reviewed)
        assert reviewed.summary == "Hand-written." and reviewed.relevance_score == 0 and reviewed.extraction_meta == {}


def test_needs_review_names_its_reason(synced: Engine) -> None:
    undated = "RBI/2026-2027/310\nSeptember 22, 2026\nAll NBFCs\nMadam/Sir\nPlease note the following. " + PAD
    amendment_without_target = (
        "RBI/2026-2027/311\nSeptember 22, 2026\nAll NBFCs\nMadam/Sir\nWith immediate effect the earlier limit is revised. " + PAD
    )
    no_addressee = "RBI/2026-2027/312\nWith immediate effect. " + PAD
    with Session(bind=synced) as s:
        source, _ = regulator(s)
        a = make_event(s, source, title="Digital lending", text=undated)  # type: ignore[arg-type]
        b = make_event(s, source, title="Amendment to the limits", text=amendment_without_target)  # type: ignore[arg-type]
        c = make_event(s, source, title="Something", text=no_addressee)  # type: ignore[arg-type]
        runner.run(s)
        for e in (a, b, c):
            s.refresh(e)
        assert (a.needs_review, a.review_reason) == (True, "effective_date_unknown")
        assert (b.needs_review, b.review_reason) == (True, "modifier_without_target")
        assert (c.needs_review, c.review_reason) == (True, "no_addressee_block")


def test_a_press_release_gets_not_applicable_and_a_footer_reference(synced: Engine) -> None:
    text = "The Reserve Bank held an auction of treasury bills today.\n" + PAD + "\nPress Release: 2026-2027/1500"
    with Session(bind=synced) as s:
        from regthreads.db.repo import sources as sources_repo

        source = sources_repo.get_by_key(s, "rbi_press_releases")
        event = make_event(s, source, title="T-bill auction", text=text, doc_kind=DocKind.PRESS_RELEASE)  # type: ignore[arg-type]
        runner.run(s)
        s.refresh(event)
        assert event.reference_number == "RBI-PR/2026-27/1500"
        assert event.effective_date_kind.value == "not_applicable" and event.effective_date is None
        assert event.needs_review is False  # a press release is not an addressed document
        assert [v.value for v in event.verticals] == ["other"]


def test_a_low_confidence_published_date_is_revised_from_the_header(synced: Engine) -> None:
    """F043: the driver's fetch-time fallback is overwritten once the header can be read."""
    with Session(bind=synced) as s:
        source, _ = regulator(s)
        event = make_event(s, source, text=CIRCULAR, published_at=dt.datetime(2026, 11, 29, tzinfo=dt.UTC), published_at_confidence=0.3)  # type: ignore[arg-type]  # fmt: skip
        runner.run(s)
        s.refresh(event)
        assert event.published_at == dt.datetime(2026, 9, 21, 18, 30, tzinfo=dt.UTC)  # September 22, 2026 00:00 IST
        assert event.published_at_confidence == pytest.approx(0.8)
        assert event.extraction_meta["published_at"]["source"] == "rules"
        assert event.effective_date_kind.value == "explicit"  # dates are now judged against the right day


def test_text_comes_from_memory_when_retention_forbids_storing_it(synced: Engine) -> None:
    with Session(bind=synced) as s:
        source, _ = regulator(s)
        raw = make_raw(s, source, CIRCULAR[:300])  # an excerpt is all that is stored
        event = make_event(s, source, raw=raw)  # type: ignore[arg-type]
        runner.run(s, transient_texts={raw.id: CIRCULAR})
        s.refresh(event)
        assert event.effective_date == dt.date(2027, 4, 1)  # found far beyond the stored excerpt


def test_an_event_whose_document_is_not_parsed_yet_is_left_alone(synced: Engine) -> None:
    with Session(bind=synced) as s:
        source, _ = regulator(s)
        raw = make_raw(s, source, None)  # text_method 'none'
        event = make_event(s, source, raw=raw)  # type: ignore[arg-type]
        assert runner.run(s).counts == {"extracted": 0, "duplicates": 0, "errors": 0}
        s.refresh(event)
        assert event.extraction_status == ExtractionStatus.PENDING


def test_a_crashing_event_is_retried_then_failed_and_does_not_block_the_rest(
    synced: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    from regthreads.extract.rules import change_type

    real = change_type.extract_change_type

    def boom(title: str, text: str, **kw: object) -> change_type.ChangeTypeResult:
        if title == "Poison":
            raise RuntimeError("bad input")
        return real(title, text, **kw)  # type: ignore[arg-type]

    monkeypatch.setattr(change_type, "extract_change_type", boom)
    with Session(bind=synced) as s:
        source, _ = regulator(s)
        poison = make_event(s, source, title="Poison", text=CIRCULAR)  # type: ignore[arg-type]
        fine = make_event(s, source, title="Fine", text=CIRCULAR.replace("300", "301"))  # type: ignore[arg-type]
        for attempt in (1, 2, 3):
            report = runner.run(s)
            s.refresh(poison)
            assert report.counts["errors"] == (1 if attempt <= 3 else 0)
        s.refresh(fine)
        assert fine.extraction_status == ExtractionStatus.RULES_DONE
        assert poison.extraction_status == ExtractionStatus.FAILED and poison.review_reason == "rules_error"
        assert poison.extraction_meta["rules_attempts"] == 3 and "bad input" in poison.extraction_meta["rules_error"]
