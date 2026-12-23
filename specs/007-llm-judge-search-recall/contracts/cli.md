# Contract: `crawler eval judge` commands

Registered under the existing `crawler eval` CLI (`crawler/evals/recall/cli.py`). Each command logs progress to the console and to `run.log` (constitution logging rule).

## `crawler eval judge benchmark`

Runs both classifiers over the reference labels, computes the report, and records nothing in `labels.yaml`.

| Flag | Default | Meaning |
|---|---|---|
| `--model-a NAME` | required | Gemini model (key `GEMINI_API_KEY`) |
| `--model-b NAME` | required | second-provider model (key `OPENAI_API_KEY`) |
| `--batch-tokens N` | 30000 | prompt-size cap, estimated (research R5) |
| `--batch-items N` | 40 | item cap per request |
| `--excerpt-chars N` | 2000 | page text per item |
| `--high-target P` | 0.95 | FR-020 target, on the measured value (interval shown) |
| `--recall-floor P` | 0.90 | gate (c) |
| `--stability-items N` | 120 | FR-022 re-run size (0 turns it off; the report then says so) |
| `--timeout S` | 120 | read timeout per request (the settings note, FR-017, may change the default) |
| `--temperature-a X`, `--temperature-b X` | 0 | per-classifier temperature; `none` leaves it out of the request (some models ignore it or accept only their default). Recorded in `plan.json` and the report |
| `--resume RUN_DIR` | – | skip batches already in that run's `verdicts.jsonl` |
| `--dumps DIR` | `crawler/evals/dumps` | |
| `--pages-only` | off | fetch and cache page excerpts, send nothing to a model (no spend); it still asks to proceed, see below |
| `--fetch-rate R` | 1 | page requests per second per host; a robots.txt crawl-delay wins when longer |
| `--fetch-hosts N` | 4 | hosts fetched at once |

**Before any request** it prints the plan: both models, the endpoints' hosts, the number of requests per provider, the batch limits, the item count and the key variable names (never values). It then asks `Approve this spend? [y/N]`.

With `--pages-only` it prints a different plan (host count, page-request count, fetch rate) and asks `Proceed with <n> page requests to <h> hosts? [y/N]`. There is no spend approval, because nothing is sent to a model; no terminal gives exit 3.

**Exit codes**

| Code | Meaning |
|---|---|
| 0 | run complete; report written (whether the gate passed is in the report, not the exit code) |
| 1 | run finished with batches not tried (overload stop) or errors; resume with `--resume` |
| 3 | not approved, or no terminal: nothing sent |
| 7 | a key variable is missing, or the label definitions are not confirmed (`owner_confirmed`): nothing sent |
| 130 | interrupted; finished batches are saved |

## `crawler eval judge label`

Runs both classifiers over unconfirmed index items. It records combined high-confidence verdicts, and queues the rest.

| Flag | Default | Meaning |
|---|---|---|
| `--gate REPORT_JSON` | required | a benchmark `report.json` |
| `--carry-over any\|family\|exact` | `any` | FR-023 |
| `--exam ID` | all | restrict to one exam |
| `--spot-rate P` | 0.10 | share of judge-recorded labels in the spot-check (FR-028) |
| `--spot-min N` | 30 | spot-checks needed before the stop rule can fire |
| `--overturn-limit P` | 0.05 | overturn rate above which the judge stops recording |
| `--spot-seed S` | fixed | seed of the sample, so it is reproducible |
| model, batch, timeout and resume flags | as above | |

**Refusals** (nothing is recorded; verdicts still go to the run's report, so they stay usable as advice):
- the gate report didn't pass (`passed: false`): the message names the failing checks;
- carry-over doesn't allow the chosen models: the message names the measured and the chosen models;
- the stop rule is in force (FR-028): the message says a new passing benchmark is needed.

Exit codes as for `benchmark`, plus 9 = the run completed but recorded nothing because the gate, the carry-over setting or the stop rule refused it (advice only). Code 9 is new (`EXIT_ADVICE_ONLY` in `crawler/evals/recall/cli.py`); 4 stays `EXIT_BUSY`.

## `crawler eval label --web` (extended)

The existing command, extended with the queue, recorded, spot-check, check-reference and report views ([review-page.md](review-page.md)). `--judge-run RUN_DIR` points it at the run whose verdicts and report it shows; default: the latest run under `results/crawler/evals/judge/`. It also takes `--spot-rate`, `--spot-min`, `--overturn-limit` and `--spot-seed`, with the same defaults as `judge label`.
