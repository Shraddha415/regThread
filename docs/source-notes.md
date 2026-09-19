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
| V12 | LiteLLM capabilities and Vertex model ids | **PARTIAL** | 2026-09-19 | library facts resolved offline; model id/region need credentials |
| V13 | fastembed model name and dimension (384) | **PASS** | 2026-09-19 | `BAAI/bge-small-en-v1.5`, dim 384, MIT |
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

---

## V12 — LiteLLM capabilities — PARTIAL (library facts resolved; model facts still need credentials)

Checked 2026-09-19 against the **installed** LiteLLM, not against documentation.

| Question (Appendix A V12) | Answer | How checked |
|---|---|---|
| Installed version | **1.101.0** | `importlib.metadata.version("litellm")` |
| `completion()` | present | `hasattr` |
| `completion_cost()` | present | `hasattr` |
| `fallbacks` kwarg | accepted by `completion()` | passed through in `client.py`; covered by a unit test |
| `supports_response_schema` | present, but on **`litellm.utils`**, not the top-level module | `hasattr(litellm, ...)` is **False**; `hasattr(litellm.utils, ...)` is True |
| `supports_prompt_caching` | same — **`litellm.utils`** only | as above |
| `litellm.model_cost` | present, 4,317 entries | `len(litellm.model_cost)` |
| `litellm.create_batch` | present (Phase 5 concern) | `hasattr` |
| Is `google-cloud-aiplatform` required? | **not required to import litellm**; whether the `vertex_ai` *route* needs it is unresolved until a real call is made | the package is not installed and `import litellm` succeeds |

### The price map is keyed inconsistently — §5.6's `has_price` check is wrong

§5.6 illustrates the capability probe as `has_price = model in litellm.model_cost`. Measured:

```
vertex_ai/ keys in model_cost      150
  ... of which claude              39   e.g. vertex_ai/claude-3-5-haiku@20241022   (prefixed)
"vertex_ai/gemini-2.5-flash" in model_cost   ->  False
"gemini-2.5-flash"           in model_cost   ->  True    (litellm_provider: vertex_ai-language-models)

litellm.get_model_info("vertex_ai/gemini-2.5-flash")
  -> {'litellm_provider': 'vertex_ai-language-models',
      'input_cost_per_token': 3e-07, 'output_cost_per_token': 2.5e-06}
litellm.cost_per_token("vertex_ai/gemini-2.5-flash", 1000, 100) -> (0.0003, 0.00025)
```

Vertex **Claude** entries carry the `vertex_ai/` prefix; Vertex **Gemini** entries do not. A literal
membership test therefore reports "no price" for a Gemini-on-Vertex model that LiteLLM prices perfectly
well — and §5.6 makes an unpriceable model a hard stop for `extract-llm`, so that check would have
blocked the exact fallback A-6 relies on if Claude is not enabled in Model Garden.

**Adopted:** `caps.py` resolves prices through `litellm.get_model_info()` inside a `try/except` and
returns the resolved per-token prices rather than a boolean. Recorded as `decision.md` D-051.

### Still unresolved — needs the owner's credentials

- the exact Vertex model id to put in `LLM_MODEL`, and whether it is enabled in this project's
  Model Garden (**V16**);
- the serving region;
- whether `response_format: json_schema` with `strict: true` is accepted on the `vertex_ai` route for
  the chosen model, and whether Gemini there wants `nullable: true` instead of a `["string","null"]`
  union — both implemented, both reported by `regthreads llm probe`;
- whether `cache_control: ephemeral` is honoured;
- whether `google-cloud-aiplatform` turns out to be required.

Run `uv run regthreads llm probe --model <candidate> --write-notes` once the service-account key is in
place; it appends its own dated block below.

---

## V13 — fastembed model name and dimension — PASS

- **Checked** 2026-09-19 with `fastembed.TextEmbedding.list_supported_models()` (fastembed 0.8.0).
  The listing is metadata only — no model download — so this check is offline-safe and does not
  conflict with §13.4-9.
- **`BAAI/bge-small-en-v1.5` is present**, with:

  | Field | Value |
  |---|---|
  | `dim` | **384** — matches `event_embeddings.embedding vector(384)` in §3.2 |
  | `license` | MIT |
  | `size_in_GB` | 0.067 (§1 says "~130 MB"; the ONNX file is about half that) |
  | `model_file` | `model_optimized.onnx` |
  | description | English, unimodal, 512-token truncation, uses prefixes for queries vs documents |

- **Adopted:** `EMBED_MODEL=BAAI/bge-small-en-v1.5`, unchanged from §13.2.
- **Two notes for Phase 3, not defects:** the model truncates at **512 tokens**, so a long circular is
  embedded from its first ~2,000 characters unless the input is chunked or the summary is embedded
  instead; and the model expects a **query prefix** for asymmetric search, which matters when
  `/search` embeds a user's query against document vectors.
- **First use downloads the model** (~67 MB) into `FASTEMBED_CACHE_PATH`. Unit tests must not embed
  anything (§13.4-9); the download belongs to a warm-up step or the first scheduler run.
