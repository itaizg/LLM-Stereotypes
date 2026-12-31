# Tasks: Run console (replaces Dagster)

**Input**: `specs/008-run-console/`: [plan.md](plan.md), [spec.md](spec.md), [research.md](research.md), [data-model.md](data-model.md), [contracts/](contracts/), [quickstart.md](quickstart.md)

**Progress, 2026-12-27 (MVP, User Story 1)**: done tasks are marked. Where they differ from the text: the test files are `tests/console/test_console_*.py` and the fakes `console_fakes.py` (test folders are not packages, so file names must be unique); the store had no `queue_position` column and nothing wrote `approvals` until T067 and T069 (2026-12-29). Started but not finished: T006/T007 (`cost:` and `still working:` lines), T022 (the restart recovery and the `fetch` errors outcome are in; the rest is not), T061 (rows for what exists), T063 (checked with a stand-in pipeline and a throwaway database; keyboard-only use only partly), T064 (92% on this work; run again before each pull request).

**Tests**: required (FR-032, FR-035, SC-006, SC-009 to SC-017, constitution III). Write each test task first and see it fail.

## Rules for every task

- Python 3.13, typed. `uv run ruff check`, `ruff format` and `ty check` pass on the files touched. Never run ruff on `.` (it rewrites `.specify/` scripts).
- Tests run offline: no network, keys or real waiting. Only the external process and the clock are faked. Database tests use `PIPELINE_TEST_DSN`.
- Files stay under 800 lines (200–400 preferred), functions under 50, nesting at most 4. SQL is parameterized.
- Never touch the iCloud conflict copies (`name 2.py` and similar).
- Never send a live model request. The maintainer runs every paid step.
- `orchestration/` imports neither `pipeline` nor `crawler`; it runs them as commands.

## Format: `[ID] [P?] [Story] Description`

`[P]` means the task touches different files from its neighbours and waits on none of them. `[US1]` to `[US6]` are the user stories in spec.md.

## Phase 1: Setup

- [X] T001 Create `orchestration/__init__.py`, `orchestration/console/__init__.py` and `tests/console/conftest.py`; in `pyproject.toml` add `orchestration*` to `[tool.setuptools.packages.find] include` and `"."` to pytest `pythonpath`; run `uv lock --check`. Done when `uv run --extra dev python -c "import orchestration.console"` works from the repository root.
- [X] T002 In `.github/workflows/ci.yml` add `tests/console` to the `dagster` job's pytest and `ty check` steps, and `--ignore=tests/console` to the `test` job (research R15). Job names do not change, so no gate changes.
- [X] T003 [P] Create `tests/console/fakes.py`: a fake clock (wall and monotonic, advanced by hand), a fake launcher that scripts output lines and exit codes per command, and a stand-in script `tests/console/stand_in.py` (prints lines at intervals, exits with a chosen code, can start a child, can ignore `SIGTERM`). The launcher shim is `orchestration/console/launch.py`.

## Phase 2: Foundational (blocks the console stories; T004–T005 are also useful alone)

- [X] T004 [P] Write failing tests in `tests/pipeline/test_ledger_tail.py` for research R6: append after a torn line; torn line that is a complete event without its newline; tear inside a multi-byte character (today `UnicodeDecodeError`); no complete line lost; intact ledger left byte for byte.
- [X] T005 Fix both faults (FR-037): new `pipeline/ledger_tail.py` with the byte-level read and repair, called by `read_ledger` and `append_events` in `pipeline/manifests.py` (that file is already over 800 lines, so add no logic to it). Repair runs under the existing write lock and logs a warning. Keep `tests/pipeline/test_ledger_crawler.py` passing.
- [ ] T006 [P] Write failing tests in `tests/console/test_output.py`: secrets masked (a planted value of an env variable named like `*KEY*`, `*TOKEN*`, `*SECRET*`, `*PASSWORD*`, `*DSN*`, and passwords inside URLs); progress, summary, `candidate`, `exams`, `cost:` and `still working:` lines parsed after stripping a log prefix; failure headline rule; all as in `contracts/stage-output.md`. Also mask each header value in `OTEL_EXPORTER_OTLP_HEADERS`, as written, percent-decoded and without its scheme word, with a planted one.
- [ ] T007 [P] Implement `orchestration/console/output.py` to pass T006 (FR-026, FR-027, FR-028). Port `summary_line`, `listed_ids`, `pending_ids` and the URL-password pattern from `orchestration/exam_dagster/stage.py`.
- [X] T008 Amend `.specify/memory/constitution.md` Principle V and `tests/test_store_boundary.py` so that `orchestration/console/store.py` may use SQLite and nothing else may (plan, Complexity Tracking). Blocked until the maintainer approves the wording and version.
- [X] T009 [P] Write failing tests in `tests/console/test_store.py`: every table and state in `data-model.md`; rows survive reopening; folder mode 0700; `RUN_CONSOLE_HOME` override; a hostile string (quotes, `;--`, markup) is stored and read back unchanged. Also: `request_id` unique; conditional state updates, where the second of two writers changes nothing; the authorizer refuses `DROP`, `DELETE`, `ATTACH` and `PRAGMA` writes.
- [X] T010 [P] Implement `orchestration/console/store.py`: SQLite in WAL mode at `~/Library/Application Support/llm-stereotypes-console/history.db`, one connection per operation, tables `runs`, `steps`, `attempts`, `approvals`, log paths per attempt (FR-009, FR-014, research R3).
- [X] T011 [P] Write failing tests in `tests/console/test_process.py` with real `stand_in.py` processes: both streams reach the log file with time and `out`/`err`; invalid bytes and a 64 KB+ line do not stop it; stop sends `SIGTERM` to the group, then `SIGKILL` after the grace (grace injectable); the step lock stays held while the child lives after its parent process is killed. Also: the process id is in `step.lock` before the command runs, also when the parent is killed right after the start; a failed log write is reported to the caller.
- [X] T012 Implement `orchestration/console/process.py`: launcher and clock protocols; `Popen` with `start_new_session=True`, two reader threads, mask then write then flush, `PYTHONUNBUFFERED=1`, `step.lock` passed with `pass_fds`, group stop with 10 s grace (FR-004, FR-012, FR-019, research R1, R2, R5). Start each command through `orchestration/console/launch.py` (research R1) and report log write failures to the engine.

**Checkpoint**: the ledger survives a torn write; the console can record and run a process.

## Phase 3: User Story 1 - Start a run and watch it live (P1) 🎯 MVP

**Goal**: choose exams on a local page, start catalog, acquisition or fetch-only runs, watch them, queue more.

**Independent test**: with a stand-in pipeline printing a line per second, start a two-exam run from the page; check step order, live lines and final state.

- [X] T013 [P] [US1] Write failing tests in `tests/console/test_parity.py`: for the 6 exams in `tests/fixtures/orchestration_acquisition_argv.json` one catalog run plus one acquisition issue exactly those 19 commands, in per-exam order; fetch only issues just the `fetch` commands (SC-002, FR-032). The console's `exams` lookup is not a step, as in the fixture, so it is not counted.
- [X] T014 [P] [US1] Write failing tests in `tests/console/test_engine.py`: one step at a time; queue order; remove a queued run; unknown exam refused with 0 commands; a failed exam step marks that exam's later steps `not_run` and others continue; `candidates` pending ids saved as a notice; queue paused after restart; a queued run whose exam left the catalog fails and the next starts (SC-017). Also: cancel racing dispatch starts 0 commands when cancel wins; a history or log write failure stops the running stage.
- [X] T015 [P] [US1] Implement `orchestration/console/kinds.py` (run kind → ordered steps and argument lists using `sys.executable -m pipeline`; read exams with the `exams` command on each start) and `orchestration/console/policy.py` (step states → run state by FR-010 precedence) (FR-002, FR-003, FR-006, FR-007, FR-010).
- [X] T016 [US1] Implement `orchestration/console/engine.py`: one engine thread, saved queue, recheck before start, save every change, pause the queue on restart or on a history or log write error (FR-005, FR-008, FR-046, FR-047, edge case "disk full").
- [X] T017 [P] [US1] Write failing tests in `tests/console/test_server.py` against a real server on port 0: wrong `Host` 403; `POST` without token 403, wrong content type 415, over 64 KB 413; no refused request starts a command or changes history; unknown exam 422; errors carry no stack trace; security headers present (SC-009); a line printed by `stand_in.py` is returned by the log request within 1 s, which with the page's 1 s polling meets SC-003. Also: every answer forbids framing; a repeated `request_id` creates one run.
- [X] T018 [US1] Implement `orchestration/console/server.py` per `contracts/http-api.md`: `GET /`, `/api/state`, `/api/options`, `/api/runs/ID`, `/api/attempts/ID/log`; `POST /api/runs`, `/api/runs/ID/cancel` (queued runs only for now), `/api/queue/continue`. Follow the safety pattern in `crawler/evals/recall/label_web.py` (FR-024, FR-025).
- [X] T019 [US1] Create `orchestration/console/page.html`: start form (kind, exams, catalog error shown with only validation enabled), active run with steps and live log polled every second by byte offset, queue with remove and continue, candidate notices; `textContent` only; CSP nonce; labelled controls, visible focus, states in words, `aria-live` for state changes (FR-001, FR-008, FR-028, FR-046, SC-003). Redesigned 2026-12-28: one row per exam with its steps as a pipeline, a timeline of the attempts, and a details panel with the result, the candidate ids and the log of the chosen step.
- [X] T020 [US1] Implement `orchestration/console/__main__.py`: `console.lock` (second console refused), port 8780 (in use → message and exit), check `step.lock` for an orphan and refuse to start stages while held, print the address, log to stderr (FR-001, FR-012). Add tests for both refusals in `tests/console/test_main.py`.

**Checkpoint**: acquisition from the page works end to end with the real pipeline (quickstart checks 1, 2 and 5).

## Phase 4: User Story 2 - Look back at past runs (P1)

**Goal**: browse history and open any run, after restarts too.

**Independent test**: finish one good and one failed run, restart, and compare steps, attempts, times and logs.

- [ ] T021 [P] [US2] Write failing tests in `tests/console/test_history.py`: newest first, 50 per page; full attempt detail; headline beside a failed step; `fetch` with `errors>0` is `succeeded with errors` with the count and `refused` alone is not (SC-008); **Run again** creates a linked fetch-only run for every exam whose `fetch` had errors; on start, `running` rows become `interrupted` with their lines kept and 0 rows lost (SC-007).
- [ ] T022 [US2] In `orchestration/console/engine.py` and `policy.py`: outcome from the `fetch` summary, and startup recovery marking active runs `interrupted` with attempts `console_lost` (FR-011, FR-013).
- [ ] T023 [US2] In `orchestration/console/server.py` add `GET /api/runs?before=ID`, `GET /api/attempts/ID/log/full`, `POST /api/runs/ID/again` (FR-013).
- [ ] T024 [US2] In `orchestration/console/page.html` add the history list, run detail with attempts and summary lines, error headline, latest-part log view with a full-log link, and **Run again** (FR-009, FR-013).

**Checkpoint**: history survives a restart.

## Phase 5: User Story 3 - Recover from failures (P2)

**Goal**: automatic retries, timeout, cancel, resume, clean stop.

**Independent test**: a stand-in pipeline with chosen exit codes and a controlled clock shows each outcome.

- [ ] T025 [P] [US3] Write failing tests in `tests/console/test_recovery.py`: exit 1 and 4 retried twice, 3 minutes apart; 2, 3 and others not retried; 6 h timeout counts as exit 1; cancel during a step and during a retry wait; resume skips succeeded steps and gives fresh retries; resume refused for a removed exam; retry due during sleep starts on waking (SC-006). Also resume resets `not_run` steps, so a retried `discover` is followed by `candidates` and `fetch`.
- [ ] T026 [P] [US3] Write failing process-level tests in `tests/console/test_shutdown.py`: Ctrl-C and `SIGTERM` stop the stage and its child within 15 s, run `interrupted`, attempt not counted; after `kill -9` of the console, nothing starts until the orphan ends; **Stop it** ends it (SC-007, SC-013).
- [ ] T027 [US3] In `orchestration/console/engine.py`, `policy.py` and `process.py`: retry table, wall-clock `retry_at`, monotonic timeouts, cancel, resume rules from `data-model.md` (FR-015, FR-016, FR-017, FR-018).
- [X] T028 [US3] In `orchestration/console/__main__.py` handle `SIGINT` and `SIGTERM` as a normal stop (FR-036).
- [ ] T029 [US3] In `orchestration/console/server.py` add cancel of the active run, `POST /api/runs/ID/resume` and `POST /api/orphan/stop` (check the lock again before signalling); refuse resume and continue while an orphan lives.
- [ ] T030 [US3] In `orchestration/console/page.html` add cancel, resume, attempt number with next retry time, orphan notice with **Stop it**, and paused-queue reason.
- [ ] T031 [US3] Add `tests/pipeline/test_kill_resume.py`: stop `discover` and `fetch` before a request, before an item is recorded and after it, then run again; final ledger and database equal an uninterrupted run, also after a torn ledger line (FR-037, SC-013). Fix any stage that fails.

**Checkpoint**: parity with what Dagster does today, plus cancel and resume.

## Phase 6: User Story 4 - Tell a slow stage from a stuck one (P2)

**Goal**: `discover` and `fetch` report progress, in a terminal and on the page.

**Independent test**: run each against the offline test site; one line per item with outcome and count.

- [ ] T032 [P] [US4] Write failing tests in `tests/pipeline/test_progress.py`: line format in `contracts/stage-output.md`; every item (fetched, skipped, refused, error) has a line; a thread heartbeat fires during a blocking call, with the interval injected (SC-004); retries and waits logged; no URL or page text in any line; summary lines and exit codes unchanged (FR-022, FR-027).
- [ ] T033 [US4] Create `pipeline/progress.py` by moving `Progress` from `crawler/evals/recall/progress.py`, with the logger passed in and a thread heartbeat; make the crawler module use it. `tests/crawler/test_recall_progress.py` passes (research R7).
- [ ] T034 [US4] Add start, per-item, failure and final lines to `discover` (items are index pages, outcome gives new links) and `fetch` (items are sources) in `pipeline/acquire.py`, wire the log to stderr in `pipeline/__main__.py`, and log retries and waits in `Fetcher` in `pipeline/web.py` (FR-020, FR-021). Also write the same lines to a log file under `<data folder>/logs/`.
- [ ] T035 [US4] Show `n of N` for the current step and a "possibly stuck" flag after 60 s of silence in `orchestration/console/server.py` and `page.html`, never showing done above total; test in `tests/console/test_progress_view.py` (FR-023, SC-005).

**Checkpoint**: quickstart check 7.

## Phase 7: User Story 5 - Paid runs within a cost allowance (P2)

**Goal**: run the agent and judges from the page, never above the approved amount.

**Independent test**: stand-in agent and judge commands with set costs; start below, at and above the allowance.

**Before starting**: check which judge commits on `feat/crawler-search-recall` are already on `main`.

### Bucket (FR-044)

- [X] T036 [P] [US5] Write failing tests in `tests/pipeline/test_bucket.py` for `data check` and `data push --run DIR` with a local stand-in store: exit codes in `contracts/paid-commands.md`, content mismatch caught, folder outside `--results` refused, a custom `--results` accepted, repeat harmless. Logging as in `contracts/paid-commands.md`, checked with `caplog`.
- [X] T037 [US5] Implement both in `pipeline/bucket.py` and `pipeline/__main__.py`, comparing SHA-256 after reading back.

### Agent (FR-039, FR-041, FR-043)

- [ ] T038 [P] [US5] Write failing tests in `tests/crawler/test_console_approval.py`: `--plan-json` needs no keys and writes nothing; missing flag 2; changed fingerprint or `max_cost_usd` above the approval 3; the plan lists the classifier and the fallback with prices; terminal approval unchanged; a standing approval given before the fallback was named no longer matches (FR-048).
- [ ] T039 [US5] Implement the plan and console approval in a new `crawler/console_plan.py` (fingerprint built on `pricing_fingerprint` in `crawler/approval.py`) and wire the flags in `crawler/cli.py` (716 lines, so keep logic out of it); print `cost:` after each paid request.
- [ ] T040 [P] [US5] Write failing tests in `tests/crawler/test_model_call.py`, `test_graph.py` and `test_sample.py` for the agent and the classifier (research R9): both clients built with `max_retries` 0; which errors are retried, the 5 s and 20 s waits, `Retry-After` up to 60 s; a timeout charged at the full reservation, an HTTP error at 0; each attempt reserved on its own; a fallback answer charged per attempt from `usage.iterations`; an unplanned model charged at the full reservation; no `fallbacks` sent when none is set; the cap never passed (FR-041, FR-048, SC-015).
- [ ] T041 [US5] Create `crawler/model_call.py` and use it in `Crawler.agent` (`crawler/graph.py`) and `_classify` (`crawler/sample.py`); set `max_retries` to 0 in `crawler/graph.py` and `crawler/classify.py`; add the optional priced `fallback` to `ModelSpec` in `crawler/config.py`, default `claude-opus-5` (check its price again on the official page), send it by name, and include it in `pricing` (`crawler/approval.py`), `describe` (`crawler/cli.py`), the trace and `fallback_steps` in `summary.json`.
- [ ] T042 [P] [US5] Write failing tests in `tests/crawler/test_run_progress.py`: `crawler run` logs its plan at start, one line per model turn with `n of N`, and a line at least every 30 s during a slow model call (interval injected); no secret or page text in any line (FR-021, FR-027, SC-004, constitution logging rule). The same lines also go to `run.log` in the run folder.
- [ ] T043 [US5] Wire `pipeline/progress.py` with its thread heartbeat into `crawler/graph.py` and `crawler/cli.py` (needs T033).

### Judges (FR-039, FR-041)

- [X] T044 [P] [US5] Write failing tests in `tests/crawler/test_judge_budget.py`: estimate as in research R10, including room to start; a run approved by hand with 1, 2 or 4 requests left finishes when each costs no more than estimated; resume counts only unanswered items; no model switch during a run (FR-048); reservation shared by both classifiers; charge is the larger of `completion_tokens` and `total_tokens − prompt_tokens`; full reservation on timeout; unknown price refuses the run; `prices.yaml` rejects unknown fields, negatives and duplicates. Also: two classifiers reserving together never pass the amount; a reservation record is written before each request, and an open one, with or without a saved answer, counts in full on resume.
- [X] T045 [US5] Create `crawler/evals/recall/judge/budget.py` and `prices.yaml` (research R10). Fill prices only from the providers' official pages, with `source` and `checked`; the maintainer confirms them. If a price cannot be read, leave the entry out.
- [X] T046 [US5] In `crawler/evals/recall/judge/classify.py` send `max_completion_tokens: 32768`, read `total_tokens`, and reserve and settle each request (that file is over 800 lines, so put new logic in `budget.py`).
- [X] T047 [US5] In `crawler/evals/recall/judge/cli.py` and `crawler/evals/recall/cli.py` add `--plan-json`, `--approval console`, `--approved-usd`, `--approved-plan`, `--approved-by`, `--run-id`, exit 6 at the amount, `cost:` lines, actual cost in the report files, and `SIGTERM` handled like Ctrl-C; extend `tests/crawler/test_judge_cli.py`.

- [X] T065 [P] [US5] Write failing tests in `tests/crawler/test_judge_console.py`: `--trial` scores 10 items of each label with no stability pass, reads only their pages, writes to a `trial_` folder, never reads as passed, and leaves `judge review` unchanged (FR-049, research R16).
- [X] T066 [US5] Add `--trial` and the `judge models` command in `crawler/evals/recall/judge/cli.py` and `crawler/evals/recall/cli.py`.

### Console, judge runs (slice of 2026-12-29)

- [X] T067 [US5] Tests, then code, in `tests/console/test_console_stop.py`, `orchestration/console/engine.py`, `policy.py` and `store.py`: cancel the active run (the judges' part of T025, T027, T029), a time limit per step, `queue_position` with an upgrade of an existing history, and a step that is sent back to `waiting` (FR-016, FR-017).
- [X] T068 [P] [US5] Write failing tests in `tests/console/test_console_paid.py`: everything T048 lists that concerns the judges, and the test run.
- [X] T069 [US5] Implement `orchestration/console/paid.py` for the judges (plans, approval rule, recheck before the start, cost records, run id, resume), and add the judges' steps to `kinds.py`, `engine.py` and `policy.py` (FR-016, FR-018, FR-038 to FR-042, FR-044, FR-045, FR-047, FR-049).
- [X] T070 [US5] In `orchestration/console/server.py` add `GET /api/judge`, `POST /api/plan`, paid fields on `/api/runs`, resume of a judge run, cancel of the active run and `GET /reports/ID`; in `page.html` the judges' form, plan, approval, cost, **Stop**, **Resume** and report link. Rows in `docs/security.md`.

### Console, agent runs

T048 to T051 now cover only what the agent adds: the judges' part is T067 to T070.

- [ ] T048 [P] [US5] Write failing tests in `tests/console/test_console_agent.py`: below, equal, above and unknown cost; $10 default not carried over; empty, negative or non-numeric allowance refused, $0 always asks; nothing saved or started before approval; approval lapses on changed fingerprint, cost rise or 30 days; never retried; time limits of 3 h, 6 h, 2 min (check) and 30 min (copy); `bucket_check` failure spends nothing; copy runs after a failure or timeout but not after a cancel, and then the page shows the upload command; only the copy repeats; `--results` follows `CRAWLER_RESULTS_DIR` for the agent and stays `results/crawler` for the judges; agent exit 6 and 5, judge missed target and exit 6; stopped agent offers a new run (SC-014, SC-015, SC-016). Also: approval of a shown cost that has since risen is refused with the new plan; a killed run records spent plus reserved as an upper bound; resuming a failed judge run repeats `bucket_check`, `judges` and `copy`.
- [ ] T049 [US5] Implement `orchestration/console/paid.py` (plans, approval rule, cost records) and add the paid step lists to `kinds.py`, `engine.py` and `policy.py`, including the judges' run id, resume with a new plan, and the results root passed to the copy (FR-016, FR-038 to FR-042, FR-044, FR-045, FR-047).
- [ ] T050 [US5] In `orchestration/console/server.py` add `POST /api/plan`, paid fields on `/api/runs` and resume, agent configurations and last judge models in `/api/options`, and `GET /reports/ID` (fixed file name, scripts and outside requests blocked).
- [ ] T051 [US5] In `orchestration/console/page.html` add the paid start form (allowance, expected cost, models with the agent's fallback, prices, limits, search-cost note, approve), costs on the run page, report link, busy-elsewhere and missed-target states.

### Trace links (FR-050, added 2026-12-31)

- [ ] T071 [P] [US5] Write failing tests in `tests/crawler/test_trace_links.py`: the Langfuse and LangSmith addresses, the service picked from the endpoint, one lookup with only the export's key, and a reason for every case without a link.
- [ ] T072 [US5] Move the links out of `crawler/tracing.py` into `crawler/trace_links.py` and add LangSmith; use them in `crawler/logs.py`, `crawler/tracing.py` and `crawler/report.py`; print the `trace:` line and look a missing link up again after the export.
- [ ] T073 [P] [US5] Write failing tests in `tests/console/test_console_agent.py`: the link is saved while the run goes on, the reason when there is none, and an address that is not plain `http` or `https`, or holds a password, is never shown.
- [ ] T074 [US5] Read the `trace:` line in `orchestration/console/output.py`, save it with the step, and show it on the run page.
- [ ] T075 [US5] Rows in `docs/security.md`; both services in `README.md`.

**Checkpoint**: all paid paths pass with stand-ins and $0 spent.

## Phase 8: User Story 6 - Remove Dagster (P3)

**Goal**: one way to run the pipeline, with no Dagster left.

**Independent test**: clean checkout, install every extra, search, start the database, apply the schema, run all checks.

### Real runs first (FR-029; the maintainer starts and pays)

- [ ] T052 [US6] Maintainer runs the three real runs in `quickstart.md` (all 6 exams; agent with `configs/simple_run.yaml`; one judge benchmark) and then `data push --only exams`; record ids, states, counts, expected and actual cost, failures and `confirmed` counts in `specs/008-run-console/evidence.md` (SC-011). First compare the judges' `total_tokens` with the provider's usage page (research R9, R10).

### Removal (its own pull request, after T052)

- [ ] T053 [US6] Amend `.specify/memory/constitution.md` from the version then on `main` (1.7.0 today, plus the store amendment) with a MAJOR bump: the `dagster` gate becomes `console`; update the dependency section (FR-033).
- [ ] T054 [US6] Add `orchestration/db.sh` (compose up with wait, then `python -m pipeline migrate` with the owner login from `orchestration/.env`, password through `PGPASSWORD`, never printed); reduce `orchestration/docker-compose.yaml` to Postgres only, keeping its path and the `pgdata` volume; drop the Dagster role and database from `orchestration/postgres-init/10-pipeline-db.sh` for new volumes; edit `orchestration/.env.example` (FR-031).
- [ ] T055 [US6] Delete tracked Dagster files: `orchestration/exam_dagster/`, `orchestration/docker/`, `orchestration/Dockerfile`, `orchestration/dev.sh`, `orchestration/dagster_home/dagster.yaml`, `.dockerignore`, `tests/dagster/`. Keep local `dagster_home` history. List untracked files in those folders first and ask before deleting any (FR-030, FR-034).
- [ ] T056 [US6] Remove the `orchestration` extra and `orchestration` ty path from `pyproject.toml`, run `uv lock`, update `.pre-commit-config.yaml`, and in `.gitignore` keep only the line for `orchestration/dagster_home/` (FR-030).
- [ ] T057 [US6] Add `tests/console/test_smoke.py` (real console process, stand-in pipeline, one run over HTTP), then in `.github/workflows/ci.yml` replace the `dagster` job with `console` (pytest, ty, compose check) and fix `needs:` in `coverage` (FR-033).
- [ ] T058 [US6] Rewrite the Dagster tests in `tests/pipeline/test_guard.py` (harness, pipeline and crawler never import `orchestration`; no Dagster package declared), and update `tests/pipeline/test_equivalence.py` and `tests/crawler/crawler_fakes.py` wording (FR-030).
- [ ] T059 [P] [US6] Update `README.md`, `CLAUDE.md`, `TODO.md` and `docs/security.md` to describe the console and `db.sh`, with no Dagster mentions; leave `specs/`, `legacy/`, the constitution changelog and `docs/briefs/` as they are (FR-030, SC-012).

**Checkpoint**: the "After removing Dagster" table in `quickstart.md` passes.

## Phase 9: Polish

- [ ] T060 [P] Add `tests/console/test_secrets.py`: plant a secret in the environment and in stage output, run through success, failure and a paid run, and find it 0 times in the database, logs, API answers and page (SC-010).
- [ ] T061 [P] Add to `docs/security.md` a row for each path in the plan's two-controls table, each naming its hostile-input test, and write any test still missing.
- [X] T062 [P] Document the console start command and its history folder in `README.md` (FR-001, SC-001).
- [ ] T063 Run all free checks in `quickstart.md` by hand in the browser, including keyboard-only use, and note results in the pull request.
- [ ] T064 Run `PIPELINE_TEST_DSN=… uv run --all-extras pytest --cov` and keep coverage at 85% or more across `tests/` (FR-035).

## Dependencies

```text
Setup ─► Foundational ─► US1 ─► US2 ─► US3 ─┐
   T004–T005 (ledger)  ─► US4 (stage lines) ├─► US5 ─► T052 ─► removal (T053–T059)
   T036–T037 (bucket)  ─────────────────────┘
```

- US2 and US3 change the same files as US1, so they follow it in order.
- T032–T034 need no other phase; T035 needs US1.
- T036–T047 (commands) need no console, and T043 needs T033. T065 and T066 follow T047. T067 needs US1; T068–T070 need T037, T047, T066 and T067. T048–T051 need T069 and US1–US3.

## Delivery: five pull requests

| PR | Tasks | Delivers |
|---|---|---|
| 1. Safer, visible stages | T004, T005, T031–T034, T036, T037 | Ledger fix, kill-and-resume proof, progress lines, bucket commands |
| 2. Console for free runs (MVP) | T001–T003, T006–T030, T035, T060–T063 | Stories 1 to 4 |
| 3a. Judge runs | T036, T037, T044–T047, T065–T070 | Story 5 for the judges |
| 3b. Agent runs | T033, T038–T043, T048–T051, T071–T075, extending T060 | Story 5 for the agent |
| 4. Real runs | T052 | Evidence |
| 5. Remove Dagster | T053–T059, T064 again | Story 6 |

Run T064 and the CI checks before every pull request.

## Parallel work

- Foundational: the test-and-code pairs for the ledger, `output.py`, `store.py` and `process.py` are independent.
- US1: T013, T014 and T017 (tests) together; T015 beside them.
- US4: T032–T034 can run while the console is being built.
- US5: the bucket (T036–T037), agent (T038–T043) and judge (T044–T047, T065–T066) groups are independent of each other.

## Implementation strategy

1. **First**: PR 1. It fixes a fault that can block every pipeline command, and is useful even if the console waits.
2. **MVP**: Setup, Foundational and User Story 1; check it with the real pipeline before going on. Dagster stays in place.
3. Add stories 2, 3 and 4, then paid runs, each behind its own tests.
4. Remove Dagster only after the recorded real runs.
