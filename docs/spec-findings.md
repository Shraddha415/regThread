# Specification findings — `docs/BLUEPRINT.md` + `docs/SYSTEM_DESIGN.md`

Generated 2026-09-20 by an audit of the two design documents, run before implementation began and
completed after a usage limit interrupted the first pass.

**Method.** Ten independent readers each took one dimension of the specification (the §3 DDL as
executable SQL; the §5.6 LLM layer checked against the *installed* LiteLLM and live provider docs;
Phase-0 executability; the eleven §13.4 invariants; adapters and the YAML registries; the extraction
rules; linking and threads; the API/digest/health surface; the dependency stack; and scope/sequencing
across both documents plus `CLAUDE.md`). Every claim was then handed to a separate adversarial
verifier instructed to *refute* it: check each quote appears verbatim, read 30 lines of context around
it, apply the stated precedence (SYSTEM_DESIGN wins on design, BLUEPRINT wins on scope, both beat
`CLAUDE.md`), and reject anything that dissolves on reading or would not change what an implementer
writes. 159 agents ran in total.

**Outcome.** 115 findings survived; 34 were rejected as non-defects.

**Verdicts.** `CONFIRMED` — real, and the recommendation is sound. `PARTIAL` — something real is
there but the original claim was overstated or imprecise; the **corrected claim** is the accurate
statement and is what should be acted on. There are far more PARTIALs than CONFIRMEDs because the
verifiers were told to downgrade anything overstated, which most first drafts were.

This document changes nothing by itself. Per `CLAUDE.md`, a change to a design decision needs an ADR
in `docs/adr/`; this file is the input to those ADRs and to `decision.md`. Findings already acted on
are recorded in `decision.md` — search it for the finding's subject.

## Summary

| Phase | Confirmed | Partial | Total |
|---|---:|---:|---:|
| 0 | 3 | 33 | 36 |
| 1 | 3 | 17 | 20 |
| 2 | 0 | 14 | 14 |
| 3 | 1 | 16 | 17 |
| 4 | 1 | 12 | 13 |
| 5 | 1 | 13 | 14 |
| any | 1 | 0 | 1 |
| **all** | **10** | **105** | **115** |

| Kind | Count |
|---|---:|
| Contradiction | 57 |
| Ambiguity | 23 |
| Runtime risk | 20 |
| Blocked on owner | 9 |
| Pushback | 6 |

### The confirmed findings, in one list

- **Phase 0** · SD §3.1 vs SD §6.6 — §6.6 raises alert 'merge_refused' but alert_kind enum has no such value — INSERT fails
- **Phase 0** · BP §13.2 vs §13.1 vs §10 / CLAUDE.md commands — Host-side CLI cannot reach Postgres: .env.example defaults to the container hostname and §10 forbids publishing the port
- **Phase 0** · BP §10 vs SD §4.4 / §4.2 — §10 requires a per-source config.allowed_hosts that config/sources.yaml never defines
- **Phase 1** · SD §7 (events) vs SD §7 (pagination preamble, search) — `GET /events?q=` switches to RRF ranking but still returns a date-ordered cursor
- **Phase 1** · SD §2.5 vs SD §3.2 — Parse retry counter and parse_error live in two different places (raw_documents columns vs events.extraction_meta)
- **Phase 1** · SD §5.2 preamble vs SD §5.2 rule 5 — §5.2 rule 5 (phased) is unreachable: it requires ≥2 matches of rules that already stopped the search
- **Phase 3** · SD §6.6:1415-1418 vs §3.1 / §3.2 threads — current_effective_date rule is not total: withdrawals never clear it and 'settled' never fires when it is NULL
- **Phase 4** · SD §6.1 vs §6.6 vs §6.7 / §3.1 / §8.1 — `discusses` maxes at 0.35 but leaf attachment requires ≥ 0.45 — community items can never join a thread
- **Phase 5** · SD §7 (/sources/{key}/health) and §8.2 vs SD §3.2 fetch_runs vs SD §4.2 — SourceHealth fields have no columns and no derivation rule; 'skipped' runs will cause daily false fetch_error alerts
- **Phase any** · BP §1 table:85 / §1.1:124 vs §7 (API + UI) — PyMuPDF is AGPL-3.0 and the app serves a web UI — the network clause attaches

---

## Phase 0

### F001 · §6.6 raises alert 'merge_refused' but alert_kind enum has no such value — INSERT fails

**Contradiction** · **CONFIRMED** · SD §3.1 vs SD §6.6 · found by the *ddl* reader

**Evidence**

```
SYSTEM_DESIGN.md:183 — `CREATE TYPE alert_kind         AS ENUM ('staleness','fetch_error','parse_failure','budget','digest_failure','circuit_open');`
SYSTEM_DESIGN.md:1405 — `          log thread_merges(reason=via_link_id); refuse the merge if survivor.member_count + Σ others > 60 → keep separate, alert 'merge_refused'`
Verified on PG16: `insert into alerts(kind,message,fingerprint) values ('merge_refused','x','y')` → `ERROR:  invalid input value for enum alert_kind: "merge_refused"`
```

**Why it matters.** BLUEPRINT §12 Phase 0 says `Alembic 0001_initial = §3 verbatim`, so the enum ships without the value. The over-merge guardrail is the one safety net against a runaway thread component; when it finally trips (Phase 3 / backtest), the alert INSERT raises inside the thread-assignment transaction and rolls the merge-refusal back. The failure mode is silent until a 60+ member thread appears, i.e. exactly when it matters.

**Recommendation.** Add `'merge_refused'` to the `alert_kind` enum in 0001_initial. While there, decide whether `'parse_failure'` covers the §2.5 `'failed'` case and whether the §8.2 budget *warning* (0.8× cap) needs a distinct value from the budget *exhausted* alert — both currently reuse `'budget'`, so the fingerprint `kind:source:ist_date` collides and the warning suppresses the exhaustion alert for that day.

### F002 · Host-side CLI cannot reach Postgres: .env.example defaults to the container hostname and §10 forbids publishing the port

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

### F003 · §10 requires a per-source config.allowed_hosts that config/sources.yaml never defines

**Contradiction** · **CONFIRMED** · BP §10 vs SD §4.4 / §4.2 · found by the *phase0* reader

**Evidence**

```
docs/BLUEPRINT.md:323: "- [x] **SSRF/scraping hygiene:** adapters only fetch URLs whose host is in the source's allow-list (`config.allowed_hosts`, derived from the source URL + known document hosts such as `rbidocs.rbi.org.in`); redirects off-list are refused."
docs/SYSTEM_DESIGN.md:564-573 (§4.2 PoliteClient bullet list; no allow-list bullet): "- One `httpx.Client(http2=True, timeout=httpx.Timeout(30, connect=10), follow_redirects=True)`."
docs/SYSTEM_DESIGN.md:674-676: "defaults:\n  user_agent: \"regthreads/0.1 (+https://github.com/OWNER/regthreads; contact: CONTACT_EMAIL)\"\n  domain_min_interval_s: 5" (no `allowed_hosts` key appears in any source's `config:` block in §4.4)
```

**Why it matters.** PoliteClient and config_loader are both Phase 0 tasks. §10 says host filtering exists and refuses off-list redirects, §4.2 specifies `follow_redirects=True` with no such check, and §4.4 — the file config_loader validates — has no allowed_hosts anywhere. The implementer either omits the control (a checked-off security item that does not exist) or invents the key and its defaults, and RBI in particular legitimately redirects across rbi.org.in → website.rbi.org.in → rbidocs.rbi.org.in (SD:588), so a guessed allow-list breaks fetching.

**Recommendation.** Add `allowed_hosts` to the §4.4 defaults and to each source's config (RBI: rbi.org.in, website.rbi.org.in, rbidocs.rbi.org.in; SEBI: sebi.gov.in; NPCI: npci.org.in; BSE: api.bseindia.com, www.bseindia.com), give it a default derived from the source URL's registrable domain, and add the final-URL host check to the §4.2 PoliteClient bullet list so it is implemented alongside spacing and robots in Phase 0.

### F004 · Postgres port is forbidden to be published, but the documented Phase 0 sequence runs CLI from the host against it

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

**Corrected claim (act on this, not the title).** §13.1's Phase 0 sequence runs the CLI from the host (`db upgrade`, `sources sync`, `sources probe --all`, `pytest -q`, BLUEPRINT.md:478-482) immediately after `cp .env.example .env` (476), but §13.2 ships the container-side URL uncommented (`@postgres:5432`, :491) and the host-side one commented out (`@localhost:5432`, :492) — so the first command after the copy fails on an unresolvable hostname. Compounding it, neither §9's docker-compose.yml description (:178) nor §10 (:321) states whether postgres publishes a host port, and §10's "port not published outside the Compose network" reads as discouraging one. Fix: publish `127.0.0.1:5432:5432`, make the localhost URL the uncommented default in `.env.example`, pass the container URL via the compose `environment:` block, and reword the §10 bullet to "bound to 127.0.0.1; not reachable off-host". Note: §13.5's integration tests are unaffected — they run against a GitHub Actions `services:` Postgres (:565), not the Compose network.

**Recommendation.** Pick one and make both sides say it. Simplest: publish `127.0.0.1:5432:5432` only (loopback-bound, not "outside the Compose network" in any meaningful sense), make the `localhost` URL the uncommented default in `.env.example`, give the containers `DATABASE_URL` via the compose `environment:` block instead of the shared `.env`, and reword the §10 bullet to "bound to 127.0.0.1; not reachable off-host".

### F005 · `llm probe` runs on the host but GOOGLE_APPLICATION_CREDENTIALS points at an in-container path

**Blocked on owner** · **PARTIAL** · BP §13.2 vs BP §13.1 vs BP §9 vs BP §10 · found by the *api-digest-ops* reader

**Evidence**

```
BLUEPRINT.md:528 — "GOOGLE_APPLICATION_CREDENTIALS=/run/secrets/gcp-sa.json   # docker-compose mounts ./secrets/gcp-sa.json here read-only"
BLUEPRINT.md:481 — "uv run regthreads llm probe         # one tiny structured call through LiteLLM; verifies auth, JSON mode, pricing"
BLUEPRINT.md:178 — "├── docker-compose.yml             # services: postgres (pgvector image), api, scheduler; volumes: pgdata, ./data:/app/data, ./secrets/gcp-sa.json:/run/secrets/gcp-sa.json:ro"
BLUEPRINT.md:474 — "# GCP once: create a service account with role \"Vertex AI User\", download its JSON key to ./secrets/gcp-sa.json (gitignored);"
```

**Why it matters.** `/run/secrets/gcp-sa.json` exists only inside the api/scheduler containers, and `uv run regthreads llm probe` at BLUEPRINT.md:481 runs on the host, where LiteLLM's ADC lookup on that path fails with a file-not-found. Phase 0's Definition of Done ("`regthreads llm probe` passes (validated JSON, cost resolved)") therefore cannot be met by following §13.1 as written. Compounding it: §13.4-7 and CLAUDE.md forbid app code from reading `GOOGLE_APPLICATION_CREDENTIALS`, so the implementer cannot paper over the path difference in code. On top of the path problem, the probe is genuinely blocked on the owner for three things nobody else can supply: the service-account JSON itself, `VERTEXAI_PROJECT`, and confirmation that the chosen model is enabled in this project's Model Garden in `VERTEXAI_LOCATION` (V16) — none of which the probe can resolve, only report failure on.

**Corrected claim (act on this, not the title).** BLUEPRINT.md:528 ships only the in-container credential path (`GOOGLE_APPLICATION_CREDENTIALS=/run/secrets/gcp-sa.json`, mounted by the compose volume at :178), but §13.1 runs `uv run regthreads llm probe` (:481) on the host, before `docker compose up -d api scheduler` (:483), and the `cp .env.example .env` step (:476) does not tell the owner to change that path. `.env.example` gives DATABASE_URL both a container line and a commented `# local CLI` line (:491-492) but gives the credential path no host equivalent. Fix is editorial: mirror the DATABASE_URL treatment — default to `./secrets/gcp-sa.json` with the container path either commented alongside or set in the compose `environment:` block for api/scheduler. The rest of the original finding — that the probe is gated on the owner supplying the SA key, VERTEXAI_PROJECT and Model Garden enablement — is not a defect: it is already registered as Appendix A V12/V16 (:604-605), flagged in CLAUDE.md:40 as human-resolved rather than probe-resolved, and already recorded in CLAUDE.md's current-phase "Blocked on the owner" list.

**Recommendation.** Make the host path the default (`GOOGLE_APPLICATION_CREDENTIALS=./secrets/gcp-sa.json`) and override it to `/run/secrets/gcp-sa.json` in the compose `environment:` block for api/scheduler, the same fix as the `DATABASE_URL` split. Then state explicitly in §12 Phase 0 that the probe step is owner-gated on the SA key + project id + Model Garden enablement, and that the correct action on failure is to stop and report which of auth / enablement / region / price-map failed.

### F006 · Conditional GET reads ETag from fetch_runs (per run) but ETags are per-URL, and raw_documents already stores them

**Contradiction** · **PARTIAL** · SD §4.2 vs SD §3.2 (fetch_runs, raw_documents) · found by the *config-adapters* reader

**Evidence**

```
SD §4.2, SYSTEM_DESIGN.md:570: "Conditional GET: send `If-None-Match`/`If-Modified-Since` from the previous `fetch_runs` row; 304 → run status `skipped`."
SD §3.2, SYSTEM_DESIGN.md:219-221: "  etag          text,\n  last_modified text,\n  listing_hash  text                                       -- sha256 of normalized listing; unchanged → status 'skipped'"
SD §3.2, SYSTEM_DESIGN.md:240-241: "  http_etag          text,\n  http_last_modified text,"
SD §4.3, SYSTEM_DESIGN.md:635: "**Per run:** for each enabled company with `bse_scrip_code`, query the last 3 calendar days"
```

**Why it matters.** A single run of rbi_notifications issues one feed GET plus N landing-page GETs plus N PDF GETs; bse_announcements issues 14 API GETs plus attachments. There is exactly one `fetch_runs.etag`. Taken literally, PoliteClient would send the feed's ETag on a PDF request (harmless but useless) or, worse, the last document's ETag on the next run's feed request, producing a spurious 304 and marking the run `skipped` while new circulars go unfetched — a silent miss, the one failure mode this system exists to avoid. Meanwhile `raw_documents.http_etag` is the correct per-URL store and no rule says when it is read.

**Corrected claim (act on this, not the title).** SD §4.2 (:570) and §2 (:112) under-specify which request's validators occupy the single `fetch_runs.etag`/`.last_modified` pair: §2 puts conditional GET inside `PoliteClient`, which issues the listing request and every document request in a run, while `fetch_runs` has exactly one slot per run. §3.2 resolves this by adjacency — the columns sit beside `listing_hash` ("unchanged → status 'skipped'", :221) and share its outcome — and §4.3 NPCI (:620) applies the same listing-level pattern, so an attentive implementer gets the right answer; but the rule is nowhere stated. The fix is one clause in §4.2: the listing/feed/API request carries `fetch_runs.etag`/`last_modified` from the previous run of that source, and only a 304 there sets run status `skipped`. The claimed failure mode (a document ETag replayed on the next run's feed request producing a spurious 304 and a silently missed circular) is not realistic — ETags are validated per-resource, so a mismatched ETag yields 200, not 304. Recommendation (b) — per-URL conditional GET for document requests via `raw_documents.http_etag` — is not needed: §4.1 (:562) already drops items whose `document_url` is present in `raw_documents.url` before download, so documents are not re-requested. `raw_documents.http_etag`/`http_last_modified` are write-only diagnostics under the current design, which is fine and need not be specified further.

**Recommendation.** Split the two mechanisms explicitly: (a) the LISTING request (feed/index/API) uses `fetch_runs.etag`/`last_modified` from the previous run of that source, and only a 304 on the listing sets run status `skipped`; (b) DOCUMENT requests use `raw_documents.http_etag`/`http_last_modified` looked up by URL, and a 304 there means 'unchanged, skip download' with no effect on run status. State this in §4.2 and add both cases to the Phase 0 MockTransport tests.

### F007 · Per-domain spacing is configured per-source, and Reddit's 2 s violates NFR-4's ≥5 s rule

**Contradiction** · **PARTIAL** · SD §4.2 / §4.4 vs BP §0.2 NFR-4 · found by the *config-adapters* reader

**Evidence**

```
BP §0.2, BLUEPRINT.md:42: "NFR-4 | **Politeness and legality.** robots.txt honored per domain; ≥ 5 s between requests to the same domain"
SD §4.2, SYSTEM_DESIGN.md:569: "Per-domain minimum spacing 5 s (`config.domain_min_interval_s`, Reddit 2 s), implemented with a per-domain last-request timestamp; sleeps are logged."
SD §4.4, SYSTEM_DESIGN.md:902: "config: {domain_min_interval_s: 2, drop_fields: [author], keyword_gate: true}"
SD §3.2, SYSTEM_DESIGN.md:203: "config                  jsonb NOT NULL DEFAULT '{}',   -- adapter-specific: selectors, params, product, degraded_until"
```

**Why it matters.** The knob is per-SOURCE but the state it controls is per-DOMAIN. Seven NPCI sources (SD:750-813) share www.npci.org.in and four RBI sources share two rbi.org.in hosts; three Reddit sources share www.reddit.com each asking for 2 s. With a per-domain timestamp, whichever source runs first wins, so the effective spacing is nondeterministic and untestable — yet BP:383 makes 'spacing' a Phase 0 unit test. And the 2 s Reddit value directly contradicts the NFR-4 floor, so an implementer reading the blueprint first ships 5 s and an implementer reading §4.2 ships 2 s.

**Corrected claim (act on this, not the title).** BP §0.2 NFR-4 (BLUEPRINT.md:42) states an unconditional "≥ 5 s between requests to the same domain", contradicting the 2 s Reddit spacing specified four times in SYSTEM_DESIGN (§4.2:569, §4.3:668, §4.4:902/913/924). Precedence resolves the design question — system design wins, so 2 s for Reddit is intended — making this an editorial fix to NFR-4, which should read "≥ 5 s by default; per-source overrides recorded in config/sources.yaml, never below 2 s". The claim's further assertion that per-source configuration makes spacing nondeterministic or untestable is wrong: sources.yaml sets "defaults: domain_min_interval_s: 5" (SYSTEM_DESIGN.md:678) and only the three Reddit sources override it, all to the same 2 s, so no two sources sharing a host disagree. No "domains:" map is needed; at most §4.2 could add that a host's effective interval is the max over its sources.

**Recommendation.** Make the interval a property of the domain, not the source: a `domains:` map in sources.yaml (or a dict in settings) of host → min interval, default 5 s, with `www.reddit.com: 2`. Amend NFR-4 to '≥5 s by default; per-domain overrides never below 2 s' so the Reddit value is legal. PoliteClient keys both the timestamp and the interval by host.

### F008 · PoliteClient writes the DB (breaker, robots_allowed, fetch_runs), which invariant 1 forbids and §13.3 gives it no session for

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

**Corrected claim (act on this, not the title).** SYSTEM_DESIGN is internally inconsistent about who persists fetch state. §2.3 (SYSTEM_DESIGN.md:112) says PoliteClient "writes `fetch_runs`", and §4.2 (:568, :572) puts the `sources.robots_allowed` mirror and the `sources.config.degraded_until` breaker write under the PoliteClient heading — but §4.1 (:562) assigns the `fetch_runs` update to the driver, and BLUEPRINT invariant 2 (BLUEPRINT.md:563) says DB writes are the driver's ("never ... write to the DB directly (the driver does)"). Fix is editorial: reword §2.3 and §4.2 so PoliteClient computes/raises (`RobotsDisallowed`, `FetchError`, consecutive-failure count) and `fetch/driver.py` persists through `db/repo/*`. Two caveats to the original claim: this violates no stated invariant (invariant 1 bans SQL outside `db/repo`, not DB access by non-adapter components; invariant 2's DB ban is scoped to adapters), and the skip-on-degraded behaviour is not missing — §2.3 states "skip for 6 h"; only the place that checks `degraded_until > now()` is unspecified, and naming the driver's run entry point as that place is a worthwhile clarification.

**Recommendation.** Keep PoliteClient stateless and DB-free: it raises `RobotsDisallowed`/`FetchError` and exposes a per-domain robots verdict. `fetch/driver.py` owns all persistence through `db/repo/sources.py` and `db/repo/fetch_runs`: it counts consecutive failures from the last 5 `fetch_runs` rows, writes `config.degraded_until`, mirrors `robots_allowed`, and — state this explicitly — skips any source whose `degraded_until > now()` at the top of the run. Fix §4.2 and §2.3 to say 'the driver persists', not 'PoliteClient writes'.

### F009 · Sources specified in §4.3 are missing from the §4.4 YAML, and `sources sync` vs `discover-newsrooms` ownership is undefined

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

**Corrected claim (act on this, not the title).** The §4.4 YAML (SYSTEM_DESIGN.md:672-922) omits two things §4.3 says belong in it: the `npci_netc` source (:618, `enabled: false` in v1) and the `newsroom_*` `enabled: false` placeholders (:644), while the YAML header claims to list "every source the system knows about" (:674). Neither forces guessing — §4.3:618 supplies NETC's URL/product/applies_to (VERIFY-marked like every NPCI URL), and newsroom keys derive from the §4.5 watchlist with URLs found by `discover-newsrooms` — and NETC is disabled in v1, so v1 behavior is unaffected. Fix: add the `npci_netc` block to §4.4 mirroring `npci_bbps`. Separately, BP:435 "enable found feeds" does not say where `discover-newsrooms` writes (sources.yaml, `sources` rows, or `companies.newsroom_feed_url`, which exists at SD:386); one clarifying sentence resolves it. The claimed risk that sync deletes or disables discovered rows is not a real ambiguity: :674 specifies upsert semantics, which do not delete.

**Recommendation.** Add `npci_netc` (enabled: false) to §4.4 with the URL §4.3 already gives, and drop the 'placeholders in YAML' sentence for newsrooms — instead define `discover-newsrooms` as writing `companies.newsroom_feed_url` (the column already exists, SD:386) and have sync derive `newsroom_<key>` sources from watchlist rows that have one. Then state sync's semantics explicitly: upsert by key, never delete, and treat `enabled` as YAML-owned except for newsroom-derived rows.

### F010 · entity_types puts Local Area Banks (and payments/small-finance banks) under SCB, so 'All Scheduled Commercial Banks' expands to entities that are not scheduled

**Pushback** · **PARTIAL** · SD §4.6 vs SD §4.7 vs SD §3.2 entity_types · found by the *config-adapters* reader

**Evidence**

```
SD §4.6, SYSTEM_DESIGN.md:962-965: "  - {code: PAYMENTS_BANK,   regulator: RBI,  label: \"Payments Banks\", …, parent_code: SCB}\n  - {code: SFB,             regulator: RBI,  label: \"Small Finance Banks\", …, parent_code: SCB}\n  - {code: RRB,             regulator: RBI,  label: \"Regional Rural Banks\", …, parent_code: SCB}\n  - {code: LAB,             regulator: RBI,  label: \"Local Area Banks\", aliases: [\"local area banks\", \"labs\"], parent_code: SCB}"
SD §4.7, SYSTEM_DESIGN.md:1019: "`SCB` in an RBI addressee block implies `PAYMENTS_BANK, SFB, RRB, LAB` unless the block says `(excluding …)`"
SD §3.2, SYSTEM_DESIGN.md:351: "  parent_code text REFERENCES entity_types(code)"
```

**Why it matters.** `parent_code` is not a display hierarchy here — §4.7 turns it into a semantic implication that drives both the API filter and the §11.2 accuracy metric. Local Area Banks are licensed under a separate 1996 scheme and are not in the Second Schedule, so every RBI circular addressed 'To all Scheduled Commercial Banks' would be reported as applying to LABs; a Payments Bank operator filtering the feed by PAYMENTS_BANK gets circulars addressed only to commercial banks. Because the addressee blocks these codes come from are the highest-confidence signal in the whole extraction (rules confidence 0.90, §5.3-6), a wrong edge here degrades a field with a ≥90 % target. The self-FK also has no cycle guard, so one bad future row turns the recursive expansion into an infinite loop.

**Corrected claim (act on this, not the title).** `config/entity_types.yaml` (SD §4.6, SYSTEM_DESIGN.md:965) gives `LAB` (Local Area Banks) `parent_code: SCB`, but LABs are licensed under RBI's separate 1996 LAB scheme and are classified by RBI as non-scheduled commercial banks. Because §4.7 (:1019) turns `parent_code` into a semantic implication — "`SCB` … implies `PAYMENTS_BANK, SFB, RRB, LAB`" — used by the query-time `applies_to` filter (§7, :1451) and by §6.4 company_response linking (`regulated_as ∩ dst.applies_to(expanded)`, :1360), a query for `applies_to=LAB` will return every circular addressed to scheduled commercial banks. Fix: drop `parent_code: SCB` from the LAB row. The other three edges (PAYMENTS_BANK, SFB, RRB) are correct as written — RBI's own SCB aggregate includes all three — and need no change. Impact is confined to the query-time filter: stored and rendered `applies_to` keeps the code as written (`SCB`), so no digest or API detail payload mislabels anything, and the §11.2 exact-set metric expands parents on both the gold label and the prediction, so it is unaffected. A loader check that `parent_code`/`regulated_as` codes resolve and that the parent graph is acyclic is a reasonable cheap addition to config_loader.py (BLUEPRINT.md:213), but no hang is currently reachable from the documented config.

**Recommendation.** Reserve `parent_code` for true subset relations. Drop `parent_code: SCB` from LAB (and re-check PAYMENTS_BANK/SFB against the actual addressee wording RBI uses — RBI itself writes 'All Scheduled Commercial Banks (including Small Finance Banks, Payments Banks and RRBs; excluding …)', which is evidence the inclusion is stated, not implied). Add a loader check that the parent graph is acyclic and that every `parent_code`/`regulated_as` code resolves, so config_loader fails fast instead of the API hanging.

### F011 · sources.yaml `defaults:` block maps to no column, and the User-Agent is defined in three inconsistent places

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

**Corrected claim (act on this, not the title).** The `defaults:` block in the §4.4 `config/sources.yaml` sample (SYSTEM_DESIGN.md:676-679) is under-specified, not contradictory. Two of its three keys duplicate values that §4.2 (SYSTEM_DESIGN.md:566-567) already assigns to `PoliteClient`: `user_agent` (built from settings, with CONTACT_EMAIL supplied by BLUEPRINT.md:504) and `request_timeout_s: 30` (hardcoded in the httpx client). The third, `domain_min_interval_s`, does have a home — §4.2 reads it as `config.domain_min_interval_s` and the Reddit entries (SYSTEM_DESIGN.md:902, 913, 924) already override it inside `sources.config` jsonb — but the doc never says the loader merges `defaults:` into each source's `config`, so `config_loader.py` (BLUEPRINT.md:213) has no stated rule for the block and a strict Pydantic model would reject or silently drop it. Fix: in §4.4, drop `user_agent` and `request_timeout_s` (PoliteClient/settings own them per §4.2) and state that `domain_min_interval_s` is merged into each source's `config` unless overridden. Doc edit, no ADR needed.

**Recommendation.** Delete the `defaults:` block from config/sources.yaml. PoliteClient owns UA and timeouts, built once from settings: `USER_AGENT = f"regthreads/0.1 (+{settings.repo_url}; contact: {settings.contact_email})"`, with CONTACT_EMAIL required (no default) in settings.py. Keep only per-source overrides, and only ones that live in `sources.config` jsonb. Record the decision in docs/adr/.

### F012 · Digest renders e.sentiment / e.is_rumour / e.subreddit; no such columns exist and §5.8 forbids persisting them

**Contradiction** · **PARTIAL** · SD §8.1 vs SD §3.2 and SD §5.8 · found by the *ddl* reader

**Evidence**

```
SYSTEM_DESIGN.md:1585 — `{% for e in community[:5] %}- r/{{ e.subreddit }} · [{{ e.title }}]({{ e.url }}) · sentiment {{ e.sentiment }}{% if e.is_rumour %} · rumour{% endif %}`
SYSTEM_DESIGN.md:1345 — `Output schema: `{summary (≤2 sentences), references_out[], mentions_issuers[], mentions_companies[], topics[] (payments|lending|other), relevance_score, sentiment (negative|neutral|positive), is_rumour (bool)}`. … Community items also get `sentiment` and `is_rumour` shown in the digest label. Nothing else from the article is persisted.`
SYSTEM_DESIGN.md:264-318 (`CREATE TABLE events`) contains no `sentiment`, `is_rumour` or `subreddit` column; the nearest catch-all is `  extraction_meta           jsonb NOT NULL DEFAULT '{}',   -- per-field {source: rule|llm|manual, confidence, evidence}` (SYSTEM_DESIGN.md:311), whose documented shape is per-field provenance, not extracted values.
```

**Why it matters.** The Phase 4 Definition of Done is 'the daily digest ships', and the Chatter block is part of the template. The template will raise/render blanks unless the implementer invents a home. The two obvious homes give different results: stuffing them into `extraction_meta` violates its documented per-field-provenance shape (and §5.6's merge writes `extraction_meta[field] = {source, confidence, alt}` for every field, so a bare `sentiment` key is inconsistent), while adding columns contradicts 'Nothing else from the article is persisted'. `subreddit` has no source at all — `events.issuer` for a community source is the publication/subreddit name per §4.3, but that is never stated.

**Corrected claim (act on this, not the title).** SD §3.2's `events` DDL (SYSTEM_DESIGN.md:270-321) has no home for the two fields §5.8 says community items carry into the digest. §5.8 (SYSTEM_DESIGN.md:1345) puts `sentiment` and `is_rumour` in the light-extraction output schema and states they are "shown in the digest label", and §8.1's Chatter block (SYSTEM_DESIGN.md:1585) renders both — but no column, view, API field or join is specified for either. These two sections agree with each other; the DDL is simply silent, so this is a missing-column omission, not a contradiction, and §5.8's "Nothing else from the article is persisted" scopes to fields outside its schema rather than forbidding these two. Separately, the template's `{{ e.subreddit }}` has no source at all: §4.4 sets `issuer: Reddit` for all three reddit sources (SD:895, :906, :917), with the subreddit in `sources.name` (`r/IndiaInvestments`), which already carries the `r/` prefix. Fix: add `sentiment text` and `is_rumour boolean` (both nullable) to `events` in 0001_initial, note in §5.8 that these are persisted, and change the template to render the source name without a second `r/` prefix — e.g. `{{ e.source_name }}` rather than `r/{{ e.issuer }}`.

**Recommendation.** Add two nullable columns to `events` in 0001_initial: `sentiment text` and `is_rumour boolean`, note in §5.8 that these two are the exception to 'nothing else is persisted', and change the template to `r/{{ e.issuer }}` (or add `subreddit` to `sources.config` and join). Pick one and write it in both §3 and §8.1.

### F013 · §11.4 requires a thread_reviews table with confirmed_at; §3 defines no such table

**Contradiction** · **PARTIAL** · BP §11.4 vs SD §3.2 · found by the *ddl* reader

**Evidence**

```
BLUEPRINT.md:366 — `Success: ≥ 1 such thread per month, each manually confirmed correct (a `confirmed_at` column in a small `thread_reviews` table written via the UI).`
SYSTEM_DESIGN.md:186-525 (§3.2) defines exactly 21 tables; `\dt` after executing the block verbatim returns: alerts, companies, digests, entity_types, event_companies, event_embeddings, event_links, events, fetch_runs, gold_items, llm_batches, llm_calls, pending_references, pipeline_state, raw_documents, reference_aliases, reviews, sources, thread_members, thread_merges, threads — no `thread_reviews`.
SYSTEM_DESIGN.md:437 — the only review table is `CREATE TABLE reviews (` with columns `event_id`, `field`, `old_value`, `new_value`, `reviewer`, `created_at` — event-scoped, no thread_id, no confirmed_at.
```

**Why it matters.** The Phase 5 exit criterion (`regthreads threads backtest`, the primary success metric for the whole linking design) cannot be recorded. `reviews` is event-scoped and has no boolean/timestamp confirmation semantics, so it cannot substitute. The implementer either invents a table shape off-spec in Phase 5 or writes a second migration, breaking the §12 Phase 0 rule that 0001_initial is §3 verbatim.

**Corrected claim (act on this, not the title).** BLUEPRINT §11.4 (BLUEPRINT.md:366) parenthetically names "a `confirmed_at` column in a small `thread_reviews` table written via the UI", but no such table exists in SYSTEM_DESIGN §3.2 (which SYSTEM_DESIGN.md:155 declares exhaustive: "`0001_initial` creates exactly what follows", 21 tables), and §7 provides no thread-scoped review endpoint or UI surface — only `POST /api/v1/events/{id}/review` (SYSTEM_DESIGN.md:1513-1521) writing the event-scoped `reviews` table (SYSTEM_DESIGN.md:510, not :437). This is an editorial dangler, not a blocking contradiction: the Phase 5 task list and DoD (BLUEPRINT.md:453, 455) require only that `threads backtest` report >= 1 cross-regulator thread per month via CLI, with no persistence requirement, so nothing in the roadmap is blocked, and adding a table in Phase 5 would not violate the "0001_initial = §3 verbatim" rule (BLUEPRINT.md:381), which constrains only the initial migration. Under the stated precedence (SYSTEM_DESIGN wins on design) the correct fix is the cheaper one: strike the parenthetical from BLUEPRINT §11.4, or replace it with a note that the manual confirmation is recorded outside the schema. Defining `thread_reviews` in §3.2 plus a §7 endpoint is only warranted if persisting the confirmation is actually wanted, and then the minimum shape is `(thread_id uuid PRIMARY KEY REFERENCES threads(id) ON DELETE CASCADE, confirmed_at timestamptz NOT NULL DEFAULT now(), reviewer text NOT NULL)` — the claimed verdict/notes/created_at columns are not asked for anywhere.

**Recommendation.** Add to §3.2 and 0001_initial: `CREATE TABLE thread_reviews (thread_id uuid PRIMARY KEY REFERENCES threads(id) ON DELETE CASCADE, confirmed_at timestamptz, reviewer text NOT NULL, verdict text NOT NULL, notes text, created_at timestamptz NOT NULL DEFAULT now());` and add the write path to the §7 contract (there is currently no endpoint for it either).

### F014 · §7 ThreadDetail returns effective_date_history, but §3 threads stores only the current value

**Contradiction** · **PARTIAL** · SD §7 vs SD §3.2 · found by the *ddl* reader

**Evidence**

```
SYSTEM_DESIGN.md:1488 — `  effective_date_history: [{date, set_by_event_id, set_at}]`
SYSTEM_DESIGN.md:255-256 — `  current_effective_date                  date,` / `  current_effective_date_source_event_id  uuid,`
SYSTEM_DESIGN.md:1412-1414 (§6.6 recompute) — `    current_effective_date = effective_date of the latest-published member with role ∈ {root, amendment, extension}` … `    current_effective_date_source_event_id accordingly` — an overwrite of the two scalar columns, with no history row written.
```

**Why it matters.** §6.6 recompute is a destructive UPDATE of two columns; the previous (date, source_event, set_at) triple is gone. The API promises a list. An implementer will either silently return a one-element list (losing the single most interesting fact about a RegThreads thread — that a deadline moved, which §6.7 lists as the headline scenario) or reconstruct it on the fly from member `effective_date`s, which gives a different answer than what §6.6 actually chose (the reconstruction has no way to know which members were role ∈ {root, amendment, extension} at each point in time).

**Corrected claim (act on this, not the title).** SYSTEM_DESIGN §7 (line 1488) lists `effective_date_history: [{date, set_by_event_id, set_at}]` in ThreadDetail, but no section says how it is produced: §3.2 (249-267) stores only `current_effective_date` and `current_effective_date_source_event_id`, and §6.6 recompute (1415-1417) overwrites both. This is a gap, not a contradiction, and it does not need a new table — the history is a pure function of the current member set, since `thread_members.role` (418) is stored per member and §6.6's selection rule is stateless. Fix with one line in §7: derive it at read time by folding the §6.6 rule over fact members ordered by (published_at, id), emitting {date, set_by_event_id, set_at: thread_members.added_at} whenever the value changes; the fold's last entry equals the stored `current_effective_date` by construction. Dropping the field from ThreadDetail is the acceptable alternative. A `thread_effective_dates` append table is the wrong fix: §6.6:1420's `threads rebuild` recomputes threads from scratch and §13.4 invariant 8 requires idempotence, so such a table would duplicate or contradict rows on every rebuild.

**Recommendation.** Either add `CREATE TABLE thread_effective_dates (thread_id uuid REFERENCES threads(id) ON DELETE CASCADE, effective_date date, set_by_event_id uuid REFERENCES events(id), set_at timestamptz NOT NULL DEFAULT now(), PRIMARY KEY (thread_id, set_at));` appended by §6.6 recompute when the value changes, or drop `effective_date_history` from the §7 ThreadDetail contract. The first is preferable — it is the evidence for the product's core claim.

### F015 · Phase 0 Definition of Done requires a Vertex AI credential and Model Garden enablement the implementer does not have

**Blocked on owner** · **PARTIAL** · BP §12 Phase 0 DoD and Appendix A V16 vs CLAUDE.md:17 · found by the *invariants* reader

**Evidence**

```
BP:389 "Definition of Done: `docker compose up` → /health 200; `regthreads sources probe --all` completes; fixtures exist for RBI (RSS or index)," and BP:390 "SEBI, ≥ 2 NPCI pages; `regthreads llm probe` passes (validated JSON, cost resolved); every VERIFY row in Appendix A has a recorded outcome." -- BP:605 "V16 | Vertex AI: Claude Haiku 4.5 enabled in the project's Model Garden and served in `VERTEXAI_LOCATION`; service account has Vertex AI User; quota (RPM) sufficient for `LLM_BACKFILL_RPM` ... | GCP console → Vertex AI → Model Garden / Quotas" -- CLAUDE.md:17 "Do not start a phase before the previous Definition of Done is met." -- BP:504 "CONTACT_EMAIL=you@example.com        # embedded in User-Agent per robots etiquette" -- SD:677 "  user_agent: \"regthreads/0.1 (+https://github.com/OWNER/regthreads; contact: CONTACT_EMAIL)\""
```

**Why it matters.** Nothing in Phase 0 can be closed without the owner: the GCP project id, region, a service-account JSON at ./secrets/gcp-sa.json with Vertex AI User, and Model Garden enablement for the chosen model (V16 is resolvable only in a console the implementer cannot reach). Because §12 is strictly sequential and CLAUDE.md forbids starting Phase 1 early, the entire project stalls, not just the LLM slice. Separately, NFR-4 requires a descriptive User-Agent with a real contact address and SD:677 ships the literal placeholders OWNER and CONTACT_EMAIL; running `sources probe --all` before those are replaced sends a fake contact address to every regulator, which is exactly what the politeness requirement forbids.

**Corrected claim (act on this, not the title).** Phase 0's last task (BP:387-388) and the `llm probe` clause of its DoD (BP:389-390, mirrored at CLAUDE.md:81) cannot be ticked until the owner performs the GCP-console steps the blueprint itself already assigns to them at BP:474-476 (SA key at ./secrets/gcp-sa.json with Vertex AI User, Vertex AI API enabled, model enabled in Model Garden, project id + serving region), and V16 (BP:605) is resolvable only from that console. That is a documented owner setup step and a VERIFY row, not a document defect. The only genuine editorial residue is that neither §12 nor CLAUDE.md:19 says the remaining Phase 0 work and non-LLM Phase 1 work may proceed while that one clause is pending, although SD:1335 already limits the gate to "before any extraction code is written against it"; BLUEPRINT wins on sequencing, so CLAUDE.md's blanket "do not start a phase before the previous DoD is met" is what should be softened. The User-Agent half of the claim is wrong: SD:567 builds the UA from settings ("contact: <email from settings>"), and BP:504 is `.env.example`, which BP:476 tells the owner to fill before any probe runs; at most SD:677's literal OWNER/CONTACT_EMAIL tokens should be annotated as interpolated from settings. Note this duplicates docs/spec-findings.md F12.

**Recommendation.** Split Phase 0 DoD into 0a (repo, compose, DDL, settings, PoliteClient, sources probe, fixtures, source-notes) and 0b (llm probe), and allow Phase 1 to start on 0a alone since Phase 1 is rules-only and touches no LLM code. Collect from the owner before any probe runs: CONTACT_EMAIL and the real GitHub owner/repo for the User-Agent, API_KEY, and then VERTEXAI_PROJECT, VERTEXAI_LOCATION, LLM_MODEL plus the SA JSON for 0b.

### F016 · V8 (BSE Terms of Use) is a legal decision the probe cannot make, and probing first is the act the check is meant to authorize

**Blocked on owner** · **PARTIAL** · BP Appendix A V8 and §12 Phase 0 vs BP §13.4-11, SD §4.3 BSE, BP A-4 · found by the *invariants* reader

**Evidence**

```
BP:571 (§13.4-11) "11. **VERIFY markers are resolved by the probe, not by assumption.** A URL, selector or field name marked VERIFY is not hardcoded until `probe` has recorded a PASS in `docs/source-notes.md`." -- BP:600 "| V8 | BSE Terms of Use permit this use; endpoint URL/params; JSON field names; attachment base URL | read terms; probe one scrip |" -- BP:386 "- [ ] Read BSE Terms of Use; decide `bse_announcements.enabled` (A-4); record in docs/source-notes.md" -- BP:60 "ASSUMPTION [A-4]: The BSE announcements JSON endpoint is unofficial. ... Its Terms of Use are checked in Phase 0 (VERIFY) and the adapter is disabled if they forbid this use." -- SD:943 "bse_scrip_code: \"VERIFY\"" (groww) and SD:944 "bse_scrip_code: \"VERIFY\"" (pinelabs) -- BP:601 "| V9 | Watchlist scrip codes (all), especially Groww and Pine Labs | bseindia.com company pages |"
```

**Why it matters.** V8 bundles a legal judgment with a mechanical probe and orders them the wrong way round: "read terms; probe one scrip" means the probe cannot be the resolver, and hitting an unofficial endpoint to verify it is permitted is the conduct in question. Phase 0 DoD requires every Appendix A row to have a recorded outcome, so the implementer either records an unauthorized legal opinion or blocks. V9 and V15 (RBI holiday list) have the same shape: manual website lookups with no `sources probe` path, and Groww/Pine Labs may not be listed at all, in which case no probe result exists to record.

**Corrected claim (act on this, not the title).** V8 is already handled as an owner decision, not a probe task: BP:386 makes the Terms-of-Use reading a standalone Phase 0 checklist item, BP:600's method column orders "read terms" before "probe one scrip", SD:639 gives the conditional outcome (`enabled: false` if disallowed), and docs/source-notes.md:8 already admits UNKNOWN/BLOCKED as recorded outcomes, so nothing blocks and §13.4-11 needs no amendment. The one real defect is narrower: the sample config/sources.yaml block for `bse_announcements` (SD:815-836) omits `enabled:`, and the DDL default is `enabled ... DEFAULT true` (SD:202), so the source ships enabled — unlike every other unverified source in that file (SD:812, :879, :890) — and the Phase 0 DoD's `sources probe --all` would hit api.bseindia.com before the Terms of Use are read. Fix: add `enabled: false` to the bse_announcements block, and optionally tighten V8's method column to "read terms; probe one scrip only if permitted".

**Recommendation.** Split V8 into V8a (owner reads BSE's Terms of Use and records ALLOWED or DISALLOWED with a date and quote in docs/source-notes.md — an owner task, not a probe task) and V8b (endpoint params and field names, probed only after V8a is ALLOWED). Amend §13.4-11 to permit a recorded outcome of BLOCKED-ON-OWNER for rows whose verification method is a human reading. Default bse_announcements.enabled to false in sources.yaml so the sequential path is safe, and let V9 record NOT_LISTED for Groww/Pine Labs rather than a scrip code.

### F017 · `llm probe` cannot satisfy invariant 7: budget.check() needs a price the probe exists to discover

**Contradiction** · **PARTIAL** · SD §5.6 (budget, resolve_cost, Model probe) vs BP §13.4-7, CLAUDE.md:34, BP §12 Phase 0 DoD, Appendix A V12 · found by the *invariants* reader

**Evidence**

```
CLAUDE.md:34 "7. Every LLM call passes `budget.check()`, is logged in `llm_calls`, and goes through LiteLLM in `extract/llm/client.py`" -- SD:1321 "Before each call: `est = (len(input)/4 × price_in + max_out × price_out) / 1e6` using LiteLLM's price map for the model (or the overrides); if `spent + est > cap` → raise `BudgetExhausted`" -- SD:1236 "if neither exists, the call is recorded with `cost_source='none'` and **`extract-llm` stops** with a `budget` alert \"no pricing for model\" — a budget cannot be enforced blind." -- SD:1335 "**Model probe (`regthreads llm probe [--model X]`).** Sends one small structured request (a 200-word fixture circular) and prints: provider, model actually used, structured mode (native/prompt), whether the payload validated, cost source (litellm/override/none)" -- BP:604 "V12 | LiteLLM: ... price-map coverage for the chosen model | `regthreads llm probe`" -- BP:390 "`regthreads llm probe` passes (validated JSON, cost resolved)"
```

**Why it matters.** The probe is the prescribed way to learn whether LiteLLM has a price for the model, but budget.check() cannot compute `est` without that price, and the specified response to a missing price is to stop. The very first LLM call in the project is therefore either blocked by its own budget gate or has to bypass it, which is an invariant-7 break requiring an ADR before Phase 0 can finish. §5.6 also never says whether the probe writes an llm_calls row, although llm_calls.purpose lists 'probe' (SD:461), nor which budget a probe with unknown cost is charged against. Phase 0 DoD demands "cost resolved", which is unachievable for a model absent from LiteLLM's map until LLM_PRICE_* overrides are filled in, which in turn requires a successful probe.

**Corrected claim (act on this, not the title).** SD §5.6's "Model probe" paragraph (SYSTEM_DESIGN.md:1335) does not say whether `regthreads llm probe` calls `budget.check()` or writes an `llm_calls` row, even though `llm_calls.purpose` (SYSTEM_DESIGN.md:465) lists 'probe' and BP §13.4-7 (BLUEPRINT.md:568) says no call path may bypass either. CLAUDE.md:36 has already been amended to answer "not budgeted, no `llm_calls` row, see decision.md", but decision.md contains no such entry and CLAUDE.md loses to SYSTEM_DESIGN on design questions — so the answer is currently recorded only in the weakest document. Fix: one sentence in §5.6 stating what the probe does with the budget and the `llm_calls` row (writing a row with purpose='probe' matches the existing DDL and costs nothing), plus a matching line in BP §13.4-7 and a decision.md entry. The rest of the claim is wrong: a missing price does not block the probe (SD:1236 records the call with cost_source='none' and stops only `extract-llm`), Phase 0 DoD "cost resolved" is reachable via the LLM_PRICE_* override path documented at BLUEPRINT.md:521, and no ADR-level invariant break exists.

**Recommendation.** Carve a named exemption into §13.4-7: probe calls skip budget.check() but are capped by construction (max_tokens <= 256, one call per invocation) and are still written to llm_calls with cost_source='none'. Make budget.check() raise a distinct `NoPriceForModel` that only extract-llm and thread-summary treat as fatal. Restate Phase 0 DoD as "probe returns validated JSON and reports its cost source; if cost_source='none', LLM_PRICE_INPUT_PER_MTOK/LLM_PRICE_OUTPUT_PER_MTOK are filled from the provider's published price and the probe re-run until cost_source='override'".

### F018 · robots.txt is fatal per source but is in no VERIFY row, and Reddit is the likeliest casualty

**Runtime risk** · **PARTIAL** · SD §4.2 and §4.4 reddit sources vs BP Appendix A (no robots row), BP NFR-4 · found by the *invariants* reader

**Evidence**

```
SD:568 "- robots.txt: fetched once per domain per 24 h (`urllib.robotparser`), cached in memory and mirrored to `sources.robots_allowed`. Disallowed URL → raise `RobotsDisallowed`, source marked `degraded`, alert." -- BP:42 "NFR-4 | **Politeness and legality.** robots.txt honored per domain" -- SD:917 "    url: \"https://www.reddit.com/r/developersindia/search.rss?q=UPI+OR+RBI+OR+NPCI+OR+fintech&restrict_sr=on&sort=new&t=week\"   # VERIFY" -- SD:668 "- UA required (Reddit blocks default UAs); ≥ 2 s spacing; cadence 60 min." -- BP:594 to BP:607 Appendix A rows V1-V16 contain no robots.txt item
```

**Why it matters.** Whether a source is usable at all is decided by robots.txt, and that fact is checked nowhere in Phase 0: the probe verifies URLs, selectors and field names, so `sources probe --all` can report PASS on a feed that PoliteClient will refuse to fetch one line later. reddit.com's robots.txt has been near-total disallow for non-partner agents since 2024 and explicitly disallows /search paths, which would take out all three reddit_* sources permanently at first run and leave a degraded source raising circuit_open alerts forever; api.bseindia.com and npci.org.in are unknowns with the same exposure. Nothing in the design distinguishes "disallowed, disable permanently" from "transient failure, retry in 6 h".

**Corrected claim (act on this, not the title).** SD §4.2 (SD:568) says a robots.txt disallow leaves the source "marked `degraded`" but names no field, and the only degraded mechanism in the design is the time-boxed `sources.config.degraded_until` (SD:203, SD:572) whose `circuit_open` state re-alerts every 24 h (SD:1599). A permanently disallowed source therefore has no defined resting state and will most likely be implemented as a 6 h retry loop that alerts forever. Fix in SYSTEM_DESIGN §4.2: give `RobotsDisallowed` a distinct non-time-boxed state (e.g. `robots_allowed=false` suppresses fetches and health alerts until the next 24 h robots re-fetch flips it) rather than reusing the breaker timer. Separately, and editorially, BP Appendix A has no row asking for the robots verdict per source path to be written into docs/source-notes.md — worth adding, but low-stakes: the probe already fetches through PoliteClient (SD:112), which enforces robots, so a disallowed URL fails at probe time rather than passing, and the Phase 0 probe has in fact already recorded robots outcomes for both BSE hosts (source-notes.md:171-174, :268) with no V-row prompting it. Reddit's robots.txt posture is an unverified external fact that V11 already routes to the probe, so it is not a document defect and should not be asserted in the docs before the probe resolves it.

**Recommendation.** Add V17 to Appendix A: fetch and record robots.txt for rbi.org.in, website.rbi.org.in, rbidocs.rbi.org.in, sebi.gov.in, npci.org.in, api.bseindia.com, www.bseindia.com, reddit.com and every editorial domain, with the allow/deny verdict for the exact path each source uses, written into docs/source-notes.md. Have `sources probe` do this first and mark the source FAIL-ROBOTS rather than PASS. Treat RobotsDisallowed as a permanent disable (set sources.enabled=false, one alert) rather than a 6-hour circuit trip.

### F019 · `llm probe` writes to docs/source-notes.md with no stated semantics, and the file does not exist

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

**Corrected claim (act on this, not the title).** SYSTEM_DESIGN.md:1335 states "Writes the result to `docs/source-notes.md`." without a write contract (append or overwrite, one keyed block per VERIFY id or free text, path resolution), and it is the only clause in either document where an application CLI mutates a repository document — mildly at odds with BLUEPRINT, which treats the file as operator-maintained (BP:307 "living document", BP:386 a human task) and has `sources probe` write only fixtures under tests/fixtures/<key>/ (BP:384-385). Fix editorially in §5.6: the probe always prints to stdout and writes the notes file only under an explicit `--write-notes`, appending a dated block under a stable `## V12` / `## V16` heading. The rest of the claim does not hold: docs/source-notes.md already exists and is committed with the Appendix A register stubbed and PASS/FAIL/UNKNOWN/BLOCKED semantics defined, so nothing must create it; BLUEPRINT §13.1 runs both probes on the host before `docker compose up -d api scheduler`, so the read-only-container write concern does not arise; and the `--write-notes` design is already implemented in src/regthreads/cli.py and both probe modules.

**Recommendation.** Specify it precisely: the probe prints its result to stdout always, and writes only when given an explicit `--write-notes [path]` (default `docs/source-notes.md` resolved from the repo root, refusing if absent), appending one dated block per VERIFY id under a stable `## V12` / `## V16` heading rather than rewriting the file. Commit an empty docs/source-notes.md with the Appendix A rows stubbed as UNKNOWN as the first Phase 0 commit.

### F020 · caps.py `has_price = model in litellm.model_cost` is False for the documented Gemini fallbacks, which per §5.6 halts extract-llm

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

**Corrected claim (act on this, not the title).** SD:1232's `has_price = model in litellm.model_cost` is a display-only probe field, not a gate: the §5.6 hard stop at SD:1236 fires only when `completion_cost()` AND the `LLM_PRICE_*` overrides both fail, and `completion_cost()` resolves Vertex-Gemini pricing after stripping the provider prefix. Switching to `vertex_ai/gemini-2.5-flash` therefore does NOT halt extract-llm and does not break the A-6 escape hatch. The actual defect is cosmetic-but-actionable: the raw dict-membership test will report "no price" for the documented Gemini fallbacks even though LiteLLM prices them fine, so `regthreads llm probe` prints a false negative and, per BLUEPRINT.md:521, sends the owner to fill `LLM_PRICE_*` overrides SD:1190 reserves for genuinely unpriced models. Fix is one line in caps.py — resolve through `litellm.get_model_info(model)` / `cost_per_token()` in a try/except instead of a dict lookup. Note also that both fallback model strings are **VERIFY**-marked (SD:1182, 1183) and Appendix A V12 (BP:604) already assigns "price-map coverage for the chosen model" to the probe, so the keying question itself is not a documentation error.

**Recommendation.** Replace the membership test with litellm's own resolver (`litellm.get_model_info(model)` / `cost_per_token(...)` inside a try/except) rather than a raw dict lookup, and have caps.py return the resolved input/output prices, not a boolean. Record in docs/source-notes.md the probe output for BOTH `LLM_MODEL` and every model named in `LLM_MODEL_LIGHT`/`LLM_FALLBACK_MODELS`, not just LLM_MODEL.

### F021 · "print every VERIFY item as PASS/FAIL/UNKNOWN" has no machine-readable VERIFY register to read from

**Ambiguity** · **PARTIAL** · BP §12 Phase 0 task 7 / §9 tests/e2e vs Appendix A · found by the *phase0* reader

**Evidence**

```
docs/BLUEPRINT.md:385: "        tests/fixtures/<key>/, print every VERIFY item as PASS/FAIL/UNKNOWN; also RSS autodiscovery helper"
docs/BLUEPRINT.md:589: "## Appendix A — VERIFY register (resolve in Phase 0; record outcomes in docs/source-notes.md)"
docs/BLUEPRINT.md:301: "│   └── e2e/                       # test_probe_live.py (opt-in, network, marks each VERIFY item pass/fail)"
docs/SYSTEM_DESIGN.md:577: "Legend: **VERIFY** = confirm with `regthreads sources probe <key>` before hardcoding"
```

**Why it matters.** The only register is a Markdown table in a doc, and six of its rows (V8, V9, V13, V14, V15, V16) are not source-URL facts at all, so a probe run over config/sources.yaml has nothing to print for them. Nor can code decide PASS for a row like V3 ("table selector, pagination params") without a declared expectation. Two implementers will diverge: one prints a per-source status line and calls it done; the other builds a verify-id registry. test_probe_live.py has the same undefined input.

**Corrected claim (act on this, not the title).** BP §12 Phase 0 task 7 over-promises in one clause: `sources probe` is told to "print every VERIFY item as PASS/FAIL/UNKNOWN", but Appendix A's own "How to verify" column shows several rows (V9, V13, V14, V15, V16, and the terms-of-use half of V8) are resolved by a browser, Docker Hub, a GCP console or a Python call, not by a source fetch, and V12/V16 belong to `llm probe`. The register is not orphaned — each row names its method, BP:12 and SD:11 allow "the linked docs" as the confirmation path, and the Phase 0 DoD is checked against recorded outcomes in docs/source-notes.md. The correct fix is editorial: narrow line 385 (and the tests/e2e comment at line 301) to "print a PASS/FAIL line for each probed source and UNKNOWN for VERIFY rows resolved manually per Appendix A's 'How to verify' column", rather than introducing a `config/verify.yaml` registry.

**Recommendation.** Add an explicit machine-readable register, e.g. `config/verify.yaml` with one entry per row {id, source_key or null, kind: http|selector|count|manual, expectation}, and have both `sources probe` and tests/e2e/test_probe_live.py iterate it, emitting UNKNOWN for kind=manual. Keep Appendix A as the human-readable mirror.

### F022 · CONTACT_EMAIL and the GitHub owner slug are baked into the User-Agent the Phase 0 probe sends to live regulator sites

**Blocked on owner** · **PARTIAL** · BP §13.2 / §0.2 NFR-4 vs SD §4.2 / §4.4 · found by the *phase0* reader

**Evidence**

```
docs/BLUEPRINT.md:504: "CONTACT_EMAIL=you@example.com        # embedded in User-Agent per robots etiquette"
docs/SYSTEM_DESIGN.md:566: "- `User-Agent: regthreads/0.1 (+https://github.com/<owner>/regthreads; contact: <email from settings>)`."
docs/SYSTEM_DESIGN.md:676: "  user_agent: \"regthreads/0.1 (+https://github.com/OWNER/regthreads; contact: CONTACT_EMAIL)\""
docs/BLUEPRINT.md:45: "| NFR-4 | **Politeness and legality.** robots.txt honored per domain; ≥ 5 s between requests to the same domain; conditional GET (ETag/Last-Modified); descriptive User-Agent with contact address"
```

**Why it matters.** `sources probe --all` is the first thing that hits rbi.org.in, sebi.gov.in, npci.org.in and reddit.com. Sending `contact: you@example.com` and a `github.com/OWNER/...` URL that resolves to nothing is exactly the non-contactable scraper NFR-4 exists to avoid, and SEBI is documented at SD:607 as returning "403 on aggressive clients". A placeholder does not crash anything, which is why it will silently ship; the cost lands later as a per-domain block that looks like an adapter bug.

**Corrected claim (act on this, not the title).** Editorial, not blocking: BP §13.1:476's "fill these before probing" list names API_KEY and the VERTEXAI_* vars but omits CONTACT_EMAIL, and BP §13.3:554's enumerated settings validators omit a check that CONTACT_EMAIL is not still the `you@example.com` placeholder from BP:504. Fix by adding CONTACT_EMAIL to the §13.1 fill list (and optionally one pydantic validator rejecting the placeholder). The UA itself is not baked in: SD §4.2:567 already specifies it is built from settings ("contact: <email from settings>"), and SD §4.4:677's literal `OWNER`/`CONTACT_EMAIL` is a template line that §4.2 governs. The GitHub slug is not a required owner input — SD leaves it as `<owner>` and NFR-4 (BP:42) asks only for a descriptive UA with a contact address — and no document supports the claimed consequence of a per-domain 403 (SD:607 attributes SEBI 403s to aggressive clients, addressed by the spacing/robots/conditional-GET rules already in §4.2).

**Recommendation.** Required inputs from the owner before the first live probe: a real CONTACT_EMAIL and the GitHub owner/repo slug (or any stable contact URL). Add a settings validator that refuses to run `sources probe` / `fetch` when CONTACT_EMAIL is still `you@example.com` or the UA still contains `OWNER`, and make the §4.4 defaults block interpolate both from settings rather than hold literal placeholders.

### F023 · Fixture location and content for the Phase 0 DoD are specified two incompatible ways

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

**Corrected claim (act on this, not the title).** BLUEPRINT §9's fixture tree (BP:289-296) lists per-issuer directories (`rbi/`, `sebi/`, `npci/`, `bse/`) while BP §12 Phase 0 task 7 (BP:384-385), SYSTEM_DESIGN §4.3's legend (SD:577) and CLAUDE.md:23 all specify one directory per source key (`rbi_notifications/`, `rbi_circular_index/`, `npci_upi/`, …). It is a BLUEPRINT-internal editorial inconsistency in a single diagram, resolved 3-to-1 in favour of `tests/fixtures/<source_key>/`. Fix: rewrite only the §9 tree, splitting the RBI and NPCI entries across their keys. §4.3's fixture bullets and the Phase 0 DoD are not in conflict: the bullets are per-adapter inventories for the Phase 1 adapters (BP:395-396), and the Phase 0 DoD governs Phase 0 scope by the documents' precedence rule (BLUEPRINT wins on scope and sequencing).

**Recommendation.** Pick one layout — tests/fixtures/<source_key>/ (it survives a source being split or renamed) — and rewrite the §9 tree and the §4.3 fixture lists to match. State in the Phase 0 DoD that only the listing/feed response is required (`tests/fixtures/<key>/listing.<ext>` + a `probe.json` with status, content-type, item count, ETag), and move the PDF/landing-page fixtures to Phase 1 with the adapters that need them.

### F024 · Phase 0 DoD requires /health 200 but no Phase 0 task builds the API app; /health and scheduler.py are Phase 1

**Contradiction** · **PARTIAL** · BP §12 Phase 0 DoD vs BP §12 Phase 1 tasks / SD §7 · found by the *phase0* reader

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

**Corrected claim (act on this, not the title).** The Phase 0 task checklist (BP:377-388) omits `api/app.py` and `scheduler.py`, but the Phase 0 Definition of Done (BP:389) and the §13.1 bootstrap (BP:483-484, `docker compose up -d api scheduler` → `open http://localhost:8000/health`) already place a working /health in Phase 0, and BLUEPRINT wins on scope/sequencing — so that part is a checklist omission, not a contradiction. The real defect is in the /health contract itself: SD:1508 returns 503 when "last tick > 60 min ago", but no pipeline tick exists until Phase 1 (BP:400), so `pipeline_state` has no row during Phase 0 and the staleness condition is undefined; implemented literally as stale, /health returns 503 and the Phase 0 DoD is unreachable. Fix: specify in SD §7 that /health returns 200 with `last_pipeline_tick: null` when no tick has been recorded, and (editorially) add app.py + a zero-job scheduler entrypoint to the Phase 0 task list.

**Recommendation.** Add an explicit Phase 0 task: "api/app.py FastAPI factory with GET /health (db ping + last_pipeline_tick from pipeline_state, null-tolerant) and a scheduler entrypoint that starts with zero jobs registered". Specify that /health returns `last_pipeline_tick: null` when pipeline_state has no row rather than 503.

### F025 · The Phase 0 probe runs the full PoliteClient, so a robots.txt denial writes degraded state and alerts before those subsystems exist

**Runtime risk** · **PARTIAL** · BP §12 Phase 0 tasks 6–7 vs SD §4.2 / §4.3 Reddit / Appendix A V11 · found by the *phase0* reader

**Evidence**

```
docs/SYSTEM_DESIGN.md:567: "- robots.txt: fetched once per domain per 24 h (`urllib.robotparser`), cached in memory and mirrored to `sources.robots_allowed`. Disallowed URL → raise `RobotsDisallowed`, source marked `degraded`, alert."
docs/SYSTEM_DESIGN.md:571: "- Circuit breaker per source: 5 consecutive failures → `sources.config.degraded_until = now + 6h`, alert `circuit_open`."
docs/SYSTEM_DESIGN.md:667: "- UA required (Reddit blocks default UAs); ≥ 2 s spacing; cadence 60 min."
docs/BLUEPRINT.md:603: "| V11 | Reddit search `.rss` parameters; UA acceptance; rate limits | probe |"
docs/BLUEPRINT.md:389: "Definition of Done: ... `regthreads sources probe --all` completes"
```

**Why it matters.** Alerting (health/alerts.py) is a Phase 5 deliverable and the alerts table has no sender until then, so a Phase 0 probe that trips RobotsDisallowed either crashes on a missing sender or writes degraded_until into sources.config — leaving the source skipped for 6 h and making a re-run of `probe --all` behave differently from the first. Reddit and bseindia are the likely deniers, and for Reddit a robots denial is a project-level answer (the whole community layer is unbuildable), not a transient probe failure — yet §4.3 offers no fallback, unlike RBI (A-3) and BSE (A-4).

**Corrected claim (act on this, not the title).** §4.2's robots bullet (SYSTEM_DESIGN.md:568) instructs a Phase 0 component — PoliteClient, BLUEPRINT.md:383, which the probe uses per BLUEPRINT.md:556 — to mark a source `degraded` and raise an alert, although health/alerts.py is a Phase 5 deliverable (BLUEPRINT.md:447) and no Phase 0 task creates db/repo/alerts.py. The fix is one clause in §4.2: PoliteClient raises `RobotsDisallowed` and exposes the per-domain verdict; persistence and alerting belong to fetch/driver.py in Phase 1 (already the substance of finding F08), and `sources probe` reports the robots verdict alongside status and item count without writing state. NOT part of the finding: a robots denial does not write `sources.config.degraded_until` (that is the separate 5-consecutive-failure breaker at :572, which one request per source cannot trip), so `probe --all` is not made non-idempotent and no source is skipped for 6 h; nothing crashes on a missing sender; and the probe as specified at BLUEPRINT.md:384-385 already only reports and saves fixtures. The Reddit half reduces to a config nit rather than a missing fallback: V11 already makes UA/rate-limit acceptance a probe-recorded VERIFY outcome and NFR-4 already makes robots binding, but the §4.4 sample (SYSTEM_DESIGN.md:893-924) ships all three reddit sources without `enabled: false`, unlike every other unverified source in that file — add it, as already recommended for bse_announcements.

**Recommendation.** Give `sources probe` a read-only mode: report robots allowed/denied, HTTP status and item count, write nothing to sources.config, raise no alerts, and never trip the breaker; persist only `sources.robots_allowed`. Add a note to §4.3 Reddit mirroring A-4: if robots.txt disallows the feeds, set the reddit sources `enabled: false` and drop the community layer.

### F026 · `llm probe` must return "validated JSON" but its schema, prompt and fixture document are all Phase 2 deliverables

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

**Corrected claim (act on this, not the title).** Underspecification, not a contradiction. BP §12 Phase 0 already scopes the probe to "client.py + caps.py minimal" (BLUEPRINT.md:387) and §13.1 calls it "one tiny structured call" (BLUEPRINT.md:481), so schemas.py remaining a Phase 2 deliverable (BLUEPRINT.md:410) conflicts with nothing — no section says the Phase 0 probe validates against ExtractionResult or EXTRACTION_SCHEMA. What is genuinely unstated is (a) which schema the Phase 0 probe validates its response against, since SD:1335 says only "whether the payload validated" and the DoD (BLUEPRINT.md:390) says only "validated JSON"; and (b) where SD:1335's "200-word fixture circular" comes from — no Phase 0 task creates it and §9's fixture tree (BLUEPRINT.md:295) names only tests/fixtures/llm/extract_response_ok.json and extract_response_invalid.json, which are mocked responses, not a probe input. Editorial fix: add to BLUEPRINT.md:387 that the probe validates against a deliberately minimal throwaway schema (e.g. {summary: str, effective_date: str|null}) whose only job is to exercise json_schema mode, and name the input fixture (e.g. tests/fixtures/llm/probe_circular.txt) in §9's tree and in SD §5.6. Drop the "move validated-against-EXTRACTION_SCHEMA to Phase 2" half of the recommendation — no such text exists to move. The claim's {vocabulary} argument is unsupported: entity_types.yaml loads in Phase 0 via BLUEPRINT.md:382. Duplicate of docs/spec-findings.md:455-465.

**Recommendation.** State in §12 Phase 0 that the probe validates against a deliberately minimal schema (e.g. `{summary: str, effective_date: str|null}`) whose only job is to exercise json_schema mode, and name the fixture explicitly (tests/fixtures/llm/probe_circular.txt). Move "validated against EXTRACTION_SCHEMA" to Phase 2, where schemas.py is built.

### F027 · `llm probe` passes is a hard Phase 0 DoD item but needs a GCP service-account JSON and Model Garden enablement

**Blocked on owner** · **PARTIAL** · BP §12 Phase 0 DoD / §13.1 vs Appendix A V16 · found by the *phase0* reader

**Evidence**

```
docs/BLUEPRINT.md:390: "SEBI, ≥ 2 NPCI pages; `regthreads llm probe` passes (validated JSON, cost resolved); every VERIFY row in Appendix A has a recorded outcome."
docs/BLUEPRINT.md:474-475: "# GCP once: create a service account with role \"Vertex AI User\", download its JSON key to ./secrets/gcp-sa.json (gitignored);\n#   enable the Vertex AI API; enable the chosen Claude model in Vertex Model Garden (or use a Gemini model); note project id + region"
docs/BLUEPRINT.md:605: "| V16 | Vertex AI: Claude Haiku 4.5 enabled in the project's Model Garden and served in `VERTEXAI_LOCATION`; service account has Vertex AI User; quota (RPM) sufficient for `LLM_BACKFILL_RPM`; batch prediction availability for the chosen model if `LLM_BATCH_BACKEND=vertex` | GCP console → Vertex AI → Model Garden / Quotas; `regthreads llm probe` |"
docs/SYSTEM_DESIGN.md:1335: "Phase 0 requires a passing probe for `LLM_MODEL` before any extraction code is written against it"
```

**Why it matters.** No placeholder exists for a service-account key. Because CLAUDE.md:17 forbids starting Phase 1 before the Phase 0 DoD is met ("Do not start a phase before the previous Definition of Done is met"), a missing GCP credential blocks the entire project, not just the LLM layer — even though nothing in Phase 1 (RBI/SEBI ingestion, rules) touches an LLM.

**Corrected claim (act on this, not the title).** The `llm probe` clause of Phase 0's DoD (BLUEPRINT.md:389-390) and Appendix A V16 (:605) are owner-gated: they cannot be ticked until the owner performs the setup the blueprint already assigns them at :474-475 — create a Vertex AI User service account, place its JSON key at ./secrets/gcp-sa.json, enable the Vertex AI API, enable the chosen model in Model Garden, and supply VERTEXAI_PROJECT plus the serving region for VERTEXAI_LOCATION. This is a documented owner setup step and a VERIFY row, not a document defect: the credential's path, mount and gitignore are fully specified (BLUEPRINT.md:177-178, :319, :528; SYSTEM_DESIGN.md:1185), so the "no placeholder exists" part of the claim is false. Nothing else is blocked: the probe is the last of Phase 0's eight tasks (:380-387), the other seven need no credential, Phase 1 (:392-400) touches no LLM, and SYSTEM_DESIGN.md:1335 already scopes the gate to "before any extraction code is written against it" — which is Phase 2 (:409). No 0a/0b DoD split or ADR is needed; the correct action is to build the credential-free Phase 0 work, ask the owner now for the SA JSON, project id, region and confirmation of which model was enabled, then run `regthreads llm probe` and record the returned model id, structured mode, cost source and price in docs/source-notes.md before hardcoding LLM_MODEL. If any doc change is made at all, it is one clarifying sentence in §12 Phase 0 saying that clause is owner-gated.

**Recommendation.** Required inputs from the owner: ./secrets/gcp-sa.json (Vertex AI User), VERTEXAI_PROJECT, VERTEXAI_LOCATION, and confirmation the model is enabled in Model Garden for that project/region. Split the Phase 0 DoD into 0a (repo, DB, config, PoliteClient, sources probe — no credential) and 0b (`llm probe`), and let Phase 1 start on 0a, since §5.6/§12 place all LLM extraction in Phase 2 anyway.

### F028 · npci_netc is specified in §4.3 but missing from config/sources.yaml

**Contradiction** · **PARTIAL** · SD §4.3 vs SD §4.4 · found by the *phase0* reader

**Evidence**

```
docs/SYSTEM_DESIGN.md:618: "| `npci_netc` | `https://www.npci.org.in/what-we-do/netc-fastag/circulars` | NETC | `NETC_MEMBER` (enabled: false in v1) |"
docs/SYSTEM_DESIGN.md:803: "  - key: npci_bbps" (last NPCI entry in the §4.4 sources list; no `npci_netc` key appears anywhere in §4.4)
docs/SYSTEM_DESIGN.md:1000: "  - {code: NETC_MEMBER,     regulator: NPCI, label: \"NETC members\",                      aliases: [\"netc members\"]}"
```

**Why it matters.** config/sources.yaml is written in Phase 0 and CLAUDE.md:18 says to implement the §N section as written. An implementer transcribing §4.3 adds npci_netc; one transcribing §4.4 does not. The NETC_MEMBER entity code exists in §4.6 either way, so nothing fails loudly — the source is just silently absent, and `probe --all` output differs between two correct-looking implementations.

**Corrected claim (act on this, not the title).** SYSTEM_DESIGN §4.4's `config/sources.yaml` block, which declares itself "Every source the system knows about" (SD:674), omits the `npci_netc` key specified in the §4.3 NPCI table (SD:618). This is inconsistent with the document's own handling of other disabled sources — npci_bbps (SD:812), editorial_moneycontrol (SD:879) and editorial_et (SD:890) all appear in §4.4 carrying `enabled: false`. The consequence is editorial, not behavioral: because §4.3 already marks npci_netc `enabled: false in v1`, no fetching, extraction or digest output changes either way; the only difference is one disabled row in the `sources` table. Fix as recommended — add an `npci_netc` block to §4.4 with `enabled: false` and a `# VERIFY` on the URL, matching the npci_bbps pattern — and sweep the §4.3 tables against §4.4 for any other key present in only one.

**Recommendation.** Add the npci_netc block to §4.4 with `enabled: false`, matching the §4.3 note, and check the §4.3 tables against §4.4 for any other source key that exists in only one of them.

### F029 · Phase 0 DoD requires /health 200, but §7 specifies 503 until a pipeline tick exists

**Contradiction** · **PARTIAL** · BP §12 Phase 0 DoD vs SD §7, BP §12 Phase 1 · found by the *scope-sequencing* reader

**Evidence**

```
BLUEPRINT.md:389 — "Definition of Done: `docker compose up` → /health 200"  vs  SYSTEM_DESIGN.md:1508-1509 — "Endpoint: GET /health → 200 {\"status\":\"ok\",\"db\":\"ok\",\"last_pipeline_tick\": ts} | 503 when DB unreachable or last tick > 60 min ago".  No Phase 0 task creates the API: the api app first appears at BLUEPRINT.md:399 — "api: /api/v1/events, /events/{id}, /events/{id}/text, /search (FTS only for now), pages / and /events/{id}" (Phase 1), while §9 puts /health in BLUEPRINT.md:276 — "app.py    # FastAPI factory, routers, static, templates, /health".
```

**Why it matters.** In Phase 0 nothing has ever run `pipeline tick`, so `last_pipeline_tick` is NULL or ancient and a spec-faithful /health returns 503 — the phase can never be closed. The Phase 0 task list also never says to build api/app.py or the compose `api` service's entrypoint, yet its DoD depends on both.

**Corrected claim (act on this, not the title).** §7 (SYSTEM_DESIGN.md:1508-1509) leaves `last_pipeline_tick` under-specified: the field appears nowhere else in either document (no owning table, no writer), and the 503 rule covers only "last tick > 60 min ago" with no stated behavior when no tick has ever run. Since `pipeline tick` first ships in Phase 1 (BLUEPRINT.md:400), a literal implementation can return 503 at Phase 0 and block the DoD at BLUEPRINT.md:389. Fix: amend §7 so a NULL `last_pipeline_tick` still returns 200 with `"last_pipeline_tick": null` (503 only for DB unreachable, or an existing tick older than 60 min), and name where the timestamp is stored. The claim's second half is wrong: the compose `api` service IS a Phase 0 task (BLUEPRINT.md:379), §9 already places /health in api/app.py (BLUEPRINT.md:276), and §13.1 bootstrap brings the api container up and opens /health (BLUEPRINT.md:483-484) — only the app.py factory is missing as an explicit Phase 0 line item, at most a one-word addition to BLUEPRINT.md:379.

**Recommendation.** Add an explicit Phase 0 task "api/app.py factory + /health + compose api service", and amend §7: `last_pipeline_tick` NULL ⇒ still 200 with `"last_pipeline_tick": null` (503 only for DB unreachable, or a tick that exists and is older than 60 min).

### F030 · Phase 0 cannot be closed without GCP credentials + Model Garden enablement, and strict gating blocks Phase 1

**Blocked on owner** · **PARTIAL** · BP §12 Phase 0 DoD, Appendix A V12/V16, SD §5.6, CLAUDE.md working agreement · found by the *scope-sequencing* reader

**Evidence**

```
BLUEPRINT.md:390 — "`regthreads llm probe` passes (validated JSON, cost resolved); every VERIFY row in Appendix A has a recorded outcome."  BLUEPRINT.md:605 — "V16 | Vertex AI: Claude Haiku 4.5 enabled in the project's Model Garden and served in `VERTEXAI_LOCATION`; service account has Vertex AI User; quota (RPM) sufficient…"  SYSTEM_DESIGN.md:1335 — "Phase 0 requires a passing probe for `LLM_MODEL` before any extraction code is written against it".  CLAUDE.md:17 — "Implement phases in §12 order (Phase 0 → 5…). Do not start a phase before the previous Definition of Done is met."
```

**Why it matters.** The probe needs a service-account JSON, VERTEXAI_PROJECT, a region where the model is served and a Model Garden enablement — none of which an implementer can produce. Read strictly, Phases 1–2 (adapters, parsing, rules — none of which touch the LLM) are blocked behind a credential, even though no LLM code is needed until Phase 2 (BLUEPRINT.md:410).

**Corrected claim (act on this, not the title).** One clause of the Phase 0 DoD — "`regthreads llm probe` passes (validated JSON, cost resolved)" (BLUEPRINT.md:389-390, mirrored in CLAUDE.md's Current phase line) — is owner-gated: it depends on the four GCP-console actions the blueprint already assigns to the owner at BP:474-475, a blank VERTEXAI_PROJECT (BP:529) and a VERIFY-marked region (BP:530), so Appendix A V16 (BP:605) and the model-facts half of V12 (BP:604) cannot be resolved until the owner supplies the service-account JSON, project id, serving region and confirmation of which model is enabled in Model Garden. That is a documented owner setup step plus two VERIFY rows, not a document defect. Phases 1-2 are NOT blocked: SYSTEM_DESIGN.md:1335 already scopes the gate to "before any extraction code is written against it" (i.e. against LLM_MODEL), and BP:372 makes each phase independently runnable, so all Phase 1 work (adapters, parsing, rules, FTS API, scheduler) proceeds. The claim also misstates that no LLM code is needed until Phase 2 — BP:387 puts a minimal extract/llm/client.py + caps.py in Phase 0, and those are credential-independent to write. The recommendation's substance is already in place: source-notes.md:28/:32 record V12 as PARTIAL and V16 as pending-credentials, and docs/spec-findings.md F12 (:263-282) registers this same item, also as PARTIAL. The only residual fix worth making is editorial: reword BP:389-390 so the probe clause reads as gating Phase 2's LLM extraction rather than as a blanket Phase 0 gate, matching SD:1335. Correct action now: build everything else and ask the owner for the SA JSON, […]

**Recommendation.** Split the Phase 0 DoD: 0a (repo, compose, DDL, config sync, PoliteClient, `sources probe --all`, source VERIFY rows) gates Phase 1; 0b (`llm probe` passing, V12/V16 recorded) gates Phase 2 only. Record V12/V16 as UNKNOWN-pending-credential in docs/source-notes.md meanwhile.

### F031 · Probing live sources needs a real contact address and repo URL; two conflicting User-Agent definitions

**Blocked on owner** · **PARTIAL** · BP §0.2 NFR-4, §13.2 vs SD §4.2, §4.4 · found by the *scope-sequencing* reader

**Evidence**

```
BLUEPRINT.md:42 — "descriptive User-Agent with contact address"; BLUEPRINT.md:504 — "CONTACT_EMAIL=you@example.com        # embedded in User-Agent per robots etiquette".  SYSTEM_DESIGN.md:567 — "`User-Agent: regthreads/0.1 (+https://github.com/<owner>/regthreads; contact: <email from settings>)`"  vs  SYSTEM_DESIGN.md:677 — "user_agent: \"regthreads/0.1 (+https://github.com/OWNER/regthreads; contact: CONTACT_EMAIL)\"" under `config/sources.yaml` `defaults:`.
```

**Why it matters.** Phase 0 runs `sources probe --all` against RBI/SEBI/NPCI/Reddit — SEBI is documented as 403-ing aggressive clients (SD:606) and Reddit blocks default UAs (SD:668). Probing with the literal placeholder violates NFR-4 and risks a block on the exact sources the phase must fixture. Separately, the UA exists in two places (built in PoliteClient from settings vs a `defaults.user_agent` YAML key) with no stated precedence, so two implementers will build two mechanisms.

**Corrected claim (act on this, not the title).** CONTACT_EMAIL is a genuine owner-supplied input gating Phase 0's `sources probe --all` and the RBI/SEBI/NPCI fixtures (BP §0.2 NFR-4, §12 DoD at BLUEPRINT.md:389) — but it is already tracked as blocked-on-owner at CLAUDE.md:97-99, and a placeholder in §13.2's `.env.example` is correct practice, not a doc defect. There is no conflicting User-Agent definition: SYSTEM_DESIGN.md:567 and :677 carry the same template, and §4.2 already states the precedence the claim says is missing — it takes the contact email from settings while taking `domain_min_interval_s` from the YAML config in the adjacent bullet, and invariant §13.4-2 makes PoliteClient the sole issuer of requests. No §4.2 rewrite, no `REPO_URL` setting and no deletion of `defaults.user_agent` is warranted; the only residue is the unfilled `<owner>`/`OWNER` repo-URL placeholder, a one-word fill that blocks nothing.

**Recommendation.** Owner supplies CONTACT_EMAIL and the repo URL before the first probe. Make settings the single source of the UA (PoliteClient composes it from CONTACT_EMAIL + a `REPO_URL` setting) and delete `defaults.user_agent` from config/sources.yaml, or make the YAML value a template interpolated from settings — state which in §4.2.

### F032 · The CLI surface differs across §9, §13.1, §11.2/§11.3, §12 and CLAUDE.md

**Ambiguity** · **PARTIAL** · BP §9 cli.py vs §13.1, §11.2, §11.3, §12 Phase 2, CLAUDE.md commands · found by the *scope-sequencing* reader

**Evidence**

```
BLUEPRINT.md:193-195 enumerates the whole CLI — "Typer app: sources {sync,probe,discover-newsrooms}, llm probe, fetch, parse, extract {rules,llm,batch-submit,batch-poll}, embed, link {run,resolve-pending,report-missing}, threads {run,rebuild,backtest,split}, digest, health, eval {run,label,import}, backfill, pipeline tick, serve, scheduler".  Missing from it but required elsewhere: BLUEPRINT.md:478 — "uv run regthreads db upgrade    # alembic upgrade head" (also BLUEPRINT.md:381 and CLAUDE.md:45); BLUEPRINT.md:362 — "`regthreads eval freshness --days 30`" (also BLUEPRINT.md:453).  And a flag that §11.2 does not define: BLUEPRINT.md:345 — "### 11.2 Metrics (`regthreads eval run [--stage rules|llm|final]`)" vs BLUEPRINT.md:411 — "run gold-30 with each (`eval run --stage llm --model …`)".
```

**Why it matters.** §9 is the file-level contract an implementer builds cli.py from; a Phase 0 DoD command (`db upgrade`) and a Phase 5 DoD command (`eval freshness`) are absent from it, and `eval run --model` appears only in a Phase 2 task. Building from §9 alone yields a CLI that cannot execute §13.1's own bootstrap sequence.

**Corrected claim (act on this, not the title).** BLUEPRINT §9's cli.py tree comment (lines 193-195) enumerates the Typer command set but omits two subcommands that BLUEPRINT's own DoDs require: `db upgrade` (Phase 0 task at :381, §13.1 bootstrap at :478, CLAUDE.md:47) and `eval freshness` (§11.3 at :360, Phase 5 task at :453) — the latter contradicting §9's explicit `eval {run,label,import}`. Fix: add `db {upgrade,downgrade}` and `freshness` to the §9 eval group. The `eval run --model` part is not a defect: §9 lists no flags for any command, so a flag introduced at :411 and grounded in SYSTEM_DESIGN.md:1335 is not an omission from §9.

**Recommendation.** Make §9's cli.py line the single enumeration and add `db {upgrade,downgrade}`, `eval freshness`, and the `--model` override on `eval run`. Regenerate CLAUDE.md's command list from it.

### F033 · Invariant §13.4-7 ("no provider SDK imports") is unenforceable by the dependency list — litellm itself installs openai and boto3

**Pushback** · **PARTIAL** · BP §13.4 item 7:568 vs §1.1:129-131 · found by the *stack-deps* reader

**Evidence**

```
BLUEPRINT.md:568 — `7. **Every LLM call is budgeted, logged and provider-agnostic.** No call path may bypass `budget.check()` and `llm_calls` insertion, and nothing outside `extract/llm/client.py`, `caps.py` and the optional batch backends may import `litellm` or any provider SDK.`
BLUEPRINT.md:129-131 —
```
  "litellm>=1.70",            # VERIFY latest stable; …
  "google-auth>=2.30",        # Vertex AI credentials for LiteLLM's vertex_ai route
  "google-cloud-aiplatform>=1.70",   # VERIFY: …
```
Retrieved litellm 1.101.0 base requires_dist (non-extra): `openai<3.0.0,>=2.20.0`, `boto3<2.0,>=1.43.1`, `tiktoken`, `tokenizers`, `aiohttp`.
BLUEPRINT.md:142 — `dev = ["pytest>=8", "pytest-cov", "ruff", "mypy", "pip-audit", "types-PyYAML", "types-python-dateutil"]`
```

**Why it matters.** The invariant is stated as an absolute but nothing in the stack enforces it: installing litellm puts `openai`, `boto3` and (via google-cloud-aiplatform) `vertexai` on the import path of every module in the app, and `google-cloud-aiplatform`/`google-auth` are *direct* dependencies, so `import vertexai` anywhere in `src/regthreads/` type-checks, lints and runs clean. The invariant will silently rot the first time someone reaches for a provider type in `extract/rules/` or the CLI.

**Corrected claim (act on this, not the title).** §13.4-7 does not contradict §1.1 — the dependency list was never the enforcement mechanism, and `google-cloud-aiplatform` is VERIFY-marked ("drop if not needed", BP:131, V12 at BP:604), so it is not a settled defect. The accurate, narrower point: §13.4 names a mechanical check for only two of its eleven invariants (item 5 "a test asserts this", item 8 "tested in test_pipeline_end_to_end.py"); item 7's module allow-list (`extract/llm/client.py`, `caps.py`, batch backends) is stated in prose in three places (BP:568, SD:1176, CLAUDE.md:24/36) with nothing to catch a violation, even though `ruff` already runs in CI (BP:98, BP:309, CLAUDE.md:25) and BP:172 already assigns pyproject the "ruff/mypy/pytest config". The sound fix is the recommended `[tool.ruff.lint.flake8-tidy-imports.banned-api]` block banning `litellm`, `vertexai`, `google.cloud.aiplatform`, `anthropic`, `openai`, with a `per-file-ignores` exemption for `src/regthreads/extract/llm/*` — added to §1.1 or §9 as pyproject content, not presented as resolving a contradiction.

**Recommendation.** Make the invariant mechanical rather than aspirational: add a ruff `flake8-tidy-imports` rule in pyproject —
```toml
[tool.ruff.lint.flake8-tidy-imports.banned-api]
"litellm".msg = "§13.4-7: only extract/llm/* may import litellm"
"vertexai".msg = "§13.4-7: provider SDK"
"google.cloud.aiplatform".msg = "§13.4-7: provider SDK"
"anthropic".msg = "§13.4-7: provider SDK"
"openai".msg = "§13.4-7: provider SDK"
```
with a `[tool.ruff.lint.per-file-ignores]` exemption for `src/regthreads/extract/llm/*`. `uv run ruff check .` (CLAUDE.md:23) then actually enforces the invariant.

### F034 · Phase 0 DoD needs `docker compose up` green, but the compose file bind-mounts a service-account key that does not exist yet

**Blocked on owner** · **PARTIAL** · BP §9:178, §13.1:474-483, §12 Phase 0 DoD:390 · found by the *stack-deps* reader

**Evidence**

```
BLUEPRINT.md:178 — `├── docker-compose.yml             # services: postgres (pgvector image), api, scheduler; volumes: pgdata, ./data:/app/data, ./secrets/gcp-sa.json:/run/secrets/gcp-sa.json:ro`
BLUEPRINT.md:474 — `# GCP once: create a service account with role "Vertex AI User", download its JSON key to ./secrets/gcp-sa.json (gitignored);`
BLUEPRINT.md:473 — `mkdir -p src/regthreads config alembic/versions tests/{unit,integration,e2e,fixtures,gold} scripts docs/adr data/raw` — note `secrets/` is not among the directories created.
BLUEPRINT.md:483 — `docker compose up -d api scheduler`
BLUEPRINT.md:390 — `Definition of Done: `docker compose up` → /health 200; `regthreads sources probe --all` completes; …`
BLUEPRINT.md:527 — `GOOGLE_APPLICATION_CREDENTIALS=/run/secrets/gcp-sa.json   # docker-compose mounts ./secrets/gcp-sa.json here read-only`
```

**Why it matters.** A bind mount whose source path does not exist is not ignored: Docker either errors the container out or materialises an empty *directory* at `/run/secrets/gcp-sa.json`, which is worse because LiteLLM then fails later with an opaque credentials error instead of at startup. §13.1 sequences `docker compose up -d api scheduler` and the Phase 0 DoD requires `/health` 200 — both before the owner has supplied the key. The `api` container does not need Vertex credentials to serve `/health` at all, so the whole Phase 0 skeleton is gated on a secret it does not use.

**Corrected claim (act on this, not the title).** BLUEPRINT §9:178 is stale: it describes the compose volume as a single-file bind mount `./secrets/gcp-sa.json:/run/secrets/gcp-sa.json:ro`, while the shipped docker-compose.yml correctly mounts the directory (`./secrets:/run/secrets:ro`) on both `api` and `scheduler`, with a tracked `secrets/README.md` keeping the directory present in a fresh checkout. Fix the §9 line to match (and optionally add `secrets` to the `mkdir -p` at §13.1:473). This is a one-line documentation correction, not a blocker: §13.1 already orders key creation (474) before every `docker compose up` (477, 483), `llm probe` runs on the host via `uv run`, Phase 0's `/health` 200 is already verified working, and the owner-supplied Vertex credentials are already tracked as a known human-gated VERIFY item (Appendix A V12/V16, CLAUDE.md:101).

**Recommendation.** Ask the owner for the service-account JSON (and VERTEXAI_PROJECT / VERTEXAI_LOCATION / LLM_MODEL) before the Phase 0 `llm probe` task. Until then, put the mount only on the `scheduler` service (the one that runs extraction) and make it optional, e.g. `${GCP_SA_PATH:-./secrets/.placeholder}:/run/secrets/gcp-sa.json:ro`, add `mkdir -p secrets` to §13.1:473, and move `uv run regthreads llm probe` after `docker compose up -d api scheduler` so the DoD's `/health` 200 does not depend on a credential.

### F035 · §1.1 dev extras name the wrong stubs: types-python-dateutil for a non-dependency, nothing for dateparser or markdown

**Ambiguity** · **PARTIAL** · BP §1.1:142 vs §1.1:120-137 · found by the *stack-deps* reader

**Evidence**

```
BLUEPRINT.md:142 — `dev = ["pytest>=8", "pytest-cov", "ruff", "mypy", "pip-audit", "types-PyYAML", "types-python-dateutil"]`
`python-dateutil` is not in §1.1 at all; the date dependency declared is BLUEPRINT.md:128 — `  "dateparser>=1.2",`
Inspected the current wheel of each §1.1 runtime dependency for a `py.typed` marker on 2026-09-19:
— ships py.typed (no ignore needed): sqlalchemy 2.0.54, litellm 1.101.0, trafilatura 2.2.0, fastembed 0.8.0, beautifulsoup4 4.15.0, pgvector 0.5.0, typer 0.27.2, httpx 0.28.1, tenacity 9.1.4, structlog 26.1.0.
— NO py.typed: feedparser 6.0.14, apscheduler 3.11.3, pytesseract 0.3.13, langdetect 1.0.9, dateparser 1.4.3, markdown 3.10.3, and feedgen 1.0.0 (sdist-only — `files: ['sdist']`, last release 2023-12-25).
Stub packages on PyPI (HTTP status from pypi.org/pypi/<name>/json): `types-dateparser` 200 (1.4.3.20260907), `types-Markdown` 200 (3.10.2.20260712), `types-PyYAML` 200, `types-python-dateutil` 200, `types-feedparser` 404, `types-APScheduler` 404, `types-pytesseract` 404, `types-langdetect` 404, `types-feedgen` 404, `types-beautifulsoup4` 200 but obsolete (bs4 4.15.0 ships its own `bs4/py.typed`).
```

**Why it matters.** The dev extras look like a considered stub list but are not: they pin a stub for a package the project does not depend on and omit the two packages that actually have stubs. §9:172 says pyproject carries the mypy config but never states the strictness, so the first `uv run mypy src` under any `strict`/`disallow_untyped_defs` setting dumps `error: Library stubs not installed` / `Skipping analyzing … module is installed, but missing library stubs` for five imports at once, and the implementer's likely reflex — a blanket `ignore_missing_imports = true` — silently disables the checking that the gate exists for.

**Corrected claim (act on this, not the title).** BLUEPRINT.md:142's dev extras name `types-python-dateutil`, a stub for a transitive-only dependency that no source file imports, and omit `types-Markdown` for `markdown` (BLUEPRINT.md:136), which SYSTEM_DESIGN.md:1593 requires for digest rendering and which ships no py.typed. Because `markdown` is also absent from pyproject.toml's `[[tool.mypy.overrides]]` list, the first digest module to `import markdown` will fail the `uv run mypy src` gate in CLAUDE.md:25. Fix: in BLUEPRINT.md:142 swap `types-python-dateutil` for `types-Markdown`. The rest of the original finding does not hold — python-dateutil is an installed transitive dependency (`dateutil-stubs/` is in the venv), `dateparser` is already handled by an existing per-module override rather than a missing stub, pymupdf 1.28.2 ships py.typed, and no blanket `ignore_missing_imports = true` ever materialized: pyproject.toml already sets `disallow_untyped_defs` with a narrow override list, and `mypy src` currently reports `Success: no issues found in 25 source files`. The only live mypy hygiene issue is the opposite of the one claimed — mypy already reports eight of the existing overrides as unused sections.

**Recommendation.** Replace the dev list with `dev = ["pytest>=8", "pytest-cov", "ruff", "mypy", "pip-audit", "types-PyYAML", "types-dateparser", "types-Markdown"]` (drop types-python-dateutil; do NOT add types-beautifulsoup4, it would shadow bs4's own py.typed). Then in pyproject narrow the escape hatch to exactly the five that have no stubs:
```toml
[[tool.mypy.overrides]]
module = ["feedparser", "apscheduler.*", "pytesseract", "langdetect", "feedgen.*"]
ignore_missing_imports = true
```
and state the intended strictness (`strict = true` with those overrides is achievable on this stack).

### F036 · §1.1's "drop if not needed" for google-cloud-aiplatform is wrong for the Claude-on-Vertex path, and dropping it also removes `requests`

**Contradiction** · **PARTIAL** · BP §1.1:131 vs litellm 1.101.0 source (V12) · found by the *stack-deps* reader

**Evidence**

```
BLUEPRINT.md:131 — `  "google-cloud-aiplatform>=1.70",   # VERIFY: some LiteLLM versions import google.cloud.aiplatform for vertex_ai; drop if not needed`
BLUEPRINT.md:87 (§1 table) — `first target **Claude Haiku 4.5 on Google Vertex AI** (`vertex_ai/claude-haiku-4-5@…` …)`
litellm 1.101.0 wheel, `litellm/llms/vertex_ai/vertex_ai_partner_models/main.py`, inside `completion()`:
```
111         try:
112             import vertexai
...
122                 message=f"""vertexai import failed please run `pip install -U "google-cloud-aiplatform>=1.38"`. Got error: {e}""",
...
125         if not (hasattr(vertexai, "preview") or hasattr(vertexai.preview, "language_models")):
```
(`PartnerModelPrefixes.CLAUDE_PREFIX = "claude"` at main.py:35 routes `vertex_ai/claude-*` through this handler.)
litellm 1.101.0 `litellm/llms/vertex_ai/vertex_llm_base.py:368-374`:
```
368     def refresh_auth(self, credentials: _VertexCredentialsObject) -> None:
369         try:
370             from google.auth.transport.requests import (
371                 Request,
372             )
373         except ImportError:
374             raise ImportError(GOOGLE_IMPORT_ERROR_MESSAGE)
```
Retrieved google-auth 2.58.0 requires_dist: `requests<3.0.0,>=2.30.0; extra == "requests"` — `requests` is an EXTRA, not a base dependency.
Retrieved litellm 1.101.0 base requires_dist: `fastuuid, httpx, openai, python-dotenv, tiktoken, importlib-metadata, tokenizers, click, jinja2, aiohttp, pydantic, pydantic-settings, jsonschema, boto3` — no `requests`, no `google-auth`, no `google-cloud-aiplatform`.
Retrieved google-api-core […]
```

**Why it matters.** An implementer who follows the comment and drops google-cloud-aiplatform gets a `regthreads llm probe` that fails twice over: `import vertexai` raises VertexAIError on the very first Claude-on-Vertex completion, and `requests` disappears from the environment (it only arrives transitively via google-api-core, pulled by google-cloud-aiplatform), so `refresh_auth` raises ImportError on token refresh. Both failures look like credential problems and will burn a day of Phase 0.

**Corrected claim (act on this, not the title).** Not a contradiction — it is an open VERIFY (Appendix A V12) whose answer is now available. Fact, reproduced against the installed litellm 1.101.0: `vertex_ai/claude-*` routes through VertexAIPartnerModels.completion, which does `import vertexai` before any auth, so google-cloud-aiplatform is required whenever LLM_MODEL starts with `vertex_ai/claude-`. The correct action is to close the V12 row in docs/source-notes.md with that result and tighten the BLUEPRINT.md:131 comment from "drop if not needed" to "required for vertex_ai/claude-*; droppable only on the gemini path". The second half of the finding is wrong: dropping google-cloud-aiplatform does NOT remove `requests` — fastembed and tiktoken both declare it as a base dependency, and the project venv has requests 2.34.2 installed with google-cloud-aiplatform absent. No `google-auth[requests]` change is needed.

**Recommendation.** Change the §1.1 comment to state the fact: google-cloud-aiplatform is REQUIRED while `LLM_MODEL` starts with `vertex_ai/claude-`; it may only be dropped if the model is `vertex_ai/gemini-*`. In either case declare `"google-auth[requests]>=2.30"` (not bare `google-auth`) so `requests` is a first-class dependency rather than an accident of the Google SDK tree. Record both facts against V12 in docs/source-notes.md.

---

## Phase 1

### F037 · `GET /events?q=` switches to RRF ranking but still returns a date-ordered cursor

**Contradiction** · **CONFIRMED** · SD §7 (events) vs SD §7 (pagination preamble, search) · found by the *api-digest-ops* reader

**Evidence**

```
SYSTEM_DESIGN.md:1457 — "q: free text (hybrid search; when present, results are ranked by RRF instead of date)"
SYSTEM_DESIGN.md:1440 — "Cursor pagination on `(published_at DESC, id DESC)`: responses carry `next_cursor` (opaque base64 of `published_at|id`)"
SYSTEM_DESIGN.md:1494 — "Response 200: items: [{event: EventSummary, score, matched: fts|vector|both}]"
```

**Why it matters.** A `published_at|id` cursor cannot paginate an RRF ranking — the next page's boundary is a score, not a date, and RRF scores are not monotonic in published_at. The events endpoint's contract (`next_cursor`) is therefore undefined exactly when `q` is present, and the endpoint also has no place to return `score`/`matched`. An implementer will either emit a cursor that silently returns wrong pages or ignore `q`+`cursor` combinations differently from a colleague.

**Recommendation.** Drop RRF from `/events` — make `q` on `/events` a plain FTS filter that preserves date ordering and the date cursor — and keep hybrid ranking only on `/search`, which is already limit-based (`limit` default 20, max 100) with no cursor. If RRF on `/events` is wanted, specify an offset-based `page` parameter for the `q` case and say `next_cursor` is null.

### F038 · Parse retry counter and parse_error live in two different places (raw_documents columns vs events.extraction_meta)

**Contradiction** · **CONFIRMED** · SD §2.5 vs SD §3.2 · found by the *ddl* reader

**Evidence**

```
SYSTEM_DESIGN.md:146 — `- A parse failure marks `raw_documents.text_method='none'` with `parse_error` in `extraction_meta`; the event stays `pending` and is retried at most 3 times (counter in `extraction_meta.parse_attempts`), then `failed` + alert.`
SYSTEM_DESIGN.md:242-243 — `  parse_error        text,` / `  parse_attempts     int NOT NULL DEFAULT 0`
SYSTEM_DESIGN.md:247 — `CREATE INDEX raw_documents_pending_idx ON raw_documents (id) WHERE text IS NULL AND parse_attempts < 3;`
```

**Why it matters.** `extraction_meta` is a column on `events`, not on `raw_documents`, and parse operates on `raw_documents` (§2.2: input = ``raw_documents` with `text IS NULL``). If the implementer follows §2.5 and increments a jsonb key on `events`, the §3 index predicate `parse_attempts < 3` never becomes false, so `raw_documents_pending_idx` retries the same unparseable document forever and `raw_documents.parse_attempts`/`parse_error` stay dead columns. If they follow §3, the §8.2 alert rule (``pending` events older than 6 h with parse attempts exhausted`) has to join events→raw_documents, which §2.5's wording hides. Two implementers build two different retry loops.

**Recommendation.** SYSTEM_DESIGN wins on design: the counter and error text are `raw_documents.parse_attempts` / `raw_documents.parse_error`, incremented in `parse/runner.py`; delete the `extraction_meta.parse_attempts` / `extraction_meta` wording from §2.5 and record the fix in docs/adr/.

### F039 · §5.2 rule 5 (phased) is unreachable: it requires ≥2 matches of rules that already stopped the search

**Contradiction** · **CONFIRMED** · SD §5.2 preamble vs SD §5.2 rule 5 · found by the *extraction-rules* reader

**Evidence**

```
SYSTEM_DESIGN.md:1133 `Search order is top-down; the first match sets the provisional value.`
SYSTEM_DESIGN.md:1141 `| 5 | ≥ 2 distinct dates matched by rules 2–3, or phrase `in a phased manner` / `phase I` | phased | earliest date; all in `effective_dates[]` with `scope` = surrounding 80 chars | 0.60 |`
SYSTEM_DESIGN.md:1138 `| 2 | `(with effect from\|w\.e\.f\.?\|effective from\|effective\|shall (come\|be) into (force\|effect) (on\|from\|with effect from)\|applicable from) <DATE>` | explicit | DATE | 0.90 |`
```

**Why it matters.** Under strict top-down first-match, any document with two `w.e.f.` dates matches rule 2 on the first one and never reaches rule 5, so `effective_date_kind='phased'` is only ever produced by the literal phrases "in a phased manner"/"phase I" — and even then rule 2 fires first if any of those phased clauses uses "with effect from". Phased rollouts (the tokenisation and card-on-file circulars, most NPCI go-live schedules) are exactly the class this system exists to track, and they will all be recorded as a single `explicit` date at confidence 0.90 — which also beats the LLM in the §5.6 merge (`rules if conf_rules ≥ 0.85`), so the LLM cannot correct it either. `effective_dates[]` stays empty and the §11.2 `effective_date_kind` ≥85% target absorbs the error.

**Recommendation.** Make the pass two-phase instead of first-match: collect *all* rule 1–4 matches with their spans, then classify — ≥2 distinct dates from rules 2–3 (or a phased phrase) → `phased` (earliest date, every match in `effective_dates[]`), otherwise the highest-priority single match wins with its stated confidence. Keep 0.60 for the phased verdict so the LLM can still override it.

### F040 · Cursor ORDER BY is (published_at DESC, id DESC) but the index is (published_at DESC, id ASC)

**Contradiction** · **PARTIAL** · SD §7 vs SD §3.2 / §3.3 · found by the *api-digest-ops* reader

**Evidence**

```
SYSTEM_DESIGN.md:1440 — "Cursor pagination on `(published_at DESC, id DESC)`: responses carry `next_cursor` (opaque base64 of `published_at|id`); pass as `?cursor=`."
SYSTEM_DESIGN.md:325 — "CREATE INDEX events_published_idx        ON events (published_at DESC, id);          -- cursor pagination"
SYSTEM_DESIGN.md:532 — "`events` by `(published_at DESC, id)` for lists — cursor pagination uses this composite index"
```

**Why it matters.** A btree on (published_at DESC, id ASC) can be read forward or backward, giving (published_at DESC, id ASC) or (published_at ASC, id DESC). It cannot produce (published_at DESC, id DESC) as an ordered index scan, so the keyset query `WHERE (published_at, id) < (:p,:i) ORDER BY published_at DESC, id DESC` falls back to a sort of the whole filtered set. The implementer writes the DDL from §3 verbatim (Phase 0, "Alembic 0001_initial = §3 verbatim") and then the §7 pagination it is supposed to serve does not use it — silently, since it still returns correct rows.

**Corrected claim (act on this, not the title).** SYSTEM_DESIGN §7 (line 1440) specifies cursor ordering `(published_at DESC, id DESC)` while §3.2 (line 325) and §3.3 (line 532) both define and describe the supporting index as `(published_at DESC, id)` — id ASC. Since BLUEPRINT §12/§13 require `0001_initial` to reproduce §3 verbatim, the shipped index will not match the ordering §7 specifies. The consequence is minor, not silent breakage: results stay correct, and on PostgreSQL 16 the index still supplies the leading `published_at DESC` ordering with an incremental sort over each published_at tie group, so §3.3's "cursor pagination uses this composite index" remains broadly true. The genuine cost is that a row-comparison keyset predicate cannot be used as a single multi-column index bound when the directions are mixed. Fix is editorial: change §3.2 to `ON events (published_at DESC, id DESC)` and update the §3.3 prose to match, keeping §7's ordering.

**Recommendation.** Make the index `ON events (published_at DESC, id DESC)` and keep §7's ordering, and fix the §3.3 prose to match. (Either direction works as long as all three agree; DESC/DESC is the one §7 already specifies.)

### F041 · Fetch cadence is specified in three places with different values (cadence_minutes, config.active_hours_ist, §2.4 table)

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

**Corrected claim (act on this, not the title).** SYSTEM_DESIGN §2.4 and §4.4 disagree on NPCI fetch cadence only: §2.4:132 puts all `npci_*` at "every 60 min 08:00–22:00", while §4.4 sets npci_upi 60 (:756), npci_rupay 120 (:769) and npci_imps/nach/aeps/bbps 180 (:779/:789/:799/:809). Every other source's §2.4 active-window cadence equals its YAML `cadence_minutes` (rbi 30, sebi 30, bse 20, newsroom 120, editorial/reddit 60), so the table column is the active-window cadence plus an off-hours rule. Separately, that off-hours rule has no representation in the `sources` schema or the YAML for RBI/SEBI/NPCI — BSE alone carries `config.active_hours_ist`/`active_days` (:836-837), which agree with §2.4:133 rather than conflicting. `cadence_minutes` is not dead: §8.2 (:1600) alerts on `3 × cadence`, and the scheduler's source of truth is already stated to be §2.4 (SD:122, SD:97, BLUEPRINT:274). Fix: correct the NPCI row in one direction, and add one line saying `cadence_minutes` is the active-window cadence and the staleness threshold while scheduler.py registers §2.4's jobs (giving RBI/SEBI/NPCI an off-hours key like BSE's if the split is to be machine-readable).

**Recommendation.** Make the DB the single source of truth and widen the YAML to carry the whole schedule: `cadence_minutes` plus optional `off_hours_cadence_minutes`, `active_hours_ist`, `active_days` — all in `config` except the existing column. scheduler.py builds every job from the synced `sources` rows; §2.4 becomes the documented expected OUTPUT of that, not a second specification. Fix the NPCI numbers in one direction and say which.

### F042 · The SSRF host allow-list has no entries in any config and, as specified, would block BSE attachments and RBI PDFs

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

**Corrected claim (act on this, not the title).** BLUEPRINT §10 (BLUEPRINT.md:323) ticks off an SSRF host allow-list keyed on `config.allowed_hosts`, but that key appears nowhere else in either document: no source in the §4.4 sources.yaml sample (SYSTEM_DESIGN.md:681-925) carries it, and §4.2 PoliteClient (SYSTEM_DESIGN.md:565-577) specifies `follow_redirects=True` with no host-membership or redirect check among its gates. The control is therefore checked off with no enforcement point and no configured values, and gets decided ad hoc per adapter at Phase 1/4. Fix: add `allowed_hosts` explicitly to each source's `config` in §4.4 (rbi_*: www.rbi.org.in, website.rbi.org.in, rbidocs.rbi.org.in; sebi_rss: www.sebi.gov.in; npci_*: www.npci.org.in; bse_announcements: api.bseindia.com, www.bseindia.com) and add exact-host membership on every request and every redirect hop to the §4.2 PoliteClient bullet list.

Two parts of the original claim are wrong and should be dropped. (1) The allow-list as written does NOT block BSE attachments or RBI PDFs: BLUEPRINT.md:323 says the list is derived from the source URL "+ known document hosts such as `rbidocs.rbi.org.in`", naming that exact host. It is unpopulated, not mis-scoped. (2) `sources.robots_allowed` is not a parallel defect: SYSTEM_DESIGN.md:568 already specifies a per-domain in-memory robots cache with the column as a mirror of it, which is the per-host cache the recommendation asks for.

**Recommendation.** Put `allowed_hosts` in each source's `config` in §4.4 explicitly and exhaustively (rbi_*: `www.rbi.org.in`, `website.rbi.org.in`, `rbidocs.rbi.org.in`; sebi_rss: `www.sebi.gov.in`; npci_*: `www.npci.org.in`; bse_announcements: `api.bseindia.com`, `www.bseindia.com`), and have PoliteClient enforce exact-host membership on every request and every redirect hop. Give the BSE event landing-URL template a VERIFY row alongside V8, since `events.url` is NOT NULL and the pattern is currently unspecified. Either drop `sources.robots_allowed` in favour of a per-host cache or define it as 'false if any required host disallows'.

### F043 · events.published_at is NOT NULL but ListingItem.published_at is optional and is resolved only after parsing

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

**Corrected claim (act on this, not the title).** SD §4.3's per-source `published_at` chains include a rung that the fetch stage cannot reach, and no stage is authorized to revisit the value. NPCI (SD:621) lists "PDF page-1 date" between the listing date and the path-year fallback, but `raw_documents.text` is NULL until parse (SD:98) and adapters may not parse PDFs (§13.4 invariant 2), so at insert time the driver can only choose between the listing date and the 0.3-confidence path-year/fetch-date fallback. The insert never fails — SD:281 and SD:621 both sanction the fetch-time inference, and SD:97-99 fix the pipeline shape (stub inserted at fetch, `pending`) — but `published_at` appears in no later stage's outputs: not §5.2 (effective dates only), not the §5.7 merge table, not §2.2. A row that lands on the fallback keeps `published_at_confidence=0.3` permanently, and §5.2 rules 1 and 4 derive `effective_date` from that date. Fix: state in §4.1 that the driver owns the fallback (`item.published_at or path-year date or fetch time`, confidence < 1.0 whenever it is not the source's own date), and add a rule that the rules stage MAY overwrite `published_at` while confidence < 1.0, recording provenance in `extraction_meta`. Also give RBI (SD:591) a fetch-time terminal, since its chain currently ends at a parse-dependent rung.

**Recommendation.** Keep the insert in fetch and make the fallback explicit and revisable: `published_at = item.published_at or <listing/path year date> or fetch_time`, with `published_at_confidence < 1.0` whenever it was not the source's own date, and add a rule to §5.2 that the rules stage MAY overwrite `published_at` while confidence < 1.0 (recording provenance in extraction_meta). State it in §4.1 so the driver, not each adapter, owns the fallback.

### F044 · §4.1 uses Source / RawDocument / FetchRun / EventStub / DocKind as type names that no section defines

**Ambiguity** · **PARTIAL** · SD §4.1 vs BP §9 (fetch/base.py, db/models.py) vs BP §13.4-2 · found by the *config-adapters* reader

**Evidence**

```
SD §4.1, SYSTEM_DESIGN.md:556-559: "    def list_items(self, client: PoliteClient, source: Source, run: FetchRun) -> list[ListingItem]: …\n    def resolve_document(self, client: PoliteClient, item: ListingItem) -> str: …\n    def to_event_stub(self, item: ListingItem, raw: RawDocument, source: Source) -> EventStub: …\n    def doc_kind_for(self, item: ListingItem) -> DocKind | None: …"
BP §9, BLUEPRINT.md:215: "│   │   ├── base.py                # ListingItem, EventStub, SourceAdapter protocol, registry"
BP §9, BLUEPRINT.md:200: "│   │   ├── models.py              # SQLAlchemy 2.0 mapped classes mirroring §3 (pgvector Vector(384))"
BP §13.4, BLUEPRINT.md:563: "2. **Adapters do no I/O except through `PoliteClient`** and never call the LLM, parse PDFs, or write to the DB directly (the driver does)."
```

**Why it matters.** Only `ListingItem` is specified; `EventStub` is named in the layout but its fields appear nowhere, although `to_event_stub` must satisfy every NOT NULL on `events` (title, url, issuer, source_type, published_at, content_hash, dedup_key per §5.0, is_fact_source). Passing the SQLAlchemy `Source`/`FetchRun`/`RawDocument` rows into adapters also puts live ORM objects behind the 'adapters never touch the DB' line — a lazy attribute access is a query, and after a session closes it raises `DetachedInstanceError`, which will show up as a flaky Phase 1 bug rather than a design error. `run` is additionally unused by every adapter in §4.3 once listing_hash is moved to the driver.

**Corrected claim (act on this, not the title).** SD §4.1 names `EventStub` in the `SourceAdapter` Protocol (SYSTEM_DESIGN.md:558) and BP §9 lists it in `fetch/base.py` (BLUEPRINT.md:215), but unlike `ListingItem` its fields are never specified in either document. Fix: add the `EventStub` field list to §4.1 as the fetch-time subset of the §3 `events` columns (source_id, source_type, issuer, external_id, title, url, pdf_url, published_at + confidence, doc_kind, excerpt, is_fact_source), explicitly excluding the identity fields `content_hash`/`dedup_key`, which BP §13.4-4 and SD §5.0 already assign to the driver/rules. `Source`, `RawDocument`, `FetchRun` and `DocKind` are already defined — they are the §3 tables `sources`/`raw_documents`/`fetch_runs` as mapped in `db/models.py` (BP §9:200) and the §3 `doc_kind` enum (SD:169). Nothing about passing those rows violates invariant 2, and `run` is used: §4.3 NPCI (SD:620) makes the adapter compute `listing_hash`, which lives on `fetch_runs` (SD:221).

**Recommendation.** Define `EventStub` as a Pydantic model in §4.1 with exactly the fetch-time columns of `events`, and pass adapters frozen Pydantic views (`SourceConfig` with key/issuer/url/config/retention, `RawDocRef` with url/content_hash/mime) instead of ORM rows. Drop `run` from `list_items` once the driver owns listing_hash, or say precisely what an adapter reads from it.

### F045 · The 300-char excerpt has two homes with two different definitions, and neither is constrained

**Ambiguity** · **PARTIAL** · SD §3.2 / §2.3 / §3.3 and BP §13.4-5 vs SD §4.3 · found by the *ddl* reader

**Evidence**

```
SYSTEM_DESIGN.md:234 — `  text               text,                                 -- extracted text, or ≤300-char excerpt, or NULL`
SYSTEM_DESIGN.md:301 — `  excerpt                   text,                          -- ≤300 chars, excerpt-retention sources`
SYSTEM_DESIGN.md:114 — `Retention is applied here: sources with `retention='excerpt'` keep the first 300 characters and the text is passed forward *in memory only* to extraction.`
SYSTEM_DESIGN.md:657 — `→ `trafilatura.extract` → text kept **in memory** → LLM light extraction (§5.8) → persist `title`, `url`, `excerpt` (first 300 chars of the *feed summary*), `summary` (own words)… No article body is ever written to disk or DB.`
BLUEPRINT.md:566 — `5. **Retention is enforced in `parse/runner.py` and tested.** Sources with `retention='excerpt'` never have `raw_documents.storage_path` or text longer than 300 chars; a test asserts this against fixtures of every excerpt source.`
```

**Why it matters.** Three incompatible statements: (a) §3/§2.3/invariant 5 put a 300-char slice of the *article body* in `raw_documents.text`; (b) §4.3 puts 300 chars of the *feed summary* in `events.excerpt` and says no article body reaches the DB at all; (c) §7 EventDetail (line 1469) returns `excerpt`. The copyright rationale in BLUEPRINT §10 ('editorial/community bodies never persisted (§4.3)') depends on (b) being the binding rule, so implementing (a) is a legal exposure, not just an inconsistency. The retention test in invariant 5 asserts the wrong thing if (b) is correct. Neither column carries `CHECK (char_length(...) <= 300)`, so the 300-char cap is code-only (which is consistent with invariant 5 placing enforcement in `parse/runner.py`, but means a bug ships silently).

**Corrected claim (act on this, not the title).** Within SYSTEM_DESIGN, §2.3 (line 114) and §4.3 (line 657) disagree on what the 300-char excerpt is sliced from for editorial sources: §2.3 says the first 300 characters of the parsed text, §4.3 says the first 300 chars of the *feed summary*. §4.3, as the specific adapter section, should govern; make §2.3 say "keeps a ≤300-char excerpt (see §4.3 for what each excerpt source slices)". Separately, the docs do not say whether that excerpt lands in `raw_documents.text`, `events.excerpt`, or both — worth one sentence, since only `events.excerpt` is exposed by §7. Optionally add `CHECK (char_length(excerpt) <= 300)` on `events` as cheap belt-and-braces alongside the §13.4-5 test. There is no contradiction about whether excerpt sources may persist 300 chars at all — §3.3 (line 535) and BLUEPRINT NFR-4 (line 42) both state they may, so the copyright rationale in BLUEPRINT §10 is intact and invariant 5 asserts the correct thing.

**Recommendation.** Binding rule: for `retention='excerpt'` sources, `raw_documents.text IS NULL` and `raw_documents.storage_path IS NULL`; the 300-char slice of the *feed summary* goes in `events.excerpt` only. Fix the §3 comment on `raw_documents.text`, restate invariant 5 as 'never have `storage_path` or `text`', and add `CHECK (char_length(excerpt) <= 300)` to `events` so the cap is enforced where it is cheap — a DB constraint beats a test here.

### F046 · "Own reference = first match in 600 chars" makes the departmental reference a citation, so reference_aliases is never populated

**Contradiction** · **PARTIAL** · SD §5.1 "Own vs cited references" vs SD §4.3 RBI vs SD §3.2 reference_aliases · found by the *extraction-rules* reader

**Evidence**

```
SYSTEM_DESIGN.md:1127 `**Own vs cited references.** A document's own reference is the first match within the first 600 characters of text (header region); every other match in the text is a citation → `references_out`. … Self-citations are removed.`
SYSTEM_DESIGN.md:589 `- **Reference numbers.** PDF header lines: `RBI/2025-26/28` (top-level) and `DOR.LRG.REC.18/03.10.001/2025-26` (departmental).`
SYSTEM_DESIGN.md:290 `  reference_aliases         text[] NOT NULL DEFAULT '{}',  -- departmental refs, short forms`
SYSTEM_DESIGN.md:1122 `3. RBI top-level → `RBI/{fy}/{seq}`; RBI departmental kept verbatim after step 1 (`kind='departmental'`);`
```

**Why it matters.** Every RBI circular header carries both numbers, both inside the first 600 characters. Under the stated rule the top-level number becomes `reference_number` and the departmental number — which §3.2 and §5.1 step 3 explicitly say is an *alias* of the same document — becomes an entry in `references_out`, producing a bogus self-`cites` edge or an unresolvable `pending_references` row. "Self-citations are removed" cannot save it, because self-hood is defined by the alias set that this rule just failed to build. Since RBI citations in other circulars are overwhelmingly written in the departmental form, `reference_aliases` staying empty silently kills most of §6.2 citation resolution — which is the backbone of threading.

**Corrected claim (act on this, not the title).** SD §5.1 "Own vs cited references" (SYSTEM_DESIGN.md:1127) says the document's own reference is the *first* match in the first 600 characters and every other match is a citation. An RBI circular header carries both the top-level (`RBI/2025-26/28`) and departmental (`DOR.LRG.REC.18/03.10.001/2025-26`) refs inside that region (SD:589), so the departmental ref is misclassified as a citation and lands in `references_out`. This contradicts SD:284 (`reference_aliases` = "departmental refs, short forms") and SD:358, whose `kind='departmental'` value and SD:1122 step 3's tagging become unreachable. Effect, correctly stated: `reference_aliases` is still populated with the `top_level` row required by invariant (4) (SD:536) and the NPCI `short` alias (SD:1124), but departmental aliases are never created, so each RBI circular emits one unresolvable `pending_references` row per §6.2 (SD:1370-1375) — not a self-`cites` edge — and later circulars citing the departmental form fail to resolve. The magnitude ("most of citation resolution") is unquantified by the docs. Fix: treat every match in the header region as the document's own identity — top-level → `reference_number`, all others → `reference_aliases` rows with the `kind` from §5.1 steps 3–5 — and dedupe `references_out` against the full alias set rather than `reference_number` alone.

**Recommendation.** Restate the rule as: *all* matches within the first 600 characters (or above the `To,` addressee line, whichever comes first) are the document's own identity — the top-level match becomes `reference_number`, every other one becomes a `reference_aliases` row with its `kind` from §5.1 steps 3–5; only matches after that header region are citations. Deduplicate `references_out` against the full alias set, not against `reference_number` alone.

### F047 · NPCI canonical form is not stable for citations: FY is derived from the wrong document and leading zeros are unnormalized

**Runtime risk** · **PARTIAL** · SD §5.1 step 5 / NPCI_REF vs SD §6.2 · found by the *extraction-rules* reader

**Evidence**

```
SYSTEM_DESIGN.md:1124 `5. NPCI → `NPCI/{product}/OC-{num}{suffix}/{fy}`; if `fy` unknown, derive from `published_at` (Indian FY starts 1 April) and set `kind='short'` alias `NPCI/{product}/OC-{num}{suffix}` too.`
SYSTEM_DESIGN.md:1113 `NPCI_REF = r"""\bNPCI/(?:(?P<fy1>\d{4}-\d{2})/)?(?P<product>UPI|RUPAY|IMPS|NACH|AEPS|BBPS|NETC|CTS|NFS|BHIM|\*99#)`
SYSTEM_DESIGN.md:1115 `#   NPCI/UPI/OC-95/2020-21   NPCI/UPI/OC 141A/2022-23   NPCI/2015-16/CTS/063`
SYSTEM_DESIGN.md:1370 `    T = reference_aliases[ref]                      # exact`
```

**Why it matters.** Two separate breakages. (a) FY derivation: a 2024 circular citing "OC-141A" has no FY in the cited string, so step 5 derives the FY from `published_at` — but `published_at` here is the *citing* document's date, giving `NPCI/UPI/OC-141A/2024-25` for a circular whose real key is `NPCI/UPI/OC-141A/2022-23`. §6.2's exact lookup then misses, the trigram fallback is filtered by `cited_date ±3d` which is usually absent, and the citation rots in `pending_references`. (b) Leading zeros: `NPCI/2015-16/CTS/063` yields `num='063'` → `NPCI/CTS/OC-063/2015-16`, while the same circular cited as "OC 63" yields `NPCI/CTS/OC-63/...`. No step strips or pads zeros, so one document gets two canonical keys and citation resolution misses again. Both failures are silent — they show up as an ever-growing `pending_references` table, not as an error.

**Corrected claim (act on this, not the title).** §5.1 step 5's NPCI canonicalization is underspecified in two ways that silently break citation resolution. (1) Leading zeros in `num` are never normalized: `NPCI/2015-16/CTS/063` yields `OC-063` from the header regex while the same circular's listing title ("OC 63", via `NPCI_TITLE` and the §4:622 header-missing path) yields `OC-63` — two canonical keys for one document, produced by the system's own two extraction paths. Fix: normalize `num` with `str(int(num))` in step 1 or 5, applied to own refs and citations alike. (2) Step 5 does not distinguish a document's own reference from a citation, so read literally the `published_at` FY fallback is applied to FY-less citations using the citing document's date, producing a wrong key. §4:622 shows the fallback was intended only for the own-ref, header-missing case; §5.1 should say so. The accompanying fix is larger than the claim states: emitting the short form `NPCI/{product}/OC-{num}{suffix}` into `references_out` only helps if the cited document actually carries a `kind='short'` alias, and step 5's conditional creates that alias only when the FY was unknown. The short alias must be registered unconditionally for every NPCI event — which the `reference_aliases` DDL comment at :353 already implies. Note also that the resulting rot is not fully silent: §6.2's `link report-missing` and the BLUEPRINT.md:366 backtest metric already track unresolved pending references.

**Recommendation.** Step 5: derive the FY *only* for the document's own reference (where `published_at` is the document's own date); for a citation with no FY in the string, emit the short form `NPCI/{product}/OC-{num}{suffix}` into `references_out` and let §6.2 match it against the `kind='short'` alias. Add an explicit normalization to step 1 or 5: strip leading zeros from `num` (`063` → `63`) before formatting, and note it applies to both own refs and citations so the alias table and `references_out` agree.

### F048 · RBI canonicalization drops the department segment, collapsing distinct Master Direction numbers onto one key

**Pushback** · **PARTIAL** · SD §5.1 grammar vs SD §5.1 canonicalization step 3 vs SD §3.2 · found by the *extraction-rules* reader

**Evidence**

```
SYSTEM_DESIGN.md:1094 `RBI_TOP = r"""\bRBI/(?:[A-Z]{2,5}/)?(?P<fy>\d{4}-\d{2,4})/(?P<seq>\d{1,4})\b"""`
SYSTEM_DESIGN.md:1095 `#   RBI/2025-26/28   RBI/FED/2025-26/29   RBI/2025-2026/27`
SYSTEM_DESIGN.md:1122 `3. RBI top-level → `RBI/{fy}/{seq}`; RBI departmental kept verbatim after step 1 (`kind='departmental'`); RBI press release → `RBI-PR/{fy}/{seq}`.`
SYSTEM_DESIGN.md:324 `CREATE UNIQUE INDEX events_issuer_ref_uq  ON events (issuer, reference_number) WHERE reference_number IS NOT NULL;`
```

**Why it matters.** The grammar captures the optional `[A-Z]{2,5}` department segment but step 3's output template `RBI/{fy}/{seq}` has no slot for it, so `RBI/FED/2025-26/29` canonicalizes to `RBI/2025-26/29`. RBI's Master Direction series is numbered per department and restarts at 1 (`RBI/FED/2015-16/1`, `RBI/DPSS/2015-16/1`, `RBI/DNBR/2015-16/1`), and it shares the number space with the plain circular series `RBI/2015-16/1`. Canonicalization therefore maps three or four genuinely different documents onto one key: the second one to arrive hits `events_issuer_ref_uq` and is discarded as a duplicate, and any citation to one of them resolves to whichever arrived first. The transformation is also not reversible, so `reference_number` no longer reproduces the string printed on the PDF and the §11.2 `reference_number` exact-match metric measures the wrong string.

**Corrected claim (act on this, not the title).** SD §5.1 canonicalization step 3 (SYSTEM_DESIGN.md:1122) deliberately discards the department segment in RBI_TOP — that segment is non-capturing at SYSTEM_DESIGN.md:1094, so grammar and step 3 are consistent and there is no internal contradiction; the defect is the design choice itself. Because RBI Master Directions carry a per-department top-level number in a series separate from the plain annual circular series (RBI/FED/2015-16/1, RBI/DPSS/2015-16/1, RBI/2015-16/1), collapsing them to RBI/{fy}/{seq} maps genuinely different documents onto one key. That key is the unique index at SYSTEM_DESIGN.md:324, the regulator dedup_key (§5.0 table, SYSTEM_DESIGN.md:1080-1082), and the reference_aliases PRIMARY KEY (SYSTEM_DESIGN.md:355-357), so the later document is dropped as a duplicate (SYSTEM_DESIGN.md:1086) and citations resolve to whichever arrived first. Fix: add a dept capture group to RBI_TOP and make step 3 emit RBI/{dept}/{fy}/{seq} when the segment is present and RBI/{fy}/{seq} when it is not, with tests/unit/test_refs.py covering RBI/FED/2015-16/1 vs RBI/DPSS/2015-16/1 vs RBI/2015-16/1 as three distinct keys and RBI/2025-2026/27 -> RBI/2025-26/27 as the intended collapse. Drop the §11.2 part of the claim: the gold set is labeled in canonical form (BLUEPRINT.md:336) and non-reversibility is already intended (FY collapse at :1121, SEBI /P/ insertion at :1123), so the reference_number exact-match metric is unaffected apart from updating gold values for departmental refs alongside the fix.

**Recommendation.** Make step 3 `RBI/{dept}/{fy}/{seq}` when the department segment is present and `RBI/{fy}/{seq}` when it is not — i.e. preserve what the grammar captured. Add `RBI/FED/2015-16/1` vs `RBI/DPSS/2015-16/1` vs `RBI/2015-16/1` as three distinct positive cases in `tests/unit/test_refs.py`, and add `RBI/2025-2026/27` → `RBI/2025-26/27` as the one case where collapsing IS intended.

### F049 · The default change_type 'new' has no confidence, and the §5.6 merge rule only covers 0.80 and 0.60

**Ambiguity** · **PARTIAL** · SD §5.4 vs SD §5.6 merge table vs SD §3.2 · found by the *extraction-rules* reader

**Evidence**

```
SYSTEM_DESIGN.md:1158 `Cues are checked on the title first (confidence 0.80) then the first 1,500 characters of text (0.60):`
SYSTEM_DESIGN.md:1166 `| 5 | new | otherwise. `doc_kind ∈ {master_direction, master_circular}` → `new` with supersession list handled by §6. |`
SYSTEM_DESIGN.md:1315 `| `change_type` | rules title-cue (0.80) beats LLM unless LLM conf ≥ 0.90; body-cue (0.60) loses to LLM ≥ 0.70 |`
SYSTEM_DESIGN.md:293 `  change_type_confidence    real NOT NULL DEFAULT 0,`
```

**Why it matters.** Row 5 fires on the majority of documents (no cue matched) and no confidence is attached to it. The merge table enumerates only the two cue confidences, so an implementer must invent the behaviour for the default: treating the default as 0.80 means the LLM can almost never correct a missed cue; treating it as 0.0 means any LLM verdict wins and the merge table's stated thresholds are meaningless for most events. Two competent implementers will ship opposite policies and `--stage rules` vs `--stage llm` eval numbers will not be comparable. The same gap applies to §5.4's `needs_review` rule at line 1168 ("after rules and LLM") for events the LLM never sees because of the §2.2 relevance gate.

**Corrected claim (act on this, not the title).** SD §5.4's catch-all row 5 (`new`) attaches no confidence, unlike §5.2's parallel no-match row 7 which states 0.20, and §5.6's `change_type` merge row (line 1315) has no fallback clause for the no-cue case — unlike the `effective_date*` row above it. In practice this is resolved by the DDL default (`change_type_confidence real NOT NULL DEFAULT 0`, line 288) plus line 1193 (the prompt shows the LLM the rules' values *with* their confidences), which together make "a cue-less rules default loses to any LLM verdict" the only supportable reading; no reading makes row 5 inherit the 0.80 title-cue confidence. The fix is one sentence in §5.4 — "row 5 sets change_type='new' with change_type_confidence=0 (default, not evidence)" — plus a fallback clause on the §5.6 row ("no cue → LLM wins"), not a new 0.30/0.50 threshold pair. The separate and more substantive gap: §5.4 line 1168 triggers `modifier_without_target` "after rules and LLM", but per §2.2 line 100 events with `relevance_score < 0.3` are `skipped` and never reach the LLM, and per line 148 budget-exhausted events stay `rules_done` — §5.4 should say the check runs at whichever of rules/LLM last touched the event.

**Recommendation.** State it: rule 5 sets `change_type='new'` with `change_type_confidence=0.30` (a default, not evidence), and add a merge row "default (0.30) loses to any LLM verdict with conf ≥ 0.50". Also state that the `modifier_without_target` check runs at whichever of rules/LLM was the last stage to touch the event, so LLM-skipped events still get flagged.

### F050 · dedup_key re-keying: the UNIQUE-constraint collision path is named but never specified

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

**Corrected claim (act on this, not the title).** SD §5.0 (SYSTEM_DESIGN.md:1082) under-specifies one clause of the `extract-rules` re-key path. Two problems, both editorial: (a) "links the newer raw document" is not implementable as written — `events.raw_document_id` (SD:273) is a scalar FK and §3 has no event-to-raw_document join table; in the identical-bytes case §5.0 itself describes there is only one `raw_documents` row, so the clause is vacuous; (b) SD:1086 says the second event "insert fails on `(issuer, reference_number)`", but the reference is unknown at fetch-stub time (reference_number NULL, so the partial index at SD:324 does not apply), so the collision really happens at the re-key UPDATE, not the insert. The fix is to restate §5.0 for the UPDATE path: on conflict keep the older event and discard the newer one (SD:1082 "keeps the older row" plus SD:1086 "dropped (logged as `duplicate`)" already imply this), and either drop the "links the newer raw document" clause or add an `event_raw_documents` table to §3 if that capability is actually wanted. Contrary to the original claim, neither reading breaks invariant 8: SD:562 has the fetch driver skip items whose `document_url` already appears in `raw_documents.url`, and `raw_documents` rows (with UNIQUE `content_hash`) outlive the discarded event, so nothing is re-created each tick. Replacing the re-key with a permanent URL dedup_key is a design change requiring an ADR, not a gap-filling clarification.

**Recommendation.** Do not UPDATE dedup_key in place. Keep `dedup_key` = the fetch-time URL/guid key permanently (it is the source-level identity, which is what §3.3 line 534 says it is) and let `events (issuer, reference_number)` be the only cross-path identity guard. In extract-rules, after canonicalizing the ref, SELECT the existing event by `(issuer, reference_number)`; if one exists and is older, set the newer row's `extraction_status='skipped'`, `review_reason='duplicate_of:<uuid>'`, record the alternate URL in `extraction_meta.duplicate_urls[]`, and never touch its dedup_key. That is idempotent on re-run and needs no schema change. If the "link the newer raw document" capability is actually wanted, it needs an `event_raw_documents(event_id, raw_document_id, role)` table added to §3.

### F051 · §5.0's stated duplicate-drop mechanism cannot fire: reference_number is NULL at insert time

**Contradiction** · **PARTIAL** · SD §5.0 vs SD §3.2 vs SD §2.2 / §4.1 · found by the *extraction-rules* reader

**Evidence**

```
SYSTEM_DESIGN.md:1086 `Two identical PDFs reached through different pages → one `raw_documents` row, and the second event insert fails on `(issuer, reference_number)` and is dropped (logged as `duplicate`).`
SYSTEM_DESIGN.md:324 `CREATE UNIQUE INDEX events_issuer_ref_uq  ON events (issuer, reference_number) WHERE reference_number IS NOT NULL;`
SYSTEM_DESIGN.md:97 `| **fetch** | `sources` row + adapter | `fetch_runs` row; new `raw_documents`; `events` stubs with `extraction_status='pending'` | …`
SYSTEM_DESIGN.md:562 `… → `to_event_stub` → insert `events` (ON CONFLICT (dedup_key) DO NOTHING) → update `fetch_runs`.`
```

**Why it matters.** At insert time the event is a stub: `reference_number` is set later by extract-rules (§5.0 itself says "once known"), so the partial unique index does not apply and the insert succeeds. Also, the insert is `ON CONFLICT (dedup_key) DO NOTHING`, which cannot raise on `(issuer, reference_number)` at all. An implementer who codes the documented behaviour (catch a duplicate at insert, log `duplicate`) will write dead code, and the real collision — at re-key time in extract-rules — will go unhandled and crash the stage.

**Corrected claim (act on this, not the title).** SYSTEM_DESIGN.md:1086 (§5.0, last sentence) misstates the duplicate-drop mechanism: it attributes the drop to the second `events` insert failing on `(issuer, reference_number)`, but at fetch time the stub has `reference_number` NULL (set later by extract-rules per §5.0's own regulator row and §5.6's "rules only" identity policy), so the partial index at SD:324 does not apply, and the insert is `ON CONFLICT (dedup_key) DO NOTHING` (SD:562), which cannot raise on that index. In practice identical bytes are caught by `raw_documents.content_hash UNIQUE` plus the driver's up-front "already known document_url" check, and the same document reached by two paths is reconciled at re-key in extract-rules — whose loser handling §5.0 already documents ("keeps the older row, links the newer raw document"), with `events_issuer_ref_uq` as the backstop (SD:534). The fix is editorial: rewrite that one sentence to name the correct guard and stage. Contrary to the claim, the re-key collision is not left unhandled, and the replacement text should not describe the identical-bytes case as an `(issuer, reference_number)` lookup.

**Recommendation.** Rewrite §5.0's last paragraph: identical bytes are caught by `raw_documents.content_hash UNIQUE` at fetch; the same document reached by two paths with different bytes is caught in extract-rules by a `(issuer, reference_number)` lookup, not by an insert-time constraint violation. State the loser handling there (see the previous finding).

### F052 · §5.3 step 4 requires pg_trgm inside a rules module, which collides with invariant 1 and with no-DB unit tests

**Pushback** · **PARTIAL** · SD §5.3 step 4 vs CLAUDE.md invariants 1 and 9 / BP §11 test matrix · found by the *extraction-rules* reader

**Evidence**

```
SYSTEM_DESIGN.md:1152 `4. **Map** each phrase to a code via exact alias match, then via longest-alias-contained-in-phrase, then via `pg_trgm` similarity ≥ 0.85 against aliases.`
CLAUDE.md:44 `1. All SQL lives in `db/repo/*`; services and adapters never build SQL.`
CLAUDE.md:52 `9. No network in `tests/unit`; live checks are opt-in under `tests/e2e` with `-m live`.`
BLUEPRINT.md:578 `| Unit | Reference grammars, canonicalization, date rules, applies-to mapping, change-type cues, relevance scoring, merge policy, budget math … | pytest, parametrized tables of positive/negative strings;`
```

**Why it matters.** `pg_trgm` is a Postgres extension, so the third mapping tier turns a pure deterministic function into a per-phrase database round trip: `applies_to.py` either builds SQL (breaking invariant 1) or takes a repo/session argument, and the table-driven "applies-to mapping" unit tests that BP §11 and CLAUDE.md both require can no longer run without a live database. Separately, 0.85 trigram similarity is a very tight threshold on short phrases — `similarity('nbfcs', 'nbfc')` is about 0.6 — so the tier will almost never fire on the abbreviation-heavy phrases it was added for, while costing a DB call per unmapped phrase on every document.

**Corrected claim (act on this, not the title).** SD §5.3 step 4's third mapping tier (`pg_trgm` similarity ≥ 0.85, SYSTEM_DESIGN.md:1152) makes `extract/rules/applies_to.py` depend on Postgres, which sits awkwardly with SD:116's own description of rules as "deterministic regex/dictionary passes" and means the `tests/unit/test_applies_to.py` table-driven test named at BLUEPRINT.md:297 and :578 cannot cover that tier — it has to move to the Integration tier (BLUEPRINT.md:579) or stub an injected matcher. It does NOT break invariant 1: that invariant forbids building SQL outside `db/repo/*`, and a rules module calling a repo function is compliant. It does NOT touch invariant 9, which is about network access, not a local database. The alias vocabulary is small and already loaded from `config/entity_types.yaml` (SD §4.6), so doing the fuzzy tier in Python (`difflib.get_close_matches` over the alias set) is a reasonable simplification that keeps the tier unit-testable — but the 0.85 cutoff cannot be carried over unchanged, since SequenceMatcher and trigram similarity are different metrics, and either threshold should be tuned against real "Meant For" strings from the Phase 0 probe.

**Recommendation.** Do the fuzzy tier in Python over the `entity_types.aliases` set, which is small and already loaded: `difflib.get_close_matches(phrase, aliases, n=1, cutoff=0.85)` (stdlib, no new dependency, no DB, unit-testable). Keep `pg_trgm` where it is actually indexed and needed — `reference_aliases_trgm` for §6.2 citation lookup. If the alias-matching threshold is kept, tune it against real "Meant For" strings captured by the Phase 0 probe rather than picking 0.85 a priori.

### F053 · IST-versus-UTC conversion is unspecified at every boundary where a date filter meets a timestamptz

**Ambiguity** · **PARTIAL** · BP §13.4-10 vs SD §7 events query, SD §5.2 rule 1, SD §3.2 digests, SD §8.1 · found by the *invariants* reader

**Evidence**

```
BP:570 (§13.4-10) "10. **Timestamps are stored UTC and rendered IST.** Parsing of source dates always passes `Asia/Kolkata`." -- SD:1446 "  since, until: date (IST) — filters published_at" -- SD:288 "  published_at              timestamptz NOT NULL," -- SD:1116 "| 1 | `with immediate effect`, `effective immediately`, ... | immediate | published date (IST) | 0.95 |" -- SD:437 "  digest_date      date UNIQUE NOT NULL,       -- IST calendar date" -- SD:1321 "`spent_today = Σ cost_usd WHERE created_at ≥ today 00:00 IST`"
```

**Why it matters.** The invariant says store UTC and render IST but never says how an IST calendar date becomes a timestamptz predicate, and three sections silently need it. `since=2026-09-19` implemented as `published_at >= '2026-09-19'` (UTC midnight) includes items published 18:30-24:00 IST on the 18th; implemented as `(published_at AT TIME ZONE 'Asia/Kolkata')::date >= ...` it does not, and also cannot use events_published_idx. §5.2 rule 1 has the same trap in the other direction: a circular whose published_at is 2026-09-20T00:30 IST is 2026-09-19T19:00Z, so a naive `.date()` sets effective_date one day early, and §11.2 grades effective_date on exact match at a 90 % target. Two implementers will produce different digests and different eval scores from identical data.

**Corrected claim (act on this, not the title).** SYSTEM_DESIGN §7 (SD:1446, SD:1455) does not state whether the `since`/`until` and `effective_from`/`effective_to` filters are inclusive or exclusive of their endpoint day. The timezone itself is not ambiguous — §7 annotates the filter "date (IST)", §5.2 rule 1 says "published date (IST)" under a `TIMEZONE: Asia/Kolkata` parsing preamble (SD:1133), the budget rule fixes its bound at "today 00:00 IST" (SD:1321), and §8.1's digest window is timestamptz-to-timestamptz carried from the previous run (SD:1553), so no IST calendar date becomes a predicate there. Fix: one sentence in §7 stating both filters are inclusive of their endpoint day, i.e. the half-open interval [since 00:00 IST, until+1 00:00 IST). No new invariant or module is warranted.

**Recommendation.** Add one rule to §13.4-10 and apply it everywhere: every IST calendar date is converted at the boundary to the half-open UTC interval [date 00:00 IST, date+1 00:00 IST) and compared against the timestamptz column so indexes are still used; every IST date derived from a timestamp goes through `(ts AT TIME ZONE 'Asia/Kolkata').date()`. Put both as helpers in one module (an `ist.py` beside settings.py) and add a unit test with a 23:45 IST and a 00:30 IST timestamp on both sides.

### F054 · §5.3 and §6.2 put pg_trgm SQL inside extract/rules and link modules, outside db/repo/*

**Contradiction** · **PARTIAL** · SD §5.3 step 4 and §6.2 vs BP §13.4-1, BP §13.5 · found by the *invariants* reader

**Evidence**

```
BP:562 "1. **All SQL lives in `db/repo/*`.** Services and adapters never build SQL strings or import `sqlalchemy.text` outside the repo layer." -- SD:1152 "4. **Map** each phrase to a code via exact alias match, then via longest-alias-contained-in-phrase, then via `pg_trgm` similarity ≥ 0.85 against aliases." -- SD:1373 "if not T: T = trigram_lookup(ref, ≥0.9) filtered by cited_date ±3d and issuer" -- BP:578 "| Unit | Reference grammars, canonicalization, date rules, applies-to mapping, ... | pytest, parametrized tables of positive/negative strings; `httpx.MockTransport` returning fixture bytes"
```

**Why it matters.** pg_trgm similarity and the trigram alias lookup are Postgres operations; they cannot be done by a regex/dictionary pass. §9's repo map gives db/repo/references.py ("aliases + pending") but no entity_types repo module, so applies_to.py has nowhere to delegate the alias fuzzy match and the implementer will either embed SQL in extract/rules/applies_to.py (invariant 1 break, ADR stop) or silently drop step 4 and lose the fuzzy tier. It also breaks the §13.5 classification: test_applies_to.py and the citation-resolution tests are listed as Unit with no DB, yet the third matching tier needs a live Postgres with pg_trgm.

**Corrected claim (act on this, not the title).** SD §5.3 step 4 names `pg_trgm` for the third applies-to matching tier, but that phrase sits in a module BP:116 calls a "deterministic regex/dictionary pass" and whose test `test_applies_to.py` is listed under `tests/unit` (BP:297), where invariant 9 forbids a DB. Since §3 creates no trigram index on `entity_types.aliases` and the vocabulary is a small static list loaded in-process from `config/entity_types.yaml`, `pg_trgm` is almost certainly loose wording for "trigram similarity". Fix editorially: change SD:1152 to read "trigram similarity ≥ 0.85 (in-process, e.g. rapidfuzz/difflib) against the entity_types aliases". No change is needed for §6.2 — `trigram_lookup` is a named call that belongs in the already-listed `db/repo/references.py`, and citation resolution is tested at the Integration level, not Unit.

**Recommendation.** Add db/repo/entity_types.py with `match_aliases(phrases) -> dict[str, code]` and move `trigram_lookup` into db/repo/references.py; extract/rules/applies_to.py and link/citations.py call those. Split the tests: tiers 1-2 (exact + longest-contained) stay pure and unit-tested, tier 3 moves to tests/integration. Alternatively replace tier 3 with difflib/rapidfuzz in-process so the rule layer stays DB-free.

### F055 · Citation linking is a Phase 1 task and a Phase 3 task, with its thresholds config arriving only in Phase 3

**Ambiguity** · **PARTIAL** · BP §12 Phase 1 vs Phase 3, SD §6.1/§6.2 · found by the *scope-sequencing* reader

**Evidence**

```
BLUEPRINT.md:398 (Phase 1) — "reference_aliases population; `regthreads link resolve-pending` (citations only)"  vs  BLUEPRINT.md:422 (Phase 3) — "link/citations.py, pairing.py, similarity.py; config/linking.yaml".  The thresholds those citations need live in the Phase 3 file: SYSTEM_DESIGN.md:1365 — "Thresholds live in `config/linking.yaml` so they can be tuned against the backtest without code changes."  And Phase 1's DoD (BLUEPRINT.md:401-402) never mentions links at all — "last 30 days of RBI+SEBI ingested on a live run; `reference_number` parsed for ≥ 95 % of circulars; `applies_to` non-empty for ≥ 90 % of RBI circulars; unit tests green; UI lists and searches events."
```

**Why it matters.** An implementer cannot tell whether link/citations.py (and the `cites`/`amends` edge writing in §6.1-§6.2) belongs to Phase 1 or Phase 3. Building it in Phase 1 means hardcoding the 0.95/0.85/±3-day constants that Phase 3 then has to relocate to config; deferring it means Phase 1's `link resolve-pending` task has nothing to resolve, since pending_references are only written by citations.py.

**Corrected claim (act on this, not the title).** BLUEPRINT §12 lists `link/citations.py` redundantly: Phase 1 requires it implicitly (BLUEPRINT.md:398 schedules `regthreads link resolve-pending`, which SD §6.2 at SYSTEM_DESIGN.md:1372-1380 defines inside citations.py) and Phase 3 names it explicitly (BLUEPRINT.md:422), and `config/linking.yaml` is named only in the Phase 3 bullet although Phase 1's `cites` edges read its thresholds. This is editorial redundancy, not an unresolved phase assignment: the §12 preamble (BLUEPRINT.md:372, "nothing in a later phase is required to demo an earlier one"), the "(citations only)" carve-out at :398, and Phase 3's stated goal/dependency (:419, :429 — embeddings and threads) together place citations.py in Phase 1; and SD §6.1:1365 states unconditionally, with no phase attached, that thresholds live in config/linking.yaml, which BLUEPRINT §9:189 also lists unphased — so nothing licenses hardcoding the 0.95/0.85/±3-day constants at any point, and no Phase 3 relocation is implied. Optional tidy-up: move `config/linking.yaml` into the Phase 1 bullet, reduce :422 to "pairing.py, similarity.py; tune config/linking.yaml", and add a Phase 1 DoD line such as "`cites` edges created for ≥ 1 real RBI cross-reference".

**Recommendation.** Keep citations in Phase 1 but create config/linking.yaml there too (it is a small thresholds file), and reduce the Phase 3 bullet to "pairing.py, similarity.py; tune config/linking.yaml". Add "`cites` edges created for ≥ 1 real RBI cross-reference" to the Phase 1 DoD so the task is verifiable.

### F056 · scripts/dev_seed.py and tests/e2e/test_probe_live.py are in §9 but no phase ever writes them

**Runtime risk** · **PARTIAL** · BP §9 tree vs §12 all phases, §13.5 · found by the *scope-sequencing* reader

**Evidence**

```
BLUEPRINT.md:285 — "│   └── dev_seed.py                # loads fixtures into a dev DB for UI work" and BLUEPRINT.md:403 — "Parallelizable: API/UI work can proceed against dev_seed.py data while adapters are built."  BLUEPRINT.md:301 — "│   └── e2e/                       # test_probe_live.py (opt-in, network, marks each VERIFY item pass/fail)" and BLUEPRINT.md:580 — "| E2E / live | `probe --all` against real sources; one real LLM extraction on a gold item; freshness check | opt-in `pytest -m live`, never in CI by default |".  Grepping §12 (BLUEPRINT.md:374-457): no task mentions dev_seed.py, tests/e2e or `-m live`.  (By contrast config/linking.yaml is created at :422, config/holidays.yaml at :447, docs/runbook.md and docs/adr/* at :454.)
```

**Why it matters.** Phase 1 explicitly offers parallel UI work "against dev_seed.py data", which does not exist and has no owner — so either the UI is built against an empty DB or someone improvises a seeder mid-phase. The e2e live suite is the mechanism §13.5 and invariant 9 rely on to keep network checks out of `pytest -q`, and it is never scheduled either, so probe results risk being asserted from unit tests.

**Corrected claim (act on this, not the title).** BLUEPRINT §12 Phase 1 depends on `scripts/dev_seed.py` by name in its "Parallelizable:" note (:403) without listing it as a Phase 1 task, so the one-line seeder has no explicit owner in the checkbox list. Editorial fix: add "scripts/dev_seed.py (load tests/fixtures into a dev DB)" to the Phase 1 tasks. The e2e half of the original claim is not a defect: §13.5 (:580) defines the E2E/live level and its `-m live` gate, invariant 9 (:570) keeps network out of tests/unit, §9's ci.yml comment (:307) scopes CI to unit+integration, §13.1 (:473) creates tests/e2e, and the probe itself (the thing test_probe_live.py wraps) is an explicit Phase 0 task with a PASS/FAIL VERIFY report and a DoD. §12 task lists were never file manifests — conftest.py, api/deps.py, api/schemas.py, static/app.css and all of db/repo/* are unnamed there too.

**Recommendation.** Add "scripts/dev_seed.py (load tests/fixtures into a dev DB)" to the Phase 1 task list and "tests/e2e/test_probe_live.py + the `live` pytest marker registered in pyproject" to Phase 0 (it is the natural home of `probe --all`).

---

## Phase 2

### F057 · §6.1 'implements' edge keys on LLM mentions_issuers, which is absent from the §5.6 extraction schema and from §3

**Contradiction** · **PARTIAL** · SD §6.1 vs SD §5.6 vs SD §3.2 · found by the *ddl* reader

**Evidence**

```
SYSTEM_DESIGN.md:1359 — `| `implements` | NPCI circular → RBI doc | rule / llm | 0.80 if NPCI text cites an RBI ref (also creates `cites`); 0.60 if LLM `mentions_issuers` includes RBI, RBI doc within 60 d before, cosine ≥ 0.75 | |`
SYSTEM_DESIGN.md:1258-1261 (EXTRACTION_SCHEMA required list) — `"required": ["doc_kind","summary","key_changes","change_type","change_type_confidence", "effective_date","effective_date_kind","effective_date_confidence","effective_dates", "applies_to","applies_to_exclusions","applies_to_confidence","references_out", "verticals","relevance_score","mentions_companies","needs_review","review_reason"]` — `mentions_issuers` is not present, and neither is it among the `properties`.
SYSTEM_DESIGN.md:1345 (§5.8, editorial/community only) — `mentions_issuers[]` appears only in the *light* schema.
`CREATE TABLE events` (SYSTEM_DESIGN.md:264-318) has no `mentions_issuers` column; `mentions_companies` at least has a home in `event_companies` (SYSTEM_DESIGN.md:392).
```

**Why it matters.** NPCI circulars are fact sources and go through the *full* §5.6 extraction, not §5.8. So the 0.60 `implements` branch — the fallback that catches an NPCI circular implementing an RBI mandate *without* quoting its reference number, which is the common case and the whole point of the RBI→NPCI thread in §6.7 — has no input to read. An implementer will either drop the branch (silently losing cross-issuer threads, the Phase 5 §11.4 success metric) or add a field to the Pydantic model, changing the schema the gold set was labelled against.

**Corrected claim (act on this, not the title).** §6.1's `implements` 0.60 branch (SD:1359) keys on `mentions_issuers`, which exists only in the §5.8 light schema (SD:1345) and has no home in the §5.6 EXTRACTION_SCHEMA (SD:1244-1266) or in `events` (SD:270-325), while NPCI circulars are fact sources (SD:201, 750-762) that take the full §5.6 path. The branch is therefore unimplementable as written. Impact is smaller than claimed: at 0.60 the edge is below the §6.6 strong-edge threshold of 0.8 (SD:1396), so it never merges or joins threads — §6.7's RBI→NPCI thread (SD:1428) attaches via the citing rule branch — and dropping it costs only a weak suggestion edge. The cheapest fix is to restate the branch as a rule ("NPCI body text mentions RBI / Reserve Bank of India"), which the row's own "rule / llm" method column already allows, rather than adding a field to `ExtractionResult` and a column to `events` and re-labelling the gold set. Separately, SD:657 promises to persist editorial "mentioned issuers" with no column to hold them — the same gap on the §5.8 side.

**Recommendation.** Add `mentions_issuers` (array of string, enum RBI|SEBI|NPCI|other) to `ExtractionResult` / EXTRACTION_SCHEMA and to the §5.6 system prompt, plus a column `mentions_issuers text[] NOT NULL DEFAULT '{}'` on `events` in 0001_initial. Persist it the same way `mentions_companies` is persisted, otherwise the §6 link stage cannot read it back.

### F058 · "undecided" and the 0.25–0.55 band: per-vertical score or relevance_score? The three thresholds 0.3 / 0.4 / 0.55 do not line up

**Ambiguity** · **PARTIAL** · SD §2.2 vs SD §5.5 vs SD §5.6 merge table · found by the *extraction-rules* reader

**Evidence**

```
SYSTEM_DESIGN.md:100 `| **extract-llm** | events `rules_done` with `relevance_score ≥ 0.3` or undecided | …`
SYSTEM_DESIGN.md:1172 `… `verticals = {v | score_v ≥ 0.4}` or `{other}`; `relevance_score = max(score_v)`. … Rules-undecided band (any score in 0.25–0.55) is sent to the LLM for a decision; the LLM's verticals override rules only inside that band.`
SYSTEM_DESIGN.md:1316 `| `verticals`, `relevance_score` | rules outside the 0.25–0.55 band; LLM inside it |`
```

**Why it matters.** "undecided" is used as a term of art in the §2.2 stage contract and is never defined anywhere; the only candidate definition is §5.5's "any score in 0.25–0.55", and the two documents never connect them. Worse, §5.5 says "*any* score" (per-vertical: `score_payments` OR `score_lending`) while §5.6 writes "the 0.25–0.55 band" against the row for `verticals, relevance_score` — i.e. plausibly against `relevance_score = max(score_v)`. The readings diverge for a common case: `score_lending = 0.9`, `score_payments = 0.3` → per-vertical reading sends it to the LLM and lets the LLM rewrite the whole `verticals` array (including the confident lending verdict); max reading (0.9, outside the band) makes rules final. Three unrelated cut-points (0.3 gate, 0.4 membership, 0.25/0.55 band) with no stated relationship guarantees two implementers build different routing.

**Corrected claim (act on this, not the title).** Editorial cross-reference gap, not an ambiguity in the design. "undecided" in the §2.2 extract-llm input (SYSTEM_DESIGN.md:100) is defined at §5.5 (:1172) as "Rules-undecided band (any score in 0.25–0.55)", and §5.6's merge row (:1316) refers back to that same band by definite article — "band" occurs nowhere else in either document. The design is therefore single-valued: undecided := any(0.25 <= score_v <= 0.55); extract-llm input is relevance_score >= 0.3 OR undecided; and inside the band the LLM's verticals/relevance_score replace the rules' as a unit, event-level. The fixes worth making are (a) add "(§5.5)" after "undecided" at :100, matching the "(§6.6)" pointer already on the thread row, and (b) at :1316 write "the §5.5 rules-undecided band" instead of the bare threshold pair. The proposed per-vertical override semantics should NOT be adopted as a clarification: it contradicts §5.6's single-winner row and §5.5's event-level "any score" predicate, and it leaves relevance_score = max(score_v) with no defined owner when one vertical is rules-set and the other LLM-set. If per-vertical override is actually wanted, it needs an ADR, not an edit.

**Recommendation.** Define it once in §5.5 and reference it from §2.2 and §5.6: `undecided := any(0.25 ≤ score_v ≤ 0.55 for v in {payments, lending})`; `extract-llm` input is `relevance_score ≥ 0.3 OR undecided`; on merge, the LLM may replace `verticals`/`relevance_score` only for the verticals whose own `score_v` is in the band, leaving out-of-band verticals as the rules set them. Add the worked example above to `tests/unit/test_merge.py`.

### F059 · Circular dependency: applies_to_hints feed relevance, but relevance gates the LLM pass that produces applies_to

**Runtime risk** · **PARTIAL** · SD §4.8 applies_to_hints vs SD §5.3 step 6 vs SD §2.2 · found by the *extraction-rules* reader

**Evidence**

```
SYSTEM_DESIGN.md:1069 (config/keywords.yaml) `applies_to_hints:` / `  any_of:` / `    - {codes: [PA, PG, PPI_ISSUER, PSO, CARD_NETWORK, CARD_ISSUER, PSP_BANK, TPAP, BBPS_OU], scores: {payments: 0.4}}`
SYSTEM_DESIGN.md:1152 `4. **Map** each phrase to a code … Unmapped phrases are kept in `extraction_meta.applies_to.unmapped` and, for regulators, passed to the LLM to map onto the vocabulary.`
SYSTEM_DESIGN.md:1154 `6. **Confidence:** all phrases mapped → 0.90; ≥ 50 % mapped → 0.60; else 0.40; no block found → 0.10 (LLM decides).`
SYSTEM_DESIGN.md:100 `| **extract-llm** | events `rules_done` with `relevance_score ≥ 0.3` or undecided | …`
```

**Why it matters.** The worst-case documents are exactly the ones this loop drops. A scanned or oddly formatted PDF where §5.3 finds no addressee block gets `applies_to = {}` at confidence 0.10, so the `applies_to_hints` +0.4 payments bump never applies; if its vocabulary is also thin (a two-page circular saying "authorised entities shall…"), `relevance_score` lands below 0.25 and the event is never sent to the LLM — which was the stage designated to recover both the addressees and the relevance. The event ends as `rules_done`, `verticals={other}`, no summary, invisible in the digest (§8.1 needs ≥0.5 and `verticals ≠ {other}`), and it raises no alert because nothing failed. Silent false negatives in a compliance monitor are the one failure mode the product cannot have.

**Corrected claim (act on this, not the title).** Gap (not a cycle), and narrower than stated: §5.3 step 6 and §5.2 rule 7 designate the LLM as the recovery path for a missing addressee block and an unknown effective date, but §2.2's extract-llm input gate (`relevance_score >= 0.3` or "undecided", where §5.5 defines undecided as 0.25-0.55) can exclude the event, so the designated recovery never runs. Because §4.8's applies_to hint is worth +0.4, losing the addressee block can be what drops the score under 0.25 — but only when there is also no department hint (§4.8 department_hints alone put any DPSS/DoR/Fintech-Department RBI item above the floor) and at most one medium keyword hit. In that band the event ends `skipped`/`rules_done` with verticals={other}, is excluded from the digest (§8.1 needs >=0.5) and raises no alert (§8.2 has no check for it), and the "addressee block missing -> needs_review" rule never fires because it lives only in the LLM prompt (:1299). Two fixes, in order of cost: (a) define "undecided" in §2.2 — if it means `verticals == {other}` rather than the 0.25-0.55 band, the gap closes with an editorial edit; (b) if the band reading is intended, move the missing-block flag out of the prompt into §5.3 step 6 (`needs_review=true, review_reason='no_addressee_block'`) so the case is visible in /review regardless of whether the LLM is called. The proposed `OR (source_type='regulator' AND applies_to_confidence <= 0.40)` rescue also works and is bounded, but it buys less than (b) since it still leaves a budget-exhausted event silent.

**Recommendation.** Add a rescue condition to the §2.2 extract-llm input: `OR (source_type='regulator' AND applies_to_confidence ≤ 0.40)` — i.e. a regulator document the rules could not address is always worth one LLM call. It is bounded (these are rare) and it closes the loop. Alternatively/additionally set `needs_review=true, review_reason='no_addressee_block'` in §5.3 step 6 so the case is at least visible in the review queue.

### F060 · Exchange filings and editorial items can never satisfy digest eligibility: nothing sets their verticals

**Runtime risk** · **PARTIAL** · SD §4.3 BSE / §5.8 vs SD §8.1 vs SD §4.8 · found by the *extraction-rules* reader

**Evidence**

```
SYSTEM_DESIGN.md:637 `- **Filtering.** Store every watchlist announcement; `relevance_score` (keywords + LLM light pass) decides digest inclusion (≥0.5).`
SYSTEM_DESIGN.md:1345 `Output schema: `{summary (≤2 sentences), references_out[], mentions_issuers[], mentions_companies[], topics[] (payments|lending|other), relevance_score, sentiment …}`.`
SYSTEM_DESIGN.md:1553 `Eligible events: `relevance_score ≥ 0.5` and `verticals ≠ {other}`, plus any event in a thread that has an eligible member in the window.`
SYSTEM_DESIGN.md:298 `  verticals                 vertical[] NOT NULL DEFAULT '{other}',`
```

**Why it matters.** Three gaps compose into two permanently empty digest sections. (1) §4.8 defines a `sebi_gate` and an `editorial_gate` but no vocabulary for exchange filings — "Allotment of NCDs", "Outcome of Board Meeting", "Intimation under Regulation 30" hit no payments/lending term, so `relevance_score ≈ 0` and the filing never clears the 0.5 digest cut. (2) §4.3 says BSE goes through an "LLM light pass", but §5.8's light path is titled "for editorial/community" and takes "title + feed summary + in-memory article text" — a BSE attachment PDF is neither, and `doc_kind='exchange_filing'` appears only in the *full* §5.6 schema. Which prompt processes a BSE filing is genuinely undetermined. (3) §5.8's light schema returns `topics[]`, not `verticals`, and no merge row in §5.6 maps `topics` → `events.verticals`, so every editorial and community event keeps the column default `{other}` and is excluded from "Coverage" and "Chatter" forever. The digest renders with three sections silently empty and no alert.

**Corrected claim (act on this, not the title).** §5.8's light-extraction output uses the field name `topics[]` where the column is `events.verticals`, and §5.6's merge table has no row saying where the light path's `topics`/`relevance_score` are written. §4.3 likewise calls the BSE path an "LLM light pass" although §5.8 is titled "for editorial/community" and §2.2/§5.6/§1321 route exchange filings through the full extraction. Both are wording fixes: add one merge row mapping light `topics` → `verticals` and light `relevance_score` → `relevance_score` (rules still set both first, per §5.5), and drop "light" from §4.3's BSE line. The digest sections are not at risk: §5.5 writes verticals for editorial and community items from the §4.8 keyword table, and §8.1's `verticals ≠ {other}` is arithmetically implied by `relevance_score ≥ 0.5`, so it excludes nothing extra.

**Recommendation.** State that §5.8's `topics[]` is written to `events.verticals` and its `relevance_score` to `events.relevance_score` (add the row to the §5.6 merge table). Route BSE filings through the full §5.6 extraction (the schema already has `exchange_filing`) and delete "LLM light pass" from §4.3, or add an `exchange_gate`/category→relevance mapping to §4.8. Change §8.1's eligibility to be source-type aware: fact regulators use `relevance_score ≥ 0.5 AND verticals ≠ {other}`; watchlist filings use "filer is on the watchlist AND category not on the deny-list"; editorial/community use `relevance_score` alone.

### F061 · keywords.yaml term matching is specified as \b word boundaries, which silently drops terms with non-word edges

**Runtime risk** · **PARTIAL** · SD §4.8 scoring comment vs the term lists in §4.8 · found by the *extraction-rules* reader

**Evidence**

```
SYSTEM_DESIGN.md:1025 `# word boundaries, case-insensitive, over title + first 4,000 chars of text (+ meant_for/department for RBI).`
SYSTEM_DESIGN.md:1113 (product list, same token) `…|NFS|BHIM|\*99#)`
SYSTEM_DESIGN.md:1042 `  terms:  ["foreign exchange management act", "fema", "a.p. (dir series)", "government securities", …`
```

**Why it matters.** The obvious implementation, `re.compile(rf"\b{term}\b", re.I)`, is wrong for several terms actually in the file. `\b*99#\b` never matches: `\b` before `*` requires a preceding word character and `\b` after `#` requires a following one, so a space-delimited "*99#" fails both. `a.p. (dir series)` is used unescaped as a regex, where `.` matches any character and `(` opens a group — it either raises at compile time or matches wrongly. `pa-cb` and `card-on-file` work only by accident of where the hyphen sits. The negative term that is supposed to knock forex circulars out of scope is precisely the one that is malformed, so forex A.P. (DIR Series) circulars keep their payments score and flood the digest.

**Corrected claim (act on this, not the title).** SD §4.8 (line 1025) says terms match "on word boundaries" but does not state whether the terms are literals or regex patterns. Exactly one entry in the §4.8 lists contains regex metacharacters: the negative term `"a.p. (dir series)"` (line 1047). Under the obvious implementation `re.compile(rf"\b{term}\b", re.I)` it compiles without error and silently fails to match the official form "A.P. (DIR Series)" (the `.` wildcards absorb the wrong characters and the literal parens become a group), while matching a parenless "A.P. DIR Series". Fix: one sentence in §4.8 stating that terms are literals compiled as `re.escape(term)` with boundaries applied only at word-character edges, plus an `a.p. (dir series)` case in tests/unit/test_relevance.py. The `*99#` cited in the evidence is not a keywords.yaml term — it is the already-escaped `\*99#` alternative inside the §5.1 NPCI_REF grammar (line 1113) and is not affected. `pa-cb` and `card-on-file` are plain word-edged literals and work correctly. Impact is limited, not digest-flooding: forex items are still pushed down by `fema`, `foreign exchange management act`, `liberalised remittance scheme`, the Foreign Exchange Department hint (-0.3) and `ad_bank_only` (-0.5).

**Recommendation.** Specify the compilation rule in §4.8: `pattern = re.escape(term)`, with `\b` prepended only if the term starts with a word character and appended only if it ends with one (`(?<!\w)` / `(?!\w)` is the cleaner equivalent). Add `*99#`, `a.p. (dir series)` and `pa-cb` as explicit positive cases in `tests/unit/test_relevance.py` — they are the three that break the naive version.

### F062 · §4.8 does not say whether the 1.0 cap is applied before or after negative terms and hints

**Ambiguity** · **PARTIAL** · SD §4.8 vs SD §5.5 · found by the *extraction-rules* reader

**Evidence**

```
SYSTEM_DESIGN.md:1024 `# Scoring: score_v = sum(weights of matched terms for vertical v) capped at 1.0. A term matches on`
SYSTEM_DESIGN.md:1027 `# Negative terms subtract from ALL verticals. Department hints are additive.`
SYSTEM_DESIGN.md:1172 `Implements §4.8 exactly: term scores + department hints + applies-to hints + negative terms → `score_payments`, `score_lending` ∈ [0, 1]; `verticals = {v | score_v ≥ 0.4}` or `{other}`;`
```

**Why it matters.** "capped at 1.0" is stated on the positive-term sum, then negatives and hints are applied afterwards — or are they part of the sum that gets capped? For an RBI circular with four high payments terms (2.0) and one negative term (−0.4): cap-first gives 1.0 − 0.4 = 0.6; sum-first-then-cap gives min(1.6, 1.0) = 1.0. Both are defensible readings of the text and they land on opposite sides of the 0.55 band edge that decides whether the LLM may override `verticals` at all (§5.6 line 1316), and near the 0.5 digest-eligibility cut (§8.1 line 1553). §5.5 says only "Implements §4.8 exactly", which does not resolve it. Also unspecified: whether a term matching N times scores N× or once — "upi" appears 40 times in a UPI circular.

**Corrected claim (act on this, not the title).** §4.8 line 1024 attaches "capped at 1.0" to the positive-term sum, and lines 1027/1035–1068 then add department hints, applies-to hints and negative terms without saying whether the cap is applied before or after them. §5.5 line 1172 pins the result range ("∈ [0, 1]") but not the order, and both orderings satisfy that range, so it does not resolve the question. The divergence is narrower than claimed: it requires the positive sum to exceed 1.0 AND the negative contributions to total roughly −0.6 or worse — e.g. payments terms summing 2.0 with a negative term (−0.4) and ad_bank_only (−0.5) gives 0.1 cap-first (below the 0.25–0.55 band, verticals={other}, excluded from the digest) versus 1.0 sum-then-clamp (verticals={payments}, digest-eligible). The claim's own example (2.0 positives, one −0.4) is NOT such a case: 0.6 and 1.0 both sit above the 0.55 band edge and the 0.5 digest cut, so both readings behave identically. The "does a term matching N times score N×" sub-claim is not a defect: line 1024 already says "sum of weights of matched terms", i.e. each matched term contributes its weight once. Fix: state the single clamp-last formula in §4.8 — score_v = clamp(Σ positive_weights(v) + Σ department_hints(v) + Σ applies_to_hints(v) + Σ negative_weights, 0.0, 1.0) — and cover the large-negative case in tests/unit/test_relevance.py. The lower bound is already implied by §5.5 "∈ [0, 1]" and the DDL comment at line 298 ("0..1"), so only the ordering and the single-clamp wording are new.

**Recommendation.** Pin it in §4.8: `score_v = clamp(Σ positive_weights(v) + Σ department_hints(v) + Σ applies_to_hints(v) + Σ negative_weights, 0.0, 1.0)` — one clamp, applied last — and "each distinct term contributes its weight at most once regardless of how many times it occurs". Encode both statements as cases in `tests/unit/test_relevance.py`.

### F063 · The §4.1 adapter contract gives adapters no DB access, but §4.3 requires BSE and NPCI adapters to read tables

**Ambiguity** · **PARTIAL** · SD §4.1 vs SD §4.3 (BSE per-run, NPCI listing), BP §13.4-2 · found by the *invariants* reader

**Evidence**

```
SD:556 "    def list_items(self, client: PoliteClient, source: Source, run: FetchRun) -> list[ListingItem]: ..." -- SD:562 "Adapters contain no I/O other than through `client`." -- BP:563 "2. **Adapters do no I/O except through `PoliteClient`** and never call the LLM, parse PDFs, or write to the DB directly (the driver does)." -- SD:635 "- **Per run:** for each enabled company with `bse_scrip_code`, query the last 3 calendar days (overlap is harmless; `external_id=NEWSID` dedups). 15 companies × 5 s ≈ 75 s." -- SD:625 "- **Listing parse.** ... Compute `listing_hash` over the sorted set of hrefs; unchanged → skip. New item = href not in `raw_documents.url`."
```

**Why it matters.** The watchlist lives in the `companies` table (SD:379, synced from watchlist.yaml) and `raw_documents.url` is a table, so both adapters need reads the signature cannot supply. An implementer either adds a session to the adapter (invariant-2 break, ADR stop) or re-reads config/watchlist.yaml from disk inside the adapter, which then diverges from the DB the rest of the system uses and silently ignores `companies.enabled`. §4.1's driver already does the known-item filter, so the NPCI sentence also duplicates logic that belongs one layer up.

**Corrected claim (act on this, not the title).** SD §4.3's BSE spec (SD:635) requires the adapter to iterate "each enabled company with `bse_scrip_code`", but that list lives only in the `companies` table (SD:378-390, synced from `config/watchlist.yaml`) and neither the `list_items(client, source, run)` signature (SD:556) nor the `bse_announcements` config block (SD:815-835) supplies it — while SD:562 forbids adapters any I/O outside `client`. Minimal fix: give the BSE adapter its scrip codes as one argument the driver reads from `db/repo` (e.g. an optional `scrip_codes: list[str]` on `list_items`, or resolved in the driver which then calls the adapter once per scrip), keeping DB access in the driver. The NPCI part of the original claim is not a defect: "New item = href not in `raw_documents.url`" restates the driver's own known-item filter already specified in SD:562, and `listing_hash` is a `fetch_runs` column (SD:221) the driver owns — no adapter DB read is implied.

**Recommendation.** Extend the contract to `list_items(self, client, source, ctx)` where ctx is a plain read-only dataclass the driver builds from db/repo (enabled companies with scrip codes, known document URLs for this source, previous listing_hash). Adapters stay pure and unit-testable from fixtures; the driver keeps sole DB access. Drop the "New item = href not in raw_documents.url" sentence from §4.3 NPCI and let the driver's filter do it.

### F064 · LLM_MAX_INPUT_CHARS is a setting, but the input window hardcodes 20000/4000 — changing it does nothing

**Ambiguity** · **PARTIAL** · SD §5.6 (Input assembly) vs SD §5.6 settings table / BP §13.2 · found by the *llm* reader

**Evidence**

```
SYSTEM_DESIGN.md:1193: "**Input assembly.** `text_window = text[:20000] + \"\\n[…]\\n\" + text[-4000:]` when longer than 24,000 chars (effective-date clauses often sit at the end). Prepend a metadata header: source key, issuer, doc_kind (rules), title, published_at, `applies_to_raw`, rules' provisional values with their confidences, and the RBI index `department`/`meant_for` when available."
SYSTEM_DESIGN.md:1188: "| `LLM_MAX_INPUT_CHARS=24000`, `LLM_MAX_OUTPUT_TOKENS=1200`, `LLM_TEMPERATURE=0`, `LLM_TIMEOUT_S=120`, `LLM_NUM_RETRIES=3` | Request shaping. |"
BLUEPRINT.md:514: "LLM_MAX_INPUT_CHARS=24000"
```

**Why it matters.** Two readings: (a) 20000/4000 are constants and LLM_MAX_INPUT_CHARS is only the trigger threshold, in which case lowering the setting to cut cost has no effect on the payload actually sent; (b) the split is derived from the setting (5/6 head, 1/6 tail), in which case the literals are just the default instance. The budget estimate in §5.6:1321 uses `len(input)/4`, so this directly changes cost per call. Note also that the assembled prompt always exceeds LLM_MAX_INPUT_CHARS, since the elision marker plus the metadata header sit on top of the full 24,000 characters — so the name over-promises whichever reading is taken.

**Corrected claim (act on this, not the title).** SYSTEM_DESIGN §5.6 (line 1193) states the input window as literals — `text[:20000] + "\n[…]\n" + text[-4000:]` when the text exceeds 24,000 chars — without saying they derive from `LLM_MAX_INPUT_CHARS` (SD:1188, BP:514), and no other passage in either document reads that setting (the `call_llm` snippet at SD:1197-1228 receives `user_block` already assembled). The literals are exactly 5/6 and 1/6 of the setting's 24,000 default, so the intent is clear, but an implementer told to "implement it as written" may hardcode them, in which case tuning `LLM_MAX_INPUT_CHARS` down to cut cost (§5.6's budget estimate at SD:1321 scales with `len(input)/4`) would only move the windowing threshold and, below 24,000, would make the two slices overlap and lengthen the payload. Fix: one sentence in §5.6 stating that the head and tail are 5/6 and 1/6 of `LLM_MAX_INPUT_CHARS` and that the cap bounds the document text, with the metadata header and elision marker sitting on top of it. The claim's "changing it does nothing" and "the assembled prompt always exceeds LLM_MAX_INPUT_CHARS" are both wrong — documents at or under the cap are sent whole and incur no overhead.

**Recommendation.** Derive the window from the setting explicitly, e.g. `head = int(0.83 * (max_chars - len(header)))`, `tail = max_chars - len(header) - head`, and state that LLM_MAX_INPUT_CHARS bounds the whole user block including the header. One line in §5.6 settles it.

### F065 · One hardcoded `response_format json_schema` + `strict: true` shape is sent to every provider; LiteLLM documents a different shape for Vertex Gemini

**Runtime risk** · **PARTIAL** · SD §5.6 (Request sync path, Schema handling) vs LiteLLM vertex / anthropic provider docs · found by the *llm* reader

**Evidence**

```
SYSTEM_DESIGN.md:1219-1221: "if mode == \"native\":" / "kwargs[\"response_format\"] = {\"type\": \"json_schema\"," / "\"json_schema\": {\"name\": purpose, \"schema\": schema, \"strict\": True}}"
SYSTEM_DESIGN.md:1186: "`auto` uses `response_format` JSON schema when LiteLLM reports native support for the model (`litellm.supports_response_schema(model)` — **VERIFY** helper name)"
SYSTEM_DESIGN.md:1234: "rewrites nullable unions the way the target provider accepts them (`[\"string\",\"null\"]` for Anthropic-family; `type: string` + `nullable: true` for Gemini — **VERIFY** per provider with the probe)"
Checked today — https://docs.litellm.ai/docs/providers/vertex documents the Gemini structured-output call as `response_format={"type": "json_object", "response_schema": response_schema}` (no `json_schema`, no `strict`); https://docs.litellm.ai/docs/completion/json_mode does list "Vertex AI models (Gemini + Anthropic)" as supporting `response_format` json_schema with `"strict": true`; https://docs.litellm.ai/docs/providers/anthropic documents the native structured-outputs path as scoped to "Claude Sonnet 4.5 and Opus 4.1 models" (plus newer variants), with LiteLLM otherwise "Creates a tool with the schema and forces the model to use it".
```

**Why it matters.** LiteLLM's own pages give two different documented request shapes for the two models this project intends to use, and the `strict: true` flag is meaningful for only some of them — for Claude Haiku 4.5 the native path is a forced tool call where `strict` has no counterpart. The spec sends one shape unconditionally and puts the provider branch in `simplify_schema` (which only rewrites nullables) rather than in the request builder. The likely outcome is a provider 400 on the alternative model after the primary one has already been coded and shipped, which is precisely the switch A-6 depends on. §5.6 also asserts "native enforcement is an optimization, never the guarantee" but `mode` gates only the prompt-embedded schema, so there is no documented fallback from a native-mode 400 to prompt mode.

**Corrected claim (act on this, not the title).** SD §5.6's native structured-output path has no degradation rule: SYSTEM_DESIGN.md:1189 demotes prompt caching on a caching-related provider error and retries once, and SD:1333 handles 429/5xx and schema-invalid *output*, but nothing handles a provider rejecting the `response_format` payload itself — so the §5.6 assertion at SD:1234 that "native enforcement is an optimization, never the guarantee" has no mechanism behind it (`LLM_STRUCTURED_OUTPUT=prompt` is a manual env change). Fix: add one sentence to §5.6 mirroring the caching rule — a provider error mentioning response_format/schema demotes that model to `mode='prompt'` for the rest of the run and retries once — and have `llm probe` record per-model whether `strict` was accepted. The rest of the claim does not hold: LiteLLM's json_mode page (cited in the claim's own evidence) lists Vertex Gemini and Anthropic as supporting the exact json_schema+strict shape the spec sends, translating one request shape per provider is LiteLLM's purpose, BLUEPRINT.md:604 (V12) already puts the shape under VERIFY via `llm probe`, and per-model native-path probing is already specified at SYSTEM_DESIGN.md:1335 and BLUEPRINT.md:411.

**Recommendation.** Have `llm probe --model X` exercise the native path for EVERY model in LLM_MODEL, LLM_MODEL_LIGHT and LLM_FALLBACK_MODELS and record the accepted shape per model in docs/source-notes.md; keep `strict` out of the payload unless a probe shows it is honoured. Add the missing degradation rule to §5.6: a provider error mentioning response_format/schema demotes that model to `mode='prompt'` for the rest of the run and retries once, the same way the caching error path already works.

### F066 · Prompt caching on the shared system prompt is a no-op for the default model and adds a 1.25x write surcharge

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

**Corrected claim (act on this, not the title).** On the documents' default model (SD:1182, `vertex_ai/claude-haiku-4-5@20251001`), the `cache_control` marker §5.6 attaches to the shared system prompt (SD:1187, SD:1203-1204; default-on at BP:513) will silently never cache: Claude Haiku 4.5's minimum cacheable prefix is 4,096 tokens, while SYSTEM_PROMPT_EXTRACT plus the §4.6 `{vocabulary}` expansion is roughly 1-1.5k tokens. Below the minimum the request is processed without caching and no error is returned, so the marker is inert and free — no cache write occurs and the 1.25x write surcharge is never incurred. The 5-minute TTL versus the 15-minute stage cadence is also not a real cost, since extract-llm processes a batch per tick and intra-tick calls fall inside the TTL. The actual defect is an observability gap: `llm_calls.cache_read_tokens` / `cache_write_tokens` (SD §3:473-474) will read zero forever on this model with no signal that caching is doing nothing. Sound fix, narrow: have `regthreads llm probe` (SD:1335) report the observed `cache_creation_input_tokens` / `cache_read_input_tokens` from its call instead of just "cache support", record that in docs/source-notes.md, and add a §5.6 note that the marker is inert below a model's minimum cacheable prefix (so `caps.supports_prompt_caching` is a provider check, not a guarantee of a cache hit). Changing the BP:513 default to false is optional and cosmetic.

**Recommendation.** Default LLM_ENABLE_PROMPT_CACHE=false and turn it on only after the probe reports non-zero cache_creation/cache_read tokens for the chosen model. If caching is wanted, move the cacheable prefix to something that actually clears 4,096 tokens (system prompt + full vocabulary + few-shot block) and align the stage cadence with the 5-minute TTL (or use the 1-hour TTL and price the 2x write).

### F067 · `cost_source='none'` is recorded in llm_calls, but cost_usd is NOT NULL and no value is specified

**Contradiction** · **PARTIAL** · SD §5.6 (Usage→cost) vs SD §3.2 llm_calls DDL · found by the *llm* reader

**Evidence**

```
SYSTEM_DESIGN.md:1236: "if neither exists, the call is recorded with `cost_source='none'` and **`extract-llm` stops** with a `budget` alert"
SYSTEM_DESIGN.md:475-476: "  cost_usd           numeric(10,6) NOT NULL," / "  cost_source        text NOT NULL,            -- 'litellm' (completion_cost) | 'override' (env prices) | 'none'"
SYSTEM_DESIGN.md:1321: "`spent_today = Σ cost_usd WHERE created_at ≥ today 00:00 IST`"
```

**Why it matters.** The row cannot be inserted without a cost_usd, and the spec never says what to put there. Every implementer will write 0, which makes the §5.6 budget sums silently under-count real spend — the exact blindness the sentence claims to prevent. It also means a run that partly succeeded before pricing broke leaves unaccounted spend in the ledger with no way to distinguish "free" from "unknown".

**Corrected claim (act on this, not the title).** SD §3.2 does not state what `cost_usd` holds when the cost cannot be resolved (`cost_source='none'`, SD:1236) or when the call failed with no usage (`status='error'`/`'schema_invalid'`); the column is NOT NULL with no default (SD:475). This is an omission on the failure path, not a contradiction with §5.6 — the risk is an implementer inserting NULL and hitting an IntegrityError exactly where the spec wants a clean stop with a `budget` alert. The claimed consequences are wrong: SD:1236 halts `extract-llm` at the first unpriced call (and SD:1321's pre-call estimate needs the same price map or overrides), so the daily sum can miss at most one call rather than silently under-counting a run; and `cost_source` already distinguishes priced/free from unknown. Fix: one line in §3.2 saying `cost_usd = 0` when cost is unknown or the call produced no usage, with `cost_source` as the discriminator for spend audits. A nullable column, a CHECK constraint, or forcing BudgetExhausted on any `cost_source='none'` row are unnecessary — and nullable would make the §5.6 SUM return NULL for the whole window.

**Recommendation.** Make cost_usd nullable and have the budget sums treat NULL as unknown (refuse to proceed rather than add zero), or keep NOT NULL, mandate 0, and add a `cost_usd IS NOT NULL AND (cost_source <> 'none' OR cost_usd = 0)` check plus an explicit rule that any `cost_source='none'` row in the window forces BudgetExhausted regardless of the sum.

### F068 · resolve_cost/caps are keyed on the requested model while llm_calls stores resp.model — fallbacks mis-price and mis-attribute

**Runtime risk** · **PARTIAL** · SD §5.6 (Request sync path, Capability probing) vs SD §3.2 llm_calls DDL and §5.6 LLM_FALLBACK_MODELS · found by the *llm* reader

**Evidence**

```
SYSTEM_DESIGN.md:1225-1226: "usage = LlmUsage.from_response(resp, model=resp.model or model, mode=mode," / "cost=resolve_cost(resp, model), latency_ms=int((time.monotonic()-t0)*1000))"
SYSTEM_DESIGN.md:1184: "| `LLM_FALLBACK_MODELS` | Comma-separated LiteLLM model strings tried after repeated provider errors (LiteLLM `fallbacks`). The model actually used is stored in `llm_calls.model`. |"
SYSTEM_DESIGN.md:466-467: "  model              text NOT NULL,            -- full LiteLLM model string, e.g. 'vertex_ai/claude-haiku-4-5@20251001'" / "  provider           text NOT NULL,            -- LiteLLM provider prefix, e.g. 'vertex_ai', 'anthropic', 'gemini'"
SYSTEM_DESIGN.md:1232: "`provider = model.split(\"/\")[0]`"
```

**Why it matters.** Three inconsistencies in four lines. (1) `resolve_cost(resp, model)` is handed the REQUESTED model, so when a fallback fires, the LLM_PRICE_* override path prices the wrong model. (2) `resp.model` is whatever the provider echoes back; for the vertex_ai route that is the bare Anthropic/Gemini id, not a `<provider>/<model>` LiteLLM string, so the DDL comment "full LiteLLM model string" is violated on every row and `provider = model.split('/')[0]` applied to it yields the whole id as the provider. (3) caps are resolved per requested model, so structured_mode and cache support may not match the model that actually ran. The failure is invisible until a fallback fires in production, at which point the spend ledger and the health page both lie.

**Corrected claim (act on this, not the title).** SYSTEM_DESIGN.md:1225-1226 passes two different model values on adjacent lines: `LlmUsage.from_response(..., model=resp.model or model, ...)` records the model that actually answered, while `resolve_cost(resp, model)` is handed the requested model. resolve_cost's primary path (§5.6 line 1236) is `completion_cost(completion_response=resp)`, which keys off the response and is already correct; the mismatch only affects the branch selection — if the requested model is in LiteLLM's price map but a fallback model is not (or vice versa), the wrong pricing branch is chosen and the `cost_source='none'` stop-the-stage guard can be bypassed. Fix is one token: `resolve_cost(resp, resp.model or model)`. The other two parts of the original claim do not hold: the document never derives `llm_calls.provider` from `resp.model` (line 1232's `provider = model.split("/")[0]` is caps.py, keyed on the configured model string), and the capability/fallback mismatch is explicitly absorbed by line 1234 ("Pydantic validates ... native enforcement is an optimization, never the guarantee"), line 1333 (repair retry → `schema_invalid`) and line 1187 (caching error disables caching and retries once). Whether `resp.model` on the vertex_ai route lacks the `<provider>/` prefix is a V12/VERIFY item (BLUEPRINT.md:604), not a confirmed DDL-comment violation.

**Recommendation.** Store both: `requested_model` (the config string, used for caps, budget estimate and provider prefix) and `model` (resp.model, informational). Derive `provider` from the config string only, and pass the resolved model to resolve_cost — or drop the override path in favour of `completion_cost(completion_response=resp)`, which already keys off the response.

### F069 · Budget caps are arithmetically inconsistent: $0.50/day vs $10/month, and a $20 backfill under a $10 monthly cap

**Contradiction** · **PARTIAL** · BP §0.2 NFR-3, §13.2 vs SD §5.6 budget/backfill, §12 Phase 2 & 5 DoDs · found by the *scope-sequencing* reader

**Evidence**

```
BLUEPRINT.md:41 — "LLM: ≤ $10/month steady state (configurable hard cap enforced in-app regardless of provider), ≤ $20 one-time backfill (sequential; ~half that if a provider batch backend is used)".  BLUEPRINT.md:519-520 — "LLM_DAILY_BUDGET_USD=0.50" / "LLM_MONTHLY_BUDGET_USD=10" (0.50 × 30 = $15 > $10).  SYSTEM_DESIGN.md:1321 — "`spent_today = Σ cost_usd WHERE created_at ≥ today 00:00 IST`; same for month… if `spent + est > cap` → raise `BudgetExhausted` → stage exits".  SYSTEM_DESIGN.md:1327 — "`regthreads backfill --daily-budget 5` raises the cap for the run" (only the daily cap).  BLUEPRINT.md:415 — "LLM extraction running under $0.50/day" vs BLUEPRINT.md:456 — "monthly LLM spend projection ≤ $10 from llm_calls".
```

**Why it matters.** Two live failure modes. (1) Steady state: a run that respects the daily cap passes Phase 2 and blows the Phase 5 DoD; or the monthly cap silently kills extraction around day 20 of every month, which reads as an outage. (2) Backfill: a $20 backfill cannot finish under LLM_MONTHLY_BUDGET_USD=10 and there is no documented `--monthly-budget` override, so `backfill --daily-budget 5` halts at $10 mid-run with a `budget` alert and the Phase 5 backfill/backtest never completes.

**Corrected claim (act on this, not the title).** §5.6 does not say how the one-time backfill escapes the steady-state monthly cap. NFR-3 (BLUEPRINT.md:41) budgets "<= $10/month steady state" and "<= $20 one-time backfill" as separate lines, but the only documented override is `regthreads backfill --daily-budget N` (SYSTEM_DESIGN.md:1327, BLUEPRINT.md:449), which raises the daily cap only, while budget.check() also enforces the monthly cap (SYSTEM_DESIGN.md:1321) — so a sequential backfill stops at $10 with a budget alert. Editorial fix: one sentence in §5.6 saying the monthly cap is checked independently of `--daily-budget` and that a backfill is run with LLM_MONTHLY_BUDGET_USD raised for that month (NFR-3 already calls the cap configurable), mirrored in docs/runbook.md. The claimed $0.50/day vs $10/month arithmetic inconsistency is not a defect: the daily figure is a burst ceiling, the monthly cap binds, and exhaustion is an already-specified graceful degrade to rules-only with an 80% warning and a once-daily alert (SYSTEM_DESIGN.md:148, :1602), not a silent outage. Leave LLM_DAILY_BUDGET_USD at 0.50; no separate `purpose='backfill'` budget line is needed.

**Recommendation.** Set LLM_DAILY_BUDGET_USD=0.33 (≈$10/month) as the shipped default, and give `backfill` a `--monthly-budget` override alongside `--daily-budget` (or have backfill spend against a separate `purpose='backfill'` budget line excluded from the steady-state monthly cap). State in §5.6 which cap wins when both are set.

### F070 · langdetect has been unmaintained since 2021 and is non-deterministic by default

**Runtime risk** · **PARTIAL** · BP §1.1:127 / §9:231 · found by the *stack-deps* reader

**Evidence**

```
BLUEPRINT.md:127 — `  "langdetect>=1.0",`
BLUEPRINT.md:231 — `│   │   ├── language.py            # langdetect gate`
Retrieved https://pypi.org/pypi/langdetect/json on 2026-09-19: latest `1.0.9`, uploaded `2021-05-07T07:54:10`, `requires_python: null`, only wheel published is `langdetect-1.0.9-py2-none-any.whl` (a py2 tag), no `py.typed`, no `types-langdetect` on PyPI (HTTP 404).
Alternatives retrieved same day: `py3langid` 0.4.0 (2026-09-02, `>=3.10`) — already a trafilatura extra; `lingua-language-detector` 2.2.0 (2026-03-09, `>=3.12`).
```

**Why it matters.** Five years with no release, a py2 wheel tag, and no `requires_python` means no signal if it breaks on a future CPython. More concretely, langdetect's port seeds its RNG from the clock unless you call `DetectorFactory.seed = 0`, so the Hindi gate in `parse/language.py` can classify the same short RBI text differently on two runs — which quietly breaks §13.4-8 (stage idempotency) for any borderline document.

**Corrected claim (act on this, not the title).** Neither document specifies that langdetect's RNG must be seeded. §5 of SYSTEM_DESIGN (line 590) fixes the Hindi gate as "`langdetect` on first 2,000 chars must be `en`", and langdetect's port seeds from the clock unless `DetectorFactory.seed = 0` is set, so the gate is not reproducible by construction. Fix: `parse/language.py` sets `DetectorFactory.seed = 0` at import, with a unit test asserting a fixed input classifies identically across calls; record the one-line rule in SYSTEM_DESIGN §5 next to the 2,000-char gate. Two corrections to the original claim: (1) this does not break §13.4-8 as stated — invariant 8 is "running a stage twice produces no new rows" and parse is row-scoped to `text IS NULL` (SYSTEM_DESIGN.md:98, index at :250), so a parsed document is never re-classified; the only exposure is an unparsed row inside its 3-attempt retry budget, and on 2,000 chars of Devanagari the script signal is decisive anyway. (2) Swapping to py3langid is optional, not indicated: BLUEPRINT.md:123 pins bare `trafilatura>=1.12` with no extras, so py3langid would be a new dependency rather than one already present. Keeping langdetect with a seeded factory and a `# type: ignore[import-untyped]` for CI mypy is the smaller change.

**Recommendation.** Low priority, but swap to `py3langid` (deterministic, maintained, already in trafilatura's dependency graph). If langdetect is kept, `parse/language.py` must set `DetectorFactory.seed = 0` at import and a unit test must assert the same input classifies identically across calls.

---

## Phase 3

### F071 · current_effective_date rule is not total: withdrawals never clear it and 'settled' never fires when it is NULL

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

### F072 · One-field review freezes the whole event forever — and silently excludes it from embeddings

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

**Corrected claim (act on this, not the title).** `extraction_status='reviewed'` is terminal (SD:1520, SD:1337, BP:564), but extract-llm's input set is `rules_done` only (SD:100), and SD:147/SD:1333 deliberately leave LLM-failed events at `rules_done` with `needs_review=true` — exactly the rows that fill the `/review` queue (SD:1545). Reviewing one of those before extract-llm succeeds freezes it with no `summary` and no `key_changes`, which the digest (SD:1561+) and Atom feed (SD:1509) both render blank, and `key_changes` is not in the reviewable field list (SD:1517) so a human cannot supply it either. Fix: add `'reviewed'` to the extract-llm input set and have merge.py skip any field whose `extraction_meta[field].source == 'manual'` — the per-field provenance SD:1520 already writes — instead of gating on row status; state this as the field-level reading of BP §13.4-3, whose own title already says "reviewed fields". Keep `'reviewed'` in the enum and keep SD:1337's re-extraction protection, now enforced per field. Separately, re-embed an event when review changes its `summary`, since SD:101 only embeds rows "without embedding". The claim's stronger assertions — that reviewed events never get an `event_embeddings` row and so vanish from vector search and all §6.1/§6.6 edges, and that the EXTRACTION_VERSION re-extraction no-op is a bug — do not hold: embed runs every 15 min on `rules_done`, so the embedding almost always predates human review (the real issue is staleness), and not overwriting reviewed fields on re-extraction is the invariant's stated purpose.

**Recommendation.** Stop overloading `extraction_status`. Keep the pipeline status as-is on review and record human provenance per field, which §7 already does: `extraction_meta[field] = {source:'manual', reviewer}` plus the `reviews` rows. Change invariant §13.4-3 to "extract-* stages never overwrite a field whose `extraction_meta[field].source == 'manual'`" (field-level, which is what "Rules never overwrite reviewed *fields*" already says in its own title), and delete `'reviewed'` from the status enum or reserve it for an explicit "fully signed off" action. At minimum, add `'reviewed'` to the extract-llm and embed input sets with a field-level guard.

### F073 · RRF fusion is underspecified: candidate depth, rank base, missing ranks, filter order, tie-breaks

**Ambiguity** · **PARTIAL** · SD §7 (/api/v1/search) · found by the *api-digest-ops* reader

**Evidence**

```
SYSTEM_DESIGN.md:1495 — "# RRF: score = Σ 1/(60 + rank_fts) + 1/(60 + rank_vec); FTS via websearch_to_tsquery('english', q);"
SYSTEM_DESIGN.md:1496 — "  # vector via fastembed(q) cosine top-50"
SYSTEM_DESIGN.md:1493 — "Query: q (required), limit (default 20, max 100), since, until, vertical, issuer"
```

**Why it matters.** Five decisions are left open and each changes the result set: (1) the FTS candidate depth is not given while the vector side is capped at top-50 — unbounded FTS plus top-50 vector is a different ranking from top-50/top-50; (2) ranks are not stated as 0- or 1-based, which shifts every score; (3) what happens when a document appears in only one list is not stated — treating the missing rank as ∞ (contribute 0) versus as `len(list)+1` produces different orderings, and the formula as literally written ("Σ ... + ...") implies both terms always exist; (4) whether `since/until/vertical/issuer` are applied inside each retrieval or after fusion is not stated — filtering after a top-50 vector fetch can return far fewer than `limit` results for a narrow filter; (5) no tie-break, so pagination/ordering is nondeterministic for equal scores, and `matched: fts|vector|both` has no defined derivation once a missing rank is allowed.

**Corrected claim (act on this, not the title).** SD §7 /search leaves one value unspecified: the FTS candidate depth, while the vector side is pinned at top-50 (SD:1496). Fix editorially by extending the existing comment — cap the FTS side at the same top-50 and state that the §7 filters (since/until/vertical/issuer) are applied inside both queries, with `published_at DESC, id DESC` as the tie-break. The other four claimed gaps are not defects: missing-rank semantics and the derivation of `matched` are already fixed by `matched: fts|vector|both` at SD:1494 (standard RRF sums only over lists where the id appears); ranks are 1-based by the published RRF definition and the base is inert at k=60; and /search paginates by `limit`, not a cursor, so there is no ordering-stability problem. Do not move k=60 into config/linking.yaml — SD:1365 scopes that file to §6.1 link thresholds — and do not change the specified top-50 vector depth without an ADR.

**Recommendation.** Pin it: retrieve top-100 from each side with the §7 filters applied inside both SQL queries; ranks 1-based; a document missing from a list contributes 0 (no term); `score = Σ over lists present 1/(60 + rank)`; tie-break `published_at DESC, id DESC`; `matched` = which of the two candidate sets contained the id. Put `k=60` in `config/linking.yaml` alongside the other tunables.

### F074 · §7 payloads reference fields with no table or column in §3 (effective_date_history, link note)

**Contradiction** · **PARTIAL** · SD §7 vs SD §3.2 · found by the *api-digest-ops* reader

**Evidence**

```
SYSTEM_DESIGN.md:1488 — "  effective_date_history: [{date, set_by_event_id, set_at}]"
SYSTEM_DESIGN.md:1526 — "Request: {src_event_id, dst_event_id, link_type, confidence (default 1.0), note}"
SYSTEM_DESIGN.md (threads DDL, §3.2) — "  current_effective_date                  date,\n  current_effective_date_source_event_id  uuid,"
SYSTEM_DESIGN.md (event_links DDL, §3.2) — "  evidence     jsonb NOT NULL DEFAULT '{}',    -- {\"matched_ref\":\"RBI/2025-26/28\",\"cosine\":0.83,\"delta_days\":12}"
```

**Why it matters.** `threads` stores only the *current* effective date and its source event — there is no history table and no column that records when it was set, so `ThreadDetail.effective_date_history` cannot be served at all. Since §13.4-1 forbids ad-hoc SQL outside `db/repo/*` and §12 Phase 0 says "Alembic 0001_initial = §3 verbatim", the implementer either drops the field from the response (breaking §7) or invents a table in Phase 3 that is not in the migration that Phase 0 froze. `event_links.note` has the same problem in miniature — there is no `note` column, only `evidence jsonb`.

**Corrected claim (act on this, not the title).** §7 names two payload fields whose mapping to §3 is left unstated — ThreadDetail.effective_date_history (SD:1488) and POST /links `note` (SD:1526) — but both are servable with no DDL change, so the fix belongs in §7, not §3. effective_date_history is derivable from thread_members (SD:418-426) joined to events over exactly the member set §6.6 already scans (SD:1415-1417: role ∈ {root, amendment, extension}, effective_date_kind ∉ {unknown, not_applicable}), ordered by published_at: date = events.effective_date, set_by_event_id = events.id, set_at = thread_members.added_at. A stored thread_effective_dates table would be the wrong design, since `threads rebuild` (SD:1420) and POST /threads/{id}/split recompute threads from scratch and BLUEPRINT.md:428 requires rebuild idempotence — an append-only history would go stale after either. `note` on POST /links should be specified as evidence = {"note": ...} with origin='manual' (link_origin enum, SD:178). §12 Phase 3's "extension moves current_effective_date" (BLUEPRINT.md:427) needs only the existing threads column and is not evidence for a history table.

**Recommendation.** Add `thread_effective_dates (thread_id, effective_date, set_by_event_id, set_at)` to the §3 DDL (it is also what §6.6's "extensions move current_effective_date" needs for the Phase 3 DoD "extension moves current_effective_date ... in one real case"), and specify that `POST /links` stores `note` as `evidence = {"note": ...}`.

### F075 · thread_merges.survivor_id ON DELETE CASCADE destroys the merge audit trail that `threads rebuild` is supposed to leave behind

**Runtime risk** · **PARTIAL** · SD §3.2 vs SD §2.5 / §6.6 · found by the *ddl* reader

**Evidence**

```
SYSTEM_DESIGN.md:431-432 — `  survivor_id uuid NOT NULL REFERENCES threads(id) ON DELETE CASCADE,` / `  absorbed_id uuid NOT NULL,                   -- deleted thread; kept for audit`
SYSTEM_DESIGN.md:149 — `- Thread merges are logged in `thread_merges (survivor_id, absorbed_id, reason, at)` so a bad merge can be inspected and reverted with `regthreads threads split`.`
SYSTEM_DESIGN.md:1418 — ``regthreads threads rebuild` recomputes everything from scratch with union-find over strong edges (used after threshold changes and in the backtest).`
SYSTEM_DESIGN.md:1405 — `          log thread_merges(reason=via_link_id); refuse the merge if survivor.member_count + Σ others > 60 → keep separate, alert 'merge_refused'`
```

**Why it matters.** `absorbed_id` deliberately has no FK so the audit survives the absorbed thread's deletion — but `survivor_id` cascades, so the row dies with the *survivor* instead. Two routine operations delete survivors: (a) a survivor that is itself later absorbed by an older thread in a subsequent merge (§6.6 picks 'oldest by created_at', so any thread can become an absorbee), and (b) `threads rebuild`, which by definition drops and recreates every thread row and is run 'after threshold changes and in the backtest' — i.e. exactly when you most want the history of what merged into what. The §11.4 backtest report ('merges refused, threads > 20 members (over-merging candidates)') and the §2.5 promise that a bad merge 'can be inspected and reverted' both evaporate on the first rebuild, and there is no error to notice it by.

**Corrected claim (act on this, not the title).** `thread_merges` is internally inconsistent about audit durability: `absorbed_id` is deliberately FK-free ("kept for audit"), but `survivor_id` is `REFERENCES threads(id) ON DELETE CASCADE` (SD:431-432). Because §6.6 picks the survivor as the oldest thread in the *currently connected* set, a past survivor can itself be absorbed later, and that merge's audit row is silently deleted with it. Fix: make `survivor_id uuid NOT NULL` with no FK plus a plain index, matching `absorbed_id`. Scope correction: this does not affect the §11.4 backtest report (its "merges refused" figure comes from the `merge_refused` alert, since a refused merge writes no `thread_merges` row, and "threads > 20 members" from `threads.member_count`), and it does not break the §2.5 revert path (`POST /api/v1/threads/{id}/split` takes explicit `event_ids` and never reads `thread_merges`). The `threads rebuild` argument is unsupported: the docs never say rebuild deletes thread rows, and after a full rebuild the old merge rows would dangle on both sides anyway. The defect is a latent audit gap in merge chains, worth one DDL line, not a loss of the backtest or revert capability.

**Recommendation.** Drop the FK on `survivor_id` as well (match `absorbed_id`: `survivor_id uuid NOT NULL` with no REFERENCES, plus a plain index), or change it to `ON DELETE SET NULL` with the id also copied into `reason` jsonb. `thread_merges` is an append-only audit log; it should not have referential dependencies on the mutable table it audits.

### F076 · Thread roots are whoever was ingested first and are never re-rooted; role() precedence means most roots are not labeled 'root'

**Runtime risk** · **PARTIAL** · SD §6.6 vs SD §3.3 invariants, SD §7 ThreadDetail, SD §8.1, BP §11.4 · found by the *invariants* reader

**Evidence**

```
SD:1402 "    if |N| == 0: create thread(root=E, title=E.title)" -- SD:1406 "    role(E) = {extension:'extension', amendment:'amendment', withdrawal:'withdrawal', clarification:'clarification'}[E.change_type]" and SD:1408 "              or 'company_response' if source_type=exchange/company or 'root' if E is thread root else 'related'" -- SD:1417 "    current_effective_date_source_event_id accordingly, title = root title, summary_stale = true," -- SD:1486 "Response 200: ThreadDetail = ThreadSummary + root: EventSummary," -- SD:536 "(2) A non-fact event never has role `root` ... (3) `threads.root_event_id` is a fact-source event." -- BP:366 "grouped by month of the root's `published_at`"
```

**Why it matters.** The change_type lookup is evaluated before the 'root' test, so an extension circular that arrives before its base document creates a thread whose only member has role 'extension' and whose title is the extension's title; when the base circular is ingested later it joins with role 'related', and §6.6 has no re-root step. Every downstream consumer reads the wrong thing: the digest heading and thread page title are "Extension of timeline for ...", recompute's current_effective_date considers only roles {root, amendment, extension} so a base circular joining late never contributes its own date, and §11.4's backtest buckets threads by the wrong month. On live data (where the base document predates the system) and on any backfill that is not strictly chronological, this is the normal case, not the edge case.

**Corrected claim (act on this, not the title).** SYSTEM_DESIGN §6.6 fixes `threads.root_event_id` at the first-arriving fact event (SD:1402) and specifies no re-root, and its `role()` fall-through (SD:1406–1408) tests `'root' if E is thread root` last, after the change_type mapping, the press_release→'announcement' branch, the NPCI→'implementation' branch and the exchange→'company_response' branch. The concrete defect is that §6.6 cannot produce §6.7's own illustrative thread (SD:1425–1429), where the day-0 press release is 'announcement' and the day 0–14 circular is 'root': `announces` at 0.85 is a strong edge and a press release is a fact source, so the PR creates the thread, keeps root_event_id, and the circular joins as 'related'. Everything keyed off the root then reads from the wrong event — `title = root title` (SD:1417), the digest heading and `t.root.summary` (SD:1559, :1565), ThreadDetail.root (SD:1486) and BP:366's month bucket. The same happens when an extension or an NPCI implementation circular is ingested before its base document.

Two parts of the original claim should be dropped: the current_effective_date consequence is essentially harmless (SD:1415 takes the *latest-published* member with role ∈ {root, amendment, extension}, and SD:1416 states the extension is meant to override the root, so a late-joining older base circular's date should lose anyway — only the unknown-effective-date fallback is affected), and this is not "the normal case on live data", since a base document that predates the system is never ingested and no late join occurs.

Fix: state in §6.6 that after each membership change the thre […]

**Recommendation.** Evaluate 'root' first: role(E) = 'root' if E.id == thread.root_event_id, else the change_type mapping, else the rest. Add a re-root rule to recompute: root_event_id = the earliest-published fact member whose change_type is 'new' (falling back to earliest-published fact member), update title from it, and add role='root'/'related' to {root, amendment, extension} in the current_effective_date scan so a late-arriving base document is honored.

### F077 · `threads rebuild` mints new thread UUIDs, so it is not idempotent and destroys summaries and permalinks

**Contradiction** · **PARTIAL** · SD §6.6 vs BP §13.4-8, BP §12 Phase 3 DoD, SD §7 DELETE /links, SD §3.2 threads · found by the *invariants* reader

**Evidence**

```
BP:567 (§13.4-8) "8. **Every stage is idempotent.** Running any CLI stage twice in a row produces no new rows (tested in `test_pipeline_end_to_end.py`)." -- SD:1420 "`regthreads threads rebuild` recomputes everything from scratch with union-find over strong edges (used after threshold changes and in the backtest)." -- SD:265 "  id                                      uuid PRIMARY KEY DEFAULT gen_random_uuid()," -- BP:428 "in one real case; `threads rebuild` is idempotent (same result twice)." -- SD:1532 "Response 204; triggers `threads rebuild` for the affected thread(s)" -- SD:104 "| **thread-summary** | threads with stale summary, ≤1 regen/thread/day | `threads.summary`, `llm_calls` | `summary_version` | every 60 min |"
```

**Why it matters.** "From scratch" over a table whose PK defaults to gen_random_uuid() produces a different id for the same component on every run, so rebuild creates rows rather than producing none, /threads/{id} links in already-sent digests and the Atom feed 404, thread_merges.survivor_id FKs dangle, and every thread's LLM-written summary and summary_version are discarded and re-paid for out of the daily budget. DELETE /api/v1/links triggers this on an ordinary UI action. Phase 3 DoD asserts the opposite without saying what "same result" means (same ids, or same partition?).

**Corrected claim (act on this, not the title).** SD §6.6 (SD:1420) specifies `threads rebuild` only as "recomputes everything from scratch with union-find over strong edges" and never says whether existing `threads.id` values are preserved. Because `threads.id` defaults to `gen_random_uuid()` (SD:265), the literal delete-and-reinsert reading re-mints thread ids on every run, which would violate the idempotence requirement stated twice in the blueprint (BP:567 §13.4-8, BP:428 Phase 3 DoD) and would drop each thread's `summary`/`summary_version` (SD:257-258) for regeneration out of the daily budget, break the `/threads/{id}` links already frozen into sent digests (`digests.content_md`, SD:1559), and cascade-delete the `thread_merges` audit rows via `survivor_id ... ON DELETE CASCADE` (SD:431). This is an under-specification, not a contradiction: SD's own `summary_stale` mechanism (SD:1341), the "survivor = oldest by created_at" merge rule (SD:1404) and the thread-scoped rebuild on DELETE /links (SD:1532) all imply identity-preserving recompute. The Atom feed is unaffected — it links `/events/{id}`, not threads (SD:1510). Fix: state in SD §6.6 that rebuild computes components into a temp structure and reconciles onto existing rows (reusing the existing thread with the most members in each component, ties broken by oldest `created_at`, logging `thread_merges` for absorbed threads, inserting only for components with no existing row, deleting only threads left empty, and preserving `summary`/`summary_version` while setting `summary_stale=true` only when membership changed), and sharpen BP:428 to "running rebuild twice inserts n […]

**Recommendation.** Make rebuild identity-preserving: compute components into a temp structure, then for each component reuse the existing thread row whose root_event_id (or oldest member) matches, update its membership in place, and only insert a thread when no existing row maps to that component. Delete only threads left with zero members. Define Phase 3 DoD as "running rebuild twice inserts no threads rows and leaves thread_members byte-identical", and keep threads.summary/summary_version unless membership actually changed.

### F078 · 'merge_refused' is not a value of alert_kind, and refused merges are recorded nowhere the backtest can read

**Contradiction** · **PARTIAL** · SD §6.6:1405 vs §3.1:183 / §3.2 thread_merges vs BP §11.4:366 · found by the *links-threads* reader

**Evidence**

```
SYSTEM_DESIGN.md:1405 "refuse the merge if survivor.member_count + Σ others > 60 → keep separate, alert 'merge_refused'"
SYSTEM_DESIGN.md:183 "CREATE TYPE alert_kind AS ENUM ('staleness','fetch_error','parse_failure','budget','digest_failure','circuit_open');"
SYSTEM_DESIGN.md:429-434 "CREATE TABLE thread_merges (" / "  survivor_id uuid NOT NULL REFERENCES threads(id) ON DELETE CASCADE," / "  absorbed_id uuid NOT NULL,                   -- deleted thread; kept for audit" / "  reason jsonb NOT NULL,"
BLUEPRINT.md:366 "Also report: pending references unresolved, merges refused, threads > 20 members (over-merging candidates)."
```

**Why it matters.** The INSERT into alerts fails at runtime with invalid input value for enum alert_kind — a hard error in the thread stage exactly when a giant component forms, i.e. the case the guardrail exists for. And thread_merges only records merges that happened, so "merges refused" in the §11.4 backtest report has no data source at all; an implementer either adds an unplanned table/column or silently drops that line of the Phase 5 DoD.

**Corrected claim (act on this, not the title).** SYSTEM_DESIGN §6.6 (line 1405) raises alert 'merge_refused', but that value is missing from the alert_kind enum in §3.1 (line 183) and from the §8.2 alert catalogue (lines 1599-1603), so an implementer transcribing the §3 DDL into 0001_initial.py per BLUEPRINT §13 gets an invalid-enum error the first time a merge is refused. Fix: add 'merge_refused' to alert_kind and list it in §8.2. BLUEPRINT §11.4's "merges refused" then has its data source — `alerts WHERE kind='merge_refused'` — and needs no new table or column; the only caveat worth recording is that the §8.2 fingerprint dedupes to one alert per day, so §11.4 should either count from the alert message or the backtest should recount oversized components during `threads rebuild`. Do not store refusals in thread_merges: §2 (line 149) and invariant (2) at line 536 define that table as merges that actually happened and are revertible via `threads split`.

**Recommendation.** Add 'merge_refused' to the alert_kind enum in 0001_initial, and record refusals as rows in thread_merges with survivor_id = the would-be survivor, absorbed_id = the refused thread, and reason {"refused": true, "via_link_id": …, "combined_size": N} — then the backtest reads refusals with `WHERE reason->>'refused' = 'true'` and no new table is needed.

### F079 · API promises `effective_date_history` but nothing stores a history

**Contradiction** · **PARTIAL** · SD §7:1488 vs §3.2 threads / §6.6:1417 · found by the *links-threads* reader

**Evidence**

```
SYSTEM_DESIGN.md:1488 "  effective_date_history: [{date, set_by_event_id, set_at}]"
SYSTEM_DESIGN.md:254-255 "  current_effective_date                  date," / "  current_effective_date_source_event_id  uuid,"
SYSTEM_DESIGN.md:1417 "current_effective_date_source_event_id accordingly, title = root title, summary_stale = true,"
```

**Why it matters.** threads keeps only the current value and its source event, and recompute() overwrites both on every membership change; no table records prior values or when they changed (reviews is event/field scoped, thread_merges is merge scoped). The ThreadDetail response and the timeline page that pins the effective date (§6.7:1434) cannot be built as specified, and the Phase 3 DoD "extension moves current_effective_date … in one real case" has no audit trail to show it happened.

**Corrected claim (act on this, not the title).** SYSTEM_DESIGN §7 (line 1488) lists `effective_date_history: [{date, set_by_event_id, set_at}]` in ThreadDetail, but no section says how it is produced: `threads` (§3.2, lines 249-267) stores only `current_effective_date` and `current_effective_date_source_event_id`, recompute() (§6.6, lines 1415-1417) overwrites both on every membership change, and no table records prior values. This is a gap, not a contradiction — the history is derivable at read time by folding the §6.6 rule over fact members ordered by (published_at, id) and emitting an entry whenever the value changes, using thread_members.added_at (line 424) or the member's published_at as `set_at` (§7 should state which). Fix by adding that one derivation sentence to §7, or by dropping the field; no new table is needed. The claim's two supporting arguments are wrong: the §6.7 timeline (line 1434) pins the *current* effective date, not a history, and the Phase 3 DoD (BLUEPRINT:426-427) is satisfied by observing the column change, so neither is blocked.

**Recommendation.** Either derive the history at read time — it is a pure function of the members: ordered fold over fact members by (published_at, id) emitting {date, set_by_event_id, set_at: member.published_at} whenever the value changes — and say so in §7, or drop effective_date_history from ThreadDetail. Deriving it is preferable: it needs no table and stays correct after re-extraction and rebuild.

### F080 · Merge survivor tie-break "oldest by created_at" is not a total order, and roles are not recomputed after a merge

**Ambiguity** · **PARTIAL** · SD §6.6 vs §3.2 threads · found by the *links-threads* reader

**Evidence**

```
SYSTEM_DESIGN.md:1404 "else: survivor = oldest by created_at; move members of the others into survivor; delete others;"
SYSTEM_DESIGN.md:263 "  created_at                              timestamptz NOT NULL DEFAULT now(),"
SYSTEM_DESIGN.md:1406-1408 "role(E) = {extension:'extension', …}[E.change_type] … or 'root' if E is thread root else 'related'"
SYSTEM_DESIGN.md:534 "(2) A non-fact event never has role `root` and never appears in `thread_merges` reasons. (3) `threads.root_event_id` is a fact-source event."
```

**Why it matters.** `now()` in Postgres is the transaction timestamp, so every thread created inside one pipeline tick or one rebuild transaction shares an identical created_at — "oldest by created_at" then picks an arbitrary row and the merge is non-deterministic, which defeats the Phase 3 idempotency DoD. Separately, role is computed only for the event being assigned (role(E)); members moved from an absorbed thread keep the roles they were given there, so the survivor ends up with two or more thread_members rows carrying role='root' while threads.root_event_id names only one of them. current_effective_date (§6.6:1415) then reads a stale 'root' member's effective_date from the absorbed thread.

**Corrected claim (act on this, not the title).** SD §6.6 leaves two merge details under-specified. (1) SYSTEM_DESIGN.md:1404 "survivor = oldest by created_at" has no secondary sort key, and threads.created_at defaults to now() (SYSTEM_DESIGN.md:264), which is the transaction timestamp — threads created in one thread-stage transaction tie, so the surviving thread id/root_event_id is arbitrary. Fix: order by (created_at, id). This does not defeat the Phase 3 idempotency DoD (BLUEPRINT.md:569 is "no new rows on re-run" and BLUEPRINT.md:428 covers `threads rebuild`, which SYSTEM_DESIGN.md:1420 defines via union-find, not this rule). (2) The merge step moves members without re-running role assignment, and recompute() (SYSTEM_DESIGN.md:1410-1418) does not list roles, so the absorbed thread's root member keeps role='root' while threads.root_event_id names the survivor's root. No §3.2 invariant is violated (SYSTEM_DESIGN.md:536 invariants (2) and (3) concern non-fact events and root_event_id only), and current_effective_date is not stale — SYSTEM_DESIGN.md:1415 picks the latest-published member among {root, amendment, extension}, which is the intended rule. The real effect is an ambiguous timeline label (§6.7 renders the role) and an unspecified demotion. Fix: state in §6.6 that a moved member holding role='root' is re-roled by the role(E) formula (typically 'related'), and add the tiebreak.

**Recommendation.** Make the survivor the thread whose root event has the earliest (published_at, id) — a total order independent of insertion timing — and re-run role assignment for every member of the survivor inside recompute(thread), demoting any non-root member that held role 'root' to 'related' (or its change_type role). Add the assertion "exactly one member per thread has role='root' and its event_id = threads.root_event_id" to the integration tests §13.5 already demands for every §6.6 rule.

### F081 · Merging threads that share a leaf violates thread_members PRIMARY KEY; no conflict or detach rule exists

**Contradiction** · **PARTIAL** · SD §6.6 vs §3.2 thread_members / §3.3 invariant 1 · found by the *links-threads* reader

**Evidence**

```
SYSTEM_DESIGN.md:1412 "attach to top-1 always; also to top-2 if conf ≥ 0.6 (a story can cover two threads)"
SYSTEM_DESIGN.md:1404 "survivor = oldest by created_at; move members of the others into survivor; delete others;"
SYSTEM_DESIGN.md:418-425 "CREATE TABLE thread_members (" / "  thread_id uuid NOT NULL REFERENCES threads(id) ON DELETE CASCADE," / "  event_id uuid NOT NULL …" / "  role member_role NOT NULL," / "  PRIMARY KEY (thread_id, event_id)"
SYSTEM_DESIGN.md:534 "(1) A fact-source event has at most one `thread_members` row and `events.thread_id` equals it."
```

**Why it matters.** An editorial item legitimately sits in two threads (top-1 and top-2). When those two threads later merge, "move members of the others into survivor" issues an UPDATE/INSERT that collides on PRIMARY KEY (thread_id, event_id) — the merge transaction aborts, and nothing in §6.6 says which row wins or how role/confidence/attached_via_link_id are combined. The same gap exists on re-runs: the leaf branch never deletes stale memberships, so as new edges arrive a leaf accumulates 3, 4, N thread_members rows, breaking the stated "a story can cover two threads" cap and making events.thread_id flap between runs (which also breaks invariant 8's "running it twice creates no new rows"). §3.3 invariant 1 is only stated for fact events, so the non-fact multi-thread case is completely unspecified for the DB.

**Corrected claim (act on this, not the title).** SD §6.6 leaves non-fact thread membership underspecified against the thread_members PRIMARY KEY (thread_id, event_id) at SD:425. The leaf branch (SD:1412) lets one editorial/community event hold rows in two threads, but §3.3 invariant 1 (SD:536) bounds membership only for fact-source events, and the merge branch (SD:1404) says to "move members of the others into survivor" without saying how to handle a member already present in the survivor — the naive UPDATE collides on the primary key, and role/confidence/attached_via_link_id reconciliation is unstated. Separately, the leaf branch never removes a superseded membership, so as new edges arrive a leaf can exceed the doc's own "a story can cover two threads" cap; this is not a violation of invariant 8, which only requires that rerunning a stage with unchanged input adds no rows, and SD:103's reference to "membership uniqueness invariants (§6.6)" points at a rule §6.6 never states. Fix: state the leaf branch as a full replace in one transaction (delete E's thread_members rows, insert top-1 and top-2-when-conf>=0.6, tie-break by a deterministic key, set events.thread_id = top-1), specify the merge move as ON CONFLICT (thread_id, event_id) DO UPDATE keeping the higher confidence and its attached_via_link_id, and extend §3.3 invariant 1 with an explicit bound of at most two memberships for non-fact events.

**Recommendation.** Specify the leaf branch as a full replace inside one transaction: delete all thread_members rows for E, then insert the computed top-1 (and top-2 when conf ≥ 0.6), ordered by (confidence DESC, target thread root published_at ASC, thread id) to break confidence ties; set events.thread_id to top-1. In the merge, move members with ON CONFLICT (thread_id, event_id) DO UPDATE keeping the higher confidence and its attached_via_link_id. Add a code-enforced check that a fact event has exactly one membership and a non-fact event at most two.

### F082 · Thread root is whichever event arrived first, not the authoritative doc — §6.7 assumes the opposite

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

**Corrected claim (act on this, not the title).** SD §6.6 never re-roots a thread: `root` is fixed at creation time (SD:1402) and `threads rebuild` (SD:1420) is specified only as union-find over strong edges, so which member is root depends on assignment order within a batch — yet BLUEPRINT:428 requires rebuild to be idempotent and §6.7's table (SD:1427) assumes the circular holds role `root` while the press release holds `announcement`. Because the role expression (SD:1408) tests `press_release` before `E is thread root`, a PR-created thread has a root_event_id whose member role is `announcement` and no member with role `root` at all; `title = root title` (SD:1417) then yields RBI's generic "Statement on Developmental and Regulatory Policies", and the circular, demoted to `related`, is excluded by the `role ∈ {root, amendment, extension}` filter (SD:1415) so current_effective_date stays null.

Two corrections to the original claim: (1) the stated cause is wrong — §6.3 (SD:1386) creates the `announces` edge only while processing a new press_release against circulars already in the DB, so the edge only forms circular-first, which produces §6.7's table; the real hazard is undefined intra-batch ordering, not publication order. (2) The doc already states a rooting convention the claim contradicts: SD:1536 roots a split thread "on the earliest fact event among them".

Minimal fix: make root a recomputed property inside `recompute(thread)`, using the rule the doc already commits to at SD:1536 — earliest-published fact member, ties broken by events.id — and move the `'root' if E is thread root` test to the front of the role expre […]

**Recommendation.** Make root selection a recomputed property, not an arrival accident: root = the earliest-published fact member whose doc_kind ∈ {circular, master_direction, master_circular, notification, draft}, falling back to the earliest-published fact member, ties broken by events.id; recompute root_event_id, title and all member roles inside recompute(thread) on every membership change (so §6.6 and §6.7 agree and rebuild reproduces it). Separately, drop the role filter from current_effective_date and use the latest-published fact member with effective_date_kind ∉ {unknown, not_applicable}, excluding role 'company_response'/'editorial'/'community'.

### F083 · `events.supersedes_event_id` is never written by any rule in §5 or §6, duplicating the `supersedes` edge

**Ambiguity** · **PARTIAL** · SD §3.2:286 vs §6.1:1357 / §6.6:1396 · found by the *links-threads* reader

**Evidence**

```
SYSTEM_DESIGN.md:286 "  supersedes_event_id       uuid REFERENCES events(id),"
SYSTEM_DESIGN.md:1357 "| `supersedes` | new → old | rule | 0.90 | phrase `in supersession of <ref>`; or refs listed in a Master Direction/Circular rescission appendix |"
SYSTEM_DESIGN.md:1396 "and not (`link_type='supersedes'` with `src.doc_kind ∈ {master_direction, master_circular}`)"
```

**Why it matters.** Supersession has two representations and only one has a creation rule. No section says who sets supersedes_event_id, what it means when a Master Direction rescinds twenty circulars (the column holds one uuid), or whether the API/UI should read it. An implementer either leaves it permanently NULL (dead column, but the /events detail contract at SYSTEM_DESIGN.md:1470 never exposes it, so nothing notices) or populates it from the first supersedes edge and creates a second source of truth that the master-document exclusion in §6.6 does not apply to — so a Master Direction's rescission of an old circular leaks back into thread logic through the column even though invariant §13.4-6 forbids exactly that.

**Corrected claim (act on this, not the title).** `events.supersedes_event_id` (SYSTEM_DESIGN.md:286) is the only occurrence of that identifier in SYSTEM_DESIGN.md, BLUEPRINT.md and CLAUDE.md: no §5 rule, §5.6 merge field, §6 linking step or §7 response writes, reads or explains it, while supersession is fully specified as an `event_links` row (§6.1:1357, §5.1:1129) and surfaced only through EventDetail `links[]` (:1470). It is therefore a dead column that alembic 0001 (BLUEPRINT §13:555) will create and nothing will populate, and it cannot represent a Master Direction rescinding many circulars. The fix is editorial: drop it from the §3.2 events DDL and keep supersession only in `event_links`, or annotate it in the §3.3 notes table the way other denormalizations are annotated at :533 and state that it mirrors the single highest-confidence non-master `supersedes` edge and is written only by link/citations.py. The claim's further assertion that populating it would leak master-document supersession into thread logic and breach invariant §13.4-6 is not supported: §6.6 (:1396-1420) and `threads rebuild` operate on `event_links` strong edges and never read any events supersession column.

**Recommendation.** Drop `supersedes_event_id` from the events DDL and keep supersession only as `event_links` rows, where the master-document exclusion in §6.6 applies uniformly and a one-to-many rescission is representable. If it is kept for UI convenience, state that it mirrors the single highest-confidence non-master `supersedes` edge and is written only by link/citations.py.

### F084 · `threads rebuild` (union-find) cannot reproduce incremental state, and "idempotent" is undefined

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

**Corrected claim (act on this, not the title).** SD §6.6 underspecifies `threads rebuild`: it says only "union-find over strong edges" (SYSTEM_DESIGN.md:1420), which gives plain connected components with (i) no counterpart to the >60-member merge refusal of the incremental path (:1405) even though BP §11.4 (BLUEPRINT.md:366) expects a rebuild to report "merges refused", (ii) no specified edge iteration order, which the cap makes outcome-relevant, and (iii) no rule for choosing each component's root, although threads.root_event_id is NOT NULL (:252), title derives from it (:1417) and invariant (3) (:536) requires a fact event. Fix in §6.6: state the edge ordering (e.g. sort strong edges by src.published_at, src.id, dst.id) and apply the 60-member cap during that union in that order, and state the root rule for a computed component — reusing the split endpoint's existing convention, "the earliest fact event among them" (:1536), is sufficient. Idempotence itself is NOT undefined and rebuild does not churn thread ids: BP §13.4 invariant 8 (BLUEPRINT.md:569, CLAUDE.md:37) already defines every stage's idempotence as "running twice produces no new rows", which requires rebuild to reconcile components onto existing threads in place rather than recreate them, so the BP:428 DoD is testable as written once the ordering/cap/root rules above are pinned down.

**Recommendation.** Define rebuild as: sort strong edges by (src published_at, src id, dst id) and union in that order, applying the size cap deterministically; derive each component's root by the rule in finding 1; then reconcile rather than recreate — match each computed component to the existing thread that holds its root event and update it in place, creating a thread only for components with no existing home. Define the DoD test as "rebuild; snapshot (thread_id, event_id, role) plus threads.root_event_id; rebuild; assert equal".

### F085 · `threads split` cannot revert a merge: the absorbed membership is deleted and the strong edge re-merges on the next tick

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

**Corrected claim (act on this, not the title).** SYSTEM_DESIGN §2.5:149 names the wrong command as the bad-merge revert path. `POST /threads/{id}/split` (§7:1536) moves members but leaves the causing strong edge in place, so the split is not durable against `threads rebuild` (§6.6:1420), which Phase 5 backfill (BP:449) and `DELETE /links/{id}` (§7:1532) both invoke. The durable revert already exists in the spec and needs no schema change: `thread_merges.reason` records `via_link_id` (§3:429-435), and deleting that link triggers a rebuild whose union-find restores the pre-merge partition. Fix is editorial: reword §2.5:149 to "inspected via `thread_merges.reason.via_link_id` and reverted by deleting that link, which triggers a rebuild; `threads split` is for partitioning a thread no single bad edge explains", and have the Phase 5 runbook bad-merge entry (BP:455) spell out that order. Reject the claim's schema proposals (`moved_event_ids`, `link_overrides`/confidence-zero suppression) as unnecessary. One residual worth a runbook line: after DELETE, a re-extract that re-derives the same reference can recreate the edge — `link_origin` has 'manual' (§3:178) but no negative override.

**Recommendation.** Store the moved member ids in thread_merges.reason ("moved_event_ids": [...]) so split can be driven from the audit row, and give the split durability: record the operator's decision as a suppression row (e.g. a `link_overrides` row, or set the offending event_links.confidence to 0 with origin='manual') and have both assign() and rebuild skip suppressed edges. Without a suppression record, document that split requires DELETE /api/v1/links/{id} first and make the endpoint say so.

### F086 · config/linking.yaml has no specified content, and the 0.8 strong threshold is hardcoded in a DDL partial index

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

**Corrected claim (act on this, not the title).** Two separable editorial gaps, not a contradiction. (a) `config/linking.yaml` is referenced at SD:1365, BP:189, BP:422 and BP:453 but never shown as a YAML sample, unlike the four other config files; its values are fully determined by the §6.1 table (SD:1352-1363), so only the key names are unspecified — add a keyed example under §6.1. (b) The strong-edge threshold 0.8 is duplicated in the DDL partial index (SD:416) and the §6.6 definition (SD:1396) with no cross-reference, so the two can drift; SD:1365's "tuned without code changes" scopes to the §6.1 edge-creation thresholds, not to §6.6's strong_min, and because a partial index is only an optimization, lowering strong_min degrades index coverage without breaking correctness or requiring a migration. Replacing it with `CREATE INDEX event_links_strong_idx ON event_links (src_event_id, dst_event_id, link_type, confidence)` (no WHERE) is a reasonable cleanup that also carries the link_type filter §6.6 needs. The proposed startup assert "strong_min ≤ every per-type confidence meant to merge" must be dropped or rewritten per-variant: §6.1 gives `implements` 0.60 and `company_response` 0.55/0.75, which are below 0.8 by design.

**Recommendation.** Specify linking.yaml in §6 with the exact keys the algorithm reads (per-link-type confidence constants and day windows from the §6.1 table, cosine cutoffs, strong_min, leaf_attach_min, leaf_second_min, merge_max_members, similarity top_k), loaded once into a frozen dataclass. Change the index to `CREATE INDEX event_links_strong_idx ON event_links (src_event_id, dst_event_id, link_type, confidence)` with no WHERE clause so the threshold stays a runtime parameter, and assert in a startup check that strong_min ≤ every per-type confidence that is meant to merge.

### F087 · Phase 3 DoD needs a 12-month-old RBI→NPCI pair, but backfill only exists in Phase 5

**Contradiction** · **PARTIAL** · BP §12 Phase 3 vs §12 preamble, Phase 1 DoD, Phase 5 · found by the *scope-sequencing* reader

**Evidence**

```
BLUEPRINT.md:426 — "Pick one known RBI→NPCI pair from the last 12 months and verify it forms one thread end-to-end"; BLUEPRINT.md:427 — "Definition of Done: ≥ 1 real RBI+NPCI thread on live data with correct roles".  But BLUEPRINT.md:401 — "Definition of Done: last 30 days of RBI+SEBI ingested on a live run" and BLUEPRINT.md:448-450 put archive traversal in Phase 5 — "Backfill: archive traversal for RBI index (by year), SEBI circulars archive (by month), NPCI listings (year tabs)".  Against BLUEPRINT.md:372 — "nothing in a later phase is required to demo an earlier one" and BLUEPRINT.md:459 — "Cross-phase dependencies: 0 → 1 → 2 → 3 → 4 → 5 strictly".
```

**Why it matters.** Without backfill, only ~30–60 days of RBI and a few weeks of NPCI are in the DB. An NPCI circular's cited RBI document will usually be outside that window, so citation resolution parks it in `pending_references` (SD:1375) and no cross-issuer thread forms — the Phase 3 DoD is then unsatisfiable through no fault of the code, and the natural "fix" is to pull Phase 5 backfill forward, breaking the stated strict ordering.

**Corrected claim (act on this, not the title).** Not a phase-ordering contradiction. Phase 3 does not require Phase 5 backfill: no document limits RBI/SEBI/NPCI ingestion to 30 days (BP:401 is a verification bar, not a window), SD:585 gives the Phase 1 RBI index adapter pagination, and SD:620 implies the default NPCI listing already carries a body of circulars on first run. The genuine, smaller issue is that the Phase 3 DoD (BP:427) requires "≥ 1 real RBI+NPCI thread on live data" while §11.4 (BP:366) defers systematic cross-issuer measurement to "After the 12-month backfill", so whether a citing pair falls inside the Weeks 1-6 live window is left to chance. Fix editorially, in one clause: reword BP:426-427 to "verify one known RBI→NPCI pair forms one thread end-to-end — over the committed fixtures if both documents are not already in the live corpus", leaving the fixture test that BP:421 already mandates as the deterministic path. Do not move the criterion to Phase 5 and do not add a `regthreads fetch --url` flag; that flag is absent from the CLI at BP:193-195 and is new scope.

**Recommendation.** Make the Phase 3 DoD testable offline: require the RBI→NPCI pair as an integration test over recorded fixtures (both PDFs committed under tests/fixtures/), plus a targeted one-off ingest of the two known live URLs via `regthreads fetch --url`. Move "≥1 real cross-issuer thread on live data" to Phase 5, where the backtest already measures it (BLUEPRINT.md:453).

---

## Phase 4

### F088 · `discusses` maxes at 0.35 but leaf attachment requires ≥ 0.45 — community items can never join a thread

**Contradiction** · **CONFIRMED** · SD §6.1 vs §6.6 vs §6.7 / §3.1 / §8.1 · found by the *links-threads* reader

**Evidence**

```
SYSTEM_DESIGN.md:1362 "| `discusses` | community post → fact event | embedding | 0.35 if cosine ≥ 0.80 within 30 d | |"
SYSTEM_DESIGN.md:1411 "C = edges from E with conf ≥ 0.45 → target threads, ordered by conf desc"
SYSTEM_DESIGN.md:1413 "role = 'editorial' or 'community'; events.thread_id = top-1 thread"
SYSTEM_DESIGN.md:1432 "| 0–60 | r/IndiaInvestments discussion | community | `discusses` (0.35), shown as \"unverified chatter\" |"
SYSTEM_DESIGN.md:180 "CREATE TYPE member_role AS ENUM ('root','amendment','extension','withdrawal','clarification'," … "'editorial','community','related');"
```

**Why it matters.** `discusses` is the only edge type community posts can get (§6.1 lists no other for source_type='community'). 0.35 < 0.45, so the leaf branch's candidate set C is always empty for every Reddit item: no thread_members row, role 'community' is dead, events.thread_id stays NULL, and the thread timeline in §6.7 and the "Chatter (unverified)" digest section (§8.1:1584) built off thread membership never populate. An implementer coding §6.6 literally ships a community layer that silently does nothing and only discovers it in Phase 4.

**Recommendation.** Either lower the leaf attachment floor to 0.35 (and raise the second-thread cutoff accordingly), or raise the `discusses` confidence to ≥ 0.45 and keep it out of strong edges by link_type (it already is). Make both numbers `linking.yaml` keys (leaf_attach_min, leaf_second_min) so the relationship leaf_attach_min ≤ min(discusses_conf) is checkable in a unit test.

### F089 · Atom feed: FR-7 says it publishes the digest, §7 says it publishes individual events — and the entry spec has no id

**Contradiction** · **PARTIAL** · BP §0.1 FR-7 vs SD §7 (/feed.xml) vs BP §12 Phase 4 DoD · found by the *api-digest-ops* reader

**Evidence**

```
BLUEPRINT.md:28 — "| FR-7 | **Digest.** Every day at 08:00 IST render the last 24 h ... as Markdown + HTML; deliver by email and/or Telegram; publish the same content as an Atom feed. |"
SYSTEM_DESIGN.md:1510 — "Endpoint: GET /feed.xml                  → Atom feed of the last 50 digest-eligible events (relevance ≥ 0.5, not 'other'),"
SYSTEM_DESIGN.md:1511 — "                                            entry = title, link to /events/{id}, summary, updated=published_at, category=issuer"
BLUEPRINT.md:441 — "Definition of Done: first digest delivered by email and Telegram at 08:00 IST; Atom feed validates;"
```

**Why it matters.** Two different feeds. FR-7 ("the same content") means one entry per daily digest whose body is the rendered digest HTML; §7 means one entry per event with its own summary. They have different entry counts, different update cadences and different subscriber experiences, and an implementer following the blueprint (which "wins on scope") builds the wrong one. Separately, the §7 entry field list omits `atom:id`, and the feed-level `id`, `title` and `updated` are not mentioned at all — all four are REQUIRED by RFC 4287, so the Phase 4 DoD "Atom feed validates" fails against the W3C validator as specified.

**Corrected claim (act on this, not the title).** Editorial wording gap, not a contradiction. SYSTEM_DESIGN §2.3 (line 120) already says the feed "republishes the change-log", and §7 (line 1510) specifies per-event entries, so the per-event design is stated twice and settled by precedence; the blueprint never specifies a digest-level feed. The fix is to reword BLUEPRINT FR-7 from "publish the same content as an Atom feed" to "publish the change-log as an Atom feed (§7)". Separately, §7's entry field list omits `atom:id` and the feed-level `id`/`title`/`updated`, which are RFC 4287 REQUIRED; adding "entry id = tag URI containing the event uuid; feed id/title/updated set" to §7 is worth doing for clarity, but it does not break the Phase 4 DoD as claimed, since BLUEPRINT.md:137 pins `feedgen>=1.0`, which itself refuses to serialize a feed or entry lacking id/title. The recommendation to change `updated` from `published_at` to `updated_at` should be dropped: it would resurface every re-extracted old event in subscribers' readers.

**Recommendation.** SYSTEM_DESIGN wins on design: keep the per-event feed and fix FR-7 to say "publish the change-log as an Atom feed" (add a second digest-level feed only if actually wanted). Add to the §7 entry spec: feed `id` = the site URL, feed `title`, feed `updated` = max entry updated; entry `id` = a stable tag URI containing the event uuid, `updated` = `events.updated_at` (not `published_at`, so re-extraction refreshes readers) with `published` = `published_at`.

### F090 · Digest template reads event fields that are never persisted (subreddit, sentiment, is_rumour, company_name)

**Contradiction** · **PARTIAL** · SD §8.1 vs SD §3.2 / §5.8 · found by the *api-digest-ops* reader

**Evidence**

```
SYSTEM_DESIGN.md:1585 — "{% for e in community[:5] %}- r/{{ e.subreddit }} · [{{ e.title }}]({{ e.url }}) · sentiment {{ e.sentiment }}{% if e.is_rumour %} · rumour{% endif %}"
SYSTEM_DESIGN.md:1577 — "{% for e in filings %}- {{ e.company_name }} · [{{ e.title }}]({{ e.url }}) — {{ e.summary }}"
SYSTEM_DESIGN.md:1345 — "Output schema: `{summary (≤2 sentences), ... sentiment (negative|neutral|positive), is_rumour (bool)}` ... Nothing else from the article is persisted."
SYSTEM_DESIGN.md:309 (events DDL) — "  needs_review              boolean NOT NULL DEFAULT false," (no `sentiment`, `is_rumour`, `subreddit` or `company_name` column anywhere in the §3 `events` table)
```

**Why it matters.** The §3 `events` table has no `sentiment`, `is_rumour`, `subreddit` or `company_name`, and §5.8 explicitly says nothing beyond the listed schema is persisted — yet §8.1 says "Community items also get `sentiment` and `is_rumour` shown in the digest label". Jinja2 with default (non-strict) undefined renders these as empty strings, so the Phase 4 digest ships looking fine while silently printing `r/ · sentiment` for every Reddit line. `company_name` is derivable via `event_companies(relation='filer')` → `companies.name`, but `subreddit` is only in the source key and `sentiment`/`is_rumour` exist only inside the LLM response.

**Corrected claim (act on this, not the title).** §5.8 (SYSTEM_DESIGN.md:1345) says community items' `sentiment` and `is_rumour` are shown in the digest label, but neither the §3 `events` DDL nor any other section states where they are stored between the light-extraction pass and the digest build. Fix with one clause: say they land in `events.extraction_meta.llm` (the precedent §5.6:1307 already sets for `unrecognized_refs`). The rest of the original claim does not hold: the §8.1 template is a `digest/build.py` view model, not a column projection (it also reads `t.new_members`, `m.role`, `t.root.summary`); `subreddit` comes from `sources.name` ("r/IndiaInvestments", SYSTEM_DESIGN.md:893) and `company_name` from the `event_companies(relation='filer')` join the claim itself cites.

**Recommendation.** Say where each lives: persist `sentiment` and `is_rumour` into `events.extraction_meta` (or add two nullable columns to §3) and have `digest/build.py` project them into the template context; derive `subreddit` from `sources.config` and `company_name` from the filer join. Also run the digest templates with `StrictUndefined` so a missing field fails the render instead of printing blank.

### F091 · Digest: UNIQUE digest_date + rolling window has no defined behaviour for a missed day or a re-run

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

**Corrected claim (act on this, not the title).** §8.1 does not state the conflict action for the `digests` UNIQUE `digest_date` row, unlike §4.1 which spells out `ON CONFLICT (dedup_key) DO NOTHING` for fetch. Invariant §13.4-8 and §2.2 already settle the semantics (a same-day re-run must produce no new rows), so the fix is one clause in §8.1 — "insert `ON CONFLICT (digest_date) DO NOTHING`; a same-day re-run is a no-op and never re-sends". Missed days are already defined: the window is the previous digest's `window_end` → now (§8.1, §2.4) and the scheduler coalesces missed fires (BP §1), so one catch-up row covering the gap is the intended behaviour and no eligible event is lost; per-missed-date rows would contradict the design. Delivery-failure handling is also already defined — the row is persisted and a `digest_failure` alert is raised (§8.1/§8.3); an automatic resend is out of scope for a single-user system.

**Recommendation.** Specify: `INSERT ... ON CONFLICT (digest_date) DO UPDATE` re-renders content but never re-sends when `sent_email_at`/`sent_telegram_at` are already set; a separate `regthreads digest send --date` retries only delivery; and on a run whose window spans more than one IST day, emit one row per missed date with that date's 08:00→08:00 window rather than one fat row.

### F092 · Phase 4 Definition of Done requires SMTP and Telegram credentials the implementer cannot obtain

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

**Corrected claim (act on this, not the title).** BLUEPRINT.md:441 states the Phase 4 Definition of Done as delivery "by email and Telegram", which contradicts FR-7 (BLUEPRINT.md:28, "by email and/or Telegram") and the §1.1 stack table (BLUEPRINT.md:93, "optional Telegram Bot API") in the same document. Fix is editorial: change line 441 to "by email and/or Telegram". The credentials themselves are not a defect — §13.2 already heads them "digest delivery (optional)" (line 537) and §13.1 already lists SMTP_*/TELEGRAM_* among the values the owner fills in .env at setup (line 476), the same treatment the GCP service account gets, which Phase 0's DoD already depends on. SYSTEM_DESIGN.md:1593 and BLUEPRINT.md:439 already provide the provable-without-credentials path (`digest --dry-run`, plus `digest_failure` alerts with the digest row still written on send failure).

**Recommendation.** Mark these four as owner-supplied in §13.2 the way the GCP items are, and split the Phase 4 DoD so the code path is provable without them: "`digest --dry-run` renders; send path proven against a local SMTP debug server and a mocked Telegram endpoint; live delivery confirmed once the owner supplies SMTP_PASSWORD / TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID."

### F093 · §2.5 promises a "summary pending" marker in the digest; the §8.1 template has none and renders blank

**Contradiction** · **PARTIAL** · SD §2.5 vs SD §8.1 template · found by the *api-digest-ops* reader

**Evidence**

```
SYSTEM_DESIGN.md:148 — "Budget exhaustion is not an error: `extract-llm` exits early, events remain `rules_done` (still visible in UI/digest with a \"summary pending\" marker), and one `budget` alert is raised per day."
SYSTEM_DESIGN.md:1566 — "{{ t.summary or t.root.summary }}"
SYSTEM_DESIGN.md:1574 — "{% for e in drafts %}- {{ e.issuer }} · [{{ e.title }}]({{ e.url }}) — {{ e.summary }}"
SYSTEM_DESIGN.md:1589 — "Pending LLM summaries: {{ pending }} · Needs review: {{ needs_review }} · Sources stale: {{ stale_sources|join(', ') or 'none' }}"
```

**Why it matters.** `events.summary` is nullable and is NULL for every `rules_done` event — the exact state §2.5 says budget exhaustion leaves events in, and the state Phase 2's DoD deliberately tests ("budget exhaustion path tested (cap = $0.00 → rules-only + alert)"). The template interpolates `{{ e.summary }}` bare in four sections, so those lines render as `— ` with nothing after the dash. The footer count (`Pending LLM summaries: {{ pending }}`) is not the per-item marker §2.5 describes. On the day the budget runs out this silently produces a digest of dangling em-dashes rather than a visibly degraded one.

**Corrected claim (act on this, not the title).** SYSTEM_DESIGN §2.5 (line 148) promises budget-exhausted events appear "with a 'summary pending' marker" in the UI and digest, but that marker is defined nowhere else in either document: the §8.1 template interpolates the summary with no per-item fallback at lines 1573, 1577 and 1581, and only an `or t.root.summary` chain at 1565; the footer (1589) gives an aggregate count, not a per-item marker. Because §5.5 rules assign relevance_score and §8.1 admits any event at >= 0.5, rules_done events with summary NULL do reach the digest on a budget-exhausted day (the path BLUEPRINT.md:416 tests). Under stock Jinja2 those lines render "— None" (Jinja stringifies None; only undefined renders blank), not a bare dash. Fix: add `or '_summary pending_'` at the four summary interpolations in §8.1, or define the marker once in §2.5 and reference it there. StrictUndefined is not part of the fix — it does not fire on defined-but-None values.

**Recommendation.** Use `{{ e.summary or '_summary pending_' }}` (and `{{ t.summary or t.root.summary or '_summary pending_' }}`) in all five places, and render the templates with `StrictUndefined` so the next missing field is caught at render time rather than in the owner's inbox.

### F094 · Excerpt-source bodies cannot reach the LLM without breaking invariant 2 or invariant 5

**Contradiction** · **PARTIAL** · SD §2.2/§2.3/§4.3/§5.8 vs BP §13.4-2, §13.4-5 · found by the *invariants* reader

**Evidence**

```
SD:93 "Every stage is a pure function of DB state → DB state and can be re-run at any time without side effects beyond filling in missing data." -- SD:114 "Retention is applied here: sources with `retention='excerpt'` keep the first 300 characters and the text is passed forward *in memory only* to extraction." -- SD:657 "feed entry → keyword gate on title + feed summary (§4.8) → if passed, fetch article page → `trafilatura.extract` → text kept **in memory** → LLM light extraction (§5.8)" -- SD:1345 "Input: title + feed summary + in-memory article text (first 6,000 chars)." -- BP:563 "2. **Adapters do no I/O except through `PoliteClient`** and never call the LLM, parse PDFs, or write to the DB directly (the driver does)." -- BP:566 "5. **Retention is enforced in `parse/runner.py` and tested.** Sources with `retention='excerpt'` never have `raw_documents.storage_path` or text longer than 300 chars" -- BP:225 "editorial.py       # keyword gate + trafilatura in-memory body"
```

**Why it matters.** fetch, parse and extract-llm are three separately scheduled stages that communicate only through the DB, so a 6,000-char article body held 'in memory' in the fetch/parse stage is gone before extract-llm runs. Only three implementations exist: (a) the adapter runs trafilatura and the light LLM call inline, breaking invariant 2; (b) the body is written to raw_documents.text, breaking invariant 5; (c) the light pass is skipped, losing editorial summary/references_out, which Phase 4 DoD requires. CLAUDE.md line 20 tells the implementer to STOP and write an ADR in each case, so Phase 4 halts on the first editorial adapter. §2.3 and §4.3 also disagree on what the 300-char excerpt is: §2.3 says the first 300 characters of the extracted article text, §4.3 says "`excerpt` (first 300 chars of the *feed summary*)".

**Corrected claim (act on this, not the title).** §2.3 (SD:114) and §4.3 (SD:657) disagree on what the 300-character excerpt is taken from: §2.3 says the first 300 characters of the extracted document text, §4.3 says the first 300 chars of the feed summary. §4.3 is the specific per-source spec and matches the Reddit rule at SD:668, so fix §2.3 to say "keeps only the retained excerpt defined per source in §4.3". Separately, BP:436 lists "light LLM pass" in the adapters/editorial.py task bullet; reword it to attribute the light pass to the driver/parse stage, since BP:225 and invariant 2 already scope the adapter to the keyword gate and in-memory trafilatura extraction. There is no invariant conflict: the article body is held in memory within a single stage (adapter fetches via PoliteClient, driver/parse runs §5.8 and persists only the excerpt, summary and references_out), which violates neither invariant 2 (adapters only) nor invariant 5 (persistence only), so no ADR and no Phase 4 blockage. The raw_documents row for excerpt sources must still be created — §3 DDL SD:233-234 and §13.4-5 both depend on it.

**Recommendation.** Make excerpt sources a single-process stage rather than a fetch/parse/extract chain: let fetch/driver.py (not the adapter) fetch the article through PoliteClient, call parse/html.py and then extract/llm light within one function, persist only title/url/300-char excerpt/summary/references_out, and never create a raw_documents row for them. Amend §13.4-5 to say retention is enforced by the driver for excerpt sources and parse/runner.py for full sources, and fix §2.3 to match §4.3 that the excerpt is the first 300 chars of the feed summary. Record as ADR 0004-retention.

### F095 · Exchange filings: §6.1 and §6.7 disagree on the `cites` confidence that decides whether a filing joins or forks a thread

**Contradiction** · **PARTIAL** · SD §6.1 vs SD §6.7 and §6.6 strong-edge definition, BP §12 Phase 4 DoD, BP §13.4-6 · found by the *invariants* reader

**Evidence**

```
SD:1355 "| `cites` | citing doc → cited doc | rule | 0.95 exact alias match; 0.85 trigram ≥ 0.9 ..." -- SD:1360 "| `company_response` | exchange filing / company PR → regulatory doc | rule / embedding | 0.75 if filing text cites the ref; 0.55 if cosine ≥ 0.75 within 45 d" -- SD:1430 "| 30–60 | Paytm BSE filing \"update on compliance with RBI directions\" | company_response | `cites` (0.75) or cosine + `regulated_as ∩ applies_to` (0.55) |" -- SD:1396 "**strong edge** = `confidence ≥ 0.8` and `link_type ∉ {similar, discusses, reports_on}`" -- BP:567 (§13.4-6) "**Threads root only on fact sources; non-fact events never merge threads; `similar` edges never merge threads; master-document `supersedes` edges never merge threads.**" -- BP:443 "a BSE filing (or newsroom item) and an editorial item appear attached to a regulator thread"
```

**Why it matters.** BSE events are fact sources (sources.is_fact_source defaults true, SD:201), so §6.6 routes them through the fact branch. At §6.7's 0.75 no strong edge exists, |N| == 0, and every compliance filing becomes the root of its own one-member thread, so Phase 4 DoD can never be demonstrated. At §6.1's 0.95 the opposite happens: a filing that cites two RBI circulars belonging to two different threads hits the |N| > 1 branch and merges two unrelated regulatory stories, and invariant 6's guardrail list covers only `similar` and master-document `supersedes` — not exchange or company events. The 60-member refusal is the only brake and it fires far too late.

**Corrected claim (act on this, not the title).** §6.7's illustrative row (SD:1430) mislabels the `company_response` confidence (0.75) as the `cites` confidence. Per §6.1 plus SD:638 a citing BSE filing gets BOTH a `cites` edge at 0.95 and a `company_response` edge at 0.75, so the strong edge exists, the filing joins the regulator thread, and Phase 4's DoD is demonstrable — the claimed "|N| == 0, every filing roots its own thread" failure does not occur. Two real issues remain, both narrower than claimed. (1) Editorial: SD:1430's second alternative shows the filing attached via the embedding-only `company_response` path at 0.55, which is not a strong edge under SD:1396; since exchange events are fact sources (SD:201 default, SD:1408 role assigned inside the fact branch), a non-citing filing actually roots its own one-member thread. Relabel the row as `cites` (0.95, with `company_response` 0.75) and drop or caveat the 0.55 alternative. (2) Design gap, independent of §6.7: nothing stops a filing whose `cites` edges reach two threads from triggering §6.6's `|N| > 1` merge, and invariant 6 (BP:567) does not cover exchange/company events. Closing it requires routing exchange/company fact events to the leaf-attachment branch (a change to §6.6's `is_fact_source` predicate), not merely adding a source_type clause to the strong-edge exclusion list — that alone would leave them rooting isolated threads. An integration test for the two-citation filing is worth adding either way.

**Recommendation.** Fix §6.7 to quote §6.1's numbers, then close the invariant-6 gap explicitly: add `src.source_type IN ('exchange','company')` to the strong-edge exclusion list so a filing attaches to the highest-confidence single thread as a leaf (same branch as editorial) and can never merge two threads. Restate §13.4-6 as "only regulator-issued events over strong edges may merge threads" and add an integration test for the two-citation filing case alongside the existing §6.6 rule tests.

### F096 · `discusses` edges are created at 0.35 but leaf attachment requires >= 0.45, so community posts never join a thread

**Contradiction** · **PARTIAL** · SD §6.1 vs SD §6.6, §6.7, §8.1, BP §12 Phase 4 · found by the *invariants* reader

**Evidence**

```
SD:1362 "| `discusses` | community post → fact event | embedding | 0.35 if cosine ≥ 0.80 within 30 d | |" -- SD:1411 "C = edges from E with conf ≥ 0.45 → target threads, ordered by conf desc" -- SD:1432 "| 0–60 | r/IndiaInvestments discussion | community | `discusses` (0.35), shown as \"unverified chatter\" |" -- BP:438 "link/companies.py; company_response and reports_on/discusses edges; leaf attachment"
```

**Why it matters.** `discusses` is the only edge type the design ever creates for community events, and 0.35 is strictly below the 0.45 attachment floor, so every Reddit event has thread_id NULL forever. §6.7 nevertheless shows one attached as a community member, the digest's "Chatter (unverified)" block is rendered per thread, and Phase 4 ships community items in the digest. An implementer coding §6.6 literally produces a feature that silently never fires; an implementer coding §6.7 literally picks a different threshold. There is no value of the constant that satisfies both sections.

**Corrected claim (act on this, not the title).** SD §6.1 sets `discusses` (the only edge type a community event can ever get) at a flat 0.35, while SD §6.6 gates non-fact leaf attachment at `conf >= 0.45`. With the documented defaults no community event ever attaches, making the `community` value of the `thread_members.role` enum (SD:181) and its assignment in §6.6 (SD:1413) dead code, and making §6.7's illustrative community row (SD:1432) unreachable. Blast radius is narrow: the digest's "Chatter (unverified)" block is a flat event list capped at 5/day (SD:669, SD:1585), not a per-thread render, so the digest is unaffected; and BP §12 Phase 4's DoD (BP:439-440) requires an *editorial* item attached, which clears the floor at exactly 0.45. The only broken surface is the thread timeline (SD:1435) and `GET /threads/{id}` members list (SD:1487), which can never contain a community row. Fix: set the leaf-attachment floor to 0.30 in config/linking.yaml and state it in both §6.1 and §6.6; leave the digest's Chatter section reading from the flat event list as §4 and §8.1 specify.

**Recommendation.** Lower the leaf-attachment floor to 0.30 in config/linking.yaml (thresholds are already config per SD:1365) and keep the top-2 rule at 0.6, or raise the `discusses` confidence band to 0.45-0.60. Pick one and state it in §6.6 and §6.1 together; the digest's Chatter section should read from thread_members, not from an untagged event list.

### F097 · digest and health send email/Telegram, so they are not re-runnable despite §2.2's blanket claim

**Contradiction** · **PARTIAL** · SD §2.2 vs SD §8.1, §8.2, SD §3.2 digests, SD §2.4 vs §8.1 window · found by the *invariants* reader

**Evidence**

```
SD:93 "Every stage is a pure function of DB state → DB state and can be re-run at any time without side effects beyond filling in missing data." -- SD:1593 "Stored in `digests`; sent via SMTP (`SMTP_HOST/PORT/USER/PASSWORD`, `DIGEST_EMAIL_TO`) and Telegram" -- SD:1605 "Alerts are de-duplicated by `fingerprint = f\"{kind}:{source_key}:{ist_date}\"`, stored, and sent by the same Telegram/email senders." -- SD:437 "  digest_date      date UNIQUE NOT NULL,       -- IST calendar date" -- SD:139 "| `digest` | 08:00 daily | window = previous 08:00 → now |" -- SD:1553 "Window: previous digest's `window_end` → now (first run: last 24 h)."
```

**Why it matters.** Invariant 8 is tested by running every stage twice. Running `digest` twice on the same IST day either violates the UNIQUE digest_date constraint (behaviour unspecified: error, upsert, or skip) or sends the owner a second email; `health` re-sends alerts unless sent_at is checked, which §8.2 never says. §2.4 and §8.1 also define the window differently: after a missed run, "previous 08:00" loses a day of events while "previous digest's window_end" catches up, so the two sections produce different digests from the same DB.

**Corrected claim (act on this, not the title).** SD §8.1 does not specify how `digest` behaves when re-run for a digest_date that already exists: SD:439 makes `digest_date` UNIQUE and SD:445–446 define `sent_email_at`/`sent_telegram_at`, but no section says whether the second run errors, upserts or skips, nor that the send is gated on those columns being NULL. Fix §8.1 with one sentence: upsert on conflict (digest_date) and send only when the corresponding sent_*_at is NULL. The `health`/alerts half of the original claim is not a defect — fingerprint dedup plus the 24 h cool-off (SD:106, SD:455, SD:1605) already make hourly re-runs safe — and the §2.4 vs §8.1 window difference is a stale gloss in a schedule-table Notes cell (SD:139) that coincides with §8.1 whenever the 08:00 job runs; delete it and keep SD:1553.

**Recommendation.** State explicitly that digest is idempotent per digest_date: ON CONFLICT (digest_date) DO UPDATE the content, and send only when the corresponding sent_email_at/sent_telegram_at is NULL (the columns already exist). Same rule for alerts: send only when sent_at IS NULL for that fingerprint. Delete the §2.4 window wording and keep §8.1's "previous digest's window_end → now" as the single definition.

### F098 · `company_response` maxes at 0.75 but exchange/company events are fact events needing a ≥0.8 strong edge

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

**Corrected claim (act on this, not the title).** The 0.55 embedding-only tier of `company_response` is dead for thread attachment, and §6.7 mislabels one confidence. Exchange/company events are fact events (SD:201, 304), so §6.6's fact branch only follows strong edges (≥ 0.8). The citing path works and is not a defect: per SD:638 a filing whose text cites an RBI/NPCI reference also gets a `cites` edge at 0.95/0.85, which is strong, so the filing joins the regulator thread with role 'company_response' and Phase 4's DoD (BP:441-442) is reachable. What cannot happen is the alternative §6.7:1430 offers — a filing (or a `source_type: company` newsroom item, SD:642, which rarely resolves a reference) attaching on cosine + `regulated_as ∩ applies_to` at 0.55. That event takes the fact branch, finds no strong edge, and becomes its own singleton thread. Fix by admitting `company_response` ≥ 0.55 as an attaching, non-merging edge for fact events in `config/linking.yaml` (do NOT set `is_fact_source: false` on exchange/company sources — SD:201 reserves that for editorial/community, and the leaf branch would relabel the role 'editorial'/'community', SD:1411-1412). Separately, correct §6.7:1430's "`cites` (0.75)" to "`cites` (0.95) + `company_response` (0.75)", since §6.1:1355 gives `cites` 0.95/0.85.

**Recommendation.** Either set `is_fact_source: false` for exchange/company sources in config/sources.yaml so they take the leaf branch (their edges 0.75/0.55 both clear the 0.45 floor), or make strong-edge membership per-link-type in linking.yaml with company_response ≥ 0.75 admitted as an attaching (non-merging) edge. Pick one and fix §6.7's "`cites` (0.75)" to "`company_response` (0.75)".

### F099 · Phase 4 DoD demands email AND Telegram while FR-7 requires either; both need owner secrets

**Contradiction** · **PARTIAL** · BP §12 Phase 4 DoD vs §0.1 FR-7, §13.2 · found by the *scope-sequencing* reader

**Evidence**

```
BLUEPRINT.md:28 — "deliver by email and/or Telegram; publish the same content as an Atom feed."  vs  BLUEPRINT.md:441 — "Definition of Done: first digest delivered by email and Telegram at 08:00 IST".  BLUEPRINT.md:476 — "cp .env.example .env            # fill API_KEY, VERTEXAI_PROJECT, VERTEXAI_LOCATION, LLM_MODEL, SMTP_*/TELEGRAM_* (optional for Phase 0)"; BLUEPRINT.md:539-544 lists empty `SMTP_USER=`, `SMTP_PASSWORD=` ("Gmail app password"), `DIGEST_EMAIL_TO=`, `TELEGRAM_BOT_TOKEN=`, `TELEGRAM_CHAT_ID=".
```

**Why it matters.** The stricter DoD forces the implementer to obtain a Gmail app password *and* register a Telegram bot to close Phase 4, where the requirement is satisfied by one channel. Neither secret can be produced by the implementer, and "optional for Phase 0" never says when they become mandatory.

**Corrected claim (act on this, not the title).** Not a requirements contradiction — delivering by both channels satisfies FR-7's "and/or", and SYSTEM_DESIGN §8.1 likewise names both senders, so the Phase 4 DoD is merely a stricter acceptance check and both senders get built regardless. The real, smaller gap: §13.2 marks the digest-delivery block "(optional)" and §3 makes `sent_email_at`/`sent_telegram_at` nullable, but §8.1 never says what a sender does with blank credentials, so an unconfigured channel would fail and raise `digest_failure` daily. Fix: add one sentence to SYSTEM_DESIGN §8.1 — "a channel whose credentials are unset is skipped; its `sent_*_at` stays NULL and no `digest_failure` is raised" — and, if the owner may not have both secrets by Phase 4, soften the DoD to "delivered on every configured channel". Leave FR-7 alone.

**Recommendation.** Change the Phase 4 DoD to "first digest delivered on at least one configured channel at 08:00 IST; the unconfigured channel is skipped without raising `digest_failure`", and mark SMTP_*/TELEGRAM_* as owner-supplied-before-Phase-4 in §13.2.

### F100 · The Phase 4 digest template renders health data that Phase 5 builds

**Contradiction** · **PARTIAL** · SD §8.1 template vs BP §12 Phase 4 / Phase 5, SD §8.2 · found by the *scope-sequencing* reader

**Evidence**

```
SYSTEM_DESIGN.md:1589 — "Pending LLM summaries: {{ pending }} · Needs review: {{ needs_review }} · Sources stale: {{ stale_sources|join(', ') or 'none' }}".  `stale_sources` comes from SYSTEM_DESIGN.md:1601 — "Staleness on *new items*: `business_hours_since(last_new_item_at) > expected_max_gap_hours`… skips dates in `config/holidays.yaml`".  But BLUEPRINT.md:439 puts the digest in Phase 4 — "digest/* (build, templates, render, send: SMTP + Telegram); `digest --dry-run`; /digests pages; /feed.xml" — while BLUEPRINT.md:447 puts health in Phase 5 — "health/* (staleness with business hours + holidays.yaml, fetch_error, circuit_open, budget, parse_failure); /sources page".
```

**Why it matters.** Phase 4 must render a template variable whose only producer is a Phase 5 module (and a Phase 5 config file, config/holidays.yaml). The implementer either stubs `stale_sources` and silently ships a digest footer that always says "none", or pulls staleness forward and breaks the stated ordering. The same applies to `/sources` (FR-8 lists the source-health page) landing a phase after the UI phases.

**Corrected claim (act on this, not the title).** One digest-template variable, `stale_sources` (SYSTEM_DESIGN.md:1589), has no producer before Phase 5: its only definition is §8.2's business-hours staleness in `health/staleness.py` with `config/holidays.yaml` (BLUEPRINT.md:447, :265-268), and `sources` has no stored `is_stale` column (§3.2). The Phase 4 digest (BLUEPRINT.md:439) therefore renders it against BP:372/:459's strict phase ordering. The other two footer values, `pending` and `needs_review`, come from `events` and are fine in Phase 4, and `/sources` is not affected — it sits in the same phase as the health module it displays, and BP:459 exempts UI work from the ordering anyway. The template's `|join(', ') or 'none'` already handles an empty list, so the fix is editorial: add one line to §12 Phase 4 saying `stale_sources` is empty until Phase 5 (or that Phase 4 may use plain wall-clock `last_new_item_at` staleness), rather than moving `health/staleness.py` and `holidays.yaml` forward a phase.

**Recommendation.** Move `health/staleness.py` + `config/holidays.yaml` into Phase 4 (the digest is its first consumer) and leave alerting, `/sources` and the prune job in Phase 5; or drop the stale/pending footer line from the Phase 4 template and add it in Phase 5. Pick one in §12.

---

## Phase 5

### F101 · SourceHealth fields have no columns and no derivation rule; 'skipped' runs will cause daily false fetch_error alerts

**Ambiguity** · **CONFIRMED** · SD §7 (/sources/{key}/health) and §8.2 vs SD §3.2 fetch_runs vs SD §4.2 · found by the *api-digest-ops* reader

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

**Recommendation.** State the derivations in §8.2 next to the rules: `last_success_at = max(finished_at) WHERE status IN ('ok','partial','skipped')`; `consecutive_errors` = count of trailing runs with `status='error'` (skipped and partial reset it); `last_new_item_at = max(events.created_at) for the source`; `items_new_24h = sum(items_new) over the last 24 h`; `is_stale`/`stale_since` from the §8.2 staleness rule. Add them to the `db/repo/sources.py` contract so the `/sources` page and the health job cannot diverge.

### F102 · Business-hour staleness arithmetic makes the configured expected_max_gap_hours values fire months late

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

**Corrected claim (act on this, not the title).** §4.4's `expected_max_gap_hours` values are all multiples of 24 (48/72/96/120/168/240/480/720) and are reused unchanged for editorial and community sources, where §8.2 measures them in wall-clock hours — so they were plainly authored as calendar hours. For `regulator`/`exchange` sources §8.2 measures the same numbers on a 10 h/day, Mon–Fri, holiday-skipping clock, which stretches them by ~3.4× in calendar terms: rbi_notifications 72 → ~10 calendar days (intended 3), npci_upi 240 → ~34 days (intended 10), npci_rupay 480 → ~67 days (intended 20), npci_imps/nach/aeps/bbps and rbi_drafts 720 → ~101 days (intended 30). This is a mis-scaled-constant defect, not a contradiction: §4.4's header comment and §3's DDL comment both state the business-hour/business-day unit, and §8.2 already covers the exchange case, so BSE is not undefined. It still matters because the staleness alert is the only mechanism that catches a source returning HTTP 200 while its selector parses zero items (`fetch_runs.items_seen`/`items_new` are recorded but nothing in §8.2 alerts on zero, and `fetch_error` keys off `last_success_at`). Fix: restate the regulator/exchange values in business hours (~20 for rbi_notifications/rbi_press_releases/sebi_rss, ~100 npci_upi, ~200 npci_rupay, etc.) and state the unit rule once in §8.2 instead of in a YAML comment.

**Recommendation.** Keep business-hour arithmetic but restate the config values in business hours: rbi_notifications ~20, rbi_press_releases ~20, sebi_rss ~20, npci_upi ~100, npci_rupay ~200, and add a note that `expected_max_gap_hours` is business hours for `regulator`/`exchange` sources and wall-clock otherwise (which §4.4's comment only says for regulators, leaving BSE undefined). Also define the units in one place rather than in a YAML comment.

### F103 · POST /sources/{key}/run returns a fetch_run_id for a run that has not started, via a poller not in the §2.4 schedule

**Ambiguity** · **PARTIAL** · SD §7 (sources run) vs SD §3.2 fetch_runs vs SD §2.4 · found by the *api-digest-ops* reader

**Evidence**

```
SYSTEM_DESIGN.md:1542 — "Response 202: {fetch_run_id}  — enqueues an immediate fetch (scheduler picks it up within 60 s via pipeline_state flag)"
SYSTEM_DESIGN.md:213 (§3.2 fetch_runs) — "  started_at    timestamptz NOT NULL DEFAULT now(),\n  status        run_status NOT NULL DEFAULT 'running',"
SYSTEM_DESIGN.md:137 (§2.4) — "| `parse`, `extract-rules`, `extract-llm`, `embed`, `link`, `thread` | every 10–15 min as a chained job (`pipeline tick`) | one job runs the chain in order; `max_instances=1` |"
SYSTEM_DESIGN.md:520 — "CREATE TABLE pipeline_state (\n  key        text PRIMARY KEY,"
```

**Why it matters.** The API cannot return a `fetch_run_id` at enqueue time: the row is created by the driver in the scheduler process up to 60 s later, and if the API pre-creates it then `started_at` (DEFAULT now()) is a lie and the driver must be taught to adopt an existing 'running' row instead of inserting one — a change to `fetch/driver.py` that §4.1 does not mention. Second, no job in the §2.4 schedule runs every 60 s to consume the flag; the finest-grained entries are the 10–15 min pipeline tick and the 20-min BSE job, so "within 60 s" requires a scheduler job that the schedule table does not list. Third, `pipeline_state` has a single `value jsonb` per key, so concurrent requests for two different sources need a defined merge (a set of keys) rather than last-write-wins.

**Corrected claim (act on this, not the title).** SYSTEM_DESIGN.md:1542 specifies a manual-fetch trigger whose two mechanics are undefined anywhere in either document: (1) §2.4 (SD:126-141) lists no job at a 60 s cadence — the finest entry is the 10-15 min `pipeline tick` — so nothing in the scheduler consumes the `pipeline_state` flag "within 60 s"; and (2) neither §4.1 (SD:562, "→ update `fetch_runs`") nor §3.2 says whether the API or the driver creates the `fetch_runs` row, so it is unstated how a `fetch_run_id` exists to return at 202 time. Fix editorially in §7/§2.4: add a `manual-run poller | every 60 s` row to the §2.4 table and one sentence saying the API inserts the `fetch_runs` row (status 'running') that the driver then updates — or, equally acceptable, drop the id and return `202 {"queued": true}`. The flag itself needs no merge spec: `pipeline_state.key` is a primary key and the stated convention is namespaced strings, so one row per source (`'fetch.requested:<source_key>'`) makes concurrent requests for different sources non-conflicting without row locking.

**Recommendation.** Change the response to `202 {"queued": true, "source_key": ...}` with no id (the caller polls `/api/v1/sources/{key}/health` for `last_run_at`), add a `manual-run poller | every 60 s` row to the §2.4 table, and specify the flag as `pipeline_state['fetch.requested'] = {"<source_key>": "<iso ts>", ...}` written with a read-modify-write under `SELECT ... FOR UPDATE` so two requests do not clobber each other.

### F104 · config/holidays.yaml has no schema anywhere, and business_hours_since has no edge-case definition

**Ambiguity** · **PARTIAL** · BP §9 / Appendix A V15 vs SD §8.2 vs SD §4.4–§4.8 · found by the *api-digest-ops* reader

**Evidence**

```
BLUEPRINT.md:190 — "│   └── holidays.yaml              # RBI holiday dates per year (for business-hour staleness)"
BLUEPRINT.md:608 — "| V15 | RBI holiday list for `config/holidays.yaml` (current year) | RBI website \"Bank Holidays\" |"
SYSTEM_DESIGN.md:1601 — "skips dates in `config/holidays.yaml` (RBI holiday list, maintained yearly)"
BLUEPRINT.md:206 — "│   ├── config_loader.py           # loads/validates YAML into Pydantic models; `sync_to_db()`"
```

**Why it matters.** Every other config file gets a full worked specification — sources.yaml (§4.4), watchlist.yaml (§4.5), entity_types.yaml (§4.6), keywords.yaml (§4.8), linking.yaml (§6.1). holidays.yaml gets a one-line filename comment, yet `config_loader.py` is required to validate it into a Pydantic model. Unspecified: whether it is keyed by year (`2026: [...]`) or a flat list; whether dates are per-state (RBI publishes bank holidays *per state*, and Mumbai-only holidays are what matter for RBI publication); what happens at a year boundary when only "current year" was loaded (V15 says current year only) — silently treating an unlisted year as holiday-free versus erroring. Second, the arithmetic itself is undefined for partial hours (does a gap from 18:30 Friday to 09:30 Monday count 1.0 business hour?), and for `last_new_item_at IS NULL` on a source that has never yielded an item — the literal expression `business_hours_since(NULL)` either alerts on day one for every new source or never alerts.

**Corrected claim (act on this, not the title).** Two narrow gaps, not a systemic one: (a) `config/holidays.yaml` has no format specified anywhere — year-keyed map vs flat list, and what happens when the current year is absent (silently holiday-free vs error) is left to the implementer; (b) `business_hours_since(last_new_item_at)` (SD §8.2, SD:1601) has no defined behaviour when `last_new_item_at` is NULL, which is the state of every source that has never yielded an item — and `last_new_item_at` is not even a column in the §3 `sources` DDL, only a computed field in the §7 SourceHealth response (SD:1504). The rest of the claim is wrong: SD:1601 already defines the measure (Mon–Fri 09:00–19:00 IST minus listed dates for regulator/exchange sources, wall-clock otherwise), which resolves the auditor's own Friday-to-Monday example to 1.0 h; which dates go in the file is V15, a VERIFY item and therefore not a defect; and `config/linking.yaml` gets the same one-line pointer treatment (SD:1365), so holidays.yaml is not the only config without a worked schema. The fix is editorial: a three-line YAML example beside §8.2 plus one sentence naming the NULL fallback.

**Recommendation.** Specify the file as `{<year>: [YYYY-MM-DD, ...]}` covering the RBI Mumbai bank-holiday list, with a loader that raises if the current or next year is absent; define `business_hours_since` as the measure of the intersection of [t, now] with Mon–Fri 09:00–19:00 IST minus listed dates, in fractional hours; and define the NULL case as falling back to the source's `created_at`.

### F105 · alerts.fingerprint is per-IST-calendar-date, which does not implement the '24 h cool-off' §2.2 and §8.2 promise, and is not unique-indexed

**Runtime risk** · **PARTIAL** · SD §3.2 vs SD §2.2 / §8.2 / BP §13.4-8 · found by the *ddl* reader

**Evidence**

```
SYSTEM_DESIGN.md:455 — `  fingerprint text NOT NULL,                   -- kind:source:yyyy-mm-dd → one alert per day per condition`
SYSTEM_DESIGN.md:460 — `CREATE INDEX alerts_fingerprint_idx ON alerts (fingerprint, created_at DESC);`
SYSTEM_DESIGN.md:106 — `| **health** | `fetch_runs`, `events`, `llm_calls` | `alerts` rows; notifications | `alerts.fingerprint` cool-off 24 h | hourly |`
SYSTEM_DESIGN.md:1599 — `- `consecutive_errors ≥ 5` or `degraded_until > now` → `circuit_open` (already alerted at trip time; re-alert every 24 h while open).`
BLUEPRINT.md:569 — `8. **Every stage is idempotent.** Running any CLI stage twice in a row produces no new rows (tested in `test_pipeline_end_to_end.py`).`
```

**Why it matters.** Two separate problems. (1) A date-bucketed fingerprint is not a 24 h cool-off: the hourly health job firing at 23:05 IST and again at 00:05 IST produces two alerts 60 minutes apart for the same open condition, because `ist_date` rolled over. For a source that has been degraded for a week that is 7 paired notifications instead of 7, plus a spurious extra at every midnight. (2) The index is non-unique, so 'one alert per day per condition' and invariant §13.4-8 rest entirely on a read-then-write in application code — `regthreads health` run twice in a row inserts a second row unless the code does the check, and the idempotency test in §13.5 will catch it only if someone remembers to cover `health`. Note also that `fingerprint` is built from `source_key` while the table stores `source_id` (line 453, `source_id   smallint REFERENCES sources(id)`), so reconstructing a fingerprint to check for duplicates requires a join the repo layer must not forget.

**Corrected claim (act on this, not the title).** SYSTEM_DESIGN §2.2 (line 106) and §8.2 (line 1599) describe alert suppression as a "24 h cool-off" / "re-alert every 24 h", but the mechanism actually specified at §8.2 line 1605 and §3.2 line 455 is a per-IST-calendar-date bucket (`fingerprint = kind:source_key:ist_date`). These are not the same: a condition that trips at 23:05 IST re-alerts at 00:05 the next day, about an hour later. The practical impact is one duplicate notification at the first midnight boundary — alert volume for a sustained condition is still ~one per calendar day, so this is an editorial inaccuracy in two lines of prose, not a behavioural defect. The fix is to align the wording ("one alert per IST calendar day per condition") with the specified formula, or, if a true rolling window is wanted, to state it in §8.2 as `no alert for this fingerprint if one was sent within the last 24 h`. The claim's related points do not hold: `source_key` vs `source_id` needs no join (the health loop already holds the source row), the non-unique index is an ordinary supporting index for a read-then-write dedupe rather than a contradiction, and the proposed `UNIQUE (fingerprint) WHERE resolved_at IS NULL` would permanently suppress all future alerts for a condition, because no section of either document ever writes `alerts.resolved_at`.

**Recommendation.** Replace the date bucket with a real cool-off: keep `fingerprint = kind:source_key` (no date) and add `CREATE UNIQUE INDEX alerts_fingerprint_uq ON alerts (fingerprint) WHERE resolved_at IS NULL;` so an open condition has exactly one live row, with re-notification driven by `sent_at < now() - interval '24 hours'` rather than by a new row. That makes the '24 h' wording literally true, makes the health stage idempotent by construction rather than by convention, and gives `resolved_at` (currently written by nothing in the docs) a purpose.

### F106 · vertex and anthropic batch backends cannot satisfy invariant 7's pre-call budget check or per-call cost logging

**Runtime risk** · **PARTIAL** · SD §5.6 Backfill backends vs BP §13.4-7, SD §5.6 budget, BP §12 Phase 5 · found by the *invariants* reader

**Evidence**

```
BP:568 "7. **Every LLM call is budgeted, logged and provider-agnostic.** No call path may bypass `budget.check()` and `llm_calls` insertion" -- SD:1321 "Before each call: `est = ... `; if `spent + est > cap` → raise `BudgetExhausted` → stage exits, alert once/day." -- SD:1328 "| `vertex` (optional) | Gemini on Vertex AI | LiteLLM batch API (`litellm.create_batch(custom_llm_provider=\"vertex_ai\", …)` with GCS input/output — **VERIFY** support for the chosen model ...) | ~50 % cheaper, hours of latency, needs a GCS bucket |" -- SD:1331 "All backends yield the same tuples to `merge.py` with `mode='batch'`; `llm_batches` records backend, external id and status; the poller job runs every 10 min while a batch is `in_progress`." -- SD:1236 "`cost_usd = completion_cost(completion_response=resp)` (`cost_source='litellm'`)"
```

**Why it matters.** A batch of 5,000 documents is submitted as one operation whose cost is unknown until it ends hours later, so budget.check() can only be applied to a pre-submission estimate of the whole batch, not per call, and BudgetExhausted mid-batch has no meaning because the spend is already committed. There is also no stated way to get per-item cost out of a batch result: completion_cost() takes a completion response, batch results are not completion responses, and the 50 % batch discount is not in the estimate, so llm_calls.cost_usd for the whole backfill would be wrong in both directions. The `vertex` backend additionally needs a GCS bucket that appears in no .env variable, no compose file and no security checklist item.

**Corrected claim (act on this, not the title).** SD §5.6 specifies budget enforcement only per call ("Before each call: est = ..."), and does not say how `budget.check()` applies to the optional `vertex`/`anthropic` backends, which submit many documents as one operation whose cost is settled hours later. This is an under-specification in a non-default, VERIFY-gated path, not a violation of BP §13.4-7: the default `sequential` backend runs `call_llm` per document "under the daily budget" (SD:1327), the `poll()` interface already returns per-item `usage` (SD:1323), `llm_calls.mode='batch'` and `cost_source='override'` already exist for logging batch-priced calls (SD:469, 476), and NFR-3 already budgets the ~50 % batch discount. The fix is one sentence in §5.6 — for batch backends `budget.check()` runs once at submit time against the estimated batch cost, and each polled result inserts its own `llm_calls` row at batch prices — plus, only if `vertex` is ever verified, a GCS bucket variable in the .env block and §10 (currently absent: 0 occurrences of GCS/bucket in BLUEPRINT.md).

**Recommendation.** Restate §13.4-7 for batch mode: budget.check() runs once at submit time against the estimated batch cost (tokens x list price x 0.5) and the batch is refused if it exceeds the raised --daily-budget; each result row still inserts an llm_calls row with cost_source='override' computed from the batch price. Keep LLM_BATCH_BACKEND=sequential for v1 (it is already the default and NFR-3 accepts ~$20 sequential), and move vertex/anthropic behind a documented ADR with the GCS bucket added to .env.example and §10.

### F107 · Linking is upsert-only: re-extraction and event deletion leave stale edges, stale counts and an FK that blocks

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

**Corrected claim (act on this, not the title).** §6.2 citation resolution (SYSTEM_DESIGN.md:1370-1376) only ever upserts event_links, and §6.6's `threads rebuild` (SD:1420) re-derives threads *from* those edges, so neither stage ever retracts one. Since BP §12 Phase 5 (BP:452) prescribes bumping EXTRACTION_VERSION and re-extracting, and §5.6 (SD:1312) rewrites references_out as a fresh union on each extraction, a rules/prompt fix that drops a bogus reference leaves its rule-origin 'cites' edge behind; if that edge is strong, `threads rebuild` re-creates the same wrong merge. Fix: one clause in §6.2 — after re-linking an event, delete its origin='rule' edges whose evidence.matched_ref is no longer in references_out (leaving origin='manual' alone) and mark the affected threads for rebuild. This is an automation gap, not an unrecoverable one: §2.5 (SD:149) provides `regthreads threads split` for a bad merge, §7 provides DELETE /api/v1/links/{id} which already "triggers `threads rebuild` for the affected thread(s)" (SD:1530-1532), and BP:455 makes bad-merge and re-extract runbook coverage a Phase 5 DoD. The deletion half of the original claim does not apply: v1 defines no event-deletion or purge path at all (only fetch_runs are pruned, SD:531), so threads_root_fk's missing ON DELETE clause and stale thread aggregates after a cascade are out-of-scope speculation, and events.thread_id on thread deletion is already handled in code per SD:1420.

**Recommendation.** Make the link stage reconciling for rule-origin edges: for each re-linked event, delete rule-origin edges whose matched_ref is no longer in references_out (leave origin='manual' edges alone) and mark the affected threads for rebuild. Add ON DELETE SET NULL to events.thread_id's behaviour in code and give threads_root_fk a defined policy (re-root then delete, refusing deletion of the last fact member), and have any event delete path enqueue recompute(thread) for the threads it touched.

### F108 · §11.4 backtest needs a `thread_reviews` table and a confirm endpoint that §3 and §7 do not define

**Contradiction** · **PARTIAL** · BP §11.4:366 vs SD §3:155 / §3.2 / §7 · found by the *links-threads* reader

**Evidence**

```
BLUEPRINT.md:366 "each manually confirmed correct (a `confirmed_at` column in a small `thread_reviews` table written via the UI)"
SYSTEM_DESIGN.md:155 "Alembic migration `0001_initial` creates exactly what follows."
SYSTEM_DESIGN.md:510-517 "CREATE TABLE reviews (" / "  event_id   uuid NOT NULL REFERENCES events(id) ON DELETE CASCADE," / "  field      text NOT NULL," / "  reviewer   text NOT NULL,"
SYSTEM_DESIGN.md:1534-1537 "Endpoint: POST /api/v1/threads/{id}/split" (the only write endpoint under /threads)
```

**Why it matters.** The only review table in the DDL is event-scoped and requires field/new_value, so it cannot hold a thread confirmation; §3 says the migration creates "exactly what follows", so an implementer following the stated precedence (SYSTEM_DESIGN wins on design) will not create thread_reviews, and §7 offers no endpoint and the UI page list (SYSTEM_DESIGN.md:1545) has no thread-confirm surface. Phase 5's DoD — "confirm ≥ 1 cross-regulator thread per month" — then has nowhere to write the confirmation, and the Phase 5 migration is discovered late, after Phase 3 has already shipped the /threads pages.

**Corrected claim (act on this, not the title).** BLUEPRINT §11.4 (BP:366) names a `thread_reviews` table with a `confirmed_at` column "written via the UI", but SYSTEM_DESIGN defines it nowhere: it is absent from the §3.2 DDL, the `threads` table (SD:249-266) has no confirmation column, the only `reviews` table (SD:510-517) is event-scoped with `event_id`/`field`/`new_value` NOT NULL, §7 has no write endpoint under /threads except `split` (SD:1534), and the UI page list (SD:1545) has no confirm surface. This is an underspecification, not a contradiction — SD:155's "creates exactly what follows" scopes migration 0001 only and does not forbid a later migration, and precedence gives no verdict because SD is silent rather than contrary. The fix is an additive Phase 5 migration plus one endpoint and button, but it must not key confirmations on `threads.id` with ON DELETE CASCADE: SD:1420's `threads rebuild` recomputes threads from scratch and BP:366 runs it immediately before the backtest, so every confirmation would be cascade-deleted. Key on the root event id (or the fact-member set) instead, or resolve the thread-id-stability question first.

**Recommendation.** Add to 0001_initial: `CREATE TABLE thread_reviews (thread_id uuid PRIMARY KEY REFERENCES threads(id) ON DELETE CASCADE, verdict text NOT NULL, reviewer text NOT NULL, note text, confirmed_at timestamptz NOT NULL DEFAULT now())`, plus `POST /api/v1/threads/{id}/confirm` (X-API-Key, body {verdict, reviewer, note}) and a button on /threads/{id}. Note that thread ids must survive rebuild (finding 4) or these confirmations are orphaned every time thresholds are tuned.

### F109 · FR-11 mandates the Anthropic Message Batches API for backfill; this deployment has no Anthropic key and §5.6 makes it optional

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

**Corrected claim (act on this, not the title).** Editorial (not a scope contradiction): BLUEPRINT.md:32 FR-11 names Anthropic's "Message Batches API" by product name, a leftover from an Anthropic-first draft, in a system whose first deployment has Vertex credentials only. It is already contradicted four times in the same document — §12 Phase 5 (:449-450, "sequential by default; vertex/anthropic backends only if verified"), A-6 (:62), the stack table (:87, "The owner's credentials are GCP/Vertex, not an Anthropic key") and invariant 7 (:568) — and SYSTEM_DESIGN §5.6 (:1327) makes `sequential` the default for any provider. Fix: reword FR-11 to "using the configured backfill backend (sequential by default, §5.6)". Do NOT drop the `anthropic` backend from v1 or move it to Appendix B — it is a config value behind the §5.6 `BatchBackend` interface, SYSTEM_DESIGN wins on that design question, and `llm_batches.backend` (SD:486) already records all three. NFR-3 (:41) needs no change; it already reads "(sequential; ~half that if a provider batch backend is used)".

**Recommendation.** Reword FR-11 to "through the configured LLM_BATCH_BACKEND (sequential by default)" and drop the `anthropic` backend from v1 scope entirely (Appendix B), since no path in this deployment can reach it. Keep NFR-3's "~half that if a provider batch backend is used" as conditional, not assumed.

### F110 · FR-11 mandates the Anthropic Message Batches API, which the Vertex-first deployment cannot use

**Contradiction** · **PARTIAL** · BP §0.1 FR-11 vs §0.4 A-6, SD §5.6 backfill backends, §12 Phase 5 · found by the *scope-sequencing* reader

**Evidence**

```
BLUEPRINT.md:32 — "FR-11 | **Backfill.** Ingest the previous 12 months from archive pages using the Message Batches API; produce a thread backtest report."  vs  BLUEPRINT.md:62 — "Backfill runs through sequential throttled calls by default; provider batch APIs are an optional optimization."  SYSTEM_DESIGN.md:1329 — "`anthropic` (optional) | `anthropic/` provider only | Anthropic Message Batches (the one place a provider-specific client may be used…)".  BLUEPRINT.md:449-450 — "`extract batch-submit` (LLM_BATCH_BACKEND: sequential by default; … vertex/anthropic backends only if verified)".
```

**Why it matters.** FR-11 is the only statement of the backfill requirement and it names a vendor API that is unreachable on the stated first deployment (Vertex credentials, no Anthropic key). Delivered literally it violates A-6 and invariant 7; delivered per §5.6 the requirement register is wrong. A requirements-driven implementer will waste the Phase 5 slot trying to make the anthropic backend work.

**Corrected claim (act on this, not the title).** FR-11 (BLUEPRINT.md:32) is worded in stale, vendor-specific terms — "using the Message Batches API" — while every other statement of the backfill requirement says the opposite: A-6 (line 62) and NFR-3 (line 41) in the same section, the env template (line 523), §12 Phase 5 (lines 449-450) and SD §5.6 (lines 1191, 1323-1330) all make sequential throttled calls the default and provider batch APIs an optional, VERIFY-gated optimization. This is an editorial inconsistency in one table cell, not a design contradiction: it does not violate A-6 (which itself states the sequential default in the same paragraph) and does not violate invariant §13.4-7, which at line 568 explicitly exempts "the optional batch backends" from the no-provider-SDK rule. Phase 5's own checklist ("vertex/anthropic backends only if verified") prevents the predicted misimplementation. Fix by rewording FR-11 to "using the configured batch backend (sequential by default; provider batch APIs optional)"; leave §5.6 as is.

**Recommendation.** Reword FR-11: "Ingest the previous 12 months from archive pages using the configured batch backend (sequential by default; provider batch APIs optional); produce a thread backtest report." Leave §5.6 as is.

### F111 · Phase 5 DoD "all three success criteria" is undefined and conflicts with its own eval task

**Ambiguity** · **PARTIAL** · BP §12 Phase 5 DoD vs §11.2 metric table, §11.3, §11.4 · found by the *scope-sequencing* reader

**Evidence**

```
BLUEPRINT.md:455 — "Definition of Done: all three success criteria reported green by CLI commands".  The phase task asks for only two fields: BLUEPRINT.md:451 — "`eval run` ≥ 90 % on effective_date and applies_to; fix rules/prompt until met".  But §11.2 sets eight targets, e.g. BLUEPRINT.md:350 — "| `effective_date_kind` | accuracy | ≥ 85 % |", BLUEPRINT.md:353 — "| `reference_number` | exact match | ≥ 98 % (regulators) |", BLUEPRINT.md:356 — "| `doc_kind` | accuracy | ≥ 95 % |"; §11.3 targets BLUEPRINT.md:362 — "Target: 0 events > 6 h; p95 ≤ 90 min"; §11.4 targets BLUEPRINT.md:366 — "Success: ≥ 1 such thread per month".
```

**Why it matters.** "Three success criteria" is never enumerated anywhere in either document. Read as §11.2/§11.3/§11.4 it means all eight accuracy targets must be green; read as the task line it means two. That is the difference between shipping and an open-ended prompt-tuning loop on a 100-item gold set, and it is the gate for declaring v1 done.

**Corrected claim (act on this, not the title).** BLUEPRINT §12 Phase 5's DoD phrase "all three success criteria" relies on an implicit cross-reference: the three criteria are §11.2 `eval run`, §11.3 `eval freshness` and §11.4 `threads backtest` — the three measured subsections of "§11. Evaluation and success criteria", and the same three commands named in the Phase 5 tasks at BLUEPRINT.md:451 and :453 — but §12 never names them and §11 never numbers them. Relatedly, §11.2's gating rows are indicated only by bold (`effective_date` and `applies_to`, the two fields the :451 task names) rather than stated in prose, so the blocking-vs-reported status of the other six rows is inferred from typography. There is no conflict between the DoD and the eval task, and no risk of an eight-target gate: the specific task line governs and the bolding agrees with it. Fix is editorial — make §12's DoD read "all three §11 success criteria (§11.2 `eval run`, §11.3 `eval freshness`, §11.4 `threads backtest`)" and add one sentence under the §11.2 table saying the bolded rows gate v1 while the rest are reported. Nothing an implementer writes changes.

**Recommendation.** Rewrite the DoD as an explicit list: "(1) `eval run`: effective_date ≥ 90 %, applies_to ≥ 90 % exact-set — the other §11.2 rows are reported but non-blocking in v1; (2) `eval freshness`: 0 events > 6 h; (3) `threads backtest`: ≥ 1 confirmed cross-issuer thread per month over the backfilled window."

### F112 · §11.1's 100-item gold composition assumes BSE is enabled and that editorial bodies can be labelled

**Runtime risk** · **PARTIAL** · BP §11.1 vs §0.4 A-4, §13.4-5, §11.2, §12 Phase 5 · found by the *scope-sequencing* reader

**Evidence**

```
BLUEPRINT.md:343 — "Target composition (100 items): 45 RBI (30 circulars incl. 5 extensions, 5 master directions, 10 press releases), 25 NPCI (5 scanned), 15 SEBI, 10 BSE filings, 5 editorial."  vs  BLUEPRINT.md:60 — "the adapter is disabled if they forbid this use" (A-4) and BLUEPRINT.md:434 — "adapters/bse.py (if enabled)".  For editorial: BLUEPRINT.md:566 — "Sources with `retention='excerpt'` never have `raw_documents.storage_path` or text longer than 300 chars", while the metrics are regulator-only fields, e.g. BLUEPRINT.md:353 — "| `reference_number` | exact match | ≥ 98 % (regulators) |".  Phase 5 depends on it: BLUEPRINT.md:451 — "Gold set to 100 items (stratified per §11.1)".
```

**Why it matters.** If the A-4 decision disables BSE, 10 of the 100 items cannot exist and there is no stated fallback composition — yet the Phase 5 DoD says the stratified 100-item set must be built. The 5 editorial items are labellable only on a 300-char excerpt (no body is ever stored, and `gold_items.raw_document_hash` would pin a document whose text was never persisted), and none of the §11.2 metric fields apply to them, so they contribute nothing measurable while diluting the per-issuer table.

**Corrected claim (act on this, not the title).** §11.1 states its 100-item composition unconditionally, although BSE enablement is an open Phase 0 VERIFY (A-4 / V8) and the rest of the blueprint already handles that contingency ("adapters/bse.py (if enabled)" at :434; "a BSE filing (or newsroom item)" in the Phase 4 DoD at :441). §11.1 should carry the same conditional — reallocate the 10 BSE items to newsroom/company filings if bse_announcements.enabled=false. Separately, the 5 editorial items are fine to label and re-attach (raw_documents.content_hash is the hash of the fetched bytes regardless of retention, and a 300-char excerpt is persisted — §3 DDL lines 228–234), and §5.8 emits references_out, topics and relevance_score, which §11.2 can score; but §5.8 emits no effective_date, effective_date_kind, applies_to, change_type or doc_kind, so those five rows would be null==null free passes in five of the eight metric denominators. §11.1/§11.2 should say editorial items are scored only on the fields §5.8 produces and excluded from the regulator-field denominators (the reference_number row already does this with "(regulators)"). This is a documentation clarification, not a design flaw: Phase 5's DoD measures accuracy thresholds, not the exact per-issuer counts.

**Recommendation.** Define the composition conditionally: BSE quota → newsroom/RBI-press-release filings when `bse_announcements.enabled=false`; drop the 5 editorial items from the accuracy gold set (or score them on a separate light-extraction metric: summary presence, references_out F1, relevance band) and restate the target as "≥ 85 regulator items".

### F113 · §11.4 backtest needs a `thread_reviews` table and a confirm UI that no DDL, API or phase creates

**Contradiction** · **PARTIAL** · BP §11.4 vs SD §3.2, SD §7, BP §12 Phase 0 / Phase 5 · found by the *scope-sequencing* reader

**Evidence**

```
BLUEPRINT.md:366 — "Success: ≥ 1 such thread per month, each manually confirmed correct (a `confirmed_at` column in a small `thread_reviews` table written via the UI)."  The §3 DDL has no such table — the nearest is SYSTEM_DESIGN.md:510 — "CREATE TABLE reviews (" … "event_id uuid NOT NULL REFERENCES events(id)" (per-event field corrections only), and §7 has no thread-confirm endpoint (the write endpoints are SYSTEM_DESIGN.md:1513 `POST /api/v1/events/{id}/review`, :1524 `POST /api/v1/links`, :1530 `DELETE`, :1534 `/threads/{id}/split`, :1540 `/sources/{key}/run`).  Phase 0 fixes the schema: BLUEPRINT.md:381 — "Alembic 0001_initial = §3 verbatim"; Phase 5 then asserts BLUEPRINT.md:453 — "`eval freshness`, `threads backtest`; confirm ≥ 1 cross-regulator thread per month".
```

**Why it matters.** A Phase 5 DoD depends on storage and a UI affordance that are specified nowhere else, so `0001_initial` (written in Phase 0, "exactly §3") will not contain them and the backtest has nowhere to record confirmations. The implementer discovers this in week 10 and must add an unplanned migration, endpoint and page.

**Corrected claim (act on this, not the title).** BLUEPRINT.md:366 (§11.4) names a `thread_reviews` table with a `confirmed_at` column "written via the UI" that appears nowhere else in either document — no table in the §3 DDL (the nearest, `reviews` at SYSTEM_DESIGN.md:510, is per-event field corrections with `event_id NOT NULL` and cannot hold it), no endpoint in §7 (write endpoints are only SD:1513/1524/1530/1534/1540), no confirm affordance in the §7 UI page list, and no task in any §12 phase. This is an unbacked aside, not a contradiction: SD is silent rather than conflicting, and the documents' own precedence rule (SD wins on design) resolves it as "no such table or endpoint". The fix is editorial — delete the parenthetical from §11.4 and let `threads backtest` list the cross-regulator candidates, with the human confirmation recorded in docs/runbook.md or the Phase 5 checklist, which is all BP:453 and the Phase 5 DoD actually require. Adding a table, an endpoint and a page for a single post-backfill QA pass is not warranted.

**Recommendation.** Add `thread_reviews (thread_id uuid PK REFERENCES threads(id) ON DELETE CASCADE, confirmed_at timestamptz, reviewer text, notes text)` to the §3 DDL, plus `POST /api/v1/threads/{id}/confirm` (X-API-Key) to §7 and a confirm button on the thread page — or drop "manually confirmed" from §11.4 and let `threads backtest` just list candidates.

### F114 · §11.4's fixed `--since 2025-09-01` will demand cross-issuer threads for months the backfill never covers

**Runtime risk** · **PARTIAL** · BP §11.4 vs §0.1 FR-11, §12 Phase 5 schedule · found by the *scope-sequencing* reader

**Evidence**

```
BLUEPRINT.md:364 — "### 11.4 Thread backtest (`regthreads threads backtest --since 2025-09-01`)"; BLUEPRINT.md:366 — "grouped by month of the root's `published_at`. Success: ≥ 1 such thread per month".  The ingested window is relative: BLUEPRINT.md:32 — "Ingest the previous 12 months from archive pages"; the phase runs late: BLUEPRINT.md:444 — "## Phase 5: Health, backfill, evaluation, hardening (Week 9–10)" against a document dated BLUEPRINT.md:7 — "| **Date** | 2026-09-06 |" (today is 2026-09-19).
```

**Why it matters.** Phase 5 lands ~Nov–Dec 2026 at the stated 10–12 h/week pace. A 12-month backfill then starts around Nov 2025, but the backtest is pinned to 2025-09-01, so the first two or three monthly buckets are empty by construction and the "≥ 1 cross-issuer thread per month" criterion — one of the phase's exit conditions — fails for reasons that have nothing to do with linking quality. The implementer will misread empty buckets as a threading bug and tune config/linking.yaml against noise.

**Corrected claim (act on this, not the title).** §11.4 is the only §11 success criterion pinned to an absolute date (`--since 2025-09-01`) while FR-11 (:32) defines the backfill window relatively ("the previous 12 months") — a one-line inconsistency that will read as stale whenever Phase 5 (:444, Week 9–10) actually runs. It is not a phase-blocking risk: the Phase 5 traversal is year-granular for RBI and NPCI (:448), so the months in question are covered as a superset rather than missing "by construction", the drift from the 2026-09-06 document date is roughly two months, and :366 groups by the months of roots that exist rather than enumerating calendar months. Fix: state the window relatively in §11.4 (e.g. `--since` defaulting to today − 12 months, matching FR-11 and §11.3's `--days 30`). No per-month coverage-reporting machinery is needed.

**Recommendation.** Default `--since` to the actual backfill horizon (`min(events.published_at)` or `today − 12 months`) and have `threads backtest` report coverage per month so empty buckets are labelled "no data" rather than "failed".

---

## Phase any

### F115 · PyMuPDF is AGPL-3.0 and the app serves a web UI — the network clause attaches

**Runtime risk** · **CONFIRMED** · BP §1 table:85 / §1.1:124 vs §7 (API + UI) · found by the *stack-deps* reader

**Evidence**

```
BLUEPRINT.md:85 — `| PDF text | **PyMuPDF** (`fitz`) | Fast, robust layout-aware text, per-page rendering for OCR fallback. | pdfminer.six (slow); pypdf (poor layout). |`
BLUEPRINT.md:124 — `  "pymupdf>=1.24",`
Retrieved https://pypi.org/pypi/pymupdf/json on 2026-09-19: `"license": "Dual Licensed - GNU AFFERO GPL 3.0 or Artifex commercial license"`, version 1.28.2.
BLUEPRINT.md:92 — `| API + UI | **FastAPI** + **Jinja2** templates + **HTMX**; **uvicorn** | One process serves JSON API and server-rendered pages …`
```

**Why it matters.** AGPL-3.0 §13 triggers on network interaction, not distribution. As long as RegThreads runs for one owner on a LAN this is a non-issue, but the moment the UI or `/search` is exposed to anyone else — a colleague, a client, a hosted demo — the whole application becomes AGPL-obligated source. No other dependency in §1.1 carries a copyleft obligation of that reach (feedgen is LGPLv3+, which linking does not infect the same way). This is a one-line decision now and an expensive one later.

**Recommendation.** Add one line to §10 (security/compliance checklist) recording the choice: AGPL accepted because v1 is single-user and private. If the UI is ever exposed beyond the owner, either publish the source or swap `parse/pdf.py` to pypdf/pdfplumber (accepting worse layout) — keep the PDF text extraction behind the existing `parse/pdf.py` boundary so the swap stays a one-file change.

---

## Appendix A — rejected claims

Raised by a reader, then refuted by its verifier. Listed so the same ground is not re-audited.

- ddl: §5.0 says the dedup merge 'links the newer raw document', but events.raw_document_id is a single scalar FK
- ddl: reference_aliases.alias is a global PRIMARY KEY, so the documented two-path ingestion path throws on insert
- llm: Daily LLM cap x 30 ($15) exceeds the monthly cap ($10); the two budgets cannot both hold
- llm: budget.py needs the LiteLLM price map before the call, but invariant 7 forbids it importing litellm and caps.py exposes only a boolean
- llm: Invariant 7 requires the probe's own LLM call to pass budget.check(), which needs the price the probe exists to discover
- llm: Phase 0 cannot be closed: `llm probe` needs a Vertex service-account JSON, project, region and Model Garden enablement that do not exist yet
- llm: `google-cloud-aiplatform>=1.70` pinned as a core dependency is both unnecessary and below litellm's own floor
- phase0: settings.py validator makes VERTEXAI_PROJECT mandatory at import, so every Phase 0 CLI command dies without it
- phase0: "cost resolved" in the DoD needs LLM_PRICE_* values the owner must read off a pricing page; guessing them is forbidden
- phase0: BSE Terms of Use (V8) is a legal judgement the implementer cannot make; it gates bse_announcements.enabled
- phase0: Watchlist ships literal "VERIFY" scrip codes that Phase 0 `sources sync` will write into the DB
- phase0: Invariant 11 says the probe resolves every VERIFY marker, but 6 of 16 Appendix A rows need a human
- phase0: Invariant 7 requires every LLM call to pass budget.check() and land in llm_calls, but Phase 0 builds neither budget.py nor the repo layer
- phase0: §13.1 bootstraps a fresh `regthreads` directory, but the repo already exists at its own path with docs/ and CLAUDE.md in place
- phase0: §13.1's command list presumes code that Phase 0 has not written yet, and its file order contradicts §13.3
- phase0: Phase 0 task list never names cli.py, db/engine.py or db/repo/*, yet every DoD item is a CLI command hitting the DB
- phase0: `sources probe --all` cannot complete: two shipped sources have placeholder strings instead of URLs, and V10 needs a human to pick a feed
- invariants: CLAUDE.md narrows the litellm-import allowance below what §13.4-7 and §5.6 require
- invariants: events.content_hash is NOT NULL but is undefined for feed-only events with no downloaded document
- config-adapters: NPCI listing_hash short-circuit: the adapter can compute it but may not read the previous run or write the DB
- config-adapters: watchlist.yaml has no `enabled` field and ships `bse_scrip_code: "VERIFY"`, which syncs straight into the BSE query loop
- config-adapters: applies-to expansion direction is stated two ways, and §11.2 scores expanded sets against as-written storage
- extraction-rules: §11.2 verticals ≥90% exact-set is structurally out of reach: the 0.5/0.2 weights straddle the 0.4 threshold and skip the override band
- api-digest-ops: Cursor payload encoding is unspecified — timestamp precision decides whether rows are skipped
- api-digest-ops: Phase 0 DoD requires /health 200, but /health returns 503 until a pipeline tick has run
- stack-deps: google-cloud-aiplatform>=1.70 now resolves to 2.1.3, whose own release notes say pin <2.0.0
- stack-deps: Several §1.1 floors predate a breaking major release; trafilatura is the dangerous one
- stack-deps: V13 is resolvable offline, but the fastembed model download has no cache or preload step anywhere in CI or Docker
- stack-deps: V14: pgvector/pgvector tags exist for pg16 but nothing in the docs says the tag must be pinned
- stack-deps: tesseract is not installed on this machine and no §13.1/CI step installs it, yet unit tests require it
- stack-deps: §9 shows __init__.py only at the package root — `uv run mypy src` will fail on six duplicate `runner` modules
- scope-sequencing: CLAUDE.md bans litellm imports in caps.py/batch.py that §13.4-7 and §5.6 require
- scope-sequencing: "App code never reads VERTEXAI_*" vs §13.3 settings.py validator that must read them
- scope-sequencing: BSE Terms-of-Use decision (A-4 / V8) is a human legal call inside a Phase 0 DoD

## Appendix B — unverified claims

These verifications did not complete. The underlying claims have **not** been checked.


