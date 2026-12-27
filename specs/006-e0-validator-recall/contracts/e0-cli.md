# Contract: E0 commands

## `crawler eval e0` (existing; one new flag)

```text
crawler eval e0 [--assume-classifier | --online] [--misses] [--exam EXAM]
                [--save PATH] [--concurrency N] [--diagnose]
```

| Flag | Status | Behaviour |
|---|---|---|
| `--assume-classifier` | existing | Diagnostic mode. Never written to a baseline (T051). |
| `--misses` | existing | Lists every miss with its reason, items and choice counts. |
| `--save PATH` | **new** | Writes an [E0RunRecord](e0-run-record.md) as JSON to PATH. Refuses a PATH inside a git-tracked directory unless that directory is gitignored. |
| `--concurrency N` | **new** (P1) | Judges up to N files at once. Default: CPU count, capped at 8. `1` is sequential. Output is identical for any N. |
| `--diagnose` | **new** (FR-009) | For each miss, prints language, pages read, instruction hits, line-start marker classes (counts only), active marker names and size against the cap. Never prints text. |

The printed table shows a Wilson 95% CI next to every recall, and adds these lines:
- `index_false_pass_rate` (redefined) and `index_harvest_miss_rate`;
- `deterministic_false_pass`;
- `classifier_calls`;
- `wall_time_s`;
- a `GOLD SUSPECT` line for each M2 suspect.

Exit codes are unchanged: 0 ok, 2 usage, 3 precondition (no blob store, no ledger env).

## `crawler eval e0-delta` (new)

```text
crawler eval e0-delta BEFORE.json AFTER.json --kind {validator,safety,performance,measurement}
                      [--pair-unit {paper,harvest_link,key_located}]
                      [--sequence PLACE --sequence-log PATH]
```

It prints, in this order:

1. A header line: `kind`, both git SHAs, `gold_version` match, `e0_code_version` match.
2. The per exam × role table: files, matched before → after with Wilson 95% CIs, and
   miss reasons before → after.
3. Units gained and lost for the pair unit, as counts plus redacted URLs. Each lost unit
   is printed with its after-reason. Then `loss_share`, and the distinct editions and
   exams behind the gains and the losses.
4. McNemar: b, c, p (two-sided exact), and the pair unit. When b + c = 0, `p = 1.0 (no
   discordant pairs)`.
5. The change in recall with its paired 95% CI, and the noise verdict: `credited`,
   `not distinguishable from noise`, or `CI excludes 0, test not significant: not
   credited`.
6. For `--kind validator`: the sequence place and whether the sequence is still open.
7. The precision guard before → after; key and index false-pass before → after.
8. Reason shifts (same verdict, new reason), as a count plus a list.
9. Wall time before → after.
10. `GATE: PASS` or `GATE: FAIL`, with each failed condition.

`--kind validator` requires `--sequence` and `--sequence-log`. A validator delta with
`mcnemar_p ≥ 0.05` writes "closed at PLACE" to the log.
`--kind safety` prints "safety fix, not credited".

This block is what each commit message carries (FR-015).

**Exit codes**

| Code | Meaning |
|---|---|
| 0 | gate passed |
| 1 | gate failed |
| 2 | usage error |
| 4 | comparison void: gold versions differ, or E0 code differs for a validator or performance delta |

**Determinism**: the same two inputs always print the same output. There are no
timestamps in the body.
