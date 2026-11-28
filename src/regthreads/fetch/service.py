"""`fetch.run(source_key)` as the CLI and the scheduler call it (§2.3: one code path for both)."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractContextManager
from pathlib import Path

from sqlalchemy.orm import Session

from regthreads import features
from regthreads.db.engine import session as default_session
from regthreads.db.repo import sources as sources_repo
from regthreads.fetch import driver
from regthreads.fetch.http import PoliteClient
from regthreads.logging import get_logger
from regthreads.settings import get_settings

log = get_logger(__name__)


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
) -> driver.FetchReport:
    """One run of one source. A source that is ``enabled: false`` in `config/sources.yaml` is never
    fetched, even by name — BSE ships disabled because its terms forbid automated collection (V8)."""
    settings = get_settings()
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
        owned = client is None
        active = client or make_client()
        try:
            return driver.run(s, source, active, data_dir=data_dir or settings.data_dir)
        finally:
            if owned:
                active.close()
