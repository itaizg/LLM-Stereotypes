# Contract: recordings under `crawler/evals/dumps/`

Every file is UTF-8 and committed. The models are in [../data-model.md](../data-model.md).
A loader that meets an unknown field or a missing required field fails at load time.

```text
crawler/evals/dumps/
├── queries.yaml                       # Query set (version + queries)
├── search/<query_id>.<provider>.p<page>.json   # SearchDump (Brave p2 kept for the page-2 gain)
├── sites/<exam>/<domain>.<source>.json          # SiteCandidateList (operator_brave, operator_tavily, sitemap, commoncrawl)
├── labels.yaml                        # HitLabel list, sorted by (exam, url)
├── hubs/<exam>/<slug>.json            # HubRecording (slug = host + path hash)
├── verdicts.jsonl                     # RecordedVerdict, one per line, sorted by url
├── robots.yaml                        # RobotsOutcome by host
├── MANIFEST.json                      # recorded_at, query-set version, sha256 per file
└── baseline.json                      # Baseline (E0 counts + E1–E3 replay results + directions)
```

## Rules

1. **Allowed content (FR-021).** URLs, titles, anchor text, status codes, sizes, page
   counts, hashes, the recorded verdict fields and timestamps. Never snippets, page text,
   question text, file bytes or request headers.
   `tests/crawler/test_no_question_text.py` scans this tree.
2. **Determinism.** Lists are sorted, timestamps are UTC ISO-8601, and JSON uses
   2-space indents with sorted keys, so a re-dump with the same web gives a clean diff.
3. **Versioning.** `MANIFEST.json` hashes every file. `recordings_version` in eval
   results is the hash of `MANIFEST.json`, so a baseline always names the recordings it
   came from.
4. **Refresh.** `crawler eval dump` rewrites `search/`, `sites/`, `hubs/`, `verdicts.jsonl`,
   `robots.yaml` and `MANIFEST.json`. It merges into `labels.yaml`:
   - an existing (exam, url) label is kept;
   - a new URL gets a suggestion with `confirmed: false`;
   - labels for URLs no longer present stay, but count nowhere.
5. **Size.** The whole tree should stay under 2 MB. The loader warns above that. Site
   lists keep only relevant URLs, so a sitemap with thousands of entries records its
   total count and a short list.
6. **Not here.** E0's verified files and gold list live in the local blob store and are
   derived per run. Only E0's counts reach `baseline.json`.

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
