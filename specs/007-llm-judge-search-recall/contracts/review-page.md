# Contract: the Judge review page

A page of the run console (spec 008), at `http://127.0.0.1:8780/review`. Every rule of
[the console's contract](../../008-run-console/contracts/http-api.md) holds: loopback only, the
`Host` check, the `X-Console-Token` header and JSON on every change, a 64 KB body limit, a content
security policy with a nonce, and web text inserted with `textContent` only. The console makes no
request off the machine (FR-027) and does not import `crawler/`: it runs
[`crawler eval judge review`](cli.md).

## Requests

| Request | Body | Answer |
|---|---|---|
| `GET /review` | | the page |
| `GET /api/review` | | the state below |
| `POST /api/review` | a save, below | the new state |

| Status | When |
|---|---|
| 403, 413, 415, 400 | the console's own refusals |
| 422 | not a save the console understands; the command is not started |
| 409 | the crawler refused and wrote nothing: the labels changed since they were loaded, an item is not in that view, or the recordings or labels are missing or damaged |
| 502 | the command failed or took longer than 2 minutes |

## A save

```json
{"view": "queue", "labels_version": "<sha256>", "run_id": null, "answers": [{"exam": "enem", "url": "https://...", "label": "hub"}]}
```

`run_id` is the benchmark shown, for `check_reference` only, and null otherwise; a newer benchmark on disk is a 409. 1 to 100 answers. All are checked before anything is written; one bad answer writes nothing.

| `view` | Accepts | Effect |
|---|---|---|
| `queue` | unconfirmed items, and labels marked `unverified` | `confirmed: true`, `source: person`. For an unverified label, a different label keeps the judge's record in `overturned`; the same label drops the flag and the record |
| `recorded` | `source: judge` labels, with a different label | `judge` → `overturned`, `source: person`. If it was spot-checked as confirmed, it becomes a spot-check that was overturned |
| `spot_check` | sampled `source: judge` labels not yet checked | same label: `spot_check: confirmed`. Different: overturned as above, `spot_check: overturned` |
| `check_reference` | the report's `check_reference` items no person has decided after a judge prompt, for this report or an earlier one | `source: person`, `prompted_by_judge: <run_id>`, the label as given |

After any save the stop rule is evaluated in the same locked write. While it is in force, every
judge label no person has reviewed is marked `unverified`.

## The state

| Field | Content |
|---|---|
| `labels_version` | sha256 of `labels.yaml`; a save must send it back |
| `queue` | rows; `because` is `disagree`, `low_confidence`, `missing_verdict`, `not_recorded` or `unverified` |
| `unjudged` | how many unconfirmed items have no verdict, so are not in the queue |
| `recorded` | rows with `source: judge` that still count, with `spot_check` |
| `spot_check` | `rows`, `overturned` (a rate with its Wilson interval over the checked labels), `needed`, `limit`, `stopped`, `elsewhere` (overturns outside the spot-check, not counted) |
| `check_reference` | `run_id`, `rows` (without items whose label changed since that benchmark), `decided` |
| `report` | the newest `report.json` without its request list and disagreement list, or null |
| `rules_changed` | true when the label rules are not those that report was made under, or it does not say |

A row is `exam`, `url`, `title`, `method` (empty when the recordings no longer hold the address), `label` (as it stands now), `because`, `spot_check` and
`verdicts`: for `a` and `b`, the `model`, `label`, `confidence` and `reason`, or null.
