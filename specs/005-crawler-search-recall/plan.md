# Implementation Plan: Crawler Search Recall

**Branch**: `005-crawler-search-recall` (work continues on `crawler-agent-mission` until a
branch is cut) | **Date**: 2026-12-08, revised the same day after review | **Spec**:
[spec.md](spec.md)

**Input**: Feature specification from `specs/005-crawler-search-recall/spec.md`, from the
mission brief `docs/briefs/crawler-search-recall-mission.md`.

## Summary

The crawler finds 3–5 exam PDFs per run, while the web holds dozens. This plan **builds
the measurement first**, then changes the crawler only where the measurement shows
sources being lost.

**Step 1: evals and recordings.** These land before any change to crawler behaviour.

- **E0, validator accuracy.** This runs the whole validation tool on about 400 files that
  a person verified: the exam pipeline's approved papers, keys and index pages. It is
  local and offline, from the blob store. It never downloads a file and no file is
  committed (research R17).
- **Recordings.** A budgeted `crawler eval dump` records (hubs in a second run,
  `--only hubs`, after the labels that select them are confirmed):
  - plain-query dumps: Tavily top 20, and Brave top 40 over two pages;
  - site candidate lists for each official domain, from operator queries, sitemaps and
    the Common Crawl index;
  - hub link lists;
  - robots outcomes;
  - the live validator's verdicts.

  The dump is isolated from real runs' memory and review queue (R16). A deterministic
  rule suggests labels, and `crawler eval label` steps a person through confirming them.
- **E1, discovery recall.** Per method and all methods together: unique gain, and the
  share of verified files found. It includes the page-2 gain.
- **E2, browse yield.** Over the hub set.
- **E3, end to end.** This reuses the replay machinery, with fixtures generated from the
  recordings and a scripted policy in CI.
- **Baseline.** `baseline.json` holds E0–E3. CI fails on any E1–E3 regression, and
  `crawler eval report` also checks E0 locally.

**Step 2: recall changes.** Each one lands only with a positive baseline delta.

- **Observability:** every search method's hit count goes to the trace span and
  `summary.json`, along with stage counts, including validation fetches.
- **Harvest all:** one harvest function returns every exam link on a page, with no
  per-page limit.
- **One hop:** same-site exam-term links join the worklist at depth 1, and depth-1 pages
  are never expanded.
- **`check_urls`:** `probe_url` and `sample_content` merge into one batch tool. It takes
  up to 20 URLs per call and downloads **each URL once** (R9). The tool count goes from
  5 to 4.
- **Site discovery:** `web_search` gains a `site` mode that collects candidates from
  operator queries, sitemaps and the Common Crawl index (R15).
- **No second results page.** E1 measures its gain, and it returns only if that gain
  shows (R8).

## Technical Context

**Language/Version**: Python 3.13, managed with `uv` (`uv.lock`, `uv sync --locked`).

**Primary Dependencies**: no new package. The plan reuses the `crawler` extra:
`langgraph`, `langchain-anthropic`, `pydantic`, `httpx`, `beautifulsoup4` and the PDF
worker. Tavily, Brave and the Common Crawl index are called over plain `httpx`. Every
Common Crawl index request still goes through the shared host-slot limiter, as any host
does (research R15).
Sitemaps are parsed with the standard library (`xml.etree`, `gzip`), with size limits
enforced before parsing.

**Storage**:
- **Committed, under `crawler/evals/dumps/`:** the query set, search dumps, site lists,
  labels, hubs, verdicts, robots outcomes, `MANIFEST.json` and `baseline.json`. The tree
  stays under 200 MB (hub pages keep every link; 17 MB at 727 hub pages; see recordings contract rule 5).
- **Local, never committed:** E0 reads the pipeline blob store (`.pipeline-data/raw/`)
  and ledger, approved sources only, and adds nothing to it. `dumps/.lock` and the
  dump's staging directory are gitignored.
- **Database:**
  - E3 replay uses loopback Postgres, as the existing replay eval does.
  - Live eval commands write to an isolated schema, `crawler_eval` (R16).
  - The shared `host_requests` slot table is unchanged.

**Testing**: pytest under `tests/crawler/`.
- E1, E2 and E3 replay run offline in CI, with `MockTransport`, the fake resolver, the
  fake classifier, the virtual clock and a scripted policy.
- E0 is an eval, not a test. It runs locally because its files are not committed. Its
  harness is unit-tested on synthetic files in CI.
- Unit tests cover harvest, label suggestion, the hop rule, `check_urls` with a one-fetch
  assertion, site discovery against a fake sitemap and fake CDX responses, eval
  isolation, and dump round-trips.

**Target Platform**: the maintainer's Mac and GitHub Actions (`crawler` job).

**Project Type**: an optional agent package with a CLI, `crawler/`, in the
`LLM-Stereotypes` repository.

**Performance Goals**:
- E1 + E2 replay under 5 s, and E3 replay under 60 s in CI.
- E0 offline is bounded by PDF parsing, about 400 files in the isolated worker: minutes,
  locally.
- Live commands are bounded by the 5 s host slot. One fetch per URL halves that wait for
  validation.

**Constraints**:
- Run budgets are unchanged (FR-022).
- Every new request path goes through the robots, terms, slot and netsafe gates (FR-019).
- Common Crawl index requests go through the host slot, one at a time and 5 s apart,
  at most 40 per run (FR-017c).
- Validation downloads each URL once: no retry, and an in-flight table shared across
  overlapping `check_urls` calls (FR-017a).
- Recorded URLs are redacted, and recording file names come from validated hostnames
  only (FR-021).
- Recordings hold no snippets, question text or file content (FR-021).

**Scale/Scope**:
- 6 catalog exams, about 18 plain queries, and about 10 official domains.
- About 32 hubs.
- About 400 E0 gold files.
- One E3 query, `sat past papers`.

## Constitution Check

*GATE: must pass before Phase 0 research. Re-checked after Phase 1 design (below).*

| Rule | Status | Evidence |
|---|---|---|
| I. Typed code, ty | Pass | The ty hook in `.pre-commit-config.yaml`, which CI runs. |
| II. ruff | Pass | The ruff hooks in `.pre-commit-config.yaml`, which CI runs. |
| III. Tests, GPU-free, no network | Pass | CI's `crawler` job has no keys. E1 and E2 replay recordings: `tests/crawler/test_recall_e1.py`, `test_recall_e2.py`. That no test opens a connection is not checked by a tool. |
| IV. KISS / YAGNI / DRY | Review only | One relevance rule serves suggestion and discovery (R6); one harvest function serves E2 and the crawler (R4). |
| V. Single responsibility | Review only | No tool measures it. Discovery, harvesting, recording and each eval are separate modules. |
| V. Open/closed, convention over configuration | Not applicable | Both rules are about harness suites and backends, which this feature does not touch. |
| V. Liskov | Pass | The evals run against fake clients, resolvers and classifiers in place of the real ones: `tests/crawler/test_recall_dump.py`, `test_recall_e0_harness.py` |
| V. Interface segregation | Review only | No tool measures it. |
| V. Dependency inversion | Pass | `tests/test_store_boundary.py`: only the store uses the database driver. The web client and the classifier are passed in. |
| V. Law of Demeter | Pass | `tests/test_law_of_demeter.py` checks every module of `crawler/`. It cannot see a chain split over two variables, which is for review. |
| V. Coupling | Pass, in part | `tests/crawler/test_crawler_guard.py`: no other package imports `crawler/`. Import cycles: not checked |
| Quality gates | Pass | The `crawler` job in `.github/workflows/ci.yml` runs these tests. |
| Eval-driven development | Not checked | E3 and the baseline are not built, so no behaviour change has been gated by them yet (spec SC-001). |
| ≥85% coverage | Pass | CI's `coverage gate` job; `crawler` is in `[tool.coverage.run] source`. |
| Contracts and units | Pass, in part | Recordings and metrics: `tests/crawler/test_recall_recordings.py`. `UrlsInput`, `CheckEntry` and `CheckBatch` are not built. |
| 3–5 tools; limits; idempotent | Not checked | `check_urls`, which takes the crawler from 5 tools to 4, is not built. |
| Max iterations, escalation | Pass | `tests/crawler/test_graph.py` (`test_the_iteration_limit_stops_the_run`, `test_five_consecutive_failures_escalate`). |
| HITL before spending | Pass | `tests/crawler/test_recall_dump.py` (`test_the_cli_exits_3_when_nobody_can_approve`). |
| Two layers of defense | Pass | Sitemaps, Common Crawl, hub pages, the labelling page, the edited list and file paths each have a row in `docs/security.md`, with both controls and their tests. |
| Program execution | Pass | `tests/crawler/test_recall_hubs.py` (`test_the_command_ignores_the_editor_settings_and_starts_no_program`). |
| Untrusted input | Pass, in part | `tests/crawler/test_discover.py`: discovery stays on the chosen site. The one-hop rule inside a run is not built. |
| Memory | Pass | `tests/crawler/test_eval_isolation.py` (`test_run_state_ignores_seen_and_remembers_nothing`). |
| Tracing by run_id | Not checked | The spans for site discovery and `check_urls` are not built. |
| Secrets | Pass | `tests/crawler/test_recall_recordings.py` (`test_no_recording_can_hold_a_credential`), `test_no_question_text.py` (`test_dumps_have_no_secret_urls`). |
| Logs for evaluation scripts | Pass | `tests/crawler/test_recall_progress.py`, `test_recall_dump.py` (`test_the_command_writes_its_plan_and_the_approval_result_to_a_log_file`), `test_recall_e1.py`, `test_recall_e2.py`. |
| Scientific integrity | Pass | E0's rates: `tests/crawler/test_recall_e0_harness.py` (`test_every_measured_rate_is_reported_with_its_interval`). E1's rates: `tests/crawler/test_recall_e1.py` (`test_correction_rate_and_verified_share_are_reported_with_intervals`, and the miss-rate tests). E2's: `tests/crawler/test_recall_e2.py` (`test_recall_and_precision_are_reported_with_their_intervals`, `test_the_table_prints_no_measured_rate_without_its_interval`). |

No open violation. Rows marked "Not checked" wait for the part that is not built, and are checked when it lands.

## Project Structure

### Documentation (this feature)

```text
specs/005-crawler-search-recall/
├── plan.md              # this file
├── research.md          # Phase 0 (R1–R17)
├── data-model.md        # Phase 1
├── quickstart.md        # Phase 1
├── contracts/
│   ├── cli-eval.md      # crawler eval dump | label | hubs | e0 | e1 | e2 | e3 | report
│   ├── recordings.md    # file formats under crawler/evals/dumps/
│   └── tools-delta.md   # web_search site mode, check_urls, harvest, summary fields
├── team-context.md
├── checklists/requirements.md
└── tasks.md             # Phase 2 (/speckit-tasks)
```

### Source Code (repository root)

```text
crawler/
├── harvest.py               # NEW: harvest(links, lexicon, base_url) and looks_relevant(...)
├── discover.py              # NEW: sitemap reader, Common Crawl CDX client, operator queries
├── check.py                 # NEW: check_urls (one fetch: probe checks, then sample checks)
├── probe.py                 # probe checks kept as functions; the tool moves to check.py
├── sample.py                # sample checks kept as functions; linked_exam_file -> harvest
├── search.py                # site mode, per-method hit log
├── graph.py                 # 4 tools, worklist depth and summary counts, prompt update
├── runstate.py              # search_log, fetches, depth on found entries
├── contracts.py             # UrlsInput, CheckEntry/CheckBatch, WebSearchInput.site, SearchHit.source
├── config.py                # BATCH_MAX_URLS, CC_MAX_REQUESTS_PER_RUN, sitemap limits
├── cli.py                   # `crawler eval …` subcommands, eval isolation
└── evals/
    ├── replay.py            # API unchanged; reused by E3
    ├── structure.py         # only if the prototype has landed: absorbed by recall/e0.py
    └── recall/              # NEW
        ├── recordings.py    # Pydantic models + load/save for dumps/
        ├── suggest.py       # rule-based label suggestions
        ├── label.py         # TTY confirm loop
        ├── dump.py          # live refresh (searches, site lists, hubs, robots, verdicts)
        ├── isolate.py       # eval RunState: refresh, NullMemory, crawler_eval schema
        ├── e0.py            # validator accuracy on verified files
        ├── e1.py            # discovery recall per method
        ├── e2.py            # browse yield
        ├── e3.py            # end to end: fixtures from recordings -> run_replay; online mode
        ├── standins.py      # synthetic stand-in files from recorded verdicts
        └── report.py        # results, baseline compare, deltas
    └── dumps/               # NEW, committed recordings + baseline.json

tests/crawler/
├── test_harvest.py
├── test_discover.py           # fake sitemaps (index, gzip, oversize) and fake CDX
├── test_check_urls.py         # one fetch per URL, batch order, per-URL failures
├── test_eval_isolation.py
├── test_recall_recordings.py
├── test_recall_suggest.py
├── test_recall_e0_harness.py  # synthetic gold files, not the real ones
├── test_recall_e1.py
├── test_recall_e2.py
├── test_recall_e3_replay.py   # CI gate: compares against baseline.json
└── test_recall_dump.py        # with fakes only
```

**Structure Decision**: everything stays in `crawler/`. The evals get a sub-package,
`crawler/evals/recall/`. Three runtime modules are new:
- `harvest.py`: the link rule E2 measures;
- `discover.py`: the site methods E1 measures;
- `check.py`: the one-fetch validation E0 measures.

Each eval therefore measures production code. Spec 003's `spec.md`, `data-model.md`,
`contracts/tools.md` and the system prompt are updated with the tool changes before that
code merges.

## Tool surface by phase

The agent's tools change during this feature, and the evals must run on every stage.
This table is the plan for the tools: what exists when, and how E3's scripted policy
uses it (research R11).

| Phase | Tools the graph offers | E3 policy uses | What it is compared against |
|---|---|---|---|
| 1–5 (evals, baseline, observability) | 5 tools, as today: `web_search` (plain), `probe_url`, `sample_content`, `read_terms`, `write_proposal` | search once; `probe_url` then `sample_content` per URL; propose question sources only | Baseline (`tools: baseline`) |
| 6.1 harvest all | same 5 tools | same policy | Baseline |
| 6.2 `check_urls` | 4 tools: `web_search` (plain), `check_urls`, `read_terms`, `write_proposal` | search once; `check_urls` in batches of 20; propose question sources only | Baseline. Turns and fetches should drop; found and passed must not. E0 must not regress |
| 6.3 one hop | same 4 tools | same policy | Previous baseline |
| 6.4 site discovery | 4 tools, `web_search` gains `site` | adds one site call per official domain among the hits | Previous baseline |

Rules for the tools at every phase:
- **One strategy, any surface.** `RecallAgent` reads the graph's tool list and picks the
  matching steps. The baseline is measured on the phase 1–5 surface, so it never depends
  on a tool that does not exist yet.
- **Same PR.** A tool change, its system-prompt and scripted-agent updates, the policy
  steps for it, and the re-measured baseline land in one PR. The PR prints the delta.
- **Spec 003's documents** (`contracts/tools.md`, `data-model.md`, the system prompt)
  are updated in the same PR as each tool change, not at the end.
- **No new tool.** The count goes 5 → 4 at 6.2 and stays at 4.

## Phase order (for /speckit-tasks)

1. **E0 first.** Create `recall/e0.py` with a ledger reader (pipeline `ledger` approved
   sources with their roles and blob keys), and run the whole validation path on those
   files. `crawler/evals/structure.py` is not on `main`: it is an uncommitted prototype in
   the `crawler-agent-mission` working tree, with `tests/crawler/test_keyfiles.py` beside
   it. If it is committed before this step, E0 takes over its ledger reader and it is
   removed; if not, E0 is written from scratch and nothing is migrated. Record E0's
   baseline counts. This is the trust check under
   everything else.
2. **Eval isolation and recordings:** `isolate.py`, the models, `crawler eval dump`
   (tested with fakes), `suggest` and `label`.
3. **E1 and E2.** Make the first live dump, and the maintainer confirms the labels and
   fills in the hubs' expected files.
4. **E3 replay and the online assessment.** `RecallAgent` runs on today's 5 tools (see
   Tool surface by phase). Commit `baseline.json` with E0–E3. This is the gate (spec
   SC-001).
5. **Observability:** hit counts per method, stage counts and `fetches`. Behaviour is
   unchanged, so the baseline stays valid.
6. **Recall changes,** each with its baseline delta:
   1. harvest all links;
   2. `check_urls`, which batches, runs async with the in-flight table, and fetches
      once (re-run E0: it must not regress);
   3. one hop;
   4. site discovery.
7. Run the online and live assessments on the final state, and look at the page-2 gain
   in E1. Propose page 2 only if it shows. (Spec 003's documents were already updated
   with each tool change.)

## Complexity Tracking

None. The Constitution Check has no violations.

## Post-design Constitution re-check

Re-checked after the revised Phase 1 (data model, contracts, quickstart): **all Pass.**
- The tool count drops to 4.
- No new dependency, CI job or amendment.
- The recordings stay within FR-021.
- E0's real files never leave the local blob store, and only counts are committed.
- `test_no_question_text.py` is extended to scan `crawler/evals/dumps/`.
