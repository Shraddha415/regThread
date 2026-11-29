# Runbook

How to operate RegThreads. Everything here is written from the code and the specs: **none of it has been exercised
against the real world yet** (no live fetch, no real model, no real mail). Where a step depends on something the
owner has not supplied, it says so. Commands are `uv run regthreads ...` (or `regthreads ...` inside the container).

## Contents

1. [Add a source](#add-a-source)
2. [A source starts failing](#a-source-starts-failing)
3. [Rotate the API key](#rotate-the-api-key)
4. [Recover from a bad thread merge](#recover-from-a-bad-thread-merge)
5. [Re-extract after a prompt change](#re-extract-after-a-prompt-change)
6. [Run a backfill](#run-a-backfill)
7. [Holidays, alerts and budget](#holidays-alerts-and-budget)
8. [What each feature switch does](#what-each-feature-switch-does)

## Add a source

1. Find the real address and confirm it. Never guess a URL, selector, JSON field or scrip code (CLAUDE.md,
   invariant 11): run `regthreads sources probe <key>` once the source is in the config, and write what you found in
   `docs/source-notes.md` before relying on it.
2. Add a block to `config/sources.yaml` with `enabled: false` first. Keys: `key`, `name`, `source_type`
   (`regulator`, `exchange`, `company`, `editorial`, `community`), `issuer`, `fetch_kind`, `url`, `cadence_minutes`,
   `expected_max_gap_hours`, `retention` (`full` only where the licence allows keeping the text; `excerpt` for news),
   `is_fact_source`, `config`.
3. Pick the adapter. Keys starting `editorial_`, `newsroom_` and `reddit_` use the shared feed adapters
   (`fetch/adapters/feeds.py`) with no code. Any other key needs an adapter in `fetch/adapters/` registered under that
   exact key, with fixtures in `tests/fixtures/<key>/` and a test. Adapters do I/O only through `PoliteClient`.
4. `regthreads sources sync --check` validates the YAML without touching the database; then `sources sync`.
5. Save the probe's response as the fixture, write the adapter test, then set `enabled: true` and sync again. The
   scheduler picks up any enabled source that has an adapter at its next start (`docker compose restart scheduler`).
6. For a company newsroom, `regthreads sources discover-newsrooms <page-url>` prints the feed links a page
   advertises. It makes a real request, so run it deliberately.

BSE and the three Reddit sources ship `enabled: false` on purpose (BSE's terms of use, Reddit's robots.txt). Do not
enable them without reading why in `docs/source-notes.md`.

## A source starts failing

`/sources` and the hourly health run (alerts, if email or Telegram is set up) tell you which. In order:

1. **See it.** `/sources` shows "Not responding", "N failures in a row", "Paused after 5 failures", or "Nothing new
   since ...". `GET /api/v1/sources/<key>/health` has the same numbers; `docker compose logs scheduler` has the errors.
2. **Is it the site or us?** Open the source's URL in a browser. A 403 or a block page means the site has started
   refusing us (do not work around it: note it in `docs/source-notes.md`, set `enabled: false`). A changed layout
   means the adapter needs a fix: save the new response over the fixture, update the selector, extend the test.
3. **The breaker.** After five consecutive failed runs the source pauses for 6 hours (one `circuit_open` alert, then
   one more per IST day while it stays open). Fixing the cause is enough; the next run after the pause ends closes it.
   To clear it sooner, restart nothing: run `regthreads fetch <key>` once it has been fixed and the pause has passed.
4. **"Nothing new" is not always a fault.** Staleness counts working hours (Mon-Fri 09:00-19:00 IST, minus
   `config/holidays.yaml`) for regulators and exchanges. If a real holiday triggered an alert, add the date to
   `config/holidays.yaml`. BSE and some feeds are naturally quiet.
5. **Parse failures.** A document that cannot be read after three tries is marked `failed` (reason `parse_failed`)
   with one `parse_failure` alert a day. Find them with the Review page or `GET /api/v1/stats`; fix the cause (usually a
   scanned PDF without OCR: install Tesseract) and reset by deleting the raw document's `parse_attempts`, or correct
   the event by hand on `/review`.

## Rotate the API key

The key guards every write (Settings toggles, Review, thread confirm/split, source run requests). Set a new long
random `API_KEY` in `.env`, then `docker compose up -d api`. There is no second copy to update: the pages ask for the
key in a field and never store it. With no key set at all, every write is refused and the pages say so. Anything that
scripted the old key (a cron job calling the API) must be given the new one.

## Recover from a bad thread merge

Threads are connected components over strong edges, so a wrong merge means a wrong edge. Every merge is in
`thread_merges (survivor_id, absorbed_id, reason, merged_at)`; refused ones are there too with `reason.refused = true`.

1. Find the thread (`/threads/<id>`): the page lists each member with the edge that attached it.
2. Split it: `regthreads threads split <thread-id> <event-id> [<event-id> ...]` moves those events into a new thread
   and **suppresses the edges that crossed**, so the next tick or rebuild does not undo it. (API:
   `POST /api/v1/threads/{id}/split`.)
3. If the edge itself is wrong everywhere, delete it: `DELETE /api/v1/links/{id}`; the affected threads are rebuilt.
4. After changing `config/linking.yaml` thresholds, `regthreads threads rebuild` recomputes every thread (stable ids
   where components did not change).
5. Review the guardrail: `regthreads threads backtest --since 2025-09-01` lists threads over 20 members (over-merging
   candidates) and how many merges were refused. A confirmed-correct thread is recorded with
   `regthreads threads confirm <id>`.

## Re-extract after a prompt change

1. Change the prompt or schema, run the gold set: `regthreads eval run` (and `--stage rules` to see how much the LLM
   is needed). Fix until effective date and applies-to are at least 90%.
2. Bump `EXTRACTION_VERSION` in `.env` and restart. The llm stage re-processes events with a lower
   `extraction_version`, oldest first, within the daily budget, over as many days as it takes. Reviewed events
   (`extraction_status = 'reviewed'`) are never overwritten. Changing `LLM_MODEL` alone does **not** re-extract.
3. Watch the spend: `GET /api/v1/stats` (`llm_spend_today_usd`, `llm_spend_month_usd`) and the hourly budget alerts
   (a warning at 80% of the day's cap, another when it is spent; both can fire the same day).

## Run a backfill

Tooling only exists; **it has never been run**. It costs LLM money (target at most $20 for roughly 5,000 documents with the
sequential backend) and makes many polite requests to the regulators' sites. Do it deliberately, once.

1. Prerequisites: a real `CONTACT_EMAIL`, a working `LLM_MODEL` (`regthreads llm probe` passes), `regthreads sources
   probe --all` done, enough disk in `DATA_DIR`.
2. Turn the switch on: `regthreads features enable backfill` (off by default; the commands below refuse without it).
3. `scripts/backfill.sh 2024 2025 2026` runs the whole sequence, or by hand:
   - `regthreads backfill rbi_circular_index --year 2025 --year 2026`: walks the archive (GET the index, then one
     ASP.NET postback per year with `hdnMonth=0`, see source-notes V3). SEBI and NPCI have no verified archive, so
     `regthreads backfill sebi_rss` is a normal fetch of the listing they serve. Repeating a backfill creates nothing.
   - `regthreads parse --limit 5000` and `regthreads extract rules --limit 5000`
   - `regthreads extract batch-submit --limit 500 [--daily-budget 5]`: LLM extraction oldest-first, throttled to
     `LLM_BACKFILL_RPM`, stopped by the budget (`--daily-budget` raises the cap for this run only). If the cap
     stops it, run it again tomorrow: what is left is still `rules_done`.
   - `regthreads extract batch-poll`: finishes anything `in_progress` (the sequential backend never leaves any).
   - `regthreads link resolve-pending`, `link run`, `threads rebuild`
4. `LLM_BATCH_BACKEND=vertex` or `anthropic` fail with a "not verified" message on purpose: provider batch APIs are
   VERIFY items (SYSTEM_DESIGN §5.6). Verify, record in `docs/source-notes.md`, then implement in
   `extract/llm/batch.py`. Until then keep `sequential`.
5. Afterwards: `regthreads features disable backfill`, `regthreads threads backtest`, `regthreads eval run`,
   `regthreads eval freshness --days 30`.

## Holidays, alerts and budget

- **Holidays.** `config/holidays.yaml` is empty on purpose (Appendix A V15 is an owner item: copy RBI's "Bank
  Holidays" list once a year). Empty is correct but counts public holidays as working days.
- **Alerts** are stored once per kind, source and IST date and are sent by email and Telegram when those are set up
  (`SMTP_*`, `TELEGRAM_*`, with the `alerts_email` / `alerts_telegram` switches). Not configured is a state, not a
  failure: the alert waits unsent until a channel exists. A send that fails is retried next hour.
- **Budget.** The daily and monthly caps are enforced before every model call. Hitting the cap is not an error: the
  stage stops, events stay `rules_done` (shown with "summary pending"), and one alert is raised. `LLM_DAILY_BUDGET_USD=0`
  means rules only.
- **Maintenance.** Fetch history older than 90 days is deleted nightly at 03:30 IST (each source's newest rows are
  kept, because the next fetch reads them). `regthreads prune` runs it by hand.

## What each feature switch does

On the Settings page (needs the API key) or `regthreads features list|enable|disable <key>`. A switched-off part does
nothing, logs why, and loses nothing; switching it on again picks up where it left off. Sources are not switches: they
are `enabled` in `config/sources.yaml`.

| Switch | What it does | Default |
|---|---|---|
| `fetch` | Download new documents from the enabled RBI and SEBI sources. | on |
| `parse` | Turn downloaded PDFs and pages into text and detect their language. | on |
| `extract_rules` | Pull reference numbers, dates, who it applies to and what changed, using fixed rules. | on |
| `link_citations` | Link a document to the earlier circulars it cites, and resolve citations that were waiting. | on |
| `ocr` | Run text recognition on PDF pages that are scans. Needs Tesseract; without it scans keep native text only. | on |
| `llm_extraction` | Ask the language model to write summaries and fill what the rules missed. It costs money, within the caps. | on |
| `relevance_gate` | Skip documents that are clearly not about payments or lending. Off, every document counts as relevant. | on |
| `embeddings` | Turn each document into a numeric fingerprint for meaning-based search and for finding similar items. | on |
| `similarity_links` | Link documents that read alike. These are suggestions only and never merge stories. | on |
| `announcement_pairing` | Connect an RBI or SEBI press release to the circular it announces, from the same issuer within three days. | on |
| `threading` | Gather a circular and its amendments, extensions and follow-ups into one story with a current deadline. | on |
| `thread_summaries` | Write a short summary of each story when it changes, at most once a day each. Costs money, within the caps. | on |
| `news_layer` | Collect news articles. Only a short excerpt and an own-words summary are kept, and they attach to stories. | on |
| `community_layer` | Collect forum posts about regulation, shown apart as unverified. The author is never stored. | on |
| `company_layer` | Collect company filings and newsroom posts, and link documents to the companies they name. | on |
| `digest` | Write the morning summary of what changed and store it in the archive. | on |
| `digest_email` | Email the daily digest. Without mail settings it only reports that it is not set up. | on |
| `digest_telegram` | Post the daily digest to Telegram. Without bot settings it only reports that it is not set up. | on |
| `atom_feed` | Offer the latest relevant documents as a feed that any feed reader can follow. | on |
| `guided_tour` | Offer the short guided tour of the briefing page the first time someone opens it. | on |
| `health_checks` | Every hour, look for sources that stopped delivering, a tripped breaker, spent budget or failed parsing. | on |
| `alerts_email` | Send new alerts by email. Without mail settings it only reports that it is not set up. | on |
| `alerts_telegram` | Send new alerts to Telegram. Without bot settings it only reports that it is not set up. | on |
| `prune` | Delete fetch records older than 90 days, always keeping each source's latest one. | on |
| `backfill` | Permit the archive and bulk-extraction commands. Off until someone decides to spend the time and money. | off |
