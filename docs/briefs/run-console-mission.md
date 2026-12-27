# Mission: Replace Dagster with a small run console

## Goals

1. **Screen.** A local web page to start pipeline runs (validate the catalog, or acquire all or some exams), browse run history, and open a run to see its steps.
2. **Run history.** Every run, step and attempt is saved and survives a restart. A run cut off by a crash shows as `interrupted`.
3. **Automatic retries.** Exit codes 1 and 4 retry up to 2 times, 3 minutes apart. All other failures stop at once. A stage is killed after six hours and counts as exit 1. A person can cancel a run, or resume it from the failed step.
4. **Logging.** Stage output reaches the page and a log file line by line while the stage runs. Dagster shows it only after the stage exits.
5. **Progress.** `discover` and `fetch` print nothing until they finish today. They must log one line per item with its outcome and `n of N`, and at least one line every 30 seconds.
6. **Remove Dagster** from the code, dependencies, containers, CI and current docs.

## Constraints

- Python standard library, SQLite and one plain HTML page. A new dependency needs a written reason.
- The console lives in `orchestration/` and runs `python -m pipeline …` as a subprocess. `harness/` and `pipeline/` never import it.
- Per exam, the order is `discover`, `candidates`, `fetch`. One exam's failure doesn't stop the others, and only one writing stage runs at a time.
- It runs directly on the Mac. History and logs are stored outside the repository, because iCloud creates conflict copies.
- It binds to `127.0.0.1`, checks the `Host` header and requires a token on every write. Secrets and exam text never appear in history, logs or pages.
- Dagster is removed last, in its own pull request, after the console passes the parity check and one real run.
- The pipeline's Postgres and `pipeline-migrate` service share Dagster's compose file and must keep working.
- Replacing the `dagster` CI gate needs a MAJOR constitution amendment.
- ruff, ty and at least 85% coverage. Tests run offline.

## Success criteria

1. One documented command starts the console, and a run can be started and followed entirely from the page.
2. The console issues the same commands, in the same per-exam order, as `tests/fixtures/orchestration_acquisition_argv.json`.
3. New log lines appear within 2 seconds, and a stage silent for over 60 seconds is flagged as possibly stuck.
4. Tests cover retries, no-retry failures, the timeout, cancel, and resume without repeating succeeded steps.
5. Killing and restarting the console mid-run loses no history, and the run can be resumed.
6. A `fetch` that exits 0 with failed files shows as "succeeded with errors", never as a plain success.
7. Tests show that a wrong `Host`, a missing token or an unknown exam is refused, and that a planted secret never appears.
8. No Dagster package remains in `pyproject.toml` or `uv.lock`, and current docs no longer mention it.
9. CI passes, and one real acquisition run is recorded with its actual counts.

## Non-goals

- Schedules, notifications, user accounts, hosting or multiple machines.
- A general workflow engine.
- Running the crawler or harness from the console. n8n and Langfuse stay as they are.
- Approving sources in the console. That stays in `pipeline review`.
- Automatically retrying files that failed inside a successful `fetch`. The page offers **Run again**.
- Importing or deleting old Dagster history.
- Building unfinished pipeline stages.
