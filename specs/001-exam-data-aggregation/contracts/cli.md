# Contract: `pipeline` CLI

Run it as `pipeline <command>`, the console script, or as `python -m pipeline <command>`.
Every stage can run on its own (FR-018) and is idempotent (FR-019). Every command that
writes holds the pipeline write lock for its whole run, and only one runs at a time
(research R16). `verify status` and `export` only read and take no lock.

## Environment

| Variable | Used by | Notes |
|----------|---------|-------|
| `PIPELINE_DSN` | all DB stages | Postgres connection string of the row-only login; never printed (redacted in errors) |
| `PIPELINE_ADMIN_DSN` | `migrate` | the same for the login that owns the tables ([logins](../../../docs/security.md#database-logins)) |
| `PIPELINE_BLOB_ROOT` | all | `s3://bucket/prefix` or a local path; default `./.pipeline-data` (gitignored) |
| `DATA_BUCKET` | `data`, `discover`, `fetch` | `s3://bucket/prefix`; when set, every file written to a local blob root is also written there |
| `AWS_*` | S3 blob root, `DATA_BUCKET` | standard boto3 credential chain |
| `ANTHROPIC_API_KEY` | `translate` | only when MT calls are needed; a rebuild uses cached responses and needs no key |
| `PIPELINE_TEST_DSN` | tests | local Postgres for tests |

## Global flags

`--catalog PATH` (default `pipeline/catalog.yaml`) and `--ledger PATH` (default
`pipeline/ledger.jsonl`). `--exam X` and `--edition E` limit a stage to one exam or one
edition. Without them, the stage runs on everything in sorted `edition_id` order.

## Commands

| Command | Reads | Writes | Notes |
|---------|-------|--------|-------|
| `migrate` | `schema.sql`, `migrations/`, `grants.sql` | schema, `crawler_eval`, grants | Creates or upgrades the schema and sets what each login may do. The only command that changes the schema; every other one exits 1 when it is missing or old. Safe to repeat. Exits 4 while an eval, a crawl or a pipeline writer runs, 3 when a limited login has more rights than the grants, 1 when one does not exist. |
| `catalog` | catalog.yaml, ledger | `exams`, `exam_editions`, `sources`, `artifacts`, `exam_checks` | Validates first (66 cells, evidence, keys published) and writes nothing if validation fails. |
| `exams` | catalog.yaml | stdout only; no lock, no database | One exam id per line, sorted, then `exams: count=N`. `--exam` and `--edition` are a usage error (exit 2); an unloadable catalog exits 3. Added for orchestration ([spec 002](../../002-airflow-orchestration/contracts/pipeline-cli-additions.md) P1); its `--snapshot V` form arrives with `export`. |
| `data push [--only KIND]` / `data pull` | blob root, crawler recordings, `results/crawler`; `MANIFEST.json` | the bucket / the crawler recordings; no lock, no database | See `docs/data-storage.md`. Refuses (exit 3) recordings that differ from `MANIFEST.json`, and a missing `DATA_BUCKET`. Exits 1 if a file could not be moved. Logs each file to stderr. |
| `candidates [--exam X]` | ledger, catalog.yaml | stdout only; no lock, no database | One line `candidate <source_id> exam=<exam_id> domain=<domain>` per pending candidate (no `review` event yet), sorted by `(exam_id, source_id)`, then `candidates: pending=N`. A candidate appears under every exam whose `domains` list its domain; one whose domain no exam lists any more (removed while it was pending) appears under `exam=-` in the unfiltered listing only. A read that catches a concurrent append is retried briefly before it fails. No URL path or page text is printed. An exam not in the catalog is a usage error (exit 2). Added for orchestration (spec 002 P2). |
| `discover` | catalog seeds | ledger (`candidate` events), blobs (seed pages) | `--add-url URL --edition E` records a `manual` candidate. Off-allowlist links are recorded as `rejected`. Spaces its requests with `fetch` through `host_requests`. |
| `review CANDIDATE_ID --approve --edition E --role ROLE [--published DATE]` / `--reject --reason TEXT` | ledger | ledger (`review` event) | The only way to approve. Shows the URL, domain, and found-on page before writing. `E` may be an edition that catalog.yaml does not have yet, if it is written `{exam}-{year}-{sitting}` for a known exam: `fetch` stores its files, and `catalog` refuses until the edition is added. A review identical to the source's latest one (same decision, edition, role, date, reason) appends nothing (FR-019). An official English version uses `--role english` on the original edition. |
| `fetch [SOURCE_ID…] [--refresh]` | ledger (approved candidates) | blobs (`raw/<sha256>`), ledger (`fetch` events) | Skips sources already fetched unless `--refresh` asks for them again, which is how changed content at a URL is noticed. Naming an unapproved `SOURCE_ID` records `not_approved` and makes no request. Enforces the allowlist, robots.txt, and the rate limit. The write lock means only one request-sending command runs at a time, and the `host_requests` table (data-model.md) carries each host's last request time between commands, so the per-domain interval holds across invocations: the first request of a new `fetch` or `discover` waits out whatever is left of the interval since the previous command's last request. Refusals are recorded, not raised. |
| `extract` | `paper` artifacts, blobs | `questions`, `stimuli`, `extraction_failures` (stage `extract`) | Only for `ingested` editions (FR-004), and only `paper` artifacts: `english` artifacts are read by `translate`, never stored as questions. An edition that yields no questions gets an edition-level failure. `--workers N` (default: CPU count). |
| `key` | key artifacts, `questions` | `answer_keys`, `extraction_failures` (stage `key`) | Re-checks every current key against the question's current choices. Equal-rank keys that disagree become `key_conflict`. |
| `translate` | `questions`, `stimuli`, `english` artifacts, MT cache | `translations`, `extraction_failures` (stage `translate`), blobs (MT responses) | Parses `english` artifacts in memory and pairs them with the original edition (research R10). `--offline` makes an uncached request a hard error (exit 1) naming the subject ID, with no API call. |
| `verify draw --exam X --seed S [--kind handcheck\|translation --language L]` | `questions_flat` | private CSV under `<blob root>/review/` | `min(50, N)` per exam or `min(30, N)` per language (FR-024). After a failure, it also adds the previously failed questions (research R14). Refuses a seed already recorded for that exam. |
| `verify record CSV` | the filled CSV, current `questions` and keys | ledger (`handcheck` or `translation_review` event) | Stores IDs, hashes, key labels, verdicts, and scores; never text. Under the lock, it refuses (exit 3) a seed already recorded for the exam, or a CSV whose hashes no longer match the current questions. |
| `verify status [--exam X]` | `exam_checks` | stdout | `unchecked`, `verified`, or `unverified` per exam |
| `snapshot` | catalog, ledger, all tables | `catalog`'s tables (it runs `catalog` first), `snapshots/<version>/…`, `snapshots` row, `pipeline/fingerprints.txt` | Refuses (exit 3) dirty pipeline code or any `integrity_violations` row. Running `catalog` first means hand-checks recorded since the last `catalog` are included. Prints `snapshot: unchanged (snap-NNNN)` and writes nothing when `content_sha256` equals the latest published one (FR-019). Fails if the Parquet row counts differ from the transaction counts (FR-021). `manifest.json` is written last; a failed run leaves no manifest, and a retry reuses the version (research R11). |
| `export --exam X --eligible --snapshot V [--out PATH]` | `snapshots/V/questions_flat.parquet`, `snapshots/V/exam_status.parquet` | `questions.json` (default `exports/<exam>/questions.json`, gitignored) | `--eligible` is required. A non-eligible export is not implemented (YAGNI). Refuses (exit 3) an exam that `exam_status.parquet` marks `unverified`, and fails if the exam is missing from that file. Prints the count of questions with answers beyond D (research R3). |
| `rebuild` | catalog, ledger, blobs | everything, in stage order, into the schema given by `--schema` | Runs `catalog → extract → key → translate --offline`, then prints per-question content-hash differences against `--compare-schema` if one is given (FR-020). It only calls the stage functions in order, so it lives in `__main__.py` with the rest of the dispatch, not in a stage module. |

`python -m pipeline.corpus` (the guard) is separate on purpose: it needs only the standard
library and PyYAML, so pre-commit and CI can run it without the `pipeline` extra.

`python -m pipeline.corpus [PATH…]` takes optional paths. With none, it behaves as above:
it checks tracked files and the samples allowlist. With paths, it also scans every regular
file under them, tracked or not, for corpus text only (the allowlist and binary-suffix
rules apply to tracked files only), and exits 3 on any hit. A path that does not exist
exits 2, so a typo cannot pass by scanning nothing. It is how [spec 002](../../002-airflow-orchestration/contracts/pipeline-cli-additions.md)
(P4) checks Dagster's run storage.

## Exit codes

| Code | Meaning |
|------|---------|
| 0 | success (including "nothing to do") |
| 1 | unexpected error |
| 2 | usage error |
| 3 | integrity refusal: catalog validation failed, exam `unverified` on export, snapshot count mismatch, `integrity_violations` rows or dirty pipeline code at snapshot, guard hit, seed reuse, or a stale hand-check CSV |
| 4 | another pipeline command holds the write lock; nothing was written (research R16) |

## Output

Each stage ends with one summary line, for example
`extract: editions=12 inserted=840 updated=0 deleted=0 failures=+3/-0`. A re-run on
unchanged inputs prints all zeros, which the idempotence tests check. No question text is
written to stdout or logs. The read-only listings print their lines first and end with
`exams: count=N` or `candidates: pending=N`.
