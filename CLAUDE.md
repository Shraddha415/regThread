# CLAUDE.md — RegThreads

RegThreads is an Indian fintech regulatory-change monitor (payments + lending). Pipeline: fetch RBI / NPCI / SEBI / BSE-watchlist / editorial / Reddit → normalize into one `events` schema → rules-first extraction with an LLM filling gaps → link related items into story threads → daily digest, Atom feed, searchable archive. Python 3.12, PostgreSQL 16 + pgvector, FastAPI + Jinja2/HTMX, APScheduler, LLM access through LiteLLM (provider-agnostic; first deployment = Google Vertex AI credentials, Claude Haiku 4.5 or Gemini 2.5 Flash), fastembed. Docker Compose: `postgres`, `api`, `scheduler`.

## Read first

The spec is two documents with a shared section numbering (`§N` means the same thing in both):

- `docs/SYSTEM_DESIGN.md` — **how the system works** (§2–§8): architecture and pipeline stages (§2), full Postgres DDL (§3), source adapters and `config/*.yaml` (§4), extraction rules + LLM schema/prompt/merge/budget (§5), linking and thread algorithm (§6), API contract (§7), digest/health/alerts (§8). Read the relevant section before touching that part of the code.
- `docs/BLUEPRINT.md` — **what to build and in what order**: requirements (§0), stack (§1), directory layout (§9), security (§10), evaluation (§11), phased roadmap with Definitions of Done (§12), bootstrap (§13), VERIFY register (Appendix A).
- `docs/source-notes.md` — what the probe found for every VERIFY item. Check it before touching an adapter.
- `docs/spec-findings.md` — 89 verified defects found by auditing the two documents before implementation began (contradictions, ambiguities, owner-blocked items), each with quoted evidence and a verdict. Check the relevant phase before building it.
- `decision.md` — every decision taken while building, dated, with its reasoning. `learn.md` — background reading.

If this file and either document disagree, the documents win — fix this file. If the two documents disagree, the system design wins on design, the blueprint wins on scope and sequencing; record the fix in `docs/adr/`.

## Working agreement

- Implement phases in §12 order (Phase 0 → 5, in `docs/BLUEPRINT.md`). Do not start a phase before the previous Definition of Done is met.
- Before writing code for a stage, adapter, table, endpoint or algorithm, read its section in `docs/SYSTEM_DESIGN.md` and implement it as written; cite the section (`§6.6`) in the code comment.
- Anything marked **VERIFY** in either document is confirmed with `uv run regthreads sources probe <key>` (or the docs links in Appendix A) and recorded in `docs/source-notes.md` before it is hardcoded. Never guess URLs, CSS selectors, JSON field names, scrip codes, model ids or prices.
- Follow the §13.4 invariants (summarized below). If a task seems to require breaking one, stop and propose an ADR in `docs/adr/` instead.
- Every regex/rule change ships with table-driven tests in `tests/unit/`. Every new adapter ships with fixtures in `tests/fixtures/<source_key>/`.
- Only `extract/llm/client.py`, `extract/llm/caps.py` and the optional batch backends in `extract/llm/batch.py` may import `litellm` or any provider SDK (§13.4-7); `budget.py` gets model prices through `caps.py`, never by importing litellm itself. Application code may declare and validate the *presence* of `VERTEXAI_PROJECT`/`VERTEXAI_LOCATION` in `settings.py`, but must never open the service-account key file, never hold `GOOGLE_APPLICATION_CREDENTIALS` as a setting, and never pass `vertex_project`/`vertex_location`/`vertex_credentials` into `completion()` — LiteLLM reads all of that from the environment itself (§5.6). Request JSON-schema output where the provider supports it and validate with Pydantic always (§5.6).
- Run `uv run ruff check . && uv run mypy src && uv run pytest -q` before declaring any task done.
- Keep commits small and phase-scoped. Message format: `P<phase> §<section>: <what>`.

## Invariants (full text in §13.4)

1. All SQL lives in `db/repo/*`; services and adapters never build SQL.
2. Adapters do no I/O except through `PoliteClient`; they never call the LLM, parse PDFs or write to the DB.
3. `extraction_status='reviewed'` rows are read-only to extraction stages.
4. Identity fields (`reference_number`, `reference_aliases`, `dedup_key`, `content_hash`) are set only by rules/driver, never from LLM output.
5. Retention is enforced in `parse/runner.py`: `excerpt` sources never persist bodies or `storage_path`.
6. Threads root only on fact sources; non-fact events, `similar` edges and master-document `supersedes` edges never merge threads.
7. Every *pipeline* LLM call passes `budget.check()`, is logged in `llm_calls`, and goes through LiteLLM in `extract/llm/client.py`. `litellm` and provider SDKs are importable only in `extract/llm/{client,caps,batch}.py`. (`regthreads llm probe` is a diagnostic: it is not budgeted and writes no `llm_calls` row — see `decision.md`.)
8. Every pipeline stage is idempotent — running it twice creates no new rows.
9. No network in `tests/unit`; live checks are opt-in under `tests/e2e` with `-m live`.
10. Timestamps are stored UTC and rendered IST; source dates are parsed as `Asia/Kolkata`.
11. VERIFY markers are resolved by the probe **or by the source linked in Appendix A** — never by assumption — and the outcome is recorded in `docs/source-notes.md` before the value is hardcoded. Six rows need a human rather than the probe: V8 (BSE Terms of Use), V9 (scrip codes), V12/V16 (`llm probe` + the GCP console), V14 (Docker Hub) and V15 (RBI holidays).

## Common commands

```bash
uv sync --all-extras                          # install
docker compose up -d postgres                 # database
uv run regthreads db upgrade                  # alembic upgrade head
uv run regthreads sources sync                # config/*.yaml → DB
uv run regthreads sources probe --all         # resolve VERIFY items, save fixtures
uv run regthreads llm probe [--model X]       # one structured call via LiteLLM: auth, JSON mode, cost source, region
uv run regthreads fetch <source_key>          # one source, one run
uv run regthreads parse                       # raw documents → text (retention applied here)
uv run regthreads extract rules               # §5.1–§5.5 rules over pending events
uv run regthreads pipeline tick               # parse → rules → citations (llm → embed → link → thread follow)
uv run regthreads link resolve-pending        # retry unresolved citations (§6.2)
uv run regthreads features list|enable|disable <key>   # per-stage on/off switches (features.py)
uv run regthreads extract llm --limit 5 --dry-run   # show prompt + estimated cost, no call
uv run regthreads threads rebuild             # recompute threads from strong edges
uv run regthreads digest --dry-run            # print today's digest Markdown
uv run regthreads eval run                    # gold-set accuracy (§11.2)
uv run regthreads serve                       # API + UI on :8000
uv run python scripts/dev_seed.py             # illustrative documents for UI work (--clear removes them)
uv run pytest -q                              # unit + integration (needs postgres)
uv run pytest -m live                         # opt-in network tests
```

## Repo map (full tree in §9)

```
config/            sources.yaml, watchlist.yaml, entity_types.yaml, keywords.yaml, linking.yaml, holidays.yaml
alembic/versions/  0001_initial.py — the §3 DDL (SYSTEM_DESIGN) is the source of truth; db/models.py mirrors it
src/regthreads/
  settings.py      pydantic-settings; nothing else reads os.environ
  fetch/           http.py (PoliteClient), driver.py, rss.py, adapters/{rbi,sebi,npci,bse,newsroom,editorial,reddit}.py
  parse/           html.py, pdf.py, ocr.py, language.py, runner.py (retention)
  extract/rules/   refs.py (§5.1), dates.py (§5.2), applies_to.py (§5.3), change_type.py (§5.4), relevance.py (§5.5)
  extract/llm/     client.py (litellm.completion), caps.py, schemas.py, prompts/, budget.py, merge.py (§5.6), batch.py (backends)
  embed/           fastembed BAAI/bge-small-en-v1.5 (384-d)
  link/            citations.py, pairing.py, companies.py, similarity.py, threads.py (§6)
  digest/  health/ eval/  api/  pipeline.py  scheduler.py  cli.py
tests/             unit/ integration/ e2e/ fixtures/<source_key>/ gold/gold_v1.jsonl
docs/              SYSTEM_DESIGN.md (§2–§8, design), BLUEPRINT.md (§0–§1, §9–§13, plan), source-notes.md, runbook.md, adr/
data/              raw documents (gitignored)
```

## Current phase

**Phase 1 — RBI + SEBI ingestion, parsing, rules** (§12). Built and tested **offline only**: the Phase 1
Definition of Done is *not* met, because its measurements need a live run and nothing was fetched.

Built, with tests (`decision.md` D-090 … D-112):

- `fetch/{base,driver,rss,storage,service}.py` and adapters for `rbi_notifications`, `rbi_press_releases`,
  `rbi_circular_index`, `rbi_drafts`, `sebi_rss`; breaker state persisted in `sources.config` (D-095)
- `parse/{html,pdf,language,ocr,runner}.py`; retention enforced in the runner and proved by a test (§13.4-5);
  OCR is an interface with a no-op default (Phase 2)
- `extract/rules/{refs,dates,applies_to,change_type,relevance,runner}.py`; per-field provenance in
  `extraction_meta`; `dedup_key` re-keyed to the reference form and merged on conflict (D-097)
- `link/citations.py` + `config/linking.yaml`: `cites` edges, typed edges, `pending_references`, `link resolve-pending`
- `/api/v1/events`, `/events/{id}`, `/events/{id}/text`, `/search` (full-text only) with cursor pagination
- `pipeline.py` (`tick`), `scheduler.py` (RBI/SEBI jobs + tick), CLI `fetch|parse|extract rules|pipeline tick|link resolve-pending`
- `features.py` — the owner's feature switches, state in `pipeline_state['features']`; every stage checks its own
- an integration test runs the saved listings through fetch (MockTransport) → parse → rules → citations twice
  and asserts the second run creates no rows in `events`, `raw_documents`, `event_links`, `reference_aliases`
  or `pending_references`

**Not done / still unverified (do not start Phase 2 until these are resolved):**

- Nothing was fetched live. The DoD's "last 30 days of RBI + SEBI ingested", "`reference_number` for ≥ 95 %
  of circulars" and "`applies_to` for ≥ 90 %" are measured only on the saved fixtures (20/20 and 20/22 there).
- **V5** (RBI landing page → PDF selectors) and **V6** (SEBI landing-page body selector, PDF link) are still
  open; the tests serve synthetic landing pages. `pdf_url` is not captured for SEBI.
- The circular index has no pagination (ASP.NET postback); only page 1 is read until Phase 5's backfill.
- `alerts` rows (circuit open, parse failure) wait for Phase 5's `health/alerts.py`; the events are logged.
- `/api/v1/threads`, `/digests`, `/sources`, `/stats`, the write endpoints and vector search are later phases.

Phase 0 results that still hold: `/health` 200; `db upgrade` → 21 tables / 15 enums / 59 indexes and
`downgrade base` → `upgrade head` round-trips; `sources sync` → 21 sources (16 enabled), 19 companies, 51 entity
types, idempotent; `PoliteClient` + `sources probe` + `extract/llm/{client,caps}.py` + `llm probe` built; UI pages
(`/`, `/events/{id}`, `/threads/{id}`, `/sources`) built against `scripts/dev_seed.py` data (read `DESIGN.md`
before adding a page); Appendix A V13/V14 PASS, V12 partial, V8 researched (`docs/source-notes.md`).

Blocked on the owner (unchanged from Phase 0):

- `CONTACT_EMAIL` — `sources probe --all` and every live fetch refuse to run without a real address (NFR-4)
- Vertex AI / model credentials — gates `llm probe`, V12's model half and V16, and so Phase 2's LLM stage
- the BSE Terms-of-Use ruling (A-4 / V8); `bse_announcements` ships `enabled: false`, and `fetch` refuses it by name

First live steps, in order: `sources sync` → `sources probe rbi_notifications` (resolves V5 from a landing
page) → `fetch rbi_notifications` → `pipeline tick` → open `/`.
