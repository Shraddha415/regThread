# Specification findings — `docs/BLUEPRINT.md` + `docs/SYSTEM_DESIGN.md`

Generated 2026-09-19 by an audit of the two design documents, before implementation began.

**Method.** Ten independent readers each took one dimension of the specification (the §3 DDL as
executable SQL; the §5.6 LLM layer checked against the *installed* LiteLLM and live provider docs;
Phase-0 executability; the eleven §13.4 invariants; adapters and the YAML registries; the extraction
rules; linking and threads; the API/digest/health surface; the dependency stack; and scope/sequencing
across both documents plus `CLAUDE.md`). Every claim they raised was then handed to a separate
adversarial verifier whose instruction was to *refute* it: check each quote appears verbatim, read 30
lines of context around it, apply the stated precedence (SYSTEM_DESIGN wins on design, BLUEPRINT wins
on scope, both beat CLAUDE.md), and reject anything that dissolves on reading or that would not change
what an implementer writes.

**Outcome.** 89 findings survived; 17 were rejected as non-defects.
44 verifications could not complete (usage limit) — their findings are listed unverified in
the appendix and must be re-checked before they are acted on.

**Verdicts.** `CONFIRMED` — real, and the recommendation is sound. `PARTIAL` — something real is
there but the original claim was overstated or imprecise; the **corrected claim** is the accurate
statement and is what should be acted on.

Nothing in this document changes the specification. Per `CLAUDE.md`, a change to a design decision
needs an ADR in `docs/adr/`; this file is the input to those ADRs and to `decision.md`.

## Summary

| Phase | Confirmed | Partial | Total |
|---|---:|---:|---:|
| 0 | 2 | 28 | 30 |
| 1 | 3 | 14 | 17 |
| 2 | 0 | 10 | 10 |
| 3 | 2 | 10 | 12 |
| 4 | 0 | 9 | 9 |
| 5 | 0 | 11 | 11 |
| **all** | **7** | **82** | **89** |

| Kind | Count |
|---|---:|
| Contradiction | 44 |
| Ambiguity | 18 |
| Runtime risk | 12 |
| Blocked on owner | 10 |
| Pushback | 5 |

---

## Phase 0

### F01 · Host-side CLI cannot reach Postgres: .env.example defaults to the container hostname and §10 forbids publishing the port

**Contradiction** · **CONFIRMED** · BP §13.2 vs §13.1 vs §10 / CLAUDE.md commands · found by the *phase0* reader

**Evidence**

```
docs/BLUEPRINT.md:491: "DATABASE_URL=postgresql+psycopg://regthreads:regthreads@postgres:5432/regthreads   # api/scheduler containers"
docs/BLUEPRINT.md:492: "# DATABASE_URL=postgresql+psycopg://regthreads:regthreads@localhost:5432/regthreads # local CLI"
docs/BLUEPRINT.md:476-479: "cp .env.example .env ...\ndocker compose up -d postgres\nuv run regthreads db upgrade    # alembic upgrade head\nuv run regthreads sources sync"
docs/BLUEPRINT.md:321: "- [x] **Data at rest / in transit:** Postgres local volume (no remote access; port not published outside the Compose network)"
/home/alkris/regThread/CLAUDE.md:56: "uv run pytest -q                              # unit + integration (needs postgres)"
```

**Why it matters.** Following §13.1 verbatim, `cp .env.example .env` installs DATABASE_URL pointing at host `postgres`, which does not resolve on the host, so the very next command (`db upgrade`) fails with a DNS error — the first thing a new implementer hits. Uncommenting the localhost line then fails too if docker-compose.yml honours §10 and does not publish 5432. Integration tests and every `uv run regthreads …` command in CLAUDE.md run on the host and have the same problem.

**Recommendation.** Make docker-compose.yml publish `127.0.0.1:5432:5432` (loopback only satisfies the intent of §10) and say so in §10. Ship .env.example with the localhost URL uncommented as the default, and have the compose file override DATABASE_URL to the `postgres` host for the api/scheduler services via `environment:` rather than relying on the shared .env.

### F02 · Phase 0 DoD requires /health 200 but no Phase 0 task builds the API app; /health and scheduler.py are Phase 1

**Contradiction** · **CONFIRMED** · BP §12 Phase 0 DoD vs BP §12 Phase 1 tasks / SD §7 · found by the *phase0* reader

**Evidence**

```
docs/BLUEPRINT.md:389: "Definition of Done: `docker compose up` → /health 200; `regthreads sources probe --all` completes; fixtures exist for RBI (RSS or index),"
docs/BLUEPRINT.md:379: "  - [ ] docker-compose.yml (postgres pgvector image, api, scheduler), Dockerfile with tesseract"
docs/BLUEPRINT.md:399: "  - [ ] api: /api/v1/events, /events/{id}, /events/{id}/text, /search (FTS only for now), pages / and /events/{id}"
docs/BLUEPRINT.md:400: "  - [ ] scheduler.py with RBI/SEBI jobs + pipeline tick (parse → rules)"
docs/SYSTEM_DESIGN.md:1508: "Endpoint: GET /health                    → 200 {\"status\":\"ok\",\"db\":\"ok\",\"last_pipeline_tick\": ts} | 503 when DB unreachable"
docs/BLUEPRINT.md:276: "│       ├── app.py                 # FastAPI factory, routers, static, templates, /health"
```

**Why it matters.** The Phase 0 task list creates a compose file with `api` and `scheduler` services but never creates src/regthreads/api/app.py or src/regthreads/scheduler.py — both first appear as Phase 1 tasks. Following §12 literally, `docker compose up` starts two containers with no module to run and the first DoD item is unreachable. The /health payload also carries `last_pipeline_tick`, and `pipeline tick` does not exist until Phase 1, so its value is undefined in Phase 0.

**Recommendation.** Add an explicit Phase 0 task: "api/app.py FastAPI factory with GET /health (db ping + last_pipeline_tick from pipeline_state, null-tolerant) and a scheduler entrypoint that starts with zero jobs registered". Specify that /health returns `last_pipeline_tick: null` when pipeline_state has no row rather than 503.

### F03 · Phase 0 DoD requires /health 200, but /health returns 503 until a pipeline tick has run

**Contradiction** · **PARTIAL** · BP §12 Phase 0 vs SD §7 (/health) vs SD §2.2 · found by the *api-digest-ops* reader

**Evidence**

```
BLUEPRINT.md:389 — "Definition of Done: `docker compose up` → /health 200;"
SYSTEM_DESIGN.md:1508 — "Endpoint: GET /health                    → 200 {\"status\":\"ok\",\"db\":\"ok\",\"last_pipeline_tick\": ts} | 503 when DB unreachable"
SYSTEM_DESIGN.md:1509 — "                                            or last tick > 60 min ago"
SYSTEM_DESIGN.md:108 — "Watermarks for incremental stages live in a tiny `pipeline_state (key text PK, value jsonb, updated_at)` table."
CLAUDE.md:81 — "Definition of Done: `docker compose up` → `/health` 200;"
```

**Why it matters.** On a fresh Phase 0 install no pipeline tick has ever run — `pipeline.py` and the scheduler jobs are Phase 1 work — so `last_pipeline_tick` is NULL. "last tick > 60 min ago" is undefined for NULL; read either way, the implementer ships a Phase 0 that cannot satisfy its own DoD, or special-cases NULL and then the health check is silently permanently green for the first hour of every restart. Separately, conflating "the DB is reachable" with "a background job in a *different container* ran recently" into the single endpoint that Compose/Caddy will use as the api container's liveness probe means a stalled scheduler restarts the API in a loop while the actual fault goes unfixed. §2.2 also never says the tick writes a `pipeline_state` key (it lists only `link.watermark`, `embed.watermark`).

**Corrected claim (act on this, not the title).** SD §7 (SYSTEM_DESIGN.md:1508-1509) defines /health as 503 "when DB unreachable or last tick > 60 min ago" but never defines the never-run case, and no section says which `pipeline_state` key holds the tick timestamp — §2.2 (108) and the §3 DDL comment (520-521) name only `link.watermark` and `embed.watermark`. This bites at Phase 0, where the DoD (BLUEPRINT.md:389) and the §13.1 bootstrap (483-484) require /health 200 although the pipeline tick and scheduler are Phase 1 work (400), so `last_pipeline_tick` is NULL. Minimal fix: state in §7 that a NULL/absent last tick is not stale (200 with `last_pipeline_tick: null`) and name the key (e.g. `pipeline.tick`) in the §3 pipeline_state comment. The rest of the claim is overstated: pipeline_state is a persisted table, so a NULL special case is not "permanently green for the first hour of every restart" — it applies only before the first tick ever; neither document specifies /health as a Compose or Caddy liveness probe (the only Caddy mention, BLUEPRINT.md:316, is about TLS and basic auth); and splitting /health from a new /health/ready or moving the field to /api/v1/stats is a §7 redesign the evidence does not justify.

**Recommendation.** Split it: `/health` = process + DB reachability only (200/503, safe as a container liveness probe), and move `last_pipeline_tick` and its freshness verdict to `/api/v1/stats` or a `/health/ready` that the health job and the `/sources` page read. Add `pipeline.tick` to the documented `pipeline_state` keys, and make the Phase 0 DoD "`docker compose up` → `/health` 200 with `db: ok`".

### F04 · Postgres port is forbidden to be published, but the documented Phase 0 sequence runs CLI from the host against it

**Contradiction** · **PARTIAL** · BP §10 vs BP §13.1 vs BP §13.2 vs BP §9 · found by the *api-digest-ops* reader

**Evidence**

```
BLUEPRINT.md:321 — "Postgres local volume (no remote access; port not published outside the Compose network)"
BLUEPRINT.md:477 — "docker compose up -d postgres"
BLUEPRINT.md:478 — "uv run regthreads db upgrade    # alembic upgrade head"
BLUEPRINT.md:491 — "DATABASE_URL=postgresql+psycopg://regthreads:regthreads@postgres:5432/regthreads   # api/scheduler containers"
BLUEPRINT.md:492 — "# DATABASE_URL=postgresql+psycopg://regthreads:regthreads@localhost:5432/regthreads # local CLI"
```

**Why it matters.** This is the very first thing built, and as written it cannot work. `cp .env.example .env` (BLUEPRINT.md:476) leaves the active `DATABASE_URL` pointing at hostname `postgres`, which does not resolve on the host, so `uv run regthreads db upgrade` fails immediately with a DNS error. Uncommenting the `localhost` line then requires `ports: ["5432:5432"]` in docker-compose.yml, which §10 checks off as forbidden. Every host-side command in the Phase 0 list (`db upgrade`, `sources sync`, `sources probe --all`, `pytest -q` against the integration DB) hits the same wall, as does §13.5's "transactional test DB per module".

**Corrected claim (act on this, not the title).** §13.1's bootstrap sequence is mis-ordered: line 476 (`cp .env.example .env`) yields an `.env` whose only active `DATABASE_URL` is the container one (BLUEPRINT.md:491, host `postgres`), yet lines 477-481 then run `db upgrade`, `sources sync`, `sources probe --all` and `pytest -q` from the host, where that hostname does not resolve. The remedy is editorial and local to §13: ship the `localhost` URL (492) as the uncommented default for the host CLI, and add an explicit step (or a loopback `127.0.0.1:5432:5432` mapping in the §9 docker-compose.yml task at line 379) so the host can reach the DB. This does not conflict with §10: BLUEPRINT.md:321 requires "no remote access", which a 127.0.0.1-bound mapping satisfies; only the trailing phrase "port not published outside the Compose network" needs rewording to "bound to 127.0.0.1; not reachable off-host". §9's compose spec (178) lists no ports at all, so no section actually forbids the mapping, and §13.5/conftest (287, 579) provision the integration DB via a CI `services:` block or their own container, so tests are not blocked by this.

**Recommendation.** Pick one and make both sides say it. Simplest: publish `127.0.0.1:5432:5432` only (loopback-bound, not "outside the Compose network" in any meaningful sense), make the `localhost` URL the uncommented default in `.env.example`, give the containers `DATABASE_URL` via the compose `environment:` block instead of the shared `.env`, and reword the §10 bullet to "bound to 127.0.0.1; not reachable off-host".

### F05 · `llm probe` runs on the host but GOOGLE_APPLICATION_CREDENTIALS points at an in-container path

**Blocked on owner** · **PARTIAL** · BP §13.2 vs BP §13.1 vs BP §9 vs BP §10 · found by the *api-digest-ops* reader

**Evidence**

```
BLUEPRINT.md:528 — "GOOGLE_APPLICATION_CREDENTIALS=/run/secrets/gcp-sa.json   # docker-compose mounts ./secrets/gcp-sa.json here read-only"
BLUEPRINT.md:481 — "uv run regthreads llm probe         # one tiny structured call through LiteLLM; verifies auth, JSON mode, pricing"
BLUEPRINT.md:178 — "├── docker-compose.yml             # services: postgres (pgvector image), api, scheduler; volumes: pgdata, ./data:/app/data, ./secrets/gcp-sa.json:/run/secrets/gcp-sa.json:ro"
BLUEPRINT.md:474 — "# GCP once: create a service account with role \"Vertex AI User\", download its JSON key to ./secrets/gcp-sa.json (gitignored);"
```

**Why it matters.** `/run/secrets/gcp-sa.json` exists only inside the api/scheduler containers, and `uv run regthreads llm probe` at BLUEPRINT.md:481 runs on the host, where LiteLLM's ADC lookup on that path fails with a file-not-found. Phase 0's Definition of Done ("`regthreads llm probe` passes (validated JSON, cost resolved)") therefore cannot be met by following §13.1 as written. Compounding it: §13.4-7 and CLAUDE.md forbid app code from reading `GOOGLE_APPLICATION_CREDENTIALS`, so the implementer cannot paper over the path difference in code. On top of the path problem, the probe is genuinely blocked on the owner for three things nobody else can supply: the service-account JSON itself, `VERTEXAI_PROJECT`, and confirmation that the chosen model is enabled in this project's Model Garden in `VERTEXAI_LOCATION` (V16) — none of which the probe can resolve, only report failure on.

**Corrected claim (act on this, not the title).** BLUEPRINT §13.2 (BP:528) gives GOOGLE_APPLICATION_CREDENTIALS only as the in-container path /run/secrets/gcp-sa.json, with no host counterpart — unlike DATABASE_URL, which ships the container default plus a commented "# local CLI" localhost line (BP:491-492). §13.1 runs `uv run regthreads llm probe` on the host (BP:481) before the api/scheduler containers start (BP:483), and BP:476 does not list the credentials var among the values to fill, so a reader following §13.1 literally hits a file-not-found in LiteLLM's ADC lookup. This is an editorial gap in .env.example, not a blocked Definition of Done: the Phase 0 task at BP:387-388 explicitly frames the probe as running with "Vertex AI credentials mounted", so running it inside the api container satisfies BP:389-390. A complete fix needs both halves: (a) mirror the DATABASE_URL pattern — host path as the default with the container path either commented or set in the compose `environment:` block for api/scheduler; and (b) state that on the host the variable must be exported into the process environment (e.g. `set -a; source .env`), because BP:554 loads .env into pydantic-settings rather than os.environ while LiteLLM reads it from the environment, and SD:1185 / CLAUDE.md:22 bar app code from bridging it (note: §13.4-7 at BP:568 does not say this — it covers budget/logging and provider-SDK imports). The owner-gated items the claim adds — SA key, VERTEXAI_PROJECT, Model Garden enablement in VERTEXAI_LOCATION — are already stated at BP:474/476 and tracked as Appendix A V12/V16, so they are VERIFY items, not defects.

**Recommendation.** Make the host path the default (`GOOGLE_APPLICATION_CREDENTIALS=./secrets/gcp-sa.json`) and override it to `/run/secrets/gcp-sa.json` in the compose `environment:` block for api/scheduler, the same fix as the `DATABASE_URL` split. Then state explicitly in §12 Phase 0 that the probe step is owner-gated on the SA key + project id + Model Garden enablement, and that the correct action on failure is to stop and report which of auth / enablement / region / price-map failed.

### F06 · Conditional GET reads ETag from fetch_runs (per run) but ETags are per-URL, and raw_documents already stores them

**Contradiction** · **PARTIAL** · SD §4.2 vs SD §3.2 (fetch_runs, raw_documents) · found by the *config-adapters* reader

**Evidence**

```
SD §4.2, SYSTEM_DESIGN.md:570: "Conditional GET: send `If-None-Match`/`If-Modified-Since` from the previous `fetch_runs` row; 304 → run status `skipped`."
SD §3.2, SYSTEM_DESIGN.md:219-221: "  etag          text,\n  last_modified text,\n  listing_hash  text                                       -- sha256 of normalized listing; unchanged → status 'skipped'"
SD §3.2, SYSTEM_DESIGN.md:240-241: "  http_etag          text,\n  http_last_modified text,"
SD §4.3, SYSTEM_DESIGN.md:635: "**Per run:** for each enabled company with `bse_scrip_code`, query the last 3 calendar days"
```

**Why it matters.** A single run of rbi_notifications issues one feed GET plus N landing-page GETs plus N PDF GETs; bse_announcements issues 14 API GETs plus attachments. There is exactly one `fetch_runs.etag`. Taken literally, PoliteClient would send the feed's ETag on a PDF request (harmless but useless) or, worse, the last document's ETag on the next run's feed request, producing a spurious 304 and marking the run `skipped` while new circulars go unfetched — a silent miss, the one failure mode this system exists to avoid. Meanwhile `raw_documents.http_etag` is the correct per-URL store and no rule says when it is read.

**Corrected claim (act on this, not the title).** Underspecification (not a contradiction) in SD §4.2: the conditional-GET bullet (SYSTEM_DESIGN.md:570) is written as a blanket `PoliteClient` policy, but `fetch_runs` holds exactly one `etag`/`last_modified`/`http_status`/`listing_hash` per run, so the rule can only sensibly mean the run's listing request. §4.2 should say so explicitly — "the listing request (feed/index/API) sends `If-None-Match`/`If-Modified-Since` from the previous `fetch_runs` row for that source; only a 304 on the listing sets run status `skipped`; document downloads are unconditional" — so the driver attaches the headers rather than the client attaching them to every request. `raw_documents.http_etag`/`http_last_modified` remain a record of the response, not a send-side store: §4.1 drops URLs already present in `raw_documents.url` before download, so a document is fetched at most once and per-URL conditional GET is not needed. The Phase 0 MockTransport ETag/304 test already required by BLUEPRINT.md:383 should assert that a 304 on the listing sets `skipped` and that a document GET carries no inherited validator.

**Recommendation.** Split the two mechanisms explicitly: (a) the LISTING request (feed/index/API) uses `fetch_runs.etag`/`last_modified` from the previous run of that source, and only a 304 on the listing sets run status `skipped`; (b) DOCUMENT requests use `raw_documents.http_etag`/`http_last_modified` looked up by URL, and a 304 there means 'unchanged, skip download' with no effect on run status. State this in §4.2 and add both cases to the Phase 0 MockTransport tests.

### F07 · Per-domain spacing is configured per-source, and Reddit's 2 s violates NFR-4's ≥5 s rule

**Contradiction** · **PARTIAL** · SD §4.2 / §4.4 vs BP §0.2 NFR-4 · found by the *config-adapters* reader

**Evidence**

```
BP §0.2, BLUEPRINT.md:42: "NFR-4 | **Politeness and legality.** robots.txt honored per domain; ≥ 5 s between requests to the same domain"
SD §4.2, SYSTEM_DESIGN.md:569: "Per-domain minimum spacing 5 s (`config.domain_min_interval_s`, Reddit 2 s), implemented with a per-domain last-request timestamp; sleeps are logged."
SD §4.4, SYSTEM_DESIGN.md:902: "config: {domain_min_interval_s: 2, drop_fields: [author], keyword_gate: true}"
SD §3.2, SYSTEM_DESIGN.md:203: "config                  jsonb NOT NULL DEFAULT '{}',   -- adapter-specific: selectors, params, product, degraded_until"
```

**Why it matters.** The knob is per-SOURCE but the state it controls is per-DOMAIN. Seven NPCI sources (SD:750-813) share www.npci.org.in and four RBI sources share two rbi.org.in hosts; three Reddit sources share www.reddit.com each asking for 2 s. With a per-domain timestamp, whichever source runs first wins, so the effective spacing is nondeterministic and untestable — yet BP:383 makes 'spacing' a Phase 0 unit test. And the 2 s Reddit value directly contradicts the NFR-4 floor, so an implementer reading the blueprint first ships 5 s and an implementer reading §4.2 ships 2 s.

**Corrected claim (act on this, not the title).** Editorial: BP §0.2 NFR-4 (BLUEPRINT.md:42) states an unqualified "≥ 5 s between requests to the same domain", which the design deliberately violates for Reddit (SD:569 "Reddit 2 s", SD:667, SD:902/913/924 `domain_min_interval_s: 2`). Precedence resolves it in SYSTEM_DESIGN's favour, so the fix is to reword NFR-4 to "≥ 5 s by default, per-domain overrides never below 2 s" and note the ADR — not to restructure the config. The claim's mechanism argument is wrong: SD:678 already sets `domain_min_interval_s: 5` in the sources.yaml `defaults:` block, and the value is set per-source in only three places, all three Reddit sources on the same host with the same value. No domain in the config has two different intervals, so there is no nondeterminism and no need for a separate `domains:` map.

**Recommendation.** Make the interval a property of the domain, not the source: a `domains:` map in sources.yaml (or a dict in settings) of host → min interval, default 5 s, with `www.reddit.com: 2`. Amend NFR-4 to '≥5 s by default; per-domain overrides never below 2 s' so the Reddit value is legal. PoliteClient keys both the timestamp and the interval by host.

### F08 · PoliteClient writes the DB (breaker, robots_allowed, fetch_runs), which invariant 1 forbids and §13.3 gives it no session for

**Contradiction** · **PARTIAL** · SD §4.2 / §2.3 vs BP §13.4-1 / §13.3 · found by the *config-adapters* reader

**Evidence**

```
SD §4.2, SYSTEM_DESIGN.md:572: "Circuit breaker per source: 5 consecutive failures → `sources.config.degraded_until = now + 6h`, alert `circuit_open`."
SD §4.2, SYSTEM_DESIGN.md:568: "robots.txt: fetched once per domain per 24 h (`urllib.robotparser`), cached in memory and mirrored to `sources.robots_allowed`."
SD §2.3, SYSTEM_DESIGN.md:112: "All HTTP goes through one `PoliteClient` that enforces robots.txt, per-domain spacing, conditional GET, retries with backoff, a per-source circuit breaker (5 consecutive failures → source marked `degraded`, alert, skip for 6 h), and writes `fetch_runs`."
BP §13.4, BLUEPRINT.md:562: "1. **All SQL lives in `db/repo/*`.** Services and adapters never build SQL strings or import `sqlalchemy.text` outside the repo layer."
BP §13.3, BLUEPRINT.md:556: "3. **`src/regthreads/fetch/http.py`** — `PoliteClient` per §4.2 with a `transport` injection point so tests pass `httpx.MockTransport`."
```

**Why it matters.** PoliteClient is specified as a pure HTTP object with one injection point (transport) and is the third file written, before `db/repo/sources.py` exists per BP:558. Giving it breaker/robots/fetch_runs persistence forces a DB session into its constructor, which then has to be faked in every Phase 0 unit test, and pushes writes outside `db/repo`. Nothing says who READS `degraded_until` either — neither the driver (§4.1) nor the scheduler (§2.4) mentions skipping a degraded source, so as written the breaker trips and nothing is skipped.

**Corrected claim (act on this, not the title).** SYSTEM_DESIGN §2.3 (line 112) credits `PoliteClient` with writing `fetch_runs`, but §4.1 (line 562) gives that write to the `fetch.run()` driver and §4.2 (564–573) never mentions it — §2.3's summary is simply stale and should read "...retries with backoff and a per-source circuit breaker; the driver writes `fetch_runs`." Two smaller gaps sit alongside it: §4.2 has PoliteClient persist `sources.robots_allowed` and `sources.config.degraded_until` without saying it does so through `db/repo/sources.py` (it must, though no §13.4 invariant is broken either way — invariant 1 bans SQL strings outside the repo layer, not DB access), and no section assigns the "skip for 6 h" behaviour stated in §2.3 to a component, so §4.1's driver walkthrough should gain an explicit first step: skip any source whose `config.degraded_until > now()`. The breaker itself stays in PoliteClient — BLUEPRINT wins on sequencing and BP:383/BP:578 put breaker unit tests on PoliteClient in Phase 0, before `fetch/driver.py` exists (Phase 1, BP:395).

**Recommendation.** Keep PoliteClient stateless and DB-free: it raises `RobotsDisallowed`/`FetchError` and exposes a per-domain robots verdict. `fetch/driver.py` owns all persistence through `db/repo/sources.py` and `db/repo/fetch_runs`: it counts consecutive failures from the last 5 `fetch_runs` rows, writes `config.degraded_until`, mirrors `robots_allowed`, and — state this explicitly — skips any source whose `degraded_until > now()` at the top of the run. Fix §4.2 and §2.3 to say 'the driver persists', not 'PoliteClient writes'.

### F09 · Sources specified in §4.3 are missing from the §4.4 YAML, and `sources sync` vs `discover-newsrooms` ownership is undefined

**Contradiction** · **PARTIAL** · SD §4.3 vs SD §4.4 vs BP §12 Phase 0 / Phase 4 · found by the *config-adapters* reader

**Evidence**

```
SD §4.3, SYSTEM_DESIGN.md:618: "| `npci_netc` | `https://www.npci.org.in/what-we-do/netc-fastag/circulars` | NETC | `NETC_MEMBER` (enabled: false in v1) |" — there is no `npci_netc` entry anywhere in the §4.4 YAML (SYSTEM_DESIGN.md:750-813 lists upi, rupay, imps, nach, aeps, bbps only).
SD §4.3, SYSTEM_DESIGN.md:644: "One `newsroom_<company_key>` source per company whose site exposes RSS/Atom. … Start with `enabled: false` placeholders in YAML." — no `newsroom_*` entry exists in §4.4.
BP §12 Phase 0, BLUEPRINT.md:382: "config_loader.py + `regthreads sources sync` (YAML → sources, entity_types, companies)"
BP §12 Phase 4, BLUEPRINT.md:435: "`regthreads sources discover-newsrooms`; adapters/newsroom.py; enable found feeds"
SD §4.4, SYSTEM_DESIGN.md:674: "# Every source the system knows about. `regthreads sources sync` upserts these into the DB."
```

**Why it matters.** 'Every source the system knows about' is contradicted by §4.3 in two places, so an implementer must invent the missing rows (guessing the NETC URL and 19 newsroom keys/URLs — exactly what the 'never guess URLs' rule forbids). Bigger: sync is an upsert from a file that claims to be exhaustive, while discover-newsrooms enables feeds found at runtime. If sync later deletes or disables rows absent from YAML, Phase 4's discovered feeds vanish on the next startup; if it does not, the file stops being the registry. Nothing states which.

**Corrected claim (act on this, not the title).** SD §4.4's header calls the YAML exhaustive ("Every source the system knows about", SYSTEM_DESIGN.md:674) but omits `npci_netc`, which §4.3 specifies at :618 with a full URL and `enabled: false`. This is an editorial omission, not a guessing hazard: the URL is given and VERIFY-marked, so the fix is to copy the row into §4.4 as `enabled: false`. The newsroom half is not a contradiction — §4.3:644 derives keys as `newsroom_<company_key>` from the watchlist and obtains URLs by autodiscovery, and BLUEPRINT (which wins on sequencing) places all of it in Phase 4, so Phase 0's YAML correctly has no newsroom rows; at most, §4.3's "Start with `enabled: false` placeholders in YAML" is stale against §4.4 and should be dropped. The one substantive gap is ownership of `enabled` for newsroom sources: `sources sync` upserts from YAML and is described as running at startup (:189), while `discover-newsrooms` enables feeds at runtime (BLUEPRINT.md:435), and no section says whether a later sync resets that flip or whether discovery writes YAML, the `sources` row, or `companies.newsroom_feed_url` (:386). One sentence in §4.4 stating sync's semantics — upsert by key, never delete, `enabled` YAML-owned except for newsroom-derived rows — closes it.

**Recommendation.** Add `npci_netc` (enabled: false) to §4.4 with the URL §4.3 already gives, and drop the 'placeholders in YAML' sentence for newsrooms — instead define `discover-newsrooms` as writing `companies.newsroom_feed_url` (the column already exists, SD:386) and have sync derive `newsroom_<key>` sources from watchlist rows that have one. Then state sync's semantics explicitly: upsert by key, never delete, and treat `enabled` as YAML-owned except for newsroom-derived rows.

### F10 · entity_types puts Local Area Banks (and payments/small-finance banks) under SCB, so 'All Scheduled Commercial Banks' expands to entities that are not scheduled

**Pushback** · **PARTIAL** · SD §4.6 vs SD §4.7 vs SD §3.2 entity_types · found by the *config-adapters* reader

**Evidence**

```
SD §4.6, SYSTEM_DESIGN.md:962-965: "  - {code: PAYMENTS_BANK,   regulator: RBI,  label: \"Payments Banks\", …, parent_code: SCB}\n  - {code: SFB,             regulator: RBI,  label: \"Small Finance Banks\", …, parent_code: SCB}\n  - {code: RRB,             regulator: RBI,  label: \"Regional Rural Banks\", …, parent_code: SCB}\n  - {code: LAB,             regulator: RBI,  label: \"Local Area Banks\", aliases: [\"local area banks\", \"labs\"], parent_code: SCB}"
SD §4.7, SYSTEM_DESIGN.md:1019: "`SCB` in an RBI addressee block implies `PAYMENTS_BANK, SFB, RRB, LAB` unless the block says `(excluding …)`"
SD §3.2, SYSTEM_DESIGN.md:351: "  parent_code text REFERENCES entity_types(code)"
```

**Why it matters.** `parent_code` is not a display hierarchy here — §4.7 turns it into a semantic implication that drives both the API filter and the §11.2 accuracy metric. Local Area Banks are licensed under a separate 1996 scheme and are not in the Second Schedule, so every RBI circular addressed 'To all Scheduled Commercial Banks' would be reported as applying to LABs; a Payments Bank operator filtering the feed by PAYMENTS_BANK gets circulars addressed only to commercial banks. Because the addressee blocks these codes come from are the highest-confidence signal in the whole extraction (rules confidence 0.90, §5.3-6), a wrong edge here degrades a field with a ≥90 % target. The self-FK also has no cycle guard, so one bad future row turns the recursive expansion into an infinite loop.

**Corrected claim (act on this, not the title).** `SCB` in `config/entity_types.yaml` (SD §4.6, SYSTEM_DESIGN.md:961) is doing double duty: its aliases cover both the literal "scheduled commercial banks" and RBI's broader "all commercial banks" umbrella. The §4.7 expansion set {PAYMENTS_BANK, SFB, RRB, LAB} is correct for the umbrella wording ("All Commercial Banks (including Small Finance Banks, Local Area Banks and Regional Rural Banks)") but wrong for the literal one, since Local Area Banks are non-scheduled. The fix is to disambiguate the bucket — either a separate `COMMERCIAL_BANK` umbrella code with `SCB` and `LAB` beneath it, or a note in §4.7 that the SCB expansion follows RBI's addressee convention rather than the Second Schedule — not to drop `parent_code: SCB` from LAB, which would lose the common case. The acyclicity/dangling-parent concern is not a defect: the self-FK at SYSTEM_DESIGN.md:351 already rejects an unresolvable `parent_code` at sync time and BLUEPRINT.md:213 already specifies Pydantic validation in config_loader.

**Recommendation.** Reserve `parent_code` for true subset relations. Drop `parent_code: SCB` from LAB (and re-check PAYMENTS_BANK/SFB against the actual addressee wording RBI uses — RBI itself writes 'All Scheduled Commercial Banks (including Small Finance Banks, Payments Banks and RRBs; excluding …)', which is evidence the inclusion is stated, not implied). Add a loader check that the parent graph is acyclic and that every `parent_code`/`regulated_as` code resolves, so config_loader fails fast instead of the API hanging.

### F11 · sources.yaml `defaults:` block maps to no column, and the User-Agent is defined in three inconsistent places

**Contradiction** · **PARTIAL** · SD §4.4 vs SD §4.2 vs BP §13.2 / §3.2 sources table · found by the *config-adapters* reader

**Evidence**

```
SD §4.4, SYSTEM_DESIGN.md:676-679: "defaults:\n  user_agent: \"regthreads/0.1 (+https://github.com/OWNER/regthreads; contact: CONTACT_EMAIL)\"\n  domain_min_interval_s: 5\n  request_timeout_s: 30"
SD §4.2, SYSTEM_DESIGN.md:567: "- `User-Agent: regthreads/0.1 (+https://github.com/<owner>/regthreads; contact: <email from settings>)`."
SD §4.2, SYSTEM_DESIGN.md:566: "One `httpx.Client(http2=True, timeout=httpx.Timeout(30, connect=10), follow_redirects=True)`."
BP §13.2, BLUEPRINT.md:504: "CONTACT_EMAIL=you@example.com        # embedded in User-Agent per robots etiquette"
SD §3.2, SYSTEM_DESIGN.md:190-207: the `sources` table has columns `key, name, source_type, issuer, fetch_kind, url, cadence_minutes, expected_max_gap_hours, retention, is_fact_source, enabled, config, robots_allowed, created_at, updated_at` — no user_agent, no timeout, no interval.
BP §9, BLUEPRINT.md:213: "config_loader.py           # loads/validates YAML into Pydantic models; `sync_to_db()`"
```

**Why it matters.** `sources sync` has nowhere to put the three `defaults:` keys, so one implementer drops the block silently, another invents a `sources.config` merge, a third adds columns. Worse, the two UA strings are not the same string: the YAML one contains the literal tokens `OWNER` and `CONTACT_EMAIL` (no interpolation mechanism is specified anywhere), while §4.2 builds it from settings. Shipping the YAML literal means every regulator sees `contact: CONTACT_EMAIL` — exactly the etiquette failure NFR-4 is meant to prevent, on a site (SEBI) that §4.3 says already 403s aggressive clients. `request_timeout_s: 30` also duplicates a value §4.2 hardcodes in the httpx client.

**Corrected claim (act on this, not the title).** The `defaults:` block in SD §4.4 (SYSTEM_DESIGN.md:676-679) is orphaned config: none of its three keys maps to a `sources` column (SD:190-207) and no merge rule is specified, while all three values are already fixed normatively elsewhere — the 30 s timeout at SD:566, the 5 s default spacing at SD:569 (with per-source overrides living in `sources.config` jsonb, as the Reddit entries at SD:902/913/924 show), and the User-Agent at SD:567 built from settings (CONTACT_EMAIL per BP:504, loaded by settings.py per BP:554). It is not a three-way inconsistency: BLUEPRINT and SD §4.2 agree, and the YAML copy is simply redundant. Fix: delete the `defaults:` block from config/sources.yaml so PoliteClient solely owns UA and timeouts (`USER_AGENT = f"regthreads/0.1 (+{settings.repo_url}; contact: {settings.contact_email})"`, CONTACT_EMAIL required with no default in settings.py), and keep only per-source overrides that live in `sources.config`. A one-line note in docs/source-notes.md or a commit message suffices; this does not need an ADR.

**Recommendation.** Delete the `defaults:` block from config/sources.yaml. PoliteClient owns UA and timeouts, built once from settings: `USER_AGENT = f"regthreads/0.1 (+{settings.repo_url}; contact: {settings.contact_email})"`, with CONTACT_EMAIL required (no default) in settings.py. Keep only per-source overrides, and only ones that live in `sources.config` jsonb. Record the decision in docs/adr/.

### F12 · Phase 0 cannot be closed: `llm probe` needs a Vertex service-account JSON, project, region and Model Garden enablement that do not exist yet

**Blocked on owner** · **PARTIAL** · BP §12 Phase 0 DoD + Appendix A V16 vs BP §13.2 (unset VERTEXAI_PROJECT) / CLAUDE.md current phase · found by the *llm* reader

**Evidence**

```
BLUEPRINT.md:389-390 (Phase 0 DoD): "`regthreads llm probe` passes (validated JSON, cost resolved); every VERIFY row in Appendix A has a recorded outcome."
BLUEPRINT.md:605 (V16): "Vertex AI: Claude Haiku 4.5 enabled in the project's Model Garden and served in `VERTEXAI_LOCATION`; service account has Vertex AI User; quota (RPM) sufficient for `LLM_BACKFILL_RPM`; batch prediction availability for the chosen model if `LLM_BATCH_BACKEND=vertex` | GCP console → Vertex AI → Model Garden / Quotas; `regthreads llm probe`"
BLUEPRINT.md:527-529: "GOOGLE_APPLICATION_CREDENTIALS=/run/secrets/gcp-sa.json   # docker-compose mounts ./secrets/gcp-sa.json here read-only" / "VERTEXAI_PROJECT=" / "VERTEXAI_LOCATION=us-east5                        # VERIFY: region where the chosen model is served"
BLUEPRINT.md:474-475: "GCP once: create a service account with role \"Vertex AI User\", download its JSON key to ./secrets/gcp-sa.json (gitignored); enable the Vertex AI API; enable the chosen Claude model in Vertex Model Garden (or use a Gemini model); note project id + region"
CLAUDE.md:81: "`llm probe` passes with the configured Vertex model; every Appendix A VERIFY row has a recorded outcome in `docs/source-notes.md`."
BLUEPRINT.md:387 (Phase 0 task): "extract/llm/client.py + caps.py minimal + `regthreads llm probe`: one structured call through LiteLLM with LLM_MODEL (Vertex AI credentials mounted)"
```

**Why it matters.** V16 is not resolvable by the prescribed probe until the owner performs four console actions the implementer cannot do: create/download the service-account key to ./secrets/gcp-sa.json, enable the Vertex AI API, enable Claude Haiku 4.5 (or a Gemini model) in Model Garden for that project, and confirm the serving region. VERTEXAI_PROJECT has no value in .env.example and VERTEXAI_LOCATION=us-east5 is itself marked VERIFY. Phase 0's Definition of Done therefore cannot be met, and the working agreement forbids starting Phase 1 before it is. The exact model id is also unsettled: LiteLLM's vertex_partner docs show the `@date` form (`vertex_ai/claude-sonnet-4-5@20250929`, `vertex_ai/claude-3-7-sonnet@20250219`) and litellm's price map currently carries BOTH `vertex_ai/claude-haiku-4-5` and `vertex_ai/claude-haiku-4-5@20251001`, so which string to put in LLM_MODEL is a probe result, not a fact to hardcode.

**Corrected claim (act on this, not the title).** Phase 0's last task (BLUEPRINT.md:387) and the `llm probe` clause of its DoD (:389-390, mirrored at CLAUDE.md:81) depend on four GCP-console actions the blueprint already assigns to the owner at :474-475 — create/download the Vertex AI User service-account key to ./secrets/gcp-sa.json, enable the Vertex AI API, enable the chosen model in Model Garden, and note project id + region — so V16 (:605) cannot be resolved and that one DoD clause cannot be ticked until the owner supplies them. This is a documented owner setup step and a VERIFY row, not a document defect: :476 tells the owner to fill the blank VERTEXAI_PROJECT, the region and model id are VERIFY by design (:530, :604, SYSTEM_DESIGN.md:1182), and a missing price entry has a documented fallback (LLM_PRICE_* overrides, SYSTEM_DESIGN.md:1190/:1236) rather than being a hard stop. No DoD amendment or ADR is needed, because SYSTEM_DESIGN.md:1335 already limits the gate to "before any extraction code is written against it" — the other eight Phase 0 tasks and the non-LLM Phase 1 work proceed regardless. Correct action: build everything else, ask the owner now for the SA JSON, VERTEXAI_PROJECT, the serving region and which model was enabled, then run `regthreads llm probe` and record the returned model id, structured mode, cost source and price in docs/source-notes.md before writing LLM_MODEL anywhere.

**Recommendation.** Split Phase 0's DoD into a credential-independent part (everything else) and a gated `llm probe` item, and let Phase 1 start on the former. Ask the owner now for: the service-account JSON at ./secrets/gcp-sa.json, VERTEXAI_PROJECT, the region where the model is actually enabled, and confirmation of which model was enabled in Model Garden — then run `regthreads llm probe` and record the returned model id, structured mode, cost source and price in docs/source-notes.md before writing LLM_MODEL anywhere.

### F13 · `llm probe` writes to docs/source-notes.md with no stated semantics, and the file does not exist

**Ambiguity** · **PARTIAL** · SD §5.6 (Model probe) vs BP §12 Phase 0, §13.4-11, §9 layout, CLAUDE.md · found by the *llm* reader

**Evidence**

```
SYSTEM_DESIGN.md:1335: "Writes the result to `docs/source-notes.md`."
BLUEPRINT.md:388: "record provider, structured mode, cost source and region/model availability in docs/source-notes.md"
BLUEPRINT.md:307: "│   ├── source-notes.md            # per-source quirks discovered by probe (living document)"
BLUEPRINT.md:572 (invariant 11): "A URL, selector or field name marked VERIFY is not hardcoded until `probe` has recorded a PASS in `docs/source-notes.md`."
CLAUDE.md:11: "`docs/source-notes.md` — what the probe found for every VERIFY item. Check it before touching an adapter."
`ls docs/` today shows only BLUEPRINT.md and SYSTEM_DESIGN.md — docs/source-notes.md does not exist.
BLUEPRINT.md:527: "GOOGLE_APPLICATION_CREDENTIALS=/run/secrets/gcp-sa.json   # docker-compose mounts ./secrets/gcp-sa.json here read-only" (i.e. the probe is expected to run inside a container, where DATA_DIR=/app/data and the repo docs/ dir may not be mounted writable)
```

**Why it matters.** An application CLI command mutating a repository document is specified in one clause with no contract: append or overwrite? One section per VERIFY row keyed by id, or a free-text log? Resolved relative to CWD, to the repo root, or to a configured path? And when the probe runs in the `api`/`scheduler` container per §13.2, docs/ is outside DATA_DIR and may be read-only or absent, so the write silently fails or lands in the image. Invariant 11 makes this file the gate for hardcoding every VERIFY value, so two implementers producing two different formats produce two incompatible gates — and the file being absent today means the very first probe must also create it.

**Corrected claim (act on this, not the title).** SYSTEM_DESIGN §5.6 (line 1335) is the only place in either document where an application CLI is said to mutate a repository document — "Writes the result to `docs/source-notes.md`." — and it states no contract for that write (append or overwrite; one block per VERIFY id or free text; path resolved from CWD or repo root). It is also in mild tension with BLUEPRINT, which frames the same file as operator-maintained: BP:307 calls it a "living document", BP:386 asks a human to "Read BSE Terms of Use … record in docs/source-notes.md", and BP:577 (SD) has `sources probe` write only fixtures under `tests/fixtures/<key>/`, never the notes file. Fix: one clause in §5.6 — the probe always prints its result to stdout and writes to `docs/source-notes.md` only under an explicit `--write-notes`, appending a dated block under a stable `## V12` / `## V16` heading. The rest of the original claim does not hold: `docs/source-notes.md` already exists and is committed (dc375a6) with the Appendix A register stubbed and PASS/FAIL/UNKNOWN/BLOCKED semantics defined, so nothing must create it; and BLUEPRINT §13.3 runs both `sources probe --all` and `llm probe` on the host before `docker compose up -d api scheduler`, so the "docs/ not mounted in the container, write silently fails" concern does not arise.

**Recommendation.** Specify it precisely: the probe prints its result to stdout always, and writes only when given an explicit `--write-notes [path]` (default `docs/source-notes.md` resolved from the repo root, refusing if absent), appending one dated block per VERIFY id under a stable `## V12` / `## V16` heading rather than rewriting the file. Commit an empty docs/source-notes.md with the Appendix A rows stubbed as UNKNOWN as the first Phase 0 commit.

### F14 · caps.py `has_price = model in litellm.model_cost` is False for the documented Gemini fallbacks, which per §5.6 halts extract-llm

**Contradiction** · **PARTIAL** · SD §5.6 (Capability probing, Usage→cost) vs SD §5.6 settings table / BP §1 LLM row · found by the *llm* reader

**Evidence**

```
SYSTEM_DESIGN.md:1232: "`has_price = model in litellm.model_cost`"
SYSTEM_DESIGN.md:1236: "if neither exists, the call is recorded with `cost_source='none'` and **`extract-llm` stops** with a `budget` alert \"no pricing for model\" — a budget cannot be enforced blind."
SYSTEM_DESIGN.md:1182: "Alternative on the same credentials: `vertex_ai/gemini-2.5-flash` (**VERIFY** current name)."
SYSTEM_DESIGN.md:1183: "defaults to `LLM_MODEL` (e.g. `vertex_ai/gemini-2.5-flash-lite` — **VERIFY**)"
BLUEPRINT.md:87: "alternative `vertex_ai/gemini-2.5-flash`"
Measured against litellm's current price map (model_prices_and_context_window.json, fetched today): key `vertex_ai/claude-haiku-4-5@20251001` EXISTS; keys `vertex_ai/gemini-2.5-flash` and `vertex_ai/gemini-2.5-flash-lite` are ABSENT — Vertex Gemini is keyed WITHOUT the provider prefix as `gemini-2.5-flash` with `"litellm_provider": "vertex_ai-language-models"`.
```

**Why it matters.** The price map is keyed inconsistently: Claude-on-Vertex entries carry the `vertex_ai/` prefix, Gemini-on-Vertex entries do not. A literal `model in litellm.model_cost` therefore returns True for the primary model and False for both documented fallbacks. Since §5.6 makes a missing price a hard stop, switching to the alternative model — the exact escape hatch A-6 and the LLM row rely on if Haiku 4.5 is not enabled in Model Garden — bricks extract-llm, even though `completion_cost()` would in fact price those calls correctly (litellm resolves the price after stripping the provider prefix). The probe would also print a misleading "no price" and send the owner to fill LLM_PRICE_* overrides that §5.6:1190 says are "used only when LiteLLM's price map has no entry".

**Corrected claim (act on this, not the title).** SYSTEM_DESIGN.md:1232's illustrative `has_price = model in litellm.model_cost` is an unreliable test: verified against the installed litellm, it is False for the documented alternatives `vertex_ai/gemini-2.5-flash` and `vertex_ai/gemini-2.5-flash-lite` (Vertex Gemini is keyed unprefixed) though the same install prices them correctly via `cost_per_token`/`get_model_info`. This is a display-only inaccuracy in `regthreads llm probe`, NOT a contradiction and NOT a halt: the `extract-llm` stop at :1236 is driven by `resolve_cost`/`completion_cost(completion_response=resp)`, which prices those models, and :1335 has the probe print `cost_source` from an actual call — so switching to the Gemini alternative does not break extraction and does not require LLM_PRICE_* overrides. Fix: have caps.py resolve prices through `litellm.get_model_info()`/`cost_per_token()` in a try/except and return the resolved prices rather than a boolean; and widen BLUEPRINT.md:604 (V12) from "the chosen model" to every model named in LLM_MODEL, LLM_MODEL_LIGHT and LLM_FALLBACK_MODELS, recording each probe result in docs/source-notes.md.

**Recommendation.** Replace the membership test with litellm's own resolver (`litellm.get_model_info(model)` / `cost_per_token(...)` inside a try/except) rather than a raw dict lookup, and have caps.py return the resolved input/output prices, not a boolean. Record in docs/source-notes.md the probe output for BOTH `LLM_MODEL` and every model named in `LLM_MODEL_LIGHT`/`LLM_FALLBACK_MODELS`, not just LLM_MODEL.

### F15 · "print every VERIFY item as PASS/FAIL/UNKNOWN" has no machine-readable VERIFY register to read from

**Ambiguity** · **PARTIAL** · BP §12 Phase 0 task 7 / §9 tests/e2e vs Appendix A · found by the *phase0* reader

**Evidence**

```
docs/BLUEPRINT.md:385: "        tests/fixtures/<key>/, print every VERIFY item as PASS/FAIL/UNKNOWN; also RSS autodiscovery helper"
docs/BLUEPRINT.md:589: "## Appendix A — VERIFY register (resolve in Phase 0; record outcomes in docs/source-notes.md)"
docs/BLUEPRINT.md:301: "│   └── e2e/                       # test_probe_live.py (opt-in, network, marks each VERIFY item pass/fail)"
docs/SYSTEM_DESIGN.md:577: "Legend: **VERIFY** = confirm with `regthreads sources probe <key>` before hardcoding"
```

**Why it matters.** The only register is a Markdown table in a doc, and six of its rows (V8, V9, V13, V14, V15, V16) are not source-URL facts at all, so a probe run over config/sources.yaml has nothing to print for them. Nor can code decide PASS for a row like V3 ("table selector, pagination params") without a declared expectation. Two implementers will diverge: one prints a per-source status line and calls it done; the other builds a verify-id registry. test_probe_live.py has the same undefined input.

**Corrected claim (act on this, not the title).** BLUEPRINT §12 Phase 0 task 7 (:385) overstates what `regthreads sources probe` can do: six Appendix A rows are not source-URL facts (V9, V13, V14, V15 are manual/library lookups; V12 and V16 are resolved by `regthreads llm probe`, not `sources probe`; V8 mixes a Terms-of-Use reading with a probe), and the V-ids themselves exist only in a Markdown table, so a `sources probe --all` run has no list to enumerate. Appendix A does, however, declare a verification method per row in its "How to verify" column, and the task bullet already provides UNKNOWN for rows the probe cannot decide, so nothing is actually undefined about the expected outcome of any row — including V3, whose declared method is explicit human inspection of the saved HTML. The register of record is docs/source-notes.md (BP:390, :572; SD:1335), which is human-maintained by design. Fix editorially: scope the bullet to "print PASS/FAIL per probed source, and UNKNOWN for the Appendix A rows not resolved by this command (V9, V12–V16, and the Terms-of-Use half of V8)", with the V-id list a constant in the probe command and test_probe_live.py. A separate `config/verify.yaml` register is not warranted for 16 rows resolved once in Phase 0.

**Recommendation.** Add an explicit machine-readable register, e.g. `config/verify.yaml` with one entry per row {id, source_key or null, kind: http|selector|count|manual, expectation}, and have both `sources probe` and tests/e2e/test_probe_live.py iterate it, emitting UNKNOWN for kind=manual. Keep Appendix A as the human-readable mirror.

### F16 · BSE Terms of Use (V8) is a legal judgement the implementer cannot make; it gates bse_announcements.enabled

**Blocked on owner** · **PARTIAL** · BP §12 Phase 0 task 8 / Appendix A V8 / A-4 vs SD §4.3 · found by the *phase0* reader

**Evidence**

```
docs/BLUEPRINT.md:386: "  - [ ] Read BSE Terms of Use; decide `bse_announcements.enabled` (A-4); record in docs/source-notes.md"
docs/BLUEPRINT.md:600: "| V8 | BSE Terms of Use permit this use; endpoint URL/params; JSON field names; attachment base URL | read terms; probe one scrip |"
docs/BLUEPRINT.md:60: "ASSUMPTION [A-4]: The BSE announcements JSON endpoint is unofficial. ... Its Terms of Use are checked in Phase 0 (VERIFY) and the adapter is disabled if they forbid this use."
docs/SYSTEM_DESIGN.md:639: "- **Terms.** Phase 0 task: read BSE's Terms of Use (**VERIFY**); if automated retrieval is disallowed, set `enabled: false` and rely on newsroom feeds + RBI press releases for the company layer."
```

**Why it matters.** No command resolves this row: `sources probe` can fetch the endpoint but cannot decide whether a ToU clause permits automated retrieval for personal use. The second half of V8 ("probe one scrip") is also self-contradictory with the first half — probing the unofficial endpoint is itself the act whose legality is in question, so the probe must not run against BSE until the human has decided. The decision also changes Phase 4 scope (adapters/bse.py exists or does not).

**Corrected claim (act on this, not the title).** The BSE Terms of Use decision (V8 / A-4) is already correctly handled as an owner decision: BLUEPRINT.md:386 makes it a standalone Phase 0 task distinct from `sources probe`, Appendix A's method column orders it "read terms; probe one scrip" (terms first), SYSTEM_DESIGN.md:639 gives the conditional outcome (`enabled: false` if disallowed), BLUEPRINT.md:434 already scopes Phase 4 as "adapters/bse.py (if enabled)", and docs/source-notes.md:24 already logs V8 as "needs an owner decision (A-4)". It is not a contradiction and not an unhandled gap. The one real, narrow defect is that the sample `config/sources.yaml` at SYSTEM_DESIGN.md:812-828 omits `enabled:` for `bse_announcements`, so with the DDL default `enabled ... DEFAULT true` (SYSTEM_DESIGN.md:202) the source ships enabled and `sources probe --all` (the §12 Phase 0 DoD) would query api.bseindia.com before the ToU is read — inconsistent with every other unverified source in that same file, which ships `enabled: false` (npci_bbps :812, editorial_moneycontrol :879, editorial_et :890). Fix: add `enabled: false` to the `bse_announcements` block and, optionally, tighten V8's method column to "read terms; probe one scrip only if permitted".

**Recommendation.** Owner decision required, recorded in docs/source-notes.md and docs/adr/: enable or disable bse_announcements. Until then ship `bse_announcements: enabled: false` in config/sources.yaml and have `sources probe --all` skip disabled sources, so Phase 0 never touches api.bseindia.com. Reorder V8 to "read terms first; probe only if permitted".

### F17 · CONTACT_EMAIL and the GitHub owner slug are baked into the User-Agent the Phase 0 probe sends to live regulator sites

**Blocked on owner** · **PARTIAL** · BP §13.2 / §0.2 NFR-4 vs SD §4.2 / §4.4 · found by the *phase0* reader

**Evidence**

```
docs/BLUEPRINT.md:504: "CONTACT_EMAIL=you@example.com        # embedded in User-Agent per robots etiquette"
docs/SYSTEM_DESIGN.md:566: "- `User-Agent: regthreads/0.1 (+https://github.com/<owner>/regthreads; contact: <email from settings>)`."
docs/SYSTEM_DESIGN.md:676: "  user_agent: \"regthreads/0.1 (+https://github.com/OWNER/regthreads; contact: CONTACT_EMAIL)\""
docs/BLUEPRINT.md:45: "| NFR-4 | **Politeness and legality.** robots.txt honored per domain; ≥ 5 s between requests to the same domain; conditional GET (ETag/Last-Modified); descriptive User-Agent with contact address"
```

**Why it matters.** `sources probe --all` is the first thing that hits rbi.org.in, sebi.gov.in, npci.org.in and reddit.com. Sending `contact: you@example.com` and a `github.com/OWNER/...` URL that resolves to nothing is exactly the non-contactable scraper NFR-4 exists to avoid, and SEBI is documented at SD:607 as returning "403 on aggressive clients". A placeholder does not crash anything, which is why it will silently ship; the cost lands later as a per-domain block that looks like an adapter bug.

**Corrected claim (act on this, not the title).** The User-Agent's email is not baked in — SD §4.2:567 specifies it as "<email from settings>", fed by CONTACT_EMAIL (BP:504), and §4.4:677's literal `CONTACT_EMAIL` token is a sample-YAML placeholder that §4.2 overrides on design precedence. What is real: (1) BP §13.1:476's "fill ..." list and the whole Phase 0 task list / DoD (BP:376-390) omit CONTACT_EMAIL, so the `you@example.com` default can reach rbi.org.in, sebi.gov.in and reddit.com on the first `sources probe --all` with nothing flagging it; and (2) the `<owner>` / `OWNER` GitHub slug in the UA has no env var in §13.2 and no other source in either document, so it has no value to interpolate. Fix: get a real CONTACT_EMAIL from the owner, add it to the §13.1 fill list, and either get the repo slug or drop the URL from the UA — NFR-4 requires only a contact address, not a URL. A settings validator rejecting the placeholder is a reasonable belt-and-braces addition but is not required by either document.

**Recommendation.** Required inputs from the owner before the first live probe: a real CONTACT_EMAIL and the GitHub owner/repo slug (or any stable contact URL). Add a settings validator that refuses to run `sources probe` / `fetch` when CONTACT_EMAIL is still `you@example.com` or the UA still contains `OWNER`, and make the §4.4 defaults block interpolate both from settings rather than hold literal placeholders.

### F18 · Fixture location and content for the Phase 0 DoD are specified two incompatible ways

**Ambiguity** · **PARTIAL** · BP §12 Phase 0 task 7 + DoD / SD §4.3 legend vs BP §9 fixture tree / SD §4.3 fixture lists · found by the *phase0* reader

**Evidence**

```
docs/BLUEPRINT.md:384-385: "  - [ ] `regthreads sources probe [key|--all]`: fetch each URL, report status/content-type/item count, save raw response under\n        tests/fixtures/<key>/, print every VERIFY item as PASS/FAIL/UNKNOWN; also RSS autodiscovery helper"
docs/SYSTEM_DESIGN.md:577: "the probe saves the response as a fixture under `tests/fixtures/<key>/`."
docs/BLUEPRINT.md:289-291: "│   │   ├── rbi/ (rss.xml, index_page1.html, landing_new_site.html, landing_legacy.html, circular.pdf, master_direction.pdf, press_release.pdf)\n│   │   ├── sebi/ (sebirss.xml, circular_page.html, master_circular_page.html)\n│   │   ├── npci/ (upi_list_2026-09-01.html, upi_list_2026-09-08.html, oc_text.pdf, oc_scanned.pdf, addendum.pdf)"
docs/SYSTEM_DESIGN.md:593: "- **Fixtures.** `rss.xml`, `index_page1.html`, `circular.pdf`, `master_direction.pdf`, `press_release.pdf`, `landing_new_site.html`, `landing_legacy.html`."
/home/alkris/regThread/CLAUDE.md:22: "Every new adapter ships with fixtures in `tests/fixtures/<source_key>/`."
```

**Why it matters.** `<key>` is the source key, so the probe writes tests/fixtures/rbi_notifications/, rbi_circular_index/, npci_upi/ …, while §9 and the named files in §4.3 assume per-issuer directories (tests/fixtures/rbi/rss.xml, npci/upi_list_2026-09-01.html). Phase 1/2 tests are written against the §9 paths, so Phase 0's fixtures land somewhere the tests do not look. The DoD phrase "fixtures exist for RBI (RSS or index), SEBI, ≥ 2 NPCI pages" is also satisfiable by three saved listing pages, whereas §4.3's RBI fixture list additionally demands circular.pdf, master_direction.pdf and both landing-page generations — artifacts a listing-URL probe cannot produce, because following a landing page to its PDF is exactly the adapter logic deferred to Phase 1 (BLUEPRINT.md:396).

**Corrected claim (act on this, not the title).** BLUEPRINT §9's fixture tree (BP:289-296) lists per-issuer directories (`rbi/`, `sebi/`, `npci/`, `bse/`) while BLUEPRINT §12 Phase 0 task 7 (BP:384-385), SYSTEM_DESIGN §4.3's legend (SD:577) and CLAUDE.md:21 all specify one directory per source key (`rbi_notifications/`, `npci_upi/`, …). This is a BLUEPRINT-internal editorial inconsistency, resolved 3-to-1 in favour of `tests/fixtures/<source_key>/`; rewrite the §9 tree to match, splitting the RBI/NPCI entries across their keys. There is no second defect: §4.3's `**Fixtures.**` bullets are per-adapter fixture inventories belonging to Phase 1 (BP:395-396), not Phase 0 deliverables, and the Phase 0 DoD (BP:389-390) governs Phase 0 scope by the documents' own precedence rule.

**Recommendation.** Pick one layout — tests/fixtures/<source_key>/ (it survives a source being split or renamed) — and rewrite the §9 tree and the §4.3 fixture lists to match. State in the Phase 0 DoD that only the listing/feed response is required (`tests/fixtures/<key>/listing.<ext>` + a `probe.json` with status, content-type, item count, ETag), and move the PDF/landing-page fixtures to Phase 1 with the adapters that need them.

### F19 · Invariant 11 says the probe resolves every VERIFY marker, but 6 of 16 Appendix A rows need a human

**Contradiction** · **PARTIAL** · CLAUDE.md §13.4-11 / BP §13.4-11 vs Appendix A rows V3, V5, V8, V9, V14, V15, V16 · found by the *phase0* reader

**Evidence**

```
/home/alkris/regThread/CLAUDE.md:38: "11. VERIFY markers are resolved by the probe, not by assumption."
docs/BLUEPRINT.md:572: "11. **VERIFY markers are resolved by the probe, not by assumption.** A URL, selector or field name marked VERIFY is not hardcoded until `probe` has recorded a PASS in `docs/source-notes.md`."
docs/BLUEPRINT.md:595: "| V3 | RBI Index to Circulars: table selector, pagination params, \"Meant For\" column present | probe saves HTML; inspect |"
docs/BLUEPRINT.md:597: "| V5 | RBI landing page → PDF link selectors for both site generations | probe two recent items |"
docs/BLUEPRINT.md:601: "| V9 | Watchlist scrip codes (all), especially Groww and Pine Labs | bseindia.com company pages |"
docs/BLUEPRINT.md:607: "| V14 | pgvector Docker image tag for Postgres 16 | Docker Hub `pgvector/pgvector` |"
docs/BLUEPRINT.md:608: "| V15 | RBI holiday list for `config/holidays.yaml` (current year) | RBI website \"Bank Holidays\" |"
/home/alkris/regThread/CLAUDE.md:19: "Anything marked **VERIFY** in either document is confirmed with `uv run regthreads sources probe <key>` (or the docs links in Appendix A) and recorded in `docs/source-notes.md` before it is hardcoded."
```

**Why it matters.** Per-row verdict for the Phase 0 DoD "every VERIFY row in Appendix A has a recorded outcome". Mechanical (probe alone decides PASS/FAIL): V1 (fetch + newest item date), V2, V4 (HTTP status on the drafts path), V6 first half (link paths appearing in the feed), V7 first half (which of /circular vs /circulars returns 200), V10 for Entrackr/Medianama/Finshots, V11 (status + item count), V13 (`fastembed.TextEmbedding.list_supported_models()` — a Python call, not the probe), V12 (`llm probe` plus reading LiteLLM docs). Needs a human eye on saved output: V3 ("inspect" — choosing a table selector and pagination param names from HTML), V5 (choosing PDF link selectors for two site generations), V6 second half (circular body selector), V7 second half (item selector, year tabs). Needs a human outside the tool entirely: V8 (legal reading), V9 (bseindia company pages), V14 (Docker Hub tag), V15 (RBI Bank Holidays page → hand-written YAML), V16 (GCP console). V14 is worse than the others: docker-compose.yml is Phase 0 task 2 and the probe is task 7, so an Appendix A row must be resolved five tasks before its stated resolution mechanism exists.

**Corrected claim (act on this, not the title).** Invariant 11 (BLUEPRINT.md:572, mirrored at CLAUDE.md:38) is worded more narrowly than the resolution mechanisms the documents actually prescribe: four Appendix A rows cannot be resolved by `sources probe` at all — V8's legal half ("read terms", 600), V9 (bseindia company pages, 601), V14 (Docker Hub tag, 607) and V15 (RBI Bank Holidays page, 608). This is an editorial imprecision, not a live contradiction, because three more authoritative passages already state the weaker rule: SYSTEM_DESIGN.md:11 ("probe (or the linked docs)"), CLAUDE.md:19 (same), and the Phase 0 DoD at BLUEPRINT.md:388, which requires "a recorded outcome" per row rather than a probe PASS. The fix is to align 572 and CLAUDE.md:38 with SYSTEM_DESIGN.md:11's wording. The rest of the claim does not hold: V3, V5 and V16 name the probe as their own mechanism (inspecting the probe's saved fixture is part of the probe workflow); V8 already has a dedicated Phase 0 task at line 384 and its own assumption A-4 at line 60; V16's console half is already an owner step in the §13 bootstrap at lines 472–473; and V14 poses no ordering problem because line 607 sends the implementer to Docker Hub, never to the probe. Dropping V15 from the Phase 0 DoD is a scope change BLUEPRINT owns and does not support — holidays.yaml sits in the Phase 0 config tree at line 190.

**Recommendation.** Reword invariant 11 to CLAUDE.md:19's weaker form ("probe or the linked source, recorded in docs/source-notes.md"). Add a "who resolves" column to Appendix A with values probe / implementer-inspects-probe-output / owner, and move V8, V9, V15, V16 into an explicit owner-input checklist at the top of Phase 0. Drop V15 from the Phase 0 DoD entirely — holidays.yaml is first used by health/staleness in Phase 5 (BLUEPRINT.md:446).

### F20 · Invariant 7 requires every LLM call to pass budget.check() and land in llm_calls, but Phase 0 builds neither budget.py nor the repo layer

**Contradiction** · **PARTIAL** · CLAUDE.md §13.4-7 / BP §13.4-7 vs BP §12 Phase 0 task 9 / SD §3.2 llm_calls · found by the *phase0* reader

**Evidence**

```
/home/alkris/regThread/CLAUDE.md:34: "7. Every LLM call passes `budget.check()`, is logged in `llm_calls`, and goes through LiteLLM in `extract/llm/client.py` — no provider SDK imports anywhere else."
docs/BLUEPRINT.md:566: "7. **Every LLM call is budgeted, logged and provider-agnostic.** No call path may bypass `budget.check()` and `llm_calls` insertion"
docs/BLUEPRINT.md:387: "  - [ ] extract/llm/client.py + caps.py minimal + `regthreads llm probe`"
docs/SYSTEM_DESIGN.md:466: "  purpose            text NOT NULL,            -- 'extract' | 'extract_light' | 'thread_summary' | 'probe'"
docs/BLUEPRINT.md:410: "  - [ ] extract/llm/* (client, caps, schemas, prompts, budget, merge, runner)"
```

**Why it matters.** The DDL reserves purpose='probe' in llm_calls, so the Phase 0 probe is an LLM call that the invariant says must be budget-checked and logged. budget.py is listed only in Phase 2, and no Phase 0 task creates db/repo/llm.py. The implementer must either break invariant 7 in Phase 0 or pull budget.py plus a repo module forward — and CLAUDE.md tells them to stop and file an ADR when an invariant would break, which stalls the phase on a purely editorial gap.

**Corrected claim (act on this, not the title).** Editorial gap, not a contradiction: SD §3.2 reserves `purpose='probe'` in `llm_calls` (SYSTEM_DESIGN.md:466) but no section says which code path ever writes such a row — SD §2's stage table (:100, :104) lists only `extract-llm` and `thread-summary` as writers, and SD §5.6's probe spec (:1335) says the probe prints its result and records it in `docs/source-notes.md`, with no budget check and no DB write. Read with precedence (SD wins on design, BLUEPRINT on sequencing), Phase 0 needs neither budget.py nor db/repo/llm.py and no invariant is broken. Fix: one clarifying line in §5.6 stating that `regthreads llm probe` is a diagnostic that does not insert into `llm_calls` (or, if it should, say so and move the two modules forward) — and soften invariant 7's "every LLM call" to "every pipeline LLM call". Leave the Phase 0 task list as written.

**Recommendation.** Add budget.py (the spend query + check) and db/repo/llm.py to the Phase 0 task list, since llm_calls already exists after 0001_initial and the budget is a two-query function. Note in §5.6 that the probe's own call is budget-checked and logged with purpose='probe'.

### F21 · `llm probe` must return "validated JSON" but its schema, prompt and fixture document are all Phase 2 deliverables

**Contradiction** · **PARTIAL** · BP §12 Phase 0 task 9 + DoD vs BP §12 Phase 2 / SD §5.6 · found by the *phase0* reader

**Evidence**

```
docs/BLUEPRINT.md:387: "  - [ ] extract/llm/client.py + caps.py minimal + `regthreads llm probe`: one structured call through LiteLLM with LLM_MODEL (Vertex AI"
docs/BLUEPRINT.md:390: "`regthreads llm probe` passes (validated JSON, cost resolved)"
docs/SYSTEM_DESIGN.md:1335: "**Model probe (`regthreads llm probe [--model X]`).** Sends one small structured request (a 200-word fixture circular) and prints: provider, model actually used, structured mode (native/prompt), whether the payload validated, cost source (litellm/override/none), cache support, latency."
docs/BLUEPRINT.md:410: "  - [ ] extract/llm/* (client, caps, schemas, prompts, budget, merge, runner) — sync path via LiteLLM; llm_calls accounting incl. cost_source"
docs/SYSTEM_DESIGN.md:1234: "**Schema handling (`extract/llm/schemas.py`).** The Pydantic model `ExtractionResult` is the single source of truth. `EXTRACTION_SCHEMA = simplify_schema(ExtractionResult.model_json_schema(), provider)`"
```

**Why it matters.** "Validated JSON" can only mean validated against ExtractionResult, and the structured call needs EXTRACTION_SCHEMA plus simplify_schema's per-provider nullable rewriting — schemas.py, listed under Phase 2. It also needs a system prompt whose `{vocabulary}` placeholder (SD:1330) is filled from config/entity_types.yaml, and a "200-word fixture circular" that no task creates and no path in §9's fixture tree names. Two implementers will build two different probes: one that validates a throwaway 3-field schema, one that pulls the whole extraction stack into Phase 0.

**Corrected claim (act on this, not the title).** Underspecification, not contradiction: §12 Phase 0 correctly scopes the probe to "client.py + caps.py minimal" (BP:387) and BP:481 calls it "one tiny structured call", so schemas.py staying in Phase 2 (BP:410) is consistent, not conflicting. What is genuinely unstated is (a) which schema the Phase 0 probe validates its response against — SD:1335 says only "whether the payload validated" — and (b) where the "200-word fixture circular" comes from: SD:1335 requires it but no Phase 0 task creates it and §9 names only tests/fixtures/llm/extract_response_ok.json / extract_response_invalid.json (BP:295), which are mocked responses, not a probe input. Fix is editorial: add to BP:387 that the probe validates against a throwaway minimal schema whose only job is to exercise json_schema mode, and name the input fixture (e.g. tests/fixtures/llm/probe_circular.txt) in §9. The auditor's further claims — that "validated JSON" must mean ExtractionResult, that the probe needs the {vocabulary}-bearing extraction prompt (entity_types.yaml already loads in Phase 0 via BP:382), and that no fixture path exists — are not supported by the documents.

**Recommendation.** State in §12 Phase 0 that the probe validates against a deliberately minimal schema (e.g. `{summary: str, effective_date: str|null}`) whose only job is to exercise json_schema mode, and name the fixture explicitly (tests/fixtures/llm/probe_circular.txt). Move "validated against EXTRACTION_SCHEMA" to Phase 2, where schemas.py is built.

### F22 · `llm probe` passes is a hard Phase 0 DoD item but needs a GCP service-account JSON and Model Garden enablement

**Blocked on owner** · **PARTIAL** · BP §12 Phase 0 DoD / §13.1 vs Appendix A V16 · found by the *phase0* reader

**Evidence**

```
docs/BLUEPRINT.md:390: "SEBI, ≥ 2 NPCI pages; `regthreads llm probe` passes (validated JSON, cost resolved); every VERIFY row in Appendix A has a recorded outcome."
docs/BLUEPRINT.md:474-475: "# GCP once: create a service account with role \"Vertex AI User\", download its JSON key to ./secrets/gcp-sa.json (gitignored);\n#   enable the Vertex AI API; enable the chosen Claude model in Vertex Model Garden (or use a Gemini model); note project id + region"
docs/BLUEPRINT.md:605: "| V16 | Vertex AI: Claude Haiku 4.5 enabled in the project's Model Garden and served in `VERTEXAI_LOCATION`; service account has Vertex AI User; quota (RPM) sufficient for `LLM_BACKFILL_RPM`; batch prediction availability for the chosen model if `LLM_BATCH_BACKEND=vertex` | GCP console → Vertex AI → Model Garden / Quotas; `regthreads llm probe` |"
docs/SYSTEM_DESIGN.md:1335: "Phase 0 requires a passing probe for `LLM_MODEL` before any extraction code is written against it"
```

**Why it matters.** No placeholder exists for a service-account key. Because CLAUDE.md:17 forbids starting Phase 1 before the Phase 0 DoD is met ("Do not start a phase before the previous Definition of Done is met"), a missing GCP credential blocks the entire project, not just the LLM layer — even though nothing in Phase 1 (RBI/SEBI ingestion, rules) touches an LLM.

**Corrected claim (act on this, not the title).** Phase 0's DoD (BLUEPRINT.md:390) requires `regthreads llm probe` to pass, and V16 (BLUEPRINT.md:605) can only be resolved with inputs only the owner can supply: a Vertex AI User service-account JSON placed at ./secrets/gcp-sa.json, VERTEXAI_PROJECT, VERTEXAI_LOCATION, LLM_MODEL, and confirmation the chosen model is enabled in Model Garden for that project/region. This is a genuine blocked-on-user item, but not a document defect: the credential's location and plumbing are already fully specified (BLUEPRINT.md:178, :319, :528; SYSTEM_DESIGN.md:1185), V16 is an explicitly marked VERIFY row, and BLUEPRINT.md already sequences the llm-probe task last in Phase 0 (lines 380-387), so every credential-free Phase 0 task — repo, settings, alembic, config_loader, PoliteClient, `sources probe` — proceeds without it. No 0a/0b split of the DoD is needed; the correct action is to do the credential-free tasks and stop to request the secret before the final Phase 0 task, which is what the docs' own ordering implies.

**Recommendation.** Required inputs from the owner: ./secrets/gcp-sa.json (Vertex AI User), VERTEXAI_PROJECT, VERTEXAI_LOCATION, and confirmation the model is enabled in Model Garden for that project/region. Split the Phase 0 DoD into 0a (repo, DB, config, PoliteClient, sources probe — no credential) and 0b (`llm probe`), and let Phase 1 start on 0a, since §5.6/§12 place all LLM extraction in Phase 2 anyway.

### F23 · settings.py validator makes VERTEXAI_PROJECT mandatory at import, so every Phase 0 CLI command dies without it

**Blocked on owner** · **PARTIAL** · BP §13.3 vs BP §13.2 / BP §9 · found by the *phase0* reader

**Evidence**

```
docs/BLUEPRINT.md:554: "1. **`src/regthreads/settings.py`** — pydantic-settings `Settings` with every variable above, typed, with validators (budget ≥ 0; `LLM_MODEL` must contain a `/` provider prefix; `VERTEXAI_PROJECT`/`VERTEXAI_LOCATION` required when the prefix is `vertex_ai`), plus `get_settings()` cached. Everything imports this; nothing reads `os.environ` directly."
docs/BLUEPRINT.md:196: "│   ├── settings.py                # pydantic-settings; validates env at import; EXTRACTION_VERSION constant"
docs/BLUEPRINT.md:509: "LLM_MODEL=vertex_ai/claude-haiku-4-5@20251001     # VERIFY id/enablement/region in Vertex Model Garden; alt: vertex_ai/gemini-2.5-flash"
docs/BLUEPRINT.md:529: "VERTEXAI_PROJECT="
docs/BLUEPRINT.md:476: "cp .env.example .env            # fill API_KEY, VERTEXAI_PROJECT, VERTEXAI_LOCATION, LLM_MODEL, SMTP_*/TELEGRAM_* (optional for Phase 0)"
```

**Why it matters.** The shipped .env.example has LLM_MODEL defaulting to a `vertex_ai/` string and VERTEXAI_PROJECT empty. With validation at import, `regthreads db upgrade`, `sources sync`, `sources probe`, and even pytest collection (everything imports settings) raise ValidationError before doing anything. Phase 0 tasks 4–7, which need no LLM at all, are blocked by a credential the owner has not supplied. The "(optional for Phase 0)" parenthetical reads as applying only to SMTP_*/TELEGRAM_*, so an implementer cannot tell whether leaving VERTEXAI_PROJECT blank is legal.

**Corrected claim (act on this, not the title).** Minor, editorial: BP §13.2's `.env.example` ships `LLM_MODEL=vertex_ai/...` (line 509) with `VERTEXAI_PROJECT=` blank (line 529), while §13.3 (line 554) requires `VERTEXAI_PROJECT`/`VERTEXAI_LOCATION` whenever the model prefix is `vertex_ai`. The §13.1 bootstrap (line 476) already resolves the ordering by telling the operator to fill VERTEXAI_PROJECT before `db upgrade`, so nothing is blocked and no owner input is needed — but the trailing "(optional for Phase 0)" parenthetical reads as scoped to SMTP_*/TELEGRAM_* only, leaving it slightly unclear whether a placeholder is legal for Phase 0 tasks 1–8, which need no LLM. Fix is one clarifying sentence (e.g. "any non-empty VERTEXAI_PROJECT satisfies the validator; only `llm probe` needs the real project id"), not a redesign of the validator. Validation also happens on first `get_settings()` call, not at import, so pytest collection is unaffected.

**Recommendation.** Required input from the owner: VERTEXAI_PROJECT (GCP project id) and VERTEXAI_LOCATION. A placeholder (VERTEXAI_PROJECT=placeholder, VERTEXAI_LOCATION=us-east5) unblocks tasks 1–8 with zero risk — nothing but `llm probe` reads them. Make the vertex_ai cross-field validator lazy: enforce it in the LLM client/caps path (or in `llm probe`) rather than at Settings construction, and state explicitly in §13.2 that only `llm probe` needs real Vertex values.

### F24 · "App code never reads VERTEXAI_*" vs §13.3 settings.py validator that must read them

**Contradiction** · **PARTIAL** · CLAUDE.md working agreement + SD §5.6 vs BP §13.3, §13.2 · found by the *scope-sequencing* reader

**Evidence**

```
CLAUDE.md:22 — "never read `GOOGLE_APPLICATION_CREDENTIALS`/`VERTEXAI_*` in app code — LiteLLM does."  SYSTEM_DESIGN.md:1185 — "LiteLLM reads these itself; application code never touches them."  vs  BLUEPRINT.md:554 — "pydantic-settings `Settings` with every variable above, typed, with validators (budget ≥ 0; `LLM_MODEL` must contain a `/` provider prefix; `VERTEXAI_PROJECT`/`VERTEXAI_LOCATION` required when the prefix is `vertex_ai`)"; BLUEPRINT.md:529-530 lists `VERTEXAI_PROJECT=` / `VERTEXAI_LOCATION=us-east5` in `.env.example`; CLAUDE.md:66 — "settings.py      pydantic-settings; nothing else reads os.environ".
```

**Why it matters.** settings.py is literally the first file §13.3 says to write. The validator it prescribes requires Settings to declare VERTEXAI_PROJECT/VERTEXAI_LOCATION — i.e. app code reads them — which the invariant as phrased forbids. Two implementers will build two different Settings classes, and the one that omits the fields loses the fail-fast misconfiguration check the blueprint asked for.

**Corrected claim (act on this, not the title).** Not a document-vs-document contradiction. SYSTEM_DESIGN §5.6 and BLUEPRINT §13.3 agree: SD:1230 states the real rule ("the code passes none of them" to `completion()`), which a pydantic-settings field plus a presence validator does not break, and BP:528's own comment already says "the app never reads them **directly**." SD:1185 needs no change.

What is real is narrower: CLAUDE.md:22's blanket "never read `GOOGLE_APPLICATION_CREDENTIALS`/`VERTEXAI_*` in app code" is worded more broadly than BP:554 requires, and CLAUDE.md:11-13 already prescribes the resolution ("the documents win — fix this file"). Reword CLAUDE.md:22 to: app code may declare and validate the *presence* of `VERTEXAI_PROJECT`/`VERTEXAI_LOCATION` in `settings.py`, must never open or read the service-account key file, and must never pass `vertex_project`/`vertex_location`/`vertex_credentials` into `completion()`.

Separately, and not raised by the claim: BP:554's "every variable above" literally pulls `GOOGLE_APPLICATION_CREDENTIALS` (BP:528) into `Settings` as a typed field. Exclude it explicitly — it is the one variable the invariant is genuinely protecting.

**Recommendation.** Narrow the rule to what it actually protects: app code may declare and validate the *presence* of VERTEXAI_PROJECT/VERTEXAI_LOCATION, must never read GOOGLE_APPLICATION_CREDENTIALS or the key file, and must never pass vertex_project/vertex_location/vertex_credentials into `completion()` (SD:1230 already says the code passes none of them). Update CLAUDE.md:22 and SD:1185 to that wording.

### F25 · BSE Terms-of-Use decision (A-4 / V8) is a human legal call inside a Phase 0 DoD

**Blocked on owner** · **PARTIAL** · BP §12 Phase 0, §0.4 A-4, Appendix A V8 vs SD §4.3 · found by the *scope-sequencing* reader

**Evidence**

```
BLUEPRINT.md:386 — "Read BSE Terms of Use; decide `bse_announcements.enabled` (A-4); record in docs/source-notes.md"; BLUEPRINT.md:60 — "Its Terms of Use are checked in Phase 0 (VERIFY) and the adapter is disabled if they forbid this use."; BLUEPRINT.md:600 — "V8 | BSE Terms of Use permit this use; endpoint URL/params; JSON field names; attachment base URL | read terms; probe one scrip"; SYSTEM_DESIGN.md:639 — "Phase 0 task: read BSE's Terms of Use (**VERIFY**); if automated retrieval is disallowed, set `enabled: false`".
```

**Why it matters.** Unlike every other VERIFY row, this one is not resolvable by `sources probe` — it is a legal judgement about an unofficial endpoint, and the prescribed method ("read terms") produces an opinion, not a PASS/FAIL. The Phase 0 DoD demands "a recorded outcome" for every VERIFY row, so Phase 0 stalls on an owner decision. V8 also bundles the legal question with the field-name probe, which cannot be run at all until the legal answer is yes.

**Corrected claim (act on this, not the title).** The BSE Terms-of-Use item is a correctly-flagged owner task, not a Phase 0 blocker: Appendix A already gives V8 a non-probe method ("read terms; probe one scrip"), BLUEPRINT.md:386 already separates the terms decision from the probe task at :384-385, invariant 11 scopes probe-PASS to URLs/selectors/field names only, both A-4 and SD §4.3 supply the conservative default (`enabled: false`), and the BSE adapter is a Phase 4 item written "if enabled" — so Phase 0 closes by recording "terms read → enabled: false" in docs/source-notes.md. V8 is also not unique in being non-probe-resolvable (V9 and V16 are too). The one real defect is narrower: the reference config at SYSTEM_DESIGN.md:815-829 omits `enabled:` for `bse_announcements`, so it defaults to on, while `npci_bbps` (line 811) ships `enabled: false` — add `enabled: false` to the `bse_announcements` entry so the documented fail-safe is the shipped default until the owner rules.

**Recommendation.** Owner decides before Phase 0 closes and records the answer in docs/source-notes.md. Split V8 into V8a (owner: terms decision, default `enabled: false`) and V8b (probe: endpoint/params/field names, only if V8a=yes), and let Phase 0 close with V8a=no + V8b=N/A.

### F26 · CLAUDE.md bans litellm imports in caps.py/batch.py that §13.4-7 and §5.6 require

**Contradiction** · **PARTIAL** · CLAUDE.md working agreement + invariant 7 vs BP §13.4-7, §12 Phase 0, SD §5.6 · found by the *scope-sequencing* reader

**Evidence**

```
CLAUDE.md:22 — "LLM code paths go through `extract/llm/client.py` (LiteLLM) and `extract/llm/budget.py` only. Never import `litellm` or any provider SDK elsewhere"; CLAUDE.md:34 — "goes through LiteLLM in `extract/llm/client.py` — no provider SDK imports anywhere else."  vs  BLUEPRINT.md:568 — "nothing outside `extract/llm/client.py`, `caps.py` and the optional batch backends may import `litellm` or any provider SDK."  SYSTEM_DESIGN.md:1232 — "`provider = model.split(\"/\")[0]`; `supports_response_schema`, `supports_prompt_caching`, `has_price = model in litellm.model_cost`" (this is caps.py).  BLUEPRINT.md:387 — "extract/llm/client.py + caps.py minimal + `regthreads llm probe`" (a Phase 0 task).
```

**Why it matters.** caps.py cannot be written as specified without importing litellm, and it is a Phase 0 deliverable. An implementer obeying CLAUDE.md literally will either smuggle capability probing into client.py (bloating the one file the invariant exists to keep auditable) or stall on an apparent invariant violation on day one. batch.py's `anthropic` backend (SD:1329 "the one place a provider-specific client may be used") is likewise forbidden by CLAUDE.md but allowed by the blueprint.

**Corrected claim (act on this, not the title).** CLAUDE.md's two-line summary of invariant 7 (lines 22 and 34) has drifted from BP §13.4-7 (BLUEPRINT.md:568) in both directions: it drops the `caps.py` and optional-batch-backend exemptions that SD §5.6 requires (SD:1232 has caps.py reading `litellm.model_cost`; SD:1230 names caps.py and the batch backends as the only places with provider branches; SD:1329 allows a provider-specific client in the `anthropic` batch backend), and it adds `budget.py`, which BP:568 omits although SD:1321 has budget.py pricing from "LiteLLM's price map". This is editorial drift in a summary, not a design conflict: CLAUDE.md:13 already says the documents win and to fix the file, and CLAUDE.md:70 already lists caps.py and batch.py in its own repo map, so an implementer has no ambiguity about what to build. Fix: restate CLAUDE.md:22 and :34 as "only `extract/llm/{client,caps,batch}.py` may import `litellm` or a provider SDK; every call still passes `budget.check()` and is logged in `llm_calls`", and either add budget.py to that list or route its price lookup through `caps.py` so BP:568 and CLAUDE.md agree. No code change.

**Recommendation.** Fix CLAUDE.md (docs win): restate invariant 7 as "only `extract/llm/{client,caps,batch}.py` may import litellm or a provider SDK; every call still passes budget.check() and is logged in llm_calls". No code change.

### F27 · Phase 0 DoD requires /health 200, but §7 specifies 503 until a pipeline tick exists

**Contradiction** · **PARTIAL** · BP §12 Phase 0 DoD vs SD §7, BP §12 Phase 1 · found by the *scope-sequencing* reader

**Evidence**

```
BLUEPRINT.md:389 — "Definition of Done: `docker compose up` → /health 200"  vs  SYSTEM_DESIGN.md:1508-1509 — "Endpoint: GET /health → 200 {\"status\":\"ok\",\"db\":\"ok\",\"last_pipeline_tick\": ts} | 503 when DB unreachable or last tick > 60 min ago".  No Phase 0 task creates the API: the api app first appears at BLUEPRINT.md:399 — "api: /api/v1/events, /events/{id}, /events/{id}/text, /search (FTS only for now), pages / and /events/{id}" (Phase 1), while §9 puts /health in BLUEPRINT.md:276 — "app.py    # FastAPI factory, routers, static, templates, /health".
```

**Why it matters.** In Phase 0 nothing has ever run `pipeline tick`, so `last_pipeline_tick` is NULL or ancient and a spec-faithful /health returns 503 — the phase can never be closed. The Phase 0 task list also never says to build api/app.py or the compose `api` service's entrypoint, yet its DoD depends on both.

**Corrected claim (act on this, not the title).** §7 (SYSTEM_DESIGN.md:1508-1509) does not say what GET /health returns when `last_pipeline_tick` is NULL, i.e. before any `pipeline tick` has ever run — "503 ... when last tick > 60 min ago" presupposes a tick exists. Since Phase 0's DoD (BLUEPRINT.md:389) requires /health 200 at a point where no tick has run, §7 should state explicitly: NULL `last_pipeline_tick` ⇒ 200 with `"last_pipeline_tick": null`; 503 only for DB unreachable, or a tick that exists and is older than 60 min. This is a one-line clarification, not a blocking contradiction — BLUEPRINT wins on sequencing, so the intended behavior is already determinable. The claim's further assertions are wrong: the compose `api` service IS a Phase 0 task (BLUEPRINT.md:379), and §13.1's Phase 0 bootstrap already runs `docker compose up -d api scheduler` then opens /health (BLUEPRINT.md:483-484), with Phase 0's stated goal being a "walking skeleton". Only the api/app.py checkbox itself is unstated in the Phase 0 list, which is an editorial omission worth fixing alongside the §7 clarification.

**Recommendation.** Add an explicit Phase 0 task "api/app.py factory + /health + compose api service", and amend §7: `last_pipeline_tick` NULL ⇒ still 200 with `"last_pipeline_tick": null` (503 only for DB unreachable, or a tick that exists and is older than 60 min).

### F28 · Phase 0 cannot be closed without GCP credentials + Model Garden enablement, and strict gating blocks Phase 1

**Blocked on owner** · **PARTIAL** · BP §12 Phase 0 DoD, Appendix A V12/V16, SD §5.6, CLAUDE.md working agreement · found by the *scope-sequencing* reader

**Evidence**

```
BLUEPRINT.md:390 — "`regthreads llm probe` passes (validated JSON, cost resolved); every VERIFY row in Appendix A has a recorded outcome."  BLUEPRINT.md:605 — "V16 | Vertex AI: Claude Haiku 4.5 enabled in the project's Model Garden and served in `VERTEXAI_LOCATION`; service account has Vertex AI User; quota (RPM) sufficient…"  SYSTEM_DESIGN.md:1335 — "Phase 0 requires a passing probe for `LLM_MODEL` before any extraction code is written against it".  CLAUDE.md:17 — "Implement phases in §12 order (Phase 0 → 5…). Do not start a phase before the previous Definition of Done is met."
```

**Why it matters.** The probe needs a service-account JSON, VERTEXAI_PROJECT, a region where the model is served and a Model Garden enablement — none of which an implementer can produce. Read strictly, Phases 1–2 (adapters, parsing, rules — none of which touch the LLM) are blocked behind a credential, even though no LLM code is needed until Phase 2 (BLUEPRINT.md:410).

**Corrected claim (act on this, not the title).** BLUEPRINT.md:390's Phase 0 DoD states the `llm probe` gate more bluntly than SYSTEM_DESIGN.md:1335, which scopes it to "before any extraction code is written against it" — i.e. Phase 2 (BLUEPRINT.md:410), not Phase 1. Combined with the strict ordering at BLUEPRINT.md:459 and CLAUDE.md:17, a literal reading also gates Phase 1 (adapters, parsing, rules — no LLM) behind a Vertex credential. This is an editorial misalignment, not a design defect: SD already scopes the gate correctly, and splitting the DoD (0a gates Phase 1, 0b gates Phase 2) is a reasonable wording fix.

Two parts of the original claim are wrong: (1) the VERIFY-outcome half is already resolved — BLUEPRINT.md:385 has the probe print PASS/FAIL/UNKNOWN and invariant 11 (BLUEPRINT.md:572) gates only *hardcoding* on a PASS, so recording V12/V16 as UNKNOWN already satisfies the DoD and needs no change; (2) blocking Phase 2 behind a passing probe is correct by design, not a bug. The credential itself is a deliberate owner-supplied bootstrap input (BLUEPRINT.md:473-476, §13.1), not a documentation gap. Nothing an implementer writes changes under the split, since `llm probe` is already the last Phase 0 task.

**Recommendation.** Split the Phase 0 DoD: 0a (repo, compose, DDL, config sync, PoliteClient, `sources probe --all`, source VERIFY rows) gates Phase 1; 0b (`llm probe` passing, V12/V16 recorded) gates Phase 2 only. Record V12/V16 as UNKNOWN-pending-credential in docs/source-notes.md meanwhile.

### F29 · Probing live sources needs a real contact address and repo URL; two conflicting User-Agent definitions

**Blocked on owner** · **PARTIAL** · BP §0.2 NFR-4, §13.2 vs SD §4.2, §4.4 · found by the *scope-sequencing* reader

**Evidence**

```
BLUEPRINT.md:42 — "descriptive User-Agent with contact address"; BLUEPRINT.md:504 — "CONTACT_EMAIL=you@example.com        # embedded in User-Agent per robots etiquette".  SYSTEM_DESIGN.md:567 — "`User-Agent: regthreads/0.1 (+https://github.com/<owner>/regthreads; contact: <email from settings>)`"  vs  SYSTEM_DESIGN.md:677 — "user_agent: \"regthreads/0.1 (+https://github.com/OWNER/regthreads; contact: CONTACT_EMAIL)\"" under `config/sources.yaml` `defaults:`.
```

**Why it matters.** Phase 0 runs `sources probe --all` against RBI/SEBI/NPCI/Reddit — SEBI is documented as 403-ing aggressive clients (SD:606) and Reddit blocks default UAs (SD:668). Probing with the literal placeholder violates NFR-4 and risks a block on the exact sources the phase must fixture. Separately, the UA exists in two places (built in PoliteClient from settings vs a `defaults.user_agent` YAML key) with no stated precedence, so two implementers will build two mechanisms.

**Corrected claim (act on this, not the title).** Phase 0's documented bootstrap probes live sources with a placeholder contact address. BLUEPRINT.md:476 tells you to `cp .env.example .env` and fill only API_KEY, VERTEXAI_PROJECT, VERTEXAI_LOCATION, LLM_MODEL and the optional SMTP/TELEGRAM vars — CONTACT_EMAIL is omitted — and BLUEPRINT.md:480 then runs `sources probe --all` against SEBI (SD:606, "403 on aggressive clients — spacing + UA") and Reddit (SD:668, "Reddit blocks default UAs"). Probing with the default `CONTACT_EMAIL=you@example.com` (BP:504) violates NFR-4 (BP:42). Separately, the repo-URL half of the UA has no configuration home: SD:567 writes `<owner>` and SD:677 writes `OWNER`, and no REPO_URL setting exists in §13.2 or anywhere else in either document.

There is NO conflict between the two User-Agent definitions. §4.2 already sources PoliteClient's other knobs from the same `config/sources.yaml` `defaults:` block (SD:570 cites `config.domain_min_interval_s`, which is the line directly below the disputed `user_agent:` key at SD:678), and SD:567's "<email from settings>" states where the email comes from — so `CONTACT_EMAIL` in the YAML is a template token for the env var of the same name, one mechanism, not two. Drop the "two conflicting mechanisms / no stated precedence" framing.

Fix: owner supplies CONTACT_EMAIL and the GitHub owner/repo URL before the first probe; add CONTACT_EMAIL to the §13.1 fill list; add a REPO_URL setting (or pin the literal repo URL) and state in §4.2 in one sentence that `defaults.user_agent` is interpolated from settings.

**Recommendation.** Owner supplies CONTACT_EMAIL and the repo URL before the first probe. Make settings the single source of the UA (PoliteClient composes it from CONTACT_EMAIL + a `REPO_URL` setting) and delete `defaults.user_agent` from config/sources.yaml, or make the YAML value a template interpolated from settings — state which in §4.2.

### F30 · The CLI surface differs across §9, §13.1, §11.2/§11.3, §12 and CLAUDE.md

**Ambiguity** · **PARTIAL** · BP §9 cli.py vs §13.1, §11.2, §11.3, §12 Phase 2, CLAUDE.md commands · found by the *scope-sequencing* reader

**Evidence**

```
BLUEPRINT.md:193-195 enumerates the whole CLI — "Typer app: sources {sync,probe,discover-newsrooms}, llm probe, fetch, parse, extract {rules,llm,batch-submit,batch-poll}, embed, link {run,resolve-pending,report-missing}, threads {run,rebuild,backtest,split}, digest, health, eval {run,label,import}, backfill, pipeline tick, serve, scheduler".  Missing from it but required elsewhere: BLUEPRINT.md:478 — "uv run regthreads db upgrade    # alembic upgrade head" (also BLUEPRINT.md:381 and CLAUDE.md:45); BLUEPRINT.md:362 — "`regthreads eval freshness --days 30`" (also BLUEPRINT.md:453).  And a flag that §11.2 does not define: BLUEPRINT.md:345 — "### 11.2 Metrics (`regthreads eval run [--stage rules|llm|final]`)" vs BLUEPRINT.md:411 — "run gold-30 with each (`eval run --stage llm --model …`)".
```

**Why it matters.** §9 is the file-level contract an implementer builds cli.py from; a Phase 0 DoD command (`db upgrade`) and a Phase 5 DoD command (`eval freshness`) are absent from it, and `eval run --model` appears only in a Phase 2 task. Building from §9 alone yields a CLI that cannot execute §13.1's own bootstrap sequence.

**Corrected claim (act on this, not the title).** §9's `cli.py` inline comment (BLUEPRINT.md:193-195) is a stale annotation inside the directory tree, not the CLI contract — §9 is consistently labelled "directory layout" (BLUEPRINT.md:12, SYSTEM_DESIGN.md:7, CLAUDE.md:10, CLAUDE.md:60). It omits three commands used elsewhere in the same document: `db upgrade` (BLUEPRINT.md:381, :478, CLAUDE.md:45), `eval freshness` (BLUEPRINT.md:360, :453), and the `--model` override on `eval run` (BLUEPRINT.md:411). Of these, only `eval run --model` is a substantive gap: it is used in the Phase 2 task list but is not defined by §11.2, which documents `--stage` alone (BLUEPRINT.md:345, :358). `db upgrade` and `eval freshness` are each named as explicit tasks in the §12 phase that builds them, so an implementer following the mandated §12 order does not lose them. Fix: add the `--model` override to §11.2's command signature, and refresh the §9 comment (or replace the enumeration with a pointer to §11/§12/§13.1) so the tree stops presenting itself as exhaustive.

**Recommendation.** Make §9's cli.py line the single enumeration and add `db {upgrade,downgrade}`, `eval freshness`, and the `--model` override on `eval run`. Regenerate CLAUDE.md's command list from it.

---

## Phase 1

### F31 · Cursor ORDER BY is (published_at DESC, id DESC) but the index is (published_at DESC, id ASC)

**Contradiction** · **CONFIRMED** · SD §7 vs SD §3.2 / §3.3 · found by the *api-digest-ops* reader

**Evidence**

```
SYSTEM_DESIGN.md:1440 — "Cursor pagination on `(published_at DESC, id DESC)`: responses carry `next_cursor` (opaque base64 of `published_at|id`); pass as `?cursor=`."
SYSTEM_DESIGN.md:325 — "CREATE INDEX events_published_idx        ON events (published_at DESC, id);          -- cursor pagination"
SYSTEM_DESIGN.md:532 — "`events` by `(published_at DESC, id)` for lists — cursor pagination uses this composite index"
```

**Why it matters.** A btree on (published_at DESC, id ASC) can be read forward or backward, giving (published_at DESC, id ASC) or (published_at ASC, id DESC). It cannot produce (published_at DESC, id DESC) as an ordered index scan, so the keyset query `WHERE (published_at, id) < (:p,:i) ORDER BY published_at DESC, id DESC` falls back to a sort of the whole filtered set. The implementer writes the DDL from §3 verbatim (Phase 0, "Alembic 0001_initial = §3 verbatim") and then the §7 pagination it is supposed to serve does not use it — silently, since it still returns correct rows.

**Recommendation.** Make the index `ON events (published_at DESC, id DESC)` and keep §7's ordering, and fix the §3.3 prose to match. (Either direction works as long as all three agree; DESC/DESC is the one §7 already specifies.)

### F32 · `GET /events?q=` switches to RRF ranking but still returns a date-ordered cursor

**Contradiction** · **CONFIRMED** · SD §7 (events) vs SD §7 (pagination preamble, search) · found by the *api-digest-ops* reader

**Evidence**

```
SYSTEM_DESIGN.md:1457 — "q: free text (hybrid search; when present, results are ranked by RRF instead of date)"
SYSTEM_DESIGN.md:1440 — "Cursor pagination on `(published_at DESC, id DESC)`: responses carry `next_cursor` (opaque base64 of `published_at|id`)"
SYSTEM_DESIGN.md:1494 — "Response 200: items: [{event: EventSummary, score, matched: fts|vector|both}]"
```

**Why it matters.** A `published_at|id` cursor cannot paginate an RRF ranking — the next page's boundary is a score, not a date, and RRF scores are not monotonic in published_at. The events endpoint's contract (`next_cursor`) is therefore undefined exactly when `q` is present, and the endpoint also has no place to return `score`/`matched`. An implementer will either emit a cursor that silently returns wrong pages or ignore `q`+`cursor` combinations differently from a colleague.

**Recommendation.** Drop RRF from `/events` — make `q` on `/events` a plain FTS filter that preserves date ordering and the date cursor — and keep hybrid ranking only on `/search`, which is already limit-based (`limit` default 20, max 100) with no cursor. If RRF on `/events` is wanted, specify an offset-based `page` parameter for the `q` case and say `next_cursor` is null.

### F33 · §5.2 rule 5 (phased) is unreachable: it requires ≥2 matches of rules that already stopped the search

**Contradiction** · **CONFIRMED** · SD §5.2 preamble vs SD §5.2 rule 5 · found by the *extraction-rules* reader

**Evidence**

```
SYSTEM_DESIGN.md:1133 `Search order is top-down; the first match sets the provisional value.`
SYSTEM_DESIGN.md:1141 `| 5 | ≥ 2 distinct dates matched by rules 2–3, or phrase `in a phased manner` / `phase I` | phased | earliest date; all in `effective_dates[]` with `scope` = surrounding 80 chars | 0.60 |`
SYSTEM_DESIGN.md:1138 `| 2 | `(with effect from\|w\.e\.f\.?\|effective from\|effective\|shall (come\|be) into (force\|effect) (on\|from\|with effect from)\|applicable from) <DATE>` | explicit | DATE | 0.90 |`
```

**Why it matters.** Under strict top-down first-match, any document with two `w.e.f.` dates matches rule 2 on the first one and never reaches rule 5, so `effective_date_kind='phased'` is only ever produced by the literal phrases "in a phased manner"/"phase I" — and even then rule 2 fires first if any of those phased clauses uses "with effect from". Phased rollouts (the tokenisation and card-on-file circulars, most NPCI go-live schedules) are exactly the class this system exists to track, and they will all be recorded as a single `explicit` date at confidence 0.90 — which also beats the LLM in the §5.6 merge (`rules if conf_rules ≥ 0.85`), so the LLM cannot correct it either. `effective_dates[]` stays empty and the §11.2 `effective_date_kind` ≥85% target absorbs the error.

**Recommendation.** Make the pass two-phase instead of first-match: collect *all* rule 1–4 matches with their spans, then classify — ≥2 distinct dates from rules 2–3 (or a phased phrase) → `phased` (earliest date, every match in `effective_dates[]`), otherwise the highest-priority single match wins with its stated confidence. Keep 0.60 for the phased verdict so the LLM can still override it.

### F34 · Cursor payload encoding is unspecified — timestamp precision decides whether rows are skipped

**Ambiguity** · **PARTIAL** · SD §7 vs BP §10 · found by the *api-digest-ops* reader

**Evidence**

```
SYSTEM_DESIGN.md:1440 — "responses carry `next_cursor` (opaque base64 of `published_at|id`)"
BLUEPRINT.md:317 — "`q` length ≤ 200; cursor decoding failures → 400."
```

**Why it matters.** `published_at` is `timestamptz` with microsecond precision. "base64 of published_at|id" does not say the serialization: ISO-8601 with microseconds, ISO with seconds, or epoch seconds. Two competent implementers will differ, and anyone who picks second precision loses rows whenever two events share a second (RBI/BSE burst-publish) because the keyset predicate `(published_at, id) < (:p, :i)` compares a truncated timestamp. There is also no stated tamper/validity rule, so "cursor decoding failures → 400" has no definition of failure.

**Corrected claim (act on this, not the title).** SD §7 (SYSTEM_DESIGN.md:1440) leaves the byte-level serialization inside the opaque cursor unstated: "base64 of `published_at|id`" does not say ISO-8601 vs epoch, nor the sub-second precision. Everything that affects query correctness is already specified — the ordering `(published_at DESC, id DESC)` at SD:1440, the tie-break column in the index at SD:325, and the 400-on-decode-failure rule at BLUEPRINT.md:318 — and because the cursor is opaque and round-trips within one service, two implementers differing on the format breaks nothing as long as encode and decode match. The residual risk is only a deliberately lossy encoding (e.g. `int(ts.timestamp())`), and even that is inert for the sources in §4.2, whose `published_at` values (RSS pubDate, index-table date, PDF header date, BSE NEWS_DT — SD:591, SD:621, SD:636) never carry sub-second precision; equal whole-second timestamps are handled by the specified id tie-break, contrary to the claim's burst-publish scenario. Worth one editorial sentence pinning the format — `base64url(f"{published_at.isoformat(timespec='microseconds')}|{id}")` decoded with the row-value predicate `(published_at, id) < (cursor_ts, cursor_id)` — but it is not a latent row-skipping defect, and no tamper rule is needed for an unauthenticated read cursor over public data.

**Recommendation.** Specify exactly: `base64url(f"{published_at.isoformat(timespec='microseconds')}|{id}")`, compared with the row-value predicate `(published_at, id) < (cursor_ts, cursor_id)`; a cursor that is not valid base64, has the wrong field count, or whose parts do not parse as timestamptz/uuid → 400.

### F35 · Fetch cadence is specified in three places with different values (cadence_minutes, config.active_hours_ist, §2.4 table)

**Contradiction** · **PARTIAL** · SD §4.4 vs SD §2.4 vs SD §3.2 sources · found by the *config-adapters* reader

**Evidence**

```
SD §4.4, SYSTEM_DESIGN.md:769 (npci_rupay): "    cadence_minutes: 120" and SYSTEM_DESIGN.md:779/789/799 (imps/nach/aeps): "    cadence_minutes: 180"
SD §2.4, SYSTEM_DESIGN.md:132: "| `fetch npci_*` (one job per product page) | every 60 min 08:00–22:00, every 3 h otherwise |"
SD §4.4, SYSTEM_DESIGN.md:688 (rbi_notifications): "    cadence_minutes: 30"
SD §2.4, SYSTEM_DESIGN.md:130: "| `fetch rbi_notifications`, … | every 30 min 08:00–22:00, hourly otherwise |"
SD §4.4, SYSTEM_DESIGN.md:836-837 (bse_announcements): "      active_hours_ist: {start: 9, end: 20}\n      active_days: [mon, tue, wed, thu, fri]"
SD §2.4, SYSTEM_DESIGN.md:133: "| `fetch bse_announcements` | every 20 min 09:00–20:00 on Mon–Fri; every 2 h otherwise |"
SD §3.2, SYSTEM_DESIGN.md:198: "  cadence_minutes         int NOT NULL,"
```

**Why it matters.** `cadence_minutes` is a NOT NULL column synced from YAML in Phase 0, but it cannot express 'every 30 min in the day window, hourly at night', and for NPCI the two documents give different numbers outright (120/180 in YAML vs 60 in the schedule table). BSE adds a third mechanism, `config.active_hours_ist`/`active_days`, that only one source has and that nothing says who reads. An implementer building scheduler.py in Phase 1 must pick: register jobs from the DB (and lose the day/night split) or hardcode §2.4 (and make cadence_minutes dead config the /sources API still reports, SD:1501).

**Corrected claim (act on this, not the title).** `cadence_minutes` (SYSTEM_DESIGN.md:198, set per source in §4.4) is never explicitly assigned a consumer where it is defined. Its only documented uses are the §8.2 staleness rule at :1600 ("now − last_success_at > 3 × cadence") and the /sources payload at :1502; the actual job schedule is §2.4, which :122 and BLUEPRINT.md:274 both name as the scheduler's spec. So it is a health threshold, not a schedule — but the §4.4 preamble (:674-675) does not say so, and the NPCI values (120 at :769, 180 at :779/:789/:799) diverging from §2.4:132's uniform "60 min 08:00–22:00, every 3 h otherwise" invite the misreading. Fix: one sentence in §4.4 stating that cadence_minutes feeds §8.2 staleness and /sources only, and that the fetch schedule is §2.4. Separately, BSE's `config.active_hours_ist`/`active_days` (:836-837) duplicates §2.4:133 with no stated reader — either name its reader or drop it. No contradiction, no change to Phase 0 or Phase 1 code.

**Recommendation.** Make the DB the single source of truth and widen the YAML to carry the whole schedule: `cadence_minutes` plus optional `off_hours_cadence_minutes`, `active_hours_ist`, `active_days` — all in `config` except the existing column. scheduler.py builds every job from the synced `sources` rows; §2.4 becomes the documented expected OUTPUT of that, not a second specification. Fix the NPCI numbers in one direction and say which.

### F36 · The SSRF host allow-list has no entries in any config and, as specified, would block BSE attachments and RBI PDFs

**Runtime risk** · **PARTIAL** · BP §10 vs SD §4.4 / §4.3 / §3.2 sources · found by the *config-adapters* reader

**Evidence**

```
BP §10, BLUEPRINT.md:323: "**SSRF/scraping hygiene:** adapters only fetch URLs whose host is in the source's allow-list (`config.allowed_hosts`, derived from the source URL + known document hosts such as `rbidocs.rbi.org.in`); redirects off-list are refused."
SD §4.4, SYSTEM_DESIGN.md:681-925: no source in the sources.yaml sample carries an `allowed_hosts` key.
SD §4.3, SYSTEM_DESIGN.md:633: "`https://api.bseindia.com/BseIndiaAPI/api/AnnGetData/w?…`"
SD §4.3, SYSTEM_DESIGN.md:636: "`ATTACHMENTNAME` → `https://www.bseindia.com/xml-data/corpfiling/AttachLive/{ATTACHMENTNAME}` → `pdf_url` (authoritative text); … Event `url` = the company's announcements page on bseindia.com."
SD §4.3, SYSTEM_DESIGN.md:588: "RSS `link` → landing page (legacy `…/NotificationUser.aspx?Id=…&Mode=0` or new `…/web/rbi/-/notifications/<slug>`) → first `<a href*=\"rbidocs.rbi.org.in/rdocs/…/PDFs/…PDF\">`"
SD §3.2, SYSTEM_DESIGN.md:204: "  robots_allowed          boolean,"
```

**Why it matters.** Implemented literally as 'derived from the source URL', the allow-list for bse_announcements is `{api.bseindia.com}` and every attachment download (the authoritative text) is refused; for rbi_notifications it is `{www.rbi.org.in}` and every PDF on rbidocs.rbi.org.in is refused — and rbi_notifications' own links cross to website.rbi.org.in. Implemented loosely (suffix match on the registrable domain), the control stops being one. Either way it is decided ad hoc per adapter at Phase 1/4, long after the security checklist was ticked. The same per-source/per-domain mismatch hits `robots_allowed`: it is one boolean on the source, but rbi_notifications reads two hosts' robots.txt and stores documents from a third, and nothing says which verdict the column holds.

**Corrected claim (act on this, not the title).** `config.allowed_hosts` is asserted as a completed control in the BP §10 security checklist (BLUEPRINT.md:323) but is specified nowhere: it is absent from the §3.2 `sources.config` comment (SYSTEM_DESIGN.md:203), from the §4.2 PoliteClient behaviour list (SYSTEM_DESIGN.md:564-573, which sets `follow_redirects=True` and never mentions host checking or redirect refusal), and from every source in the §4.4 sample (671-925) — the string appears once in the entire doc set. Because SYSTEM_DESIGN wins on design and its PoliteClient has no allow-list, precedence resolves the conflict by removing the control rather than defining it. Fix: add `allowed_hosts` to the §3.2 config comment, list it per source in §4.4 (rbi_*: www.rbi.org.in, website.rbi.org.in, rbidocs.rbi.org.in; sebi_rss: www.sebi.gov.in; npci_*: www.npci.org.in; bse_announcements: api.bseindia.com, www.bseindia.com), and add exact-host membership on every request and every redirect hop to the §4.2 PoliteClient list. NOT part of the finding: the claim that literal implementation blocks RBI PDFs and BSE attachments — BLUEPRINT.md:323 says the list is derived from the source URL "+ known document hosts such as rbidocs.rbi.org.in", naming the RBI host outright, and SYSTEM_DESIGN.md:831 already carries the BSE attachment host in that source's config. Also NOT part of the finding: the `robots_allowed` per-host complaint — SYSTEM_DESIGN.md:568 already specifies a per-domain robots cache with the column as an explicit mirror, so the recommended redesign is already the design; at most, say which verdict the mirror column stores. O […]

**Recommendation.** Put `allowed_hosts` in each source's `config` in §4.4 explicitly and exhaustively (rbi_*: `www.rbi.org.in`, `website.rbi.org.in`, `rbidocs.rbi.org.in`; sebi_rss: `www.sebi.gov.in`; npci_*: `www.npci.org.in`; bse_announcements: `api.bseindia.com`, `www.bseindia.com`), and have PoliteClient enforce exact-host membership on every request and every redirect hop. Give the BSE event landing-URL template a VERIFY row alongside V8, since `events.url` is NOT NULL and the pattern is currently unspecified. Either drop `sources.robots_allowed` in favour of a per-host cache or define it as 'false if any required host disallows'.

### F37 · events.published_at is NOT NULL but ListingItem.published_at is optional and is resolved only after parsing

**Contradiction** · **PARTIAL** · SD §4.1 vs SD §3.2 events vs SD §4.3 (NPCI) / §2.2 · found by the *config-adapters* reader

**Evidence**

```
SD §4.1, SYSTEM_DESIGN.md:551: "    published_at: datetime | None     # tz-aware; None → resolved later from document"
SD §3.2, SYSTEM_DESIGN.md:280-281: "  published_at              timestamptz NOT NULL,\n  published_at_confidence   real NOT NULL DEFAULT 1.0,     -- <1 when inferred from filename/fetch time"
SD §4.1, SYSTEM_DESIGN.md:562: "… → `to_event_stub` → insert `events` (ON CONFLICT (dedup_key) DO NOTHING) → update `fetch_runs`."
SD §2.2, SYSTEM_DESIGN.md:97-98: "| **fetch** | `sources` row + adapter | `fetch_runs` row; new `raw_documents`; `events` stubs with `extraction_status='pending'` … | **parse** | `raw_documents` with `text IS NULL` |"
SD §4.3, SYSTEM_DESIGN.md:621: "**published_at.** From listing if a date is shown; else PDF page-1 date (`25th September 2020`, `September 25, 2020`, `25.09.2020`); else `/<yyyy>/` from the path with `published_at_confidence=0.3` and the fetch date."
```

**Why it matters.** The event row is inserted during fetch, before the parse stage has produced any PDF text, yet NPCI's documented fallback chain reaches the page-1 date only after parsing. So for the common NPCI listing with no visible date the driver has nothing to put in a NOT NULL column and the insert raises. Two implementers diverge: one inserts `now()` at confidence 0.3 and never revisits it (permanently wrong dates on the digest's date-ordered list, and a bogus `eval freshness` capture_delay per BP §11.3), the other defers the event insert until after parse, which changes the whole pipeline shape in §2.2.

**Corrected claim (act on this, not the title).** SD:551's `ListingItem.published_at` comment ("None → resolved later from document") is dangling: no stage in §2.2, §5.2 or §5.7 ever revises `events.published_at` after the fetch-time insert at §4.1:562, so the parse-dependent rungs of the documented fallback chains are unreachable as written. This is NOT a NOT NULL violation for NPCI — §4.3:621 terminates in `/<yyyy>/` from the href plus the fetch date at `published_at_confidence=0.3`, available in `list_items`, and §3.2:281's comment ("<1 when inferred from filename/fetch time") sanctions it — so NPCI merely never reaches its PDF page-1 date rung. The genuine gap is RBI at §4.2:591, whose chain "RSS published → else index table date → else PDF header date" ends on a parse-only rung with no fetch-time terminal fallback. Fix, editorially and in one place: give RBI an NPCI-style terminal fallback (fetch date at confidence < 1.0), and either delete the PDF-date rungs and the :551 comment, or add one line to §5.2 stating that the rules stage MAY overwrite `published_at` while `published_at_confidence < 1.0`, recording provenance in `extraction_meta` — noting that §5.2 rules 1 and 4 compute `effective_date` from the published date, so a low-confidence published_at propagates.

**Recommendation.** Keep the insert in fetch and make the fallback explicit and revisable: `published_at = item.published_at or <listing/path year date> or fetch_time`, with `published_at_confidence < 1.0` whenever it was not the source's own date, and add a rule to §5.2 that the rules stage MAY overwrite `published_at` while confidence < 1.0 (recording provenance in extraction_meta). State it in §4.1 so the driver, not each adapter, owns the fallback.

### F38 · §4.1 uses Source / RawDocument / FetchRun / EventStub / DocKind as type names that no section defines

**Ambiguity** · **PARTIAL** · SD §4.1 vs BP §9 (fetch/base.py, db/models.py) vs BP §13.4-2 · found by the *config-adapters* reader

**Evidence**

```
SD §4.1, SYSTEM_DESIGN.md:556-559: "    def list_items(self, client: PoliteClient, source: Source, run: FetchRun) -> list[ListingItem]: …\n    def resolve_document(self, client: PoliteClient, item: ListingItem) -> str: …\n    def to_event_stub(self, item: ListingItem, raw: RawDocument, source: Source) -> EventStub: …\n    def doc_kind_for(self, item: ListingItem) -> DocKind | None: …"
BP §9, BLUEPRINT.md:215: "│   │   ├── base.py                # ListingItem, EventStub, SourceAdapter protocol, registry"
BP §9, BLUEPRINT.md:200: "│   │   ├── models.py              # SQLAlchemy 2.0 mapped classes mirroring §3 (pgvector Vector(384))"
BP §13.4, BLUEPRINT.md:563: "2. **Adapters do no I/O except through `PoliteClient`** and never call the LLM, parse PDFs, or write to the DB directly (the driver does)."
```

**Why it matters.** Only `ListingItem` is specified; `EventStub` is named in the layout but its fields appear nowhere, although `to_event_stub` must satisfy every NOT NULL on `events` (title, url, issuer, source_type, published_at, content_hash, dedup_key per §5.0, is_fact_source). Passing the SQLAlchemy `Source`/`FetchRun`/`RawDocument` rows into adapters also puts live ORM objects behind the 'adapters never touch the DB' line — a lazy attribute access is a query, and after a session closes it raises `DetachedInstanceError`, which will show up as a flaky Phase 1 bug rather than a design error. `run` is additionally unused by every adapter in §4.3 once listing_hash is moved to the driver.

**Corrected claim (act on this, not the title).** SD §4.1 (SYSTEM_DESIGN.md:556-559) names `EventStub` as the return type of `SourceAdapter.to_event_stub`, and BP §9 (BLUEPRINT.md:215) lists it in `fetch/base.py`, but neither document ever gives its fields — it is the only undefined name in the protocol. `Source`, `FetchRun`, `RawDocument` and `DocKind` are resolvable (the §3 `sources`/`fetch_runs`/`raw_documents` tables at SYSTEM_DESIGN.md:190-235 plus the `doc_kind` ENUM at SYSTEM_DESIGN.md:169, mirrored by `db/models.py` per BLUEPRINT.md:200), so they are not part of the defect. Fix: specify `EventStub` in §4.1 with the fetch-time columns the driver needs to satisfy the `events` NOT NULLs at SYSTEM_DESIGN.md:270-305 (source_type, issuer, title, url, published_at, content_hash, dedup_key, is_fact_source), and state whether the adapter or the driver supplies `dedup_key`/`content_hash` given §5.0 and invariant 4. Secondary, editorial: §4.1 should say who computes `listing_hash` (driver vs adapter), since §4.3's NPCI entry at SYSTEM_DESIGN.md:620 leaves it unowned and no §4.3 adapter otherwise reads `run`. The invariant-2 claim is not a defect: BLUEPRINT.md:563 forbids adapter-initiated I/O and DB writes, not passing loaded row objects in; whether to hand adapters ORM rows or frozen views is an implementation choice, not a documented contradiction.

**Recommendation.** Define `EventStub` as a Pydantic model in §4.1 with exactly the fetch-time columns of `events`, and pass adapters frozen Pydantic views (`SourceConfig` with key/issuer/url/config/retention, `RawDocRef` with url/content_hash/mime) instead of ORM rows. Drop `run` from `list_items` once the driver owns listing_hash, or say precisely what an adapter reads from it.

### F39 · "Own reference = first match in 600 chars" makes the departmental reference a citation, so reference_aliases is never populated

**Contradiction** · **PARTIAL** · SD §5.1 "Own vs cited references" vs SD §4.3 RBI vs SD §3.2 reference_aliases · found by the *extraction-rules* reader

**Evidence**

```
SYSTEM_DESIGN.md:1127 `**Own vs cited references.** A document's own reference is the first match within the first 600 characters of text (header region); every other match in the text is a citation → `references_out`. … Self-citations are removed.`
SYSTEM_DESIGN.md:589 `- **Reference numbers.** PDF header lines: `RBI/2025-26/28` (top-level) and `DOR.LRG.REC.18/03.10.001/2025-26` (departmental).`
SYSTEM_DESIGN.md:290 `  reference_aliases         text[] NOT NULL DEFAULT '{}',  -- departmental refs, short forms`
SYSTEM_DESIGN.md:1122 `3. RBI top-level → `RBI/{fy}/{seq}`; RBI departmental kept verbatim after step 1 (`kind='departmental'`);`
```

**Why it matters.** Every RBI circular header carries both numbers, both inside the first 600 characters. Under the stated rule the top-level number becomes `reference_number` and the departmental number — which §3.2 and §5.1 step 3 explicitly say is an *alias* of the same document — becomes an entry in `references_out`, producing a bogus self-`cites` edge or an unresolvable `pending_references` row. "Self-citations are removed" cannot save it, because self-hood is defined by the alias set that this rule just failed to build. Since RBI citations in other circulars are overwhelmingly written in the departmental form, `reference_aliases` staying empty silently kills most of §6.2 citation resolution — which is the backbone of threading.

**Corrected claim (act on this, not the title).** SYSTEM_DESIGN §5.1 "Own vs cited references" (line 1127) states that only the FIRST reference match in the first 600 characters is the document's own; every other match becomes a citation. For RBI this is inconsistent with §3's reference_aliases table (lines 354-361), whose `kind` column enumerates 'departmental' and 'short', and with canonical_ref steps 3 and 5 (lines 1122, 1124), which assign exactly those kinds. Because every RBI circular header carries both the top-level number and the departmental number (line 589), the departmental number is misclassified as a citation: no `kind='departmental'` alias row is ever created for RBI, and each circular emits one unresolvable self-referential pending_references row. The alias set is not empty — invariant (4) at line 536 guarantees a 'top_level' row — and no false `cites` edge is created, since §6.2's resolver never matches the string. The practical cost is degraded, not dead, citation resolution: citations written in departmental form fail exact alias lookup and fall back to §6.1's trigram + cited_date path or stay pending. Fix: treat every match in the header region (first 600 chars, or above the `To,` addressee line that §5.3 step 1 already locates) as the document's own identity — top-level match to reference_number, the rest to reference_aliases with their kind from steps 3-5 — and dedupe references_out against the full alias set rather than reference_number alone.

**Recommendation.** Restate the rule as: *all* matches within the first 600 characters (or above the `To,` addressee line, whichever comes first) are the document's own identity — the top-level match becomes `reference_number`, every other one becomes a `reference_aliases` row with its `kind` from §5.1 steps 3–5; only matches after that header region are citations. Deduplicate `references_out` against the full alias set, not against `reference_number` alone.

### F40 · NPCI canonical form is not stable for citations: FY is derived from the wrong document and leading zeros are unnormalized

**Runtime risk** · **PARTIAL** · SD §5.1 step 5 / NPCI_REF vs SD §6.2 · found by the *extraction-rules* reader

**Evidence**

```
SYSTEM_DESIGN.md:1124 `5. NPCI → `NPCI/{product}/OC-{num}{suffix}/{fy}`; if `fy` unknown, derive from `published_at` (Indian FY starts 1 April) and set `kind='short'` alias `NPCI/{product}/OC-{num}{suffix}` too.`
SYSTEM_DESIGN.md:1113 `NPCI_REF = r"""\bNPCI/(?:(?P<fy1>\d{4}-\d{2})/)?(?P<product>UPI|RUPAY|IMPS|NACH|AEPS|BBPS|NETC|CTS|NFS|BHIM|\*99#)`
SYSTEM_DESIGN.md:1115 `#   NPCI/UPI/OC-95/2020-21   NPCI/UPI/OC 141A/2022-23   NPCI/2015-16/CTS/063`
SYSTEM_DESIGN.md:1370 `    T = reference_aliases[ref]                      # exact`
```

**Why it matters.** Two separate breakages. (a) FY derivation: a 2024 circular citing "OC-141A" has no FY in the cited string, so step 5 derives the FY from `published_at` — but `published_at` here is the *citing* document's date, giving `NPCI/UPI/OC-141A/2024-25` for a circular whose real key is `NPCI/UPI/OC-141A/2022-23`. §6.2's exact lookup then misses, the trigram fallback is filtered by `cited_date ±3d` which is usually absent, and the citation rots in `pending_references`. (b) Leading zeros: `NPCI/2015-16/CTS/063` yields `num='063'` → `NPCI/CTS/OC-063/2015-16`, while the same circular cited as "OC 63" yields `NPCI/CTS/OC-63/...`. No step strips or pads zeros, so one document gets two canonical keys and citation resolution misses again. Both failures are silent — they show up as an ever-growing `pending_references` table, not as an error.

**Corrected claim (act on this, not the title).** SD §5.1 step 5 (SYSTEM_DESIGN.md:1124) leaves NPCI canonical form unstable in two ways, and the fix needs three edits, not two.

1. FY derivation is unscoped. Step 5 says "if `fy` unknown, derive from `published_at`" with no own-vs-cited distinction, and the own/cited split at SD:1126 does not restrict it, so a citation such as `NPCI/UPI/OC-141A` (NPCI_REF makes both FY groups optional, SD:1113) gets the *citing* document's FY. Exact alias lookup (SD:1372) then misses and the ≥0.9 trigram fallback cannot bridge a differing FY segment. Fix: derive FY only where `published_at` is the document's own date.

2. `num` is never normalized. Steps 1-2 cover case, whitespace, dashes and FY format only, so the spec's own example `NPCI/2015-16/CTS/063` (SD:622, 1115) yields `OC-063` while the same circular's own ref built from its listing title ("OC 95" style, SD:622) yields an unpadded `OC-95`-form key. Fix: strip leading zeros from `num` in step 1 or 5, applied to own refs and citations alike. (The claim's example of a bare "OC 63" citation is wrong — that string is NPCI_TITLE, annotated "from listing titles", SD:1116 — but the padded/unpadded collision is real via the title-derived own ref.)

3. The short alias must become unconditional. The claim's proposed fallback — emit the short form for FY-less citations and match `kind='short'` — does not work today, because SD:1124 creates that alias only when the document's own FY is unknown. Every NPCI document needs a `kind='short'` alias for the fallback to resolve.

Both failure modes are silent: they surface as a growing `pending_refer […]

**Recommendation.** Step 5: derive the FY *only* for the document's own reference (where `published_at` is the document's own date); for a citation with no FY in the string, emit the short form `NPCI/{product}/OC-{num}{suffix}` into `references_out` and let §6.2 match it against the `kind='short'` alias. Add an explicit normalization to step 1 or 5: strip leading zeros from `num` (`063` → `63`) before formatting, and note it applies to both own refs and citations so the alias table and `references_out` agree.

### F41 · RBI canonicalization drops the department segment, collapsing distinct Master Direction numbers onto one key

**Pushback** · **PARTIAL** · SD §5.1 grammar vs SD §5.1 canonicalization step 3 vs SD §3.2 · found by the *extraction-rules* reader

**Evidence**

```
SYSTEM_DESIGN.md:1094 `RBI_TOP = r"""\bRBI/(?:[A-Z]{2,5}/)?(?P<fy>\d{4}-\d{2,4})/(?P<seq>\d{1,4})\b"""`
SYSTEM_DESIGN.md:1095 `#   RBI/2025-26/28   RBI/FED/2025-26/29   RBI/2025-2026/27`
SYSTEM_DESIGN.md:1122 `3. RBI top-level → `RBI/{fy}/{seq}`; RBI departmental kept verbatim after step 1 (`kind='departmental'`); RBI press release → `RBI-PR/{fy}/{seq}`.`
SYSTEM_DESIGN.md:324 `CREATE UNIQUE INDEX events_issuer_ref_uq  ON events (issuer, reference_number) WHERE reference_number IS NOT NULL;`
```

**Why it matters.** The grammar captures the optional `[A-Z]{2,5}` department segment but step 3's output template `RBI/{fy}/{seq}` has no slot for it, so `RBI/FED/2025-26/29` canonicalizes to `RBI/2025-26/29`. RBI's Master Direction series is numbered per department and restarts at 1 (`RBI/FED/2015-16/1`, `RBI/DPSS/2015-16/1`, `RBI/DNBR/2015-16/1`), and it shares the number space with the plain circular series `RBI/2015-16/1`. Canonicalization therefore maps three or four genuinely different documents onto one key: the second one to arrive hits `events_issuer_ref_uq` and is discarded as a duplicate, and any citation to one of them resolves to whichever arrived first. The transformation is also not reversible, so `reference_number` no longer reproduces the string printed on the PDF and the §11.2 `reference_number` exact-match metric measures the wrong string.

**Corrected claim (act on this, not the title).** SD §5.1 canonicalization step 3 (SYSTEM_DESIGN.md:1122) deliberately drops the department segment that RBI_TOP matches — the segment is non-capturing at SYSTEM_DESIGN.md:1094, so grammar and step 3 are consistent; the defect is the design choice itself, not a contradiction between them. Because RBI Master Directions are numbered per department in a series separate from the plain circular series (`RBI/DBR/2015-16/18`, `RBI/FED/2015-16/18`, `RBI/2015-16/18`), the collapse maps genuinely different documents onto one canonical key. That key is both the unique index (SYSTEM_DESIGN.md:324) and the regulator `dedup_key` (§5.1 dedup table), and `reference_aliases.alias` is a canonicalized PRIMARY KEY (SYSTEM_DESIGN.md:355-357) so aliases collide the same way — the later document is dropped as a duplicate and citations resolve to whichever arrived first. Fix: add a `dept` capture group to RBI_TOP and make step 3 emit `RBI/{dept}/{fy}/{seq}` when the segment is present, `RBI/{fy}/{seq}` when it is not, with `tests/unit/test_refs.py` covering `RBI/FED/2015-16/1` vs `RBI/DPSS/2015-16/1` vs `RBI/2015-16/1` as three distinct keys and `RBI/2025-2026/27` → `RBI/2025-26/27` as the intended collapse. The §11.2 `reference_number` metric is unaffected: the gold set is labeled in canonical form (BLUEPRINT.md:336) and FY normalization is already non-reversible by design, so only the gold values for departmental refs need updating alongside the fix.

**Recommendation.** Make step 3 `RBI/{dept}/{fy}/{seq}` when the department segment is present and `RBI/{fy}/{seq}` when it is not — i.e. preserve what the grammar captured. Add `RBI/FED/2015-16/1` vs `RBI/DPSS/2015-16/1` vs `RBI/2015-16/1` as three distinct positive cases in `tests/unit/test_refs.py`, and add `RBI/2025-2026/27` → `RBI/2025-26/27` as the one case where collapsing IS intended.

### F42 · The default change_type 'new' has no confidence, and the §5.6 merge rule only covers 0.80 and 0.60

**Ambiguity** · **PARTIAL** · SD §5.4 vs SD §5.6 merge table vs SD §3.2 · found by the *extraction-rules* reader

**Evidence**

```
SYSTEM_DESIGN.md:1158 `Cues are checked on the title first (confidence 0.80) then the first 1,500 characters of text (0.60):`
SYSTEM_DESIGN.md:1166 `| 5 | new | otherwise. `doc_kind ∈ {master_direction, master_circular}` → `new` with supersession list handled by §6. |`
SYSTEM_DESIGN.md:1315 `| `change_type` | rules title-cue (0.80) beats LLM unless LLM conf ≥ 0.90; body-cue (0.60) loses to LLM ≥ 0.70 |`
SYSTEM_DESIGN.md:293 `  change_type_confidence    real NOT NULL DEFAULT 0,`
```

**Why it matters.** Row 5 fires on the majority of documents (no cue matched) and no confidence is attached to it. The merge table enumerates only the two cue confidences, so an implementer must invent the behaviour for the default: treating the default as 0.80 means the LLM can almost never correct a missed cue; treating it as 0.0 means any LLM verdict wins and the merge table's stated thresholds are meaningless for most events. Two competent implementers will ship opposite policies and `--stage rules` vs `--stage llm` eval numbers will not be comparable. The same gap applies to §5.4's `needs_review` rule at line 1168 ("after rules and LLM") for events the LLM never sees because of the §2.2 relevance gate.

**Corrected claim (act on this, not the title).** §5.4's row 5 (`new`, "otherwise") is the one rule in §5.1–§5.5 whose fallback carries no stated confidence, and the §5.6 merge row for `change_type` (:1315) is the one row in that table with no else branch — it names only the 0.80 title-cue and 0.60 body-cue cases. The intended behaviour is nonetheless clear from context: the DDL default (`change_type_confidence ... DEFAULT 0`, :288) plus the parallel fallbacks in §5.2 rule 7 (0.20, "LLM asked") and §5.3 step 6 (0.10, "LLM decides") plus BLUEPRINT FR-3 "the LLM fills gaps" all point to "no cue → low/zero rules confidence → any LLM verdict wins". The fix is editorial: state the no-cue confidence explicitly (a low value in the 0.10–0.20 band, matching §5.2/§5.3, or the DDL's 0) and add "; no cue → LLM wins" to the §5.6 row. The claim's stronger assertions do not hold: nobody can read row 5 as 0.80 (that value is bound to a title cue at :1158), and merge policy cannot affect `--stage rules` numbers, which BLUEPRINT.md:358 defines as rules alone.

**Recommendation.** State it: rule 5 sets `change_type='new'` with `change_type_confidence=0.30` (a default, not evidence), and add a merge row "default (0.30) loses to any LLM verdict with conf ≥ 0.50". Also state that the `modifier_without_target` check runs at whichever of rules/LLM was the last stage to touch the event, so LLM-skipped events still get flagged.

### F43 · dedup_key re-keying: the UNIQUE-constraint collision path is named but never specified

**Ambiguity** · **PARTIAL** · SD §5.0 vs SD §3.2 vs BP §12 Phase 1 / §13.4-8 · found by the *extraction-rules* reader

**Evidence**

```
SYSTEM_DESIGN.md:1082 `| regulator | "{issuer}:{canonical reference_number}" once known; until then "{source_key}:{document_url}" — the fetch stage inserts with the URL key, `extract-rules` re-keys to the reference form and merges on conflict (keeps the older row, links the newer raw document) | content_hash |`
SYSTEM_DESIGN.md:303 `  dedup_key                 text NOT NULL UNIQUE,          -- §5.0`
SYSTEM_DESIGN.md:324 `CREATE UNIQUE INDEX events_issuer_ref_uq  ON events (issuer, reference_number) WHERE reference_number IS NOT NULL;`
BLUEPRINT.md:397 `  - [ ] extract/rules/* (§5.1–5.5) with full unit tests; extract/rules/runner.py; re-keying of dedup_key`
BLUEPRINT.md:569 `8. **Every stage is idempotent.** Running any CLI stage twice in a row produces no new rows (tested in `test_pipeline_end_to_end.py`).`
```

**Why it matters.** The same circular reached via the RSS feed and via the circular index produces two events with different URL dedup_keys and (usually) different bytes, so both survive fetch. extract-rules then UPDATEs both to `RBI:RBI/2025-26/28` and the second UPDATE violates both `dedup_key UNIQUE` and `events_issuer_ref_uq`. "merges on conflict … links the newer raw document" is not implementable as written: `events.raw_document_id` is a single scalar column and there is no event↔raw_document join table anywhere in §3, so there is nowhere to "link the newer raw document". Nor is the loser's fate stated (delete? leave `pending`? mark `skipped`?). Deleting it is the obvious reading and it breaks invariant 8: the next fetch re-creates the row (its URL dedup_key is free again), re-keys, conflicts, deletes — a new `events.id` every tick forever. Leaving it `pending` means extract-rules retries and re-raises the same IntegrityError on every tick.

**Corrected claim (act on this, not the title).** SD §5.0 (SYSTEM_DESIGN.md:1082) says `extract-rules` re-keys `dedup_key` and on conflict "keeps the older row, links the newer raw document", but §3.2 gives `events.raw_document_id` as a single scalar column (SYSTEM_DESIGN.md:273) and defines no event↔raw_document join table, so the "links the newer raw document" half of that sentence has nowhere to write. The loser event's fate IS specified one line down (SYSTEM_DESIGN.md:1086: "dropped (logged as `duplicate`)"), and idempotency is NOT at risk — the fetch driver (SYSTEM_DESIGN.md:562) drops items already present in `raw_documents.url`, and the surviving raw_documents row keeps the second path from re-entering the pipeline. The fix is editorial and confined to §5.0: either drop the "links the newer raw document" clause, or append the alternate `document_url` to the winner's `extraction_meta` / a `reference_aliases`-style side record, and state that the merge is `UPDATE … ON CONFLICT` on both `dedup_key` and `(issuer, reference_number)` with the newer event row deleted. SYSTEM_DESIGN.md:1086 should also be tightened: at stub-insert time `reference_number` is NULL and `events_issuer_ref_uq` (SYSTEM_DESIGN.md:324) is partial on NOT NULL, so the collision it describes happens during the re-key UPDATE, not during the fetch-stage insert. No schema change and no change to the chosen re-keying design are warranted.

**Recommendation.** Do not UPDATE dedup_key in place. Keep `dedup_key` = the fetch-time URL/guid key permanently (it is the source-level identity, which is what §3.3 line 534 says it is) and let `events (issuer, reference_number)` be the only cross-path identity guard. In extract-rules, after canonicalizing the ref, SELECT the existing event by `(issuer, reference_number)`; if one exists and is older, set the newer row's `extraction_status='skipped'`, `review_reason='duplicate_of:<uuid>'`, record the alternate URL in `extraction_meta.duplicate_urls[]`, and never touch its dedup_key. That is idempotent on re-run and needs no schema change. If the "link the newer raw document" capability is actually wanted, it needs an `event_raw_documents(event_id, raw_document_id, role)` table added to §3.

### F44 · §5.0's stated duplicate-drop mechanism cannot fire: reference_number is NULL at insert time

**Contradiction** · **PARTIAL** · SD §5.0 vs SD §3.2 vs SD §2.2 / §4.1 · found by the *extraction-rules* reader

**Evidence**

```
SYSTEM_DESIGN.md:1086 `Two identical PDFs reached through different pages → one `raw_documents` row, and the second event insert fails on `(issuer, reference_number)` and is dropped (logged as `duplicate`).`
SYSTEM_DESIGN.md:324 `CREATE UNIQUE INDEX events_issuer_ref_uq  ON events (issuer, reference_number) WHERE reference_number IS NOT NULL;`
SYSTEM_DESIGN.md:97 `| **fetch** | `sources` row + adapter | `fetch_runs` row; new `raw_documents`; `events` stubs with `extraction_status='pending'` | …`
SYSTEM_DESIGN.md:562 `… → `to_event_stub` → insert `events` (ON CONFLICT (dedup_key) DO NOTHING) → update `fetch_runs`.`
```

**Why it matters.** At insert time the event is a stub: `reference_number` is set later by extract-rules (§5.0 itself says "once known"), so the partial unique index does not apply and the insert succeeds. Also, the insert is `ON CONFLICT (dedup_key) DO NOTHING`, which cannot raise on `(issuer, reference_number)` at all. An implementer who codes the documented behaviour (catch a duplicate at insert, log `duplicate`) will write dead code, and the real collision — at re-key time in extract-rules — will go unhandled and crash the stage.

**Corrected claim (act on this, not the title).** SYSTEM_DESIGN §5.0's closing sentence (SD:1086) misattributes the `(issuer, reference_number)` guard to fetch-time insertion. At fetch the event is a stub with `reference_number` NULL (§2.2, SD:97; §5.0 regulator row, SD:1082), so the partial index `WHERE reference_number IS NOT NULL` (SD:324) does not apply, and the documented statement is `ON CONFLICT (dedup_key) DO NOTHING` (§4.1, SD:562), which cannot raise on that constraint. The sentence also conflates identical-bytes dedup (`raw_documents.content_hash UNIQUE`) with the two-paths case §3.3 (SD:534) assigns to `(issuer, reference_number)`. This is an editorial fix, not a gap: the collision point and its handling are already specified in §5.0's own regulator row — extract-rules re-keys `dedup_key` to the reference form "and merges on conflict (keeps the older row, links the newer raw document)" — and BLUEPRINT.md:202/:397 schedule that `rekey_dedup` work. Rewrite the sentence to read: identical bytes reached through different pages produce one `raw_documents` row; the `(issuer, reference_number)` guard fires later, when extract-rules writes the reference number and re-keys, and the loser is merged into the older row per §5.0's regulator row (logged as `duplicate`).

**Recommendation.** Rewrite §5.0's last paragraph: identical bytes are caught by `raw_documents.content_hash UNIQUE` at fetch; the same document reached by two paths with different bytes is caught in extract-rules by a `(issuer, reference_number)` lookup, not by an insert-time constraint violation. State the loser handling there (see the previous finding).

### F45 · §5.3 step 4 requires pg_trgm inside a rules module, which collides with invariant 1 and with no-DB unit tests

**Pushback** · **PARTIAL** · SD §5.3 step 4 vs CLAUDE.md invariants 1 and 9 / BP §11 test matrix · found by the *extraction-rules* reader

**Evidence**

```
SYSTEM_DESIGN.md:1152 `4. **Map** each phrase to a code via exact alias match, then via longest-alias-contained-in-phrase, then via `pg_trgm` similarity ≥ 0.85 against aliases.`
CLAUDE.md:44 `1. All SQL lives in `db/repo/*`; services and adapters never build SQL.`
CLAUDE.md:52 `9. No network in `tests/unit`; live checks are opt-in under `tests/e2e` with `-m live`.`
BLUEPRINT.md:578 `| Unit | Reference grammars, canonicalization, date rules, applies-to mapping, change-type cues, relevance scoring, merge policy, budget math … | pytest, parametrized tables of positive/negative strings;`
```

**Why it matters.** `pg_trgm` is a Postgres extension, so the third mapping tier turns a pure deterministic function into a per-phrase database round trip: `applies_to.py` either builds SQL (breaking invariant 1) or takes a repo/session argument, and the table-driven "applies-to mapping" unit tests that BP §11 and CLAUDE.md both require can no longer run without a live database. Separately, 0.85 trigram similarity is a very tight threshold on short phrases — `similarity('nbfcs', 'nbfc')` is about 0.6 — so the tier will almost never fire on the abbreviation-heavy phrases it was added for, while costing a DB call per unmapped phrase on every document.

**Corrected claim (act on this, not the title).** SD §5.3 step 4's third mapping tier (`pg_trgm` similarity ≥ 0.85 against `entity_types` aliases) is the only rules-module step that needs the database, which sits awkwardly with SD §2's own description of rules as "deterministic regex/dictionary passes" (SYSTEM_DESIGN.md:116) and with BP §13.5's table-driven unit-test row for "applies-to mapping" (BLUEPRINT.md:578): `applies_to.py` must take an injected matcher or repo handle rather than being a pure function. It does not break invariant 1 (the SQL would live in `db/repo/*`, which is exactly what the invariant asks) and has nothing to do with invariant 9, which governs network access, not a local Postgres. The "abbreviations won't match at 0.85" argument is wrong: `nbfcs`, `all nbfcs`, `rrbs`, `ucbs`, `psos`, `tpaps` and the rest are already explicit aliases in §4.6, so exact match handles them and tier 3 is only a backstop for OCR noise and typos, where 0.85 on a full phrase is defensible. Still worth doing in Python: the vocabulary is ~60 rows and is loaded from `config/entity_types.yaml` anyway, so `difflib.get_close_matches` over the alias set costs nothing, keeps the module unit-testable without a DB, and leaves `pg_trgm` where it is actually indexed (`reference_aliases_trgm`, SYSTEM_DESIGN.md:361 — note there is no trigram index on `entity_types.aliases`). Tune the threshold against real "Meant For" strings from the Phase 0 probe.

**Recommendation.** Do the fuzzy tier in Python over the `entity_types.aliases` set, which is small and already loaded: `difflib.get_close_matches(phrase, aliases, n=1, cutoff=0.85)` (stdlib, no new dependency, no DB, unit-testable). Keep `pg_trgm` where it is actually indexed and needed — `reference_aliases_trgm` for §6.2 citation lookup. If the alias-matching threshold is kept, tune it against real "Meant For" strings captured by the Phase 0 probe rather than picking 0.85 a priori.

### F46 · Citation linking is a Phase 1 task and a Phase 3 task, with its thresholds config arriving only in Phase 3

**Ambiguity** · **PARTIAL** · BP §12 Phase 1 vs Phase 3, SD §6.1/§6.2 · found by the *scope-sequencing* reader

**Evidence**

```
BLUEPRINT.md:398 (Phase 1) — "reference_aliases population; `regthreads link resolve-pending` (citations only)"  vs  BLUEPRINT.md:422 (Phase 3) — "link/citations.py, pairing.py, similarity.py; config/linking.yaml".  The thresholds those citations need live in the Phase 3 file: SYSTEM_DESIGN.md:1365 — "Thresholds live in `config/linking.yaml` so they can be tuned against the backtest without code changes."  And Phase 1's DoD (BLUEPRINT.md:401-402) never mentions links at all — "last 30 days of RBI+SEBI ingested on a live run; `reference_number` parsed for ≥ 95 % of circulars; `applies_to` non-empty for ≥ 90 % of RBI circulars; unit tests green; UI lists and searches events."
```

**Why it matters.** An implementer cannot tell whether link/citations.py (and the `cites`/`amends` edge writing in §6.1-§6.2) belongs to Phase 1 or Phase 3. Building it in Phase 1 means hardcoding the 0.95/0.85/±3-day constants that Phase 3 then has to relocate to config; deferring it means Phase 1's `link resolve-pending` task has nothing to resolve, since pending_references are only written by citations.py.

**Corrected claim (act on this, not the title).** BLUEPRINT §12 redundantly lists `link/citations.py` in both Phase 1 (implicitly, since `regthreads link resolve-pending` is defined in citations.py per SD §6.2) and Phase 3 (explicitly, BLUEPRINT.md:422), and names `config/linking.yaml` only in the Phase 3 bullet although Phase 1's citation edges need its thresholds. This is editorial redundancy, not an unresolved phase assignment: the Phase 1 bullet's "(citations only)" carve-out and SD §6.1's unconditional "thresholds live in config/linking.yaml" (plus its unphased listing in BLUEPRINT §9 line 189) already tell an implementer to build citations.py in Phase 1 reading thresholds from config — nothing licenses hardcoding the 0.95/0.85/±3-day constants at any point. Suggested (optional) fix: move `config/linking.yaml` into the Phase 1 bullet, reduce line 422 to "pairing.py, similarity.py; tune config/linking.yaml", and add a verifiable Phase 1 DoD line such as "`cites` edges created for ≥ 1 real RBI cross-reference".

**Recommendation.** Keep citations in Phase 1 but create config/linking.yaml there too (it is a small thresholds file), and reduce the Phase 3 bullet to "pairing.py, similarity.py; tune config/linking.yaml". Add "`cites` edges created for ≥ 1 real RBI cross-reference" to the Phase 1 DoD so the task is verifiable.

### F47 · scripts/dev_seed.py and tests/e2e/test_probe_live.py are in §9 but no phase ever writes them

**Runtime risk** · **PARTIAL** · BP §9 tree vs §12 all phases, §13.5 · found by the *scope-sequencing* reader

**Evidence**

```
BLUEPRINT.md:285 — "│   └── dev_seed.py                # loads fixtures into a dev DB for UI work" and BLUEPRINT.md:403 — "Parallelizable: API/UI work can proceed against dev_seed.py data while adapters are built."  BLUEPRINT.md:301 — "│   └── e2e/                       # test_probe_live.py (opt-in, network, marks each VERIFY item pass/fail)" and BLUEPRINT.md:580 — "| E2E / live | `probe --all` against real sources; one real LLM extraction on a gold item; freshness check | opt-in `pytest -m live`, never in CI by default |".  Grepping §12 (BLUEPRINT.md:374-457): no task mentions dev_seed.py, tests/e2e or `-m live`.  (By contrast config/linking.yaml is created at :422, config/holidays.yaml at :447, docs/runbook.md and docs/adr/* at :454.)
```

**Why it matters.** Phase 1 explicitly offers parallel UI work "against dev_seed.py data", which does not exist and has no owner — so either the UI is built against an empty DB or someone improvises a seeder mid-phase. The e2e live suite is the mechanism §13.5 and invariant 9 rely on to keep network checks out of `pytest -q`, and it is never scheduled either, so probe results risk being asserted from unit tests.

**Corrected claim (act on this, not the title).** scripts/dev_seed.py is named in the §9 tree (:285) and relied on by Phase 1's parallelization note (:403) but no §12 task creates it — unlike its siblings scripts/label_gold.py (:413, Phase 2) and scripts/backfill.sh (:449, Phase 5). Add "scripts/dev_seed.py (load tests/fixtures into a dev DB)" to the Phase 1 task list. The tests/e2e/test_probe_live.py half of the claim should be dropped: §13.1 already creates tests/e2e/, Phase 0's "ruff/mypy/pytest config" task covers registering the `live` marker, and the live check §13.5 specifies (`probe --all` against real sources, marking each VERIFY item) is already a Phase 0 deliverable as the `regthreads sources probe --all` CLI (:382-384) — the test file is a wrapper, and invariant 9 is a prohibition that does not depend on it existing.

**Recommendation.** Add "scripts/dev_seed.py (load tests/fixtures into a dev DB)" to the Phase 1 task list and "tests/e2e/test_probe_live.py + the `live` pytest marker registered in pyproject" to Phase 0 (it is the natural home of `probe --all`).

---

## Phase 2

### F48 · Circular dependency: applies_to_hints feed relevance, but relevance gates the LLM pass that produces applies_to

**Runtime risk** · **PARTIAL** · SD §4.8 applies_to_hints vs SD §5.3 step 6 vs SD §2.2 · found by the *extraction-rules* reader

**Evidence**

```
SYSTEM_DESIGN.md:1069 (config/keywords.yaml) `applies_to_hints:` / `  any_of:` / `    - {codes: [PA, PG, PPI_ISSUER, PSO, CARD_NETWORK, CARD_ISSUER, PSP_BANK, TPAP, BBPS_OU], scores: {payments: 0.4}}`
SYSTEM_DESIGN.md:1152 `4. **Map** each phrase to a code … Unmapped phrases are kept in `extraction_meta.applies_to.unmapped` and, for regulators, passed to the LLM to map onto the vocabulary.`
SYSTEM_DESIGN.md:1154 `6. **Confidence:** all phrases mapped → 0.90; ≥ 50 % mapped → 0.60; else 0.40; no block found → 0.10 (LLM decides).`
SYSTEM_DESIGN.md:100 `| **extract-llm** | events `rules_done` with `relevance_score ≥ 0.3` or undecided | …`
```

**Why it matters.** The worst-case documents are exactly the ones this loop drops. A scanned or oddly formatted PDF where §5.3 finds no addressee block gets `applies_to = {}` at confidence 0.10, so the `applies_to_hints` +0.4 payments bump never applies; if its vocabulary is also thin (a two-page circular saying "authorised entities shall…"), `relevance_score` lands below 0.25 and the event is never sent to the LLM — which was the stage designated to recover both the addressees and the relevance. The event ends as `rules_done`, `verticals={other}`, no summary, invisible in the digest (§8.1 needs ≥0.5 and `verticals ≠ {other}`), and it raises no alert because nothing failed. Silent false negatives in a compliance monitor are the one failure mode the product cannot have.

**Corrected claim (act on this, not the title).** SD §5.3 step 6 (SYSTEM_DESIGN.md:1154) designates the LLM as the decider when no addressee block is found (`applies_to_confidence = 0.10`), but the §2.2 extract-llm input predicate (SYSTEM_DESIGN.md:100, refined by §5.5 at :1172 to mean `relevance_score >= 0.25`) can exclude exactly those events, because an empty `applies_to` forfeits the +0.4 `applies_to_hints` bump in §4.8 (SYSTEM_DESIGN.md:1060-1064). No section rescues them: `needs_review` for a missing addressee block is set only by the LLM prompt (:1299) and §8.2 has no corresponding alert, so the event silently ends `rules_done`, `verticals={other}`, below the §8.1 digest threshold (:1553). This is a one-way starvation gap, not a circular dependency, and its exposure is narrower than claimed: RBI events draw addressees from the index `Meant For` cell (:1150) and score on the listing `department` column (:1025, :1051-1059), both independent of PDF quality, so the realistic case is an NPCI or SEBI document with no addressee block, a title carrying no §4.8 high term, and thin or garbled text. Fix: add `OR (source_type='regulator' AND applies_to_confidence <= 0.40)` to the §2.2 extract-llm input, and/or set `needs_review=true, review_reason='no_addressee_block'` in §5.3 step 6; for NPCI specifically, applying `sources.config.default_applies_to` whenever no block is found (not only on the literal "all members" phrase, §5.3 step 5) closes most of the gap with a smaller change.

**Recommendation.** Add a rescue condition to the §2.2 extract-llm input: `OR (source_type='regulator' AND applies_to_confidence ≤ 0.40)` — i.e. a regulator document the rules could not address is always worth one LLM call. It is bounded (these are rare) and it closes the loop. Alternatively/additionally set `needs_review=true, review_reason='no_addressee_block'` in §5.3 step 6 so the case is at least visible in the review queue.

### F49 · Exchange filings and editorial items can never satisfy digest eligibility: nothing sets their verticals

**Runtime risk** · **PARTIAL** · SD §4.3 BSE / §5.8 vs SD §8.1 vs SD §4.8 · found by the *extraction-rules* reader

**Evidence**

```
SYSTEM_DESIGN.md:637 `- **Filtering.** Store every watchlist announcement; `relevance_score` (keywords + LLM light pass) decides digest inclusion (≥0.5).`
SYSTEM_DESIGN.md:1345 `Output schema: `{summary (≤2 sentences), references_out[], mentions_issuers[], mentions_companies[], topics[] (payments|lending|other), relevance_score, sentiment …}`.`
SYSTEM_DESIGN.md:1553 `Eligible events: `relevance_score ≥ 0.5` and `verticals ≠ {other}`, plus any event in a thread that has an eligible member in the window.`
SYSTEM_DESIGN.md:298 `  verticals                 vertical[] NOT NULL DEFAULT '{other}',`
```

**Why it matters.** Three gaps compose into two permanently empty digest sections. (1) §4.8 defines a `sebi_gate` and an `editorial_gate` but no vocabulary for exchange filings — "Allotment of NCDs", "Outcome of Board Meeting", "Intimation under Regulation 30" hit no payments/lending term, so `relevance_score ≈ 0` and the filing never clears the 0.5 digest cut. (2) §4.3 says BSE goes through an "LLM light pass", but §5.8's light path is titled "for editorial/community" and takes "title + feed summary + in-memory article text" — a BSE attachment PDF is neither, and `doc_kind='exchange_filing'` appears only in the *full* §5.6 schema. Which prompt processes a BSE filing is genuinely undetermined. (3) §5.8's light schema returns `topics[]`, not `verticals`, and no merge row in §5.6 maps `topics` → `events.verticals`, so every editorial and community event keeps the column default `{other}` and is excluded from "Coverage" and "Chatter" forever. The digest renders with three sections silently empty and no alert.

**Corrected claim (act on this, not the title).** Two minor wording gaps, not a digest failure. (a) §5.8's light-extraction schema returns `topics[] (payments|lending|other)` with no stated destination — §5.5 rules already compute `events.verticals` for every event including editorial/community, and §5.6's merge table assigns the field to rules outside the 0.25–0.55 band, so `topics[]` is a redundant field that should either be dropped from §5.8 or explicitly declared equivalent to `verticals`. (b) §4.3 says BSE filings get an "LLM light pass", but §5.8 is scoped "for editorial/community" and takes feed/article text, while `doc_kind='exchange_filing'` appears only in the full §5.6 schema and §5.6's budget ordering lists "exchange" separately from "editorial/community light passes" — §4.3 should say which prompt processes an exchange filing. Neither empties a digest section: §8.1's `verticals != {other}` is redundant with `relevance_score >= 0.5` under §4.8's formula (a vertical is assigned at score >= 0.4), editorial/community `relevance_score` is persisted per §4.6/§4.3, and low-scoring watchlist filings being excluded is the stated intent of §4.3 plus the §8.1 thread-membership clause.

**Recommendation.** State that §5.8's `topics[]` is written to `events.verticals` and its `relevance_score` to `events.relevance_score` (add the row to the §5.6 merge table). Route BSE filings through the full §5.6 extraction (the schema already has `exchange_filing`) and delete "LLM light pass" from §4.3, or add an `exchange_gate`/category→relevance mapping to §4.8. Change §8.1's eligibility to be source-type aware: fact regulators use `relevance_score ≥ 0.5 AND verticals ≠ {other}`; watchlist filings use "filer is on the watchlist AND category not on the deny-list"; editorial/community use `relevance_score` alone.

### F50 · keywords.yaml term matching is specified as \b word boundaries, which silently drops terms with non-word edges

**Runtime risk** · **PARTIAL** · SD §4.8 scoring comment vs the term lists in §4.8 · found by the *extraction-rules* reader

**Evidence**

```
SYSTEM_DESIGN.md:1025 `# word boundaries, case-insensitive, over title + first 4,000 chars of text (+ meant_for/department for RBI).`
SYSTEM_DESIGN.md:1113 (product list, same token) `…|NFS|BHIM|\*99#)`
SYSTEM_DESIGN.md:1042 `  terms:  ["foreign exchange management act", "fema", "a.p. (dir series)", "government securities", …`
```

**Why it matters.** The obvious implementation, `re.compile(rf"\b{term}\b", re.I)`, is wrong for several terms actually in the file. `\b*99#\b` never matches: `\b` before `*` requires a preceding word character and `\b` after `#` requires a following one, so a space-delimited "*99#" fails both. `a.p. (dir series)` is used unescaped as a regex, where `.` matches any character and `(` opens a group — it either raises at compile time or matches wrongly. `pa-cb` and `card-on-file` work only by accident of where the hyphen sits. The negative term that is supposed to knock forex circulars out of scope is precisely the one that is malformed, so forex A.P. (DIR Series) circulars keep their payments score and flood the digest.

**Corrected claim (act on this, not the title).** §4.8 (SYSTEM_DESIGN.md:1025) specifies term matching only as "word boundaries, case-insensitive" and never says whether a `keywords.yaml` term is a literal or a regex; §5.5 defers to §4.8 without adding the rule. Exactly one term in the block carries regex metacharacters — `"a.p. (dir series)"` in `negative.terms` (SYSTEM_DESIGN.md:1047) — and under the naive `re.compile(rf"\b{term}\b", re.I)` it compiles but matches the wrong thing (`.` → any char, `(dir series)` → a group matching unparenthesised `dir series`), so real "A.P. (DIR Series)" text is missed. Impact is small, not a digest flood: the same block already penalises these items via `department_hints["Foreign Exchange Department"]` (-0.3), `applies_to_hints.ad_bank_only` (-0.5) and the sibling negative terms "fema" / "foreign exchange management act". The claim's lead example `*99#` is not a §4.8 term at all — it is the already-escaped `\*99#` branch of `NPCI_REF` in §5.1 (SYSTEM_DESIGN.md:1113) — and the claim itself states `pa-cb` and `card-on-file` work. Fix: add one sentence to §4.8 stating terms are matched as literals (`re.escape(term)`, with `(?&lt;!\w)` / `(?!\w)` guards applied only at word-character edges), and add `a.p. (dir series)` as a case in `tests/unit/test_relevance.py`. The negative-terms quote is at line 1047, not 1042.

**Recommendation.** Specify the compilation rule in §4.8: `pattern = re.escape(term)`, with `\b` prepended only if the term starts with a word character and appended only if it ends with one (`(?<!\w)` / `(?!\w)` is the cleaner equivalent). Add `*99#`, `a.p. (dir series)` and `pa-cb` as explicit positive cases in `tests/unit/test_relevance.py` — they are the three that break the naive version.

### F51 · §4.8 does not say whether the 1.0 cap is applied before or after negative terms and hints

**Ambiguity** · **PARTIAL** · SD §4.8 vs SD §5.5 · found by the *extraction-rules* reader

**Evidence**

```
SYSTEM_DESIGN.md:1024 `# Scoring: score_v = sum(weights of matched terms for vertical v) capped at 1.0. A term matches on`
SYSTEM_DESIGN.md:1027 `# Negative terms subtract from ALL verticals. Department hints are additive.`
SYSTEM_DESIGN.md:1172 `Implements §4.8 exactly: term scores + department hints + applies-to hints + negative terms → `score_payments`, `score_lending` ∈ [0, 1]; `verticals = {v | score_v ≥ 0.4}` or `{other}`;`
```

**Why it matters.** "capped at 1.0" is stated on the positive-term sum, then negatives and hints are applied afterwards — or are they part of the sum that gets capped? For an RBI circular with four high payments terms (2.0) and one negative term (−0.4): cap-first gives 1.0 − 0.4 = 0.6; sum-first-then-cap gives min(1.6, 1.0) = 1.0. Both are defensible readings of the text and they land on opposite sides of the 0.55 band edge that decides whether the LLM may override `verticals` at all (§5.6 line 1316), and near the 0.5 digest-eligibility cut (§8.1 line 1553). §5.5 says only "Implements §4.8 exactly", which does not resolve it. Also unspecified: whether a term matching N times scores N× or once — "upi" appears 40 times in a UPI circular.

**Corrected claim (act on this, not the title).** SD §4.8 (lines 1023-1027) does not pin whether the 1.0 cap applies to the positive-term sum alone or to the total after negative terms, department hints and applies-to hints; §5.5 (line 1172) fixes only the result range [0, 1], which both readings satisfy. The readings diverge whenever a vertical's positive weights exceed 1.0 and any negative contribution is present, and can land on opposite sides of the 0.4 vertical threshold, the 0.25-0.55 LLM band (line 1316), the 0.3 extract-llm gate (line 100) and the 0.5 digest cut (line 1553) — though not in the example the original claim gives, where cap-first (0.6) and clamp-last (1.0) are on the same side of all four. Fix: state in §4.8 `score_v = clamp(Σ positive_weights(v) + Σ department_hints(v) + Σ applies_to_hints(v) + Σ negative_weights, 0.0, 1.0)` — one clamp, applied last — and cover it in tests/unit/test_relevance.py. The separate "does a term matching N times score N×" question is already answered: §4.8 sums weights of matched *terms*, so each distinct term contributes at most once.

**Recommendation.** Pin it in §4.8: `score_v = clamp(Σ positive_weights(v) + Σ department_hints(v) + Σ applies_to_hints(v) + Σ negative_weights, 0.0, 1.0)` — one clamp, applied last — and "each distinct term contributes its weight at most once regardless of how many times it occurs". Encode both statements as cases in `tests/unit/test_relevance.py`.

### F52 · LLM_MAX_INPUT_CHARS is a setting, but the input window hardcodes 20000/4000 — changing it does nothing

**Ambiguity** · **PARTIAL** · SD §5.6 (Input assembly) vs SD §5.6 settings table / BP §13.2 · found by the *llm* reader

**Evidence**

```
SYSTEM_DESIGN.md:1193: "**Input assembly.** `text_window = text[:20000] + \"\\n[…]\\n\" + text[-4000:]` when longer than 24,000 chars (effective-date clauses often sit at the end). Prepend a metadata header: source key, issuer, doc_kind (rules), title, published_at, `applies_to_raw`, rules' provisional values with their confidences, and the RBI index `department`/`meant_for` when available."
SYSTEM_DESIGN.md:1188: "| `LLM_MAX_INPUT_CHARS=24000`, `LLM_MAX_OUTPUT_TOKENS=1200`, `LLM_TEMPERATURE=0`, `LLM_TIMEOUT_S=120`, `LLM_NUM_RETRIES=3` | Request shaping. |"
BLUEPRINT.md:514: "LLM_MAX_INPUT_CHARS=24000"
```

**Why it matters.** Two readings: (a) 20000/4000 are constants and LLM_MAX_INPUT_CHARS is only the trigger threshold, in which case lowering the setting to cut cost has no effect on the payload actually sent; (b) the split is derived from the setting (5/6 head, 1/6 tail), in which case the literals are just the default instance. The budget estimate in §5.6:1321 uses `len(input)/4`, so this directly changes cost per call. Note also that the assembled prompt always exceeds LLM_MAX_INPUT_CHARS, since the elision marker plus the metadata header sit on top of the full 24,000 characters — so the name over-promises whichever reading is taken.

**Corrected claim (act on this, not the title).** SD §5.6 (SYSTEM_DESIGN.md:1193) states the input window with literals — `text[:20000] + "\n[…]\n" + text[-4000:]` above 24,000 chars — while `LLM_MAX_INPUT_CHARS=24000` (SD:1188, BP:514) is configurable, and no other line in either document says how the two relate. Since 20000 + 4000 = 24000 exactly, the split was evidently meant to be 5/6 head and 1/6 tail of the setting, but an implementer reading it literally will hardcode the constants and use the setting only as the trigger. That is not a no-op: lowering the setting then fires windowing on documents shorter than 24,000 chars and emits the full text plus a duplicated 4,000-char tail, inflating the §5.6 budget estimate (`len(input)/4`) instead of cutting it. Fix in one line in §5.6: state that head and tail are derived from `LLM_MAX_INPUT_CHARS` (5/6 and 1/6), and say whether the metadata header counts against that budget — as written the assembled user block always exceeds it by the header plus the elision marker.

**Recommendation.** Derive the window from the setting explicitly, e.g. `head = int(0.83 * (max_chars - len(header)))`, `tail = max_chars - len(header) - head`, and state that LLM_MAX_INPUT_CHARS bounds the whole user block including the header. One line in §5.6 settles it.

### F53 · One hardcoded `response_format json_schema` + `strict: true` shape is sent to every provider; LiteLLM documents a different shape for Vertex Gemini

**Runtime risk** · **PARTIAL** · SD §5.6 (Request sync path, Schema handling) vs LiteLLM vertex / anthropic provider docs · found by the *llm* reader

**Evidence**

```
SYSTEM_DESIGN.md:1219-1221: "if mode == \"native\":" / "kwargs[\"response_format\"] = {\"type\": \"json_schema\"," / "\"json_schema\": {\"name\": purpose, \"schema\": schema, \"strict\": True}}"
SYSTEM_DESIGN.md:1186: "`auto` uses `response_format` JSON schema when LiteLLM reports native support for the model (`litellm.supports_response_schema(model)` — **VERIFY** helper name)"
SYSTEM_DESIGN.md:1234: "rewrites nullable unions the way the target provider accepts them (`[\"string\",\"null\"]` for Anthropic-family; `type: string` + `nullable: true` for Gemini — **VERIFY** per provider with the probe)"
Checked today — https://docs.litellm.ai/docs/providers/vertex documents the Gemini structured-output call as `response_format={"type": "json_object", "response_schema": response_schema}` (no `json_schema`, no `strict`); https://docs.litellm.ai/docs/completion/json_mode does list "Vertex AI models (Gemini + Anthropic)" as supporting `response_format` json_schema with `"strict": true`; https://docs.litellm.ai/docs/providers/anthropic documents the native structured-outputs path as scoped to "Claude Sonnet 4.5 and Opus 4.1 models" (plus newer variants), with LiteLLM otherwise "Creates a tool with the schema and forces the model to use it".
```

**Why it matters.** LiteLLM's own pages give two different documented request shapes for the two models this project intends to use, and the `strict: true` flag is meaningful for only some of them — for Claude Haiku 4.5 the native path is a forced tool call where `strict` has no counterpart. The spec sends one shape unconditionally and puts the provider branch in `simplify_schema` (which only rewrites nullables) rather than in the request builder. The likely outcome is a provider 400 on the alternative model after the primary one has already been coded and shipped, which is precisely the switch A-6 depends on. §5.6 also asserts "native enforcement is an optimization, never the guarantee" but `mode` gates only the prompt-embedded schema, so there is no documented fallback from a native-mode 400 to prompt mode.

**Corrected claim (act on this, not the title).** §5.6 gives prompt caching an explicit degradation rule (SD:1187 — a caching-related provider error disables caching for the rest of the run and retries once) but gives structured output no equivalent: "Retries and fallbacks" (SD:1333) covers 429/5xx, repeated provider failure and schema-invalid *output*, so a provider 400 that rejects the `response_format` payload itself would burn `fallbacks` onto a different model instead of demoting this model to `mode='prompt'` and retrying. Add the symmetric rule to §5.6. The rest of the original claim does not hold: `structured_mode` (SD:1205/1186) already gates the native branch on `litellm.supports_response_schema(model)`, LiteLLM's json_mode page documents json_schema + `strict` for Vertex Gemini and Anthropic alike, the `strict`/nullable shapes are marked **VERIFY**, and per-model probing with recording to docs/source-notes.md is already specified (SD:1335, BLUEPRINT V12, Phase 0 DoD).

**Recommendation.** Have `llm probe --model X` exercise the native path for EVERY model in LLM_MODEL, LLM_MODEL_LIGHT and LLM_FALLBACK_MODELS and record the accepted shape per model in docs/source-notes.md; keep `strict` out of the payload unless a probe shows it is honoured. Add the missing degradation rule to §5.6: a provider error mentioning response_format/schema demotes that model to `mode='prompt'` for the rest of the run and retries once, the same way the caching error path already works.

### F54 · Prompt caching on the shared system prompt is a no-op for the default model and adds a 1.25x write surcharge

**Pushback** · **PARTIAL** · SD §5.6 (LLM_ENABLE_PROMPT_CACHE, Request sync path) vs SD §5.6 SYSTEM_PROMPT_EXTRACT / BP §13.2 · found by the *llm* reader

**Evidence**

```
SYSTEM_DESIGN.md:1187: "`true` → attach `cache_control: {\"type\":\"ephemeral\"}` to the shared system prompt block."
SYSTEM_DESIGN.md:1203-1204: "if settings.llm_enable_prompt_cache and caps.supports_prompt_caching(model):" / "system_content[0][\"cache_control\"] = {\"type\": \"ephemeral\"}   # cached across calls; ignored by providers without caching"
BLUEPRINT.md:513: "LLM_ENABLE_PROMPT_CACHE=true"
SYSTEM_DESIGN.md:1179-1181 (LLM_MODEL row): "First deployment target: **Claude Haiku 4.5 on Vertex AI**"
Anthropic prompt-caching docs (checked today): Claude Haiku 4.5 minimum cacheable prompt length is 4,096 tokens; "Shorter prompts cannot be cached, even if marked with `cache_control`. Any requests to cache fewer than this number of tokens will be processed without caching, and no error is returned." 5-minute cache writes cost 1.25x base input tokens.
```

**Why it matters.** SYSTEM_PROMPT_EXTRACT (§5.6, ~600 words of rules plus the `{vocabulary}` expansion from config/entity_types.yaml, §4.6) is on the order of 1–2k tokens — well under Haiku 4.5's 4,096-token minimum. The cache_control marker will silently do nothing: no error, no cache_creation_input_tokens, no cache_read_input_tokens. Worse, the default-on setting is presented as a cost optimisation against a $0.50/day cap, and the §5.6 cache-token accounting (`cache_read_input_tokens`, `cache_creation_input_tokens`) will always read zero, so nobody will notice. Even where it does clear the minimum, a 5-minute TTL against a stage that runs "every 15 min" (§2.2) means most windows expire before the next call, so writes are paid for and reads never happen.

**Corrected claim (act on this, not the title).** On the documents' own default model (SD:1182, `vertex_ai/claude-haiku-4-5@20251001`), the `cache_control` marker that §5.6 attaches to the shared system prompt (SD:1187, 1203-1204; default-on at BP:513) will silently never cache: Claude Haiku 4.5's minimum cacheable prefix is 4096 tokens, and SYSTEM_PROMPT_EXTRACT plus the §4.6 `{vocabulary}` expansion is roughly 2k tokens. Below the minimum the request is processed without caching and no error is returned — so the marker is inert, NOT a cost penalty: no cache write occurs, so the 1.25x write surcharge is never incurred and the setting costs nothing. The 15-minute stage cadence is also not the problem the claim describes, because extract-llm processes a batch of events per tick and intra-tick calls fall well inside the 5-minute TTL; only the first call per tick would ever be a write. The accurate consequence is an expectation gap, not a bill: `llm_calls.cache_read_tokens` / `cache_write_tokens` (SD §3:473-474) will read zero forever on this model. The sound part of the recommendation is narrow — have `regthreads llm probe` (SD:1335) report the actual `cache_creation_input_tokens` / `cache_read_input_tokens` from its call rather than just "cache support", record that in docs/source-notes.md, and add a §5.6 note that the marker is inert below the model's minimum prefix length. Flipping the BP:513 default to false is optional and cosmetic, since an inert marker is free.

**Recommendation.** Default LLM_ENABLE_PROMPT_CACHE=false and turn it on only after the probe reports non-zero cache_creation/cache_read tokens for the chosen model. If caching is wanted, move the cacheable prefix to something that actually clears 4,096 tokens (system prompt + full vocabulary + few-shot block) and align the stage cadence with the 5-minute TTL (or use the 1-hour TTL and price the 2x write).

### F55 · `cost_source='none'` is recorded in llm_calls, but cost_usd is NOT NULL and no value is specified

**Contradiction** · **PARTIAL** · SD §5.6 (Usage→cost) vs SD §3.2 llm_calls DDL · found by the *llm* reader

**Evidence**

```
SYSTEM_DESIGN.md:1236: "if neither exists, the call is recorded with `cost_source='none'` and **`extract-llm` stops** with a `budget` alert"
SYSTEM_DESIGN.md:475-476: "  cost_usd           numeric(10,6) NOT NULL," / "  cost_source        text NOT NULL,            -- 'litellm' (completion_cost) | 'override' (env prices) | 'none'"
SYSTEM_DESIGN.md:1321: "`spent_today = Σ cost_usd WHERE created_at ≥ today 00:00 IST`"
```

**Why it matters.** The row cannot be inserted without a cost_usd, and the spec never says what to put there. Every implementer will write 0, which makes the §5.6 budget sums silently under-count real spend — the exact blindness the sentence claims to prevent. It also means a run that partly succeeded before pricing broke leaves unaccounted spend in the ledger with no way to distinguish "free" from "unknown".

**Corrected claim (act on this, not the title).** SD §3.2 does not say what `cost_usd` holds when cost cannot be resolved (`cost_source='none'`, SD:1236) or when `status='error'` and there is no usage — the column is `NOT NULL` with no default (SD:475). This is an omission on the failure path, not a contradiction: `NOT NULL` and "the call is recorded" are jointly satisfiable. The hazard is that an implementer writes NULL and gets a NOT NULL violation exactly when pricing breaks, replacing the intended "stop with a `budget` alert" with an unhandled IntegrityError. The claimed consequence — silent under-counting of spend — does not hold: SD:1236 halts `extract-llm` at the first such call, so the SD:1321 sum can miss at most one call, and `cost_source` already distinguishes "free/priced" from "unknown". Fix: add one line to §3.2 stating `cost_usd = 0` when the cost is unknown or the call produced no usage, and keep `cost_source` as the discriminator for spend audits. Making the column nullable, adding a CHECK constraint, or forcing BudgetExhausted on any `cost_source='none'` row in the window is unnecessary.

**Recommendation.** Make cost_usd nullable and have the budget sums treat NULL as unknown (refuse to proceed rather than add zero), or keep NOT NULL, mandate 0, and add a `cost_usd IS NOT NULL AND (cost_source <> 'none' OR cost_usd = 0)` check plus an explicit rule that any `cost_source='none'` row in the window forces BudgetExhausted regardless of the sum.

### F56 · resolve_cost/caps are keyed on the requested model while llm_calls stores resp.model — fallbacks mis-price and mis-attribute

**Runtime risk** · **PARTIAL** · SD §5.6 (Request sync path, Capability probing) vs SD §3.2 llm_calls DDL and §5.6 LLM_FALLBACK_MODELS · found by the *llm* reader

**Evidence**

```
SYSTEM_DESIGN.md:1225-1226: "usage = LlmUsage.from_response(resp, model=resp.model or model, mode=mode," / "cost=resolve_cost(resp, model), latency_ms=int((time.monotonic()-t0)*1000))"
SYSTEM_DESIGN.md:1184: "| `LLM_FALLBACK_MODELS` | Comma-separated LiteLLM model strings tried after repeated provider errors (LiteLLM `fallbacks`). The model actually used is stored in `llm_calls.model`. |"
SYSTEM_DESIGN.md:466-467: "  model              text NOT NULL,            -- full LiteLLM model string, e.g. 'vertex_ai/claude-haiku-4-5@20251001'" / "  provider           text NOT NULL,            -- LiteLLM provider prefix, e.g. 'vertex_ai', 'anthropic', 'gemini'"
SYSTEM_DESIGN.md:1232: "`provider = model.split(\"/\")[0]`"
```

**Why it matters.** Three inconsistencies in four lines. (1) `resolve_cost(resp, model)` is handed the REQUESTED model, so when a fallback fires, the LLM_PRICE_* override path prices the wrong model. (2) `resp.model` is whatever the provider echoes back; for the vertex_ai route that is the bare Anthropic/Gemini id, not a `<provider>/<model>` LiteLLM string, so the DDL comment "full LiteLLM model string" is violated on every row and `provider = model.split('/')[0]` applied to it yields the whole id as the provider. (3) caps are resolved per requested model, so structured_mode and cache support may not match the model that actually ran. The failure is invisible until a fallback fires in production, at which point the spend ledger and the health page both lie.

**Corrected claim (act on this, not the title).** §5.6 stores `resp.model` in `llm_calls.model` (SD:1225) while §3.2's column comment (SD:467) describes that field as a "full LiteLLM model string" — `resp.model` is the provider's echoed id and may lack the `<provider>/` prefix. §5.6 also never states how `llm_calls.provider` (SD:468) is populated; the only `provider = model.split("/")[0]` in the spec (SD:1232) belongs to `caps.py` and operates on the *config* model string. Fix editorially: say that `llm_calls.provider` (and all capability/price lookups) derive from the configured model string, and that `llm_calls.model` records the model actually used, prefix or not. The pricing half of the original claim is wrong: SD:1236 already computes cost from `completion_cost(completion_response=resp)`, and SD:1190's `LLM_PRICE_*` overrides are a single global pair with no per-model keying, so a fallback cannot be priced against "the wrong model's override"; an unpriced fallback lands in the `cost_source='none'` branch, which halts `extract-llm` with a budget alert.

**Recommendation.** Store both: `requested_model` (the config string, used for caps, budget estimate and provider prefix) and `model` (resp.model, informational). Derive `provider` from the config string only, and pass the resolved model to resolve_cost — or drop the override path in favour of `completion_cost(completion_response=resp)`, which already keys off the response.

### F57 · Budget caps are arithmetically inconsistent: $0.50/day vs $10/month, and a $20 backfill under a $10 monthly cap

**Contradiction** · **PARTIAL** · BP §0.2 NFR-3, §13.2 vs SD §5.6 budget/backfill, §12 Phase 2 & 5 DoDs · found by the *scope-sequencing* reader

**Evidence**

```
BLUEPRINT.md:41 — "LLM: ≤ $10/month steady state (configurable hard cap enforced in-app regardless of provider), ≤ $20 one-time backfill (sequential; ~half that if a provider batch backend is used)".  BLUEPRINT.md:519-520 — "LLM_DAILY_BUDGET_USD=0.50" / "LLM_MONTHLY_BUDGET_USD=10" (0.50 × 30 = $15 > $10).  SYSTEM_DESIGN.md:1321 — "`spent_today = Σ cost_usd WHERE created_at ≥ today 00:00 IST`; same for month… if `spent + est > cap` → raise `BudgetExhausted` → stage exits".  SYSTEM_DESIGN.md:1327 — "`regthreads backfill --daily-budget 5` raises the cap for the run" (only the daily cap).  BLUEPRINT.md:415 — "LLM extraction running under $0.50/day" vs BLUEPRINT.md:456 — "monthly LLM spend projection ≤ $10 from llm_calls".
```

**Why it matters.** Two live failure modes. (1) Steady state: a run that respects the daily cap passes Phase 2 and blows the Phase 5 DoD; or the monthly cap silently kills extraction around day 20 of every month, which reads as an outage. (2) Backfill: a $20 backfill cannot finish under LLM_MONTHLY_BUDGET_USD=10 and there is no documented `--monthly-budget` override, so `backfill --daily-budget 5` halts at $10 mid-run with a `budget` alert and the Phase 5 backfill/backtest never completes.

**Corrected claim (act on this, not the title).** §5.6 does not say how a one-time backfill escapes the steady-state monthly cap. NFR-3 (BLUEPRINT.md:41) budgets "≤ $10/month steady state" and "≤ $20 one-time backfill" as two separate lines, but the only documented override is `regthreads backfill --daily-budget N` (SYSTEM_DESIGN.md:1327, BLUEPRINT.md:449), which raises the daily cap only, while budget.check() also enforces the monthly cap (SYSTEM_DESIGN.md:1321). Fix editorially: add one sentence to §5.6 stating that the backfill is run with `LLM_MONTHLY_BUDGET_USD` raised for that month (NFR-3 already calls the cap configurable), and that the monthly cap is checked independently of `--daily-budget`. The claimed $0.50/day vs $10/month inconsistency is not a defect — the daily value is a burst ceiling, the monthly cap binds, and exhaustion is an already-specified graceful degrade to rules-only with an 80% warning and a daily alert (SYSTEM_DESIGN.md:147, :1602), not a silent outage. Leave LLM_DAILY_BUDGET_USD at 0.50.

**Recommendation.** Set LLM_DAILY_BUDGET_USD=0.33 (≈$10/month) as the shipped default, and give `backfill` a `--monthly-budget` override alongside `--daily-budget` (or have backfill spend against a separate `purpose='backfill'` budget line excluded from the steady-state monthly cap). State in §5.6 which cap wins when both are set.

---

## Phase 3

### F58 · 'merge_refused' is not a value of alert_kind, and refused merges are recorded nowhere the backtest can read

**Contradiction** · **CONFIRMED** · SD §6.6:1405 vs §3.1:183 / §3.2 thread_merges vs BP §11.4:366 · found by the *links-threads* reader

**Evidence**

```
SYSTEM_DESIGN.md:1405 "refuse the merge if survivor.member_count + Σ others > 60 → keep separate, alert 'merge_refused'"
SYSTEM_DESIGN.md:183 "CREATE TYPE alert_kind AS ENUM ('staleness','fetch_error','parse_failure','budget','digest_failure','circuit_open');"
SYSTEM_DESIGN.md:429-434 "CREATE TABLE thread_merges (" / "  survivor_id uuid NOT NULL REFERENCES threads(id) ON DELETE CASCADE," / "  absorbed_id uuid NOT NULL,                   -- deleted thread; kept for audit" / "  reason jsonb NOT NULL,"
BLUEPRINT.md:366 "Also report: pending references unresolved, merges refused, threads > 20 members (over-merging candidates)."
```

**Why it matters.** The INSERT into alerts fails at runtime with invalid input value for enum alert_kind — a hard error in the thread stage exactly when a giant component forms, i.e. the case the guardrail exists for. And thread_merges only records merges that happened, so "merges refused" in the §11.4 backtest report has no data source at all; an implementer either adds an unplanned table/column or silently drops that line of the Phase 5 DoD.

**Recommendation.** Add 'merge_refused' to the alert_kind enum in 0001_initial, and record refusals as rows in thread_merges with survivor_id = the would-be survivor, absorbed_id = the refused thread, and reason {"refused": true, "via_link_id": …, "combined_size": N} — then the backtest reads refusals with `WHERE reason->>'refused' = 'true'` and no new table is needed.

### F59 · current_effective_date rule is not total: withdrawals never clear it and 'settled' never fires when it is NULL

**Ambiguity** · **CONFIRMED** · SD §6.6:1415-1418 vs §3.1 / §3.2 threads · found by the *links-threads* reader

**Evidence**

```
SYSTEM_DESIGN.md:1415-1416 "current_effective_date = effective_date of the latest-published member with role ∈ {root, amendment, extension} and effective_date_kind ∉ {unknown, not_applicable}  (an extension therefore overrides the root),"
SYSTEM_DESIGN.md:1418 "status = 'settled' if current_effective_date < today − 90 d and no member in last 90 d"
SYSTEM_DESIGN.md:180-182 "CREATE TYPE member_role AS ENUM ('root','amendment','extension','withdrawal','clarification', 'announcement','implementation','company_response', 'editorial','community','related');"
SYSTEM_DESIGN.md:253-255 "  status thread_status NOT NULL DEFAULT 'open'," / "  current_effective_date date," / "  current_effective_date_source_event_id uuid,"
```

**Why it matters.** The rule is recomputed from all members so out-of-order extensions are safe (good), but three cases have no answer. (1) Role 'withdrawal' is excluded from the candidate set, so a circular that withdraws the requirement leaves current_effective_date pointing at the now-dead deadline — the digest's "Effective in the next 30 days" section (§8.1:1558) then advertises a withdrawn obligation. (2) An extension that is itself withdrawn still wins, for the same reason. (3) Two members with identical published_at have no tie-break, so the pinned date flips between runs. Separately, in SQL `NULL < today − 90` is NULL, so any thread whose members all have effective_date_kind 'unknown'/'not_applicable' can never reach 'settled' and accumulates forever in the open-threads index (SYSTEM_DESIGN.md:268).

**Recommendation.** State the rule as an ordered fold over fact members by (published_at, id): a member with role 'withdrawal' clears current_effective_date and its source id; 'root'/'amendment'/'extension' with a usable effective_date_kind set it; everything else is ignored. Make 'settled' explicit for the null case: settled if no member in the last 90 d AND (current_effective_date IS NULL OR current_effective_date < today − 90 d).

### F60 · One-field review freezes the whole event forever — and silently excludes it from embeddings

**Pushback** · **PARTIAL** · SD §7 (review) vs BP §13.4-3 vs SD §2.2 / §5.6 · found by the *api-digest-ops* reader

**Evidence**

```
SYSTEM_DESIGN.md:1520 — "Response 200: EventDetail (updated); extraction_status becomes 'reviewed'; each changed field logged in reviews;"
BLUEPRINT.md:564 — "3. **Rules never overwrite reviewed fields.** `extraction_status='reviewed'` rows are read-only to `extract-*` stages."
SYSTEM_DESIGN.md:1337 — "Reviewed events (`extraction_status='reviewed'`) are never overwritten."
SYSTEM_DESIGN.md:100 — "| **extract-llm** | events `rules_done` with `relevance_score ≥ 0.3` or undecided | final fields, `summary`, `key_changes` ... |"
SYSTEM_DESIGN.md:101 — "| **embed** | events `llm_done` or `rules_done` without embedding | `event_embeddings` row | PK `event_id` | every 15 min |"
```

**Why it matters.** `extraction_status` is doing two jobs: pipeline position and human-provenance. Correcting a single field (say `applies_to`) on a `rules_done` event flips the status to `reviewed`, which (a) removes it from the extract-llm input set forever, so `summary` and `key_changes` are never filled — the most-reviewed, highest-value events are exactly the ones that end up with no summary, and the digest and Atom feed both key off `summary`; (b) removes it from the embed input set (`llm_done` or `rules_done`), so it never gets an `event_embeddings` row and is therefore invisible to vector search, to every `similar`/`reports_on`/`discusses`/`company_response` cosine edge in §6.1, and to leaf attachment in §6.6; and (c) makes the Phase 5 task "bump EXTRACTION_VERSION and re-extract" a no-op for the corrected corpus. The `/review` queue is the normal workflow ("queue of `needs_review=true` with inline edit form"), so this is the common path, not a corner case.

**Corrected claim (act on this, not the title).** `extraction_status` overloads pipeline position with human provenance, but the blast radius is one narrow path, not the normal workflow. Real defect: an event reviewed while still `rules_done` — which in practice means only the §5.6 schema-invalid guard path (SD:147, 1333), the one place that sets `needs_review` on a pre-LLM row — flips to `reviewed` (SD:1520) and thereafter falls outside extract-llm's `rules_done` input set (SD:100) with no re-entry path, so its `summary` and `key_changes` are never filled even though the digest and Atom feed key off `summary` (SD:1510). Secondary, and the sharper of the two: BLUEPRINT §13.4-3's title says "Rules never overwrite reviewed *fields*" while its body makes the whole *row* read-only — a field-vs-row ambiguity an implementer must resolve, and §7 already writes `extraction_meta[field] = {source:'manual', reviewer}` plus `reviews` rows, so the field-level reading is implementable today. Fix: admit `reviewed` rows to extract-llm behind a per-field guard on `extraction_meta[field].source == 'manual'`, and align §13.4-3's body with its title.

Three parts of the original claim do not hold. (1) The embed exclusion is wrong: embed's input includes `rules_done` and runs every 15 min (SD:101), so the event is embedded long before a human reviews it; the real, unstated gap is that correcting `summary` leaves a **stale** embedding, since embed only selects events *without* a row (SD:1392) — a defect that survives the claim's own recommendation. (2) The re-extract "no-op" is explicit design intent (SD:1337: "Reviewed events ... are never ove […]

**Recommendation.** Stop overloading `extraction_status`. Keep the pipeline status as-is on review and record human provenance per field, which §7 already does: `extraction_meta[field] = {source:'manual', reviewer}` plus the `reviews` rows. Change invariant §13.4-3 to "extract-* stages never overwrite a field whose `extraction_meta[field].source == 'manual'`" (field-level, which is what "Rules never overwrite reviewed *fields*" already says in its own title), and delete `'reviewed'` from the status enum or reserve it for an explicit "fully signed off" action. At minimum, add `'reviewed'` to the extract-llm and embed input sets with a field-level guard.

### F61 · RRF fusion is underspecified: candidate depth, rank base, missing ranks, filter order, tie-breaks

**Ambiguity** · **PARTIAL** · SD §7 (/api/v1/search) · found by the *api-digest-ops* reader

**Evidence**

```
SYSTEM_DESIGN.md:1495 — "# RRF: score = Σ 1/(60 + rank_fts) + 1/(60 + rank_vec); FTS via websearch_to_tsquery('english', q);"
SYSTEM_DESIGN.md:1496 — "  # vector via fastembed(q) cosine top-50"
SYSTEM_DESIGN.md:1493 — "Query: q (required), limit (default 20, max 100), since, until, vertical, issuer"
```

**Why it matters.** Five decisions are left open and each changes the result set: (1) the FTS candidate depth is not given while the vector side is capped at top-50 — unbounded FTS plus top-50 vector is a different ranking from top-50/top-50; (2) ranks are not stated as 0- or 1-based, which shifts every score; (3) what happens when a document appears in only one list is not stated — treating the missing rank as ∞ (contribute 0) versus as `len(list)+1` produces different orderings, and the formula as literally written ("Σ ... + ...") implies both terms always exist; (4) whether `since/until/vertical/issuer` are applied inside each retrieval or after fusion is not stated — filtering after a top-50 vector fetch can return far fewer than `limit` results for a narrow filter; (5) no tie-break, so pagination/ordering is nondeterministic for equal scores, and `matched: fts|vector|both` has no defined derivation once a missing rank is allowed.

**Corrected claim (act on this, not the title).** SD §7 (SYSTEM_DESIGN.md:1491-1497) leaves two real decisions open in the /search RRF spec: (a) the FTS candidate depth is unstated while the vector side is explicitly capped at "cosine top-50", so an unbounded-FTS implementation ranks differently from a symmetric one; and (b) it is unstated whether since/until/vertical/issuer are applied inside each retrieval query or after fusion, which with the top-50 vector cap can return far fewer than `limit` for a narrow filter. Fix: retrieve top-100 from each side with the §7 filters applied inside both SQL queries, k=60, ranks 1-based, and document that a candidate missing from one list simply contributes no term for that list. The other three sub-points do not hold: `matched: fts|vector|both` on line 1494 already establishes that single-list candidates are returned, which fixes both the missing-rank reading and the derivation of `matched`; 0- vs 1-based ranking is a monotone shift that will not change an implementation; and /search takes `limit` only with no cursor and no `next_cursor` (unlike /events at 1461 and /threads at 1478), so there is no pagination to be nondeterministic, while §7's preamble (line 1440) already supplies `(published_at DESC, id DESC)` as the house ordering for a tie-break. The k=60 constant belongs in the §7 search code or settings, not in config/linking.yaml, which BLUEPRINT.md:189 scopes to "§6.1 thresholds and windows".

**Recommendation.** Pin it: retrieve top-100 from each side with the §7 filters applied inside both SQL queries; ranks 1-based; a document missing from a list contributes 0 (no term); `score = Σ over lists present 1/(60 + rank)`; tie-break `published_at DESC, id DESC`; `matched` = which of the two candidate sets contained the id. Put `k=60` in `config/linking.yaml` alongside the other tunables.

### F62 · API promises `effective_date_history` but nothing stores a history

**Contradiction** · **PARTIAL** · SD §7:1488 vs §3.2 threads / §6.6:1417 · found by the *links-threads* reader

**Evidence**

```
SYSTEM_DESIGN.md:1488 "  effective_date_history: [{date, set_by_event_id, set_at}]"
SYSTEM_DESIGN.md:254-255 "  current_effective_date                  date," / "  current_effective_date_source_event_id  uuid,"
SYSTEM_DESIGN.md:1417 "current_effective_date_source_event_id accordingly, title = root title, summary_stale = true,"
```

**Why it matters.** threads keeps only the current value and its source event, and recompute() overwrites both on every membership change; no table records prior values or when they changed (reviews is event/field scoped, thread_merges is merge scoped). The ThreadDetail response and the timeline page that pins the effective date (§6.7:1434) cannot be built as specified, and the Phase 3 DoD "extension moves current_effective_date … in one real case" has no audit trail to show it happened.

**Corrected claim (act on this, not the title).** SYSTEM_DESIGN §7 (line 1488) lists `effective_date_history: [{date, set_by_event_id, set_at}]` in ThreadDetail, but the field is underspecified: `threads` (§3.2, lines 249-267) keeps only `current_effective_date` and `current_effective_date_source_event_id`, `recompute()` (§6.6, line 1415-1417) overwrites both on every membership change, and no section states how the history is produced. This is a gap, not a contradiction — the value is fully derivable at read time from `thread_members` (whose `added_at`, line 424, supplies a genuine `set_at`) by folding the §6.6 rule over fact members in order and emitting an entry whenever the value changes. §7 should say so in one line; no new table is needed. The claim's supporting arguments that the §6.7 timeline page (line 1434, "current effective date pinned at the top") and the Phase 3 DoD (BLUEPRINT:426-427) are blocked are both incorrect — neither needs the history.

**Recommendation.** Either derive the history at read time — it is a pure function of the members: ordered fold over fact members by (published_at, id) emitting {date, set_by_event_id, set_at: member.published_at} whenever the value changes — and say so in §7, or drop effective_date_history from ThreadDetail. Deriving it is preferable: it needs no table and stays correct after re-extraction and rebuild.

### F63 · Merge survivor tie-break "oldest by created_at" is not a total order, and roles are not recomputed after a merge

**Ambiguity** · **PARTIAL** · SD §6.6 vs §3.2 threads · found by the *links-threads* reader

**Evidence**

```
SYSTEM_DESIGN.md:1404 "else: survivor = oldest by created_at; move members of the others into survivor; delete others;"
SYSTEM_DESIGN.md:263 "  created_at                              timestamptz NOT NULL DEFAULT now(),"
SYSTEM_DESIGN.md:1406-1408 "role(E) = {extension:'extension', …}[E.change_type] … or 'root' if E is thread root else 'related'"
SYSTEM_DESIGN.md:534 "(2) A non-fact event never has role `root` and never appears in `thread_merges` reasons. (3) `threads.root_event_id` is a fact-source event."
```

**Why it matters.** `now()` in Postgres is the transaction timestamp, so every thread created inside one pipeline tick or one rebuild transaction shares an identical created_at — "oldest by created_at" then picks an arbitrary row and the merge is non-deterministic, which defeats the Phase 3 idempotency DoD. Separately, role is computed only for the event being assigned (role(E)); members moved from an absorbed thread keep the roles they were given there, so the survivor ends up with two or more thread_members rows carrying role='root' while threads.root_event_id names only one of them. current_effective_date (§6.6:1415) then reads a stale 'root' member's effective_date from the absorbed thread.

**Corrected claim (act on this, not the title).** §6.6 under-specifies two details of the merge branch (line 1404). (1) "survivor = oldest by created_at" is not a total order: threads.created_at defaults to now() (line 264), which in Postgres is the transaction timestamp, so two threads created in the same transaction tie and the survivor — and therefore the surviving thread's id, root_event_id and title — is arbitrary. Specify a deterministic key, e.g. earliest (root event published_at, thread id). (2) The merge moves members verbatim and recompute(thread) (lines 1414-1419) does not re-run role(), so an absorbed thread's root member keeps role='root' inside the survivor, leaving two 'root' rows in the timeline (line 1434) and the API members list (line 1487) while threads.root_event_id names only one. State explicitly what happens to an absorbed root's role — note that demoting it to 'related' also removes it from the current_effective_date candidate set at line 1415, since change_type 'new' (line 168) has no role mapping, so the demotion rule has to be chosen deliberately. Neither point violates a §3.3 invariant (none requires exactly one root member) and neither affects the Phase 3 idempotency DoD: the thread stage's idempotency key is membership uniqueness (§2.2, line 103) and `threads rebuild` uses order-independent union-find (line 1420), not the survivor tie-break.

**Recommendation.** Make the survivor the thread whose root event has the earliest (published_at, id) — a total order independent of insertion timing — and re-run role assignment for every member of the survivor inside recompute(thread), demoting any non-root member that held role 'root' to 'related' (or its change_type role). Add the assertion "exactly one member per thread has role='root' and its event_id = threads.root_event_id" to the integration tests §13.5 already demands for every §6.6 rule.

### F64 · Merging threads that share a leaf violates thread_members PRIMARY KEY; no conflict or detach rule exists

**Contradiction** · **PARTIAL** · SD §6.6 vs §3.2 thread_members / §3.3 invariant 1 · found by the *links-threads* reader

**Evidence**

```
SYSTEM_DESIGN.md:1412 "attach to top-1 always; also to top-2 if conf ≥ 0.6 (a story can cover two threads)"
SYSTEM_DESIGN.md:1404 "survivor = oldest by created_at; move members of the others into survivor; delete others;"
SYSTEM_DESIGN.md:418-425 "CREATE TABLE thread_members (" / "  thread_id uuid NOT NULL REFERENCES threads(id) ON DELETE CASCADE," / "  event_id uuid NOT NULL …" / "  role member_role NOT NULL," / "  PRIMARY KEY (thread_id, event_id)"
SYSTEM_DESIGN.md:534 "(1) A fact-source event has at most one `thread_members` row and `events.thread_id` equals it."
```

**Why it matters.** An editorial item legitimately sits in two threads (top-1 and top-2). When those two threads later merge, "move members of the others into survivor" issues an UPDATE/INSERT that collides on PRIMARY KEY (thread_id, event_id) — the merge transaction aborts, and nothing in §6.6 says which row wins or how role/confidence/attached_via_link_id are combined. The same gap exists on re-runs: the leaf branch never deletes stale memberships, so as new edges arrive a leaf accumulates 3, 4, N thread_members rows, breaking the stated "a story can cover two threads" cap and making events.thread_id flap between runs (which also breaks invariant 8's "running it twice creates no new rows"). §3.3 invariant 1 is only stated for fact events, so the non-fact multi-thread case is completely unspecified for the DB.

**Corrected claim (act on this, not the title).** SYSTEM_DESIGN §6.6 specifies no conflict rule for the merge write. A non-fact leaf may hold two `thread_members` rows (§6.6:1412 top-1 plus top-2 at conf >= 0.6); when those two threads are later merged by a fact event, "move members of the others into survivor" (:1404) collides with `PRIMARY KEY (thread_id, event_id)` (:425) and, because :1420 requires the move and the `events.thread_id` update to run in one transaction, the whole merge aborts. Nothing in §6.6, §3.3:536 (invariant 1 is scoped to fact-source events) or BLUEPRINT §13.4-6 says which row survives or how `confidence` and `attached_via_link_id` combine; `role` is not ambiguous, since a leaf's role is fixed to 'editorial'/'community'. Secondary, smaller gaps: the leaf branch never deletes memberships it no longer computes, so a leaf can exceed the stated two-thread cap once a higher-confidence edge arrives (this is not an invariant-8 violation, which is scoped to running a stage twice with no new input), and "ordered by conf desc" has no tie-break, so `events.thread_id` can flip between runs on tied confidences. Fix: make the leaf branch a full replace inside one transaction (delete E's memberships, insert the computed top-1 and top-2, tie-broken by a deterministic key such as thread root `published_at` then thread id, set `events.thread_id` = top-1); write the merge's member move with `ON CONFLICT (thread_id, event_id) DO UPDATE` keeping the higher confidence and its `attached_via_link_id`; and assert in code that a fact event has at most one membership (per §3.3 invariant 1) and a non-fact event at most two.

**Recommendation.** Specify the leaf branch as a full replace inside one transaction: delete all thread_members rows for E, then insert the computed top-1 (and top-2 when conf ≥ 0.6), ordered by (confidence DESC, target thread root published_at ASC, thread id) to break confidence ties; set events.thread_id to top-1. In the merge, move members with ON CONFLICT (thread_id, event_id) DO UPDATE keeping the higher confidence and its attached_via_link_id. Add a code-enforced check that a fact event has exactly one membership and a non-fact event at most two.

### F65 · Thread root is whichever event arrived first, not the authoritative doc — §6.7 assumes the opposite

**Contradiction** · **PARTIAL** · SD §6.6 vs SD §6.7 · found by the *links-threads* reader

**Evidence**

```
SYSTEM_DESIGN.md:1402 "if |N| == 0: create thread(root=E, title=E.title)"
SYSTEM_DESIGN.md:1408 "or 'company_response' if source_type=exchange/company or 'root' if E is thread root else 'related'"
SYSTEM_DESIGN.md:1417 "current_effective_date_source_event_id accordingly, title = root title"
SYSTEM_DESIGN.md:1426 "| 0 | RBI Statement on Developmental and Regulatory Policies (press release) announcing a UPI/PPI policy change | announcement | `announces` → circular (Δ ≤ 3 d) |"
SYSTEM_DESIGN.md:1427 "| 0–14 | RBI DPSS circular giving effect to the policy; effective date explicit | root | — |"
SYSTEM_DESIGN.md:1415 "current_effective_date = effective_date of the latest-published member with role ∈ {root, amendment, extension}"
```

**Why it matters.** In §6.7's own example the press release is published on Day 0 and the circular on Day 0–14, so the PR is ingested first, hits |N|==0 and becomes root. The circular then joins with |N|==1 and, having change_type='new', doc_kind='circular', gets role 'related' — not 'root'. Consequences: threads.title is the press-release title, threads.root_event_id points at a PR, and because 'related' is not in {root, amendment, extension} the circular's explicit effective date is excluded from current_effective_date, so the thread shows no effective date until an extension arrives. Two implementers will build two different systems here: one implements §6.6 literally and gets PR-rooted threads, the other implements §6.7's table and invents a re-rooting rule that is written nowhere.

**Corrected claim (act on this, not the title).** SD §6.6 fixes a thread's root at whichever fact event happens to be ingested first (`if |N| == 0: create thread(root=E, …)`, SD:1402) and never recomputes it — `recompute(thread)` (SD:1414-1418) updates title, dates and status but not `root_event_id`. Two further rules disagree with it: the split endpoint roots on "the earliest fact event among them" (SD:1536) and `threads rebuild` (SD:1420) specifies only union-find with no root rule, so rebuild cannot be idempotent in the sense BLUEPRINT:428 requires. §6.7's illustrative table (SD:1426-1427) assumes a fourth rule — root = the authoritative circular — which is written nowhere.

The role cascade compounds it: SD:1408 tests 'announcement' before 'root', so a press release that is the thread root is labelled 'announcement' and no member holds role 'root' at all; a later circular with change_type='new' falls through to 'related'. The `role ∈ {root, amendment, extension}` filter at SD:1415 then matches nothing and the thread shows no current_effective_date until an extension arrives, even though the circular has an explicit one.

Fix: make root a recomputed property inside `recompute(thread)`, used identically by assign, split and rebuild. Select the earliest-published fact member whose doc_kind ∈ {circular, master_direction, master_circular, notification} — exclude `draft`, which otherwise outranks the final circular it precedes; fall back to the earliest-published fact member, ties broken by events.id. Re-derive member roles after re-rooting, and evaluate 'root' before 'announcement' in the SD:1408 cascade. Leave the `role ∈ […]

**Recommendation.** Make root selection a recomputed property, not an arrival accident: root = the earliest-published fact member whose doc_kind ∈ {circular, master_direction, master_circular, notification, draft}, falling back to the earliest-published fact member, ties broken by events.id; recompute root_event_id, title and all member roles inside recompute(thread) on every membership change (so §6.6 and §6.7 agree and rebuild reproduces it). Separately, drop the role filter from current_effective_date and use the latest-published fact member with effective_date_kind ∉ {unknown, not_applicable}, excluding role 'company_response'/'editorial'/'community'.

### F66 · `events.supersedes_event_id` is never written by any rule in §5 or §6, duplicating the `supersedes` edge

**Ambiguity** · **PARTIAL** · SD §3.2:286 vs §6.1:1357 / §6.6:1396 · found by the *links-threads* reader

**Evidence**

```
SYSTEM_DESIGN.md:286 "  supersedes_event_id       uuid REFERENCES events(id),"
SYSTEM_DESIGN.md:1357 "| `supersedes` | new → old | rule | 0.90 | phrase `in supersession of <ref>`; or refs listed in a Master Direction/Circular rescission appendix |"
SYSTEM_DESIGN.md:1396 "and not (`link_type='supersedes'` with `src.doc_kind ∈ {master_direction, master_circular}`)"
```

**Why it matters.** Supersession has two representations and only one has a creation rule. No section says who sets supersedes_event_id, what it means when a Master Direction rescinds twenty circulars (the column holds one uuid), or whether the API/UI should read it. An implementer either leaves it permanently NULL (dead column, but the /events detail contract at SYSTEM_DESIGN.md:1470 never exposes it, so nothing notices) or populates it from the first supersedes edge and creates a second source of truth that the master-document exclusion in §6.6 does not apply to — so a Master Direction's rescission of an old circular leaks back into thread logic through the column even though invariant §13.4-6 forbids exactly that.

**Corrected claim (act on this, not the title).** `events.supersedes_event_id` (SYSTEM_DESIGN.md:286) is the only occurrence of that identifier in SYSTEM_DESIGN.md, BLUEPRINT.md and CLAUDE.md: no §5 rule, §5.6 merge field, §6 linking step or §7 API response writes, reads or explains it, while supersession is fully specified as an `event_links` row (§6.1:1357, §5.1:1129). It is therefore a dead column that alembic 0001 will create and nothing will populate, and it cannot represent a Master Direction rescinding many circulars. The fix is editorial: either drop it from the §3.2 events DDL and keep supersession only in `event_links`, or annotate it the way `metadata` is annotated at :535 and state that it mirrors the single highest-confidence non-master `supersedes` edge and is written only by link/citations.py. The claim's further assertion that populating it would leak master-document supersession into thread logic and breach invariant §13.4-6 is not supported: §6.6 (:1396-1420) and `threads rebuild` operate on `event_links` strong edges and never read any events supersession column.

**Recommendation.** Drop `supersedes_event_id` from the events DDL and keep supersession only as `event_links` rows, where the master-document exclusion in §6.6 applies uniformly and a one-to-many rescission is representable. If it is kept for UI convenience, state that it mirrors the single highest-confidence non-master `supersedes` edge and is written only by link/citations.py.

### F67 · `threads rebuild` (union-find) cannot reproduce incremental state, and "idempotent" is undefined

**Contradiction** · **PARTIAL** · SD §6.6 vs BP §12 Phase 3 DoD / §11.4 · found by the *links-threads* reader

**Evidence**

```
SYSTEM_DESIGN.md:1420 "`regthreads threads rebuild` recomputes everything from scratch with union-find over strong edges (used after threshold changes and in the backtest)."
SYSTEM_DESIGN.md:1405 "log thread_merges(reason=via_link_id); refuse the merge if survivor.member_count + Σ others > 60 → keep separate, alert 'merge_refused'"
SYSTEM_DESIGN.md:1402 "if |N| == 0: create thread(root=E, title=E.title)"
SYSTEM_DESIGN.md:249-250 "CREATE TABLE threads (" / "  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),"
BLUEPRINT.md:428 "`threads rebuild` is idempotent (same result twice)."
```

**Why it matters.** Three distinct problems for one implementer. (a) Union-find computes plain connected components; the 60-member refusal is an order-dependent cut that union-find has no notion of, so rebuild produces different (bigger) threads than the incremental path, and if the cap is applied during rebuild the outcome depends on edge iteration order, which is nowhere specified. (b) Rebuild assigns fresh gen_random_uuid() thread ids, so "same result twice" is false under any id-comparing test, and every externally-held thread_id (digest links, /threads/{id} URLs, thread_reviews confirmations from §11.4) breaks on every rebuild. (c) Root choice has no definition under union-find at all — §6.6 only defines root via arrival order — yet threads.root_event_id is NOT NULL and title derives from it. The DoD test cannot even be written until "same result" is defined.

**Corrected claim (act on this, not the title).** SYSTEM_DESIGN §6.6 underspecifies `threads rebuild`, and BLUEPRINT §12 Phase 3 asserts a DoD property (BP:428 "`threads rebuild` is idempotent (same result twice)") that the specified algorithm does not guarantee. Two concrete gaps: (1) rebuild is "union-find over strong edges" (SD:1420), which computes plain connected components and has no notion of the incremental path's 60-member merge refusal (SD:1405); the docs never say whether the cap applies during rebuild, and if it does, no edge iteration order is specified, so rebuild is non-deterministic and diverges from incremental state. This matters because BLUEPRINT §11.4 (BP:366) runs the backtest after a rebuild and reports "merges refused", and the backfill path (BP:450) reaches threads only via rebuild. (2) Root selection for a rebuilt component is undefined in §6.6, which defines root only by arrival (SD:1402), while threads.root_event_id is NOT NULL (SD:252) and title derives from it — though §7's split endpoint supplies the obvious rule to reuse: "rooted on the earliest fact event among them" (SD:1536), subject to invariant (3) at SD:536. Not established: that rebuild recreates threads under fresh uuids and breaks externally-held thread ids — no text says rebuild deletes rows, and SD:1532 ("triggers `threads rebuild` for the affected thread(s)") implies scoped, in-place rebuild. Fix: state in §6.6 that rebuild unions strong edges in a fixed order (e.g. src published_at, src id, dst id) applying the size cap, roots each component on its earliest fact event per SD:1536, and reconciles against existing threads by root e […]

**Recommendation.** Define rebuild as: sort strong edges by (src published_at, src id, dst id) and union in that order, applying the size cap deterministically; derive each component's root by the rule in finding 1; then reconcile rather than recreate — match each computed component to the existing thread that holds its root event and update it in place, creating a thread only for components with no existing home. Define the DoD test as "rebuild; snapshot (thread_id, event_id, role) plus threads.root_event_id; rebuild; assert equal".

### F68 · `threads split` cannot revert a merge: the absorbed membership is deleted and the strong edge re-merges on the next tick

**Contradiction** · **PARTIAL** · SD §2.5:149 and §7:1536 vs §6.6:1404 / §2.2:103 · found by the *links-threads* reader

**Evidence**

```
SYSTEM_DESIGN.md:149 "Thread merges are logged in `thread_merges (survivor_id, absorbed_id, reason, at)` so a bad merge can be inspected and reverted with `regthreads threads split`."
SYSTEM_DESIGN.md:1404 "survivor = oldest by created_at; move members of the others into survivor; delete others;"
SYSTEM_DESIGN.md:1536 "Request: {event_ids: [uuid]}  — moves these members into a new thread rooted on the earliest fact event among them"
SYSTEM_DESIGN.md:103 "| **thread** | events with new strong edges / unthreaded fact events | `threads`, `thread_members`, `events.thread_id` … | after link |"
SYSTEM_DESIGN.md:1420 "`regthreads threads rebuild` recomputes everything from scratch with union-find over strong edges"
```

**Why it matters.** Two separate failures. (a) thread_merges stores only survivor_id, absorbed_id and the triggering link — not the list of events that moved — and the absorbed thread row is deleted, so nothing can reconstruct the pre-merge partition; the operator must retype event_ids by hand, which is not "revert". (b) Even after a split, the strong edge that caused the merge still exists, so the very next `thread` run re-merges the two halves (both events have a strong edge to a differently-threaded fact neighbour, |N|==2), and `threads rebuild` union-find definitively erases the split. The runbook item "bad-merge" in the Phase 5 DoD (BLUEPRINT.md:455) therefore has no working procedure.

**Corrected claim (act on this, not the title).** §2.5:149 names the wrong command as the revert path. `threads split` (§7:1536) moves members but leaves the strong edge intact, so the split is not durable: a later `assign()` over that edge, or `threads rebuild` (§6.6:1420), re-merges the halves. The durable revert already exists in the spec — `thread_merges.reason` records `via_link_id` (§3:429-435), and `DELETE /api/v1/links/{id}` (§7:1532) "triggers `threads rebuild` for the affected thread(s)", which deterministically reconstructs the pre-merge partition via union-find. Fix: reword §2.5:149 to "inspected via `thread_merges.reason.via_link_id` and reverted by deleting that link, which triggers a rebuild; `threads split` is for partitioning a thread that no single bad edge explains", and have the Phase 5 runbook bad-merge entry (BLUEPRINT.md:455) spell out that order. No schema change, no suppression table, no `moved_event_ids` needed. Residual worth one line in the runbook: after DELETE, a re-extract that re-derives the same reference could recreate the edge — the spec has `link_origin='manual'` but no negative override.

**Recommendation.** Store the moved member ids in thread_merges.reason ("moved_event_ids": [...]) so split can be driven from the audit row, and give the split durability: record the operator's decision as a suppression row (e.g. a `link_overrides` row, or set the offending event_links.confidence to 0 with origin='manual') and have both assign() and rebuild skip suppressed edges. Without a suppression record, document that split requires DELETE /api/v1/links/{id} first and make the endpoint say so.

### F69 · config/linking.yaml has no specified content, and the 0.8 strong threshold is hardcoded in a DDL partial index

**Contradiction** · **PARTIAL** · SD §6.1:1365 and §3.2:416 vs BP §9:189 and §12 Phase 5:453 · found by the *links-threads* reader

**Evidence**

```
SYSTEM_DESIGN.md:1365 "Thresholds live in `config/linking.yaml` so they can be tuned against the backtest without code changes."
BLUEPRINT.md:189 "│   ├── linking.yaml               # §6.1 thresholds and windows"
BLUEPRINT.md:453 "  - [ ] `eval freshness`, `threads backtest`; confirm ≥ 1 cross-regulator thread per month; tune config/linking.yaml"
SYSTEM_DESIGN.md:416 "CREATE INDEX event_links_strong_idx ON event_links (src_event_id, dst_event_id) WHERE confidence >= 0.8;"
SYSTEM_DESIGN.md:1396 "**strong edge** = `confidence ≥ 0.8` and `link_type ∉ {similar, discusses, reports_on}` and not (`link_type='supersedes'` with `src.doc_kind ∈ {master_direction, master_circular}`)"
```

**Why it matters.** Every other config file has its full content specified in the design (sources.yaml §4.4:671, watchlist.yaml §4.5:927, entity_types.yaml §4.6:955, keywords.yaml §4.8:1021); linking.yaml has no schema anywhere, so two implementers will invent two incompatible key sets and the Phase 3 task "config/linking.yaml" has no acceptance criterion. Worse, the one threshold the whole thread algorithm turns on is frozen into a partial index predicate: lowering strong_min to 0.75 in YAML silently stops the index from covering the strong-edge query and requires an Alembic migration, contradicting "without code changes". The index is also unusable for the real predicate, which needs link_type and a join to events.doc_kind that the index does not carry.

**Corrected claim (act on this, not the title).** Two small, separable issues — neither is a contradiction.

1. Editorial gap: `config/linking.yaml` is referenced at SD:1365, BP:189, BP:422 and BP:453 but never shown as a YAML sample, unlike sources.yaml (§4.4), watchlist.yaml (§4.5), entity_types.yaml (§4.6) and keywords.yaml (§4.8). Its *content* is nonetheless fully determined by the §6.1 table (SD:1352–1363): every confidence, cosine cutoff and day window is given. Only the key names are unspecified. Worth adding a keyed example to §6.1 for consistency; it is not a missing acceptance criterion.

2. Duplicated constant: the strong-edge threshold 0.8 appears both in the DDL partial index (SD:416, `WHERE confidence >= 0.8`) and in the §6.6 definition (SD:1396), with no cross-reference, so the two can drift. Note SD:1365's "tuned without code changes" scopes to the §6.1 edge-creation thresholds, not to the §6.6 strong_min, so there is no contradiction; and because a partial index is an optimization, lowering strong_min degrades index coverage but does not break correctness and does not require an Alembic migration. Dropping the WHERE clause and adding `link_type` — `CREATE INDEX event_links_strong_idx ON event_links (src_event_id, dst_event_id, link_type, confidence)` — is a reasonable cleanup that also carries the `link_type` filter §6.6 needs.

**Recommendation.** Specify linking.yaml in §6 with the exact keys the algorithm reads (per-link-type confidence constants and day windows from the §6.1 table, cosine cutoffs, strong_min, leaf_attach_min, leaf_second_min, merge_max_members, similarity top_k), loaded once into a frozen dataclass. Change the index to `CREATE INDEX event_links_strong_idx ON event_links (src_event_id, dst_event_id, link_type, confidence)` with no WHERE clause so the threshold stays a runtime parameter, and assert in a startup check that strong_min ≤ every per-type confidence that is meant to merge.

---

## Phase 4

### F70 · Atom feed: FR-7 says it publishes the digest, §7 says it publishes individual events — and the entry spec has no id

**Contradiction** · **PARTIAL** · BP §0.1 FR-7 vs SD §7 (/feed.xml) vs BP §12 Phase 4 DoD · found by the *api-digest-ops* reader

**Evidence**

```
BLUEPRINT.md:28 — "| FR-7 | **Digest.** Every day at 08:00 IST render the last 24 h ... as Markdown + HTML; deliver by email and/or Telegram; publish the same content as an Atom feed. |"
SYSTEM_DESIGN.md:1510 — "Endpoint: GET /feed.xml                  → Atom feed of the last 50 digest-eligible events (relevance ≥ 0.5, not 'other'),"
SYSTEM_DESIGN.md:1511 — "                                            entry = title, link to /events/{id}, summary, updated=published_at, category=issuer"
BLUEPRINT.md:441 — "Definition of Done: first digest delivered by email and Telegram at 08:00 IST; Atom feed validates;"
```

**Why it matters.** Two different feeds. FR-7 ("the same content") means one entry per daily digest whose body is the rendered digest HTML; §7 means one entry per event with its own summary. They have different entry counts, different update cadences and different subscriber experiences, and an implementer following the blueprint (which "wins on scope") builds the wrong one. Separately, the §7 entry field list omits `atom:id`, and the feed-level `id`, `title` and `updated` are not mentioned at all — all four are REQUIRED by RFC 4287, so the Phase 4 DoD "Atom feed validates" fails against the W3C validator as specified.

**Corrected claim (act on this, not the title).** BP §0.1 FR-7 ("publish the same content as an Atom feed") is worded as though /feed.xml carried one entry per daily digest, while SD §7 (SYSTEM_DESIGN.md:1510) and SD §2.3 (SYSTEM_DESIGN.md:120, "republishes the change-log") both specify one entry per digest-eligible event. SD is self-consistent and wins on design, so this is an editorial wording fix in BLUEPRINT, not an open design conflict: reword FR-7 to "publish the change-log as an Atom feed" and, if the digest row at SYSTEM_DESIGN.md:105 ("Atom regenerated on read") is meant to describe the same per-event feed, move or restate it so it is not read as a digest-level feed. The second half of the original claim — that the §7 entry spec's omission of atom:id and the feed-level id/title/updated makes the Phase 4 DoD "Atom feed validates" unachievable — does not hold: §7 is a one-line sketch of the distinctive field mappings, and BLUEPRINT.md:137 already pins `feedgen>=1.0`, which will not serialize an Atom feed missing any RFC 4287 required element.

**Recommendation.** SYSTEM_DESIGN wins on design: keep the per-event feed and fix FR-7 to say "publish the change-log as an Atom feed" (add a second digest-level feed only if actually wanted). Add to the §7 entry spec: feed `id` = the site URL, feed `title`, feed `updated` = max entry updated; entry `id` = a stable tag URI containing the event uuid, `updated` = `events.updated_at` (not `published_at`, so re-extraction refreshes readers) with `published` = `published_at`.

### F71 · Digest template reads event fields that are never persisted (subreddit, sentiment, is_rumour, company_name)

**Contradiction** · **PARTIAL** · SD §8.1 vs SD §3.2 / §5.8 · found by the *api-digest-ops* reader

**Evidence**

```
SYSTEM_DESIGN.md:1585 — "{% for e in community[:5] %}- r/{{ e.subreddit }} · [{{ e.title }}]({{ e.url }}) · sentiment {{ e.sentiment }}{% if e.is_rumour %} · rumour{% endif %}"
SYSTEM_DESIGN.md:1577 — "{% for e in filings %}- {{ e.company_name }} · [{{ e.title }}]({{ e.url }}) — {{ e.summary }}"
SYSTEM_DESIGN.md:1345 — "Output schema: `{summary (≤2 sentences), ... sentiment (negative|neutral|positive), is_rumour (bool)}` ... Nothing else from the article is persisted."
SYSTEM_DESIGN.md:309 (events DDL) — "  needs_review              boolean NOT NULL DEFAULT false," (no `sentiment`, `is_rumour`, `subreddit` or `company_name` column anywhere in the §3 `events` table)
```

**Why it matters.** The §3 `events` table has no `sentiment`, `is_rumour`, `subreddit` or `company_name`, and §5.8 explicitly says nothing beyond the listed schema is persisted — yet §8.1 says "Community items also get `sentiment` and `is_rumour` shown in the digest label". Jinja2 with default (non-strict) undefined renders these as empty strings, so the Phase 4 digest ships looking fine while silently printing `r/ · sentiment` for every Reddit line. `company_name` is derivable via `event_companies(relation='filer')` → `companies.name`, but `subreddit` is only in the source key and `sentiment`/`is_rumour` exist only inside the LLM response.

**Corrected claim (act on this, not the title).** SD §5.8 (:1345) has the light-extraction LLM return `sentiment` and `is_rumour`, and SD §8.1's digest template (:1585) renders them, but neither the §3 `events` DDL (:270–320) nor the §5.6 field-level merge table (:1309–1315) gives them a destination — so an implementer at Phase 4 has to invent one. Fix: state that they land in `events.extraction_meta` (widening its stated `{source, confidence, evidence}` contract) or add two nullable columns to §3, and add a row to the §5.6 merge table. The other two fields in the original claim are not defects: `company_name` is a documented join via `event_companies(relation='filer')` (:638, :1388) and `subreddit` follows from the per-subreddit source key (:664–666, :892–919); both are ordinary projections in `digest/build.py`. Rendering the digest templates with `StrictUndefined` is still worth doing so a missing context key fails the render instead of printing "r/ · sentiment ".

**Recommendation.** Say where each lives: persist `sentiment` and `is_rumour` into `events.extraction_meta` (or add two nullable columns to §3) and have `digest/build.py` project them into the template context; derive `subreddit` from `sources.config` and `company_name` from the filer join. Also run the digest templates with `StrictUndefined` so a missing field fails the render instead of printing blank.

### F72 · Digest: UNIQUE digest_date + rolling window has no defined behaviour for a missed day or a re-run

**Runtime risk** · **PARTIAL** · SD §8.1 vs SD §3.2 digests vs SD §2.2 idempotency vs BP §13.4-8 · found by the *api-digest-ops* reader

**Evidence**

```
SYSTEM_DESIGN.md:1553 — "Window: previous digest's `window_end` → now (first run: last 24 h)."
SYSTEM_DESIGN.md:439 — "  digest_date      date UNIQUE NOT NULL,       -- IST calendar date"
SYSTEM_DESIGN.md:105 (§2.2) — "| **digest** | events in window | `digests` row; email/Telegram; Atom regenerated on read | UNIQUE `digest_date` | daily 08:00 IST |"
BLUEPRINT.md:571 — "8. **Every stage is idempotent.** Running any CLI stage twice in a row produces no new rows"
SYSTEM_DESIGN.md:1593 — "Failures raise `digest_failure` alerts but the digest row is still written. `regthreads digest --date YYYY-MM-DD --dry-run` prints Markdown without sending."
```

**Why it matters.** Three concrete run-time holes. (1) Missed days: if the scheduler is down Fri–Sun, Monday's run has `window_start` = Friday 08:00 and `window_end` = Monday 08:00, one row for Monday; Saturday and Sunday never get rows, so `GET /api/v1/digests/{date}` 404s for them forever and there is no backfill path (`--date` is only documented with `--dry-run`). (2) Re-running the digest on the same day violates the UNIQUE constraint — that is a 23505 crash, not the "no new rows" no-op invariant §13.4-8 demands, and the spec never says upsert-vs-skip. (3) Because the row is written even when sending fails, there is no resend: a second attempt hits the same UNIQUE and `sent_email_at` stays NULL forever with no documented retry.

**Corrected claim (act on this, not the title).** SD §8.1 does not state the conflict action for the `digests` insert, unlike every comparable stage (§4.2 "ON CONFLICT (dedup_key) DO NOTHING", §6.2 "upsert"). Since §2.2 names `UNIQUE digest_date` as the idempotency key, §8.1 should spell out DO NOTHING (skip when a row already exists for today's IST date) so a same-day re-run is the no-op §13.4-8 requires rather than a 23505; DO UPDATE would be wrong, because the second run's window (`previous window_end -> now`) is nearly empty and would overwrite a good digest. Separately, a delivery-only retry (e.g. `regthreads digest send --date`) is undocumented, so after a send failure `sent_email_at` stays NULL with only the `digest_failure` alert as recourse — low severity, since the content is preserved in the archive UI and Atom feed. The missed-day scenario is NOT a defect: the rolling-window rule is deliberately gap-tolerant and APScheduler runs with `coalesce=True` (BLUEPRINT.md:89), so a Monday run covering Fri-Mon is the intended behaviour, and the recommendation to emit one row per missed IST date should be dropped.

**Recommendation.** Specify: `INSERT ... ON CONFLICT (digest_date) DO UPDATE` re-renders content but never re-sends when `sent_email_at`/`sent_telegram_at` are already set; a separate `regthreads digest send --date` retries only delivery; and on a run whose window spans more than one IST day, emit one row per missed date with that date's 08:00→08:00 window rather than one fat row.

### F73 · Phase 4 Definition of Done requires SMTP and Telegram credentials the implementer cannot obtain

**Blocked on owner** · **PARTIAL** · BP §12 Phase 4 vs BP §13.2 vs SD §8.1 · found by the *api-digest-ops* reader

**Evidence**

```
BLUEPRINT.md:441 — "Definition of Done: first digest delivered by email and Telegram at 08:00 IST; Atom feed validates;"
BLUEPRINT.md:542 — "SMTP_PASSWORD=                       # Gmail app password"
BLUEPRINT.md:543 — "DIGEST_EMAIL_TO="
BLUEPRINT.md:544 — "TELEGRAM_BOT_TOKEN="
BLUEPRINT.md:545 — "TELEGRAM_CHAT_ID="
SYSTEM_DESIGN.md:1593 — "sent via SMTP (`SMTP_HOST/PORT/USER/PASSWORD`, `DIGEST_EMAIL_TO`) and Telegram (`TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`; Markdown split at 4,000 chars)."
```

**Why it matters.** A Gmail app password requires the owner's Google account with 2FA enabled; a Telegram bot token requires talking to @BotFather from the owner's Telegram account, and `TELEGRAM_CHAT_ID` requires the owner to message the bot first so the id can be read back. None of this is obtainable by the implementer, and §13.2 marks these blank with no note that they are owner-supplied (unlike `API_KEY`, which the implementer can generate). Phase 4 cannot be declared done without them, and §12 says the phases are strictly sequential.

**Corrected claim (act on this, not the title).** Editorial inconsistency inside BLUEPRINT, not a blocked-on-user issue: the Phase 4 Definition of Done (BP:441) requires the digest "delivered by email and Telegram", which is stricter than FR-7 (BP:28, "email and/or Telegram"), the stack table (BP:93, "optional Telegram Bot API") and the env block header (BP:538, "digest delivery (optional)"). Since §12 phases are strictly sequential, the DoD should read "delivered by email and/or Telegram at 08:00 IST". The credentials themselves are already marked owner-fill at BP:476 ("fill API_KEY, VERTEXAI_PROJECT, VERTEXAI_LOCATION, LLM_MODEL, SMTP_*/TELEGRAM_* (optional for Phase 0)"), and SD §8.1:1593 already supplies the credential-free proof path (`digest --dry-run` prints Markdown without sending; send failures raise `digest_failure` while the digest row is still written), so no new owner-supplied marking or DoD split is needed.

**Recommendation.** Mark these four as owner-supplied in §13.2 the way the GCP items are, and split the Phase 4 DoD so the code path is provable without them: "`digest --dry-run` renders; send path proven against a local SMTP debug server and a mocked Telegram endpoint; live delivery confirmed once the owner supplies SMTP_PASSWORD / TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID."

### F74 · §2.5 promises a "summary pending" marker in the digest; the §8.1 template has none and renders blank

**Contradiction** · **PARTIAL** · SD §2.5 vs SD §8.1 template · found by the *api-digest-ops* reader

**Evidence**

```
SYSTEM_DESIGN.md:148 — "Budget exhaustion is not an error: `extract-llm` exits early, events remain `rules_done` (still visible in UI/digest with a \"summary pending\" marker), and one `budget` alert is raised per day."
SYSTEM_DESIGN.md:1566 — "{{ t.summary or t.root.summary }}"
SYSTEM_DESIGN.md:1574 — "{% for e in drafts %}- {{ e.issuer }} · [{{ e.title }}]({{ e.url }}) — {{ e.summary }}"
SYSTEM_DESIGN.md:1589 — "Pending LLM summaries: {{ pending }} · Needs review: {{ needs_review }} · Sources stale: {{ stale_sources|join(', ') or 'none' }}"
```

**Why it matters.** `events.summary` is nullable and is NULL for every `rules_done` event — the exact state §2.5 says budget exhaustion leaves events in, and the state Phase 2's DoD deliberately tests ("budget exhaustion path tested (cap = $0.00 → rules-only + alert)"). The template interpolates `{{ e.summary }}` bare in four sections, so those lines render as `— ` with nothing after the dash. The footer count (`Pending LLM summaries: {{ pending }}`) is not the per-item marker §2.5 describes. On the day the budget runs out this silently produces a digest of dangling em-dashes rather than a visibly degraded one.

**Corrected claim (act on this, not the title).** SYSTEM_DESIGN §2.5 (:148) promises a per-item "summary pending" marker for rules-only events, but the §8.1 `digest.md.j2` template has no per-item fallback at its four `summary` interpolation sites (:1565 thread block, reused for lending; :1573 drafts; :1577 filings; :1581 coverage). Since `events.summary` is LLM-only (:1317 merge table) and nullable (:299), while digest eligibility depends only on rules-set `relevance_score >= 0.5` (:1553), a budget-exhausted day emits the literal string `None` at each of those sites — Jinja2 stringifies None rather than rendering empty. The footer `Pending LLM summaries: {{ pending }}` (:1589) is a digest-level count, not the per-item marker §2.5 describes. Fix: `{{ e.summary or '_summary pending_' }}` at the three bare sites and `{{ t.summary or t.root.summary or '_summary pending_' }}` at the thread block. StrictUndefined is not part of the fix — a None attribute is defined, so StrictUndefined never triggers on it. Separately, §2.3 (:100) and §2.5 (:148) disagree on whether budget exhaustion leaves events `skipped` or `rules_done`; that needs resolving before the digest query can be written.

**Recommendation.** Use `{{ e.summary or '_summary pending_' }}` (and `{{ t.summary or t.root.summary or '_summary pending_' }}`) in all five places, and render the templates with `StrictUndefined` so the next missing field is caught at render time rather than in the owner's inbox.

### F75 · `company_response` maxes at 0.75 but exchange/company events are fact events needing a ≥0.8 strong edge

**Contradiction** · **PARTIAL** · SD §6.1 vs §6.6 vs §6.7 / §4.4 / BP §12 Phase 4 DoD · found by the *links-threads* reader

**Evidence**

```
SYSTEM_DESIGN.md:1360 "| `company_response` | exchange filing / company PR → regulatory doc | rule / embedding | 0.75 if filing text cites the ref; 0.55 if cosine ≥ 0.75 within 45 d …"
SYSTEM_DESIGN.md:1396 "Definitions: **strong edge** = `confidence ≥ 0.8` and `link_type ∉ {similar, discusses, reports_on}` …"
SYSTEM_DESIGN.md:1400 "if E.is_fact_source:"
SYSTEM_DESIGN.md:1410 "else:                                               # editorial / community leaf"
SYSTEM_DESIGN.md:815-817 "  - key: bse_announcements" / "    source_type: exchange" (no `is_fact_source:` key)
SYSTEM_DESIGN.md:304 "  is_fact_source            boolean NOT NULL DEFAULT true,"
SYSTEM_DESIGN.md:1430 "| 30–60 | Paytm BSE filing \"update on compliance with RBI directions\" | company_response | `cites` (0.75) or cosine + `regulated_as ∩ applies_to` (0.55) |"
BLUEPRINT.md:429-430 "a BSE filing (or newsroom item) and an editorial item appear attached to a regulator thread"
```

**Why it matters.** bse_announcements and the newsroom sources carry no `is_fact_source: false` (unlike every editorial/community source, which sets it explicitly at SYSTEM_DESIGN.md:848, 858, …), so they default to true and take the fact branch, which only follows strong edges. Neither 0.75 nor 0.55 clears 0.8, so N is always empty and every BSE filing creates its own singleton thread with role 'company_response' while threads.root_event_id points at it — never the RBI thread §6.7 and the Phase 4 DoD require. §6.7 also mislabels the edge: it says `cites` (0.75), but §6.1:1355 gives `cites` 0.95/0.85; 0.75 is the company_response confidence. As written, Phase 4's DoD is unreachable.

**Corrected claim (act on this, not the title).** §6.7's illustrative row at SYSTEM_DESIGN.md:1430 mislabels the attaching edge: it reads "`cites` (0.75)" while §6.1:1355 prices `cites` at 0.95/0.85 and 0.75 is the `company_response` confidence. It should read "`cites` (0.95/0.85) + `company_response` (0.75)". This is editorial only — §4.3:638 specifies that a filing citing an RBI/NPCI reference creates both a `cites` and a `company_response` edge, and the `cites` edge clears the ≥0.8 strong-edge bar, so exchange/company events (is_fact_source=true by design, per the 'company_response' role assigned inside the fact branch at §6.6:1408) do attach to the regulator thread and Phase 4's DoD is reachable. The only behavioural gap is the non-citing filing, which has just the 0.55 cosine `company_response` edge and so forms a singleton thread — consistent with the documented rule that embedding-strength edges never merge fact threads. Do not set `is_fact_source: false` for exchange/company sources; that would contradict §6.6:1408 and the DDL comment at §3:201.

**Recommendation.** Either set `is_fact_source: false` for exchange/company sources in config/sources.yaml so they take the leaf branch (their edges 0.75/0.55 both clear the 0.45 floor), or make strong-edge membership per-link-type in linking.yaml with company_response ≥ 0.75 admitted as an attaching (non-merging) edge. Pick one and fix §6.7's "`cites` (0.75)" to "`company_response` (0.75)".

### F76 · `discusses` maxes at 0.35 but leaf attachment requires ≥ 0.45 — community items can never join a thread

**Contradiction** · **PARTIAL** · SD §6.1 vs §6.6 vs §6.7 / §3.1 / §8.1 · found by the *links-threads* reader

**Evidence**

```
SYSTEM_DESIGN.md:1362 "| `discusses` | community post → fact event | embedding | 0.35 if cosine ≥ 0.80 within 30 d | |"
SYSTEM_DESIGN.md:1411 "C = edges from E with conf ≥ 0.45 → target threads, ordered by conf desc"
SYSTEM_DESIGN.md:1413 "role = 'editorial' or 'community'; events.thread_id = top-1 thread"
SYSTEM_DESIGN.md:1432 "| 0–60 | r/IndiaInvestments discussion | community | `discusses` (0.35), shown as \"unverified chatter\" |"
SYSTEM_DESIGN.md:180 "CREATE TYPE member_role AS ENUM ('root','amendment','extension','withdrawal','clarification'," … "'editorial','community','related');"
```

**Why it matters.** `discusses` is the only edge type community posts can get (§6.1 lists no other for source_type='community'). 0.35 < 0.45, so the leaf branch's candidate set C is always empty for every Reddit item: no thread_members row, role 'community' is dead, events.thread_id stays NULL, and the thread timeline in §6.7 and the "Chatter (unverified)" digest section (§8.1:1584) built off thread membership never populate. An implementer coding §6.6 literally ships a community layer that silently does nothing and only discovers it in Phase 4.

**Corrected claim (act on this, not the title).** SD §6.1 (:1362) gives `discusses` a fixed confidence of 0.35, below the `conf >= 0.45` leaf-attachment floor in §6.6 (:1411), while §6.7 (:1432) depicts a community item attached to a thread by exactly that 0.35 edge and BLUEPRINT A-9 (:65) states leaves attach. The effect is narrower than claimed: community posts whose light-extraction `references_out` (§5.8:1345) resolves still attach via `cites` at 0.85/0.95 through §6.2, so role `community` is reachable; and the digest's "Chatter (unverified)" section reads a flat per-window community list (§8.1:1584, §4:669), not thread membership, so it populates either way. What actually breaks is the embedding-only path: a Reddit post with no resolvable reference number — the common case — never appears on the §6.7 thread timeline. Fix by making the floor a `config/linking.yaml` key (`leaf_attach_min`, `leaf_second_min`) set to 0.35, not by inflating the `discusses` confidence, and add a unit test asserting `leaf_attach_min <= min(discusses_conf)`.

**Recommendation.** Either lower the leaf attachment floor to 0.35 (and raise the second-thread cutoff accordingly), or raise the `discusses` confidence to ≥ 0.45 and keep it out of strong edges by link_type (it already is). Make both numbers `linking.yaml` keys (leaf_attach_min, leaf_second_min) so the relationship leaf_attach_min ≤ min(discusses_conf) is checkable in a unit test.

### F77 · Phase 4 DoD demands email AND Telegram while FR-7 requires either; both need owner secrets

**Contradiction** · **PARTIAL** · BP §12 Phase 4 DoD vs §0.1 FR-7, §13.2 · found by the *scope-sequencing* reader

**Evidence**

```
BLUEPRINT.md:28 — "deliver by email and/or Telegram; publish the same content as an Atom feed."  vs  BLUEPRINT.md:441 — "Definition of Done: first digest delivered by email and Telegram at 08:00 IST".  BLUEPRINT.md:476 — "cp .env.example .env            # fill API_KEY, VERTEXAI_PROJECT, VERTEXAI_LOCATION, LLM_MODEL, SMTP_*/TELEGRAM_* (optional for Phase 0)"; BLUEPRINT.md:539-544 lists empty `SMTP_USER=`, `SMTP_PASSWORD=` ("Gmail app password"), `DIGEST_EMAIL_TO=`, `TELEGRAM_BOT_TOKEN=`, `TELEGRAM_CHAT_ID=".
```

**Why it matters.** The stricter DoD forces the implementer to obtain a Gmail app password *and* register a Telegram bot to close Phase 4, where the requirement is satisfied by one channel. Neither secret can be produced by the implementer, and "optional for Phase 0" never says when they become mandatory.

**Corrected claim (act on this, not the title).** BLUEPRINT §12 Phase 4's DoD (:441) says "delivered by email and Telegram" where FR-7 (:28) says "email and/or Telegram" and §13.2 (:537) heads the delivery block "digest delivery (optional)". Two-against-one: the DoD sentence is a wording slip, not a policy conflict, and it changes no code — the Phase 4 task list (:439) requires both senders implemented regardless. Fix: reword :441 to "first digest delivered on at least one configured channel at 08:00 IST". Separately, and in SYSTEM_DESIGN §8.1 (:1593) rather than in the BLUEPRINT, state that a channel with no credentials configured is skipped and does not raise `digest_failure` — that alert path is a design decision and §8.1 currently leaves the unconfigured case undefined.

**Recommendation.** Change the Phase 4 DoD to "first digest delivered on at least one configured channel at 08:00 IST; the unconfigured channel is skipped without raising `digest_failure`", and mark SMTP_*/TELEGRAM_* as owner-supplied-before-Phase-4 in §13.2.

### F78 · The Phase 4 digest template renders health data that Phase 5 builds

**Contradiction** · **PARTIAL** · SD §8.1 template vs BP §12 Phase 4 / Phase 5, SD §8.2 · found by the *scope-sequencing* reader

**Evidence**

```
SYSTEM_DESIGN.md:1589 — "Pending LLM summaries: {{ pending }} · Needs review: {{ needs_review }} · Sources stale: {{ stale_sources|join(', ') or 'none' }}".  `stale_sources` comes from SYSTEM_DESIGN.md:1601 — "Staleness on *new items*: `business_hours_since(last_new_item_at) > expected_max_gap_hours`… skips dates in `config/holidays.yaml`".  But BLUEPRINT.md:439 puts the digest in Phase 4 — "digest/* (build, templates, render, send: SMTP + Telegram); `digest --dry-run`; /digests pages; /feed.xml" — while BLUEPRINT.md:447 puts health in Phase 5 — "health/* (staleness with business hours + holidays.yaml, fetch_error, circuit_open, budget, parse_failure); /sources page".
```

**Why it matters.** Phase 4 must render a template variable whose only producer is a Phase 5 module (and a Phase 5 config file, config/holidays.yaml). The implementer either stubs `stale_sources` and silently ships a digest footer that always says "none", or pulls staleness forward and breaks the stated ordering. The same applies to `/sources` (FR-8 lists the source-health page) landing a phase after the UI phases.

**Corrected claim (act on this, not the title).** Minor sequencing wrinkle, not a contradiction: of the four values in the SD §8.1 digest footer (SYSTEM_DESIGN.md:1589), three (`pending`, `needs_review`, `spend_today`/`spend_month`) are available by Phase 2 from the same counters as GET /stats (SD:1506-1507), but `stale_sources` is computed only by §8.2 staleness (SD:1595-1604), which BLUEPRINT.md:447 schedules in Phase 5 while the digest ships in Phase 4 (BP:439). Because the template already defaults it (`|join(', ') or 'none'`), the Phase 4 digest simply renders "none" until Phase 5 — no stub, no ordering break, and no Phase 4 DoD item depends on it. The claim's two supporting points do not hold: `/sources` is UI work, which BP:459 explicitly exempts from the strict 0→5 ordering ("UI work (any phase)"), and `config/holidays.yaml` is not a Phase 5 artifact — it is Appendix A item V15 (BP:608), resolved in Phase 0 per the Appendix A heading (BP:589). Optional one-line fix in §12: note on the Phase 4 digest task that the stale-sources footer stays empty until health/ lands in Phase 5. Moving health/staleness.py into Phase 4 is not warranted.

**Recommendation.** Move `health/staleness.py` + `config/holidays.yaml` into Phase 4 (the digest is its first consumer) and leave alerting, `/sources` and the prune job in Phase 5; or drop the stale/pending footer line from the Phase 4 template and add it in Phase 5. Pick one in §12.

---

## Phase 5

### F79 · Business-hour staleness arithmetic makes the configured expected_max_gap_hours values fire months late

**Contradiction** · **PARTIAL** · SD §8.2 vs SD §4.4 sources.yaml · found by the *api-digest-ops* reader

**Evidence**

```
SYSTEM_DESIGN.md:1601 — "`business_hours_since` counts Mon–Fri 09:00–19:00 IST and skips dates in `config/holidays.yaml` (RBI holiday list, maintained yearly) for regulator/exchange sources; wall-clock hours for others."
SYSTEM_DESIGN.md:675 (§4.4 header comment) — "# Cadence is in minutes; expected_max_gap_hours is measured in business hours for regulators."
SYSTEM_DESIGN.md:689 — "    expected_max_gap_hours: 72" (rbi_notifications)
SYSTEM_DESIGN.md:770 — "    expected_max_gap_hours: 480" (npci_rupay)
SYSTEM_DESIGN.md:780 — "    expected_max_gap_hours: 720" (npci_imps)
```

**Why it matters.** The clock runs at 10 business hours per day, 50 per week. So 72 → ~7.2 business days ≈ 10 calendar days for RBI notifications (a feed that publishes most business days); 240 (npci_upi) → ~48 calendar days; 480 (npci_rupay) → ~96 calendar days; 720 (npci_imps/nach/aeps/bbps, rbi_drafts) → ~101 calendar days ≈ 3.5 months. Those values were plainly authored as wall-clock (720 h = 30 days, 240 h = 10 days). Implemented as §8.2 specifies, the staleness alarm — the one mechanism that catches a silently-broken selector after a site redesign, which §4.3 flags as likely — will not fire for a quarter. Nothing else detects a source that fetches HTTP 200 but parses zero items.

**Corrected claim (act on this, not the title).** There is no contradiction between §8.2 and §4.4: SYSTEM_DESIGN states the business-hour rule consistently in §3 (DDL line 199, "business-day aware"), §4.4 (line 675) and §8.2 (line 1601), and BLUEPRINT §9/§12 agree. Two minor points are real. First, an editorial imprecision: §4.4's YAML comment scopes the rule to "regulators" while §8.2 scopes it to "regulator/exchange", leaving BSE's unit unstated in the config file; §8.2 governs, and the fix is to restate the unit once in §8.2 and drop or align the YAML comment. Second, a genuine coverage gap: §8.2's five alert kinds include nothing that detects a source returning HTTP 200 while parsing zero items, so staleness is the only detector for a silently-broken selector after a redesign (§4.3 flags redesigns as likely) — worth adding an explicit zero-item/listing_hash-unchanged-for-N-runs check. The configured expected_max_gap_hours values are an operational tuning question, not a documented defect: every affected URL is marked VERIFY in §4.3, so the values should be revisited after `sources probe --all` establishes real publication cadence, not rewritten on the assumption that the author meant wall-clock.

**Recommendation.** Keep business-hour arithmetic but restate the config values in business hours: rbi_notifications ~20, rbi_press_releases ~20, sebi_rss ~20, npci_upi ~100, npci_rupay ~200, and add a note that `expected_max_gap_hours` is business hours for `regulator`/`exchange` sources and wall-clock otherwise (which §4.4's comment only says for regulators, leaving BSE undefined). Also define the units in one place rather than in a YAML comment.

### F80 · POST /sources/{key}/run returns a fetch_run_id for a run that has not started, via a poller not in the §2.4 schedule

**Ambiguity** · **PARTIAL** · SD §7 (sources run) vs SD §3.2 fetch_runs vs SD §2.4 · found by the *api-digest-ops* reader

**Evidence**

```
SYSTEM_DESIGN.md:1542 — "Response 202: {fetch_run_id}  — enqueues an immediate fetch (scheduler picks it up within 60 s via pipeline_state flag)"
SYSTEM_DESIGN.md:213 (§3.2 fetch_runs) — "  started_at    timestamptz NOT NULL DEFAULT now(),\n  status        run_status NOT NULL DEFAULT 'running',"
SYSTEM_DESIGN.md:137 (§2.4) — "| `parse`, `extract-rules`, `extract-llm`, `embed`, `link`, `thread` | every 10–15 min as a chained job (`pipeline tick`) | one job runs the chain in order; `max_instances=1` |"
SYSTEM_DESIGN.md:520 — "CREATE TABLE pipeline_state (\n  key        text PRIMARY KEY,"
```

**Why it matters.** The API cannot return a `fetch_run_id` at enqueue time: the row is created by the driver in the scheduler process up to 60 s later, and if the API pre-creates it then `started_at` (DEFAULT now()) is a lie and the driver must be taught to adopt an existing 'running' row instead of inserting one — a change to `fetch/driver.py` that §4.1 does not mention. Second, no job in the §2.4 schedule runs every 60 s to consume the flag; the finest-grained entries are the 10–15 min pipeline tick and the 20-min BSE job, so "within 60 s" requires a scheduler job that the schedule table does not list. Third, `pipeline_state` has a single `value jsonb` per key, so concurrent requests for two different sources need a defined merge (a set of keys) rather than last-write-wins.

**Corrected claim (act on this, not the title).** SD §7 line 1542 promises `202: {fetch_run_id}` for a run that has not started, but §3.2 cannot represent one: `run_status` (line 166) has no 'queued' value and `fetch_runs.started_at` is NOT NULL DEFAULT now() (line 212). The doc must pick one of: add a 'queued' status (and make started_at nullable), or return `202 {"queued": true, "source_key": ...}` with no id and let the caller poll the existing `/api/v1/sources/{key}/health` for `last_run_at` (line 1504). Independently — and not caused by this endpoint — §2.3 line 112 says PoliteClient "writes fetch_runs" while §4.1 line 562 says the driver "update[s] fetch_runs" and line 555 passes an already-constructed `run: FetchRun` into `list_items`, so the doc never says who INSERTs the row; that should be stated once in §4.1. The other two limbs do not hold: §2.4 is not an exhaustive job list (the batch poller at line 1331 runs every 10 min and is likewise unlisted), so the missing 60 s poller row is an editorial addition, not an ambiguity; and `pipeline_state` is one row per key (line 520), so a per-source key such as `fetch.requested.<source_key>` removes the concurrency problem entirely — the proposed single-key jsonb map plus SELECT ... FOR UPDATE is a worse design than the plain reading. Finally, BLUEPRINT (which wins on scope) schedules this endpoint in no phase, so nothing in Phase 0–5 is blocked by it.

**Recommendation.** Change the response to `202 {"queued": true, "source_key": ...}` with no id (the caller polls `/api/v1/sources/{key}/health` for `last_run_at`), add a `manual-run poller | every 60 s` row to the §2.4 table, and specify the flag as `pipeline_state['fetch.requested'] = {"<source_key>": "<iso ts>", ...}` written with a read-modify-write under `SELECT ... FOR UPDATE` so two requests do not clobber each other.

### F81 · SourceHealth fields have no columns and no derivation rule; 'skipped' runs will cause daily false fetch_error alerts

**Ambiguity** · **PARTIAL** · SD §7 (/sources/{key}/health) and §8.2 vs SD §3.2 fetch_runs vs SD §4.2 · found by the *api-digest-ops* reader

**Evidence**

```
SYSTEM_DESIGN.md:1504 — "Response 200: SourceHealth = {last_run_at, last_run_status, last_success_at, last_new_item_at, items_new_24h,"
SYSTEM_DESIGN.md:1505 — "  consecutive_errors, degraded_until, is_stale, stale_since, expected_max_gap_hours}"
SYSTEM_DESIGN.md:1600 — "- `now − last_success_at > 3 × cadence` → `fetch_error` alert."
SYSTEM_DESIGN.md:570 (§4.2) — "Conditional GET: send `If-None-Match`/`If-Modified-Since` from the previous `fetch_runs` row; 304 → run status `skipped`."
SYSTEM_DESIGN.md:221 (§3.2 fetch_runs) — "  listing_hash  text                                       -- sha256 of normalized listing; unchanged → status 'skipped'"
SYSTEM_DESIGN.md:166 — "CREATE TYPE run_status         AS ENUM ('running','ok','partial','error','skipped');"
```

**Why it matters.** None of `last_success_at`, `last_new_item_at`, `consecutive_errors`, `items_new_24h`, `stale_since` or `is_stale` is a column — all must be derived from `fetch_runs`, and §3.2/§8.2 never say how. The consequential one is `last_success_at`: a conditional GET returning 304 and an unchanged listing hash both write `status='skipped'`, which is the *healthy* steady state for RBI/NPCI (NPCI pages change monthly). If 'skipped' does not count as a success, then with `cadence_minutes: 30` the rule `now − last_success_at > 3 × cadence` trips 90 minutes after the last content change and fires a `fetch_error` alert every single day for every well-behaved source — the fingerprint dedupe (`kind:source:ist_date`) caps it at one per source per day, which is exactly the volume that trains the owner to ignore alerts. Conversely `last_new_item_at` is ambiguous between `max(events.published_at)`, `max(events.created_at)` and `max(fetch_runs.started_at) WHERE items_new > 0`; the first two differ by the capture delay §11.3 measures, and the first is wrong because a backfilled old document would move it backwards.

**Corrected claim (act on this, not the title).** SD §7's `SourceHealth` (SD:1504-1505) is entirely derived — none of its fields is a column on `sources` (SD:190-207) or `fetch_runs` (SD:209-222) — and §8.2 states no derivations. One of these matters: `last_success_at`. §4.2:570 (304 on a conditional GET) and §3.2:221 (unchanged `listing_hash`) both record `status='skipped'`, which is the healthy steady state for RBI/NPCI, yet no section says whether `skipped` counts as a success. Under the strict reading, the §8.2:1600 rule `now − last_success_at > 3 × cadence` trips ~90 minutes after the last content change for a `cadence_minutes: 30` source (SD:688) and fires one `fetch_error` per source per day — alert fatigue by construction. Fix: state in §8.2 that `last_success_at = max(finished_at) WHERE status IN ('ok','partial','skipped')`, and that `skipped`/`partial` reset `consecutive_errors`. The other fields do not need the same treatment: `is_stale` is already defined by the §8.2:1601 staleness rule, `consecutive_errors` by the §4.2:572 circuit-breaker's "5 consecutive failures", `items_new_24h` by `fetch_runs.items_new`, and `last_new_item_at` is pinned to new-item arrival (not `published_at`) by the "Staleness on *new items*" wording — only `stale_since` is genuinely unstated, and it follows from the staleness rule. Putting all of them in the `db/repo/sources.py` contract so the `/sources` page and the hourly health job share one query is still worth doing.

**Recommendation.** State the derivations in §8.2 next to the rules: `last_success_at = max(finished_at) WHERE status IN ('ok','partial','skipped')`; `consecutive_errors` = count of trailing runs with `status='error'` (skipped and partial reset it); `last_new_item_at = max(events.created_at) for the source`; `items_new_24h = sum(items_new) over the last 24 h`; `is_stale`/`stale_since` from the §8.2 staleness rule. Add them to the `db/repo/sources.py` contract so the `/sources` page and the health job cannot diverge.

### F82 · config/holidays.yaml has no schema anywhere, and business_hours_since has no edge-case definition

**Ambiguity** · **PARTIAL** · BP §9 / Appendix A V15 vs SD §8.2 vs SD §4.4–§4.8 · found by the *api-digest-ops* reader

**Evidence**

```
BLUEPRINT.md:190 — "│   └── holidays.yaml              # RBI holiday dates per year (for business-hour staleness)"
BLUEPRINT.md:608 — "| V15 | RBI holiday list for `config/holidays.yaml` (current year) | RBI website \"Bank Holidays\" |"
SYSTEM_DESIGN.md:1601 — "skips dates in `config/holidays.yaml` (RBI holiday list, maintained yearly)"
BLUEPRINT.md:206 — "│   ├── config_loader.py           # loads/validates YAML into Pydantic models; `sync_to_db()`"
```

**Why it matters.** Every other config file gets a full worked specification — sources.yaml (§4.4), watchlist.yaml (§4.5), entity_types.yaml (§4.6), keywords.yaml (§4.8), linking.yaml (§6.1). holidays.yaml gets a one-line filename comment, yet `config_loader.py` is required to validate it into a Pydantic model. Unspecified: whether it is keyed by year (`2026: [...]`) or a flat list; whether dates are per-state (RBI publishes bank holidays *per state*, and Mumbai-only holidays are what matter for RBI publication); what happens at a year boundary when only "current year" was loaded (V15 says current year only) — silently treating an unlisted year as holiday-free versus erroring. Second, the arithmetic itself is undefined for partial hours (does a gap from 18:30 Friday to 09:30 Monday count 1.0 business hour?), and for `last_new_item_at IS NULL` on a source that has never yielded an item — the literal expression `business_hours_since(NULL)` either alerts on day one for every new source or never alerts.

**Corrected claim (act on this, not the title).** SYSTEM_DESIGN.md:1601 (§8.2) leaves `business_hours_since(last_new_item_at)` undefined when `last_new_item_at IS NULL` — the field is not a column in the sources DDL (SD:189–207), only a derived value in the §7 SourceHealth response (SD:1504), so it is NULL for any source that has never yielded an item. The two readings diverge: treat NULL as an infinite gap and every newly enabled source alerts on its first health tick; skip NULL and a source that never produces an item never alerts, which is the exact failure staleness monitoring exists to catch. Fix: define the NULL case as falling back to `sources.created_at` (SD:204). Secondarily, since V15 (BLUEPRINT.md:608) scopes config/holidays.yaml to the current year only, §8.2 should say what happens when the file lacks the year being evaluated — raise at load, or treat the year as holiday-free. The rest of the original claim does not hold: holidays.yaml's shape and per-state question is V15's job to resolve into docs/source-notes.md, not a spec defect; "Mon–Fri 09:00–19:00 IST minus listed dates" already defines the arithmetic including partial hours (the claim's own Fri 18:30→Mon 09:30 = 1.0 h example follows directly from it); and BLUEPRINT.md:213 never assigns holidays.yaml to config_loader.py — BP:447 places the logic in health/*.

**Recommendation.** Specify the file as `{<year>: [YYYY-MM-DD, ...]}` covering the RBI Mumbai bank-holiday list, with a loader that raises if the current or next year is absent; define `business_hours_since` as the measure of the intersection of [t, now] with Mon–Fri 09:00–19:00 IST minus listed dates, in fractional hours; and define the NULL case as falling back to the source's `created_at`.

### F83 · Linking is upsert-only: re-extraction and event deletion leave stale edges, stale counts and an FK that blocks

**Runtime risk** · **PARTIAL** · SD §6.2 / §3.2 FKs vs BP §12 Phase 5:451-452 · found by the *links-threads* reader

**Evidence**

```
SYSTEM_DESIGN.md:1374-1375 "if T: upsert event_links(E→T, 'cites', conf); upsert typed edge per §6.1 …" / "else: upsert pending_references(E, ref, raw, cited_date, issuer_hint)"
SYSTEM_DESIGN.md:321 "ALTER TABLE threads ADD CONSTRAINT threads_root_fk FOREIGN KEY (root_event_id) REFERENCES events(id);"
SYSTEM_DESIGN.md:311 "  thread_id                 uuid REFERENCES threads(id),   -- primary thread (the only one for fact sources)"
SYSTEM_DESIGN.md:406 "  src_event_id uuid NOT NULL REFERENCES events(id) ON DELETE CASCADE,"
BLUEPRINT.md:451-452 "bump EXTRACTION_VERSION and re-extract"
SYSTEM_DESIGN.md:1414 "recompute(thread): member_count, issuers, verticals (union), first/last_event_at,"
```

**Why it matters.** Phase 5 explicitly bumps EXTRACTION_VERSION and re-extracts everything, which rewrites references_out. §6.2 only ever upserts, so a citation the new extraction no longer produces keeps its event_links row forever: threads can only grow, and a rules/prompt fix can never undo a wrong merge. Deletion is worse — threads_root_fk has no ON DELETE clause (RESTRICT), so deleting or purging an event that roots a thread raises a foreign-key violation and aborts the transaction, while deleting a non-root event cascades away its thread_members and event_links leaving threads.member_count, issuers and first/last_event_at stale because recompute() is only triggered on membership change by the thread stage, not on cascade. The docs never state what happens on delete or re-extract at all.

**Corrected claim (act on this, not the title).** SD §6.2's citation resolution is upsert-only, so it cannot retract an edge. When Phase 5 bumps EXTRACTION_VERSION and re-extracts (BP:452), `references_out` is recomputed as a union of rules and LLM output (SD:1312) and can shrink after a regex or prompt fix — but the `event_links` row created from a reference that is no longer produced survives, and `threads rebuild` (SD:1420) re-derives the same merge from that still-present strong edge. Threads can therefore only grow under automatic operation. Fix: make the link stage reconciling for `origin='rule'` edges — for each re-linked event, delete rule-origin edges whose `evidence.matched_ref` is absent from the new `references_out` (leaving `origin='manual'` edges, which the POST /links endpoint creates, untouched) and mark the affected threads for rebuild. The deletion half of the original claim does not hold: no event-delete or purge path exists in either document (only `fetch_runs` are pruned, SD:531; retention is never-persist, BP:566), `threads_root_fk`'s default NO ACTION is the desired refusal rather than a bug, and a manual remedy for a bad merge already exists and is required in the runbook (DELETE /api/v1/links/{id} at SD:1530, which itself triggers a rebuild; POST /threads/{id}/split at SD:1536; BP:306, BP:455).

**Recommendation.** Make the link stage reconciling for rule-origin edges: for each re-linked event, delete rule-origin edges whose matched_ref is no longer in references_out (leave origin='manual' edges alone) and mark the affected threads for rebuild. Add ON DELETE SET NULL to events.thread_id's behaviour in code and give threads_root_fk a defined policy (re-root then delete, refusing deletion of the last fact member), and have any event delete path enqueue recompute(thread) for the threads it touched.

### F84 · §11.4 backtest needs a `thread_reviews` table and a confirm endpoint that §3 and §7 do not define

**Contradiction** · **PARTIAL** · BP §11.4:366 vs SD §3:155 / §3.2 / §7 · found by the *links-threads* reader

**Evidence**

```
BLUEPRINT.md:366 "each manually confirmed correct (a `confirmed_at` column in a small `thread_reviews` table written via the UI)"
SYSTEM_DESIGN.md:155 "Alembic migration `0001_initial` creates exactly what follows."
SYSTEM_DESIGN.md:510-517 "CREATE TABLE reviews (" / "  event_id   uuid NOT NULL REFERENCES events(id) ON DELETE CASCADE," / "  field      text NOT NULL," / "  reviewer   text NOT NULL,"
SYSTEM_DESIGN.md:1534-1537 "Endpoint: POST /api/v1/threads/{id}/split" (the only write endpoint under /threads)
```

**Why it matters.** The only review table in the DDL is event-scoped and requires field/new_value, so it cannot hold a thread confirmation; §3 says the migration creates "exactly what follows", so an implementer following the stated precedence (SYSTEM_DESIGN wins on design) will not create thread_reviews, and §7 offers no endpoint and the UI page list (SYSTEM_DESIGN.md:1545) has no thread-confirm surface. Phase 5's DoD — "confirm ≥ 1 cross-regulator thread per month" — then has nowhere to write the confirmation, and the Phase 5 migration is discovered late, after Phase 3 has already shipped the /threads pages.

**Corrected claim (act on this, not the title).** BLUEPRINT §11.4 (line 366) is the only place in either document that names a `thread_reviews` table with a `confirmed_at` column "written via the UI". It is an underspecified requirement, not a contradiction: SYSTEM_DESIGN §3 does not define that table, §7 defines no thread-confirm endpoint (POST /api/v1/threads/{id}/split at SD:1534 is the only /threads write) and the UI page list (SD:1545) has no confirm control, while the existing `reviews` table (SD:510-517) is event- and field-scoped and cannot hold a thread confirmation. SD:155's "creates exactly what follows" scopes 0001_initial only and does not forbid a later migration, so precedence does not block the work — but BLUEPRINT:183/:381 pin 0001_initial to "§3 verbatim" and no phase task (BLUEPRINT:453) creates the table, endpoint or button, so Phase 5 discovers unspecified schema+API+UI work. Minimal fix: state in §11.4 how a confirmation is recorded and add the corresponding task to Phase 5 — a small `0002` table keyed on something stable across `threads rebuild` (SD:1420 recomputes threads from scratch, so `threads(id)` is a poor key) with `confirmed_at`, plus one control on /threads/{id}; the full verdict/reviewer/note table and dedicated POST endpoint in the original recommendation exceed what §11.4 requires.

**Recommendation.** Add to 0001_initial: `CREATE TABLE thread_reviews (thread_id uuid PRIMARY KEY REFERENCES threads(id) ON DELETE CASCADE, verdict text NOT NULL, reviewer text NOT NULL, note text, confirmed_at timestamptz NOT NULL DEFAULT now())`, plus `POST /api/v1/threads/{id}/confirm` (X-API-Key, body {verdict, reviewer, note}) and a button on /threads/{id}. Note that thread ids must survive rebuild (finding 4) or these confirmations are orphaned every time thresholds are tuned.

### F85 · FR-11 mandates the Anthropic Message Batches API for backfill; this deployment has no Anthropic key and §5.6 makes it optional

**Contradiction** · **PARTIAL** · BP §0.1 FR-11 vs SD §5.6 Backfill backends / BP §0.4 A-6, §13.2 · found by the *llm* reader

**Evidence**

```
BLUEPRINT.md:32: "| FR-11 | **Backfill.** Ingest the previous 12 months from archive pages using the Message Batches API; produce a thread backtest report. |"
SYSTEM_DESIGN.md:1329: "| `anthropic` (optional) | `anthropic/` provider only | Anthropic Message Batches (the one place a provider-specific client may be used, behind this adapter and only when selected) | ~50 % cheaper, up to 24 h |"
SYSTEM_DESIGN.md:1326: "| `sequential` (default) | any provider | runs `call_llm` oldest-first, concurrency 1 ... | no batch discount; a 5,000-document backfill takes hours and may span days — acceptable |"
BLUEPRINT.md:60 (A-6): "The first deployment uses the owner's Google Cloud credentials (Vertex AI, service-account JSON) ... Backfill runs through sequential throttled calls by default; provider batch APIs are an optional optimization."
BLUEPRINT.md:523: "LLM_BATCH_BACKEND=sequential                      # sequential|vertex|anthropic"
```

**Why it matters.** FR-11 is a functional requirement written against a credential type the owner does not have. The blueprint wins on scope, so an implementer reading §0.1 literally will build the `anthropic` backend in v1 — the one place the docs allow a provider SDK — and then discover it cannot be exercised or tested at all. §5.6 and A-6 already say sequential is the default and batch is optional; only FR-11 disagrees.

**Corrected claim (act on this, not the title).** FR-11 (BLUEPRINT.md:32) carries stale provider-specific wording — "using the Message Batches API" — left over from an Anthropic-native draft, while every other statement in the same document (A-6 at line 62, NFR-3 at line 41, and the §12 Phase 5 backfill task at lines 449-450: "sequential by default; vertex/anthropic backends only if verified") and SYSTEM_DESIGN §5.6 (lines 1191, 1323-1329) agree that backfill runs sequentially by default and batch backends are optional. This is a one-line editorial inconsistency inside BLUEPRINT, already resolved by the more specific Phase 5 task that an implementer actually works from, not a BLUEPRINT-vs-SYSTEM_DESIGN contradiction and not a scope defect. Fix: reword FR-11 to "through the configured `LLM_BATCH_BACKEND` (sequential by default)". Do not drop the `anthropic` backend from v1 or move it to Appendix B — SYSTEM_DESIGN §5.6 owns that design decision and already scopes it as optional and selected-only, and NFR-3's discount is already phrased conditionally.

**Recommendation.** Reword FR-11 to "through the configured LLM_BATCH_BACKEND (sequential by default)" and drop the `anthropic` backend from v1 scope entirely (Appendix B), since no path in this deployment can reach it. Keep NFR-3's "~half that if a provider batch backend is used" as conditional, not assumed.

### F86 · FR-11 mandates the Anthropic Message Batches API, which the Vertex-first deployment cannot use

**Contradiction** · **PARTIAL** · BP §0.1 FR-11 vs §0.4 A-6, SD §5.6 backfill backends, §12 Phase 5 · found by the *scope-sequencing* reader

**Evidence**

```
BLUEPRINT.md:32 — "FR-11 | **Backfill.** Ingest the previous 12 months from archive pages using the Message Batches API; produce a thread backtest report."  vs  BLUEPRINT.md:62 — "Backfill runs through sequential throttled calls by default; provider batch APIs are an optional optimization."  SYSTEM_DESIGN.md:1329 — "`anthropic` (optional) | `anthropic/` provider only | Anthropic Message Batches (the one place a provider-specific client may be used…)".  BLUEPRINT.md:449-450 — "`extract batch-submit` (LLM_BATCH_BACKEND: sequential by default; … vertex/anthropic backends only if verified)".
```

**Why it matters.** FR-11 is the only statement of the backfill requirement and it names a vendor API that is unreachable on the stated first deployment (Vertex credentials, no Anthropic key). Delivered literally it violates A-6 and invariant 7; delivered per §5.6 the requirement register is wrong. A requirements-driven implementer will waste the Phase 5 slot trying to make the anthropic backend work.

**Corrected claim (act on this, not the title).** FR-11 (BLUEPRINT.md:32) carries stale Anthropic-first wording — it names "the Message Batches API" as the backfill mechanism, where A-6 (line 62), NFR-3 (line 41), the .env default (line 523), the Phase 5 task list (lines 449-450) and SYSTEM_DESIGN §5.6 (lines 1323-1330) all make `sequential` the default and provider batch APIs an optional, VERIFY-gated optimization. This is an editorial inconsistency in one table cell, not a design contradiction: the requirement register disagrees with itself in four other places that all say the same corrected thing, so no implementer is actually misdirected. It also does not violate invariant 7 — BLUEPRINT.md:568 and SYSTEM_DESIGN.md:1329 both explicitly permit a provider SDK inside an optional batch backend — and FR-11 is not the only statement of the backfill requirement. Apply the recommended reword to FR-11 ("using the configured batch backend (sequential by default; provider batch APIs optional)") and leave §5.6 alone.

**Recommendation.** Reword FR-11: "Ingest the previous 12 months from archive pages using the configured batch backend (sequential by default; provider batch APIs optional); produce a thread backtest report." Leave §5.6 as is.

### F87 · §11.1's 100-item gold composition assumes BSE is enabled and that editorial bodies can be labelled

**Runtime risk** · **PARTIAL** · BP §11.1 vs §0.4 A-4, §13.4-5, §11.2, §12 Phase 5 · found by the *scope-sequencing* reader

**Evidence**

```
BLUEPRINT.md:343 — "Target composition (100 items): 45 RBI (30 circulars incl. 5 extensions, 5 master directions, 10 press releases), 25 NPCI (5 scanned), 15 SEBI, 10 BSE filings, 5 editorial."  vs  BLUEPRINT.md:60 — "the adapter is disabled if they forbid this use" (A-4) and BLUEPRINT.md:434 — "adapters/bse.py (if enabled)".  For editorial: BLUEPRINT.md:566 — "Sources with `retention='excerpt'` never have `raw_documents.storage_path` or text longer than 300 chars", while the metrics are regulator-only fields, e.g. BLUEPRINT.md:353 — "| `reference_number` | exact match | ≥ 98 % (regulators) |".  Phase 5 depends on it: BLUEPRINT.md:451 — "Gold set to 100 items (stratified per §11.1)".
```

**Why it matters.** If the A-4 decision disables BSE, 10 of the 100 items cannot exist and there is no stated fallback composition — yet the Phase 5 DoD says the stratified 100-item set must be built. The 5 editorial items are labellable only on a 300-char excerpt (no body is ever stored, and `gold_items.raw_document_hash` would pin a document whose text was never persisted), and none of the §11.2 metric fields apply to them, so they contribute nothing measurable while diluting the per-issuer table.

**Corrected claim (act on this, not the title).** §11.1's "Target composition (100 items)" allocates 10 slots to BSE filings without repeating, in §11.1, the fallback the documents already use elsewhere (BP:442, "a BSE filing (or newsroom item)") for the case where the A-4 Terms-of-Use check disables `bse_announcements`. Fix: add one clause to §11.1 — "if `bse_announcements.enabled=false`, reallocate the 10 BSE slots to newsroom/company-PR items, or to RBI press releases if no newsroom feeds were found." The editorial part of the original claim is wrong and should be dropped: `doc_kind` (`article`/`post` are in the enum, SD:1249), `change_type` (`not_applicable` per SD:1142 rule 6), `effective_date` (null==null counts, BP:349), `verticals` (SD:1172) and `references_out` (SD:1344 §5.8) are all measurable on editorial items; `reference_number` is the only inapplicable field and BP:353 already scopes it to regulators; BP:358 already reports per issuer; and labelling uses the gold record's `url`, not the 300-char stored excerpt, so invariant 13.4-5 does not block it. The only genuine editorial residue is that `eval run --stage llm` on an editorial gold item must re-fetch the article body, since none is persisted — worth one line in §11.2, not a change to the composition.

**Recommendation.** Define the composition conditionally: BSE quota → newsroom/RBI-press-release filings when `bse_announcements.enabled=false`; drop the 5 editorial items from the accuracy gold set (or score them on a separate light-extraction metric: summary presence, references_out F1, relevance band) and restate the target as "≥ 85 regulator items".

### F88 · §11.4 backtest needs a `thread_reviews` table and a confirm UI that no DDL, API or phase creates

**Contradiction** · **PARTIAL** · BP §11.4 vs SD §3.2, SD §7, BP §12 Phase 0 / Phase 5 · found by the *scope-sequencing* reader

**Evidence**

```
BLUEPRINT.md:366 — "Success: ≥ 1 such thread per month, each manually confirmed correct (a `confirmed_at` column in a small `thread_reviews` table written via the UI)."  The §3 DDL has no such table — the nearest is SYSTEM_DESIGN.md:510 — "CREATE TABLE reviews (" … "event_id uuid NOT NULL REFERENCES events(id)" (per-event field corrections only), and §7 has no thread-confirm endpoint (the write endpoints are SYSTEM_DESIGN.md:1513 `POST /api/v1/events/{id}/review`, :1524 `POST /api/v1/links`, :1530 `DELETE`, :1534 `/threads/{id}/split`, :1540 `/sources/{key}/run`).  Phase 0 fixes the schema: BLUEPRINT.md:381 — "Alembic 0001_initial = §3 verbatim"; Phase 5 then asserts BLUEPRINT.md:453 — "`eval freshness`, `threads backtest`; confirm ≥ 1 cross-regulator thread per month".
```

**Why it matters.** A Phase 5 DoD depends on storage and a UI affordance that are specified nowhere else, so `0001_initial` (written in Phase 0, "exactly §3") will not contain them and the backtest has nowhere to record confirmations. The implementer discovers this in week 10 and must add an unplanned migration, endpoint and page.

**Corrected claim (act on this, not the title).** BLUEPRINT §11.4 (line 366) is the only place in either document that mentions a `thread_reviews` table or a `confirmed_at` column; the §3 DDL, §7 endpoint list and §7 UI page list never define them, and no phase task creates them. This is a dangling editorial reference inside a parenthetical, not a blocking contradiction: the Phase 5 task (BP:453) and Definition of Done (BP:456-457) require only that a human confirm ≥ 1 cross-regulator thread per month from the CLI report, with no persistence requirement, and the stated precedence (SYSTEM_DESIGN wins on design; §3 says 0001_initial creates exactly the listed tables) tells the implementer unambiguously not to add the table. Fix editorially by deleting the parenthetical from §11.4 — or, if recorded confirmations are actually wanted, by adding them to the §3 DDL and §7 rather than leaving the requirement in an evaluation aside.

**Recommendation.** Add `thread_reviews (thread_id uuid PK REFERENCES threads(id) ON DELETE CASCADE, confirmed_at timestamptz, reviewer text, notes text)` to the §3 DDL, plus `POST /api/v1/threads/{id}/confirm` (X-API-Key) to §7 and a confirm button on the thread page — or drop "manually confirmed" from §11.4 and let `threads backtest` just list candidates.

### F89 · §11.4's fixed `--since 2025-09-01` will demand cross-issuer threads for months the backfill never covers

**Runtime risk** · **PARTIAL** · BP §11.4 vs §0.1 FR-11, §12 Phase 5 schedule · found by the *scope-sequencing* reader

**Evidence**

```
BLUEPRINT.md:364 — "### 11.4 Thread backtest (`regthreads threads backtest --since 2025-09-01`)"; BLUEPRINT.md:366 — "grouped by month of the root's `published_at`. Success: ≥ 1 such thread per month".  The ingested window is relative: BLUEPRINT.md:32 — "Ingest the previous 12 months from archive pages"; the phase runs late: BLUEPRINT.md:444 — "## Phase 5: Health, backfill, evaluation, hardening (Week 9–10)" against a document dated BLUEPRINT.md:7 — "| **Date** | 2026-09-06 |" (today is 2026-09-19).
```

**Why it matters.** Phase 5 lands ~Nov–Dec 2026 at the stated 10–12 h/week pace. A 12-month backfill then starts around Nov 2025, but the backtest is pinned to 2025-09-01, so the first two or three monthly buckets are empty by construction and the "≥ 1 cross-issuer thread per month" criterion — one of the phase's exit conditions — fails for reasons that have nothing to do with linking quality. The implementer will misread empty buckets as a threading bug and tune config/linking.yaml against noise.

**Corrected claim (act on this, not the title).** BLUEPRINT §11.4's heading illustrates the backtest with a hardcoded absolute date (`--since 2025-09-01`, roughly twelve months before the document's own 2026-09-06 date) and never states a default for the flag. By the time Phase 5 runs (Week 9–10, ~Nov 2026 at 10–12 h/week), that literal date precedes the relative "previous 12 months" backfill horizon of FR-11, so an implementer who codes it as the flag's default would produce one or two leading months with no ingested data. This is an editorial staleness issue, not a broken exit condition: the date appears exactly once, in a heading, as an example; §11.4 line 366 already anchors the window to "After the 12-month backfill"; §12 line 453 states the same success criterion with no `--since`; and the criterion requires each thread to be manually confirmed via the UI, so a human operator would not mistake an unbackfilled month for a threading bug. The recommendation is still worth taking as a small improvement: default `--since` to `min(events.published_at)` rather than a literal date, and have `threads backtest` label months with no ingested events as "no data" rather than as failures.

**Recommendation.** Default `--since` to the actual backfill horizon (`min(events.published_at)` or `today − 12 months`) and have `threads backtest` report coverage per month so empty buckets are labelled "no data" rather than "failed".

---

## Appendix A — rejected claims

Raised by a reader, then refuted by its verifier. Listed so the same ground is not re-audited.

- llm: Daily LLM cap x 30 ($15) exceeds the monthly cap ($10); the two budgets cannot both hold
- llm: budget.py needs the LiteLLM price map before the call, but invariant 7 forbids it importing litellm and caps.py exposes only a boolean
- llm: Invariant 7 requires the probe's own LLM call to pass budget.check(), which needs the price the probe exists to discover
- llm: `google-cloud-aiplatform>=1.70` pinned as a core dependency is both unnecessary and below litellm's own floor
- phase0: "cost resolved" in the DoD needs LLM_PRICE_* values the owner must read off a pricing page; guessing them is forbidden
- phase0: Watchlist ships literal "VERIFY" scrip codes that Phase 0 `sources sync` will write into the DB
- phase0: §13.1 bootstraps a fresh `regthreads` directory, but the repo already exists at its own path with docs/ and CLAUDE.md in place
- phase0: §13.1's command list presumes code that Phase 0 has not written yet, and its file order contradicts §13.3
- phase0: Phase 0 task list never names cli.py, db/engine.py or db/repo/*, yet every DoD item is a CLI command hitting the DB
- config-adapters: NPCI listing_hash short-circuit: the adapter can compute it but may not read the previous run or write the DB
- config-adapters: watchlist.yaml has no `enabled` field and ships `bse_scrip_code: "VERIFY"`, which syncs straight into the BSE query loop
- config-adapters: applies-to expansion direction is stated two ways, and §11.2 scores expanded sets against as-written storage
- extraction-rules: "undecided" and the 0.25–0.55 band: per-vertical score or relevance_score? The three thresholds 0.3 / 0.4 / 0.55 do not line up
- extraction-rules: §11.2 verticals ≥90% exact-set is structurally out of reach: the 0.5/0.2 weights straddle the 0.4 threshold and skip the override band
- api-digest-ops: §7 payloads reference fields with no table or column in §3 (effective_date_history, link note)
- scope-sequencing: Phase 3 DoD needs a 12-month-old RBI→NPCI pair, but backfill only exists in Phase 5
- scope-sequencing: Phase 5 DoD "all three success criteria" is undefined and conflicts with its own eval task

## Appendix B — unverified claims

These verifications hit a usage limit and never ran. The underlying claims may be right, wrong or
overstated; **none of them has been checked**, and none should be acted on before it is.

- *ddl* — §6.6 raises alert 'merge_refused' but al
- *ddl* — Digest renders e.sentiment / e.is_rumour
- *ddl* — §6.1 'implements' edge keys on LLM menti
- *ddl* — §5.0 says the dedup merge 'links the new
- *phase0* — The Phase 0 probe runs the full PoliteCl
- *ddl* — The 300-char excerpt has two homes with
- *ddl* — reference_aliases.alias is a global PRIM
- *ddl* — thread_merges.survivor_id ON DELETE CASC
- *ddl* — §7 ThreadDetail returns effective_date_h
- *ddl* — Parse retry counter and parse_error live
- *invariants* — Excerpt-source bodies cannot reach the L
- *ddl* — alerts.fingerprint is per-IST-calendar-d
- *invariants* — `discusses` edges are created at 0.35 bu
- *invariants* — §5.3 and §6.2 put pg_trgm SQL inside ext
- *ddl* — §11.4 requires a thread_reviews table wi
- *invariants* — `llm probe` cannot satisfy invariant 7:
- *invariants* — CLAUDE.md narrows the litellm-import all
- *invariants* — `threads rebuild` mints new thread UUIDs
- *invariants* — digest and health send email/Telegram, s
- *invariants* — Exchange filings: §6.1 and §6.7 disagree
- *invariants* — The §4.1 adapter contract gives adapters
- *invariants* — Phase 0 Definition of Done requires a Ve
- *invariants* — events.content_hash is NOT NULL but is u
- *invariants* — V8 (BSE Terms of Use) is a legal decisio
- *invariants* — vertex and anthropic batch backends cann
- *invariants* — robots.txt is fatal per source but is in
- *stack-deps* — google-cloud-aiplatform>=1.70 now resolv
- *invariants* — Thread roots are whoever was ingested fi
- *stack-deps* — §1.1's "drop if not needed" for google-c
- *invariants* — IST-versus-UTC conversion is unspecified
- *stack-deps* — Invariant §13.4-7 ("no provider SDK impo
- *stack-deps* — V13 is resolvable offline, but the faste
- *stack-deps* — V14: pgvector/pgvector tags exist for pg
- *stack-deps* — Several §1.1 floors predate a breaking m
- *stack-deps* — PyMuPDF is AGPL-3.0 and the app serves a
- *stack-deps* — langdetect has been unmaintained since 2
- *stack-deps* — tesseract is not installed on this machi
- *stack-deps* — §1.1 dev extras name the wrong stubs: ty
- *stack-deps* — §9 shows __init__.py only at the package
- *stack-deps* — Phase 0 DoD needs `docker compose up` gr
- *phase0* — npci_netc is specified in §4.3 but missi
- *phase0* — `sources probe --all` cannot complete: t
- *phase0* — §10 requires a per-source config.allowed

