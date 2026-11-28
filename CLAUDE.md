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
uv run regthreads eval run --stage final      # gold-set accuracy; says so plainly if the gold set is empty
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

**Phase 2 — NPCI, OCR, relevance, LLM extraction** (§12). Built and tested **offline only**: no site was fetched,
no model was called, Tesseract is not installed here. Phase 1's live Definition of Done is also still unmet.

Built, with tests (`decision.md` D-090 … D-122):

- Phase 1 (RBI + SEBI fetch, parse, rules, citations, `/api/v1`, scheduler, feature switches): see D-090 … D-112
- `fetch/adapters/npci.py` for all seven NPCI keys, on **synthetic** listings only; every NPCI source stays
  `enabled: false` (V7 = FAIL); a 401/403 on a document is `restricted`, never a breaker failure
- `parse/ocr.py`: injectable engine, 300 dpi, 30-page cap, `native|ocr|mixed`, a missing Tesseract is a note in
  `parse_error` and native text is kept
- relevance wired: SEBI gate, editorial gate, the 0.25–0.55 band, `needs_llm`, `is_digest_eligible`, `relevance_gate` switch
- `extract/llm/{schemas,prompts,budget,merge,runner}.py`: the §5.6 policy table, budget (IST day/month, one
  `budget` alert per day via `db/repo/alerts.py`), repair retry, every call in `llm_calls`; `extract llm --dry-run`
- `eval/{gold,metrics}.py`, `scripts/label_gold.py`, `regthreads eval run --stage rules|llm|final`
- `pipeline.tick` = parse → rules → llm → citations; switches `ocr`, `llm_extraction`, `relevance_gate`
- SEBI `pdf_url` captured from the landing page (selector unverified)

**Not done / still unverified:**

- **No real model has been called.** `LLM_MODEL` is empty, so the stage skips itself; the prompt, schema and
  merge are exercised only with a mocked caller. `llm probe` (V12/V16) is still owner-gated.
- **`tests/gold/gold_v1.jsonl` is empty on purpose** — a person must label it (`tests/gold/README.md`);
  `eval run` says so and exits 1. The harness is tested on a synthetic file.
- OCR has never run for real; NPCI has never been seen (V7); V5/V6 (RBI/SEBI landing pages) are open.
- Light extraction (§5.8) and thread summaries (§5.7) have schemas and prompts but no caller (Phases 3-4).
- Phase 1 leftovers: index pagination, `alerts` for circuit-open/parse failure, other `/api/v1` endpoints.

Blocked on the owner: `CONTACT_EMAIL`; Vertex/AI-Studio credentials and `LLM_MODEL` (V12/V16); the BSE ruling (V8);
a person to label the gold set.

First live steps, in order: `sources sync` → `sources probe rbi_notifications` → `fetch rbi_notifications` →
`pipeline tick` → `llm probe` → set `LLM_MODEL` → `extract llm --limit 5 --dry-run` → `extract llm --limit 5`.
