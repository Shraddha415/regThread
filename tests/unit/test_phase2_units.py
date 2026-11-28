"""Phase 2 pure pieces: OCR with a fake engine, the NPCI adapter on synthetic listings, gold/metrics, PDF links,
relevance eligibility. No database, no network, no Tesseract, no model."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

import httpx
import pytest

from regthreads.db.models import DocKind, SourceType
from regthreads.eval import gold, metrics
from regthreads.extract.rules import refs, relevance
from regthreads.fetch import base
from regthreads.fetch.base import RunState, SourceView
from regthreads.fetch.http import PoliteClient
from regthreads.ist import IST
from regthreads.parse import ocr, pdf
from regthreads.parse.html import find_pdf_link
from tests.helpers import FIXTURES, make_image_only_pdf, make_pdf, routed_transport

# --------------------------------------------------------------------------- OCR (a fake engine throughout)


class FakeEngine:
    def __init__(self, text: str = "Recognised words from a scanned page. " * 8) -> None:
        self.text, self.images = text, []

    def image_to_text(self, png: bytes) -> str:
        self.images.append(png)
        return self.text


def test_pages_are_rendered_at_300_dpi_and_recognised() -> None:
    engine = FakeEngine()
    result = ocr.PdfOcr(engine).recognise(make_image_only_pdf(2), [1, 2])
    assert set(result) == {1, 2} and all("Recognised words" in t for t in result.values())
    assert all(png.startswith(b"\x89PNG") for png in engine.images)
    # 300 dpi of an A4 page is ~2480 px wide; a 72 dpi render would be ~595
    import struct

    width = struct.unpack(">I", engine.images[0][16:20])[0]
    assert 2400 < width < 2600


def test_at_most_thirty_pages_are_recognised_and_the_rest_are_counted() -> None:
    engine = FakeEngine()
    runner = ocr.PdfOcr(engine)
    result = runner.recognise(make_image_only_pdf(35), list(range(1, 36)))
    assert len(result) == len(engine.images) == 30 and runner.skipped_pages == 5 and 31 not in result


def test_a_page_the_engine_could_not_read_is_simply_absent() -> None:
    assert ocr.PdfOcr(FakeEngine("   ")).recognise(make_image_only_pdf(), [1]) == {}


def test_the_real_engine_reports_a_missing_binary_instead_of_crashing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("shutil.which", lambda name: None)
    with pytest.raises(ocr.OcrUnavailable, match="tesseract"):
        ocr.TesseractEngine().image_to_text(b"\x89PNG")
    with pytest.raises(ocr.OcrUnavailable):
        ocr.PdfOcr().recognise(make_image_only_pdf(), [1])


def test_rendering_a_page_that_does_not_exist_is_a_pdf_error() -> None:
    with pytest.raises(pdf.PdfError):
        pdf.render_page_png(make_pdf("one page"), 9, 72)


# --------------------------------------------------------------------------- NPCI adapter (synthetic listing)
URL = "https://www.npci.org.in/circulars/upi"
CFG = {"product": "UPI", "item_selector": "a[href*='/PDF/npci/upi/circular/']"}
SYNTHETIC = FIXTURES / "npci_upi" / "synthetic" / "listing.html"


def npci_view() -> SourceView:
    return SourceView(
        id=1, key="npci_upi", source_type=SourceType.REGULATOR, issuer="NPCI", url=URL, retention="full",
        is_fact_source=True, config=CFG,
    )  # fmt: skip


def npci_client(seen: list[str] | None = None) -> PoliteClient:
    response = httpx.Response(200, content=SYNTHETIC.read_bytes(), headers={"content-type": "text/html"})
    return PoliteClient(
        contact_email="t@example.invalid", transport=routed_transport({URL: response}, seen), sleep=lambda s: None
    )


def test_the_synthetic_fixtures_say_they_are_synthetic() -> None:
    assert (SYNTHETIC.parent / "README.md").read_text().startswith("SYNTHETIC.")


def test_every_npci_source_is_registered_and_ships_disabled() -> None:
    from regthreads.config_loader import load_config

    keys = {s.key: s for s in load_config().sources if s.key.startswith("npci_")}
    assert len(keys) == 7 and all(base.get_adapter(k) is not None for k in keys)
    assert not any(s.enabled for s in keys.values()), "V7 is FAIL: no NPCI source may ship enabled"


def test_listing_items_dates_addenda_and_non_circular_links() -> None:
    adapter = base.get_adapter("npci_upi")
    assert adapter is not None
    run = RunState()
    items = adapter.list_items(npci_client(), npci_view(), run)
    assert [i.title for i in items] == [
        "OC 95 - Guideline on usage of UPI APIs",
        "Addendum to OC 95 - API usage limits",
        "OC 97 - Merchant onboarding (scanned)",
        "OC 98 - Member-only technical specification",
    ]  # the "About us" link is not an item
    assert items[0].document_url == "https://www.npci.org.in/PDF/npci/upi/circular/2025/OC-95-guideline-on-usage-of-upi-apis.pdf"
    assert items[0].published_at == dt.datetime(2025, 9, 25, tzinfo=IST)
    assert items[1].published_at == dt.datetime(2025, 10, 2, tzinfo=IST) and items[1].extra == {"addendum": True}
    assert items[2].published_at is None  # no date in the row: the driver falls back, the rules read the PDF
    assert items[3].published_at == dt.datetime(2025, 10, 10, tzinfo=IST)  # 10.10.2025 is day-first
    assert all(adapter.doc_kind_for(i) is DocKind.CIRCULAR for i in items)
    assert run.listing_hash


def test_an_unchanged_listing_is_skipped_by_its_hash() -> None:
    adapter = base.get_adapter("npci_upi")
    assert adapter is not None
    first = RunState()
    adapter.list_items(npci_client(), npci_view(), first)
    again = RunState(prev_listing_hash=first.listing_hash)
    assert adapter.list_items(npci_client(), npci_view(), again) == []
    assert again.not_modified is True
    changed = RunState(prev_listing_hash="some other hash")
    assert len(adapter.list_items(npci_client(), npci_view(), changed)) == 4 and changed.not_modified is False


def test_the_hash_ignores_the_order_of_the_links() -> None:
    a, b = RunState(), RunState()
    a.hash_listing(["x", "y", "z"])
    b.hash_listing(["z", "x", "y"])
    assert a.listing_hash == b.listing_hash


def test_an_addendum_cites_its_base_circular_and_is_not_given_the_base_number() -> None:
    target = refs.npci_addendum_target("Addendum to OC 95 - API usage limits", "UPI")
    assert target is not None and target.canonical == "NPCI/UPI/OC-95" and target.issuer == "NPCI"
    assert refs.npci_addendum_target("OC 95 - Guideline", "UPI") is None
    result = refs.analyse("Body.", issuer="NPCI", doc_kind="circular", published=dt.date(2025, 10, 2),
                          title="Addendum to OC 95", product="UPI")  # fmt: skip
    assert result.reference_number is None  # the number in the title is its target, not its own identity
    own = refs.analyse("Body.", issuer="NPCI", doc_kind="circular", published=dt.date(2025, 9, 25),
                       title="OC 95 - Guideline", product="UPI")  # fmt: skip
    assert own.reference_number == "NPCI/UPI/OC-95/2025-26" and ("NPCI/UPI/OC-95", "short") in own.aliases


# --------------------------------------------------------------------------- PDF link on a landing page
@pytest.mark.parametrize(
    ("markup", "expected"),
    [
        ('<a href="/sebi_data/attachdocs/x.pdf">Download</a>', "https://www.sebi.gov.in/sebi_data/attachdocs/x.pdf"),
        ('<iframe src="/web/?file=https://www.sebi.gov.in/sebi_data/attachdocs/y.pdf"></iframe>', "https://www.sebi.gov.in/sebi_data/attachdocs/y.pdf"),
        ('<embed src="https://cdn.example.invalid/z.PDF">', "https://cdn.example.invalid/z.PDF"),
        ('<object data="/a/b.pdf"></object>', "https://www.sebi.gov.in/a/b.pdf"),
        ('<a href="/page.html">x</a><a href="/real.pdf">pdf</a>', "https://www.sebi.gov.in/real.pdf"),
        ("<p>no link at all</p>", None),
        ('<a href="/file.pdfx">not a pdf</a>', None),
    ],
)
def test_find_pdf_link(markup: str, expected: str | None) -> None:
    assert find_pdf_link(markup, "https://www.sebi.gov.in/legal/circulars/x.html") == expected


# --------------------------------------------------------------------------- relevance eligibility (§5.5)
def test_llm_eligibility_follows_f058_and_f059() -> None:
    kw = {"is_regulator": True, "applies_to_confidence": 0.9}
    assert relevance.needs_llm(relevance_score=0.3, undecided=False, **kw)
    assert not relevance.needs_llm(relevance_score=0.29, undecided=False, **kw)
    assert relevance.needs_llm(relevance_score=0.0, undecided=True, **kw)  # in the band
    assert relevance.needs_llm(relevance_score=0.0, undecided=False, is_regulator=True, applies_to_confidence=0.4)  # F059
    assert not relevance.needs_llm(relevance_score=0.0, undecided=False, is_regulator=False, applies_to_confidence=0.1)


def test_with_the_gate_off_everything_is_relevant() -> None:
    assert relevance.needs_llm(relevance_score=0.0, undecided=False, is_regulator=False, applies_to_confidence=1.0, gate_enabled=False)
    assert relevance.is_digest_eligible(0.0, ["other"], gate_enabled=False)
    assert relevance.passes_editorial_gate(None, title="x", text="y", gate_enabled=False)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("score", "verticals", "eligible"),
    [(0.5, ["payments"], True), (0.49, ["payments"], False), (0.9, ["other"], False), (0.9, ["other", "lending"], True)],
)
def test_digest_eligibility(score: float, verticals: list[str], eligible: bool) -> None:
    assert relevance.is_digest_eligible(score, verticals) is eligible


def test_the_editorial_gate_needs_a_term_and_the_sebi_gate_can_be_switched_off() -> None:
    from regthreads.config_loader import load_config

    kw = load_config().keywords
    assert relevance.passes_editorial_gate(kw, title="RBI tightens UPI rules", text="")
    assert not relevance.passes_editorial_gate(kw, title="Cricket scores", text="Nothing financial happened.")
    gated = relevance.score(kw, issuer="SEBI", title="Order against a broker", text="loan loan credit card")
    ungated = relevance.score(kw, issuer="SEBI", title="Order against a broker", text="loan loan credit card", gate_enabled=False)
    assert gated.relevance_score <= relevance.GATE_FAILED_CAP < ungated.relevance_score


# --------------------------------------------------------------------------- gold and metrics (pure parts)
CHILDREN = {"SCB": {"PAYMENTS_BANK", "SFB"}, "PAYMENTS_BANK": set()}


def test_expansion_covers_descendants_and_applies_exclusions() -> None:
    assert metrics.expand(["SCB"], [], CHILDREN) == {"SCB", "PAYMENTS_BANK", "SFB"}
    assert metrics.expand(["SCB"], ["SFB"], CHILDREN) == {"SCB", "PAYMENTS_BANK"}
    assert metrics.expand(["PAYMENTS_BANK", "SCB"], [], CHILDREN) == metrics.expand(["SCB"], [], CHILDREN)
    assert metrics.expand([], ["SCB"], CHILDREN) == frozenset()


@pytest.mark.parametrize(
    ("expected", "got", "f1"),
    [([], [], 1.0), (["a"], ["a"], 1.0), (["a"], [], 0.0), (["a", "b"], ["a"], pytest.approx(2 / 3)), (["a"], ["b"], 0.0)],
)
def test_set_f1(expected: list[str], got: list[str], f1: float) -> None:
    assert metrics.set_f1(expected, got) == f1


def test_an_empty_gold_set_is_reported_as_empty_never_as_a_score() -> None:
    report = metrics.Report(stage="final", total_items=0)
    text = report.render()
    assert report.empty and "empty" in text and "nothing to evaluate" in text and "100" not in text and "%" not in text


def test_the_shipped_gold_file_is_empty_and_loads_as_empty() -> None:
    path = Path(__file__).resolve().parents[1] / "gold" / "gold_v1.jsonl"
    assert path.read_text() == "" and gold.load(path) == []
    assert gold.load(path.parent / "missing.jsonl") == []
    assert "must label" in (path.parent / "README.md").read_text()


def test_gold_round_trips_through_jsonl_and_rejects_a_malformed_line(tmp_path: Path) -> None:
    item = gold.GoldItem("h1", "RBI", dict.fromkeys(gold.EXPECTED_FIELDS), url="u", labeled_by="x", labeled_at="2026-11-29")
    path = tmp_path / "g.jsonl"
    assert gold.dump([item], path) == 1
    (loaded,) = gold.load(path)
    assert loaded.raw_document_hash == "h1" and loaded.expected == item.expected and loaded.labeled_by == "x"
    path.write_text(path.read_text() + "{not json\n")
    with pytest.raises(gold.GoldError, match=r"g\.jsonl:2"):
        gold.load(path)


def test_label_export_then_import(tmp_path: Path) -> None:
    out = tmp_path / "cand.yaml"
    rows = [{"raw_document_hash": "h1", "issuer": "RBI", "url": "u", "title": "T", "current": {"reference_number": "RBI/2026-27/1"}}]
    assert gold.export_candidates(rows, out) == 1
    items = gold.import_labelled(out, "wasim", "2026-11-29")
    assert items[0].expected["reference_number"] == "RBI/2026-27/1" and items[0].labeled_by == "wasim"
    out.write_text("- raw_document_hash: h2\n  expected: {reference_number: x}\n")
    with pytest.raises(gold.GoldError, match="missing"):
        gold.import_labelled(out, "wasim", "2026-11-29")


def test_the_synthetic_gold_file_is_marked_synthetic_and_valid() -> None:
    directory = FIXTURES / "gold"
    assert (directory / "README.md").read_text().startswith("SYNTHETIC.")
    items = gold.load(directory / "synthetic_gold.jsonl")
    assert len(items) >= 3 and all(set(i.expected) == set(gold.EXPECTED_FIELDS) for i in items)
    assert all(json.loads(line) for line in (directory / "synthetic_gold.jsonl").read_text().splitlines())
