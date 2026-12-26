# Data Model: Crawler Search Recall

These are the entities from the [spec](spec.md#key-entities), as Pydantic models in
`crawler/evals/recall/recordings.py` (recordings and results) and `crawler/contracts.py`
(runtime changes). The file formats are in [contracts/recordings.md](contracts/recordings.md).

URL identity everywhere is `normalise_url(url)` from `crawler/contracts.py`. Every URL a
recording holds is also passed through `redact_url()` before it is written: secret query
parameters and userinfo are dropped, and the path is kept
([recordings.md](contracts/recordings.md) rule 1).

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

**DumpHit**: `url` (str, redacted), `title` (str, ≤ `TITLE_MAX`, sanitised), `rank`
(int ≥1, global across pages, so page 2 starts at 21), and `redacted` (bool).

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
| `children` | list[str] | URLs of hop-1 hubs that are recorded too |
| `recorded_at` | datetime | |

**Expected files** live apart from the recording, in `dumps/expected.yaml`: a map from
hub URL to a list of **ExpectedFile** (`url`, `role` (`paper` \| `key`), and `hop`
(0 or 1)). People write that file through `crawler eval hubs`; the dump never writes it,
so a refresh cannot erase the ground truth. Expectations for a hub that is no longer
recorded stay, but count nowhere.

**Rules:**
- Hubs are selected by up to 5 per exam, from confirmed `hub` labels, best rank first.
  They are recorded by `crawler eval dump --only hubs`, run after labelling, so the
  selection is known before the network step (quickstart step 3).
- The two anchors are always present.
- Children are recorded so that E2 and E3 can follow one hop.

### RecordedVerdict

| Field | Type | Rule |
|---|---|---|
| `url` | str | Normalised |
| `recorded_at` | datetime | |
| `stage` | `gate` \| `probe` \| `sampled` | How far validation got |
| `reachable` | CheckResult \| null | From the probe. Null when a gate refused before any request |
| `status` | int \| null | |
| `content_type` | str \| null | |
| `size_bytes` | int \| null | unit: bytes |
| `robots_allowed` | bool | |
| `kind` | Kind \| null | `pdf` or `web_page`. Null unless `stage = sampled` |
| `downloadable` | CheckResult \| null | Null unless sampled |
| `item_count` | int ≥0 \| null | Null unless sampled |
| `choice_counts` | tuple[int, ...] \| null | Null unless sampled |
| `instruction_hits` | int ≥0 \| null | Instruction phrases the structure check counted. Null unless sampled |
| `pages_read` | int ≥0 \| null | Null unless sampled |
| `page_type`, `page_type_confidence` | str \| null, float \| null | What the classifier returned. Null unless sampled |
| `language`, `language_confidence` | str \| null, float \| null | Null unless sampled |
| `key_status` | KeyStatus \| null | Null unless sampled |
| `links` | list[(url, anchor)] \| null | For a sampled, successful `web_page` only: the files and hubs `harvest` kept. Lets E3 replay harvesting and the hop from any HTML page |
| `reason` | ReasonCode \| null | |
| `content_hash` | str \| null | |
| `verdict` | `passed` \| `failed` \| `blocked` | The proposal status the run would give |

**Validation:** with `stage = gate` or `probe`, every sample field must be null. With
`stage = sampled`, `kind`, `downloadable`, `item_count`, `choice_counts`,
`instruction_hits`, `pages_read`, `page_type`, `language` and `key_status` are required.
A probe-only failure is therefore recorded as it happened, with no invented sample.

No title, text or bytes are stored (FR-021). A verdict is a replay fixture, not evidence:
nothing in approval or the pipeline reads it (research R5).

### SiteCandidateList

| Field | Type | Rule |
|---|---|---|
| `exam` | str | |
| `domain` | str | A hostname, validated and lowercased (recordings rule 7). A catalog domain, or one chosen during a run |
| `source` | `operator_brave` \| `operator_tavily` \| `sitemap` \| `commoncrawl` | |
| `recorded_at` | datetime | |
| `total_listed` | int ≥0 | Everything the method listed, before the relevance filter |
| `complete` | bool | False when the method stopped early: a sitemap size limit, the Common Crawl request limit or row cap, or a back-off |
| `incomplete_reason` | str \| null | Required when `complete` is false |
| `crawl_id` | str \| null | Common Crawl crawl id, such as `CC-MAIN-…`. Null for other sources |
| `candidates` | list[(url, title \| null)] | **Every** URL passing `looks_relevant`, never cut short. Sitemaps and Common Crawl give no titles |
| `rejected_listed` | int \| null | Distinct URLs `looks_relevant` rejected. Null in a list recorded before the sample existed |
| `rejected_sample` | list[(url, title \| null)] | Up to 30 of the rejected URLs, those with the lowest SHA-256, so the draw is random and repeatable. Labelled like candidates; never counted as found |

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
| `edition_id` | str | From the ledger |
| `role` | `paper` \| `key` \| `index_page` | Verified by a person |
| `url` | str | Normalised |
| `sha256` | str | The blob store key |
| `content_type` | str | Served back to the tool as recorded |
| `expected_language` | str \| null | From the catalog exam |
| `edition_papers` | list[str] | For `index_page` only: that edition's approved paper URLs, which harvest must include |

Every VerifiedFile comes from an **approved** source in the pipeline ledger, whose file
the pipeline already stored. E0 never downloads a file (research R17). The gold list
(URL, sha256, role) is derived on each E0 run. Its hash is E0's `recordings_version`.

### VerifiedIndexEntry (committed, `dumps/verified_index.yaml`)

| Field | Type | Rule |
|---|---|---|
| `exam` | str | |
| `url` | str | Normalised and redacted |
| `role` | `paper` \| `key` \| `index_page` | |

Written by `crawler eval dump` from the ledger. It holds no hash and no content, only
what FR-021 allows. E1 reads it in CI as the denominator of `verified_found` and
`verified_share`, so those metrics replay offline. It is in `MANIFEST.json` like every
other recording.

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
- `key_false_pass_rate` and `index_false_pass_rate`, the share that passed as a paper (a
  key not recognised as one, or an incomplete harvest, is a miss but not a false pass);
- `language_accuracy`;
- `key_located_rate`, the share of papers with a key located (`linked_file` or `inline`;
  `likely` is only a hint);
- `index_harvest_recall`, the share of an index page's edition papers found in its links;
- `intervals`: per rate above, its counts and 95% Wilson interval. A rate with nothing to
  measure has none. The interval treats files as independent, but papers of one exam share
  a layout and links share a page, so the real uncertainty is wider;
- `classifier`: `cached` offline (the real classifier's cached predictions), `live`
  online, or `assumed` in the diagnostic mode, which never reaches the baseline;
- `classifier_missing`: files with no cached prediction, left out of every rate.

Misses list URL, role, reason, `item_count` and `choice_counts`, never text.

**E1Metrics**: per (query, provider), the counts of `exam_file`, `hub`, `irrelevant` and
`unlabelled` hits. Per query, `merged_unique_relevant`, plus `ceiling` when a provider
returned fewer hits than its maximum. Per exam and per provider, totals. Also
`suggestion_corrections` (int) and `suggestion_correction_rate`. `intervals` holds the
counts and 95% Wilson interval of that rate and of each exam's `verified_share`.
Per exam and domain, for each method (`plain_tavily`, `plain_brave`, `brave_page2`,
`operator`, `sitemap`, `commoncrawl`):
- `relevant` and `unique_gain`, meaning relevant URLs no other method found;
- `verified_found`, out of the exam's `verified_index.yaml` entries plus E2 expected
  files, all committed;
- `complete` (bool): false when that method's list for the domain is incomplete. Its
  counts are then reported as a lower bound, marked "incomplete", and never as recall.

Also `all_methods` (`relevant`, `verified_found`, `verified_share`, `complete`), and
`labels_complete` (false when run with `--allow-unlabelled`; such a result cannot be
written as the baseline).

**E2Metrics**: per hub, `expected`, `harvested`, `true_positive`, `recall`, `precision`,
`by_hop` (counts at hops 0 and 1) and `outcome`. Overall, `recall` and
`precision` over hubs that are not blocked, and a `blocked` list. `intervals`, per hub
and overall, holds the counts and 95% Wilson interval of `recall` and `precision`. Files
of one hub are found or missed together, so the real uncertainty is wider. A result saved
before `intervals` existed is printed as "recorded without an interval".

**E3Metrics**: `found`, `harvested_files`, `hubs_queued`, `checked`, `fetches`,
`proposals`, `passed`, `keys_located`, `mismatch`, `unrecorded`, `turns`, `queries`,
`cost_usd`, `wall_s`, `bytes_per_passed`, `cost_usd_per_passed` and `wall_s_per_passed`.
In online mode with `--runs N` there is one set per run, plus the min, median, max and a
95% percentile-bootstrap confidence interval for each count,
so a difference between online runs is never read without its interval. Replay is
deterministic, so its counts have no sampling interval; they are exact for the recorded
web and are reported as such.

### Baseline

`baseline.json` holds `{e0, e1, e2, e3}` EvalResults, E1–E3 in replay mode and E0 in
offline mode, plus a `direction` map. Each result names its `recordings_version`, the
hash of `MANIFEST.json`. The manifest does not cover `baseline.json`, so there is no
hash cycle (recordings rule 3). The baseline also names the tool surface E3 ran on
(`tools: baseline | check_urls | site_mode`, research R11).
for each metric (`higher_is_better` or `lower_is_better`). The CI tests use that map to
decide what counts as a regression (research R13). CI checks E1–E3, and
`crawler eval report` also checks E0 locally (research R17).

## Runtime changes (`crawler/contracts.py`, `crawler/runstate.py`)

| Change | Where | Why |
|---|---|---|
| `UrlsInput { urls: list[str] (1..BATCH_MAX_URLS) }` | contracts | `check_urls` input (R9) |
| `CheckEntry { url, probe, sample, error }`, kept in `RunState` | contracts | One fetch per URL, per-URL outcomes (R9) |
| `CheckSummary` (≤ 200 characters), `CheckBatch = tuple[CheckSummary, ...]` | contracts | The agent's view of a batch, within the tool-output limit (R9) |
| `RunState.inflight: dict[str, asyncio.Task[CheckEntry]]` | runstate | One fetch per URL across overlapping calls (R9) |
| `WebSearchInput.site: str \| None` (a validated hostname); `query` may be empty when `site` is set | contracts | Site discovery (R15) |
| `RunState.sites_tried: set[tuple[str, str]]`, keyed by (site, query) | runstate | A site call on a new domain is never skipped as a known query |
| `SearchHit.source: tavily \| brave \| sitemap \| commoncrawl`; `SearchHit.provider` and `SearchResult.provider` become `Provider \| None` (null for sitemap and Common Crawl hits, and for a site-mode result); `SearchResult.by_source` | contracts | R15: provider and discovery method are separate facts |
| `RunState.fetches: int` | runstate | SC-007a |
| Eval store: schema `crawler_eval`, and `RunState` built with `refresh=True` and `NullMemory` | cli / evals | Eval isolation (R16) |
| `TicketInput` gains `depth: int = 0` (0 or 1) | contracts | Hop limit (R7). `found_on` already exists |
| `RunState.merge_found(url, depth, found_on)` replaces `found.setdefault` | runstate | A duplicate keeps the smallest depth and its `found_on` |
| `SeenUrls.add_links` records every harvested file and hub, with no cut-off | guard | Harvested candidates are never rejected as unseen |
| `Harvest { files: tuple[HarvestedFile, ...], hubs: tuple[str, ...] }` | `crawler/harvest.py` | R4 |
| `RunState.search_log: list[SearchLogEntry]` | runstate | FR-012 |
| `RunState.stage_counts()`, giving the `stages` dict | runstate | FR-013 |

The proposal and the handoff ticket are unchanged. Spec 003's data model gets these rows
before the code merges.
