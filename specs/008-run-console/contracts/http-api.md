# Contract: console page and requests

Address: `http://127.0.0.1:8780/`. A port in use is an error, not a reason to pick another.

## Rules for every request

- `Host` must be `127.0.0.1:<port>` or `localhost:<port>`; otherwise 403.
- `POST` needs the header `X-Console-Token` (otherwise 403), `Content-Type: application/json` (415) and a body of at most 64 KB (413). A refused request changes nothing and starts nothing.
- Answers are JSON, except the page and logs. Errors are `{"error": "<masked text>"}`, never a stack trace.
- Headers: `Cache-Control: no-store`, `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`; the page adds a strict content security policy with a nonce. Every answer also sends `Content-Security-Policy: frame-ancestors 'none'` (merged into the page's policy) and `X-Frame-Options: DENY`.

## Reading

| Request | Returns |
|---|---|
| `GET /` | The page, with the token for this start |
| `GET /api/state` | Active run, queue in order, `paused` with its reason, any orphaned stage, last history error |
| `GET /api/options` | Exams (or why the catalog cannot be read), and for agent runs the configurations, the last one used and the default allowance |
| `GET /api/judge` | The models each judge can be, those of the last judge run, and the default allowance |
| `GET /api/runs?before=ID` | 50 runs, newest first |
| `GET /api/runs/ID` | The run with steps, attempts, approvals, progress, seconds since last output, and which actions are allowed. An agent run also has `trace` (`url` or `note`) and, when its files were not copied, `upload` with the command that copies them |
| `GET /api/attempts/ID/log?from=OFFSET` | Up to 256 KB of whole lines, and the next offset. Without `from`: the latest part |
| `GET /api/attempts/ID/log/full` | The whole log as `text/plain` |
| `GET /review`, `GET /api/review` | The Judge review page and its state, defined in [spec 007](../../007-llm-judge-search-recall/contracts/review-page.md) |
| `GET /reports/ID` | The run's own report, if any: only the fixed report file in that run's folder (agent: `report.html`; judges: `report.md`, sent as plain text), with a policy that blocks scripts and all outside requests |

## Changing

| Request | Body | Result |
|---|---|---|
| `POST /api/review` | A save ([spec 007](../../007-llm-judge-search-recall/contracts/review-page.md)) | The new state; 409 if the labels changed; 502 if the crawler's command failed |
| `POST /api/plan` | `kind`, `options`, or `resume_run_id` | The plan of a paid run. Saves nothing |
| `POST /api/runs` | `request_id`, `kind`, `exams` or `options`; paid: `allowance_usd`, `fingerprint`, `expected_usd`, `approve` | 201 with the run; 200 with the first run if `request_id` was used before; 422 unknown exam or invalid value; 409 with the plan if approval is needed or the plan changed |
| `POST /api/runs/ID/cancel` | | Cancels an active run, or removes a waiting one |
| `POST /api/runs/ID/resume` | judges: `allowance_usd`, `fingerprint`, `expected_usd`, `approve`; nothing when only the copy is left | 202, or 409 with the reason or the plan |
| `POST /api/runs/ID/again` | `request_id` | 201 with a linked fetch-only run for the exams whose `fetch` had errors |
| `POST /api/queue/continue` | | Starts a paused queue; 409 while an orphaned stage is alive |
| `POST /api/orphan/stop` | | Stops the orphaned stage |

## Approval rule

The server makes a fresh plan itself and never trusts a cost sent by the page.

| Expected cost | `approve` | Result |
|---|---|---|
| unknown | any | 409; a price must be added first |
| any | any, but the models, prices, limits or settings changed, or the cost is higher than the `expected_usd` shown | 409 with the new plan; nothing saved |
| below the allowance | any, and the plan is the one shown | Approved up to the allowance |
| equal or above | false | 409 with the plan; nothing saved |
| equal or above | true, fingerprint matches, fresh cost not above the `expected_usd` shown | Approved up to the fresh expected cost |
