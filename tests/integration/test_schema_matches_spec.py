"""The live schema must match `docs/SYSTEM_DESIGN.md` §3 exactly.

§13.3 item 2 makes the §3 DDL the source of truth and `alembic/versions/0001_initial.py` its only
executable form. Rather than hand-maintaining a second copy of the expected object list here, this test
parses §3 out of the design document and compares it with what is actually in the database — so the
test fails if the migration, the document, or the database drift apart, whichever moved.

Run: `docker compose up -d postgres && uv run regthreads db upgrade && uv run pytest -m integration`
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from sqlalchemy import Engine, text

pytestmark = pytest.mark.integration

_ENUM_RE = re.compile(r"CREATE TYPE\s+(\w+)\s+AS ENUM\s*\((.*?)\);", re.DOTALL)
_TABLE_RE = re.compile(r"CREATE TABLE\s+(\w+)\s*\(", re.IGNORECASE)
_INDEX_RE = re.compile(r"CREATE (?:UNIQUE )?INDEX\s+(\w+)\s+ON", re.IGNORECASE)


def _spec_sql(repo_root: Path) -> str:
    """The §3.1 + §3.2 fenced SQL blocks, concatenated."""
    lines = (repo_root / "docs" / "SYSTEM_DESIGN.md").read_text().splitlines()
    start = next(i for i, line in enumerate(lines) if line.startswith("### 3.1"))
    end = next(i for i, line in enumerate(lines) if line.startswith("### 3.3"))
    out: list[str] = []
    inside = False
    for line in lines[start:end]:
        if line.strip().startswith("```sql"):
            inside = True
            continue
        if inside and line.strip() == "```":
            inside = False
            continue
        if inside:
            out.append(line)
    return "\n".join(out)


@pytest.fixture(scope="module")
def spec_sql(repo_root: Path) -> str:
    sql = _spec_sql(repo_root)
    assert "CREATE TABLE events" in sql, "failed to extract §3 from the design document"
    return sql


def test_every_spec_table_exists(db_engine: Engine, spec_sql: str) -> None:
    expected = set(_TABLE_RE.findall(spec_sql))
    with db_engine.connect() as conn:
        actual = {r[0] for r in conn.execute(text("select tablename from pg_tables where schemaname='public'"))}
    assert expected <= actual, f"missing tables: {sorted(expected - actual)}"


def test_no_unexpected_tables(db_engine: Engine, spec_sql: str) -> None:
    """Only §3's tables plus Alembic's bookkeeping table may exist."""
    expected = set(_TABLE_RE.findall(spec_sql)) | {"alembic_version"}
    with db_engine.connect() as conn:
        actual = {r[0] for r in conn.execute(text("select tablename from pg_tables where schemaname='public'"))}
    assert actual <= expected, f"unexpected tables: {sorted(actual - expected)}"


#: The one documented departure from §3.1 (ADR 0001, migration 0002): labels appended to an enum.
DOCUMENTED_ENUM_ADDITIONS = {"alert_kind": ["merge_refused"]}


def test_enum_types_have_exactly_the_spec_labels(db_engine: Engine, spec_sql: str) -> None:
    expected = {
        name: [v.strip().strip("'") for v in values.replace("\n", " ").split(",")]
        for name, values in _ENUM_RE.findall(spec_sql)
    }
    assert len(expected) == 15, f"parsed {len(expected)} enums from §3.1, expected 15"
    with db_engine.connect() as conn:
        rows = conn.execute(
            text(
                "select t.typname, array_agg(e.enumlabel order by e.enumsortorder) "
                "from pg_type t join pg_enum e on e.enumtypid = t.oid "
                "where t.typtype = 'e' group by t.typname"
            )
        )
        actual = {r[0]: list(r[1]) for r in rows}
    for name, labels in expected.items():
        assert name in actual, f"enum type {name} is missing"
        wanted = labels + DOCUMENTED_ENUM_ADDITIONS.get(name, [])
        assert actual[name] == wanted, f"enum {name}: expected {wanted}, got {actual[name]}"


def test_every_spec_index_exists(db_engine: Engine, spec_sql: str) -> None:
    expected = set(_INDEX_RE.findall(spec_sql))
    assert len(expected) >= 25, f"parsed only {len(expected)} indexes from §3.2"
    with db_engine.connect() as conn:
        actual = {r[0] for r in conn.execute(text("select indexname from pg_indexes where schemaname='public'"))}
    assert expected <= actual, f"missing indexes: {sorted(expected - actual)}"


def test_events_search_tsv_is_a_stored_generated_column(db_engine: Engine) -> None:
    """§3.2 computes the search vector in the database, so no application code can forget to."""
    with db_engine.connect() as conn:
        row = conn.execute(
            text(
                "select is_generated, generation_expression from information_schema.columns "
                "where table_name='events' and column_name='search_tsv'"
            )
        ).one()
    assert row[0] == "ALWAYS"
    assert "to_tsvector" in row[1]


def test_pgvector_and_pg_trgm_are_installed(db_engine: Engine) -> None:
    with db_engine.connect() as conn:
        exts = {r[0] for r in conn.execute(text("select extname from pg_extension"))}
    assert {"vector", "pg_trgm"} <= exts


def test_event_embeddings_vector_has_384_dimensions(db_engine: Engine) -> None:
    """Appendix A V13: the column width must match the embedding model's output."""
    with db_engine.connect() as conn:
        fmt = conn.execute(
            text(
                "select format_type(a.atttypid, a.atttypmod) from pg_attribute a "
                "join pg_class c on c.oid = a.attrelid "
                "where c.relname = 'event_embeddings' and a.attname = 'embedding'"
            )
        ).scalar_one()
    assert fmt == "vector(384)"
