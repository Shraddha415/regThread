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
| V1  | RBI notifications RSS URL | **FAIL** | 2026-09-24 | HTTP 418 to a self-identifying User-Agent |
| V2  | RBI press releases RSS URL | **FAIL** | 2026-09-24 | HTTP 418, same as V1 |
| V3  | RBI circular index: selector, pagination, "Meant For" | **FAIL** | 2026-09-24 | HTTP 418; page never retrieved, so selectors are still unknown |
| V4  | RBI drafts page path | **FAIL** | 2026-09-24 | HTTP 418 |
| V5  | RBI landing → PDF selectors (both site generations) | — | | blocked by V1-V4: no RBI page has been retrieved |
| V6  | SEBI feed paths → doc_kind; body selector | **PARTIAL** | 2026-09-24 | feed PASS, 30 items; `/enforcement/recovery-proceedings/` was unmapped and has been added; body selector still unverified (needs a landing page) |
| V7  | NPCI per-product page URLs, item selector, year tabs | **FAIL** | 2026-09-24 | 200, but the pages are React SPA shells with zero anchors — CSS selectors cannot work |
| V8  | BSE Terms of Use; endpoint, fields, attachment base | **FAIL** | 2026-09-24 | terms forbid automated collection; the official RSS feed is also 403 to a polite client. Source stays disabled |
| V9  | Watchlist scrip codes (esp. Groww, Pine Labs) | — | | |
| V10 | Editorial feed URLs | **PARTIAL** | 2026-09-24 | Medianama PASS (10), Finshots PASS (15), Entrackr 404 |
| V11 | Reddit search `.rss` params, UA, rate limits | **FAIL** | 2026-09-24 | reddit.com robots.txt disallows these paths for a generic crawler; refused by our own check |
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

---

## V8 / A-4 — BSE Terms of Use — evidence gathered; **the decision is the owner's**

Researched 2026-09-19. All quotes are from **live** BSE-served files retrieved that day, not from an
archive. Nothing was requested from the announcements endpoint itself — deciding whether calling it is
permitted is the point of this exercise.

### Where the terms actually are

`www.bseindia.com` is an Angular single-page app: every path — including `/robots.txt`,
`/static/about/website_policy.html` and `/static/about/disclaimer.htm` — returns the same 14,287-byte
shell. The policy text is compiled into BSE's own JS bundles and was read from there:

- `https://www.bseindia.com/assets/includenew/js/chunk-TO3YBWNQ.js` — Website Policies, Terms of Use, Copyright Policy
- `https://www.bseindia.com/assets/includenew/js/chunk-VKBVGCLC.js` — Disclaimer
- `https://www.bseindia.com/assets/includenew/js/main-5C6S24SS.js` — Market Data Products, RSS Feeds

No "last updated" marker is published anywhere in the text, so the version cannot be cited.

### robots.txt — **there is none**

`www.bseindia.com/robots.txt` → HTTP 200, `content-type: text/html`, byte-identical to the SPA shell.
`api.bseindia.com/robots.txt` → 301 → the same shell. Neither host serves a robots file, so the robots
channel says nothing in either direction — absence is not consent.

Noted separately: with a descriptive non-browser User-Agent the Akamai edge returned **HTTP 403 Access
Denied**; the same URL with a browser User-Agent returned 200. The edge filters by User-Agent.

### The clause that decides it

> "You should not conduct any systematic or automated data collection activities (including scraping,
> data mining, data extraction and data harvesting) on or in relation to our website without our
> express written consent."

Unqualified by volume — there is no low-traffic carve-out. Supporting clauses:

> "The Site may be used only for lawful and permitted purposes by the Users for non-commercial purposes
> only."

> "Aggregate, copy or duplicate in any manner any of the content or information available from the Site; or"

> "Take any action that imposes an unreasonable or disproportionately large load on the Site's infrastructure;"

> "Any reproduction, redistribution or transmission, for consideration or otherwise, of any such
> information contained on the Website is strictly prohibited and would constitute a breach of the laws
> of India."

Pointing the other way, the Copyright Policy expressly permits the *intake* side:

> "Users may view, print copies in hard copy and download the information for personal, non-commercial
> or educational purpose … provided full acknowledgement that the information originated from BSE's
> website is given in the copy of the material."

— but that governs *use*, not *method*, and the method is what the automated-collection clause covers.

### The finding that changes the answer: BSE publishes an official announcements feed

BSE runs a **free, official Corporate Announcements RSS feed** and describes it as being for exactly
this purpose:

> "By subscribing to BSE's RSS feeds, users can stay informed with real time updates on Corporate
> Announcements, Notices and Sensex updates — directly in their feed readers or browsers, without
> having to visit the website repeatedly."

> "Once subscribed, your feed reader will automatically retrieve and display the latest updates as they
> are published on the BSE website."

| Feed | URL |
|---|---|
| Corporate Announcements | `https://www.bseindia.com/data/xml/announcements.aspx` |
| Corporate Actions | `https://www.bseindia.com/data/XML/CorpActionFeed.aspx` |
| Board Meetings | `https://www.bseindia.com/Data/XML/BoardMeetingsFeed.aspx` |
| Financial Results | `https://www.bseindia.com/Data/XML/FinancialResultsFeed.aspx` |
| Insider Trading | `https://www.bseindia.com/Data/XML/InsiderTradingFeed.aspx` |
| Notices | `https://www.bseindia.com/data/xml/notices.xml` |

That is BSE expressly consenting to automated, repeated retrieval of corporate announcements — on a
channel it built for it.

BSE also **sells** this dataset: the Information Products Pricing Sheet
(`https://www.bseindia.com/downloads1/Information_Products_Pricing_Sheet.pdf`, last modified
2025-11-11) lists Announcements at ₹9,00,000/year continuous, ₹5,00,000/year end-of-day, and
₹12,00,000/year for a redistribution licence. A paid channel for the same data is context the owner
should weigh.

### Recommendation to the owner

**Leave `bse_announcements` disabled, and replace it with the official RSS feed.** Three reasons, in
order of weight:

1. **The official feed removes the need.** §4.3's fallback if the endpoint is disallowed was "rely on
   newsroom feeds + RBI press releases" — a real downgrade. A first-party announcements feed is a
   better source than the scrape, not a worse one, so the conservative choice now costs almost nothing.
2. **The prohibition is directly on point and has no volume exception.** "Systematic or automated data
   collection … without our express written consent" describes a 20-minute poller over 14 scrip codes
   precisely, whatever the request rate.
3. **It cannot be done politely, which contradicts this project's own rules.** The Akamai edge 403s a
   self-identifying agent, so the endpoint is only reachable by presenting a browser User-Agent and a
   forged `Referer`. NFR-4 requires a descriptive User-Agent carrying a contact address; §NFR-4 and the
   endpoint are mutually exclusive. Disguising the client would break an invariant this project holds
   for good reasons.

**Cost of the conservative choice:** the RSS feed is all-company rather than per-scrip, so watchlist
filtering moves into the adapter (match `SLONGNAME`/scrip against `companies`) instead of being done by
a query parameter. That is a small adapter change in Phase 4, not a design change.

**Not yet checked** (deliberately — it is a Phase 4 question and needs the owner's go-ahead first):
whether `announcements.aspx` is per-scrip filterable, how far back it reaches, how promptly it updates,
and what fields it carries. Fetching a feed BSE advertises for feed readers is not the disputed
activity, so this can be probed as soon as the owner says so.

### Status

| Item | Outcome |
|---|---|
| Terms located and read | **PASS** — live text, quoted above |
| robots.txt | **none exists** on either host |
| Automated collection permitted? | **No, not without express written consent** |
| `bse_announcements.enabled` | **`false`** — shipped disabled; awaiting the owner's ruling |
| Official alternative | `https://www.bseindia.com/data/xml/announcements.aspx` — free, first-party, purpose-built |
| V9 (scrip codes) | still unresolved; moot while the source is disabled |

*Not legal advice. The ruling is the owner's.*

---

## `sources probe` — 2026-09-23 21:20 IST

| Source | Row | Verdict | HTTP | Content-type | Items | Selector hits | Note |
|---|---|---|---:|---|---:|---:|---|
| `rbi_notifications` | V1 | **FAIL** |  |  |  |  | FetchError: https://www.rbi.org.in/notifications_rss.xml: HTTP 418 |
| `rbi_press_releases` | V2 | **FAIL** |  |  |  |  | FetchError: https://www.rbi.org.in/pressreleases_rss.xml: HTTP 418 |
| `rbi_circular_index` | V3 | **FAIL** |  |  |  |  | FetchError: https://website.rbi.org.in/web/rbi/notifications/rbi-circulars: HTTP 418 |
| `rbi_drafts` | V4 | **FAIL** |  |  |  |  | FetchError: https://website.rbi.org.in/web/rbi/notifications/draft-notifications: HTTP 418 |
| `sebi_rss` | V6 | **PASS** | 200 | text/xml | 30 |  |  |
| `npci_upi` | V7 | **FAIL** | 200 | text/html | 0 | 0 | configured selector matched nothing |
| `npci_rupay` | V7 | **FAIL** | 200 | text/html | 0 | 0 | configured selector matched nothing |
| `npci_imps` | V7 | **FAIL** | 200 | text/html | 0 | 0 | configured selector matched nothing |
| `npci_nach` | V7 | **FAIL** | 200 | text/html | 0 | 0 | configured selector matched nothing |
| `npci_aeps` | V7 | **FAIL** | 200 | text/html | 0 | 0 | configured selector matched nothing |
| `editorial_entrackr` | V10 | **FAIL** |  |  |  |  | FetchError: https://entrackr.com/feed/: HTTP 404 |
| `editorial_medianama` | V10 | **PASS** | 200 | application/rss+xml | 10 |  |  |
| `editorial_finshots` | V10 | **PASS** | 200 | application/rss+xml | 15 |  |  |
| `reddit_indiainvestments` | V11 | **FAIL** |  |  |  |  | RobotsDisallowed: robots.txt disallows https://www.reddit.com/r/IndiaInvestments/new/.rss |
| `reddit_fintech` | V11 | **FAIL** |  |  |  |  | RobotsDisallowed: robots.txt disallows https://www.reddit.com/r/fintech/new/.rss |
| `reddit_developersindia` | V11 | **FAIL** |  |  |  |  | RobotsDisallowed: robots.txt disallows https://www.reddit.com/r/developersindia/search.rss?q=UPI+OR+RBI+OR+NPCI+OR+fintech&restrict_sr=on&sort=new&t=week |

Not resolvable by this command: V12, V13, V14, V15, V16, V8, V9 — see the register above.

---

## V8 follow-up — BSE's **official** RSS feed is also closed to a polite client — FAIL

Checked 2026-09-24, after the Terms-of-Use research above recommended using BSE's own announcements
feed instead of the unofficial JSON endpoint.

```
GET https://www.bseindia.com/data/xml/announcements.aspx
  User-Agent: regthreads/0.1.0 (contact: <CONTACT_EMAIL>)
  -> HTTP 403

same URL, adding  Accept: application/rss+xml, application/xml;q=0.9, */*;q=0.8
  -> HTTP 403
```

The block is on the **User-Agent**, not on a missing header: the same edge returned 200 to a browser
User-Agent during the Terms-of-Use research and 403 to a self-identifying one, including on
`/robots.txt` itself.

**This corrects the recommendation recorded above.** The official feed was proposed as the compliant
alternative to the unofficial endpoint; it is not usable either, because reaching it requires
presenting a browser User-Agent, which is exactly the thing §NFR-4 forbids and the thing that made the
JSON endpoint unacceptable. There is no route to BSE data that is both technically open and consistent
with this project's own politeness rules.

**Consequence.** `bse_announcements` stays `enabled: false`, and the company layer falls back to what
§4.3 originally specified for this case: *"rely on newsroom feeds + RBI press releases for the company
layer."* No new BSE source is added.

**If the owner wants BSE coverage**, the remaining honest options are, in order of cost: ask BSE for the
"express written consent" its terms require (the Data Products line is 022 2272 8145/8159/8078); license
the feed (₹5,00,000/year end-of-day per the Nov-2025 pricing sheet); or accept the gap. Impersonating a
browser is not on the list.
