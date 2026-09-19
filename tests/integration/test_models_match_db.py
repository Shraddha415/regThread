"""`db/models.py` must agree with the database that `0001_initial` built.

The §3 DDL is the source of truth (§13.3 item 2) and the ORM only mirrors it, so the failure mode worth
guarding against is silent drift: a column renamed in §3, or one the model forgot. These tests compare
the mapped classes against `information_schema` in both directions, then insert one row through every
awkward type in the schema — enums, `text[]`, an enum array, `jsonb`, `vector(384)` — and read it back.
"""

from __future__ import annotations

import datetime as dt
import uuid

import pytest
from sqlalchemy import Engine, inspect, text
from sqlalchemy.orm import Session

from regthreads.db import models

pytestmark = pytest.mark.integration

MAPPED = [
    obj
    for obj in vars(models).values()
    if isinstance(obj, type) and issubclass(obj, models.Base) and obj is not models.Base
]


def test_every_table_in_the_spec_is_mapped(db_engine: Engine) -> None:
    """21 tables in §3.2, 21 mapped classes — a missing one means a stage has no typed access."""
    inspector = inspect(db_engine)
    db_tables = set(inspector.get_table_names()) - {"alembic_version"}
    mapped_tables = {cls.__tablename__ for cls in MAPPED}
    assert mapped_tables == db_tables, (
        f"only in models: {sorted(mapped_tables - db_tables)}; "
        f"only in database: {sorted(db_tables - mapped_tables)}"
    )


@pytest.mark.parametrize("cls", MAPPED, ids=lambda c: c.__tablename__)
def test_mapped_columns_match_the_database(db_engine: Engine, cls: type[models.Base]) -> None:
    inspector = inspect(db_engine)
    db_cols = {c["name"] for c in inspector.get_columns(cls.__tablename__)}
    model_cols = {c.name for c in cls.__table__.columns}
    assert model_cols == db_cols, (
        f"{cls.__tablename__}: only in models: {sorted(model_cols - db_cols)}; "
        f"only in database: {sorted(db_cols - model_cols)}"
    )


def test_enum_python_members_match_the_postgres_labels(db_engine: Engine) -> None:
    """`values_callable` sends member values, not names — this is what proves it."""
    pairs = [
        (models.SourceType, "source_type"),
        (models.FetchKind, "fetch_kind"),
        (models.RetentionPolicy, "retention_policy"),
        (models.RunStatus, "run_status"),
        (models.TextMethod, "text_method"),
        (models.ChangeType, "change_type"),
        (models.DocKind, "doc_kind"),
        (models.EffectiveDateKind, "effective_date_kind"),
        (models.ExtractionStatus, "extraction_status"),
        (models.Vertical, "vertical"),
        (models.LinkType, "link_type"),
        (models.LinkOrigin, "link_origin"),
        (models.MemberRole, "member_role"),
        (models.ThreadStatus, "thread_status"),
        (models.AlertKind, "alert_kind"),
    ]
    with db_engine.connect() as conn:
        rows = conn.execute(
            text(
                "select t.typname, array_agg(e.enumlabel order by e.enumsortorder) "
                "from pg_type t join pg_enum e on e.enumtypid = t.oid "
                "where t.typtype='e' group by t.typname"
            )
        )
        db_labels = {r[0]: list(r[1]) for r in rows}
    for py_enum, pg_name in pairs:
        assert [m.value for m in py_enum] == db_labels[pg_name], f"{pg_name} drifted"


def test_search_tsv_is_mapped_as_a_computed_column() -> None:
    """A plain column would make the ORM try to INSERT into a generated column."""
    col = models.Event.__table__.c.search_tsv
    assert col.computed is not None
    assert col.computed.persisted is True


def test_round_trip_through_the_awkward_types(db_engine: Engine) -> None:
    """Insert and read back a source, a raw document and an event; roll everything back."""
    conn = db_engine.connect()
    outer = conn.begin()
    try:
        s = Session(bind=conn)

        source = models.Source(
            key=f"test_{uuid.uuid4().hex[:8]}",
            name="Test source",
            source_type=models.SourceType.REGULATOR,
            issuer="RBI",
            fetch_kind=models.FetchKind.RSS,
            url="https://example.invalid/feed.xml",
            cadence_minutes=30,
            expected_max_gap_hours=72,
            retention=models.RetentionPolicy.FULL,
            is_fact_source=True,
            enabled=True,
            config={"pdf_link_selector": "a[href$='.PDF']", "skip_url_patterns": ["/hi/"]},
        )
        s.add(source)
        s.flush()
        assert source.id is not None

        raw = models.RawDocument(
            source_id=source.id,
            url="https://example.invalid/circular.pdf",
            content_hash=uuid.uuid4().hex,
            mime="application/pdf",
            text="Effective from April 1, 2027, payment aggregators shall…",
            text_method=models.TextMethod.NATIVE,
            page_count=4,
            language="en",
        )
        s.add(raw)
        s.flush()

        event = models.Event(
            source_id=source.id,
            raw_document_id=raw.id,
            source_type=models.SourceType.REGULATOR,
            issuer="RBI",
            title="Test circular on payment aggregators",
            url="https://example.invalid/circular",
            published_at=dt.datetime(2026, 9, 19, 12, 0, tzinfo=dt.UTC),
            doc_kind=models.DocKind.CIRCULAR,
            reference_number=f"RBI/2026-27/{uuid.uuid4().int % 10000}",
            reference_aliases=["DOR.LRG.REC.18/03.10.001/2026-27"],
            references_out=["RBI/2025-26/28"],
            change_type=models.ChangeType.AMENDMENT,
            effective_date=dt.date(2027, 4, 1),
            effective_date_kind=models.EffectiveDateKind.EXPLICIT,
            effective_dates=[{"date": "2027-04-01", "scope": "all PAs", "is_deadline": False}],
            applies_to=["PA", "PPI_ISSUER"],
            verticals=[models.Vertical.PAYMENTS],
            content_hash=raw.content_hash,
            dedup_key=f"test:{uuid.uuid4().hex}",
            extraction_status=models.ExtractionStatus.RULES_DONE,
            extraction_meta={"effective_date": {"source": "rule", "confidence": 0.9}},
            key_changes=["PA capital requirement raised"],
        )
        s.add(event)
        s.flush()

        s.add(
            models.EventEmbedding(
                event_id=event.id, model="BAAI/bge-small-en-v1.5", embedding=[0.01] * 384
            )
        )
        s.flush()
        s.expire_all()

        got = s.get(models.Event, event.id)
        assert got is not None
        assert got.applies_to == ["PA", "PPI_ISSUER"]
        assert got.verticals == [models.Vertical.PAYMENTS]
        assert got.effective_dates[0]["is_deadline"] is False
        assert got.extraction_meta["effective_date"]["confidence"] == 0.9
        assert got.change_type is models.ChangeType.AMENDMENT
        assert got.effective_date == dt.date(2027, 4, 1)

        # The generated column is filled by PostgreSQL, from title + reference_number + summary.
        tsv = s.execute(
            text("select search_tsv::text from events where id = :i"), {"i": event.id}
        ).scalar_one()
        assert "aggreg" in tsv

        emb = s.get(models.EventEmbedding, event.id)
        assert emb is not None
        assert len(emb.embedding) == 384
    finally:
        outer.rollback()
        conn.close()


def test_the_round_trip_left_nothing_behind(db_engine: Engine) -> None:
    """Guards the rollback above: an escaped row would silently pollute every later run."""
    with db_engine.connect() as conn:
        leftover = conn.execute(text("select count(*) from sources where key like 'test\\_%'")).scalar_one()
    assert leftover == 0


# =========================================================================== column definitions
#: SQLAlchemy type name -> the PostgreSQL type name `information_schema` reports.
_TYPE_EQUIVALENTS = {
    "TEXT": {"text"},
    "VARCHAR": {"character varying", "text"},
    "INTEGER": {"integer"},
    "SMALLINTEGER": {"smallint"},
    "BIGINTEGER": {"bigint"},
    "BOOLEAN": {"boolean"},
    "REAL": {"real"},
    "NUMERIC": {"numeric"},
    "DATE": {"date"},
    "DATETIME": {"timestamp with time zone"},
    "UUID": {"uuid"},
    "JSONB": {"jsonb"},
    "TSVECTOR": {"tsvector"},
    "VECTOR": {"USER-DEFINED", "vector"},
    "ARRAY": {"ARRAY"},
}


def _sqlalchemy_type_name(column: object) -> str:
    return type(column.type).__name__.upper()  # type: ignore[attr-defined]


@pytest.mark.parametrize("cls", MAPPED, ids=lambda c: c.__tablename__)
def test_mapped_column_types_match_the_database(db_engine: Engine, cls: type[models.Base]) -> None:
    """Names matching is not enough: a REAL mapped as Float, or a text[] mapped as Text, reads back
    wrong or fails on write. This is the check the first version of the suite was missing."""
    with db_engine.connect() as conn:
        rows = conn.execute(
            text(
                "select column_name, data_type, udt_name from information_schema.columns "
                "where table_schema='public' and table_name=:t"
            ),
            {"t": cls.__tablename__},
        ).all()
    db_types = {name: (data_type, udt) for name, data_type, udt in rows}

    mismatches: list[str] = []
    for column in cls.__table__.columns:
        data_type, udt = db_types[column.name]
        expected = _TYPE_EQUIVALENTS.get(_sqlalchemy_type_name(column))
        if expected is None:
            # An enum column: SQLAlchemy reports ENUM, PostgreSQL reports USER-DEFINED plus the type.
            if _sqlalchemy_type_name(column) == "ENUM":
                if data_type != "USER-DEFINED":
                    mismatches.append(f"{column.name}: enum mapped but database says {data_type}")
                continue
            mismatches.append(f"{column.name}: unmapped SQLAlchemy type {_sqlalchemy_type_name(column)}")
            continue
        if data_type not in expected and udt not in expected:
            mismatches.append(
                f"{column.name}: model {_sqlalchemy_type_name(column)} vs database {data_type}/{udt}"
            )
    assert not mismatches, f"{cls.__tablename__}: " + "; ".join(mismatches)


@pytest.mark.parametrize("cls", MAPPED, ids=lambda c: c.__tablename__)
def test_mapped_nullability_matches_the_database(db_engine: Engine, cls: type[models.Base]) -> None:
    """A NOT NULL column mapped as Optional is an IntegrityError waiting for Phase 1."""
    with db_engine.connect() as conn:
        rows = conn.execute(
            text(
                "select column_name, is_nullable from information_schema.columns "
                "where table_schema='public' and table_name=:t"
            ),
            {"t": cls.__tablename__},
        ).all()
    db_nullable = {name: value == "YES" for name, value in rows}

    mismatches = [
        f"{c.name}: model nullable={c.nullable}, database nullable={db_nullable[c.name]}"
        for c in cls.__table__.columns
        if c.nullable != db_nullable[c.name]
    ]
    assert not mismatches, f"{cls.__tablename__}: " + "; ".join(mismatches)
