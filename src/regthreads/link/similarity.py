"""Similarity edges (§6.5) from embeddings.

For each newly embedded event, the 20 nearest neighbours within ±30 days become edges by §6.1's thresholds:

* fact <-> fact: ``similar``, cosine [0.80, 0.95] mapped linearly onto confidence [0.40, 0.60], stored
  older -> newer. A *suggestion only*: confidence < 0.8 and the type is weak, so it never merges a thread;
* editorial -> fact: ``reports_on`` 0.45 at cosine >= 0.78;
* community -> fact: ``discusses`` 0.35 at cosine >= 0.80.

A pair already joined by any edge is skipped (rule edges dominate). §6.1 also asks that a `reports_on` share an
issuer or company mention; no mention data exists until Phase 4's company linking, so that clause is not applied.
"""

from __future__ import annotations

import datetime as dt

from sqlalchemy.orm import Session

from regthreads import features
from regthreads.config_loader import EdgeThresholds, SimilarityThresholds, load_linking
from regthreads.db.models import Event, LinkOrigin, LinkType, SourceType
from regthreads.db.repo import citations as citations_repo
from regthreads.db.repo import companies as companies_repo
from regthreads.db.repo import embeddings as embeddings_repo
from regthreads.db.repo import entity_types as entity_types_repo
from regthreads.db.repo import links as repo
from regthreads.db.repo import pipeline_state
from regthreads.logging import get_logger
from regthreads.stage import StageReport

log = get_logger(__name__)

WATERMARK_FIELD = "similarity"


def similar_confidence(cosine: float, cfg: SimilarityThresholds) -> float | None:
    """Linear map of cosine [min, max] -> confidence [conf_min, conf_max]; ``None`` below the minimum."""
    if cosine < cfg.similar_cosine_min:
        return None
    span = cfg.similar_cosine_max - cfg.similar_cosine_min
    frac = min(1.0, (cosine - cfg.similar_cosine_min) / span)
    return cfg.similar_confidence_min + frac * (cfg.similar_confidence_max - cfg.similar_confidence_min)


def edge_for(
    a: Event, b: Event, cosine: float, cfg: SimilarityThresholds, *, shares_mention: bool = True
) -> tuple[Event, Event, LinkType, float] | None:
    """The edge (src, dst, type, confidence) between two events, or ``None``."""
    if a.is_fact_source and b.is_fact_source:
        conf = similar_confidence(cosine, cfg)
        if conf is None:
            return None
        older, newer = sorted((a, b), key=lambda e: (e.published_at, str(e.id)))
        return older, newer, LinkType.SIMILAR, conf
    if a.is_fact_source == b.is_fact_source:
        return None  # two leaves never link
    leaf, fact = (b, a) if a.is_fact_source else (a, b)
    if leaf.source_type == SourceType.COMMUNITY:
        return (
            (leaf, fact, LinkType.DISCUSSES, cfg.discusses_confidence) if cosine >= cfg.discusses_cosine_min else None
        )
    # §6.1: an editorial `reports_on` also needs a shared issuer or company mention
    ok = cosine >= cfg.reports_on_cosine_min and shares_mention
    return (leaf, fact, LinkType.REPORTS_ON, cfg.reports_on_confidence) if ok else None


def shares_mention(session: Session, leaf: Event, fact: Event) -> bool:
    """The `reports_on` clause of §6.1: the item names the document's issuer (``light.mentions_issuers``), or
    both mention one company (``event_companies``)."""
    light = (leaf.extraction_meta or {}).get("light") or {}
    if fact.issuer.lower() in {str(i).lower() for i in light.get("mentions_issuers", [])}:
        return True
    linked = companies_repo.companies_of(session, [leaf.id, fact.id])
    mine = {c.id for c, _ in linked.get(leaf.id, [])}
    return bool(mine & {c.id for c, _ in linked.get(fact.id, [])})


def covered_codes(codes: list[str], children: dict[str, set[str]]) -> set[str]:
    """A code covers its descendants (§4.7), so a company regulated as a payments bank is addressed by SCB."""
    out: set[str] = set()
    stack = list(codes)
    while stack:
        code = stack.pop()
        if code not in out:
            out.add(code)
            stack.extend(children.get(code, ()))
    return out


def regulatory_edge(
    session: Session,
    event: Event,
    other: Event,
    cosine: float,
    edges: EdgeThresholds,
    children: dict[str, set[str]],
) -> tuple[Event, Event, LinkType, float] | None:
    """The two §6.1 clauses that need company or issuer-mention data, tried in both orientations:

    * ``company_response`` 0.55: a filing / company post and a regulator document within 45 days, cosine >= 0.75,
      and the filer's ``regulated_as`` intersects the document's addressees (parents expanded);
    * ``implements`` 0.60: an NPCI document whose LLM mentions include RBI, an RBI document in the 60 days before
      it, cosine >= 0.75.
    """
    for x, y in ((event, other), (other, event)):
        gap = abs((x.published_at - y.published_at).total_seconds()) / 86400
        if (
            x.source_type in (SourceType.EXCHANGE, SourceType.COMPANY)
            and y.source_type == SourceType.REGULATOR
            and cosine >= edges.company_response_cosine_min
            and gap <= edges.company_response_window_days
        ):
            filers = [
                c for c, link in companies_repo.companies_of(session, [x.id]).get(x.id, []) if link.relation == "filer"
            ]
            addressed = covered_codes(list(y.applies_to or []), children) - set(y.applies_to_exclusions or [])
            if any(set(c.regulated_as) & addressed for c in filers):
                return x, y, LinkType.COMPANY_RESPONSE, edges.company_response_embedding_confidence
        mentions = ((x.extraction_meta or {}).get("llm") or {}).get("mentions_issuers", [])
        before = (x.published_at - y.published_at).total_seconds() / 86400
        if (
            x.issuer == "NPCI"
            and y.issuer == "RBI"
            and x.source_type == y.source_type == SourceType.REGULATOR
            and "RBI" in mentions
            and cosine >= edges.implements_cosine_min
            and 0 <= before <= edges.implements_window_days
        ):
            return x, y, LinkType.IMPLEMENTS, edges.implements_embedding_confidence
    return None


def run(
    session: Session,
    *,
    cfg: SimilarityThresholds | None = None,
    edges: EdgeThresholds | None = None,
    limit: int = 500,
) -> StageReport:
    if not features.is_enabled(session, "similarity_links"):
        log.info("similarity.skipped", reason="feature 'similarity_links' is switched off")
        return StageReport("similarity_links", skipped=True)
    linking = load_linking()
    thresholds = cfg or linking.similarity
    edge_cfg = edges or linking.edges
    children: dict[str, set[str]] = {}
    for entity in entity_types_repo.list_all(session):
        if entity.parent_code:
            children.setdefault(entity.parent_code, set()).add(entity.code)
    window = max(thresholds.window_days, edge_cfg.company_response_window_days, edge_cfg.implements_window_days)
    state = pipeline_state.get(session, pipeline_state.LINK_WATERMARK_KEY) or {}
    raw = state.get(WATERMARK_FIELD)
    watermark = dt.datetime.fromisoformat(raw) if raw else None
    batch = repo.embedded_since(session, watermark, limit)
    created = 0
    for event, _stamp in batch:
        for other, cosine in embeddings_repo.nearest(session, event.id, window_days=window, k=thresholds.neighbours):
            if repo.any_link_between(session, event.id, other.id):
                continue
            edge = regulatory_edge(session, event, other, cosine, edge_cfg, children)
            if edge is None:
                gap = abs((event.published_at - other.published_at).total_seconds()) / 86400
                if gap > thresholds.window_days:
                    continue
                leaf, fact = (event, other) if not event.is_fact_source else (other, event)
                mention = (
                    shares_mention(session, leaf, fact)
                    if not leaf.is_fact_source and leaf.source_type != SourceType.COMMUNITY
                    else True
                )
                edge = edge_for(event, other, cosine, thresholds, shares_mention=mention)
            if edge is None:
                continue
            src, dst, link_type, conf = edge
            if citations_repo.upsert_link(
                session, src.id, dst.id, link_type, conf, LinkOrigin.EMBEDDING, {"cosine": round(cosine, 4)}
            ):
                created += 1
    if batch:
        pipeline_state.set_(
            session, pipeline_state.LINK_WATERMARK_KEY, {**state, WATERMARK_FIELD: max(c for _, c in batch).isoformat()}
        )
    return StageReport("similarity_links", counts={"events": len(batch), "edges": created})
