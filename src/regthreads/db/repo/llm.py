"""Read queries over `llm_calls` (§5.6 budget, §7 stats)."""

from __future__ import annotations

import datetime as dt

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from regthreads.db.models import LlmCall


def spend_since(session: Session, since: dt.datetime) -> float:
    """Recorded LLM cost in USD from ``since`` onwards."""
    total = session.execute(
        select(func.coalesce(func.sum(LlmCall.cost_usd), 0)).where(LlmCall.created_at >= since)
    ).scalar_one()
    return float(total)
