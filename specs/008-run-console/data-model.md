# Data Model: Run console

SQLite database `history.db` in the console's home folder ([research R3](research.md)). Times are UTC, ISO 8601 with milliseconds. Money is stored in micro-dollars (integers) and shown in dollars. All queries are parameterized.

## runs

| Field | Type | Rules |
|---|---|---|
| `id` | integer | Primary key; also the queue order for new runs |
| `kind` | text | `catalog`, `acquisition`, `fetch`, `agent`, `judges` |
| `exams` | JSON list | Only for `acquisition` and `fetch`; not empty; each in the catalog when created |
| `options` | JSON object | Paid runs: the name of the agent's configuration file, or the two models and whether it is a test run |
| `external_id` | text, null | The agent's or judges' own run id, chosen by the console when the paid step first starts, so its folder can be linked and resumed |
| `state` | text | See below |
| `queue_position` | integer, null | The queue order; read only while `queued`. A resumed run gets a new last place. Null in a history made before 2026-12-29, where the id is the order |
| `request_id` | text, null | Sent by the page with a start; unique, so a retried request finds the first run |
| `repeats_run_id` | integer, null | The run that **Run again** came from |
| `reason` | text, null | Why it ended this way, masked |
| `created_at`, `started_at`, `ended_at` | text | The last two may be null |

## steps

| Field | Type | Rules |
|---|---|---|
| `id` | integer | Primary key |
| `run_id`, `position` | integer | Unique together |
| `name` | text | `catalog`, `discover`, `candidates`, `fetch`, `bucket_check`, `agent`, `judges`, `copy` |
| `exam` | text, null | Set for the three per-exam steps |
| `state` | text | `waiting`, `running`, `retry_wait`, `succeeded`, `succeeded_with_errors`, `failed`, `cancelled`, `interrupted`, `not_run` |
| `retry_at` | text, null | Set only in `retry_wait` |
| `summary` | text, null | The command's own summary line, masked |
| `facts` | JSON object | Small results: pending candidate ids, error count, limit reached, target missed, and for the agent the link to its trace or why there is none |

## attempts

| Field | Type | Rules |
|---|---|---|
| `id`, `step_id`, `number` | integer | `number` is unique in a step and keeps rising across resumes |
| `counts_for_retry` | boolean | False for an interrupted attempt; a resume starts a fresh count |
| `pid` | integer | Used only while the step lock is held (R1) |
| `started_at`, `ended_at` | text | |
| `exit_code` | integer, null | Null when a signal ended it |
| `ended_by` | text, null | `finished`, `timed_out`, `cancelled`, `interrupted`, `console_lost` |
| `headline` | text, null | One masked line, at most 300 characters |
| `progress_done`, `progress_total` | integer, null | `done` is never above `total` |
| `log_file` | text | Relative path: `logs/<run>/<position>-<step>-<number>.log` |

## approvals

One row each time a paid run is started or resumed.

| Field | Type | Rules |
|---|---|---|
| `id`, `run_id` | integer | |
| `allowance` | micro-dollars | 0 or more |
| `expected` | micro-dollars | Never null: a run with an unknown cost cannot be approved (R10) |
| `approved` | micro-dollars | The allowance if approved automatically, else `expected` |
| `method` | text | `allowance` or `by_hand` |
| `fingerprint` | text | Covers models, prices, limits and settings |
| `plan` | JSON object | Models (with the agent's fallback), prices and limits as shown |
| `approved_at` | text | Lapses 30 days later |
| `actual` | micro-dollars, null | From the command's result, else spent plus reserved in its last `cost:` line |
| `actual_is_upper_bound` | boolean | True when `actual` includes a reservation that was never settled; the page says "at most" |

## Log file

One line per output line: `<time> <out|err> <masked text>`. Invalid characters are replaced. A line over 64 KB is split.

## Run states

```text
            add                 start                    all steps ended
 (none) ─────────► queued ─────────────► running ─────────────► succeeded
                     │                      │                    succeeded with errors
                     │ remove               │ cancel             failed
                     ├────────► cancelled ◄─┤
                     │ recheck fails        │ Ctrl-C, or the console died
                     └────────► failed      └────────► interrupted

 failed, cancelled or interrupted ── resume ──► queued
```

- A run that needs approval is not saved until it is approved, so it has no state.
- When a run ends, its state is worked out as FR-010 says: cancelled or interrupted first, then failed, then succeeded with errors, then succeeded.
- A change of state is a conditional update (`… WHERE id = ? AND state = ?`). When cancel and the engine reach a queued run together, exactly one wins, and the command starts only if the engine's update changed the row.
- When history or a log cannot be written, the reader thread or the store tells the engine, which stops the running stage and its process group before it pauses the queue.
- On start, every `running` run and step becomes `interrupted`, with the attempt marked `console_lost`. If any run is `queued`, the queue starts paused.

## Steps of each kind

| Kind | Steps |
|---|---|
| Catalog | `catalog` |
| Acquisition | for each exam: `discover`, `candidates`, `fetch` |
| Fetch only | for each exam: `fetch` |
| Agent | `bucket_check`, `agent`, `copy` |
| Judges | `bucket_check`, `judges`, `copy` |

- A failed exam step marks that exam's later steps `not_run`. Other exams go on.
- A failed `bucket_check` marks the rest `not_run`, so nothing is spent.
- `copy` runs when the paid command ended by itself or timed out, whatever its result. After a cancel or an interruption it is `not_run`.
- Time limits: pipeline stage and `judges` 6 h, `agent` 3 h, `bucket_check` 2 min, `copy` 30 min.

## What resume does

| Step was | On resume |
|---|---|
| `succeeded`, `succeeded_with_errors` | Kept, with the two exceptions below |
| `failed`, `cancelled`, `interrupted`, `not_run` | Back to `waiting`; a pipeline step gets a fresh set of retries |
| `judges` that did not succeed | Back to `waiting`; continues from its saved answers, with a new plan and approval for what remains |
| `agent`, not started | Runs, after its approval is checked again |
| `agent`, ended by itself or timed out, copy failed | Only `copy` runs |
| `agent`, cancelled, interrupted, or failed with its copy done | Refused; the page offers a new run and, if the files were not copied, shows the upload command |

Exceptions: `bucket_check` goes back to `waiting` before any resumed paid work, and `copy` goes back to `waiting` whenever `judges` runs again, because the files change. Each repeat is a new attempt in the history.
