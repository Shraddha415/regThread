"""SQLAlchemy 2.0 mapped classes mirroring `docs/SYSTEM_DESIGN.md` §3.

**The DDL is the source of truth** (§13.3 item 2). These classes exist so that reads and writes are
typed; they never create schema. Enum types are declared `create_type=False` because
`alembic/versions/0001_initial.py` already creates them, and `tests/integration/test_models_match_db.py`
asserts that every column here exists in the database with a compatible type — so a drift between this
file and §3 fails a test rather than a query in production.

All SQL lives in `db/repo/*` (§13.4-1); nothing here builds a query.
"""

from __future__ import annotations

import datetime as dt
import uuid
from decimal import Decimal
from enum import StrEnum
from typing import Any

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Computed,
    Date,
    DateTime,
    ForeignKey,
    Integer,
    Numeric,
    PrimaryKeyConstraint,
    SmallInteger,
    Text,
    UniqueConstraint,
)
from sqlalchemy import text as sql
from sqlalchemy.dialects.postgresql import ARRAY, ENUM, JSONB, REAL, TSVECTOR, UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    """Declarative base. `Base.metadata` is wired into Alembic for `alembic check` only."""


# ===========================================================================  §3.1 enums
class SourceType(StrEnum):
    REGULATOR = "regulator"
    EXCHANGE = "exchange"
    COMPANY = "company"
    EDITORIAL = "editorial"
    COMMUNITY = "community"


class FetchKind(StrEnum):
    RSS = "rss"
    HTML_LIST = "html_list"
    JSON_API = "json_api"


class RetentionPolicy(StrEnum):
    FULL = "full"
    EXCERPT = "excerpt"
    METADATA = "metadata"


class RunStatus(StrEnum):
    RUNNING = "running"
    OK = "ok"
    PARTIAL = "partial"
    ERROR = "error"
    SKIPPED = "skipped"


class TextMethod(StrEnum):
    NATIVE = "native"
    OCR = "ocr"
    MIXED = "mixed"
    HTML = "html"
    FEED = "feed"
    NONE = "none"


class ChangeType(StrEnum):
    NEW = "new"
    AMENDMENT = "amendment"
    EXTENSION = "extension"
    WITHDRAWAL = "withdrawal"
    CLARIFICATION = "clarification"


class DocKind(StrEnum):
    CIRCULAR = "circular"
    MASTER_DIRECTION = "master_direction"
    MASTER_CIRCULAR = "master_circular"
    NOTIFICATION = "notification"
    PRESS_RELEASE = "press_release"
    DRAFT = "draft"
    FAQ = "faq"
    ORDER = "order"
    EXCHANGE_FILING = "exchange_filing"
    COMPANY_PR = "company_pr"
    ARTICLE = "article"
    POST = "post"


class EffectiveDateKind(StrEnum):
    EXPLICIT = "explicit"
    IMMEDIATE = "immediate"
    RELATIVE = "relative"
    PHASED = "phased"
    UNKNOWN = "unknown"
    NOT_APPLICABLE = "not_applicable"


class ExtractionStatus(StrEnum):
    PENDING = "pending"
    RULES_DONE = "rules_done"
    LLM_DONE = "llm_done"
    SKIPPED = "skipped"
    FAILED = "failed"
    REVIEWED = "reviewed"


class Vertical(StrEnum):
    PAYMENTS = "payments"
    LENDING = "lending"
    OTHER = "other"


class LinkType(StrEnum):
    CITES = "cites"
    AMENDS = "amends"
    EXTENDS = "extends"
    WITHDRAWS = "withdraws"
    CLARIFIES = "clarifies"
    SUPERSEDES = "supersedes"
    ANNOUNCES = "announces"
    IMPLEMENTS = "implements"
    COMPANY_RESPONSE = "company_response"
    REPORTS_ON = "reports_on"
    DISCUSSES = "discusses"
    SIMILAR = "similar"


class LinkOrigin(StrEnum):
    RULE = "rule"
    EMBEDDING = "embedding"
    LLM = "llm"
    MANUAL = "manual"


class MemberRole(StrEnum):
    ROOT = "root"
    AMENDMENT = "amendment"
    EXTENSION = "extension"
    WITHDRAWAL = "withdrawal"
    CLARIFICATION = "clarification"
    ANNOUNCEMENT = "announcement"
    IMPLEMENTATION = "implementation"
    COMPANY_RESPONSE = "company_response"
    EDITORIAL = "editorial"
    COMMUNITY = "community"
    RELATED = "related"


class ThreadStatus(StrEnum):
    OPEN = "open"
    SETTLED = "settled"


class AlertKind(StrEnum):
    STALENESS = "staleness"
    FETCH_ERROR = "fetch_error"
    PARSE_FAILURE = "parse_failure"
    BUDGET = "budget"
    DIGEST_FAILURE = "digest_failure"
    CIRCUIT_OPEN = "circuit_open"
    #: Not in §3.1: added by migration 0002 / ADR 0001 because §6.6 raises it.
    MERGE_REFUSED = "merge_refused"


def _enum(py_enum: type[StrEnum], name: str) -> ENUM:
    """Bind a Python enum to an existing PostgreSQL enum type.

    ``create_type=False`` because the migration owns the type. ``values_callable`` is required:
    SQLAlchemy sends member *names* by default, and §3.1's labels are the member *values*.
    """
    return ENUM(
        py_enum,
        name=name,
        create_type=False,
        values_callable=lambda e: [m.value for m in e],
    )


_UUID_PK = sql("gen_random_uuid()")
_NOW = sql("now()")


# ===========================================================================  §3.2 tables
class Source(Base):
    __tablename__ = "sources"

    id: Mapped[int] = mapped_column(SmallInteger, primary_key=True)
    key: Mapped[str] = mapped_column(Text, unique=True)
    name: Mapped[str] = mapped_column(Text)
    source_type: Mapped[SourceType] = mapped_column(_enum(SourceType, "source_type"))
    issuer: Mapped[str] = mapped_column(Text)
    fetch_kind: Mapped[FetchKind] = mapped_column(_enum(FetchKind, "fetch_kind"))
    url: Mapped[str] = mapped_column(Text)
    cadence_minutes: Mapped[int] = mapped_column(Integer)
    expected_max_gap_hours: Mapped[int] = mapped_column(Integer)
    retention: Mapped[RetentionPolicy] = mapped_column(
        _enum(RetentionPolicy, "retention_policy"), server_default="full"
    )
    is_fact_source: Mapped[bool] = mapped_column(Boolean, server_default=sql("true"))
    enabled: Mapped[bool] = mapped_column(Boolean, server_default=sql("true"))
    config: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=sql("'{}'"))
    robots_allowed: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), server_default=_NOW)
    updated_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), server_default=_NOW)


class FetchRun(Base):
    __tablename__ = "fetch_runs"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    source_id: Mapped[int] = mapped_column(SmallInteger, ForeignKey("sources.id"))
    started_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), server_default=_NOW)
    finished_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    status: Mapped[RunStatus] = mapped_column(_enum(RunStatus, "run_status"), server_default="running")
    http_status: Mapped[int | None] = mapped_column(Integer, nullable=True)
    items_seen: Mapped[int] = mapped_column(Integer, server_default=sql("0"))
    items_new: Mapped[int] = mapped_column(Integer, server_default=sql("0"))
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    etag: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_modified: Mapped[str | None] = mapped_column(Text, nullable=True)
    listing_hash: Mapped[str | None] = mapped_column(Text, nullable=True)


class RawDocument(Base):
    __tablename__ = "raw_documents"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, server_default=_UUID_PK)
    source_id: Mapped[int] = mapped_column(SmallInteger, ForeignKey("sources.id"))
    url: Mapped[str] = mapped_column(Text)
    final_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    content_hash: Mapped[str] = mapped_column(Text, unique=True)
    mime: Mapped[str | None] = mapped_column(Text, nullable=True)
    size_bytes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    #: NULL unless the source's retention is 'full' (§13.4-5).
    storage_path: Mapped[str | None] = mapped_column(Text, nullable=True)
    #: Full text, or a <=300-character excerpt for 'excerpt' sources, or NULL before parsing.
    text: Mapped[str | None] = mapped_column(Text, nullable=True)
    text_method: Mapped[TextMethod] = mapped_column(_enum(TextMethod, "text_method"), server_default="none")
    page_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    ocr_pages: Mapped[int] = mapped_column(Integer, server_default=sql("0"))
    language: Mapped[str | None] = mapped_column(Text, nullable=True)
    fetched_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), server_default=_NOW)
    http_etag: Mapped[str | None] = mapped_column(Text, nullable=True)
    http_last_modified: Mapped[str | None] = mapped_column(Text, nullable=True)
    parse_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    parse_attempts: Mapped[int] = mapped_column(Integer, server_default=sql("0"))


class Thread(Base):
    __tablename__ = "threads"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, server_default=_UUID_PK)
    title: Mapped[str] = mapped_column(Text)
    #: FK to events(id), added by ALTER TABLE in §3.2 after `events` exists.
    root_event_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    status: Mapped[ThreadStatus] = mapped_column(_enum(ThreadStatus, "thread_status"), server_default="open")
    current_effective_date: Mapped[dt.date | None] = mapped_column(Date, nullable=True)
    current_effective_date_source_event_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), nullable=True
    )
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    summary_version: Mapped[int] = mapped_column(Integer, server_default=sql("0"))
    summary_stale: Mapped[bool] = mapped_column(Boolean, server_default=sql("true"))
    member_count: Mapped[int] = mapped_column(Integer, server_default=sql("0"))
    issuers: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default=sql("'{}'"))
    verticals: Mapped[list[Vertical]] = mapped_column(
        ARRAY(_enum(Vertical, "vertical")), server_default=sql("'{}'")
    )
    first_event_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_event_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), server_default=_NOW)
    updated_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), server_default=_NOW)


#: §3.2's generated column, reproduced so the ORM knows it is read-only and never writes it.
_SEARCH_TSV = (
    "setweight(to_tsvector('english', coalesce(title,'')), 'A') || "
    "setweight(to_tsvector('english', coalesce(reference_number,'')), 'A') || "
    "setweight(to_tsvector('english', coalesce(summary,'')), 'B') || "
    "setweight(to_tsvector('english', coalesce(applies_to_raw,'')), 'C')"
)


class Event(Base):
    __tablename__ = "events"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, server_default=_UUID_PK)
    source_id: Mapped[int] = mapped_column(SmallInteger, ForeignKey("sources.id"))
    raw_document_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("raw_documents.id"), nullable=True
    )
    source_type: Mapped[SourceType] = mapped_column(_enum(SourceType, "source_type"))
    issuer: Mapped[str] = mapped_column(Text)
    external_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    title: Mapped[str] = mapped_column(Text)
    url: Mapped[str] = mapped_column(Text)
    pdf_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    published_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True))
    published_at_confidence: Mapped[float] = mapped_column(REAL, server_default=sql("1.0"))
    doc_kind: Mapped[DocKind | None] = mapped_column(_enum(DocKind, "doc_kind"), nullable=True)
    #: §13.4-4: identity fields are written by rules only, never from LLM output.
    reference_number: Mapped[str | None] = mapped_column(Text, nullable=True)
    reference_aliases: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default=sql("'{}'"))
    references_out: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default=sql("'{}'"))
    supersedes_event_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("events.id"), nullable=True
    )
    change_type: Mapped[ChangeType | None] = mapped_column(_enum(ChangeType, "change_type"), nullable=True)
    change_type_confidence: Mapped[float] = mapped_column(REAL, server_default=sql("0"))
    effective_date: Mapped[dt.date | None] = mapped_column(Date, nullable=True)
    effective_date_kind: Mapped[EffectiveDateKind] = mapped_column(
        _enum(EffectiveDateKind, "effective_date_kind"), server_default="unknown"
    )
    effective_date_confidence: Mapped[float] = mapped_column(REAL, server_default=sql("0"))
    effective_dates: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, server_default=sql("'[]'"))
    applies_to: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default=sql("'{}'"))
    applies_to_exclusions: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default=sql("'{}'"))
    applies_to_confidence: Mapped[float] = mapped_column(REAL, server_default=sql("0"))
    applies_to_raw: Mapped[str | None] = mapped_column(Text, nullable=True)
    verticals: Mapped[list[Vertical]] = mapped_column(
        ARRAY(_enum(Vertical, "vertical")), server_default=sql("'{other}'")
    )
    relevance_score: Mapped[float] = mapped_column(REAL, server_default=sql("0"))
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    key_changes: Mapped[list[str]] = mapped_column(JSONB, server_default=sql("'[]'"))
    excerpt: Mapped[str | None] = mapped_column(Text, nullable=True)
    content_hash: Mapped[str] = mapped_column(Text)
    dedup_key: Mapped[str] = mapped_column(Text, unique=True)
    is_fact_source: Mapped[bool] = mapped_column(Boolean, server_default=sql("true"))
    extraction_status: Mapped[ExtractionStatus] = mapped_column(
        _enum(ExtractionStatus, "extraction_status"), server_default="pending"
    )
    extraction_model: Mapped[str | None] = mapped_column(Text, nullable=True)
    extraction_version: Mapped[int] = mapped_column(Integer, server_default=sql("0"))
    extraction_meta: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=sql("'{}'"))
    needs_review: Mapped[bool] = mapped_column(Boolean, server_default=sql("false"))
    review_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    thread_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("threads.id"), nullable=True
    )
    #: Nullable in §3.2 (the DDL declares no NOT NULL); PostgreSQL fills it, we never write it.
    search_tsv: Mapped[str | None] = mapped_column(TSVECTOR, Computed(_SEARCH_TSV, persisted=True))
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), server_default=_NOW)
    updated_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), server_default=_NOW)


class EventEmbedding(Base):
    __tablename__ = "event_embeddings"

    event_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("events.id", ondelete="CASCADE"), primary_key=True
    )
    model: Mapped[str] = mapped_column(Text)
    embedding: Mapped[list[float]] = mapped_column(Vector(384))
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), server_default=_NOW)


class EntityType(Base):
    __tablename__ = "entity_types"

    code: Mapped[str] = mapped_column(Text, primary_key=True)
    label: Mapped[str] = mapped_column(Text)
    regulator: Mapped[str] = mapped_column(Text)
    aliases: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default=sql("'{}'"))
    parent_code: Mapped[str | None] = mapped_column(Text, ForeignKey("entity_types.code"), nullable=True)


class ReferenceAlias(Base):
    __tablename__ = "reference_aliases"

    alias: Mapped[str] = mapped_column(Text, primary_key=True)
    event_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("events.id", ondelete="CASCADE"))
    #: 'top_level' | 'departmental' | 'short' | 'press_release'
    kind: Mapped[str] = mapped_column(Text)


class PendingReference(Base):
    __tablename__ = "pending_references"
    __table_args__ = (UniqueConstraint("citing_event_id", "cited_ref"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    citing_event_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("events.id", ondelete="CASCADE")
    )
    cited_ref: Mapped[str] = mapped_column(Text)
    cited_ref_raw: Mapped[str] = mapped_column(Text)
    cited_date: Mapped[dt.date | None] = mapped_column(Date, nullable=True)
    issuer_hint: Mapped[str | None] = mapped_column(Text, nullable=True)
    first_seen_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), server_default=_NOW)
    resolved_event_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("events.id"), nullable=True
    )
    resolved_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Company(Base):
    __tablename__ = "companies"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    key: Mapped[str] = mapped_column(Text, unique=True)
    name: Mapped[str] = mapped_column(Text)
    aliases: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default=sql("'{}'"))
    bse_scrip_code: Mapped[str | None] = mapped_column(Text, nullable=True)
    nse_symbol: Mapped[str | None] = mapped_column(Text, nullable=True)
    isin: Mapped[str | None] = mapped_column(Text, nullable=True)
    newsroom_feed_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    vertical: Mapped[Vertical] = mapped_column(_enum(Vertical, "vertical"), server_default="payments")
    regulated_as: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default=sql("'{}'"))
    enabled: Mapped[bool] = mapped_column(Boolean, server_default=sql("true"))


class EventCompany(Base):
    __tablename__ = "event_companies"
    __table_args__ = (PrimaryKeyConstraint("event_id", "company_id", "relation"),)

    event_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("events.id", ondelete="CASCADE"))
    company_id: Mapped[int] = mapped_column(Integer, ForeignKey("companies.id"))
    #: 'filer' | 'mentioned' | 'affected'
    relation: Mapped[str] = mapped_column(Text)
    confidence: Mapped[float] = mapped_column(REAL)
    evidence: Mapped[str | None] = mapped_column(Text, nullable=True)


class EventLink(Base):
    __tablename__ = "event_links"
    __table_args__ = (
        UniqueConstraint("src_event_id", "dst_event_id", "link_type"),
        CheckConstraint("src_event_id <> dst_event_id"),
        CheckConstraint("confidence BETWEEN 0 AND 1"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    src_event_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("events.id", ondelete="CASCADE")
    )
    dst_event_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("events.id", ondelete="CASCADE")
    )
    link_type: Mapped[LinkType] = mapped_column(_enum(LinkType, "link_type"))
    confidence: Mapped[float] = mapped_column(REAL)
    origin: Mapped[LinkOrigin] = mapped_column(_enum(LinkOrigin, "link_origin"))
    evidence: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=sql("'{}'"))
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), server_default=_NOW)


class ThreadMember(Base):
    __tablename__ = "thread_members"
    __table_args__ = (PrimaryKeyConstraint("thread_id", "event_id"),)

    thread_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("threads.id", ondelete="CASCADE")
    )
    event_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("events.id", ondelete="CASCADE"))
    role: Mapped[MemberRole] = mapped_column(_enum(MemberRole, "member_role"))
    attached_via_link_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("event_links.id", ondelete="SET NULL"), nullable=True
    )
    confidence: Mapped[float] = mapped_column(REAL)
    added_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), server_default=_NOW)


class ThreadMerge(Base):
    __tablename__ = "thread_merges"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    survivor_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("threads.id", ondelete="CASCADE")
    )
    #: The deleted thread; intentionally not a foreign key so the audit row survives (§2.5).
    absorbed_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    reason: Mapped[dict[str, Any]] = mapped_column(JSONB)
    merged_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), server_default=_NOW)


class Digest(Base):
    __tablename__ = "digests"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    #: IST calendar date (§13.4-10).
    digest_date: Mapped[dt.date] = mapped_column(Date, unique=True)
    window_start: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True))
    window_end: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True))
    content_md: Mapped[str] = mapped_column(Text)
    content_html: Mapped[str] = mapped_column(Text)
    event_count: Mapped[int] = mapped_column(Integer)
    sent_email_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    sent_telegram_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), server_default=_NOW)


class Alert(Base):
    __tablename__ = "alerts"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    kind: Mapped[AlertKind] = mapped_column(_enum(AlertKind, "alert_kind"))
    source_id: Mapped[int | None] = mapped_column(SmallInteger, ForeignKey("sources.id"), nullable=True)
    message: Mapped[str] = mapped_column(Text)
    #: kind:source:yyyy-mm-dd — one alert per day per condition (§8.2).
    fingerprint: Mapped[str] = mapped_column(Text)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), server_default=_NOW)
    sent_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    resolved_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class LlmCall(Base):
    __tablename__ = "llm_calls"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    event_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("events.id", ondelete="SET NULL"), nullable=True
    )
    thread_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("threads.id", ondelete="SET NULL"), nullable=True
    )
    #: 'extract' | 'extract_light' | 'thread_summary' | 'probe'
    purpose: Mapped[str] = mapped_column(Text)
    #: Full LiteLLM model string, e.g. 'vertex_ai/<model>'.
    model: Mapped[str] = mapped_column(Text)
    provider: Mapped[str] = mapped_column(Text)
    mode: Mapped[str] = mapped_column(Text)
    structured_mode: Mapped[str] = mapped_column(Text)
    input_tokens: Mapped[int] = mapped_column(Integer)
    output_tokens: Mapped[int] = mapped_column(Integer)
    cache_read_tokens: Mapped[int] = mapped_column(Integer, server_default=sql("0"))
    cache_write_tokens: Mapped[int] = mapped_column(Integer, server_default=sql("0"))
    cost_usd: Mapped[Decimal] = mapped_column(Numeric(10, 6))
    #: 'litellm' | 'override' | 'none'
    cost_source: Mapped[str] = mapped_column(Text)
    latency_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    #: 'ok' | 'error' | 'schema_invalid'
    status: Mapped[str] = mapped_column(Text)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), server_default=_NOW)


class LlmBatch(Base):
    __tablename__ = "llm_batches"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    #: 'sequential' | 'vertex' | 'anthropic' (§5.6)
    backend: Mapped[str] = mapped_column(Text)
    external_batch_id: Mapped[str | None] = mapped_column(Text, unique=True, nullable=True)
    purpose: Mapped[str] = mapped_column(Text)
    request_count: Mapped[int] = mapped_column(Integer)
    #: 'in_progress' | 'ended' | 'failed'
    status: Mapped[str] = mapped_column(Text)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), server_default=_NOW)
    completed_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    results_ingested: Mapped[bool] = mapped_column(Boolean, server_default=sql("false"))


class GoldItem(Base):
    __tablename__ = "gold_items"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    event_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("events.id", ondelete="SET NULL"), nullable=True
    )
    #: Survives DB rebuilds; gold items are re-attached by hash (§11.1).
    raw_document_hash: Mapped[str] = mapped_column(Text)
    url: Mapped[str] = mapped_column(Text)
    expected: Mapped[dict[str, Any]] = mapped_column(JSONB)
    labeled_by: Mapped[str] = mapped_column(Text)
    labeled_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), server_default=_NOW)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)


class Review(Base):
    __tablename__ = "reviews"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    event_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("events.id", ondelete="CASCADE"))
    field: Mapped[str] = mapped_column(Text)
    old_value: Mapped[Any | None] = mapped_column(JSONB, nullable=True)
    new_value: Mapped[Any] = mapped_column(JSONB)
    reviewer: Mapped[str] = mapped_column(Text)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), server_default=_NOW)


class PipelineState(Base):
    __tablename__ = "pipeline_state"

    #: 'link.watermark', 'embed.watermark', 'pipeline.tick'
    key: Mapped[str] = mapped_column(Text, primary_key=True)
    value: Mapped[dict[str, Any]] = mapped_column(JSONB)
    updated_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), server_default=_NOW)
