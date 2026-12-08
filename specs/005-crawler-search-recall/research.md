# Research: Crawler Search Recall

Phase 0 for [plan.md](plan.md). Each entry gives the decision, why, and what else was
considered. Sources are the spec, the crawler code as of commit `857a72e` plus the working
tree, and the provider docs (Tavily and Brave API references, read via Context7 on
2026-12-08).

## R1. How deep each provider can go

**Decision:** dump Tavily's top 20 and Brave's top 40 (two pages of 20) per query. E1
reports Tavily's cap as a provider ceiling, as the spec's story 1, scenario 4 already
expects.

**Why:**
- Tavily's `/search` takes `max_results` 0–20 and offers no offset or paging, so 20 is
  the most one query can return.
- Brave's web search takes `count` up to 20 and an `offset` that is a 0-based **page
  index** (maximum 9). `offset=1` returns results 21–40. Its
  `query.more_results_available` flag says whether a next page exists.
- A merged per-query count can therefore reach 60 unique URLs, so the target of 24
  unique relevant hits (SC-004) is reachable.

**Alternatives:**
- Several rephrased Tavily queries to reach 40 hits. Rejected: E1 measures what *one
  plain query* returns, and rephrasing is the agent's job, not the eval's.
- Tavily `search_depth=advanced`. Rejected: it returns more content per result, not more
  results, and it costs more credits.

## R2. Recording layout and identity

**Decision:**
- **Dump files:** one JSON file per (query, provider, page) under
  `crawler/evals/dumps/search/`.
- **Labels:** in one `labels.yaml`, keyed by **(exam, normalised URL)**.
- **Hubs:** one JSON file per hub under `dumps/hubs/`.
- **Verdicts:** `dumps/verdicts.jsonl`, keyed by normalised URL.
- **Robots outcomes:** `dumps/robots.yaml`, keyed by host.

URL identity is the crawler's existing `normalise_url`.

**Why:**
- A label belongs to a URL *for an exam*: an SAT PDF is `exam_file` for SAT queries and
  `irrelevant` for ENEM queries.
- Keying labels by URL means they survive a refresh that changes ranks (FR-009), and a URL
  that shows up for three queries is labelled once.
- One small file per dump keeps review diffs readable.

**Alternatives:**
- Labels inline in each dump. Rejected: a refresh would overwrite them, and a URL seen
  under several queries would need labelling more than once.
- A database table. Rejected: the recordings must be committed and reviewable, and CI
  replays them without a store.

## R3. Label suggestion and confirmation

**Decision:**
- `suggest.py` applies one rule, `looks_relevant(url, title)` in `crawler/harvest.py`.
  This is the rule from R6, extended with the exam's catalog domains
  (`pipeline/catalog.yaml` `domains`):
  - A document extension plus exam or key terms gives `exam_file`.
  - An HTML page with exam terms, or on a catalog domain, gives `hub`.
  - Anything else gives `irrelevant`.
- Suggestions are written with `confirmed: false`.
- `crawler eval label` shows each unconfirmed hit's exam, title, URL and suggestion. The
  person answers with one key: `y` confirms; `e`, `h` or `i` sets `exam_file`, `hub` or
  `irrelevant`; `s` skips.
- Answers are saved after every key, so the loop can be stopped and resumed.
- E1 counts confirmed labels only, and reports the correction rate.

**Why:** the spec requires a human label for every hit, done as a fast review (FR-003a).
The person sees the URL and title, which is all the rule saw, so a confirmation is a real
judgment. Opening the page is optional.

**Alternatives:**
- Hand-editing the YAML. Kept as a fallback, since the file is plain. It is slower for
  about 1,000 rows.
- An LLM judge. Deferred to `TODO.md`, as the spec's clarification decided.

## R4. One harvest function for E2 and the crawler

**Decision:**
- `harvest(links, lexicon, *, base_url) -> Harvest` in `crawler/harvest.py` replaces
  `sample.linked_exam_file`. It takes a page's `(url, anchor)` pairs and returns:
  - `files`: links ending in a document extension (`.pdf` today), whose anchor or
    filename carries exam or key terms. Each is tagged `paper` or `key`.
  - `hubs`: same-site HTML links whose anchor or path carries exam terms, which are the
    hop candidates.
- There is no per-page limit (maintainer decision, 2026-12-08). The term filter is what
  keeps navigation links out.
- The proposal's `linked_file_url` keeps its meaning, the first paper file, so spec 003's
  contract is unchanged.

**Why:**
- E2 must measure the code the crawler runs, so E2 calls the same function on recorded
  link lists.
- Taking `(url, anchor)` pairs instead of HTML means hub recordings never need to hold
  page bodies (FR-021).
- The College Board paper page has 54 PDF links, and all of them must be kept. A cap would
  only ever lose real files, and the run budget already bounds how many get probed.

**Alternatives:**
- Return every link, unfiltered. Rejected: a page of hundreds of navigation links would
  flood the worklist.
- A per-page cap. Rejected by the maintainer: it can drop real files, and the term filter
  plus the run budget already bound the work.
- Match by anchor text only. Rejected: many College Board anchors read "Download", so the
  filename terms carry the signal.

## R5. Recorded verdicts and stand-ins (FR-008a–c)

**Decision:**
- `crawler eval dump` runs the crawler's own validation code path (`check_urls`, R9; today `probe_url` then `sample_content`).
  It calls them in code, with no LLM, on every hit labelled or suggested `exam_file` and
  on every file harvested from the hub set.
- For each URL it saves a `RecordedVerdict`:
  - from the probe: reachable result, status, content type, `size_bytes`, robots outcome
    and reason;
  - from the sample: kind, downloadable result, `item_count`, `choice_counts`, key
    status, language and page type with their confidence, and the reason code;
  - `content_hash` and `pages_read`.
- No title text, file text or bytes are saved.
- E3 replay builds a stand-in for each verdict:
  - A PDF verdict becomes `minimal_pdf` lines with `item_count` items, choices from
    `choice_counts`, and neutral synthetic stems ("Item 1 …"). The stand-in is padded to
    `size_bytes`.
  - An HTTP-level failure becomes the recorded status.
  - The fake classifier and language detector return the recorded page type and language.
- The validator runs on the stand-in. If its verdict differs from the recorded one, that
  is a `mismatch` (FR-008b). E3's counts use the recorded verdicts (FR-008a).
- A URL reached in replay that has no verdict gets a 404 from the fake web and is counted
  as `unrecorded` (FR-008c).

**Why:**
- This keeps CI offline and free of College Board content.
- E3 still measures recall through the real tool code.
- A mismatch shows when the synthetic stand-ins have drifted from what the real validator
  does, so E3's number can be trusted.

**Alternatives:** the spec's clarification considered stand-ins only, verdicts only, and
live-only E3. It chose both together.

## R6. A single relevance rule (DRY)

**Decision:** `looks_relevant(url, title, lexicon, domains=()) -> bool` is true when any
of these holds:
- the URL ends in a document extension and the filename or title carries exam or key
  terms;
- the title or path carries exam terms;
- the host is in `domains`.

It is used in three places:
1. label suggestion (R3);
2. the site-discovery filter (R15);
3. the hop filter's term check (R7).

**Why:** this is one fact in one place (Principle IV). The crawler and the label
suggestion should disagree only where the human corrects the rule, and E1 reports that
correction rate.

## R7. One-hop rule

**Decision:**
- When `check_urls` samples an HTML page found by search (depth 0), the page's harvested
  `hubs` are added to `state.found`.
- They are stored with `depth=1` and `found_on=<page url>`, and marked as seen, as links
  already are.
- Pages at depth 1 are sampled normally, and their `files` are harvested. Their `hubs`
  are dropped and counted as `hop_limit`.
- Same-site means the same registrable host, compared case-insensitively. Redirects that
  leave the site are refused for hop targets.

**Why:**
- The College Board landing page links to the paper page on the same host, so one hop
  closes that gap.
- Depth 1 and same-site are the brief's non-goals made concrete.
- Hop targets were already allowed to be fetched, because they are links of a fetched
  page. Before this change nothing enqueued them.

**Alternatives:**
- Let the agent decide hops. Rejected: the spec puts routing in code and leaves judgment
  calls to the agent.
- Cross-site hops. Rejected: the brief rules them out.

## R8. Second results page: measured, not built

**Decision (revised 2026-12-08, maintainer):**
- The crawler does not fetch a second page of plain-query results.
- `crawler eval dump` still records Brave's page 2 (`offset=1`), one extra query per
  plain query.
- E1 reports the **page-2 gain**: relevant URLs on page 2 that no other method found
  (spec FR-004a).
- A page-2 change is proposed later only if that gain shows up in E1.

**Why:** with site discovery (R15), official files come from the site's own lists.
Page 2 of a plain query mostly repeats those files or adds weaker pages, and it costs a
search each time. Measuring it first follows the brief: change only what the evals show
is losing sources.

**Superseded:** the earlier "fetch page 2 when at least half of page 1 looks relevant"
rule and its `SECOND_PAGE_MIN_SHARE` setting.

## R9. Batching, and one fetch per URL: `check_urls`

**Decision:**
- `probe_url` and `sample_content` merge into one batch tool, `check_urls`, which takes
  `UrlsInput { urls: 1..20 }`. It returns `CheckBatch`: one entry per input URL, in
  input order, each holding the existing `ProbeResult` and, when the probe passed, the
  `SampleResult`, or a `ToolError`.
- **One fetch per URL (spec FR-017a):**
  1. The robots, consent, netsafe and host-slot gates run first, as before.
  2. One streamed GET follows redirects. The probe checks (status, login, paywall and
     CAPTCHA signals) read the first 64 KB.
  3. If they pass and the type is allowed, the same stream keeps reading up to the
     sample cap (2 MB HTML, 16 MB PDF).
  4. The bytes go to the existing sample checks and are dropped when the URL is done.
     They are never held for the whole batch.
- URLs run concurrently, and the host-slot limiter serialises requests to the same
  host. `BATCH_MAX_URLS = 20`. Each URL keeps its own timeout and retries.
- The tool's time limit is the per-URL budget times `ceil(n / distinct hosts)`.

**Why:**
- The last run spent its 75 turns at about one URL per call. A batch turns 20 calls into
  one.
- Today each candidate is fetched twice: 64 KB by the probe, then again in full by the
  sample. Each fetch waits for the 5 s host slot, so the 54 College Board PDFs cost
  about 108 requests and roughly 9 minutes. One fetch halves both.
- The agent never sampled a URL whose probe it had not just seen pass, so a separate
  probe step gave it no real choice.
- The tool count drops from 5 to 4. That leaves room within the 3–5 limit without
  adding a tool for discovery (R15).

**Alternatives:**
- Keep two tools and cache the probe's response. Rejected: holding up to 16 MB per URL
  between calls across a batch of 20 is wasteful, and the two-call shape is the turn
  cost we are removing.
- Auto-check every search hit in code. Rejected: the agent loses the choice of what to
  validate, and obviously irrelevant hits would use host slots.

## R10. Observability (FR-012, FR-013)

**Decision:**
- The `tool.web_search` span gains `source`, `site`, `hits` and `relevant_hits`
  attributes, one child span per method in site mode. Counts only, never titles.
- `RunState.search_log` gets one entry per method call:
  `{query, site, source, hits, relevant_hits}`.
- `summary.json` gains:
  - `searches`, which is that log;
  - `stages`, with these counts: `hits`, `candidates`, `harvested_files`, `hubs_queued`,
    `hop_limit`, `checked`, `fetches`, `proposals`, `passed` and `keys_located`.
    `fetches` counts validation GETs, so SC-007a can be read straight off it
    (`fetches ≤ checked`).
- `report.html` shows the stage counts in a row.

**Why:** the brief's root problem is that the losing stage can't be seen. This change is
pure observability and does not alter behaviour, so it may land right after the baseline
without invalidating it.

## R11. E3 replay policy

**Decision:**
- `RecallAgent` is a scripted policy in `e3.py`, built on the existing `DiligentAgent`
  pattern:
  1. search `sat past papers` once;
  2. for each official domain among the hits, ask for site discovery once (R15);
  3. `check_urls` the worklist in batches of 20;
  4. write a proposal for every sample with a passed structure;
  5. repeat until the worklist is empty or the budget stops it.
- E3's recordings therefore include the site candidate lists, and they are replayed by
  the fake web like search dumps.
- It runs under `configs/simple_run.yaml` budgets.

**Why:** the CI gate must be deterministic and free (FR-008d). The policy uses the tool
contracts as a model would, so batching changes show up as fewer turns.

## R12. Online assessment (FR-008e)

**Decision:**
- `crawler eval e3 --online` runs the **live model** over the **recorded web**: the same
  fixtures as replay, with a real `chat_model`.
- It needs budget approval, as a run does, and uses `simple_run.yaml` limits. Its result
  is written beside the replay and live results, and it is not a merge gate.
- A `--runs N` option (default 3) reports the spread across runs, because a live model is
  not deterministic.

**Why:**
- Recorded model replies (option C) would break on every change this feature makes to
  tool contracts and prompts, so the cassettes would be re-recorded constantly.
- A live model over the recorded web isolates the model's choices from web drift.

**Alternatives:** recorded replies. Rejected for the reason above, though the spec
allowed it.

## R13. Baseline and the merge gate

**Decision:**
- `crawler/evals/dumps/baseline.json` holds:
  - E1: per query and provider, the merged unique relevant count and the correction rate;
  - E2: recall, precision and drops per hub, plus the overall figures;
  - E3: found, passed, keys located, mismatch, unrecorded, turns, and bytes per passed
    source;
  - the recording versions they used.
- `test_recall_e3_replay.py` (and the E1/E2 tests) fail if any metric is worse than the
  baseline. "Worse" is defined per metric: lower recall, more turns, and so on.
- A change that improves a metric must update `baseline.json` in the same PR, and
  `crawler eval report --baseline` prints the deltas for the PR description.
- "Must move at least one eval" (FR-018) is a review rule, backed by that printed delta.

**Why:** replay is deterministic, so a tolerance of zero is honest. Updating the
baseline in the same PR makes every improvement visible in the diff.

**Alternatives:** automatic enforcement of "moved at least one". Rejected: refactors with
no behaviour change should still merge, and a reviewer judges those.

## R14. Live dump cost and safety

**Decision:**
- `crawler eval dump` sends at most this many search queries: queries × (1 Tavily + 2
  Brave), about 54.
- It probes and samples candidate files and hubs through the normal gates: robots, terms
  and consent, the 5 s host slot, and netsafe.
- A 403 is recorded as `blocked`, with no retry (FR-020).
- No LLM is called, so cost is search credits only. The command still requires the
  budget approval prompt, because it spends money.
- It prints counts and wall-clock time, and never prints keys.

**Why:** it meets the constitution's HITL rule and the brief's safety constraints with
no new mechanism.

## R15. Site discovery: sitemaps, operators and the Common Crawl index

**Decision:**
- `web_search` gains an optional `site` field (a domain). With `site` set, the code
  collects candidates for that domain from three methods and merges them:
  1. **Operator queries.** On Brave, `site:<domain> ext:pdf <exam terms>` and
     `site:<domain> <exam terms>`. On Tavily, the plain query with
     `include_domains=[domain]`. Each query sent counts against the search budget.
  2. **Sitemaps.** `Sitemap:` lines in the domain's robots.txt (already fetched for the
     robots check), else `/sitemap.xml`. A sitemap index is followed one level down,
     same site only, through the normal request rules. Each file is capped at 50 MB
     uncompressed or 50,000 URLs, the sitemap protocol's own limits.
  3. **Common Crawl index.** One request to the latest crawl's CDX endpoint
     (`https://index.commoncrawl.org/<crawl>-index`, crawl list from `collinfo.json`).
     The query is `url=<domain>/*`, with an exact MIME filter
     (`filter==mime:application/pdf`) and `output=json`. A second request without the
     MIME filter covers HTML hubs whose path carries exam terms. Requests go one at a
     time, at most `CC_MAX_REQUESTS_PER_RUN = 10`, with a back-off on 429 or 503, per
     the index's request not to overload it.
- The results are de-duplicated by normalised URL and filtered by `looks_relevant` (R6).
  They are returned as `SearchHit`s with a `source` field (`brave`, `tavily`, `sitemap`
  or `commoncrawl`) and added to the worklist, so `check_urls` validates every candidate
  live.
- The agent chooses the domain: a catalog domain, or one it found through search. The
  code does the collecting. The tool count is unchanged.

**Why:**
- For official sources, the site's own lists are the most complete and cheapest
  enumeration. Sitemaps are fetched under our own robots and slot rules.
- Common Crawl reads none of the target site and finds files a sitemap leaves out. Its
  lag (crawls are periodic) is harmless, because every candidate is validated live.
- Operators make a provider return files instead of pages about files.

**Alternatives:**
- **Tavily Map/Crawl.** Rejected: Tavily's crawler would visit the site outside our
  robots, consent and slot rules, so we could not vouch for those requests.
- **Exa,** up to 100 results per query. Not adopted: it means a new key and new cost, and
  plain-query recall is not the bottleneck for official sources.
- **A sixth tool, `discover_site`.** Rejected: the 3–5 limit. A field on `web_search`
  keeps one "find candidates" tool.
- **Common Crawl's columnar index** (Athena/Parquet). Rejected for now: it needs cloud
  infrastructure, and the CDX API is enough for about 10 domains.

**Unverified detail:** the index page confirms the CDX parameters and the
`collinfo.json` crawl list. Whether CDX pagination (`showNumPages`) works on Common Crawl
was not confirmed. The plan uses `limit=` and a per-request size check instead.

## R16. Eval isolation (spec FR-009a)

**Decision:**
- `crawler eval dump`, `crawler eval e3 --live` and `crawler eval e0 --online` build
  their `RunState` with `refresh=True`, which bypasses the earlier runs' known-query and
  URL-status skips.
- They use `NullMemory`, so they read and write no XERJ memory.
- They connect to a separate eval schema (`crawler_eval`) for `crawler_url_status`,
  `crawler_proposals` and `crawler_tickets`, so nothing reaches the maintainer's review
  queue. The schema is truncated at the start of each eval run.
- They keep the shared `host_requests` slot table, so a concurrent real run and an eval
  never hit one host faster than 1 request per 5 s.

**Why:** without this, live E3 would skip `sat past papers` as a known query and skip
SAT tests 4–11 as already approved. It would report close to zero passes. The dump would
also mark hundreds of URLs as checked, so the next real run would skip them.

**Alternatives:** a separate database. Rejected: a schema in the same loopback Postgres is
enough and needs no new configuration.

## R17. E0: the validator on verified real files

**Decision:**
- `crawler/evals/recall/e0.py` supersedes `crawler/evals/structure.py`. It keeps that
  file's ledger reader, and its CLI becomes `crawler eval e0`.
- **Gold set:**
  1. **The pipeline ledger's approved sources,** with roles `paper`, `key` and
     `index_page` (ENEM and the Common Test today: about 194 papers, 186 keys and 15
     index pages), read from the local blob store.
  2. **`live_set.yaml`,** whose positives and negatives are fetched once into the same
     blob store by `crawler eval e0 --fetch`. That fetch is budgeted and follows the
     usual rules.
  3. **E2's expected SAT files,** once `crawler eval dump` has fetched them.
- **Harness:**
  - Each gold file is served to the real `check_urls` code by an `httpx.MockTransport`,
    with its recorded content type and its bytes from the blob store. So the whole tool
    runs, including type checks, active-content refusal, the PDF worker, adaptive pages,
    structure, key status, language and harvest.
  - The fake resolver and virtual clock come from the replay eval.
  - Offline, the classifier is a fake that returns the page type the verified role
    implies, so only the classifier is not under test.
  - `--online` uses the real classifier, with budget approval.
- **Expected verdicts:**

  | Role | Expected |
  |---|---|
  | `paper` | `passed` |
  | `key` | not passed as a paper, and recognised by `keyfiles` as a key |
  | `index_page` | not passed as a paper, and its harvested links include that edition's approved papers (a real-page check of R4) |
  | live-set negatives | `failed` |

- **Metrics:** spec FR-004c. Misses list exam, role, reason code, item count and choice
  counts, never text.
- **Baseline:** the counts go into `baseline.json` under `e0`, and `recordings_version`
  is the hash of the gold list (URL and sha256). CI does not run E0, because the files
  are not committed. `crawler eval report` runs it locally when the blob store exists,
  and says "E0 skipped: no blob store" otherwise.

**Why:**
- This uses the largest set of human-verified real files the project already has, with
  no new labelling, no copyright exposure, and no network in the default mode.
- It measures the exact code path a run uses, because the bytes enter through the same
  transport.
- It also calibrates E3's stand-ins (R5): a stand-in built from an E0 verdict must
  reproduce that verdict.

**Alternatives:**
- Extend `live_set.yaml` and the live eval. Rejected as the main eval: it costs money
  and network on every run, and covers 18 URLs, not about 400.
- Commit small real excerpts. Rejected: copyright, and FR-021.

## Resolved unknowns

No `NEEDS CLARIFICATION` remains. Three spec-level defaults are set here:
- page 2 is measured, not built (R8);
- one fetch per URL through a merged `check_urls` tool (R9);
- site discovery as a `site` mode of `web_search` (R15);
- the online-assessment mode, live model over the recorded web (R12).
