# ADR 0003 - rules first, the LLM fills gaps

Status: accepted (Phase 1-2).

## Context

Reference numbers, dates and "who it applies to" must be right: a wrong effective date is worse than none. Models
are cheap but not deterministic, can invent identifiers, and cost money on every document.

## Decision

Extraction runs in two stages. **Rules** (`extract/rules/`: reference grammars, date patterns, applies-to phrases,
change type, relevance) run on every document and record where each field came from, with a confidence. The **LLM**
runs only on documents the rules left undecided, under a hard daily and monthly budget, through LiteLLM in one module
(`extract/llm/client.py`). Identity fields (`reference_number`, `reference_aliases`, `dedup_key`, `content_hash`) are
set only by rules or the driver, never from model output. A model's answer is validated against a Pydantic schema
and merged field by field: trusted rule results are kept, and `reviewed` rows are never overwritten.

## Consequences

- With no model configured, or the budget spent, the system still works: events stay `rules_done` and are shown with
  a "summary pending" marker.
- Every pipeline call passes the budget check and is logged in `llm_calls`.
- The gold set (`eval run`) can score the rules alone, which says how much the model is actually needed.
