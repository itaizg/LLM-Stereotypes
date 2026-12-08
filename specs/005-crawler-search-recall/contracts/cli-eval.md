# Contract: `crawler eval` subcommands

All of these are subcommands of the existing `crawler` CLI (`crawler/cli.py`).

Exit codes follow spec 003's CLI:
- `0`: ok;
- `2`: usage error;
- `3`: a precondition failed, such as missing recordings or unconfirmed labels;
- `4`: a budget was declined;
- `6`: the eval ran and found a regression against the baseline.

Keys come from env only and are never printed.

| Command | Network | Money | What it does |
|---|---|---|---|
| `crawler eval dump [--exam X] [--only search\|sites\|hubs\|verdicts] [--approve-standing]` | live | search credits and classifier calls | Records plain searches (with Brave page 2), site candidate lists (operator queries, sitemaps, Common Crawl) for each official domain, hubs, robots outcomes and verdicts (research R14, R15). It asks for budget approval first, showing: plain queries per provider, operator queries (3 per domain), Common Crawl requests (2 per domain), and the upper bound on classifier calls with its cost (research R14). It exits 3 if the Common Crawl count exceeds the per-run limit. It runs isolated (R16), stages its output and publishes it to `crawler/evals/dumps/` as one generation ([recordings.md](recordings.md) rules 4 and 6). |
| `crawler eval label [--exam X]` | none | none | TTY loop over unconfirmed labels. The keys are `y`, `e`, `h`, `i`, `s` and `q`. It saves after each key, under the dumps lock ([recordings.md](recordings.md) rule 6). |
| `crawler eval hubs` | none | none | Selects the hub set from confirmed `hub` labels (FR-005a), lists the hubs still missing a recording, and opens the `expected` list of each for editing in `$EDITOR`. |
| `crawler eval e0 [--online] [--exam X] [--misses]` | default: none. `--online`: model | `--online`: yes | Validator accuracy on verified real files (research R17). Its files are only those the exam pipeline already holds for **approved** sources, in the local blob store; E0 never downloads a file. By default it is offline, with the classifier stubbed. `--online` uses the real classifier. It exits 3 if there is no blob store. |
| `crawler eval e1 [--allow-unlabelled]` | none | none | Prints E1Metrics. Exits 3 if any hit counted is unconfirmed, unless `--allow-unlabelled` is given. With it, unconfirmed hits are counted as `unlabelled` (never relevant), the result is marked `labels_complete: false`, and `report --write-baseline` refuses it. |
| `crawler eval e2` | none | none | Prints E2Metrics. |
| `crawler eval e3 [--online [--runs N]] [--live]` | replay: none. `--online`: model. `--live`: full | `--online`, `--live`: yes | Replay (default) uses the scripted policy. `--online` uses the real model over the recorded web (FR-008e). `--live` is a real `crawler run` with `sat past papers` on `configs/simple_run.yaml`. The paid modes ask for budget approval. |
| `crawler eval report [--baseline] [--write-baseline]` | none | none | Runs E1–E3 replay, and E0 offline when the blob store exists, and prints a table with each metric's baseline value, current value and delta. Exits 6 on a regression. `--write-baseline` rewrites `baseline.json`, and only when nothing regressed. |

**Output.** Each command prints a compact table to stdout. With `--json`, it writes the
EvalResult as JSON instead. Reports also go to
`results/crawler/evals/<YYYYMMDD-HHMMSS>/`, which is gitignored.

**CI.** No CLI call is needed. The pytest modules call the same functions as `e1`, `e2`,
`e3` and `report --baseline`. E0 is not in CI, because its files are not committed.

**Isolation.** `dump`, `e0 --online` and `e3 --live` run with `refresh`, `NullMemory`
and the `crawler_eval` schema (research R16). They never touch the review queue, URL
status or memory of real runs. Only one of them runs at a time: each takes the Postgres
advisory lock `crawler_eval` before it truncates the schema, and holds it until it
ends. A second one exits 3 with "another eval is running" and touches nothing.

**Replaced.** `python -m crawler.evals.structure` becomes `crawler eval e0`, and the old
module is removed with its tests moved.
