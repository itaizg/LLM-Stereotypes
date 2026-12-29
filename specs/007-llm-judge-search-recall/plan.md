# Implementation Plan: LLM-as-a-judge for the crawler's search-recall evals

**Branch**: `007-llm-judge-search-recall` (stacked on `feat/crawler-search-recall`; code lives in the worktree `~/worktrees/llm-stereotypes-005`) | **Date**: 2026-12-21 | **Spec**: [spec.md](spec.md)

**Input**: Feature specification from `specs/007-llm-judge-search-recall/spec.md`

## Summary

Replace the draft judge (`judge_draft.py`) with a two-classifier judge of the search step's output. Gemini and an OpenAI model each label every index item (`exam_file`, `hub`, `irrelevant`) with a `high` or `low` confidence. Each reads the item's URL, title and a sanitised excerpt of its page, fetched through the crawler's existing safe-fetch and parse path. When both agree with high confidence, the label may be recorded without review. Every other item goes to the owner's review queue.

Nothing is recorded until a benchmark on the 1,319 reference labels passes three paired checks per classifier (beat the rule, beat always-`irrelevant`, `exam_file` recall ≥ 90%). The combined high-confidence verdicts must also reach the agreement target (default 95%, measured value, with its Wilson interval shown). A stability re-run measures how often each classifier changes its own answers.

A "Judge review" page in the run console (spec 008) shows the queue and saves the owner's decisions (changed 2026-12-28, research R10). The judge serves spec 005's E1 hit labels and E2 hub set. A short offline note (FR-017) sets the judge's timeout, retry and batch defaults from evidence. Hub verdicts (US3) are deferred.

## Technical Context

**Language/Version**: Python 3.13

**Primary Dependencies**: httpx (both model endpoints, page fetching through `crawler.netsafe`), pydantic (contracts, `crawler.contracts.Contract`), PyYAML (`labels.yaml`), numpy and scipy (core dependencies in `pyproject.toml`, used via `harness.stats` and Wilson intervals), BeautifulSoup and pdfplumber (already used by `crawler.sample` and `crawler.pdf_worker`). No new dependency.

**Storage**: files. `crawler/evals/dumps/labels.yaml` (hashed by the dumps manifest, written under `dumps_lock`). `results/crawler/evals/judge/<run_id>/` for verdicts, reports and logs, and `results/crawler/evals/judge/pages/` for the page cache (both gitignored).

**Testing**: pytest under `tests/crawler/`, using fake classifiers, recorded pages and a fake `SafeClient`. No network, no keys (constitution III, FR-016). Statistics tested against hand-computed cases.

**Target Platform**: the owner's Mac (local CLI plus a page of the run console on 127.0.0.1); CI on Linux runs the tests.

**Project Type**: CLI and local web page inside the optional `crawler` package.

**Performance Goals**: a full benchmark is about 35 batches per classifier plus about 4 stability batches each (≈ 80 paid requests), and 1,319 page fetches done once and cached. Neither is latency-critical; politeness and resumability matter more than speed.

**Constraints**: every paid request is approved by a person, at a real terminal or in the run console (FR-011). Keys come from env only and are never printed. Prompts are capped at about 30k tokens and 40 items. No `labels.yaml` change before the gate passes (SC-003). Page text that reads like an instruction is never sent to a model.

**Scale/Scope**: 1,319 reference labels (83 `exam_file`, 466 `hub`, 770 `irrelevant`). 54 search dumps and 36 site-candidate files. Hubs (727 recordings) are out of scope for v1.

## Constitution Check

*GATE: Must pass before Phase 0 research. Re-check after Phase 1 design.*

| Rule | Status | Evidence |
|---|---|---|
| I. Typed, ty clean | Pass | The ty hook in `.pre-commit-config.yaml`, which CI runs. |
| II. ruff only | Pass | The ruff hooks in `.pre-commit-config.yaml`, which CI runs. |
| III. pytest, no network or keys | Pass | CI's `crawler` job has no keys; the tests use fake classifiers and recorded pages (`tests/crawler/judge_fixtures.py`). Statistics against hand counts and an injected difference: `tests/crawler/test_judge_benchmark.py`. |
| IV. KISS, YAGNI, DRY | Review only | One client serves both providers. The paired contrast is reused from `harness.stats`. |
| V. Single responsibility | Review only | No tool measures it. Items, pages, classify, combine, benchmark and cli are separate modules. |
| V. Open/closed, convention over configuration | Not applicable | Both rules are about harness suites and backends, which this feature does not touch. |
| V. Liskov | Pass | `tests/crawler/test_judge_cli.py` runs whole benchmarks with fake classifiers behind the `Classifier` protocol |
| V. Interface segregation | Review only | No tool measures it. |
| V. Dependency inversion | Pass | `tests/test_store_boundary.py`: only the store uses the database driver. The benchmark depends on the `Classifier` protocol, not on a provider. |
| V. Law of Demeter | Pass | `tests/test_law_of_demeter.py` checks every module of `crawler/`. It cannot see a chain split over two variables, which is for review. |
| V. Coupling | Pass, in part | `tests/crawler/test_crawler_guard.py`: no other package imports `crawler/`. Import cycles: not checked. This feature adds the first `crawler` to `harness` import, a deliberate decision: the constitution grants `crawler` to `pipeline` and forbids only the reverse |
| Quality gates (pre-commit, CI `crawler` job) | Pass | `.github/workflows/ci.yml`; coverage through its `coverage gate` job. |
| Agentic: contracts | Pass | `tests/crawler/test_judge_items.py`, `test_judge_classify.py`, `test_judge_benchmark.py`. `JudgeRecord`: `test_recall_recordings.py`; `test_judge_label.py` for the command that writes it. |
| Agentic: handoff ticket, tracing, tool limit, max iterations | Not applicable | The judge is a batch classifier, not an agent: no tools, no graph (research R12). Its bounded run: `tests/crawler/test_judge_classify.py` (`test_the_run_stops_after_three_overloaded_batches_and_counts_the_rest`). |
| Agentic: HITL before spending | Pass | `tests/crawler/test_judge_cli.py` (`test_the_plan_is_printed_and_approval_asked_before_anything_is_sent`, `test_no_terminal_means_no_approval_and_nothing_is_sent`). |
| Coupling: `orchestration/` never imports `crawler/` | Pass | The console runs the crawler's command: `tests/crawler/test_crawler_guard.py`. |
| Two layers of defense | Pass | The review page: token, `Host` and body checks in the console, then the crawler's own contract and known-item check (`docs/security.md`, `tests/console/test_console_judge.py`, `tests/crawler/test_judge_review.py`). Page text that reaches the models, and their replies, have a row in `docs/security.md`. Page requests go through the address, robots.txt and type checks listed there: `tests/crawler/test_judge_pages.py`. |
| Program execution | Pass | The console starts one fixed command for the review page; what a person sends goes in on standard input, never as an argument. The judge starts no program of its own. PDFs go through the crawler's fixed child process: `tests/crawler/test_guard_layers.py`. |
| Logs for evaluation scripts | Pass | `tests/crawler/test_judge_cli.py` (`test_progress_is_logged_to_the_console_and_to_run_log`). |
| Scientific integrity | Pass | `tests/crawler/test_judge_benchmark.py` (`test_holm_is_taken_across_the_four_contrasts_with_the_harness_function`, `test_a_difference_within_noise_is_worded_so_in_the_markdown_too`). |
| Secrets | Pass | `tests/crawler/test_judge_cli.py` (`test_keys_never_reach_a_file_or_the_output`). |

**Re-check of 2026-12-28 (review page moved to the run console)**: still passes; no dependency added.

**Post-design re-check (after Phase 1)**: still passes. The design added no dependency, no new tool, and no state outside `labels.yaml` and `results/`.

## Project Structure

### Documentation (this feature)

```text
specs/007-llm-judge-search-recall/
├── spec.md
├── plan.md                 # this file
├── research.md             # Phase 0
├── data-model.md           # Phase 1
├── quickstart.md           # Phase 1
├── contracts/
│   ├── cli.md              # commands, flags, exit codes
│   ├── model-answer.schema.json
│   ├── labels-provenance.md
│   └── review-page.md      # HTTP endpoints of the page
├── team-context.md         # team.discover output
├── checklists/requirements.md
├── judge-settings-note.md   # settings note, FR-017 (written during implementation)
└── tasks.md                # /speckit-tasks
```

### Source Code (in the `feat/crawler-search-recall` worktree)

```text
crawler/evals/recall/
├── judge/                  # new package (replaces judge_draft.py)
│   ├── __init__.py
│   ├── items.py            # JudgedItem from recorded hits + site candidates; reference labels
│   ├── pages.py            # fetch → read_page → sanitise → excerpt; robots/terms; page cache
│   ├── definitions.yaml    # label definitions, agreed rules, 6 worked examples (FR-030)
│   ├── classify.py         # Classifier protocol, OpenAI-compatible client (both providers),
│   │                       #   backoff + stop-early (moved from judge_draft), prompt,
│   │                       #   size-capped batching, answer parsing by id
│   ├── combine.py          # FR-024 combine rule → combined verdict / review queue
│   ├── benchmark.py        # agreement, confusion, gate (a)(b)(c), Holm, FR-020, stability
│   ├── record.py           # gate + carry-over + stop-rule check; provenance writes;
│   │                       #   spot-check sample, unverified marking
│   ├── review.py           # `crawler eval judge review`: what the page shows and saves, as JSON
│   └── cli.py              # `crawler eval judge benchmark | review | label`
├── recordings.py           # HitLabel gains source / judge / overturned (optional)
├── cli.py                  # registers the `judge` subcommand
└── judge_draft.py          # removed

orchestration/console/          # spec 008's console; it never imports crawler/
├── judge.py                # runs `crawler eval judge review` and checks what is sent to it
├── server.py               # + GET /review, GET and POST /api/review
├── review.html             # the page: five views
├── base.css, base.js       # shared by both pages, put into each when it is served
└── page.html               # + a link to the review page

tests/console/test_console_judge.py   # routes, refusals, the fixed command

tests/crawler/
├── test_judge_items.py
├── test_judge_pages.py
├── test_judge_classify.py  # includes the moved backoff / stop-early tests
├── test_judge_combine.py
├── test_judge_benchmark.py # hand-computed gate cases, Holm, Wilson, stability
├── test_judge_record.py    # gate/carry-over refusal, provenance, byte-identical labels
├── test_judge_review.py    # the command: snapshot, saves, exit codes
└── test_recall_judge_draft.py   # removed

specs/005-crawler-search-recall/   # FR-014: assumption + FR-003a note updated
TODO.md                            # FR-014
```

**Structure Decision**: one package under the existing recall evals, next to the recordings and the labelling page it shares. Source code changes land on `feat/crawler-search-recall` (or a branch stacked on it) in the worktree. The spec artifacts stay in the main checkout's `specs/`, where specs 005–007 live.

## Delivery order

1. **Foundation**: `HitLabel` provenance fields with the byte-identical test. Move the backoff code into `classify.py` and remove `judge_draft.py`.
2. **US1 benchmark**: items → pages (cache) → classify → combine → benchmark report. Tested end to end with fakes. Then one live run, approved by the owner at the terminal.
3. **US5 review page**, in the run console: `crawler eval judge review` first, then the page over it.
4. **US2 label**: gate-checked recording with carry-over, the stop rule and provenance. The recall evals' label reader drops `unverified` rows.
5. **FR-014**: update spec 005's assumption, its FR-003a note and `TODO.md`.
6. US3 hub verdicts: not in this version.

Any time, in parallel (offline, no spend): the settings note (US4, FR-017, R11). Its values become the defaults in `classify.py` and `cli.py`.

## Risks

- **Terms gate without Postgres** (R4, clarified: no page is read without a terms decision): the T019 spike found that `consent_gate` runs in memory (research R4), so the gate is real. A site with no readable terms page is treated as free use (owner decision 2026-12-22) and is read; robots.txt still applies. The report shows the count of "page not read" by reason.
- **Worked examples** (R13): picked from the reference labels during implementation; the owner confirms them before the first live run.
- **Reference labels are AI-made**: agreement is with a Claude-plus-review process, not with truth. The report says so.
- **Default carry-over `any`** (FR-023): a pass measured on one model lets another model record labels. The report and every label name both models, so this stays visible.
- **No-verdict rate**: if one classifier gives no verdict on many items, its paired comparisons use fewer items. The report gives the counts, and the gate is computed on the items both methods answered.

## Complexity Tracking

No constitution violations to justify. The N/A rows above are explained in research R12.
