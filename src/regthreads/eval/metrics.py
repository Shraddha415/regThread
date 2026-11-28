"""§11.2 metrics and the ``eval run`` driver.

=====================  ==========================================  ======
field                  metric                                      target
=====================  ==========================================  ======
effective_date         exact match (null == null counts)           90 %
effective_date_kind    accuracy                                    85 %
applies_to             exact-set accuracy, parents expanded,       90 %
                       exclusions applied (also micro P/R/F1)
change_type            accuracy                                    90 %
reference_number       exact match                                 98 %
references_out         set F1 (mean over items)                    0.85
verticals              exact-set accuracy                          90 %
doc_kind               accuracy                                    95 %
=====================  ==========================================  ======

Stages: ``final`` reads what is stored on the event; ``rules`` re-runs the §5.1-§5.5 rules alone on the stored
text (how much is the LLM needed?); ``llm`` calls the model on the gold items only (budgeted, logged) and
merges its answer over a fresh rules result. A gold item whose document is not in the database is reported
as *unmatched*, never scored as a pass or a failure.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy.orm import Session

from regthreads.config_loader import KeywordsFile, load_config
from regthreads.db.models import Event, RawDocument, Source
from regthreads.db.repo import entity_types as entity_types_repo
from regthreads.db.repo import gold as gold_repo
from regthreads.eval.gold import GoldItem
from regthreads.extract.llm import merge as merge_module
from regthreads.extract.llm import prompts
from regthreads.extract.llm.budget import Budget
from regthreads.extract.llm.caps import probe_model
from regthreads.extract.llm.runner import Caller, extract_one, user_block
from regthreads.extract.rules import applies_to, change_type, dates, refs, relevance
from regthreads.ist import to_ist_date
from regthreads.settings import Settings

#: field -> (label, target). Targets from §11.2.
TARGETS: dict[str, float] = {
    "effective_date": 0.90,
    "effective_date_kind": 0.85,
    "applies_to": 0.90,
    "change_type": 0.90,
    "reference_number": 0.98,
    "references_out": 0.85,
    "verticals": 0.90,
    "doc_kind": 0.95,
}
STAGES = ("rules", "llm", "final")


def expand(codes: list[str], exclusions: list[str], children: Mapping[str, set[str]]) -> frozenset[str]:
    """§4.7: a code covers its descendants; a parenthetical exclusion removes its own subtree."""

    def subtree(code: str) -> set[str]:
        out = {code}
        for child in children.get(code, ()):
            out |= subtree(child)
        return out

    covered: set[str] = set()
    for c in codes:
        covered |= subtree(c)
    for c in exclusions:
        covered -= subtree(c)
    return frozenset(covered)


def set_f1(expected: list[str], got: list[str]) -> float:
    e, g = set(expected), set(got)
    if not e and not g:
        return 1.0
    hit = len(e & g)
    if hit == 0:
        return 0.0
    p, r = hit / len(g), hit / len(e)
    return 2 * p * r / (p + r)


@dataclass
class Failure:
    event_id: str
    issuer: str
    field: str
    expected: Any
    got: Any
    source: str


@dataclass
class Tally:
    n: int = 0
    score: float = 0.0

    def add(self, value: float) -> None:
        self.n += 1
        self.score += value

    @property
    def value(self) -> float | None:
        return self.score / self.n if self.n else None


@dataclass
class Report:
    stage: str
    total_items: int
    matched: int = 0
    unmatched: list[str] = field(default_factory=list)
    overall: dict[str, Tally] = field(default_factory=dict)
    by_issuer: dict[str, dict[str, Tally]] = field(default_factory=dict)
    failures: list[Failure] = field(default_factory=list)
    applies_to_prf: tuple[float, float, float] | None = None

    @property
    def empty(self) -> bool:
        return self.total_items == 0

    def render(self) -> str:
        if self.empty:
            return (
                "The gold set is empty: there is nothing to evaluate, so no score is reported.\n"
                "A person has to label documents first (tests/gold/README.md; scripts/label_gold.py export)."
            )
        lines = [f"stage: {self.stage}   gold items: {self.total_items}   matched: {self.matched}"]
        if self.unmatched:
            lines.append(f"not in the database (not scored): {len(self.unmatched)}")
        if not self.matched:
            lines.append("No gold item matched a stored document, so no score is reported.")
            return "\n".join(lines)
        issuers = sorted(self.by_issuer)
        header = f"{'field':<22}{'target':>8}{'overall':>10}" + "".join(f"{i:>10}" for i in issuers)
        lines += ["", header]
        for name, target in TARGETS.items():
            cells = []
            for i in issuers:
                t = self.by_issuer[i].get(name)
                cells.append(f"{t.value:>10.1%}" if t and t.value is not None else f"{'-':>10}")
            o = self.overall.get(name)
            overall = f"{o.value:.1%}" if o and o.value is not None else "-"
            shown = f"{target:.2f}" if name == "references_out" else f"{target:.0%}"
            lines.append(f"{name:<22}{shown:>8}{overall:>10}" + "".join(cells))
        if self.applies_to_prf:
            p, r, f = self.applies_to_prf
            lines.append(f"applies_to micro P/R/F1: {p:.2f} / {r:.2f} / {f:.2f}")
        if self.failures:
            lines += ["", f"failures ({len(self.failures)}):"]
            lines += [
                f"  {f.event_id} {f.issuer} {f.field}: expected {f.expected!r}, got {f.got!r} (source: {f.source})"
                for f in self.failures
            ]
        return "\n".join(lines)


# --------------------------------------------------------------------------- predictions
def final_prediction(event: Event) -> dict[str, Any]:
    return {
        "reference_number": event.reference_number,
        "doc_kind": event.doc_kind.value if event.doc_kind else None,
        "change_type": event.change_type.value if event.change_type else None,
        "effective_date": event.effective_date.isoformat() if event.effective_date else None,
        "effective_date_kind": event.effective_date_kind.value,
        "applies_to": list(event.applies_to),
        "applies_to_exclusions": list(event.applies_to_exclusions),
        "references_out": list(event.references_out),
        "verticals": [v.value for v in event.verticals],
    }


def rules_snapshot(
    event: Event, source: Source, text: str, vocab: applies_to.Vocab, keywords: KeywordsFile
) -> tuple[dict[str, Any], merge_module.RulesState]:
    """The rules' answer on the stored text, without writing anything."""
    listing = (event.extraction_meta or {}).get("fetch") or {}
    doc_kind = event.doc_kind.value if event.doc_kind else None
    published = to_ist_date(event.published_at)
    found = refs.analyse(
        text,
        issuer=event.issuer,
        doc_kind=doc_kind,
        extra_header=str(listing.get("circular_number", "")),
        published=published,
        title=event.title,
        product=source.config.get("product"),
    )
    dated = dates.extract_effective_date(text, published=published, doc_kind=doc_kind)
    applied = applies_to.extract_applies_to(
        text,
        vocab,
        meant_for=listing.get("meant_for"),
        default_applies_to=source.config.get("default_applies_to", []),
        title=event.title,
    )
    changed = change_type.extract_change_type(event.title, text, doc_kind=doc_kind)
    scored = relevance.score(
        keywords,
        issuer=event.issuer,
        title=event.title,
        text=text,
        department=listing.get("department"),
        meant_for=listing.get("meant_for"),
        applies_to=applied.codes,
    )
    prediction = {
        "reference_number": found.reference_number,
        "doc_kind": doc_kind,
        "change_type": changed.change_type,
        "effective_date": dated.date.isoformat() if dated.date else None,
        "effective_date_kind": dated.kind,
        "applies_to": applied.codes,
        "applies_to_exclusions": applied.exclusions,
        "references_out": [c.canonical for c in found.cited],
        "verticals": scored.verticals,
    }
    state = merge_module.RulesState(
        doc_kind=doc_kind,
        references_out=[c.canonical for c in found.cited],
        effective_date=dated.date,
        effective_date_kind=dated.kind,
        effective_date_confidence=dated.confidence,
        effective_dates=dated.entries,
        applies_to=applied.codes,
        applies_to_exclusions=applied.exclusions,
        applies_to_confidence=applied.confidence,
        change_type=changed.change_type,
        change_type_confidence=changed.confidence,
        verticals=scored.verticals,
        relevance_score=scored.relevance_score,
        scores=scored.scores,
        review_reason=None,
        own_references={a for a, _ in found.aliases},
    )
    return prediction, state


# --------------------------------------------------------------------------- scoring
def _source_of(meta: Mapping[str, Any]) -> Callable[[str], str]:
    return lambda name: str((meta.get(name) or {}).get("source", "rules"))


def score_item(
    item: GoldItem,
    got: dict[str, Any],
    children: Mapping[str, set[str]],
    issuer_tally: dict[str, Tally],
    report: Report,
    *,
    event: Event,
    meta_source: Callable[[str], str],
) -> tuple[int, int, int]:  # fmt: skip
    """Tally one item; returns applies-to ``(tp, fp, fn)`` on the expanded sets."""
    exp = item.expected

    def record(name: str, ok: float, expected: Any, actual: Any) -> None:
        issuer_tally.setdefault(name, Tally()).add(ok)
        report.overall.setdefault(name, Tally()).add(ok)
        if ok < 1.0:
            report.failures.append(Failure(str(event.id), item.issuer, name, expected, actual, meta_source(name)))

    for name in ("effective_date", "effective_date_kind", "change_type", "reference_number", "doc_kind"):
        record(name, 1.0 if exp.get(name) == got.get(name) else 0.0, exp.get(name), got.get(name))
    record(
        "verticals",
        1.0 if set(exp.get("verticals") or []) == set(got.get("verticals") or []) else 0.0,
        exp.get("verticals"),
        got.get("verticals"),
    )
    record("references_out", set_f1(exp.get("references_out") or [], got.get("references_out") or []),
           exp.get("references_out"), got.get("references_out"))  # fmt: skip
    e_set = expand(exp.get("applies_to") or [], exp.get("applies_to_exclusions") or [], children)
    g_set = expand(got.get("applies_to") or [], got.get("applies_to_exclusions") or [], children)
    record("applies_to", 1.0 if e_set == g_set else 0.0, sorted(e_set), sorted(g_set))
    return len(e_set & g_set), len(g_set - e_set), len(e_set - g_set)


def evaluate(
    session: Session,
    items: list[GoldItem],
    stage: str,
    *,
    settings: Settings | None = None,
    caller: Caller | None = None,
) -> Report:
    if stage not in STAGES:
        raise ValueError(f"stage must be one of {STAGES}")
    report = Report(stage=stage, total_items=len(items))
    if not items:
        return report

    found = gold_repo.by_hashes(session, {i.raw_document_hash for i in items})
    entities = entity_types_repo.list_all(session)
    children: dict[str, set[str]] = {}
    for e in entities:
        if e.parent_code:
            children.setdefault(e.parent_code, set()).add(e.code)
    vocab = applies_to.Vocab.build((e.code, e.label, e.aliases) for e in entities)
    keywords = load_config().keywords if stage != "final" else None
    llm_ctx: tuple[Any, ...] | None = None
    if stage == "llm":
        assert settings is not None and caller is not None, "the llm stage needs settings and a caller"
        model = settings.require_llm_model()
        llm_ctx = (
            probe_model(model, settings.llm_price_input_per_mtok, settings.llm_price_output_per_mtok),
            Budget(settings.llm_daily_budget_usd, settings.llm_monthly_budget_usd),
            prompts.extract_system([(e.code, e.label) for e in entities]),
            {e.code for e in entities},
        )

    tp = fp = fn = 0
    for item in items:
        hit = found.get(item.raw_document_hash)
        if hit is None:
            report.unmatched.append(item.raw_document_hash)
            continue
        event, raw, source = hit
        report.matched += 1
        text = (raw.text if raw is not None and raw.text else event.excerpt) or ""
        meta = event.extraction_meta or {}
        meta_source: Callable[[str], str] = _source_of(meta)
        if stage == "final":
            got = final_prediction(event)
        else:
            assert keywords is not None
            got, state = rules_snapshot(event, source, text, vocab, keywords)
            meta_source = _source_of({})
            if stage == "llm":
                assert settings is not None and caller is not None and llm_ctx is not None
                caps, budget, system, codes = llm_ctx
                result = extract_one(
                    session, event, system=system, user=user_block(event, source, text, settings.llm_max_input_chars),
                    caps=caps, budget=budget, settings=settings, caller=caller,
                )  # fmt: skip
                if result is not None:
                    merged = merge_module.merge(
                        state, result, published=to_ist_date(event.published_at), vocabulary=codes,
                        model=caps.model, version=settings.extraction_version,
                    )  # fmt: skip
                    v = merged.values
                    got = {
                        **got,
                        "doc_kind": v.get("doc_kind", got["doc_kind"]),
                        "change_type": v.get("change_type", got["change_type"]),
                        "effective_date": (v["effective_date"].isoformat() if v.get("effective_date") else None)
                        if "effective_date" in v else got["effective_date"],
                        "effective_date_kind": v.get("effective_date_kind", got["effective_date_kind"]),
                        "applies_to": v.get("applies_to", got["applies_to"]),
                        "applies_to_exclusions": v.get("applies_to_exclusions", got["applies_to_exclusions"]),
                        "references_out": v.get("references_out", got["references_out"]),
                        "verticals": v.get("verticals", got["verticals"]),
                    }  # fmt: skip
                    meta_source = _source_of(merged.meta)
        a, b, c = score_item(
            item,
            got,
            children,
            report.by_issuer.setdefault(item.issuer, {}),
            report,
            event=event,
            meta_source=meta_source,
        )
        tp, fp, fn = tp + a, fp + b, fn + c
    if report.matched:
        p = tp / (tp + fp) if tp + fp else 1.0
        r = tp / (tp + fn) if tp + fn else 1.0
        report.applies_to_prf = (p, r, 2 * p * r / (p + r) if p + r else 0.0)
    return report


def now_date() -> str:
    return dt.date.today().isoformat()


__all__ = ["STAGES", "TARGETS", "RawDocument", "Report", "evaluate", "expand", "set_f1"]
