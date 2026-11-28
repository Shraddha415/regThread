"""Gold-set labelling workflow (SYSTEM_DESIGN section 11.1).

    python scripts/label_gold.py export --n 20 --stratify [--out gold_candidates.yaml]
    python scripts/label_gold.py import --labeller wasim [--in gold_candidates.yaml] [--gold tests/gold/gold_v1.jsonl]

`export` writes extracted events with their *current* values pre-filled; a person corrects them; `import`
validates the file and appends the items to the gold JSONL, re-attached later by `raw_document_hash`.
Nothing is labelled automatically: a pre-filled value is a suggestion, not a label.
"""

from __future__ import annotations

import argparse
import datetime as dt
import sys
from pathlib import Path

from regthreads.db.engine import session
from regthreads.db.repo import gold as gold_repo
from regthreads.eval import gold, metrics


def export(args: argparse.Namespace) -> int:
    with session() as s:
        events = gold_repo.candidates(s, args.n, stratify=args.stratify)
        rows = [
            {
                "raw_document_hash": e.content_hash,
                "issuer": e.issuer,
                "url": e.url,
                "title": e.title,
                "current": metrics.final_prediction(e),
            }
            for e in events
        ]
    count = gold.export_candidates(rows, Path(args.out))
    print(f"wrote {count} candidate(s) to {args.out}; edit `expected`, then run `import`.")
    return 0


def import_(args: argparse.Namespace) -> int:
    try:
        items = gold.import_labelled(Path(args.infile), args.labeller, dt.date.today().isoformat())
    except gold.GoldError as exc:
        print(f"not imported: {exc}", file=sys.stderr)
        return 2
    path = Path(args.gold)
    existing = {i.raw_document_hash: i for i in gold.load(path)}
    for item in items:
        existing[item.raw_document_hash] = item  # a re-labelled document replaces its old label
    gold.dump(existing.values(), path)
    print(f"{len(items)} item(s) imported; {path} now holds {len(existing)}.")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    ex = sub.add_parser("export")
    ex.add_argument("--n", type=int, default=20)
    ex.add_argument("--stratify", action="store_true")
    ex.add_argument("--out", default="gold_candidates.yaml")
    ex.set_defaults(func=export)
    im = sub.add_parser("import")
    im.add_argument("--labeller", required=True)
    im.add_argument("--in", dest="infile", default="gold_candidates.yaml")
    im.add_argument("--gold", default="tests/gold/gold_v1.jsonl")
    im.set_defaults(func=import_)
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
