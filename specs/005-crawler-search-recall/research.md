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
- `suggest.py` applies the rule from R6, `looks_relevant(url, title, lexicon)` in
  `crawler/harvest.py`, plus one suggestion-only rule for the exam's catalog domains
  (`pipeline/catalog.yaml` `domains`):
  - A document extension plus exam or key terms gives `exam_file`.
  - A document extension on a catalog domain, without terms, also gives `exam_file`.
    This affects only the suggestion a person reviews; it never adds a URL to a run's
    worklist.
  - An HTML page with exam terms gives `hub`. Being on a catalog domain is not enough.
  - Anything else gives `irrelevant`.
- Suggestions are written with `confirmed: false`.
- `crawler eval label` shows each unconfirmed hit's exam, title, URL and suggestion.
  URLs and titles come from the web, so every value is printed through `printable()`,
  which escapes control characters, ANSI escape sequences and bidi overrides; the
  recording keeps the original value. The person answers with one key: `y` confirms; `e`, `h` or `i` sets `exam_file`, `hub` or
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
  - `files`: every link ending in a document extension (`.pdf` today), whether or not
    its anchor or filename carries terms (FR-014). Files with key terms are tagged
    `key`. All others are tagged `paper`, a provisional role that the validator settles.
    College Board anchors often read "Download" and some filenames are opaque ids, so
    terms cannot be required for files.
  - `hubs`: same-site HTML links whose anchor or path carries exam terms, which are the
    hop candidates.
- There is no per-page limit (maintainer decision, 2026-12-08). Document links are few
  on any page; the term filter on HTML links is what keeps navigation out.
- Every harvested file and hub is added to `SeenUrls`, with no cut-off.
  `MAX_LINKS_PER_PAGE` (200) used to stop recording links after the 200th, and
  `check_urls` would then reject a later harvested file as unseen. The cap now applies
  only to raw links that harvest does not keep.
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
  It calls them in code, with no agent model, on every hit labelled or suggested
  `exam_file`, on every file harvested from the hub set, and on every URL in **E3's
  reach set** (below). The validator's own
  classifier does run, because the recorded page type must be what a run would see; its
  calls are counted in the dump's budget (R14).
- **These are bounded validation samples, not evidence.** The fetch is the crawler's
  normal pre-approval check, through the same gates and caps. Following the rule from
  PR #9's review, no content is stored: the bytes are dropped when the URL is done. The
  verdict is metadata (check results, counts, hash, reason code). It is a test fixture
  for the replay; no proposal, approval or pipeline step reads it, and it is written to
  the recordings, never to the review queue (R16). The files the pipeline stores remain
  only those from approved sources.
- **No sample without recorded consent.** The dump runs the same terms-and-consent gate
  as a run. A URL on a site whose terms require consent that has not been recorded is
  never fetched: its verdict is gate-only (`stage: gate`, `verdict: blocked`, reason
  `consent_missing`), as a run would report it.
- **What E3 measures.** E3 reports what the crawler *would* find and validate. Its
  counts are a measurement of the pipeline over recorded verdicts, the same check a run
  makes before a person approves anything. They never approve, rank or admit a source,
  and no source enters the pipeline because of them. Basing E3 only on approved sources
  would measure nothing new: the point of E3 is how many not-yet-approved sources the
  crawler surfaces for a person to review.
- For each URL it saves a `RecordedVerdict`:
  - from the probe: reachable result, status, content type, `size_bytes`, robots outcome
    and reason;
  - from the sample: kind, downloadable result, `item_count`, `choice_counts`,
    `instruction_hits`, key status, language and page type with their confidence, and
    the reason code;
  - `content_hash` and `pages_read`;
  - for a successful `web_page`: its harvested links, as `(url, anchor)` pairs of the
    files and hubs `harvest` kept. These are what E3 needs to replay harvesting and the
    one hop from any HTML page it can reach, not only from the hub set.
- A URL that failed a gate or the probe has a **probe-only** verdict: the sample fields
  are null (data model).
- **E3's reach set.** E3 checks its whole worklist, which holds every search hit, not
  only `exam_file` hits, and every hub at depth ≤1, not only the selected hub set. So the
  dump computes, in code and with the current crawler's rules, every URL E3 can reach
  from `sat past papers`: all hits of that query from both providers; the site lists of
  the official domains among them; and, for each successful HTML page among those, its
  harvested files and depth-1 hubs, and their harvested files. Every URL in that set
  gets a verdict, with links for HTML pages. Then `unrecorded` is 0 for a correct replay,
  and it rises above 0 only when a change makes E3 reach a URL the current rules could
  not, which is exactly when a dump refresh is due (FR-008c). A test replays the
  committed recordings with the baseline policy and asserts `unrecorded == 0`.
- No title text, file text or bytes are saved.
- E3 replay builds a stand-in for each verdict:
  - A PDF verdict becomes `minimal_pdf` lines with `item_count` items, choices from
    `choice_counts`, and neutral synthetic stems ("Item 1 …"). It also carries
    `instruction_hits` instruction phrases taken from the exam lexicon for the recorded
    language (lexicon phrases such as "Mark only one answer", not question text), so the
    structure check recomputes the same instruction count. The stand-in is padded to
    `size_bytes`.
  - A successful HTML verdict becomes a page whose only content is its recorded links
    with their anchors.
  - An HTTP-level failure becomes the recorded status.
  - The fake classifier and language detector return the recorded page type and language.
- Every count the structure check reads is a field of the verdict. A test asserts that
  the stand-in's recomputed counts equal the recorded ones for each field, so a new
  structure signal cannot be added without recording it. E0 calibrates the same thing on
  real files (R17).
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

**Decision:** `looks_relevant(url, title, lexicon) -> bool` is true when either holds:
- the URL ends in a document extension and the filename or title carries exam or key
  terms;
- the title or path carries exam terms.

The host alone never makes a URL relevant. An official domain's sitemap or Common Crawl
entries also list news, admissions and unrelated programme pages, and accepting the
whole host would flood the worklist and spend the run budget on them. In site mode every
candidate is on the chosen domain anyway, so the domain gives no signal there.
Harvesting is the one place a document link is kept without terms (R4), because a link
on an already relevant page carries that page's context.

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
- **Async, and de-duplicated across calls.** `check_urls` is an async tool. URLs run
  concurrently, and the host-slot limiter serialises requests to the same host.
  `BATCH_MAX_URLS = 20`. A run-wide in-flight table maps each normalised URL to one
  `asyncio.Task`. The first caller reserves the URL and starts the task; a call that
  overlaps it, in the same batch or another batch the agent issued in the same turn,
  awaits that task. Reserve-and-insert has no `await` in between, so on one event loop
  it is atomic. Finished results stay in `RunState`.
- **One attempt.** The validation GET is never retried, and a transient failure is not
  fetched again in the same run. The old per-URL retries are dropped for this tool,
  because a retry is a second download. A real transient failure is rare, is reported
  with its reason code, and the next run checks the URL again.
- **Time limit in waves:** `(per-URL timeout + HOST_SLOT_S) × (max URLs for any one host
  + ceil(n / concurrency)) + 5 s`. The slot limiter serialises each host and also caps
  requests in flight at `concurrency` (default 8), so both bound the schedule. Averaging
  over hosts would under-budget a batch of 18 URLs on one host, and ignoring the global
  cap would under-budget 20 URLs on 20 hosts.
- **Compact output.** The agent gets one `CheckSummary` per URL (verdict, reason, kind,
  page type, language, item count, key status, harvest counts), at most 200 characters
  each, so a batch of 20 stays within the 4,000-character tool-output limit. The full
  results stay in `RunState`, where `write_proposal` reads them.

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
  pattern. It follows **one strategy** and uses whichever tools the graph currently
  offers, so the same policy runs before and after each tool change:

  | Step | Before the changes (baseline: 5 tools) | After `check_urls` | After site mode |
  |---|---|---|---|
  | 1. Search | `web_search("sat past papers")` once | same | same |
  | 2. Site discovery | skipped: no `site` field | skipped | `web_search(site=d)` once per official domain among the hits |
  | 3. Validate | `probe_url` then `sample_content`, one URL per call, worklist order | `check_urls` in batches of 20, worklist order | same |
  | 4. Propose | `write_proposal` for each **question source**: a sample that passed as a paper. A sample whose key status shows it is a standalone answer key is never proposed; it is recorded only as the key status of its question source (PR #9 review rule) | same | same |
  | 5. Stop | worklist empty, or a budget limit | same | same |

  The policy detects the tool surface from the graph's tool list, not from a flag.
- **Comparability.** E3's metrics are outcomes: found, checked, fetches, passed, keys
  located, proposals, turns, cost and wall time. They do not depend on the tools'
  shape. The baseline is measured with the left column. Each tool change re-runs E3 in
  its own PR with the next column, and the delta is the effect of that change alone.
  The policy and the tool change land in the same PR, and a test runs the policy against
  each tool surface the graph can build.
- E3's recordings include the site candidate lists, replayed by the fake web like search
  dumps. Before site mode exists they are simply not requested.
- It runs under `configs/simple_run.yaml` budgets.

**Why:** the CI gate must be deterministic and free (FR-008d). The policy uses the tool
contracts as a model would, so batching changes show up as fewer turns. A policy that
needed the new tools could not run at the baseline stage, so the baseline would either
be impossible or already include the changes it is meant to measure.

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
- `crawler eval dump` sends at most this many search queries:
  - plain queries × (1 Tavily + 2 Brave): about 18 × 3 = 54;
  - official domains × 3 operator queries (2 Brave, 1 Tavily): about 10 × 3 = 30;
  - about 84 in all.
- It sends 2 Common Crawl requests per domain, about 20, under the per-run limit of 40.
- It probes and samples candidate files and hubs through the normal gates: robots, terms
  and consent, the 5 s host slot, and netsafe.
- A 403 is recorded as `blocked`, with no retry (FR-020).
- No agent model is called. The validator's classifier is, once per sampled URL, so the
  cost is search credits plus classifier calls. The approval prompt shows each count
  separately, with the classifier's upper bound (one call per candidate) and its cost
  from the existing per-call estimate, before anything is sent.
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
     MIME filter covers HTML hubs whose path carries exam terms. Every request goes
     through the shared host-slot limiter for `index.commoncrawl.org`: one at a time,
     at least 5 s apart. There are at most `CC_MAX_REQUESTS_PER_RUN = 40` per run, which
     covers both requests on 20 domains, twice the planned 10. A 429 or 503 backs off.
     All of this follows the index's request not to overload it.
     If a domain's requests are refused by the limit or back off, its list is marked
     `complete: false`, and E1 reports the method as incomplete for that domain. The dump
     checks `2 × domains ≤ 40` before it starts.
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
- **The first limit, 10 requests per run.** Rejected in review: with 2 requests per
  domain it covers only 5 domains, so a dump over all catalog domains would have
  dropped lists.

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
- Only one isolated eval runs at a time. Each one takes the Postgres advisory lock
  `crawler_eval` (`pg_try_advisory_lock`) before it truncates the schema, and holds it
  for the whole run. A second eval that cannot take the lock exits 4 (busy, as spec
  003's run lock) with "another eval is running" and touches nothing. One shared schema stays simple, and a lock is enough
  for a maintainer's hand-run commands.
- They keep the shared `host_requests` slot table, so a concurrent real run and an eval
  never hit one host faster than 1 request per 5 s.

**Why:** without this, live E3 would skip `sat past papers` as a known query and skip
SAT tests 4–11 as already approved. It would report close to zero passes. The dump would
also mark hundreds of URLs as checked, so the next real run would skip them.

**Alternatives:** a separate database. Rejected: a schema in the same loopback Postgres is
enough and needs no new configuration.

## R17. E0: the validator on verified real files

**Decision:**
- `crawler/evals/recall/e0.py` is new, with the CLI `crawler eval e0`. An uncommitted
  prototype, `crawler/evals/structure.py`, exists only in the `crawler-agent-mission`
  working tree, not on `main`. If it lands first, E0 reuses its ledger reader and
  replaces it; otherwise E0 writes its own (plan, phase 1).
- **Gold set: approved sources only.** The pipeline ledger's approved sources, with
  roles `paper`, `key` and `index_page` (ENEM and the Common Test today: about 194
  papers, 186 keys and 15 index pages), read from the local blob store. The pipeline
  stored those files after their sources were approved.
  - E0 never downloads anything. Storing a file from an unapproved source would break
    the rule from PR #9's review that a pre-approval fetch is a bounded validation
    sample only, never stored and never evidence.
  - E2's expected SAT files join the gold set only after their sources are approved
    through the review queue and the pipeline acquires them.
  - `live_set.yaml` stays in spec 003's live eval, which fetches without storing. Its
    negatives are not part of E0. In E0, keys and index pages are the cases that must
    not pass as papers.
- **Harness:**
  - Each gold file is served to the real `check_urls` code by an `httpx.MockTransport`,
    with its recorded content type and its bytes from the blob store. So the whole tool
    runs, including type checks, active-content refusal, the PDF worker, adaptive pages,
    structure, key status, language and harvest.
  - The fake resolver and virtual clock come from the replay eval.
  - **Offline, the classifier's real predictions are replayed.** `crawler eval e0
    --online` calls the real classifier on every gold file, with budget approval, and
    stores each prediction (page type and confidence) in a local cache keyed by the
    file's sha256 and a version that covers the model and both prompts. Offline E0 serves those cached
    predictions. The verified role stays the ground truth, and the prediction is
    independent of it, so a misclassification still fails the file and shows in the
    metrics.
  - A file with no cached prediction is not given its expected page type. It is counted
    as `classifier_missing` and left out of every rate, and `report --write-baseline`
    refuses an E0 result with any such file. The first baseline therefore needs one
    `--online` run (about 400 classifier calls, shown with their cost before approval).
  - A cache made under an older version is treated as missing, so a classifier
    change forces a fresh `--online` run before the baseline moves.
  - A diagnostic mode, `--assume-classifier`, still feeds the verified role's page type,
    to isolate the non-classifier checks. Its numbers are labelled as such and never
    reach the baseline.
- **Expected verdicts:**

  | Role | Expected |
  |---|---|
  | `paper` | `passed` |
  | `key` | not passed as a paper, and recognised by `keyfiles` as a key |
  | `index_page` | not passed as a paper, and its harvested links include that edition's approved papers (a real-page check of R4) |

- **Metrics:** spec FR-004c. Misses list exam, role, reason code, item count and choice
  counts, never text.
- **Baseline:** the counts go into `baseline.json` under `e0`, and `recordings_version`
  is the hash of the gold list (URL and sha256).
- **Verified index for E1.** The gold list's exam, redacted URL and role (no hashes, no
  content) are also written to the committed `dumps/verified_index.yaml`. E1 reads it to
  report the share of verified files each discovery method found, offline in CI. CI does not run E0, because the files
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
- Fetch the live set and E2's files into the blob store (`e0 --fetch`). Rejected in
  review: those sources are not approved, so storing their files breaks the
  validation-sample rule.
- Commit small real excerpts. Rejected: copyright, and FR-021.

## Resolved unknowns

No `NEEDS CLARIFICATION` remains. Three spec-level defaults are set here:
- page 2 is measured, not built (R8);
- one fetch per URL through a merged `check_urls` tool (R9);
- site discovery as a `site` mode of `web_search` (R15);
- the online-assessment mode, live model over the recorded web (R12).
