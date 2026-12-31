# Research: LLM-as-a-judge for the crawler's search-recall evals

Phase 0 for [plan.md](plan.md). Each entry: Decision, Rationale, Alternatives considered. Code paths are in the `feat/crawler-search-recall` worktree (`~/worktrees/llm-stereotypes-005`).

## R1. Where the judge lives and what it replaces

- **Decision**: a new package `crawler/evals/recall/judge/` replaces `crawler/evals/recall/judge_draft.py` and its tests (FR-009). The overload handling already committed there (`retry_after`, `is_overloaded`, `BUSY`, `BACKOFF_S`, `RETRY_AFTER_MAX_S`, stop after three overloaded units in a row, commits `5f92e38` and `07a9494`) moves into the new client unchanged, with its tests.
- **Rationale**: the recall evals, the recordings, `labels.yaml` and the labelling page are all in `crawler/evals/recall/`; the judge reads and writes the same files. Moving the backoff code keeps one copy (DRY) and keeps behaviour already reviewed.
- **Alternatives**: a top-level `judge/` package (rejected: it would import half of `crawler/evals/recall` anyway); keeping `judge_draft.py` next to the new judge (rejected by FR-009).

## R2. The second classifier's provider

- **Decision**: OpenAI, through its chat-completions endpoint. Both classifiers go through one client function that takes the endpoint, key variable and model name, because Gemini is already called through its OpenAI-compatible endpoint. Keys: `GEMINI_API_KEY` and `OPENAI_API_KEY` from the environment. Both model names are required flags (`--model-a`, `--model-b`); there is no default model (FR-010).
- **Rationale**: FR-024 rules out Google (same provider as classifier A) and Anthropic (the reference labels came from Claude). One request shape for both keeps the client small. The exact model is the owner's choice at run time; the plan does not assume any model is available.
- **Alternatives**: Mistral or another OpenAI-compatible provider (they would also work through the same function; the endpoint is a constant per provider, so adding one is a table entry); a second Gemini model (rejected: correlated errors, FR-024).
- **To verify at implementation** (Context7 or the provider docs, not memory): JSON-mode or structured-output support on each endpoint, and whether `temperature: 0` is accepted by the chosen models.

## R3. Confidence scale

- **Decision**: two levels, `high` and `low`.
- **Rationale**: the combine rule (FR-024) and the review routing need only a yes or no. A number from 0 to 1 invites false precision: a model's stated confidence is not calibrated (spec Assumptions), and it counts only through measured agreement (FR-020). Two levels also make the per-confidence table small enough to read.
- **Alternatives**: a 0–1 score with a threshold (rejected: the threshold would be tuned on the same 1,319 items it is judged on); three levels (rejected: the middle level has no action of its own).

## R4. Reading the page ("reader view")

- **Decision**: reuse the crawler's fetch and parse path. `netsafe.SafeClient` for the request (public addresses only, bounded read, redirects checked), robots.txt respected, `sample.read_page` to parse (HTML with scripts and styles removed; PDFs in the resource-limited `pdf_worker` child, first pages only), then `guard.sanitise_for_model` to remove hidden characters and fake delimiters. If `guard.injection_signals` flags the text, the text is not sent (constitution: flagged text is kept from the model); the item is judged on URL, title and anchor text and marked "page not read" (low confidence, FR-002). The excerpt sent is the page title plus the first 2,000 characters of visible text (a run option).
- **Pages are cached**: the fetched excerpt is stored once per normalised URL under `results/crawler/evals/judge/pages/` (gitignored, never committed: the pages belong to their owners), so both classifiers, the stability re-run and a resumed run see the same text, and a re-run fetches nothing again.
- **Terms** (clarified 2026-12-21, option A): a page is fetched only when robots.txt allows it and either `terms.consent_gate` does not find restrictive terms or the consent file (`consent.load_consent`) covers it. `consent_gate` needs the crawler's run state and services. **T019 answer (2026-12-21): it runs in memory without Postgres.** It reads only `state.terms`, `state.seen` and the safe client and consent file in the services, so `pages.make_terms_check` passes small stand-in objects and the check works offline. A site with no readable terms page has no `terms_url`. **Owner decision 2026-12-22: no terms means free use**, so such a page is fetched (robots.txt still applies). Only a site whose terms restrict automated use is kept from the models (reason `terms`); there is no `terms_unavailable` reason any more. A site whose terms restrict automated use is judged from URL and title, marked "page not read" with reason `terms`, and goes to the queue.
- **Unapproved sources** (owner decision 2026-12-25 for the benchmark, 2026-12-29 for the label command, same limits): both commands may read and cache the pages of labelled search results whether or not their source is approved. This is an exception to the crawler's rule that only a bounded, unstored validation sample is fetched before approval, and it covers `judge benchmark` and `judge label` only. Only the extracted text is kept, in the gitignored page cache: a PDF is read for its first pages and the file itself is not stored. Neither command approves a source.
- **Politeness**: a robots.txt crawl-delay is honoured; otherwise at most 1 request per second per host and 4 hosts at once (`--fetch-rate`, `--fetch-hosts`). `netsafe.SafeClient` has no pacing of its own, so `pages.py` adds it.
- **Rationale**: the guard and fetch code is reviewed, tested and already meets the constitution's untrusted-input rules; a second fetch path would have to re-earn all of that.
- **Alternatives**: a headless browser for script-rendered pages (rejected: a new heavy dependency for a minority of pages; script-only pages are marked and go to review); sending whole pages (rejected: cost and the 30k-token batch cap, FR-008).

## R5. Batching under a size cap

- **Decision**: items of one exam are packed in order into a batch until the next item would pass the cap (default 30,000 tokens; characters from U+0370 up count one token each and the rest a third. Until 2026-12-23 every character counted a third, which put the largest Chinese, Korean or Hebrew batch at about 73,000 by this estimate) or the batch reaches 40 items. Each item carries a short id (`i01`, `i02`, …) and the answer must return every id exactly once; answers are matched by id, never by position (spec edge case). An item that alone passes the cap is sent alone with its excerpt cut to fit, and its verdicts carry `excerpt_cut: true`.
- **Rationale**: FR-008 as clarified. A character-based estimate needs no tokenizer dependency; overestimating is the safe side of a cap.
- **Alternatives**: a provider tokenizer (rejected: two different tokenizers, one more dependency, and a cap only needs a safe bound).

## R6. The answer format and its validation

- **Decision**: the prompt asks for JSON `{"items": [{"id", "label", "confidence", "reason"}]}` (schema in [contracts/model-answer.schema.json](contracts/model-answer.schema.json)), parsed into a Pydantic contract at the boundary. A fenced block is tolerated (as `judge_draft.parse_answer` does). Per item: unknown id, missing id, duplicate id, label outside the three values → "no verdict" with the cause; confidence missing or not `high`/`low` → treated as `low` (spec edge case). Whole reply not JSON → every item in the batch gets "no verdict" and the batch is logged for a retry on resume.
- **Rationale**: the constitution's rule for trust boundaries (narrow `Any` to a contract before it crosses into logic), and the spec's "never match by position".
- **Alternatives**: provider-specific structured output only (kept as an option per R2, but the validation above runs either way, because neither provider's schema mode is trusted blindly).

## R7. Statistics for the gate

- **Decision**:
  - Per classifier, per item: `correct` is 1 when its label equals the reference label. Items with no verdict from that classifier are left out of its comparisons, and the report gives the count (FR-007).
  - Gate (a) classifier vs rule and (b) classifier vs always-`irrelevant`: paired comparison on the same items, using `harness.stats.contrast_from_means` (per-item 0/1 maps; it returns the paired difference, its bootstrap 95% CI, and `distinguishable_from_noise`). The four contrasts (2 classifiers × {rule, baseline}) get Holm correction (constitution: pairwise comparisons use Holm). A pass needs a positive difference and both of these: the bootstrap 95% interval excludes zero and the Holm-adjusted McNemar p-value (`mcnemar_p` from the same call) is below 0.05. If they disagree the check fails and the report says why.
  - Gate (c) `exam_file` recall and the FR-020 high-confidence agreement: a proportion with a Wilson 95% interval (`scipy.stats.binomtest(...).proportion_ci(method="wilson")`). Both pass on the measured value (recall ≥ 0.90, high-confidence agreement ≥ 0.95, clarified 2026-12-21); when the interval's lower end is below the mark, the result reads "pass (interval includes <lower end>)".
  - Stability (FR-022): 120 items by default, 40 per reference label (all if fewer), seeded selection, re-sent to both classifiers. Change rate per classifier and per confidence level, with a Wilson interval. A combined high-confidence verdict that would have changed counts as a miss in FR-020.
  - Every rate in the report (agreement overall and per confidence level, classifier-to-classifier agreement, share routed to review, share of pages read, stability change rates) carries a Wilson 95% interval; plain item counts do not (constitution: every reported number carries a CI).
- **Rationale**: reuse the harness's tested paired-contrast code (constitution DRY; `crawler/` may import `harness/`, and `harness/` never imports `crawler/`). Wilson is the standard interval for a single proportion and behaves well near 0.9–1.0 and at n = 83.
- **Alternatives**: McNemar's exact test as the gate (it gives a p-value, not the interval the spec asks to show; it can be added beside the CI if wanted); a normal-approximation interval for recall (rejected: poor near 1.0 with n = 83).

## R8. Where state lives (no hidden state)

- **Decision**:
  - A run writes `results/crawler/evals/judge/<run_id>/`: `verdicts.jsonl` (appended per finished batch, so a paid answer survives a crash; resume reads it), `report.json`, `report.md`, `run.log` (per request: time, status, retries, usage) and `plan.json` (what was approved).
  - **The gate is the benchmark report itself.** `crawler eval judge label` takes `--gate <report.json>`, checks that it passed, and applies the carry-over setting (`--carry-over any|family|exact`, default `any`, FR-023) against the models it names. There is no separate "gate passed" flag file.
  - Provenance goes into `labels.yaml` (R9).
- **Rationale**: a reader can see, from the command line alone, which measurement allowed which labels. `results/crawler/` is already gitignored; the owner may commit a headline report by hand, as CLAUDE.md does for headline runs.
- **Alternatives**: a gate flag in the dumps tree (rejected: hidden state, and the dumps tree is hashed by its manifest).

## R9. Provenance in `labels.yaml` without rewriting the existing 1,319 rows

- **Decision**: `HitLabel` gains optional fields:
  - `source` (`person` or `judge`);
  - `judge`, a `JudgeRecord`: both models, both labels and confidences, the models the pass was measured on, the gate report's run id, the labelling run's id, both reasons, and recorded_at;
  - `overturned`: the `JudgeRecord` a person replaced (FR-026);
  - `spot_check`, `unverified` and `prompted_by_judge` (R14). They are written only when set (`model_dump(exclude_none=True)` for these fields), so the existing rows serialise byte for byte as today and SC-003 holds before the gate passes. A row without `source` is an existing label of unknown provenance; the report says so (FR-021). Writes go through the same lock and manifest re-bless as `answer_labels`.
- **Rationale**: one file stays the single source of labels (DRY); the recall evals keep reading it unchanged.
- **Alternatives**: a separate `judge_labels.yaml` (rejected: two files to merge in every eval and in the page); writing `source: null` on every row (rejected: rewrites 1,319 rows and breaks SC-003).

## R10. The review page

- **Decision** (2026-12-28, replaces "extend `crawler eval label --web`"): a second page of the run console, at `/review`. `crawler eval judge review` prints one JSON object with all five views, and with `--save` it first reads the owner's decisions from standard input. The console runs that command and passes its JSON through. Contracts: [contracts/review-page.md](contracts/review-page.md), [contracts/cli.md](contracts/cli.md).
- **Rationale**: the owner wants one UI. The console may not import `crawler/` (`tests/crawler/test_crawler_guard.py`), and running a command is how it already reaches the pipeline. The label rules stay in one place, the crawler, and work without the console.
- **Cost**: each load or save starts a Python process that checks the recordings, a few seconds. Decisions are therefore saved in batches, and a save returns the new state so no second load is needed.
- **Alternatives**: extending `label --web` (rejected by the owner: a second UI); a link or frame from the console to that page (rejected: two servers to start, and the console forbids frames); importing the crawler (rejected: breaks the import rule); a long-running helper process (rejected: more to stop and supervise than a few seconds are worth).
- **Which verdicts are shown**: the newest run that has a verdict for an item, so labelling one exam does not hide another's queue. The report and the "check reference" list come from the newest report.
- **Two people or two tabs**: every state carries `labels_version`, the sha256 of `labels.yaml`. A save names the version it was made against and is refused when that has changed.

## R11. Judge settings from offline evidence (supporting note)

- **Decision**: a written `judge-settings-note.md` in this feature directory, built from four sources: Google's documentation on 503, `UNAVAILABLE` and long replies (read on the web, cited by URL and date); the client code at the time (`httpx.Timeout(300, connect=15)` then, 120 s now; whether a server holding a request before a 503 shows up as a read timeout); the timing lines of the 2026-12-16 run log; and prompt sizes of the timed-out hubs against the one request that succeeded (counted from the recordings, R5's estimate at the time, characters ÷ 3). It ends with the label "capacity explains it" or "unexplained, to be watched in the judge's logs", the list of what it could not test, and the judge's starting settings with the evidence for each (FR-017): read timeout, retry steps, batch cap. It sends no Gemini request (FR-017).
- **Provider facts checked against the docs (2026-12-21)**: OpenAI accepts `response_format: {"type": "json_object"}` (the prompt must say "JSON"); Gemini's OpenAI-compatible layer documents only schema-based structured output, so no `response_format` is sent to Gemini and every reply is validated anyway (R6). Some Gemini and OpenAI reasoning models ignore a custom temperature or accept only the default (OpenAI's o-series and GPT-5 family answer a custom value with a 400 that names `temperature`), so temperature is a per-classifier setting (`--temperature-a`, `--temperature-b`, default 0, `none` leaves it out of the request) and both values are recorded in `plan.json` and the report. A 400 that names `temperature` is asked again once without it (a refused request is not billed), and the report then shows the temperature as not sent.
- **Starting values until the settings note decides**: read timeout 120 s, connect 15 s, retry waits 5/30/120/240/240 s, Retry-After capped at 300 s, stop after 3 overloaded batches in a row, batch cap 30,000 tokens / 40 items. The waits were 5/30/120 s until the first live run (2026-12-23): three overloaded batches now wait about 32 minutes before stopping, instead of 8. The longer steps are a choice, not a measurement. A 402, or a 429 whose code says the account cannot pay, is never retried.
- **Rationale**: the owner decided on 2026-12-20 to stop probing Gemini; the judge's own per-request log (FR-013) replaces probes as the live evidence.

## R13. Label definitions and worked examples (FR-030)

- **Decision**: `crawler/evals/recall/judge/definitions.yaml` holds the three label definitions, the rules agreed on 2026-12-14 (judge against the exam searched for; near misses are `irrelevant`; files only on another site make a page `irrelevant`), and 6 worked examples as `(exam, url, label, why)`, 2 per label, including one per near-miss rule. The prompt builder reads only this file. The examples are picked from the reference labels during implementation and confirmed by the owner before the first live run. Confirmation is recorded as `owner_confirmed: true` in the file, and the commands refuse model requests while it is false (`--pages-only` is not affected). Their `(exam, url)` keys are left out of scoring, and the report lists them.
- **Rationale**: one source of truth (DRY), and the rules finally live in the repo instead of only in session notes. Leaving the examples out of scoring stops answers leaking into the benchmark.
- **Alternatives**: examples invented, not taken from the labels (rejected: real items show the models the actual URL and title shapes); prompts kept in code (rejected: two copies would drift).

## R14. Spot-check, stop rule and reference checks (FR-028, FR-029)

- **Decision**: everything is derived from `labels.yaml`, with no separate state file.
  - **Spot-check sample**: judge-recorded rows whose `sha256(exam|url|seed)` falls in the lowest 10%. The sample is reproducible, and stays stable as rows are added.
  - **Spot-check result**: written on the row as `spot_check: confirmed | overturned`.
  - **Stop rule**: when at least 30 rows have `spot_check` set and more than 5% are `overturned`, the stop is in force. `crawler eval judge label` checks this before sending anything, and the page checks it after each spot-check save.
  - **On a stop**: every `source: judge` row without `spot_check` and without a later person decision gets `unverified: true` (one locked write). The recall evals read labels through one filter that drops `unverified` rows. Spot-checks are counted per `gate_run_id` (2026-12-28), so labels recorded after a new passing benchmark start a new count and the stop no longer holds. It doesn't re-verify old rows; a person confirming a row removes the flag.
  - **A spot-check answered twice** (confirmed, then overturned from the recorded list) counts as overturned: the sampled label was wrong.
  - **Check reference**: after a benchmark, items where both classifiers gave the same high-confidence label that differs from the reference label are listed in the report. A person's keep or correct decision sets `prompted_by_judge: <run_id>` and `source: person`.
  - **Exclusions and fingerprint**: every benchmark leaves out rows with `prompted_by_judge` whose label changed (the earlier label comes from the report that prompted it; if that report is gone, the row is left out), plus the worked-example items. It records `labels_fingerprint = sha256` of the sorted `(exam, url, label)` rows it scored.
- **Rationale**: no hidden state. A reader can recompute the stop and the exclusions from the file alone. The hash-based sample needs no stored list.
- **Alternatives**: a stored random list (rejected: extra state to keep in sync); counting every overturn (rejected: self-selected reviews overstate the error rate).

## R12. Constitution items that do not apply as written

- **Handoff ticket, tracing, tool limits, max iterations** apply to agents (graphs that call tools). The judge is a batch classifier: no tools, no loop beyond batches, no graph. It keeps the parts that carry over: a Pydantic contract at every boundary, a bounded run (retries and stop-early), a per-request log in place of traces, and HITL approval before spending. Recorded in plan.md's Constitution Check, not as a violation.
