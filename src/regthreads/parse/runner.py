"""The parse stage (§2.2, §2.3) — and where retention is enforced (§13.4-5).

For every raw document with no text: read the spooled bytes, extract text (PDF → PyMuPDF per page, HTML →
`parse/html.py`), detect the language, then apply the source's retention policy:

========  =========================================================================================
full      the whole text is stored; the spooled file stays
excerpt   `raw_documents.text` and `events.excerpt` get the first 300 characters; the file is
          **deleted** and `storage_path` is cleared; the full text is returned in memory only
metadata  nothing is stored; the file is deleted; the full text is returned in memory only
========  =========================================================================================

The in-memory text is what lets the rules stage still read an excerpt source in the same tick (§2.3:
"the text is passed forward *in memory only*").
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from pathlib import Path

from sqlalchemy.orm import Session

from regthreads import features
from regthreads.db.models import AlertKind, RawDocument, RetentionPolicy, Source, TextMethod
from regthreads.db.repo import alerts as alerts_repo
from regthreads.db.repo import parse as parse_repo
from regthreads.fetch import storage
from regthreads.logging import get_logger
from regthreads.parse import pdf
from regthreads.parse.html import find_pdf_link, html_to_text
from regthreads.parse.language import detect_language, is_dropped
from regthreads.parse.ocr import MAX_OCR_PAGES, NoOcr, Ocr, OcrUnavailable, PdfOcr
from regthreads.stage import StageReport

log = get_logger(__name__)

EXCERPT_CHARS = 300  # §3.3 / NFR-4


@dataclass
class ParseResult:
    report: StageReport
    #: Full text of documents whose retention forbids storing it, keyed by raw document id.
    transient_texts: dict[uuid.UUID, str] = field(default_factory=dict)


class ParseFailure(Exception):
    pass


def _extract(
    raw: RawDocument, content: bytes, source: Source, ocr: Ocr
) -> tuple[str, TextMethod, int | None, int, str | None]:
    """``(text, method, page_count, ocr_pages, note)`` or raise :class:`ParseFailure`.

    ``note`` is a non-fatal problem worth keeping in ``parse_error`` (OCR missing, scan truncated).
    """
    if pdf.is_pdf(content) or (raw.mime or "").lower() == "application/pdf":
        try:
            pages = pdf.extract_pages(content)
        except pdf.PdfError as exc:
            raise ParseFailure(str(exc)) from exc
        texts = list(pages.pages)
        scanned = pages.low_text_pages()
        recognised: dict[int, str] = {}
        note: str | None = None
        if scanned:
            try:
                recognised = ocr.recognise(content, scanned)
            except OcrUnavailable as exc:
                # Not a parse failure: carry on with the native text and say why the scan stayed unread.
                note = f"ocr_unavailable: {exc}"
                log.warning("parse.ocr_unavailable", raw_document=str(raw.id), error=str(exc))
            except pdf.PdfError as exc:
                note = f"ocr_failed: {exc}"
            skipped = getattr(ocr, "skipped_pages", 0)
            if skipped:
                note = f"ocr_truncated: {skipped} scanned page(s) beyond the {MAX_OCR_PAGES}-page cap were not read"
        for number, text in recognised.items():
            # keep whichever reading is longer: a page with 150 native characters may be mostly a stamp
            if 1 <= number <= len(texts) and len(text.strip()) > len(texts[number - 1].strip()):
                texts[number - 1] = text
        body = "\n\n".join(t.strip() for t in texts if t.strip())
        if not body:
            raise ParseFailure(f"no text layer in the PDF (a scan; OCR read nothing: {note or 'no engine result'})")
        method = (
            TextMethod.NATIVE
            if not recognised
            else (TextMethod.MIXED if len(recognised) < len(texts) else TextMethod.OCR)
        )
        return body, method, pages.page_count, len(recognised), note
    selector = source.config.get("body_selector")
    text = html_to_text(content, selector if isinstance(selector, str) else None)
    if not text.strip():
        raise ParseFailure("no text could be extracted from the page")
    return text, TextMethod.HTML, None, 0, None


def run(
    session: Session,
    *,
    data_dir: Path,
    ocr: Ocr | None = None,
    limit: int = 200,
) -> ParseResult:
    if not features.is_enabled(session, "parse"):
        log.info("parse.skipped", reason="feature 'parse' is switched off")
        return ParseResult(StageReport("parse", skipped=True))

    if ocr is None:
        ocr = PdfOcr() if features.is_enabled(session, "ocr") else NoOcr()
    result = ParseResult(StageReport("parse", counts={"parsed": 0, "failed": 0, "dropped": 0}))
    counts = result.report.counts
    gave_up = 0

    for raw, source in parse_repo.pending(session, limit):
        try:
            if raw.storage_path is None:
                raise ParseFailure("no stored bytes to parse")
            try:
                content = storage.read(data_dir, raw.storage_path)
            except OSError as exc:
                raise ParseFailure(f"cannot read stored bytes: {exc}") from exc
            text, method, page_count, ocr_pages, note = _extract(raw, content, source, ocr)
        except ParseFailure as exc:
            gave_up += parse_repo.record_failure(session, raw, str(exc))  # True on the third attempt
            counts["failed"] += 1
            log.warning("parse.failed", raw_document=str(raw.id), attempts=raw.parse_attempts, error=str(exc))
            continue

        text = text.replace("\x00", "")  # PostgreSQL text cannot hold NUL
        language = detect_language(text)
        retention = source.retention

        if retention is RetentionPolicy.FULL:
            stored: str | None = text
        elif retention is RetentionPolicy.EXCERPT:
            stored = text[:EXCERPT_CHARS]
            parse_repo.set_excerpt(session, raw.id, stored)
            result.transient_texts[raw.id] = text
        else:
            stored = None
            result.transient_texts[raw.id] = text

        keep = retention is RetentionPolicy.FULL
        if not keep and raw.storage_path:
            storage.delete(data_dir, raw.storage_path)
        parse_repo.save_parsed(
            session,
            raw,
            text=stored,
            method=method,
            page_count=page_count,
            ocr_pages=ocr_pages,
            language=language,
            keep_file=keep,
            note=note,
        )
        if method is TextMethod.HTML and source.config.get("capture_pdf_link"):
            link = find_pdf_link(content, raw.url)
            if link:
                parse_repo.set_pdf_url(session, raw.id, link)
        if is_dropped(language):
            parse_repo.drop_events(session, raw.id, f"non_english:{language}")
            result.transient_texts.pop(raw.id, None)
            counts["dropped"] += 1
        counts["parsed"] += 1
    if gave_up:  # §2.5: three attempts, then `failed` + one alert a day (the health run uses the same fingerprint)
        alerts_repo.raise_once(
            session,
            AlertKind.PARSE_FAILURE,
            f"{gave_up} document(s) could not be read after three attempts",
            key="pipeline",
        )
    return result
