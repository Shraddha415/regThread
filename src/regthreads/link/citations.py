"""Citation resolution (§6.2) — Phase 1 does citations only.

For an event ``E`` with ``references_out``: look each reference up in ``reference_aliases`` (exact → a
``cites`` edge at 0.95); failing that, ``pg_trgm`` ≥ 0.9 corroborated by the cited date within ±3 days
(0.85); failing that, park it in ``pending_references``. When a document arrives, any pending citation
naming one of its aliases is resolved. A modifier (`amendment`/`extension`/`withdrawal`/`clarification`)
also gets its typed edge, to the most recently published cited document of the same issuer (§6.1).

Idempotent by construction (§13.4-8): edges are ``UNIQUE (src, dst, link_type)`` and pending rows
``UNIQUE (citing, cited_ref)``, both ``ON CONFLICT DO NOTHING``; a watermark in ``pipeline_state`` keeps
the incremental stage from re-reading what it has seen. Thresholds come from `config/linking.yaml`.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from typing import Any

from sqlalchemy.orm import Session

from regthreads import features
from regthreads.config_loader import CitationThresholds, EdgeThresholds, load_linking
from regthreads.db.models import ChangeType, DocKind, Event, LinkOrigin, LinkType, SourceType
from regthreads.db.repo import citations as repo
from regthreads.db.repo import pipeline_state
from regthreads.logging import get_logger
from regthreads.stage import StageReport

log = get_logger(__name__)

TYPED_EDGE = {
    ChangeType.AMENDMENT: LinkType.AMENDS,
    ChangeType.EXTENSION: LinkType.EXTENDS,
    ChangeType.WITHDRAWAL: LinkType.WITHDRAWS,
    ChangeType.CLARIFICATION: LinkType.CLARIFIES,
}
WATERMARK_FIELD = "citations"


@dataclass
class _Counts:
    edges: int = 0
    pending: int = 0
    resolved: int = 0

    def as_dict(self) -> dict[str, int]:
        return {"edges": self.edges, "pending": self.pending, "resolved": self.resolved}


def _cited_info(event: Event) -> dict[str, dict[str, Any]]:
    """``extraction_meta.citations`` keyed by canonical reference: the raw text and the cited date."""
    out: dict[str, dict[str, Any]] = {}
    for item in (event.extraction_meta or {}).get("citations", []):
        if isinstance(item, dict) and item.get("ref"):
            out[item["ref"]] = item
    return out


def _lookup(
    session: Session, ref: str, info: dict[str, Any], cfg: CitationThresholds
) -> tuple[repo.Target, float] | None:
    target = repo.exact(session, ref)
    if target is not None:
        return target, cfg.exact_confidence
    cited_date = dt.date.fromisoformat(info["date"]) if info.get("date") else None
    target = repo.trigram(
        session,
        ref,
        minimum=cfg.trigram_min_similarity,
        issuer_hint=info.get("issuer"),
        cited_date=cited_date,
        tolerance_days=cfg.cited_date_tolerance_days,
    )
    return (target, cfg.trigram_confidence) if target is not None else None


def _typed_edge(session: Session, citing: Event, counts: _Counts) -> None:
    """§6.1: the typed edge goes to the most recently published cited doc *of the same issuer*."""
    edge_type = TYPED_EDGE.get(citing.change_type) if citing.change_type else None
    if edge_type is None:
        return
    same_issuer = [t for t in repo.cited_targets(session, citing.id) if t[1] == citing.issuer]
    if not same_issuer:
        return
    dst, _issuer, _published, confidence = max(same_issuer, key=lambda t: (t[2], str(t[0])))
    if repo.upsert_link(session, citing.id, dst, edge_type, confidence, LinkOrigin.RULE, {"via": "cites"}):
        counts.edges += 1


MASTER_KINDS = (DocKind.MASTER_DIRECTION, DocKind.MASTER_CIRCULAR)
REGULATORS = frozenset({"RBI", "SEBI", "NPCI"})


def _link(
    session: Session,
    citing: Event,
    ref: str,
    target_id: Any,
    target_issuer: str,
    confidence: float,
    match: str,
    counts: _Counts,
    *,
    was_pending: bool = False,
) -> None:
    """The edges one resolved citation produces (§6.1): ``cites`` (``reports_on`` for a non-fact item),
    ``implements`` when NPCI cites RBI, and ``supersedes`` when the document says so or is a master document."""
    edges = load_edges()
    evidence: dict[str, Any] = {"ref": ref, "match": match}
    if was_pending:
        evidence["was_pending"] = True
    primary = LinkType.CITES if citing.is_fact_source else LinkType.REPORTS_ON
    primary_conf = confidence if citing.is_fact_source else edges.reports_on_confidence
    created = [repo.upsert_link(session, citing.id, target_id, primary, primary_conf, LinkOrigin.RULE, evidence)]
    if citing.is_fact_source:
        if citing.issuer == "NPCI" and target_issuer == "RBI":
            created.append(
                repo.upsert_link(
                    session,
                    citing.id,
                    target_id,
                    LinkType.IMPLEMENTS,
                    edges.implements_confidence,
                    LinkOrigin.RULE,
                    evidence,
                )
            )
        if citing.source_type in (SourceType.EXCHANGE, SourceType.COMPANY) and target_issuer in REGULATORS:
            created.append(
                repo.upsert_link(
                    session, citing.id, target_id, LinkType.COMPANY_RESPONSE, edges.company_response_confidence,
                    LinkOrigin.RULE, evidence,
                )
            )  # fmt: skip
        says_supersedes = (
            ref in set((citing.extraction_meta or {}).get("supersedes", [])) or citing.doc_kind in MASTER_KINDS
        )
        if says_supersedes and target_issuer == citing.issuer:
            created.append(
                repo.upsert_link(
                    session,
                    citing.id,
                    target_id,
                    LinkType.SUPERSEDES,
                    edges.supersedes_confidence,
                    LinkOrigin.RULE,
                    evidence,
                )
            )
    counts.edges += sum(1 for c in created if c)


def load_edges() -> EdgeThresholds:
    return load_linking().edges


def _resolve_event(session: Session, event: Event, cfg: CitationThresholds, counts: _Counts) -> None:
    info = _cited_info(event)
    for ref in event.references_out:
        meta = info.get(ref, {})
        hit = _lookup(session, ref, meta, cfg)
        if hit is None:
            if repo.upsert_pending(
                session,
                event.id,
                ref,
                meta.get("raw", ref),
                dt.date.fromisoformat(meta["date"]) if meta.get("date") else None,
                meta.get("issuer"),
            ):
                counts.pending += 1
            continue
        target, confidence = hit
        _link(session, event, ref, target.event_id, target.issuer, confidence, target.how, counts)
        repo.mark_resolved(session, event.id, ref, target.event_id)
    _typed_edge(session, event, counts)


def _resolve_waiting_for(session: Session, arrived: Event, cfg: CitationThresholds, counts: _Counts) -> None:
    """A document with aliases ``A`` has arrived: every pending citation naming one of them resolves."""
    aliases = repo.aliases_of(session, arrived.id)
    for pending in repo.open_pending(session, aliases):
        waiting = session.get(Event, pending.citing_event_id)
        if waiting is not None:
            _link(
                session,
                waiting,
                pending.cited_ref,
                arrived.id,
                arrived.issuer,
                cfg.exact_confidence,
                "exact",
                counts,
                was_pending=True,
            )
        repo.mark_resolved(session, pending.citing_event_id, pending.cited_ref, arrived.id)
        counts.resolved += 1
        citing = session.get(Event, pending.citing_event_id)
        if citing is not None:
            _typed_edge(session, citing, counts)


def run(session: Session, *, limit: int = 500, cfg: CitationThresholds | None = None) -> StageReport:
    """The incremental `link` stage, citations only: events changed since the watermark."""
    if not features.is_enabled(session, "link_citations"):
        log.info("citations.skipped", reason="feature 'link_citations' is switched off")
        return StageReport("link_citations", skipped=True)
    thresholds = cfg or load_linking().citations
    state = pipeline_state.get(session, pipeline_state.LINK_WATERMARK_KEY) or {}
    raw_mark = state.get(WATERMARK_FIELD)
    watermark = dt.datetime.fromisoformat(raw_mark) if raw_mark else None

    counts = _Counts()
    batch = repo.changed_since(session, watermark, limit)
    for event in batch:
        _resolve_event(session, event, thresholds, counts)
        _resolve_waiting_for(session, event, thresholds, counts)
    if batch:
        newest = max(e.updated_at for e in batch)
        pipeline_state.set_(session, pipeline_state.LINK_WATERMARK_KEY, {**state, WATERMARK_FIELD: newest.isoformat()})
    return StageReport("link_citations", counts={"events": len(batch), **counts.as_dict()})


def resolve_pending(session: Session, *, cfg: CitationThresholds | None = None) -> StageReport:
    """`regthreads link resolve-pending`: retry every open pending citation (exact, then trigram)."""
    if not features.is_enabled(session, "link_citations"):
        log.info("citations.skipped", reason="feature 'link_citations' is switched off")
        return StageReport("link_citations", skipped=True)
    thresholds = cfg or load_linking().citations
    counts = _Counts()
    for pending in repo.open_pending(session):
        info = {
            "issuer": pending.issuer_hint,
            "date": pending.cited_date.isoformat() if pending.cited_date else None,
        }
        hit = _lookup(session, pending.cited_ref, info, thresholds)
        if hit is None:
            continue
        target, confidence = hit
        owner = session.get(Event, pending.citing_event_id)
        if owner is not None:
            _link(
                session,
                owner,
                pending.cited_ref,
                target.event_id,
                target.issuer,
                confidence,
                target.how,
                counts,
                was_pending=True,
            )
        repo.mark_resolved(session, pending.citing_event_id, pending.cited_ref, target.event_id)
        counts.resolved += 1
        citing = session.get(Event, pending.citing_event_id)
        if citing is not None:
            _typed_edge(session, citing, counts)
    return StageReport("link_citations", counts=counts.as_dict())
