# Contract: E0 run record (JSON, schema_version 1)

Written by `crawler eval e0 --save PATH`. The record stays local and is never committed.
It holds no text from any file. Field meanings: [data-model.md](../data-model.md).

```json
{
  "schema_version": 1,
  "mode": "assumed",
  "gold_version": "53f93448dab89f8d",
  "e0_code_version": "<16 hex>",
  "git_sha": "<40 hex>",
  "created_at": "2026-12-08T20:07:50Z",
  "wall_time_s": 175.1,
  "concurrency": 1,
  "metrics": {
    "groups": [{"exam": "enem", "role": "paper", "files": 52, "matched": 0,
                "misses": 52, "miss_reasons": {"no_instruction_phrase": 45},
                "recall_ci": {"k": 0, "n": 52, "rate": 0.0, "low": 0.0, "high": 0.0688}}],
    "paper_recall": 0.5153,
    "paper_recall_ci": {"k": 101, "n": 196, "rate": 0.5153, "low": 0.4457, "high": 0.5843},
    "key_false_pass_rate": 0.0,
    "index_false_pass_rate": 0.0,
    "index_harvest_miss_rate": 0.7333,
    "deterministic_false_pass": 0,
    "language_accuracy": 0.9133,
    "key_located_rate": 0.0,
    "index_harvest_recall": 0.2667,
    "classifier_calls": 161
  },
  "verdicts": [
    {"url": "https://…/2015_PV_impresso_D1_CD1.pdf", "sha256": "…", "exam": "enem",
     "edition_id": "enem-2015", "role": "paper", "passed": false, "matched": false,
     "reason": "no_instruction_phrase", "item_count": 8, "choice_counts": [5],
     "instruction_hits": 0, "language": "pt", "pages_read": 3, "active_markers": [],
     "size_bytes": 5893120, "deterministic_pass": false, "found_links": [],
     "key_located": false, "elapsed_s": 0.81}
  ],
  "gold_suspects": [
    {"url": "https://…/2017_PV_impresso_D1_CD1.pdf", "sha256": "…", "role": "paper",
     "size_bytes": 243, "signature": "3c68746d6c3e3c68", "title": "Request Rejected"}
  ]
}
```

The values in this example are illustrative: the shape is the contract, not the numbers.
The `metrics` numbers shown match today's printed run, except for the fields M1 and
FR-007 introduce, which are written only once those commits land.

**Validation**:
- `verdicts` is sorted by (exam, role, url, sha256), and each (url, sha256) appears
  once.
- Every `exam` × `role` in `groups` equals the corresponding group of `verdicts`.
- Every `*_ci` is a Wilson 95% interval with `low ≤ rate ≤ high` (spec FR-015c).
- No string field is longer than 2,048 characters (URLs). There is no free-text field.
