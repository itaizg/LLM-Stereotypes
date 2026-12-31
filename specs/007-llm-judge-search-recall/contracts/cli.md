# Contract: `crawler eval judge` commands

Registered under the existing `crawler eval` CLI (`crawler/evals/recall/cli.py`). Each command logs progress to the console and to `run.log` (constitution logging rule).

## `crawler eval judge benchmark`

Runs both classifiers over the reference labels, computes the report, and records nothing in `labels.yaml`.

| Flag | Default | Meaning |
|---|---|---|
| `--model-a NAME` | required | Gemini model (key `GEMINI_API_KEY`) |
| `--model-b NAME` | required | second-provider model (key `OPENAI_API_KEY`) |
| `--batch-tokens N` | 30000 | prompt-size cap, estimated by script (research R5) |
| `--batch-items N` | 40 | item cap per request |
| `--excerpt-chars N` | 2000 | page text per item |
| `--high-target P` | 0.95 | FR-020 target, on the measured value (interval shown) |
| `--recall-floor P` | 0.90 | gate (c) |
| `--stability-items N` | 120 | FR-022 re-run size, a multiple of 3 because it is split evenly over the labels (0 turns it off; the report then says so) |
| `--timeout S` | 120 | read timeout per request (the settings note, FR-017, may change the default) |
| `--temperature-a X`, `--temperature-b X` | 0 | per-classifier temperature; `none` leaves it out of the request (some models ignore it or accept only their default). Recorded in `plan.json` and the report |
| `--service-tier-a priority` | off | Gemini's priority tier (Tier 2 or 3 accounts, higher price). Shown in the plan, saved in `plan.json`, never sent to OpenAI |
| `--resume RUN_DIR` | – | skip items already answered in that run's `verdicts.jsonl`. A model and its temperature are fixed once that classifier has answers, so a model with none can be swapped; `--excerpt-chars` and the label definitions are fixed once either has answers |
| `--dumps DIR` | `crawler/evals/dumps` | |
| `--pages-only` | off | fetch and cache page excerpts, send nothing to a model (no spend); it still asks to proceed, see below |
| `--fetch-rate R` | 1 | page requests per second per host; a robots.txt crawl-delay wins when longer |
| `--fetch-hosts N` | 4 | hosts fetched at once |
| `--trial` | off | a test run: 10 items of each label, no stability pass, its own `trial_` folder, never a passed benchmark (spec 008, FR-049) |
| `--plan-json`, `--approval console`, `--approved-usd`, `--approved-plan`, `--approved-by`, `--run-id` | – | how the run console plans and approves a run ([spec 008](../../008-run-console/contracts/paid-commands.md)) |

**Before any request** it prints the plan: both models, the endpoints' hosts, the number of requests per provider, the batch limits, the item count and the key variable names (never values), and that each provider also gets 1 test request. It then asks `Approve this spend? [y/N]`.

**After approval and before any page is read**, each model that still has items to label gets one tiny test request with its real settings, logged in `requests.jsonl` as `preflight`. A refusal every later request would repeat (no credit or spend limit, or HTTP 400, 401, 403, 404) ends the run with exit 7: no page is read and no item is sent. A busy or slow answer does not end it.

With `--pages-only` it prints a different plan (host count, page-request count, fetch rate) and asks `Proceed with <n> page requests to <h> hosts? [y/N]`. There is no spend approval, because nothing is sent to a model; no terminal gives exit 3.

**Exit codes**

| Code | Meaning |
|---|---|
| 0 | run complete; report written (whether the gate passed is in the report, not the exit code) |
| 1 | run finished with batches not tried (overload, billing or refusal stop) or errors; resume with `--resume` |
| 3 | not approved, or no terminal: nothing sent |
| 6 | stopped at the amount the console approved; finished batches are saved, resume with `--resume` |
| 7 | a key variable is missing, the label definitions are not confirmed (`owner_confirmed`), or `--resume` changes the run's set-up: nothing sent. Or a test request was refused: only the test requests were sent |
| 130 | interrupted; finished batches are saved |

## `crawler eval judge label`

Runs both classifiers over the index items whose row in `labels.yaml` nobody has confirmed. It records combined high-confidence verdicts, and queues the rest for the [review page](review-page.md). An item with no row yet is left out and counted in the plan; `crawler eval dump` adds rows. Pages are read under the same limits as for `benchmark`, from unapproved sources too (FR-002, owner decision 2026-12-29).

A person approves the plan at the terminal: this command has no console approval. The files are in `results/crawler/evals/judge/judge-label_<time>/`; `labelling.json` there says what was recorded, what waits and why. Labels are written once, at the end, so an interrupted run records nothing until it is resumed.

| Flag | Default | Meaning |
|---|---|---|
| `--gate REPORT_JSON` | required | a benchmark `report.json` |
| `--carry-over any\|family\|exact` | `any` | FR-023 |
| `--exam ID` | all | restrict to one exam |
| `--spot-rate P` | 0.10 | share of judge-recorded labels in the spot-check (FR-028) |
| `--spot-min N` | 30 | spot-checks needed before the stop rule can fire |
| `--overturn-limit P` | 0.05 | overturn rate above which the judge stops recording |
| `--spot-seed S` | fixed | seed of the sample, so it is reproducible |
| model, batch, page, timeout and resume flags | as above | `--resume` takes a labelling run only |

**Refusals** (nothing is recorded; verdicts still go to the run's report, so they stay usable as advice):
- the gate report didn't pass (`passed: false`): the message names the failing checks;
- carry-over doesn't allow the chosen models: the message names the measured and the chosen models;
- the stop rule is in force (FR-028): the message says a new passing benchmark is needed;
- the benchmark used other label rules (`definitions.yaml`) than today's, or a newer benchmark has passed: the message says which.

These are checked before the plan is printed, so the person approving the spend sees that nothing will be recorded, and again when the labels are written.

Exit codes as for `benchmark`, plus 9 = the run completed but recorded nothing because the gate, the carry-over setting or the stop rule refused it (advice only). Code 9 is new (`EXIT_ADVICE_ONLY` in `crawler/evals/recall/cli.py`); 4 stays `EXIT_BUSY`.

## `crawler eval judge review`

Prints the state of the [review page](review-page.md) as one JSON object on stdout. Free: no model, no web request.

| Flag | Default | Meaning |
|---|---|---|
| `--save` | off | first read one save (JSON) from standard input and write it |
| `--spot-rate`, `--spot-min`, `--overturn-limit`, `--spot-seed` | as for `judge label` | the spot-check and the stop rule |
| `--dumps DIR` | the recordings | as for `benchmark` |

Exit codes: 0 = printed, and saved if asked; 2 = a flag or the save is malformed; 7 = refused, nothing written (labels changed since they were loaded, an item not in that view, recordings missing or damaged). Everything but the JSON goes to stderr.

`crawler eval label --web` is unchanged: it confirms the rule's suggestions, with no judge involved.
