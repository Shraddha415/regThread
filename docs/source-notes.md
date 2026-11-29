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
| V1  | RBI notifications RSS URL | **PASS** | 2026-09-24 | `www.rbi.org.in/notifications_rss.xml`, 10 items — needed the User-Agent fix |
| V2  | RBI press releases RSS URL | **PASS** | 2026-09-24 | `www.rbi.org.in/pressreleases_rss.xml`, 10 items |
| V3  | RBI circular index: selector, pagination, "Meant For" | **PASS** | 2026-09-24 | `scripts/BS_CircularIndexDisplay.aspx`; `table.tablebg`, 21 rows; pagination is an ASP.NET postback, not query params |
| V4  | RBI drafts page path | **PASS** | 2026-09-24 | `scripts/DraftNotificationsGuildelines.aspx` (RBI's spelling) |
| V5  | RBI landing → PDF selectors (both site generations) | — | | one site generation only now; needs a landing-page fetch in Phase 1 |
| V6  | SEBI feed paths → doc_kind; body selector | **PARTIAL** | 2026-09-24 | feed PASS, 30 items; `/enforcement/recovery-proceedings/` was unmapped and has been added; body selector still unverified (needs a landing page) |
| V7  | NPCI per-product page URLs, item selector, year tabs | **FAIL** | 2026-09-24 | URLs resolved from NPCI's sitemap (`/circulars/<product>`) but all five return 403; no robots.txt; data endpoint unobserved |
| V8  | BSE Terms of Use; endpoint, fields, attachment base | **FAIL** | 2026-09-24 | terms forbid automated collection; the official RSS feed is also 403 to a polite client. Source stays disabled |
| V9  | Watchlist scrip codes (esp. Groww, Pine Labs) | — | | |
| V10 | Editorial feed URLs | **PASS** | 2026-09-24 | Entrackr `/rss`, Medianama, Finshots, ET banking/finance — 4 of 5; Moneycontrol 403, stays disabled |
| V11 | Reddit search `.rss` params, UA, rate limits | **FAIL** | 2026-09-24 | robots.txt is `User-agent: *` / `Disallow: /` with no exceptions; all three sources disabled |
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

---

## `sources probe` — 2026-09-23 21:34 IST

| Source | Row | Verdict | HTTP | Content-type | Items | Selector hits | Note |
|---|---|---|---:|---|---:|---:|---|
| `rbi_notifications` | V1 | **PASS** | 200 | text/xml | 10 |  |  |
| `rbi_press_releases` | V2 | **PASS** | 200 | text/xml | 10 |  |  |
| `rbi_circular_index` | V3 | **PASS** | 200 | text/html | 667 | 1 |  |
| `rbi_drafts` | V4 | **PASS** | 200 | text/html | 545 | 1 |  |
| `sebi_rss` | V6 | **PASS** | 200 | text/xml | 30 |  |  |
| `npci_upi` | V7 | **FAIL** |  |  |  |  | FetchError: https://www.npci.org.in/circulars/upi: HTTP 403 |
| `npci_rupay` | V7 | **FAIL** |  |  |  |  | FetchError: https://www.npci.org.in/circulars/rupay: HTTP 403 |
| `npci_imps` | V7 | **FAIL** |  |  |  |  | FetchError: https://www.npci.org.in/circulars/imps: HTTP 403 |
| `npci_nach` | V7 | **FAIL** |  |  |  |  | FetchError: https://www.npci.org.in/circulars/nach: HTTP 403 |
| `npci_aeps` | V7 | **FAIL** |  |  |  |  | FetchError: https://www.npci.org.in/circulars/aeps: HTTP 403 |
| `editorial_entrackr` | V10 | **PASS** | 200 | application/xml | 50 |  |  |
| `editorial_medianama` | V10 | **PASS** | 200 | application/rss+xml | 10 |  |  |
| `editorial_finshots` | V10 | **PASS** | 200 | application/rss+xml | 15 |  |  |
| `editorial_et` | V10 | **PASS** | 200 | text/xml | 50 |  |  |

Not resolvable by this command: V12, V13, V14, V15, V16, V8, V9 — see the register above.

---

# Source verification — 2026-09-24

Second `sources probe --all` run, after resolving the failures from the first. **9 pass, 5 fail**
(first run: 3 pass, 13 fail). What changed, and why.

## The User-Agent — RBI's WAF rejects §4.2's exact format (V1–V5)

§4.2 specifies `User-Agent: regthreads/0.1 (+<url>; contact: <email>)`. Every RBI URL returned
**HTTP 418** to that. Measured, one request per row:

| User-Agent sent | `/notifications_rss.xml` |
|---|---|
| `regthreads/0.1 (contact: wasim.shaikh@lexxpluss.com)` | **418** (twice, 20 min apart) |
| `curl/8.18.0` (curl's default) | 200 |
| `regthreads/0.1` + header `From: wasim.shaikh@lexxpluss.com` | **200** |
| `regthreads/0.1 (contact)` | 200 |
| `regthreads/0.1 (wasim.shaikh@lexxpluss.com)` | 200 |

Not TLS fingerprinting, not a missing `Accept` header, not rate limiting, not IP reputation: an Azure
Front Door WAF signature that fires on the literal sequence `contact:` + whitespace + an email address
inside the User-Agent. The word alone is fine; the address alone is fine.

**Adopted:** the contact address moves to the **`From`** header, which is where
[RFC 9110 §10.1.2](https://www.rfc-editor.org/rfc/rfc9110#field.from) puts it — *"an Internet email
address for a human user who controls the requesting user agent"*. The User-Agent becomes
`regthreads/0.1.0` (plus `(+REPO_URL)` when set). This is **more** standards-correct than §4.2's form,
and no browser is impersonated: we still say who we are and how to reach us, on every request, in the
two headers HTTP defines for it. A unit test asserts `contact:` never appears in the User-Agent again.

`www.rbi.org.in/robots.txt` is itself **418** to every client tried (including plain curl), so RBI
publishes no retrievable robots.txt. Recorded as *policy unknown, defaulting to conservative rates* —
**not** as "robots allows us".

## RBI — `website.rbi.org.in` is retired; assumption A-3 is inverted (V1–V4)

Every path on `website.rbi.org.in`, including `/robots.txt`, **301s to the `www.rbi.org.in` homepage** —
a blanket redirect, not a per-page mapping. A-3 supposed the legacy site might be dead after the
2024-25 redesign; the reverse is true. Any adapter hardcoding `website.rbi.org.in` silently scrapes the
homepage.

| Row | Verified value | Evidence |
|---|---|---|
| **V1** | `https://www.rbi.org.in/notifications_rss.xml` | 200, `text/xml`, 151,681 B, 10 items, newest same-day |
| **V2** | `https://www.rbi.org.in/pressreleases_rss.xml` | 200, 78,129 B, 10 items |
| **V3** | `https://www.rbi.org.in/scripts/BS_CircularIndexDisplay.aspx` | 200, `table.tablebg`, 21 rows |
| **V4** | `https://www.rbi.org.in/scripts/DraftNotificationsGuildelines.aspx` | 200 (RBI's own spelling of "Guildelines") |

RBI's own feed index is `https://www.rbi.org.in/Scripts/rss.aspx`, and it still advertises the two
legacy feed URLs, plus speeches, tenders, publications, annual reports and bulletin. No REST API, no
data portal — these feeds are the only sanctioned machine-readable route.

### V3 structure, confirmed against the saved fixture

```
table.tablebg                       -> 1 table, 22 rows
headers                             -> ['Circular Number','Date Of Issue','Department','Subject','Meant For']
td:first-child a.link2              -> 21 row links
href (RELATIVE)                     -> BS_CircularIndexDisplay.aspx?Id=13712
first cell text                     -> "RBI/2026-2027/269  A.P. (DIR Series) Circular No. 22"
date format                         -> 23.9.2026   (%d.%m.%Y, not zero-padded)
```

Three traps recorded in `config/sources.yaml`:

1. **"Meant For" is frequently empty** — 6 of the first 10 rows, written as an unterminated
   `&nbsp;&nbsp` entity. §5.3 gives this column confidence 0.9, so treat empty as *unknown*, never as
   "all entities".
2. **`pubDate` in both feeds carries no timezone offset** (`Wed, 23 Sep 2026 16:55:00`). A standard
   RFC-822 parser reads that as UTC and shifts every item by 5 h 30 m. §13.4-10 already requires parsing
   source dates as `Asia/Kolkata`; this is where it bites.
3. **There is no query-string pagination.** The archive is an ASP.NET postback — hidden `__VIEWSTATE`,
   `__EVENTVALIDATION`, `hdnYear`, `hdnMonth`, driven by `GetYearMonth(year, month)` with month `"0"`
   meaning all months. §4.4's guessed `{param: delta, page_size: 50}` does not exist. Backfill needs
   GET-then-POST carrying the viewstate, which is its own task; the feeds plus the current-month index
   cover the live path.

Also noted: the notifications feed carries the **full circular body as HTML** in `<description>`, and
has **no `<guid>`** — identity must come from the `Id=` query parameter and the reference number parsed
out of the body.

## NPCI — the pages are real but closed to us (V7) — **FAIL**

The first probe's 200s were an illusion: `/what-we-do/<product>/circular(s)` are **not real URLs**.
NPCI's own `https://www.npci.org.in/sitemap.xml` (200, 206 entries) lists the circular pages as
top-level and always plural:

```
https://www.npci.org.in/circulars/upi      /rupay   /imps   /nach   /aeps   /netc   ...
```

`what-we-do/` appears nowhere in the sitemap. The configured paths returned 200 only because NPCI's SPA
catch-all answers *every* unknown path with the same ~7 KB shell — which is also why the CSS selectors
matched nothing.

Config now points at the sitemap's URLs. Probing them returns **HTTP 403** for all five. Separately,
`https://www.npci.org.in/robots.txt` returns an F5 BIG-IP block page (`Request Rejected`, support ID
identical across clients and attempts) to our client, to Claude's fetcher, and to a real Chrome
same-origin fetch — so NPCI publishes no retrievable robots.txt either.

Two further observations, recorded rather than acted on:

- The SPA cannot boot from this vantage point: the shell references `/static/js/main.dde7cca6.js`,
  which itself returns HTML (the catch-all), so React never executes and **no XHR is issued at all** —
  a 31-request browser capture showed zero API calls. The circular-list data endpoint is therefore
  **unobserved**, and per §13.4-11 it is not being guessed.
- The `/PDF/npci/<product>/circular/<year>/…` href shape in §4.3 was never seen in any response. It
  remains unverified; do not hardcode it.

**V7 stays FAIL.** Worth one retry from an Indian IP before concluding NPCI is permanently closed — the
403 and the broken bundle may both be geo-related.

## Editorial (V10) — three resolved, one blocked

| Source | Outcome |
|---|---|
| **Entrackr** | `https://entrackr.com/feed/` 404s. Correct URL from the site's own autodiscovery tag: **`https://entrackr.com/rss`** — 200, 50 items, newest 2026-09-23. `robots.txt` (200) disallows only `/static/*`. |
| **Medianama** | `https://www.medianama.com/feed/` — 200, 10 items. Unchanged. |
| **Finshots** | `https://finshots.in/rss/` — 200, 15 items. Unchanged. |
| **Economic Times** | Placeholder replaced. Index at `https://economictimes.indiatimes.com/rss.cms`; chosen feed **`/industry/banking/finance/rssfeeds/13358259.cms`** — 200, 50 items, newest 2026-09-23, top item on UPI MDR. The two `/prime/` fintech feeds were rejected as paywalled and `/news/economy/` as too macro. robots.txt allows it (`Disallow: /*rssarticleshow*` matches article-render pages, not feeds, and item links are ordinary `/articleshow/` URLs). **Now enabled.** |
| **Moneycontrol** | **UNRESOLVED.** `moneycontrol.com/robots.txt` returns **403** (Akamai) to a self-identifying client, so neither its crawl policy nor its published RSS index could be observed. Third-party aggregators recite a `/rss/` pattern; §13.4-11 forbids hardcoding an unverified guess. Stays disabled with its placeholder — ET covers the same beat. |

## Reddit (V11) — **all three sources disabled**

`https://www.reddit.com/robots.txt` (200) is, in its entirety apart from comments:

```
User-agent: *
Disallow: /
```

No `Allow` lines, no per-agent exceptions, not even for Googlebot. Every path is disallowed for a
generic crawler, including the three configured `.rss` URLs. Our own robots check refused them before
any request went out, which is the machinery working as designed.

Reddit's own comments point at the sanctioned routes: the OAuth API under the Developer Terms, or
Reddit for Researchers. Re-enabling means registering an app and accepting those terms — a design
decision with credentials attached, so it wants an ADR rather than a config toggle. The three sources
ship `enabled: false`.

---

## V12 (Gemini route) — resolved offline, except the key itself — 2026-09-24

The owner chose the **`gemini/`** route (Google AI Studio) over `vertex_ai/`, which removes the service
account, the GCP project, the region and the Model Garden enablement from the critical path. It does
**not** remove the need for a credential: LiteLLM authenticates the `gemini/` provider with
**`GEMINI_API_KEY`** (or `GOOGLE_API_KEY`), obtainable free at <https://aistudio.google.com/apikey>.

Measured against the installed LiteLLM 1.101.0 — reading its price map and capability helpers, not
guessing:

| Candidate | `response_format` schema | Prompt caching | Price source | in / out per Mtok | Est. at 50 items/day |
|---|---|---|---|---|---|
| `gemini/gemini-2.5-flash-lite` | native | yes | litellm | $0.10 / $0.40 | **~$1.62/month** |
| `gemini/gemini-3.1-flash-lite` | native | yes | litellm | $0.25 / $1.50 | ~$4.95/month |
| `gemini/gemini-2.5-flash` | native | yes | litellm | $0.30 / $2.50 | ~$7.20/month |

Estimates use §5.6's request shape: 6,000 input tokens (`LLM_MAX_INPUT_CHARS=24000` ÷ 4) plus
`LLM_MAX_OUTPUT_TOKENS=1200`, at §NFR-2's design point of ≤50 regulator items/day. All three fit
§NFR-3's $10/month cap; all three are priced by LiteLLM, so **no `LLM_PRICE_*` override is needed** and
`cost_source` will be `litellm`.

`nullable_style_for()` returns `flag` for these, so `simplify_schema` emits
`{"type": "string", "nullable": true}` rather than a `["string","null"]` union — confirmed on the probe
schema. That is the Gemini form §5.6 flagged as VERIFY, and it is what the code already produces.

**Still unresolved:** whether the live API accepts our `response_format: json_schema` payload with
`strict: true`, whether `cache_control: ephemeral` is honoured, the real latency, and the actual
returned `cost_source`. All four are exactly what `regthreads llm probe` reports, and it is one command
away:

```bash
# put GEMINI_API_KEY=... in .env, then
uv run regthreads llm probe --model gemini/gemini-2.5-flash-lite --write-notes
```

§13.4-11 keeps `LLM_MODEL` empty in `.env.example` until that probe records a PASS.


---

## Phase 1 — what the saved fixtures say about RBI and SEBI (offline, 2026-11-29)

No site was contacted. Everything below was read from `tests/fixtures/{rbi_notifications,rbi_press_releases,
rbi_circular_index,rbi_drafts,sebi_rss}`, which the 2026-09-24 probe saved. Nothing here resolves a VERIFY
row; it records what the adapters were written against so a live run can check it.

| Fact | Evidence in the fixture | Used by |
|---|---|---|
| The RBI notification and press-release RSS `<description>` is the **whole document** (CDATA HTML table: reference, date, addressee, body) | `rbi_notifications/listing.xml` item 1: `RBI/2026-2027/269`, `A.P. (DIR Series) Circular No. 22`, date, `All Category – I Authorised Dealer Banks`, `Madam/Sir`, body | `RbiRssAdapter.inline_body` (D-091) |
| `<pubDate>` has **no zone** (`Wed, 23 Sep 2026 16:55:00`); read as IST | same file | `fetch/rss.py` (D-093) |
| The index's `Id` equals the feed link's `Id` (13712 ↔ `RBI/2026-2027/269` in both) | `rbi_circular_index/listing.html` row 1 vs the feed | index → `NotificationUser.aspx?Id=<n>&Mode=0` |
| The index link is an unterminated `<a class="link2" href="BS_CircularIndexDisplay.aspx?Id=N">ref<BR>dept-ref</td>`; *Meant For* is mostly `&nbsp;&nbsp` | listing.html | `RbiCircularIndexAdapter` |
| Drafts rows: `td.tableheader` date (`Sep 11, 2026`), then `a.link2` → `BS_PressReleaseDisplay.aspx?prid=N` (unquoted `href`) and a `…rbidocs.rbi.org.in/…PDF` link | `rbi_drafts/listing.html` | `RbiDraftsAdapter` |
| A press release's own number is in the **footer** (`Press Release: 2026-2027/1174`); citations use `2019-2020/1947` and `2026-27/1106` forms | all ten items in `rbi_press_releases/listing.xml` | `refs.analyse` (D-098) |
| 2026 RBI *Directions* have **no addressee line**; the entity is in the title's parenthesis | items 2–6, 8–10 of the notification feed | `applies_to` title fallback (D-100) |
| A top-level reference can carry a department: `RBI/DOR/2026-27/472` | `rbi_notifications` item 8's text | `RBI_TOP` keeps `dept` (F048) |
| SEBI `pubDate` is date-only: `23 Sep, 2026 +0530`; the item id is the `_104676` suffix; the feed's channel `<link>` is the feed URL | `sebi_rss/listing.xml` | `SebiRssAdapter` |

**Not in any fixture, so still open:** an RBI landing page (V5: PDF link and body selectors), a SEBI landing
page (V6: `div` selector, PDF link), any RBI/SEBI PDF, the circular index's postback pagination. The first
live `sources probe rbi_notifications` should save a landing page and a PDF as fixtures; until then the
tests serve synthetic ones and say so.
