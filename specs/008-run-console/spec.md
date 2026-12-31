# Feature Specification: Run console (replaces Dagster)

**Feature Branch**: `008-run-console`

**Created**: 2026-12-27

**Status**: Draft

**Input**: `docs/briefs/run-console-mission.md`: replace Dagster with a small local run console that has a screen, run history, automatic retries, live logging and progress tracking, then remove Dagster.

## Why this exists

The maintainer uses Dagster for one job: running the exam acquisition stages by hand, in order, on one Mac. The crawler agent and the LLM judges that check it are run separately, each from its own command. Two things are missing from Dagster today:

- A stage's output appears only after the stage has finished, because the current integration collects it and logs it at the end.
- The two long stages, `discover` and `fetch`, print nothing until they finish. No screen can show progress that the stage does not report.

This feature gives the maintainer a small console that covers that job and shows a stage while it runs. It also makes the two stages report progress, brings the agent and the judges onto the same page with a cost allowance, and removes Dagster once the console has proved itself.

**Terms used below**

- **Run**: one request to validate the catalog, to acquire a set of exams, to only fetch for a set of exams, to run the agent, or to run the judges.
- **Step**: one command within a run, such as `fetch` for one exam.
- **Attempt**: one execution of a step. A retried step has several.
- **Agent**: the crawler agent, which searches the web for exam sources and proposes them for review.
- **Judges**: the two LLM classifiers from spec 007. They label a found page as `exam_file`, `hub` or `irrelevant`.
- **Judge run**: the benchmark, which scores the judges against the existing reference labels, or a test run.
- **Test run**: a judge run over about 30 of the reference items, to check keys, models, prices and the bucket for little money. Its score is never used.
- **Paid run**: an agent or judge run. Both make model calls that cost money.
- **Cost allowance**: an amount in US dollars for one paid run, $10 unless the maintainer changes it when starting that run. A paid run expected to cost less than its allowance is approved without a further question.
- **Maintainer**: the one person who uses the console.

## Clarifications

### Session 2026-12-27

On the same day this spec was split. The agent's reusable record and the labelling of agent results moved to [spec 009](../009-agent-record-labelling/spec.md), with the answers about them.

- Q: After sources are approved in a terminal, should the console let the maintainer start a run that does only the `fetch` step? → A: Yes. "Fetch only" is a third run kind, for all or some exams, and **Run again** uses it.
- Q: When the maintainer stops the console normally during a run, what happens to the running stage? → A: The stage is stopped and the run is marked `interrupted`, and it must really be resumable. That is a tested requirement (FR-036, FR-037, SC-013), including a fix for a ledger fault found while checking it.
- Q: What must the real run show before Dagster is removed, and does the console run the crawler agent and its judges? → A: The agent and its judges run successfully, connect to the S3 bucket, are logged, and write their outputs correctly. The console itself starts, logs and tracks them. A configurable cost allowance applies: a run whose expected cost is below the allowance is approved. This replaces the brief's non-goal of not running the crawler from the console.
- Q: How long should a cost allowance stay valid after it is set? → A: It does not carry over. The allowance is configurable for each run when it is started, with a default of $10.
- Q: Can a pipeline run and an agent or judge run be active at the same time? → A: No. One run is active at a time, and extra runs wait in a queue and start by themselves. Paid runs are approved when they are added.
- Q: When an agent run is stopped halfway, should it be able to continue as the same run? → A: No, a new run is started. Reusing what the stopped run recorded is in spec 009.
- Q: What should a judge run started from the console judge? → A: In this spec, the benchmark on the reference labels. Labelling an agent run's new results is in spec 009.
- Q: Which judge run must work from the console before Dagster can be removed? → A: One benchmark run that finishes, whatever its score. Spec 009 can come after the removal.
- Q: May a paid run fall back to another model? → A: The agent may, to one named model whose price is part of the approved plan. The judges never may, because the benchmark measures one specific model.

### Session 2026-12-29

- Q: Should the console also offer a small, cheap test run of the judge? → A: Yes, next to the full benchmark. Its score means nothing, so it is marked as a test and kept away from the review page.

### Session 2026-12-31

The maintainer asked for agent runs from the page, in a pull request of their own, with "langfuse/langsmith tracking links". The first answer follows from that; the other two are defaults, open to change.

- Q: Which tracing service do the links lead to? → A: To the one the run sends its trace to. Both Langfuse and LangSmith work; neither is required, and a run never sends to both.
- Q: What does the page show when a run has no trace to link to? → A: The reason, for example that tracing is off. A missing link never stops or fails a run.
- Q: Does this change where runs send their traces? → A: No. That stays a setting of the environment (spec 004), and the console never asks for a key.

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Start a run and watch it live (Priority: P1)

As the maintainer, I open a local page, choose all exams or some of them, start a run, and watch each step's output and state as it happens.

**Why this priority**: This is the core of what Dagster does today, plus the live output it lacks. Without it there is nothing to replace Dagster with.

**Independent Test**: Start the console with a stand-in pipeline that prints a line per second. Start a run for two exams from the page and check the order of steps, the live lines and the final state.

**Acceptance Scenarios**:

1. **Given** a valid catalog, **When** I start the console with the documented command and open its address, **Then** the page lists the catalog's exams and lets me start a catalog validation, an acquisition or a fetch-only run.
2. **Given** I select two exams, **When** I start an acquisition, **Then** `discover`, `candidates` and `fetch` run in that order for each selected exam, and nothing runs for any other exam.
3. **Given** a step is running, **When** it prints a line, **Then** the line appears on the open page within 2 seconds without reloading, and is also in the step's log file.
4. **Given** one exam's step fails for good, **When** the run continues, **Then** that exam's later steps are marked as not run, the other exams still run, and the run ends as `failed`.
5. **Given** `candidates` lists sources that await review, **When** I open the run, **Then** the page shows the count and ids for that exam as a notice, and the step still counts as succeeded.
6. **Given** a run is active, **When** I start another, **Then** it is added to the queue, the page shows its place, and it starts by itself when the runs before it have ended, however they ended.
7. **Given** a run is waiting in the queue, **When** I remove it, **Then** it never starts and shows as `cancelled`.
8. **Given** I have approved sources in a terminal, **When** I start a fetch-only run for one exam, **Then** only `fetch` runs, for that exam only.

---

### User Story 2 - Look back at past runs (Priority: P1)

As the maintainer, I browse past runs and open any of them to see what ran, how it ended, how long it took and what it printed, even after the console or the Mac has restarted.

**Why this priority**: Run history is the second thing Dagster provides. Retry, cancel and resume all depend on a saved record.

**Independent Test**: Complete one successful and one failed run, restart the console, and check that both appear with the same steps, attempts, times and logs as before.

**Acceptance Scenarios**:

1. **Given** past runs, **When** I open the history, **Then** they are listed newest first with kind, exams, state, start time and duration.
2. **Given** a past run, **When** I open it, **Then** I see every step and attempt with its state, exit code, start and end time, the stage's summary line and its full log.
3. **Given** a failed step, **When** I open the run, **Then** the page shows one line saying why it failed next to the step, without my opening the log.
4. **Given** a `fetch` that exits 0 but reports failed files, **When** I view the run or the history, **Then** it shows as "succeeded with errors" with the number of failed files, and offers **Run again**, which starts a fetch-only run for the exams whose `fetch` had errors.
5. **Given** the console was killed during a run, **When** I start it again, **Then** the run shows as `interrupted` and the lines written before the kill are still there.

---

### User Story 3 - Recover from failures (Priority: P2)

As the maintainer, I want temporary failures to be retried for me, permanent ones to stop at once, and a way to cancel a run or resume it from where it broke.

**Why this priority**: Fetching from exam sites fails temporarily often enough to need this, but a run can be used without it by starting it again.

**Independent Test**: With a stand-in pipeline that returns chosen exit codes and a controlled clock, check each exit code's outcome, the waits, the timeout, cancel and resume.

**Acceptance Scenarios**:

1. **Given** a step exits 1 or 4, **When** fewer than 2 retries have been used, **Then** it runs again after 3 minutes, and the page shows the attempt number and when the next one starts.
2. **Given** a step exits with any other non-zero code, **When** it ends, **Then** it is not retried and is marked `failed`.
3. **Given** a stage runs for six hours, **When** the limit is reached, **Then** it is stopped, recorded as timed out, and treated as exit 1.
4. **Given** a run is active, **When** I cancel it, **Then** the running stage stops within 15 seconds, no further step or retry starts, and the run is marked `cancelled`.
5. **Given** a `failed`, `cancelled` or `interrupted` run other than an agent run, **When** I resume it, **Then** the same run continues, steps that succeeded are not repeated, and earlier attempts stay in the history.
6. **Given** `fetch` has handled 12 of 40 sources, **When** I stop the console with Ctrl-C, start it again and resume the run, **Then** files already fetched are skipped, the rest are fetched, and the pipeline's records match those of a run that was never stopped.

---

### User Story 4 - Tell a slow stage from a stuck one (Priority: P2)

As the maintainer, I see how far `discover` and `fetch` have got, whether I run them from the console or in a terminal.

**Why this priority**: It is the main gap in the current setup. It comes after the console because the console already replaces Dagster without it.

**Independent Test**: Run each stage in a terminal against the offline test site and check for one line per item with an outcome and a count. Then run them from the console and check the progress display.

**Acceptance Scenarios**:

1. **Given** `fetch` has 40 sources to handle, **When** the twelfth finishes, **Then** a line gives its id, outcome, elapsed time and `12 of 40`, and the page shows the same count.
2. **Given** one item takes longer than 30 seconds, **When** nothing else happens, **Then** the stage still logs a line at least every 30 seconds.
3. **Given** a running stage has printed nothing for more than 60 seconds, **When** I look at the run, **Then** it is flagged as possibly stuck, and the flag clears when output resumes.
4. **Given** the total grows while `discover` runs, **When** the count changes, **Then** the page shows the new total and never shows more items done than the total.

---

### User Story 5 - Run the agent and its judges within a cost allowance (Priority: P2)

As the maintainer, I start the agent or its judges from the same page, see what the run is expected to cost, and have it approved automatically when that is below the run's allowance.

**Why this priority**: It puts every run in one place and proves the agent and judges work before Dagster goes. It comes after the core because both already run from their own commands.

**Independent Test**: With stand-in agent and judge commands that report set costs, start runs below, at and above the allowance. Check which start, what is recorded and that no command starts without approval.

**Acceptance Scenarios**:

1. **Given** I want to run the agent, **When** I open its start form, **Then** it shows $10.00 as the allowance next to the run's expected cost, models and limits, and I can change the amount for this run only.
2. **Given** an allowance of $2.00, **When** I start an agent run whose expected cost is $1.00, **Then** it starts without asking, and the run records the expected cost, the allowance and that the allowance approved it.
3. **Given** an allowance of $2.00, **When** I start a run expected to cost $2.00 or more, **Then** nothing is spent until I approve that one run on the page, where I see its expected cost, models and limits.
4. **Given** the expected cost cannot be worked out, **When** I start a paid run, **Then** it is never approved automatically.
5. **Given** a paid run is active, **When** its actual cost reaches the amount it was approved for, **Then** it stops before spending more, keeps its finished work and shows why it stopped.
6. **Given** a paid run fails, **When** it ends, **Then** it is not retried automatically.
7. **Given** a paid run ends, **When** I open it, **Then** I see its outcome, actual cost, log and a link to its report, and its output files have been copied to the bucket.
8. **Given** a judge run was interrupted, **When** I resume it, **Then** answers already paid for are reused, and only the remaining cost is checked against the allowance shown for the resume.
9. **Given** the judges finish but miss their accuracy target, **When** I open the run, **Then** it shows as succeeded with the target marked as missed.
10. **Given** I choose a test run, **When** I start and finish it, **Then** it goes through the same cost check, limit, log and copy as a benchmark, is named a test run everywhere, and the Judge review page still shows the last benchmark.
11. **Given** runs send their traces to Langfuse or LangSmith, **When** an agent run has started, **Then** its page links to that run's trace, and when there is no link the page says why.

---

### User Story 6 - Remove Dagster (Priority: P3)

As the maintainer, I have one way to run the pipeline, with no Dagster code, packages, containers, checks or current instructions left behind.

**Why this priority**: It is the point of the feature, but it is safe only after the console has been shown to do the same work.

**Independent Test**: From a clean checkout after removal, install every optional extra, search for Dagster, start the database, apply the schema and run the full checks.

**Acceptance Scenarios**:

1. **Given** the console has passed the parity check and the real runs in FR-029, **When** Dagster is removed in its own pull request, **Then** no Dagster package is declared or locked, and all required checks pass.
2. **Given** Dagster is gone, **When** I start the pipeline's database with its documented command, **Then** it starts, the schema is applied and existing pipeline data is intact.
3. **Given** Dagster is gone, **When** I read the current instructions, **Then** they describe the console and do not mention Dagster, while old specs and the changelog of the constitution keep their history.

---

### Edge Cases

- **Orphaned stage**: the console dies but the stage it started keeps running. On restart the console must not start a second writing stage beside it. The run is `interrupted`, and resuming it and continuing the queue are refused with a reason until that stage has ended or been stopped.
- **Half-written ledger line**: a crash or power cut in the middle of a write leaves an incomplete last line in the pipeline's ledger. The next command must recover from it. Today that line is ignored when read, but the next write is joined onto it, and every later command then fails.
- **Lock held elsewhere**: the maintainer runs a pipeline command in a terminal during a run. The step exits 4 and follows the retry rule.
- **Broken catalog**: the exam list cannot be read. The page shows the reason, catalog validation can still be started, and acquisition cannot.
- **Catalog edited while the console is open**: the exam list is read again when a run is started, so a new exam can be chosen without a restart and a removed exam is refused.
- **Queued run no longer valid**: an exam left the catalog or a price changed while the run waited. It fails with the reason, and the queue moves on.
- **Resume after an exam was removed**: the resume is refused and names the missing exam.
- **Database is down**: the step fails with exit 1, is retried, and shows the connection error with no password.
- **Prices or models change** between runs: the expected cost is worked out from the current ones each time a paid run is started or resumed.
- **Invalid allowance** (empty, negative or not a number): the run is refused and nothing is spent. An allowance of $0 means the run always asks.
- **Bucket not reachable or not configured**: a paid run is refused before it spends anything. If the copy fails afterwards, only the copy is repeated on resume, never the paid work.
- **Agent already running elsewhere** (for example, started by n8n): the console shows that it is busy and starts nothing.
- **Agent or judge run stopped half way**: money already spent is shown. The agent cannot continue a stopped run. Starting again is a new run with a new cost check.
- **Trace not reachable**: tracing is off, the service does not answer, or its project is not found. The run goes on, and the page shows the reason instead of a link. If the project appears only while the run sends its first trace, the link is looked up again at the end.
- **Second console**: starting a second console on the same history is refused with a clear message.
- **Port in use**: the console says so and exits, instead of moving to another port silently.
- **Mac sleeps during a retry wait**: the retry starts once the Mac wakes if its time has passed.
- **Page closed or reloaded mid-run**: the run continues, and the reopened page shows all earlier lines.
- **Hostile or broken output**: markup in a stage's output is shown as text and never run. Invalid characters do not stop the log.
- **Very long log**: the page stays usable by showing the latest part, and the full log stays available.
- **History or log cannot be written** (for example, a full disk): the run stops with a visible reason instead of continuing unrecorded, and the queue pauses.

## Requirements *(mandatory)*

### Functional Requirements

**Starting and ordering runs**

- **FR-001**: The maintainer MUST be able to start the console with one documented command and do everything in User Stories 1, 2, 3 and 5 from its page.
- **FR-002**: The console MUST offer five kinds of run: catalog validation, acquisition, fetch only, agent, and judges. Acquisition and fetch only take all exams or a chosen subset.
- **FR-003**: For each chosen exam, an acquisition MUST run `discover`, then `candidates`, then `fetch`. The commands and per-exam order MUST match the recorded parity list used to check the Dagster setup. A fetch-only run MUST issue only the same `fetch` command for each chosen exam.
- **FR-004**: The console MUST run each stage through the same command a maintainer types. It holds no stage logic, and the pipeline MUST keep working with the console absent.
- **FR-005**: At most one step MUST run at a time, whatever its kind. A run started or resumed while another is active MUST join a queue, and queued runs MUST start by themselves in the order they were added.
- **FR-046**: The page MUST show the queue in order, and the maintainer MUST be able to remove a waiting run. The queue MUST survive a restart. After a restart it MUST stay paused until the maintainer continues it, so nothing starts unseen.
- **FR-047**: A queued run MUST be checked again just before it starts: its exams are still in the catalog and, for a paid run, its approval still holds. If a check fails, the run MUST be marked `failed` with the reason, spend nothing, and let the next run start.
- **FR-006**: A step that fails for good MUST stop only its own exam's remaining steps.
- **FR-007**: An exam that is not in the current catalog MUST be refused before any command runs.
- **FR-008**: Candidates awaiting review MUST be shown per exam as a notice, never as a failure. The console MUST NOT approve or reject them.

**History**

- **FR-009**: Every run, step and attempt MUST be saved as it changes state, with its times, exit code, outcome and summary line.
- **FR-010**: A run MUST be in exactly one of these states: `queued`, `running`, `succeeded`, `succeeded with errors`, `failed`, `cancelled`, `interrupted`. A run that has ended follows these rules. One that the maintainer cancelled or that was cut off is `cancelled` or `interrupted`, whatever its steps did. Otherwise it is `failed` if any step failed for good, then `succeeded with errors` if any step was, then `succeeded`.
- **FR-011**: On start, the console MUST mark any run that was active when it last stopped as `interrupted`. Queued runs stay `queued`.
- **FR-012**: The console MUST never start a stage while one it started earlier is still running, including after a crash.
- **FR-013**: A `fetch` that exits 0 with a non-zero `errors` count in its summary MUST be marked `succeeded with errors`. Files it refused by rule (the `refused` count) are shown but are not errors. Its failed files MUST NOT be retried automatically. **Run again** MUST start a new fetch-only run, linked to the original run, for every exam in it whose `fetch` had errors.
- **FR-014**: History and logs MUST be kept until the maintainer deletes them, and stored outside the repository.

**Retries, timeout, cancel and resume**

- **FR-015**: For pipeline stages, exit codes 1 and 4 MUST be retried at most 2 times, 3 minutes apart. Every other non-zero exit code MUST fail the step at once. A paid run MUST never be retried automatically, whatever its exit code.
- **FR-016**: A pipeline stage or judge run that lasts six hours, or an agent run that lasts three, MUST be stopped, together with any process it started. For a pipeline stage this counts as exit 1. The bucket check MUST be stopped after 2 minutes and the copy to the bucket after 30, and either then counts as failed, so a hung transfer cannot block the queue.
- **FR-017**: The maintainer MUST be able to cancel an active run, including during a retry wait. A cancelled step MUST NOT be retried.
- **FR-018**: The maintainer MUST be able to resume a `failed`, `cancelled` or `interrupted` run. Succeeded steps MUST NOT run again, except checks and copies: the bucket check is repeated before resumed paid work, and the copy is repeated after a judge run that runs again. Each resumed pipeline step MUST get a fresh set of retries. A judge run MUST continue from its saved answers. An agent that was stopped cannot continue: the page MUST say so and offer a new run instead. If the agent finished and only the copy to the bucket failed, resuming MUST repeat only the copy.
- **FR-036**: Stopping the console normally MUST stop the running stage and any process it started within 15 seconds, start nothing further, and mark the run `interrupted`. The stopped attempt MUST NOT count as a failure or use up a retry.
- **FR-037**: Every pipeline stage and judge run MUST be safe to stop at any moment and run again: no finished item is lost, no record is duplicated, and an incomplete last ledger line is repaired without losing any complete line.

**Paid runs and the cost allowance**

- **FR-038**: The maintainer MUST be able to set the cost allowance for each paid run when starting or resuming it. It MUST start at $10 every time, and a changed amount MUST NOT carry over to another run.
- **FR-039**: Before a paid run starts, the console MUST work out and show its expected cost in US dollars, with its models, prices and limits. For the agent this is the run's own spending limit. The judges state only a number of requests today, so they MUST gain a cost estimate.
- **FR-040**: The expected cost and the allowance MUST both be visible before the maintainer starts the run, so that starting it is the human approval the constitution requires. A paid run whose expected cost is below its allowance MUST then start without a further question. Any other paid run MUST wait for the maintainer to approve that one run, and MUST spend nothing before then. Approval happens before a run joins the queue, and it covers the cost that was on the screen: if the cost has risen since, the page MUST show the new one and ask again. It stops holding if the models, prices or limits change, if the expected cost rises to the approved amount or above for a run the allowance approved, or after 30 days.
- **FR-041**: A paid run MUST stop before its actual cost exceeds the approved amount: the allowance if it was approved automatically, or the expected cost shown if it was approved by hand. Every attempt that may be billed counts, including automatic retries inside a request and answers from a fallback model. The expected cost of a judge run MUST leave enough room for its last requests to start.
- **FR-042**: Each paid run MUST record its expected cost, actual cost, approved amount, how it was approved, and its models and prices.
- **FR-043**: The agent and judges MUST be run through their own commands, which MUST accept the console's approval without a terminal prompt. Their existing checks (allowed sites, robots.txt, terms, keys) stay in force, and running them from a terminal MUST keep working.
- **FR-044**: A paid run MUST end with a step that copies its output files to the project's bucket and confirms that each file arrived intact. This step costs nothing to repeat. It MUST also run when the paid command failed or reached its time limit. After a cancel or an interruption nothing further starts, so the files stay on the Mac: a judge run copies them when it is resumed, and for an agent run the page says so and shows the command that uploads them.
- **FR-045**: The page MUST show the agent's and judges' own outcomes. An agent that stopped at a limit is `succeeded with errors` with the limit named, and one that gave up after repeated failures is `failed`. A judge accuracy target that was missed is shown as a result, not as a failed run.
- **FR-048**: The judges MUST NOT switch to another model during a run. If a judge model fails, the run stops and can be resumed with the same model. The agent MAY fall back to at most one model, only when the first declines a request, and only if that model is named in the run's configuration with its price. The page MUST show the fallback model and price before the run starts, and the run MUST record which model answered each step.

- **FR-049**: The start form for a judge run MUST offer a test run of about 30 reference items, spread evenly over the three labels. It MUST be named a test run on the page and in its report, MUST never count as a passed benchmark, and MUST NOT change what the Judge review page shows.

- **FR-050**: The page MUST show a link from each agent run to its trace in the service the run sends it to, Langfuse or LangSmith, as soon as the run has started. When there is no link, the page MUST say why. A missing link, or a tracing service that does not answer, MUST NOT stop, delay by more than a few seconds, or fail a run. Only a web address without a user name or password may become a link.

**Logging and progress**

- **FR-019**: Each line of stage output MUST reach the open page and the step's log file while the stage runs, with its time and whether it was normal or error output.
- **FR-020**: `discover` and `fetch` MUST log at start what they are about to do, then one line per item with its id, outcome, elapsed time and `n of N` when the total is known. They MUST log every failure, skip and retry with its reason, and a final summary with total elapsed time.
- **FR-021**: While working, `discover`, `fetch`, the agent and the judges MUST log at least one line every 30 seconds.
- **FR-022**: Progress lines MUST NOT change the stages' results, exit codes or existing final summary lines.
- **FR-023**: The page MUST show the current step's progress count when the step reports one, and MUST flag any step that has been silent for more than 60 seconds.

**Safety**

- **FR-024**: The console MUST be reachable only from the same machine, and MUST refuse requests addressed to any other host name.
- **FR-025**: Every request that changes anything (starting, approving, cancelling, resuming or repeating a run, or changing the queue) MUST carry a secret token created when the console starts. A request without it MUST be refused and change nothing. The page MUST NOT be displayable inside another site's frame. Sending the same start request twice MUST create one run.
- **FR-026**: Secrets MUST reach stages only through the environment. They MUST NOT appear in history, logs, pages or error messages. Known secret values, including the header values in `OTEL_EXPORTER_OTLP_HEADERS`, and passwords inside connection addresses MUST be masked before anything is saved or shown. The console's own per-start token is not one of these: the page needs it, and no other site can read it.
- **FR-027**: Exam text MUST NOT appear in history, logs or pages. Progress lines carry ids, counts, outcomes and redacted addresses only.
- **FR-028**: Stage output MUST be displayed as plain text.

**Removing Dagster**

- **FR-029**: Dagster MUST be removed in its own pull request, after the console passes the parity check and these real runs are recorded:
  - an acquisition of every exam in the catalog, in which every exam reaches an end state and any failure has a recorded cause other than the console;
  - one agent run and one judge run that finish without crashing, started from the console, whatever the judges' score;
  - for all of them, a complete log, readable output files, and new exam files and results confirmed in the bucket.
- **FR-030**: The removal MUST cover code, declared and locked packages, containers, automated checks and current documentation. Existing specs and past changelog entries stay as they are.
- **FR-031**: The pipeline's database and its schema step MUST keep working without Dagster, with existing pipeline data untouched.
- **FR-032**: The parity check MUST keep running against the console after the removal.
- **FR-033**: The automated `dagster` check MUST be replaced by an equivalent check for the console, together with the constitution amendment that allows it. This redefines a gate, so it is a MAJOR version change.
- **FR-034**: Existing Dagster history MUST be neither imported nor deleted.

**Quality**

- **FR-035**: Tests MUST run offline and give the same result every time, with no real waiting for retries or timeouts. The project's lint, type and coverage rules (at least 85%) apply to the console.

### Key Entities

- **Run**: its place in the queue while waiting, kind (catalog validation, acquisition, fetch only, agent or judges), chosen exams, state, start and end time, and the run it repeats, if any. Has many steps.
- **Step**: one command, its exam (only for acquisition and fetch only), its position in the run, state, summary line, progress count and pending candidates where relevant. Has many attempts.
- **Attempt**: number, start and end time, exit code, reason it ended (finished, timed out, cancelled, interrupted), error headline and its log.
- **Cost record**: one per paid run: allowance, expected and actual cost, approved amount, how it was approved, models and prices.
- **Log line**: time, source (normal or error output) and masked text. Belongs to one attempt.
- **Progress**: items done, total if known, and the time of the last output.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: From a clean checkout with the database running, the maintainer starts the console with one command, and starts and follows a run using only the page.
- **SC-002**: For the parity list's 6 exams, the console issues exactly the listed commands in the listed per-exam order: 0 missing, 0 extra.
- **SC-003**: New stage output is visible on an open page within 2 seconds of being printed.
- **SC-004**: During `discover`, `fetch`, agent and judge runs, no gap between log lines exceeds 30 seconds. For `discover` and `fetch`, 100% of handled items have a line with an outcome.
- **SC-005**: A stage silent for more than 60 seconds is flagged within 5 seconds of crossing that limit.
- **SC-006**: Every exit code outcome, the timeout, cancel and resume are each shown by a test. Resuming repeats 0 succeeded steps, other than the bucket check and a copy whose files changed.
- **SC-007**: After the console is killed mid-run and restarted, 0 recorded runs, steps or attempts are lost, the run is `interrupted`, and a pipeline or judge run can be resumed to completion.
- **SC-008**: 100% of `fetch` steps that report failed files show as `succeeded with errors`.
- **SC-009**: Requests with a wrong host name, a missing token or an unknown exam are refused in 100% of tests and start 0 commands.
- **SC-010**: A planted secret appears 0 times in history, logs and pages.
- **SC-011**: The real acquisition, agent and judge runs in FR-029 all meet its conditions, and their actual counts, costs and failures are recorded.
- **SC-012**: After the removal, 0 Dagster packages are declared or locked, current documentation mentions it 0 times, and all required checks pass.
- **SC-013**: For `discover` and `fetch`, stopping the stage before a request, before an item is recorded and after it is recorded, then resuming, gives the same final records as an uninterrupted run in 100% of tests: 0 lost, 0 duplicated. The same holds after a half-written ledger line.
- **SC-014**: In tests, 100% of paid runs expected to cost less than the allowance start without asking, and 0 others spend anything before the maintainer approves them.
- **SC-015**: In tests, 0 paid runs exceed their approved amount, and 0 are retried automatically.
- **SC-016**: 100% of a paid run's output files are in the bucket with matching content when the run shows as succeeded.
- **SC-017**: In tests, runs added while another is active start in the order they were added, 0 overlap, and 0 start by themselves after a restart.
- **SC-018**: In tests, 100% of agent runs with a reachable, configured tracing service show a link to their own trace while they run, and 100% of the others show the reason and still finish.

## Assumptions

The answers under Clarifications replace the brief where they differ.

**Defaults chosen where the brief is silent** (change any that are wrong)

- The queue is strictly in order. A run can be removed but not moved ahead of others.
- Cancelling the active run does not cancel the queue. The next run then starts.
- Retry limits, the retry wait and the timeout are fixed, not settings. They match today's values.
- `candidates` is its own step. In Dagster it was part of the `discover` step, so a failure there repeated `discover` too. The commands of a run without failures are unchanged.
- Resume continues the same run. **Run again** creates a new, linked run.
- Closing the page does not stop a run.
- A resumed `discover` asks for its index pages again, and a resumed `fetch` tries sources that ended in an error again. Files already fetched are not downloaded again.
- An expected cost equal to the allowance needs approval, because the rule is "below". The agent's built-in spending limit is also $10, so a run that keeps both defaults asks once.
- The agent's start form lets the maintainer pick one of the existing run configurations.
- The judges have no built-in choice of models, so a judge run's start form asks for both, filled in with those of the last judge run.
- The agent's search requests are limited by number, as today. The cost figures cover model calls only, and the page says so.
- An upload is confirmed by content, not by name alone.
- History has no automatic clean-up, since one person starts runs by hand.
- The page targets a current desktop browser.

**Constraints from the brief, for the plan**

- The console uses the language's standard library, a single-file database and one plain page. A new dependency needs a written reason.
- It lives in `orchestration/`. `harness/`, `pipeline/` and `crawler/` never import it.
- It runs directly on the Mac, not in a container. Files stay outside the repository because iCloud creates conflict copies there.

**Dependencies**

- The pipeline's exit codes (0 success, 1 unexpected, 2 usage, 3 integrity refusal, 4 lock held) and the `candidates` and `exams` output formats stay stable.
- The pipeline's database is running. It shares its container setup with Dagster today, and its schema step uses the Dagster image, so both need a replacement as part of User Story 6.
- The judge run needs the crawler's recordings, which are pulled from the bucket.
- The project's bucket is configured, and the search and model provider keys are in the environment.
- The maintainer approves the constitution amendment and starts the paid real runs.

**Out of scope**

- Schedules, notifications, user accounts, hosting and multiple machines.
- A general workflow engine.
- Running the harness, or the crawler's other evals, from the console. n8n and the way traces are sent stay as they are; the page only links to them (FR-050).
- Letting agent runs reuse what earlier runs recorded, and labelling an agent run's results. Both are in spec 009.
- Approving the agent's proposals in the console. That stays in the existing review steps.
- Building pipeline stages that do not exist yet.
