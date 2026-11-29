# Product

<!-- impeccable:product-schema 1 -->

Derived from `docs/BLUEPRINT.md` §0 and `docs/SYSTEM_DESIGN.md` §7–§8, not from an interview. Lines
marked *(assumed)* were inferred and are the first things to correct.

## Platform

web

## Users

One person at an Indian payments or lending fintech (compliance, product or legal) who has to answer
"what changed, does it apply to us, and by when" (BLUEPRINT A-1). They open it at a desk at the start of
the working day, in daylight, on a laptop *(assumed)*, and come back for ad-hoc lookups when a colleague
asks about a specific circular. They know the vocabulary (PA, PPI, NBFC, master direction) and do not
need it explained; they do need to trust that nothing was missed.

## Product Purpose

RegThreads polls RBI, NPCI, SEBI and news feeds, normalizes every item into one record, extracts who it
applies to and when it takes effect, and links related documents into a thread. Success is the user
finishing their morning check in a few minutes and knowing the current deadline for anything that
binds their company.

## Positioning

Related documents become one thread with one *current* effective date: an extension issued by RBI moves
the deadline shown on the original circular's story. Every extracted value states whether a rule, the
model or a person set it.

## Operating Context

- Regulator circulars are short letters with a reference number, an addressee block and an effective
  date. Reference numbers (`RBI/2025-26/28`) are how users cite and search documents.
- The Indian financial year (1 April – 31 March) and IST govern every date.
- The same information is also sent as an 08:00 IST digest and an Atom feed; the UI is the archive and
  the place to check detail.
- The monitor can fail silently (a site redesign returns 200 with nothing in it), so "is it still
  watching?" is a first-class user question.

## Capabilities and Constraints

- Server-rendered FastAPI + Jinja2 + HTMX (§7). No client framework, no JS build step.
- Single user. Reads are open; writes need an API key (not part of this surface yet).
- The pipeline that fills `events` and `threads` is Phase 1–3 and not built. Until it is, the UI is
  developed against clearly labelled sample data from `scripts/dev_seed.py` (BLUEPRINT §12 allows UI
  work against seed data in any phase).
- Terms: *event* (one document), *thread* (a story), *applies to* (entity-type codes), *effective date*,
  *fact source* (regulator or exchange) versus coverage (news).

## Evidence on Hand

- Real: the 21 configured sources, 51 entity types, 19 watchlist companies, and probe fixtures under
  `tests/fixtures/`.
- Not available and must not be invented as real: actual extracted circulars, accuracy figures, LLM
  spend history. Sample events are synthetic and labelled as such in the UI.

## Product Principles

1. Deadlines first. "By when" is the answer people act on.
2. Relevance is personal. The user states what their company is regulated as; everything else is
   filtered or marked against that.
3. Show the working. Every extracted fact carries its provenance and a link to the original document.
4. Quiet is a state to prove. The page distinguishes "nothing new" from "not watching".

## Accessibility & Inclusion

WCAG AA contrast, full keyboard operation, visible focus, no information carried by color alone,
reduced-motion respected.
