# Implementation Plan: LLM-as-a-judge for the crawler's search-recall evals

**Branch**: `007-llm-judge-search-recall` (stacked on `feat/crawler-search-recall`; code lives in the worktree `~/worktrees/llm-stereotypes-005`) | **Date**: 2026-12-21 | **Spec**: [spec.md](spec.md)

**Input**: Feature specification from `specs/007-llm-judge-search-recall/spec.md`

## Summary

Replace the draft judge (`judge_draft.py`) with a two-classifier judge of the search step's output. Gemini and an OpenAI model each label every index item (`exam_file`, `hub`, `irrelevant`) with a `high` or `low` confidence. Each reads the item's URL, title and a sanitised excerpt of its page, fetched through the crawler's existing safe-fetch and parse path. When both agree with high confidence, the label may be recorded without review. Every other item goes to the owner's review queue.

Nothing is recorded until a benchmark on the 1,319 reference labels passes three paired checks per classifier (beat the rule, beat always-`irrelevant`, `exam_file` recall ≥ 90%). The combined high-confidence verdicts must also reach the agreement target (default 95%, measured value, with its Wilson interval shown). A stability re-run measures how often each classifier changes its own answers.

A review page extends the existing local labelling page. The judge serves spec 005's E1 hit labels and E2 hub set. A short offline note (FR-017) sets the judge's timeout, retry and batch defaults from evidence. Hub verdicts (US3) are deferred.

## Technical Context

**Language/Version**: Python 3.13

**Primary Dependencies**: httpx (both model endpoints, page fetching through `crawler.netsafe`), pydantic (contracts, `crawler.contracts.Contract`), PyYAML (`labels.yaml`), numpy and scipy (core dependencies in `pyproject.toml`, used via `harness.stats` and Wilson intervals), BeautifulSoup and pdfplumber (already used by `crawler.sample` and `crawler.pdf_worker`). No new dependency.

**Storage**: files. `crawler/evals/dumps/labels.yaml` (hashed by the dumps manifest, written under `dumps_lock`). `results/crawler/evals/judge/<run_id>/` for verdicts, reports and logs, and `results/crawler/evals/judge/pages/` for the page cache (both gitignored).

**Testing**: pytest under `tests/crawler/`, using fake classifiers, recorded pages and a fake `SafeClient`. No network, no keys (constitution III, FR-016). Statistics tested against hand-computed cases.

**Target Platform**: the owner's Mac (local CLI plus a page on 127.0.0.1); CI on Linux runs the tests.

**Project Type**: CLI and local web page inside the optional `crawler` package.

**Performance Goals**: a full benchmark is about 35 batches per classifier plus about 4 stability batches each (≈ 80 paid requests), and 1,319 page fetches done once and cached. Neither is latency-critical; politeness and resumability matter more than speed.

**Constraints**: every paid request is approved at a real terminal (FR-011). Keys come from env only and are never printed. Prompts are capped at about 30k tokens and 40 items. No `labels.yaml` change before the gate passes (SC-003). Page text that reads like an instruction is never sent to a model.

**Scale/Scope**: 1,319 reference labels (83 `exam_file`, 466 `hub`, 770 `irrelevant`). 54 search dumps and 36 site-candidate files. Hubs (727 recordings) are out of scope for v1.

## Constitution Check

*GATE: Must pass before Phase 0 research. Re-check after Phase 1 design.*

| Rule | Status | How |
|---|---|---|
| I. Typed, ty clean | Pass | All new modules typed. Model replies are `Any` only until parsed into the `ModelAnswer` contract (R6). |
| II. ruff only | Pass | No new tool. Ruff runs on the changed files only. |
| III. pytest, no network or keys | Pass | Fake classifiers, recorded pages, fake `SafeClient`. Stats tested against hand counts and an injected difference. |
| IV. KISS, YAGNI, DRY | Pass | One client function for both providers. Backoff moved from `judge_draft`, not copied. Paired contrast reused from `harness.stats`. The page and its security reused from `label_web`. No debate arm (spec). |
| V. Structure | Pass | Modules by concern: items, pages, classify, combine, benchmark, record, cli. Classifiers sit behind one `Classifier` protocol, so fakes and real providers are interchangeable. `crawler` imports `harness.stats`; `harness` never imports `crawler`. This is the first `crawler`→`harness` import: the constitution grants `crawler`→`pipeline` and forbids only the reverse, so it is recorded here as a deliberate decision (T001 checks that numpy and scipy are in the `crawler` extra). |
| Quality gates (pre-commit, CI `crawler` job) | Pass | Tests join `tests/crawler`; coverage stays ≥ 85% for `crawler`. |
| Agentic: contracts | Pass | Pydantic contracts for judged items, verdicts, answers, the report and `JudgeRecord`. |
| Agentic: handoff ticket, tracing, tool limit, max iterations | N/A, justified | The judge is a batch classifier, not an agent: no tools, no graph (research R12). It keeps a bounded run (retries, stop after 3 overloaded batches), a per-request log and contracts. |
| Agentic: HITL before spending | Pass | Plan printed, terminal approval, refuses without a TTY (FR-011). |
| Agentic: untrusted input | Pass | Pages are fetched only for URLs in the recordings, through `netsafe`, with robots and terms respected. Text goes through `sanitise_for_model`; flagged text is not sent (R4). |
| Scientific integrity | Pass | Paired CIs, Holm across the four contrasts, "not distinguishable from noise" wording, and no numbers before a run. Reference labels are named as AI-made, not ground truth (spec Assumptions). |
| Secrets | Pass | Both keys from env, never logged. The plan line names the variables, not their values. |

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
│   │                       #   spot-check sample, unverified marking, eval label filter
│   └── cli.py              # `crawler eval judge benchmark | label`
├── label_web.py            # + queue / recorded / spot-check / check-reference / report views
├── label.html              # + the five views
├── recordings.py           # HitLabel gains source / judge / overturned (optional)
├── cli.py                  # registers the `judge` subcommand
└── judge_draft.py          # removed

tests/crawler/
├── test_judge_items.py
├── test_judge_pages.py
├── test_judge_classify.py  # includes the moved backoff / stop-early tests
├── test_judge_combine.py
├── test_judge_benchmark.py # hand-computed gate cases, Holm, Wilson, stability
├── test_judge_record.py    # gate/carry-over refusal, provenance, byte-identical labels
├── test_recall_label_web.py       # + queue, decide, overturn, report view
└── test_recall_judge_draft.py   # removed

specs/005-crawler-search-recall/   # FR-014: assumption + FR-003a note updated
TODO.md                            # FR-014
```

**Structure Decision**: one package under the existing recall evals, next to the recordings and the labelling page it shares. Source code changes land on `feat/crawler-search-recall` (or a branch stacked on it) in the worktree. The spec artifacts stay in the main checkout's `specs/`, where specs 005–007 live.

## Delivery order

1. **Foundation**: `HitLabel` provenance fields with the byte-identical test. Move the backoff code into `classify.py` and remove `judge_draft.py`.
2. **US1 benchmark**: items → pages (cache) → classify → combine → benchmark report. Tested end to end with fakes. Then one live run, approved by the owner at the terminal.
3. **US5 review page**: queue, recorded, spot-check, check-reference and report views; decide, overturn, spot-check and keep/correct.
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
