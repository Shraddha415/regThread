"""parse/html.py, parse/pdf.py, parse/language.py (§2.3). No database, no network."""

from __future__ import annotations

import pytest

from regthreads.parse import language, pdf
from regthreads.parse.html import html_to_text
from regthreads.parse.ocr import NoOcr
from tests.helpers import FIXTURES, make_image_only_pdf, make_pdf

# --------------------------------------------------------------------------- html
FRAGMENT = (
    '<table><tr><td><p>RBI/2026-2027/269<br>A.P. (DIR Series) Circular No. 22</p>'
    '<p align="right">September 23, 2026</p><p>All Category &ndash; I Authorised Dealer Banks</p>'
    "<p>Madam/Sir</p><p>Body &#8377; 4,850 crores.</p></td></tr></table>"
)


def test_a_fragment_keeps_its_line_structure() -> None:
    """§5.3 finds the addressee block by lines, so <br> and <p> must become newlines."""
    lines = [ln for ln in html_to_text(FRAGMENT).splitlines() if ln]
    assert lines[:5] == [
        "RBI/2026-2027/269",
        "A.P. (DIR Series) Circular No. 22",
        "September 23, 2026",
        "All Category \u2013 I Authorised Dealer Banks",
        "Madam/Sir",
    ]
    assert "₹ 4,850" in lines[5] or "₹4,850" in lines[5]


def test_a_selector_wins_and_an_invalid_one_degrades() -> None:
    page = "<html><body><nav>menu</nav><div class='circular-body'><p>The body.</p></div><p>footer</p></body></html>"
    assert html_to_text(page, "div.circular-body") == "The body."
    assert "The body." in html_to_text(page, "div.nonexistent")  # no match -> default path
    assert "The body." in html_to_text(page, "div[[[")  # invalid selector must not crash


def test_scripts_and_styles_are_dropped() -> None:
    text = html_to_text("<div><script>alert(1)</script><style>p{}</style><p>kept</p></div>")
    assert text == "kept"


def test_bytes_in_windows_1252_are_decoded() -> None:
    assert "café" in html_to_text("<p>café</p>".encode("windows-1252"))


def test_the_rbi_feed_description_flattens_to_a_circular() -> None:
    from regthreads.fetch.rss import parse_feed

    entry = parse_feed((FIXTURES / "rbi_notifications" / "listing.xml").read_bytes())[0]
    text = html_to_text(entry.body_html)
    assert text.splitlines()[0] == "RBI/2026-2027/269"
    assert "Madam/Sir" in text


# --------------------------------------------------------------------------- pdf
def test_pdf_text_is_returned_per_page() -> None:
    data = make_pdf("First page text. " * 20, "Second page text. " * 20)
    pages = pdf.extract_pages(data)
    assert pages.page_count == 2
    assert "First page" in pages.pages[0]
    assert "Second page" in pages.pages[1]
    assert pages.low_text_pages() == []


def test_a_scanned_page_is_flagged_for_ocr() -> None:
    pages = pdf.extract_pages(make_image_only_pdf())
    assert pages.page_count == 1
    assert pages.low_text_pages() == [1]


def test_only_the_short_page_is_flagged() -> None:
    pages = pdf.extract_pages(make_pdf("Plenty of native text here. " * 20, "stamp"))
    assert pages.low_text_pages() == [2]


@pytest.mark.parametrize("content", [b"", b"not a pdf", b"%PDF-1.7\ngarbage"])
def test_a_broken_pdf_raises_pdferror_not_a_crash(content: bytes) -> None:
    with pytest.raises(pdf.PdfError):
        pdf.extract_pages(content)


def test_is_pdf_sniffs_the_magic_bytes() -> None:
    assert pdf.is_pdf(make_pdf("x"))
    assert not pdf.is_pdf(b"<html>")


def test_the_default_ocr_recognises_nothing() -> None:
    assert NoOcr().recognise(b"%PDF", [1, 2]) == {}


# --------------------------------------------------------------------------- language
ENGLISH = "The Reserve Bank of India has decided to revise the instructions on payment aggregators. " * 5
HINDI = "भारतीय रिज़र्व बैंक ने भुगतान एग्रीगेटर्स पर निर्देशों को संशोधित करने का निर्णय लिया है। " * 5


def test_english_and_hindi_are_told_apart() -> None:
    assert language.detect_language(ENGLISH) == "en"
    assert language.detect_language(HINDI) == "hi"
    assert language.is_dropped("hi") and not language.is_dropped("en") and not language.is_dropped(None)


def test_detection_is_deterministic() -> None:
    """F070: langdetect is non-deterministic unless seeded."""
    assert {language.detect_language(ENGLISH) for _ in range(25)} == {"en"}


def test_too_little_text_is_not_classified() -> None:
    assert language.detect_language("Circular No. 5") is None
    assert language.detect_language("") is None


def test_a_page_of_numbers_is_not_misread_as_hindi() -> None:
    assert language.detect_language("1,25,000  9:30 AM  10,000  25-Sep-2026 " * 20) != "hi"
