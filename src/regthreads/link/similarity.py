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
from regthreads.config_loader import SimilarityThresholds, load_linking
from regthreads.db.models import Event, LinkOrigin, LinkType, SourceType
from regthreads.db.repo import citations as citations_repo
from regthreads.db.repo import embeddings as embeddings_repo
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
    a: Event, b: Event, cosine: float, cfg: SimilarityThresholds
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
    return (leaf, fact, LinkType.REPORTS_ON, cfg.reports_on_confidence) if cosine >= cfg.reports_on_cosine_min else None


def run(session: Session, *, cfg: SimilarityThresholds | None = None, limit: int = 500) -> StageReport:
    if not features.is_enabled(session, "similarity_links"):
        log.info("similarity.skipped", reason="feature 'similarity_links' is switched off")
        return StageReport("similarity_links", skipped=True)
    thresholds = cfg or load_linking().similarity
    state = pipeline_state.get(session, pipeline_state.LINK_WATERMARK_KEY) or {}
    raw = state.get(WATERMARK_FIELD)
    watermark = dt.datetime.fromisoformat(raw) if raw else None
    batch = repo.embedded_since(session, watermark, limit)
    created = 0
    for event, _stamp in batch:
        for other, cosine in embeddings_repo.nearest(
            session, event.id, window_days=thresholds.window_days, k=thresholds.neighbours
        ):
            if repo.any_link_between(session, event.id, other.id):
                continue
            edge = edge_for(event, other, cosine, thresholds)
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
