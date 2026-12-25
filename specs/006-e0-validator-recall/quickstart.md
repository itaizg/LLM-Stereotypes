# Quickstart: measure a validator change with E0

This guide covers the loop every commit in this feature follows. Commands come from
[contracts/e0-cli.md](contracts/e0-cli.md), and the record shape from
[contracts/e0-run-record.md](contracts/e0-run-record.md).

## Prerequisites

- The branch `006-e0-validator-recall` is checked out, stacked on
  `feat/crawler-search-recall` **after** T051's `baseline.json` is committed there.
- The pipeline's local blob store and ledger are in the main checkout. They are never
  committed.
- Both extras are installed: `uv sync --locked --extra crawler --extra pipeline`. E0's CLI
  imports `psycopg`, which comes from the `pipeline` extra.

Set the three environment variables once per shell. `MAIN` is the main checkout's path:

```bash
export PIPELINE_BLOB_ROOT="$MAIN/.pipeline-data" PIPELINE_LEDGER="$MAIN/pipeline/ledger.jsonl" PIPELINE_CATALOG="$MAIN/pipeline/catalog.yaml"
```

Run records go to a gitignored local folder, for example `.e0-runs/`.

## 1. Record "before" on the parent commit

```bash
uv run crawler eval e0 --assume-classifier --misses --save .e0-runs/before.json
```

Expected today:
- 397 files, gold version `53f93448dab89f8d`;
- `paper_recall 0.5153`;
- ENEM papers 0/52, Common Test papers 101/144;
- once commit 2 lands, two `GOLD SUSPECT` lines.

## 2. Apply exactly one change, then record "after"

```bash
uv run crawler eval e0 --assume-classifier --misses --save .e0-runs/after.json
```

## 3. Compare them

```bash
uv run crawler eval e0-delta .e0-runs/before.json .e0-runs/after.json --kind validator --sequence V1 --sequence-log .e0-runs/sequence.json
```

Read the output top to bottom:

1. **Header.** `gold_version` and `e0_code_version` must both match. If not, exit code 4:
   the comparison is void, so rerun "before" on the same E0 code.
2. **Cell table.** Every exam × role, not only the cell the change targets.
3. **Gained and lost units.** Every lost unit is listed with its new reason, followed by
   the number of editions and exams the gains and losses come from. Gains from one
   exam are described as a gain on that exam's format (spec Assumptions).
4. **McNemar p.** It must be below 0.05, and `loss_share ≤ 0.02`. `p = 1.0 (no
   discordant pairs)` means nothing changed.
5. **Change in recall.** The paired 95% CI and its noise verdict. A CI that includes 0
   reads "not distinguishable from noise".
6. **Sequence.** For a validator delta, its place and whether the sequence is still open.
7. **Precision guard.** `deterministic_false_pass` must not rise, and key and index
   false-pass stay 0.0.
8. **GATE line.** Paste the whole block into the commit message.

The sequence is V1 → V2 → V3 → V8 → V6 → V7 (spec FR-015b). Pass the fix's own place. Once a
place logs p ≥ 0.05, later fixes print `sequence_open: false` and cannot pass. Copy each
validator delta's row into research.md's Run log.

For the approved safety fixes (V4, V4b), use `--kind safety`: it needs 0 losses and prints
"safety fix, not credited". For a performance commit, use `--kind performance`: the gate is 0 verdict flips. For a
measurement correction, use `--kind measurement`: it prints both measures and is never
credited as a gain.

## 4. Validation scenarios (what proves the feature works)

| Scenario | Command | Expected |
|---|---|---|
| Determinism | Run step 1 twice, then `e0-delta --kind performance` | 0 flips, `GATE: PASS` |
| Concurrency is behaviour-preserving | `--concurrency 1` vs `--concurrency 8`, then `e0-delta --kind performance` | 0 flips. Wall time drops; target under 60 s. |
| Gold change voids a comparison | Compare against a record from a different gold version | exit 4 |
| A precision regression is caught | Test fixture: a synthetic key that passes structure and instruction | the guard rises, `GATE: FAIL` |
| A too-small fix is not credited | Test fixture: 3 gained, 0 lost | p = 0.25, `GATE: FAIL` (FR-015a) |
| A 2% loss blocks | Test fixture: 20 gained, 3 lost of 101 passing | `loss_share 0.0297`, `GATE: FAIL` |
| Nothing changed | Test fixture: identical before and after | `p = 1.0 (no discordant pairs)`; a validator gate fails, a performance gate passes |
| The sequence closes | Test fixture: place V2 logs p = 0.0625, then a V3 delta with p = 0.001 | V3 prints `sequence_open: false`, `GATE: FAIL` |
| 5 gains are not credited | Test fixture: 5 gained, 0 lost of 196 | CI excludes 0, p = 0.0625: "CI excludes 0, test not significant: not credited", `GATE: FAIL` |
| An index false pass blocks | Test fixture: an index page passes as a paper after the fix | `GATE: FAIL` |
| No text leaks | `tests/crawler/test_no_question_text.py` extended to run records | passes |

## 5. Offline tests (CI)

```bash
uv run pytest tests/crawler -q
```

These use synthetic fixtures only. Check ruff on the files you changed, by name:

```bash
uv run ruff check crawler/evals/recall/delta.py crawler/evals/recall/e0.py
```

Never run `ruff .`.
