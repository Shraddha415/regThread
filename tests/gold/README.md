tests/gold/gold_v1.jsonl is empty on purpose. A person must label it: no label in this repository was written by a person yet, and a model's own output is not a gold label.

How: run `python scripts/label_gold.py export --n 20 --stratify`, correct the `expected` block of every item in `gold_candidates.yaml` against the source document, then `python scripts/label_gold.py import --labeller <name>`. The target is 100 items (SYSTEM_DESIGN section 11.1). Until then `regthreads eval run` reports that there is nothing to evaluate.

The harness itself is tested with `tests/fixtures/gold/synthetic_gold.jsonl`, which is synthetic.
