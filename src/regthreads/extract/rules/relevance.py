"""Relevance and verticals (§5.5 / §4.8).

``score_v = clamp(Σ term weights + department hints + applies-to hints + negative terms, 0, 1)`` — one
clamp, applied last (F062) — where each distinct term counts once however often it occurs. A term matches
case-insensitively with a non-word guard on **each side that is a word character** (F061): a naive ``\\b``
silently drops ``*99#``, ``a.p. (dir series)`` and ``pa-cb``. Text scanned is the title plus the first
4,000 characters, plus *Meant For* and the department when the index supplied them.

``verticals = {v : score_v ≥ 0.4}`` or ``{other}``; ``relevance_score = max(score_v)``. SEBI items need a
`sebi_gate` hit to leave ``other``. ``undecided`` is F058's definition — any vertical score in
[0.25, 0.55] — which Phase 2 uses to decide whether the LLM is asked.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from functools import lru_cache

from regthreads.config_loader import KeywordsFile

TEXT_WINDOW = 4000
VERTICAL_THRESHOLD = 0.4
UNDECIDED_BAND = (0.25, 0.55)
#: A SEBI item that misses the gate may not look relevant (it would otherwise reach the digest).
GATE_FAILED_CAP = 0.2
VERTICALS = ("payments", "lending")


@lru_cache(maxsize=4096)
def term_pattern(term: str) -> re.Pattern[str]:
    escaped = re.escape(term.lower())
    left = r"(?<!\w)" if re.match(r"\w", term) else ""
    right = r"(?!\w)" if re.search(r"\w$", term) else ""
    return re.compile(f"{left}{escaped}{right}")


def matched_terms(haystack: str, terms: Iterable[str]) -> list[str]:
    low = haystack.lower()
    return [t for t in dict.fromkeys(terms) if term_pattern(t).search(low)]


@dataclass
class RelevanceResult:
    scores: dict[str, float] = field(default_factory=dict)
    verticals: list[str] = field(default_factory=list)
    relevance_score: float = 0.0
    undecided: bool = False
    gate_passed: bool | None = None
    matched: dict[str, list[str]] = field(default_factory=dict)


def score(
    keywords: KeywordsFile,
    *,
    issuer: str,
    title: str,
    text: str,
    department: str | None = None,
    meant_for: str | None = None,
    applies_to: Sequence[str] = (),
) -> RelevanceResult:
    haystack = "\n".join(p for p in (title, text[:TEXT_WINDOW], meant_for or "", department or "") if p)
    result = RelevanceResult()
    raw = dict.fromkeys(VERTICALS, 0.0)

    for vertical in VERTICALS:
        cfg = getattr(keywords, vertical)
        high = matched_terms(haystack, cfg.high)
        medium = [t for t in matched_terms(haystack, cfg.medium) if t not in high]
        raw[vertical] += len(high) * cfg.weights["high"] + len(medium) * cfg.weights["medium"]
        result.matched[vertical] = high + medium

    negatives = matched_terms(haystack, keywords.negative.terms)
    if negatives:
        result.matched["negative"] = negatives
        for vertical in VERTICALS:
            raw[vertical] += len(negatives) * keywords.negative.weight

    if department:
        hints = {k.lower(): v for k, v in keywords.department_hints.items()}
        for vertical, delta in hints.get(department.strip().lower(), {}).items():
            if vertical in raw:
                raw[vertical] += delta

    codes = set(applies_to)
    hints_cfg = keywords.applies_to_hints
    if codes == {"AD_BANK"}:
        for vertical, delta in hints_cfg.ad_bank_only.items():
            if vertical in raw:
                raw[vertical] += delta
    for group in hints_cfg.any_of:
        if codes & set(group.codes):
            for vertical, delta in group.scores.items():
                if vertical in raw:
                    raw[vertical] += delta

    result.scores = {v: round(min(1.0, max(0.0, s)), 4) for v, s in raw.items()}

    if issuer.upper() == "SEBI":
        gate = matched_terms(haystack, keywords.sebi_gate.terms)
        result.gate_passed = bool(gate)
        if not gate:
            result.scores = {v: min(s, GATE_FAILED_CAP) for v, s in result.scores.items()}
        else:
            result.matched["sebi_gate"] = gate

    result.verticals = [v for v in VERTICALS if result.scores[v] >= VERTICAL_THRESHOLD] or ["other"]
    result.relevance_score = max(result.scores.values())
    low, high_ = UNDECIDED_BAND
    result.undecided = any(low <= s <= high_ for s in result.scores.values())
    return result
