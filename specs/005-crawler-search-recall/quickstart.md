# Quickstart: validate crawler search recall

These run scenarios prove the feature end to end. Formats are in
[contracts/recordings.md](contracts/recordings.md) and commands in
[contracts/cli-eval.md](contracts/cli-eval.md).

## Prerequisites

- `uv sync --locked --extra crawler --extra pipeline`
- Loopback Postgres (`PIPELINE_TEST_DSN`) for E3 replay and the isolated `crawler_eval`
  schema.
- For E0: the pipeline blob store (`.pipeline-data/raw/`) and `pipeline/ledger.jsonl`,
  as produced by the exam pipeline.
- Live steps only: `TAVILY_API_KEY` and `BRAVE_API_KEY` in env.
- `--online` and `--live` only: `ANTHROPIC_API_KEY` in env.

## Step 1: evals first (spec SC-001)

### 1. E0: can the validator be trusted?

The first time, run the paid online mode once, which caches the real classifier's
predictions (about 400 calls; the prompt shows their cost):

```bash
uv run crawler eval e0 --online
```

After that, E0 offline replays those predictions:

```bash
uv run crawler eval e0 --misses
```

Expect, per exam × role (ENEM and the Common Test: paper, key, index_page):
- file counts and matched verdicts;
- paper recall, and the key and index-page false-pass rates;
- language accuracy, key-located rate and index-harvest recall;
- every miss listed with its reason code.

No network is used, and E0 never downloads a file. Its files are the ones the pipeline
stored for approved sources. SAT files join once their sources are approved and the
pipeline acquires them.

### 2. Record

```bash
uv run crawler eval dump
```

The budget prompt shows plain queries per provider, operator queries (3 per domain),
Common Crawl requests (2 per domain, within the limit of 40) and the classifier calls'
upper bound and cost. Approve it. The dump writes to a staging directory and publishes
everything at once at the end. Expect:
- `search/`: plain queries, with Brave page 2.
- `sites/`: per official domain, operator, sitemap and Common Crawl lists, each with its
  `total_listed` and `complete` flag.
- `hubs/`, `verdicts.jsonl`, `robots.yaml`, `verified_index.yaml` and `MANIFEST.json`
  (which does not cover `baseline.json`).
- no recorded URL with a token, signature or key parameter.
- `labels.yaml`, with suggestions marked `confirmed: false`.
- `testbase.co.uk/past-papers/` recorded as `blocked`.

Then check isolation: there are no new rows in the real `crawler_url_status` or
`crawler_proposals`, and the memory is unchanged.

### 3. Label

```bash
uv run crawler eval label
```

Then record the hub set those labels select, with its own budget prompt. This is the
network step for hubs, and it also records the verdicts of their files:

```bash
uv run crawler eval dump --only hubs
```

```bash
uv run crawler eval hubs --export hubs.yaml
```

Fill in each hub's expected files in `hubs.yaml`, then save them as `expected.yaml`:

```bash
uv run crawler eval hubs --import hubs.yaml
```

Later refreshes never change `expected.yaml`. The College Board paper page lists its PDFs at hop 0,
and the landing page lists them at hop 1.

### 4. Measure

```bash
uv run crawler eval e1
```

```bash
uv run crawler eval e2
```

```bash
uv run crawler eval e3
```

Expect:
- **E1:**
  - per query, merged plain-query counts, with Tavily's 20-hit ceiling;
  - per exam and domain, each method's relevant count, unique gain (including
    `brave_page2`) and verified-files found;
  - `all_methods.verified_share`.
- **E2:** before step 2, the paper page shows at most 1 expected file harvested, and the
  landing page shows 0 at hop 1.
- **E3:** found, passed and keys located, with `mismatch: 0` and `unrecorded: 0`.

### 5. Baseline

```bash
uv run crawler eval report --write-baseline
```

Commit `crawler/evals/dumps/`, including `baseline.json` with E0–E3, before any
behaviour change.

### 6. CI check

```bash
uv run pytest tests/crawler -k recall
```

It passes offline. E0 is not part of CI.

## Step 2: each recall change

```bash
uv run pytest tests/crawler
```

```bash
uv run crawler eval report --baseline
```

At least one metric must improve and none may regress (exit 0; a regression exits 8). Paste the delta table
into the PR, then run `--write-baseline` and commit it with the change.

Expected direction per change:
- **Harvest all links:** E2 recall on the paper page rises toward all expected files.
- **`check_urls`:** E3 `turns` falls and `fetches == checked`, so each URL is fetched
  once. E0 is unchanged, since the same checks get the same bytes.
- **One hop:** the landing page's hop-1 count rises in E2, and E3 `found` rises.
- **Site discovery:** E3 `found` and `passed` rise. The verified-files share in E1 is
  what the change makes available to runs.

## Final assessment

1. Replay gate:
   ```bash
   uv run crawler eval e3
   ```
2. Real model over the recorded web, budget approved:
   ```bash
   uv run crawler eval e3 --online --runs 3
   ```
3. Real crawl, isolated, budget approved:
   ```bash
   uv run crawler eval e3 --live
   ```
4. Real classifier on verified files, budget approved:
   ```bash
   uv run crawler eval e0 --online
   ```

Report all of them side by side (SC-006). The target is at least 8 SAT digital
practice-test papers passed with their answer files located, inside the simple budget.

Also check:
- **SC-003 and SC-007a:** the live run's `summary.json` has `searches`, with hit counts
  per method, and `stages`, with `fetches ≤ checked`.
- **Page 2:** look at E1's `brave_page2.unique_gain`, and propose a page-2 change only if
  it is above zero across queries.
- **SC-008:**
  ```bash
  uv run pytest tests/crawler
  ```
  It is fully green, including the existing replay eval and `test_live_set.py`.

**Recording results.** Report only numbers from these executed runs. Where a run has not
happened, the report says so (Constitution: scientific integrity).
