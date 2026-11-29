# ADR 0004 - threads are components of strong edges between fact documents

Status: accepted (Phase 3), amended in Phase 4 (attachers).

## Context

The product's value is following one regulatory change across its circular, amendment, extension and the
reactions to it. Grouping by similarity alone merges unrelated documents into giant, useless threads.

## Decision

A thread is a connected component over **strong** edges (confidence >= 0.8: citations, amendments, extensions,
withdrawals, same-issuer pairing) among **fact-source** events only. Excluded from merging: non-fact events,
`similar` edges, `discusses` and `reports_on` edges, master-document `supersedes` edges, suppressed edges, and edges
touching exchange or company filings. A thread's root is its earliest addressed fact member; an extension moves the
current date, a withdrawal clears it. Weak edges attach leaves (news, posts) at a per-type threshold but never join
two threads, and exchange or company filings ("attachers", D-143) attach to the thread they respond to without ever
merging two. A merge that would make a thread larger than 60 members is refused, logged in `thread_merges` with
`reason.refused = true` and alerted (`merge_refused`).

## Consequences

- A wrong thread is a wrong edge: `threads split` suppresses the crossing edges so it stays split.
- Every number is in `config/linking.yaml`, validated at load, and untuned until the backtest has real data.
