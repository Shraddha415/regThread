"""Backfill backends (§5.6 "Backfill backends"): one interface, three implementations, chosen by
``LLM_BATCH_BACKEND``.

* ``sequential`` (default, any provider) runs the ordinary extraction stage oldest-first, one call at a time,
  throttled to ``LLM_BACKFILL_RPM`` and stopped by the same budget as every other call (``backfill --daily-budget``
  raises the cap for that run only). It makes no provider-specific call itself: it goes through ``call_llm``.
* ``vertex`` and ``anthropic`` are **stubs**. §5.6 marks provider batch APIs VERIFY (is the model reachable through
  LiteLLM's batch API, does it need a GCS bucket, what does it cost) and nothing here has been verified, so they raise
  :class:`NotVerified` rather than guess an API. Fill them in only after the probe, behind the same interface.

Each run leaves an ``llm_batches`` row (backend, request count, status). This module may import neither litellm nor a
provider SDK directly outside the verified-later backends (§13.4-7); today it imports neither.
"""

from __future__ import annotations

import datetime as dt
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol

from sqlalchemy.orm import Session

from regthreads.db.models import LlmBatch
from regthreads.db.repo import llm as llm_repo
from regthreads.extract.llm import runner
from regthreads.extract.llm.client import call_llm
from regthreads.logging import get_logger
from regthreads.settings import Settings

log = get_logger(__name__)

PURPOSE = "extract"


class NotVerified(RuntimeError):
    """A backend whose provider API has not been verified (§5.6 VERIFY)."""


@dataclass(frozen=True)
class Submission:
    batch_id: int
    request_count: int
    note: str | None = None


class BatchBackend(Protocol):
    name: str

    def submit(self, session: Session, settings: Settings, *, limit: int) -> Submission: ...

    def poll(self, session: Session, batch: LlmBatch) -> bool:
        """``True`` once the batch has ended and its results are applied."""
        ...


class SequentialBackend:
    name = "sequential"

    def __init__(
        self,
        caller: runner.Caller = call_llm,
        *,
        sleep: Callable[[float], None] = time.sleep,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self.caller, self.sleep, self.monotonic = caller, sleep, monotonic
        self._last: float | None = None

    def _throttled(self, rpm: int) -> runner.Caller:
        spacing = 60.0 / rpm

        def call(**kwargs: Any) -> Any:
            if self._last is not None:
                wait = spacing - (self.monotonic() - self._last)
                if wait > 0:
                    self.sleep(wait)
            self._last = self.monotonic()
            return self.caller(**kwargs)

        return call

    def submit(self, session: Session, settings: Settings, *, limit: int) -> Submission:
        batch = llm_repo.create_batch(session, self.name, PURPOSE)
        caller = self._throttled(settings.llm_backfill_rpm)
        report = runner.run(session, settings=settings, limit=limit, caller=caller, oldest_first=True)
        done = sum(report.counts.get(k, 0) for k in ("extracted", "invalid", "errors"))
        # `ended` even if the budget stopped it: what could be done under the cap was done, and the rest is still
        # `rules_done`, so the next submit (tomorrow's cap) continues from there.
        llm_repo.finish_batch(session, batch, status="ended", request_count=done, when=dt.datetime.now(dt.UTC))
        return Submission(batch.id, done, report.note)

    def poll(self, session: Session, batch: LlmBatch) -> bool:
        return batch.status == "ended"  # the sequential backend applies each answer as it arrives


class _Unverified:
    name = ""

    def _fail(self) -> NotVerified:
        return NotVerified(
            f"the {self.name!r} batch backend is not verified: §5.6 marks the provider batch API as VERIFY. "
            "Probe it first (`regthreads llm probe`, then the provider's batch documentation), record the result in "
            "docs/source-notes.md, then implement it here. Until then use LLM_BATCH_BACKEND=sequential."
        )

    def submit(self, session: Session, settings: Settings, *, limit: int) -> Submission:
        raise self._fail()

    def poll(self, session: Session, batch: LlmBatch) -> bool:
        raise self._fail()


class VertexBackend(_Unverified):
    name = "vertex"


class AnthropicBackend(_Unverified):
    name = "anthropic"


def get_backend(name: str, *, caller: runner.Caller = call_llm) -> BatchBackend:
    if name == "sequential":
        return SequentialBackend(caller)
    if name == "vertex":
        return VertexBackend()
    if name == "anthropic":
        return AnthropicBackend()
    raise ValueError(f"unknown batch backend {name!r}")
