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

*Checked before research and again after the design, against version 1.6.0 (draft).*

| Rule | Status | How |
|---|---|---|
| I. Typed code | Pass | All modules typed. JSON from commands and requests is narrowed to dataclasses at the edge. |
| II. ruff only | Pass | No new tool. |
| III. Tests | Pass | Offline and deterministic, in the orchestration CI job. Each `pipeline/` change has a test that fails without it; both ledger faults get a regression test. |
| IV. KISS, YAGNI, DRY | Pass | No framework, no plug-in system: the five kinds are functions that return a list of steps. `Progress` is moved, not copied a third time. |
| V. Structure | Pass | One job per module; the launcher and clock are protocols. Import rules are enforced by tests. |
| Gates and CI | Pass until PR 5 | PR 5 replaces the `dagster` gate, which needs constitution 2.0.0 in the same pull request (FR-033). |
| Agentic: approval before spending | Pass | The form shows cost, models and limits first. Approval is bound to a fingerprint, capped, and lapses after 30 days. |
| Agentic: limits | Pass, improved | Closes three gaps in the agent's cost count (hidden retries, failed calls, unpriced fallback) and gives the judges their first dollar limit (R9). |
| Agentic: contracts, handoff, memory, tools | Not affected | The console is not an agent and makes no model call. |
| Dependencies | Pass | None added. |
| Secrets | Pass | Environment only; masked before writing; tested with a planted secret (SC-010). |
| Script logging | Pass | `discover`, `fetch` and `crawler run` meet the rule for the first time (R7). Lines go to standard error, results stay on standard output. |
| Scientific integrity | Pass | Real-run evidence records actual figures, failures included. |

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
| `paid.py` and the paid commands | FR-021, 038 to 044, 048 |
| `output.py`, `page.html` | FR-001, 008, 019, 023, 026, 028 |
| `server.py` | FR-024, 025 |
| `pipeline/` | FR-020, 021, 022, 027, 037, 044 |
| PR 4 and PR 5 | FR-029 to 034 |
| Tests | FR-032, 035 |

## Risks

| Risk | Response |
|---|---|
| Gemini's token count leaves out thinking, so the judge limit is too loose | Charge the larger figure; confirm on the first real run before trusting the limit (R9) |
| The output cap cuts off a judge reply and changes the benchmark | The cap is about 16 times the largest reply seen; a cut-off reply is counted and reported |
| Turning off the clients' own retries makes the agent less tolerant of overload | Same number of retries, now in our code with waits |
| Naming the fallback voids standing approvals, so n8n runs are refused until a new one | Say so in PR 3; the maintainer approves again |
| The fallback list needs upkeep when the agent's model changes | The model and its fallback sit next to each other in `crawler/config.py` |
| Unmerged judge commits on `feat/crawler-search-recall` clash with PR 3 | Check which are already on `main` before starting PR 3 |
| Constitution 1.6.0 is still a draft | Ratify it before PR 5 bumps to 2.0.0 |
| A paid run finds a fault late | Everything is tested with stand-ins first; the maintainer starts with `configs/simple_run.yaml` ($1 limit) |

## Complexity Tracking

No violations to justify.
