# Data Model: E0 validator recall

All models are Pydantic `Contract`s in `crawler/evals/recall/recordings.py` (run records)
and `crawler/evals/recall/delta.py` (deltas). None of them holds file text.

## GoldFile (existing, unchanged)

One human-approved file in the blob store: `exam`, `edition_id`, `role`
(`paper | key | index_page`), `url` (normalised), `sha256`, `content_type`,
`expected_language`, `edition_papers` (index pages only).

- Identity: `(url, sha256)`.
- The set's fingerprint is `gold_version()`, a hash of the sorted
  (url, sha256, role) list.

## FileVerdict (new): one gold file's outcome in one run

| Field | Type | Notes |
|---|---|---|
| `url` | str | redacted like the existing miss list |
| `sha256` | str | joins verdicts across runs |
| `exam`, `edition_id`, `role` | str | `edition_id` lets a delta count the editions behind its gains and losses (FR-015d) |
| `passed` | bool | the check-3 verdict |
| `matched` | bool | the verdict agrees with the role (E0's `_matches`) |
| `reason` | str | `passed`, a `ReasonCode` value, `harvest_incomplete` or `false_pass` |
| `item_count` | int \| None | |
| `choice_counts` | list[int] \| None | |
| `instruction_hits` | int \| None | |
| `language` | str \| None | detected |
| `pages_read` | int \| None | |
| `active_markers` | list[str] | names only (FR-009) |
| `size_bytes` | int | from the blob |
| `deterministic_pass` | bool | the structure **and** instruction checks pass, whatever the page type (FR-007) |
| `found_links` | list[str] | index pages: the approved papers harvested |
| `key_located` | bool \| None | papers: per M3 once it lands, else the per-file key status |
| `elapsed_s` | float | seconds, for performance reporting |

## E0RunRecord (new): what `crawler eval e0 --save PATH` writes

| Field | Type | Notes |
|---|---|---|
| `schema_version` | int | starts at 1 |
| `mode` | `assumed \| cached \| live` | |
| `gold_version` | str | the FR-003 fingerprint |
| `e0_code_version` | str | hash of the E0 module sources. Both runs of a delta must agree unless the delta is declared a measurement correction. |
| `git_sha` | str | commit the run was made on |
| `created_at` | datetime | UTC |
| `wall_time_s` | float | |
| `concurrency` | int | P1 |
| `metrics` | E0Metrics | existing, plus the fields below |
| `verdicts` | list[FileVerdict] | sorted by (exam, role, url, sha256) |
| `gold_suspects` | list[GoldSuspect] | M2 |

The record is local and gitignored. Only E0Metrics counts go into a baseline, and never
assumed-mode ones (T051).

### E0Metrics additions

| Field | Meaning |
|---|---|
| `index_false_pass_rate` | **Redefined by M1**: index pages passed as papers / index pages |
| `index_harvest_miss_rate` | **New (M1)**: index pages whose approved papers were not all harvested / index pages. Holds what the old number mixed in. |
| `deterministic_false_pass` | **New (FR-007)**: keys plus index pages with `deterministic_pass` |
| `classifier_calls` | **New (P5)**: count of classifier invocations in the run |

## GoldSuspect (new, M2)

A gold file whose bytes contradict its role: a PDF-typed role without the `%PDF-`
signature, or a body under 1 KiB.

- Fields: `url`, `sha256`, `role`, `size_bytes`, `signature` (first 8 bytes as hex),
  `title` (an HTML `<title>`, if any, clipped to 60 characters).
- Today it lists 2 ENEM "papers" that are 243-byte firewall block pages.
- A suspect stays in the gold set and is counted until the maintainer re-reviews it in
  the pipeline. Removing it is a measurement correction.

## PairedDelta (new): what `crawler eval e0-delta BEFORE AFTER` computes

| Field | Type | Notes |
|---|---|---|
| `kind` | `validator \| safety \| measurement \| performance` | from `--kind` |
| `gold_version_match` | bool | false voids the comparison (FR-003) |
| `e0_code_match` | bool | must be true for `validator` and `performance` deltas |
| `cells` | list[CellDelta] | per exam × role: files, matched before/after, misses by reason before/after |
| `pair_unit` | `paper \| harvest_link \| key_located` | which paired unit the test used (spec FR-015f) |
| `gained` / `lost` | list[UnitChange] | units flipping into / out of success for `pair_unit` |
| `loss_share` | float | len(lost) / units succeeding before. When that count is 0, any loss makes it 1.0. |
| `gain_clusters` / `loss_clusters` | ClusterCount | distinct editions and exams behind `gained` / `lost` (FR-015d) |
| `mcnemar_b`, `mcnemar_c` | int | losses, gains |
| `mcnemar_p` | float | two-sided exact binomial on b + c. Exactly 1.0 when b + c = 0, printed with "no discordant pairs" (never NaN). |
| `recall_before` / `recall_after` | RateCI | for `pair_unit`, overall |
| `recall_change` | DiffCI | Newcombe hybrid score 95% CI on after − before, from the 4 paired counts (FR-015c) |
| `noise_verdict` | `credited \| not_distinguishable \| ci_only` | `not_distinguishable` when `recall_change` includes 0; `ci_only` when it excludes 0 but p ≥ 0.05 |
| `sequence_position` | str \| None | the fix's place in the FR-015b sequence (`V1`…`V7`), from `--sequence`; None outside it |
| `sequence_open` | bool | false once an earlier place has logged p ≥ 0.05 (read from the run log file passed with `--sequence-log`) |
| `reason_shifts` | list[(sha256, before_reason, after_reason)] | same verdict, different reason |
| `verdict_flips` | int | every role |
| `guard_before` / `guard_after` | int | `deterministic_false_pass` |
| `key_false_pass_before/after` | float | |
| `index_false_pass_before/after` | float | M1 definition |
| `wall_time_before/after_s` | float | |
| `gate` | `pass \| fail` | the rule in the table below |
| `gate_reasons` | list[str] | each failed condition, in words |

### Supporting models

- **UnitChange**: `sha256`, `url` (redacted), `exam`, `edition_id`, `reason_before`,
  `reason_after`. Every lost unit is printed with its after-reason.
- **ClusterCount**: `editions` (int), `exams` (int).
- **RateCI**: `k`, `n`, `rate`, `low`, `high`. Wilson 95%; `rate` is None and the bounds
  are [0, 1] when n = 0.
- **DiffCI**: `diff`, `low`, `high`. Newcombe (1998) method 10, with continuity-corrected
  φ.

`E0Metrics` gains a `RateCI` next to every recall it prints (per exam × role and overall).

### Gate rule

| `kind` | Passes when |
|---|---|
| `validator` | `gold_version_match`, `e0_code_match`, `loss_share ≤ 0.02`, `mcnemar_p < 0.05`, `sequence_open`, `guard_after ≤ guard_before`, key false-pass after = 0.0 **and** index false-pass after = 0.0 |
| `safety` | `gold_version_match`, `e0_code_match`, `mcnemar_b == 0`, `guard_after ≤ guard_before`, key and index false-pass after = 0.0. It prints "safety fix, not credited" and needs the maintainer's approval in the PR (spec FR-015e). The refusal tests are checked by pytest, not by the delta. |
| `performance` | both matches hold **and** `verdict_flips == 0` |
| `measurement` | `gold_version_match` (or a declared gold change), and `e0_code_match == false`. It never passes as a recall gain: the report prints "measurement correction, not credited". |

Any `validator` delta with `mcnemar_p ≥ 0.05` closes the sequence, whatever else it
fails. The run log records that place, and later deltas print `sequence_open: false`.

### Run log (sequence state)

`specs/006-e0-validator-recall/research.md` holds a "Run log" table. Before the first
quality fix it lists the sequence. After each `validator` delta it gains one row: place,
git SHA, b, c, p, gate, and whether the sequence is still open. `e0-delta` reads the
sequence state from a small local file (`--sequence-log PATH`, JSON, gitignored); the
maintainer copies each row into research.md. The table is counts only.

## Lexicon phrase source (documentation, not code)

Each phrase added under this spec gets a YAML comment beside it: the source document
(for example "INEP, ENEM cover instructions"), the date it was checked, and the gold
document frequency (papers / keys / index pages) at the time it was added.
