# Quickstart: check the run console

Details: [data model](data-model.md), [requests](contracts/http-api.md), [command output](contracts/stage-output.md), [paid commands](contracts/paid-commands.md).

## Before you start

- Postgres is running with the schema applied. Until Dagster is removed, use the current compose file; afterwards, `orchestration/db.sh`.
- `.env` holds `PIPELINE_DSN`, `DATA_BUCKET` and the AWS and model keys.
- For judge runs, the recordings are local: `uv run --env-file .env python -m pipeline data pull`.

## Offline checks (every pull request)

```bash
uv run --extra dev --extra pipeline --extra crawler pytest tests/console -q
```

```bash
uv run --extra dev --extra pipeline pytest tests/pipeline -q
```

Expected: all pass with no network, no keys and no waiting. Database tests need `PIPELINE_TEST_DSN`.

## Start the console

```bash
uv run --env-file .env --extra pipeline --extra crawler python -m orchestration.console
```

Expected: it prints one address. Ctrl-C stops it.

## Free checks by hand

| # | Do | Expect |
|---|---|---|
| 1 | Start **Fetch only** for one exam | Lines appear while it runs, with `n of N`; the run ends and is in the history |
| 2 | Start a second run during the first | It waits, shows its place, then starts by itself |
| 3 | Press Ctrl-C during `fetch`, start the console again, press **Resume** | `interrupted`, then it continues; files already fetched are skipped |
| 4 | Run `kill -9` on the console during `fetch`, then start it again | The page names the stage still running and starts nothing until it ends |
| 5 | Start a second console | It refuses with a clear message |
| 6 | Stop Postgres, then start a fetch | Exit 1, a retry time 3 minutes ahead, no password in the message |
| 7 | Run `python -m pipeline fetch --exam sat` in a terminal | The same progress lines, without the console |

## Real runs before removing Dagster (they cost money; the maintainer starts them)

1. **Acquisition** of all six exams. Then `uv run --env-file .env python -m pipeline data push --only exams` must succeed.
2. **Agent** with `configs/simple_run.yaml` (limit $1, allowance $10). The form shows the fallback model and its price, and the run page links to the trace, or says why it cannot. Expect no question, a line at least every 30 seconds, and an actual cost of at most $1.
3. **Judges**, with both models priced in `prices.yaml`. Start with a **Test run**. Before a full benchmark, compare the recorded `total_tokens` with the provider's usage page (research R9). The score does not matter for this check; finishing does.

Record in `evidence.md` for each run: run id, states, counts, expected and actual cost, failures with their cause, and the copy step's `confirmed` count.

## After removing Dagster

| Check | Expect |
|---|---|
| `git grep -il dagster -- pyproject.toml uv.lock README.md CLAUDE.md TODO.md docs .github` | Only the original mission brief |
| `orchestration/db.sh` on the existing volume | Postgres starts, the schema is unchanged, the row counts are the same as before |
| `uv sync --locked --all-extras`, then the full test suite | Passes |
