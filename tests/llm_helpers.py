"""Mocked model calls for tests. Nothing here imports litellm or touches a network."""

from __future__ import annotations

import copy
import json
from collections.abc import Callable
from typing import Any

from regthreads.extract.llm.client import LlmError, LlmUsage, SchemaInvalid
from regthreads.settings import Settings
from tests.helpers import FIXTURES

OK_PAYLOAD: dict[str, Any] = json.loads((FIXTURES / "llm" / "extract_response_ok.json").read_text())
INVALID_PAYLOAD: dict[str, Any] = json.loads((FIXTURES / "llm" / "extract_response_invalid.json").read_text())


def settings(**overrides: Any) -> Settings:
    base: dict[str, Any] = {
        "llm_model": "test/model",
        "llm_price_input_per_mtok": 1.0,
        "llm_price_output_per_mtok": 2.0,
        "llm_daily_budget_usd": 1.0,
        "llm_monthly_budget_usd": 10.0,
        "extraction_version": 1,
    }
    return Settings(_env_file=None, **{**base, **overrides})  # type: ignore[call-arg]


def usage(cost: float | None = 0.001, source: str = "override") -> LlmUsage:
    return LlmUsage(
        model="test/model", provider="test", mode="sync", structured_mode="prompt", input_tokens=900,
        output_tokens=200, cache_read_tokens=0, cache_write_tokens=0, cost_usd=cost,
        cost_source=source, latency_ms=12,
    )  # type: ignore[arg-type]  # fmt: skip


class FakeLlm:
    """A caller that answers from a script: each item is a payload dict, an exception, or a callable."""

    def __init__(self, *answers: Any) -> None:
        self.answers = list(answers) or [OK_PAYLOAD]
        self.calls: list[dict[str, Any]] = []

    def __call__(self, **kwargs: Any) -> tuple[dict[str, Any], LlmUsage]:
        self.calls.append(kwargs)
        answer = self.answers[min(len(self.calls) - 1, len(self.answers) - 1)]
        if isinstance(answer, Exception):
            raise answer
        if callable(answer):
            answer = answer(kwargs)
        return copy.deepcopy(answer), usage()


def payload(**changes: Any) -> dict[str, Any]:
    return {**copy.deepcopy(OK_PAYLOAD), **changes}


ProviderDown: Callable[[], Exception] = lambda: LlmError("provider is down")  # noqa: E731
NotJson: Callable[[], Exception] = lambda: SchemaInvalid("returned non-JSON")  # noqa: E731
