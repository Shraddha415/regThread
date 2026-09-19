# RegThreads — Architecture Blueprint v1

| | |
|---|---|
| **Project** | RegThreads — Indian fintech regulatory-change monitor |
| **Status** | Ready for implementation |
| **Date** | 2026-09-06 |
| **Owner** | Wasim Shaikh |
| **Audience** | Claude Code (primary), any engineer implementing v1 |
| **Companion** | `docs/SYSTEM_DESIGN.md` (§2–§8) and `CLAUDE.md` (repo root) |

**How to use this document with Claude Code.** Save it as `docs/BLUEPRINT.md`; save the companion system design as `docs/SYSTEM_DESIGN.md`; place `CLAUDE.md` at the repo root — it points Claude Code at both. This blueprint holds requirements (§0), stack (§1), directory layout (§9), security (§10), evaluation (§11), roadmap (§12), bootstrap (§13) and the VERIFY register; the system design holds §2–§8 (architecture, data model, adapters, extraction, linking, API, digest/health). Section numbers are shared, so `§N` means the same thing in both files. Implement the phases in §12 in order; each phase has a Definition of Done. Every item marked **VERIFY** is an external fact (a URL, a JSON field name, a price, an SDK parameter) that must be confirmed by the `regthreads sources probe` command or the linked docs *before* it is hardcoded — never guess these. Everything not marked VERIFY is a design decision and should be implemented as written.

---

## 0. Requirements

### 0.1 Functional requirements

| ID | Requirement |
|---|---|
| FR-1 | **Ingest.** Periodically fetch new items from every enabled source in `config/sources.yaml`. Store raw bytes (per retention policy) and extracted text. Never process identical content twice (`content_hash`) and never store the same regulatory document twice (`issuer + canonical reference_number`). |
| FR-2 | **Normalize.** Every item from every source becomes one row in `events`, in the shared schema (§3). |
| FR-3 | **Extract.** For regulator and exchange items populate: `title`, `published_at`, `doc_kind`, `reference_number`, `references_out[]`, `applies_to[]` (+confidence, +exclusions), `effective_date` (+kind, +confidence, +phased list), `change_type` (+confidence), `summary` (≤3 sentences), `key_changes` (≤5 bullets), `verticals[]`, `relevance_score`. Rules run first; the LLM fills gaps and writes the summary. Per-field provenance is recorded. |
| FR-4 | **Relevance gate.** Tag every event `payments`, `lending`, and/or `other`. `other` is stored and searchable but excluded from the digest by default. |
| FR-5 | **Link.** Create typed, confidence-scored edges between events: citations, supersession, amendment/extension/withdrawal/clarification, same-issuer announcement pairing, implementation (NPCI→RBI), company response, editorial coverage, community discussion, embedding similarity. |
| FR-6 | **Thread.** Group events into story threads from edges. A thread has a root (always a regulator/exchange event), member roles, a current effective date that extensions can move, and an LLM-written summary regenerated when membership changes. |
| FR-7 | **Digest.** Every day at 08:00 IST render the last 24 h (plus "effective in the next 30 days") grouped by thread as Markdown + HTML; deliver by email and/or Telegram; publish the same content as an Atom feed. |
| FR-8 | **Archive UI.** List/filter/search events (issuer, vertical, change type, applies-to, date, free text); event detail with raw-text link and links; thread timeline page; source-health page; digest archive. |
| FR-9 | **Review.** An authenticated endpoint corrects extracted fields; each correction is logged and can be promoted to the gold set. |
| FR-10 | **Health.** Per-source staleness detection against expected cadence; fetch-error and parse-failure alerts; LLM spend tracking with a hard daily cap that degrades to rules-only extraction. |
| FR-11 | **Backfill.** Ingest the previous 12 months from archive pages using the Message Batches API; produce a thread backtest report. |
| FR-12 | **Eval.** Compute field accuracy against a hand-labeled gold set from the CLI. |

### 0.2 Non-functional requirements

| ID | Requirement |
|---|---|
| NFR-1 | **Freshness.** A new RBI or NPCI circular exists as an event with rules-extracted fields within 6 h of publication; target ≤ 1 h during 08:00–22:00 IST. |
| NFR-2 | **Scale (design point).** ≤ 50 regulator items/day across RBI+SEBI+NPCI; ≤ 500 raw exchange announcements/day before watchlist filtering (≈10 after); ≤ 200 editorial/community items/day; 12-month backfill ≈ 5,000 events. Postgres on a laptop handles 100× this. |
| NFR-3 | **Cost.** Data: $0. LLM: ≤ $10/month steady state (configurable hard cap enforced in-app regardless of provider), ≤ $20 one-time backfill (sequential; ~half that if a provider batch backend is used). Hosting: an existing machine or a free-tier VM. |
| NFR-4 | **Politeness and legality.** robots.txt honored per domain; ≥ 5 s between requests to the same domain; conditional GET (ETag/Last-Modified); descriptive User-Agent with contact address; per-source retention policy; no paywalled full text stored; editorial and community bodies are never persisted beyond a 300-character excerpt. |
| NFR-5 | **Reliability.** Every pipeline stage is idempotent and resumable. A crash mid-run leaves the DB consistent. One failing source never blocks another. |
| NFR-6 | **Observability.** Structured JSON logs; `fetch_runs` and `llm_calls` tables; `/health` endpoint; per-source health page. |
| NFR-7 | **Security/privacy.** Single user. Writes require an API key. No personal data stored (Reddit usernames dropped). |
| NFR-8 | **Testability.** Every adapter and extractor is testable offline from recorded fixtures. Unit tests make no network calls. |

### 0.3 Constraints

- Solo developer, Python-first, working evenings/weekends → simplicity beats elegance; one repo, one Compose file, no Kubernetes.
- Sources are hostile or fragile: JavaScript-heavy exchange sites, PDF-only NPCI circulars, two generations of the RBI website, periodic redesigns. Adapters must be isolated so one breaking changes nothing else.
- Zero-cost data means unofficial endpoints in places (BSE). These are treated as scrapers with expected breakage, not as APIs.

### 0.4 Assumptions

```
ASSUMPTION [A-1]: The primary user is one person at a fintech asking "what changed, does it apply to us, by when." Single-user; no tenancy, no roles.
ASSUMPTION [A-2]: Verticals are payments and lending. Relevance keywords are tuned for these. SEBI is ingested fully but its items default to `other` unless they touch fintech intermediaries (payment aggregators for securities, UPI/ASBA block mechanisms, online bond platforms, KYC/KRA, account aggregators, algo/API trading).
ASSUMPTION [A-3]: RBI's legacy RSS URLs (rbi.org.in) may have moved after the 2024–25 redesign (website.rbi.org.in). Feed URLs are config, not code; the HTML "Index to RBI Circulars" page is the fallback discovery path.
ASSUMPTION [A-4]: The BSE announcements JSON endpoint is unofficial. It is used only for a fixed watchlist, at low frequency, for personal use, behind an interface, with a circuit breaker. Its Terms of Use are checked in Phase 0 (VERIFY) and the adapter is disabled if they forbid this use.
ASSUMPTION [A-5]: English only. Hindi documents are dropped by URL pattern and language detection.
ASSUMPTION [A-6]: LLM access is provider-agnostic through LiteLLM: the model is a config string (`<provider>/<model>`) and no provider SDK is imported. The first deployment uses the owner's Google Cloud credentials (Vertex AI, service-account JSON) with Claude Haiku 4.5 on Vertex if it is enabled in the project's Model Garden and served in the chosen region, otherwise Gemini 2.5 Flash; the gold-set eval decides. JSON is requested in schema mode where the provider supports it and always validated with Pydantic. Backfill runs through sequential throttled calls by default; provider batch APIs are an optional optimization. Embeddings are computed locally with an ONNX model — no second vendor.
ASSUMPTION [A-7]: Deployment is Docker Compose on one Linux host. Postgres data lives in a named volume; raw files in a bind-mounted `data/` directory.
ASSUMPTION [A-8]: All timestamps are stored UTC. Source dates without timezone are interpreted as Asia/Kolkata. The digest runs at 08:00 IST.
ASSUMPTION [A-9]: Threads may only be rooted on regulator or exchange events. Editorial and community items attach as leaves and can never create or merge threads.
```

### 0.5 Out of scope for v1

MCA, NSE, IRDAI, X/Twitter, LinkedIn, multi-user auth, mobile app, non-English content, sub-15-minute latency, storing editorial full text, automatic PDF diffing of Master Directions (v2 candidate).

---

## 1. Technology stack

| Layer | Choice | Rationale (specific to RegThreads) | Rejected alternative |
|---|---|---|---|
| Language/runtime | **Python 3.12** | Best ecosystem for every hard part of this project: `feedparser`, PyMuPDF, tesseract bindings, ONNX embeddings, LiteLLM. Owner's primary language. | Node/TypeScript (weak PDF/OCR tooling); Go (no PDF/ML ecosystem). |
| Packaging | **uv** + `pyproject.toml` + `uv.lock` | Fast, reproducible, one tool for venv/lock/run. | pip+venv (no lockfile); Poetry (slower, no advantage). |
| Database | **PostgreSQL 16** + `pgvector` + `pg_trgm` | One store for relational events, full-text search (`tsvector`), vector similarity, and the link graph (adjacency table + recursive CTE). Zero extra services. | SQLite (two writer processes — scheduler and API — plus weak FTS/vector); Neo4j (edges are trivial); Qdrant/Pinecone (extra service/cost). |
| ORM/migrations | **SQLAlchemy 2.0** + **Alembic** | Typed models, first-class migrations, `pgvector` integration via `pgvector-python`. | Django ORM (framework weight); raw SQL only (no migration story). |
| HTTP client | **httpx** (sync) + **tenacity** | HTTP/2, per-request timeouts, easy conditional GET. Sync code keeps adapters simple and debuggable at this volume. | aiohttp/async (complexity, no benefit at 50 items/day); `requests` (no HTTP/2, no built-in timeouts by default). |
| Feed parsing | **feedparser** | Tolerates the malformed RSS/Atom real feeds emit. | Hand-rolled XML. |
| HTML parsing | **BeautifulSoup4 + lxml**; **trafilatura** for article bodies | BS4 is what every scraper example uses; trafilatura is the best boilerplate remover for news pages. | selectolax (fast but obscure); readability-lxml (weaker). |
| PDF text | **PyMuPDF** (`fitz`) | Fast, robust layout-aware text, per-page rendering for OCR fallback. | pdfminer.six (slow); pypdf (poor layout). |
| OCR | **tesseract** via **pytesseract** on PyMuPDF-rendered pages (300 dpi) | Free and offline; triggered only when native text is missing. | Cloud OCR (cost, data leaves machine); ocrmypdf (heavier install). |
| LLM access | **LiteLLM** (`litellm.completion`) with the model as a config string; first target **Claude Haiku 4.5 on Google Vertex AI** (`vertex_ai/claude-haiku-4-5@…` — **VERIFY** id, Model Garden enablement and region), alternative `vertex_ai/gemini-2.5-flash`; JSON-schema `response_format` where supported + Pydantic validation always; `completion_cost()` for spend tracking; `cache_control` prompt caching where supported; optional batch backends (§5.6). Docs: https://docs.litellm.ai/docs/providers/vertex_partner , https://docs.litellm.ai/docs/providers/vertex | The owner's credentials are GCP/Vertex, not an Anthropic key. LiteLLM makes the provider a `.env` choice, gives uniform usage/cost accounting and model fallbacks, and keeps prompts/schemas model-agnostic so the gold-set eval can pick the model. | Direct `anthropic` SDK (locks to one vendor and credential type); Google Vertex SDK directly (locks to GCP); LangChain (heavy abstraction for three call sites). |
| Embeddings | **fastembed** with `BAAI/bge-small-en-v1.5` (384-d, ONNX, CPU) | Zero cost, ~130 MB model, no torch dependency, fine for a few thousand documents. | sentence-transformers (pulls ~2 GB torch); hosted embeddings (cost, second vendor). |
| Scheduler | **APScheduler 3.x** in a dedicated `scheduler` container; jobs call the same service functions as the CLI | Per-job cadence, `coalesce=True`, `max_instances=1`, visible in logs and `fetch_runs`. No broker. | Celery+Redis (infra for nothing); Airflow/Prefect (far too heavy); plain cron (no coalescing, harder to log). |
| CLI | **Typer** | Every stage is runnable and testable by hand: `regthreads fetch rbi_notifications`. | argparse (verbose). |
| API + UI | **FastAPI** + **Jinja2** templates + **HTMX**; **uvicorn** | One process serves JSON API and server-rendered pages; no JS build step; HTMX gives filter/paginate interactivity. | React SPA (build tooling for a solo v1); Streamlit (no real URLs, poor perf). |
| Search | Postgres FTS (`tsvector`, `ts_rank_cd`) + pgvector cosine, fused with Reciprocal Rank Fusion in the app | Hybrid search with no extra service. | Elasticsearch/Meilisearch (infra). |
| Digest delivery | **SMTP** (Gmail app password) + optional **Telegram Bot API**; Atom feed | Free, reliable, no accounts to manage. | SendGrid/Mailgun (accounts, limits). |
| Config | **pydantic-settings** (`.env`) + YAML registries (`config/*.yaml`) validated with Pydantic at startup | Typed, fails fast on misconfiguration. | Env vars only (unstructured lists impossible). |
| Logging | **structlog** → JSON lines | Machine-readable; correlates `run_id`/`event_id` across stages. | stdlib logging plain text. |
| Tests | **pytest**, fixtures under `tests/fixtures/`, `httpx.MockTransport` | Deterministic offline tests of every adapter and parser. | VCR.py (cassette churn on hostile sites). |
| Containers | **Docker Compose**: `postgres`, `api`, `scheduler` | Reproducible on laptop and VM. | Bare venv (drift). |
| CI | **GitHub Actions**: `ruff`, `mypy`, `pytest`, `pip-audit` | Free, catches regressions in regex grammars. | None. |

### 1.1 `pyproject.toml` dependencies (pin exact versions in `uv.lock`; the minimums below are floors — **VERIFY** latest stable at install time)

```toml
[project]
name = "regthreads"
version = "0.1.0"
requires-python = ">=3.12"
dependencies = [
  "fastapi>=0.115",
  "uvicorn[standard]>=0.30",
  "jinja2>=3.1",
  "sqlalchemy>=2.0",
  "alembic>=1.13",
  "psycopg[binary]>=3.2",
  "pgvector>=0.3",
  "pydantic>=2.8",
  "pydantic-settings>=2.4",
  "typer>=0.12",
  "httpx[http2]>=0.27",
  "tenacity>=8.5",
  "feedparser>=6.0",
  "beautifulsoup4>=4.12",
  "lxml>=5.2",
  "trafilatura>=1.12",
  "pymupdf>=1.24",
  "pytesseract>=0.3",
  "pillow>=10.4",
  "langdetect>=1.0",
  "dateparser>=1.2",
  "litellm>=1.70",            # VERIFY latest stable; needs completion(), completion_cost(), response_format json_schema, fallbacks
  "google-auth>=2.30",        # Vertex AI credentials for LiteLLM's vertex_ai route
  "google-cloud-aiplatform>=1.70",   # VERIFY: some LiteLLM versions import google.cloud.aiplatform for vertex_ai; drop if not needed
  "fastembed>=0.3",
  "apscheduler>=3.10,<4",
  "structlog>=24.4",
  "pyyaml>=6.0",
  "markdown>=3.6",
  "feedgen>=1.0",
  "python-multipart>=0.0.9",
]

[project.optional-dependencies]
dev = ["pytest>=8", "pytest-cov", "ruff", "mypy", "pip-audit", "types-PyYAML", "types-python-dateutil"]

[project.scripts]
regthreads = "regthreads.cli:app"
```

System packages in the Docker image: `tesseract-ocr`, `tesseract-ocr-eng`, `libgl1` (PyMuPDF rendering), `curl`.

---

## 2–8. System design (moved)

Sections §2–§8 live in **`docs/SYSTEM_DESIGN.md`** (shipped as `REGTHREADS_SYSTEM_DESIGN.md`). Section numbers are shared across both documents, so a `§N` reference in code or commits is unambiguous.

| § | Section | In `docs/SYSTEM_DESIGN.md` |
|---|---|---|
| 2 | System architecture — component diagram, pipeline stages and idempotency keys, component narratives, IST schedule, failure semantics | yes |
| 3 | Data model — full Postgres DDL (enums, tables, indexes), access patterns, invariants | yes |
| 4 | Source adapters — adapter contract, `PoliteClient`, per-source specs, `config/sources.yaml`, `watchlist.yaml`, `entity_types.yaml`, `keywords.yaml` | yes |
| 5 | Extraction specification — dedup identity, reference grammars, effective-date rules, applies-to, change type, relevance, LLM schema/prompt/merge/budget/batches | yes |
| 6 | Linking and threads — edge catalogue, citation resolution, pairing, company linking, similarity, thread assignment, worked example | yes |
| 7 | API contract — endpoints, pagination, auth, Atom feed, UI pages | yes |
| 8 | Digest, health and alerts — digest template and delivery, staleness and alert rules | yes |

---

## 9. Directory structure

```
regthreads/
├── pyproject.toml                 # deps (§1.1), ruff/mypy/pytest config, console script `regthreads`
├── uv.lock
├── README.md                      # 10-line quickstart; links to docs/BLUEPRINT.md
├── CLAUDE.md                      # §13.6
├── .env.example                   # §13.2
├── .gitignore                     # data/, secrets/, .env, __pycache__, .venv
├── docker-compose.yml             # services: postgres (pgvector image), api, scheduler; volumes: pgdata, ./data:/app/data, ./secrets/gcp-sa.json:/run/secrets/gcp-sa.json:ro
├── Dockerfile                     # python:3.12-slim + tesseract-ocr + libgl1; uv sync; non-root user
├── alembic.ini
├── alembic/
│   ├── env.py
│   └── versions/0001_initial.py   # exactly §3
├── config/
│   ├── sources.yaml               # §4.4
│   ├── watchlist.yaml             # §4.5
│   ├── entity_types.yaml          # §4.6
│   ├── keywords.yaml              # §4.8
│   ├── linking.yaml               # §6.1 thresholds and windows
│   └── holidays.yaml              # RBI holiday dates per year (for business-hour staleness)
├── src/regthreads/
│   ├── __init__.py
│   ├── cli.py                     # Typer app: sources {sync,probe,discover-newsrooms}, llm probe, fetch, parse, extract {rules,llm,batch-submit,batch-poll},
│   │                              #   embed, link {run,resolve-pending,report-missing}, threads {run,rebuild,backtest,split}, digest,
│   │                              #   health, eval {run,label,import}, backfill, pipeline tick, serve, scheduler
│   ├── settings.py                # pydantic-settings; validates env at import; EXTRACTION_VERSION constant
│   ├── logging.py                 # structlog JSON config; bind run_id/event_id
│   ├── db/
│   │   ├── engine.py              # engine/session factory; `with session() as s:`
│   │   ├── models.py              # SQLAlchemy 2.0 mapped classes mirroring §3 (pgvector Vector(384))
│   │   └── repo/                  # all SQL lives here; one module per aggregate
│   │       ├── events.py          # insert_stub, rekey_dedup, list_events(filters, cursor), search_hybrid
│   │       ├── raw_documents.py
│   │       ├── links.py
│   │       ├── threads.py
│   │       ├── sources.py
│   │       ├── references.py      # aliases + pending
│   │       ├── companies.py
│   │       ├── llm.py             # llm_calls, llm_batches, spend queries
│   │       ├── digests.py
│   │       ├── alerts.py
│   │       └── gold.py
│   ├── config_loader.py           # loads/validates YAML into Pydantic models; `sync_to_db()`
│   ├── fetch/
│   │   ├── base.py                # ListingItem, EventStub, SourceAdapter protocol, registry
│   │   ├── http.py                # PoliteClient (§4.2)
│   │   ├── driver.py              # generic fetch run loop (§4.1)
│   │   ├── rss.py                 # RssAdapter (used by RBI feeds, SEBI, editorial, newsroom, reddit with per-source hooks)
│   │   └── adapters/
│   │       ├── rbi.py             # RbiRssAdapter(landing→PDF), RbiIndexAdapter (table), RbiDraftsAdapter
│   │       ├── sebi.py            # doc_kind by path, HTML body selector
│   │       ├── npci.py            # NpciListAdapter (product pages, listing hash)
│   │       ├── bse.py             # BseAnnouncementsAdapter (JSON per scrip, category denylist)
│   │       ├── newsroom.py
│   │       ├── editorial.py       # keyword gate + trafilatura in-memory body
│   │       └── reddit.py          # UA, author drop, keyword gate
│   ├── parse/
│   │   ├── html.py                # trafilatura + selector extraction
│   │   ├── pdf.py                 # PyMuPDF per page; triggers ocr for weak pages
│   │   ├── ocr.py                 # render@300dpi → pytesseract; page cap
│   │   ├── language.py            # langdetect gate
│   │   └── runner.py              # parse stage (retention applied here)
│   ├── extract/
│   │   ├── rules/
│   │   │   ├── refs.py            # §5.1 grammars + canonical_ref
│   │   │   ├── dates.py           # §5.2
│   │   │   ├── applies_to.py      # §5.3
│   │   │   ├── change_type.py     # §5.4
│   │   │   ├── relevance.py       # §5.5
│   │   │   └── runner.py          # extract-rules stage; writes provisional fields + extraction_meta
│   │   ├── llm/
│   │   │   ├── client.py          # litellm.completion wrapper: system/user blocks, cache_control, response_format or prompt-schema, usage→cost
│   │   │   ├── caps.py            # per-model capability probe (provider, response_schema, prompt caching, price map)
│   │   │   ├── schemas.py         # EXTRACTION_SCHEMA, LIGHT_SCHEMA, THREAD_SUMMARY_SCHEMA + Pydantic mirrors
│   │   │   ├── prompts/extract_system.md, extract_light.md, thread_summary.md
│   │   │   ├── budget.py          # §5.6 budget
│   │   │   ├── merge.py           # §5.6 merge policy
│   │   │   ├── batch.py           # BatchBackend interface + sequential (default) / vertex / anthropic backends
│   │   │   └── runner.py          # extract-llm stage (priority ordering, version bumps)
│   ├── embed/
│   │   ├── model.py               # fastembed singleton, embed_texts()
│   │   └── runner.py
│   ├── link/
│   │   ├── citations.py           # §6.2
│   │   ├── pairing.py             # §6.3
│   │   ├── companies.py           # §6.4
│   │   ├── similarity.py          # §6.5
│   │   ├── threads.py             # §6.6 assign/recompute/rebuild/merge/split
│   │   └── runner.py
│   ├── digest/
│   │   ├── build.py               # selects window + groups by thread
│   │   ├── templates/digest.md.j2, digest.html.j2
│   │   ├── render.py
│   │   └── send.py                # smtp + telegram
│   ├── health/
│   │   ├── staleness.py           # §8.2, business hours
│   │   ├── alerts.py              # fingerprint dedupe + send
│   │   └── runner.py
│   ├── eval/
│   │   ├── gold.py                # JSONL import/export, hash re-attachment
│   │   ├── metrics.py             # §11.2
│   │   └── backtest.py            # §11.4
│   ├── pipeline.py                # tick(): parse → rules → llm → embed → link → thread
│   ├── scheduler.py               # APScheduler jobs (§2.4) calling services; TZ=Asia/Kolkata
│   └── api/
│       ├── app.py                 # FastAPI factory, routers, static, templates, /health
│       ├── deps.py                # session dep, api-key dep
│       ├── schemas.py             # EventSummary, EventDetail, ThreadSummary, …
│       ├── routers/events.py, threads.py, search.py, digests.py, sources.py, review.py, feed.py, pages.py
│       ├── templates/base.html, index.html, event.html, thread.html, threads.html, digests.html, digest.html, sources.html, review.html, partials/*.html
│       └── static/app.css
├── scripts/
│   ├── backfill.sh                # orchestrates §12 Phase 5 backfill (fetch archives → parse → batch extract → link → rebuild)
│   ├── label_gold.py              # exports N candidate events to YAML for hand labelling; imports back
│   └── dev_seed.py                # loads fixtures into a dev DB for UI work
├── tests/
│   ├── conftest.py                # test DB (docker or `postgres` service), fixture loaders, MockTransport factory
│   ├── fixtures/
│   │   ├── rbi/ (rss.xml, index_page1.html, landing_new_site.html, landing_legacy.html, circular.pdf, master_direction.pdf, press_release.pdf)
│   │   ├── sebi/ (sebirss.xml, circular_page.html, master_circular_page.html)
│   │   ├── npci/ (upi_list_2026-09-01.html, upi_list_2026-09-08.html, oc_text.pdf, oc_scanned.pdf, addendum.pdf)
│   │   ├── bse/ (ann_response.json, filing.pdf)
│   │   ├── editorial/ (entrackr.xml, article.html)
│   │   ├── reddit/ (new.rss)
│   │   └── llm/ (extract_response_ok.json, extract_response_invalid.json)
│   ├── gold/gold_v1.jsonl         # §11.1
│   ├── unit/                      # test_refs.py, test_dates.py, test_applies_to.py, test_change_type.py, test_relevance.py,
│   │                              # test_canonical.py, test_adapters_*.py (MockTransport), test_pdf.py, test_merge.py, test_budget.py
│   ├── integration/               # test_pipeline_end_to_end.py (fixtures → events → links → threads), test_threads_rules.py,
│   │                              # test_api.py (TestClient), test_digest_render.py
│   └── e2e/                       # test_probe_live.py (opt-in, network, marks each VERIFY item pass/fail)
├── data/                          # bind mount; raw/<source>/<yyyy>/<mm>/<hash>.<ext>; gitignored
├── docs/
│   ├── BLUEPRINT.md               # this document: requirements, stack, layout, security, eval, roadmap, bootstrap
│   ├── SYSTEM_DESIGN.md           # §2–§8: architecture, data model, adapters, extraction, linking, API, digest/health
│   ├── runbook.md                 # how to add a source, rotate a key, recover from a bad merge, re-extract after prompt change
│   ├── source-notes.md            # per-source quirks discovered by probe (living document)
│   └── adr/0001-postgres-single-store.md, 0002-rules-before-llm.md, 0003-threads-strong-edges.md, 0004-retention.md
└── .github/workflows/ci.yml       # uv sync; ruff; mypy; pytest (unit+integration with postgres service); pip-audit
```

---

## 10. Security checklist

- [x] **Auth strategy:** single static API key (`X-API-Key`, 32+ random bytes) for write endpoints, constant-time compare. Read side public inside the LAN; if exposed, terminate TLS at Caddy/nginx with HTTP basic auth in front of the whole app. No JWT/sessions in v1 (single user).
- [x] **Authorization model:** two roles implied by the key: reader (no key) and owner (key). No per-object ACLs.
- [x] **Input validation:** Pydantic on every request body/query; entity codes and enums validated against DB/enum; `q` length ≤ 200; cursor decoding failures → 400.
- [x] **Secrets:** `.env` for local only and gitignored; Compose reads from the host environment or a `.env` outside the repo in prod; the GCP service-account JSON (mounted read-only at `/run/secrets/gcp-sa.json`, never copied into the image or the repo — `secrets/` is gitignored), any provider API keys, SMTP password, Telegram token, `API_KEY`, `DATABASE_URL` never logged (structlog processor redacts keys matching `*KEY*|*TOKEN*|*PASSWORD*|*CREDENTIALS*`). The service account holds only the **Vertex AI User** role.
- [x] **Rate limiting:** outbound — PoliteClient (per-domain spacing, robots.txt, circuit breaker); inbound — none in-app; reverse proxy if public.
- [x] **Data at rest / in transit:** Postgres local volume (no remote access; port not published outside the Compose network); outbound HTTPS only; LLM provider calls over TLS. No encryption-at-rest beyond disk; data is public documents.
- [x] **Dependency scanning:** `pip-audit` in CI; Dependabot on `uv.lock`.
- [x] **SSRF/scraping hygiene:** adapters only fetch URLs whose host is in the source's allow-list (`config.allowed_hosts`, derived from the source URL + known document hosts such as `rbidocs.rbi.org.in`); redirects off-list are refused.
- [x] **PDF handling:** PyMuPDF opens untrusted PDFs — run parse in the scheduler container as non-root, 25 MB cap, 30-page OCR cap, per-document timeout 120 s.
- [x] **Privacy/compliance:** no personal data collected by design (Reddit `author` dropped, no user accounts). DPDP Act obligations do not attach. Copyright: editorial/community bodies never persisted (§4.3); Atom feed and UI show own summaries + links only. robots.txt and site terms respected; BSE terms verified in Phase 0.
- [x] **LLM safety:** documents are untrusted input; prompts instruct extraction only, output is schema-constrained, and nothing the model returns is executed or used to build URLs.

---

## 11. Evaluation and success criteria

### 11.1 Gold set (`tests/gold/gold_v1.jsonl`, one object per line)

```json
{"url": "https://…/PDF", "raw_document_hash": "sha256…", "issuer": "RBI", "labeled_by": "wasim", "labeled_at": "2026-10-04",
 "expected": {"reference_number": "RBI/2026-27/41", "doc_kind": "circular", "change_type": "amendment",
              "effective_date": "2027-04-01", "effective_date_kind": "explicit",
              "applies_to": ["PA", "PPI_ISSUER"], "applies_to_exclusions": [],
              "references_out": ["RBI/2025-26/28"], "verticals": ["payments"]},
 "notes": "phased for PA-CB; earliest date taken"}
```

Target composition (100 items): 45 RBI (30 circulars incl. 5 extensions, 5 master directions, 10 press releases), 25 NPCI (5 scanned), 15 SEBI, 10 BSE filings, 5 editorial. Labeling workflow: `python scripts/label_gold.py export --n 20 --stratify` writes `gold_candidates.yaml` pre-filled with current extraction; the labeler edits; `import` writes JSONL and re-attaches by `raw_document_hash`. Gold items are excluded from nothing (they are evaluated, not trained on) but their `raw_documents` are pinned (never pruned).

### 11.2 Metrics (`regthreads eval run [--stage rules|llm|final]`)

| Field | Metric | Target |
|---|---|---|
| `effective_date` | exact match (null==null counts) | **≥ 90 %** |
| `effective_date_kind` | accuracy | ≥ 85 % |
| `applies_to` | exact-set accuracy (parents expanded, exclusions applied) — primary; also micro P/R/F1 | **≥ 90 %** exact-set |
| `change_type` | accuracy | ≥ 90 % |
| `reference_number` | exact match | ≥ 98 % (regulators) |
| `references_out` | set F1 | ≥ 0.85 |
| `verticals` | exact-set accuracy | ≥ 90 % |
| `doc_kind` | accuracy | ≥ 95 % |

Output: a table per issuer and overall; a list of failures with `event_id`, expected, got, and `extraction_meta[field].source` so rules-vs-LLM regressions are visible. `--stage rules` runs rules alone (measures how much the LLM is needed); `--stage llm` re-runs the LLM on gold items only (bounded cost ≈ 100 calls).

### 11.3 Freshness check (`regthreads eval freshness --days 30`)

For each RBI/NPCI event in the window: `capture_delay = created_at − published_at`; report p50/p95/max and the count > 6 h. Target: 0 events > 6 h; p95 ≤ 90 min.

### 11.4 Thread backtest (`regthreads threads backtest --since 2025-09-01`)

After the 12-month backfill and `threads rebuild`: list threads with ≥ 2 distinct issuers among fact members (RBI+NPCI, RBI+SEBI, RBI+BSE …), grouped by month of the root's `published_at`. Success: ≥ 1 such thread per month, each manually confirmed correct (a `confirmed_at` column in a small `thread_reviews` table written via the UI). Also report: pending references unresolved, merges refused, threads > 20 members (over-merging candidates).

---

## 12. Implementation roadmap

Each phase is independently runnable and testable; nothing in a later phase is required to demo an earlier one. Estimates assume evenings/weekends (≈ 10–12 h/week).

```
## Phase 0: Foundation and source probe (Days 1–3)
Goal: walking skeleton — DB up, config validated, every source URL probed and fixtures saved.
Tasks:
  - [ ] Repo, pyproject, uv.lock, ruff/mypy/pytest config, .github/workflows/ci.yml
  - [ ] docker-compose.yml (postgres pgvector image, api, scheduler), Dockerfile with tesseract
  - [ ] settings.py (pydantic-settings) + .env.example; logging.py (structlog, redaction)
  - [ ] Alembic 0001_initial = §3 verbatim; `regthreads db upgrade`
  - [ ] config_loader.py + `regthreads sources sync` (YAML → sources, entity_types, companies)
  - [ ] PoliteClient (§4.2) with unit tests using MockTransport (spacing, ETag, robots, breaker)
  - [ ] `regthreads sources probe [key|--all]`: fetch each URL, report status/content-type/item count, save raw response under
        tests/fixtures/<key>/, print every VERIFY item as PASS/FAIL/UNKNOWN; also RSS autodiscovery helper
  - [ ] Read BSE Terms of Use; decide `bse_announcements.enabled` (A-4); record in docs/source-notes.md
  - [ ] extract/llm/client.py + caps.py minimal + `regthreads llm probe`: one structured call through LiteLLM with LLM_MODEL (Vertex AI
        credentials mounted); record provider, structured mode, cost source and region/model availability in docs/source-notes.md
Definition of Done: `docker compose up` → /health 200; `regthreads sources probe --all` completes; fixtures exist for RBI (RSS or index),
  SEBI, ≥ 2 NPCI pages; `regthreads llm probe` passes (validated JSON, cost resolved); every VERIFY row in Appendix A has a recorded outcome.

## Phase 1: RBI + SEBI ingestion, parsing, rules (Week 1–2)
Goal: real regulator documents become events with rules-extracted fields; searchable in a minimal UI.
Tasks:
  - [ ] fetch/driver.py + rss.py + adapters/rbi.py (RSS + index + drafts) + adapters/sebi.py; dedup paths (§5.0)
  - [ ] parse/pdf.py, parse/html.py, parse/language.py, parse/runner.py (retention aware)
  - [ ] extract/rules/* (§5.1–5.5) with full unit tests; extract/rules/runner.py; re-keying of dedup_key
  - [ ] reference_aliases population; `regthreads link resolve-pending` (citations only)
  - [ ] api: /api/v1/events, /events/{id}, /events/{id}/text, /search (FTS only for now), pages / and /events/{id}
  - [ ] scheduler.py with RBI/SEBI jobs + pipeline tick (parse → rules)
Definition of Done: last 30 days of RBI+SEBI ingested on a live run; `reference_number` parsed for ≥ 95 % of circulars;
  `applies_to` non-empty for ≥ 90 % of RBI circulars; unit tests green; UI lists and searches events.
Parallelizable: API/UI work can proceed against dev_seed.py data while adapters are built.

## Phase 2: NPCI, OCR, relevance, LLM extraction (Week 3–4)
Goal: NPCI covered; every relevant event has an LLM summary within budget; first gold set.
Tasks:
  - [ ] adapters/npci.py (listing hash, per-product config), parse/ocr.py with page cap and mixed method
  - [ ] extract/rules/relevance.py wired; SEBI gate; digest-eligibility flag
  - [ ] extract/llm/* (client, caps, schemas, prompts, budget, merge, runner) — sync path via LiteLLM; llm_calls accounting incl. cost_source
  - [ ] Screen candidate models with `regthreads llm probe --model …`, then run gold-30 with each (`eval run --stage llm --model …`); pick LLM_MODEL
  - [ ] `regthreads extract llm --limit N --dry-run` (prints prompt + estimated cost)
  - [ ] eval/gold.py + scripts/label_gold.py; label first 30 gold items; `regthreads eval run`
  - [ ] Event detail page shows summary, key_changes, provenance badges (rule/llm/manual), needs_review
Definition of Done: NPCI UPI + RuPay ingesting; ≥ 1 scanned PDF OCR'd correctly; LLM extraction running under $0.50/day;
  gold-30 accuracy report produced (no target yet); budget exhaustion path tested (cap = $0.00 → rules-only + alert).

## Phase 3: Linking and threads (Week 5–6)
Goal: cross-source story threads exist and are visible.
Tasks:
  - [ ] embed/* (fastembed) + event_embeddings; hybrid search (RRF) in /search
  - [ ] link/citations.py, pairing.py, similarity.py; config/linking.yaml
  - [ ] link/threads.py (assign, recompute, rebuild, merge with guardrails, split) + integration tests for every rule in §6.6
  - [ ] thread summary prompt + runner (budget-gated, once/day)
  - [ ] api: /threads, /threads/{id}; pages /threads, /threads/{id} (timeline); POST /links, DELETE /links/{id}, /threads/{id}/split
  - [ ] Pick one known RBI→NPCI pair from the last 12 months and verify it forms one thread end-to-end
Definition of Done: ≥ 1 real RBI+NPCI thread on live data with correct roles; extension moves current_effective_date in a test and
  in one real case; `threads rebuild` is idempotent (same result twice).
Dependencies: Phase 2 (summaries feed embeddings).

## Phase 4: Company, editorial, community layers; digest (Week 7–8)
Goal: the daily digest ships.
Tasks:
  - [ ] adapters/bse.py (if enabled) with fixture test that fails on field drift; category denylist; filer linking
  - [ ] `regthreads sources discover-newsrooms`; adapters/newsroom.py; enable found feeds
  - [ ] adapters/editorial.py (keyword gate, trafilatura in memory, light LLM pass, excerpt retention) — verify no body persisted (test)
  - [ ] adapters/reddit.py (UA, author drop, gate); community items capped in digest
  - [ ] link/companies.py; company_response and reports_on/discusses edges; leaf attachment
  - [ ] digest/* (build, templates, render, send: SMTP + Telegram); `digest --dry-run`; /digests pages; /feed.xml
  - [ ] pages /review with inline corrections → POST /events/{id}/review; promote_to_gold
Definition of Done: first digest delivered by email and Telegram at 08:00 IST; Atom feed validates; a BSE filing (or newsroom item) and an
  editorial item appear attached to a regulator thread; test proves editorial bodies are not stored.

## Phase 5: Health, backfill, evaluation, hardening (Week 9–10)
Goal: success criteria met and measured.
Tasks:
  - [ ] health/* (staleness with business hours + holidays.yaml, fetch_error, circuit_open, budget, parse_failure); /sources page
  - [ ] Backfill: archive traversal for RBI index (by year), SEBI circulars archive (by month), NPCI listings (year tabs);
        `scripts/backfill.sh` → parse → `extract batch-submit` (LLM_BATCH_BACKEND: sequential by default; `--daily-budget` raised for the run;
        vertex/anthropic backends only if verified) → `batch-poll` → link → `threads rebuild`
  - [ ] Gold set to 100 items (stratified per §11.1); `eval run` ≥ 90 % on effective_date and applies_to; fix rules/prompt until met;
        bump EXTRACTION_VERSION and re-extract
  - [ ] `eval freshness`, `threads backtest`; confirm ≥ 1 cross-regulator thread per month; tune config/linking.yaml
  - [ ] docs/runbook.md, docs/adr/*, README quickstart; prune job for fetch_runs; CI green with integration tests
Definition of Done: all three success criteria reported green by CLI commands; runbook covers add-source / bad-merge / re-extract;
  monthly LLM spend projection ≤ $10 from llm_calls.
```

Cross-phase dependencies: 0 → 1 → 2 → 3 → 4 → 5 strictly, except UI work (any phase) and gold labeling (from Phase 2 on) which run in parallel.

---

## 13. CLAUDE CODE BOOTSTRAP

### 13.1 Setup commands

```bash
# prerequisites: Docker + Docker Compose, uv (https://docs.astral.sh/uv/), tesseract for local (non-Docker) runs
mkdir regthreads && cd regthreads && git init
uv init --package --name regthreads --python 3.12
# paste pyproject dependencies from §1.1, then:
uv sync --all-extras
mkdir -p src/regthreads config alembic/versions tests/{unit,integration,e2e,fixtures,gold} scripts docs/adr data/raw
# GCP once: create a service account with role "Vertex AI User", download its JSON key to ./secrets/gcp-sa.json (gitignored);
#   enable the Vertex AI API; enable the chosen Claude model in Vertex Model Garden (or use a Gemini model); note project id + region
cp .env.example .env            # fill API_KEY, VERTEXAI_PROJECT, VERTEXAI_LOCATION, LLM_MODEL, SMTP_*/TELEGRAM_* (optional for Phase 0)
docker compose up -d postgres
uv run regthreads db upgrade    # alembic upgrade head
uv run regthreads sources sync
uv run regthreads sources probe --all
uv run regthreads llm probe         # one tiny structured call through LiteLLM; verifies auth, JSON mode, pricing
uv run pytest -q
docker compose up -d api scheduler
open http://localhost:8000/health
```

### 13.2 `.env.example`

```dotenv
# --- database ---
DATABASE_URL=postgresql+psycopg://regthreads:regthreads@postgres:5432/regthreads   # api/scheduler containers
# DATABASE_URL=postgresql+psycopg://regthreads:regthreads@localhost:5432/regthreads # local CLI
POSTGRES_USER=regthreads
POSTGRES_PASSWORD=regthreads
POSTGRES_DB=regthreads

# --- app ---
APP_ENV=dev                          # dev|prod
API_KEY=change-me-32-random-bytes    # X-API-Key for write endpoints
API_HOST=0.0.0.0
API_PORT=8000
TZ=Asia/Kolkata
DATA_DIR=/app/data                   # raw document storage root
CONTACT_EMAIL=you@example.com        # embedded in User-Agent per robots etiquette
LOG_LEVEL=INFO

# --- LLM (provider-agnostic via LiteLLM) ---
# Model strings are LiteLLM ids: <provider>/<model>. Switching provider = changing these lines.
LLM_MODEL=vertex_ai/claude-haiku-4-5@20251001     # VERIFY id/enablement/region in Vertex Model Garden; alt: vertex_ai/gemini-2.5-flash
LLM_MODEL_LIGHT=                                  # optional cheaper model for light extraction + thread summaries; default = LLM_MODEL
LLM_FALLBACK_MODELS=                              # optional, comma-separated, e.g. vertex_ai/gemini-2.5-flash
LLM_STRUCTURED_OUTPUT=auto                        # auto|native|prompt
LLM_ENABLE_PROMPT_CACHE=true
LLM_MAX_INPUT_CHARS=24000
LLM_MAX_OUTPUT_TOKENS=1200
LLM_TEMPERATURE=0
LLM_TIMEOUT_S=120
LLM_NUM_RETRIES=3
LLM_DAILY_BUDGET_USD=0.50
LLM_MONTHLY_BUDGET_USD=10
LLM_PRICE_INPUT_PER_MTOK=                         # only if LiteLLM's price map lacks the model (regthreads llm probe tells you)
LLM_PRICE_OUTPUT_PER_MTOK=
LLM_BATCH_BACKEND=sequential                      # sequential|vertex|anthropic
LLM_BACKFILL_RPM=20
EXTRACTION_VERSION=1                              # bump to force re-extraction after prompt/schema/rule changes

# Vertex AI credentials (read by LiteLLM; the app never reads them directly)
GOOGLE_APPLICATION_CREDENTIALS=/run/secrets/gcp-sa.json   # docker-compose mounts ./secrets/gcp-sa.json here read-only
VERTEXAI_PROJECT=
VERTEXAI_LOCATION=us-east5                        # VERIFY: region where the chosen model is served
# Other providers, if ever used, set their own LiteLLM vars here, e.g. ANTHROPIC_API_KEY= or GEMINI_API_KEY=

# --- embeddings ---
EMBED_MODEL=BAAI/bge-small-en-v1.5
FASTEMBED_CACHE_PATH=/app/data/models

# --- digest delivery (optional) ---
DIGEST_HOUR_IST=8
SMTP_HOST=smtp.gmail.com
SMTP_PORT=587
SMTP_USER=
SMTP_PASSWORD=                       # Gmail app password
DIGEST_EMAIL_TO=
TELEGRAM_BOT_TOKEN=
TELEGRAM_CHAT_ID=

# --- scheduler ---
SCHEDULER_ENABLED=true
PIPELINE_TICK_MINUTES=10
```

### 13.3 First 3 files to write (in this order — they unblock everything else)

1. **`src/regthreads/settings.py`** — pydantic-settings `Settings` with every variable above, typed, with validators (budget ≥ 0; `LLM_MODEL` must contain a `/` provider prefix; `VERTEXAI_PROJECT`/`VERTEXAI_LOCATION` required when the prefix is `vertex_ai`), plus `get_settings()` cached. Everything imports this; nothing reads `os.environ` directly.
2. **`alembic/versions/0001_initial.py`** — the §3 DDL as `op.execute()` blocks (enums, extensions, tables, indexes) with a matching `downgrade`. Then `src/regthreads/db/models.py` mirroring it (mapped classes are used for reads/writes; DDL is the source of truth).
3. **`src/regthreads/fetch/http.py`** — `PoliteClient` per §4.2 with a `transport` injection point so tests pass `httpx.MockTransport`. Every adapter, the probe command and the parse stage depend on it.

Then: `config_loader.py` + YAML files → `cli.py` skeleton with `sources sync|probe` → `fetch/driver.py` → `adapters/rbi.py`.

### 13.4 Critical invariants (never violate)

1. **All SQL lives in `db/repo/*`.** Services and adapters never build SQL strings or import `sqlalchemy.text` outside the repo layer.
2. **Adapters do no I/O except through `PoliteClient`** and never call the LLM, parse PDFs, or write to the DB directly (the driver does).
3. **Rules never overwrite reviewed fields.** `extraction_status='reviewed'` rows are read-only to `extract-*` stages.
4. **Identity is deterministic.** `reference_number`, `reference_aliases`, `dedup_key`, `content_hash` are set only by rules/driver — never by LLM output.
5. **Retention is enforced in `parse/runner.py` and tested.** Sources with `retention='excerpt'` never have `raw_documents.storage_path` or text longer than 300 chars; a test asserts this against fixtures of every excerpt source.
6. **Threads root only on fact sources; non-fact events never merge threads; `similar` edges never merge threads; master-document `supersedes` edges never merge threads.**
7. **Every LLM call is budgeted, logged and provider-agnostic.** No call path may bypass `budget.check()` and `llm_calls` insertion, and nothing outside `extract/llm/client.py`, `caps.py` and the optional batch backends may import `litellm` or any provider SDK.
8. **Every stage is idempotent.** Running any CLI stage twice in a row produces no new rows (tested in `test_pipeline_end_to_end.py`).
9. **No network in unit tests.** `tests/unit` uses `MockTransport`/fixtures only; live checks are opt-in under `tests/e2e` with `-m live`.
10. **Timestamps are stored UTC and rendered IST.** Parsing of source dates always passes `Asia/Kolkata`.
11. **VERIFY markers are resolved by the probe, not by assumption.** A URL, selector or field name marked VERIFY is not hardcoded until `probe` has recorded a PASS in `docs/source-notes.md`.

### 13.5 Testing strategy

| Level | What | How |
|---|---|---|
| Unit | Reference grammars, canonicalization, date rules, applies-to mapping, change-type cues, relevance scoring, merge policy, budget math, PoliteClient behaviour (spacing, ETag/304, robots, breaker), each adapter's `list_items`/`to_event_stub` against fixtures, PDF/OCR page rule, retention enforcement | pytest, parametrized tables of positive/negative strings; `httpx.MockTransport` returning fixture bytes; tesseract available in CI image |
| Integration | Fixtures → fetch → parse → rules → (LLM mocked with `fixtures/llm/*.json`) → embed (real fastembed) → link → thread; every §6.6 rule (merge, refuse, extension moves date, leaf attach, master supersedes doesn't merge); API endpoints via `TestClient`; digest render; idempotency (run twice) | pytest with a Postgres service (GitHub Actions `services:` block, pgvector image); transactional test DB per module |
| E2E / live | `probe --all` against real sources; one real LLM extraction on a gold item; freshness check | opt-in `pytest -m live`, never in CI by default |
| Eval | Gold-set accuracy, freshness, backtest | `regthreads eval run|freshness`, `regthreads threads backtest` — run before every tag |

### 13.6 `CLAUDE.md`

Shipped as a separate file (`CLAUDE.md`, place at repo root). It carries the working agreement, a summary of the §13.4 invariants, common commands, a repo map and a "current phase" line to update as phases complete. When it and this blueprint disagree, this blueprint wins.

---

## Appendix A — VERIFY register (resolve in Phase 0; record outcomes in docs/source-notes.md)

| # | Item | How to verify |
|---|---|---|
| V1 | RBI notifications RSS URL (legacy `notifications_rss.xml`) still serves current items | probe; compare newest item date with the index page |
| V2 | RBI press releases RSS URL | probe |
| V3 | RBI Index to Circulars: table selector, pagination params, "Meant For" column present | probe saves HTML; inspect |
| V4 | RBI drafts page path on the new site | probe |
| V5 | RBI landing page → PDF link selectors for both site generations | probe two recent items |
| V6 | SEBI `sebirss.xml` item link paths → `doc_kind_by_path` mapping; circular body selector | probe |
| V7 | NPCI per-product circular page URLs (singular vs plural), item selector, presence of year tabs | probe each |
| V8 | BSE Terms of Use permit this use; endpoint URL/params; JSON field names; attachment base URL | read terms; probe one scrip |
| V9 | Watchlist scrip codes (all), especially Groww and Pine Labs | bseindia.com company pages |
| V10 | Editorial feed URLs (Entrackr, Medianama, Finshots); Moneycontrol/ET section feed ids | probe / RSS index pages |
| V11 | Reddit search `.rss` parameters; UA acceptance; rate limits | probe |
| V12 | LiteLLM: installed version supports `response_format` json_schema, `fallbacks`, `completion_cost`, `cache_control` on `vertex_ai/`; the exact Vertex model ids (`vertex_ai/claude-haiku-4-5@…`, `vertex_ai/gemini-2.5-flash`); whether `google-cloud-aiplatform` is required; price-map coverage for the chosen model | `regthreads llm probe`; https://docs.litellm.ai/docs/providers/vertex_partner ; https://docs.litellm.ai/docs/providers/vertex ; https://docs.litellm.ai/docs/completion/json_mode ; https://docs.litellm.ai/docs/completion/token_usage |
| V16 | Vertex AI: Claude Haiku 4.5 enabled in the project's Model Garden and served in `VERTEXAI_LOCATION`; service account has Vertex AI User; quota (RPM) sufficient for `LLM_BACKFILL_RPM`; batch prediction availability for the chosen model if `LLM_BATCH_BACKEND=vertex` | GCP console → Vertex AI → Model Garden / Quotas; `regthreads llm probe` |
| V13 | fastembed model name and dimension (384) | `fastembed.TextEmbedding.list_supported_models()` |
| V14 | pgvector Docker image tag for Postgres 16 | Docker Hub `pgvector/pgvector` |
| V15 | RBI holiday list for `config/holidays.yaml` (current year) | RBI website "Bank Holidays" |

## Appendix B — Open decisions deferred to v2

Automatic diffing of Master Direction versions; MCA/NSE/IRDAI adapters; X/LinkedIn if a free read path appears; multi-user accounts; per-company "applies to us" profiles driving personalized digests; webhook/Slack delivery; a small React front-end if the HTMX UI becomes limiting.
