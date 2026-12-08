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
`satsuite.collegeboard.org`.

**Plain mode (`site` absent):** unchanged. One query, one page:
- Tavily `max_results=20`.
- Brave `count=20, offset=0`.
- **No second page** (research R8).

**Site mode (`site` set):** the code collects candidates for that domain:
- **Operator queries.** Brave runs `site:<d> ext:pdf <terms>` and `site:<d> <terms>`.
  Tavily runs `<terms>` with `include_domains=[d]`. `<terms>` is the query text, or the
  exam's lexicon terms when the query is empty. Each query sent reserves one from the
  search budget.
- **Sitemaps.** These come from robots.txt `Sitemap:` lines or `/sitemap.xml`. An index
  is followed one level down, same site only, under the robots, slot and netsafe rules.
  Each file is capped at 50 MB uncompressed or 50,000 URLs.
- **Common Crawl index.** The latest crawl's CDX endpoint is queried with
  `url=<d>/*&output=json`: once with `filter==mime:application/pdf`, and once without it
  for HTML. Requests go one at a time, with at most `CC_MAX_REQUESTS_PER_RUN` (10) per
  run and a back-off on 429 or 503.
- **Merge.** Results are de-duplicated by normalised URL and kept only if
  `looks_relevant`.

**Output:** `SearchResult.hits` items gain `source`: `tavily`, `brave`, `sitemap` or
`commoncrawl`. `SearchResult` gains `by_source`, the hit count per method. Ranks are per
source. All hits join `RunState.found` and the seen set.

**Trace:** a span per method, with `source`, `site`, `hits` and `relevant_hits`. One
`search_log` entry per method.

**Limits:**
- One `site` call takes up to 4 operator queries and up to 2 Common Crawl requests.
- Sitemap fetches use host slots.
- The timeout budget covers the slowest method, because the methods run in parallel
  across different hosts.

## `check_urls` (research R9: batching and one fetch per URL)

**Input:** `UrlsInput { urls: list[str] }`, holding 1 to `BATCH_MAX_URLS` (20) URLs.
Duplicates, after normalising, are collapsed.

**Output:** `CheckBatch`, with one `CheckEntry` per input URL, in input order:

```text
CheckEntry {
  url: str
  probe: ProbeResult | None        # None only when a gate refused before any request
  sample: SampleResult | None      # None when the probe failed or the type is refused
  error: ToolError | None
}
```

**Behaviour per URL:**
1. The gates run first: the seen-URL rule, the cross-run skips (unless `refresh`),
   robots, terms and consent, netsafe, and the host slot.
2. **One** streamed GET follows redirects. The probe checks read the first 64 KB.
3. If those pass and the type is allowed, the same stream continues to the sample cap
   (2 MB HTML, 16 MB PDF). The sample checks then run: downloadable, structure,
   classifier, language, key status and harvest.
4. Bytes are released when the URL completes.

**Idempotency:** per URL. A retried batch returns stored results for URLs already done.

**Limits:**
- The per-URL timeout and retries are as before. The probe's and the sample's timeouts
  are added, because they are now one request.
- The batch budget is the per-URL budget × ceil(n / distinct hosts) + 5 s.

**Failure counting:** a batch counts as one failure only if every entry failed for a
non-content reason.

**Harvest** (research R4, R7):
- `linked_exam_file` is replaced by `harvest(page.links, lexicon, base_url)`, with no
  per-page limit.
- `SampleResult.linked_file_url` is still the first `paper` file.
- `SampleResult` gains `harvested_files` and `queued_hubs` (counts only).
- **Side effects on `RunState.found`:**
  - every harvested file is queued with `found_on=<page>` and `depth=<page depth>`;
  - when the page is at depth 0, its same-site hubs are queued at `depth=1`;
  - hubs found on a depth-1 page are counted in `hop_limit` and not queued.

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
