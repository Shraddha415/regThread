#!/usr/bin/env bash
# The §12 Phase 5 backfill, in order: archives -> parse -> batch extract -> link -> rebuild threads.
#
# NOT RUN, NOT TESTED against the real world: no site was fetched and no model was called while this was written.
# Read docs/runbook.md ("Run a backfill") first. It costs real LLM money (target <= $20 for ~5,000 documents) and
# makes many requests to the regulators' sites, politely and slowly. Needs CONTACT_EMAIL, LLM_MODEL and credentials.
#
#   scripts/backfill.sh 2024 2025 2026        # RBI index years; SEBI and NPCI listings once
#   DAILY_BUDGET=5 BATCH_LIMIT=500 scripts/backfill.sh 2025
set -euo pipefail

if [ "$#" -lt 1 ]; then
  echo "usage: $0 YEAR [YEAR ...]" >&2
  exit 2
fi

RT="uv run regthreads"
YEAR_ARGS=()
for y in "$@"; do YEAR_ARGS+=(--year "$y"); done

$RT features enable backfill

# 1. archives (the driver deduplicates, so this is safe to repeat)
$RT backfill rbi_circular_index "${YEAR_ARGS[@]}"
$RT backfill sebi_rss
for key in npci_upi npci_rupay npci_imps npci_nach npci_aeps npci_bbps npci_netc; do
  $RT backfill "$key" || echo "skipped $key (disabled or unreachable)" >&2
done

# 2. parse and rules, in the normal pipeline order (no LLM yet)
$RT parse --limit 5000
$RT extract rules --limit 5000

# 3. LLM extraction, oldest first, under the budget. Repeat tomorrow if the cap stopped it.
$RT extract batch-submit --limit "${BATCH_LIMIT:-500}" ${DAILY_BUDGET:+--daily-budget "$DAILY_BUDGET"}
$RT extract batch-poll

# 4. link and rebuild
$RT link resolve-pending
$RT link run
$RT threads rebuild

$RT features disable backfill
echo "backfill finished; run 'regthreads threads backtest' and 'regthreads eval run'"
