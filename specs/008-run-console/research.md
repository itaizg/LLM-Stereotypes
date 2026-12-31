# Research: Run console

Date: 2026-12-27. Each entry gives the decision, why, and what was rejected. "Tested" means run on the maintainer's Mac in a scratch folder; "read" means taken from the code or official documentation.

## R1. Detecting a stage that outlived the console

**Decision**: Two lock files in the console's home folder, both taken with `fcntl.flock`.

- `console.lock` is held by the console only. A second console cannot take it and exits.
- `step.lock` is taken before a step starts, and its file descriptor is passed to the child (`pass_fds`). The kernel keeps the lock until every process holding that descriptor has ended. On restart, a held `step.lock` means the old stage is still running.

**Why**: It needs no polling and is not fooled by a reused process id. Tested: with the console killed by `SIGKILL`, the lock stayed held while the stage ran and was free once it ended.

**Limit**: a grandchild started through `subprocess` does not inherit the descriptor (tested: the lock was free while a grandchild lived). The only grandchild today is the crawler's PDF worker, which has its own time limit and writes nothing. Each child gets its own session, so stop, cancel and timeout signal the whole group.

**Launch handshake**: each step is started through a small launcher module, `orchestration/console/launch.py`. It writes its own process id into `step.lock`, then replaces itself with the command (`os.execv`), so the id and the lock stay with the stage. This leaves no moment in which a stage runs and its id is unknown, even if the console dies right after starting it. The launcher runs only `sys.executable -m` commands that the console built.

**Stopping an orphan**: while `step.lock` is held, its direct child is alive, so the id in the file is that child's. The page can therefore offer **Stop it** safely, and checks the lock again just before signalling.

**Rejected**: saving the id in the database after the start (the console can die in between); saved process ids alone (reuse); the pipeline's Postgres lock (`candidates`, the judges and the copy step do not take it).

## R2. Live output

**Decision**: `Popen` with two pipes and one reader thread per stream. Each line is masked, written and flushed to the attempt's log file, then its time is noted. The child's environment gets `PYTHONUNBUFFERED=1`.

**Why**: Python buffers standard output in blocks when it is a pipe, so without that variable summary lines would arrive only at exit. Writing straight to a file was rejected because secrets would reach the disk before masking (FR-026).

**Page updates**: the page asks for new data once a second, by byte offset into the log. That meets the 2-second target, survives a reload, and needs no open connections. Server-sent events were rejected as more code for no visible gain.

## R3. History storage

**Decision**: SQLite in WAL mode for runs, steps, attempts and approvals. One plain text log file per attempt. Both live in `~/Library/Application Support/llm-stereotypes-console/` (folder mode 0700); `RUN_CONSOLE_HOME` overrides it for tests and Linux.

**Why**: the folder is outside the repository and outside iCloud Drive. Logs stay readable without the console.

**Rejected**: log lines in SQLite (large, and harder to read by hand); the pipeline's Postgres (the console must show "database is down", not suffer from it).

## R4. Time

**Decision**: Retry times are wall-clock timestamps saved in SQLite and checked once a second, so a retry that came due while the Mac slept starts on waking. Timeouts and the silence flag use the monotonic clock, which on macOS does not advance during sleep, so a nap does not use up the six hours. Tests pass a fake clock.

## R5. Stopping

**Decision**: `SIGTERM` to the group, 10 seconds' grace, then `SIGKILL`. The same routine serves cancel, timeout, Ctrl-C and `SIGTERM` to the console. That stays inside the 15-second limit.

**Why it is safe**: earlier scratch tests killed `fetch` and `discover` at three points each and re-ran them: 6 of 6 gave the same ledger as an uninterrupted run. The judges save each answer before the next request and already drop a torn last line (`RunStore._append`, read). The agent turns `SIGTERM` into a recorded failure (read).

**Not tested yet**: whether the agent always finishes its shutdown in 10 seconds. If it is killed, its cost comes from the last `cost:` line (R9).

## R6. Ledger repair

**Decision**: `append_events` checks the file's end, in bytes, before writing:

- ends with a newline: nothing to do;
- the last piece is a complete event: add the missing newline;
- otherwise: truncate to the last newline and log a warning.

`read_ledger` also splits by bytes and ignores a torn tail that is not valid UTF-8.

**Why**: two faults were reproduced. (1) After a torn line, the next append joins onto it and every later command raises `LedgerError`. (2) **New**: ledger text is not ASCII-escaped, so a tear inside a character makes reading fail with `UnicodeDecodeError`, before any repair could run. All writers hold the pipeline's write lock, so truncating is safe.

## R7. Stage progress

**Decision**: a new `pipeline/progress.py` holds the `Progress` class that is in `crawler/evals/recall/progress.py` today, with the logger passed in. The crawler module keeps its names and uses the shared class. The heartbeat for `discover`, `fetch` and `crawler run` is a **thread**. The judges keep the heartbeat they have.

**Why a thread**: S3 uploads and database calls inside `discover` and `fetch` are blocking, so an `asyncio` heartbeat would fall silent exactly when an upload is slow. **Why move it**: `pipeline/` may not import `crawler/`, and `bucket.py` already has a second copy of the idea.

**Items**: `fetch` counts sources. `discover` counts index pages, and each line says how many new links the page gave. `Fetcher` logs each retry and wait, which today happen silently. The agent counts model turns against its turn limit; today it has no heartbeat, although the constitution requires one and a model call may take 120 seconds.

**Failure headline**: today's rule takes the first line of standard error. With progress lines on that stream it would show a progress line. The console instead uses the last line that starts with `usage:`, `refused:`, `locked:`, `error:` or `crawler:`, and otherwise the last non-empty line.

## R8. Approval from the console

**Decision**: both paid commands gain two things.

- `--plan-json` prints models, prices, limits, expected cost and a fingerprint, and starts nothing.
- `--approval console --approved-usd X --approved-plan FINGERPRINT` replaces the terminal question. The command rebuilds its plan, exits 3 if the fingerprint differs, and never spends more than X.

The console runs the plan twice: when the form is submitted, and again just before the run starts (FR-047). Nothing is saved for a run that still needs approval; the page shows the plan and the maintainer sends it again with "approve".

**Why**: the command, not only the console, enforces the limit, and `orchestration/` may not import `crawler/` (`tests/crawler/test_crawler_guard.py`). Existing terminal and standing approvals are unchanged.

**Effect on spec 007**: its FR-011 and SC-004 allow paid judge requests only after approval at a terminal. Spec 008 FR-043 adds the console's approval as a second way. A run with neither still sends nothing.

**Rejected**: writing a standing approval from the console (it would also cover n8n runs), and a pretend terminal (fragile, and it hides who approved).

## R9. Keeping a paid run under its amount

**Agent.** It already reserves the worst case before each call. Three gaps were found by reading the code:

- a failed agent call is charged as $0, although a timed-out request may have been billed;
- both model clients, the agent's and the page classifier's, retry twice on their own (the default, checked in the installed version), and those extra attempts are not counted;
- the agent uses `fallbacks: "default"`, so the provider may answer with a model whose price is not in the configuration.

**Decision on retries**: set `max_retries` to 0 on both clients and retry in one shared helper, `crawler/model_call.py`, used by the agent step and the classifier.

- Retried: timeouts, dropped connections, HTTP 429 and 5xx. Nothing else.
- At most 2 retries, after 5 and 20 seconds, or the server's `Retry-After` if it is longer, up to 60 seconds. A longer `Retry-After` ends the call as failed.
- Each attempt is reserved and settled on its own. A timeout, a dropped connection or an unreadable answer is charged at the full reservation; an HTTP error at zero.
- Each retry is logged. The clock is passed in, so tests do not wait.

**Decision on fallback**: `ModelSpec` gains an optional `fallback` with one model and its prices, and the request names it instead of `"default"`. Without one, no fallback is sent.

- *Default*: `claude-opus-5` for `claude-opus-5-5`, which permits only `claude-opus-5` and `claude-opus-4-8` ([permitted models](https://platform.claude.com/docs/en/build-with-claude/refusals-and-fallback/reference/fallback-models)). Both cost $5 in and $25 out per million tokens, **more** than Opus 5.5 at $4 and $20 ([prices](https://platform.claude.com/docs/en/about-claude/pricing), read 2026-12-27). An older model is not always cheaper.
- *Reservation*: the worst case of both attempts added together, because both can be billed.
- *Charge*: every attempt in `usage.iterations` at its own model's price, including a declined one. An attempt by a model that is not in the plan is charged at the full reservation and logged. The top-level usage describes only the last attempt, so it is not enough. The installed client keeps `usage.iterations` (tested offline with a made-up answer).
- *When it runs*: only when a safety check declines the request. Overload and rate limits go through the retries above.
- *Effect on standing approvals*: the price fingerprint now includes the fallback, so an approval given before this change stops matching, and n8n runs need a new one.
- *Classifier*: Claude Haiku 5.5 has no permitted fallback, so none is set.

**Rejected**: no fallback at all (a declined request would fail the step for no gain in safety); `"default"` (the price is not known in advance).

**Judges, no fallback.** The benchmark scores a named model, so mixed answers would describe neither. `--resume` already refuses to change a model that has answers (`check_resume`).

**Judges.** They have no dollar limit today. **Decision**: a shared budget with the same reserve-and-settle rule, used by both classifiers. Both run on one event loop (`asyncio.gather`), and reserving checks and takes the money without an `await` in between, so they cannot both take the same money. A test holds this.

**Cut off in the middle.** A request that was sent may be billed even if its cost never arrives. The judges write a reservation record to the run folder before each request and settle it after. A record still open when the run is read again counts at its full amount, also when the answer was saved but its cost was not. Both commands print a `cost:` line with the open reservations before each request, so the console has an upper figure for a killed run.

- *Reservation*: prompt bytes as the upper limit for input tokens, plus the output cap.
- *Output cap*: `max_completion_tokens` = 32,768 per request. The largest reply in the one complete run was 1,984 tokens.
- *Charge*: the larger of `completion_tokens` and `total_tokens - prompt_tokens`.

OpenAI documents that the cap includes reasoning tokens. For Gemini's OpenAI-compatible endpoint, whether `completion_tokens` includes thinking, and whether the cap does, is reported only in forum posts, so the charge rule takes the larger figure. **The first real judge run must confirm both**; until then the Gemini side of the limit is not proven.

**Live cost**: both commands print `cost: spent_usd=… approved_usd=…` after each paid request, so the amount survives a kill.

## R10. Expected cost of a judge run

**Decision**: two parts added together. A resume counts only the unanswered items.

- *Requests*: for each planned request, estimated prompt tokens × 1.25 plus 8,000 output tokens, at the model's price.
- *Room to start*: the full reservation (R9) of the largest planned request of each classifier, since the two run at the same time.

**Why the second part**: a request reserves 32,768 output tokens but is estimated at 8,000. Without extra room, a run approved by hand with 4 or fewer requests left could not start even one. With it, every request can start as long as earlier ones cost no more than estimated.

**Basis**: `judge_20261223-141237` (104 answered requests). In that one run, real input was 0.81 of the estimate for both models in total, the largest single request was 1.52 times its estimate, and the largest reply was 1,984 tokens, not counting any thinking Gemini left out. These are what was observed, not a prediction for later runs. 8,000 is a deliberate margin, because a run approved by hand stops at the figure shown. Review it after the first run that records `total_tokens`.

**Prices**: a new `crawler/evals/recall/judge/prices.yaml`, one entry per model and service tier, with the source page and the date checked. The maintainer confirms the entries. No price is guessed.

**Prices that change on a date** (added 2026-12-29): Google's page lists Gemini 3.6 Flash at $0.75 in and $3.75 out "through December 31, 2026" and $1.50 and $7.50 from 1 January 2027. So an entry may say `from` and `until`. A run is priced at the highest entry that holds today or tomorrow (UTC), since it may pass midnight. The price is part of the fingerprint, so an approval given before a change stops matching after it. Read on 2026-12-29: [Gemini](https://aistudio.google.com/docs/pricing), [OpenAI](https://developers.openai.com/api/docs/pricing) (GPT-6.1 Terra, $1.00 and $5.00 up to 272,000 input tokens; a judge request holds about 30,000).

**Model without a price**: the cost is unknown, so no limit can be enforced. The run cannot be approved at all until a price is added. This is stricter than FR-040, which only rules out automatic approval, but it is the only reading that also satisfies FR-041.

## R16. Test run of the judges (added 2026-12-29)

**Decision**: `--trial` on the benchmark command. It scores 10 items of each label, drawn with the same seeded picker as the stability re-run, and has no stability pass. Its folder is `trial_…` instead of `judge_…`.

**Why the folder name**: everything that looks for a benchmark (the review page, the gate, the rule about labels corrected because the judge asked) lists `judge*` folders. A different name keeps a test run out of all of them without a check in each. Its report also carries a failed check that says it is a test, so it can never read as passed.

**Rejected**: a free number of items (a large one would look like a benchmark), and a separate command (it would repeat the plan, the limit and the approval).

## R11. Bucket steps

**Decision**: two new pipeline commands.

- `pipeline data check` writes a small fixed object, reads it back and compares it. It is the first step of every paid run, so a missing or read-only bucket costs nothing.
- `pipeline data push --run DIR` uploads one run's folder, reads each file back and compares SHA-256. It is the last step.

**Why**: today's `push --only results` uploads every past run and does not confirm content. The access policy in `docs/data-storage.md` already allows both operations.

The copy runs when the paid command ended by itself or reached its time limit, even if it failed, so a failed run's log and cost are kept too. It does not run after a cancel or an interruption, because nothing further may start then (FR-017, FR-036). The files stay on the Mac, and `data push --only results` uploads them.

**Time limits**: 2 minutes for the check and 30 for the copy.

**Which folder**: the agent writes to `CRAWLER_RESULTS_DIR` if it is set, otherwise to `results/crawler`. The judges always write under `results/crawler/evals/judge`. The console works out the same root and passes it as `--results`, so the copy never refuses the run's own folder.

## R12. Web page and server

**Decision**: `ThreadingHTTPServer` on 127.0.0.1, port 8780, following `crawler/evals/recall/label_web.py`: exact `Host` check, a random token per start sent in a header, JSON bodies with a size limit, a strict content security policy with a nonce, and `textContent` for all output. The token is placed in the served page; another website cannot read it.

**Accessibility**: real buttons, labels and tables, states shown in words as well as colour, a visible keyboard focus, and an `aria-live` region for state changes but not for log lines.

## R13. Package and start command

**Decision**: `orchestration/console/`, started with

```bash
uv run --env-file .env --extra pipeline --extra crawler python -m orchestration.console
```

`orchestration` becomes a normal package. No dependency is added: the extras are for the commands it runs.

## R14. Database without Dagster

**Decision**: `orchestration/db.sh` starts Postgres with compose, waits until it is healthy, and runs `python -m pipeline migrate` on the Mac with the owner login from `orchestration/.env`. `Dockerfile` and `.dockerignore` go.

**Keep**: the compose file's path and the volume name `pgdata`. Compose names the volume after the folder, so moving either would start an empty database. The old `dagster` database stays inside the volume, unused (FR-034). `.gitignore` keeps one line for `orchestration/dagster_home/`, because deleting it would make old local history show up as untracked files.

**Rejected**: a smaller image just for `migrate` (an image to build and check for one command).

## R15. Checks and the constitution

**Decision**: while both tools exist, `tests/console` runs in the existing `dagster` CI job, so no gate changes. The removal pull request renames the job to `console`, drops the Dagster steps, adds an end-to-end smoke test with a stand-in pipeline, and carries constitution 2.0.0.

`tests/fixtures/orchestration_acquisition_argv.json` stays the one parity list. `tests/pipeline/test_equivalence.py` keeps running those commands, and `tests/console/test_parity.py` checks that the console issues them.

## R17. Links to the trace (added 2026-12-31)

**Decision**: the crawler makes the link, because it knows the trace, and prints it as a `trace:` line that the console reads. `crawler/trace_links.py` picks the service from `OTEL_EXPORTER_OTLP_ENDPOINT`, the setting that already decides where spans go.

- *Langfuse*: `<host>/project/<project>/traces/<trace id>`, as today (spec 004, FR-013b).
- *LangSmith*: it accepts the same OTLP export at `<api>/otel` with the headers `x-api-key` and `Langsmith-Project` ([docs](https://docs.langchain.com/langsmith/trace-with-opentelemetry)). It does not keep the OpenTelemetry trace id: a run's id is the span id read as a UUID, so the link is `<host>/o/<workspace>/projects/p/<project>/r/<run id>`. That is how LangSmith's own SDK builds it (`langsmith` 0.16.1, `integrations/otel`). Workspace and project come from one request to `<api>/sessions` with the export's own key.
- *Prompt and response text*: LangSmith reads `gen_ai.prompt` and `gen_ai.completion`, so in `full` mode the text goes there instead of to the Langfuse names. It stays out of `trace.jsonl` and the console, as before.
- *First run in a new LangSmith project*: the project is created by the first spans, so the lookup at the start finds nothing. It is asked once more after the export ends.

**Rejected**: a link setting typed by the maintainer (one more thing to keep right); the `langsmith` client (a second way to send traces, for two lines of address); sending to both services (nobody asked for it, and it doubles what leaves the machine).

**Not proven**: no run has been sent to a real LangSmith or Langfuse project from here. The addresses follow the documentation and the SDK's code, and are tested with stand-in answers.
