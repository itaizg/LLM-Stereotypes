---

description: "Task list for Crawler Search Recall (spec 005)"
---

# Tasks: Crawler Search Recall

**Input**: Design documents from `specs/005-crawler-search-recall/`

**Prerequisites**: plan.md, spec.md, research.md (R1–R17), data-model.md, contracts/ (`cli-eval.md`, `recordings.md`, `tools-delta.md`), quickstart.md

**Tests**: Included. The constitution requires GPU-free, network-free pytest with ≥85% coverage, and the plan lists the test modules. E1–E3 replay tests double as the CI merge gate.

**Organization**: Tasks are grouped by user story. The plan's phase order is evals first (E0, recordings, E1, E2, E3 + baseline), then observability, then recall changes, each gated on a baseline delta (spec SC-001, FR-010, FR-018). **No crawler behaviour change (US4) may merge before the baseline is committed (T051).**

## Format: `[ID] [P?] [Story] Description`

- **[P]**: can run in parallel (different files, no dependency on an incomplete task)
- **[Story]**: US1 (E1), US1b (E0), US2 (E2), US3 (E3 + baseline + observability), US4 (recall changes)
- Paths are relative to the repository root. Do not run `ruff` on `.` (it rewrites Spec Kit scripts): pass explicit paths, `crawler/ tests/crawler/`.

## Path Conventions

- Runtime code: `crawler/`. Eval code: `crawler/evals/recall/`. Committed recordings: `crawler/evals/dumps/`. Tests: `tests/crawler/`.

---

## Phase 1: Setup

**Purpose**: Skeleton for the new eval package and its committed data tree.

- [X] T001 Create package `crawler/evals/recall/__init__.py` and directory `crawler/evals/dumps/` with a `README.md` stating the allowed content rules (recordings.md rule 1)
- [X] T002 [P] Add `crawler/evals/dumps/.lock`, `crawler/evals/.dumps-staging-*/` and `results/crawler/evals/` to `.gitignore`
- [X] T003 [P] Add config constants `BATCH_MAX_URLS=20`, `CHECK_SUMMARY_MAX_CHARS=200`, `CC_MAX_REQUESTS_PER_RUN=40`, sitemap limits (50 MB uncompressed, 50,000 URLs, one index level) in `crawler/config.py`

---

## Phase 2: Foundational (blocking prerequisites)

**Purpose**: Recording models, redaction, isolation and the query set. Every eval reads or writes these.

**⚠️ CRITICAL**: No user story starts until this phase is complete.

- [X] T004 Implement Pydantic models `Query`, `SearchDump`, `HitLabel`, `HubRecording`, `ExpectedFile`, `RecordedVerdict` (with `stage` and nullable fields), `SiteCandidateList` (`complete`, `incomplete_reason`, `total_listed`), `RobotsOutcome`, `VerifiedIndexEntry`, `EvalResult`, `Baseline` in `crawler/evals/recall/recordings.py` per data-model.md (unknown or missing field fails at load)
- [X] T005 Implement `redact_url()` (drops userinfo, fragment, secret query parameters, signed-CDN params; sets `redacted`), safe hostname validation (IDNA, 1–253 chars, label rules), safe path builder that refuses paths outside the staging dir, and deterministic JSON/YAML writers (sorted keys, 2-space, UTC ISO-8601) in `crawler/evals/recall/recordings.py` (FR-021)
- [X] T006 Implement load/save of the dumps tree, `MANIFEST.json` hashing (everything except `baseline.json`, `MANIFEST.json`, `.lock`; fail at load on hash mismatch), the `fcntl.flock` lock helper on `dumps/.lock`, and the size warning in `crawler/evals/recall/recordings.py` (2 MB at first; 200 MB since the full hub dump, 2026-12-15, when the tree reached 17 MB)
- [X] T007 [P] Write `tests/crawler/test_recall_recordings.py`: round-trip of every model, unknown-field rejection, redaction cases (secret params, userinfo, `X-Amz-*`, PDF paths unchanged), hostname validation rejecting `/`, `..`, `%`, ports, manifest mismatch refusal, lock behaviour
- [X] T008 Extend `tests/crawler/test_no_question_text.py` to scan `crawler/evals/dumps/` for snippets/question text and for recorded URLs still carrying secret params or userinfo
- [X] T009 Implement eval isolation in `crawler/evals/recall/isolate.py`: eval `RunState` with `refresh=True`, `NullMemory`, `crawler_eval` Postgres schema, advisory lock `crawler_eval` (second eval exits 4), proposals to an isolated store; shared host-slot limiter unchanged (research R16) (FR-009a)
- [X] T010 [P] Write `tests/crawler/test_eval_isolation.py`: no write to real URL status/proposals/memory, second concurrent eval refuses with exit 4, "already seen" skips ignored
- [X] T011 Add `crawler/evals/dumps/queries.yaml` (about 3 plain queries per catalog exam in each exam's languages, versioned, each with exam + language; FR-001) from `pipeline/catalog.yaml`
- [X] T012 Add the `crawler eval` subcommand group skeleton and the exit codes (0,1,2,3,4,7,8) in `crawler/cli.py` per contracts/cli-eval.md, with `--json` output and `results/crawler/evals/<ts>/` report path

**Checkpoint**: Recordings, isolation and CLI skeleton ready.

---

## Phase 3: User Story 1b - Measure the validator on real, verified files (Priority: P1) 🎯 first measurement

**Goal**: E0 runs the whole validation path on pipeline-approved files from the local blob store and reports validator accuracy.

**Independent Test**: With the blob store present and the network disabled, `crawler eval e0` prints per exam × role counts, matching verdicts, miss reasons, paper recall, key/index false-pass rates, language accuracy, key-located share and harvest share; two runs are identical.

### Tests for User Story 1b

- [X] T013 [P] [US1b] Write `tests/crawler/test_recall_e0_harness.py` on synthetic gold files (not real ones): paper pass, key not passed as paper, index page not passed, harvested links include approved papers, offline classifier cache replay, file with no cached prediction excluded and reported, determinism across two runs

### Implementation for User Story 1b

- [X] T014 [US1b] Implement the ledger reader in `crawler/evals/recall/e0.py`: approved sources only with roles and blob keys, read from `.pipeline-data/raw/` and the pipeline ledger as data; never downloads, never writes to the blob store. Written from scratch: `crawler/evals/structure.py` is an uncommitted prototype outside this branch, and is neither relied on nor migrated (plan, phase order step 1)
- [X] T015 [US1b] Implement the E0 run in `crawler/evals/recall/e0.py`: feed each file through the current probe and sample checks (before the `check_urls` merge, via the existing `crawler/probe.py` and `crawler/sample.py` functions), compare verdict to verified role, collect miss reasons, compute the metrics in data-model `EvalResult` (E0) (FR-004b, FR-004c)
- [X] T016 [US1b] Implement the classifier prediction cache (cached/live/assumed, `classifier_missing`) in `crawler/evals/recall/e0.py`: offline replays predictions from the last `--online` run, never the expected page type (FR-004d, research R17)
- [X] T017 [US1b] Wire `crawler eval e0 [--online] [--exam X] [--misses]` in `crawler/cli.py`: exit 7 with no blob store or no cache for a baseline run; `--online` needs budget approval (exit 3 if declined) and runs isolated
- [X] T018 [US1b] Run E0 offline on the real blob store, record its counts locally for the baseline (T051), and list every miss with its reason (needs a prior `--online` run for the classifier cache; ask the maintainer to approve that budget first) Done 2026-12-11: 397 gold files, 386 scored; 11 files stay `classifier_missing` (the classifier reply failed the schema twice) and are left out of every rate. Counts are in `results/crawler/evals/20261211-162241/e0.json` (local only).

**Checkpoint**: E0 gives the trust check under every later number.

---

## Phase 4: User Story 1 - Measure discovery recall (Priority: P1)

**Goal**: A budgeted dump records searches and site lists; labels are suggested by rule and confirmed by a person; E1 reports recall per method offline.

**Independent Test**: With the network disabled, `crawler eval e1` on the committed dumps and labels prints relevant hits per query × provider, per method, combined and unique gain, and re-runs identically.

### Tests for User Story 1

- [X] T019 [P] [US1] Write `tests/crawler/test_recall_suggest.py`: suggestion from extension, exam terms in URL/title and known domains; unconfirmed suggestions count as `unlabelled`; corrected-suggestion count
- [X] T020 [P] [US1] Write `tests/crawler/test_recall_dump.py` with fakes only: staging then one-generation publish, a dump stopped before publish leaves `dumps/` untouched, stale staging deleted at next start, labels merge keeps confirmed labels and adds new URLs unconfirmed, `expected.yaml` never touched, redaction applied, budget prompt contents, exit 7 when Common Crawl count exceeds the limit
- [X] T021 [P] [US1] Write `tests/crawler/test_recall_e1.py`: `unlabelled` counted apart, provider ceiling shown, merged top-40 unique count, per-method and unique gain, page-2 gain, `complete:false` lists reported as incomplete, share of verified files found per method, `--allow-unlabelled` marks `labels_complete: false`

### Implementation for User Story 1

- [X] T022 [P] [US1] Implement the relevance rule `looks_relevant(url, title, lexicon)` (host alone is not enough; research R6) in `crawler/harvest.py`, reusing `crawler/lexicon.py`
- [X] T023 [US1] Implement rule-based label suggestions in `crawler/evals/recall/suggest.py` using `looks_relevant` (FR-003a)
- [X] T024 [US1] Implement the TTY label loop in `crawler/evals/recall/label.py` (keys `y e h i s q`, save after each key under the dumps lock, `printable()` escaping control/ANSI/bidi characters, waits with a message while a publish runs) and wire `crawler eval label [--exam X]` (FR-003) Also `--web`: a local page that confirms 25 rows per save (added 2026-12-12 at the maintainer's request; the TTY loop is unchanged).
- [X] T025 [US1] Implement `crawler/evals/recall/dump.py` for plain searches: Tavily top 20, Brave top 40 over two pages, redacted recording, per-query/provider/date, budget-approval prompt, staged publish (recordings.md rules 4, 6, 7) (FR-002, FR-009)
- [X] T026 [US1] Implement robots outcome recording and `verified_index.yaml` generation (exam, redacted URL, role; no content hashes) in `crawler/evals/recall/dump.py`
- [X] T027 [US1] Implement the E1 metrics in `crawler/evals/recall/e1.py` (FR-004, FR-004a): per query × provider, combined, per exam/provider totals, per method, unique gain, verified-file share, incomplete methods, `unlabelled`
- [X] T028 [US1] Wire `crawler eval dump [--exam X] [--only search|sites|hubs|verdicts] [--approve-standing]` and `crawler eval e1 [--allow-unlabelled]` in `crawler/cli.py`
- [X] T029 [US1] Create `crawler/discover.py` with the sitemap reader (robots `Sitemap:` lines and `/sitemap.xml`, one index level, gzip, size limits enforced before parsing, `xml.etree`) and the Common Crawl CDX client (2 requests per domain via the shared host slot, back-off on 429/503, `complete:false` with reason). Used first by the dump (T030) and reused unchanged by site discovery (T066). A 403 or robots refusal is recorded as `blocked` with no retry (FR-020). Write `tests/crawler/test_discover.py` with fake sitemaps (index, gzip, oversize) and fake CDX, and a 403 case
- [X] T030 [US1] Implement site-list recording in `crawler/evals/recall/dump.py` with `crawler/discover.py`: operator queries (3 per domain: Brave `site:` and `ext:pdf`, Tavily domain filter), sitemaps and Common Crawl per domain, kept only if `looks_relevant`, never shortened, `total_listed` recorded, exit 7 when the Common Crawl count exceeds the limit; update E1 to report all methods (FR-003b, FR-004a)
- [X] T031 [US1] **Maintainer step**: approve the budget and run the first live `crawler eval dump --only search` and `--only sites`, then `crawler eval label` to confirm all suggested labels (spec Clarifications: all hits reviewed). Commit recordings and labels

**Checkpoint**: E1 reports offline from committed recordings.

---

## Phase 5: User Story 2 - Measure browse yield on hub pages (Priority: P2)

**Goal**: E2 replays recorded hubs through link harvesting and reports recall, precision and hops.

**Independent Test**: `crawler eval e2` offline prints recall, precision, hops and `blocked` hubs per hub and overall.

### Tests for User Story 2

- [ ] T032 [P] [US2] Write `tests/crawler/test_harvest.py`: every exam link returned with no per-page limit, document-extension links kept without exam terms, HTML links kept only with exam terms in anchor or path, relevance rule shared with E1, depth and `merge_found` smallest-depth rule, answer/paper link pairing
  - Note (2026-12-15): the `merge_found` smallest-depth test belongs with T054 (US4), where `merge_found` is built. Pairing is open: the spec says a paper and its key are "linked to each other" but defines no matching rule or field; awaiting the maintainer's choice.
- [X] T033 [P] [US2] Write `tests/crawler/test_recall_e2.py`: recall/precision against `expected.yaml`, hop counts (landing page → paper page at hop 1), blocked hub listed and excluded from recall, never silently skipped

### Implementation for User Story 2

- [X] T034 [US2] Implement `harvest(links, lexicon, base_url)` in `crawler/harvest.py` (no per-page limit; documents always kept) as a pure function; do not wire it into the crawler yet (that is T058) (FR-014)
- [X] T035 [US2] Implement hub selection (up to 5 per exam by best rank from confirmed `hub` labels, plus the two College Board anchor pages, blocked hubs kept) and `crawler eval hubs` (lists missing recordings, exports and imports `expected.yaml` with `--export` and `--import`, saved under the dumps lock) in `crawler/evals/recall/label.py` and `crawler/cli.py` (FR-005a)
- [X] T036 [US2] Implement `dump --only hubs` in `crawler/evals/recall/dump.py`: record links, anchor text, status codes, robots outcomes and verdicts of hub files; never writes `expected.yaml` (FR-005)
  - Note: records links, anchor text, status, outcome, children and robots outcomes. The verdicts of the files on hub pages are recorded by `dump --only verdicts` (T047), which covers every URL a replay can reach, so a hub dump makes no classifier call. `--only hubs` is a separate step after labelling; a plain dump does not run it. Every same-site hop-1 page of a hub is read (no per-hub cap; a first 25-page cap left 300 pages out and was removed, 2026-12-15). Different hosts run in parallel, one page at a time per host.
- [X] T037 [US2] Implement the E2 metrics in `crawler/evals/recall/e2.py` (FR-006): replay hubs through `harvest`, score against `expected.yaml`, count hops, report blocked hubs; wire `crawler eval e2`
- [ ] T038 [US2] **Maintainer step**: run `crawler eval hubs`, then `crawler eval dump --only hubs`, then fill in each hub's expected files (College Board paper page: its 54 PDFs); commit

**Checkpoint**: E2 measures harvesting and the hop on today's recordings.

---

## Phase 6: User Story 3 - End-to-end baseline and merge gate (Priority: P3)

**Goal**: E3 replays one run from `sat past papers` offline with a scripted policy, observability counts exist, and `baseline.json` gates later changes.

**Independent Test**: `crawler eval e3` offline prints found, passed, keys located, cost, time and bytes per passed source; `crawler eval report` prints each metric's baseline, current and delta and exits 8 on regression.

### Tests for User Story 3

- [ ] T039 [P] [US3] Write `tests/crawler/test_recall_e3_replay.py` (CI gate): runs replay against `baseline.json`, fails on regression, counts `unrecorded` (never passed/failed), reports stand-in mismatches, deterministic (virtual clock, sorted inputs)
- [ ] T040 [P] [US3] Extend `tests/crawler/test_graph.py` and `tests/crawler/test_search.py` for FR-012/FR-013: per-search hit counts and the `stages` block in `summary.json`

### Implementation for User Story 3

- [ ] T041 [US3] Implement stand-ins in `crawler/evals/recall/standins.py`: synthetic file from a recorded verdict's saved metadata (size, page count, hash, verdict) run through the validator; mismatches reported (FR-008b)
- [ ] T042 [US3] Implement `RecallAgent` in `crawler/evals/recall/e3.py`: scripted policy reading the graph's tool list and picking matching steps (5-tool surface today: search once, `probe_url` then `sample_content` per URL, propose question sources only, never a standalone key), reusing `run_replay` from `crawler/evals/replay.py` (research R11, FR-008d) (FR-007)
- [ ] T043 [US3] Implement E3 fixtures generation from recordings and replay metrics in `crawler/evals/recall/e3.py` (FR-007, FR-008a, FR-008c): found, passed, keys located, cost, wall-clock and bytes per passed source, `unrecorded` count
- [ ] T044 [US3] Implement E3 online assessment (`--online [--runs N]`, live model over recorded web, bootstrap 95% CI over repeated runs) and `--live` (a real `crawler run` with `sat past papers` on `configs/simple_run.yaml`), both with budget approval and isolated (FR-008e). Per research R12: the live model over the recorded web, `--runs` default 3; recorded replies were rejected
- [ ] T045 [US3] Implement `crawler/evals/recall/report.py`: runs E1–E3 replay and E0 offline when the blob store exists, prints baseline vs current vs delta per metric, exits 8 on regression, `--write-baseline` only when nothing regressed and `labels_complete` is true (FR-011, research R13)
- [ ] T046 [US3] Observability: record each search's hit count in the trace span and `RunState.search_log`, and add the `searches` and `stages` blocks (`hits`, `candidates`, `harvested_files`, `hubs_queued`, `hop_limit`, `checked`, `fetches`, `proposals`, `passed`, `keys_located`) to `summary.json` in `crawler/search.py`, `crawler/runstate.py`, `crawler/graph.py`, `crawler/report.py` (FR-012, FR-013, SC-003). Behaviour unchanged, so the baseline stays valid
- [ ] T047 [US3] **Maintainer step**: run `crawler eval dump --only verdicts` so every URL E3 replay can reach gets a recorded verdict (a baseline replay has no `unrecorded`), confirm labels for any URLs new since T031, commit
- [ ] T048 [US3] Record the tool surface (`tools: baseline`, the 5 tools of today) in `crawler/evals/recall/e3.py` and in `baseline.json`, so later deltas compare like with like (plan, "Tool surface by phase"). Spec 003's documents need no change yet, since no tool changes before Phase 7
- [ ] T049 [US3] Run E1, E2 and E3 replay and E0 offline; review the numbers and the provisional thresholds (SC-004, SC-004a, SC-004b, SC-005, SC-006) with the maintainer; revise thresholds only from measured values and say so in the baseline notes
- [ ] T050 [US3] Confirm the existing `crawler` CI job runs the E1–E3 replay tests and `report --baseline` (no new job), with E1–E2 replay under 5 s and E3 under 60 s (plan, Performance Goals)
- [ ] T051 [US3] Write and commit `crawler/evals/dumps/baseline.json` with `crawler eval report --write-baseline` (E0 counts, E1–E3 replay, directions, `recordings_version`). **This is the merge gate for US4 (SC-001, FR-010)**

**Checkpoint**: Baseline committed. Evals first is satisfied.

---

## Phase 7: User Story 4 - Raise recall where the evals point (Priority: P4)

**Goal**: Change the crawler only at the stages the evals show losing sources. Each step is its own PR: the change, its prompt and scripted-agent updates, its policy steps, spec 003 document updates, the re-measured baseline and the printed delta. A change ships only with a positive delta on at least one eval and no regression on the others (FR-018).

**Independent Test**: For each step, `crawler eval report` shows a positive delta and exits 0; the acceptance scenarios of US4 hold.

- [ ] T052 [US4] Add `tests/crawler/test_run_budgets.py` pinning the turn, search and cost limits of `configs/simple_run.yaml` and `configs/average_run.yaml` to their current values, and keep it green at every step in this phase (FR-022)

### 7.1 Harvest all links (same 5 tools)

- [ ] T053 [US4] Replace `linked_exam_file` in `crawler/sample.py` with `harvest(page.links, lexicon, base_url)`; add `SampleResult.harvested_files` and `queued_hubs` counts; keep `linked_file_url` as the first `paper` file in `crawler/contracts.py`
- [ ] T054 [US4] Add harvested files and hubs to `SeenUrls` (`SeenUrls.add_links`), lift `MAX_LINKS_PER_PAGE` for them, and queue them with `found_on` and `depth` through `merge_found(url, depth, found_on)` (keeps the smallest depth) in `crawler/runstate.py`
- [ ] T055 [US4] Update `tests/crawler/test_sample.py` and `tests/crawler/test_graph.py`; re-run E2 and E3 replay, print the delta, re-measure and commit the baseline

### 7.2 `check_urls` (5 → 4 tools)

- [ ] T056 [P] [US4] Write `tests/crawler/test_check_urls.py`: exactly one GET per URL (counted via `MockTransport`), batch order, per-URL failures, no retry, a 403 recorded as `blocked` (FR-020), overlapping calls share one task, duplicates collapsed, output of 20 longest summaries parses within 4,000 chars, wave-based batch timeout, retried batch returns stored results
- [ ] T057 [US4] Add `UrlsInput`, `CheckEntry`, `CheckBatch`, `CheckSummary` to `crawler/contracts.py` and `RunState.inflight` (run-wide table of normalised URL → `asyncio.Task`, reserve-and-insert with no `await` between lookup and insert) in `crawler/runstate.py`
- [ ] T058 [US4] Implement async `check_urls` in `crawler/check.py`: gates first (seen-URL rule, cross-run skips unless `refresh`, robots, terms and consent, netsafe, host slot), one streamed GET following redirects, probe checks on the first 64 KB, then continue to the unchanged sample caps (2 MB HTML, 16 MB PDF; PDFs keep their path), release bytes on completion, per-URL timeout covering both stages, batch budget `(per-URL timeout + HOST_SLOT_S) × (max URLs per host + ceil(n / concurrency)) + 5 s`, late URLs returned as `TIMEOUT`, a 403 recorded as `blocked` with no retry (FR-020), `fetches` counted (FR-016, FR-017a, FR-019)
- [ ] T059 [US4] Keep probe and sample checks as functions in `crawler/probe.py` and `crawler/sample.py`; remove the `probe_url` and `sample_content` tools from `crawler/graph.py`; `write_proposal` reads the full results from `RunState` by URL; update the system prompt and the scripted agents
- [ ] T060 [US4] Update the E3 policy for the 4-tool surface (search once; `check_urls` in batches of 20; propose question sources only) and update spec 003's `contracts/tools.md`, `data-model.md` and `spec.md` in the same PR
- [ ] T061 [US4] Point E0's runner in `crawler/evals/recall/e0.py` at `check_urls`, with the same files and cached classifier predictions as the baseline run, so before and after are comparable (FR-004b, research R17)
- [ ] T062 [US4] Re-run **E0** (must not regress), E3 replay (turns and fetches should drop; found and passed must not) and assert SC-007a (one validation download per URL, from the trace); print deltas, re-measure and commit the baseline

### 7.3 One same-site hop

- [ ] T063 [US4] Queue same-site exam-term hubs at depth 1 from depth-0 pages, never expand depth-1 pages, count `hop_limit`, record cross-site links as candidates without following, record blocked hop targets (robots or 403) with no retry; re-apply a stored harvest at depth 0 when a depth-1 URL is later found directly, in `crawler/graph.py` and `crawler/runstate.py` (FR-015)
- [ ] T064 [US4] Add hop tests to `tests/crawler/test_graph.py` (landing page → paper page, depth never above 1, cross-site not followed, blocked target); re-run E2 (hop-1 files) and E3 replay, print the delta against the previous baseline, commit

### 7.4 Site discovery

- [ ] T065 [US4] Add `site: str | None` to `WebSearchInput` (bare hostname validation, empty query allowed with lexicon terms), `SearchHit.source`, `SearchHit.provider` optional, `SearchResult.by_source` in `crawler/contracts.py`
- [ ] T066 [US4] Implement site mode in `crawler/search.py`: 3 operator queries (Brave `site:<d> ext:pdf <terms>` and `site:<d> <terms>`; Tavily with `include_domains`), sitemaps and Common Crawl via `crawler/discover.py`, `(site, query)` duplicate identity in its own set, methods in parallel across hosts, relevance-filtered, de-duplicated by normalised URL, per-method trace span, `CC_MAX_REQUESTS_PER_RUN` enforced, stays on the chosen domain, all requests through the FR-019 gates (FR-017b, FR-017c)
- [ ] T067 [US4] Add `tests/crawler/test_search.py` cases for site mode (fake sitemap, fake CDX, budget accounting, `SKIPPED_KNOWN_QUERY` not applied across domains, plain-mode output unchanged); update the prompt, E3 policy (one site call per official domain among the hits), scripted agents and spec 003 documents; re-run E1 and E3, print the delta, commit the baseline
- [ ] T068 [US4] Add `depth-1 queued`, `harvested` and `site lists used` to the graph's worklist summary (single worklist replacing the two sections) in `crawler/graph.py`

**Checkpoint**: Each recall change is measured. Final assessment follows.

---

## Phase 8: Polish & Cross-Cutting Concerns

- [ ] T069 Extend E0 to the SAT hub files once their sources are approved and acquired by the pipeline; until then report "no E0 coverage" for SAT in the baseline notes (FR-004b)
- [ ] T070 Run the online (`e3 --online --runs N`) and live (`e3 --live`, `e0 --online`) assessments on the final state with approved budgets; report them beside CI replay with the 95% interval (FR-008e, SC-006)
- [ ] T071 Review E1's page-2 gain; propose a second results page only if the gain shows (FR-017, research R8). Do not build it otherwise
- [ ] T072 [P] Confirm or revise the provisional thresholds (SC-004, SC-004a, SC-004b) in `spec.md` from the measured baseline, and note single-run counts in the brief and spec
- [ ] T073 [P] Run `uv run ruff check crawler tests/crawler`, `uv run ruff format --check crawler tests/crawler`, `uv run ty check`, and `uv run pytest tests/crawler` with coverage ≥85%
- [ ] T074 Verify no regression in the existing replay eval, the live eval set and spec 003's safety and idempotency criteria (SC-008)
- [ ] T075 Run the quickstart.md validation end to end
- [ ] T076 [P] Add `TODO.md` item for the deferred LLM/Jev label judge if not already present (spec Assumptions)

---

## Dependencies & Execution Order

### Phase Dependencies

- **Setup (1)** → **Foundational (2)** blocks everything.
- **US1b / E0 (3)** needs Phase 2 only. It runs first because it checks the validator under every later number.
- **US1 / E1 (4)** needs Phase 2. The labels it produces feed US2's hub selection.
- **US2 / E2 (5)** needs US1's confirmed `hub` labels (T031) and `harvest` (T034).
- **US3 / E3 + baseline (6)** needs US1, US1b and US2 recordings. `crawler/discover.py` is built in US1 (T029) because the site-list dump needs it, and is reused unchanged by site discovery (T066).
- **US4 (7)** needs the committed baseline (T051). Its four steps run in order 7.1 → 7.2 → 7.3 → 7.4, each re-measured against the previous baseline.
- **Polish (8)** after all desired stories.

### Within Each Story

- Tests are written first and fail before implementation.
- Models and pure functions before CLI wiring; wiring before maintainer steps.
- Maintainer steps (T018 budget, T031, T038, T047) spend money or need human judgment: stop and ask for approval first.

### Parallel Opportunities

- Phase 1: T002, T003.
- Phase 2: T007, T010 after their implementations; T011 beside T009.
- Phase 3 test T013 beside Phase 4 tests T019–T021 and Phase 5 tests T032–T033 (different files), once Phase 2 is done.
- T022 (`looks_relevant`) and T034 (`harvest`) share `crawler/harvest.py`: do them in order, not in parallel.
- `discover.py` (US1) beside T019–T021 tests (different files).
- US4 steps 7.1–7.4 are sequential: each re-measures against the last baseline and touches `graph.py`.

### Parallel Example: after Phase 2

```bash
# Different files, no shared state:
Task: "Write tests/crawler/test_recall_e0_harness.py"          # T013
Task: "Write tests/crawler/test_recall_suggest.py"             # T019
Task: "Write tests/crawler/test_harvest.py"                    # T032
```

---

## Implementation Strategy

### MVP First (evals before behaviour)

1. Phases 1–2: setup and foundations.
2. Phase 3 (US1b): E0 and its first miss list. **Stop and review**: can the validator be trusted?
3. Phase 4 (US1): dump, labels, E1. **Stop and review**: do the providers return enough?
4. Phase 5 (US2): E2.
5. Phase 6 (US3): E3, observability, baseline. **Stop and validate** the baseline before any crawler change.

### Incremental Delivery

1. Baseline committed (T051).
2. 7.1 harvest → 7.2 `check_urls` → 7.3 hop → 7.4 site discovery, one PR each with its printed delta.
3. Final online and live assessment (Phase 8).

### Notes

- Every reported number comes from an executed eval run. Thresholds are provisional until T049.
- E0's real files stay in the local blob store and are never committed; only counts reach the baseline.
- Do not commit changes to `crawler/` behaviour (Phase 7) in the same PR as the baseline.
- Commit after each task or logical group.
