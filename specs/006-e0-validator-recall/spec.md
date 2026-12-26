# Feature Specification: E0 validator recall on real exam papers

**Feature Branch**: `006-e0-validator-recall`, PR #13, stacked on PR #22 (planned on PR #11, whose work is now in PRs #15 to #18)
**Created**: 2026-12-08
**Status**: Draft
**Input**: User description: "Raise E0 paper recall on real exam papers by fixing the
crawler validator. Measure every change with `crawler eval e0 --assume-classifier --misses`
and report the before/after delta per exam and role. Do not change thresholds. […] Ensure
the change in recall represents real increase in quality and not a change of measurement
method."

## Why this is its own spec

Spec 005 built E0 to measure the validator and placed changes to what validation checks
2–4 decide out of scope. This spec covers those changes. Spec 005's rules still apply:
the baseline comes first (FR-010, task T051), and a change merges only if it improves E0
and regresses nothing (FR-018).

## Starting point (diagnostic run, `--assume-classifier`, 2026-12-08)

| Exam × role | Files | Pass | Misses by reason |
|---|---|---|---|
| common_test × paper | 144 | 101 | 24 not_mcq_structure, 15 no_instruction_phrase, 3 too_large_unsampled, 1 active_pdf |
| enem × paper | 52 | 0 | 45 no_instruction_phrase, 5 not_mcq_structure, 2 active_pdf |
| enem × index_page | 11 | — | harvest finds none of the 52 approved papers (index_harvest_recall 144/196 = 0.735 overall, 95% CI 0.669 to 0.792; corrected on 2026-12-24, an earlier 0.27 used a wrong denominator) |

Overall: paper recall 0.5153, key_located_rate 0.0 on papers, language accuracy 0.9133,
key_false_pass_rate 0.0. The 397 files are human-approved and stay in the local blob
store. They are never committed.

**Measurement caveat found while writing this spec.** In `--assume-classifier` mode, each
file gets its verified role's page type: keys get `answer_key` and index pages get
`article`. So in this mode the key and index false-pass rates are 0 by construction. They
cannot show a validator change that lets a key or an index page through the structure
and instruction-phrase checks. FR-007 closes this gap.

## Clarifications

### Session 2026-12-08

- Q: When a validator fix makes most papers pass but some that passed before now fail, may it merge? → A: Only if the papers that flip from pass to fail are at most 2% of the papers that passed before, and the recall increase is statistically significant (two-sided exact McNemar test on per-file paired verdicts, α = 0.05).
- Q: When should this work count as finished? → A: When every miss group has a recorded verdict (fixed, accepted, or an E0 limitation). No recall number is required.
- Q: Should the validator fixes go into PR #11 or a new PR stacked on it? → A: A new branch and PR stacked on `feat/crawler-search-recall`, opened after T051's baseline is committed there.
- Q: Should the 24 Common Test answer-cell papers (math, informatics, geography) count as multiple-choice? → A: Partly. An answer box counts as an item only when it lists a set of options to choose from (⓪①②…). Digit-fill boxes (katakana slots for the digits of a number) are free response and never count.
- Q: Should a PDF whose only active marker is an empty JavaScript action (`/S /JavaScript` with no script) still be refused? → A: No. Allow it, as a safety change the maintainer approves, with tests proving that any real script is still refused.
- Q: Do you approve changing where the active-PDF check reads names: (1) a name ends only at a PDF delimiter, and (2) the inside of uncompressed binary streams is not scanned? → A: Part 1 is approved. Part 2 waits until the Common Test file's `/JS` hit is shown to lie inside binary stream data, and then comes back for a separate approval.

### Session 2026-12-11

- Q: Several validator commits are each tested at α = 0.05. How is the chance of a lucky merge across the series controlled? → A: Fixed-sequence testing. The quality commits are tested in an order written down before the first one runs, each at 0.05, and crediting stops at the first commit whose McNemar test fails (FR-015b).
- Q: Which confidence intervals does E0 report? → A: A Wilson 95% CI on every recall, plus a 95% CI on each commit's paired change in recall. A change whose CI includes 0 is reported as "not distinguishable from noise" (FR-015c).
- Q: The papers of one exam share a layout, so they are not independent. How is that handled? → A: The per-paper McNemar test stays the gate. The delta also prints how many editions and exams the gains and losses come from, and the spec states the limitation (FR-015d, Assumptions).
- Q: May the approved safety fixes (V4, V4b) merge without reaching significance? → A: Yes, under a named exception: 0 losses, the precision guard not up, the refusal tests green, and the maintainer's approval recorded in the PR. They are not credited as recall gains and sit outside the test sequence (FR-015e).
- Q: How are the remaining gate details settled? → A: p = 1.0 is reported when no file changed; the test stays two-sided; loss and the 2% rule are defined for every paired unit; and the index false-pass rate must stay 0.0 in the gate (FR-015, FR-015f).

## User Scenarios & Testing *(mandatory)*

### User Story 1 - ENEM papers pass on the instruction-phrase check (Priority: P1)

The maintainer runs E0 and sees that 45 of 52 approved ENEM papers fail only because no
Portuguese instruction phrase was found. Every ENEM paper is a real multiple-choice
paper, so these are false rejections. The maintainer wants the validator to recognise
the instruction wording ENEM actually prints, and to keep rejecting pages that lack such
wording.

**Why this priority**: it is the largest single block of misses (45 of 93), and a whole
exam scores 0. Until it is fixed, E3's "passed" counts mean nothing for Portuguese
sources.

**Independent Test**: run E0 before and after the change, offline. ENEM paper passes rise,
the misses left are listed with reasons, and no key, index page or must-fail file starts
to pass the deterministic checks (FR-007).

**Acceptance Scenarios**:

1. **Given** the 45 ENEM papers that fail with `no_instruction_phrase`, **When** the
   maintainer inspects them, **Then** the cause is written down per group of papers:
   missing lexicon wording, wrong language detected, or the sample not reaching the
   instructions. Inspection does not commit the papers' text.
2. **Given** a lexicon fix, **When** E0 runs, **Then** every phrase added is wording from
   ENEM's published standard instructions, ENEM's own name is not one of them, and the
   commit cites where the wording comes from.
3. **Given** the fix, **When** E0 runs, **Then** the report prints the per exam × role
   delta against the run before the fix, and the deterministic false-pass count of keys
   and index pages does not rise.

---

### User Story 2 - Real papers pass the multiple-choice structure check (Priority: P1)

24 Common Test papers and 5 ENEM papers fail `not_mcq_structure`. The maintainer wants to
know why: the sample may hold too few items, the choice markers may differ (full-width
digits, circled numerals, letters in another script), or the layout may split stems
from choices. The extractor should then be fixed to read what is really on the page,
without lowering the item or choice thresholds.

**Why this priority**: the second-largest block of misses, and a parse bug here also
hurts every other exam.

**Independent Test**: for each fix, an offline synthetic fixture shows the layout (no real
text). E0 shows the recall delta, and the structure eval on its existing fixtures does not
regress.

**Acceptance Scenarios**:

1. **Given** a structure miss, **When** the maintainer inspects it, **Then** the report
   gives the item count and choice counts found, so the cause can be told apart from a
   threshold question.
2. **Given** a fix to item or choice detection, **When** E0 runs, **Then** item and choice
   thresholds are unchanged, and the papers that now pass show the same counts a person
   sees on the page.
3. **Given** a Common Test answer-cell paper, **When** E0 runs, **Then** only answer boxes
   that list options to choose from count as items (FR-012a). Digit-fill boxes do not
   count, and a paper with fewer than 5 listed-option boxes still fails.
4. **Given** a paper whose sample really holds fewer than the minimum items (a cover or
   instructions-only first pages), **When** E0 runs, **Then** any fix comes from reading
   further within the existing page limits. Lowering the minimum is not a fix.

---

### User Story 3 - Active-PDF and size rejections are explained (Priority: P2)

4 papers fail `active_pdf` and 3 fail `too_large_unsampled`. The maintainer wants to know
which marker or limit triggers on each and whether it is benign for real papers. These
are safety and resource guards, so the default outcome is an explanation, not a change.

**Why this priority**: few files, and the checks protect the machine. A wrong fix here is
worse than the misses.

**Independent Test**: E0's miss list names, for each of these files, the marker or the
size against the limit, and the investigation's verdict is recorded in the spec's
research notes.

**Acceptance Scenarios**:

1. **Given** an `active_pdf` miss, **When** the maintainer inspects it, **Then** the
   triggering marker is named (for example JavaScript, an open action, a launch action
   or embedded files) and judged dangerous or benign.
2. **Given** a marker judged benign, **When** a change is proposed, **Then** it narrows the
   marker's definition (for example an open action that only sets the view) and does not
   remove the check. It is a safety change, and the maintainer approves it explicitly
   before it merges.
3. **Given** a `too_large_unsampled` miss, **When** the maintainer inspects it, **Then**
   the file size and the limit are reported. The 16 MB limit is not raised under this
   spec, and the files stay listed as a known, accepted miss.

---

### User Story 4 - Index harvest and key location measure what they claim (Priority: P3)

All 11 ENEM index pages fail to harvest their approved papers, and no paper has its
answer key located. The maintainer first wants to know whether each is a validator fault
or an artefact of how E0 serves files. Only validator faults are fixed under the quality
claim.

**Why this priority**: lower volume, and the cause may lie in measurement rather than
quality. That calls for the separation in FR-004 before anything is fixed.

**Independent Test**: for each index page, the report compares the links the harvester
returned with the approved paper URLs, and shows whether the links are missing, filtered
out, or found but written differently (redirects, relative paths, encoding).

**Acceptance Scenarios**:

1. **Given** an index page whose approved papers are linked in its HTML, **When** the
   harvester misses them, **Then** the cause is fixed in harvesting and counted as a
   quality gain.
2. **Given** approved URLs that differ from the links on the page only in form (scheme,
   trailing slash, percent-encoding, a redirect recorded by the pipeline), **When** E0
   compares them, **Then** fixing that comparison is a measurement correction and is
   reported apart from quality gains (FR-004).
3. **Given** `key_located_rate` of 0.0, **When** the maintainer inspects key status on real
   papers, **Then** the report says whether E0 gives the validator what it needs to find
   a key (the page that links paper and key). If it does not, the gap is recorded as an
   E0 limitation, not as validator recall.

### Edge Cases

- A paper detected as the wrong language (language accuracy 0.9133) gets checked against
  the wrong lexicon. Language misdetection is reported as the cause and is not hidden by
  adding Portuguese phrases to another language.
- A lexicon phrase common enough to appear on keys or index pages (for example
  "alternativa" alone) would raise recall and lower precision. FR-007 catches it.
- A fix that helps one exam may break the other. Every report shows both exams and all
  roles, not only the targeted cell, and lost papers count toward the 2% limit whichever
  cell they are in (FR-015).
- E0 results must stay identical across two runs on the same files (spec 005 acceptance
  scenario 4). A fix that makes them non-deterministic is rejected.
- The blob store can change between runs (a file approved or removed). The before and
  after runs of one change must use the same set of gold files (FR-003).

## Requirements *(mandatory)*

### Functional Requirements

**Measurement integrity**

- **FR-001**: Every validator change MUST be measured with
  `crawler eval e0 --assume-classifier --misses` before and after, on the same commit of
  the E0 code. The change's record MUST include the per exam × role table of file count,
  passes and misses by reason, plus overall paper recall, key and index false-pass rates,
  the deterministic false-pass count (FR-007), language accuracy, key_located_rate and
  index_harvest_recall.
- **FR-002**: A validator change MUST NOT modify E0's measurement: the gold-file selection,
  the role-to-page-type mapping of the assumed classifier, the metric definitions, the
  URL comparison or the report. The validator commits touch only validator code, the
  lexicon and tests.
- **FR-003**: The before and after runs of a change MUST report the same gold-file set,
  shown by the count per exam × role and a fingerprint of the sorted file hashes. A
  mismatch voids the comparison.
- **FR-004**: A change to E0's measurement, if needed (User Story 4), MUST be a separate
  commit labelled as a measurement correction. It MUST report the before value
  recomputed under the new measurement with the validator unchanged, so the validator's
  own deltas are always compared on one measure. Measurement corrections are never
  counted as recall gains.
- **FR-005**: Thresholds MUST NOT change: minimum items, choice range, page-type
  confidence, the instruction-phrase minimum, size and page limits, and spec 005's
  SC-004b targets.
- **FR-006**: Validator code MUST NOT special-case an exam, a site, a file or a URL. Fixes
  are general rules about language, layout or file structure. The lexicon remains the
  only per-language data.
- **FR-007**: Before the first validator change, E0 MUST gain a diagnostic line, in its own
  commit, that counts the keys and index pages E0 serves that pass the
  deterministic part of check 3 (structure and instruction phrase) whatever the page
  type says. Its value before any fix is recorded. No validator change may raise it, and
  the existing key and index false-pass rates must stay 0.0.
- **FR-008**: Every miss resolved by a change MUST be explained by a cause the maintainer
  confirmed by inspection (FR-009), not only by the number going up. If a change makes
  files pass that its stated cause does not explain, it is investigated before it merges.

**Diagnosis**

- **FR-009**: For each targeted miss group, the maintainer MUST be able to see, without
  committing file text, the facts the verdict rests on: detected language, items and
  choice counts found, instruction-phrase hits per lexicon category, pages read, and the
  triggering active-PDF marker or the size against the limit. Diagnostic output is
  printed locally and never committed with real text.

**Validator fixes (order of work)**

- **FR-010**: ENEM `no_instruction_phrase` misses MUST be addressed first, then
  `not_mcq_structure` for both exams, then `active_pdf` and `too_large_unsampled`, then
  index harvest and key location.
- **FR-011**: Lexicon additions MUST be phrases from the exam's published standard
  instructions, cited in the commit, with an offline test that shows the phrase being
  matched (after the existing normalisation) on synthetic text.
- **FR-012**: Structure fixes MUST come with a synthetic offline fixture of the layout
  they handle, plus a negative fixture that must still fail.
- **FR-012a**: For answer-cell papers (katakana-labelled boxes on a mark sheet), an item
  is an answer box whose text offers a listed set of 3–10 options (circled or
  parenthesised numbers, including unmapped `(cid:N)` glyphs) for the candidate to pick
  from. A box that only stands for a digit or sign of a number the candidate writes is
  free response and is never counted.
  - The existing thresholds apply unchanged: at least 5 such items, 3–10 options each.
  - A paper with fewer listed-option boxes stays a miss with its reason.
  - The negative fixture is a digit-fill-only page, which must fail.
- **FR-013**: The active-PDF check MUST NOT be removed or bypassed. Narrowing a marker needs
  the maintainer's explicit approval as a safety change. The size limit MUST NOT be
  raised.
- **FR-013a**: A `JavaScript` marker MUST NOT refuse a PDF when every occurrence of it is
  the type of an action dictionary that carries no script. All of the following must
  hold:
  - each such dictionary is fully visible in uncompressed object syntax;
  - it has no `/JS` key;
  - no `/JS` name appears anywhere in the scanned bytes;
  - no other active marker (`Launch`, `EmbeddedFile`, `RichMedia`, `SubmitForm`,
    `ImportData`) is present.

  Any other case is still refused. Tests MUST show that each of these still refuses:
  - an action with a `/JS` string;
  - an action with a `/JS` stream reference;
  - a `/JS` name elsewhere in the file;
  - an escaped name (`/J#61vaScript` with a script).

  The scanner cannot see inside compressed object streams.
- **FR-013b**: The active-PDF scan MUST read a marker as a whole PDF name: a name ends
  only at whitespace or a delimiter (`( ) < > [ ] { } / %`). So `/JS+Z…` inside base64
  text is not `/JS`.
  - Tests MUST show that `/JS`, `/JS(`, `/JS<`, `/JS/` and an escaped `/J#53` still
    match.
  - Skipping uncompressed binary stream bodies is **not** approved. It needs its own
    evidence and approval first. That limitation is unchanged
  by this rule and stays documented: the parser still runs isolated and never executes
  anything.

**Process**

- **FR-014**: The validator fixes, the FR-007 diagnostic, and any measurement corrections
  MUST live on their own branch and PR (PR #13). No fix lands before E0's baseline is
  committed (spec 005 T051), so every delta is measured against a committed baseline. The
  PRs it is stacked on carry no validator fix from this spec. `--assume-classifier` numbers
  never enter the baseline.
- **FR-015**: Each fix MUST be its own commit, with its printed E0 delta in the commit
  message or the PR description. The delta MUST include the per-file paired verdicts
  before and after: files gained (fail → pass), files lost (pass → fail), and the
  two-sided exact McNemar p-value on those two counts, the same test the harness uses.
  The test stays two-sided. When no file changed (no discordant pairs), p is reported
  as 1.0 with the words "no discordant pairs", never as NaN.
  A quality fix merges only if all of these hold:
  1. units lost are at most 2% of the units that passed before the fix (FR-015f). For
     papers, that is across both exams: with 101 passing papers today, at most 2 may
     flip;
  2. the McNemar p-value is below 0.05, and the fix's place in the test sequence is
     still open (FR-015b);
  3. the FR-007 count does not rise;
  4. the key false-pass rate and the index false-pass rate (M1's definition) are both
     still 0.0 after the fix.
  Every lost unit is listed with its reason, even when it is under the 2% limit.
- **FR-015a**: A fix too small to reach significance on its own (for example, at most
  5 files gained and none lost gives p ≥ 0.0625) MUST NOT be merged by bundling it with
  an unrelated fix to borrow that fix's significance. It stays as a recorded finding
  (User Story 3's default) until more gold files make the test decidable. The only
  exception is FR-015e.
- **FR-015b**: Quality fixes are tested in a **fixed sequence** to control the chance of
  any lucky merge across the series at 5%.
  - The order is written in research.md's Run log before the first quality fix is
    measured: V1 → V2 → V3 → V8 → V6 → V7. A fix dropped before it is measured (for
    example V6, if spec 005's harvest-all lands first) leaves the sequence. Nothing is
    added or moved after the first test.
  - Each fix is tested at 0.05 in that order. At the first fix whose McNemar p ≥ 0.05,
    the sequence closes: that fix and every fix after it can no longer be credited as a
    significant gain. They stay recorded findings (FR-015a).
  - A fix with p < 0.05 that fails another merge condition is not merged, and the
    sequence stays open. It may be revised and retested at the same place. Every test
    run, including retests, is logged in the Run log, so a reviewer can count them.
  - Performance commits, measurement corrections and FR-015e safety fixes are outside
    the sequence.
- **FR-015c**: Every recall E0 reports, per exam × role and overall, carries a Wilson 95%
  confidence interval. Each delta also reports a 95% CI on the paired change in recall
  (Newcombe's hybrid score interval for paired proportions). A change whose CI includes 0
  is reported as "not distinguishable from noise". The gate itself stays the McNemar
  test: at small counts the CI can exclude 0 while p ≥ 0.05 (5 gains, 0 losses), and
  such a change is reported as "CI excludes 0, test not significant: not credited".
- **FR-015d**: Each delta reports how many distinct editions and exams the gained and lost
  units come from, next to the counts. The per-unit McNemar test stays the gate. Its
  independence assumption is stated in Assumptions.
- **FR-015e**: A **safety correctness fix** (V4, V4b) may merge without reaching
  significance only when all of the following hold:
  - 0 units lost;
  - the FR-007 count does not rise;
  - its refusal tests pass;
  - the maintainer's approval is recorded in the PR.

  Its gains are not credited as recall gains, and it takes no place in the FR-015b
  sequence.
- **FR-015f**: Loss and the 2% rule are defined for every paired unit:

  | Unit | Gained | Lost | 2% of |
  |---|---|---|---|
  | `paper` | fail → pass | pass → fail | papers passing before |
  | `harvest_link` (index page, approved paper) | not found → found | found → not found | links found before |
  | `key_located` (paper) | not located → located | located → not located | papers with a key located before |

  When the "before" count is 0, any loss fails the rule.
- **FR-016**: Tests stay offline, typed and covered at ≥ 85%. Ruff runs on the files
  changed, never on the whole tree. No real file or its text is committed.

### Key Entities

- **Gold file**: a human-approved paper, key or index page in the local blob store, with
  exam, role, URL and content hash. It is E0's ground truth.
- **E0 run record**: one E0 run's mode, gold-set fingerprint, per exam × role table,
  overall metrics and miss list.
- **Change delta**: the difference between two E0 run records on the same gold set and
  the same E0 code, attributed to one validator commit.
- **Measurement correction**: a change to E0 itself, reported with its own recomputed
  before value and never counted as a quality gain.
- **Lexicon phrase**: a per-language instruction, item, exam or key phrase, with its
  source.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: ENEM paper passes rise from 0 of 52, with every remaining ENEM paper miss
  listed with a confirmed cause.
- **SC-002**: The work is done when every miss group in the starting-point table (ENEM and
  Common Test `no_instruction_phrase`, `not_mcq_structure`, `active_pdf`,
  `too_large_unsampled`, ENEM index harvest, and key location) has a recorded verdict:
  fixed, accepted, or an E0 limitation. No recall number is a completion target. Spec
  005's 0.9 stays its own target, and this spec does not claim it. Every point of recall
  gained traces to a named validator commit with its own delta, and none comes from a
  measurement correction.
- **SC-003**: The key and index false-pass rates stay 0.0 (the index rate as M1 in
  research.md defines it: index pages passed as papers; today's printed 0.7333 counts
  harvest misses), and the deterministic
  false-pass count (FR-007) is no higher than its pre-fix value after every commit.
- **SC-004**: Every merged quality fix lost at most 2% of its units, has a McNemar p-value
  below 0.05 at an open place in the FR-015b sequence, and reports its recall with
  confidence intervals (FR-015c). Every merged safety fix meets FR-015e. Two E0 runs on
  the same files stay identical.
- **SC-005**: Each `active_pdf`, `too_large_unsampled` and index-harvest miss has a recorded
  verdict (fixed, accepted, or an E0 limitation), with the trigger or the cause named.
- **SC-006**: A reviewer can trace every recall gain from the PR's delta table to the
  commit and the fixture or lexicon source behind it, without seeing any real file.

## Assumptions

- `--assume-classifier` isolates the deterministic checks by handing the classifier the
  right answer. Gains measured there are an upper bound on what a real run sees. A
  cached-classifier run of E0 confirms them where a cache exists, and no paid online run
  happens without the maintainer's budget approval.
- Gold files are correct. A file found to be mislabelled is reported to the maintainer for
  re-review in the pipeline, not relabelled by this work, and it is excluded only with a
  measurement correction (FR-004).
- The deterministic false-pass diagnostic (FR-007) is a new reported number and adds no
  threshold. It is the precision guard this spec needs, because the assumed classifier
  hides precision on keys and index pages.
- **Limitation: papers are not independent.** The McNemar test and the CIs treat each
  paper as an independent draw. Papers of one exam share a layout and cover page, so a
  single cause can flip many of them at once: V1's gains, for example, all come from one
  cover-page phrase. The p-values therefore overstate how well a fix generalises to new
  exams. The edition and exam counts (FR-015d) show how concentrated each gain is, and a
  gain from one exam is described as a gain on that exam's format.
- ENEM's standard instruction wording is publicly documented (INEP's cover instructions).
  The maintainer confirms the phrases, as with the existing lexicon review.
- Work happens on branch `006-e0-validator-recall` (PR #13) once T051 lands. This
  spec sits next to spec 005 in the main checkout until that branch picks it up.
- Out of scope: raising any limit or threshold, new exams or languages beyond what the
  misses need, the classifier prompt or model, and changes to `harness/` or `pipeline/`.
