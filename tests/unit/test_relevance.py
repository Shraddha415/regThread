"""§5.5 / §4.8 relevance, with F061 (term boundaries), F062 (one clamp) and F058 (undecided)."""

from __future__ import annotations

import pytest

from regthreads.config_loader import KeywordsFile, load_config
from regthreads.extract.rules import relevance


@pytest.fixture(scope="module")
def kw() -> KeywordsFile:
    return load_config().keywords


def score(kw: KeywordsFile, title: str = "", text: str = "", **extra: object) -> relevance.RelevanceResult:
    return relevance.score(kw, issuer=str(extra.pop("issuer", "RBI")), title=title, text=text, **extra)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("term", "text", "hit"),
    [
        ("upi", "Rules for UPI payments", True),
        ("upi", "the stupid hupis", False),  # inside a word
        ("*99#", "dial *99# for banking", True),  # F061: non-word edges
        ("*99#", "dial *99#banking", True),
        ("a.p. (dir series)", "Circular A.P. (DIR Series) No. 5", True),
        ("pa-cb", "PA-CB authorisation", True),
        ("pa-cb", "PA-CBX", False),
        ("kyc", "Re-KYC norms", True),
        ("e-mandate", "the e-mandate framework", True),
    ],
)
def test_term_matching(term: str, text: str, hit: bool) -> None:
    assert bool(relevance.matched_terms(text, [term])) is hit


def test_each_distinct_term_counts_once(kw: KeywordsFile) -> None:
    """F062: repetition cannot push a score up."""
    once = score(kw, text="upi")
    many = score(kw, text="upi " * 50)
    assert once.scores == many.scores
    assert once.scores["payments"] == 0.5


def test_high_and_medium_weights_add(kw: KeywordsFile) -> None:
    result = score(kw, title="UPI wallet fraud")  # upi 0.5, wallet 0.2, fraud 0.2
    assert result.scores["payments"] == pytest.approx(0.9)
    assert result.verticals == ["payments"]


def test_one_clamp_applied_last(kw: KeywordsFile) -> None:
    """Many positives minus a negative: the clamp is after the sum, so 1.5 - 0.4 = 1.1 -> 1.0, not 1.0 - 0.4."""
    result = score(kw, title="upi ppi payment aggregator government securities")
    assert result.scores["payments"] == 1.0
    heavy = score(kw, title="upi ppi payment aggregator rupay imps government securities")
    assert heavy.scores["payments"] == 1.0


def test_negative_terms_subtract_from_every_vertical(kw: KeywordsFile) -> None:
    result = score(kw, title="Auction of government securities for NBFC and UPI")
    # upi +0.5, two negatives (auction, government securities) -0.8: the clamp floors it at 0.
    assert result.scores == {"payments": 0.0, "lending": 0.0}


def test_department_hint_is_additive(kw: KeywordsFile) -> None:
    base = score(kw, title="Notice", text="")
    hinted = score(kw, title="Notice", text="", department="Department of Payment and Settlement Systems")
    assert base.scores["payments"] == 0.0
    # +0.5 from the hint, +0.4 because the department's own name is scanned too (§4.8): "payment", "settlement".
    assert hinted.scores["payments"] == pytest.approx(0.9)
    assert hinted.verticals == ["payments"]
    assert score(kw, department="department of regulation").scores["lending"] == 0.3  # case-insensitive


def test_ad_bank_only_is_penalised_but_a_mixed_audience_is_not(kw: KeywordsFile) -> None:
    only = score(kw, title="digital lending upi", applies_to=["AD_BANK"])
    mixed = score(kw, title="digital lending upi", applies_to=["AD_BANK", "NBFC"])
    assert only.scores["payments"] < mixed.scores["payments"]


def test_applies_to_hint_lifts_the_vertical(kw: KeywordsFile) -> None:
    assert score(kw, title="x", applies_to=["NBFC"]).scores["lending"] == 0.4
    assert score(kw, title="x", applies_to=["PA"]).scores["payments"] == 0.4


def test_below_threshold_is_other(kw: KeywordsFile) -> None:
    result = score(kw, title="Appointment of auditors")
    assert result.verticals == ["other"]
    assert result.relevance_score == 0.0


def test_meant_for_and_department_are_scanned_too(kw: KeywordsFile) -> None:
    result = score(kw, title="Notice", meant_for="All payment aggregator and UPI participants")
    assert result.scores["payments"] >= 0.9


def test_only_the_first_4000_characters_of_text_count(kw: KeywordsFile) -> None:
    assert score(kw, text="x " * 2100 + "upi").scores["payments"] == 0.0
    assert score(kw, text="x " * 1900 + "upi").scores["payments"] == 0.5


def test_sebi_needs_a_gate_term_to_leave_other(kw: KeywordsFile) -> None:
    ungated = score(kw, issuer="SEBI", title="Order against a broker for credit card loans loan loan")
    assert ungated.gate_passed is False
    assert ungated.verticals == ["other"]
    assert ungated.relevance_score <= relevance.GATE_FAILED_CAP
    gated = score(kw, issuer="SEBI", title="Account aggregator framework for payment aggregator UPI")
    assert gated.gate_passed is True
    assert "payments" in gated.verticals


def test_undecided_is_any_vertical_in_the_band(kw: KeywordsFile) -> None:
    """F058: [0.25, 0.55] on a per-vertical score, not on relevance_score."""
    assert score(kw, title="wallet merchant").undecided is True  # 0.4 payments
    assert score(kw, title="upi ppi").undecided is False  # 1.0
    assert score(kw, title="nothing relevant").undecided is False  # 0.0
    assert score(kw, title="upi").undecided is True  # 0.5


def test_matched_terms_are_reported(kw: KeywordsFile) -> None:
    result = score(kw, title="digital lending and upi")
    assert "upi" in result.matched["payments"]
    assert "digital lending" in result.matched["lending"]
