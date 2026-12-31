# Implementation Plan: Run console (replaces Dagster)

**Branch**: `008-run-console` | **Date**: 2026-12-27 | **Spec**: [spec.md](spec.md)

**Input**: Feature specification from `specs/008-run-console/spec.md`

## Summary

Build a small local web console in `orchestration/console/` that runs the pipeline stages, the crawler agent and the judges as subprocesses. One engine thread runs one step at a time from a saved queue. SQLite holds the history, plain files hold the logs, and one HTML page asks for updates every second. It uses only the standard library.

The commands themselves need changes: `discover` and `fetch` report progress, the ledger repairs a torn last line, and the agent and judges accept an approved amount and never exceed it. After recorded real runs, Dagster is removed in its own pull request.

Decisions and evidence are in [research.md](research.md).

## Technical Context

**Language/Version**: Python 3.13; plain HTML, CSS and JavaScript for the page, with no build step

**Primary Dependencies**: none added. Console: `http.server`, `sqlite3`, `subprocess`, `threading`, `fcntl`. The commands keep their current extras. The removal drops three Dagster packages and everything they pull in.

**Storage**: SQLite and one log file per attempt, in `~/Library/Application Support/llm-stereotypes-console/` (R3). The pipeline's Postgres and ledger are unchanged.

**Testing**: pytest. A fake launcher and fake clock for policy tests; a real stand-in script for process tests. No network, no keys, no real waiting for retries or timeouts.

**Target Platform**: the maintainer's Mac and a current desktop browser; CI on Linux

**Project Type**: local web application plus changes to three command lines

**Performance Goals**: a new line on the page within 2 s; a silent step flagged within 5 s of passing 60 s; a stop within 15 s

**Constraints**: loopback only; one step at a time; secrets masked before they are written; `harness/`, `pipeline/` and `crawler/` never import `orchestration/`, and `orchestration/` never imports `crawler/`; files at most 800 lines, 200–400 preferred

**Scale/Scope**: one user, five run kinds, 6 exams, a few runs a day, logs up to tens of MB

No open "NEEDS CLARIFICATION" items. Two facts can be confirmed only by a paid run: how Gemini's endpoint counts thinking tokens (R9), and whether the judge estimate is close (R10).

## Constitution Check

*Redone against version 1.7.0, the version on `main`, on 2026-12-27. No code exists yet, so a rule that only code can prove is "Not checked", with what will prove it. The 1.7.0 tests named here are on `main`; this branch starts before them.*

| Rule | Status | Evidence, or what will prove it |
|---|---|---|
| I. Typed code | Not checked | `ty check`, including `orchestration/` (T002) |
| II. ruff only | Pass | No tool added (Technical Context) |
| III. Tests | Not checked | Test-first tasks in `tasks.md`; coverage run |
| IV. KISS, YAGNI, DRY | Pass | R2, R3: no framework or plug-ins; R7 moves `Progress` instead of copying it |
| V. Single responsibility | Not checked | One job per module (Source Code below); review |
| V. Open/closed, Liskov | Not checked | The fake and real launcher pass the same engine tests |
| V. Interface segregation | Not checked | Launcher and clock protocols; review |
| V. Dependency inversion | Not checked | `engine.py` takes the protocols; review |
| V. Law of Demeter | Not checked | `tests/test_law_of_demeter.py` scans `orchestration/`, `pipeline/`, `crawler/` |
| V. Only `pipeline/store.py` uses the driver | Pass (amended 1.8.0, 2026-12-27) | Each database's own `store.py`; `tests/test_store_boundary.py` allows exactly the two |
| V. Coupling and cohesion | Not checked | Import rules in `tests/pipeline/test_guard.py` |
| V. Convention over configuration | Pass | Fixed history folder, port and file layout (R3, `data-model.md`) |
| Gates and CI | Not checked | PR 5 replaces the `dagster` gate and amends the constitution in the same pull request (FR-033) |
| Security layers | Not checked | The table below; each control gets a hostile-input test and a line in `docs/security.md` |
| Program execution | Not checked | The console builds every argument list; `sys.executable`, no shell; the working folder comes from the code's own path, never the environment; ruff S602 to S607. The environment is read only for secrets to mask and for data folders |
| Logs for scripts and commands | Not checked | `contracts/stage-output.md`, `contracts/paid-commands.md`; tests in T032, T036, T042 |
| Scientific integrity | Pass | Real-run evidence records actual figures, failures included (`quickstart.md`) |
| Dependencies | Pass | None added |
| Secrets | Not checked | Environment only; masked before writing; planted-secret test (SC-010) |
| Approval before spending | Pass | `contracts/paid-commands.md`, R8: shown first, bound to a fingerprint, capped, lapses after 30 days |
| Limits, retries, tracing | Not checked | R9; hidden retries, failed calls and unpriced fallback are closed by design |

**Two controls for each untrusted input** (Security layers):

| Path | First control | Second control |
|---|---|---|
| Request to SQLite | Parameterized queries | An SQLite authorizer that allows only select, insert and update on the serving connections |
| Request to a process (exams, run options) | Allow-list from the catalog and `configs/` | Fixed argument list, no shell |
| Request to the server | `Host` check and token | Content type, size limit and typed narrowing |
| Stage output to the page | `textContent` only | Content security policy with a nonce |
| Run id to a log or report file | Path taken from the database by integer id | The resolved path must be inside the logs or results folder |
| Report file to the browser | Fixed file name | A policy that blocks scripts and outside requests |

Team rules (`team-context.md`): parameterized SQL with a hostile-value test, output escaped, a token on every change, only the process and clock are faked.

## Project Structure

### Documentation (this feature)

```text
specs/008-run-console/
├── spec.md, plan.md, research.md, data-model.md, quickstart.md
├── contracts/
│   ├── http-api.md          # the page's requests
│   ├── stage-output.md      # progress, summary and failure lines; exit codes
│   └── paid-commands.md     # plan, approval, cost and bucket commands
├── checklists/requirements.md, team-context.md
├── evidence.md              # real runs, written in PR 4
└── tasks.md                 # by /speckit-tasks
```

### Source Code

```text
orchestration/
├── __init__.py              # new
├── console/                 # new
│   ├── __main__.py          # arguments, locks, signals, start and stop
│   ├── kinds.py             # run kind → ordered steps
│   ├── launch.py            # writes the process id, then becomes the command
│   ├── policy.py            # exit code → outcome; run state from step states
│   ├── store.py             # SQLite: runs, steps, attempts, approvals
│   ├── process.py           # start, read, stop; step lock
│   ├── engine.py            # queue, retries, cancel, resume, recheck
│   ├── paid.py              # plans, allowance and approval rules
│   ├── output.py            # masking, progress, summary, failure headline
│   ├── server.py            # HTTP routes and safety checks
│   └── page.html
├── db.sh                    # PR 5: start Postgres and apply the schema
├── docker-compose.yaml      # PR 5: Postgres only
└── exam_dagster/, docker/, Dockerfile, dev.sh   # deleted in PR 5

pipeline/
├── progress.py              # new, shared with crawler/
├── ledger_tail.py           # new: torn-line read and repair
├── manifests.py             # calls ledger_tail.py
├── acquire.py, web.py       # progress and retry lines
└── bucket.py, __main__.py   # data check, data push --run

crawler/
├── console_plan.py          # new: --plan-json and console approval
├── model_call.py            # new: retries and cost of each attempt
├── config.py, approval.py   # named, priced fallback model
├── cli.py, graph.py         # flags, heartbeat, use of model_call.py
├── classify.py, sample.py   # classifier through model_call.py
└── evals/recall/
    ├── progress.py          # uses pipeline/progress.py
    └── judge/               # prices.yaml, budget.py; cli.py and classify.py use them

tests/console/               # new; test_parity.py replaces tests/dagster in PR 5
```

**Structure Decision**: the console stays in `orchestration/`, as the brief asks. Work that belongs to a command is done in that command, so it also helps in a terminal.

## Delivery

Five pull requests, each usable alone.

| PR | Content | Stories | Depends on |
|---|---|---|---|
| 1. Safer, visible stages | Ledger repair, progress lines, retry lines, `data check`, `data push --run` | 4 (terminal half), FR-037 | nothing |
| 2. Console for free runs | Engine, history, page, retries, cancel, resume, queue, parity test | 1, 2, 3, 4 (page half) | 1 |
| 3. Paid runs | Command flags, judge prices and budget, agent cost fixes, allowance and approval on the page | 5 | 1, 2 |
| 4. Real runs | `evidence.md`: all 6 exams, one agent run, one judge benchmark | FR-029, SC-011 | 3; the maintainer starts and pays for the runs |
| 5. Remove Dagster | Code, packages, containers, CI job, documents, `db.sh`, constitution 2.0.0 | 6 | 4 |

PR 1 is worth merging even if the rest waits: it fixes a fault that can block every pipeline command.

### Tests that carry the most weight

1. **Kill and resume** (SC-013): `discover` and `fetch`, stopped at three points each, then compared with an uninterrupted run; the same after a torn ledger line, including a tear inside a character.
2. **Orphan** (FR-012): kill a real console process, check that nothing starts until its stage ends.
3. **Allowance** (SC-014, SC-015): below, equal, above, unknown, changed price while queued, older than 30 days, amount reached mid-run, timed-out request.
4. **Safety** (SC-009, SC-010): wrong host, no token, unknown exam, planted secret, markup in output, hostile text in a query.
5. **Parity** (SC-002): commands against the shared list.

### Requirement coverage

| Where | Requirements |
|---|---|
| `kinds.py`, `policy.py` | FR-002, 003, 006, 010, 013, 015, 045 |
| `engine.py`, `process.py` | FR-004, 005, 007, 011, 012, 016, 017, 018, 036, 047 |
| `store.py` | FR-009, 014, 046 |
| `paid.py` and the paid commands | FR-021, 038 to 044, 048, 049 |
| `output.py`, `page.html` | FR-001, 008, 019, 023, 026, 028 |
| `server.py` | FR-024, 025 |
| `pipeline/` | FR-020, 021, 022, 027, 037, 044 |
| PR 4 and PR 5 | FR-029 to 034 |
| Tests | FR-032, 035 |

## Slice of 2026-12-29: judge runs

The maintainer asked for the judges first. This slice is one pull request on top of PR 30 and takes from delivery PR 3 only what a judge run needs:

- **In**: the bucket commands (T036, T037), the judges' plan, limit and approval (T044 to T047), the test run (T065, T066), and in the console: cancelling the active run, time limits, a queue place for resumed runs, resuming a judge run, and the paid form and records (T067 to T070).
- **Not in**: the agent (T038 to T043 and the rest of T048 to T051), retries and resuming a pipeline run (rest of T025 to T030), history (US2).
- The Constitution Check above still holds. New rows for `docs/security.md`: a model name in a command, a plan a command prints, and the run folder that is uploaded and shown.

`feat/crawler-search-recall` was compared with `main` on 2026-12-29: its judge code is on `main`, in a later version.

## Slice of 2026-12-31: agent runs

One pull request on `main`, with the rest of delivery PR 3 and the trace links the maintainer asked for:

- **In**: `Progress` moved to `pipeline/` (T033), the agent's plan, limit, retries, fallback and progress (T038 to T043), agent runs in the console (T048 to T051), trace links (T071 to T075).
- **Not in**: progress lines of `discover` and `fetch` (T034, T035), retries and resume of a pipeline run, history. Approving unknown exam editions is another pull request.
- **Structure**: what judge and agent runs share (plan, approval, recheck, copy) stays in `paid.py`; what differs is in `judge_runs.py` and `agent_runs.py`. The engine and the server look a run up by its kind.
- **New untrusted paths**: the configuration name in a command and the trace address on the page. Each has two controls and a hostile-input test in `docs/security.md`.

Constitution Check for this slice (version 1.8.0):

| Rule | Status | Evidence |
|---|---|---|
| I, II, III | Pass | `ty`, `ruff` and the offline tests in CI; tests written with each task |
| IV. KISS, YAGNI, DRY | Pass | No new dependency; one shared class instead of a copy of the judges' |
| V. Single responsibility, open/closed | Pass | A new paid kind is a subclass; `engine.py` names none, `server.py` only for the two start forms |
| V. Law of Demeter, store boundary, coupling | Pass | `tests/test_law_of_demeter.py`, `tests/test_store_boundary.py`, `tests/pipeline/test_guard.py` |
| Security layers | Pass | Rows and tests named in `docs/security.md` |
| Program execution | Pass | Fixed argument lists with this interpreter, no shell; the results folder is data, not code |
| Logs | Pass | `test_run_progress.py`: a line per turn, a line every 30 seconds, `run.log` |
| Scientific integrity | Pass | No paid run was made; what is not proven is named in R17 |

## Risks

| Risk | Response |
|---|---|
| Gemini's token count leaves out thinking, so the judge limit is too loose | Charge the larger figure; confirm on the first real run before trusting the limit (R9) |
| The output cap cuts off a judge reply and changes the benchmark | The cap is about 16 times the largest reply seen; a cut-off reply is counted and reported |
| Turning off the clients' own retries makes the agent less tolerant of overload | Same number of retries, now in our code with waits |
| Naming the fallback voids standing approvals, so n8n runs are refused until a new one | Say so in PR 3; the maintainer approves again |
| The fallback list needs upkeep when the agent's model changes | The model and its fallback sit next to each other in `crawler/config.py` |
| Unmerged judge commits on `feat/crawler-search-recall` clash with PR 3 | Check which are already on `main` before starting PR 3 |
| The store-boundary amendment is not accepted | PR 2 cannot merge; history would move to plain JSON files, against the brief's single-file database |
| A paid run finds a fault late | Everything is tested with stand-ins first; the maintainer starts with `configs/simple_run.yaml` ($1 limit) |

## Complexity Tracking

One violation, which needs the maintainer's decision before PR 2.

| Violation | Why needed | Simpler alternative rejected because |
|---|---|---|
| A second module uses a database driver (`orchestration/console/store.py`, SQLite), against "Only `pipeline/store.py` may use the database driver" | The history must not live in the pipeline's Postgres (R3), and `pipeline/` must not hold console code | Plain files would replace the brief's single-file database with hand-written indexing and atomic updates |

The amendment would read: a database driver is used only by a module named `store.py` that owns that database. `tests/test_store_boundary.py` then allows exactly these two files.
