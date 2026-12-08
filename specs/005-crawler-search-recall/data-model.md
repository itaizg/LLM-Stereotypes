# Data Model: Crawler Search Recall

These are the entities from the [spec](spec.md#key-entities), as Pydantic models in
`crawler/evals/recall/recordings.py` (recordings and results) and `crawler/contracts.py`
(runtime changes). The file formats are in [contracts/recordings.md](contracts/recordings.md).

URL identity everywhere is `normalise_url(url)` from `crawler/contracts.py`.

## Recordings (committed, under `crawler/evals/dumps/`)

### Query

| Field | Type | Rule |
|---|---|---|
| `id` | str | A slug, unique in the set, for example `sat-01` |
| `exam` | str | A catalog exam id (`pipeline/catalog.yaml`) |
| `lang` | str | BCP-47 code, matching `WebSearchInput.lang` |
| `text` | str | 2–200 characters, a plain query |

The **Query set** is `queries.yaml`, which holds `version` (int) and `queries` (a list).
It has about 3 queries per catalog exam (FR-001).

### SearchDump

| Field | Type | Rule |
|---|---|---|
| `query_id` | str | → Query.id |
| `provider` | `tavily` \| `brave` | |
| `page` | int | 1 or 2. Tavily is page 1 only (research R1) |
| `recorded_at` | datetime (UTC) | |
| `more_results_available` | bool | Brave's flag, false for Tavily |
| `hits` | list[DumpHit] | ≤20 per page |

**DumpHit**: `url` (str), `title` (str, ≤ `TITLE_MAX`, sanitised), and `rank` (int ≥1,
global across pages, so page 2 starts at 21).

### HitLabel

| Field | Type | Rule |
|---|---|---|
| `exam` | str | The key is (exam, normalised URL) |
| `url` | str | Normalised |
| `label` | `exam_file` \| `hub` \| `irrelevant` | |
| `suggested` | same enum | The rule's suggestion, kept for the correction rate |
| `confirmed` | bool | Only `true` counts in E1 (FR-003a) |
| `confirmed_at` | datetime \| null | |

A label has three states: absent (`unlabelled`), suggested (`confirmed: false`) and
confirmed. A confirmed label can be changed only by the `label` command or by hand edit,
and either change is visible in review.

### HubRecording

| Field | Type | Rule |
|---|---|---|
| `url` | str | The hub page |
| `exam` | str | |
| `source` | `anchor` \| `e1_label` | Anchors are the two College Board pages (FR-005a) |
| `rank` | int \| null | Best rank across queries and providers, for E1-sourced hubs |
| `status` | int \| null | HTTP status when recorded. Null when robots blocked it |
| `outcome` | `ok` \| `blocked` \| `unreachable` | 403 and robots-disallowed give `blocked` (FR-020) |
| `links` | list[(url, anchor)] | Outbound links only. Anchor ≤ `TITLE_MAX` |
| `expected` | list[ExpectedFile] | Filled in by the person |
| `children` | list[str] | URLs of hop-1 hubs that are recorded too |
| `recorded_at` | datetime | |

**ExpectedFile**: `url`, `role` (`paper` \| `key`), and `hop` (0 or 1).

**Rules:**
- Hubs are selected by up to 5 per exam, from confirmed `hub` labels, best rank first.
- The two anchors are always present.
- Children are recorded so that E2 and E3 can follow one hop.

### RecordedVerdict

| Field | Type | Rule |
|---|---|---|
| `url` | str | Normalised |
| `recorded_at` | datetime | |
| `reachable` | CheckResult | From the probe |
| `status` | int \| null | |
| `content_type` | str \| null | |
| `size_bytes` | int \| null | unit: bytes |
| `robots_allowed` | bool | |
| `kind` | Kind \| null | `pdf` or `web_page`. Null if the URL was never sampled |
| `downloadable` | CheckResult | |
| `item_count` | int ≥0 | |
| `choice_counts` | tuple[int, ...] | |
| `pages_read` | int ≥0 | |
| `page_type`, `page_type_confidence` | str, float | What the classifier returned |
| `language`, `language_confidence` | str, float | |
| `key_status` | KeyStatus | |
| `reason` | ReasonCode \| null | |
| `content_hash` | str \| null | |
| `verdict` | `passed` \| `failed` \| `blocked` | The proposal status the run would give |

No title, text or bytes are stored (FR-021).

### SiteCandidateList

| Field | Type | Rule |
|---|---|---|
| `exam` | str | |
| `domain` | str | A catalog domain, or one chosen during a run |
| `source` | `operator_brave` \| `operator_tavily` \| `sitemap` \| `commoncrawl` | |
| `recorded_at` | datetime | |
| `total_listed` | int ≥0 | Everything the method listed, before the relevance filter |
| `crawl_id` | str \| null | Common Crawl crawl id, such as `CC-MAIN-…`. Null for other sources |
| `candidates` | list[(url, title \| null)] | Only those passing `looks_relevant`. Sitemaps and Common Crawl give no titles |

Candidates are labelled like dump hits (HitLabel, keyed by exam and URL), so E1 counts
them the same way. Brave page-2 dumps stay as SearchDump with `page: 2`, for the page-2
gain (research R8).

### RobotsOutcome

`host` → `allowed_paths` and `disallowed_paths` for the recorded URLs only, plus
`recorded_at`. E3's fake web serves a robots.txt built from these.

### VerifiedFile (E0 gold, local, never committed)

| Field | Type | Rule |
|---|---|---|
| `exam` | str | |
| `edition_id` | str \| null | From the ledger. Null for live-set and E2 files |
| `role` | `paper` \| `key` \| `index_page` \| `negative` | Verified by a person |
| `url` | str | Normalised |
| `sha256` | str | The blob store key |
| `content_type` | str | Served back to the tool as recorded |
| `origin` | `ledger` \| `live_set` \| `e2_expected` | |
| `expected_language` | str \| null | From the catalog exam |
| `edition_papers` | list[str] | For `index_page` only: that edition's approved paper URLs, which harvest must include |

The gold list (URL, sha256, role) is derived on each E0 run. Its hash is E0's
`recordings_version`.

## Results (local; the baseline is committed)

### EvalResult

| Field | Type |
|---|---|
| `eval` | `e0` \| `e1` \| `e2` \| `e3` |
| `mode` | `replay` \| `live` \| `online` |
| `recordings_version` | str (hash of the dumps tree) |
| `ran_at` | datetime |
| `metrics` | E0Metrics \| E1Metrics \| E2Metrics \| E3Metrics |

**E0Metrics**: per (exam, role), `files`, `matched`, `misses`, and `miss_reasons`
(reason code → count). Overall:
- `paper_recall`;
- `key_false_pass_rate` and `index_false_pass_rate`;
- `negative_false_pass_rate`;
- `language_accuracy`;
- `key_located_rate`, the share of papers with a key located;
- `index_harvest_recall`, the share of an index page's edition papers found in its links;
- `classifier`: `stubbed` offline, `live` online.

Misses list URL, role, reason, `item_count` and `choice_counts`, never text.

**E1Metrics**: per (query, provider), the counts of `exam_file`, `hub`, `irrelevant` and
`unlabelled` hits. Per query, `merged_unique_relevant`, plus `ceiling` when a provider
returned fewer hits than its maximum. Per exam and per provider, totals. Also
`suggestion_corrections` (int) and `suggestion_correction_rate`.
Per exam and domain, for each method (`plain_tavily`, `plain_brave`, `brave_page2`,
`operator`, `sitemap`, `commoncrawl`):
- `relevant` and `unique_gain`, meaning relevant URLs no other method found;
- `verified_found`, out of the exam's VerifiedFiles plus E2 expected files.

Also `all_methods` (`relevant`, `verified_found`, `verified_share`).

**E2Metrics**: per hub, `expected`, `harvested`, `true_positive`, `recall`, `precision`,
`by_hop` (counts at hops 0 and 1) and `outcome`. Overall, `recall` and
`precision` over hubs that are not blocked, and a `blocked` list.

**E3Metrics**: `found`, `harvested_files`, `hubs_queued`, `checked`, `fetches`,
`proposals`, `passed`, `keys_located`, `mismatch`, `unrecorded`, `turns`, `queries`,
`cost_usd`, `wall_s`, `bytes_per_passed`, `cost_usd_per_passed` and `wall_s_per_passed`.
In online mode with `--runs N` there is one set per run, plus the min, median and max.

### Baseline

`baseline.json` holds `{e0, e1, e2, e3}` EvalResults, E1–E3 in replay mode and E0 in
offline mode, plus a `direction` map
for each metric (`higher_is_better` or `lower_is_better`). The CI tests use that map to
decide what counts as a regression (research R13). CI checks E1–E3, and
`crawler eval report` also checks E0 locally (research R17).

## Runtime changes (`crawler/contracts.py`, `crawler/runstate.py`)

| Change | Where | Why |
|---|---|---|
| `UrlsInput { urls: list[str] (1..BATCH_MAX_URLS) }` | contracts | `check_urls` input (R9) |
| `CheckEntry { url, probe, sample, error }`, `CheckBatch = tuple[CheckEntry, ...]` | contracts | One fetch per URL, per-URL outcomes (R9) |
| `WebSearchInput.site: str \| None` | contracts | Site discovery (R15) |
| `SearchHit.source: tavily \| brave \| sitemap \| commoncrawl`, and `SearchResult.by_source` | contracts | R15 |
| `RunState.fetches: int` | runstate | SC-007a |
| Eval store: schema `crawler_eval`, and `RunState` built with `refresh=True` and `NullMemory` | cli / evals | Eval isolation (R16) |
| `TicketInput` gains `depth: int = 0` (0 or 1) | contracts | Hop limit (R7). `found_on` already exists |
| `Harvest { files: tuple[HarvestedFile, ...], hubs: tuple[str, ...] }` | `crawler/harvest.py` | R4 |
| `RunState.search_log: list[SearchLogEntry]` | runstate | FR-012 |
| `RunState.stage_counts()`, giving the `stages` dict | runstate | FR-013 |

The proposal and the handoff ticket are unchanged. Spec 003's data model gets these rows
before the code merges.
