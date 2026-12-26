# Plan: why the Gemini draft judge times out

> **2026-12-20 revision:** the live probes below are stopped, and the work is split into two tracks in `judge-plan.md`. This file is kept for the 12-16 evidence, the hypotheses and the P1/P1b results.

Script: `crawler/evals/recall/judge_draft.py` on `feat/crawler-search-recall`
(worktree `~/worktrees/llm-stereotypes-005`, commits 88e3cf9 and fa2e58a).

## What we know (2026-12-16)

The only live run that reached the model is
`results/crawler/evals/judge-draft-20261216T104719.log` (it ran before fa2e58a, so the
read timeout was 120 s). The user stopped it at hub 8 of 32.

| Hub | Items sent | Prompt chars | Non-ASCII share | Result |
|---|---|---|---|---|
| enem.cursosdoportal.com.br | 38 (36 kept, 8 left out*) | 5,824 | 0.0% | answered in 5.6 s |
| gaokao.eol.cn/html/g/gkst | 25 (all kept) | 3,916 | 10.9% | `ReadTimeout` at 120 s |
| horaeng.com/446 | 60 | 8,343 | 19.7% | `ReadTimeout` at 120 s |

\* The sample holds up to 30 per section, so 30 + 8 = 38.

Prompt sizes come from an offline dry run of `hub_items` + `build_prompt` (no API
calls). What this shows:

- **Size does not explain it.** The gaokao prompt is the *smallest* of the three and
  timed out. The enem prompt is larger and came back in 5.6 s.
- **Non-Latin link text might.** Both failures have Chinese or Hebrew anchors. The one
  success is pure ASCII. That is n = 3, so it is a lead and nothing more.
- **fa2e58a has not been tested live.** It raised the timeout to 300 s and retries a
  timeout once. No run happened after it, so we don't know if it helps.
- **The current retry costs time and maybe money.** A hub that hangs now waits up to
  2 × 300 s. A generation the client gives up on may still be billed. Check before
  relying on the retry.
- **Side finding, out of scope:** 11 of 32 hubs send no items (for example
  `suneung.re.kr`, `juken-library.com`). They cost nothing, but they also get no
  review. File it separately.

## Hypotheses (each one has a test that tells it apart from the rest)

| # | Hypothesis | Predicts | Test |
|---|---|---|---|
| H1 | Thinking runs long. No `reasoning_effort` is sent, so the model uses its default thinking budget, and it thinks longer on ambiguous non-English items. | Stream shows a long silent gap, then a normal answer. `usage` shows many reasoning tokens. `reasoning_effort=low` finishes fast. | P2, P3 |
| H2 | The client cannot tell slow from dead. The call doesn't stream, so httpx's read timeout covers the whole generation. | Streaming the same request shows chunks arriving steadily but finishing after 120 s. | P1 |
| H3 | Output gets stuck in a repetition loop on non-Latin text and runs to the max output tokens. | Stream shows a reply that keeps growing and repeats itself. `finish_reason=length`. | P1 (keep the partial output) |
| H4 | The server is queueing requests for this model (capacity, preview model). | Slow time to first byte on *every* hub, enem included. The slowdown varies from run to run. | P1 on enem as a control, repeated |
| H5 | Some specific input makes the endpoint stall, for example a percent-encoded Hebrew URL. | Same hub, same result every time. Bisecting the items finds the line that triggers it. | P4 (only if H1–H4 are ruled out) |

## Probes

Every probe is a **paid live call** and needs your approval at the terminal, the same
way `judge_draft` asks for it. The budget is about 10 requests in total.

Tooling: one small probe script, kept in the scratchpad and not committed. It reuses
`hub_items`/`build_prompt` for one named hub and sends the request with
`"stream": true`. Per request it logs:

- the time to the first byte;
- the largest gap between chunks;
- total time;
- characters received;
- `finish_reason`;
- `usage`, including reasoning tokens if they are reported.

It logs progress per the script-logging rule and saves the raw stream to a file.

First, look up in the current Gemini OpenAI-compat docs (via Context7) which of these
the endpoint supports: `stream_options.include_usage`, `reasoning_effort` values
(including `none`) and `max_tokens`. Don't guess.

- **P1. Stream, default settings.** One request each for gaokao, horaeng and enem
  (control). Read time 600 s. Separates H2/H3/H4: are chunks arriving, is the output
  looping, is even enem slow?
- **P2. Same as P1 with `reasoning_effort=low`**, gaokao and horaeng only. If they come
  back fast, H1 holds.
- **P3. Repeat what P1/P2 found once**, later in the day. Separates a stable cause
  (H1/H3/H5) from a transient one (H4).
- **P4. Only if nothing above explains it:** bisect the gaokao items (25 → 12 → 6 …).
  That's about 4 more requests (H5).

Write the numbers for each probe into the table above, next to the 3 data points. No
conclusion goes in until a probe supports it.

## P1 results (2026-12-20, 00:13, gemini-4-hydrogen, streaming, default settings)

| Hub | Items | Result | Time until the answer | Body |
|---|---|---|---|---|
| gaokao.eol.cn | 25 | HTTP 503 | 213.4 s | "This model is currently experiencing high demand" (`UNAVAILABLE`) |
| horaeng.com | 60 | HTTP 503 | 59.9 s | same |
| enem (control) | 38 | HTTP 503 | 17.7 s | same |

Raw bodies: `probe-out/20261220T001320-*-raw.txt` in the scratchpad.

What this shows:

- **H4 (server capacity) is the live explanation for today.** All three requests failed
  with the same overload message, including enem, the one hub that answered in 5.6 s on
  12-16. The input is not what differs between hubs on this run.
- **The server holds a request before it refuses it:** 213 s, 60 s and 18 s. A 120 s
  read timeout would have cut the gaokao request off as a `ReadTimeout` before the 503
  arrived. That fits the two 12-16 timeouts, but it is only consistent with them: no log
  from 12-16 shows what the server would have said.
- **H1, H2, H3 and H5 are untested.** No request produced a single byte, so nothing
  says anything about thinking time, stalls mid-reply, repetition loops or bad input.
- **Billing:** nothing here says whether a 503 or an abandoned request is billed.
  Check the billing page before relying on retries.

Next: repeat P1 at another time of day (this is P3). If enem succeeds and gaokao or
horaeng still stalls or fails, the input matters and H1/H2/H3/H5 are back in play. If
all three succeed, read first byte, gaps and `finish_reason` as planned. If 503 persists,
repeat once with another `--model` to tell this model's capacity from our requests.

## P1b results (2026-12-20, 00:29, gemini-3.8-flash, streaming, default settings)

Same three requests with `--model gemini-3.8-flash` (the name the Gemini OpenAI-compat
docs use in their examples).

| Hub | Items | Result | Time until the answer |
|---|---|---|---|
| gaokao.eol.cn | 25 | HTTP 503 | 3.2 s |
| horaeng.com | 60 | HTTP 503 | 0.7 s |
| enem (control) | 38 | HTTP 503 | 1.5 s |

The body was identical to the first run's (diffed on gaokao): "This model is currently
experiencing high demand", `UNAVAILABLE`. Raw: `probe-out/20261220T002914-*`.

What this adds:

- **The overload is not specific to `gemini-4-hydrogen`.** Two models, 16 minutes apart,
  gave the same refusal for every hub. A 503 rather than a 404 also says the second
  model name exists for this key.
- **Still no input effect.** The control failed the same as the other two. Nothing
  here separates hubs from each other.
- **The server answered fast this time** (under 4 s) where it had held requests for 18
  to 213 s earlier. So how long a refusal takes varies from run to run. That makes "a
  120 s timeout hid a 503" plausible for 12-16, but it is still a guess.
- **Cannot tell yet whether this is Google-wide or tied to this key or project.** I did
  not check Google's status page, and have no evidence either way.
- H1, H2, H3 and H5 are still untested: no request produced a byte.

Next: do not keep probing during an overload; each retry only adds more refusals. Wait,
then rerun P1 on `gemini-4-hydrogen` at another time of day. If enem succeeds and
gaokao or horaeng still stall, the input matters.

## Possible fixes (pick one only after the probes. Each matches one hypothesis.)

- H1 → send `reasoning_effort=low` by default (it's already a flag), or `none` if the
  docs allow it.
- H2 → stream, and make the timeout a gap between chunks instead of the whole reply.
  Keep an overall deadline.
- H3 → set `max_tokens` to what 60 short JSON rows need. Treat `finish_reason=length`
  as a hub error, not as a parse failure.
- H4 → lower the retry to back off and try again. Consider a different Gemini model.
- H5 → split the hub's items into chunks of about 15. Report the item that triggers it.

Whichever fix we pick, decide whether a timeout should still be retried once we know
whether abandoned generations are billed.

## Done when

1. The cause is named, with probe numbers behind it, and noted in this file.
2. A test (`tests/crawler/test_recall_judge_draft.py`, `MockTransport`, no network)
   covers the fix, for example a stalled stream, `finish_reason=length`, or chunking.
3. A full approved run reports **32/32 hubs judged, 0 `ReadTimeout`**. The report and
   log go under `results/crawler/evals/`, with the slowest hub's time recorded.
4. The spend for the probes and the full run is written down here.
