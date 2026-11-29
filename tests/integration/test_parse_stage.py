"""The parse stage, and §13.4-5: retention is enforced here, and this file proves it."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from regthreads.db.models import Event, ExtractionStatus, RawDocument, RetentionPolicy, TextMethod
from regthreads.fetch import storage
from regthreads.parse import runner
from regthreads.parse.ocr import Ocr
from tests.helpers import make_image_only_pdf, make_pdf
from tests.integration.factories import make_event, make_raw, make_source

pytestmark = pytest.mark.integration

LONG_ENGLISH = (
    "The Reserve Bank of India has reviewed the existing instructions on payment aggregators and has decided "
    "to issue the following directions to all regulated entities. "
) * 8  # well over 300 characters
HINDI = "भारतीय रिज़र्व बैंक ने भुगतान एग्रीगेटर्स पर निर्देशों को संशोधित करने का निर्णय लिया है। " * 8


def spool(data_dir: Path, content: bytes, mime: str) -> tuple[str, str]:
    digest = hashlib.sha256(content).hexdigest()
    return storage.write(data_dir, digest, mime, content), digest


def pending_raw(
    s: Session, data_dir: Path, content: bytes, mime: str, **source_kw: object
) -> tuple[RawDocument, Event]:
    source = make_source(s, **source_kw)  # type: ignore[arg-type]
    path, digest = spool(data_dir, content, mime)
    raw = make_raw(s, source, None, storage_path=path, content_hash=digest, mime=mime)
    event = make_event(s, source, raw=raw)
    return raw, event


def test_full_retention_keeps_the_text_and_the_file(clean_db: Engine, tmp_path: Path) -> None:
    with Session(bind=clean_db) as s:
        raw, _ = pending_raw(s, tmp_path, f"<html><body><p>{LONG_ENGLISH}</p></body></html>".encode(), "text/html")
        result = runner.run(s, data_dir=tmp_path)
        assert result.report.counts == {"parsed": 1, "failed": 0, "dropped": 0}
        s.refresh(raw)
        assert raw.text and len(raw.text) > 300
        assert raw.text_method == TextMethod.HTML and raw.language == "en"
        assert raw.storage_path and (tmp_path / raw.storage_path).exists()
        assert result.transient_texts == {}  # nothing needs to travel in memory


def test_excerpt_retention_never_keeps_a_body_or_a_path(clean_db: Engine, tmp_path: Path) -> None:
    """§13.4-5, the proof: an `excerpt` source ends with <=300 characters and no file, anywhere."""
    with Session(bind=clean_db) as s:
        raw, event = pending_raw(
            s,
            tmp_path,
            f"<html><body><p>{LONG_ENGLISH}</p></body></html>".encode(),
            "text/html",
            key="editorial_demo",
            issuer="Demo",
            retention=RetentionPolicy.EXCERPT,
            source_type="editorial",  # type: ignore[arg-type]
            is_fact_source=False,
        )
        path = raw.storage_path
        assert path and (tmp_path / path).exists()  # it was spooled for the parser...

        result = runner.run(s, data_dir=tmp_path)
        s.refresh(raw)
        s.refresh(event)

        assert raw.storage_path is None  # ...and is gone
        assert not (tmp_path / path).exists()
        assert raw.text is not None and len(raw.text) <= 300
        assert event.excerpt is not None and len(event.excerpt) <= 300
        assert event.excerpt == raw.text
        # nothing longer than an excerpt is anywhere in the row
        assert all(len(str(v)) <= 300 for v in (raw.text, event.excerpt, event.summary or ""))
        assert list((tmp_path / "raw").rglob("*.*")) == []
        # the full text exists only in memory, for the rules stage of this same tick
        assert len(result.transient_texts[raw.id]) > 300


def test_metadata_retention_stores_nothing(clean_db: Engine, tmp_path: Path) -> None:
    with Session(bind=clean_db) as s:
        raw, event = pending_raw(
            s, tmp_path, f"<p>{LONG_ENGLISH}</p>".encode(), "text/html", key="meta", retention=RetentionPolicy.METADATA
        )
        result = runner.run(s, data_dir=tmp_path)
        s.refresh(raw)
        s.refresh(event)
        assert raw.text is None and raw.storage_path is None and event.excerpt is None
        assert raw.text_method == TextMethod.HTML  # parsed, so it is not picked up again
        assert raw.id in result.transient_texts
        assert runner.run(s, data_dir=tmp_path).report.counts["parsed"] == 0


def test_a_pdf_is_read_page_by_page(clean_db: Engine, tmp_path: Path) -> None:
    pdf = make_pdf("Page one. " * 40, "Page two. " * 40)
    with Session(bind=clean_db) as s:
        raw, _ = pending_raw(s, tmp_path, pdf, "application/pdf")
        runner.run(s, data_dir=tmp_path)
        s.refresh(raw)
        assert raw.text_method == TextMethod.NATIVE and raw.page_count == 2 and raw.ocr_pages == 0
        assert raw.text and "Page one." in raw.text and "Page two." in raw.text


def test_the_ocr_seam_fills_scanned_pages(clean_db: Engine, tmp_path: Path) -> None:
    class FakeOcr:
        def recognise(self, pdf_bytes: bytes, pages: list[int]) -> dict[int, str]:
            return dict.fromkeys(pages, "Recognised text from the scan. " * 20)

    ocr: Ocr = FakeOcr()
    with Session(bind=clean_db) as s:
        raw, _ = pending_raw(s, tmp_path, make_image_only_pdf(), "application/pdf")
        runner.run(s, data_dir=tmp_path, ocr=ocr)
        s.refresh(raw)
        assert raw.text_method == TextMethod.OCR and raw.ocr_pages == 1
        assert raw.text and "Recognised text" in raw.text


def test_a_scan_with_no_ocr_fails_with_a_message_that_names_the_missing_piece(clean_db: Engine, tmp_path: Path) -> None:
    with Session(bind=clean_db) as s:
        raw, event = pending_raw(s, tmp_path, make_image_only_pdf(), "application/pdf")
        result = runner.run(s, data_dir=tmp_path)
        s.refresh(raw)
        assert result.report.counts["failed"] == 1
        assert raw.parse_attempts == 1 and raw.text is None and "OCR" in (raw.parse_error or "")
        s.refresh(event)
        assert event.extraction_status == ExtractionStatus.PENDING  # not failed yet: 3 attempts (§2.5)


def test_three_failed_attempts_fail_the_events(clean_db: Engine, tmp_path: Path) -> None:
    """F038: the counter is `raw_documents.parse_attempts`, and at 3 the events become `failed`."""
    with Session(bind=clean_db) as s:
        raw, event = pending_raw(s, tmp_path, b"%PDF-1.7 truncated garbage", "application/pdf")
        for expected in (1, 2, 3):
            runner.run(s, data_dir=tmp_path)
            s.refresh(raw)
            assert raw.parse_attempts == expected
        s.refresh(event)
        assert event.extraction_status == ExtractionStatus.FAILED and event.review_reason == "parse_failed"
        assert runner.run(s, data_dir=tmp_path).report.counts["failed"] == 0  # no longer picked up


def test_a_missing_file_is_a_failed_attempt_not_a_crash(clean_db: Engine, tmp_path: Path) -> None:
    with Session(bind=clean_db) as s:
        source = make_source(s)
        raw = make_raw(s, source, None, storage_path="raw/ab/gone.html")
        make_event(s, source, raw=raw)
        runner.run(s, data_dir=tmp_path)
        s.refresh(raw)
        assert raw.parse_attempts == 1 and "cannot read" in (raw.parse_error or "")


def test_hindi_documents_are_dropped_but_kept_for_the_audit_trail(clean_db: Engine, tmp_path: Path) -> None:
    with Session(bind=clean_db) as s:
        raw, event = pending_raw(s, tmp_path, f"<html><body><p>{HINDI}</p></body></html>".encode(), "text/html")
        result = runner.run(s, data_dir=tmp_path)
        assert result.report.counts["dropped"] == 1
        s.refresh(raw)
        s.refresh(event)
        assert raw.language == "hi"
        assert event.extraction_status == ExtractionStatus.SKIPPED and event.review_reason == "non_english:hi"


def test_parsing_twice_changes_nothing(clean_db: Engine, tmp_path: Path) -> None:
    with Session(bind=clean_db) as s:
        pending_raw(s, tmp_path, f"<p>{LONG_ENGLISH}</p>".encode(), "text/html")
        assert runner.run(s, data_dir=tmp_path).report.counts["parsed"] == 1
        assert runner.run(s, data_dir=tmp_path).report.counts == {"parsed": 0, "failed": 0, "dropped": 0}
        assert len(list(s.execute(select(RawDocument)).scalars())) == 1


def test_a_body_selector_from_config_is_used(clean_db: Engine, tmp_path: Path) -> None:
    page = f"<html><body><nav>Menu</nav><div class='circular-body'><p>{LONG_ENGLISH}</p></div><p>Footer junk</p></body></html>"
    with Session(bind=clean_db) as s:
        raw, _ = pending_raw(
            s, tmp_path, page.encode(), "text/html", key="sebi_rss", issuer="SEBI", config={"body_selector": "div.circular-body"}
        )
        runner.run(s, data_dir=tmp_path)
        s.refresh(raw)
        assert raw.text and "Footer junk" not in raw.text and "Menu" not in raw.text
