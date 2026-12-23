---

description: "Task list for the LLM-as-a-judge for the crawler's search-recall evals"
---

# Tasks: LLM-as-a-judge for the crawler's search-recall evals

**Input**: Design documents from `specs/007-llm-judge-search-recall/` (main checkout)

**Prerequisites**: [plan.md](plan.md), [spec.md](spec.md), [research.md](research.md), [data-model.md](data-model.md), [contracts/](contracts/), [quickstart.md](quickstart.md)

**Tests**: Included. The spec requires them (FR-016: fake models and recorded pages only, no network, no keys), the constitution requires pytest, and the quickstart names the cases. Write each story's tests first and watch them fail.

**Organization**: Grouped by user story. US3 (hub verdicts) is deferred by the spec and has no tasks.

## Format: `[ID] [P?] [Story] Description`

- **[P]**: can run in parallel (different files, no dependency on an unfinished task)
- **[Story]**: US1, US2, US4 or US5 (spec user stories)

## Path Conventions

- **Code and tests** live on branch `feat/crawler-search-recall` (its own worktree). Paths such as `crawler/evals/recall/judge/items.py` and `tests/crawler/test_judge_items.py` are relative to it. Run commands from there.
- **Spec files** (`specs/007-…`, `specs/005-…`, `TODO.md`) are edited in the main checkout and committed on the same branch as the code.
- Existing test files are named `tests/crawler/test_recall_*.py`. New judge tests are `tests/crawler/test_judge_*.py`.

## Hard rules for every task

- No task may send a live request to Gemini or OpenAI. Paid runs are done by the owner at a real terminal (FR-011). Tasks marked **OWNER** are theirs to run.
- Never print, log or write an API key. Keys come from `GEMINI_API_KEY` and `OPENAI_API_KEY` only.
- Never run `ruff` on `.`; pass the changed files.
- Scripts and commands log their progress.
- No result may be invented. Reports contain only what a run produced.
- Page fetching follows robots.txt, the terms check and the consent file (FR-002).

---

## Phase 1: Setup

**Purpose**: Package skeleton and shared test helpers.

- [X] T001 Create the package `crawler/evals/recall/judge/__init__.py` with a docstring saying why the judge exists and that it replaces `judge_draft.py`; check that numpy and scipy (needed by `harness.stats` and the Wilson intervals) are in the `crawler` extra of `pyproject.toml`, and note in the plan's Constitution Check that `crawler` importing `harness.stats` is a deliberate first use
- [X] T002 [P] Check that `.gitignore` covers `results/crawler/evals/judge/` including `pages/` (the page cache must never be committed); add the line if `results/crawler/` does not already cover it
- [X] T003 [P] Create `tests/crawler/judge_fixtures.py`: a `FakeClassifier` that returns scripted answers by item id (including shuffled, missing, duplicate, extra and malformed answers, and 503/429/timeout), a `FakeSafeClient` serving recorded pages (HTML, PDF, script-only, injection text, oversized, refused), a small recordings world built on `tests/crawler/recall_fixtures.py`, and an env dict with both key variables set to dummy values; and a `no_outside_network` fixture that fails any non-loopback connection (loopback stays allowed for the Postgres tests), used by every judge test module

---

## Phase 2: Foundational (blocks every user story)

**Purpose**: Label provenance fields, definitions and items, and the classifier core (client, backoff, prompt, batching, answer parsing, verdict store). Everything else builds on these.

**⚠️ CRITICAL**: No user story starts until this phase is done.

### Tests first

- [X] T004 [P] Add cases to `tests/crawler/test_recall_recordings.py` for the new optional `HitLabel` fields (`source`, `judge`, `overturned`, `spot_check`, `unverified`, `prompted_by_judge`): a row without them serialises byte for byte as the existing example in `contracts/labels-provenance.md` (SC-003); each field is written only when set; the invariants of that contract are enforced (`source: judge` needs `judge` and `confirmed`; `overturned` and `prompted_by_judge` need `source: person`; `unverified` only on `source: judge`)
- [X] T005 [P] Create `tests/crawler/test_judge_items.py`: one item per `(exam, normalised url)` from search hits and site candidates; an item with an unknown or missing exam is reported as skipped with the reason; the definitions loader reads `tests/crawler/fixtures/definitions_ok.yaml` (this task creates it: 3 label definitions, the 2026-12-14 rules, 6 examples, 2 per label, `owner_confirmed: true`) and rejects a file with a missing label definition or a malformed example; `require_confirmed_definitions()` passes that file and raises for a file with fewer than 6 examples or `owner_confirmed: false` (the state the repo file ships in until T031); worked-example keys and judge-prompted corrections are left out of the scored set with their counts; the labels fingerprint is the sha256 of the sorted `(exam, url, label)` rows scored and changes when one reference label changes
- [X] T006 [P] Create `tests/crawler/test_judge_classify.py`:
  - the behaviour moved from `tests/crawler/test_recall_judge_draft.py` (`retry_after` bounds, `is_overloaded`, the 5/30/120 s steps, stop after 3 overloaded batches in a row with the number not tried, resume skips finished batches)
  - answers matched by id (shuffled, missing, duplicate and extra ids; label outside the three values; confidence missing or invalid becomes `low`; a reply that is not JSON gives no verdict for the whole batch; a fenced JSON block is accepted)
  - size-cap packing (≤ 40 items, character estimate ÷ 3, grouped by exam, an oversized item sent alone with its page text cut and flagged)
  - a missing key variable refuses before any request and the key value never appears in logs, errors or the saved plan
  - every finished batch is appended to `verdicts.jsonl` and the request log carries time, status, retries and usage
  - non-Latin titles and page text are sent intact and counted like any other
  - both classifiers receive identical instruction text built only from `definitions.yaml` (SC-013)
  - one provider overloaded while the other is not stops only that classifier

### Implementation

- [X] T007 Extend `HitLabel` in `crawler/evals/recall/recordings.py` with the optional fields and a `JudgeRecord` contract (`models`, `labels`, `confidence`, `measured_on`, `gate_run_id`, `carry_over`, `recorded_at`, `run_id`, `reasons`) per [data-model.md](data-model.md); serialise the new fields only when set; enforce the invariants from [contracts/labels-provenance.md](contracts/labels-provenance.md). Check that `crawler/evals/recall/label.py` `write_labels` keeps existing rows byte-identical (T004)
- [X] T008 Create `crawler/evals/recall/judge/definitions.yaml` (three label definitions and the 2026-12-14 rules from FR-030; the `examples` list starts empty, is filled in T031, and `owner_confirmed` starts `false`) and `crawler/evals/recall/judge/items.py`: the `LabelDefinitions` and `JudgedItem` contracts, `load_definitions()`, `require_confirmed_definitions()` (raises when the file has fewer than 6 examples or `owner_confirmed` is false; called before any model request), building items from `recorded_hits(rec)` (reuse `crawler/evals/recall/suggest.py`), reading the reference labels, exclusions (worked examples, judge-prompted corrections whose label changed), the skipped-with-reason list, and the labels fingerprint (T005)
- [X] T009 Create `crawler/evals/recall/judge/classify.py`, part 1: the `Verdict` and `ModelAnswer` contracts (validate against [contracts/model-answer.schema.json](contracts/model-answer.schema.json)), the `Classifier` protocol, and one OpenAI-compatible client function taking endpoint, key variable and model (provider table for Gemini and OpenAI). Move `BUSY`, `BACKOFF_S`, `RETRY_AFTER_MAX_S`, `retry_after`, `is_overloaded` and the stop-after-3 logic from `crawler/evals/recall/judge_draft.py` into it unchanged. Read keys from env only, request temperature 0, verify with provider docs (Context7) that each endpoint accepts it and what JSON mode it offers (R2)
- [X] T010 In `crawler/evals/recall/judge/classify.py`, part 2: the prompt builder. It reads only `definitions.yaml` (rules and worked examples), shows each item as `iNN`, URL, title, exam, method and the page excerpt or "page not read: <reason>", and asks for the JSON in the schema. Both classifiers get the same text
- [X] T011 In `crawler/evals/recall/judge/classify.py`, part 3: size-capped batching per exam (R5): `--batch-tokens` default 30,000 as characters ÷ 3, `--batch-items` default 40, oversized item sent alone with its excerpt cut and flagged with `excerpt_cut: true` on its verdicts
- [X] T012 In `crawler/evals/recall/judge/classify.py`, part 4: answer parsing and validation into `Verdict`s by id only; causes `timeout`, `malformed`, `missing_id`, `duplicate_id`, `unknown_label`, `overloaded_not_tried`; confidence forced to `low` when missing, invalid, or when the page was not read
- [X] T013 In `crawler/evals/recall/judge/classify.py`, part 5: the verdict store (`verdicts.jsonl` appended per finished batch, resume reads it), the per-request log line to `run.log` and the console (time to answer, HTTP status, retries, usage when present, never a key), `plan.json`
- [X] T014 Delete `crawler/evals/recall/judge_draft.py` and `tests/crawler/test_recall_judge_draft.py` once T006 passes with the moved cases; grep `crawler`, `tests`, `harness` and docs for leftover imports; confirm the hub link data it used (recorded hub pages and outbound links) lives in `recordings.py` and is untouched (SC-008, FR-009)

**Checkpoint**: `uv run pytest tests/crawler -q` passes with no network; `labels.yaml` fixtures round-trip byte-identical.

---

## Phase 3: User Story 1 - Measure the judge against the reference labels (Priority: P1) 🎯 MVP

**Goal**: One benchmark run over the reference labels that reports agreement, confusion tables, the rule's agreement, agreement per confidence level, the three gate checks per classifier, the FR-020 check, the stability re-run, and the "check reference" list. It records nothing in `labels.yaml`.

**Independent Test**: Run the benchmark on a small fixture slice with two fake classifiers. The report's agreement, confusion tables, per-confidence agreement, gate verdicts and no-verdict count match a hand count; `labels.yaml` is byte-identical before and after; a run with no terminal sends zero requests.

### Tests for User Story 1 (write first, expect failure)

- [X] T015 [P] [US1] Create `tests/crawler/test_judge_pages.py`: robots.txt disallow gives `not_read` with reason `robots`; the terms check allowing or finding no terms page (free use, owner decision 2026-12-22) gives read, and refusing gives `terms`; consent-file coverage lets a page be read when the terms check cannot run; text flagged by `injection_signals` is not sent (`flagged_injection`); script-only HTML, an unparsed PDF, a refused address and an oversized page get their reason codes; the excerpt is the title plus at most 2,000 characters after `sanitise_for_model`; a second call for the same URL fetches nothing (cache); a `not_read` page forces `low` confidence
- [X] T016 [P] [US1] Create `tests/crawler/test_judge_combine.py`: every FR-024 case (same label both high → record; same label, one low → review as `low_confidence`; different labels → `disagree`; one missing → `missing_verdict`; order of `queued_because`: disagree, then low confidence, then missing verdict as in the data model)
- [X] T017 [P] [US1] Create `tests/crawler/test_judge_benchmark.py` with hand-computed cases: agreement and 3×3 confusion; no-verdict items left out of that classifier's comparisons and counted by cause (FR-007); the rule's agreement on the same items; a classifier beating the rule by less than its CI reads "not distinguishable from noise" and fails gate (a); an injected large difference passes; the always-`irrelevant` baseline (b); recall ≥ 0.90 on the measured value with Wilson bounds, including the "pass (interval includes <lower end>)" wording; Holm across the four contrasts via `harness.stats.holm_correction`, with a pass needing a positive difference, the CI to exclude zero and the Holm-adjusted p below 0.05 (a case where they disagree fails and says why; a classifier clearly worse than the rule fails with its interval below zero); a Wilson interval on every rate; FR-020 combined high-confidence agreement against the 0.95 target with its Wilson interval and the share sent to review; stability selection (120 items by default, 40 per reference label, seeded) and change rates per classifier and per confidence level, where a high-confidence change counts as a miss; items left out (worked examples, judge-prompted corrections) counted; labels fingerprint recorded; the `check_reference` list holds exactly the items where both classifiers agreed with high confidence against the reference label
- [X] T018 [P] [US1] Create `tests/crawler/test_judge_cli.py` for `crawler eval judge benchmark` ([contracts/cli.md](contracts/cli.md)): end to end on the fixture world with two fake classifiers writes `report.json`, `report.md`, `verdicts.jsonl`, `run.log`, `plan.json`; every item is counted as agree, disagree, no verdict or left out (SC-001); `labels.yaml` is byte-identical afterwards (SC-003); no terminal gives exit 3 with zero requests (SC-004); a missing key variable gives exit 7 with zero requests and no key text in output; three overloaded batches in a row stop the run with exit 1 and `--resume` sends only the missing batches (SC-005); one provider overloaded while the other is not stops only that classifier, and a resume repeats only its missing batches; `--pages-only` sends nothing to a model, prints host and request totals and asks to proceed (no terminal gives exit 3 and fetches nothing), and a second run fetches nothing new; the test passes confirmed fixture definitions through the handler's `definitions_path` parameter (default: the repo file; not a CLI flag), and a model-request run with the repo's unconfirmed file exits 7 with zero requests; progress is logged

### Implementation for User Story 1

- [X] T019 [US1] Spike: find out whether `crawler/terms.py` `consent_gate` can run in memory without Postgres (read `terms.py`, `consent.py`, and how the crawler builds its run state). Write the answer into `research.md` R4 and the plan's Risks section: either "runs in memory" or "unavailable: only consent-file domains are read". Do not fetch any page for this
- [X] T020 [US1] Create `crawler/evals/recall/judge/pages.py`, part 1: fetch through `crawler.netsafe.SafeClient` only when robots.txt allows and either the terms check allows or the consent file covers the site; otherwise return a `not_read` `PageExcerpt` with its reason (FR-002, R4). Log each decision
- [X] T021 [US1] In `crawler/evals/recall/judge/pages.py`, part 2: parse with `crawler.sample.read_page`, clean with `crawler.guard.sanitise_for_model`, withhold text flagged by `injection_signals`, cut to `--excerpt-chars`, cache one file per normalised URL under `results/crawler/evals/judge/pages/`, and a `fetch_all(items)` used by `--pages-only` that logs progress per page and ends with counts by reason; fetches follow a robots.txt crawl-delay, otherwise `--fetch-rate` (default 1 request per second per host) and `--fetch-hosts` (default 4 hosts at once)
- [X] T022 [P] [US1] Create `crawler/evals/recall/judge/combine.py`: the FR-024 combine rule returning `CombinedVerdict` (`label`, `route`, `queued_because`)
- [X] T023 [US1] Create `crawler/evals/recall/judge/benchmark.py`, part 1: per-classifier scoring: agreement with Wilson interval (and every other rate, such as per-confidence agreement, with its own), 3×3 confusion, no-verdict counts by cause, agreement per confidence level, and the rule's agreement on the same items using `suggest_label`
- [X] T024 [US1] In `crawler/evals/recall/judge/benchmark.py`, part 2: the gate. Per classifier (a) paired contrast against the rule and (b) against always-`irrelevant` through `harness.stats.contrast_from_means`; Holm across the four contrasts, a pass needing a positive difference, the bootstrap CI above zero and the Holm-adjusted McNemar p below 0.05, with both shown; (c) `exam_file` recall against `--recall-floor`; the pass-wording rule; "not distinguishable from noise" wording
- [X] T025 [US1] In `crawler/evals/recall/judge/benchmark.py`, part 3: combined high-confidence agreement against `--high-target` (FR-020), share routed to review and classifier-to-classifier agreement (each with a Wilson interval), the reference labels the high-confidence verdicts got wrong, `check_reference` items, the stability selection and re-run rates (FR-022), and the `BenchmarkReport` contract per [data-model.md](data-model.md) with the fixed notes (reference labels are AI-made with owner review, provenance not recorded)
- [X] T026 [US1] In `crawler/evals/recall/judge/benchmark.py`, part 4: write `report.json` and `report.md` (gate checks with intervals and pass/fail, disagreements listing URL, exam, method, reference label and each classifier's label, confidence and reason, items left out, page read counts by reason and the share read (with its Wilson interval), request log summary). Report only what the run produced
- [X] T027 [US1] Create `crawler/evals/recall/judge/cli.py` with the `benchmark` command and all flags in [contracts/cli.md](contracts/cli.md): print the plan (both models, hosts, requests per provider, limits, item count, key variable names only), ask `Approve this spend? [y/N]` and refuse without a terminal, check keys and `require_confirmed_definitions()` before any model request (not for `--pages-only`), run both classifiers batch by batch with the stability pass, `--resume`, `--pages-only` (its own plan and proceed prompt, no spend approval), exit codes 0/1/3/7/130, progress logging to console and `run.log`
- [X] T028 [US1] Register the `judge` subcommand in `crawler/evals/recall/cli.py` (`COMMANDS`, the argument parser, `_load_handlers`) so `crawler eval judge benchmark …` runs; keep the existing commands unchanged
- [X] T029 [US1] Make T015–T018 pass; run `uv run ruff check` and `uv run ruff format --check` on the changed files only, and `uv run ty check`
- [X] T030 [US1] **OWNER** Free page-cache check (about 1,300 requests to third-party sites; the command prints host and request totals and asks to proceed): `uv run crawler eval judge benchmark --model-a X --model-b Y --pages-only` against the real recordings fetches pages politely (robots, terms, consent) and prints read and not-read counts by reason. Run it only if T019 settled the terms question; otherwise skip and say so. No model key is needed **Done (2026-12-23)**: the page cache is filled. Of the 1,313 scored items, 934 pages were read (71.1%); the not-read counts by reason are in the report of `judge_20261223-141237`.
- [X] T031 [US1] (owner confirmed all six on 2026-12-22) Pick the 6 worked examples from the reference labels (2 per label, one for each near-miss rule: another test such as the IDF psychotechnic is `irrelevant`; a page whose files are only on another site is `irrelevant`), write them into `crawler/evals/recall/judge/definitions.yaml` with a one-line `why`, and **show them to the owner for confirmation**. Add a test that the real `definitions.yaml` has 6 examples, 2 per label, and that none of their keys appear among scored items. Nothing live runs until the owner confirms (plan Risks): on confirmation set `owner_confirmed: true` in `definitions.yaml`; the guard from T008 refuses model requests until then
- [X] T032 [US1] **OWNER**: run the first live benchmark at a terminal with both keys in the environment and approve the printed plan: `uv run crawler eval judge benchmark --model-a <gemini model> --model-b <openai model>`. Claude must not run this or answer the approval prompt. Commit nothing from `results/` unless the owner decides to keep the headline report **Run (2026-12-23), gate FAILED**: `judge_20261223-141237`, `gemini-3.6-flash` and `gpt-6.1-terra`, 1,313 items. Both classifiers passed their own gates; combined high-confidence agreement was 633/768 = 82.4% (95% CI 79.6% to 85.0%) against the 95% target. The judge stays advice only, and T049 still needs a passing report. The run used the rule from before T073; a run under the new rule has not been made.

**Checkpoint**: US1 works alone. The report says whether the gate passed. Nothing is recorded in `labels.yaml`.

---

## Phase 4: User Story 5 - Review the judge's output in a simple page (Priority: P2)

**Goal**: Extend the local labelling page with five views: Queue, Recorded by judge, Spot-check, Check reference, Report. A person decides queued items, overturns judge labels, runs the spot-check, and decides "check reference" items. The stop rule and the `unverified` handling work.

**Independent Test**: Start the page on a fixture world with recorded fake verdicts and a fake report. The queue shows both classifiers' answers side by side; deciding records `source: person`; overturning keeps the judge's record; 30 spot-checks with 2 overturns fire the stop and mark unreviewed judge rows `unverified`; the page loads nothing from outside 127.0.0.1.

**Depends on**: US1's contracts (`Verdict`, `CombinedVerdict`, `BenchmarkReport`), not on a live run.

### Tests for User Story 5 (write first, expect failure)

- [ ] T033 [P] [US5] Extend `tests/crawler/test_recall_label_web.py`: `GET /api/queue`, `/api/recorded`, `/api/report`, `/api/spot-check`, `/api/check-reference` return the contract shapes; `POST /api/decide` records `source: person` and removes the row from the queue (at most 500 answers; 400 on a bad label; one bad answer writes nothing); `/api/overturn` only works on `source: judge` rows and moves the record to `overturned`; `/api/spot-check` sets `spot_check`, runs the overturn on a change, then re-evaluates the stop rule in the same locked write; `/api/check-reference` sets `prompted_by_judge`; 403 without the token; foreign `Host` refused; 404 and 409 cases; the page's HTML makes no request off the machine and inserts web text with `textContent`
- [ ] T034 [P] [US5] Create `tests/crawler/test_judge_record.py` (person-side part): the queue lists exactly the items whose combined route is `review`, with `queued_because`; the spot-check sample is the rows whose `sha256(exam|url|seed)` falls in the lowest 10%, is reproducible, and stays the same when rows are added; the stop rule with a fake history of 30 spot-checks and 2 overturns (6.7%) fires, 29 checks never fire, exactly 5% does not fire; on a stop, unreviewed judge rows get `unverified: true` and rows a person has reviewed do not (SC-011); the shared label reader used by the evals drops `unverified` rows; a person confirming an unverified row clears the flag; a judge row marked `unverified` reappears in the queue with both reasons read from its `JudgeRecord`; a `prompted_by_judge` correction is left out of the next benchmark and changes its fingerprint (SC-012); worked examples never appear among scored items (SC-013)

### Implementation for User Story 5

- [ ] T035 [US5] Create `crawler/evals/recall/judge/record.py`, part 1: the queue builder (verdicts from a run directory + labels → queue rows with both verdicts, title, method and `queued_because`; `unverified` judge rows come back too, with labels, confidences and reasons read from their `JudgeRecord`), the list of judge-recorded rows, and the check-reference list from a report
- [ ] T036 [US5] In `crawler/evals/recall/judge/record.py`, part 2: person-side writes under `dumps_lock` that re-bless the manifest, following `answer_labels` in `crawler/evals/recall/label.py`: decide, overturn (keeps the judge record in `overturned`), check-reference keep or correct (`prompted_by_judge`), every answer validated before the write
- [ ] T037 [US5] In `crawler/evals/recall/judge/record.py`, part 3: the seeded spot-check sample, spot-check result writes, the overturn-rate computation on spot-checked rows only, the stop rule (defaults 10%, 30, 5%; exposed as `--spot-rate`, `--spot-min`, `--overturn-limit`, plus `--spot-seed`), and marking unreviewed judge rows `unverified` in one locked write
- [ ] T038 [US5] Add one label reader for the evals that drops `unverified` rows (in `crawler/evals/recall/label.py`) and use it wherever the recall evals consume labels: `crawler/evals/recall/dump.py` (where `read_labels` feeds the evals, around line 902) and the E1 and E2 inputs. Find every consumer with `grep -rn read_labels crawler`; the labelling page itself keeps reading all rows
- [ ] T039 [US5] Extend `crawler/evals/recall/label_web.py` with the endpoints in [contracts/review-page.md](contracts/review-page.md), keeping every existing protection (127.0.0.1, Host check, `X-Label-Token`, 1 MB body, strict CSP, no outbound request)
- [ ] T040 [US5] Extend `crawler/evals/recall/label.html` with the five tabs: queue grouped by exam with a label picker, recorded rows with overturn, spot-check with confirm and overturn plus the rate, count and a stop banner, check-reference with keep and correct, and the report view (gate checks, intervals, agreement per confidence, share sent to review, stability, page-read counts, items left out, fingerprint). Insert all web text with `textContent`
- [ ] T041 [US5] Add `--judge-run RUN_DIR` and the four spot-check flags to `crawler eval label --web` in `crawler/evals/recall/cli.py` and `crawler/evals/recall/label.py`; default is the latest run under `results/crawler/evals/judge/`
- [ ] T042 [US5] Make T033–T034 pass; ruff on changed files only; `uv run ty check`. Open the page on fixture data in the built-in browser and look at each tab, the stop banner, and the network panel (zero external requests)

**Checkpoint**: US1 and US5 both work. The owner can decide every queued item and overturn any judge label without editing a file.

---

## Phase 5: User Story 2 - Let the judge label the index (Priority: P2)

**Goal**: After a passing benchmark, `crawler eval judge label` records combined high-confidence verdicts with provenance and queues every other item. Before it, or when the gate, carry-over or stop rule refuses, nothing is recorded.

**Independent Test**: Run on recorded index output for one exam with two fake classifiers returning agreement, disagreement, high and low confidence. High-confidence agreement is recorded with its `JudgeRecord`; everything else is in the queue; every existing label and `expected.yaml` is unchanged; a failing gate report records nothing and names the failed checks.

**Depends on**: US1 (report format) and US5 (queue, stop rule, `unverified`).

### Tests for User Story 2 (write first, expect failure)

- [ ] T043 [US2] Extend `tests/crawler/test_judge_record.py` (gate part): a failing `report.json` records nothing and names the failing checks (exit 9); carry-over `any`, `family` and `exact` allow or refuse the chosen models against `measured_on`; the stop rule in force records nothing, queues everything and says a new benchmark is needed; before the gate `labels.yaml` is byte-identical; after it only new rows with `source: judge` appear and each `judge` record names both models, both labels and confidences, `measured_on`, the gate run id, the carry-over setting and the date; an existing `confirmed: true` row is never changed (FR-003); `expected.yaml` is never written; an item with only one usable verdict is queued, not recorded
- [ ] T044 [P] [US2] Extend `tests/crawler/test_judge_cli.py` for `crawler eval judge label`: required `--gate`, `--carry-over`, `--exam`, the approval prompt, exit codes including 9, and verdicts written to the run's report as advice even when recording is refused

### Implementation for User Story 2

- [ ] T045 [US2] In `crawler/evals/recall/judge/record.py`, part 4: gate check (report passed, failing checks named) and carry-over check by `any|family|exact`. Document the rule for "same model family" in the function's docstring and test it with example model names
- [ ] T046 [US2] In `crawler/evals/recall/judge/record.py`, part 5: record combined high-confidence verdicts as new confirmed rows with `source: judge` and the `JudgeRecord`, under `dumps_lock`, re-blessing the manifest, never touching an existing confirmed row; write the rest to the queue
- [ ] T047 [US2] Add the `label` command to `crawler/evals/recall/judge/cli.py` per [contracts/cli.md](contracts/cli.md): runs both classifiers over unconfirmed index items, applies the stop rule, gate and carry-over before recording anything, exits 9 (`EXIT_ADVICE_ONLY`, new in `crawler/evals/recall/cli.py`) when it completes without recording, same plan print, approval, key and definitions checks, resume and logging as `benchmark`
- [ ] T048 [US2] Make T043–T044 pass; ruff on changed files only; `uv run ty check`
- [ ] T049 [US2] **OWNER**: after a passing benchmark report, run `uv run crawler eval judge label --gate results/crawler/evals/judge/<run_id>/report.json --model-a <m> --model-b <m>` at a terminal. Claude must not run this

**Checkpoint**: US2 works. The judge records labels only after a passing report and shows its models on every label.

---

## Phase 6: User Story 4 - Set the judge's timeout and retry settings from evidence (Priority: P3, supporting)

**Goal**: A short offline note that sets the judge's read timeout, retry steps and batch cap, with evidence. Zero live Gemini requests. The 2026-12-16 timeouts are background, not this feature's goal.

**Independent Test**: `judge-settings-note.md` carries one of the two labels, cites each source, lists what it could not test, and sets the read timeout, retry steps and batch cap with evidence for each.

**Can start at any time**: it only writes a document, so it may run beside Phase 2 onwards. Its settings feed T055.

- [ ] T050 [P] [US4] Evidence 1: read Google's documentation on 503, `UNAVAILABLE`, 429 and slow replies for the Gemini API (WebSearch or Context7; cite URL and date read). Notes go in a scratch file; no Gemini request
- [ ] T051 [P] [US4] Evidence 2: read the client at the time of the timeouts (`git show 5f92e38^:crawler/evals/recall/judge_draft.py`, the `httpx.Timeout(300, connect=15)` setting) and the current 120 s; check the httpx timeout semantics in its docs for whether a server that holds a request before returning 503 shows up as a read timeout or as a 503
- [ ] T052 [P] [US4] Evidence 3: find the 2026-12-16 run log and extract the timing lines (which hubs, how long each waited, which one succeeded). Locate it with `ls results/crawler/evals` in both the worktree and the main checkout
- [ ] T053 [P] [US4] Evidence 4: estimate prompt size (characters ÷ 3) for each timed-out hub's prompt and for the one request that succeeded, from the recordings. Do not call a model
- [ ] T054 [US4] Write `specs/007-llm-judge-search-recall/judge-settings-note.md` (main checkout): the evidence list with sources, the label "capacity explains it" or "unexplained, to be watched in the judge's logs", what the offline evidence could not test, and the decided read timeout, retry steps and batch cap with evidence for each (FR-017). Do not claim a cause the evidence cannot support
- [ ] T055 [US4] Apply the decided settings as the defaults in `crawler/evals/recall/judge/classify.py` and `judge/cli.py` (read timeout, retry steps, batch cap). If they differ from the starting values in research R11, update R11 and `contracts/cli.md`
- [ ] T056 [US4] After the first approved live run (T032), update `judge-settings-note.md` from that run's `run.log` (time, status, retries, usage per request) and say whether timeouts still happen on small batches (SC-006, US4 scenario 2)

**Checkpoint**: the settings note exists, cites its evidence, and the judge's defaults come from it.

---

## Deferred: User Story 3 - Check the sites crawled first (Priority: P3)

Not in this version (spec clarification 2026-12-21: built only after the US1 benchmark passes the gate). No tasks. When wanted, run `/speckit-specify` or add a phase here with `crawler/evals/recall/judge/hubs.py`, its tests, and a hub-verdict view on the page.

---

## TODO (owner, 2026-12-22): knowledge layer for unreachable pages

- [ ] TODO A page that was down (`unreachable`) is not cached and is fetched again on the next run, and nothing remembers it was ever down. Add a knowledge layer that logs each unreachable page: URL, host, status or error, time, and how many runs it has failed in a row. The next run can then skip a page that keeps failing, report which hosts are flaky, and show whether a site came back. Not designed yet: decide where it lives (a file under `results/crawler/evals/judge/` or the crawler's own run store) and who reads it. Until then `pages.py` only retries.

  Partly done 2026-12-23 (T068): each failed page is logged to `page_failures.jsonl` with URL, host, status or error and time. Still to do: count failures across runs, skip pages that keep failing, report flaky hosts.

## Phase 7: Polish & Cross-Cutting Concerns

- [ ] T057 [P] Update spec 005 (FR-014): in the main checkout's `specs/005-crawler-search-recall/spec.md` change the assumption that no LLM labels hits (around lines 517 and 555) and its FR-003a note to describe the workflow: an AI labels, a person decides low-confidence items, and the judge records labels only after passing its benchmark; note that the existing labels were already AI-made. If the worktree holds a tracked copy of `specs/005-crawler-search-recall/`, apply the same edit there so the two stay identical
- [ ] T058 [P] Update `TODO.md` (around line 84, the LLM judge item): mark it as built by spec 007, link the spec, and add items for the deferred hub verdicts (US3) and the optional debate arm
- [ ] T059 [P] Refresh the stale "Notes" in `specs/007-llm-judge-search-recall/checklists/requirements.md` (batch size and ordering are no longer unconfirmed assumptions) and re-check the 16 items against the final spec
- [ ] T060 Security pass per CDR-2026-020 (`~/team-ai-directives/context_modules/` rule): grep logs, reports, exceptions, `plan.json` and test output for key text; confirm the page cache is gitignored; confirm no raw file bytes are ever sent to a model; confirm text flagged by `injection_signals` never reaches a prompt
- [ ] T061 Coverage and gates: `uv run pytest tests/crawler -q --cov=crawler` stays at or above 85% for `crawler`; `uv run ruff check` and `uv run ruff format --check` on all changed files only (never `.`); `uv run ty check`
- [ ] T062 Run the free parts of [quickstart.md](quickstart.md): section 1 (offline tests), section 2 (settings note check), section 3 (page cache, if T030 ran) and section 5 (review page). Sections 4 and 6 are the owner's paid runs
- [ ] T063 Report to the owner what ran and what did not: which checks are verified, which live runs are still theirs (T032, T049), and that no number appears in any report until a real run produced it

## Phase 8: Fixes after the first live run (2026-12-23)

From [run-failures-plan.md](run-failures-plan.md). Each task is one commit, tests written first.

- [X] T064 Keep the provider's error code, stop at once on billing errors, log time and retries of failed requests, send a refused temperature once (`judge/classify.py`)
- [X] T065 Test both models before any page is read (`judge/cli.py`, `judge/classify.py`)
- [X] T066 Wait 5/30/120/240/240 s for an overloaded model (`judge/classify.py`)
- [X] T067 Slow down for a host that refuses quick page requests, then leave it as `rate_limited` (`judge/pages.py`)
- [X] T068 Record why a page failed: `gone`, `unreachable`, `rate_limited`, status or error, `page_failures.jsonl` (`judge/pages.py`, `judge/items.py`)
- [X] T069 Estimate tokens by script (`judge/classify.py`)
- [X] T070 Refuse `--resume` with other models, temperatures or excerpt size (`judge/cli.py`)
- [X] T071 `--service-tier-a priority`, off by default (`recall/cli.py`, `judge/cli.py`, `judge/classify.py`)
- [X] T072 Check each model's set-up on `--resume` against its own answers, so a model with none can be swapped (`judge/cli.py`, `judge/classify.py`). Found on the second live run, where only OpenAI had answered
- [X] T073 Leave standalone answer keys, solutions and scoring guides out of `exam_file` (`judge/definitions.yaml`), say so in every report, refuse `--resume` across a definitions change, and pair each such key with its paper (`judge/answer_keys.yaml`, `tests/crawler/test_judge_answer_keys.py`). Owner decision 2026-12-23

---

## Dependencies & Execution Order

### Phase dependencies

- **Setup (Phase 1)**: none.
- **Foundational (Phase 2)**: after Setup. Blocks US1, US5 and US2.
- **US1 (Phase 3)**: after Foundational. It is the MVP.
- **US5 (Phase 4)**: after Foundational and US1's contracts (`Verdict`, `CombinedVerdict`, `BenchmarkReport`). It does not need a live run.
- **US2 (Phase 5)**: after US1 and US5.
- **US4 (Phase 6)**: independent of the code. Start it any time; T055 needs Phase 2's `classify.py` and `cli.py`; T056 needs T032.
- **Polish (Phase 7)**: after the stories you intend to ship. T057–T059 need no code.

### Within each story

- Tests first and failing, then contracts, then logic, then CLI or page, then the quality gates.
- Tasks that edit the same file (`classify.py`, `benchmark.py`, `record.py`, `test_judge_record.py`, `test_judge_cli.py`) run one after another, in the order listed.

### Gates that need the owner

- T031: the owner confirms the 6 worked examples before any live run.
- T032: the owner runs and approves the first paid benchmark.
- T049: the owner runs the labelling run, and only if the report passed.

### Parallel opportunities

- Phase 1: T002, T003.
- Phase 2 tests: T004, T005, T006 (three files).
- US1 tests: T015, T016, T017, T018; then T022 (`combine.py`) beside T020–T021 (`pages.py`).
- US5 tests: T033, T034.
- US4: T050, T051, T052, T053 all at once, and the whole phase beside any code phase.
- Polish: T057, T058, T059.

### Parallel example: Phase 2 tests

```text
Task: "Add provenance cases to tests/crawler/test_recall_recordings.py"        (T004)
Task: "Create tests/crawler/test_judge_items.py"                               (T005)
Task: "Create tests/crawler/test_judge_classify.py"                            (T006)
```

### Parallel example: US4 evidence

```text
Task: "Read Google docs on 503 / UNAVAILABLE"                                  (T050)
Task: "Read the 300 s client and the httpx timeout semantics"                  (T051)
Task: "Extract timing lines from the 2026-12-16 log"                           (T052)
Task: "Estimate prompt sizes of the timed-out hubs and the successful one"     (T053)
```

---

## Implementation Strategy

### MVP first (US1)

1. Phase 1 Setup, then Phase 2 Foundational.
2. Phase 3 US1 through T030 (all offline).
3. **Stop and validate**: fake-model benchmark matches the hand count, `labels.yaml` unchanged, no terminal means zero requests.
4. T031, then the owner's live benchmark (T032). The report says whether the gate passed; if it did not, the judge stays advice only and that is a valid result.

### Incremental delivery

1. Add US5 (the page) so the owner can work the queue and run spot-checks.
2. Add US2 (recording) once a report has passed.
3. Run US4 beside any of these; update it from the first real run log (T056).
4. Polish: FR-014 edits, checklist, security pass, coverage.

### Notes

- Source changes land on `feat/crawler-search-recall` (or a branch stacked on it) in the worktree. Commit only when the owner asks; commits end with the attribution line from the session.
- The T019 spike found that the terms check runs in memory. Owner decision 2026-12-22: a site with no readable terms page is treated as free use and its pages are fetched (robots.txt still applies); only a site whose terms restrict automated use is kept from the models, with reason `terms`.
- Hub verdicts, a debate arm and a second reference-label audit are out of scope here.
