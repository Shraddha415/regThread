"""PDF text extraction with PyMuPDF — the only module that opens a PDF (§2.3, §13.4-2).

Returns the text **per page** so the runner can apply §2.3's rule: a page with fewer than
:data:`MIN_PAGE_CHARS` characters is a scan, and Phase 2's OCR fills it in (`parse/ocr.py`).
"""

from __future__ import annotations

from dataclasses import dataclass

import pymupdf

#: §2.3: below this a page is treated as an image and handed to OCR.
MIN_PAGE_CHARS = 200
#: A defence against a pathological PDF: we never extract more than this many pages (§10).
MAX_PAGES = 400


class PdfError(ValueError):
    """The bytes are not a readable, unencrypted PDF."""


@dataclass(frozen=True)
class PdfPages:
    pages: tuple[str, ...]
    page_count: int

    def low_text_pages(self) -> list[int]:
        """1-based numbers of pages that look scanned."""
        return [i for i, text in enumerate(self.pages, start=1) if len(text.strip()) < MIN_PAGE_CHARS]


def is_pdf(content: bytes) -> bool:
    return content[:1024].lstrip().startswith(b"%PDF")


def extract_pages(content: bytes) -> PdfPages:
    try:
        doc = pymupdf.open(stream=content, filetype="pdf")
    except Exception as exc:  # pymupdf raises several unrelated types for a bad file
        raise PdfError(f"not a readable PDF: {exc}") from exc
    try:
        if doc.needs_pass or doc.is_encrypted:
            raise PdfError("PDF is encrypted")
        count = doc.page_count
        pages = tuple(str(doc[i].get_text("text")) for i in range(min(count, MAX_PAGES)))
        return PdfPages(pages=pages, page_count=count)
    except PdfError:
        raise
    except Exception as exc:
        raise PdfError(f"could not extract text: {exc}") from exc
    finally:
        doc.close()


def render_page_png(content: bytes, page_number: int, dpi: int) -> bytes:
    """One page as a PNG at ``dpi`` (1-based), for OCR (§2.3)."""
    try:
        doc = pymupdf.open(stream=content, filetype="pdf")
    except Exception as exc:
        raise PdfError(f"not a readable PDF: {exc}") from exc
    try:
        pixmap = doc[page_number - 1].get_pixmap(dpi=dpi)
        return bytes(pixmap.tobytes("png"))
    except Exception as exc:
        raise PdfError(f"could not render page {page_number}: {exc}") from exc
    finally:
        doc.close()
