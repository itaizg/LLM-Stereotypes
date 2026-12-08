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
  a person verified: the exam pipeline's approved papers, keys and index pages, plus the
  live set. It is local and offline, from the blob store, and no file is committed
  (research R17).
- **Recordings.** A budgeted `crawler eval dump` records:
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
worker. Tavily, Brave and the Common Crawl index are called over plain `httpx`.
Sitemaps are parsed with the standard library (`xml.etree`, `gzip`), with size limits
enforced before parsing.

**Storage**:
- **Committed, under `crawler/evals/dumps/`:** the query set, search dumps, site lists,
  labels, hubs, verdicts, robots outcomes, `MANIFEST.json` and `baseline.json`. The tree
  stays under 2 MB.
- **Local, never committed:** E0 reads the pipeline blob store (`.pipeline-data/raw/`)
  and ledger. `crawler eval e0 --fetch` adds live-set and E2 files to that store.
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
- Common Crawl index requests go one at a time, at most 10 per run (FR-017c).
- Recordings hold no snippets, question text or file content (FR-021).

**Scale/Scope**:
- 6 catalog exams, about 18 plain queries, and about 10 official domains.
- About 32 hubs.
- About 400 E0 gold files.
- One E3 query, `sat past papers`.

## Constitution Check

*GATE: must pass before Phase 0 research. Re-checked after Phase 1 design (below).*

| Rule | Status | How the design meets it |
|---|---|---|
| I. Typed code, ty | Pass | The new modules are fully annotated. Recordings, CDX rows and sitemap entries are parsed into Pydantic models at the boundary. |
| II. ruff | Pass | No configuration change. |
| III. Tests, GPU-free, no network | Pass | E1–E3 replay read committed files only. E0 and the live commands are evals, run by hand. Their code is tested with fakes and synthetic files. Deterministic: a virtual clock, sorted inputs, a scripted policy, and a stubbed classifier in E0 offline. |
| IV. KISS / YAGNI / DRY | Pass | No new dependency. One relevance rule serves suggestion, discovery and hop (R6). One harvest function serves E2 and the crawler (R4). E3 reuses `run_replay`. E0 absorbs `evals/structure.py` instead of sitting beside it. Discovery is a mode of an existing tool, not a new tool. |
| V. Structure | Pass | `crawler/evals/recall/` depends on `crawler/`, never the reverse. `harness/` and `pipeline/` are untouched. E0 reads the pipeline ledger as data, the way the structure eval already does, with no import of pipeline internals beyond what it uses today. |
| Quality gates | Pass | E1–E3 run in the existing `crawler` job. No new job, so no constitution amendment. |
| Eval-driven development | Pass | The task order puts E0, the recordings, E1–E3 and the baseline before any behaviour change (spec SC-001). |
| ≥85% coverage | Pass | New code is under `crawler/`, which already counts. |
| Contracts and units | Pass | `UrlsInput`, `CheckEntry` and `CheckBatch`, `WebSearchInput.site`, `SearchHit.source`, and recordings and metrics models, with unit-named fields. |
| 3–5 tools; limits; idempotent | Pass | **4 tools** (from 5). `check_urls` caps at 20 URLs per call with per-URL limits. Site mode caps its operator queries and Common Crawl requests per call and per run. Idempotent per normalised URL. |
| Max iterations, escalation, HITL | Pass | Budgets are unchanged. The live eval commands spend money, so each needs budget approval. |
| Untrusted input | Pass | Site discovery stays on the chosen domain, and every candidate is validated live. Sitemap XML is size-capped before parsing, and the PDF and HTML rules are unchanged. Hop targets are links of a fetched page. Titles are sanitised before any model sees them. |
| Memory | Pass | Eval commands use `NullMemory`, and real runs' memory is untouched (R16). |
| Tracing by run_id | Pass | A span per discovery method. Child spans per URL in `check_urls`, with a `fetches` count. |
| Secrets | Pass | Keys come from env only. The Common Crawl index needs no key. Recordings never hold headers. |
| Scientific integrity | Pass | The baseline and every reported number come from executed eval runs. E1, E0 and SC-004a thresholds are provisional until the baseline is measured. |

No violations, so Complexity Tracking is empty.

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
    ├── structure.py         # REMOVED: absorbed by recall/e0.py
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

## Phase order (for /speckit-tasks)

1. **E0 first.** Move `structure.py` into `recall/e0.py`, widen it to the whole
   validation path, and record E0's baseline counts. This is the trust check under
   everything else.
2. **Eval isolation and recordings:** `isolate.py`, the models, `crawler eval dump`
   (tested with fakes), `suggest` and `label`.
3. **E1 and E2.** Make the first live dump, and the maintainer confirms the labels and
   fills in the hubs' expected files.
4. **E3 replay and the online assessment.** Commit `baseline.json` with E0–E3. This is
   the gate (spec SC-001).
5. **Observability:** hit counts per method, stage counts and `fetches`. Behaviour is
   unchanged, so the baseline stays valid.
6. **Recall changes,** each with its baseline delta:
   1. harvest all links;
   2. `check_urls`, which batches and fetches once (re-run E0: it must not regress);
   3. one hop;
   4. site discovery.
7. Update spec 003's documents, run the online and live assessments on the final state,
   and look at the page-2 gain in E1. Propose page 2 only if it shows.

## Complexity Tracking

None. The Constitution Check has no violations.

## Post-design Constitution re-check

Re-checked after the revised Phase 1 (data model, contracts, quickstart): **all Pass.**
- The tool count drops to 4.
- No new dependency, CI job or amendment.
- The recordings stay within FR-021.
- E0's real files never leave the local blob store, and only counts are committed.
- `test_no_question_text.py` is extended to scan `crawler/evals/dumps/`.
