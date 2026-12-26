# Contract: provenance fields in `labels.yaml`

`HitLabel` gains optional fields (data model: [../data-model.md](../data-model.md)). Each is written only when set, so the existing rows stay byte-identical (research R9, SC-003).

## Existing row (unchanged)

```yaml
- confirmed: true
  confirmed_at: '2026-12-14T15:39:16.215319Z'
  exam: common_test
  label: hub
  suggested: hub
  url: https://edu.chunichi.co.jp/pages/kyotsu2021
```

No `source`: provenance unknown (made by Claude in Chrome, with the owner deciding low-confidence items; which ones isn't recorded).

## Recorded by the judge

```yaml
- confirmed: true
  confirmed_at: '2027-01-05T10:00:00Z'
  exam: enem
  judge:
    carry_over: any
    confidence: {a: high, b: high}
    gate_run_id: judge-20270104T0900
    labels: {a: exam_file, b: exam_file}
    measured_on: {a: <gemini model>, b: <openai model>}
    models: {a: <gemini model>, b: <openai model>}
    reasons: {a: <reason>, b: <reason>}
    recorded_at: '2027-01-05T10:00:00Z'
    run_id: judge-20270105T0950
  label: exam_file
  source: judge
  suggested: irrelevant
  url: https://example.org/prova.pdf
```

## Decided or overturned by a person

```yaml
- confirmed: true
  confirmed_at: '2027-01-06T08:00:00Z'
  exam: enem
  label: hub
  overturned:            # present only when a judge label was replaced
    carry_over: any
    ...
  source: person
  suggested: irrelevant
  url: https://example.org/provas
```

## Invariants

- `source: judge` requires `judge` and `confirmed: true`. The record's `run_id` names the labelling run whose `verdicts.jsonl` holds the full verdicts; `reasons` lets the page show them without it.
- `overturned` requires `source: person`.
- `spot_check` appears only on rows in the spot-check sample. `unverified: true` appears only on `source: judge` rows; the recall evals leave those rows out.
- `prompted_by_judge` requires `source: person`. A later benchmark leaves the row out if its label differs from the label it had when the prompting benchmark ran.
- The judge never writes a row that already has `confirmed: true` (FR-003).
- Every write holds `dumps_lock` and re-blesses the manifest (as `answer_labels` does).
- The values above are illustrative: placeholders, not results.
