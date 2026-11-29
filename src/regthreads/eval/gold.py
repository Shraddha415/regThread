"""The gold set (§11.1): load, write, and the label-export / label-import workflow.

``tests/gold/gold_v1.jsonl`` is one JSON object per line. **There are no real labels yet**: a person has to
label them (`scripts/label_gold.py`). A missing or empty file is an empty gold set, and the evaluator says
so instead of reporting a score.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import yaml

#: The fields a labeller fills in, in §11.1 order.
EXPECTED_FIELDS = (
    "reference_number", "doc_kind", "change_type", "effective_date", "effective_date_kind",
    "applies_to", "applies_to_exclusions", "references_out", "verticals",
)  # fmt: skip


@dataclass
class GoldItem:
    raw_document_hash: str
    issuer: str
    expected: dict[str, Any]
    url: str = ""
    labeled_by: str = ""
    labeled_at: str = ""
    notes: str = ""
    extra: dict[str, Any] = field(default_factory=dict)


class GoldError(ValueError):
    pass


def load(path: Path) -> list[GoldItem]:
    """Every item in the file. A missing file, blank lines and an empty file all give ``[]``."""
    if not path.is_file():
        return []
    items: list[GoldItem] = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            raw = json.loads(line)
            items.append(
                GoldItem(
                    raw_document_hash=str(raw["raw_document_hash"]),
                    issuer=str(raw["issuer"]),
                    expected=dict(raw["expected"]),
                    url=str(raw.get("url", "")),
                    labeled_by=str(raw.get("labeled_by", "")),
                    labeled_at=str(raw.get("labeled_at", "")),
                    notes=str(raw.get("notes", "")),
                )
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise GoldError(f"{path}:{number}: not a valid gold item ({exc})") from exc
    return items


def dump(items: Iterable[GoldItem], path: Path) -> int:
    rows = [
        json.dumps(
            {k: v for k, v in asdict(i).items() if k != "extra"}, ensure_ascii=False, sort_keys=False
        )
        for i in items
    ]
    path.write_text("".join(r + "\n" for r in rows), encoding="utf-8")
    return len(rows)


def export_candidates(rows: Sequence[dict[str, Any]], path: Path) -> int:
    """§11.1: ``gold_candidates.yaml`` pre-filled with the *current extraction* for a person to correct.

    ``rows``: ``{raw_document_hash, issuer, url, title, current: {field: value}}``.
    """
    doc = [
        {
            "raw_document_hash": r["raw_document_hash"],
            "issuer": r["issuer"],
            "url": r.get("url", ""),
            "title": r.get("title", ""),
            "labeled_by": "",
            "labeled_at": "",
            "notes": "",
            "expected": {f: r["current"].get(f) for f in EXPECTED_FIELDS},
        }
        for r in rows
    ]
    path.write_text(yaml.safe_dump(doc, sort_keys=False, allow_unicode=True), encoding="utf-8")
    return len(doc)


def import_labelled(path: Path, labeller: str, labeled_at: str) -> list[GoldItem]:
    """Read an edited candidates file. An item is accepted only if its ``expected`` carries every §11.1
    field (a labeller who leaves a key out has not decided it) and a hash to re-attach by."""
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or []
    items: list[GoldItem] = []
    for index, row in enumerate(data):
        expected = row.get("expected") or {}
        missing = [f for f in EXPECTED_FIELDS if f not in expected]
        if missing or not row.get("raw_document_hash"):
            raise GoldError(f"item {index}: missing {missing or 'raw_document_hash'}")
        items.append(
            GoldItem(
                raw_document_hash=str(row["raw_document_hash"]),
                issuer=str(row.get("issuer", "")),
                expected={f: expected[f] for f in EXPECTED_FIELDS},
                url=str(row.get("url", "")),
                labeled_by=str(row.get("labeled_by") or labeller),
                labeled_at=str(row.get("labeled_at") or labeled_at),
                notes=str(row.get("notes", "")),
            )
        )
    return items
