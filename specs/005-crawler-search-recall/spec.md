# Feature Specification: Crawler Search Recall

**Feature Branch**: `005-crawler-search-recall`

**Created**: 2026-12-08

**Status**: Draft

**Input**: Mission brief `docs/briefs/crawler-search-recall-mission.md`: "Crawler search
recall: dozens of sources per run. Evals first, then change only what the evals show is
losing sources."

## Background

One crawler run (spec 003) finds 3–5 exam PDFs. A plain web search for `sat past papers`
shows dozens of pages, and many of them list several PDFs each. The last measured run
(`cr_20261207T150702_2059`, average budget) used 75 of 75 turns. It ran 18 searches,
probed 102 URLs, sampled 59, wrote 82 proposals, and passed 2. These are counts from
single runs, quoted to motivate the work, not estimates: no interval can be given from
one run, and none is claimed. The numbers this feature reports come from its evals,
and the online E3 assessment reports a 95% interval over repeated runs.

The code shows two causes of loss:

- **Turn budget:** each URL costs the LLM one tool call, so the turn budget runs out
  before the candidates do.
- **One link per page:** a results page yields only its first exam link. The College
  Board paper practice-test page links 54 PDFs, and a run can surface only 1 of them.

A third loss is likely. The College Board practice-tests landing page has no PDF links.
It links to the paper page, and the crawler never follows a link from one page to
another.

Two more problems sit outside the turn budget:
- **Plain search is a narrow door.** For exams whose official sites the catalog already
  names, the site itself lists its files: its sitemap, and the Common Crawl index of that
  domain. Search operators (`site:`, `ext:pdf`) also ask a provider for exactly those
  files.
- **The validator is measured only on synthetic files.** The existing live eval checks 18
  URLs by hand, and the structure eval checks one step. Nothing measures the whole
  `sample_content` tool on real, verified files. Without that, a "passed" count can't be
  trusted.

Which stage loses the most is not yet measured, because search hit counts are not
recorded. This feature therefore makes **measurement the required first step**. It
builds four evals and records a baseline: E0 (validator accuracy on verified real
files), E1 (discovery recall), E2 (browse yield) and E3 (end to end).
Only then does it change the crawler, and only where the evals show sources being lost.

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Measure discovery recall from recorded searches and site lists (Priority: P1)

The maintainer wants to know whether a plain query brings back dozens of relevant
results, and how much more the site-based methods find: operator queries, sitemaps and
the Common Crawl index.

A fixed query set holds about 3 plain queries per catalog exam, such as
`sat past papers`, `enem provas anteriores pdf` and `수능 기출문제 pdf`. For each query
and each search provider, the top 40 hits are recorded once into a dump. A person labels
each hit `exam_file`, `hub` or `irrelevant`. The search-recall eval (E1) replays the
dumps offline and reports the relevant hits per query and provider.

For each catalog exam with known official domains, the same refresh also records three
site-based candidate lists:
- operator queries, such as `site:satsuite.collegeboard.org ext:pdf` on Brave, or the
  domain filter on Tavily;
- the URLs listed in the domain's sitemaps;
- the domain's URLs in the Common Crawl index.

E1 reports the relevant URLs found by each method, by all methods together, and what
each method adds that no other method found. That includes Brave's second results page.

**Why this priority**: every later fix depends on knowing whether the providers return
enough relevant results. If they don't, no crawler change can reach dozens of sources,
and that is the first finding to report. This story is the required first step.

**Independent Test**: with the network disabled, run E1 against the committed dumps and
labels. It prints, for each query and provider, the number of `exam_file`, `hub` and
`irrelevant` hits in the top 40, plus totals per exam. Re-running gives identical
numbers.

**Acceptance Scenarios**:

1. **Given** committed dumps and labels for the query set, **When** E1 runs with no
   network, **Then** it reports the relevant hits (`exam_file` + `hub`) in the top 40
   for every query × provider pair, and it makes no outbound request.
2. **Given** a dump hit with no label, **When** E1 runs, **Then** the hit is reported as
   `unlabelled` and counted apart. It is never treated as relevant or irrelevant.
3. **Given** a maintainer with an approved budget, **When** they run the live dump
   refresh, **Then** new dumps are written with the date, provider and query of each.
   Labels that still match a URL are carried over, and new URLs are left unlabelled.
4. **Given** a provider that returns fewer than 40 hits for a query, **When** E1
   reports, **Then** the shortfall is shown as a provider ceiling for that query, not as
   a crawler failure.
5. **Given** recorded site lists for `satsuite.collegeboard.org`, **When** E1 runs,
   **Then** it reports how many of the SAT files a person has verified each method found
   (plain query, operator query, sitemap, Common Crawl index), and how many all methods
   found together.
6. **Given** Brave's recorded second results page, **When** E1 runs, **Then** it reports
   the relevant URLs on that page that no other method found (the page-2 gain).

---

### User Story 1b - Measure the validator on real, verified files (Priority: P1)

The maintainer wants to know whether the validator (today the `sample_content` tool, after
the probe) judges real files correctly, before any "passed" count is trusted. It downloads
a candidate, checks that it is
downloadable and parses, checks for multiple-choice structure, classifies its page type
and language, records answer-key status, and harvests its links.

The validator eval (E0) runs the whole tool on files whose role a person has already
verified:
- the papers, answer keys and index pages the exam pipeline (spec 001) fetched and a
  human approved, about 190 papers, 190 keys and 15 index pages for ENEM and the Common
  Test;
- the SAT files a person lists as expected on the hub set (story 2), once their sources
  are approved and the pipeline has fetched them.

Every file comes from an approved source. E0 never downloads a file: before approval, a
fetch is only a bounded validation sample that stores nothing and is never evidence.
The files stay in the local blob store and are never committed. E0 reports, for each
exam and role, how often the tool's verdict matches the verified role, and why it
missed.

**Why this priority**: E3 counts what the validator passes. If the validator rejects real
papers or passes answer keys, every recall number above it is wrong. This eval is part of
the required first step.

**Independent Test**: with the blob store present and the network disabled, run E0. It
prints, for each exam × role, the number of files, the verdicts that match, and the
reasons for misses. It also prints paper recall, the rate of keys and index pages wrongly
passed, language accuracy, the share of papers whose answer key was located, and the
share of an index page's approved papers that harvesting found.

**Acceptance Scenarios**:

1. **Given** an approved ENEM paper in the blob store, **When** E0 runs, **Then** the tool
   passes it as downloadable and multiple-choice, in Portuguese. A miss is listed with its
   reason code.
2. **Given** an approved answer-key PDF, **When** E0 runs, **Then** the tool does not pass
   it as a multiple-choice paper, and it is recognised as an answer key.
3. **Given** an approved index page, **When** E0 runs, **Then** the tool does not pass it
   as a paper, and its harvested links include the approved papers of that edition.
4. **Given** the same files, **When** E0 runs twice, **Then** the results are identical.
   The classifier is replaced by a recorded label offline, and the real classifier runs
   only in E0's paid online mode.

---

### User Story 2 - Measure browse yield on hub pages (Priority: P2)

The maintainer wants to know whether browsing the result sites gives enough examples.

A set of hub pages, drawn from the hits E1 labelled `hub`, is recorded, each with its
outbound links and the exam files a person expects it to yield. The College Board paper page is in the set, with its 54 linked
PDFs, and so is the practice-tests landing page that links to it. The browse-yield eval
(E2) replays the recorded pages through the crawler's link harvesting. It scores recall
and precision against the expected files and reports the hops each file needed.

**Why this priority**: this eval isolates the "one link per page" and "no hop" losses
from search quality. It tells whether harvesting and hopping are worth changing, and by
how much.

**Independent Test**: with the network disabled, run E2 on the committed hub set. It
prints recall, precision and hop counts for each hub and for the set as a whole.

**Acceptance Scenarios**:

1. **Given** the recorded College Board paper page and its 54 labelled exam files,
   **When** E2 runs, **Then** it reports how many of the 54 the harvester returned, and
   which ones it missed.
2. **Given** the recorded practice-tests landing page, which has no PDF links but links
   to the paper page, **When** E2 runs, **Then** it reports the files reachable at hop 1
   apart from the files at hop 0.
3. **Given** a hub that answered 403 to the crawler when it was recorded, such as
   `testbase.co.uk/past-papers/`, **When** E2 runs, **Then** the hub is listed as
   `blocked` in the report and is left out of recall. It is never skipped silently.

---

### User Story 3 - Record a baseline and gate changes on it (Priority: P3)

The maintainer runs the end-to-end eval (E3). It starts one crawler run from the single
query `sat past papers` on the simple budget and counts the sources found, then passed,
and the answer keys located. E3 runs offline on recorded responses, and on demand live.
E0–E3 results are committed as the baseline. Every later crawler change reports its
delta against that baseline. A change that moves no eval is not merged.

**Why this priority**: the baseline turns the expected fixes into measured claims, and it
is what makes the mission defensible. It needs E1 and E2 to exist first.

**Independent Test**: run E3 in replay mode, driven by the scripted policy as in CI. It
prints found, passed and keys located,
and the cost, wall-clock time and bytes per passed source. Compare against the committed
baseline file: the delta is printed for each metric.

**Acceptance Scenarios**:

1. **Given** no baseline is committed yet, **When** someone proposes a crawler code
   change under this feature, **Then** the change is not merged until E0–E3 and their
   baseline are committed.
2. **Given** a committed baseline, **When** a change is evaluated, **Then** the report
   shows each E0–E3 metric before and after, side by side.
3. **Given** any crawler run, **When** it finishes, **Then** the run summary and its
   trace hold the hit count of each search it made.
4. **Given** a live E3 run, **When** it finishes, **Then** its results are reported next
   to the replay results for the same query and budget.

---

### User Story 4 - Raise recall where the evals point (Priority: P4)

Once the baseline exists, the crawler changes only at the stages the evals show losing
sources. The expected changes are below, and each is kept only if it moves an eval:

- Harvest every exam link on a page, not only the first.
- Follow one same-site hop from a result page to a hub page.
- Batch probes and samples in code, so one LLM decision covers many URLs.
- Download each URL once: the probe and the sample share one fetch.
- Discover site files directly: for an official domain, collect candidates from operator
  queries, the domain's sitemaps and the Common Crawl index.

A second page of plain-query results is **not** a planned change. E1 measures its gain
over the site-based methods, and it is proposed only if that gain shows up.

**Why this priority**: this is the outcome the user wants, more sources per run. It comes
last because, without the evals, it could not be shown to work.

**Independent Test**: for each change, run E1–E3 in replay mode (and E0 locally when validation changes) and compare against the
baseline. The change ships only with a positive delta on at least one eval and no
regression on the others.

**Acceptance Scenarios**:

1. **Given** the recorded College Board paper page, **When** the crawler processes it,
   **Then** every linked exam file and answer file becomes a candidate, not just the
   first.
2. **Given** the recorded practice-tests landing page, **When** the crawler processes it,
   **Then** it follows the same-site link to the paper page, one hop deep, and harvests
   the files there.
3. **Given** a run with a fixed turn budget, **When** search returns 40 candidates,
   **Then** they are probed in batches without one LLM tool call per URL.
4. **Given** the agent picks an official domain, such as `satsuite.collegeboard.org`,
   **When** it asks for site discovery, **Then** the code returns candidates from that
   domain's sitemaps, its Common Crawl index entries and operator queries, de-duplicated
   by normalised URL and filtered by the relevance rule.
5. **Given** a batch of PDF candidates, **When** they are validated, **Then** each URL is
   downloaded once, and the trace shows one request per URL for validation.

---

### Edge Cases

- **A hub links to another site.** Hops stay on the same site, so the link is recorded
  as a candidate to search or probe and is not followed.
- **A page links both a question paper and its answer or scoring file.** Both are
  harvested and linked to each other, so the key status is evidenced.
- **The same file appears in many results.** It is counted once in E1 to E3, by its
  normalised URL, and is probed once.
- **A provider changes its ranking between dump refreshes.** Replay uses the committed
  dump only. A refresh is a deliberate, reviewed change to the dumps, and its effect on
  E1 is reported.
- **A change surfaces a file that was never recorded.** E3 replay counts it as
  `unrecorded`, not passed or failed, and the report asks for a dump refresh.
- **A label is disputed.** Labels live in a reviewable file, and changes to them show up
  in review like any other change.
- **A hop target is blocked by robots.txt, or answers 403.** The target is recorded as
  `blocked`, with no retry and no change of user agent.
- **A sitemap is huge or nested.** Sitemap indexes are followed one level to their child
  sitemaps, on the same site, under the usual request rules and a size limit per file.
  Only URLs that pass the relevance rule are kept, and the total listed is reported.
- **Common Crawl lists a file that is gone.** Common Crawl lags the live web, so every
  candidate it lists is still validated live. A gone file fails with its real reason.
- **A site has no sitemap and no Common Crawl entries.** Site discovery falls back to
  operator queries, and E1 reports the empty methods for that domain.
- **A page has hundreds of links.** Harvesting keeps every link that carries exam terms
  or a document extension, with no per-page limit, and drops the rest (navigation,
  footers). The worklist stays bounded by the run budget, not by the page.

## Requirements *(mandatory)*

### Functional Requirements

**Evals and dumps (step 1, required before any crawler change)**

- **FR-001**: The project MUST hold a versioned query set with about 3 plain queries per
  catalog exam, written in each exam's languages.
- **FR-002**: The project MUST hold recorded search dumps: the top 40 hits per
  query × provider, or the provider's maximum when it is lower (Tavily returns at most 20
  per query, research R1). Each hit has its URL, title, rank, provider, query and record
  date.
- **FR-003**: Each dump hit MUST be able to carry one human label: `exam_file`, `hub` or
  `irrelevant`. An unlabelled hit MUST be reported as `unlabelled`.
- **FR-003a**: A deterministic rule MUST suggest a label for every dump hit, from its file
  extension, exam terms in the URL or title, and known exam domains. A person confirms or
  corrects each suggestion. Only confirmed labels count in E1. An unconfirmed suggestion
  is reported as `unlabelled`, and the report gives how many suggestions the person
  corrected.
- **FR-003b**: For each official domain of a catalog exam, the refresh MUST also record
  three candidate lists: operator-query results (`site:` and `ext:`/`filetype:` on Brave,
  the domain filter on Tavily), the URLs in the domain's sitemaps, and the domain's
  entries in the Common Crawl index. Every URL that passes the relevance rule is kept,
  never a shortened list, and each list keeps its total count. A list the method could
  not finish (a size limit, a request limit, a back-off) MUST be marked incomplete, and
  E1 MUST report it as incomplete, not as complete recall. These candidates are labelled
  like search hits (FR-003, FR-003a). Each list also keeps the number of URLs the rule
  rejected and a random sample of them, labelled the same way.
- **FR-004**: The search-recall eval (E1) MUST report the relevant hits in the top 40 for
  each query × provider pair, and totals for each exam and each provider. For each query
  it MUST also report the combined count: both providers' top 40 merged, with duplicate
  URLs (normalised) counted once.
- **FR-004a**: E1 MUST report, per catalog exam, the relevant URLs found by each discovery
  method (plain query per provider, operator query, sitemap, Common Crawl index), by all
  of them together, and the unique gain of each method, including Brave's second results
  page. Where a person has verified files for the exam, E1 MUST also report the share of
  them each method found. E1 MUST also report, per site list, the share of the sampled
  rejected URLs that a person labelled relevant, with its 95% interval, because the
  other counts cannot see a file that the relevance rule rejects.
- **FR-004b**: The validator eval (E0) MUST run the whole validation path (today the probe
  and `sample_content` steps, merged into one tool by this feature) on files
  whose role a person has verified: the exam pipeline's approved papers, keys and index
  pages, including the hub set's expected files once their sources are approved and
  acquired. It reads the local blob store, commits no file, makes no network request, and
  never stores a file from an unapproved source.
- **FR-004c**: E0 MUST report, per exam × role: file count, matching verdicts, and miss
  reasons. Overall it MUST report paper recall, the false-pass rates for keys and for
  index pages, language accuracy, the share of papers whose key was located, and the
  share of an index page's approved papers that its harvested links include.
- **FR-004d**: E0 MUST be deterministic offline. Offline it replays the real
  classifier's predictions, cached locally by an earlier paid online run, never the
  verified role's expected page type, so classifier errors still count. A file with no
  cached prediction is excluded and reported. A paid online mode with the real classifier
  MUST be available on demand with an approved budget. E0's counts, never the files, go into the
  baseline. Because the files are not committed, E0 runs locally and not in CI.
- **FR-005**: The project MUST hold a hub set. Each hub records its outbound links,
  anchor text, status code and the exam files a person expects from it. The expected
  files are kept apart from the recorded page, and a refresh MUST NOT change them.
  A hub page is read whole. One that is not read or not parsed in time, or passes
  100 MB uncompressed or 6 million tags, is recorded as unreachable, never as a partial
  page.
  Pages near the limit MUST NOT be held in memory at the same time.
- **FR-005a**: The hub set MUST be drawn from E1's confirmed `hub` labels: up to 5 hubs
  per catalog exam, taken by best rank across queries and providers. The two College
  Board pages (the paper practice-test page and the practice-tests landing page) are
  always included as fixed anchors. A hub that is blocked when recorded stays in the set
  and is reported as `blocked`.
- **FR-006**: The browse-yield eval (E2) MUST report recall and precision of the harvested
  exam files against the expected ones, and the hops each file needed, per hub and
  overall.
- **FR-007**: The end-to-end eval (E3) MUST run the crawler from the single query
  `sat past papers` on the simple budget. It MUST report the sources found, then passed,
  then the answer keys located, along with cost, wall-clock time and bytes per passed
  source.
- **FR-008**: E1, E2 and E3 MUST run offline from committed recordings, with no network
  access, and MUST run in CI.
- **FR-008a**: For E3 replay, each recorded candidate URL MUST carry the verdict the live
  validator gave it during a dump refresh: its check results and reason code, never file
  content. E3's found, passed and keys-located counts MUST come from these recorded
  verdicts. A recorded verdict is the output of the crawler's bounded validation sample:
  it stores no content, and it is a replay fixture only, never evidence for approving a
  source.
- **FR-008b**: E3 replay MUST also build a synthetic stand-in file for each recorded
  candidate from its saved metadata (size, page count, hash, verdict) and run it through
  the validator. Any stand-in whose validator result differs from the recorded verdict
  MUST be reported as a mismatch.
- **FR-008c**: A candidate reached in replay that has no recorded verdict MUST be counted
  and reported as `unrecorded`, never as passed or failed. An `unrecorded` count above
  zero is the signal to refresh the dumps. The refresh MUST record a verdict for every
  URL the E3 replay can reach under the current crawler, so a baseline replay has none.
- **FR-008d**: In CI, E3 replay MUST be driven by a scripted agent policy, in the style
  of the existing replay eval's diligent agent, so the merge gate is deterministic and
  costs nothing. This replay measures what the pipeline can reach, not the model's choices.
  The policy MUST run on whichever tools the crawler offers at each stage of this
  feature, so the baseline is measured before any tool changes. It MUST propose only
  question sources, never a standalone answer key.
- **FR-008e**: The project MUST also offer an online E3 assessment, run on demand outside
  CI with an approved budget. In it, the real model's decisions are measured, either by
  the live model over the recorded web or by replaying recorded model replies (re-recorded
  when a prompt or tool changes). Which of the two is chosen in planning. Its results are
  reported beside the CI replay and the live run, and are not a merge gate.
- **FR-009**: A maintainer MUST be able to refresh the dumps live with one command. The
  command needs an approved budget, records when and how each dump was made, and keeps
  existing labels where the URL is unchanged.
- **FR-009a**: Eval commands MUST leave the crawler's run memory untouched. The dump
  refresh, live E3 and E0's online mode write no URL status, no proposals and no memory
  entries. They ignore earlier runs' "already seen" skips, as a refresh run does, and
  write their proposals to an isolated eval store. They still use the shared host-slot
  limiter, so they stay polite alongside real runs. Two of them MUST NOT run at once
  against the eval store; the second refuses to start.
- **FR-010**: A baseline of E0–E3 results MUST be committed before any crawler behaviour
  changes under this feature.
- **FR-011**: The eval report MUST show each metric's delta against the committed
  baseline.

**Observability**

- **FR-012**: Every search the crawler makes MUST record its hit count in the run's trace
  and in the run summary.
- **FR-013**: Each run summary MUST give counts for each stage: hits, candidates,
  harvested links, hops, URLs checked, validation fetches, proposals, passed, and keys
  located.

**Recall changes (step 2, each one gated on the evals)**

- **FR-014**: Link harvesting MUST return every link on a page that carries exam or answer
  terms, or a document extension. There is no per-page limit.
- **FR-015**: The crawler MUST be able to follow one same-site hop from a result page to a
  linked page whose link carries exam terms. Hop depth MUST NOT exceed 1.
- **FR-016**: Probing and sampling of multiple candidates MUST be batched by code, so one
  agent decision covers many URLs. The agent keeps the judgment calls: what to search
  next, and the origin, exam and year of each proposal.
- **FR-017**: Fetching a second page of plain-query results is NOT part of this feature's
  changes. The dumps record Brave's second page so that E1 can measure its unique gain
  (FR-004a). A page-2 change may be proposed later only if that gain is shown.
- **FR-017a**: Validation MUST download each URL at most once per run. The reachability
  checks and the content checks share one fetch. The fetch is not retried, and two
  overlapping validation requests for the same URL share one fetch and its result.
- **FR-017b**: The agent MUST be able to ask for site discovery for a domain it chooses.
  The code then collects candidates from the domain's sitemaps (found through robots.txt
  `Sitemap:` lines and `/sitemap.xml`), its Common Crawl index entries, and operator
  queries. It de-duplicates them, keeps those that pass the relevance rule, and adds them
  to the worklist. The agent decides which domains; the code does the collecting.
- **FR-017c**: Site discovery MUST stay on the chosen domain. Sitemap fetches go through
  the same request rules as any page (FR-019). Common Crawl index requests go through
  the same per-host slot, one at a time, with a per-run limit large enough for both
  requests on every planned domain. Operator queries count against the search budget.
- **FR-018**: A recall change MUST NOT be merged unless it improves at least one of E0–E3
  against the baseline and regresses none of them.

**Safety and data handling (unchanged rules, restated as requirements for new paths)**

- **FR-019**: Every new request path, whether a hop, a batch or a sitemap fetch,
  MUST pass the existing checks before any request is made: robots.txt, terms and
  consent, the per-host slot of at least 5 seconds, and the network-safety refusal of
  private addresses.
- **FR-020**: A 403 response to the crawler's user agent MUST be recorded as `blocked`,
  with no retry and no change of user agent.
- **FR-021**: Dumps and hub recordings MUST hold only URLs, titles, anchor text, status
  codes, sizes, page counts, hashes and recorded verdicts (check results and reason
  codes). They MUST NOT hold page snippets, question text or full file
  content, in git or in traces. Recorded URLs MUST have secret query parameters (tokens,
  signatures, keys) and userinfo removed, and recording file names MUST be built only
  from validated hostnames and exam ids, never from a URL path.
- **FR-022**: Run budgets (turns, searches, cost) MUST stay at their current values for
  each configuration. Recall must improve within the same budget.

### Key Entities

- **Query set**: the plain queries per catalog exam that E1 measures. It is versioned,
  and each query records its exam and language.
- **Search dump**: the recorded top hits for one query from one provider on one date.
  Each hit has a URL, title, rank and an optional label.
- **Site candidate list**: the URLs one discovery method (operator query, sitemap or
  Common Crawl index) found for one official domain, recorded with its total count and
  date.
- **Verified file**: a file from an approved source whose role (paper, key, index page)
  a person has confirmed, kept in the local blob store. It is E0's ground truth. A
  content-free index of these files (exam, URL, role) is committed as E1's yardstick for
  site discovery.
- **Hit label**: a person's judgment of a hit: `exam_file`, `hub`, `irrelevant`, or
  absent (`unlabelled`). It may start as a rule's suggestion, and counts only once a
  person confirms it.
- **Hub recording**: one page's status code and outbound links with their anchor text.
  It also lists the exam files a person expects from the page, and the hop at which each
  is reached.
- **Recorded verdict**: the live validator's check results and reason code for one
  candidate URL, saved at dump refresh time with its size, page count and hash. E3 replay
  counts it, and a synthetic stand-in built from it re-checks the validator.
- **Eval result**: the metrics of one eval run (E0, E1, E2 or E3), with the mode (replay or
  live), the recording versions used and the date.
- **Baseline**: the committed set of E0–E3 results that every later change is compared
  against.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: **Evals first.** E0, E1, E2 and E3 exist and have a committed baseline
  before the first crawler behaviour change under this feature is merged. E1–E3 replay
  offline in CI. E0 runs locally from the blob store.
- **SC-002**: Every merged recall change reports its delta against the baseline, and none
  is merged without moving at least one eval.
- **SC-003**: Every run summary gives the hit count of each search it made.
- **SC-004**: **E1:** each catalog-exam query reaches at least 24 unique relevant hits
  when both providers' top 40 are merged and duplicate URLs are counted once. Each
  provider's own count is reported beside it. The threshold is confirmed or revised once the baseline is
  known, and any shortfall is reported as a provider ceiling.
- **SC-004a**: **E1, site discovery:** for each catalog exam with official domains, all
  methods together find at least 90% of the files a person has verified for it. The
  threshold is confirmed once the baseline is known.
- **SC-004b**: **E0:** paper recall is at least 0.9, and the false-pass rates for answer
  keys and index pages are at most 0.05. The thresholds are confirmed once the baseline
  is known, and every miss is listed with its reason.
- **SC-005**: **E2:** the harvester recovers at least 90% of the labelled exam files on
  the hub set. Every blocked hub is listed in the report.
- **SC-006**: **E3:** a single run from `sat past papers` on the simple budget passes at
  least 8 SAT digital practice-test papers, each with its answer file located. Replay and
  live results are reported side by side, with the online assessment's results when it
  has run.
- **SC-007**: Cost, wall-clock time and bytes per passed source are reported for E3. They
  are expected to fall from the baseline. Any rise is explained in the change that causes
  it.
- **SC-007a**: In any run, each URL is downloaded at most once for validation, as counted
  from the trace.
- **SC-008**: There is no regression in the existing replay eval, the live eval set, or
  spec 003's safety and idempotency criteria.

## Clarifications

### Session 2026-12-08

- Q: When E3 replays offline, where do the "passed" verdicts come from, since the real
  SAT PDFs cannot be committed? → A: Both. Recorded live verdicts (check results, no
  content) are the source of E3's counts. Synthetic stand-ins built from the saved
  metadata also run through the validator, and any disagreement is reported as a
  mismatch. Unrecorded URLs are reported as `unrecorded`.
- Q: How is E1's "at least 24 relevant hits in the top 40, across both providers"
  counted? → A: Both providers' top 40 merged, duplicate URLs counted once; at least 24
  unique relevant hits per query, with each provider's own count reported too.
- Q: How many of the ~1,440 dump hits must a person label before E1's baseline counts?
  → A: All of them, as a review: a deterministic rule suggests each label and a person
  confirms or corrects it; only confirmed labels count. An LLM/Jev judge is deferred to
  `TODO.md`.
- Q: Which hub pages go into E2's hub set? → A: From E1's confirmed `hub` labels, up to 5
  per catalog exam by best rank, plus the two College Board pages as fixed anchors;
  blocked hubs stay in and are reported.
- Q: In E3's offline replay, what makes the agent's decisions? → A: A scripted policy in
  CI, which gates merges. The real model's decisions are measured in an online
  assessment outside CI, either the live model over the recorded web or recorded model
  replies; the choice is left to planning.
- Q: Is there a smarter way to search than plain Tavily and Brave queries? → A: A
  composition of site sitemaps, search operators and the Common Crawl index, for official
  domains, beside plain queries. Tavily Map/Crawl is rejected, because Tavily's own
  crawler would visit sites outside our robots and slot rules. Exa is not adopted.
- Q: Is a second page of plain-query results still needed? → A: Not as a planned change.
  E1 measures its unique gain over the other methods, and it comes back only if that gain
  shows.
- Q: Should `sample_content` have an eval on real, verified files? → A: Yes. E0 runs the
  whole tool on human-verified pipeline files from approved sources, locally, and joins
  the baseline. (Revised in review: the live set is not fetched into the blob store.)
- Q: What runs twice, and how is it fixed? → A: Validation downloads each URL twice (probe,
  then sample), so the two steps now share one fetch. Eval commands would also read and
  pollute run memory, so they now leave it untouched (FR-009a).

## Assumptions

- The search providers are the two the crawler already uses, Tavily and Brave. Google is
  not a provider, and matching its result counts is out of scope (brief, non-goals). The
  Common Crawl index is a discovery source, not a search provider. It needs no key, and
  its operators ask clients not to overload it.
- Brave supports `site:`, `ext:`/`filetype:` and `intitle:` operators in the query string,
  and Tavily supports a domain filter (`include_domains`).
- Official domains come from the catalog (`pipeline/catalog.yaml` `domains`). The agent
  may also choose a domain it found through search. Site discovery for it follows the
  same rules.
- "Catalog exam" means the exams in the current catalog scope of spec 003. No new exams
  or languages are added.
- Labels are confirmed by the maintainer by hand, starting from a deterministic rule's
  suggestion. No LLM labels hits for the evals in this feature, so the evals do not grade
  the agent with itself. An LLM or Jev judge for labelling is deferred to `TODO.md`.
- Recordings are stored under `crawler/evals/dumps/`. The live refresh is a `crawler`
  CLI subcommand that needs the same budget approval as a run.
- E0's verified files exist only where the exam pipeline fetched them from approved
  sources (ENEM and the Common Test today; the hub set's SAT files once approved and
  acquired). Exams with none are reported as having no E0 coverage.
- The simple and average run configurations are the existing `configs/simple_run.yaml`
  and `configs/average_run.yaml`.
- Spec 003's documents (spec, research, data model) are updated with any change to its
  contracts before the code that changes them is merged.
- Out of scope: changing what validation checks 2–4 decide (E0 measures them, and the
  one-fetch change alters how bytes arrive, not the checks), downloading full files, extracting
  questions, any change to `harness/`, and general crawling beyond one same-site hop.
