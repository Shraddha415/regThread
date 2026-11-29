"""Phase 2 integration: OCR in the parse stage, NPCI through the driver, SEBI pdf_url, the gold evaluation, and the
whole tick (parse -> rules -> llm -> citations) twice."""

from __future__ import annotations

import hashlib
from pathlib import Path

import httpx
import pytest
from sqlalchemy import Engine, func, select
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from regthreads import pipeline
from regthreads.cli import app
from regthreads.db.models import (
    Event,
    ExtractionStatus,
    FetchRun,
    LlmCall,
    RawDocument,
    RunStatus,
    Source,
    TextMethod,
)
from regthreads.db.repo import sources as sources_repo
from regthreads.eval import gold, metrics
from regthreads.fetch import driver, storage
from regthreads.fetch.http import PoliteClient
from regthreads.parse import ocr, runner
from tests.helpers import FIXTURES, make_image_only_pdf, make_pdf
from tests.integration.conftest import SessionFactory
from tests.integration.factories import make_event, make_raw, make_source
from tests.integration.test_phase1_pipeline import FakeSites, counts, fetch_all
from tests.llm_helpers import FakeLlm, settings

pytestmark = pytest.mark.integration


def spooled(s: Session, data_dir: Path, content: bytes, mime: str, **source_kw: object) -> tuple[RawDocument, Event]:
    source = make_source(s, **source_kw)  # type: ignore[arg-type]
    digest = hashlib.sha256(content).hexdigest()
    raw = make_raw(s, source, None, storage_path=storage.write(data_dir, digest, mime, content), content_hash=digest, mime=mime)
    return raw, make_event(s, source, raw=raw)


# --------------------------------------------------------------------------- OCR in the parse stage
class FakeEngine:
    def image_to_text(self, png: bytes) -> str:
        return "Text recognised from the scanned page. " * 10


def test_a_scanned_pdf_is_read_with_ocr_and_counted(clean_db: Engine, tmp_path: Path) -> None:
    with Session(bind=clean_db) as s:
        raw, _ = spooled(s, tmp_path, make_image_only_pdf(2), "application/pdf")
        runner.run(s, data_dir=tmp_path, ocr=ocr.PdfOcr(FakeEngine()))
        s.refresh(raw)
        assert raw.text_method == TextMethod.OCR and raw.ocr_pages == 2 and raw.page_count == 2
        assert raw.text and "recognised from the scanned page" in raw.text and raw.parse_error is None


def test_a_mixed_pdf_keeps_native_pages_and_ocrs_only_the_scans(clean_db: Engine, tmp_path: Path) -> None:
    import pymupdf

    doc = pymupdf.open()
    doc.new_page().insert_textbox(pymupdf.Rect(40, 40, 555, 800), "Native text on page one. " * 30, fontsize=10)
    doc.new_page().draw_rect(pymupdf.Rect(100, 100, 300, 300), fill=(0, 0, 0))
    data = bytes(doc.tobytes())
    with Session(bind=clean_db) as s:
        raw, _ = spooled(s, tmp_path, data, "application/pdf")
        runner.run(s, data_dir=tmp_path, ocr=ocr.PdfOcr(FakeEngine()))
        s.refresh(raw)
        assert raw.text_method == TextMethod.MIXED and raw.ocr_pages == 1
        assert raw.text and "Native text on page one" in raw.text and "recognised from the scanned page" in raw.text


def test_a_missing_tesseract_does_not_crash_the_stage_and_native_text_is_kept(
    clean_db: Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("shutil.which", lambda name: None)
    import pymupdf

    doc = pymupdf.open()
    doc.new_page().insert_textbox(pymupdf.Rect(40, 40, 555, 800), "Native text on page one. " * 30, fontsize=10)
    doc.new_page().draw_rect(pymupdf.Rect(100, 100, 300, 300), fill=(0, 0, 0))
    with Session(bind=clean_db) as s:
        raw, _ = spooled(s, tmp_path, bytes(doc.tobytes()), "application/pdf")
        result = runner.run(s, data_dir=tmp_path)  # the default engine, which cannot run here
        assert result.report.counts["parsed"] == 1 and result.report.counts["failed"] == 0
        s.refresh(raw)
        assert raw.text and "Native text" in raw.text and raw.text_method == TextMethod.NATIVE and raw.ocr_pages == 0
        assert raw.parse_error and raw.parse_error.startswith("ocr_unavailable:")


def test_a_scan_with_no_engine_fails_with_the_reason(clean_db: Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("shutil.which", lambda name: None)
    with Session(bind=clean_db) as s:
        raw, _ = spooled(s, tmp_path, make_image_only_pdf(), "application/pdf")
        runner.run(s, data_dir=tmp_path)
        s.refresh(raw)
        assert raw.parse_attempts == 1 and "ocr_unavailable" in (raw.parse_error or "")


def test_a_long_scan_is_truncated_at_30_pages_and_flagged(clean_db: Engine, tmp_path: Path) -> None:
    with Session(bind=clean_db) as s:
        raw, _ = spooled(s, tmp_path, make_image_only_pdf(33), "application/pdf")
        runner.run(s, data_dir=tmp_path, ocr=ocr.PdfOcr(FakeEngine()))
        s.refresh(raw)
        assert raw.ocr_pages == 30 and raw.page_count == 33 and (raw.parse_error or "").startswith("ocr_truncated: 3 ")


def test_the_ocr_switch_turns_it_off(clean_db: Engine, tmp_path: Path) -> None:
    from regthreads import features

    with Session(bind=clean_db) as s:
        features.set_enabled(s, "ocr", False)
        raw, _ = spooled(s, tmp_path, make_image_only_pdf(), "application/pdf")
        runner.run(s, data_dir=tmp_path)
        s.refresh(raw)
        assert raw.ocr_pages == 0 and raw.parse_attempts == 1  # no engine was even tried


# --------------------------------------------------------------------------- SEBI pdf_url
def test_the_pdf_a_sebi_landing_page_links_to_becomes_pdf_url(clean_db: Engine, tmp_path: Path) -> None:
    page = (
        "<html><body><p>" + "The Board has decided the following matter in detail. " * 10 + "</p>"
        "<iframe src='/web/?file=https://www.sebi.gov.in/sebi_data/attachdocs/sep-2026/1.pdf'></iframe></body></html>"
    ).encode()
    with Session(bind=clean_db) as s:
        raw, event = spooled(s, tmp_path, page, "text/html", key="sebi_rss", issuer="SEBI", config={"capture_pdf_link": True})
        raw.url = "https://www.sebi.gov.in/legal/circulars/sep-2026/x_1.html"
        runner.run(s, data_dir=tmp_path)
        s.refresh(event)
        assert event.pdf_url == "https://www.sebi.gov.in/sebi_data/attachdocs/sep-2026/1.pdf"


def test_a_source_without_the_option_does_not_capture(clean_db: Engine, tmp_path: Path) -> None:
    page = ("<html><body><p>" + "Plain words in a page. " * 20 + "</p><a href='/x.pdf'>pdf</a></body></html>").encode()
    with Session(bind=clean_db) as s:
        _, event = spooled(s, tmp_path, page, "text/html")
        runner.run(s, data_dir=tmp_path)
        s.refresh(event)
        assert event.pdf_url is None


def test_the_sebi_source_is_configured_to_capture_the_link() -> None:
    from regthreads.config_loader import load_config

    sebi = next(src for src in load_config().sources if src.key == "sebi_rss")
    assert sebi.config["capture_pdf_link"] is True


# --------------------------------------------------------------------------- NPCI through the driver
NPCI_URL = "https://www.npci.org.in/circulars/upi"
NPCI_PDF = "https://www.npci.org.in/PDF/npci/upi/circular/2025/"


def npci_world(restricted: bool = False) -> tuple[PoliteClient, list[str]]:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /\n")
        seen.append(url)
        if url == NPCI_URL:
            return httpx.Response(200, content=(FIXTURES / "npci_upi/synthetic/listing.html").read_bytes())
        if "members-only" in url:
            return httpx.Response(403, text="members only")
        number = 95 if "OC-95" in url else 96 if "OC-96" in url else 97
        body = f"NPCI/UPI/OC-{number}/2025-26\nTo,\nAll Members\nDear Sir\n{url}\n" * 5
        return httpx.Response(200, content=make_pdf(body), headers={"content-type": "application/pdf"})

    return PoliteClient(contact_email="t@example.invalid", transport=httpx.MockTransport(handler), sleep=lambda s: None), seen


def npci_source(s: Session) -> Source:
    return make_source(
        s, "npci_upi", issuer="NPCI", url=NPCI_URL, fetch_kind="html_list",  # type: ignore[arg-type]
        config={"product": "UPI", "item_selector": "a[href*='/PDF/npci/upi/circular/']", "default_applies_to": ["PSP_BANK"]},
    )  # fmt: skip


def test_a_members_only_circular_is_counted_apart_and_never_trips_the_breaker(clean_db: Engine, tmp_path: Path) -> None:
    client, _ = npci_world()
    with Session(bind=clean_db) as s:
        source = npci_source(s)
        first = driver.run(s, source, client, data_dir=tmp_path)
        s.commit()
        assert first.restricted == [NPCI_PDF + "members-only.pdf"] and first.errors == [] and first.status == "ok"
        for _ in range(7):  # more runs than the breaker threshold; the unchanged listing is skipped
            assert driver.run(s, source, client, data_dir=tmp_path).status == "skipped"
            s.commit()
        assert sources_repo.load_breaker(s.get(Source, source.id))[0] == 0  # type: ignore[arg-type]
        assert s.execute(select(func.count()).select_from(FetchRun).where(FetchRun.status == RunStatus.ERROR)).scalar_one() == 0
        assert s.execute(select(func.count()).select_from(Event)).scalar_one() == 3  # the other three circulars


def test_an_unchanged_npci_listing_is_skipped_on_the_second_run(clean_db: Engine, tmp_path: Path) -> None:
    client, seen = npci_world()
    with Session(bind=clean_db) as s:
        source = npci_source(s)
        first = driver.run(s, source, client, data_dir=tmp_path)
        s.commit()
        assert first.items_new == 3 and first.status == "ok"
        # the members-only item failed with 403 (not an error), so the listing hash was stored on an `ok` run
        seen.clear()
        second = driver.run(s, source, client, data_dir=tmp_path)
        assert second.status == "skipped" and seen == [NPCI_URL]  # only the listing was requested


def test_the_synthetic_npci_circulars_get_references_default_applies_to_and_an_addendum_edge(
    synced_db: Engine, tmp_path: Path, factory: SessionFactory
) -> None:
    client, _ = npci_world()
    with Session(bind=synced_db) as s:
        s.execute(Source.__table__.update().where(Source.key == "npci_upi").values(enabled=True))
        s.commit()
    from regthreads.fetch.service import fetch_source

    assert fetch_source("npci_upi", client=client, data_dir=tmp_path, session_factory=factory).items_new == 3
    report = pipeline.tick(data_dir=tmp_path, session_factory=factory, settings=settings(llm_model=""))
    assert report.ok, report.errors
    with Session(bind=synced_db) as s:
        by_title = {e.title: e for e in s.execute(select(Event)).scalars()}
        base = by_title["OC 95 - Guideline on usage of UPI APIs"]
        addendum = by_title["Addendum to OC 95 - API usage limits"]
        assert base.published_at.date().isoformat() == "2025-09-24"  # 25 September 2025 00:00 IST, stored UTC
        assert base.applies_to == ["PSP_BANK", "TPAP", "UPI_ISSUER_BANK", "UPI_ACQUIRER"]  # "All Members" -> the product default
        assert "NPCI/UPI/OC-95" in addendum.references_out and addendum.change_type is not None
        assert addendum.change_type.value == "amendment"


# --------------------------------------------------------------------------- gold evaluation
def make_gold_world(s: Session) -> None:
    rbi = make_source(s, "rbi_notifications")
    sebi = make_source(s, "sebi_rss", issuer="SEBI")
    import datetime as dt

    from regthreads.db.models import ChangeType, DocKind, EffectiveDateKind, EntityType, Vertical

    s.add_all([EntityType(code="SCB", label="SCB", regulator="RBI"), EntityType(code="SFB", label="SFB", regulator="RBI", parent_code="SCB"),
               EntityType(code="PAYMENTS_BANK", label="PB", regulator="RBI", parent_code="SCB")])  # fmt: skip
    s.flush()
    for key, src, extra in (
        ("a", rbi, dict(reference_number="RBI/2026-27/300", change_type=ChangeType.NEW, effective_date=dt.date(2027, 4, 1),
                        effective_date_kind=EffectiveDateKind.EXPLICIT, applies_to=["SCB"], applies_to_exclusions=["SFB"],
                        references_out=["RBI/2025-26/148"], verticals=[Vertical.PAYMENTS])),
        ("b", rbi, dict(reference_number="RBI/2026-27/301", change_type=ChangeType.EXTENSION, effective_date=dt.date(2027, 5, 1),
                        effective_date_kind=EffectiveDateKind.EXPLICIT, applies_to=["PAYMENTS_BANK"],
                        references_out=["RBI/2025-26/148"], verticals=[Vertical.LENDING])),
        ("c", sebi, dict(change_type=ChangeType.NEW, effective_date_kind=EffectiveDateKind.NOT_APPLICABLE, verticals=[Vertical.OTHER])),
    ):  # fmt: skip
        raw = make_raw(s, src, "text", content_hash=f"synthetic-hash-{key}")
        make_event(s, src, raw=raw, doc_kind=DocKind.ORDER if key == "c" else DocKind.CIRCULAR, **extra)  # type: ignore[arg-type]
    s.flush()


def test_the_final_stage_scores_the_synthetic_gold_set(clean_db: Engine) -> None:
    items = gold.load(FIXTURES / "gold" / "synthetic_gold.jsonl")
    with Session(bind=clean_db) as s:
        make_gold_world(s)
        report = metrics.evaluate(s, items, "final")
        assert (report.total_items, report.matched, len(report.unmatched)) == (4, 3, 1)
        o = {k: v.value for k, v in report.overall.items()}
        assert o["reference_number"] == 1.0 and o["doc_kind"] == 1.0 and o["verticals"] == 1.0
        assert o["effective_date"] == pytest.approx(2 / 3)  # item b has the wrong date
        assert o["applies_to"] == pytest.approx(2 / 3)  # item b: {SCB + children} expected, {PAYMENTS_BANK} stored
        assert o["references_out"] == pytest.approx((1.0 + 2 / 3 + 1.0) / 3)
        assert set(report.by_issuer) == {"RBI", "SEBI"} and report.by_issuer["SEBI"]["doc_kind"].value == 1.0
        failed = {(f.field, f.issuer) for f in report.failures}
        assert ("effective_date", "RBI") in failed and ("applies_to", "RBI") in failed and ("doc_kind", "RBI") not in failed
        prf = report.applies_to_prf
        assert prf is not None and 0 < prf[0] <= 1 and 0 < prf[1] <= 1
        text = report.render()
        assert "stage: final" in text and "not in the database" in text and "failures (" in text and "overall" in text


def test_the_rules_stage_recomputes_from_the_stored_text(synced_db: Engine) -> None:
    text = "RBI/2026-2027/300\nSeptember 22, 2026\nAll Scheduled Commercial Banks\nMadam/Sir\nWith effect from April 1, 2027. " + "padding " * 80
    with Session(bind=synced_db) as s:
        source = sources_repo.get_by_key(s, "rbi_notifications")
        raw = make_raw(s, source, text, content_hash="synthetic-hash-a")  # type: ignore[arg-type]
        make_event(s, source, raw=raw, title="Know your customer norms", reference_number="WRONG")  # type: ignore[arg-type]
        items = [gold.GoldItem("synthetic-hash-a", "RBI", {
            "reference_number": "RBI/2026-27/300", "doc_kind": "circular", "change_type": "new", "effective_date": "2027-04-01",
            "effective_date_kind": "explicit", "applies_to": ["SCB"], "applies_to_exclusions": [], "references_out": [], "verticals": ["other"],
        })]  # fmt: skip
        stored = metrics.evaluate(s, items, "final")
        rules_only = metrics.evaluate(s, items, "rules")
        assert stored.overall["reference_number"].value == 0.0  # what the event holds
        assert rules_only.overall["reference_number"].value == 1.0  # what the rules would say
        assert rules_only.overall["effective_date"].value == 1.0 and rules_only.overall["applies_to"].value == 1.0


def test_the_llm_stage_runs_the_model_on_gold_items_only_and_logs_the_calls(synced_db: Engine) -> None:
    with Session(bind=synced_db) as s:
        source = sources_repo.get_by_key(s, "rbi_notifications")
        raw = make_raw(s, source, "RBI/2026-2027/300\nSeptember 22, 2026\nMadam/Sir\n" + "padding " * 80, content_hash="synthetic-hash-a")  # type: ignore[arg-type]
        make_event(s, source, raw=raw, title="Merchant onboarding")  # type: ignore[arg-type]
        make_event(s, source, title="Not in the gold set")  # type: ignore[arg-type]
        items = [gold.GoldItem("synthetic-hash-a", "RBI", {
            "reference_number": "RBI/2026-27/300", "doc_kind": "circular", "change_type": "new", "effective_date": "2027-04-01",
            "effective_date_kind": "explicit", "applies_to": ["PA", "PPI_ISSUER"], "applies_to_exclusions": [],
            "references_out": ["RBI/2025-26/148"], "verticals": ["payments"],
        })]  # fmt: skip
        fake = FakeLlm()
        report = metrics.evaluate(s, items, "llm", settings=settings(), caller=fake)
        assert len(fake.calls) == 1 and s.execute(select(func.count()).select_from(LlmCall)).scalar_one() == 1
        assert report.overall["effective_date"].value == 1.0 and report.overall["applies_to"].value == 1.0
        assert report.overall["references_out"].value == 1.0
        # evaluation never writes extraction results back
        assert all(e.extraction_status == ExtractionStatus.PENDING for e in s.execute(select(Event)).scalars())


def test_eval_run_on_an_empty_gold_set_says_so_and_exits_nonzero(clean_db: Engine, tmp_path: Path) -> None:
    empty = tmp_path / "gold.jsonl"
    empty.write_text("")
    result = CliRunner().invoke(app, ["eval", "run", "--gold", str(empty)])
    assert result.exit_code == 1
    assert "gold set is empty" in result.output and "nothing to evaluate" in result.output and "%" not in result.output
    shipped = CliRunner().invoke(app, ["eval", "run", "--stage", "rules"])
    assert shipped.exit_code == 1 and "empty" in shipped.output


def test_eval_run_cli_prints_the_table_for_matched_items(synced_db: Engine) -> None:
    with Session(bind=synced_db) as s:
        make_gold_world_synced(s)
        s.commit()
    result = CliRunner().invoke(app, ["eval", "run", "--gold", str(FIXTURES / "gold" / "synthetic_gold.jsonl")])
    assert result.exit_code == 0, result.output
    assert "effective_date" in result.output and "applies_to micro P/R/F1" in result.output


def make_gold_world_synced(s: Session) -> None:
    from regthreads.db.models import ChangeType, DocKind, EffectiveDateKind, Vertical

    rbi = sources_repo.get_by_key(s, "rbi_notifications")
    raw = make_raw(s, rbi, "t", content_hash="synthetic-hash-a")  # type: ignore[arg-type]
    make_event(s, rbi, raw=raw, doc_kind=DocKind.CIRCULAR, change_type=ChangeType.NEW, effective_date_kind=EffectiveDateKind.UNKNOWN,  # type: ignore[arg-type]
               verticals=[Vertical.OTHER])  # fmt: skip


# --------------------------------------------------------------------------- the whole tick, twice
def test_the_full_tick_through_the_llm_stage_is_idempotent(
    synced_db: Engine, factory: SessionFactory, tmp_path: Path
) -> None:
    import httpx

    sites = FakeSites()
    client = PoliteClient(contact_email="t@example.invalid", transport=httpx.MockTransport(sites), sleep=lambda s: None)
    fetch_all(client, tmp_path, factory)
    fake = FakeLlm()
    cfg = settings(llm_daily_budget_usd=50.0)

    first = pipeline.tick(data_dir=tmp_path, session_factory=factory, settings=cfg, llm_caller=fake, llm_limit=500)
    assert first.ok, first.errors
    assert first.ran[:4] == ["parse", "extract_rules", "extract_llm", "link_citations"]  # then pairing, similarity, thread
    assert len(fake.calls) > 0

    with Session(bind=synced_db) as s:
        llm_done = list(s.execute(select(Event).where(Event.extraction_status == ExtractionStatus.LLM_DONE)).scalars())
        assert llm_done and all(e.summary and e.extraction_model == "test/model" for e in llm_done)
        before_events = s.execute(select(Event.id, Event.updated_at, Event.extraction_status, Event.summary)).all()
        before_calls = s.execute(select(func.count()).select_from(LlmCall)).scalar_one()
        assert before_calls == len(fake.calls)
    before_rows = counts(synced_db)

    second = pipeline.tick(data_dir=tmp_path, session_factory=factory, settings=cfg, llm_caller=fake, llm_limit=500)
    assert second.ok, second.errors
    with Session(bind=synced_db) as s:
        assert s.execute(select(func.count()).select_from(LlmCall)).scalar_one() == before_calls  # no new calls
        assert s.execute(select(Event.id, Event.updated_at, Event.extraction_status, Event.summary)).all() == before_events
    assert counts(synced_db) == before_rows
    assert len(fake.calls) == before_calls
    assert "extract_llm: extracted=0" in " ".join(second.lines())
