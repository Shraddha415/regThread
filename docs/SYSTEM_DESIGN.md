# RegThreads — System Design v1

| | |
|---|---|
| **Project** | RegThreads — Indian fintech regulatory-change monitor |
| **Scope of this document** | How the system works: architecture, pipeline, data model, source adapters, extraction, linking/threads, API, digest and health (§2–§8) |
| **Companion** | `docs/BLUEPRINT.md` — requirements (§0), stack (§1), directory layout (§9), security (§10), evaluation (§11), roadmap (§12), Claude Code bootstrap (§13), VERIFY register (Appendix A) |
| **Date** | 2026-09-06 |
| **Owner** | Wasim Shaikh |

Section numbers are shared with the blueprint: a `§N` reference anywhere in the repo means the same thing in both documents. This document is the source of truth for design decisions; the blueprint is the source of truth for scope, sequencing and verification. Every item marked **VERIFY** is an external fact to confirm with `regthreads sources probe` (or the linked docs) before it is hardcoded.

## Contents

| § | Section | Read it when you are… |
|---|---|---|
| 2 | System architecture | adding a stage, changing scheduling, or reasoning about failure/idempotency |
| 3 | Data model | writing any migration, model or repo function |
| 4 | Source adapters | adding or fixing a source; editing `config/*.yaml` |
| 5 | Extraction specification | touching rules, prompts, schemas, merge policy or the LLM budget |
| 6 | Linking and threads | changing edges, thresholds, thread assignment or merge guardrails |
| 7 | API contract | adding or changing an endpoint or UI page |
| 8 | Digest, health and alerts | changing the digest, staleness logic or alerting |

### Data flow in one paragraph

Adapters list new items on each source and download the authoritative document through one polite HTTP client; bytes and text land in `raw_documents`, and a stub row lands in `events` keyed by `dedup_key`. Parsing yields text (PDF → PyMuPDF, OCR fallback; HTML → trafilatura/selectors) and enforces the source's retention policy. Deterministic rules extract identity and the easy fields (reference numbers, addressees, effective-date phrases, change-type cues, keyword relevance); the LLM then fills gaps and writes the summary under a hard daily budget, and a field-level merge policy records provenance. Embeddings are computed locally. Linking resolves citations into typed, confidence-scored edges and adds pairing, company, and similarity edges; threading turns strong edges among fact-source events into story threads, attaches editorial/community leaves, and lets extensions move a thread's current effective date. The API/UI reads it all; the digest and health jobs report on it daily and hourly.

---

## 2. System architecture

### 2.1 Component diagram

```mermaid
flowchart LR
  subgraph SRC["External sources (all free)"]
    RBI["RBI: RSS + Index to Circulars (HTML) + PDFs"]
    SEBI["SEBI: sebirss.xml + circular HTML pages"]
    NPCI["NPCI: per-product circular pages (HTML) → PDFs"]
    BSE["BSE announcements JSON (watchlist scrips) → PDFs"]
    NEWS["Company newsroom feeds"]
    ED["Editorial RSS (Entrackr, Medianama, Finshots, MC/ET)"]
    RD["Reddit RSS (3 subreddits)"]
  end

  subgraph SCHED["scheduler container (APScheduler)"]
    F["fetch (per-source adapters)"]
    P["parse (HTML / PDF / OCR)"]
    X["extract (rules → LLM)"]
    E["embed (fastembed)"]
    L["link (citations, pairing, companies, similarity)"]
    T["thread (incremental component assignment)"]
    D["digest (08:00 IST)"]
    H["health (hourly)"]
  end

  subgraph STORE["storage"]
    PG[("PostgreSQL 16 + pgvector + pg_trgm")]
    RAW[("data/raw/&lt;source&gt;/&lt;yyyy&gt;/&lt;mm&gt;/&lt;hash&gt;.pdf|html")]
  end

  subgraph API["api container (FastAPI + Jinja2/HTMX)"]
    REST["/api/v1/*  (JSON)"]
    UI["/ , /events/{id}, /threads/{id}, /digests/{date}, /sources"]
    FEED["/feed.xml (Atom)"]
    HEALTH["/health"]
  end

  LLM["LLM provider via LiteLLM<br/>(default: Vertex AI — Claude Haiku 4.5 or Gemini 2.5 Flash)"]
  OUT["Email (SMTP) / Telegram"]

  SRC --> F
  F --> RAW
  F --> PG
  P --> PG
  X <-->|"JSON-schema completions"| LLM
  X --> PG
  E --> PG
  L --> PG
  T --> PG
  T -.->|"thread summary"| LLM
  D --> OUT
  D --> PG
  H --> OUT
  PG --> REST
  PG --> UI
  PG --> FEED
```

### 2.2 Pipeline stages, idempotency and triggers

Every stage is a pure function of DB state → DB state and can be re-run at any time without side effects beyond filling in missing data.

| Stage | Input | Output | Idempotency key | Trigger |
|---|---|---|---|---|
| **fetch** | `sources` row + adapter | `fetch_runs` row; new `raw_documents`; `events` stubs with `extraction_status='pending'` | `raw_documents.content_hash` (UNIQUE), `events.dedup_key` (UNIQUE) | per-source cron (§2.4) |
| **parse** | `raw_documents` with `text IS NULL` | `raw_documents.text`, `text_method`, `page_count`, `ocr_pages`, `language`; drops non-English | row-level: only rows lacking text | after fetch, every 10 min |
| **extract-rules** | events `pending` whose raw doc has text | provisional fields + confidences; `extraction_status='rules_done'`; `extraction_meta` per-field provenance | status transition | every 10 min |
| **extract-llm** | events `rules_done` with `relevance_score ≥ 0.3` or undecided | final fields, `summary`, `key_changes`; `llm_calls` row; status `llm_done` (or `skipped` when budget exhausted / irrelevant) | status transition; `(event_id, extraction_version)` | every 15 min, budget-gated |
| **embed** | events `llm_done` or `rules_done` without embedding | `event_embeddings` row | PK `event_id` | every 15 min |
| **link** | events changed since last link run (`updated_at > watermark`) | `event_links`, `event_companies`, `pending_references` resolution | UNIQUE `(src,dst,link_type)` | every 15 min |
| **thread** | events with new strong edges / unthreaded fact events | `threads`, `thread_members`, `events.thread_id`; marks summary stale | membership uniqueness invariants (§6.6) | after link |
| **thread-summary** | threads with stale summary, ≤1 regen/thread/day | `threads.summary`, `llm_calls` | `summary_version` | every 60 min |
| **digest** | events in window | `digests` row; email/Telegram; Atom regenerated on read | UNIQUE `digest_date` | daily 08:00 IST |
| **health** | `fetch_runs`, `events`, `llm_calls` | `alerts` rows; notifications | `alerts.fingerprint` cool-off 24 h | hourly |

Watermarks for incremental stages live in a tiny `pipeline_state (key text PK, value jsonb, updated_at)` table.

### 2.3 Component narratives

**Fetch adapters.** One class per source kind (RSS, HTML list, JSON API) with per-source config. An adapter does exactly three things: list candidate items on the source (`list_items`), decide which URL holds the authoritative text (`resolve_document`), and build an event stub (`to_event_stub`). It never parses PDFs, never calls the LLM, never links. All HTTP goes through one `PoliteClient` that enforces robots.txt, per-domain spacing, conditional GET, retries with backoff, a per-source circuit breaker (5 consecutive failures → source marked `degraded`, alert, skip for 6 h), and writes `fetch_runs`.

**Parse.** Converts raw bytes to text. HTML → trafilatura (article) or targeted selectors (regulator pages). PDF → PyMuPDF per page; if a page yields < 200 characters of text, that page is rendered at 300 dpi and OCR'd (cap 30 pages/document; longer scanned PDFs are truncated and flagged). Language detection drops Hindi. Retention is applied here: sources with `retention='excerpt'` keep the first 300 characters and the text is passed forward *in memory only* to extraction.

**Extract.** Two layers. Rules (`extract/rules/*.py`) are deterministic regex/dictionary passes with unit tests for every pattern: reference numbers, cited references, addressee block → `applies_to`, effective-date phrases, change-type cues, keyword relevance. The LLM layer (`extract/llm/*.py`) calls whatever model `LLM_MODEL` names through LiteLLM (provider-agnostic; the first deployment uses Google Vertex AI credentials), sending the document text plus the rules' provisional values and receiving a JSON object that is requested in JSON-schema mode where the provider supports it and always validated with Pydantic. A merge policy (§5.7) decides field by field, recording provenance and confidence in `extraction_meta`. The budget module gates every call.

**Link + thread.** Linking creates edges; threading interprets them. Citations resolve through `reference_aliases`; unresolved citations wait in `pending_references` and are resolved when the cited document arrives (or during backfill). Threads are connected components over *strong* edges among *fact-source* events; weak edges attach non-fact leaves. Extensions and amendments update the thread's `current_effective_date`. Guardrails prevent Master Directions and similarity edges from creating giant components.

**API/UI.** FastAPI serves `/api/v1/*` JSON and Jinja2 pages. Read endpoints are public (or behind basic auth if exposed to the internet); write endpoints need `X-API-Key`. The Atom feed at `/feed.xml` republishes the change-log so the monitor itself can be consumed by any feed reader.

**Scheduler.** A single process registering the jobs in §2.4. Every job body is `services.<stage>.run(...)` — the same function the CLI calls — so a manual `regthreads extract --once` and the scheduled run are identical code paths.

**Digest/health.** Digest renders a Jinja2 Markdown template, converts to HTML, stores both, sends. Health computes staleness per source with business-day awareness for regulators and de-duplicates alerts by fingerprint.

### 2.4 Schedule (all times IST; scheduler container runs with `TZ=Asia/Kolkata`)

| Job | Cadence | Notes |
|---|---|---|
| `fetch rbi_notifications`, `fetch rbi_press_releases`, `fetch rbi_circular_index`, `fetch rbi_drafts` | every 30 min 08:00–22:00, hourly otherwise | RBI publishes on business days, often late afternoon/evening |
| `fetch sebi_rss` | every 30 min 08:00–22:00, hourly otherwise | |
| `fetch npci_*` (one job per product page) | every 60 min 08:00–22:00, every 3 h otherwise | HTML lists; listing hash short-circuits unchanged pages |
| `fetch bse_announcements` | every 20 min 09:00–20:00 on Mon–Fri; every 2 h otherwise | 15 scrip queries × 5 s spacing ≈ 75 s per run |
| `fetch newsroom_*` | every 2 h | |
| `fetch editorial_*` | every 60 min | |
| `fetch reddit_*` | every 60 min | ≥ 2 s between Reddit requests |
| `parse`, `extract-rules`, `extract-llm`, `embed`, `link`, `thread` | every 10–15 min as a chained job (`pipeline tick`) | one job runs the chain in order; `max_instances=1` |
| `thread-summary` | hourly | budget-gated |
| `digest` | 08:00 daily | window = previous 08:00 → now |
| `health` | hourly at :05 | |
| `pending-references resolve` | every 6 h | also runs inside `link` |

### 2.5 Failure semantics

- A source fetch failure records `fetch_runs.status='error'` with the exception text and moves on; five consecutive errors trip the circuit breaker (`sources.config.degraded_until`), which raises one alert.
- A parse failure marks `raw_documents.text_method='none'` with `parse_error` in `extraction_meta`; the event stays `pending` and is retried at most 3 times (counter in `extraction_meta.parse_attempts`), then `failed` + alert.
- An LLM call that returns schema-invalid output (should not happen with structured outputs, but guard anyway) is retried once with the validation error appended; then the event stays `rules_done` and is flagged `needs_review`.
- Budget exhaustion is not an error: `extract-llm` exits early, events remain `rules_done` (still visible in UI/digest with a "summary pending" marker), and one `budget` alert is raised per day.
- Thread merges are logged in `thread_merges (survivor_id, absorbed_id, reason, at)` so a bad merge can be inspected and reverted with `regthreads threads split`.

---

## 3. Data model

Single Postgres schema `public`. Alembic migration `0001_initial` creates exactly what follows. UUIDs come from `gen_random_uuid()` (built into PG13+). All timestamps are `timestamptz` in UTC.

### 3.1 Extensions and enums

```sql
CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS pg_trgm;

CREATE TYPE source_type        AS ENUM ('regulator','exchange','company','editorial','community');
CREATE TYPE fetch_kind         AS ENUM ('rss','html_list','json_api');
CREATE TYPE retention_policy   AS ENUM ('full','excerpt','metadata');
CREATE TYPE run_status         AS ENUM ('running','ok','partial','error','skipped');
CREATE TYPE text_method        AS ENUM ('native','ocr','mixed','html','feed','none');
CREATE TYPE change_type        AS ENUM ('new','amendment','extension','withdrawal','clarification');
CREATE TYPE doc_kind           AS ENUM ('circular','master_direction','master_circular','notification',
                                        'press_release','draft','faq','order','exchange_filing',
                                        'company_pr','article','post');
CREATE TYPE effective_date_kind AS ENUM ('explicit','immediate','relative','phased','unknown','not_applicable');
CREATE TYPE extraction_status  AS ENUM ('pending','rules_done','llm_done','skipped','failed','reviewed');
CREATE TYPE vertical           AS ENUM ('payments','lending','other');
CREATE TYPE link_type          AS ENUM ('cites','amends','extends','withdraws','clarifies','supersedes',
                                        'announces','implements','company_response','reports_on',
                                        'discusses','similar');
CREATE TYPE link_origin        AS ENUM ('rule','embedding','llm','manual');
CREATE TYPE member_role        AS ENUM ('root','amendment','extension','withdrawal','clarification',
                                        'announcement','implementation','company_response',
                                        'editorial','community','related');
CREATE TYPE thread_status      AS ENUM ('open','settled');
CREATE TYPE alert_kind         AS ENUM ('staleness','fetch_error','parse_failure','budget','digest_failure','circuit_open','merge_refused');  -- 'merge_refused' added by migration 0002 (docs/adr/0001): §6.6 raises it
```

### 3.2 Tables

```sql
-- Mirror of config/sources.yaml (synced at startup by `regthreads sources sync`)
CREATE TABLE sources (
  id                      smallserial PRIMARY KEY,
  key                     text UNIQUE NOT NULL,          -- 'rbi_notifications'
  name                    text NOT NULL,
  source_type             source_type NOT NULL,
  issuer                  text NOT NULL,                 -- 'RBI','SEBI','NPCI','BSE', company/publication name
  fetch_kind              fetch_kind NOT NULL,
  url                     text NOT NULL,
  cadence_minutes         int NOT NULL,
  expected_max_gap_hours  int NOT NULL,                  -- staleness threshold on *new items*, business-day aware
  retention               retention_policy NOT NULL DEFAULT 'full',
  is_fact_source          boolean NOT NULL DEFAULT true, -- false for editorial/community
  enabled                 boolean NOT NULL DEFAULT true,
  config                  jsonb NOT NULL DEFAULT '{}',   -- adapter-specific: selectors, params, product, degraded_until
  robots_allowed          boolean,
  created_at              timestamptz NOT NULL DEFAULT now(),
  updated_at              timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE fetch_runs (
  id            bigserial PRIMARY KEY,
  source_id     smallint NOT NULL REFERENCES sources(id),
  started_at    timestamptz NOT NULL DEFAULT now(),
  finished_at   timestamptz,
  status        run_status NOT NULL DEFAULT 'running',
  http_status   int,
  items_seen    int NOT NULL DEFAULT 0,
  items_new     int NOT NULL DEFAULT 0,
  error         text,
  etag          text,
  last_modified text,
  listing_hash  text                                       -- sha256 of normalized listing; unchanged → status 'skipped'
);
CREATE INDEX fetch_runs_source_idx ON fetch_runs (source_id, started_at DESC);

CREATE TABLE raw_documents (
  id                 uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  source_id          smallint NOT NULL REFERENCES sources(id),
  url                text NOT NULL,
  final_url          text,
  content_hash       text NOT NULL UNIQUE,                 -- sha256 hex of the fetched bytes
  mime               text,
  size_bytes         int,
  storage_path       text,                                 -- NULL when retention <> 'full'
  text               text,                                 -- extracted text, or ≤300-char excerpt, or NULL
  text_method        text_method NOT NULL DEFAULT 'none',
  page_count         int,
  ocr_pages          int NOT NULL DEFAULT 0,
  language           text,
  fetched_at         timestamptz NOT NULL DEFAULT now(),
  http_etag          text,
  http_last_modified text,
  parse_error        text,
  parse_attempts     int NOT NULL DEFAULT 0
);
CREATE INDEX raw_documents_source_idx ON raw_documents (source_id, fetched_at DESC);
CREATE INDEX raw_documents_url_idx    ON raw_documents (url);
CREATE INDEX raw_documents_pending_idx ON raw_documents (id) WHERE text IS NULL AND parse_attempts < 3;

CREATE TABLE threads (
  id                                      uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  title                                   text NOT NULL,
  root_event_id                           uuid NOT NULL,           -- FK added after events
  status                                  thread_status NOT NULL DEFAULT 'open',
  current_effective_date                  date,
  current_effective_date_source_event_id  uuid,
  summary                                 text,
  summary_version                         int NOT NULL DEFAULT 0,
  summary_stale                           boolean NOT NULL DEFAULT true,
  member_count                            int NOT NULL DEFAULT 0,
  issuers                                 text[] NOT NULL DEFAULT '{}',
  verticals                               vertical[] NOT NULL DEFAULT '{}',
  first_event_at                          timestamptz,
  last_event_at                           timestamptz,
  created_at                              timestamptz NOT NULL DEFAULT now(),
  updated_at                              timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX threads_last_event_idx ON threads (last_event_at DESC);
CREATE INDEX threads_effective_idx  ON threads (current_effective_date) WHERE status = 'open';

CREATE TABLE events (
  id                        uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  source_id                 smallint NOT NULL REFERENCES sources(id),
  raw_document_id           uuid REFERENCES raw_documents(id),
  source_type               source_type NOT NULL,
  issuer                    text NOT NULL,
  external_id               text,                          -- feed guid / BSE NEWSID / reddit id
  title                     text NOT NULL,
  url                       text NOT NULL,                 -- human landing page
  pdf_url                   text,
  published_at              timestamptz NOT NULL,
  published_at_confidence   real NOT NULL DEFAULT 1.0,     -- <1 when inferred from filename/fetch time
  doc_kind                  doc_kind,
  reference_number          text,                          -- canonical own reference, regulators only
  reference_aliases         text[] NOT NULL DEFAULT '{}',  -- departmental refs, short forms
  references_out            text[] NOT NULL DEFAULT '{}',  -- canonical cited refs found in text
  supersedes_event_id       uuid REFERENCES events(id),
  change_type               change_type,
  change_type_confidence    real NOT NULL DEFAULT 0,
  effective_date            date,
  effective_date_kind       effective_date_kind NOT NULL DEFAULT 'unknown',
  effective_date_confidence real NOT NULL DEFAULT 0,
  effective_dates           jsonb NOT NULL DEFAULT '[]',   -- [{"date":"2027-04-01","scope":"...","is_deadline":false}]
  applies_to                text[] NOT NULL DEFAULT '{}',  -- entity_types.code values
  applies_to_exclusions     text[] NOT NULL DEFAULT '{}',
  applies_to_confidence     real NOT NULL DEFAULT 0,
  applies_to_raw            text,                          -- addressee block / "Meant For" text as found
  verticals                 vertical[] NOT NULL DEFAULT '{other}',
  relevance_score           real NOT NULL DEFAULT 0,       -- 0..1
  summary                   text,
  key_changes               jsonb NOT NULL DEFAULT '[]',   -- ["...", "..."]
  excerpt                   text,                          -- ≤300 chars, excerpt-retention sources
  content_hash              text NOT NULL,
  dedup_key                 text NOT NULL UNIQUE,          -- §5.0
  is_fact_source            boolean NOT NULL DEFAULT true,
  extraction_status         extraction_status NOT NULL DEFAULT 'pending',
  extraction_model          text,
  extraction_version        int NOT NULL DEFAULT 0,        -- bump when prompt/schema/rules change; triggers re-extract
  extraction_meta           jsonb NOT NULL DEFAULT '{}',   -- per-field {source: rule|llm|manual, confidence, evidence}
  needs_review              boolean NOT NULL DEFAULT false,
  review_reason             text,
  thread_id                 uuid REFERENCES threads(id),   -- primary thread (the only one for fact sources)
  search_tsv                tsvector GENERATED ALWAYS AS (
                              setweight(to_tsvector('english', coalesce(title,'')), 'A') ||
                              setweight(to_tsvector('english', coalesce(reference_number,'')), 'A') ||
                              setweight(to_tsvector('english', coalesce(summary,'')), 'B') ||
                              setweight(to_tsvector('english', coalesce(applies_to_raw,'')), 'C')
                            ) STORED,
  created_at                timestamptz NOT NULL DEFAULT now(),
  updated_at                timestamptz NOT NULL DEFAULT now()
);
ALTER TABLE threads ADD CONSTRAINT threads_root_fk FOREIGN KEY (root_event_id) REFERENCES events(id);
ALTER TABLE threads ADD CONSTRAINT threads_eff_src_fk FOREIGN KEY (current_effective_date_source_event_id) REFERENCES events(id);

CREATE UNIQUE INDEX events_issuer_ref_uq  ON events (issuer, reference_number) WHERE reference_number IS NOT NULL;
CREATE INDEX events_published_idx        ON events (published_at DESC, id);          -- cursor pagination
CREATE INDEX events_issuer_pub_idx       ON events (issuer, published_at DESC);
CREATE INDEX events_status_idx           ON events (extraction_status) WHERE extraction_status IN ('pending','rules_done');
CREATE INDEX events_thread_idx           ON events (thread_id);
CREATE INDEX events_effective_idx        ON events (effective_date) WHERE effective_date IS NOT NULL;
CREATE INDEX events_applies_gin          ON events USING gin (applies_to);
CREATE INDEX events_refs_gin             ON events USING gin (references_out);
CREATE INDEX events_verticals_gin        ON events USING gin (verticals);
CREATE INDEX events_tsv_gin              ON events USING gin (search_tsv);
CREATE INDEX events_ref_trgm             ON events USING gin (reference_number gin_trgm_ops);
CREATE INDEX events_updated_idx          ON events (updated_at);                       -- link watermark

CREATE TABLE event_embeddings (
  event_id   uuid PRIMARY KEY REFERENCES events(id) ON DELETE CASCADE,
  model      text NOT NULL,                    -- 'BAAI/bge-small-en-v1.5'
  embedding  vector(384) NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX event_embeddings_hnsw ON event_embeddings USING hnsw (embedding vector_cosine_ops);

-- Controlled vocabulary for applies_to (loaded from config/entity_types.yaml)
CREATE TABLE entity_types (
  code        text PRIMARY KEY,                -- 'SCB','NBFC','PA','PPI_ISSUER','TPAP',...
  label       text NOT NULL,
  regulator   text NOT NULL,                   -- 'RBI','SEBI','NPCI'
  aliases     text[] NOT NULL DEFAULT '{}',    -- lowercase match strings
  parent_code text REFERENCES entity_types(code)
);

-- Every string that can be used to cite an event (top-level ref, departmental ref, short form)
CREATE TABLE reference_aliases (
  alias    text PRIMARY KEY,                   -- canonicalized (§5.1)
  event_id uuid NOT NULL REFERENCES events(id) ON DELETE CASCADE,
  kind     text NOT NULL                       -- 'top_level' | 'departmental' | 'short' | 'press_release'
);
CREATE INDEX reference_aliases_event_idx ON reference_aliases (event_id);
CREATE INDEX reference_aliases_trgm     ON reference_aliases USING gin (alias gin_trgm_ops);

-- Citations whose target is not (yet) ingested
CREATE TABLE pending_references (
  id                bigserial PRIMARY KEY,
  citing_event_id   uuid NOT NULL REFERENCES events(id) ON DELETE CASCADE,
  cited_ref         text NOT NULL,             -- canonical
  cited_ref_raw     text NOT NULL,
  cited_date        date,                      -- "dated June 4, 2020" when present
  issuer_hint       text,
  first_seen_at     timestamptz NOT NULL DEFAULT now(),
  resolved_event_id uuid REFERENCES events(id),
  resolved_at       timestamptz,
  UNIQUE (citing_event_id, cited_ref)
);
CREATE INDEX pending_references_open_idx ON pending_references (cited_ref) WHERE resolved_event_id IS NULL;

CREATE TABLE companies (
  id                serial PRIMARY KEY,
  key               text UNIQUE NOT NULL,      -- 'paytm'
  name              text NOT NULL,
  aliases           text[] NOT NULL DEFAULT '{}',
  bse_scrip_code    text,
  nse_symbol        text,
  isin              text,
  newsroom_feed_url text,
  vertical          vertical NOT NULL DEFAULT 'payments',
  regulated_as      text[] NOT NULL DEFAULT '{}', -- entity_types codes the company holds (PA, PPI_ISSUER, TPAP, NBFC…)
  enabled           boolean NOT NULL DEFAULT true
);

CREATE TABLE event_companies (
  event_id   uuid NOT NULL REFERENCES events(id) ON DELETE CASCADE,
  company_id int  NOT NULL REFERENCES companies(id),
  relation   text NOT NULL,                    -- 'filer' | 'mentioned' | 'affected'
  confidence real NOT NULL,
  evidence   text,
  PRIMARY KEY (event_id, company_id, relation)
);
CREATE INDEX event_companies_company_idx ON event_companies (company_id);

CREATE TABLE event_links (
  id           bigserial PRIMARY KEY,
  src_event_id uuid NOT NULL REFERENCES events(id) ON DELETE CASCADE,
  dst_event_id uuid NOT NULL REFERENCES events(id) ON DELETE CASCADE,
  link_type    link_type NOT NULL,
  confidence   real NOT NULL CHECK (confidence BETWEEN 0 AND 1),
  origin       link_origin NOT NULL,
  evidence     jsonb NOT NULL DEFAULT '{}',    -- {"matched_ref":"RBI/2025-26/28","cosine":0.83,"delta_days":12}
  created_at   timestamptz NOT NULL DEFAULT now(),
  UNIQUE (src_event_id, dst_event_id, link_type),
  CHECK (src_event_id <> dst_event_id)
);
CREATE INDEX event_links_dst_idx ON event_links (dst_event_id);
CREATE INDEX event_links_src_idx ON event_links (src_event_id);
CREATE INDEX event_links_strong_idx ON event_links (src_event_id, dst_event_id) WHERE confidence >= 0.8;

CREATE TABLE thread_members (
  thread_id            uuid NOT NULL REFERENCES threads(id) ON DELETE CASCADE,
  event_id             uuid NOT NULL REFERENCES events(id) ON DELETE CASCADE,
  role                 member_role NOT NULL,
  attached_via_link_id bigint REFERENCES event_links(id) ON DELETE SET NULL,
  confidence           real NOT NULL,
  added_at             timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (thread_id, event_id)
);
CREATE INDEX thread_members_event_idx ON thread_members (event_id);

CREATE TABLE thread_merges (
  id          bigserial PRIMARY KEY,
  survivor_id uuid NOT NULL REFERENCES threads(id) ON DELETE CASCADE,
  absorbed_id uuid NOT NULL,                   -- deleted thread; kept for audit
  reason      jsonb NOT NULL,                  -- {"via_link_id": 123, "link_type":"cites", "confidence":0.95}
  merged_at   timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE digests (
  id               serial PRIMARY KEY,
  digest_date      date UNIQUE NOT NULL,       -- IST calendar date
  window_start     timestamptz NOT NULL,
  window_end       timestamptz NOT NULL,
  content_md       text NOT NULL,
  content_html     text NOT NULL,
  event_count      int NOT NULL,
  sent_email_at    timestamptz,
  sent_telegram_at timestamptz,
  created_at       timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE alerts (
  id          bigserial PRIMARY KEY,
  kind        alert_kind NOT NULL,
  source_id   smallint REFERENCES sources(id),
  message     text NOT NULL,
  fingerprint text NOT NULL,                   -- kind:source:yyyy-mm-dd → one alert per day per condition
  created_at  timestamptz NOT NULL DEFAULT now(),
  sent_at     timestamptz,
  resolved_at timestamptz
);
CREATE INDEX alerts_fingerprint_idx ON alerts (fingerprint, created_at DESC);

CREATE TABLE llm_calls (
  id                 bigserial PRIMARY KEY,
  event_id           uuid REFERENCES events(id) ON DELETE SET NULL,
  thread_id          uuid REFERENCES threads(id) ON DELETE SET NULL,
  purpose            text NOT NULL,            -- 'extract' | 'extract_light' | 'thread_summary' | 'probe'
  model              text NOT NULL,            -- full LiteLLM model string, e.g. 'vertex_ai/claude-haiku-4-5@20251001'
  provider           text NOT NULL,            -- LiteLLM provider prefix, e.g. 'vertex_ai', 'anthropic', 'gemini'
  mode               text NOT NULL,            -- 'sync' | 'batch'
  structured_mode    text NOT NULL,            -- 'native' (response_format json_schema) | 'prompt' (schema in prompt)
  input_tokens       int NOT NULL,
  output_tokens      int NOT NULL,
  cache_read_tokens  int NOT NULL DEFAULT 0,
  cache_write_tokens int NOT NULL DEFAULT 0,
  cost_usd           numeric(10,6) NOT NULL,
  cost_source        text NOT NULL,            -- 'litellm' (completion_cost) | 'override' (env prices) | 'none'
  latency_ms         int,
  status             text NOT NULL,            -- 'ok' | 'error' | 'schema_invalid'
  error              text,
  created_at         timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX llm_calls_created_idx ON llm_calls (created_at);

CREATE TABLE llm_batches (
  id                 serial PRIMARY KEY,
  backend            text NOT NULL,            -- 'sequential' | 'vertex' | 'anthropic' (§5.6 backfill backends)
  external_batch_id  text UNIQUE,              -- provider batch id; NULL for the sequential backend
  purpose            text NOT NULL,
  request_count      int NOT NULL,
  status             text NOT NULL,            -- 'in_progress' | 'ended' | 'failed'
  created_at         timestamptz NOT NULL DEFAULT now(),
  completed_at       timestamptz,
  results_ingested   boolean NOT NULL DEFAULT false
);

CREATE TABLE gold_items (
  id                serial PRIMARY KEY,
  event_id          uuid REFERENCES events(id) ON DELETE SET NULL,
  raw_document_hash text NOT NULL,             -- survives DB rebuilds; re-attached by hash
  url               text NOT NULL,
  expected          jsonb NOT NULL,            -- {"effective_date":"2026-04-01","effective_date_kind":"explicit",
                                               --  "applies_to":["PA","PPI_ISSUER"],"change_type":"amendment",
                                               --  "reference_number":"RBI/2025-26/28","references_out":[...]}
  labeled_by        text NOT NULL,
  labeled_at        timestamptz NOT NULL DEFAULT now(),
  notes             text
);
CREATE UNIQUE INDEX gold_items_hash_uq ON gold_items (raw_document_hash);

CREATE TABLE reviews (
  id         bigserial PRIMARY KEY,
  event_id   uuid NOT NULL REFERENCES events(id) ON DELETE CASCADE,
  field      text NOT NULL,
  old_value  jsonb,
  new_value  jsonb NOT NULL,
  reviewer   text NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE pipeline_state (
  key        text PRIMARY KEY,                 -- 'link.watermark', 'embed.watermark'
  value      jsonb NOT NULL,
  updated_at timestamptz NOT NULL DEFAULT now()
);
```

### 3.3 Access patterns and design notes

| Concern | Decision |
|---|---|
| Write-heavy | `fetch_runs` (one row per run per source ≈ 400/day), `llm_calls`. Both append-only; prune `fetch_runs` older than 90 days with a monthly job. |
| Read-heavy | `events` by `(published_at DESC, id)` for lists — cursor pagination uses this composite index; `events.search_tsv` for search; `event_embeddings` HNSW for similarity; `thread_members` by `thread_id` for timelines. |
| Denormalization | `events.thread_id` duplicates `thread_members` for the primary thread so list pages need no join. `threads.member_count`, `issuers`, `verticals`, `first/last_event_at` are recomputed on every membership change (cheap; threads are small). |
| Uniqueness | Three independent guards: `raw_documents.content_hash` (identical bytes), `events.dedup_key` (source-level identity), `events (issuer, reference_number)` (same regulatory document reached via two paths, e.g., RSS and index page). |
| Retention | `raw_documents.storage_path` and full `text` only for `retention='full'` (regulators, exchange filings). `excerpt` sources keep 300 chars. `metadata` keeps nothing but title/url (unused in v1; exists for X/LinkedIn later). |
| Invariants (enforced in code, asserted in tests) | (1) A fact-source event has at most one `thread_members` row and `events.thread_id` equals it. (2) A non-fact event never has role `root` and never appears in `thread_merges` reasons. (3) `threads.root_event_id` is a fact-source event. (4) `reference_number` non-null ⇒ at least one `reference_aliases` row with `kind='top_level'`. |

---

## 4. Source adapters

### 4.1 Adapter contract

```python
# src/regthreads/fetch/base.py
class ListingItem(BaseModel):
    external_id: str | None          # feed guid, BSE NEWSID, reddit id, or None
    title: str
    url: str                          # human landing page
    document_url: str | None          # direct PDF/HTML to download for text; None → use url
    published_at: datetime | None     # tz-aware; None → resolved later from document
    extra: dict[str, Any] = {}        # 'meant_for', 'department', 'category', 'product', 'scrip_code', 'feed_summary'

class SourceAdapter(Protocol):
    key: str
    def list_items(self, client: PoliteClient, source: Source, run: FetchRun) -> list[ListingItem]: ...
    def resolve_document(self, client: PoliteClient, item: ListingItem) -> str: ...   # returns URL to fetch bytes from
    def to_event_stub(self, item: ListingItem, raw: RawDocument, source: Source) -> EventStub: ...
    def doc_kind_for(self, item: ListingItem) -> DocKind | None: ...
```

The generic `fetch.run(source_key)` driver does: `list_items` → drop items already known (`external_id` or `document_url` present in `events.dedup_key`/`raw_documents.url`) → for each new item `resolve_document` → download via `PoliteClient` → `content_hash` dedup → write `raw_documents` (bytes to `data/raw/` only when `retention='full'`) → `to_event_stub` → insert `events` (ON CONFLICT (dedup_key) DO NOTHING) → update `fetch_runs`. Adapters contain no I/O other than through `client`.

### 4.2 `PoliteClient` (src/regthreads/fetch/http.py)

- One `httpx.Client(http2=True, timeout=httpx.Timeout(30, connect=10), follow_redirects=True)`.
- `User-Agent: regthreads/0.1 (+https://github.com/<owner>/regthreads; contact: <email from settings>)`.
- robots.txt: fetched once per domain per 24 h (`urllib.robotparser`), cached in memory and mirrored to `sources.robots_allowed`. Disallowed URL → raise `RobotsDisallowed`, source marked `degraded`, alert.
- Per-domain minimum spacing 5 s (`config.domain_min_interval_s`, Reddit 2 s), implemented with a per-domain last-request timestamp; sleeps are logged.
- Conditional GET: send `If-None-Match`/`If-Modified-Since` from the previous `fetch_runs` row; 304 → run status `skipped`.
- Retries: `tenacity` 3 attempts, exponential backoff 2–30 s, on 429/5xx/connect errors; never on 4xx other than 429.
- Circuit breaker per source: 5 consecutive failures → `sources.config.degraded_until = now + 6h`, alert `circuit_open`.
- Response size cap 25 MB; non-2xx after retries → `FetchError`.

### 4.3 Per-source specifications

Legend: **VERIFY** = confirm with `regthreads sources probe <key>` before hardcoding; the probe saves the response as a fixture under `tests/fixtures/<key>/`.

#### RBI (issuer `RBI`, source_type `regulator`, retention `full`)

| Key | fetch_kind | URL(s) | Notes |
|---|---|---|---|
| `rbi_notifications` | rss | **VERIFY** legacy `https://www.rbi.org.in/notifications_rss.xml`; RBI's own list of feeds is linked from the "RSS" item in the site footer. If the legacy feed is dead, fall back to `rbi_circular_index`. | Notifications = circulars, directions, master directions. |
| `rbi_press_releases` | rss | **VERIFY** legacy `https://www.rbi.org.in/pressreleases_rss.xml` | Press releases carry policy statements, penalties, licence grants/cancellations — the free path to private-company events. |
| `rbi_circular_index` | html_list | `https://website.rbi.org.in/web/rbi/notifications/rbi-circulars` (table columns: Circular Number, Date Of Issue, Department, Subject, Meant For). Pagination via query params (`delta`, page/start) — **VERIFY** exact names. | Authoritative structured metadata: `Meant For` → `applies_to_raw` with confidence 0.9; `Department` → relevance hint (DPSS = payments, DoR/DNBR = lending). |
| `rbi_drafts` | html_list | `https://website.rbi.org.in/web/rbi/notifications/draft-notifications` — **VERIFY** path | `doc_kind='draft'`; digest section "Drafts & consultations". |

- **Item → document.** RSS `link` → landing page (legacy `…/NotificationUser.aspx?Id=…&Mode=0` or new `…/web/rbi/-/notifications/<slug>`) → first `<a href*="rbidocs.rbi.org.in/rdocs/…/PDFs/…PDF">` or new-site `/documents/…` PDF link → download PDF as authoritative text; if no PDF, extract landing-page main text.
- **Reference numbers.** PDF header lines: `RBI/2025-26/28` (top-level) and `DOR.LRG.REC.18/03.10.001/2025-26` (departmental). Press releases: `Press Release: 2026-2027/1234` → canonical `RBI-PR/2026-27/1234`.
- **Hindi.** Skip URLs containing `/hi/` or `/hindi/`; `langdetect` on first 2,000 chars must be `en`.
- **published_at.** RSS `published` (IST) → else index table date → else PDF header date.
- **Pitfalls.** Two site generations resolve to the same documents (dedup by `reference_number` handles it). Older PDFs occasionally scanned. "Meant For" values are long comma/slash lists with parenthetical exclusions.
- **Fixtures.** `rss.xml`, `index_page1.html`, `circular.pdf`, `master_direction.pdf`, `press_release.pdf`, `landing_new_site.html`, `landing_legacy.html`.

#### SEBI (issuer `SEBI`, regulator, retention `full`)

| Key | fetch_kind | URL | Notes |
|---|---|---|---|
| `sebi_rss` | rss | `https://www.sebi.gov.in/sebirss.xml` (covers press releases, circulars, orders) | Single feed; classify by link path. |

- **doc_kind from URL path.** `/legal/circulars/` → circular; `/legal/master-circulars/` → master_circular; `/media-and-notifications/press-releases/` → press_release; `/enforcement/orders/` → order (ingest, tag `other` unless a watchlist company is named); `/reports-and-statistics/reports/` consultation papers → draft — **VERIFY** paths.
- **Item → document.** Landing page contains the circular body as HTML plus a PDF link. Use the HTML body (`div` selectors — **VERIFY**) as text; store PDF link as `pdf_url`.
- **Reference numbers.** `SEBI/HO/OIAE/OIAE_IAD-1/P/CIR/2023/131`; master circulars same pattern; older `CIR/MRD/DP/54/2017`.
- **Applies-to.** Addressee block "To, All Recognised Stock Exchanges / Depositories / Stock Brokers…".
- **Relevance.** Default `other` unless keyword gate passes (§4.8).
- **Pitfalls.** 403 on aggressive clients — spacing + UA; RSS may include Hindi press releases → language filter.

#### NPCI (issuer `NPCI`, regulator, retention `full`) — one source per product page

| Key | URL (**VERIFY** each; some are `/circular`, some `/circulars`) | `config.product` | default `applies_to` for "All Members" |
|---|---|---|---|
| `npci_upi` | `https://www.npci.org.in/what-we-do/upi/circular` | UPI | `PSP_BANK, TPAP, UPI_ISSUER_BANK, UPI_ACQUIRER` |
| `npci_rupay` | `https://www.npci.org.in/what-we-do/rupay/circulars` | RUPAY | `RUPAY_ISSUER, RUPAY_ACQUIRER` |
| `npci_imps` | `https://www.npci.org.in/what-we-do/imps/circulars` | IMPS | `IMPS_MEMBER` |
| `npci_nach` | `https://www.npci.org.in/what-we-do/nach/circulars` | NACH | `NACH_SPONSOR_BANK, NACH_DESTINATION_BANK, NACH_CORPORATE` |
| `npci_aeps` | `https://www.npci.org.in/what-we-do/aeps/circulars` | AEPS | `AEPS_MEMBER` |
| `npci_bbps` | Bharat BillPay circulars page (under NBBL) — **VERIFY** | BBPS | `BBPS_OU` |
| `npci_netc` | `https://www.npci.org.in/what-we-do/netc-fastag/circulars` | NETC | `NETC_MEMBER` (enabled: false in v1) |

- **Listing parse.** Each entry: title (often `OC 95 - Guideline on usage of UPI APIs` or `Circular No. 123 …`) + PDF href under `/PDF/npci/<product>/circular/<yyyy>/…pdf`. Compute `listing_hash` over the sorted set of hrefs; unchanged → skip. New item = href not in `raw_documents.url`. Year filters/tabs may exist — **VERIFY** and iterate them during backfill only.
- **published_at.** From listing if a date is shown; else PDF page-1 date (`25th September 2020`, `September 25, 2020`, `25.09.2020`); else `/<yyyy>/` from the path with `published_at_confidence=0.3` and the fetch date.
- **Reference numbers.** `NPCI/UPI/OC-95/2020-21`, `NPCI/UPI/OC 141A/2022-23`, `NPCI/2015-16/CTS/063` → canonical `NPCI/<PRODUCT>/OC-<num><suffix>/<fy>`. When the header is missing, build from title (`OC 95`) + `config.product` + FY from the date.
- **Addenda.** Title contains `Addendum` → `change_type='amendment'`, cited base OC becomes a `cites` + `amends` edge.
- **Applies-to.** Addressee "To, All Members, Unified Payment Interface" → product default codes; specific lists ("All PSP banks and TPAPs") map through aliases.
- **OCR.** A meaningful share of NPCI PDFs are image-only; the page-level 200-char rule triggers OCR.
- **Pitfalls.** Member-only circulars behind login (skip on 401/403 without tripping the breaker — count separately). Large PDFs (spec documents); cap 25 MB.
- **Fixtures.** Two listing snapshots taken a week apart (for change-detection tests), `oc_text.pdf`, `oc_scanned.pdf`, `addendum.pdf`.

#### BSE announcements (issuer `BSE`, source_type `exchange`, retention `full`)

| Key | fetch_kind | Endpoint (**VERIFY** all field and parameter names; unofficial) |
|---|---|---|
| `bse_announcements` | json_api | `https://api.bseindia.com/BseIndiaAPI/api/AnnGetData/w?strCat=-1&strPrevDate={YYYYMMDD}&strScrip={scrip}&strSearch=P&strToDate={YYYYMMDD}&strType=C` with headers `Referer: https://www.bseindia.com/` and the standard UA |

- **Per run:** for each enabled company with `bse_scrip_code`, query the last 3 calendar days (overlap is harmless; `external_id=NEWSID` dedups). 15 companies × 5 s ≈ 75 s.
- **Fields (VERIFY names):** `NEWSID` → `external_id`; `HEADLINE`/`NEWSSUB` → title; `CATEGORYNAME`, `SUBCATNAME` → `extra.category`; `NEWS_DT`/`DissemDT` → `published_at` (IST); `ATTACHMENTNAME` → `https://www.bseindia.com/xml-data/corpfiling/AttachLive/{ATTACHMENTNAME}` → `pdf_url` (authoritative text); `SLONGNAME` → filer company. Event `url` = the company's announcements page on bseindia.com.
- **Filtering.** Store every watchlist announcement; `relevance_score` (keywords + LLM light pass) decides digest inclusion (≥0.5). Categories like "Trading Window", "Loss of share certificates", "Investor meet intimation" are hard-dropped by a category deny-list in `config`.
- **Linking hooks.** Filer → `event_companies(relation='filer', confidence=1.0)`. Text citing an RBI/NPCI reference → `cites` + `company_response`.
- **Terms.** Phase 0 task: read BSE's Terms of Use (**VERIFY**); if automated retrieval is disallowed, set `enabled: false` and rely on newsroom feeds + RBI press releases for the company layer.
- **Breakage plan.** Endpoint changes are expected: adapter behind the interface, circuit breaker, alert, and a fixture-based test that fails loudly when field names drift.

#### Company newsroom feeds (issuer = company name, source_type `company`, retention `excerpt`)

- One `newsroom_<company_key>` source per company whose site exposes RSS/Atom. Phase 4 task: RSS autodiscovery (`<link rel="alternate" type="application/rss+xml">`) on each watchlist company's newsroom/press page via `regthreads sources discover-newsrooms`; enable only what is found. Start with `enabled: false` placeholders in YAML.
- Text handled in memory for summarization; persist title, url, 300-char excerpt, summary, references, companies.

#### Editorial (source_type `editorial`, retention `excerpt`, `is_fact_source=false`)

| Key | URL (**VERIFY**) | Notes |
|---|---|---|
| `editorial_entrackr` | `https://entrackr.com/feed/` | WordPress default feed path. |
| `editorial_medianama` | `https://www.medianama.com/feed/` (or category feed for fintech/payments if available) | Strong on policy; some items paywalled — excerpt only regardless. |
| `editorial_finshots` | `https://finshots.in/rss/` | Ghost default feed path. |
| `editorial_moneycontrol` | Moneycontrol business/banking RSS — pick from their RSS index page | `enabled: false` until verified; keyword gate essential (high volume). |
| `editorial_et` | Economic Times banking/finance or fintech section RSS — pick from their RSS index page | `enabled: false` until verified. |

- Pipeline: feed entry → keyword gate on title + feed summary (§4.8) → if passed, fetch article page → `trafilatura.extract` → text kept **in memory** → LLM light extraction (§5.8) → persist `title`, `url`, `excerpt` (first 300 chars of the *feed summary*), `summary` (own words), `references_out`, mentioned companies/issuers, `relevance_score`. No article body is ever written to disk or DB.
- Paywalled outlets (Inc42, The Ken, Morning Context) are not sources in v1.

#### Reddit (source_type `community`, retention `excerpt`, `is_fact_source=false`)

| Key | URL (**VERIFY** search-feed syntax) |
|---|---|
| `reddit_indiainvestments` | `https://www.reddit.com/r/IndiaInvestments/new/.rss` |
| `reddit_fintech` | `https://www.reddit.com/r/fintech/new/.rss` |
| `reddit_developersindia` | `https://www.reddit.com/r/developersindia/search.rss?q=UPI+OR+RBI+OR+NPCI+OR+fintech&restrict_sr=on&sort=new&t=week` |

- UA required (Reddit blocks default UAs); ≥ 2 s spacing; cadence 60 min. Atom entries: `title`, `link`, `updated`, `content` (HTML → stripped → 300-char excerpt). **Never store `author`.**
- Keyword gate on title + content; only passing posts become events. `relevance_score` from LLM light pass only if gate passed; digest shows at most 5 community items/day under "Chatter (unverified)".

### 4.4 `config/sources.yaml`

```yaml
# Every source the system knows about. `regthreads sources sync` upserts these into the DB.
# Cadence is in minutes; expected_max_gap_hours is measured in business hours for regulators.
defaults:
  user_agent: "regthreads/0.1 (+https://github.com/OWNER/regthreads; contact: CONTACT_EMAIL)"
  domain_min_interval_s: 5
  request_timeout_s: 30

sources:
  - key: rbi_notifications
    name: RBI Notifications (RSS)
    source_type: regulator
    issuer: RBI
    fetch_kind: rss
    url: https://www.rbi.org.in/notifications_rss.xml        # VERIFY
    cadence_minutes: 30
    expected_max_gap_hours: 72
    retention: full
    is_fact_source: true
    config:
      pdf_link_selector: 'a[href*="rdocs"][href$=".PDF"], a[href*="/documents/"][href$=".pdf"]'
      skip_url_patterns: ["/hi/", "/hindi/"]

  - key: rbi_press_releases
    name: RBI Press Releases (RSS)
    source_type: regulator
    issuer: RBI
    fetch_kind: rss
    url: https://www.rbi.org.in/pressreleases_rss.xml         # VERIFY
    cadence_minutes: 30
    expected_max_gap_hours: 48
    retention: full
    config:
      doc_kind: press_release

  - key: rbi_circular_index
    name: RBI Index to Circulars (HTML)
    source_type: regulator
    issuer: RBI
    fetch_kind: html_list
    url: https://website.rbi.org.in/web/rbi/notifications/rbi-circulars
    cadence_minutes: 60
    expected_max_gap_hours: 72
    retention: full
    config:
      table_selector: "table"                               # VERIFY
      columns: [circular_number, date_of_issue, department, subject, meant_for]
      pagination: {param: delta, page_size: 50}             # VERIFY

  - key: rbi_drafts
    name: RBI Draft Notifications
    source_type: regulator
    issuer: RBI
    fetch_kind: html_list
    url: https://website.rbi.org.in/web/rbi/notifications/draft-notifications   # VERIFY
    cadence_minutes: 180
    expected_max_gap_hours: 720
    retention: full
    config: {doc_kind: draft}

  - key: sebi_rss
    name: SEBI RSS (press releases, circulars, orders)
    source_type: regulator
    issuer: SEBI
    fetch_kind: rss
    url: https://www.sebi.gov.in/sebirss.xml
    cadence_minutes: 30
    expected_max_gap_hours: 48
    retention: full
    config:
      doc_kind_by_path:
        "/legal/circulars/": circular
        "/legal/master-circulars/": master_circular
        "/media-and-notifications/press-releases/": press_release
        "/enforcement/orders/": order
      body_selector: "div.circular-body, article"           # VERIFY

  - key: npci_upi
    name: NPCI UPI circulars
    source_type: regulator
    issuer: NPCI
    fetch_kind: html_list
    url: https://www.npci.org.in/what-we-do/upi/circular        # VERIFY singular/plural
    cadence_minutes: 60
    expected_max_gap_hours: 240
    retention: full
    config:
      product: UPI
      item_selector: "a[href*='/PDF/npci/upi/circular/']"    # VERIFY
      default_applies_to: [PSP_BANK, TPAP, UPI_ISSUER_BANK, UPI_ACQUIRER]
  - key: npci_rupay
    name: NPCI RuPay circulars
    source_type: regulator
    issuer: NPCI
    fetch_kind: html_list
    url: https://www.npci.org.in/what-we-do/rupay/circulars     # VERIFY
    cadence_minutes: 120
    expected_max_gap_hours: 480
    retention: full
    config: {product: RUPAY, item_selector: "a[href*='/PDF/npci/rupay/']", default_applies_to: [RUPAY_ISSUER, RUPAY_ACQUIRER]}
  - key: npci_imps
    name: NPCI IMPS circulars
    source_type: regulator
    issuer: NPCI
    fetch_kind: html_list
    url: https://www.npci.org.in/what-we-do/imps/circulars      # VERIFY
    cadence_minutes: 180
    expected_max_gap_hours: 720
    retention: full
    config: {product: IMPS, item_selector: "a[href*='/PDF/npci/imps/']", default_applies_to: [IMPS_MEMBER]}
  - key: npci_nach
    name: NPCI NACH circulars
    source_type: regulator
    issuer: NPCI
    fetch_kind: html_list
    url: https://www.npci.org.in/what-we-do/nach/circulars      # VERIFY
    cadence_minutes: 180
    expected_max_gap_hours: 720
    retention: full
    config: {product: NACH, item_selector: "a[href*='/PDF/npci/nach/']", default_applies_to: [NACH_SPONSOR_BANK, NACH_DESTINATION_BANK, NACH_CORPORATE]}
  - key: npci_aeps
    name: NPCI AePS circulars
    source_type: regulator
    issuer: NPCI
    fetch_kind: html_list
    url: https://www.npci.org.in/what-we-do/aeps/circulars      # VERIFY
    cadence_minutes: 180
    expected_max_gap_hours: 720
    retention: full
    config: {product: AEPS, item_selector: "a[href*='/PDF/npci/aeps/']", default_applies_to: [AEPS_MEMBER]}
  - key: npci_bbps
    name: Bharat BillPay circulars
    source_type: regulator
    issuer: NPCI
    fetch_kind: html_list
    url: https://www.npci.org.in/what-we-do/bharat-billpay/circulars   # VERIFY (NBBL)
    cadence_minutes: 180
    expected_max_gap_hours: 720
    retention: full
    enabled: false
    config: {product: BBPS, item_selector: "a[href$='.pdf']", default_applies_to: [BBPS_OU]}

  - key: bse_announcements
    name: BSE corporate announcements (watchlist)
    source_type: exchange
    issuer: BSE
    fetch_kind: json_api
    url: https://api.bseindia.com/BseIndiaAPI/api/AnnGetData/w   # VERIFY; unofficial
    cadence_minutes: 20
    expected_max_gap_hours: 120
    retention: full
    config:
      headers: {Referer: "https://www.bseindia.com/"}
      params: {strCat: "-1", strSearch: "P", strType: "C"}
      date_param_from: strPrevDate
      date_param_to: strToDate
      scrip_param: strScrip
      lookback_days: 3
      attachment_base: https://www.bseindia.com/xml-data/corpfiling/AttachLive/   # VERIFY
      field_map: {id: NEWSID, headline: HEADLINE, subject: NEWSSUB, category: CATEGORYNAME,
                  subcategory: SUBCATNAME, date: NEWS_DT, attachment: ATTACHMENTNAME, company: SLONGNAME}   # VERIFY
      category_denylist: ["Trading Window", "Loss of Share Certificates", "Investor Meet", "Analyst Meet",
                          "Newspaper Publication", "Change in Directors", "Record Date"]
      active_hours_ist: {start: 9, end: 20}
      active_days: [mon, tue, wed, thu, fri]

  - key: editorial_entrackr
    name: Entrackr
    source_type: editorial
    issuer: Entrackr
    fetch_kind: rss
    url: https://entrackr.com/feed/                          # VERIFY
    cadence_minutes: 60
    expected_max_gap_hours: 72
    retention: excerpt
    is_fact_source: false
  - key: editorial_medianama
    name: Medianama
    source_type: editorial
    issuer: Medianama
    fetch_kind: rss
    url: https://www.medianama.com/feed/                     # VERIFY
    cadence_minutes: 60
    expected_max_gap_hours: 72
    retention: excerpt
    is_fact_source: false
  - key: editorial_finshots
    name: Finshots
    source_type: editorial
    issuer: Finshots
    fetch_kind: rss
    url: https://finshots.in/rss/                            # VERIFY
    cadence_minutes: 120
    expected_max_gap_hours: 96
    retention: excerpt
    is_fact_source: false
  - key: editorial_moneycontrol
    name: Moneycontrol (banking/finance)
    source_type: editorial
    issuer: Moneycontrol
    fetch_kind: rss
    url: REPLACE_WITH_FEED_FROM_MONEYCONTROL_RSS_INDEX        # VERIFY
    cadence_minutes: 60
    expected_max_gap_hours: 48
    retention: excerpt
    is_fact_source: false
    enabled: false
  - key: editorial_et
    name: Economic Times (banking/fintech)
    source_type: editorial
    issuer: Economic Times
    fetch_kind: rss
    url: REPLACE_WITH_FEED_FROM_ET_RSS_INDEX                  # VERIFY
    cadence_minutes: 60
    expected_max_gap_hours: 48
    retention: excerpt
    is_fact_source: false
    enabled: false

  - key: reddit_indiainvestments
    name: r/IndiaInvestments
    source_type: community
    issuer: Reddit
    fetch_kind: rss
    url: https://www.reddit.com/r/IndiaInvestments/new/.rss
    cadence_minutes: 60
    expected_max_gap_hours: 48
    retention: excerpt
    is_fact_source: false
    config: {domain_min_interval_s: 2, drop_fields: [author], keyword_gate: true}
  - key: reddit_fintech
    name: r/fintech
    source_type: community
    issuer: Reddit
    fetch_kind: rss
    url: https://www.reddit.com/r/fintech/new/.rss
    cadence_minutes: 60
    expected_max_gap_hours: 72
    retention: excerpt
    is_fact_source: false
    config: {domain_min_interval_s: 2, drop_fields: [author], keyword_gate: true}
  - key: reddit_developersindia
    name: r/developersindia (fintech search)
    source_type: community
    issuer: Reddit
    fetch_kind: rss
    url: "https://www.reddit.com/r/developersindia/search.rss?q=UPI+OR+RBI+OR+NPCI+OR+fintech&restrict_sr=on&sort=new&t=week"   # VERIFY
    cadence_minutes: 120
    expected_max_gap_hours: 168
    retention: excerpt
    is_fact_source: false
    config: {domain_min_interval_s: 2, drop_fields: [author], keyword_gate: true}
```

### 4.5 `config/watchlist.yaml`

```yaml
# Listed fintechs tracked on BSE. Scrip codes: VERIFY each on bseindia.com before enabling.
# regulated_as uses entity_types codes and drives company_response linking (§6.4).
companies:
  - {key: paytm,      name: "One97 Communications (Paytm)",   aliases: ["Paytm", "One97", "Paytm Payments Services"], bse_scrip_code: "543396", nse_symbol: PAYTM,      vertical: payments, regulated_as: [PA, TPAP, PPI_ISSUER]}
  - {key: pbfintech,  name: "PB Fintech (Policybazaar, Paisabazaar)", aliases: ["PB Fintech", "Policybazaar", "Paisabazaar"], bse_scrip_code: "543390", nse_symbol: POLICYBZR, vertical: lending, regulated_as: [LSP]}
  - {key: mobikwik,   name: "One MobiKwik Systems",           aliases: ["MobiKwik"], bse_scrip_code: "544305", nse_symbol: MOBIKWIK, vertical: payments, regulated_as: [PPI_ISSUER, TPAP, PA]}
  - {key: zaggle,     name: "Zaggle Prepaid Ocean Services",  aliases: ["Zaggle"], bse_scrip_code: "543985", nse_symbol: ZAGGLE, vertical: payments, regulated_as: [PPI_ISSUER]}
  - {key: fino,       name: "Fino Payments Bank",             aliases: ["Fino"], bse_scrip_code: "543386", nse_symbol: FINOPB, vertical: payments, regulated_as: [PAYMENTS_BANK]}
  - {key: infibeam,   name: "Infibeam Avenues (CCAvenue)",    aliases: ["Infibeam", "CCAvenue"], bse_scrip_code: "539807", nse_symbol: INFIBEAM, vertical: payments, regulated_as: [PA]}
  - {key: angelone,   name: "Angel One",                      aliases: ["Angel One", "Angel Broking"], bse_scrip_code: "543235", nse_symbol: ANGELONE, vertical: other, regulated_as: [STOCK_BROKER]}
  - {key: fivepaisa,  name: "5paisa Capital",                 aliases: ["5paisa"], bse_scrip_code: "540776", nse_symbol: 5PAISA, vertical: other, regulated_as: [STOCK_BROKER]}
  - {key: kfintech,   name: "KFin Technologies",              aliases: ["KFin", "KFintech"], bse_scrip_code: "543720", nse_symbol: KFINTECH, vertical: other, regulated_as: [RTA]}
  - {key: cams,       name: "Computer Age Management Services", aliases: ["CAMS"], bse_scrip_code: "543232", nse_symbol: CAMS, vertical: other, regulated_as: [RTA, NBFC_AA]}
  - {key: groww,      name: "Groww (Billionbrains Garage Ventures)", aliases: ["Groww"], bse_scrip_code: "VERIFY", nse_symbol: GROWW, vertical: other, regulated_as: [STOCK_BROKER, TPAP]}
  - {key: pinelabs,   name: "Pine Labs",                      aliases: ["Pine Labs"], bse_scrip_code: "VERIFY", nse_symbol: PINELABS, vertical: payments, regulated_as: [PA, PPI_ISSUER]}
  - {key: northernarc, name: "Northern Arc Capital",          aliases: ["Northern Arc"], bse_scrip_code: "544234", nse_symbol: NORTHARC, vertical: lending, regulated_as: [NBFC]}
  - {key: fusion,     name: "Fusion Finance",                 aliases: ["Fusion Micro Finance", "Fusion Finance"], bse_scrip_code: "543652", nse_symbol: FUSION, vertical: lending, regulated_as: [NBFC_MFI]}
  # Private companies (no exchange feed) still surface through RBI press releases and editorial mentions:
  - {key: razorpay,   name: "Razorpay",   aliases: ["Razorpay"],  vertical: payments, regulated_as: [PA, NBFC]}
  - {key: phonepe,    name: "PhonePe",    aliases: ["PhonePe"],   vertical: payments, regulated_as: [TPAP, PA, PPI_ISSUER]}
  - {key: cred,       name: "CRED",       aliases: ["CRED"],      vertical: lending,  regulated_as: [TPAP, LSP]}
  - {key: juspay,     name: "Juspay",     aliases: ["Juspay"],    vertical: payments, regulated_as: [PA]}
  - {key: cashfree,   name: "Cashfree Payments", aliases: ["Cashfree"], vertical: payments, regulated_as: [PA]}
```

### 4.6 `config/entity_types.yaml` (applies-to vocabulary; extend as unmapped phrases appear in `applies_to_raw`)

```yaml
entity_types:
  # RBI — banks
  - {code: RE_ALL,          regulator: RBI,  label: "All regulated entities",            aliases: ["all regulated entities", "regulated entities", "all res", "res"]}
  - {code: SCB,             regulator: RBI,  label: "Scheduled Commercial Banks",        aliases: ["scheduled commercial banks", "all scheduled commercial banks", "all commercial banks", "commercial banks"]}
  - {code: PAYMENTS_BANK,   regulator: RBI,  label: "Payments Banks",                    aliases: ["payments banks", "payment banks"], parent_code: SCB}
  - {code: SFB,             regulator: RBI,  label: "Small Finance Banks",               aliases: ["small finance banks"], parent_code: SCB}
  - {code: RRB,             regulator: RBI,  label: "Regional Rural Banks",              aliases: ["regional rural banks", "rrbs"], parent_code: SCB}
  - {code: LAB,             regulator: RBI,  label: "Local Area Banks",                  aliases: ["local area banks", "labs"], parent_code: SCB}
  - {code: UCB,             regulator: RBI,  label: "Primary (Urban) Co-operative Banks", aliases: ["primary (urban) co-operative banks", "urban co-operative banks", "ucbs"]}
  - {code: STCB_DCCB,       regulator: RBI,  label: "State and District Central Co-operative Banks", aliases: ["state co-operative banks", "district central co-operative banks", "stcbs", "dccbs"]}
  - {code: AD_BANK,         regulator: RBI,  label: "Authorised Dealer Category-I banks", aliases: ["authorised dealer category-i banks", "authorised dealer category - i banks", "ad category-i banks", "authorised banks", "authorised persons"]}
  # RBI — non-banks (lending)
  - {code: NBFC,            regulator: RBI,  label: "Non-Banking Financial Companies",   aliases: ["non-banking financial companies", "nbfcs", "all nbfcs", "non banking financial companies"]}
  - {code: NBFC_MFI,        regulator: RBI,  label: "NBFC-MFIs",                         aliases: ["nbfc-mfis", "microfinance institutions"], parent_code: NBFC}
  - {code: NBFC_P2P,        regulator: RBI,  label: "NBFC-P2P lending platforms",        aliases: ["nbfc-p2p", "peer to peer lending platforms", "p2p lending platforms"], parent_code: NBFC}
  - {code: NBFC_AA,         regulator: RBI,  label: "NBFC-Account Aggregators",          aliases: ["nbfc-account aggregator", "account aggregators", "nbfc-aa"], parent_code: NBFC}
  - {code: HFC,             regulator: RBI,  label: "Housing Finance Companies",         aliases: ["housing finance companies", "hfcs"]}
  - {code: ARC,             regulator: RBI,  label: "Asset Reconstruction Companies",    aliases: ["asset reconstruction companies", "arcs"]}
  - {code: CIC,             regulator: RBI,  label: "Credit Information Companies",      aliases: ["credit information companies", "cics", "credit bureaus"]}
  - {code: LSP,             regulator: RBI,  label: "Lending Service Providers",         aliases: ["lending service providers", "lsps"]}
  # RBI — payments
  - {code: PSO,             regulator: RBI,  label: "Payment System Operators",          aliases: ["payment system operators", "authorised payment system operators", "psos", "payment system providers", "payment system participants"]}
  - {code: PA,              regulator: RBI,  label: "Payment Aggregators",               aliases: ["payment aggregators", "pas", "payment aggregator", "pa-cb", "pa-p", "payment aggregators - cross border"], parent_code: PSO}
  - {code: PG,              regulator: RBI,  label: "Payment Gateways",                  aliases: ["payment gateways", "pgs"]}
  - {code: PPI_ISSUER,      regulator: RBI,  label: "Prepaid Payment Instrument Issuers", aliases: ["prepaid payment instrument issuers", "ppi issuers", "authorised non-bank ppi issuers", "ppi"], parent_code: PSO}
  - {code: CARD_NETWORK,    regulator: RBI,  label: "Card Networks",                     aliases: ["card networks", "authorised card payment networks", "card payment networks"], parent_code: PSO}
  - {code: CARD_ISSUER,     regulator: RBI,  label: "Card issuers",                      aliases: ["card issuers", "card-issuers", "credit card issuers", "card issuing banks"]}
  - {code: ATM_WLAO,        regulator: RBI,  label: "White Label ATM Operators",         aliases: ["white label atm operators", "wlaos"], parent_code: PSO}
  - {code: BBPS_OU,         regulator: RBI,  label: "Bharat Bill Payment Operating Units", aliases: ["bharat bill payment operating units", "bbpous", "bbpou"], parent_code: PSO}
  - {code: TREDS,           regulator: RBI,  label: "TReDS platform operators",          aliases: ["treds", "trade receivables discounting system"], parent_code: PSO}
  # NPCI membership roles
  - {code: PSP_BANK,        regulator: NPCI, label: "UPI PSP banks",                     aliases: ["psp banks", "payment service provider banks", "psps"]}
  - {code: TPAP,            regulator: NPCI, label: "Third-Party Application Providers", aliases: ["third party application providers", "third party app providers", "tpaps", "tpap"]}
  - {code: UPI_ISSUER_BANK, regulator: NPCI, label: "UPI issuer banks",                  aliases: ["issuer banks", "issuing banks", "remitter banks"]}
  - {code: UPI_ACQUIRER,    regulator: NPCI, label: "UPI acquiring banks / merchant acquirers", aliases: ["acquiring banks", "acquirers", "beneficiary banks", "merchant acquirers"]}
  - {code: RUPAY_ISSUER,    regulator: NPCI, label: "RuPay issuing members",             aliases: ["rupay issuers", "issuing members"]}
  - {code: RUPAY_ACQUIRER,  regulator: NPCI, label: "RuPay acquiring members",           aliases: ["rupay acquirers", "acquiring members"]}
  - {code: IMPS_MEMBER,     regulator: NPCI, label: "IMPS members",                      aliases: ["imps members"]}
  - {code: NACH_SPONSOR_BANK, regulator: NPCI, label: "NACH sponsor banks",              aliases: ["sponsor banks"]}
  - {code: NACH_DESTINATION_BANK, regulator: NPCI, label: "NACH destination banks",      aliases: ["destination banks"]}
  - {code: NACH_CORPORATE,  regulator: NPCI, label: "NACH corporate users",              aliases: ["corporate users", "corporates"]}
  - {code: AEPS_MEMBER,     regulator: NPCI, label: "AePS members",                      aliases: ["aeps members"]}
  - {code: NETC_MEMBER,     regulator: NPCI, label: "NETC members",                      aliases: ["netc members"]}
  # SEBI intermediaries
  - {code: STOCK_BROKER,    regulator: SEBI, label: "Stock brokers",                     aliases: ["stock brokers", "trading members", "all stock brokers"]}
  - {code: STOCK_EXCHANGE,  regulator: SEBI, label: "Recognised stock exchanges",        aliases: ["recognised stock exchanges", "stock exchanges", "miis", "market infrastructure institutions"]}
  - {code: CLEARING_CORP,   regulator: SEBI, label: "Clearing corporations",             aliases: ["clearing corporations"]}
  - {code: DEPOSITORY,      regulator: SEBI, label: "Depositories",                      aliases: ["depositories", "nsdl", "cdsl"]}
  - {code: DP,              regulator: SEBI, label: "Depository participants",           aliases: ["depository participants", "dps"]}
  - {code: MF_AMC,          regulator: SEBI, label: "Mutual funds / AMCs",               aliases: ["mutual funds", "asset management companies", "amcs"]}
  - {code: RTA,             regulator: SEBI, label: "Registrars to an issue and share transfer agents", aliases: ["registrars to an issue", "share transfer agents", "rtas"]}
  - {code: KRA,             regulator: SEBI, label: "KYC Registration Agencies",         aliases: ["kyc registration agencies", "kras"]}
  - {code: IA,              regulator: SEBI, label: "Investment advisers",               aliases: ["investment advisers", "investment advisors", "ias"]}
  - {code: RA,              regulator: SEBI, label: "Research analysts",                 aliases: ["research analysts"]}
  - {code: OBPP,            regulator: SEBI, label: "Online bond platform providers",    aliases: ["online bond platform providers", "obpps"]}
  - {code: PORTFOLIO_MANAGER, regulator: SEBI, label: "Portfolio managers",              aliases: ["portfolio managers"]}
  - {code: AIF,             regulator: SEBI, label: "Alternative investment funds",      aliases: ["alternative investment funds", "aifs"]}
```

### 4.7 Applies-to expansion rule

`SCB` in an RBI addressee block implies `PAYMENTS_BANK, SFB, RRB, LAB` unless the block says `(excluding …)`; exclusions are parsed into `applies_to_exclusions` and removed from the expansion. Storage keeps the codes *as written* (`SCB`) plus exclusions; the API's `applies_to` filter expands parents at query time (`SCB` matches a query for `PAYMENTS_BANK` unless excluded). NPCI "All Members" maps to the product's `default_applies_to`.

### 4.8 `config/keywords.yaml` (relevance and vertical tagging)

```yaml
# Scoring: score_v = sum(weights of matched terms for vertical v) capped at 1.0. A term matches on
# word boundaries, case-insensitive, over title + first 4,000 chars of text (+ meant_for/department for RBI).
# verticals = {v : score_v >= 0.4}; if empty → ['other']. relevance_score = max(score_v).
# Negative terms subtract from ALL verticals. Department hints are additive.
payments:
  high:   ["upi", "unified payments interface", "prepaid payment instrument", "ppi", "payment aggregator", "payment gateway",
           "card network", "tokenisation", "tokenization", "card-on-file", "bharat bill", "bbps", "imps", "nach", "e-mandate",
           "aeps", "netc", "fastag", "rupay", "payment system operator", "pss act", "payment and settlement systems act",
           "merchant discount rate", "mdr", "interchange", "cross-border payment", "pa-cb", "cbdc", "e-rupee", "digital rupee",
           "payments bank", "white label atm", "qr code", "recurring transaction", "additional factor of authentication"]
  medium: ["credit card", "debit card", "wallet", "merchant", "payment", "settlement", "rtgs", "neft", "remittance",
           "chargeback", "dispute", "fraud", "otp", "authentication", "kyc", "video kyc", "aadhaar", "account aggregator"]
  weights: {high: 0.5, medium: 0.2}
lending:
  high:   ["digital lending", "lending service provider", "lsp", "default loss guarantee", "fldg", "co-lending",
           "nbfc", "non-banking financial company", "microfinance", "mfi", "p2p lending", "peer to peer", "credit information company",
           "cic", "credit bureau", "key facts statement", "kfs", "penal charges", "penal interest", "buy now pay later", "bnpl",
           "loan app", "recovery agent", "fair practices code", "housing finance", "gold loan", "securitisation", "arc",
           "asset reconstruction", "scale based regulation", "sbr"]
  medium: ["loan", "credit", "borrower", "interest rate", "npa", "provisioning", "unsecured", "personal loan", "underwriting",
           "kyc", "account aggregator", "cersai", "priority sector"]
  weights: {high: 0.5, medium: 0.2}
negative:
  terms:  ["foreign exchange management act", "fema", "a.p. (dir series)", "government securities", "treasury bills",
           "auction", "ways and means advances", "state government", "currency management", "banknote", "coin",
           "rbi bulletin", "speech", "memorial lecture", "bank holiday", "appointment of", "tender", "museum",
           "external commercial borrowing", "liberalised remittance scheme"]
  weight: -0.4
department_hints:   # RBI index "Department" column
  "Department of Payment and Settlement Systems": {payments: 0.5}
  "Department of Regulation": {lending: 0.3, payments: 0.1}
  "Department of Supervision": {lending: 0.2, payments: 0.2}
  "Fintech Department": {payments: 0.4, lending: 0.4}
  "Consumer Education and Protection Department": {payments: 0.2, lending: 0.2}
  "Foreign Exchange Department": {payments: -0.3, lending: -0.3}
  "Financial Markets Regulation Department": {payments: -0.3, lending: -0.3}
applies_to_hints:
  ad_bank_only: {payments: -0.5, lending: -0.5}     # applies_to == [AD_BANK] → forex, not fintech
  any_of:
    - {codes: [PA, PG, PPI_ISSUER, PSO, CARD_NETWORK, CARD_ISSUER, PSP_BANK, TPAP, BBPS_OU], scores: {payments: 0.4}}
    - {codes: [NBFC, NBFC_MFI, NBFC_P2P, HFC, CIC, LSP, ARC], scores: {lending: 0.4}}
sebi_gate:          # SEBI items must hit one of these to leave 'other'
  terms: ["payment aggregator", "upi", "asba", "block mechanism", "online bond platform", "kyc", "kra", "account aggregator",
          "algo", "api", "fintech", "digital", "e-kyc", "aadhaar", "margin trading", "mtf"]
editorial_gate:     # editorial/community items must hit one of these to be stored at all
  terms: ["rbi", "reserve bank", "npci", "sebi", "upi", "fintech", "nbfc", "payment aggregator", "ppi", "wallet",
          "digital lending", "kyc", "circular", "master direction", "paytm", "phonepe", "razorpay", "mobikwik", "cred",
          "pine labs", "groww", "zaggle", "juspay", "cashfree", "policybazaar"]
```

---

## 5. Extraction specification

### 5.0 Identity: `dedup_key` and `content_hash`

| Source type | `dedup_key` | Fallback |
|---|---|---|
| regulator | `"{issuer}:{canonical reference_number}"` once known; until then `"{source_key}:{document_url}"` — the fetch stage inserts with the URL key, `extract-rules` re-keys to the reference form and merges on conflict (keeps the older row, links the newer raw document) | `content_hash` |
| exchange | `"BSE:{NEWSID}"` | `content_hash` |
| company / editorial / community | `"{source_key}:{feed guid or link}"` | `content_hash` |

`content_hash = sha256(bytes)` of the downloaded document. Two identical PDFs reached through different pages → one `raw_documents` row, and the second event insert fails on `(issuer, reference_number)` and is dropped (logged as `duplicate`).

### 5.1 Reference-number grammar (src/regthreads/extract/rules/refs.py)

All patterns are compiled with `re.IGNORECASE | re.VERBOSE`. Every pattern has ≥ 5 positive and ≥ 3 negative test strings in `tests/unit/test_refs.py`.

```python
# --- RBI ---
RBI_TOP = r"""\bRBI/(?:[A-Z]{2,5}/)?(?P<fy>\d{4}-\d{2,4})/(?P<seq>\d{1,4})\b"""
#   RBI/2025-26/28   RBI/FED/2025-26/29   RBI/2025-2026/27
RBI_DEPT = r"""\b(?P<ref>
    (?:A\.?P\.?\s*\(DIR\s*Series\)\s*Circular\.?\s*No\.?\s*\d{1,3})          # A.P. (DIR Series) Circular No 02 (forex; kept for completeness)
  | (?:[A-Z]{2,5}(?:\.[A-Z]{1,6}){1,5}\.?(?:\s*No\.?\s*)?[A-Z]{0,3}[\.\-\s]?\d{1,5}(?:/[\dA-Z\.\-]+)*)
  )\s*/\s*(?P<fy>\d{4}-\d{2,4})\b"""
#   DOR.LRG.REC.18/03.10.001/2025-26   CO.DIT.DCD.No.S81/01-71-110/2025-26   DPSS.CO.PD.No.1810/02.14.008/2019-20
#   FIDD.CO.LBS.BC.No.05/02.08.001/2025-26   CO.DPSS.POLC.No.S-1234/02-14-003/2024-25
RBI_PR = r"""Press\s+Release\s*:?\s*(?P<fy>\d{4}-\d{4})\s*/\s*(?P<seq>\d{1,5})"""
#   Press Release: 2016-2017/2419  → RBI-PR/2016-17/2419

# --- SEBI ---
SEBI_NEW = r"""\bSEBI/HO/(?P<path>[A-Z0-9_\-]+(?:/[A-Z0-9_\-]+)*)/CIR/(?:P/)?(?P<year>\d{4})/(?P<seq>\d{1,4})\b"""
#   SEBI/HO/OIAE/OIAE_IAD-1/P/CIR/2023/131   SEBI/HO/MIRSD/MIRSD-PoD-1/P/CIR/2022/137
SEBI_OLD = r"""\bCIR/(?P<path>[A-Z]{2,6}(?:/[A-Z]{1,6}){0,3})/(?P<seq>\d{1,4})/(?P<year>\d{4})\b"""
#   CIR/MRD/DP/54/2017
SEBI_PR = r"""\bPR\s*No\.?\s*(?P<seq>\d{1,4})\s*/\s*(?P<year>\d{4})\b"""

# --- NPCI ---
NPCI_REF = r"""\bNPCI/(?:(?P<fy1>\d{4}-\d{2})/)?(?P<product>UPI|RUPAY|IMPS|NACH|AEPS|BBPS|NETC|CTS|NFS|BHIM|\*99#)
               (?:/[A-Z]{2,8})?/(?:OC[\s\-]?)?(?P<num>\d{1,4})(?P<suffix>[A-Z]?)(?:/(?P<fy2>\d{4}-\d{2}))?\b"""
#   NPCI/UPI/OC-95/2020-21   NPCI/UPI/OC 141A/2022-23   NPCI/2015-16/CTS/063
NPCI_TITLE = r"""\b(?:OC|Operating\s+Circular)\s*[-–]?\s*(?P<num>\d{1,4})(?P<suffix>[A-Z]?)\b"""   # from listing titles
```

**Canonicalization (`canonical_ref(raw, issuer, hints)`):**
1. Uppercase; collapse whitespace to none; replace `–`/`—` with `-`; strip trailing `.,;:)`.
2. Financial year: `2025-2026` → `2025-26`; a bare `2025-26` is kept; SEBI years stay four-digit.
3. RBI top-level → `RBI/{fy}/{seq}`; RBI departmental kept verbatim after step 1 (`kind='departmental'`); RBI press release → `RBI-PR/{fy}/{seq}`.
4. SEBI → `SEBI/HO/{path}/CIR/P/{year}/{seq}` (insert `/P/` if absent; `kind='top_level'`); old style kept verbatim.
5. NPCI → `NPCI/{product}/OC-{num}{suffix}/{fy}`; if `fy` unknown, derive from `published_at` (Indian FY starts 1 April) and set `kind='short'` alias `NPCI/{product}/OC-{num}{suffix}` too.
6. Reject candidates whose `seq` > 9999 or whose FY is > current FY + 1 (OCR garbage).

**Own vs cited references.** A document's own reference is the first match within the first 600 characters of text (header region); every other match in the text is a citation → `references_out`. Each citation also captures an optional trailing date (`dated\s+(?P<d>[^\n,.;]{6,30})`) parsed with `dateparser` → `pending_references.cited_date`. Self-citations are removed.

**Master documents.** Master Directions/Circulars list rescinded circulars in an appendix; every reference in the appendix becomes `references_out` and later a `supersedes` edge — but see the guardrail in §6.6.

### 5.2 Effective-date rules (src/regthreads/extract/rules/dates.py)

Search order is top-down; the first match sets the provisional value. Dates are parsed with `dateparser` (`DATE_ORDER: DMY`, `TIMEZONE: Asia/Kolkata`, `RETURN_AS_TIMEZONE_AWARE: False`, `PREFER_DAY_OF_MONTH: first`) and must satisfy `published − 730 d ≤ date ≤ published + 1825 d`, otherwise discarded. Any date inside a citation phrase (`circular … dated <date>`) is excluded first.

| # | Pattern (case-insensitive; `<DATE>` = any parseable date) | `effective_date_kind` | `effective_date` | conf |
|---|---|---|---|---|
| 1 | `with immediate effect`, `effective immediately`, `shall come into (force\|effect) immediately`, `from the date of (this\|the) circular`, `from the date of (issue\|issuance)` | immediate | published date (IST) | 0.95 |
| 2 | `(with effect from\|w\.e\.f\.?\|effective from\|effective\|shall (come\|be) into (force\|effect) (on\|from\|with effect from)\|applicable from) <DATE>` | explicit | DATE | 0.90 |
| 3 | `(on or before\|not later than\|by\|latest by\|no later than) <DATE>` (compliance deadline) | explicit | DATE, entry `is_deadline=true` | 0.75 |
| 4 | `within (?P<n>\d+\|one\|two\|three\|six\|twelve) (days\|weeks\|months) (from\|of) the date of (this circular\|issue\|issuance)` | relative | published + n units | 0.70 |
| 5 | ≥ 2 distinct dates matched by rules 2–3, or phrase `in a phased manner` / `phase I` | phased | earliest date; all in `effective_dates[]` with `scope` = surrounding 80 chars | 0.60 |
| 6 | `doc_kind ∈ {press_release, exchange_filing, company_pr, article, post, order}` and no rule 1–5 hit | not_applicable | null | 0.90 |
| 7 | none | unknown | null | 0.20 → LLM asked; if LLM also null, `needs_review=true` |

Extension documents (`change_type='extension'`): the *new* date from rule 2/3 is the event's `effective_date`; the thread's `current_effective_date` is updated in §6.6. The original circular's own `effective_date` is never rewritten (history is preserved).

### 5.3 Applies-to rules (src/regthreads/extract/rules/applies_to.py)

1. **Locate the addressee block.** RBI/SEBI/NPCI PDFs: text between the first line matching `^\s*To,?\s*$` (or a line starting with `To,`/`To\s`) and the first line matching `^(Dear|Madam|Sir|Respected)`. RBI index rows: the `Meant For` cell. Store verbatim in `applies_to_raw`.
2. **Split** on newlines, `/`, `;`, `,`, ` and `, ` & `. Trim, lowercase, strip leading `all `/`the `.
3. **Exclusions.** Parenthetical `(excluding …)`/`(except …)`/`(other than …)` → phrases inside go to `applies_to_exclusions` via the same alias mapping.
4. **Map** each phrase to a code via exact alias match, then via longest-alias-contained-in-phrase, then via `pg_trgm` similarity ≥ 0.85 against aliases. Unmapped phrases are kept in `extraction_meta.applies_to.unmapped` and, for regulators, passed to the LLM to map onto the vocabulary.
5. **NPCI** "all members" → `sources.config.default_applies_to`.
6. **Confidence:** all phrases mapped → 0.90; ≥ 50 % mapped → 0.60; else 0.40; no block found → 0.10 (LLM decides).

### 5.4 Change-type rules (src/regthreads/extract/rules/change_type.py)

Cues are checked on the title first (confidence 0.80) then the first 1,500 characters of text (0.60):

| Order | `change_type` | Cues |
|---|---|---|
| 1 | extension | `extension of (timeline\|time\|deadline\|date\|implementation)`, `extended (till\|to\|up to)`, `deferral`, `deferred`, `additional time` |
| 2 | withdrawal | `withdrawal`, `withdrawn`, `rescind`, `rescinded`, `repeal`, `stands? withdrawn`, `discontinu` |
| 3 | clarification | `clarification`, `clarif`, `frequently asked questions`, `\bfaqs?\b` |
| 4 | amendment | `amendment`, `amended`, `modification`, `partial modification`, `addendum`, `revised`, `review of`, `substitut`, `in supersession of` (also sets `supersedes` intent) |
| 5 | new | otherwise. `doc_kind ∈ {master_direction, master_circular}` → `new` with supersession list handled by §6. |

If `change_type ∈ {amendment, extension, withdrawal, clarification}` and `references_out` is empty after rules and LLM, set `needs_review=true` with reason `modifier_without_target`.

### 5.5 Relevance and verticals (src/regthreads/extract/rules/relevance.py)

Implements §4.8 exactly: term scores + department hints + applies-to hints + negative terms → `score_payments`, `score_lending` ∈ [0, 1]; `verticals = {v | score_v ≥ 0.4}` or `{other}`; `relevance_score = max(score_v)`. SEBI items additionally need a `sebi_gate` hit. Editorial/community items need an `editorial_gate` hit to be stored at all. Rules-undecided band (any score in 0.25–0.55) is sent to the LLM for a decision; the LLM's verticals override rules only inside that band.

### 5.6 LLM extraction — full spec (src/regthreads/extract/llm/)

**Provider-agnostic by design.** Every LLM request in the system goes through `litellm.completion()` in `extract/llm/client.py`. The model is a LiteLLM model string in config (`<provider>/<model>`), so moving between Claude on Vertex AI, Gemini on Vertex AI, the Anthropic API, Bedrock or any other LiteLLM-supported provider is a `.env` change, not a code change. No provider SDK is imported anywhere in the codebase (invariant §13.4-7). Prompts, schemas and the merge policy are model-agnostic; the gold-set eval (§11.2) is how a model is chosen. Docs (**VERIFY** against the installed LiteLLM version): https://docs.litellm.ai/docs/providers/vertex_partner (Claude on Vertex), https://docs.litellm.ai/docs/providers/vertex (Gemini on Vertex), https://docs.litellm.ai/docs/completion/json_mode , https://docs.litellm.ai/docs/completion/prompt_caching , https://docs.litellm.ai/docs/completion/token_usage .

**Settings** (`.env`):

| Variable | Meaning |
|---|---|
| `LLM_MODEL` | LiteLLM model string for extraction. First deployment target: **Claude Haiku 4.5 on Vertex AI**, e.g. `vertex_ai/claude-haiku-4-5@20251001` — **VERIFY** the exact id in Vertex Model Garden, that the model is enabled for the project, and that it is served in `VERTEXAI_LOCATION` (Claude on Vertex is commonly served from `us-east5`; check the region list). Alternative on the same credentials: `vertex_ai/gemini-2.5-flash` (**VERIFY** current name). |
| `LLM_MODEL_LIGHT` | Cheaper model for §5.8 light extraction and §5.7 thread summaries; defaults to `LLM_MODEL` (e.g. `vertex_ai/gemini-2.5-flash-lite` — **VERIFY**). |
| `LLM_FALLBACK_MODELS` | Comma-separated LiteLLM model strings tried after repeated provider errors (LiteLLM `fallbacks`). The model actually used is stored in `llm_calls.model`. |
| `GOOGLE_APPLICATION_CREDENTIALS`, `VERTEXAI_PROJECT`, `VERTEXAI_LOCATION` | Vertex AI auth: path to a service-account JSON key (role **Vertex AI User**) mounted read-only into the containers, GCP project id, region. LiteLLM reads these itself; application code never touches them. Any other provider uses its own LiteLLM variables (`ANTHROPIC_API_KEY`, `GEMINI_API_KEY`, …) the same way. |
| `LLM_STRUCTURED_OUTPUT` | `auto` (default) / `native` / `prompt`. `auto` uses `response_format` JSON schema when LiteLLM reports native support for the model (`litellm.supports_response_schema(model)` — **VERIFY** helper name), otherwise embeds the schema in the system prompt. Pydantic validates in both modes. |
| `LLM_ENABLE_PROMPT_CACHE` | `true` → attach `cache_control: {"type":"ephemeral"}` to the shared system prompt block. LiteLLM honours this marker for Anthropic, Bedrock Claude, Vertex Claude and Vertex/AI-Studio Gemini and ignores it elsewhere. Best-effort: a caching-related provider error disables caching for the rest of the run and the call is retried once without it. |
| `LLM_MAX_INPUT_CHARS=24000`, `LLM_MAX_OUTPUT_TOKENS=1200`, `LLM_TEMPERATURE=0`, `LLM_TIMEOUT_S=120`, `LLM_NUM_RETRIES=3` | Request shaping. |
| `LLM_DAILY_BUDGET_USD=0.50`, `LLM_MONTHLY_BUDGET_USD=10` | Hard caps (§ Budget below). |
| `LLM_PRICE_INPUT_PER_MTOK`, `LLM_PRICE_OUTPUT_PER_MTOK` | Optional price overrides, used only when LiteLLM's price map has no entry for the model. |
| `LLM_BATCH_BACKEND` | `sequential` (default, any provider) / `vertex` / `anthropic` — see Backfill below. `LLM_BACKFILL_RPM=20` throttles the sequential backend. |

**Input assembly.** `text_window = text[:20000] + "\n[…]\n" + text[-4000:]` when longer than 24,000 chars (effective-date clauses often sit at the end). Prepend a metadata header: source key, issuer, doc_kind (rules), title, published_at, `applies_to_raw`, rules' provisional values with their confidences, and the RBI index `department`/`meant_for` when available.

**Request (sync path).**

```python
import json, litellm
from litellm import completion, completion_cost

def call_llm(*, purpose: str, model: str, system_text: str, user_block: str, schema: dict) -> tuple[dict, LlmUsage]:
    system_content = [{"type": "text", "text": system_text}]
    if settings.llm_enable_prompt_cache and caps.supports_prompt_caching(model):
        system_content[0]["cache_control"] = {"type": "ephemeral"}   # cached across calls; ignored by providers without caching
    mode = caps.structured_mode(model)                               # 'native' | 'prompt' per LLM_STRUCTURED_OUTPUT
    if mode == "prompt":
        system_content.append({"type": "text",
                               "text": "Return ONLY a JSON object that validates against this JSON schema:\n" + json.dumps(schema)})
    kwargs = dict(
        model=model,
        messages=[{"role": "system", "content": system_content},
                  {"role": "user", "content": user_block}],
        temperature=settings.llm_temperature,
        max_tokens=settings.llm_max_output_tokens,
        timeout=settings.llm_timeout_s,
        num_retries=settings.llm_num_retries,
        fallbacks=settings.llm_fallback_models or None,
    )
    if mode == "native":
        kwargs["response_format"] = {"type": "json_schema",
                                     "json_schema": {"name": purpose, "schema": schema, "strict": True}}
    t0 = time.monotonic()
    resp = completion(**kwargs)                                      # LiteLLM routes to the provider named by the model prefix
    payload = json.loads(strip_code_fences(resp.choices[0].message.content))
    usage = LlmUsage.from_response(resp, model=resp.model or model, mode=mode,
                                   cost=resolve_cost(resp, model), latency_ms=int((time.monotonic()-t0)*1000))
    return payload, usage
```

Vertex-specific parameters (`vertex_project`, `vertex_location`, `vertex_credentials`) are supplied by LiteLLM from the environment; the code passes none of them and contains no provider branches outside `caps.py` and the optional batch backends.

**Capability probing (`extract/llm/caps.py`).** Resolved once per process per model and cached: `provider = model.split("/")[0]`; `supports_response_schema`, `supports_prompt_caching`, `has_price = model in litellm.model_cost`. Results are also printed by `regthreads llm probe` (below).

**Schema handling (`extract/llm/schemas.py`).** The Pydantic model `ExtractionResult` is the single source of truth. `EXTRACTION_SCHEMA = simplify_schema(ExtractionResult.model_json_schema(), provider)` where `simplify_schema` inlines `$defs`, keeps only `type / enum / required / properties / items / additionalProperties / description`, drops keywords providers reject (`maxLength`, `maxItems`, `minimum`, `format`, `default`, `title`), and rewrites nullable unions the way the target provider accepts them (`["string","null"]` for Anthropic-family; `type: string` + `nullable: true` for Gemini — **VERIFY** per provider with the probe). Whatever comes back is validated by Pydantic; native enforcement is an optimization, never the guarantee.

**Usage → cost (`resolve_cost`).** Tokens from `resp.usage.prompt_tokens` / `completion_tokens`; cache tokens best-effort from `usage.prompt_tokens_details.cached_tokens` or provider fields (`cache_read_input_tokens`, `cache_creation_input_tokens`) when present. `cost_usd = completion_cost(completion_response=resp)` (`cost_source='litellm'`); if LiteLLM has no price for the model, compute from the `LLM_PRICE_*` overrides (`cost_source='override'`); if neither exists, the call is recorded with `cost_source='none'` and **`extract-llm` stops** with a `budget` alert "no pricing for model" — a budget cannot be enforced blind.

**`EXTRACTION_SCHEMA`** (generated from the Pydantic model `ExtractionResult` and passed through `simplify_schema()` — see "Schema handling" above; shown here in full so the field contract is explicit):

```json
{
  "type": "object",
  "additionalProperties": false,
  "required": ["doc_kind","summary","key_changes","change_type","change_type_confidence",
               "effective_date","effective_date_kind","effective_date_confidence","effective_dates",
               "applies_to","applies_to_exclusions","applies_to_confidence","references_out",
               "verticals","relevance_score","mentions_companies","needs_review","review_reason"],
  "properties": {
    "doc_kind": {"type": "string", "enum": ["circular","master_direction","master_circular","notification","press_release","draft","faq","order","exchange_filing","company_pr","article","post"]},
    "summary": {"type": "string", "description": "2-3 sentences, plain English, what changed and for whom. Own words."},
    "key_changes": {"type": "array", "items": {"type": "string"}, "description": "Up to 5 concrete bullets: limits, dates, obligations, removals."},
    "change_type": {"type": "string", "enum": ["new","amendment","extension","withdrawal","clarification"]},
    "change_type_confidence": {"type": "number"},
    "effective_date": {"type": ["string","null"], "description": "YYYY-MM-DD or null"},
    "effective_date_kind": {"type": "string", "enum": ["explicit","immediate","relative","phased","unknown","not_applicable"]},
    "effective_date_confidence": {"type": "number"},
    "effective_dates": {"type": "array", "items": {"type": "object", "additionalProperties": false,
        "required": ["date","scope","is_deadline"],
        "properties": {"date": {"type": "string"}, "scope": {"type": "string"}, "is_deadline": {"type": "boolean"}}}},
    "applies_to": {"type": "array", "items": {"type": "string"}, "description": "Codes from the vocabulary only."},
    "applies_to_exclusions": {"type": "array", "items": {"type": "string"}},
    "applies_to_confidence": {"type": "number"},
    "references_out": {"type": "array", "items": {"type": "string"}, "description": "Cited circular/notification reference numbers exactly as written."},
    "verticals": {"type": "array", "items": {"type": "string", "enum": ["payments","lending","other"]}},
    "relevance_score": {"type": "number"},
    "mentions_companies": {"type": "array", "items": {"type": "string"}},
    "needs_review": {"type": "boolean"},
    "review_reason": {"type": ["string","null"]}
  }
}
```

**`SYSTEM_PROMPT_EXTRACT`** (`src/regthreads/extract/llm/prompts/extract_system.md`):

```
You are the extraction component of RegThreads, a monitor of Indian financial regulation for payments and lending fintechs.
You receive one official document (RBI, SEBI, NPCI circular/press release, or a stock-exchange filing) with metadata and
provisional values produced by deterministic rules. Return ONLY the JSON object required by the schema.

Rules:
1. summary: 2-3 sentences in your own words. State what changed, for whom, and by when. No preamble, no legal boilerplate.
2. key_changes: up to 5 short bullets with concrete facts (numbers, dates, obligations). Empty list if the document is
   informational only.
3. change_type: 'extension' if the document mainly moves a deadline; 'withdrawal' if it rescinds; 'clarification' if it
   explains without changing obligations; 'amendment' if it modifies an identified earlier document; otherwise 'new'.
4. effective_date: the date obligations start (or the compliance deadline if that is the only date). Use the provisional
   value unless the text contradicts it. 'immediate' when effective on issue. 'phased' when multiple start dates exist —
   list every one in effective_dates with a short scope. 'not_applicable' for press releases, filings and articles that
   impose nothing. Never invent a date. Dates must be YYYY-MM-DD.
5. applies_to: choose ONLY from the vocabulary below. Map the addressee block; if the document says "all regulated
   entities" use RE_ALL. Put exclusions in applies_to_exclusions. Do not infer entities that are merely mentioned.
6. references_out: every earlier circular/notification/direction number cited in the text, verbatim (e.g.
   "DPSS.CO.PD.No.1810/02.14.008/2019-20", "NPCI/UPI/OC-141/2021-22", "SEBI/HO/MIRSD/MIRSD-PoD-1/P/CIR/2022/137").
   Exclude the document's own number.
7. verticals: 'payments' for payment systems, PPIs, PAs, cards, UPI/NPCI products, payments banks; 'lending' for NBFCs,
   digital lending, credit information, microfinance, housing finance, recovery, KFS; both when both apply; 'other' when
   neither. relevance_score is your 0-1 confidence that a payments/lending fintech compliance officer must read this.
8. mentions_companies: company names explicitly named in the text (not regulators).
9. needs_review: true when the effective date is ambiguous, the addressee block is missing, the text is truncated/garbled
   (OCR), or a modifier document cites no target. Give a one-line review_reason.
10. Confidences are 0-1 floats reflecting how explicit the text is.

Vocabulary (code — label):
{vocabulary}
```

**Validation and merge (src/regthreads/extract/llm/merge.py).** Pydantic model mirrors the schema. Post-validation: `references_out` filtered through §5.1 grammars (unknown formats kept in `extraction_meta.llm.unrecognized_refs`), `applies_to` codes must exist in `entity_types`, dates must parse and satisfy the §5.2 window. Field-level merge policy:

| Field | Winner |
|---|---|
| `reference_number`, `reference_aliases` | rules only (LLM never sets identity) |
| `references_out` | union of rules and validated LLM refs |
| `effective_date*` | rules if `conf_rules ≥ 0.85`; else LLM if `conf_llm > conf_rules`; else rules |
| `applies_to*` | rules if `conf_rules ≥ 0.85`; else LLM (must be ⊆ vocabulary) |
| `change_type` | rules title-cue (0.80) beats LLM unless LLM conf ≥ 0.90; body-cue (0.60) loses to LLM ≥ 0.70 |
| `verticals`, `relevance_score` | rules outside the 0.25–0.55 band; LLM inside it |
| `summary`, `key_changes`, `doc_kind` (when rules null), `mentions_companies`, `needs_review` | LLM |

Every decision is written to `extraction_meta[field] = {source, confidence, alt}`. `extraction_status='llm_done'`, `extraction_model`, `extraction_version = settings.extraction_version`.

**Budget (src/regthreads/extract/llm/budget.py).** `spent_today = Σ cost_usd WHERE created_at ≥ today 00:00 IST`; same for month. Before each call: `est = (len(input)/4 × price_in + max_out × price_out) / 1e6` using LiteLLM's price map for the model (or the overrides); if `spent + est > cap` → raise `BudgetExhausted` → stage exits, alert once/day. Actual cost is recorded from `resolve_cost`. Processing order when budget is tight: regulators by `relevance_score` desc, then exchange, then editorial/community light passes.

**Backfill backends (src/regthreads/extract/llm/batch.py).** One interface, `BatchBackend.submit(events) -> batch_id` / `poll(batch_id) -> list[(event_id, payload, usage)]`, three implementations selected by `LLM_BATCH_BACKEND`:

| Backend | Works with | How | Trade-off |
|---|---|---|---|
| `sequential` (default) | any provider | runs `call_llm` oldest-first, concurrency 1, throttled to `LLM_BACKFILL_RPM`, under the daily budget; `regthreads backfill --daily-budget 5` raises the cap for the run | no batch discount; a 5,000-document backfill takes hours and may span days — acceptable |
| `vertex` (optional) | Gemini on Vertex AI | LiteLLM batch API (`litellm.create_batch(custom_llm_provider="vertex_ai", …)` with GCS input/output — **VERIFY** support for the chosen model; Claude-on-Vertex batch prediction may not be reachable through LiteLLM) | ~50 % cheaper, hours of latency, needs a GCS bucket |
| `anthropic` (optional) | `anthropic/` provider only | Anthropic Message Batches (the one place a provider-specific client may be used, behind this adapter and only when selected) | ~50 % cheaper, up to 24 h |

All backends yield the same tuples to `merge.py` with `mode='batch'`; `llm_batches` records backend, external id and status; the poller job runs every 10 min while a batch is `in_progress`.

**Retries and fallbacks.** LiteLLM `num_retries` handles 429/5xx with exponential backoff; `fallbacks` switches to the next model after repeated provider failure. A schema-invalid or empty response → one repair retry with `"Previous output failed validation: <error>"` appended to the user block → then `status='schema_invalid'`, event stays `rules_done`, `needs_review=true`.

**Model probe (`regthreads llm probe [--model X]`).** Sends one small structured request (a 200-word fixture circular) and prints: provider, model actually used, structured mode (native/prompt), whether the payload validated, cost source (litellm/override/none), cache support, latency. Writes the result to `docs/source-notes.md`. Phase 0 requires a passing probe for `LLM_MODEL` before any extraction code is written against it; the same command with `--model` is how alternative models are screened before the gold-set eval.

**Re-extraction.** Bumping `EXTRACTION_VERSION` in settings makes `extract-llm` re-process events with a lower `extraction_version`, oldest-first, within budget. Reviewed events (`extraction_status='reviewed'`) are never overwritten. Changing `LLM_MODEL` does *not* trigger re-extraction by itself; bump the version if the new model should redo history.

### 5.7 Thread summary prompt (src/regthreads/extract/llm/prompts/thread_summary.md)

Input: ordered member list (issuer, doc_kind, date, title, summary, role). Output schema `{title: string, summary: string, current_state: string, open_questions: [string]}`. Rules: ≤ 120 words; chronological; name the current effective date and what moved it; never speculate beyond the members. Regenerated only when `summary_stale=true`, at most once per thread per day, budget-gated, priority to threads with ≥ 2 issuers. Uses `LLM_MODEL_LIGHT`.

### 5.8 Light extraction for editorial/community (src/regthreads/extract/llm/prompts/extract_light.md)

Input: title + feed summary + in-memory article text (first 6,000 chars). Output schema: `{summary (≤2 sentences), references_out[], mentions_issuers[], mentions_companies[], topics[] (payments|lending|other), relevance_score, sentiment (negative|neutral|positive), is_rumour (bool)}`. `max_tokens=400`, model `LLM_MODEL_LIGHT`. Community items also get `sentiment` and `is_rumour` shown in the digest label. Nothing else from the article is persisted.

---

## 6. Linking and threads

### 6.1 Edge catalogue

| `link_type` | Direction (src → dst) | Origin | Confidence | Creation rule |
|---|---|---|---|---|
| `cites` | citing doc → cited doc | rule | 0.95 exact alias match; 0.85 trigram ≥ 0.9 on `reference_aliases.alias` **and** `cited_date` within ±3 d of dst `published_at` | every ref in `references_out` resolved through `reference_aliases` |
| `amends` / `extends` / `withdraws` / `clarifies` | modifier → base | rule | = the `cites` confidence | `change_type` ∈ {amendment, extension, withdrawal, clarification} **and** a `cites` edge exists; if several cited docs, the typed edge goes to the most recently published cited doc of the same issuer, `cites` edges go to all |
| `supersedes` | new → old | rule | 0.90 | phrase `in supersession of <ref>`; or refs listed in a Master Direction/Circular rescission appendix |
| `announces` | press release → circular/direction | rule | 0.85 | same issuer; `\|Δ published\| ≤ 3 d`; (PR text contains the circular's ref) **or** (token-Jaccard of titles ≥ 0.5 after stop-word removal) |
| `implements` | NPCI circular → RBI doc | rule / llm | 0.80 if NPCI text cites an RBI ref (also creates `cites`); 0.60 if LLM `mentions_issuers` includes RBI, RBI doc within 60 d before, cosine ≥ 0.75 | |
| `company_response` | exchange filing / company PR → regulatory doc | rule / embedding | 0.75 if filing text cites the ref; 0.55 if cosine ≥ 0.75 within 45 d **and** `companies.regulated_as ∩ dst.applies_to(expanded) ≠ ∅` | filer from `event_companies(relation='filer')` |
| `reports_on` | editorial → fact event | llm / embedding | 0.65 if LLM `references_out` resolves; 0.45 if cosine ≥ 0.78 within 30 d and shares an issuer/company mention | |
| `discusses` | community post → fact event | embedding | 0.35 if cosine ≥ 0.80 within 30 d | |
| `similar` | fact ↔ fact (undirected; store src = older) | embedding | linear map of cosine [0.80, 0.95] → [0.40, 0.60] within 30 d | suggestion only; never merges |

Thresholds live in `config/linking.yaml` so they can be tuned against the backtest without code changes.

### 6.2 Citation resolution (src/regthreads/link/citations.py)

```
for event E with references_out changed since watermark:
  for ref in E.references_out:
    T = reference_aliases[ref]                      # exact
    if not T: T = trigram_lookup(ref, ≥0.9) filtered by cited_date ±3d and issuer
    if T: upsert event_links(E→T, 'cites', conf); upsert typed edge per §6.1; resolve any pending_references(E, ref)
    else: upsert pending_references(E, ref, raw, cited_date, issuer_hint)
on new fact event T with aliases A:
  for p in pending_references where cited_ref ∈ A and resolved_event_id IS NULL:
    create edges p.citing_event → T; set resolved_event_id, resolved_at
```
Backfill runs `regthreads link resolve-pending` after each ingestion batch; unresolved pending references older than 12 months with ≥ 3 citers are listed by `regthreads link report-missing` as candidates to fetch manually.

### 6.3 Same-issuer announcement pairing (src/regthreads/link/pairing.py)

For each new `press_release` event: candidates = same issuer, `doc_kind ∈ {circular, master_direction, notification, draft}`, `|Δt| ≤ 3 d`. Score = 1.0 if any candidate ref appears in PR text; else title Jaccard (lowercased tokens minus stop-words and issuer names). Create `announces` at 0.85 for the best candidate ≥ 0.5.

### 6.4 Company mention linking (src/regthreads/link/companies.py)

Alias matching (word-boundary, case-insensitive) of `companies.aliases` over title + summary + `mentions_companies` → `event_companies(relation='mentioned', confidence 0.9 exact / 0.7 from LLM only)`. Exchange filings get `relation='filer'` from the adapter. RBI press releases naming a watchlist company (penalty, licence) get `relation='affected'` (0.9).

### 6.5 Similarity edges (src/regthreads/link/similarity.py)

Embedding text = `title + "\n" + summary` (or first 1,500 chars of text if no summary). For each newly embedded event, query HNSW for the top 20 neighbours with `published_at` within ±30 d; create edges per §6.1 thresholds; skip pairs already connected by a rule edge (rule edges dominate).

### 6.6 Thread assignment (src/regthreads/link/threads.py)

Definitions: **strong edge** = `confidence ≥ 0.8` and `link_type ∉ {similar, discusses, reports_on}` and not (`link_type='supersedes'` with `src.doc_kind ∈ {master_direction, master_circular}`). **Fact event** = `is_fact_source=true`.

```
def assign(event E):
  if E.is_fact_source:
    N = threads of fact neighbours over strong edges (both directions)
    if |N| == 0: create thread(root=E, title=E.title)
    elif |N| == 1: join
    else: survivor = oldest by created_at; move members of the others into survivor; delete others;
          log thread_merges(reason=via_link_id); refuse the merge if survivor.member_count + Σ others > 60 → keep separate, alert 'merge_refused'
    role(E) = {extension:'extension', amendment:'amendment', withdrawal:'withdrawal', clarification:'clarification'}[E.change_type]
              or 'announcement' if doc_kind=press_release or 'implementation' if issuer=NPCI and has implements edge
              or 'company_response' if source_type=exchange/company or 'root' if E is thread root else 'related'
    events.thread_id = thread.id; upsert thread_members(conf = max strong edge conf, or 1.0 for root)
  else:                                               # editorial / community leaf
    C = edges from E with conf ≥ 0.45 → target threads, ordered by conf desc
    attach to top-1 always; also to top-2 if conf ≥ 0.6 (a story can cover two threads)
    role = 'editorial' or 'community'; events.thread_id = top-1 thread
  recompute(thread): member_count, issuers, verticals (union), first/last_event_at,
    current_effective_date = effective_date of the latest-published member with role ∈ {root, amendment, extension}
      and effective_date_kind ∉ {unknown, not_applicable}  (an extension therefore overrides the root),
    current_effective_date_source_event_id accordingly, title = root title, summary_stale = true,
    status = 'settled' if current_effective_date < today − 90 d and no member in last 90 d
```
`regthreads threads rebuild` recomputes everything from scratch with union-find over strong edges (used after threshold changes and in the backtest). Deleting a thread during a merge moves `thread_members` and updates `events.thread_id` in the same transaction.

### 6.7 Illustrative thread (structure only — the specific documents are placeholders to be found in the backtest)

| Day | Event | Role | Edge that attached it |
|---|---|---|---|
| 0 | RBI Statement on Developmental and Regulatory Policies (press release) announcing a UPI/PPI policy change | announcement | `announces` → circular (Δ ≤ 3 d) |
| 0–14 | RBI DPSS circular giving effect to the policy; effective date explicit | root | — |
| 10–45 | NPCI UPI operating circular implementing the change, citing the RBI circular | implementation | `cites` + `implements` (0.95) |
| 40–90 | RBI extension circular moving the deadline | extension | `extends` (0.95) → moves `current_effective_date` |
| 30–60 | Paytm BSE filing "update on compliance with RBI directions" | company_response | `cites` (0.75) or cosine + `regulated_as ∩ applies_to` (0.55) |
| 0–60 | Entrackr / Medianama coverage | editorial | `reports_on` (0.65 via ref, else 0.45 cosine) |
| 0–60 | r/IndiaInvestments discussion | community | `discusses` (0.35), shown as "unverified chatter" |

The thread page renders this as a vertical timeline with the current effective date pinned at the top and each item labeled with its role and confidence.

---

## 7. API contract

Base path `/api/v1`. JSON only. Cursor pagination on `(published_at DESC, id DESC)`: responses carry `next_cursor` (opaque base64 of `published_at|id`); pass as `?cursor=`. `page_size` default 50, max 200. Errors follow `{"error": {"code": "...", "message": "...", "details": {...}}}`. Read endpoints need no auth (put the whole app behind HTTP basic auth via reverse proxy if exposed publicly); write endpoints require header `X-API-Key` compared in constant time to `settings.api_key`. No versioning beyond the path prefix in v1. Rate limiting: none in-app (single user); the reverse proxy limits if exposed.

```
Endpoint: GET /api/v1/events
Auth: none
Query:
  since, until: date (IST) — filters published_at
  issuer: repeatable (RBI|SEBI|NPCI|BSE|<company>|<publication>)
  source_type: repeatable
  vertical: repeatable (payments|lending|other)
  change_type: repeatable
  applies_to: repeatable entity code; parents expand (SCB matches PAYMENTS_BANK unless excluded)
  doc_kind: repeatable
  thread_id: uuid
  min_relevance: float (default 0)
  effective_from, effective_to: date — filters effective_date
  needs_review: bool
  q: free text (hybrid search; when present, results are ranked by RRF instead of date)
  cursor, page_size
Response 200:
  items: [EventSummary]   # id, issuer, source_type, doc_kind, title, url, pdf_url, published_at, effective_date,
                          # effective_date_kind, effective_date_confidence, change_type, applies_to, verticals,
                          # relevance_score, summary, thread_id, reference_number, needs_review
  next_cursor: string|null
Errors: 400 invalid filter value

Endpoint: GET /api/v1/events/{id}
Auth: none
Response 200: EventDetail = EventSummary + key_changes, effective_dates, applies_to_exclusions, applies_to_raw,
  references_out, reference_aliases, extraction_meta, excerpt, raw_text_url (/api/v1/events/{id}/text, full-retention only),
  links: [{direction: out|in, link_type, confidence, origin, evidence, other: EventSummary}],
  companies: [{key, name, relation, confidence}],
  thread: {id, title, current_effective_date, member_count} | null
Errors: 404

Endpoint: GET /api/v1/events/{id}/text
Auth: none
Response 200: text/plain (extracted text) — 404 if retention != full or text is null

Endpoint: GET /api/v1/threads
Auth: none
Query: since, until (last_event_at), status, issuer (any member), vertical, min_members (default 1), cursor, page_size
Response 200: items: [ThreadSummary]  # id, title, status, current_effective_date, member_count, issuers, verticals,
                                        # first_event_at, last_event_at, summary
Endpoint: GET /api/v1/threads/{id}
Auth: none
Response 200: ThreadDetail = ThreadSummary + root: EventSummary,
  members: [{event: EventSummary, role, confidence, attached_via: {link_type, confidence} | null}] ordered by published_at,
  effective_date_history: [{date, set_by_event_id, set_at}]
Errors: 404

Endpoint: GET /api/v1/search
Auth: none
Query: q (required), limit (default 20, max 100), since, until, vertical, issuer
Response 200: items: [{event: EventSummary, score, matched: fts|vector|both}]
  # RRF: score = Σ 1/(60 + rank_fts) + 1/(60 + rank_vec); FTS via websearch_to_tsquery('english', q);
  # vector via fastembed(q) cosine top-50
Errors: 400 empty q

Endpoint: GET /api/v1/digests            → items: [{digest_date, event_count, sent_email_at, sent_telegram_at}]
Endpoint: GET /api/v1/digests/{date}     → {digest_date, window_start, window_end, content_md, content_html, event_count}; 404
Endpoint: GET /api/v1/digests/latest     → same shape
Endpoint: GET /api/v1/sources            → items: [{key, name, source_type, issuer, enabled, cadence_minutes, health: SourceHealth}]
Endpoint: GET /api/v1/sources/{key}/health
Response 200: SourceHealth = {last_run_at, last_run_status, last_success_at, last_new_item_at, items_new_24h,
  consecutive_errors, degraded_until, is_stale, stale_since, expected_max_gap_hours}
Endpoint: GET /api/v1/stats              → {events_total, events_24h, threads_open, llm_spend_today_usd, llm_spend_month_usd,
                                            pending_extraction, needs_review, pending_references_open}
Endpoint: GET /health                    → 200 {"status":"ok","db":"ok","last_pipeline_tick": ts} | 503 when DB unreachable
                                            or last tick > 60 min ago
Endpoint: GET /feed.xml                  → Atom feed of the last 50 digest-eligible events (relevance ≥ 0.5, not 'other'),
                                            entry = title, link to /events/{id}, summary, updated=published_at, category=issuer

Endpoint: POST /api/v1/events/{id}/review
Auth: X-API-Key
Request:
  fields: object — any of effective_date, effective_date_kind, applies_to, applies_to_exclusions, change_type, verticals,
          relevance_score, summary, doc_kind, needs_review (false to clear)
  promote_to_gold: bool (default false) — writes gold_items with the corrected fields as `expected`
  reviewer: string (required)
Response 200: EventDetail (updated); extraction_status becomes 'reviewed'; each changed field logged in reviews;
  provenance in extraction_meta[field] = {source:'manual', reviewer}
Errors: 400 unknown field/invalid code, 401 bad key, 404

Endpoint: POST /api/v1/links
Auth: X-API-Key
Request: {src_event_id, dst_event_id, link_type, confidence (default 1.0), note}
Response 201: link; triggers thread assignment for both events
Errors: 400 same ids / unknown type, 401, 404

Endpoint: DELETE /api/v1/links/{id}
Auth: X-API-Key
Response 204; triggers `threads rebuild` for the affected thread(s)

Endpoint: POST /api/v1/threads/{id}/split
Auth: X-API-Key
Request: {event_ids: [uuid]}  — moves these members into a new thread rooted on the earliest fact event among them
Response 201: new ThreadDetail
Errors: 400 no fact event among ids, 401, 404

Endpoint: POST /api/v1/sources/{key}/run
Auth: X-API-Key
Response 202: {fetch_run_id}  — enqueues an immediate fetch (scheduler picks it up within 60 s via pipeline_state flag)
```

**UI pages (Jinja2 + HTMX, same process):** `/` (change-log: events list with filter sidebar; HTMX swaps the table on filter change), `/events/{id}`, `/threads` and `/threads/{id}` (timeline), `/digests` and `/digests/{date}`, `/sources` (health table with red/amber/green), `/review` (queue of `needs_review=true` with inline edit form posting to the review endpoint). No client-side framework; `static/app.css` only.

---

## 8. Digest, health and alerts

### 8.1 Digest (src/regthreads/digest/)

Window: previous digest's `window_end` → now (first run: last 24 h). Eligible events: `relevance_score ≥ 0.5` and `verticals ≠ {other}`, plus any event in a thread that has an eligible member in the window. Template `digest.md.j2`:

```
# RegThreads — {{ date_ist }} ({{ n_events }} items, {{ n_threads }} threads)

## Effective in the next 30 days
{% for t in upcoming %}- **{{ t.current_effective_date }}** — {{ t.title }} ({{ t.issuers|join(', ') }}) → /threads/{{ t.id }}
{% endfor %}

## New — payments
{% for t in threads_payments %}
### {{ t.title }}  [{{ t.issuers|join(' · ') }}] {% if t.current_effective_date %}— effective {{ t.current_effective_date }}{% endif %}
{{ t.summary or t.root.summary }}
{% for m in t.new_members %}- {{ m.role|upper }} · {{ m.event.issuer }} · {{ m.event.published_at|ist_date }} · [{{ m.event.title }}]({{ m.event.url }}){% if m.event.applies_to %} — applies to {{ m.event.applies_to|labels }}{% endif %}
{% endfor %}{% endfor %}

## New — lending
(same block)

## Drafts & consultations
{% for e in drafts %}- {{ e.issuer }} · [{{ e.title }}]({{ e.url }}) — {{ e.summary }}
{% endfor %}

## Company filings (watchlist)
{% for e in filings %}- {{ e.company_name }} · [{{ e.title }}]({{ e.url }}) — {{ e.summary }}
{% endfor %}

## Coverage
{% for e in editorial %}- {{ e.issuer }} · [{{ e.title }}]({{ e.url }}) — {{ e.summary }}
{% endfor %}

## Chatter (unverified)
{% for e in community[:5] %}- r/{{ e.subreddit }} · [{{ e.title }}]({{ e.url }}) · sentiment {{ e.sentiment }}{% if e.is_rumour %} · rumour{% endif %}
{% endfor %}

---
Pending LLM summaries: {{ pending }} · Needs review: {{ needs_review }} · Sources stale: {{ stale_sources|join(', ') or 'none' }}
LLM spend today ${{ spend_today }} / month ${{ spend_month }}
```

Rendered with `markdown` → HTML wrapped in a minimal inline-CSS template. Stored in `digests`; sent via SMTP (`SMTP_HOST/PORT/USER/PASSWORD`, `DIGEST_EMAIL_TO`) and Telegram (`TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`; Markdown split at 4,000 chars). Failures raise `digest_failure` alerts but the digest row is still written. `regthreads digest --date YYYY-MM-DD --dry-run` prints Markdown without sending.

### 8.2 Health and staleness (src/regthreads/health/)

For each enabled source, hourly:

- `consecutive_errors ≥ 5` or `degraded_until > now` → `circuit_open` (already alerted at trip time; re-alert every 24 h while open).
- `now − last_success_at > 3 × cadence` → `fetch_error` alert.
- Staleness on *new items*: `business_hours_since(last_new_item_at) > expected_max_gap_hours` → `staleness` alert. `business_hours_since` counts Mon–Fri 09:00–19:00 IST and skips dates in `config/holidays.yaml` (RBI holiday list, maintained yearly) for regulator/exchange sources; wall-clock hours for others.
- Budget: `spend_today ≥ 0.8 × cap` → `budget` warning (once/day); exhausted → `budget` alert (once/day).
- Pipeline: `pending` events older than 6 h with parse attempts exhausted → `parse_failure` (one alert listing counts).

Alerts are de-duplicated by `fingerprint = f"{kind}:{source_key}:{ist_date}"`, stored, and sent by the same Telegram/email senders. `/sources` shows the same computation live.
