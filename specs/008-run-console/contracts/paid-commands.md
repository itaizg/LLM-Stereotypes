# Contract: commands the console uses for paid runs

`crawler run` and `crawler eval judge benchmark` keep every flag they have. Terminal approval stays the default.

## Plan: `--plan-json`

Prints one JSON object on standard output and exits 0. It asks nothing, needs no keys, sends nothing and writes nothing. The judges' plan reads local recordings.

```json
{
  "command": "crawler run",
  "expected_usd": 5.0,
  "unknown_cost_reason": null,
  "models": [
    {"role": "agent", "model": "…", "tier": null,
     "in_usd_per_mtok": 4.0, "out_usd_per_mtok": 20.0},
    {"role": "agent_fallback", "model": "…", "tier": null,
     "in_usd_per_mtok": 5.0, "out_usd_per_mtok": 25.0}
  ],
  "limits": {"max_cost_usd": 5.0, "max_queries": 100, "max_iterations": 75},
  "notes": ["Search requests are limited by number and are not in the cost."],
  "fingerprint": "<sha-256>"
}
```

- `expected_usd` is null, with a reason, when a model has no price. Such a run cannot be approved.
- The fingerprint covers models, prices, limits and settings. It leaves out the expected cost, which can change while a run waits; the console compares that separately.
- With `--resume DIR`, the judges' plan covers only what is left, and a note says what the run may have cost so far.
- With `--trial`, the judges' plan covers the test run (research R16).
- The agent's plan also lists the page classifier, and `agent_fallback` when one is set. The judges' plan never has a fallback.
- The judges' expected cost includes room for the last requests to start (research R10).

## Run: `--approval console`

| Flag | Meaning |
|---|---|
| `--approved-usd X` | The run never spends more than X |
| `--approved-plan FINGERPRINT` | Refused if the plan is no longer the same |
| `--approved-by NAME` | Recorded with the run |
| `--run-id ID` | Agent: exists today. Judges: new, for a new run only: `judge_` or, with `--trial`, `trial_`, then the date and time, then an optional `-r` and number |

- A missing flag is a usage error (2). A different fingerprint, or an agent `max_cost_usd` above X, exits 3. The judges' unknown price exits 7. Nothing is spent in any of these cases.
- Site rules, robots.txt, terms, keys and the "already running" lock are checked as today.

## Spending

- Before each attempt, retries included, the most it can cost is reserved. For an agent call with a fallback, that is both models' worst cases added together. If that does not fit in X, the run stops and keeps its finished work: the agent as "stopped at a limit" (6), the judges with the new exit code 6.
- After each request, the real cost replaces the reservation. If a request may have been billed but gave no usage (a timeout, a dropped connection, or for the judges a server error other than 503), the full reservation is charged.
- If a judge request ever costs more than its reservation, nothing more is sent: the provider passed its own output limit, so the next reservation cannot be trusted either.
- An agent call is charged per attempt from `usage.iterations`, each at its own model's price. The agent's trace names the model that answered each step, and `summary.json` gets `fallback_steps` with their number.
- `cost: spent_usd=… reserved_usd=… approved_usd=…` is printed and flushed before each request (with its reservation) and after it.
- The judges also write each reservation to the run folder before the request. On resume, an open one counts as spent in full and the plan says so.
- The final cost is written to the agent's `summary.json` (as today) and to the judges' report files.

## Agent run result line

The last line on standard output: `agent: status=completed limit=none proposals=12 passed=2 queries=20 turns=15 fallback_steps=0 cost_usd=0.8123`. A run that exits with anything but 0 or 6 says why in its last error line that starts with `crawler:`.

## `prices.yaml` (judges)

```yaml
- model: <name as sent to the provider>
  tier: standard
  in_usd_per_mtok: <number>
  out_usd_per_mtok: <number>
  source: <official price page>
  checked: <date>
```

The maintainer confirms every entry. An unknown field, a negative price or a repeated model and tier is an error.

Optional fields: `from` and `until` (dates, both included) for a price that changes; two entries for one model and tier may not overlap. `classifier` (`a` or `b`) says which of the two the model can be.

`crawler eval judge models` prints `{"a": [...], "b": [...]}`: the models with a price for today. It is free and reads no recordings. The console's form offers only these.

## Judge run result line

The last line on standard output, for the console: `judges: scored=30 no_verdict=0 target=met|missed|test cost_usd=0.0412`.

## Bucket: `pipeline data`

| Command | Does | Exit |
|---|---|---|
| `data check` | Writes `local/.console-check`, reads it back and compares | 0; 3 not configured; 1 unreachable or not writable |
| `data push --run DIR [--results ROOT]` | Uploads every file in one run folder, reads each back and compares SHA-256 | 0 all confirmed; 3 the folder is outside `ROOT` (default `results/crawler`); 1 any file not confirmed |

Both log to standard error as the existing data commands do: a start line, one line per file with `n of N`, failures, a line at least every 30 seconds and a summary. They write no log file, so the copied folder does not change.

`data push --run` prints `run results: uploaded=N confirmed=N`. `--run` and `--only` cannot be combined. Repeating it is harmless. The console passes the root that the run used (research R11).
