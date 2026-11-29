"""`fetch.run(source_key)` as the CLI and the scheduler call it (§2.3: one code path for both)."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from contextlib import AbstractContextManager
from pathlib import Path

from sqlalchemy.orm import Session

from regthreads import features
from regthreads.db.engine import session as default_session
from regthreads.db.models import AlertKind, SourceType
from regthreads.db.repo import alerts as alerts_repo
from regthreads.db.repo import sources as sources_repo
from regthreads.extract.llm import light
from regthreads.extract.llm.budget import BudgetError, alert_key
from regthreads.extract.llm.client import LlmError, call_llm
from regthreads.extract.llm.runner import Caller
from regthreads.fetch import driver
from regthreads.fetch.base import ListingItem
from regthreads.fetch.http import PoliteClient
from regthreads.logging import get_logger
from regthreads.settings import Settings, get_settings

log = get_logger(__name__)


#: Which layer's switch a source belongs to: the official regulators have none (they are the core).
LAYER_SWITCH = {
    SourceType.EDITORIAL: "news_layer",
    SourceType.COMMUNITY: "community_layer",
    SourceType.EXCHANGE: "company_layer",
    SourceType.COMPANY: "company_layer",
}


def light_hook(settings: Settings, caller: Caller | None) -> driver.LightHook | None:
    """The fetch-time light pass (§5.8): runs while the article is in memory. Skipped silently when there is no
    model, the `llm_extraction` switch is off, or the budget is spent - the llm stage then does it from the excerpt."""
    ctx = light.make_context(settings, caller or call_llm)
    if ctx is None:
        return None

    def hook(session: Session, event_id: uuid.UUID, item: ListingItem, text: str) -> None:
        if not features.is_enabled(session, "llm_extraction"):
            return
        try:
            light.stash(session, ctx, event_id, item.title, str(item.extra.get("feed_summary", "")), text)
        except BudgetError as exc:
            alerts_repo.raise_once(session, AlertKind.BUDGET, str(exc), key=alert_key(exc))
        except LlmError as exc:
            log.warning("fetch.light_failed", event_id=str(event_id), error=str(exc)[:200])

    return hook


def make_client() -> PoliteClient:
    """The one polite client for a process. Needs a real ``CONTACT_EMAIL`` (NFR-4)."""
    settings = get_settings()
    return PoliteClient(contact_email=settings.require_contact_email(), repo_url=settings.repo_url)


def fetch_source(
    key: str,
    *,
    client: PoliteClient | None = None,
    data_dir: Path | None = None,
    session_factory: Callable[[], AbstractContextManager[Session]] = default_session,
    settings: Settings | None = None,
    light_caller: Caller | None = None,
) -> driver.FetchReport:
    """One run of one source. A source that is ``enabled: false`` in `config/sources.yaml` is never
    fetched, even by name — BSE ships disabled because its terms forbid automated collection (V8)."""
    settings = settings or get_settings()
    with session_factory() as s:
        source = sources_repo.get_by_key(s, key)
        if source is None:
            raise LookupError(f"no source named {key!r}; run `regthreads sources sync` first")
        if not source.enabled:
            log.info("fetch.skipped", source=key, reason="source is disabled in config/sources.yaml")
            return driver.FetchReport(key, "disabled")
        if not features.is_enabled(s, "fetch"):
            log.info("fetch.skipped", source=key, reason="feature 'fetch' is switched off")
            return driver.FetchReport(key, "switched_off")
        layer = LAYER_SWITCH.get(source.source_type)
        if layer and not features.is_enabled(s, layer):
            log.info("fetch.skipped", source=key, reason=f"feature {layer!r} is switched off")
            return driver.FetchReport(key, "switched_off")
        owned = client is None
        active = client or make_client()
        try:
            return driver.run(
                s, source, active, data_dir=data_dir or settings.data_dir, light=light_hook(settings, light_caller)
            )
        finally:
            if owned:
                active.close()
