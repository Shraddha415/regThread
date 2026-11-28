"""The *embed* stage (§2.2): one `event_embeddings` row per extracted event.

Idempotent by the table's primary key. If the real model is not on disk the stage logs why and skips
cleanly - the rest of the tick still runs. The embedder is injectable; tests pass a deterministic fake.
"""

from __future__ import annotations

from sqlalchemy.orm import Session

from regthreads import features
from regthreads.db.repo import embeddings as repo
from regthreads.embed.model import Embedder, embedding_text, load_embedder
from regthreads.logging import get_logger
from regthreads.settings import Settings
from regthreads.stage import StageReport

log = get_logger(__name__)

BATCH = 64


def run(
    session: Session, *, embedder: Embedder | None = None, settings: Settings | None = None, limit: int = 256
) -> StageReport:
    if not features.is_enabled(session, "embeddings"):
        log.info("embed.skipped", reason="feature 'embeddings' is switched off")
        return StageReport("embed", skipped=True)
    batch = repo.pending(session, limit)
    if not batch:
        return StageReport("embed", counts={"embedded": 0})
    embedder = embedder or load_embedder(settings)
    if embedder is None:
        return StageReport(
            "embed", skipped=True, note="embedding model not available; run `regthreads embed --download`"
        )

    written = 0
    for start in range(0, len(batch), BATCH):
        chunk = batch[start : start + BATCH]
        texts = [embedding_text(e.title, e.summary, t, e.excerpt) for e, t in chunk]
        vectors = embedder.embed_documents(texts)
        written += repo.insert_many(
            session, [(e.id, embedder.name, v) for (e, _), v in zip(chunk, vectors, strict=True)]
        )
    return StageReport("embed", counts={"embedded": written})
