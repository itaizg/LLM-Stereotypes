# Plan: Gemini as the judge of the search step, and the timeouts, as two tracks

Written 2026-12-20, after a mix-up. Two separate jobs:

- **Track A: investigate the timeouts offline.** No live Gemini requests. Gemini is
  not the investigator.
- **Track B: replace `judge_draft.py` with a judge of the step's output.** Gemini
  judges (1) the index and (2) the sites the crawler reaches first.

Decisions from the owner on 2026-12-20: replace the current judge (drop the per-hub
review of the drafted `expected.yaml`), and stop probing Gemini.

Earlier notes stay in `judge-timeout-plan.md`: the P1/P1b probe results (two models,
all HTTP 503 "high demand") and the hypotheses. The commits `5f92e38` (timeout back to
120 s) and `07a9494` (stepped retries, stop after 3 overloaded hubs) are on
`feat/crawler-search-recall`.

## What "the step's output" is

Spec 005 builds four evals around crawler discovery. Two kinds of recorded output
exist today under `crawler/evals/dumps/`:

| Output | Where | Size now | What it is |
|---|---|---|---|
| **The index** | `search/` (54 files) and `sites/` (36 files) | 1,036 search hits; site-index candidates from Brave/Tavily operators, sitemaps and the Common Crawl index | URLs and titles the search and index methods return |
| **Sites first crawled** | `hubs/` (727 recordings) | 727 hub pages with their outbound links | The pages E1 labelled `hub`, fetched once and recorded |

The existing target to judge against: `labels.yaml` holds **1,319 human-confirmed
labels** (83 `exam_file`, 466 `hub`, 770 `irrelevant`). The deterministic rule in
`suggest.py` agreed with the human on only **584 of 1,319 (44%)**. That is the room a
judge could help with, and the benchmark to measure it against.

This is the item already in `TODO.md` ("LLM or Jev judge for dump labels") and the
spec says the same thing in its assumptions: no LLM labels hits in spec 005's evals, so
the evals never grade the agent with itself; a judge is deferred. Gemini is not the
crawler's model (the crawler runs on Anthropic), so the independence rule holds.

## Track B: the judge

**What it does.** Reads recorded output only, sends only URLs, titles and anchor
text (never page text or file bytes, same rule as the dumps), and returns for each
item one of `exam_file`, `hub`, `irrelevant` (the existing `LabelValue`) with a
five-word reason.

**Two surfaces, one label set:**

1. *The index.* Each search hit and each site-index candidate: URL, title, the exam
   and the method that found it. Question: is this an exam file, a hub that lists
   them, or irrelevant for this exam?
2. *Sites first crawled.* Each hub recording: the hub URL and its outbound links, by
   hop. Question: is this really a hub for this exam, and which of its links are exam
   files? (This replaces the old draft-vs-hub review, using the same outbound-link
   data.)

**Rules it must keep** (from spec 005 and `TODO.md`):

- Advice only. Its verdicts go to a report. It never writes `labels.yaml` or
  `expected.yaml`; a person confirms every label.
- It is measured before it is trusted: on the 1,319 confirmed labels, report
  agreement rate and a confusion matrix per label, next to the rule's 44%. Only if it
  beats the rule does it get to pre-fill suggestions, and a person still confirms.
- Paid and live: it prints its plan (requests, model, batch size) and asks a person at
  the terminal first. It logs progress per the script-logging rule.
- The model name stays an option. `gemini-4-hydrogen` was overloaded on 2026-12-20; do
  not assume it.

**Design choices to settle with the owner (my recommendation first):**

| Question | Recommendation | Why |
|---|---|---|
| Batch size per request | ~40 items, grouped by exam | 1,319 labels then take about 33 requests, each small. A smaller request is cheaper to retry and less likely to hit a long generation. |
| Unit for the index surface | per search-hit and per candidate, in one prompt per exam | Same label set as the human labels, so the comparison is direct. |
| What to do with the old per-hub review | Remove it; keep the hub link data | You chose replace. Consequence: nothing second-guesses the drafted `expected.yaml` any more. |
| Order of work | Benchmark on the confirmed hit labels first, then the hubs | The benchmark has ground truth today; hub judgments have none until `expected.yaml` is verified. |

## Track A: timeouts, offline only

Goal: explain the two 12-16 `ReadTimeout`s without sending anything to Gemini.

**Evidence already in hand:**

- 12-16 run log: gaokao timed out at 120 s with the smallest prompt (25 items, 3.9K
  characters); horaeng (60 items) timed out; enem answered in 5.6 s.
- 12-20 probes: every request, on two models, got HTTP 503 "high demand". The server
  held requests for 18 to 213 s before refusing on the first run, and under 4 s on the
  second.

**Offline steps:**

1. **Read Google's own words.** Use the Gemini API docs (Context7 and the rate-limit
   and error pages) for what a 503 `UNAVAILABLE` means, whether it can be slow, the
   documented timeouts, and what the compat endpoint says about retries. Record what
   the docs state and what they leave out.
2. **Check our client.** `httpx.Timeout(120, connect=15)` applies 120 s to every
   phase, and a non-streamed call can only fail as a whole. Confirm from the code and
   the httpx docs what exactly raised `ReadTimeout`, and that a held 503 would look
   identical.
3. **Re-read the 12-16 log for timing.** Heartbeat lines give when each request
   started. Check whether both timeouts began while the hub list was still early, and
   whether any request after them succeeded (none ran, the run was stopped).
4. **Estimate size effects without a request.** Token estimates per prompt (offline
   tokenizer or a characters-per-token ratio), compared with the one success.

**Where live evidence will come from instead:** the new judge, not a probe. It logs,
per request, the time to the answer, the HTTP status, the retry steps taken and (from
a non-streamed answer) `usage`. The first approved benchmark run then tells us whether
timeouts still happen, on small batches, with real latency numbers. That keeps Gemini
the judge and not the thing under investigation.

**Done when Track A ends** with a short written conclusion, labelled either "capacity
explains it" with the evidence, or "unexplained, to be watched in the judge's logs".
I will not claim a cause the offline evidence cannot support.

## Order of work

1. Owner confirms the choices in the Track B table (and says if the hub surface should
   be in the first version).
2. Track A steps 1-4 (read-only, quick).
3. Write the new judge (`crawler/evals/recall/judge.py`), tests against a mock
   transport only, and reuse the retry and stop-early code already committed.
4. Dry run to print the plan and sizes; the owner approves the first live benchmark.
5. Report agreement vs the rule and the latency log; write the conclusion on timeouts.
6. Remove `judge_draft.py` and its tests once the new judge replaces it.

## Not done

- Nothing is built yet. No live request has been sent in this track.
- The spec says no LLM labels hits for spec 005's evals. Using the judge for
  suggestions changes that line, so the spec, its FR-003a note and `TODO.md` need
  updating in the same change.
