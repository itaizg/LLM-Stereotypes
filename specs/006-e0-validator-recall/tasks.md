# Tasks: E0 validator recall on real exam papers

**Input**: Design documents from `specs/006-e0-validator-recall/`
**Prerequisites**: [plan.md](plan.md), [spec.md](spec.md), [research.md](research.md),
[data-model.md](data-model.md), [contracts/](contracts/), [quickstart.md](quickstart.md)

**Tests**: required. The spec asks for them: FR-011 (lexicon phrase test), FR-012 (a
positive and a negative fixture for each structure fix), FR-013a/FR-013b (refusal tests)
and FR-016 (offline, typed, coverage ≥ 85%). Write each test before its fix and see it
fail.

**Organization**: tasks are grouped by user story. Phase 2 holds the measurement and
performance commits, which must land before any validator fix (FR-004, FR-007). Each
`Commit` task is one commit of the plan's commit sequence, and its message ends with its
`e0-delta` block (FR-015).

## Format: `[ID] [P?] [Story] Description`

- **[P]**: can run in parallel (different files, no dependency on an unfinished task).
- **[Story]**: US1–US4, from spec.md.
- Paths are relative to the repository root, on branch `006-e0-validator-recall`.

## Rules every task follows

- **Thresholds stay fixed (FR-005).** `MIN_ITEMS` 5, choices 3–10, confidence 0.7,
  instruction minimum 1, the 2 MB and 16 MB caps, 3–10 PDF pages and
  `MAX_LINKS_PER_PAGE` 200 do not change.
- **General rules only (FR-006).** No code is specific to an exam, site, file or URL.
- **No real text anywhere.** Real files and their text never go into tests, fixtures,
  logs, commit messages or the PR. Fixtures are synthetic.
- **Lint and checks.** Ruff runs on the changed files only, named explicitly
  (`uv run ruff check <files>` and `uv run ruff format <files>`), never `ruff .`. `uv run ty check`
  runs on the whole project.
- **The E0 loop** (from [quickstart.md](quickstart.md)):
  1. Record "before" on the parent commit with `--save .e0-runs/before.json`.
  2. Make the change.
  3. Record "after" with `--save .e0-runs/after.json`.
  4. Run `uv run crawler eval e0-delta .e0-runs/before.json .e0-runs/after.json --kind <kind>`.
     A quality fix adds `--sequence <place> --sequence-log .e0-runs/sequence.json`, and its
     row goes into research.md's Run log whatever the result (spec FR-015b).
  5. Commit only on `GATE: PASS`. The safety fixes (T050, T053) use `--kind safety` and
     also need the maintainer's approval recorded in the PR (FR-015e).
- **The test sequence** is V1 → V2 → V3 → V8 → V6 → V7. At the first place with
  p ≥ 0.05 it closes, and no later quality fix can pass its gate. Later fixes are then
  measured and recorded as findings, not committed as gains.

  On `GATE: FAIL`, do not commit. Record the finding in research.md (FR-015a).
- **Environment.** E0 needs the three env vars from quickstart.md, and
  `uv run --extra crawler --extra pipeline`.

---

## Phase 1: Setup

**Purpose**: cut the stacked branch only after the baseline exists (FR-014).

- [ ] T001 Check that spec 005's T051 has landed: `git log feat/crawler-search-recall -- crawler/evals/dumps/baseline.json` shows a commit. If it has not landed, stop and tell the maintainer. Nothing below starts before it.
- [ ] T002 Cut branch `006-e0-validator-recall` from the tip of `feat/crawler-search-recall`. Copy `specs/006-e0-validator-recall/` from the main checkout into it, and commit the spec documents alone ("Add spec 006: E0 validator recall").
- [ ] T003 Add `.e0-runs/` to `.gitignore`, and commit it with T002's documents or on its own.
- [ ] T004 Run `uv run --extra crawler --extra pipeline crawler eval e0 --assume-classifier --misses` on the new branch. Confirm gold version `53f93448dab89f8d`, 397 files and paper recall 0.5153. If any of these differ, stop: the gold set changed (FR-003), and research.md's numbers need re-checking first.

---

## Phase 2: Foundational (measurement and performance commits)

**Purpose**: make E0's numbers trustworthy and comparable before any validator change.
These commits are plan commits 1–5. Every user story depends on this phase.

### Commit 1: run records and paired delta

- [ ] T005 [P] Write `tests/crawler/test_recall_e0_delta.py`:
  - McNemar p-values: c = 5, b = 0 gives 0.0625; c = 6, b = 0 gives 0.03125; c = 3, b = 0 gives 0.25 and `GATE: FAIL`.
  - 2% loss gate: 20 gained and 3 lost of 101 passing gives `loss_share` 0.0297 and `GATE: FAIL`.
  - Voided comparisons: a gold version mismatch exits 4; an `e0_code_version` mismatch exits 4 for `--kind validator` and for `--kind performance`.
  - A precision-guard rise fails the gate. Key false-pass after > 0 fails the gate. Index false-pass after > 0 (M1 definition) fails the gate.
  - No discordant pairs: p is exactly 1.0, printed as `p = 1.0 (no discordant pairs)`, never NaN. A validator gate fails, a performance gate passes.
  - Losses with 1 and 2 lost papers: 8 and 10 gains are the smallest that pass (research Part E1).
  - Fixed sequence: after place V2 logs p = 0.0625, a V3 delta with p = 0.001 prints `sequence_open: false` and fails. A V2 retest after a guard failure stays open, and both tests are logged.
  - CIs:
    - Wilson matches hand-computed values (0/52 gives upper bound z²/(n + z²) = 0.0688; 101/196 gives [0.4457, 0.5843]).
    - Newcombe's paired CI matches a published worked example, cited in the test, to 3 decimals.
    - 5 gains and 0 losses of 196 give the verdict "CI excludes 0, test not significant: not credited". 3 gains give "not distinguishable from noise".
  - Units (FR-015f): `harvest_link` and `key_located` losses use their own "before" count, and a loss with a "before" count of 0 fails.
  - Clusters: gains from 3 papers of one edition print 1 edition and 1 exam.
  - `--kind safety`: passes with 0 losses and the guard not up, prints "safety fix, not credited", and fails with any loss.
  - Every lost unit is printed with its after-reason.
  - `--kind performance` passes only with 0 verdict flips. `--kind measurement` prints "measurement correction, not credited".
  - Reason shifts (same verdict, new reason) are listed apart from flips.
  - The same two inputs give byte-identical output.
- [ ] T006 [P] Extend `tests/crawler/test_recall_recordings.py`:
  - `FileVerdict` and `E0RunRecord` round-trip through JSON.
  - Verdicts are sorted by (exam, role, url, sha256), and no field can hold page text.
  - `--save` refuses a path inside a git-tracked directory that is not gitignored.
- [ ] T007 Add the `FileVerdict` and `E0RunRecord` Pydantic `Contract`s to `crawler/evals/recall/recordings.py`, field for field from [data-model.md](data-model.md). `schema_version` is 1. Add `edition_id` to `FileVerdict`, the `RateCI` model, and a Wilson `RateCI` next to every recall in `E0Metrics` (data-model Supporting models).
- [ ] T008 In `crawler/evals/recall/e0.py`, build one `FileVerdict` per gold file, and set:
  - `e0_code_version`: a hash of the E0 module sources;
  - `git_sha`, `created_at` and `wall_time_s`.
- [ ] T009 Create `crawler/evals/recall/delta.py`:
  - `CellDelta`, `PairedDelta` and `compute_delta(before, after, kind, pair_unit)`.
  - The gate rule from data-model.md.
  - McNemar computed with `scipy.stats.binomtest(min(b, c), b + c, 0.5)` (two-sided), as `harness/stats.py` does, and p = 1.0 when b + c = 0. Do **not** import `harness`.
  - `UnitChange`, `ClusterCount` and `DiffCI` from data-model.md.
  - Wilson and Newcombe intervals as plain functions on `scipy.stats.norm`.
  - Loss and the 2% rule per pair unit (spec FR-015f).
  - The noise verdict (FR-015c).
  - Sequence state read from and written to the `--sequence-log` JSON. It closes at the first validator delta with p ≥ 0.05.
- [ ] T010 In `crawler/evals/recall/cli.py`:
  - Add `--save PATH` to `e0`.
  - Add the `e0-delta BEFORE AFTER --kind {validator,safety,performance,measurement} [--pair-unit …] [--sequence PLACE --sequence-log PATH]` subcommand, with output order and exit codes 0, 1, 2 and 4 exactly as in [contracts/e0-cli.md](contracts/e0-cli.md). `--kind validator` without `--sequence` is a usage error (exit 2).
- [ ] T011 [P] Extend `tests/crawler/test_no_question_text.py` so it also checks a saved run record holds no question text.
- [ ] T012 Commit 1 ("Save E0 run records and add the e0-delta command"):
  - Run E0 twice with `--save`, then `e0-delta --kind performance`. It must show 0 flips and `GATE: PASS` (determinism).
  - Run pytest on `tests/crawler`, ty, and ruff on the touched files.
  - Put the delta block in the message.

### Commit 2: precision guard, M1, M2, diagnostics

- [ ] T013 [P] Add tests to `tests/crawler/test_recall_e0_harness.py`:
  - **Precision guard.** A synthetic key and a synthetic index page that pass structure and instruction count in `deterministic_false_pass` (FR-007).
  - **M1.** An index page that is not passed as a paper but misses harvest gives `index_false_pass_rate` 0.0 and `index_harvest_miss_rate` 1.0.
  - **M2.** A non-`%PDF-` body and a body under 1 KiB in a paper role are listed as `GoldSuspect`. The `<title>` is clipped to 60 characters.
  - **`--diagnose`.** It prints counts only (no text): language, pages read, instruction hits per category, line-start marker classes, active marker names, and size against the cap.
- [ ] T014 In `crawler/evals/recall/e0.py`, compute `deterministic_pass` per file, reusing the key-negative logic of `crawler/evals/structure.py`. Add `deterministic_false_pass` and `classifier_calls` to `E0Metrics` in `crawler/evals/recall/recordings.py`.
- [ ] T015 M1, in `crawler/evals/recall/e0.py` and `crawler/evals/recall/recordings.py`:
  - Redefine `index_false_pass_rate` as index pages passed as papers / index pages.
  - Add `index_harvest_miss_rate`.
  - Print the old value next to the new ones.
- [ ] T016 M2, in `crawler/evals/recall/e0.py`: add the `GoldSuspect` model and detection, and print one `GOLD SUSPECT` line per suspect. Suspects stay in the gold set.
- [ ] T017 Add `--diagnose` to `crawler/evals/recall/cli.py` and `crawler/evals/recall/e0.py`, following FR-009 and research Q3. The line-start marker classes are latin, numeric, circled/`(cid:N)`, katakana cell, Hebrew and Korean.
- [ ] T018 Commit 2 ("Add the E0 precision guard, split index rates, list gold suspects"):
  - Run `e0-delta --kind measurement`.
  - Record the guard's pre-fix value, the new index rates and the 2 expected `GOLD SUSPECT` lines in a new "Run log" section of `specs/006-e0-validator-recall/research.md`.
  - In the same section, write the test sequence (V1 → V2 → V3 → V8 → V6 → V7) and an empty table (place, git SHA, b, c, p, gate, sequence open), before any quality fix is measured (FR-015b).
  - Commit.

### Commit 3: P3, one active-marker scan per PDF

- [ ] T019 [P] In `tests/crawler/test_sample.py`, add a test that counts calls to `pdf_active_markers`: judging one synthetic PDF calls it exactly once. Today the count is two, from `read_page` and `sample_content`.
- [ ] T020 In `crawler/sample.py`, scan once. Pass the result from the first scan to the second site (the calls at the `read_page` check and the `kind_found == "pdf"` check), or keep one site. `crawler/guard.py` is unchanged.
- [ ] T021 Commit 3: `e0-delta --kind performance` must show 0 flips.

### Commit 4: P4, compiled lexicon patterns

- [ ] T022 [P] In `tests/crawler/test_lexicon.py`, add a property-style test, parametrised over every language × category in `crawler/lexicon.yaml` and a set of synthetic texts. The compiled matcher must give the same counts as the current `_pattern` path.
- [ ] T023 In `crawler/lexicon.py`, build one compiled alternation per language × category when the `Lexicon` loads. Boundaries and normalisation stay the same. Remove the per-call `_pattern` compilation.
- [ ] T024 Commit 4: `e0-delta --kind performance` must show 0 flips.

### Commit 5: P1, bounded-concurrency E0

- [ ] T025 [P] In `tests/crawler/test_recall_e0_harness.py`, on a synthetic gold set, check that `--concurrency 1` and `--concurrency 4` write byte-identical run records, apart from `wall_time_s` and `created_at`.
- [ ] T026 Add `--concurrency N` (default: CPU count, capped at 8) to `crawler/evals/recall/cli.py` and `crawler/evals/recall/e0.py`:
  - each file keeps its own run state;
  - results are sorted as they are today.
- [ ] T027 Commit 5:
  - Run E0 with `--concurrency 1` and then with `--concurrency 8`, and compare them with `e0-delta --kind performance`. It must show 0 flips.
  - Put both wall times in the message. The target is under 60 s, and it is reported as measured.

**Checkpoint**: E0 writes paired, comparable records, and the precision guard has a recorded pre-fix value. Validator work can start.

---

## Phase 3: User Story 1, papers pass the instruction-phrase check (Priority: P1) 🎯 MVP

**Goal**: ENEM papers stop failing for lack of a Portuguese instruction phrase (R1). The
same commit series also closes the Common Test `no_instruction_phrase` group (R2), so the
group has a verdict (SC-002).

**Independent Test**: E0 before and after each commit. ENEM paper passes rise from 0/52,
the misses that remain are listed with confirmed causes, and `deterministic_false_pass`
does not rise.

### V1: `cartão-resposta` (plan commit 6)

- [ ] T028 [US1] Find `cartão-resposta` in INEP's published ENEM cover instructions, and record the source document and the date checked. Ask the maintainer to confirm the phrase, as with the existing lexicon review. Its gold document frequency was measured as 40 papers, 0 keys and 0 index pages (research R1).
- [ ] T029 [P] [US1] In `tests/crawler/test_lexicon.py`, add tests on synthetic text:
  - `cartão-resposta` matches `pt.instruction` after the existing normalisation, including a line break or case change.
  - A text holding only `questão` or `alternativa` gets 0 instruction hits.
- [ ] T030 [US1] Add `cartão-resposta` to `pt.instruction` in `crawler/lexicon.yaml`, with the YAML comment data-model.md requires: the source, the date checked, and the document frequency.
- [ ] T031 [US1] Run the E0 loop with `--kind validator` --sequence V1:
  - Run `--diagnose` on every gained paper and confirm it now has ≥ 1 `pt.instruction` hit (FR-008).
  - On `GATE: PASS`, commit V1 ("Add cartão-resposta to the Portuguese instruction lexicon") with the delta block.

### V2: instruction phrases over all parsed pages (plan commit 7)

- [ ] T032 [P] [US1] In `tests/crawler/test_sample.py`, build a synthetic 8-page PDF text: 5 items on pages 1–3, and the instruction phrase only on page 6.
  - The instruction check passes.
  - The structure result still comes from the adaptive sample (same item count).
  - A negative with no phrase on any page still fails `no_instruction_phrase`.
- [ ] T033 [US1] In `crawler/sample.py`, match instruction phrases over every parsed page (≤ 10, the existing limit). `adaptive_pages` still feeds `detect_structure`. Do not raise `SAMPLE_MIN_PDF_PAGES`.
- [ ] T034 [US1] Run the E0 loop with `--kind validator` --sequence V2, confirm each gained paper's hit lies beyond the sampled pages (FR-008), and on `GATE: PASS` commit V2.

### V3: instruction phrases in every lexicon language present (plan commit 8)

- [ ] T035 [P] [US1] In `tests/crawler/test_sample.py`, add tests on synthetic text:
  - English-dominant text that contains a full `ja.instruction` phrase gets an instruction hit.
  - English text that quotes one Japanese word, not a full phrase, gets no hit.
  - A `de` or `fr` page with no lexicon-language script present still reports `lexicon_missing`.
- [ ] T036 [US1] In `crawler/sample.py`, count instruction hits in the detected language and in every lexicon language whose script is present in the text. Whole phrases only. If script detection belongs in the lexicon, put it in `crawler/lexicon.py`.
- [ ] T037 [US1] Run the E0 loop with `--kind validator` --sequence V3, and on `GATE: PASS` commit V3.
- [ ] T038 [US1] In `specs/006-e0-validator-recall/research.md`, write a verdict (counts only) for each instruction miss left:
  - ENEM papers without `cartão-resposta`;
  - low-text Common Test papers: accepted, OCR out of scope;
  - the M4 language-accuracy limitation.

**Checkpoint**: the instruction-phrase miss groups all have verdicts. US1 is done and demonstrable on its own.

---

## Phase 4: User Story 2, real papers pass the structure check (Priority: P1)

**Goal**: answer-cell papers with listed-option boxes count as multiple-choice (D1,
FR-012a). Every structure miss has a confirmed cause.

**Independent Test**:
- Synthetic positive and negative fixtures pass and fail as expected.
- The structure eval on its existing fixtures does not regress.
- E0 shows the paired delta.

- [ ] T039 [US2] Run `crawler eval e0 --assume-classifier --diagnose` on the 24 Common Test and 3 ENEM digital-edition structure misses. In research.md R3, record the line-start marker histogram (counts only), and confirm that listed option runs (⓪①② or `(cid:N)`) follow the katakana box labels. If they do not, stop V8 and tell the maintainer.
- [ ] T040 [P] [US2] Create synthetic fixtures with no real text:
  - `tests/crawler/fixtures/answer_cells_listed_options.txt`: at least 5 katakana box labels, each followed by a run of 3–10 listed options, some as `(cid:N)`.
  - `tests/crawler/fixtures/answer_cells_digit_fill.txt`: katakana digit slots only.
  - `tests/crawler/fixtures/answer_cells_four_listed.txt`: only 4 listed-option boxes.
- [ ] T041 [P] [US2] In `tests/crawler/test_sample.py`, test `detect_structure` on the three fixtures:
  - the listed-options fixture gives ≥ 5 items and passes `structure_passes`;
  - the digit-fill fixture gives 0 items and fails;
  - the four-box fixture fails.
  - Existing Latin, numeric and circled fixtures keep their counts.
- [ ] T042 [US2] V8: extend `_marks` and `_choice_run` in `crawler/sample.py` so a katakana box label can anchor a listed option run of 3–10 choices, with unmapped `(cid:N)` glyphs read as choice markers. Thresholds stay as they are.
- [ ] T043 [US2] Run the structure eval in `crawler/evals/structure.py` on its existing fixtures. Expect no regression, and above all no key negative that starts to pass.
- [ ] T044 [US2] Run the E0 loop with `--kind validator` --sequence V8:
  - Confirm with `--diagnose` that each gained paper's item count comes from listed-option boxes (FR-008).
  - On `GATE: PASS`, commit V8 ("Count listed-option answer boxes as items") with the delta block.
- [ ] T045 [US2] In `specs/006-e0-validator-recall/research.md`, record verdicts:
  - Common Test papers still under 5 listed-option boxes: an accepted miss, with the reason.
  - The 3 ENEM digital-edition papers: fixed by a general rule, or an accepted miss.
  - The 2 `GOLD SUSPECT` block pages: reported to the maintainer for re-review in the pipeline. They are not relabelled here.

**Checkpoint**: the structure miss groups all have verdicts.

---

## Phase 5: User Story 3, active-PDF and size rejections explained (Priority: P2)

**Goal**: name the trigger behind each `active_pdf` and `too_large_unsampled` miss, and
apply only the approved narrowings (D2, D3 part 1).

**Independent Test**:
- The refusal tests stay green.
- E0's `--diagnose` names each file's marker, or its size against the cap.
- The precision guard does not rise.

### V5: the `parse_failed` reason (plan commit 10)

- [ ] T046 [P] [US3] In `tests/crawler/test_sample.py`:
  - a small synthetic corrupt PDF gets reason `parse_failed`;
  - a body over 16 MB still gets `too_large_unsampled`;
  - an encrypted PDF that fails to open keeps its current reason.
- [ ] T047 [US3] Add `ReasonCode.PARSE_FAILED` to `crawler/contracts.py`, return it from the non-abort, non-password parse-failure path in `crawler/sample.py`, and add its wording to `crawler/report.py`.
- [ ] T048 [US3] Run the E0 loop with `--kind performance`. It must show 0 verdict flips, with the reason shifts listed. Commit V5.

### V4: PDF-grammar name tokenisation (plan commit 11, D3 part 1, FR-013b)

- [ ] T049 [P] [US3] In `tests/crawler/test_guard_layers.py`, test `pdf_active_markers`:
  - `…P/JS+Z…` inside base64 text is not `/JS`;
  - `/JS`, `/JS(`, `/JS<`, `/JS/`, `/JS ` and the escaped `/J#53` still match;
  - every existing marker case still matches.
- [ ] T050 [US3] In `crawler/guard.py`, change `pdf_active_markers` so a name ends only at whitespace or a delimiter (`( ) < > [ ] { } / %`).
  - The marker set is unchanged.
  - Do **not** skip stream bodies.
  - Run the E0 loop with `--kind safety`. It needs 0 losses, the guard not up, and key and index false-pass at 0.0. It is not credited as a gain (FR-015e).
  - Commit V4 only after the maintainer records approval in the PR. Otherwise record it as a finding.

### V4b: empty JavaScript action (plan commit 11b, D2, FR-013a)

- [ ] T051 [P] [US3] In `tests/crawler/test_guard_layers.py`, add tests:
  - **Allowed:** an uncompressed `<</S/JavaScript>>` with no `/JS` and no other marker.
  - **Refused:**
    - `<</S/JavaScript/JS(app.alert(1))>>`;
    - `<</S/JavaScript/JS 12 0 R>>`;
    - an empty action plus a `/JS` name elsewhere;
    - `/J#61vaScript` with a script;
    - an empty action plus `Launch`, `EmbeddedFile`, `RichMedia`, `SubmitForm` or `ImportData`;
    - an action that is not fully visible in object syntax.
- [ ] T052 [US3] In `crawler/guard.py`, implement the FR-013a exception: a `JavaScript` marker does not refuse when every occurrence is the `/S` of a fully visible action dictionary without `/JS`, and none of the other conditions applies.
- [ ] T053 [US3] Run the E0 loop with `--kind safety`. Commit V4b as an approved safety correctness fix, not credited (FR-015e): 0 losses, the guard not up, the refusal tests green, and the maintainer's approval recorded in the PR.

### Verdicts

- [ ] T054 [US3] Run a local diagnostic (scratchpad only, never committed) on the 1.3 MB Common Test `/JS` hit. Find whether its offset lies between `stream` and `endstream` in a dictionary without `/Type/ObjStm`. Record the answer in research.md R4.
  - If it does, write the stream-skipping approval request for the maintainer, and do not implement it.
  - Otherwise, record the file as an accepted miss.
- [ ] T055 [US3] In `specs/006-e0-validator-recall/research.md`, record the verdicts:
  - the 3 `too_large_unsampled` files (19.6, 29.4 and 46.1 MB against the 16 MB cap): accepted misses;
  - each `active_pdf` file: its marker, its location, and fixed or accepted.

**Checkpoint**: the safety and size miss groups all have verdicts. No marker was removed and no limit was raised.

---

## Phase 6: User Story 4, index harvest and key location (Priority: P3)

**Goal**: keep paper links on large index pages within the 200-link cap (R6), and
measure key location in the run state the crawler really uses (M3) before crediting any
fix for it (V7).

**Independent Test**: `e0-delta` on (index page, paper) pairs and on key-located pairs.
The M3 measurement change is reported apart from any quality gain.

### V6: link priority within the cap (plan commit 12)

- [ ] T056 [US4] Check whether spec 005's "harvest every exam link" (FR-014 there) has landed on `feat/crawler-search-recall`.
  - If it has, rerun E0, record the harvest delta in research.md R6, and skip T057–T059.
- [ ] T057 [P] [US4] Write `tests/crawler/fixtures/index_900_links.html`, a synthetic page with 900 anchors where the exam PDF links come after position 200. In `tests/crawler/test_crawler_guard.py`, test `SeenUrls.add_links`:
  - it keeps at most 200 links;
  - it keeps the exam and key links first, then same-site file links, then the rest in page order.
- [ ] T058 [US4] In `crawler/guard.py`, change the order in which `SeenUrls.add_links` keeps links, using the lexicon's exam and key terms on anchor text or filename. `MAX_LINKS_PER_PAGE` stays 200.
  - The caller passes the anchor text, so `crawler/sample.py` may need to pass anchors through.
- [ ] T059 [US4] Run the E0 loop with `--kind validator --pair-unit harvest_link --sequence V6`, and on `GATE: PASS` commit V6.

### M3: shared edition state (plan commit 13, measurement)

- [ ] T060 [P] [US4] In `tests/crawler/test_recall_e0_harness.py`, serve a synthetic edition (an index page, a paper and a key) in one shared run state: the paper's `key_located` is true. Served alone, it is false.
- [ ] T061 [US4] In `crawler/evals/recall/e0.py`, judge each edition's files in one shared run state, and report the key the proposal would carry (`crawler/keyfiles.py` `sibling_key`). This is a measurement change only. Validator code is untouched.
- [ ] T062 [US4] Run `e0-delta --kind measurement` with the before value recomputed (FR-004). Commit M3, labelled "measurement correction, not credited".

### V7: key paired from index-page anchors (plan commit 14)

- [ ] T063 [P] [US4] In `tests/crawler/test_sample.py`, test `key_status` on synthetic HTML:
  - an anchor whose text carries a `key` lexicon term, in the same table row or list item as the paper link, pairs that key with the paper;
  - a key term in unrelated navigation does not.
- [ ] T064 [US4] In `crawler/sample.py` (`key_status`, `linked_exam_file`), add the anchor pairing. Use the compiled lexicon from T023.
- [ ] T065 [US4] Run the E0 loop with `--kind validator --pair-unit key_located --sequence V7` (after M3), and on `GATE: PASS` commit V7. Record the verdict for the key-location group in research.md.

**Checkpoint**: the harvest and key-location groups have verdicts. Measurement changes are reported apart from quality gains.

---

## Phase 7: Polish and cross-cutting concerns

- [ ] T066 [P] P5 (plan commit 9; it may land any time after T027). In `tests/crawler/test_sample.py`, a fake classifier is not called when the instruction check fails, and the reason is `no_instruction_phrase`.
- [ ] T067 P5: in `crawler/sample.py`, run the instruction check before `_classify`. Run the E0 loop with `--kind performance`: 0 verdict flips, reason shifts listed, `classifier_calls` down. Commit P5.
- [ ] T068 In `specs/006-e0-validator-recall/research.md`, write the SC-002 verdict table: every miss group from the spec's starting-point table, each marked fixed, accepted or an E0 limitation, with its commit or reason.
- [ ] T069 Run the final checks:
  - `uv run pytest tests/crawler --cov=crawler --cov-fail-under=85`;
  - `uv run ty check`;
  - ruff on every file changed in the branch, named explicitly.
- [ ] T070 Run E0 twice on the final commit, then `e0-delta --kind performance`: 0 flips (SC-004 determinism).
- [ ] T071 [P] If a classifier cache exists, run E0 in cached mode to confirm the assumed-mode gains (spec Assumptions). Never run `--online` without the maintainer's budget approval.
- [ ] T072 Draft the PR description in the scratchpad:
  - the cumulative delta table, with Wilson CIs on every recall and the paired CI and noise verdict per commit;
  - each commit's gate, and the Run log's sequence table (every test, including retests and the place where the sequence closed, if it did);
  - the editions and exams behind each gain, and the clustering limitation from the spec's Assumptions;
  - the maintainer's approvals for V4 and V4b;
  - the measurement corrections listed apart.

  Push and open the PR (base `feat/crawler-search-recall`) only when the maintainer says to.

---

## Dependencies and execution order

### Phase dependencies

- **Setup (Phase 1)**: blocked on spec 005's T051.
- **Foundational (Phase 2)**: needs Setup, and blocks every story. Commits 1 → 2 must go first. Commits 3–5 follow, in any order.
- **US1 (Phase 3)**: needs Phase 2. V1 → V2 → V3, because each delta is taken against the commit before it.
- **US2 (Phase 4)**: needs Phase 2. FR-010 orders it after US1. Its code (`_marks` and `_choice_run`) does not overlap V2/V3 (instruction matching), but the deltas must chain, so commit it after V3.
- **US3 (Phase 5)**: needs Phase 2. V5, V4 and V4b touch `crawler/sample.py` and `crawler/guard.py`. T054 and T055 can run any time.
- **US4 (Phase 6)**: needs Phase 2. M3 (T062) must land before V7 (T065). V6 is independent of M3.
- **Polish (Phase 7)**: P5 can land any time after T027. T068–T072 come last.

### Within each fix

The test is written first and fails. Then the implementation, then the E0 loop, then the commit, then the research.md verdict.

### Parallel opportunities

- **Phase 2:** T005, T006 and T011 (different test files); T013; T019, T022 and T025.
- **Within each story:** test and fixture tasks marked [P] (T029, T032, T035, T040/T041, T046, T049, T051, T057, T060, T063).
- **Implementation:** it is sequential, because commits chain their deltas and several fixes share `crawler/sample.py` and `crawler/guard.py`.

## Parallel example: User Story 3

```text
Write together: T046 (parse_failed tests, test_sample.py), T049 (tokenisation tests, test_guard_layers.py)
Run anytime:    T054 (local /JS location diagnostic), T055 (size verdicts)
```

## Implementation strategy

### MVP (User Story 1)

Phase 1, then Phase 2, then V1 alone (T028–T031). That is the largest block of misses
(ENEM 0/52), and it already shows the whole loop: measured, gated and attributed.

### Incremental delivery

Each commit is shippable once its gate passes. After each story, update research.md's
verdicts so SC-002's table fills as work proceeds. The work is done when every group has
a verdict, not when recall reaches a number.

## Notes

- A gain below significance is never bundled with another fix (FR-015a).
- Gold files are never relabelled here. Suspects go to the maintainer (M2).
- Stream skipping (D3 part 2) is out of these tasks until the maintainer approves it separately.
