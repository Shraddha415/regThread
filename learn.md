# learn.md — what to learn to understand RegThreads

A reading list for the owner of this repository. It is ordered by **when you will first need it**, not by
importance. Each entry says why RegThreads uses the thing, the smallest useful thing to learn about it,
and where it lives in the code.

You do not need all of this before Phase 0. The "Tier" headings tell you when each block starts to matter.

---

## 0. The system in one page (read this first, 10 minutes)

RegThreads answers one question for one person: *"What changed in Indian payments/lending regulation,
does it apply to us, and by when?"*

Seven stages run in order, each idempotent (safe to re-run), each a pure function of database state:

```
fetch → parse → extract-rules → extract-llm → embed → link → thread → (digest / health)
```

1. **fetch** — poll RBI / SEBI / NPCI / BSE / news / Reddit. Store the bytes and a stub row.
2. **parse** — bytes → text. PDF via PyMuPDF; scanned PDF via OCR; HTML via trafilatura.
3. **extract-rules** — deterministic regex: reference numbers, dates, addressees, keywords.
4. **extract-llm** — an LLM fills only what the rules could not, and writes the summary.
5. **embed** — a local 384-dimension vector per event, for similarity.
6. **link** — typed, confidence-scored edges between events ("this amends that").
7. **thread** — group linked events into one story with a current effective date.

Two ideas carry most of the design:

- **Rules first, LLM second.** Anything a regex can do deterministically is never delegated to a model.
  The LLM is a gap-filler with a hard spending cap, not the engine. This is why accuracy is measurable
  and cost is bounded.
- **Everything is one Postgres database.** Relational rows, full-text search, vector similarity and the
  link graph all live in PostgreSQL. No Elasticsearch, no vector database, no graph database.

---

## Tier 1 — Needed to read any file in this repo

### Python 3.12 with modern typing
Every module is fully type-annotated and `mypy` runs in CI.
- Learn: `X | None` instead of `Optional[X]`, built-in generics (`list[str]`, not `List[str]`),
  `typing.Protocol` (the adapter contract in §4.1 is a Protocol, not a base class), `Enum`,
  `dataclass` vs Pydantic model.
- Why a Protocol: adapters are plugged in by *shape*, so a new source needs no inheritance.

### Pydantic v2
The validation layer everywhere: settings, YAML config, API bodies, and the LLM's JSON output.
- Learn: `BaseModel`, field types and defaults, `@field_validator`, `model_json_schema()`,
  `model_validate()`, and that **v2 is not v1** (most blog posts you will find are v1).
- Where: `settings.py`, `config_loader.py`, `extract/llm/schemas.py`, `api/schemas.py`.
- Key idea used here: the Pydantic model *generates* the JSON schema sent to the LLM, so the contract
  cannot drift between what we ask for and what we validate.

### uv
The package manager. Replaces pip + venv + pip-tools.
- Learn: `uv sync`, `uv add`, `uv run <cmd>`, and that `uv.lock` is the reproducibility guarantee.
- You never activate a virtualenv; you prefix commands with `uv run`.

### pytest
- Learn: test functions, `assert`, fixtures, `@pytest.mark.parametrize` (the regex grammars in §5.1 are
  tested with parameter tables), `conftest.py`, and marks (`-m live` for the opt-in network tests).

---

## Tier 2 — The data layer (Phase 0, the migration and models)

### PostgreSQL 16, beyond `SELECT`
This project leans on Postgres features that a typical CRUD app never touches.
- **`ENUM` types** — `change_type`, `doc_kind` etc. are database enums, not strings.
- **Array columns** — `applies_to text[]`, queried with GIN indexes and the `&&` / `@>` operators.
- **`jsonb`** — per-field extraction provenance and adapter config.
- **Full-text search** — `tsvector`, `to_tsvector`, `setweight`, `ts_rank_cd`, GIN indexes. The
  `events.search_tsv` column is *generated* (computed by the database on write).
- **Partial indexes** — `CREATE INDEX ... WHERE condition`, used to keep the work-queue indexes tiny.
- **`gen_random_uuid()`**, `timestamptz` vs `date`, and why every timestamp is stored in UTC.
- **Recursive CTEs** — `WITH RECURSIVE`, for walking the link graph.

### pgvector
- Learn: the `vector(384)` column type, cosine distance (`<=>`), and what an **HNSW** index is
  (approximate nearest-neighbour: fast, not exact — tune `ef_search` if recall matters).

### pg_trgm
- Trigram similarity for fuzzy matching of reference numbers. Learn `gin_trgm_ops` and `%`.

### SQLAlchemy 2.0 (ORM) and Alembic (migrations)
- Learn: the **2.0 style** — `Mapped[str]`, `mapped_column()`, `select()` + `session.execute()`.
  1.x tutorials (`Column`, `query()`) are the wrong API.
- Alembic: `upgrade`/`downgrade`, `op.execute()` for raw DDL, and `alembic upgrade head`.
- **Rule in this repo:** the DDL in §3 is the source of truth; the ORM models only mirror it. And all
  SQL lives under `db/repo/` — nothing else in the codebase builds a query.

---

## Tier 3 — Fetching and parsing (Phase 0 PoliteClient, Phase 1–2 adapters)

### HTTP done politely
- **httpx** — the modern `requests`. Learn `Client`, timeouts, `follow_redirects`, and
  `MockTransport` (how every adapter is tested without a network).
- **Conditional GET** — `ETag` / `If-None-Match`, `Last-Modified` / `If-Modified-Since`, and HTTP 304.
  This is how the crawler stays cheap and polite.
- **robots.txt** — `urllib.robotparser`. Not optional here; §NFR-4 makes it a requirement.
- **tenacity** — declarative retries with exponential backoff.
- **Circuit breaker** — the pattern of "5 failures in a row → stop calling this source for 6 hours".

### Document extraction
- **feedparser** — tolerant RSS/Atom parsing. Real feeds are malformed; this is why we do not use an
  XML parser directly.
- **BeautifulSoup4 + CSS selectors** — enough to read `a[href*="..."]`.
- **trafilatura** — strips navigation and ads from a news page to get the article body.
- **PyMuPDF (`fitz`)** — open a PDF, iterate pages, `page.get_text()`. Note: **AGPL licensed**.
- **OCR** — tesseract + pytesseract. Concept to learn: a "text" PDF and a "scanned image" PDF look
  identical to a human; the rule here is per page — under 200 characters of native text means render the
  page at 300 dpi and OCR it.

---

## Tier 4 — Extraction (Phase 1–2, the heart of the project)

### Regular expressions, seriously
§5.1 is a set of grammars for real Indian regulator reference numbers
(`DOR.LRG.REC.18/03.10.001/2025-26`). You will spend real time here.
- Learn: named groups `(?P<x>...)`, non-capturing groups, `re.VERBOSE` (multi-line commented regexes),
  word boundaries `\b`, and greedy vs lazy matching.
- Learn the habit more than the syntax: **every pattern ships with a table of positive and negative test
  cases**, because a regex that silently over-matches corrupts identity for every document after it.

### Working with an LLM as a component, not a chatbot
- **Structured output** — you send a JSON Schema and get back JSON that validates against it. Learn the
  difference between *native* schema enforcement (the provider constrains decoding) and *prompt* mode
  (the schema is described in the prompt and you hope). This codebase supports both and **always**
  validates with Pydantic regardless, because native enforcement is an optimisation, never a guarantee.
- **LiteLLM** — one function, `completion()`, that speaks to any provider. The model is a config string
  like `vertex_ai/<model>`. Learn: `completion()`, `completion_cost()`, `num_retries`, `fallbacks`.
  The point of it here: the owner has Google Cloud credentials rather than an Anthropic key, and
  changing provider must be a `.env` edit, not a code change.
- **Prompt caching** — mark the unchanging system prompt so the provider bills it once. Learn what
  `cache_control: ephemeral` means and that it is best-effort.
- **Tokens and cost** — input vs output tokens, price per million tokens, and why a budget must be
  *estimated before* the call and *recorded after* it.
- **Temperature 0** — for extraction you want the most likely answer every time, not creativity.

### Google Vertex AI (just enough)
- What a **service account** and its JSON key are; the `Vertex AI User` IAM role.
- **Model Garden**: on Vertex, a third-party model must be explicitly *enabled* for your project, and
  each model is served only in certain **regions**. A model id that works in one region 404s in another.
- `GOOGLE_APPLICATION_CREDENTIALS` — the environment variable Google's libraries read to find the key.
  In this codebase **only LiteLLM ever reads it**; application code must not.

---

## Tier 5 — Linking, threads and search (Phase 3)

- **Graph basics without a graph database** — nodes are events, edges are rows in `event_links`.
  Threads are **connected components** over the subset of edges that are "strong". Learn: connected
  components, and why union-find (disjoint-set) is the natural algorithm.
- **Embeddings** — text → a 384-dimension vector; similar text gives nearby vectors. Learn **cosine
  similarity** and why a threshold (0.8-ish) is a tuning knob, not a truth.
- **fastembed** — runs the `BAAI/bge-small-en-v1.5` model locally via ONNX, so there is no second vendor
  and no per-call cost. Note it **downloads the model on first use** (~130 MB).
- **Hybrid search and RRF** — keyword search and vector search return different rankings; Reciprocal
  Rank Fusion merges two ranked lists with `score = Σ 1/(k + rank)`. Small formula, big effect.

---

## Tier 6 — Serving (Phase 1 onward)

- **FastAPI** — path operations, dependency injection (`Depends`), Pydantic response models, `TestClient`.
- **Jinja2** — server-side templates; `{% for %}`, `{{ value }}`, filters, template inheritance.
- **HTMX** — the reason there is no React here. Learn four attributes: `hx-get`, `hx-target`, `hx-swap`,
  `hx-trigger`. The server returns HTML fragments; the browser swaps them in.
- **Cursor pagination** — why `LIMIT/OFFSET` breaks on live data and how an opaque
  `(published_at, id)` cursor fixes it.
- **Atom feeds** — the output format of `/feed.xml`, built with `feedgen`.

---

## Tier 7 — Operations (Phases 0 and 5)

- **Docker and Compose** — images vs containers, volumes (named vs bind mounts), service networking (the
  API reaches the database at the hostname `postgres`, not `localhost`), healthchecks, and mounting a
  secret read-only.
- **APScheduler** — cron-style triggers in-process. Learn `coalesce=True` (collapse missed runs instead
  of stampeding) and `max_instances=1` (never overlap a job with itself).
- **structlog** — logs as JSON objects with bound context (`run_id`, `event_id`) instead of formatted
  strings, so runs can be traced across stages.
- **Timezones** — the single most common source of bugs in this codebase. Learn `zoneinfo`,
  `ZoneInfo("Asia/Kolkata")`, aware vs naive datetimes, and the project rule: **store UTC, render IST,
  parse undated source strings as IST**.
- **ruff** and **mypy** — the linter and type checker that gate every commit.

---

## Tier 8 — The domain (skim now, return often)

Technology is the easy half. Understanding the documents matters more.

- **Who regulates what.**
  - **RBI** — banks, NBFCs, payment systems, PPIs, payment aggregators, digital lending. The centre of
    gravity for this project.
  - **NPCI** — not a regulator but the operator of UPI, RuPay, IMPS, NACH, AePS, NETC. Issues
    *operating circulars* to its members, which are usually how an RBI rule actually gets implemented.
  - **SEBI** — securities markets. Mostly out of scope, ingested because a few items touch fintech
    intermediaries.
  - **BSE** — a stock exchange; its corporate-announcement filings are how a listed fintech publicly
    responds to a regulatory change.
- **Document types, in descending authority.** Act → Regulation → **Master Direction** (the consolidated
  standing rulebook for a topic) → **Master Circular** (a yearly consolidation) → **Circular /
  Notification** (a change) → **Press Release** → FAQ. A circular typically *amends* a master direction.
- **Reference numbers.** Every document carries at least one, often two: a top-level `RBI/2025-26/28`
  and a departmental `DOR.LRG.REC.18/03.10.001/2025-26`. These are the primary keys of the regulatory
  world and the reason §5.1 exists.
- **The Indian financial year** — 1 April to 31 March, written `2025-26`. It appears inside almost every
  reference number.
- **"Meant For"** — the addressee block that says which kinds of entity a circular binds. Mapping that
  free text to codes (`PA`, `NBFC`, `PPI_ISSUER`, `TPAP`) is what `applies_to` does, and it is the field
  the user actually cares about.
- **Vocabulary worth knowing before reading a circular:** PA (payment aggregator), PPI (prepaid payment
  instrument), TPAP (third-party app provider, e.g. a UPI app), PSP bank, LSP (lending service
  provider), FLDG/DLG (default loss guarantee), KFS (key facts statement), AA (account aggregator),
  MDR, tokenisation, e-mandate, scale-based regulation.

Best way to learn this tier: open one recent RBI circular PDF and one NPCI operating circular and read
them end to end. Half an hour there is worth a week of documentation.

---

## Suggested order

| When | Learn | Rough time |
|---|---|---|
| Before Phase 0 | Tier 1 entirely; Tier 2 Postgres enums/arrays/jsonb; Docker Compose basics | a weekend |
| During Phase 0 | SQLAlchemy 2.0 + Alembic; httpx + conditional GET + robots.txt; LiteLLM basics; Vertex service accounts | a weekend |
| Before Phase 1 | Regex in depth; feedparser; BeautifulSoup selectors; PyMuPDF; Tier 8 domain | a week, in evenings |
| Before Phase 2 | Structured output and JSON Schema; tokens and cost; OCR | a few evenings |
| Before Phase 3 | Embeddings and cosine similarity; connected components; RRF | a few evenings |
| Before Phase 4 | FastAPI + Jinja2 + HTMX; Atom | a weekend |

## If you only learn five things

1. Pydantic v2 — it is the spine of the whole codebase.
2. Postgres arrays, `jsonb` and full-text search — the data model is unusable without them.
3. Aware datetimes and `zoneinfo` — UTC in, IST out.
4. Structured LLM output and why it is still validated afterwards.
5. How an RBI circular is actually laid out — reference number, addressee block, effective date.
