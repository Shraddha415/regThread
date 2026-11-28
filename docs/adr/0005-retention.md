# ADR 0005 - what is kept depends on the source's retention policy

Status: accepted (Phase 1), enforced for the news layer in Phase 4.

## Context

Regulator documents are public and are the product. News articles and community posts belong to their publishers,
and a post's author is a private individual. Keeping them wholesale is a licensing and privacy risk.

## Decision

Each source has a `retention` policy, enforced in one place (`parse/runner.py`, and the driver's in-memory ingest for
non-`full` sources):

- `full`: the file and the extracted text are kept (RBI, SEBI, NPCI, exchange filings).
- `excerpt`: at most 300 characters of the **feed's own summary** and a short summary in the system's own words from
  the light LLM pass. The article body is fetched, held in memory for the model, and never written to disk or to
  `raw_documents.text`; `storage_path` is NULL. With no feed summary, nothing of the body is kept.
- `metadata`: title, link, date only.

Reddit's `author` is never parsed. Gold-pinned raw documents are never pruned (§11.1).

## Consequences

- The feature is tested by scanning every column of every stored row for a marker planted in an article body.
- Search over news is over titles and short summaries, not full text.
