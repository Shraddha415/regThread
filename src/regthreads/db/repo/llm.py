"""Read queries over `llm_calls` (§5.6 budget, §7 stats)."""

from __future__ import annotations

import datetime as dt
import uuid
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from regthreads.db.models import LlmBatch, LlmCall


def spend_since(session: Session, since: dt.datetime) -> float:
    """Recorded LLM cost in USD from ``since`` onwards."""
    total = session.execute(
        select(func.coalesce(func.sum(LlmCall.cost_usd), 0)).where(LlmCall.created_at >= since)
    ).scalar_one()
    return float(total)


def record_call(
    session: Session,
    *,
    event_id: uuid.UUID | None,
    thread_id: uuid.UUID | None = None,
    purpose: str,
    model: str,
    provider: str,
    mode: str = "sync",
    structured_mode: str,
    input_tokens: int = 0,
    output_tokens: int = 0,
    cache_read_tokens: int = 0,
    cache_write_tokens: int = 0,
    cost_usd: float | None,
    cost_source: str,
    latency_ms: int | None,
    status: str,
    error: str | None = None,
) -> None:
    """§13.4-7: every pipeline call is logged, failures included. ``cost_usd`` is NOT NULL, so an unknown
    cost is stored as 0 with ``cost_source='none'``."""
    session.add(
        LlmCall(
            event_id=event_id,
            thread_id=thread_id,
            purpose=purpose,
            model=model,
            provider=provider,
            mode=mode,
            structured_mode=structured_mode,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cache_read_tokens=cache_read_tokens,
            cache_write_tokens=cache_write_tokens,
            cost_usd=Decimal(str(cost_usd or 0)),
            cost_source=cost_source,
            latency_ms=latency_ms,
            status=status,
            error=error[:1000] if error else None,
        )
    )
    session.flush()


def create_batch(session: Session, backend: str, purpose: str, request_count: int = 0) -> LlmBatch:
    batch = LlmBatch(backend=backend, purpose=purpose, request_count=request_count, status="in_progress")
    session.add(batch)
    session.flush()
    return batch


def finish_batch(session: Session, batch: LlmBatch, *, status: str, request_count: int, when: dt.datetime) -> None:
    batch.status, batch.request_count, batch.completed_at = status, request_count, when
    batch.results_ingested = status == "ended"
    session.flush()


def batches(session: Session, status: str | None = None) -> list[LlmBatch]:
    stmt = select(LlmBatch).order_by(LlmBatch.id)
    if status:
        stmt = stmt.where(LlmBatch.status == status)
    return list(session.execute(stmt).scalars())


def count_calls(session: Session, purpose: str | None = None) -> int:
    stmt = select(func.count()).select_from(LlmCall)
    if purpose:
        stmt = stmt.where(LlmCall.purpose == purpose)
    return int(session.execute(stmt).scalar_one())
