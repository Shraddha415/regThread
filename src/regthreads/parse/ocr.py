"""The OCR seam. Phase 1 ships only the interface; Phase 2 adds a tesseract implementation.

The runner asks an :class:`Ocr` for the text of the pages `pdf.extract_pages` flagged as scans (§2.3: a
page under 200 characters is rendered at 300 dpi and recognised; 30-page cap per document). Phase 1's
:class:`NoOcr` recognises nothing, so a scanned PDF parses to whatever native text it has, and a PDF with
none at all is recorded as a parse failure with a message that says OCR is the missing piece.
"""

from __future__ import annotations

from typing import Protocol


class Ocr(Protocol):
    def recognise(self, pdf_bytes: bytes, pages: list[int]) -> dict[int, str]:
        """Text for each requested 1-based page it could read. Missing pages are simply absent."""
        ...


class NoOcr:
    def recognise(self, pdf_bytes: bytes, pages: list[int]) -> dict[int, str]:
        return {}
