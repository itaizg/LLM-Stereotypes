# Contract delta: crawler tools and run summary

These are changes to spec 003's [contracts/tools.md](../../003-crawler-agent/contracts/tools.md).
That file, the system prompt and the scripted agents are updated to match before the
code merges.

The agent goes from **5 tools to 4**:

| Before | After |
|---|---|
| `web_search` | `web_search`, with a new optional `site` mode |
| `probe_url` | merged into `check_urls` |
| `sample_content` | merged into `check_urls` |
| `read_terms` | `read_terms` (unchanged) |
| `write_proposal` | `write_proposal` (unchanged) |

## `web_search` (research R10, R15)

**Input:** `WebSearchInput` gains `site: str | None`, a domain such as
`satsuite.collegeboard.org`. `site` must be a bare hostname (validated with the same
rule as recordings' domains, see [recordings.md](recordings.md) rule 7). With `site`
set, `query` may be empty (0–200 characters), and the exam's lexicon terms are the
search text. Without `site`, `query` keeps its 2–200 character rule.

**Duplicate identity:** a plain call is keyed by its query, as today. A site call is
keyed by `(site, query)`, so the same query text, or an empty one, on a second domain is
a new discovery and is not skipped as `SKIPPED_KNOWN_QUERY`. Site calls are tracked in
their own set, apart from plain queries.

**Plain mode (`site` absent):** unchanged. One query, one page:
- Tavily `max_results=20`.
- Brave `count=20, offset=0`.
- **No second page** (research R8).

**Site mode (`site` set):** the code collects candidates for that domain:
- **Operator queries.** Exactly 3 per site call: Brave runs `site:<d> ext:pdf <terms>`
  and `site:<d> <terms>`, and Tavily runs `<terms>` with `include_domains=[d]`. `<terms>`
  is the query text, or the exam's lexicon terms when the query is empty. Each query sent
  reserves one from the search budget.
- **Sitemaps.** These come from robots.txt `Sitemap:` lines or `/sitemap.xml`. An index
  is followed one level down, same site only, under the robots, slot and netsafe rules.
  Each file is capped at 50 MB uncompressed or 50,000 URLs.
- **Common Crawl index.** The latest crawl's CDX endpoint is queried with
  `url=<d>/*&output=json`: once with `filter==mime:application/pdf`, and once without it
  for HTML. That is 2 requests per domain.
  - **Spacing:** every index request goes through the shared host-slot limiter for
    `index.commoncrawl.org`, so requests are one at a time and at least 5 s apart, the
    same rule as any host (FR-019). A 429 or 503 backs off and is not retried in the same
    call.
  - **Budget:** `CC_MAX_REQUESTS_PER_RUN = 40`, enough for both requests on 20 domains,
    twice the planned 10. A crawler run's site calls draw from it.
    `crawler eval dump` asks for `2 × domains` requests up front in its budget prompt and
    refuses to start (exit 7) if that exceeds the limit, so it never records a partial
    set silently.
  - **Incomplete lists:** if a request is refused by the limit, backs off, or hits the
    row cap, the list is marked `complete: false` with the reason, and E1 reports that
    method as incomplete for the domain, never as complete recall.
- **Merge.** Results are de-duplicated by normalised URL and kept only if
  `looks_relevant` (exam or key terms in the title or path; the host alone is not
  enough, research R6).

**Output:** provider and discovery method are separate fields.
- `SearchHit.source` is new: `tavily`, `brave`, `sitemap` or `commoncrawl`, the method
  that found the hit.
- `SearchHit.provider` becomes `Provider | None`: `tavily` or `brave` for search and
  operator hits, null for sitemap and Common Crawl hits, which no search provider
  returned.
- `SearchResult.provider` becomes `Provider | None`: the provider in plain mode, null in
  site mode, where several methods contribute. `SearchResult.by_source` gives the hit
  count per method.
- Ranks are per source. All hits join `RunState.found` and the seen set.
- Existing readers that assume a provider (the search log, `summary.json`, the report)
  read `source` instead, and plain-mode output is unchanged.

**Trace:** a span per method, with `source`, `site`, `hits` and `relevant_hits`. One
`search_log` entry per method.

**Limits:**
- One `site` call takes 3 operator queries and up to 2 Common Crawl requests.
- Sitemap fetches and Common Crawl requests use host slots.
- The timeout budget covers the slowest method, because the methods run in parallel
  across different hosts.

## `check_urls` (research R9: batching and one fetch per URL)

**Input:** `UrlsInput { urls: list[str] }`, holding 1 to `BATCH_MAX_URLS` (20) URLs.
Duplicates, after normalising, are collapsed. Every URL must already be in the seen set
(a search hit, a site candidate or a harvested link), as `probe_url` requires today.

**Stored result (in `RunState`, not returned in full):** one `CheckEntry` per URL:

```text
CheckEntry {
  url: str
  probe: ProbeResult | None        # None only when a gate refused before any request
  sample: SampleResult | None      # None when the probe failed or the type is refused
  error: ToolError | None
}
```

**Output to the agent:** `CheckBatch`, one compact `CheckSummary` per input URL, in
input order:

```text
CheckSummary {
  url: str
  verdict: passed | failed | blocked | error
  reason: ReasonCode | None
  kind: pdf | web_page | None
  page_type: str | None
  language: str | None
  item_count: int | None
  key_status: KeyStatus | None
  harvested_files: int
  queued_hubs: int
}
```

Each summary is at most 200 characters serialised (`CHECK_SUMMARY_MAX_CHARS`), so a
batch of 20 fits inside the 4,000-character tool-output limit (`TOOL_OUTPUT_MAX_CHARS`)
with room for the JSON frame. A test fills 20 entries with the longest values and
asserts the output parses whole. The full `ProbeResult` and `SampleResult` stay in
`RunState`, in the trace span and in `summary.json`. `write_proposal` reads them from
`RunState` by URL, so the agent never has to copy them.

**Behaviour per URL:**
1. The gates run first: the seen-URL rule, the cross-run skips (unless `refresh`),
   robots, terms and consent, netsafe, and the host slot.
2. **One** streamed GET follows redirects. The probe checks read the first 64 KB.
3. If those pass and the type is allowed, the same stream continues to the sample cap
   (`SAMPLE_MAX_BYTES` 2 MB for HTML, `SAMPLE_MAX_PDF_BYTES` 16 MB for PDF). The sample
   checks then run: downloadable, structure, classifier, language, key status and
   harvest.
4. Bytes are released when the URL completes.

**Sample caps are not changed here.** The 16 MB PDF cap already exists: it came with
spec 003's whole-PDF change (commit `e6cc055`, "Read whole PDFs up to 16 MB"), and
`sample_content` uses it today. `check_urls` reads the same config values, so the
validator's input is what `sample_content` reads now. E0 runs before and after the merge
(plan phase 6.2) to show that.

**One attempt per URL (FR-017a):** the validation GET is never retried. A transient
failure (timeout, connection reset, 5xx) is returned with its reason code and is not
fetched again in the same run, including by a later batch. `fetches` counts GET
attempts, so `fetches ≤ checked` always holds.

**Async and de-duplicated across calls:** `check_urls` is an async tool. Its URLs run
concurrently under the host-slot limiter, which serialises each host. A run-wide
in-flight table maps each normalised URL to one `asyncio.Task`:
- the first caller reserves the URL and starts the task. Reserve-and-insert has no
  `await` between the lookup and the insert, so it is atomic on the event loop;
- a later or overlapping call for the same URL, in the same batch or another, awaits
  that task and gets its result. It never starts a second fetch;
- a completed task's `CheckEntry` stays in `RunState`, so a later batch returns the
  stored result.

**Idempotency:** per normalised URL, through that table. A retried batch returns stored
results for URLs already done.

**Limits:**
- The per-URL timeout covers the probe and the sample together, because they are now
  one request.
- The batch budget counts waves, not the average. Two limits serialise a batch: the
  per-host slot (one request per host at a time, 5 s apart) and the limiter's global
  concurrency (`concurrency`, default 8). The budget is
  `(per-URL timeout + HOST_SLOT_S) × (max URLs for any one host + ceil(n / concurrency)) + 5 s`,
  an upper bound on the schedule length under both limits. A batch of 18 URLs on one host
  and 2 elsewhere gets 18 + 3 waves; 20 URLs on 20 hosts get 1 + 3 waves. A URL still waiting when the budget
  ends is returned as `error: TIMEOUT` and is not fetched later.

**Failure counting:** a batch counts as one failure only if every entry failed for a
non-content reason.

**Harvest** (research R4, R7):
- `linked_exam_file` is replaced by `harvest(page.links, lexicon, base_url)`, with no
  per-page limit.
- `harvest` keeps every link with a document extension, even when its anchor and
  filename carry no exam or key terms (FR-014). It keeps HTML links only when their
  anchor or path carries exam terms.
- Every harvested file and hub is added to `SeenUrls`. `MAX_LINKS_PER_PAGE` (200) no
  longer applies to them, so `check_urls` never rejects a harvested candidate as unseen.
  The cap still bounds the raw links kept for pages that harvest nothing.
- `SampleResult.linked_file_url` is still the first `paper` file.
- `SampleResult` gains `harvested_files` and `queued_hubs` (counts only).
- **Side effects on `RunState.found`:**
  - every harvested file is queued with `found_on=<page>` and `depth=<page depth>`;
  - when the page is at depth 0, its same-site hubs are queued at `depth=1`;
  - hubs found on a depth-1 page are counted in `hop_limit` and not queued.
  - **Merging a URL already queued keeps the smallest depth.** `state.found.setdefault`
    is replaced by `merge_found(url, depth, found_on)`. If the URL is already in the
    worklist at a greater depth, its depth and `found_on` are lowered to the new entry's.
    A search or site hit is depth 0, so a hub first queued at depth 1 and later found
    directly can be expanded. A URL that was already checked at depth 1 is not
    re-fetched; its stored harvest is re-applied at depth 0, so its hubs are queued.

## Worklist summary (graph)

- One worklist replaces the two sections: "Found, not yet checked" (up to 30 URLs) and
  "Checked and passed, no proposal yet".
- The summary line gains `depth-1 queued`, `harvested` and `site lists used`.

## `summary.json` (FR-012, FR-013, SC-007a)

These keys are added. Existing keys are unchanged.

```json
{
  "searches": [
    {"query": "sat past papers", "site": null, "source": "brave", "hits": 0, "relevant_hits": 0},
    {"query": "", "site": "satsuite.collegeboard.org", "source": "sitemap", "hits": 0, "relevant_hits": 0}
  ],
  "stages": {
    "hits": 0, "candidates": 0, "harvested_files": 0, "hubs_queued": 0, "hop_limit": 0,
    "checked": 0, "fetches": 0, "proposals": 0, "passed": 0, "keys_located": 0
  }
}
```

The example shows the shape only. The numbers are not results.
