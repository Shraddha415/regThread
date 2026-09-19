"""0001_initial — the §3 data model, verbatim.

Revision ID: 0001_initial
Revises:
Create Date: 2026-09-19

The two SQL blocks below are copied **verbatim** from `docs/SYSTEM_DESIGN.md` §3.1 (extensions and
enums) and §3.2 (tables and indexes). §13.3 item 2 makes that DDL the source of truth and this migration
its only executable form, so the text is deliberately not reformatted, reordered or translated into
SQLAlchemy constructs — a diff between this file and §3 should be empty. `src/regthreads/db/models.py`
mirrors it for reads and writes; when the two disagree, §3 wins.

Verified on PostgreSQL 16.15 with pgvector 0.8.6 and pg_trgm 1.6: 21 tables, 15 enum types, 59 indexes,
and `events.search_tsv` accepted as a STORED generated column.
"""

from __future__ import annotations

from alembic import op

revision = "0001_initial"
down_revision = None
branch_labels = None
depends_on = None


# --------------------------------------------------------------------------- §3.1
EXTENSIONS_AND_ENUMS = r"""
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
CREATE TYPE alert_kind         AS ENUM ('staleness','fetch_error','parse_failure','budget','digest_failure','circuit_open');
"""

# --------------------------------------------------------------------------- §3.2
TABLES_AND_INDEXES = r"""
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
"""

# Reverse dependency order for the downgrade. CASCADE would make the order irrelevant, but writing it
# out means an unexpected dependency surfaces as an error here instead of silently dropping something.
_TABLES_REVERSE = (
    "pipeline_state",
    "reviews",
    "gold_items",
    "llm_batches",
    "llm_calls",
    "alerts",
    "digests",
    "thread_merges",
    "thread_members",
    "event_links",
    "event_companies",
    "companies",
    "pending_references",
    "reference_aliases",
    "entity_types",
    "event_embeddings",
    "events",
    "threads",
    "raw_documents",
    "fetch_runs",
    "sources",
)

_ENUMS = (
    "alert_kind",
    "thread_status",
    "member_role",
    "link_origin",
    "link_type",
    "vertical",
    "extraction_status",
    "effective_date_kind",
    "doc_kind",
    "change_type",
    "text_method",
    "run_status",
    "retention_policy",
    "fetch_kind",
    "source_type",
)


def _run(sql: str) -> None:
    """Execute DDL without SQLAlchemy's bind-parameter parsing.

    `op.execute()` routes a string through `sqlalchemy.text()`, which treats `:name` as a bind
    parameter — including inside SQL comments. The §3 DDL contains
    `-- [{"date":"2027-04-01","scope":"...","is_deadline":false}]`, and `:false` there is read as a
    parameter, so `op.execute()` fails with "A value is required for bind parameter 'false'". Going
    through the driver keeps the DDL byte-for-byte identical to §3, which is the point of this file.
    """
    op.get_bind().exec_driver_sql(sql)


def upgrade() -> None:
    _run(EXTENSIONS_AND_ENUMS)
    _run(TABLES_AND_INDEXES)


def downgrade() -> None:
    for table in _TABLES_REVERSE:
        _run(f"DROP TABLE IF EXISTS {table} CASCADE")
    for enum in _ENUMS:
        _run(f"DROP TYPE IF EXISTS {enum}")
    # The extensions are database-wide. They are dropped because this database exists only for
    # RegThreads; `CREATE EXTENSION IF NOT EXISTS` on the way up makes the pair symmetric.
    _run("DROP EXTENSION IF EXISTS pg_trgm")
    _run("DROP EXTENSION IF EXISTS vector")
