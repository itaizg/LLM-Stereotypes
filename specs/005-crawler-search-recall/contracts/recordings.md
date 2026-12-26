# Contract: recordings under `crawler/evals/dumps/`

Every file is UTF-8. Git holds `queries.yaml`, `MANIFEST.json`, `baseline.json` and the
README; the other files are kept in the private bucket under their SHA-256 and restored
with `pipeline data pull` (amended 2026-12-25, `docs/data-storage.md`). The models are in [../data-model.md](../data-model.md).
A loader that meets an unknown field or a missing required field fails at load time.

```text
crawler/evals/dumps/
├── queries.yaml                       # Query set (version + queries)
├── search/<query_id>.<provider>.p<page>.json   # SearchDump (Brave p2 kept for the page-2 gain)
├── sites/<exam>/<domain>.<source>.json          # SiteCandidateList (operator_brave, operator_tavily, sitemap, commoncrawl); names per rule 7
├── labels.yaml                        # HitLabel list, sorted by (exam, url)
├── hubs/<exam>/<slug>.json            # HubRecording (slug = host + path hash), written by the dump
├── expected.yaml                      # ExpectedFile lists keyed by hub URL; written only by people (`crawler eval hubs`)
├── verdicts.jsonl                     # RecordedVerdict, one per line, sorted by url
├── robots.yaml                        # RobotsOutcome by host
├── verified_index.yaml                # VerifiedIndexEntry: exam, url, role. No hashes of content, no files
├── MANIFEST.json                      # recorded_at, query-set version, sha256 per recording file (not baseline.json)
├── baseline.json                      # Baseline (E0 counts + E1–E3 replay results + directions)
└── .lock                              # lock file for refresh and label writes (gitignored)
```

## Rules

1. **Allowed content (FR-021).** URLs, titles, anchor text, status codes, sizes, page
   counts, hashes, the recorded verdict fields and timestamps. Never snippets, page text,
   question text, file bytes or request headers.
   `tests/crawler/test_no_question_text.py` scans this tree.
   **URLs are redacted before they are written.** `redact_url()` in
   `recordings.py` runs on every URL a writer records: search hits, site candidates, hub
   links, verdicts and the verified index. It:
   - drops userinfo (`user:pass@`) and the fragment;
   - drops query parameters whose name matches a secret pattern, case-insensitively:
     `token`, `access_token`, `id_token`, `auth`, `key`, `apikey`, `api_key`, `sig`,
     `signature`, `secret`, `password`, `passwd`, `session`, `sessionid`, `sid`, `code`,
     `credential`, `jwt`, and every `X-Amz-*`, `X-Goog-*` and `Expires`/`Policy`/
     `Key-Pair-Id` (signed CDN URLs);
   - keeps the scheme, host, path and the other parameters as they are, so a PDF's path
     and filename are never altered.

   A URL whose secret parameters were dropped is marked `redacted: true`. In replay it is
   served by its redacted form. The no-text test also fails on any recorded URL that
   still carries a parameter on the secret list, or userinfo.
2. **Determinism.** Lists are sorted, timestamps are UTC ISO-8601, and JSON uses
   2-space indents with sorted keys, so a re-dump with the same web gives a clean diff.
3. **Versioning.** `MANIFEST.json` hashes every recording file: everything in the tree
   except `baseline.json`, `MANIFEST.json` itself and `.lock`. `recordings_version` in
   eval results is the hash of `MANIFEST.json`. The baseline stores that hash, and the
   manifest never covers the baseline, so writing either one never changes the other's
   input. There is no hash cycle. A loader that finds a file whose hash differs from the
   manifest fails at load time.
4. **Refresh is published as one generation.** `crawler eval dump` writes the new
   `search/`, `sites/`, `hubs/`, `verdicts.jsonl`, `robots.yaml` and
   `verified_index.yaml` into a staging directory beside the tree. It never writes
   `labels.yaml` except through the merge below, and never writes `expected.yaml`, so a
   person's hub expectations survive every refresh. Staging is
   `crawler/evals/.dumps-staging-<timestamp>/`. Nothing in `dumps/` changes while it
   runs. Publishing happens only after every step has finished:
   1. take the lock (rule 6);
   2. re-read the current `labels.yaml` and merge it into the staged one (below);
   3. write the staged `MANIFEST.json` last, over the staged files;
   4. replace each recording path in `dumps/` from staging with `os.replace`, then
      replace `MANIFEST.json` last;
   5. release the lock and delete the staging directory.

   A dump that stops before step 4 leaves `dumps/` untouched, and the stale staging
   directory is deleted at the next dump's start. A stop inside step 4 leaves files that
   do not match `MANIFEST.json`, and the loader refuses them (rule 3), so replay never
   reads a mixed set. The next dump starts over.

   The labels merge:
   - an existing (exam, url) label is kept, confirmed or not, as it is in the current
     file at publish time;
   - a new URL gets a suggestion with `confirmed: false`;
   - labels for URLs no longer present stay, but count nowhere.
5. **Size.** The whole tree should stay under 200 MB. The loader warns above that. A hub
   page keeps every outbound link with its anchor (so a later lexicon change can be
   replayed), and every hop-1 page of a hub is recorded: that is most of the size. Site
   lists keep only relevant URLs, but they keep **every** relevant URL. A list is never
   cut short to save space. `total_listed` counts everything the method listed before
   the relevance filter. If a method itself stopped early (the 50 MB or 50,000-URL
   sitemap limit, the Common Crawl request limit or row cap, a back-off), the list is
   recorded with `complete: false` and `incomplete_reason`, and E1 reports that method
   as incomplete for the domain instead of as complete recall.
6. **One writer at a time.** The dump's publish step, every `crawler eval label` save
   and every `expected.yaml` save from `crawler eval hubs` take an exclusive
   `fcntl.flock` on `dumps/.lock`. A label save writes
   `labels.yaml` to a temporary file and replaces it with `os.replace`. Because the dump
   merges against the labels it re-reads under the lock, a confirmation saved while the
   dump ran is never overwritten by the dump's older copy. `crawler eval label` waits for
   the lock, with a message, while a publish is in progress.
7. **Safe file names.** A domain used in a path must be a hostname: 1–253 characters,
   dot-separated labels of `[a-z0-9-]` (1–63 characters, not starting or ending with
   `-`), converted to lowercase IDNA first. A domain with a port, path, `/`, `\`, `..`,
   `%` or anything else fails validation and is not recorded. `exam` must be a catalog
   exam id. The writer builds the path from those validated parts only, resolves it, and
   refuses to write unless the result is inside the staging directory. Hub slugs are the
   host plus a hash of the path, so no URL path ever becomes a file path. URLs inside the
   files are stored as recorded (after rule 1's redaction), so PDF paths are unchanged.
8. **Not here.** E0's files live in the local blob store, and the content hashes are
   derived per run. Only E0's counts reach `baseline.json`. `verified_index.yaml` holds
   only each verified file's exam, redacted URL and role, so E1 can measure the share of
   verified files each method found, offline in CI (data model, VerifiedIndexEntry).

## Example: SearchDump

```json
{
  "hits": [
    {"rank": 1, "title": "Paper Practice Tests | SAT Suite", "url": "https://satsuite.collegeboard.org/practice/practice-tests/paper"}
  ],
  "more_results_available": true,
  "page": 1,
  "provider": "brave",
  "query_id": "sat-01",
  "recorded_at": "2026-12-09T10:00:00Z"
}
```

## Example: HitLabel (labels.yaml)

```yaml
- exam: sat
  url: https://satsuite.collegeboard.org/media/pdf/sat-practice-test-4-digital.pdf
  label: exam_file
  suggested: exam_file
  confirmed: true
  confirmed_at: 2026-12-09T11:02:00Z
```
