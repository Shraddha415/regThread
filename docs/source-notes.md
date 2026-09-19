# Source notes

Living record of what the probe and manual checks actually found, per `CLAUDE.md`: *"Anything marked
**VERIFY** … is confirmed with `uv run regthreads sources probe <key>` (or the docs links in Appendix A)
and recorded here before it is hardcoded."*

Each entry states the date checked, the method, the outcome (**PASS** / **FAIL** / **UNKNOWN** /
**BLOCKED**) and the value that was adopted. An entry with no recorded outcome means the item is still
unresolved and must not be hardcoded.

---

## Appendix A — VERIFY register status

| # | Item | Status | Checked | Note |
|---|---|---|---|---|
| V1  | RBI notifications RSS URL | — | | |
| V2  | RBI press releases RSS URL | — | | |
| V3  | RBI circular index: selector, pagination, "Meant For" | — | | |
| V4  | RBI drafts page path | — | | |
| V5  | RBI landing → PDF selectors (both site generations) | — | | |
| V6  | SEBI feed paths → doc_kind; body selector | — | | |
| V7  | NPCI per-product page URLs, item selector, year tabs | — | | |
| V8  | BSE Terms of Use; endpoint, fields, attachment base | — | | needs an owner decision (A-4) |
| V9  | Watchlist scrip codes (esp. Groww, Pine Labs) | — | | |
| V10 | Editorial feed URLs | — | | |
| V11 | Reddit search `.rss` params, UA, rate limits | — | | |
| V12 | LiteLLM capabilities and Vertex model ids | — | | needs `llm probe` + credentials |
| V13 | fastembed model name and dimension (384) | — | | |
| V14 | pgvector Docker image tag for PostgreSQL 16 | **PASS** | 2026-09-19 | see below |
| V15 | RBI holiday list for `config/holidays.yaml` | — | | Phase 5 |
| V16 | Vertex: model enabled in Model Garden, region, quota | — | | needs GCP console + credentials |

---

## V14 — pgvector image tag for PostgreSQL 16 — PASS

- **Checked** 2026-09-19 via the Docker Hub tag API:
  `https://hub.docker.com/v2/repositories/pgvector/pgvector/tags?page_size=100&name=pg16` (32 tags).
- **Adopted:** `pgvector/pgvector:0.8.6-pg16-bookworm` — newest pgvector (0.8.6, published 2026-08-13)
  on PostgreSQL 16, Debian bookworm.
- **Why pinned to the full triple** rather than the floating `pg16` tag: a silent pgvector major bump
  would change index behaviour under a running database. `trixie` variants exist for the same version;
  bookworm is chosen to match the `python:3.12-slim` base used by the app image.
- **Used in:** `.github/workflows/ci.yml`, `docker-compose.yml`.

---

## §3 DDL — executes as written on PostgreSQL 16 + pgvector — PASS

- **Checked** 2026-09-19 by running the §3.1 and §3.2 SQL blocks, extracted verbatim from
  `docs/SYSTEM_DESIGN.md`, against `pgvector/pgvector:0.8.6-pg16-bookworm`
  (PostgreSQL 16.15, pgvector 0.8.6, pg_trgm 1.6).
- **Result:** 21 tables, 15 enum types, 59 indexes, no errors and no warnings. Specifically confirmed:
  - the forward-reference order works — `threads.root_event_id` is added by `ALTER TABLE` after
    `events` exists, and `events.thread_id` references `threads`, which is already created;
  - `events.search_tsv` is accepted as a `GENERATED ALWAYS AS (…) STORED` column, i.e. every function
    in that expression (`to_tsvector(regconfig, text)`, `setweight`, `coalesce`, `||`) is IMMUTABLE;
  - `events_ref_trgm … USING gin (reference_number gin_trgm_ops)` and
    `event_embeddings_hnsw … USING hnsw (embedding vector_cosine_ops)` both build;
  - `gen_random_uuid()` is available without `pgcrypto`;
  - `event_embeddings.embedding` reports `vector(384)`, matching Appendix A V13's expected dimension
    (the model name itself is still unverified — that needs fastembed's supported-model list).
- **Round trip:** `downgrade base` → `upgrade head` reproduces the schema exactly, and a second
  `upgrade head` creates nothing new (§13.4-8).
- **One implementation note, not a DDL defect:** the DDL cannot be executed with Alembic's
  `op.execute()`, because SQLAlchemy parses `:false` inside the `effective_dates` comment as a bind
  parameter. The migration uses `exec_driver_sql` instead — see `decision.md` D-021.
