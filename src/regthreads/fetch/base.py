"""The adapter contract (§4.1) and the adapter registry.

An adapter does exactly three things — list candidate items, say which URL holds the authoritative text,
build an event stub — and **never** does I/O except through the `PoliteClient` it is handed (§13.4-2). It
does not parse PDFs, call the LLM or touch the database.

Three small departures from the §4.1 snippet, each recorded in `decision.md`:

* adapters receive a frozen :class:`SourceView` and :class:`RawDocRef` instead of ORM rows (finding F044:
  §4.1 names `Source`/`RawDocument`/`FetchRun` types no section defines, and an ORM row would hand an
  adapter a session-bound object);
* `list_items` takes a :class:`RunState` rather than a `FetchRun`: the previous run's validators go *in*
  (D-041: only the listing request is conditional) and the response's validators come back *out* for the
  driver to persist;
* :class:`ListingItem` carries ``inline_body`` — RBI's RSS ``<description>`` already holds the whole
  circular, so downloading the landing page again would be a second request for the same text.
"""

from __future__ import annotations

import datetime as dt
import hashlib
from collections.abc import Callable
from typing import Any, Protocol

from pydantic import BaseModel, ConfigDict, Field

from regthreads.db.models import DocKind, Source, SourceType
from regthreads.fetch.http import FetchResponse, PoliteClient


class ListingItem(BaseModel):
    external_id: str | None = None  # feed guid, BSE NEWSID, reddit id, or None
    title: str
    url: str  # human landing page
    document_url: str | None = None  # direct PDF/HTML to download for text; None -> use `url`
    published_at: dt.datetime | None = None  # tz-aware; None -> the driver falls back (F043)
    extra: dict[str, Any] = Field(default_factory=dict)  # meant_for, department, circular_number, ...
    inline_body: str | None = None  # the document itself when the listing already carries it
    inline_mime: str = "text/html"

    @property
    def doc_url(self) -> str:
        return self.document_url or self.url


class SourceView(BaseModel):
    """What an adapter may know about its source."""

    model_config = ConfigDict(frozen=True)

    id: int
    key: str
    source_type: SourceType
    issuer: str
    url: str
    retention: str
    is_fact_source: bool
    config: dict[str, Any]

    @classmethod
    def of(cls, source: Source, extra_config: dict[str, Any] | None = None) -> SourceView:
        return cls(
            id=source.id,
            key=source.key,
            source_type=source.source_type,
            issuer=source.issuer,
            url=source.url,
            retention=str(source.retention),
            is_fact_source=source.is_fact_source,
            config={**source.config, **(extra_config or {})},
        )


class RawDocRef(BaseModel):
    model_config = ConfigDict(frozen=True)

    url: str
    content_hash: str
    mime: str | None = None


class EventStub(BaseModel):
    """Exactly the fetch-time columns of `events` (finding F044). The driver adds source_id, the raw
    document id and `content_hash`."""

    source_type: SourceType
    issuer: str
    external_id: str | None
    title: str
    url: str
    pdf_url: str | None = None
    published_at: dt.datetime
    published_at_confidence: float = 1.0
    doc_kind: DocKind | None = None
    dedup_key: str
    is_fact_source: bool = True
    extraction_meta: dict[str, Any] = Field(default_factory=dict)


class RunState(BaseModel):
    """Validators in, validators out. Mutated by the adapter's listing request; read by the driver."""

    prev_etag: str | None = None
    prev_last_modified: str | None = None
    prev_listing_hash: str | None = None
    etag: str | None = None
    last_modified: str | None = None
    http_status: int | None = None
    listing_hash: str | None = None
    not_modified: bool = False

    def listing_request(self, client: PoliteClient, source: SourceView, url: str | None = None) -> FetchResponse:
        """The one conditional GET of a run (D-041), with the source's circuit breaker attached."""
        resp = client.get(
            url or source.url,
            etag=self.prev_etag,
            last_modified=self.prev_last_modified,
            source_key=source.key,
        )
        self.http_status = resp.status_code
        self.etag = resp.etag
        self.last_modified = resp.last_modified
        self.not_modified = resp.not_modified
        return resp

    def hash_listing(self, hrefs: list[str]) -> None:
        """§4.3: a hash over the sorted set of item URLs; the same set means the page did not change."""
        self.listing_hash = hashlib.sha256("\n".join(sorted(hrefs)).encode()).hexdigest()


class SourceAdapter(Protocol):
    key: str

    def list_items(self, client: PoliteClient, source: SourceView, run: RunState) -> list[ListingItem]: ...

    def resolve_document(self, client: PoliteClient, item: ListingItem) -> str: ...

    def to_event_stub(self, item: ListingItem, raw: RawDocRef, source: SourceView) -> EventStub: ...

    def doc_kind_for(self, item: ListingItem) -> DocKind | None: ...


class BaseAdapter:
    """Defaults shared by the regulator adapters: the landing/document URL is the identity (§5.0)."""

    key: str = ""
    #: Overridden by an adapter whose source maps to one kind (press releases, drafts).
    default_doc_kind: DocKind | None = None

    def resolve_document(self, client: PoliteClient, item: ListingItem) -> str:
        return item.doc_url

    def doc_kind_for(self, item: ListingItem) -> DocKind | None:
        return self.default_doc_kind

    def to_event_stub(self, item: ListingItem, raw: RawDocRef, source: SourceView) -> EventStub:
        # `published_at` is filled in by the driver when the listing had none (F043); the stub needs one,
        # so a missing date is a driver bug, not an adapter choice.
        assert item.published_at is not None, "the driver resolves a missing published_at before building the stub"
        return EventStub(
            source_type=source.source_type,
            issuer=source.issuer,
            external_id=item.external_id,
            title=item.title,
            url=item.url,
            pdf_url=item.document_url if item.document_url and item.document_url.lower().endswith(".pdf") else None,
            published_at=item.published_at,
            doc_kind=self.doc_kind_for(item),
            dedup_key=f"{source.key}:{item.doc_url}",  # §5.0 — re-keyed to the reference form by extract-rules
            is_fact_source=source.is_fact_source,
            extraction_meta={"fetch": item.extra} if item.extra else {},
        )


# --------------------------------------------------------------------------- registry
_ADAPTERS: dict[str, SourceAdapter] = {}


def register(adapter: SourceAdapter) -> SourceAdapter:
    if adapter.key in _ADAPTERS:
        raise ValueError(f"adapter for {adapter.key!r} registered twice")
    _ADAPTERS[adapter.key] = adapter
    return adapter


_PREFIXES: dict[str, Callable[[str], SourceAdapter]] = {}


def register_prefix(prefix: str, factory: Callable[[str], SourceAdapter]) -> None:
    """One adapter class for a family of sources (``editorial_*``, ``newsroom_*``, ``reddit_*``): the source key
    is passed to the factory. An exact registration still wins."""
    _PREFIXES[prefix] = factory


def get_adapter(source_key: str) -> SourceAdapter | None:
    """The adapter for a source key, or ``None`` when the source has none."""
    from regthreads.fetch import adapters  # noqa: F401  (importing the package registers them)

    exact = _ADAPTERS.get(source_key)
    if exact is not None:
        return exact
    for prefix, factory in _PREFIXES.items():
        if source_key.startswith(prefix):
            return factory(source_key)
    return None


def registered_keys() -> list[str]:
    from regthreads.fetch import adapters  # noqa: F401

    return sorted(_ADAPTERS)
