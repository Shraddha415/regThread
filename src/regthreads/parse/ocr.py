"""OCR (§2.3): a page with < 200 characters of native text is rendered at 300 dpi and recognised; at most 30
pages per document (a longer scan is truncated and flagged).

The engine is injectable (:class:`OcrEngine`), so every test uses a fake one and nothing needs Tesseract.
:class:`TesseractEngine` is the real one; if the binary is missing it raises :class:`OcrUnavailable` and the
parse runner logs it, records ``parse_error`` and carries on with native text instead of crashing.
Rendering a page is PDF work and lives in `parse/pdf.py` (the only module that opens a PDF).
"""

from __future__ import annotations

import shutil
from typing import Protocol

from regthreads.logging import get_logger
from regthreads.parse import pdf

log = get_logger(__name__)

OCR_DPI = 300
MAX_OCR_PAGES = 30


class OcrUnavailable(RuntimeError):
    """No OCR engine can run here (Tesseract missing). Not a parse failure."""


class Ocr(Protocol):
    def recognise(self, pdf_bytes: bytes, pages: list[int]) -> dict[int, str]:
        """Text for each requested 1-based page it could read. Missing pages are simply absent."""
        ...


class OcrEngine(Protocol):
    def image_to_text(self, png: bytes) -> str: ...


class NoOcr:
    def recognise(self, pdf_bytes: bytes, pages: list[int]) -> dict[int, str]:
        return {}


class TesseractEngine:
    """pytesseract + the ``tesseract`` binary, imported lazily so the module loads without either."""

    def __init__(self, lang: str = "eng") -> None:
        self.lang = lang

    def image_to_text(self, png: bytes) -> str:
        if shutil.which("tesseract") is None:
            raise OcrUnavailable("the tesseract binary is not installed")
        try:
            import io

            import pytesseract
            from PIL import Image
        except ImportError as exc:
            raise OcrUnavailable(f"pytesseract/Pillow not importable: {exc}") from exc
        with Image.open(io.BytesIO(png)) as image:
            return str(pytesseract.image_to_string(image, lang=self.lang))


class PdfOcr:
    """Render scanned pages with PyMuPDF (via `parse/pdf.py`) and hand each image to ``engine``."""

    def __init__(self, engine: OcrEngine | None = None, *, dpi: int = OCR_DPI, max_pages: int = MAX_OCR_PAGES) -> None:
        self.engine: OcrEngine = engine or TesseractEngine()
        self.dpi = dpi
        self.max_pages = max_pages
        #: Pages beyond the cap on the last call, for the runner to flag as truncated.
        self.skipped_pages = 0

    def recognise(self, pdf_bytes: bytes, pages: list[int]) -> dict[int, str]:
        self.skipped_pages = max(0, len(pages) - self.max_pages)
        out: dict[int, str] = {}
        for number in pages[: self.max_pages]:
            text = self.engine.image_to_text(pdf.render_page_png(pdf_bytes, number, self.dpi)).strip()
            if text:
                out[number] = text
        return out
