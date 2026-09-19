"""Per-model capability and price probing (§5.6).

One of exactly three modules permitted to import `litellm` (§13.4-7). Everything else — `budget.py`
included — asks *this* module what a model costs and what it supports, so the provider stays behind one
seam and swapping it remains a `.env` change.

Resolved once per process per model and cached.

**Why prices come from the resolver, not from `litellm.model_cost`.** §5.6 illustrates the check as
``has_price = model in litellm.model_cost``. Against the installed LiteLLM (1.101.0) that is wrong, and
wrong in a way that matters: the price map keys Vertex **Claude** models *with* the `vertex_ai/` prefix
(39 such keys) but Vertex **Gemini** models *without* it, so a membership test returns False for
`vertex_ai/gemini-…` while `get_model_info()` and `cost_per_token()` both price it correctly. Since §5.6
makes an unpriceable model a hard stop for `extract-llm`, the dict lookup would have blocked the exact
fallback A-6 relies on. Verified in `docs/source-notes.md` under V12.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from typing import Literal

import litellm
from litellm.utils import supports_prompt_caching as _litellm_supports_prompt_caching
from litellm.utils import supports_response_schema as _litellm_supports_response_schema

from regthreads.logging import get_logger

log = get_logger(__name__)

StructuredMode = Literal["native", "prompt"]
PriceSource = Literal["litellm", "override", "none"]


@dataclass(frozen=True)
class ModelCaps:
    """What one model string supports, and what it costs. All of it observed, none of it assumed."""

    model: str
    provider: str
    supports_response_schema: bool
    supports_prompt_caching: bool
    input_price_per_token: float | None
    output_price_per_token: float | None
    price_source: PriceSource

    @property
    def has_price(self) -> bool:
        return self.input_price_per_token is not None and self.output_price_per_token is not None

    def estimate_usd(self, input_tokens: int, output_tokens: int) -> float | None:
        """Pre-call cost estimate for `budget.check()` (§5.6). ``None`` when the model has no price."""
        if not self.has_price:
            return None
        assert self.input_price_per_token is not None and self.output_price_per_token is not None
        return input_tokens * self.input_price_per_token + output_tokens * self.output_price_per_token


def provider_of(model: str) -> str:
    """The LiteLLM provider prefix, e.g. ``vertex_ai`` from ``vertex_ai/<model>`` (§5.6)."""
    return model.split("/", 1)[0] if "/" in model else ""


def _resolve_prices(model: str) -> tuple[float | None, float | None]:
    """Per-token input/output price from LiteLLM, or ``(None, None)`` if it does not know the model."""
    try:
        info = litellm.get_model_info(model)
    except Exception as exc:  # unknown model, malformed id, provider lookup failure
        log.info("caps.no_price_in_litellm", model=model, error=str(exc)[:200])
        return None, None
    return info.get("input_cost_per_token"), info.get("output_cost_per_token")


def _bool_capability(fn: object, model: str, *, label: str) -> bool:
    """Call a LiteLLM capability helper, treating any failure as 'not supported'."""
    try:
        return bool(fn(model))  # type: ignore[operator]
    except Exception as exc:
        log.info("caps.capability_unknown", model=model, capability=label, error=str(exc)[:200])
        return False


@lru_cache(maxsize=32)
def probe_model(
    model: str,
    price_override_input_per_mtok: float | None = None,
    price_override_output_per_mtok: float | None = None,
) -> ModelCaps:
    """Everything known about ``model``, cached per process.

    Args:
        price_override_*: `LLM_PRICE_*_PER_MTOK`, used only when LiteLLM has no price (§5.6). Passed in
            rather than read from settings so the result stays a pure function of its arguments — an
            `lru_cache` that silently depended on global settings would go stale.
    """
    input_price, output_price = _resolve_prices(model)
    price_source: PriceSource = "litellm"
    if input_price is None or output_price is None:
        if price_override_input_per_mtok is not None and price_override_output_per_mtok is not None:
            input_price = price_override_input_per_mtok / 1_000_000
            output_price = price_override_output_per_mtok / 1_000_000
            price_source = "override"
        else:
            input_price = output_price = None
            price_source = "none"

    return ModelCaps(
        model=model,
        provider=provider_of(model),
        supports_response_schema=_bool_capability(
            _litellm_supports_response_schema, model, label="response_schema"
        ),
        supports_prompt_caching=_bool_capability(
            _litellm_supports_prompt_caching, model, label="prompt_caching"
        ),
        input_price_per_token=input_price,
        output_price_per_token=output_price,
        price_source=price_source,
    )


def structured_mode(caps: ModelCaps, configured: str) -> StructuredMode:
    """`LLM_STRUCTURED_OUTPUT`: ``auto`` follows the model, ``native``/``prompt`` force it (§5.6).

    Forcing ``native`` on a model that does not support it is allowed on purpose: the setting exists so
    the owner can override a wrong capability report from LiteLLM, and Pydantic validates the result
    either way — native enforcement is an optimisation, never the guarantee.
    """
    if configured == "native":
        return "native"
    if configured == "prompt":
        return "prompt"
    return "native" if caps.supports_response_schema else "prompt"


def reset_cache() -> None:
    """Drop the per-process capability cache (tests)."""
    probe_model.cache_clear()
