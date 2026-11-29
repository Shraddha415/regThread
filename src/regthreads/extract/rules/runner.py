"""The rules stage (§2.2 *extract-rules*): provisional fields, per-field provenance, identity.

For every ``pending`` event whose document has been parsed it runs §5.1-§5.5 and writes the result,
moving the event to ``rules_done``. Per-field provenance goes to ``extraction_meta`` as
``{source, confidence, alt}`` (§5.6's merge reads it). Identity — `reference_number`,
`reference_aliases`, `dedup_key` — is set here and nowhere else (§13.4-4), and a duplicate found at the
re-key is merged per §5.0. ``reviewed`` rows are never selected, and the repo's WHERE clause refuses them
even if one were passed (§13.4-3).

``needs_review`` is set, with a reason, for the three cases the design calls out: a dated obligation the
rules could not date (§5.2 rule 7), a modifier that cites nothing (§5.4), and an addressed document with no
addressee block (F059). Phase 2's LLM pass clears them when it fills the gap.
"""

from __future__ import annotations

import datetime as dt
import re
import uuid
from collections.abc import Mapping
from typing import Any

from sqlalchemy.orm import Session

from regthreads import features
from regthreads.config_loader import KeywordsFile, load_config
from regthreads.db.models import (
    ChangeType,
    EffectiveDateKind,
    Event,
    ExtractionStatus,
    RawDocument,
    Source,
    SourceType,
    Vertical,
)
from regthreads.db.repo import entity_types as entity_types_repo
from regthreads.db.repo import extraction as repo
from regthreads.extract.rules import applies_to, change_type, dates, refs, relevance
from regthreads.ist import ist_midnight, to_ist_date
from regthreads.logging import get_logger
from regthreads.stage import StageReport

log = get_logger(__name__)

RULES_VERSION = 1
#: Document kinds that are addressed to someone and expected to carry an effective date.
ADDRESSED_KINDS = frozenset({"circular", "master_direction", "master_circular", "notification"})
PUBLISHED_REFINED_CONFIDENCE = 0.8
REFERENCE_CONFIDENCE = 0.95


def _without_references(text: str) -> str:
    """Blank reference numbers (``DOR.AML.REC.223/14.01.005/2026-27`` contains date-shaped runs)."""
    for ref in reversed(refs.find_refs(text)):
        text = text[: ref.start] + " " * (ref.end - ref.start) + text[ref.end :]
    return text


_SUPERSESSION = re.compile(r"in\s+supersession\s+of\s+(?P<tail>.{0,400})", re.IGNORECASE | re.DOTALL)


def _superseded(text: str) -> list[str]:
    """§6.1 `supersedes`: the references named after "in supersession of" (the first one or two are enough:
    the phrase is followed by the document it replaces, then ordinary prose)."""
    out: list[str] = []
    for m in _SUPERSESSION.finditer(text):
        for ref in refs.find_refs(m["tail"][:300])[:2]:
            if ref.canonical not in out:
                out.append(ref.canonical)
    return out


def _field(source: str, confidence: float, alt: list[Any] | None = None, **extra: Any) -> dict[str, Any]:
    return {"source": source, "confidence": round(float(confidence), 3), "alt": alt or [], **extra}


def process(
    session: Session,
    event: Event,
    raw: RawDocument,
    source: Source,
    *,
    text: str,
    vocab: applies_to.Vocab,
    keywords: KeywordsFile,
    gate_enabled: bool = True,
) -> str:
    """Run every rule on one event and persist. Returns ``"done"`` or ``"duplicate"`` (event removed)."""
    meta = event.extraction_meta or {}
    listing: Mapping[str, Any] = meta.get("fetch", {}) if isinstance(meta.get("fetch"), dict) else {}
    doc_kind = event.doc_kind.value if event.doc_kind else None
    published_day = to_ist_date(event.published_at)
    values: dict[str, Any] = {}
    patch: dict[str, Any] = {"rules": {"version": RULES_VERSION, "at": dt.datetime.now(dt.UTC).isoformat()}}

    # F043: a published_at the driver had to invent is revisited now that the header can be read.
    if event.published_at_confidence < 1.0:
        header_dates = dates.find_dates(_without_references(text[: refs.HEADER_CHARS]))
        if header_dates:
            published_day = header_dates[0][0]
            values["published_at"] = ist_midnight(published_day)
            values["published_at_confidence"] = PUBLISHED_REFINED_CONFIDENCE
            patch["published_at"] = _field("rules", PUBLISHED_REFINED_CONFIDENCE, [event.published_at.isoformat()])

    # --- §5.1 references and identity
    found = refs.analyse(
        text,
        issuer=event.issuer,
        doc_kind=doc_kind,
        extra_header=str(listing.get("circular_number", "")),
        published=published_day,
        title=event.title,
        product=source.config.get("product"),
    )
    if event.issuer == "NPCI" and source.config.get("product"):
        target = refs.npci_addendum_target(event.title, str(source.config["product"]))
        if target and target.canonical not in {c.canonical for c in found.cited}:
            found.cited.append(target)
    values["references_out"] = [c.canonical for c in found.cited]
    patch["supersedes"] = _superseded(text)
    patch["citations"] = [
        {
            "ref": c.canonical,
            "raw": c.raw,
            "issuer": c.issuer,
            "date": c.cited_date.isoformat() if c.cited_date else None,
        }
        for c in found.cited
    ]
    if found.reference_number and event.is_fact_source and source.source_type == SourceType.REGULATOR:
        outcome = repo.apply_identity(session, event, reference_number=found.reference_number, aliases=found.aliases)
        if outcome.status == "dropped":
            log.info("rules.duplicate", event_id=str(event.id), of=str(outcome.survivor_id), ref=found.reference_number)
            return "duplicate"
        patch["reference_number"] = _field(
            "rules", REFERENCE_CONFIDENCE, [a for a, _ in found.aliases[1:]], kind=found.kind
        )
    else:
        patch["reference_number"] = _field("rules", 0.0)

    # --- §5.2 effective date
    dated = dates.extract_effective_date(text, published=published_day, doc_kind=doc_kind)
    values.update(
        effective_date=dated.date,
        effective_date_kind=EffectiveDateKind(dated.kind),
        effective_date_confidence=dated.confidence,
        effective_dates=dated.entries,
    )
    patch["effective_date"] = _field("rules", dated.confidence, dated.alt, kind=dated.kind)

    # --- §5.3 applies-to (the RBI index's Meant For wins over the body, §4.3)
    applied = applies_to.extract_applies_to(
        text,
        vocab,
        meant_for=listing.get("meant_for"),
        default_applies_to=source.config.get("default_applies_to", []),
        title=event.title,
        trigram=lambda phrase: entity_types_repo.trigram_code(session, phrase, applies_to.TRIGRAM_MIN),
    )
    values.update(
        applies_to=applied.codes,
        applies_to_exclusions=applied.exclusions,
        applies_to_confidence=applied.confidence,
        applies_to_raw=applied.raw,
    )
    patch["applies_to"] = _field(
        "rules", applied.confidence, applied.unmapped, unmapped=applied.unmapped, block=applied.source
    )

    # --- §5.4 change type
    changed = change_type.extract_change_type(event.title, text, doc_kind=doc_kind)
    values.update(change_type=ChangeType(changed.change_type), change_type_confidence=changed.confidence)
    patch["change_type"] = _field("rules", changed.confidence, cue=changed.cue)

    # --- §5.5 relevance
    scored = relevance.score(
        keywords,
        issuer=event.issuer,
        title=event.title,
        text=text,
        department=listing.get("department"),
        meant_for=listing.get("meant_for"),
        applies_to=applied.codes,
        gate_enabled=gate_enabled,
    )
    values.update(verticals=[Vertical(v) for v in scored.verticals], relevance_score=scored.relevance_score)
    patch["verticals"] = _field(
        "rules", scored.relevance_score, scores=scored.scores, undecided=scored.undecided, matched=scored.matched
    )

    # --- needs_review
    reasons: list[str] = []
    addressed = doc_kind in ADDRESSED_KINDS
    if addressed and event.is_fact_source and dated.kind == "unknown":
        reasons.append("effective_date_unknown")
    if changed.change_type in change_type.MODIFIERS and not found.cited:
        reasons.append("modifier_without_target")
    if addressed and source.source_type == SourceType.REGULATOR and applied.confidence <= 0.10:
        reasons.append("no_addressee_block")
    if reasons:
        values.update(needs_review=True, review_reason=";".join(reasons))

    if source.source_type in (SourceType.EDITORIAL, SourceType.COMMUNITY) and not relevance.passes_editorial_gate(
        keywords, title=event.title, text=text, gate_enabled=gate_enabled
    ):
        # §5.5: editorial/community items need an editorial_gate hit to be stored at all.
        values.update(extraction_status=ExtractionStatus.SKIPPED, review_reason="editorial_gate")
        patch["rules_values"] = snapshot(event, values, patch)
        repo.write_rules(session, event.id, values, patch)
        return "done"
    values["extraction_status"] = ExtractionStatus.RULES_DONE
    patch["rules_values"] = snapshot(event, values, patch)
    repo.write_rules(session, event.id, values, patch)
    return "done"


def _plain(value: Any) -> Any:
    if isinstance(value, (dt.date, dt.datetime)):
        return value.isoformat()
    if isinstance(value, (list, tuple)):
        return [_plain(v) for v in value]
    return getattr(value, "value", value)


#: The fields the LLM merge compares itself against (`llm.merge.RulesState`).
SNAPSHOT_FIELDS = (
    "doc_kind", "references_out", "effective_date", "effective_date_kind", "effective_date_confidence",
    "effective_dates", "applies_to", "applies_to_exclusions", "applies_to_confidence", "change_type",
    "change_type_confidence", "verticals", "relevance_score", "review_reason",
)  # fmt: skip


def snapshot(event: Event, values: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    """What the rules decided, kept apart from the columns. After an LLM pass the columns hold the model's values
    (and confidences); a later re-extraction must compare the model against the *rules*, not against its own previous
    answer, so it reads this instead (review §5.6)."""
    snap = {name: _plain(values.get(name, getattr(event, name, None))) for name in SNAPSHOT_FIELDS}
    snap["scores"] = dict(((patch.get("verticals") or {}).get("scores")) or {})
    return snap


def run(
    session: Session,
    *,
    limit: int = 200,
    transient_texts: Mapping[uuid.UUID, str] | None = None,
    keywords: KeywordsFile | None = None,
) -> StageReport:
    if not features.is_enabled(session, "extract_rules"):
        log.info("rules.skipped", reason="feature 'extract_rules' is switched off")
        return StageReport("extract_rules", skipped=True)

    batch = repo.pending_for_rules(session, limit)
    report = StageReport("extract_rules", counts={"extracted": 0, "duplicates": 0, "errors": 0})
    if not batch:
        return report
    kw = keywords or load_config().keywords
    gate_enabled = features.is_enabled(session, "relevance_gate")
    vocab = applies_to.Vocab.build((e.code, e.label, e.aliases) for e in entity_types_repo.list_all(session))
    texts = transient_texts or {}

    for event, raw, source in batch:
        event_id = event.id
        try:
            with session.begin_nested():
                outcome = process(
                    session, event, raw, source, text=texts.get(raw.id) or raw.text or "", vocab=vocab, keywords=kw,
                    gate_enabled=gate_enabled,
                )
        except Exception as exc:
            log.exception("rules.failed", event_id=str(event_id))
            repo.record_rules_failure(session, event_id, f"{type(exc).__name__}: {exc}")
            report.counts["errors"] += 1
            continue
        report.counts["duplicates" if outcome == "duplicate" else "extracted"] += 1
    return report
