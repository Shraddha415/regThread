"""The LLM budget (§5.6): estimate before every call, record after, stop when a cap would be crossed.

Windows are the **IST** calendar day and month (§13.4-10, F053): ``spent_today = Σ cost_usd WHERE
created_at ≥ today 00:00 IST``. Prices come only from `caps.py` (never from litellm directly); a model
with no price at all stops the stage, because a budget cannot be enforced blind.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass

from sqlalchemy.orm import Session

from regthreads.db.repo import llm as llm_repo
from regthreads.db.repo.alerts import BUDGET_EXHAUSTED
from regthreads.extract.llm.caps import ModelCaps
from regthreads.ist import ist_midnight, to_ist_date

#: §5.6's estimate: characters / 4 is the token count of the input.
CHARS_PER_TOKEN = 4


class BudgetError(RuntimeError):
    """Base: the stage must stop; the event stays where it is."""


class BudgetExhausted(BudgetError):
    def __init__(self, window: str, spent: float, estimate: float, cap: float) -> None:
        super().__init__(
            f"{window} LLM budget would be exceeded: spent ${spent:.4f} + estimated ${estimate:.4f} > cap ${cap:.2f}"
        )
        self.window = window


class NoPricing(BudgetError):
    def __init__(self, model: str) -> None:
        super().__init__(f"no pricing for model {model!r}: set LLM_PRICE_INPUT_PER_MTOK / LLM_PRICE_OUTPUT_PER_MTOK")


def alert_key(exc: BudgetError) -> str:
    """The fingerprint key of the alert for a stop (D-151): *exhausted* and *no pricing* are different conditions
    from the 80% warning the health run raises, so one cannot suppress the other for the day."""
    return BUDGET_EXHAUSTED if isinstance(exc, BudgetExhausted) else "no_pricing"


@dataclass(frozen=True)
class Budget:
    daily_cap_usd: float
    monthly_cap_usd: float

    def estimate(self, caps: ModelCaps, input_chars: int, max_output_tokens: int) -> float:
        est = caps.estimate_usd(input_chars // CHARS_PER_TOKEN, max_output_tokens)
        if est is None:
            raise NoPricing(caps.model)
        return est

    def check(
        self,
        session: Session,
        caps: ModelCaps,
        input_chars: int,
        max_output_tokens: int,
        *,
        now: dt.datetime | None = None,
    ) -> float:
        """Raise unless this call fits both caps. Returns the estimate. (§13.4-7: every pipeline call.)"""
        est = self.estimate(caps, input_chars, max_output_tokens)
        today = to_ist_date(now or dt.datetime.now(dt.UTC))
        day_start = ist_midnight(today).astimezone(dt.UTC)
        month_start = ist_midnight(today.replace(day=1)).astimezone(dt.UTC)
        spent_day = llm_repo.spend_since(session, day_start)
        if spent_day + est > self.daily_cap_usd:
            raise BudgetExhausted("daily", spent_day, est, self.daily_cap_usd)
        spent_month = llm_repo.spend_since(session, month_start)
        if spent_month + est > self.monthly_cap_usd:
            raise BudgetExhausted("monthly", spent_month, est, self.monthly_cap_usd)
        return est
