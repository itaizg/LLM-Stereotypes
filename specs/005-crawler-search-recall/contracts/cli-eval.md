# Contract: `crawler eval` subcommands

All of these are subcommands of the existing `crawler` CLI (`crawler/cli.py`).

Exit codes keep spec 003's meanings ([cli.md](../../003-crawler-agent/contracts/cli.md))
and add two codes for evals only, so a caller never reads one cause as another:
- `0`: ok;
- `1`: failed (unexpected error);
- `2`: usage error;
- `3`: budget not approved (as in spec 003/004);
- `4`: busy: another isolated eval holds the eval lock (as spec 003's run lock);
- `7`: a precondition failed, such as missing recordings, unconfirmed labels, no blob
  store, a Common Crawl count over the limit, or a manifest mismatch (eval only);
- `8`: the eval ran and found a regression against the baseline (eval only).

Codes 5 and 6 keep spec 003's meanings and are not used by eval commands.

Keys come from env only and are never printed.

| Command | Network | Money | What it does |
|---|---|---|---|
| `crawler eval dump [--exam X] [--only search\|sites\|hubs\|verdicts] [--approve-standing]` | live | search credits and classifier calls | Records plain searches (with Brave page 2), site candidate lists (operator queries, sitemaps, Common Crawl) for each official domain, hubs, robots outcomes and verdicts (research R14, R15). It asks for budget approval first, showing: plain queries per provider, operator queries (3 per domain), Common Crawl requests (2 per domain), and the upper bound on classifier calls with its cost (research R14). It exits 7 if the Common Crawl count exceeds the per-run limit. `--only hubs` records the hub set selected from confirmed labels: their links, robots outcomes and the verdicts of their files. It is the network step after labelling (quickstart step 3). A refresh never touches `expected.yaml`. It runs isolated (R16), stages its output and publishes it to `crawler/evals/dumps/` as one generation ([recordings.md](recordings.md) rules 4 and 6). |
| `crawler eval label [--exam X] [--web [--port N]]` | none | none | TTY loop over unconfirmed labels. The keys are `y`, `e`, `h`, `i`, `s` and `q`. It saves after each key, under the dumps lock ([recordings.md](recordings.md) rule 6). Every value it prints (URL, title, anchor) goes through `printable()`, which escapes control characters, ANSI escape sequences and bidi overrides, so a crafted URL cannot drive the terminal; the recording keeps the original. With `--web` it serves a page on `127.0.0.1` instead (default port 8765): 25 rows at a time, the suggestion pre-selected, one locked write per saved page. The page inserts every value as text under a strict CSP, refuses any `Host` but loopback, and a write needs the per-run token. It makes no request and spends nothing. |
| `crawler eval hubs [--export FILE \| --import FILE]` | none | none | Selects the hub set from confirmed `hub` labels (FR-005a) and lists the hubs still missing a recording, with the `crawler eval dump --only hubs` command that records them. `--export` writes the expected files to a new file for a person to edit, and `--import` checks that file and saves it as `expected.yaml`; it is refused (exit 7) when it is not valid or when `expected.yaml` changed after the export. It never starts an editor or any other program, and makes no request itself. |
| `crawler eval e0 [--online] [--exam X] [--misses]` | default: none. `--online`: model | `--online`: yes | Validator accuracy on verified real files (research R17). Its files are only those the exam pipeline already holds for **approved** sources, in the local blob store; E0 never downloads a file. By default it is offline and replays the real classifier's cached predictions from the last `--online` run (research R17). `--online` calls the real classifier and refreshes that cache. It exits 7 if there is no blob store, or no cache for a baseline run. |
| `crawler eval e1 [--allow-unlabelled]` | none | none | Prints E1Metrics. Exits 7 if any hit counted is unconfirmed, unless `--allow-unlabelled` is given. With it, unconfirmed hits are counted as `unlabelled` (never relevant), the result is marked `labels_complete: false`, and `report --write-baseline` refuses it. |
| `crawler eval e2` | none | none | Prints E2Metrics. |
| `crawler eval e3 [--online [--runs N]] [--live]` | replay: none. `--online`: model. `--live`: full | `--online`, `--live`: yes | Replay (default) uses the scripted policy. `--online` uses the real model over the recorded web (FR-008e). `--live` is a real `crawler run` with `sat past papers` on `configs/simple_run.yaml`. The paid modes ask for budget approval. |
| `crawler eval report [--baseline] [--write-baseline]` | none | none | Runs E1–E3 replay, and E0 offline when the blob store exists, and prints a table with each metric's baseline value, current value and delta. Exits 8 on a regression. `--write-baseline` rewrites `baseline.json`, and only when nothing regressed. |

**Output.** Each command prints a compact table to stdout. With `--json`, it writes the
EvalResult as JSON instead. Reports also go to
`results/crawler/evals/<YYYYMMDD-HHMMSS>/`, which is gitignored.

**CI.** No CLI call is needed. The pytest modules call the same functions as `e1`, `e2`,
`e3` and `report --baseline`. E0 is not in CI, because its files are not committed.

**Isolation.** `dump`, `e0 --online` and `e3 --live` run with `refresh`, `NullMemory`
and the `crawler_eval` schema (research R16). They never touch the review queue, URL
status or memory of real runs. Only one of them runs at a time: each takes the Postgres
advisory lock `crawler_eval` before it truncates the schema, and holds it until it
ends. A second one exits 4 (busy) with "another eval is running" and touches nothing.

**Replaced, if it has landed.** `crawler/evals/structure.py` is an uncommitted prototype
on `crawler-agent-mission`, not on `main`. If it is committed before E0, its
`python -m crawler.evals.structure` entry point becomes `crawler eval e0` and the module
is removed with its tests moved. Otherwise there is nothing to replace.
