# Mission: Crawler search recall — dozens of sources per run

## Summary

In the runs so far, one crawler run found 3–5 exam PDFs (single-run counts, not estimates, so no interval is claimed), while a plain Google search for `sat past papers` shows dozens of pages, many of which list several PDFs each. The last run (`cr_20261207T150702_2059`) used all 75 turns, ran 18 searches, probed 102 URLs and passed 2. Two causes are visible in the code: each URL costs the LLM one tool call, and a page yields only its first exam link. The College Board paper page links 54 PDFs, and a run can surface 1 of them. Which stage loses the most is not yet measured, because search hit counts aren't traced. So this mission **starts with evals**: measure recall at search, browse and end-to-end, record a baseline, then change only what the evals show is losing sources.

## Goals

1. **Evals first (a required first step).** Build and baseline these three evals before any crawler change:
   - **E1 Search recall:** does a plain query bring dozens of relevant results? Use a query set of ~3 plain queries per catalog exam (`sat past papers`, `enem provas anteriores pdf`, `수능 기출문제 pdf`…). Dump the top 40 hits per query × provider, and hand-label each hit as `exam_file`, `hub` or `irrelevant`.
   - **E2 Browse yield:** do result pages give enough examples? Use a set of hub pages, each labelled with the exam files it should yield. Score the recall and precision of the harvested links, and the hops each needed.
   - **E3 End to end:** start one run from the single query `sat past papers` on `configs/simple_run.yaml`. Count the sources found, then passed, and the keys located.
2. **Search dumps as evals.** Commit the recorded search results and hub link lists under `crawler/evals/dumps/`, so E1–E3 replay offline in CI. A live `crawler eval dump` command, approved and budgeted, refreshes them.
3. **Raise recall where the evals point.** These are the expected fixes, each to be confirmed against the baseline:
   - Trace search hit counts.
   - Harvest every exam link on a page, not just the first.
   - Follow one same-site hop to a hub page.
   - Move probe and sample batching from the LLM into code.
   - Fetch a second results page when the first is mostly relevant.

## Non-goals

- Changing validation checks 2–4, downloading full files, extracting questions, or touching `harness/`.
- A general web crawler. Hops are same-site only, depth ≤1, and only along links with exam terms.
- Matching Google's numbers. Google isn't a provider. E1 measures Tavily and Brave and reports any gap as a finding.
- New exams or languages beyond the current catalog scope.

## Constraints

- Every existing crawler rule still holds: robots.txt, terms and consent before any request, no login, paywall or CAPTCHA bypass, a ≥5 s host slot, network safety, and content as data.
- A 403 to our user agent is recorded as `blocked`, with no spoofing or retries. One example is `testbase.co.uk/past-papers/`.
- Dumps hold URLs, titles, anchor text, status codes, sizes and hashes only. No snippets or question text go into git or traces.
- Run budgets stay the same. The evals report wall-clock time, bytes and cost per passed source, so harvesting cost is visible.
- Routing and batching rules live in code. The LLM keeps only judgment calls: what to search next, and the origin, exam and year on proposals.
- Python 3.13 and the existing contracts. Spec 003 is updated before code merges.

## Success criteria

1. **Step 1 is done first.** E1–E3 exist, replay offline in CI from committed dumps, and have a baseline committed before any crawler code changes.
2. Each later change reports its delta against that baseline. A change that doesn't move an eval isn't merged.
3. Search hit counts per query are in the trace and in `summary.json`.
4. **E1:** at least 24 relevant hits in the top 40 per catalog-exam query, across both providers. The threshold is confirmed after the baseline. Any shortfall is reported as a provider ceiling.
5. **E2:** at least 0.9 recall of labelled exam files on the hub set. Every blocked hub is reported, not skipped.
6. **E3:** at least 8 SAT digital practice-test papers `passed` with their answer files located, inside the simple budget. The replay and live results are reported side by side.
7. No regression in the existing replay eval, `live_set.yaml`, or the safety and idempotency criteria.
