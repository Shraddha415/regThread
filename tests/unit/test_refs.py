"""§5.1 reference grammar: every pattern has >= 5 positive and >= 3 negative cases."""

from __future__ import annotations

import datetime as dt
import re

import pytest

from regthreads.extract.rules import refs

TODAY = dt.date(2026, 11, 29)  # Indian FY 2026-27

POSITIVE: dict[str, tuple[re.Pattern[str], list[str]]] = {
    "RBI_TOP": (
        refs.RBI_TOP,
        [
            "RBI/2025-26/28",
            "RBI/FED/2025-26/29",
            "RBI/2025-2026/27",
            "see RBI/2026-2027/269 dated",
            "RBI/DPSS/2015-16/1",
            "rbi/2024-25/110",
        ],
    ),
    "RBI_DEPT": (
        refs.RBI_DEPT,
        [
            "DOR.LRG.REC.18/03.10.001/2025-26",
            "CO.DIT.DCD.No.S81/01-71-110/2025-26",
            "DPSS.CO.PD.No.1810/02.14.008/2019-20",
            "FIDD.CO.LBS.BC.No.05/02.08.001/2025-26",
            "CO.DPSS.POLC.No.S-1234/02-14-003/2024-25",
            "DOR.MRG.REC.No.232/00-00-017/2026-27",
            "A.P. (DIR Series) Circular No. 22/2026-27",
        ],
    ),
    "RBI_PR": (
        refs.RBI_PR,
        [
            "Press Release: 2016-2017/2419",
            "Press Release: 2026-2027/1174",
            "Press Release 2019-2020/1947 dated February 13, 2020",
            "press release : 2024-25/88",
            "Press  Release:2025-2026/5",
        ],
    ),
    "SEBI_NEW": (
        refs.SEBI_NEW,
        [
            "SEBI/HO/OIAE/OIAE_IAD-1/P/CIR/2023/131",
            "SEBI/HO/MIRSD/MIRSD-PoD-1/P/CIR/2022/137",
            "SEBI/HO/MIRSD/DOP/CIR/P/2018/153",
            "SEBI/HO/MRD/MRD-PoD-3/P/CIR/2024/45",
            "SEBI/HO/IMD/IMD-II_DOF3/P/CIR/2021/569",
        ],
    ),
    "SEBI_OLD": (
        refs.SEBI_OLD,
        ["CIR/MRD/DP/54/2017", "CIR/IMD/DF/18/2013", "CIR/MIRSD/1/2014", "CIR/CFD/DIL/3/2016", "cir/mrd/dp/9/2012"],
    ),
    "SEBI_PR": (
        refs.SEBI_PR,
        ["PR No. 12/2024", "PR No.7/2023", "PR NO 143/2025", "pr no. 1 / 2024", "PR No 99/2022"],
    ),
    "NPCI_REF": (
        refs.NPCI_REF,
        [
            "NPCI/UPI/OC-95/2020-21",
            "NPCI/UPI/OC 141A/2022-23",
            "NPCI/2015-16/CTS/063",
            "NPCI/RUPAY/OC-12/2023-24",
            "NPCI/IMPS/OC 07/2021-22",
            "NPCI/NACH/OC-3B/2019-20",
            "NPCI/UPI/OC-95",
        ],
    ),
    "NPCI_TITLE": (
        refs.NPCI_TITLE,
        ["OC 95 - Guideline on usage of UPI APIs", "OC-141A", "Operating Circular 12", "OC 7", "oc 220b - x"],
    ),
}

NEGATIVE: dict[str, tuple[re.Pattern[str], list[str]]] = {
    "RBI_TOP": (
        refs.RBI_TOP,
        ["RBI/2026/269", "RBI circular 2026-27/269", "xRBI/2026-27/269", "RBI//2026-27/1", "RBI/FED/26/12"],
    ),
    "RBI_DEPT": (
        refs.RBI_DEPT,
        ["No.232/2026-27", "e.g. 5/2026-27", "www.rbi.org.in/2026-27", "DOR/2026-27", "circular 232 of 2026-27"],
    ),
    "RBI_PR": (
        refs.RBI_PR,
        ["Press Release 2026/1174", "Press Release: ABC/2026-27/12", "press notice 2026-27/1", "Release: 2026-27/9"],
    ),
    "SEBI_NEW": (
        refs.SEBI_NEW,
        ["SEBI/HO/CIR/2023/131", "SEBI/HO/MRD/DP/2023/45", "SEBI/HO/MRD/CIR/23/45", "HO/MRD/CIR/2023/45"],
    ),
    "SEBI_OLD": (refs.SEBI_OLD, ["CIR/2023/131", "CIR/M/12/2017", "XCIR/MRD/DP/54/2017", "SEBI/HO/MRD/CIR/2023/131"]),
    "SEBI_PR": (refs.SEBI_PR, ["PR 12/2024", "PR No. 12/24", "APR No. 5/2024", "Pr Nov. 12/2024"]),
    "NPCI_REF": (
        refs.NPCI_REF,
        ["NPCI/2020-21", "NPCI/XYZ/OC-1/2020-21", "NPCI/UPI/OC-/2020-21", "UPI/OC-95/2020-21", "NPCI/UPI/Circular"],
    ),
    "NPCI_TITLE": (refs.NPCI_TITLE, ["OCR 12", "Occupation 5", "BOC 12", "Operating Circular on UPI", "OC No"]),
}


def test_every_pattern_has_the_required_number_of_cases() -> None:
    for name, (_, cases) in POSITIVE.items():
        assert len(cases) >= 5, f"{name}: needs >= 5 positive cases"
    for name, (_, cases) in NEGATIVE.items():
        assert len(cases) >= 3, f"{name}: needs >= 3 negative cases"
    assert POSITIVE.keys() == NEGATIVE.keys()


@pytest.mark.parametrize(
    ("name", "text"), [(n, t) for n, (_, cases) in POSITIVE.items() for t in cases], ids=lambda v: str(v)[:48]
)
def test_positive(name: str, text: str) -> None:
    assert POSITIVE[name][0].search(text), f"{name} should match {text!r}"


@pytest.mark.parametrize(
    ("name", "text"), [(n, t) for n, (_, cases) in NEGATIVE.items() for t in cases], ids=lambda v: str(v)[:48]
)
def test_negative(name: str, text: str) -> None:
    assert not NEGATIVE[name][0].search(text), f"{name} must not match {text!r}"


@pytest.mark.parametrize(
    ("raw", "issuer", "expected", "kind"),
    [
        ("RBI/2025-26/28", "RBI", "RBI/2025-26/28", "top_level"),
        ("RBI/2025-2026/27", "RBI", "RBI/2025-26/27", "top_level"),  # the one intended collapse (F048)
        ("RBI/FED/2015-16/1", "RBI", "RBI/FED/2015-16/1", "top_level"),  # department kept (F048)
        ("RBI/DPSS/2015-16/1", "RBI", "RBI/DPSS/2015-16/1", "top_level"),
        ("RBI/2015-16/1", "RBI", "RBI/2015-16/1", "top_level"),
        ("RBI/2025-26/0028", "RBI", "RBI/2025-26/28", "top_level"),  # leading zeros stripped
        ("DOR.LRG.REC.18/03.10.001/2025-26", "RBI", "DOR.LRG.REC.18/03.10.001/2025-26", "departmental"),
        ("dor.lrg.rec.18/03.10.001 / 2025-2026", "RBI", "DOR.LRG.REC.18/03.10.001/2025-26", "departmental"),
        ("Press Release: 2016-2017/2419", "RBI", "RBI-PR/2016-17/2419", "press_release"),
        ("SEBI/HO/OIAE/OIAE_IAD-1/P/CIR/2023/131", "SEBI", "SEBI/HO/OIAE/OIAE_IAD-1/P/CIR/2023/131", "top_level"),
        ("SEBI/HO/MIRSD/DOP/CIR/P/2018/153", "SEBI", "SEBI/HO/MIRSD/DOP/CIR/P/2018/153", "top_level"),
        ("CIR/MRD/DP/54/2017", "SEBI", "CIR/MRD/DP/54/2017", "old"),
        ("PR No. 12/2024", "SEBI", "SEBI-PR/2024/12", "sebi_pr"),
        ("NPCI/UPI/OC-95/2020-21", "NPCI", "NPCI/UPI/OC-95/2020-21", "top_level"),
        ("NPCI/UPI/OC 141A/2022-23", "NPCI", "NPCI/UPI/OC-141A/2022-23", "top_level"),
        ("NPCI/2015-16/CTS/063", "NPCI", "NPCI/CTS/OC-63/2015-16", "top_level"),  # leading zero stripped (F047)
        ("NPCI/UPI/OC-95", "NPCI", "NPCI/UPI/OC-95", "short"),  # a citation without a FY stays short (F047)
        ("RBI/2025-26/28.", "RBI", "RBI/2025-26/28", "top_level"),  # trailing punctuation
    ],
)
def test_canonical_ref(raw: str, issuer: str, expected: str | None, kind: str | None) -> None:
    got = refs.canonical_ref(raw, issuer, today=TODAY)
    if expected is None:
        assert got is None
    else:
        assert got is not None
        assert (got.canonical, got.kind) == (expected, kind)


def test_the_three_rbi_departments_are_three_keys() -> None:
    keys = {refs.canonical_ref(r, "RBI", today=TODAY).canonical for r in ("RBI/FED/2015-16/1", "RBI/DPSS/2015-16/1", "RBI/2015-16/1")}  # type: ignore[union-attr]
    assert len(keys) == 3


@pytest.mark.parametrize(
    "raw",
    [
        "RBI/2025-30/12",  # impossible FY pair: OCR garbage (§5.1 step 6)
        "RBI/2031-32/1",  # beyond current FY + 1
        "RBI/2025-26",  # no sequence
        "NPCI/UPI/OC-95/2020-30",
        "SEBI/HO/MRD/MRD-PoD-3/P/CIR/2099/45",  # year in the far future
    ],
)
def test_garbage_is_rejected(raw: str) -> None:
    issuer = raw.split("/")[0]
    assert refs.canonical_ref(raw, issuer, today=TODAY) is None
    assert refs.find_refs(raw, today=TODAY) == []


def test_a_reference_of_the_wrong_issuer_is_not_canonicalised_for_another() -> None:
    assert refs.canonical_ref("RBI/2025-26/28", "SEBI", today=TODAY) is None


# --------------------------------------------------------------------------- own versus cited
CIRCULAR = """RBI/2026-2027/269
DOR.MRG.REC.No.232/00-00-017/2026-27
September 22, 2026

All Scheduled Commercial Banks
Madam/Sir
""" + "Background paragraph that pads the document past the header region. " * 12 + """
Amendment to Master Direction. In supersession of RBI/2025-26/148 DOR.RET.REC.354/12.01.001/2025-26 dated December 11, 2025,
and see also RBI/2024-25/10 and RBI/2026-2027/269 again.
"""


def test_every_header_reference_is_the_documents_own_identity() -> None:
    """F046: the departmental number is an alias of the document, not a citation of something else."""
    result = refs.analyse(CIRCULAR, issuer="RBI", doc_kind="circular", today=TODAY)
    assert result.reference_number == "RBI/2026-27/269"
    assert result.aliases == [
        ("RBI/2026-27/269", "top_level"),
        ("DOR.MRG.REC.NO.232/00-00-017/2026-27", "departmental"),
    ]


def test_references_after_the_header_are_citations_and_self_citations_are_dropped() -> None:
    result = refs.analyse(CIRCULAR, issuer="RBI", doc_kind="circular", today=TODAY)
    assert [c.canonical for c in result.cited] == [
        "RBI/2025-26/148",
        "DOR.RET.REC.354/12.01.001/2025-26",
        "RBI/2024-25/10",
    ]


def test_a_citation_captures_the_date_it_is_dated() -> None:
    result = refs.analyse(CIRCULAR, issuer="RBI", doc_kind="circular", today=TODAY)
    by_ref = {c.canonical: c.cited_date for c in result.cited}
    assert by_ref["DOR.RET.REC.354/12.01.001/2025-26"] == dt.date(2025, 12, 11)
    assert by_ref["RBI/2024-25/10"] is None


def test_the_header_ends_at_the_addressee_line() -> None:
    text = "RBI/2025-26/1\nTo,\nAll Banks\nDear Sir\nunder RBI/2024-25/9 earlier"
    result = refs.analyse(text, issuer="RBI", doc_kind="circular", today=TODAY)
    assert result.reference_number == "RBI/2025-26/1"
    assert [c.canonical for c in result.cited] == ["RBI/2024-25/9"]


PRESS_RELEASE = (
    "On a review of liquidity it has been decided to conduct an auction. 2. The guidelines in the Reserve Bank's "
    "Press Release 2019-2020/1947 dated February 13, 2020 will remain the same.\n" + "filler. " * 80 +
    "\nAjit Prasad\nDeputy General Manager\nPress Release: 2026-2027/1174"
)


def test_a_press_release_owns_its_footer_number_and_cites_the_one_in_the_body() -> None:
    result = refs.analyse(PRESS_RELEASE, issuer="RBI", doc_kind="press_release", today=TODAY)
    assert result.reference_number == "RBI-PR/2026-27/1174"
    assert [c.canonical for c in result.cited] == ["RBI-PR/2019-20/1947"]
    assert result.cited[0].cited_date == dt.date(2020, 2, 13)


def test_a_short_press_release_does_not_mistake_a_body_citation_for_its_own_number() -> None:
    text = "See Press Release 2019-2020/1947 dated February 13, 2020. Press Release: 2026-2027/1174"
    result = refs.analyse(text, issuer="RBI", doc_kind="press_release", today=TODAY)
    assert result.reference_number == "RBI-PR/2026-27/1174"


def test_the_index_circular_number_stands_in_for_a_missing_header() -> None:
    result = refs.analyse(
        "Body text with no header at all.",
        issuer="RBI",
        doc_kind="circular",
        extra_header="RBI/2026-2027/263\nFMRD.DIRD.No.04/14.03.066/2026-27",
        today=TODAY,
    )
    assert result.reference_number == "RBI/2026-27/263"
    assert [a for a, _ in result.aliases][1] == "FMRD.DIRD.NO.04/14.03.066/2026-27"


def test_sebi_own_reference_and_a_foreign_citation() -> None:
    text = "SEBI/HO/MIRSD/MIRSD-PoD-1/P/CIR/2022/137\nDate: September 5, 2022\nTo,\nAll Stock Brokers\nDear Sir,\nRBI/2021-22/20"
    result = refs.analyse(text, issuer="SEBI", doc_kind="circular", today=TODAY)
    assert result.reference_number == "SEBI/HO/MIRSD/MIRSD-POD-1/P/CIR/2022/137"
    assert [(c.canonical, c.issuer) for c in result.cited] == [("RBI/2021-22/20", "RBI")]


def test_npci_gets_its_financial_year_and_a_short_alias_from_the_publication_date() -> None:
    """F047 / §5.1 step 5: own reference only, from the document's own date."""
    result = refs.analyse(
        "NPCI/UPI/OC-95\nTo, All Members, UPI\nbody",
        issuer="NPCI",
        doc_kind="circular",
        published=dt.date(2020, 9, 25),
        today=TODAY,
    )
    assert result.reference_number == "NPCI/UPI/OC-95/2020-21"
    assert ("NPCI/UPI/OC-95", "short") in result.aliases


def test_npci_reference_can_be_rebuilt_from_the_title() -> None:
    ref = refs.npci_ref_from_title("OC 95 - Guideline on usage of UPI APIs", "UPI", dt.date(2020, 9, 25))
    assert ref is not None
    assert ref.canonical == "NPCI/UPI/OC-95/2020-21"
    assert refs.npci_ref_from_title("No number here", "UPI", dt.date(2020, 9, 25)) is None
    # April starts the Indian FY: March 2021 is still 2020-21, April 2021 is 2021-22.
    assert refs.npci_ref_from_title("OC 1", "UPI", dt.date(2021, 3, 31)).canonical.endswith("2020-21")  # type: ignore[union-attr]
    assert refs.npci_ref_from_title("OC 1", "UPI", dt.date(2021, 4, 1)).canonical.endswith("2021-22")  # type: ignore[union-attr]


def test_no_references_gives_an_empty_result() -> None:
    result = refs.analyse("Nothing citable here.", issuer="RBI", doc_kind="circular", today=TODAY)
    assert result.reference_number is None
    assert result.aliases == []
    assert result.cited == []
