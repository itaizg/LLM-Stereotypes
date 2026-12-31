# Contract: what a command prints and how the console reads it

Changing a line below is a breaking change: update the console's reader and its test in the same pull request.

## Lines the console reads

| Line | Stream | Used for |
|---|---|---|
| `<phase> <n> of <N>  <id>  <outcome>  <seconds>s` | error | Progress. `N` is `?` when unknown |
| `still working: …` | error | Resets the silence timer |
| `<command>: key=value …` | output | Summary (last matching line). Unchanged |
| `candidate <id> exam=<exam> domain=<domain>` | output | Pending ids. Unchanged |
| `exams` ids, then `exams: count=N` | output | Exam list. Unchanged |
| `cost: spent_usd=0.4123 reserved_usd=0.0300 approved_usd=5.0000` | error | Live cost of a paid run |
| `trace: <address>`, or `trace: none, <reason>` | error | Link to the agent run's trace, or why there is none (FR-050). The last one counts; an address that is not plain `http` or `https` is dropped |
| `agent: status=… limit=… proposals=…` | output | Summary of an agent run |

A log prefix (time and level, or the crawler's `msg=` form) is removed before matching. Anything else is only shown.

A phase may be followed by one letter for work that runs side by side (`judge a 3 of 52`, `judge b 5 of 52`): the console adds those counts up. A new phase starts a new count.

## New progress lines

```text
fetch: starting, 40 to do
fetch 12 of 40  src_1a2b3c4d5e6f7081  fetched  3.2s
fetch 13 of 40  src_99aabbccddeeff00  FAILED http_error 503  61.0s
retry example.org: HTTP 503, attempt 2 in 20s
still working: fetch 13 of 40 done, last: src_…, 95s since the start
fetch: finished 40 of 40 in 412s
```

- `crawler run` counts model turns against its turn limit (`turn 12 of 75  t12  probe_url  8.1s`) and has the same 30-second line. The judges already have both.
- `discover` counts index pages; its outcome is, for example, `fetched, 14 new links`.
- Skipped and refused items get a line too, so every item has an outcome.
- Run from a terminal or the console, `discover`, `fetch` and `crawler run` also write the lines to a log file beside their output (constitution, logging rule): `<data folder>/logs/` for the two stages, `run.log` in the agent's run folder.
- Lines hold ids, counts, outcomes and host names. Never page text, a full address or a secret.
- The last line comes before the existing summary on standard output, which does not change.

## Failure headline

The last line starting with `usage:`, `refused:`, `locked:`, `error:` or `crawler:`; otherwise the last non-empty error line. Masked, one line, at most 300 characters.

## Exit codes

| Command | Code | Step outcome | Retried |
|---|---|---|---|
| Pipeline stage | 0 | succeeded; `fetch` with `errors` above 0 is succeeded with errors | no |
| | 1, 4, or timeout | failed after the retries | twice, 3 minutes apart |
| | 2, 3, any other | failed | no |
| Bucket check, copy | 0 | succeeded | no |
| | any other, or its time limit | failed; resume repeats it | no |
| Agent | 0 | succeeded | never |
| | 6 | succeeded with errors, limit named | never |
| | 1, 2, 3, 4, 5, other, or its time limit | failed, with its reason (4 is "busy elsewhere") | never |
| Judges | 0 | succeeded; a missed target is shown as a result | never |
| | 6 (new) | failed: stopped at the approved amount; can be resumed | never |
| | 1, 2, 3, other, or its time limit | failed; can be resumed | never |

`data check` and `data push` are free, but they belong to paid runs, so they follow "no automatic retry" as well.
