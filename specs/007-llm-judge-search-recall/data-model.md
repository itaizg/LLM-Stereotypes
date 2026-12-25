# Data Model: Gemini judge for the search step

Phase 1 for [plan.md](plan.md). All types are Pydantic contracts (`crawler.contracts.Contract`: frozen, unknown fields rejected) unless marked as a plain dataclass.

## JudgedItem

One thing to label. Built from `recorded_hits(rec)` (search hits and site candidates, once per exam and normalised URL).

| Field | Type | Rule |
|---|---|---|
| `exam` | str | an exam id from the query set |
| `url` | str | normalised (`normalise_url`), the identity with `exam` |
| `title` | str | title or anchor text; may be empty |
| `method` | `search` \| `site` | which index produced it (`search:<provider>` or `site:<source>` kept as a detail string) |
| `page` | `PageExcerpt` \| None | `None` until fetched |

**Identity**: `(exam, url)`, the same key as `HitLabel`.

## PageExcerpt

The text sent to the models for one URL; cached once per URL.

| Field | Type | Rule |
|---|---|---|
| `url` | str | normalised |
| `fetched_at` | UTC datetime | |
| `status` | `read` \| `not_read` | |
| `not_read_reason` | str \| None | required when `not_read`: `robots`, `terms`, `refused`, `gone` (404 or 410), `unreachable` (DNS, connection, timeout or another status), `rate_limited` (the host kept refusing the pace), `unsupported_type`, `script_only`, `pdf_unparsed`, `flagged_injection`, `too_large`. `unreachable` and `rate_limited` are not cached, so a later run tries the page again |
| `kind` | `web_page` \| `pdf` \| None | |
| `title` | str | the page title, kept apart from `text`; empty when `not_read` |
| `text` | str | sanitised, at most `excerpt_chars` (default 2,000); empty when `not_read` |
| `content_hash` | str \| None | to tell a changed page in a later run |
| `http_status` | int \| None | the status a failed request got |
| `error` | str \| None | why it got no answer: `dns`, `timeout` or the error's type name |

Each `gone`, `unreachable` or `rate_limited` page is also appended to `page_failures.jsonl` beside the cache: URL (secrets removed), host, reason, status, error, time.

A `not_read` excerpt forces both verdicts for the item to `low` confidence (FR-002).

## Verdict

One classifier's answer for one item.

| Field | Type | Rule |
|---|---|---|
| `classifier` | `a` \| `b` | `a` = Gemini, `b` = the second provider |
| `model` | str | exact model name used |
| `exam`, `url` | str | the item key |
| `label` | `exam_file` \| `hub` \| `irrelevant` \| None | `None` means no verdict |
| `confidence` | `high` \| `low` | forced `low` if missing or invalid, or if the page wasn't read |
| `reason` | str | about five words; on no verdict, the cause (`timeout`, `overloaded`, `request_failed`, `malformed`, `missing_id`, `duplicate_id`, `unknown_label`, `overloaded_not_tried`, `refused_not_tried`) |
| `batch_id` | str | ties it to the request log line |
| `excerpt_cut` | bool | true when the item was sent alone with its page text cut to fit the size cap (FR-008) |
| `pass_no` | 1 \| 2 | 2 = stability re-run (FR-022) |

## CombinedVerdict (plain dataclass, computed)

| Field | Type | Rule (FR-024) |
|---|---|---|
| `exam`, `url` | str | |
| `label` | label \| None | set only when both verdicts share the label and both are `high` |
| `route` | `record` \| `review` | `record` iff `label` is set |
| `queued_because` | `disagree` \| `low_confidence` \| `missing_verdict` \| None | set when `route = review`; the first that applies in that order |

## ReferenceLabel

The existing `HitLabel` rows of `labels.yaml` with `confirmed: true` (1,319 today). Read-only for the benchmark.

## HitLabel (extended), in `labels.yaml`

The existing fields (`exam`, `url`, `label`, `suggested`, `confirmed`, `confirmed_at`) are unchanged. The new fields are optional and written only when set (research R9):

| Field | Type | Rule |
|---|---|---|
| `source` | `person` \| `judge` \| absent | absent = existing label, provenance unknown (FR-021) |
| `judge` | `JudgeRecord` \| absent | required when `source: judge` |
| `overturned` | `JudgeRecord` \| absent | the judge record a person replaced; set together with `source: person` |
| `spot_check` | `confirmed` \| `overturned` \| absent | only on rows in the spot-check sample (research R14) |
| `unverified` | `true` \| absent | set on unreviewed judge rows when the stop rule fires; such rows are left out of the evals |
| `prompted_by_judge` | run id \| absent | a person's decision made from the "check reference" list |

### JudgeRecord

| Field | Type |
|---|---|
| `models` | `{a: str, b: str}`: the models that produced the verdicts |
| `labels` | `{a: label, b: label}` |
| `confidence` | `{a: high\|low, b: high\|low}` |
| `measured_on` | `{a: str, b: str}`: the models the gate pass was measured on |
| `gate_run_id` | str: the benchmark report that allowed it |
| `run_id` | str: the labelling run whose `verdicts.jsonl` holds the full verdicts |
| `reasons` | `{a: str, b: str}`: each classifier's short reason, so the page can show it for recorded and unverified rows |
| `carry_over` | `any` \| `family` \| `exact` |
| `recorded_at` | UTC datetime |

**State transitions of a label row**

```text
(new hit) --merge_suggestions--> unconfirmed (suggested by rule)
unconfirmed --judge, route=record, gate ok--> confirmed, source: judge
unconfirmed --judge, route=review--> unconfirmed (in queue; verdicts in the run's verdicts.jsonl)
unconfirmed --person decides on page--> confirmed, source: person
confirmed, source: judge --person overturns--> confirmed, source: person, overturned: <JudgeRecord>
existing confirmed (no source) --judge--> never changed (FR-003)
source: judge, in spot-check sample --person confirms/overturns--> spot_check: confirmed | overturned
stop rule fires (≥30 spot-checks, >5% overturned) --> unreviewed source: judge rows get unverified: true (out of evals, in queue)
unverified --person confirms--> unverified removed, source: person
reference row in "check reference" --person keeps/corrects--> source: person, prompted_by_judge: <run_id>
```

## RequestRecord (`requests.jsonl`, one line per model request)

Written as each request finishes, so a run that stops early still shows what was sent and what came back (FR-013). Fields: `batch_id`, `classifier`, `model`, `items`, `prompt_tokens_est`, `seconds`, `status` (HTTP status, or none on a transport error), `retries`, `error_code` (the provider's code word, never its message), `input_tokens` and `output_tokens` when the provider reports them, and `outcome` (`ok`, `overloaded`, `timeout`, `request_failed` or `malformed`). It holds no prompt text and no key. The test request before a run is a line with `batch_id: preflight` and `items: 0`. The report's request summary counts these lines, the test requests included.

`prompt_tokens_est` counts each character from U+0370 up as one token and the rest as a third (research R5).

## BenchmarkReport (`report.json`)

| Field | Content |
|---|---|
| `run_id`, `date`, `models` | `{a, b}`, plus settings: excerpt chars, batch cap, temperature 0 |
| `items` | counts: total, per reference label, page read / not read (by reason, with the share read and its Wilson CI), left out (worked examples, judge-prompted corrections) |
| `labels_fingerprint` | sha256 of the sorted `(exam, url, label)` rows scored (FR-029) |
| `check_reference` | items where both classifiers agreed with high confidence against the reference label |
| `per_classifier[a\|b]` | agreement (with Wilson CI), confusion table 3×3, no-verdict count by cause, agreement per confidence level; every rate with its Wilson CI |
| `rule` | the rule's agreement on the same items (44% on all 1,319) |
| `gate[a\|b]` | (a) vs rule: paired difference, 95% CI, Holm-adjusted p, verdict text; (b) vs always-`irrelevant`: same; (c) `exam_file` recall with Wilson CI vs the floor; `passed` |
| `combined` | classifier agreement rate and share routed to review (each with its Wilson CI); high-confidence agreement with Wilson CI vs the target; the reference labels that combined high-confidence verdicts got wrong |
| `stability` | items re-run; change rate per classifier, overall and per confidence level; high-confidence changes counted as misses |
| `requests` | per request: batch id, classifier, items, `prompt_tokens_est`, `seconds`, status, retries, `input_tokens`, `output_tokens` (units are in the field names) |
| `passed` | gate a and gate b and FR-020 |
| `notes` | fixed sentences: reference labels are AI-made with owner review of low-confidence items, and their provenance isn't recorded |

## LabelDefinitions (`judge/definitions.yaml`)

| Field | Content |
|---|---|
| `labels` | one definition per label |
| `rules` | the rules agreed on 2026-12-14 (FR-030) |
| `examples` | 6 entries of `{exam, url, label, why}`, 2 per label; their keys are left out of scoring |
| `owner_confirmed` | bool: set by the owner after reviewing the examples; model requests are refused while it is false or fewer than 6 examples exist |
| `changed_after_results` | text, optional: what changed in the rules once results had been seen; printed in every report |

## SettingsNote (`judge-settings-note.md`, prose)

Evidence list with sources, the label (`capacity explains it` or `unexplained, to be watched in the judge's logs`), what it could not test, and the chosen settings with evidence (read timeout, retry steps, batch cap).
