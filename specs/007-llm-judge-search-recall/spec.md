# Feature Specification: LLM-as-a-judge for the crawler's search-recall evals

**Feature Branch**: `007-llm-judge-search-recall`, stacked on `feat/crawler-search-recall` (the branch is not created by this spec)
**Created**: 2026-12-21
**Status**: Draft
**Input**: The owner's decision of 2026-12-20: replace the draft judge (`judge_draft.py`) with an LLM judge of the search step's output, to serve spec 005's search-recall evals. Earlier notes: `specs/005-crawler-search-recall/judge-plan.md` (written when this was framed as two tracks, A: timeouts and B: the judge).

## Why this exists

Spec 005 measures the crawler's search step with evals (E1, E2) that need a label for each hit the search and index methods return, and E2's hub set is drawn from E1's `hub` labels. Today a rule suggests each label and a person confirms it. 1,319 labels exist and the rule agrees with them on 44%. Those labels were made mostly by an AI (Claude in Chrome), with the owner deciding the items it flagged as low confidence.

This feature turns that AI step into a measured, bounded tool: an LLM judge of the search step's output. The intended workflow is: an AI reviews every item, reading the page where it can, and a person decides only the items the AI is not confident about. The judge is two classifiers from different providers (Gemini and a second, non-Google, non-Anthropic model). Their disagreement, not a model's own sense of confidence, is the main signal for sending an item to a person. Nothing is recorded as a label until a benchmark on the existing labels passes a stated gate.

Spec 006 (E0 validator recall) is a sibling. It measures the validator on human-approved files, not on hit labels, and does not depend on the judge.

The draft judge reviewed the drafted `expected.yaml` per hub. On 2026-12-20 the owner decided to replace it with a judge of the step's output, and to stop probing Gemini: Gemini is a judge only, never the investigator. The read timeouts of 2026-12-16 and the HTTP 503 answers of the 2026-12-20 probes are background. A short offline note (FR-017) sets the judge's timeout and retry defaults from that evidence; the timeouts are not this feature's goal.

Spec 005 says no LLM labels hits in its evals, so the evals never grade the agent with itself. That assumption is already not true of the existing labels (see Assumptions), and this feature makes an LLM a labeller on purpose. Spec 005's assumption and its FR-003a note must change in the same change as this feature (see FR-014).

## Clarifications

### Session 2026-12-21

- Q: What counts as the judge "beating" the rule-based suggester on the 1,319 confirmed labels? → A: Option D. All three must hold: (1) on the same items, the judge agrees with the reference labels more often than the rule, and the 95% interval of that paired difference excludes zero; (2) the judge also beats an always-`irrelevant` baseline (770/1,319, 58%), with the same paired test; (3) the judge's `exam_file` recall is at least 90% (the floor given in the question; the owner may change it), reported with its own interval because it rests on 83 items.
- Q: Should the benchmark send all 1,319 labels or a sample? → A: The 1,319 labels were not made by hand: Claude in Chrome labelled every item and the owner decided the items it flagged as low confidence. The judge follows the same workflow: AI reviews every item, preferably reading the page through a reader view, and a person decides only low-confidence items. The benchmark uses all 1,319.
- Q: What happens after the judge passes the gate? → A: The judge's verdict replaces human review when its confidence is high enough; low-confidence items go to the owner.
- Q: Do hub verdicts (US3) belong in the first version? → A: B. They are built only after the benchmark passes the gate.
- Q: How should the spec handle run-to-run variation? → A: B plus confidence: temperature 0, a re-run of about 120 items, and a report of how often the judge disagrees with itself, broken down by confidence level.
- Q: If the model changes later, must the benchmark be re-run before the new model may record labels? → A: Configurable. Default: a pass carries over to any model, and the report names the model it was measured on. Can be set to carry over within a model family only, or to the exact model only.
- Q: What should Track A end with? → A: B. The written conclusion plus a decision on the judge's settings (read timeout, retry steps, batch size), with the evidence for each.
- Q: How many items go in one request, now that page text is sent? → A: B. Fill each request up to a size cap (about 30k tokens), at most 40 items, grouped by exam.
- Q: Should classification use one model, two models, or two models that debate their disagreements? → A: Two classifiers, no debate. Gemini and a second model from a different provider (not Anthropic, because the reference labels came from Claude) label every item independently. A label is recorded without review only when both agree and both are confident. Every other item goes to the owner's review queue. A debate step is not built; it may be measured later as an extra arm.
- Q: What are the pass marks for high-confidence agreement and `exam_file` recall? → A: B. The measured values must reach 95% (high-confidence agreement) and 90% (recall). Each is reported with its 95% interval; when the interval's lower end falls below the mark, the result reads "pass (interval includes <lower end>)".
- Q: What happens if the owner keeps overturning judge-recorded labels? → A: C′ with a random spot-check. The page asks the owner to confirm a random 10% of judge-recorded labels; the overturn rate is computed on those only. After at least 30 spot-checks, an overturn rate above 5% stops the judge recording on its own until a new benchmark passes, and every judge label not yet reviewed by a person is marked unverified: left out of the evals and sent back to the queue. Nothing is deleted; confirming a label makes it count again.
- Q: Should the benchmark also be used to find mistakes in the existing 1,319 reference labels? → A: C. After a benchmark, items where both classifiers disagree with the reference label with high confidence go to a "check reference" list on the page. The owner's corrections are recorded with source "person" and marked as prompted by the judge. Every benchmark scores against the labels as they were when it ran, and items corrected after a judge prompt are left out of all later benchmarks.
- Q: If the crawler's terms-of-use check can't run for the judge, does the judge still read the page? → A: A. A page is read only if robots.txt allows it and either the terms check runs and allows it or the consent file covers the site. Otherwise the item is judged on URL and title only, with low confidence, and goes to the queue. *Changed 2026-12-22: a site with no readable terms page counts as free use, so its page is read if robots.txt allows it (research R4).*
- Q: What definition of the three labels do both models get? → A: B. The labelling rules agreed on 2026-12-14 are written into one file in the repo, used by both models' instructions, plus about 6 worked examples (2 per label, including the two near-miss rules). The example items are left out of benchmark scoring, and the report says so.
- Q: What is this feature's top-level goal, now that the timeout question is background? → A: LLM-as-a-judge for spec 005's search-recall evals (E1 hit labels, E2 hub set). Spec 006 (E0 validator recall) is a sibling and does not depend on the judge. The timeouts are a supporting settings note (FR-017, P3).
- Q: What decides a gate pass: the interval or the Holm-corrected p-value? → A: Both. The paired difference must be positive, its 95% interval must exclude zero, and the Holm-adjusted p-value over the four contrasts must be below 0.05. If they disagree the check fails and the report says why.
- Q: Which reported numbers carry an interval? → A: Every rate (agreement overall and per confidence level, how often the classifiers agree, share sent to review, share of pages read, stability change rates) carries a Wilson 95% interval. Plain item counts do not.
- Q: How fast may pages be fetched? → A: Following a robots.txt crawl-delay if one is given, otherwise at most 1 request per second per host and 4 hosts at once (run options). Defaults proposed by the analysis and accepted by the owner on 2026-12-21.

### Session 2026-12-28

- Q: Where does the review page live, now that the project has a run console (spec 008)? → A: In the run console, as its own page, "Judge review" (owner decision 2026-12-28). It replaces the earlier plan to extend `crawler eval label --web`, which stays as it is, for confirming the rule's suggestions on items no judge has seen.
- Q: How does the console get the judge's data, when it may not import the crawler? → A: Assumption, from spec 008's rules: through a crawler command that prints and saves it, as the console does for the pipeline.
- Q: What happens to an item both classifiers agree on with high confidence when the judge is not allowed to record it? → A: Assumption: it goes to the queue, marked "agreed, not recorded". Otherwise nobody would ever see it.
- Q: How does a new benchmark clear the stop of FR-028? → A: Assumption: spot-checks count per benchmark. Labels recorded after a new passing benchmark start a new count.
- Q: May the owner decide a "check reference" list made before the label rules changed? → A: Yes, but the page says so first. The rule of 2026-12-23 (answer keys are `irrelevant`) came after the first benchmark, so its list still holds answer keys the classifiers called `exam_file`.

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Measure the judge against the reference labels (Priority: P1)

As the eval owner, I run the judge over the 1,319 reference labels (83 `exam_file`, 466 `hub`, 770 `irrelevant`) and get one report that says how often it agrees, where it disagrees, how that compares with the rule-based suggester (584 of 1,319, 44%), and how agreement changes with the judge's confidence. That tells me whether the judge can replace review, and above which confidence.

**Why this priority**: Nothing else is trustworthy until the judge is measured. It is also the only part that already has reference labels.

**Independent Test**: Run on a small slice of the reference labels with a recorded fake model answer. The report's agreement rate, per-label confusion table and per-confidence agreement match a hand count.

**Acceptance Scenarios**:

1. **Given** reference labels and a model that answers every item, **When** I run the benchmark, **Then** the report shows overall agreement, a confusion table per label (`exam_file`, `hub`, `irrelevant`), the rule's 44% beside it, agreement per confidence level, and a pass or fail for each gate check (FR-006).
2. **Given** either classifier disagrees with a reference label, **When** I read the report, **Then** each disagreement lists the item (URL, exam, method), the reference label, and each classifier's label, confidence and short reason.
3. **Given** a run where some items got no usable answer, **When** I read the report, **Then** those items are counted as "no verdict" and left out of agreement, never counted as agreement or as errors silently.
4. **Given** the stability re-run (FR-022), **When** I read the report, **Then** it shows how often each classifier changed its own label, overall and per confidence level.
5. **Given** both classifiers answered, **When** I read the report, **Then** it shows each classifier's agreement with the reference labels, how often the two agree with each other, and the agreement of the combined high-confidence verdicts.

---

### User Story 2 - Let the judge label the index (Priority: P2)

As the eval owner, I run the judge over the recorded index output (search hits and site-index candidates from the operators, sitemaps and the Common Crawl index). Items both classifiers label the same with high confidence are labelled without my review; every other item comes to me in a review queue, grouped by exam.

**Why this priority**: This is the use the judge exists for, but it only applies once Story 1 shows the judge passes the gate and its high-confidence verdicts meet the target (FR-020).

**Independent Test**: Run on recorded index output for one exam with two fake models that return a mix of agreement, disagreement, and high and low confidence. High-confidence verdicts are recorded with their provenance, low-confidence items are in the review queue, and `expected.yaml` and every existing label are unchanged.

**Acceptance Scenarios**:

1. **Given** the gate passed and unlabelled index items for an exam, **When** I run the judge, **Then** high-confidence verdicts are recorded as labels with source `judge`, model, confidence and date, and low-confidence items go to my review queue.
2. **Given** the Story 1 benchmark did not pass the gate (FR-006) or the high-confidence target (FR-020), **When** I run the judge, **Then** it records nothing as a label, writes its verdicts to a report only, and states which checks failed.

---

### User Story 5 - Review the judge's output in a simple page (Priority: P2)

As the eval owner, I open the "Judge review" page of the run console, which shows the judge's output for this step: the review queue (items sent to me, grouped by exam, with both classifiers' labels, confidences and reasons side by side), the labels the judge recorded on its own, and the latest benchmark report. I decide the queued items there and can overturn a judge-recorded label.

**Why this priority**: The review queue is where the human in the loop works. Without a page it is a file to edit by hand. It is part of the run console (spec 008), so there is one place to look.

**Independent Test**: Start the page on recorded fake verdicts. The queue shows each item with both classifiers' answers, deciding an item records it with source "person", overturning a judge label records the change, and the page sends no request outside the machine.

**Acceptance Scenarios**:

1. **Given** queued items, **When** I open the page, **Then** I see them grouped by exam, each with its URL and title, both classifiers' labels, confidences and reasons, and why it was queued (disagreement, low confidence, a missing verdict, agreed but not recorded, or unverified after a stop).
2. **Given** I choose a label for a queued item and save, **When** the save completes, **Then** the label is recorded with source "person" and the item leaves the queue.
3. **Given** a label the judge recorded, **When** I overturn it, **Then** my label replaces it with source "person", and the change is kept (the judge's original answer is not lost).
4. **Given** a benchmark has run, **When** I open the report view, **Then** I see the gate checks with pass or fail, the intervals, agreement per confidence level and the share of items sent to review.
5. **Given** the judge has recorded labels, **When** I open the spot-check view, **Then** I am shown a random 10% of them to confirm or overturn, and the page shows the spot-check overturn rate with its count.
6. **Given** at least 30 spot-checks and an overturn rate above 5%, **When** the next spot-check is saved, **Then** the judge stops recording on its own, its unreviewed labels are marked unverified and appear in the queue, and the page says why and that a new benchmark is needed.
7. **Given** a benchmark where both classifiers disagreed with a reference label with high confidence, **When** I open the "check reference" list, **Then** I see those items with the reference label and both classifiers' answers; keeping or correcting one records my decision with source "person" and marks it as prompted by the judge.
8. **Given** the label rules changed after the benchmark ran, **When** I open the "check reference" list or the report, **Then** the page says so before I decide anything.
9. **Given** the labels changed since I loaded the page, **When** I save, **Then** nothing is written, the page loads the current state, and my unsaved choices are still there.

---

### User Story 3 - Check the sites crawled first (Priority: P3, deferred)

As the eval owner, I run the judge over the recorded first-crawled hub pages (727 recordings with their outbound links) and see, per hub, whether the judge thinks it is a real hub for that exam and which of its links look like exam files.

**Why this priority**: It has no reference labels until `expected.yaml` is verified. Per the 2026-12-21 clarification it is built only after the Story 1 benchmark passes the gate, and is not part of the first version.

**Independent Test**: Run on a few recorded hubs with a fake model. Each hub gets a verdict and a list of suggested exam-file links, and nothing is written to the expected files.

**Acceptance Scenarios**:

1. **Given** a recorded hub with outbound links, **When** I run the judge, **Then** I get a hub verdict and the links it flags as exam files.
2. **Given** a hub with nothing to ask (no outbound links), **When** I run the judge, **Then** the report lists it as "nothing to judge" instead of silently skipping it.

---

### User Story 4 - Set the judge's timeout and retry settings from evidence (Priority: P3, supporting)

As the eval owner, I get a short note, built only from offline evidence (Google's documentation, our client code, the 2026-12-16 log, prompt sizes), that sets the judge's read timeout, retry steps and batch-size cap and says what the evidence cannot show. The 2026-12-16 timeouts are the background; the note exists so the judge starts with settings that have a reason, not to solve the timeouts.

**Why this priority**: It informs defaults only and must not delay the benchmark.

**Independent Test**: The note cites each piece of evidence, states what it cannot test, and gives a value and its evidence for each of the three settings. No live Gemini request was sent for it.

**Acceptance Scenarios**:

1. **Given** the offline evidence, **When** the note is written, **Then** it carries one cause label ("capacity explains it" or "unexplained, to be watched in the judge's logs"), names which hypotheses it supports and which it cannot test, and does not claim a cause the evidence cannot support.
2. **Given** the first approved live benchmark run, **When** it finishes, **Then** the note is updated from the judge's per-request log (time, status, retries, usage) and says whether timeouts still happen on small batches.

---

### Edge Cases

- The model stays overloaded (HTTP 503/429) for several requests in a row: the run stops early, reports what it did not try, and a later run can resume without redoing finished work.
- A request times out or the model returns an answer that is not one of the three labels or is malformed: the item gets "no verdict" and the run continues.
- A batch returns fewer or more answers than items sent: affected items get "no verdict"; answers are never matched to items by position alone.
- The answer has no confidence, or a confidence outside the allowed values: the verdict is treated as low confidence.
- Only one classifier gives a usable verdict for an item (the other failed, timed out or was overloaded): nothing is recorded for that item; it goes to the review queue, or waits for a resumed run to fill in the missing verdict.
- The judge stopped because of spot-check overturns (FR-028) and a labelling run is started anyway: it records nothing, sends every item to the queue, and says a new benchmark is needed.
- Fewer than 30 judge labels exist, so the spot-check can never reach 30: the page shows the rate and count, and no stop is triggered until the count is reached.
- One provider is overloaded while the other is not: the overloaded classifier stops early on its own (FR-015), and a resumed run repeats only its missing batches.
- An item's page cannot be read (dead link, blocked by robots.txt, restrictive terms without consent, too large): the judge labels it from URL, title and anchor text only, the verdict says the page was not read, and it is treated as low confidence.
- Items with non-Latin text in titles, link text or page text (the failing 2026-12-16 hubs had it) are sent intact and counted like any other.
- The exam for an item is unknown or missing: the item is reported as skipped with the reason.
- The model name is unavailable or overloaded: the model is a run option, with no default assumed to be available.
- The approval prompt cannot be answered (no terminal): the run refuses to send anything.
- An API key is missing: the run stops before any request and never prints the key.

## Requirements *(mandatory)*

### Functional Requirements

**Judge**

- **FR-001**: Each classifier MUST label each item `exam_file`, `hub` or `irrelevant` (the label set of the reference labels), with a confidence level and a short reason (at most five words).
- **FR-024**: The judge MUST run two classifiers on every item, independently: Gemini and a second model from a provider other than Google and Anthropic. Neither sees the other's answer. Their verdicts combine as follows: when both give the same label with high confidence, the combined verdict has that label and high confidence; in every other case (different labels, either one low confidence, either one without a verdict) the item goes to the review queue. A debate or tie-break step between the classifiers is out of scope.
- **FR-030**: The label definitions MUST live in one file in the repo, the single source for both classifiers' instructions. It MUST state the rules agreed on 2026-12-14: an item is judged against the exam it was searched for; near misses (another test, such as the IDF psychotechnic) are `irrelevant`; a page whose files are only on another site is `irrelevant`, because crawling stays on the same site. One rule changed on 2026-12-23, after the first benchmark's results: answer keys, solutions and scoring guides without the questions are `irrelevant` (and so is a page that lists only those), matching how the reference labels had treated them. Every report MUST say that the rule changed after results, and `judge/answer_keys.yaml` MUST name the paper each such key belongs to, or say why none could be established. It MUST include 6 worked examples, 2 per label, covering both near-miss rules. Example items MUST be left out of benchmark scoring, and the report MUST list how many were left out and why. A run that sends requests to a model MUST refuse until the owner has confirmed the worked examples, and the confirmation is recorded in that file.
- **FR-002**: The judge MUST judge each item from its URL, title or anchor text, exam and method, plus the page's readable text where it can be fetched (a reader view of the page, or text extracted from a PDF), capped in length. It MUST NOT send raw file bytes. A page MUST be fetched only when robots.txt allows it and either the crawler's terms check finds no terms that restrict automated use or the consent file covers the site. A site with no readable terms page counts as free use (owner decision 2026-12-22, research R4). When the page is not read for any reason, the verdict MUST say so and why, and count as low confidence. Page fetches MUST follow a robots.txt crawl-delay if one is given, otherwise make at most 1 request per second per host and run at most 4 hosts at once (run options `--fetch-rate` and `--fetch-hosts`). The benchmark and the label command MAY read pages of sources that are not approved yet (owner decisions 2026-12-25 and 2026-12-29, research R4); this exception covers those two commands only.
- **FR-003**: Until the gate (FR-006) and the high-confidence target (FR-020) are passed, the judge MUST be advice only and record no labels. After both pass, it MAY record high-confidence verdicts as labels and MUST send low-confidence verdicts to the owner's review queue. The judge MUST NOT change or overwrite an existing label and MUST NOT write `expected.yaml`. Only a person, through the review page (FR-026), may overturn a label.
- **FR-004**: The judge MUST judge the index (search hits and site-index candidates). Judging the first-crawled hub pages with their outbound links is deferred until the gate passes (US3).
- **FR-005**: The judge MUST be benchmarked on all 1,319 reference labels, minus the items left out under FR-029 and FR-030, before it may record any label, and the report MUST show agreement, a confusion table per label, the rule-based suggester's agreement on the same items, and agreement per confidence level. Every rate in the report (agreement overall and per confidence level, how often the classifiers agree, share sent to review, share of pages read, stability change rates) MUST carry a Wilson 95% interval; plain item counts do not.
- **FR-006**: The gate applies to each classifier on its own, and both must pass. A classifier passes only if all three hold: (a) its agreement beats the rule's on the same items, with a positive paired difference whose 95% interval excludes zero and a Holm-adjusted p-value (over the four contrasts) below 0.05, the report showing both and the check failing whenever they disagree; (b) it beats an always-`irrelevant` baseline by the same test; (c) its measured `exam_file` recall is at least 90%. The report MUST show each check with its interval and a pass or fail; a recall pass whose interval reaches below 90% reads "pass (interval includes <lower end>)". The report MUST state plainly when the gate fails, and MUST call a difference whose interval includes zero "not distinguishable from noise", never an improvement.
- **FR-007**: Items without a usable answer MUST be counted as "no verdict" and shown in the report; they MUST NOT be counted as agreement or as disagreement.
- **FR-008**: Items MUST be sent in batches grouped by exam so that one failed request loses little and can be repeated alone. A batch is filled up to a prompt-size cap (default about 30k tokens) and at most 40 items; both limits are run options. An item too big for the cap on its own is sent alone with its page text cut to fit, and the verdict says so.
- **FR-009**: The judge MUST replace the draft judge's per-hub review of the drafted `expected.yaml`. The per-hub review and its tests are removed once the new judge is in place, and the hub link data it used is kept.
- **FR-010**: Both classifiers' model names MUST be run options. No model is assumed available. Runs MUST use temperature 0.
- **FR-023**: Whether a benchmark pass carries over to another model MUST be a setting, applied to each classifier: `any` (default: a pass carries over to any model), `family` (only to models of the same family) or `exact` (only to the model it was measured on). The report, and every label recorded with source `judge`, MUST name the two models that produced the verdicts and the two models the pass was measured on.
- **FR-020**: Combined high-confidence verdicts (FR-024) MAY replace review only if, on the benchmark, their measured agreement with the reference labels reaches the target (default 95%, a run option). The report MUST show this check with its 95% interval, writing "pass (interval includes <lower end>)" when the interval reaches below the target, the share of items that would go to review, and the reference labels the high-confidence verdicts got wrong.
- **FR-021**: Every label recorded from now on MUST carry its source (`judge`, or a person), and for `judge` labels the model, confidence and date. The report MUST note that the existing 1,319 labels carry no such record.
- **FR-022**: Each benchmark MUST include a re-run of 120 items (the default, a run option), stratified by reference label, and report how often each classifier's label changed, overall and per confidence level. A combined high-confidence verdict that would have changed counts as a miss in the FR-020 check.

**Review page**

- **FR-025**: There MUST be a simple local page for this step with five views: the review queue, the labels the judge recorded, the spot-check (FR-028), the "check reference" list (FR-029), and the latest benchmark report. It is a page of the run console (spec 008), reached from the console's header.
- **FR-026**: In the queue, each item MUST show its URL, title, exam and method, both classifiers' labels, confidences and reasons, and why it was queued. The queue holds every unconfirmed item with a verdict, including one both classifiers agreed on that the judge was not allowed to record, and every unverified label. Saving a decision records it with source "person". Overturning a judge-recorded label replaces it with source "person" and keeps the judge's original answer. A save made against labels that have changed since the page was loaded MUST be refused and change nothing.
- **FR-029**: After a benchmark, items where both classifiers gave the same label with high confidence and it differs from the reference label MUST be listed on the page as "check reference". When the label rules differ from those the benchmark ran under, the page MUST say so. A person's decision on such an item (keep or correct) MUST be recorded with source "person" and a mark that a judge prompted it. Each benchmark MUST record a fingerprint of the reference labels it scored against, and MUST leave out every item whose reference label was changed after a judge prompt; the report MUST state how many items were left out for this reason.
- **FR-028**: The page MUST offer a spot-check of a random 10% of judge-recorded labels (seeded, so the sample is reproducible), and compute the overturn rate on spot-checked labels only; overturns made outside the spot-check are shown but not counted. When at least 30 labels have been spot-checked and more than 5% were overturned, the judge MUST stop recording on its own (every item goes to the queue) until a new benchmark passes, and every judge-recorded label no person has reviewed MUST be marked unverified and sent back to the queue. Unverified labels MUST NOT count in the recall evals; nothing is deleted, and a person confirming one makes it count again. Spot-checks are counted per benchmark, so a new passing benchmark starts a new count. The 10%, 30 and 5% are run options with these defaults (`--spot-rate`, `--spot-min`, `--overturn-limit`, plus `--spot-seed`).
- **FR-027**: The page MUST make no paid request and contact nothing outside the machine. It has the run console's protections: local-only address, rejection of foreign hosts, a per-run write token, and web text shown as text, never as markup.

**Safety, cost and observability**

- **FR-011**: Before any paid request, the judge MUST print its plan (both models, number of requests per provider, batch limits, items) and ask a person at the terminal for approval. With no terminal it MUST refuse to send, unless the run console approved this exact plan and an amount ([spec 008](../008-run-console/spec.md), FR-043). A run that only fetches pages (no model request) MUST also print its plan (hosts, page requests) and ask to proceed, because it contacts third-party sites.
- **FR-012**: The judge MUST read both providers' keys from the environment only and MUST NOT print them, log them or write them to a report.
- **FR-013**: The judge MUST log progress while it runs and, per request, the time to the answer, the HTTP status, the retries taken and the token usage when the answer carries it. A run MUST be resumable without redoing finished batches.
- **FR-014**: Spec 005's assumption that no LLM labels hits, its FR-003a note and `TODO.md` MUST be updated in the same change to describe the workflow: an AI labels, a person decides low-confidence items, and the judge records labels only after passing its benchmark.
- **FR-015**: On overload (HTTP 429/503), the judge MUST wait in growing steps, honour the server's wait hint within bounds, and stop early after three overloaded batches in a row, naming how many were not tried. This reuses the behaviour already committed for the draft judge.
- **FR-016**: Tests MUST use a recorded or fake model and recorded pages only, and send no network request.

**Judge settings note (supporting)**

- **FR-017**: A short note MUST be built only from offline evidence and send no live request to Gemini. It MUST cover what Google's documentation says about 503 and slow answers; what in our client raised the read timeout and whether a held 503 looks the same; timing in the 2026-12-16 log; and prompt-size estimates against the one request that succeeded. It MUST end with a cause label ("capacity explains it", with evidence, or "unexplained, to be watched in the judge's logs"), list what it could not test, and decide the judge's read timeout, retry steps and batch-size cap, citing the evidence for each value. (FR-018 and FR-019 are retired and merged here.)

### Key Entities

- **Judged item**: one thing to label: a search hit, a site-index candidate, or a hub's outbound link. Has a URL, a title or anchor text, the exam, the method that found it, and the page's readable text when it could be fetched.
- **Reference label**: an existing label for an item (`exam_file`, `hub` or `irrelevant`), the benchmark's point of comparison. Made by Claude in Chrome, with the owner deciding the items it flagged as low confidence; which items the owner decided is not recorded.
- **Verdict**: one classifier's label for an item with its confidence and short reason, or "no verdict" with the cause.
- **Judge-prompted correction**: a person's change to a reference label made from the "check reference" list; marked so later benchmarks leave the item out.
- **Spot-check**: a random, reproducible 10% sample of judge-recorded labels that the owner confirms or overturns; the basis of the overturn rate (FR-028).
- **Unverified label**: a judge-recorded label withdrawn after a stop; kept in the file, left out of the evals, and back in the queue.
- **Combined verdict**: the result of the two verdicts for an item (FR-024): a high-confidence label when both agree confidently, otherwise "to review".
- **Review queue**: the low-confidence verdicts waiting for the owner, grouped by exam.
- **Benchmark report**: the gate checks, agreement, confusion table per label, the rule's agreement on the same items, agreement per confidence level, the stability re-run, the disagreements, the "no verdict" count, and the latency and retry log.
- **Hub verdict** (deferred): for a recorded hub, whether it is a real hub for its exam and which outbound links look like exam files.
- **Settings note**: the short written note behind the judge's timeout, retry and batch defaults, with its evidence and its list of untested hypotheses (FR-017).

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: One benchmark run over the 1,319 reference labels produces a report with overall agreement, a per-label confusion table, the rule's agreement on the same scored items beside it (44% on all 1,319) and agreement per confidence level, and every item is accounted for as agree, disagree, no verdict or left out (worked example or judge-prompted correction).
- **SC-002**: The report gives a pass or fail for each of the three gate checks (beats the rule, beats always-`irrelevant`, `exam_file` recall ≥ 90%), each with its 95% interval, and an overall verdict; any difference whose interval includes zero is reported as "not distinguishable from noise".
- **SC-003**: A run never changes `expected.yaml` or any existing label. Before the gate and the high-confidence target pass, `labels.yaml` is byte-identical before and after a run; afterwards it only gains new labels with source `judge`.
- **SC-004**: Before any paid request a person sees the plan and approves it, at the terminal or in the run console; a run with neither sends zero requests.
- **SC-005**: A run that hits sustained overload stops after three overloaded batches in a row, and a rerun does only the batches not finished.
- **SC-006**: The settings note exists, cites its evidence, lists what it could not test, and sets the read timeout, retry steps and batch-size cap with evidence for each; it was produced with zero live Gemini requests. After the first approved live run, the judge's own log gives a time, status and retry count for every request, and the note is updated from it.
- **SC-007**: Retired; merged into SC-006.
- **SC-008**: The draft judge and its per-hub review are gone and the crawler test suite passes with no network access.
- **SC-013**: Both classifiers' instructions are built from the same definitions file, and no worked-example item appears among the scored items of any benchmark.
- **SC-012**: After a person corrects reference labels from the "check reference" list, the next benchmark leaves exactly those items out, reports their count, and records a different labels fingerprint from the earlier run; the earlier report is unchanged.
- **SC-011**: With a fake history of 30 spot-checks and 2 overturns (6.7%), the judge's next labelling run records nothing, every unreviewed judge label is marked unverified and is absent from the recall evals' inputs, and the spot-check rate shown on the page matches a hand count.
- **SC-010**: From the page, a person can decide every queued item and overturn any judge-recorded label without editing a file by hand, and the page makes zero requests outside the machine.
- **SC-009**: The report shows the high-confidence check (FR-020) on combined verdicts with its interval, the share of items that would go to review, how often the two classifiers agree, each classifier's gate result, and the stability re-run's change rate per classifier and confidence level.

## Assumptions

- The recorded dumps (`search/`, `sites/`, `hubs/`) and `labels.yaml` stay as they are now and are the only inputs besides fetching the pages of judged items; no new crawling is needed.
- The first version covers the index only. Hub verdicts are built after the benchmark passes the gate (clarified 2026-12-21).
- The reference labels come from an AI (Claude in Chrome) plus the owner's decisions on low-confidence items, not from a person labelling every item. Agreement with them measures how close Gemini is to that workflow, not to ground truth. `labels.yaml` does not record which items the owner decided, so the share checked by a person is unknown.
- The crawler also runs on an Anthropic model, so spec 005's evals grade the crawler with labels mostly made by a model from the same provider. This feature does not fix that; FR-014 records it in spec 005.
- A model's self-reported confidence is not assumed to be calibrated. It counts only through the measured agreement per confidence level (FR-020).
- Gemini is one classifier; the second is a non-Google, non-Anthropic model chosen in the plan. Both keys are available as environment variables at the owner's terminal. Running two classifiers roughly doubles the number of paid requests.
- The second classifier is not Anthropic so it does not agree with the Claude-made reference labels for the wrong reason. Two models can still share mistakes; the report's classifier-agreement figure shows how often they agree, not that their errors are independent.
- A debate step between the classifiers is not built. If wanted later, it is measured as a separate arm against the two-classifier setup on the same items, with a paired comparison.
- Removing the per-hub review means nothing second-guesses the drafted `expected.yaml` any more. The owner accepted this on 2026-12-20.
- Billing for refused or abandoned requests is unknown; the owner checks their billing page.
- The 11 of 32 hubs that sent nothing to the old judge are out of scope here.
- The benchmark is one run on one date with one model, plus the stability re-run. The measurement says nothing about other models or later dates; with the default carry-over setting (`any`, FR-023) another model may still record labels, and the report says which model the pass was measured on.
