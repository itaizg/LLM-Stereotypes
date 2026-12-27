# Research: E0 validator recall on real exam papers

**Date**: 2026-12-08 | **Spec**: [spec.md](spec.md) | **Plan**: [plan.md](plan.md)

Every finding below comes from local diagnostic runs on the 397 gold files (gold version
`53f93448dab89f8d`), on the PR #11 worktree at `4104eea`. The diagnostics printed counts,
marker names and byte offsets only, never file text, and the scripts were not committed.
Counts marked **diagnostic** are pre-fix measurements of a cause. They are **not** results
of a fix. A fix's result is only what E0 prints before and after it (FR-001).

## Part A: What the misses are (diagnosis)

### R1. ENEM `no_instruction_phrase` (45) is a lexicon gap, nothing else

- All 45 papers have ≥ 5 items, so the structure check passes.
- Detected language is `pt` for 48 of 48 parsed ENEM papers. Language is not the cause.
- Instruction hits stay 0 after collapsing whitespace, and after scanning all 10 parsed
  pages instead of the adaptive sample. Line breaks and sampling are not the cause.
- None of the five `pt` instruction phrases (`assinale a alternativa`, …) occurs in any
  ENEM paper. ENEM prints its instructions as a cover page about the answer sheet, not
  per item.
- Document frequency of candidate terms (**diagnostic**, exact phrase match with the
  lexicon's own boundary rule):
  - `cartão-resposta` (the answer sheet) occurs in the sampled pages of **40 of the 45**
    papers that pass structure, in 0 of 52 keys and in 0 of 11 index pages.
  - The 5 papers without it have no match even over 10 pages.
  - `marcações assinaladas no caderno` occurs in 36 papers, 0 keys and 0 index pages.
- So the most this change can gain is +40 ENEM papers in assumed mode, if nothing else
  changes. That is an upper bound. The fix's result is whatever E0 prints.

**Decision.** Add `cartão-resposta` to `pt.instruction`. It is the standard name of a
multiple-choice answer sheet in Brazilian exams, not ENEM's own name, and it occurs in
INEP's published cover instructions. That satisfies FR-006 and FR-011. Leave the
remaining ENEM papers as listed misses if no general phrase covers them.

**Alternatives rejected.**
- `questão`: an item word, already in `pt.item`, and it occurs on keys (2 per key).
- `alternativa` alone: too common on news and course pages. It would add false passes
  that only the classifier stops.
- Skipping the instruction check for `pt`: it removes a guard and does not improve
  quality.

### R2. Common Test `no_instruction_phrase` (15): three causes

1. **The phrase lies beyond the adaptive sample (8 papers, diagnostic).** The structure
   check stops reading at 3–4 pages, once 5 items are found. The instruction phrase
   appears on later pages that were already parsed, since the worker always returns up
   to 10 pages.
2. **Mixed-language papers (9 of 140 papers detected as `en`, `de` or `fr`).** These are
   the foreign-language papers (reading, listening, Chinese, French, German). Their
   dominant language is detected correctly, so the `ja` lexicon is never consulted,
   although the instructions are Japanese. `de` and `fr` have no lexicon, so the check
   is skipped for them (`lexicon_missing`).
   The counts in this list come from a diagnostic that used the exam's expected
   language. E0 uses the detected language, so they need not add up to E0's 15.
3. **Too little extractable text (about 4 papers).** About 300–600 characters per page.
   The text is in images or outlined fonts. OCR is out of scope, so these are accepted
   misses.

**Decision.**
- (a) Scan for instruction phrases over all parsed pages (≤ 10, the existing limit),
  while structure keeps using the adaptive sample.
- (b) Count instruction hits in the detected language **and** in every lexicon language
  whose script is present in the text. These must be real phrase matches, not single
  words.
- Both are general rules. FR-007 guards precision: no key or index page may start to
  pass the deterministic checks.

**Alternatives rejected.**
- Raising `SAMPLE_MIN_PDF_PAGES`: that is a threshold (FR-005).
- Counting over all languages for every page: this adds English matches on Japanese
  pages that merely quote English. The script-presence rule is narrower.

### R3. `not_mcq_structure`: math answer cells, and one gold defect

**Common Test (24).**
- All 24 are mathematics, informatics or geography papers.
- Line-start marker histogram (**diagnostic**): katakana answer-cell labels (ア, イ…) on
  7–23 lines per paper, `(cid:N)` glyph lines (unmapped circled digits) on 17–56 lines,
  and `第n問` headers.
- These papers ask the candidate to fill digit cells on the mark sheet. Only some cells
  offer a listed choice run, so the detector's definition (a stem followed by an ordered
  run of 3–10 choices) finds 0–4 items.

**ENEM (5).**
- 2 "papers" are 243-byte HTML pages titled *Request Rejected*: a web-firewall block
  page the pipeline stored and a person approved. Failing them is correct validator
  behaviour. It is a **gold defect** (R7).
- 3 are digital-edition papers with 3–4 items found after 10 pages and about 800
  characters per page. They need a marker inventory before any fix (method Q3).

**Decision.** The Common Test math format is a definitional question, not a parser bug:
are answer-cell papers multiple-choice? The maintainer decided it as **D1: partly**. Only answer boxes that list options count
(V8, spec FR-012a). The change lands as a validator change with its own fixtures and E0
delta, never by lowering `MIN_ITEMS`.

### R4. `active_pdf` (3): two false markers, one real action dictionary

| File | Marker | Where it is | Verdict |
|---|---|---|---|
| ENEM paper, 11.6 MB | `/JS` | inside base64 text of an uncompressed XMP metadata stream (`…P/JS+Z…`) | **False marker.** By the PDF name grammar, a name ends only at whitespace or a delimiter, so this is the name `/JS+Z…`, not `/JS`. |
| Common Test paper, 1.3 MB | `/JS` | binary context (an unfiltered binary stream) | **Probably a false marker.** Confirm that the bytes are stream data, not object syntax. |
| ENEM paper, 6.3 MB | `/JavaScript` | an object `<</S/JavaScript>>`: an action of type JavaScript with no `/JS` script | **A real action dictionary, though empty.** Allowed under FR-013a (D2), with refusal tests. |

**Decision.**
- Tokenise names by the PDF grammar: the `(?![A-Za-z0-9])` lookahead becomes "followed by
  whitespace or a delimiter `()<>[]{}/%`".
- Skip the bodies of unfiltered binary streams, except object streams (`/Type/ObjStm`),
  which can hold dictionaries.
- Both are safety changes (FR-013): the marker **set** is unchanged, but where a marker
  is recognised changes. They need the maintainer's approval.
- Each file's marker and location is recorded in the miss report (FR-009).

### R5. `too_large_unsampled` (3): correct label, accepted miss; one mislabel elsewhere

- The three Common Test files are 19.6, 29.4 and 46.1 MB, all above the 16 MB cap. A PDF
  cut short cannot be opened, so the label is right. The cap is not raised (FR-005), so
  these are **accepted** misses.
- Separate finding: `sample_content` also reports `too_large_unsampled` for **any** PDF
  that fails to parse for a reason other than abort or password. A small corrupt PDF
  would be labelled "too large".

**Decision.** Give that path its own reason (`parse_failed`). This changes a reason, not a
pass/fail verdict, and it is reported as such in the delta.

### R6. ENEM index harvest (11 of 11 missed): a link cap, not missing links

- Every ENEM index page holds the approved paper's exact URL in an `<a href>` (11 of 11).
- The pages are gov.br pages with about 850 anchors, mostly navigation.
- `SeenUrls.add_links` keeps only the first `MAX_LINKS_PER_PAGE = 200` links, so the
  paper links are dropped before E0 asks whether they were seen.
- Common Test index pages have about 60 anchors and harvest 4 of 4.

**Decision.** Keep the 200 limit (FR-005) and change **which** 200 are kept: links whose
anchor text or filename carries exam or key terms, then same-site file links (`.pdf`…),
then the rest in page order.
- This is the "harvest every exam link" requirement of spec 005 (FR-014 there). If
  spec 005 lands that first, this item is closed by it, and only the E0 delta is
  recorded here.

### R7. Measurement defects found (these are not validator faults)

| ID | Defect | Effect today | Correction |
|---|---|---|---|
| M1 | `index_false_pass_rate` is computed as (files − matched) / files, so it counts harvest misses as false passes. | Prints 0.7333, while no index page passes as a paper. | Split it into `index_false_pass_rate` (passed as paper) and `index_harvest_miss_rate`. |
| M2 | Two gold "papers" are firewall block pages (243 B HTML). | 2 of the 5 ENEM structure misses. | E0 lists **gold suspects** (bytes inconsistent with the role: not `%PDF-` for a PDF paper, or under 1 KB). They are reported to the maintainer for re-review in the pipeline. They are excluded only after that review, through a measurement-correction commit (FR-004). |
| M3 | `key_located_rate` reads each file's own `key_status` in an isolated fresh run. The crawler locates keys **across a run**: key files remembered by name (`keyfiles.py`), and the paper's sibling key at proposal time. A PDF on its own has no links, so the rate is 0.0 by construction. | 0.0 | Judge each edition's files in one shared run state, and report the key the proposal would carry. Labelled a measurement correction, with its before value recomputed (FR-004). |
| M4 | `language_accuracy` compares against the **exam's** language. The 9 foreign-language Common Test papers are detected correctly but counted wrong. | 0.9133 | Reported as a known limitation. Not changed: the gold has no per-paper language. |

Without M1, SC-003's "index false-pass rate stays 0.0" cannot be checked. M1 therefore
lands before any validator change, in the measurement commit with FR-007.

## Part B: Methods to improve the validator's quality

These are the methods this plan applies, in the order the spec fixes (FR-010). Each one
is general (FR-006), keeps every threshold (FR-005), and is judged only by its paired E0
delta (FR-015).

- **Q1. Lexicon from published instructions, checked by document frequency.**
  - A candidate phrase must come from the exam body's published instructions (FR-011).
  - It must appear in many papers and in no key or index page.
  - It must also not be generic enough to be common on news pages. That is a
    maintainer review item, since no web negatives are in E0.
  - The diagnostic tool reports a phrase's paper / key / index-page frequency from the
    gold set, printed locally.
- **Q2. Separate where each signal is looked for from how much is read.** Structure needs
  a minimal sample (the adaptive 3–10 pages). The instruction phrase belongs to the
  document, so it is matched over every parsed page. This costs no extra parsing,
  because the worker already returns up to 10 pages (see P2).
- **Q3. Marker inventory before parser changes.**
  - For each structure miss, E0 diagnostics print a histogram of line-start marker
    classes (latin, numeric, circled or `(cid:N)`, katakana cells, Hebrew, Korean),
    plus items and choice counts. No text is printed.
  - A parser change is proposed only for a marker class that is present in misses and
    absent from the negatives, and it comes with a synthetic fixture (FR-012).
- **Q4. Grammar-correct safety scanning.** Fewer false markers come from parsing the
  format as its specification defines it (name delimiters, which streams can hold
  objects), never from removing a marker.
- **Q5. Priority over raw limits.** When a limit truncates input (links per page), keep
  the limit and order what is kept by relevance.
- **Q6. Context the validator already has.** A key is best located from the page that
  links both paper and key: the anchor text names the key, in the same table row or list
  item. That uses the lexicon's `key` terms on anchors and needs no filename
  conventions. It is measured only after M3, so a fix is never credited for a
  measurement change.
- **Q7. Reasons that say what happened.** Each failure path gets its own reason code
  (R5), so the miss table guides the next fix instead of hiding it.
- **Q8. A precision guard that the assumed classifier cannot mask (FR-007).** This is the
  number of keys and index pages that pass the structure and instruction checks taken
  alone. It reuses the structure eval's key-negative logic (`crawler/evals/structure.py`).

## Part C: Methods to improve performance

Profile (**diagnostic**): `cProfile` over 31 files (6 index pages, 25 papers), 24.1 s in
all:

| Share | Where |
|---|---|
| 89% (≈ 0.8 s per PDF) | waiting on the isolated PDF parser child (`parse_pdf_isolated`, pdfplumber over 10 pages) |
| 6% (≈ 30 ms per PDF per call) | `_without_compressed_streams`, a Python byte loop. `pdf_active_markers` runs **twice** per PDF: in `sample_content` and again in `read_page`. |
| 2% | `Lexicon.any_language_counts`. Each pattern is rebuilt per call through `_pattern`, about 140,000 calls, run for every link's anchor in `key_status` and `linked_exam_file`. |

Whole E0 run: 397 files in about 2 min 55 s, sequential.

- **P1. Run E0 judging with bounded concurrency.** E0 judges files one by one, and most
  of that time is a child process waiting.
  - Judging up to N files at once (N = CPU cores, default 8) keeps each file's run state
    separate, and E0 sorts results as it does now, so verdicts are unchanged.
  - Verification: a sequential run and a concurrent run on the same gold version must
    give byte-identical E0 JSON.
  - Expected wall time is under 60 s. It is checked, not assumed.
- **P2. Parse once, use everything parsed.** The worker already extracts 10 pages and the
  sample uses 3–4. Rather than adding lazy page extraction (more code, and a second
  extraction path to keep in sync), Q2 uses the pages already paid for. Lazy extraction
  is deferred until a profile shows the parse cost matters in live runs, where network
  time dominates.
- **P3. Scan active markers once per body.** Pass the result from `sample_content` into
  `read_page`, or check markers in one place only. This saves about 30 ms per PDF and
  removes a duplicated safety decision (one place to change under Q4).
- **P4. Precompile lexicon patterns once per `Lexicon`.** Build one alternation per
  language × category at load. This turns about 140,000 regex compilations and lookups
  into about 24 searches per text. Outputs are identical (same phrases, same boundaries),
  checked by the existing lexicon tests and a property test comparing old and new
  counts.
- **P5. Deterministic checks before the paid classifier (live runs).**
  - Today a page that would fail the instruction check is classified first, which costs
    money.
  - Running the instruction check before the classifier leaves every pass/fail verdict
    unchanged, since both checks must pass. It changes which reason a page that fails
    both reports (`no_instruction_phrase` instead of `not_mcq_page_type`), and it
    removes those classifier calls.
  - The delta reports reason shifts separately from verdict flips. Classifier calls per
    run are the performance metric (161 in the assumed-mode E0 today).

Performance methods are behaviour-preserving by construction: the paired delta must
show **0 verdict flips**. They land after the measurement commit and before or between
quality fixes, each in its own commit.

## Part D: Maintainer decisions (resolved 2026-12-08 and 2026-12-11; see spec Clarifications)

- **D1. Resolved 2026-12-08: partly.** An answer box counts only when it lists options to
  pick from (⓪①②…, often extracted as `(cid:N)` glyphs). Digit-fill katakana slots are
  free response and never count (spec FR-012a).
  - Method: run the Q3 marker inventory first, to confirm that listed option runs exist
    in these papers' text. The 17–56 `(cid:N)` lines per paper suggest they do, but that
    is inferred from counts only.
  - Then extend the detector so that a katakana box label can serve as the stem
    anchor of a listed option run. Thresholds are unchanged.
  - The fix lands as validator commit V8 with its own paired delta. Papers that still
    have fewer than 5 listed-option boxes remain misses.
- **D2. Resolved 2026-12-08: allow it.** An empty JavaScript action is allowed under the
  narrow conditions of spec FR-013a, as a maintainer-approved safety change (V4b).
  - It affects 1 file, so it cannot reach significance (FR-015a). It merges under the
    safety exception (spec FR-015e), as V4 does: 0 losses, 0 precision-guard rise, and
    the refusal tests green. It is not credited as a recall gain.
  - The approval is recorded in the PR.
- **D3. Resolved 2026-12-08: part 1 only.**
  - **Approved:** name tokenisation by the PDF delimiter rule (spec FR-013b). It fixes
    the ENEM base64 false marker.
  - **Not approved yet:** skipping uncompressed binary stream bodies. First, a local
    diagnostic must show that the Common Test file's `/JS` lies between a `stream` and
    `endstream` whose dictionary has no `/Type/ObjStm`. Then the change comes back for a
    separate approval. Until then that file is an accepted miss.

## Part E: Significance arithmetic and test rules (FR-015 to FR-015f)

Decided 2026-12-11 (spec Clarifications). All numbers below were computed with
`scipy.stats.binomtest`, the call the gate uses.

### E1. Gains needed to reach p < 0.05 (two-sided exact McNemar)

A test with b losses and c gains uses only the b + c discordant pairs.

| Losses (b) | Gains needed (c) | p at that c |
|---|---|---|
| 0 | 6 | 0.031 (5 gains give 0.0625) |
| 1 | 8 | below 0.05 |
| 2 (the most the 2% rule allows today) | 10 | below 0.05 |

So "≥ 6 gained papers" holds only with 0 losses. When b + c = 0, the delta reports
p = 1.0 with "no discordant pairs". scipy itself returns NaN there, which is not valid
JSON and reads as an error.

The test stays two-sided, as in `harness/stats.py`. A one-sided test would pass at
5 gains with 0 losses (p = 0.031), but one convention across the repo is easier to defend.

### E2. Fixed-sequence testing (FR-015b)

Each quality fix is tested at 0.05, in an order fixed before the first test. Crediting
stops at the first fix whose p ≥ 0.05. This keeps the chance of any lucky merge across
the series at 5% without splitting α.

- **Without it:** six tests at 0.05 give about a 26% chance (1 − 0.95⁶) that at least one
  no-op fix passes.
- **Holm, rejected:** at its first step, Holm needs p < 0.05/6 ≈ 0.0083. That means
  8 gains with 0 losses, which would put V2 (8 gains at most) on the edge. Holm also
  needs every p-value at once, while this work judges one commit at a time.
- **The sequence:** V1 → V2 → V3 → V8 → V6 → V7. It is the spec's order (FR-010), ordered
  roughly from largest expected gain to smallest, so an early failure is least likely.
- **The cost:** if a fix fails its test, no later fix can be credited as significant
  under this spec. Later fixes stay recorded findings until more gold files exist.
- **Retests:** a fix with p < 0.05 that fails another condition (losses, the guard, the
  false-pass rates) may be revised and retested at its place. Each retest is logged, so
  the number of tests per place is visible. This is a small, visible loosening of the
  strict procedure.

### E3. Confidence intervals (FR-015c)

- **Wilson 95%** on every recall. Today, for example:
  - Common Test papers 101/144 = 0.70 [0.62, 0.77];
  - ENEM papers 0/52 = 0.00 [0.00, 0.07];
  - all papers 101/196 = 0.515 [0.45, 0.58].
- **Newcombe's hybrid score interval** (paired proportions, with continuity-corrected
  φ) on each change in recall, computed from the same four paired counts as McNemar.
- **Agreement with the gate.** On 196 papers with 0 losses, the paired CI excludes 0 from
  5 gains (lower bound 0.0014), one gain before McNemar does (6 gains, p = 0.031). So:
  - whenever the gate passes, the CI excludes 0;
  - at 5 gains the report says "CI excludes 0, test not significant: not credited";
  - a CI that includes 0 is always reported as "not distinguishable from noise".

### E4. Clustering (FR-015d)

The test treats papers as independent. Papers of one exam share a format, so a single
cause can flip many at once (V1's up-to-40 gains are one cover-page phrase). The delta
prints the number of distinct editions and exams behind the gains and losses, and the
spec states the limitation. An edition-level test was rejected: ENEM has about 11
editions, too few to test most fixes at today's gold size.

### E5. Units and the 2% rule (FR-015f)

| Unit | Used by | Lost means | 2% of |
|---|---|---|---|
| `paper` | V1, V2, V3, V8 | pass → fail | papers passing before |
| `harvest_link` | V6 | found → not found | links found before |
| `key_located` | V7 | located → not located | papers with a key located before |

When the "before" count is 0 (`key_located` today), any loss fails the rule.
`harvest_link` has 11 ENEM pairs plus the Common Test ones, so V6 can reach
significance.

### E6. What each fix can reach

- **Can reach significance alone (diagnostic upper bounds):**
  - V1 (R1, up to 40 gains);
  - V2 (R2a, 8);
  - V3 (R2b, up to 9);
  - V6 (R6, harvest pairs).
- **Cannot:**
  - V4 and V4b (1–2 files). They merge only under the FR-015e safety exception and are
    not credited.
  - V5 (reason change only) is checked as a performance delta, with 0 flips.
- **Index false-pass rate.** The gate also requires the index false-pass rate (M1) to
  stay 0.0 after every quality fix, with the key false-pass rate and the guard.
