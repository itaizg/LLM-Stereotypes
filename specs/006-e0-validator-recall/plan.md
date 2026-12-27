# Implementation Plan: E0 validator recall on real exam papers

**Branch**: `006-e0-validator-recall` (PR #13), stacked on PR #22. Work starts after spec
005's T051 commits `baseline.json`. | **Date**: 2026-12-08 | **Spec**:
[spec.md](spec.md)

**Input**: Feature specification from `specs/006-e0-validator-recall/spec.md`, and local
diagnostics on the 397 gold files ([research.md](research.md)).

## Summary

E0's paper recall is 0.5153 in assumed-classifier mode. The diagnostics show that most
misses have a single, nameable cause, and that several numbers E0 prints are not
measuring what their names say. The plan therefore runs in four stages, each a series of
single-purpose commits, and **no validator commit is credited with a measurement change**.

1. **Make the measurement trustworthy first (measurement commits).** These follow
   FR-004 and FR-007 and land before any fix.
   - **E0 run records and paired deltas.** `--save` writes per-file verdicts. A new
     `crawler eval e0-delta` prints gained and lost units, the McNemar p-value, Wilson
     and paired-change CIs, the 2% loss gate, the fixed-sequence state, the editions and
     exams behind the gains, reason shifts and the precision guard (spec FR-015 to
     FR-015f, research Part E).
   - **Precision guard (FR-007).** The count of keys and index pages that pass the
     structure and instruction checks taken alone.
   - **M1.** Split `index_false_pass_rate` from harvest misses. The rate itself is already
     fixed in PR #16: an incomplete harvest is a miss, not a false pass. What is left is to
     report the harvest misses as a rate of their own.
   - **M2.** List gold suspects, such as the two firewall block pages approved as ENEM
     papers, for the maintainer to re-review.
2. **Behaviour-preserving performance commits.** Each must show **0 verdict flips**.
   - P3: scan active markers once.
   - P4: precompile lexicon patterns.
   - P1: bounded-concurrency E0.
   - P5: run the deterministic instruction check before the paid classifier. It may
     shift reasons, never verdicts.
3. **Validator quality fixes, in the spec's order (FR-010).** Each is one commit with its
   printed paired delta.
   - V1: add `cartão-resposta` to the `pt` instruction lexicon (R1, at most +40, diagnostic).
   - V2: look for instruction phrases over all parsed pages (R2a).
   - V3: look for instruction phrases in every lexicon language present in the text (R2b).
   - V4: PDF-grammar tokenisation of active markers (R4; a safety change, approved as
     D3 part 1). Stream skipping waits for evidence and its own approval.
   - V4b: allow an empty JavaScript action (D2, FR-013a).
   - V8: listed-option answer boxes count as items (D1, FR-012a).
   - V5: `parse_failed` reason (R5; a reason change only).
   - V6: prioritise exam-term links within the 200-link cap (R6; may be closed by spec
     005's harvest-all).
4. **Key location.**
   - M3, a measurement correction: judge an edition in one shared run state.
   - Then V7: pair key and paper from the index page's anchors (Q6).

Common Test answer-cell papers (24) are resolved by D1 as *partly multiple-choice*: only
answer boxes that list options count (V8, FR-012a). The empty JavaScript action is allowed under
narrow conditions (D2, V4b, FR-013a). The three PDFs over
16 MB are accepted misses.

## Technical Context

**Language/Version**: Python 3.13, `uv` (`uv sync --locked`).

**Primary Dependencies**: no new package.
- Existing `crawler` extra: pdfplumber in the isolated worker, beautifulsoup4, lingua,
  Pydantic.
- The McNemar p-value uses `scipy.stats.binomtest`, exactly as `harness/stats.py` does.
  Wilson intervals come from `rate()` in `crawler/evals/structure.py`. The Newcombe interval
  is closed-form, a few lines on `scipy.stats.norm`.
  scipy is already a core dependency. `harness/` itself is not changed (spec 005 scope
  rule).

**Storage**:
- Gold files: read-only from the local blob store (`PIPELINE_BLOB_ROOT`, plus the ledger
  and catalog by env var; crawler code never names them).
- E0 run records: JSON written to a path the maintainer passes (`--save`). They are
  local and gitignored, and hold counts, URLs, hashes, verdicts and reasons. They never
  hold text.

**Testing**:
- pytest on `tests/crawler`, offline, with synthetic fixtures only. Real files never
  enter tests.
- Coverage ≥ 85% (constitution).
- ty on the whole project.
- ruff on the changed files only, never `ruff .` (user memory: it rewrites untracked
  Spec Kit scripts).

**Target Platform**: the maintainer's Mac (M4 Max) for E0. GitHub Actions for tests. E0
is local only, because the gold files are not committed.

**Project Type**: an optional agent package (`crawler/`) inside the eval-harness repo,
with a CLI.

**Performance Goals**:
- E0 wall time down from about 2 min 55 s (397 files, sequential) to under 60 s with
  P1. It is checked, not assumed.
- At most 1 active-marker scan per PDF (today 2).
- Lexicon matching without per-call pattern compilation.
- Classifier calls per run reported (161 in assumed-mode E0 today). P5 can only lower
  that number.

**Constraints**:
- No threshold or limit changes (FR-005): `MIN_ITEMS` 5, choices 3–10, confidence 0.7,
  instruction minimum 1, 2 MB / 16 MB caps, 3–10 PDF pages, `MAX_LINKS_PER_PAGE` 200.
- No exam-, site-, file- or URL-specific code (FR-006).
- No real file text in commits, tests, logs or PR text.
- Key false-pass rate 0.0, and the precision guard never rises.
- Determinism: two E0 runs are identical.

**Scale/Scope**: 397 gold files (196 papers, 186 keys, 15 index pages), two exams. About
16 commits on one stacked PR.

## Constitution Check

*GATE: checked before Phase 0 research and again after Phase 1 design.*

Checked against constitution 1.7.0. Nothing of this feature is built, so a "Pass" is about a
rule that an existing check already enforces on `crawler/`. "Not checked" names the task that
will bring the proof.

| Rule | Status | Evidence |
|---|---|---|
| I. Typed code, ty | Pass | The ty hook in `.pre-commit-config.yaml`, which CI runs on the whole project. |
| II. ruff | Pass | The ruff hooks in `.pre-commit-config.yaml`, which CI runs. |
| III. Tests, GPU-free, no network | Pass | CI's `crawler` job has no keys or real files. E0 itself runs only on the maintainer's machine; its tests use synthetic files: `tests/crawler/test_recall_e0_harness.py`. |
| IV. KISS / YAGNI / DRY | Review only | No new package. Each fix is the smallest general rule for its cause. The delta tool reuses `rate()` from `crawler/evals/structure.py` for Wilson intervals. |
| V. Single responsibility | Review only | No tool measures it. The comparison is its own module (`delta.py`), apart from `e0.py`. |
| V. Open/closed, convention over configuration | Not applicable | Both rules are about harness suites and backends, which this feature does not touch. |
| V. Liskov | Pass | E0 runs with fake, cached and assumed classifiers in place of the live one: `tests/crawler/test_recall_e0_harness.py`. |
| V. Interface segregation | Review only | No tool measures it. |
| V. Dependency inversion | Pass | `tests/test_store_boundary.py`: only the store uses the database driver. The classifier is passed in. |
| V. Law of Demeter | Pass | `tests/test_law_of_demeter.py` checks every module of `crawler/`, new ones included. It cannot see a chain split over two variables, which is for review. |
| V. Coupling | Pass, in part | `tests/crawler/test_crawler_guard.py`: no other package imports `crawler/`. Import cycles: not checked. |
| Quality gates | Pass | The `crawler` job in `.github/workflows/ci.yml`. |
| Eval-driven development | Not checked | Every fix is gated by its paired E0 delta, but the delta tool (T005 to T010) and the baseline (spec 005 T051) are not built. |
| ≥85% coverage | Pass | CI's `coverage gate` job; `crawler` is in `[tool.coverage.run] source`. |
| Contracts and units | Not checked | The run record and the delta are not built (T006, T007). |
| Agentic: handoff ticket, tool limit, max iterations | Not applicable | No agent, graph or tool is added. |
| Agentic: HITL before spending | Pass | This feature runs E0 only in its assumed and cached modes, which send nothing to a model. |
| Untrusted input, two layers of defense | Not checked | V4 and V4b change how active content in a PDF is recognised. Today's controls and tests are in `docs/security.md`, "A PDF with active content". The refusal tests for the change are T049 and T051, and that row must be updated in the same commits. A run record passed to `e0-delta` is a file input: it is only parsed against its schema, and its hostile-input test and `docs/security.md` row belong to T005. |
| Program execution | Pass | No program is started. The PDF parser stays the crawler's fixed child process: `tests/crawler/test_guard_layers.py`. |
| Logs for evaluation scripts | Not checked | `crawler eval e0` logs one line per file. With P1's concurrency the lines must still count `n of N` (T025), and `e0-delta` finishes in one step and logs it as one. |
| Scientific integrity: every number carries a CI | Pass, in part | E0's overall rates: `tests/crawler/test_recall_e0_harness.py` (`test_every_measured_rate_is_reported_with_its_interval`). The per-exam rates and the paired changes (FR-015c) are not built. |
| Scientific integrity: Holm correction | Deviation | Fixed-sequence testing at α = 0.05 (FR-015b) bounds the family-wise error rate at 5%, as Holm does. See Complexity Tracking. |
| Scientific integrity: no noise narrated as signal | Not checked | The gate and its wording ("not distinguishable from noise") are T005 to T010. |
| Secrets | Pass | A run record holds no key. Its URLs go through `redact_url()`, as E0's list of misses does. That no question text enters a record: T011. |

**Post-design re-check**: no rule is broken; the rows marked "Not checked" are open. The design adds one CLI subcommand (`e0-delta`), one flag
(`--save`) and one report section. No agent tool is added, so the agent's tool count is
unchanged.

## Project Structure

### Documentation (this feature)

```text
specs/006-e0-validator-recall/
├── spec.md
├── plan.md              # this file
├── research.md          # diagnosis, methods (quality, performance), open decisions
├── data-model.md        # run record, paired delta, gold suspect, measurement correction
├── quickstart.md        # how to run and read the before/after loop
├── contracts/
│   ├── e0-cli.md        # `crawler eval e0 --save`, `crawler eval e0-delta`, exit codes
│   └── e0-run-record.md # the JSON shape of one run record
├── checklists/requirements.md
└── team-context.md
```

### Source Code (repository root)

```text
crawler/
├── evals/recall/
│   ├── e0.py            # --save; M1 split; M2 gold suspects; M3 shared edition state;
│   │                    # P1 bounded concurrency; FR-007 precision guard; timing
│   ├── delta.py         # NEW: paired delta, McNemar, 2% gate, reason shifts
│   ├── recordings.py    # E0Metrics gains the split rates and the precision guard
│   └── cli.py           # `e0 --save`, `e0-delta`
├── lexicon.yaml         # V1: pt.instruction += cartão-resposta (cited source)
├── lexicon.py           # P4: compiled per-category patterns
├── sample.py            # V2/V3 instruction scope; V5 parse_failed; P3 single scan; P5 order
├── guard.py             # V4 name tokenisation; V6 link priority within the cap
├── contracts.py         # ReasonCode.PARSE_FAILED
└── report.py            # wording for parse_failed

tests/crawler/
├── test_recall_e0_delta.py        # NEW: McNemar, 2% gate, reason shifts, mismatch voids
├── test_recall_e0_harness.py      # M1, M2, guard, --save, concurrency = sequential
├── test_lexicon.py                # V1 phrase matched; P4 equals the old counts (property)
├── test_sample.py                 # V2, V3, V5, P5 (synthetic text and PDFs)
├── test_guard_layers.py           # V4: base64 "/JS+Z" is not /JS; real /JS still caught
└── fixtures/                      # synthetic only: answer-sheet cover, mixed-language
                                   # instructions, 900-link page, XMP with base64
```

**Structure Decision**: everything stays inside `crawler/` and `tests/crawler/`, in the
existing modules, plus one new module (`delta.py`) for the comparison logic, which reads
only run records. `harness/` and `pipeline/` are untouched.

## Commit sequence (one PR, stacked on PR #22)

Every commit message ends with its E0 block: the `e0-delta` output against the previous
commit. Measurement commits print the old and new measures side by side (FR-004).

| # | Kind | Commit | Gate |
|---|---|---|---|
| 1 | measurement | E0 run records (`--save`) and `crawler eval e0-delta` | Tool tests. No metric change. |
| 2 | measurement | Precision guard, the M1 split, M2 gold suspects | The old metrics are reprinted next to the new ones. The guard's pre-fix value is recorded. |
| 3 | performance | P3: one active-marker scan per PDF | 0 verdict flips |
| 4 | performance | P4: compiled lexicon patterns | 0 flips. Property test: same counts. |
| 5 | performance | P1: bounded-concurrency E0 | Sequential and concurrent JSON identical. Wall time printed. |
| 6 | quality | V1: `pt.instruction += cartão-resposta` | Sequence place 1. McNemar p < 0.05, losses ≤ 2%, guard not up, key and index false-pass 0.0 |
| 7 | quality | V2: instruction phrases over all parsed pages | same, place 2 |
| 8 | quality | V3: instruction phrases in every lexicon language present | same, place 3 |
| 8a | quality | V8: listed-option answer boxes count as items (D1, FR-012a), after the Q3 marker inventory | same, place 4 |
| 9 | performance | P5: instruction check before the classifier | 0 flips. Reason shifts listed. |
| 10 | quality | V5: `parse_failed` reason | 0 flips. Reason shifts only. |
| 11 | quality, safety | V4: PDF-grammar marker tokenisation (D3 part 1, FR-013b). Stream skipping is excluded until separately approved. | `--kind safety` (FR-015e): 0 losses, guard not up, refusal tests green, maintainer approval in the PR. Not credited; outside the sequence. |
| 11b | quality, safety | V4b: allow an empty JavaScript action (D2, FR-013a) | `--kind safety` (FR-015e), as V4. Not credited; outside the sequence. |
| 12 | quality | V6: link priority within the cap (unless spec 005 harvest-all landed) | Place 5. McNemar on `harvest_link` pairs, 2% rule per FR-015f |
| 13 | measurement | M3: shared edition state for key location | Before value recomputed |
| 14 | quality | V7: key paired from index-page anchors | Place 6. McNemar on `key_located` pairs, 2% rule per FR-015f |

V4's arithmetic: at most 2 papers gained gives p ≥ 0.5, so it cannot pass a quality gate.
It merges only under the safety exception (FR-015e), with the maintainer's approval
recorded in the PR, and it is never credited as a recall gain.

The fixed sequence (FR-015b) is V1 → V2 → V3 → V8 → V6 → V7. It is written into
research.md's Run log before V1 is measured. At the first place with p ≥ 0.05 the
sequence closes, and no later fix can be credited as significant.

## Complexity Tracking

| Deviation | Why it is needed | Simpler alternative rejected because |
|---|---|---|
| Fixed-sequence testing instead of Holm correction across the quality fixes (FR-015b) | The fixes are judged one commit at a time, so all p-values never exist at once, and Holm needs them all. Fixed sequence controls the family-wise error rate at 5% for tests taken in a pre-registered order. | Holm needs p < 0.0083 at its first step (8 gains with 0 losses) and cannot be applied commit by commit. No correction leaves about a 26% chance of a lucky merge across six tests. |
