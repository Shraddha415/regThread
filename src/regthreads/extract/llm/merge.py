"""Validation and the field-level merge policy (§5.6). Pure: no database, no model call.

Winner per field (the §5.6 table):

=================================  ==============================================================
reference_number / aliases         rules only - this module never returns them (§13.4-4)
references_out                     union of rules and LLM refs that pass the §5.1 grammars
effective_date*                    rules if conf >= 0.85; else LLM if its conf is higher; else rules
applies_to*                        rules if conf >= 0.85; else LLM, restricted to the vocabulary
change_type                        rules title cue (0.80) beats LLM unless LLM >= 0.90; body cue (0.60)
                                   loses to LLM >= 0.70; the 0.30 default loses to LLM >= 0.50 (F049)
verticals / relevance_score        rules outside the 0.25-0.55 band; LLM inside it, per vertical (F058)
summary, key_changes, doc_kind     LLM (doc_kind only when rules left it null), mentions_companies,
(when rules null), needs_review    needs_review: LLM
=================================  ==============================================================

Every decision lands in ``extraction_meta[field] = {source, confidence, alt}``. An LLM value that fails
validation (unknown applies-to code, date outside the §5.2 window, reference no grammar recognises) is
discarded and reported under ``extraction_meta.llm``, never silently kept.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field
from typing import Any

from regthreads.extract.llm.schemas import ExtractionResult
from regthreads.extract.rules import change_type as change_rules
from regthreads.extract.rules import refs, relevance

RULES_TRUSTED = 0.85
BAND_LOW, BAND_HIGH = relevance.UNDECIDED_BAND
VERTICALS = relevance.VERTICALS
#: Review reasons the rules raise (runner.py) and the LLM can resolve.
RESOLVABLE = {"effective_date_unknown", "no_addressee_block", "modifier_without_target"}


@dataclass
class RulesState:
    """What the rules stage left on the event."""

    doc_kind: str | None
    references_out: list[str]
    effective_date: dt.date | None
    effective_date_kind: str
    effective_date_confidence: float
    effective_dates: list[dict[str, Any]]
    applies_to: list[str]
    applies_to_exclusions: list[str]
    applies_to_confidence: float
    change_type: str | None
    change_type_confidence: float
    verticals: list[str]
    relevance_score: float
    scores: dict[str, float]
    review_reason: str | None
    own_references: set[str] = field(default_factory=set)


@dataclass
class Merged:
    values: dict[str, Any] = field(default_factory=dict)
    meta: dict[str, Any] = field(default_factory=dict)


def _field(source: str, confidence: float, alt: Any = None) -> dict[str, Any]:
    return {"source": source, "confidence": round(float(confidence), 3), "alt": [] if alt is None else [alt]}


def _valid_date(text: str | None, published: dt.date) -> dt.date | None:
    if not text:
        return None
    try:
        value = dt.date.fromisoformat(text.strip())
    except ValueError:
        return None
    low, high = published - dt.timedelta(days=730), published + dt.timedelta(days=1825)
    return value if low <= value <= high else None


def filter_references(raw: list[str], own: set[str]) -> tuple[list[str], list[str]]:
    """§5.6: keep a reference only if a §5.1 grammar recognises it. ``(canonical, unrecognised)``."""
    kept: list[str] = []
    unknown: list[str] = []
    for text in raw:
        found = refs.find_refs(text)
        if not found:
            unknown.append(text)
            continue
        for ref in found:
            if ref.canonical not in own and ref.canonical not in kept:
                kept.append(ref.canonical)
    return kept, unknown


def merge(
    rules: RulesState,
    llm: ExtractionResult,
    *,
    published: dt.date,
    vocabulary: set[str],
    model: str,
    version: int,
) -> Merged:
    out = Merged()
    values, meta = out.values, out.meta
    llm_meta: dict[str, Any] = {"model": model, "version": version}

    # --- references_out: union
    extra, unknown = filter_references(llm.references_out, rules.own_references)
    values["references_out"] = list(dict.fromkeys([*rules.references_out, *extra]))
    meta["references_out"] = _field("rules+llm" if extra else "rules", 0.9, extra)
    if unknown:
        llm_meta["unrecognized_refs"] = unknown

    # --- effective date
    llm_date = _valid_date(llm.effective_date, published)
    date_ok = llm.effective_date_kind in ("not_applicable", "unknown") or llm_date is not None or (
        llm.effective_date_kind == "phased"
    )
    use_llm_date = (
        rules.effective_date_confidence < RULES_TRUSTED
        and llm.effective_date_confidence > rules.effective_date_confidence
        and date_ok
    )
    if use_llm_date:
        entries = []
        for e in llm.effective_dates:
            d = _valid_date(e.date, published)
            if d is not None:
                entries.append({"date": d.isoformat(), "scope": e.scope, "is_deadline": e.is_deadline})
        values.update(
            effective_date=llm_date,
            effective_date_kind=llm.effective_date_kind,
            effective_date_confidence=llm.effective_date_confidence,
            effective_dates=entries,
        )
        meta["effective_date"] = _field(
            "llm", llm.effective_date_confidence, {"date": str(rules.effective_date), "kind": rules.effective_date_kind}
        )
    else:
        meta["effective_date"] = _field(
            "rules", rules.effective_date_confidence, {"date": llm.effective_date, "kind": llm.effective_date_kind}
        )
    final_kind = values.get("effective_date_kind", rules.effective_date_kind)

    # --- applies_to
    codes = [c for c in llm.applies_to if c in vocabulary]
    exclusions = [c for c in llm.applies_to_exclusions if c in vocabulary]
    rejected = sorted(set(llm.applies_to + llm.applies_to_exclusions) - vocabulary)
    if rejected:
        llm_meta["unknown_applies_to"] = rejected
    if rules.applies_to_confidence < RULES_TRUSTED and codes:
        values.update(
            applies_to=codes, applies_to_exclusions=exclusions, applies_to_confidence=llm.applies_to_confidence
        )
        meta["applies_to"] = _field("llm", llm.applies_to_confidence, rules.applies_to)
    else:
        meta["applies_to"] = _field("rules", rules.applies_to_confidence, llm.applies_to)
    final_applies = values.get("applies_to", rules.applies_to)

    # --- change type
    rc, lc = rules.change_type_confidence, llm.change_type_confidence
    if rc >= change_rules.TITLE_CONFIDENCE:
        llm_wins = lc >= 0.90
    elif rc >= change_rules.TEXT_CONFIDENCE:
        llm_wins = lc >= 0.70
    else:
        llm_wins = lc >= 0.50
    if rules.change_type is None:
        llm_wins = True
    if llm_wins:
        values.update(change_type=llm.change_type, change_type_confidence=lc)
        meta["change_type"] = _field("llm", lc, rules.change_type)
    else:
        meta["change_type"] = _field("rules", rc, llm.change_type)
    final_change = values.get("change_type", rules.change_type)

    # --- verticals / relevance: the LLM decides only the verticals whose own rules score is in the band
    llm_verticals = set(llm.verticals)
    final: list[str] = []
    in_band = False
    for v in VERTICALS:
        score = rules.scores.get(v, 0.0)
        if BAND_LOW <= score <= BAND_HIGH:
            in_band = True
            if v in llm_verticals:
                final.append(v)
        elif v in rules.verticals:
            final.append(v)
    values["verticals"] = final or ["other"]
    if in_band:
        values["relevance_score"] = llm.relevance_score
        meta["verticals"] = _field("llm", llm.relevance_score, rules.verticals)
    else:
        meta["verticals"] = _field("rules", rules.relevance_score, llm.verticals)
    meta["verticals"]["scores"] = dict(rules.scores)  # outlives the merge: a re-extraction needs the rules' scores

    # --- LLM-owned fields
    values["summary"] = llm.summary.strip()
    values["key_changes"] = llm.key_changes
    meta["summary"] = _field("llm", 0.8)
    if rules.doc_kind is None:
        values["doc_kind"] = llm.doc_kind
        meta["doc_kind"] = _field("llm", 0.8)
    llm_meta["mentions_companies"] = llm.mentions_companies
    llm_meta["mentions_issuers"] = list(llm.mentions_issuers)  # F057: feeds the embedding `implements` edge

    # --- needs_review: the reasons the rules raised that the LLM resolved are cleared
    remaining = [r for r in (rules.review_reason or "").split(";") if r]
    if "effective_date_unknown" in remaining and final_kind != "unknown":
        remaining.remove("effective_date_unknown")
    if "no_addressee_block" in remaining and final_applies:
        remaining.remove("no_addressee_block")
    if "modifier_without_target" in remaining and (
        values["references_out"] or final_change not in change_rules.MODIFIERS
    ):
        remaining.remove("modifier_without_target")
    if llm.needs_review:
        remaining.append(f"llm:{(llm.review_reason or 'flagged by the model').strip()}")
    values["needs_review"] = bool(remaining)
    values["review_reason"] = ";".join(remaining) or None
    meta["needs_review"] = _field("llm", 0.8)

    meta["llm"] = llm_meta
    return out
