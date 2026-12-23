# Plan: fix the failures of the first live benchmark run

**Status**: proposed and built 2026-12-23 (tasks T064–T071). Not yet tried against a live provider or site.
**Run**: `judge_20261223-062800` (`gemini-3.8-flash`, `gpt-6.1-terra`), interrupted by the owner. No answer was saved, so there is nothing to resume.
**Code**: `crawler/evals/recall/judge/` on `feat/crawler-search-recall`.

## Goal

After this change, a benchmark run:

1. finds a billing, key or model-name problem within seconds, before it reads any page;
2. waits about 30 minutes for an overloaded model, then stops so that `--resume` can continue;
3. reads the pages of a site that limits request rates, instead of losing them;
4. records why each request or page failed.

## What went wrong

| # | Seen in the run | Cause | How sure |
|---|---|---|---|
| 1 | OpenAI answered 429 three times, each in about 1 s, starting with the very first request | No API credit, or a spend limit | Likely, not proven: we discard the error code that would say so |
| 2 | Gemini answered 503 three times, after 4 to 12 s each | Google was out of capacity for that model | Google documents 503 as this |
| 3 | 100 College Board pages `unreachable` | The site refuses quick requests: about 14 were served, then roughly one every 3 s | The pattern is clear. The status it sent is unknown, because we discard it |
| 4 | 56 more pages `unreachable`, on 43 hosts | Mostly missing pages (404), dead DNS, dropped connections and timeouts | Checked with one request to each of 42 hosts |

Reading the code for this plan turned up five more problems:

- **402 is not handled.** Google sends it when prepaid credit runs out and says not to retry. We would fail all 36 batches one by one.
- **Failed requests are logged with 0 seconds and 0 retries**, although FR-013 asks for both.
- **A refused temperature is not remembered.** Every batch sends it again, is refused with a 400, and is sent a second time.
- **The token estimate is too low for Chinese, Korean and Hebrew.** Characters ÷ 3 puts the largest batch under 30,000 tokens. Counting each non-Latin character as one token puts it at about 73,000.
- **`--resume` does not check the models**, so one report could mix the answers of two models.

## Steps

Each step is one commit, with its tests written first. Steps 1 to 5 are needed before the next live run. Steps 6 to 8 are smaller and can follow.

### 1. Keep the provider's error code, and stop on billing errors

`classify.py`

- Read `error.code`, `error.type` and `error.status` from the reply body. Accept both an object and a one-element list.
- Log and save **only those short codes**, never the message: a provider's message can quote part of the key. Drop any value that is not a short plain identifier.
- Decide by code first, then by status:

| Answer | Action |
|---|---|
| 402, or 429 with `credit_balance_exhausted`, type `insufficient_quota`, or a code ending in `_spend_limit_exceeded` or `_usage_limit_exceeded` | Stop this classifier at once: "openai: no API credit (`credit_balance_exhausted`); add credit, then `--resume`" |
| 400, 401, 403, 404 | Stop at once (as now), and show the code |
| Any other 429, 500, 502, 503, 504 | Wait and retry (step 3) |

- `ask` raises one `ModelError` carrying status, code, seconds and retries, so `requests.jsonl` is right for failed requests too. `RequestRecord` gains `error_code`.
- Batches skipped after a billing or key error are saved as `refused_not_tried`. Today they are wrongly saved as `overloaded_not_tried`.
- Once a model refuses the temperature, leave it out of every later request.

**Tests**: each row of the table; a body that is a list, empty or not JSON; a message containing a fake key never reaches the log or a file; a failed request records its time and retries; a refused temperature is sent only once per run.

### 2. Test both models before reading pages

`cli.py`

- After approval and before the first page, send one tiny request to each model, using the same settings as a real one.
- A billing, key or model-name error ends the run there with exit 7 and a message naming the provider and code. No page is read and no item is sent.
- A 503 or a timeout does **not** end the run: log it and go on. Reading pages takes minutes, and the model may be back by then.
- The printed plan says "plus 1 test request each", so the approval covers it. The request is saved in `requests.jsonl` as `preflight`.
- Skip it when a resumed run has nothing left to send.

**Tests**: a billing error reads zero pages; a 503 carries on; nothing is sent without approval; the plan text mentions the test request.

### 3. Wait about 30 minutes for an overloaded model

`classify.py`

- Change the waits from 5, 30, 120 s to **5, 30, 120, 240, 240 s**.
- Keep the rule "stop after three overloaded batches in a row" (SC-005). Three batches now wait about 32 minutes in total, up from about 8. `Retry-After` still wins, up to 300 s.
- The stop message suggests resuming later, or starting a **new** run with another model. The run never switches model itself: the benchmark scores one named model, and a mix would make its score meaningless.
- No random jitter. It stops many clients retrying together, and this run sends one request at a time to each provider.

**Tests**: the wait sequence; the total before stopping; the other classifier keeps working meanwhile.

### 4. Slow down for a site that refuses us

`pages.py`

- Treat 429 and 503 as "too fast". Treat 403 the same way only if that host has already served us a page in this run.
- On the first refusal, slow that host to one request every 3 s, and double the gap on each further refusal, up to 12 s. A longer `Retry-After` wins, up to 300 s.
- Try the refused page again, at most twice.
- After three pages in a row still fail, give up on that host for this run and mark its remaining pages `rate_limited`.
- Other hosts are not held back. robots.txt, the terms check and `Crawl-delay` apply as before.

At 3 s each, the 100 College Board pages take about 5 minutes. If the site needs longer gaps, it takes longer.

**Tests** (fake clock): a host that serves 14 pages and then limits us is still read in full; one that never recovers is given up after three pages; `Retry-After` is honoured; another host keeps its own pace; a 403 on the first request is not retried.

### 5. Record why a page failed

`items.py`, `pages.py`

- Split `unreachable` into three reasons:

| Reason | When | Tried again next run? |
|---|---|---|
| `gone` | 404, 410 | No, cached |
| `rate_limited` | Step 4 gave up | Yes |
| `unreachable` | DNS, connection, timeout, any other status | Yes |

- `PageExcerpt` gains optional `http_status` and `error`. Pages already cached still load.
- Append each failure to `results/crawler/evals/judge/page_failures.jsonl` (gitignored): URL with secrets removed, host, status or error, time.
- The progress line shows the detail, for example `not read: unreachable (dns)`.

This is the first part of the knowledge-layer TODO in `tasks.md`. Counting failures across runs and skipping hosts that keep failing stay in that TODO.

**Tests**: each status maps to its reason; `gone` is not requested again; an old cache file loads; the failure file has no secret URL parameters.

### 6. Estimate tokens by script

`classify.py`

- Count a character from U+0370 up (Greek, Cyrillic, Hebrew, Arabic, Chinese, Korean and so on) as one token, and the rest as characters ÷ 3. This is a cautious estimate, not a tokenizer.
- Cut an oversized item's text with the same estimate.

Measured offline on the current recordings and page cache, first pass only:

| | Characters ÷ 3 (now) | By script |
|---|---|---|
| Requests per classifier | 36 | 46 |
| Largest batch, estimated by script | 73,163 | 29,929 |
| Total input tokens, estimated by script | 1,002,926 | 1,012,280 |

The cost barely changes. Each failure loses less, and each answer should come back sooner. The 156 unread pages are not in these numbers, so reading them adds some tokens.

**Tests**: update the two tests that fix characters ÷ 3; a Chinese batch stays under the cap.

### 7. Refuse to resume with different settings

`cli.py`

- Before `plan.json` is overwritten, compare it with the new options: both models, both temperatures and `--excerpt-chars`. If one differs, exit 7, name it, and send nothing.
- Skip the check when the run has no saved answers, since there is nothing to mix.

**Tests**: a different model is refused and `plan.json` is unchanged; the same options resume; a run with no answers accepts new options.

### 8. Optional priority tier for Gemini

`recall/cli.py` (where the flags are defined), `judge/cli.py`, `classify.py`

- Add `--service-tier-a priority`, off by default, shown in the printed plan and saved in the settings.
- It needs a Tier 2 or 3 Google account. For `gemini-3.8-flash`, input costs $1.35 instead of $0.75 per million tokens until 2026-12-31: about $0.60 more per million input tokens, plus a similar rise on output.
- Google may serve a priority request at the standard tier when limits are passed, so this lowers the chance of a 503 but does not remove it.

**Tests**: the field is sent only when asked for, and only to Gemini.

## Documents to update with the code

- `contracts/cli.md`: exit 7 now also covers a failed test request and a refused resume; add the new flag.
- `data-model.md`: new page reasons, `error_code`, `refused_not_tried`, the token estimate.
- `research.md`: R5 says characters ÷ 3 is "closer for CJK", which is wrong. R11 gets the new waits.
- `tasks.md`: add these steps as tasks, and mark which part of the knowledge-layer TODO is done.

`spec.md` needs no change: SC-005 and the 30,000-token cap in FR-008 stay as they are.

## Checks before it is done

- Tests first, with no network, no keys and no real waiting (fake clock).
- Full test suite, `ruff` on changed files only, `ty`, crawler coverage at least 85%.
- An offline run through the command with fakes: a billing error, a long overload followed by a resume, and a site that limits us.

**What tests cannot show**: that the OpenAI cause really is billing, and which status College Board sends. The next live run will record both.

## Differences in what was built

- The billing message has two forms: "add credit" for an empty balance, "raise it" for a spend or usage limit.
- `--resume` is also refused when the run has answers but its `plan.json` cannot be read.
- The test requests are counted in the report's request summary.
- Changed after the second live run (T072): step 7 first refused any new model once the run had answers. Each model is now checked against its own answers. `requests.jsonl` still lists the requests the replaced model got, under its name.

## The owner's next run

1. Check API credit and spend limits in the OpenAI account. A ChatGPT subscription does not include API credit.
2. Start a new run, with the default page speed and no custom temperature:

```bash
uv run crawler eval judge benchmark --model-a gemini-3.8-flash --model-b gpt-6.1-terra --temperature-a none --temperature-b none
```

3. If Gemini stays overloaded, resume later, or start a new run with `--model-a gemini-3.6-flash`.

## Left out on purpose

- **Switching model automatically**: it would mix two models in one score.
- **Google's Batch API**: half the price and it retries for up to 24 hours, but it needs a separate submit-and-collect flow. Worth building only if 503s keep blocking runs.
- **`blog.csdn.net`**: 2 pages fail in our reader but load with a plain request. Cause unknown; step 5 will record the error.
- **The failing `pre-commit` check on the pull request**: a separate problem.

## Sources

Read 2026-12-23.

- Gemini error codes: https://ai.google.dev/gemini-api/docs/generate-content/api-errors
- Gemini priority tier: https://ai.google.dev/gemini-api/docs/generate-content/priority-inference
- Gemini prices: https://ai.google.dev/gemini-api/docs/pricing
- OpenAI error codes: https://developers.openai.com/api/docs/guides/error-codes
- OpenAI rate limits: https://developers.openai.com/api/docs/guides/rate-limits
