# Contract: review page endpoints

The existing `label_web.py` server, extended. Every rule of the existing page still holds:
- it binds 127.0.0.1 only;
- it refuses a `Host` other than its own loopback name and port;
- every write needs the per-run token in an `X-Label-Token` header, with a JSON body of at most 1 MB;
- all web text is inserted with `textContent`, under a strict Content-Security-Policy;
- it makes no request off the machine (FR-027).

## Views (tabs in `label.html`)

| View | Shows |
|---|---|
| Queue | unconfirmed items routed to review, plus judge rows marked `unverified`, grouped by exam: URL, title, method, why queued, and for each classifier its label, confidence and reason; a label picker per row |
| Recorded by judge | rows with `source: judge`: label, both models, confidences, reasons; an "overturn" picker per row |
| Spot-check | the judge-recorded rows in the random 10% sample not yet checked, with confirm and overturn buttons; the spot-check overturn rate and count; a banner when the stop rule is in force (FR-028) |
| Check reference | items where both classifiers agreed with high confidence against the reference label: reference label, both answers, keep and correct buttons (FR-029) |
| Report | the selected run's `report.json`: gate checks (pass/fail, intervals), agreement per confidence level, share routed to review, stability, page-read counts, items left out, labels fingerprint |

## Endpoints (added)

| Method, path | Body / reply | Effect |
|---|---|---|
| `GET /api/queue?exam=` | reply: list of queue rows (data model `CombinedVerdict` + both `Verdict`s + title) | read only |
| `GET /api/recorded?exam=` | reply: list of `source: judge` rows with their `JudgeRecord` | read only |
| `GET /api/report` | reply: the run's `report.json` | read only |
| `POST /api/decide` | `{"answers": [{"exam", "url", "label"}]}`, at most 500 | each row → `confirmed: true`, `source: person`; leaves the queue |
| `POST /api/overturn` | `{"exam", "url", "label"}` | only for `source: judge` rows: `judge` → `overturned`, `source: person`, new label |
| `GET /api/spot-check` | reply: unchecked sample rows, plus `{checked, overturned, rate, stopped}` | read only |
| `POST /api/spot-check` | `{"exam", "url", "label"}` (same label = confirm) | sets `spot_check`; on an overturn also does the overturn; then re-evaluates the stop rule and, if it fires, marks unreviewed judge rows `unverified` in the same locked write |
| `GET /api/check-reference` | reply: the run's `check_reference` items | read only |
| `POST /api/check-reference` | `{"exam", "url", "label"}` (same label = keep) | `source: person`, `prompted_by_judge: <run_id>`, label as given |

Errors: 400 for a malformed body or an unknown label value; 403 for a missing or wrong token; 404 for an unknown `(exam, url)`; 409 if the row changed since it was loaded (it was decided elsewhere). A failed request writes nothing: every answer is checked before the locked write, as in `answer_labels`.
