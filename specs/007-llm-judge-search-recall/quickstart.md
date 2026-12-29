# Quickstart: validating the judge

How to check, end to end, that the feature works. Commands, flags and exit codes are in [contracts/cli.md](contracts/cli.md). Run everything from the `feat/crawler-search-recall` worktree with the `crawler` extra installed.

## 1. Offline checks (free, no keys, no network)

```bash
uv run pytest tests/crawler -q
```

Expected: all pass with no network. These cases matter most:
- `test_judge_benchmark.py`: the gate on hand-computed tables (a classifier that beats the rule by less than its CI reports "not distinguishable from noise"; an injected large difference passes); Holm across the four contrasts (a CI that excludes zero with a Holm-adjusted p above 0.05 fails); a Wilson interval on every rate; Wilson bounds for recall and the high-confidence target.
- `test_judge_combine.py`: every combine case of FR-024.
- `test_judge_classify.py`: answers matched by id (shuffled, missing, duplicate, extra ids); size-cap packing; backoff and stop after three overloaded batches (moved from the draft judge).
- `test_judge_record.py`: a failed gate or a disallowed carry-over records nothing; `labels.yaml` byte-identical before the gate; provenance written after it.
- `test_judge_record.py`, `test_judge_review.py` and `tests/console/test_console_judge.py`: decide and overturn write `source: person` and keep the judge's record; a missing token is refused; 30 spot-checks with 2 overturns fire the stop, marking unreviewed judge rows `unverified` (SC-011); check-reference decisions set `prompted_by_judge`.
- `test_judge_record.py` also covers: the stop rule refusing a labelling run; the eval label filter dropping `unverified` rows; worked-example and judge-prompted items left out of scoring, with a changed labels fingerprint (SC-012, SC-013).

```bash
uv run ruff check <changed files> && uv run ruff format --check <changed files>
uv run ty check
```

## 2. Settings note (no spend)

Open `specs/007-llm-judge-search-recall/judge-settings-note.md` and check that it:
- carries one of the two labels;
- cites every source;
- lists what it couldn't test;
- sets the read timeout, retry steps and batch cap, with evidence for each.

No Gemini request appears in any log for it.

## 3. Page cache (free: fetches public pages, no model calls)

```bash
uv run crawler eval judge benchmark --model-a X --model-b Y --pages-only
```

Expected:
- it logs progress per page and ends with read and not-read counts by reason;
- a second run fetches nothing new;
- nothing is sent to a model, so there is no spend approval; it prints its own plan (hosts, page requests) and asks to proceed, because it contacts third-party sites.

## 4. Live benchmark (paid: the owner runs it at a terminal)

Needs `GEMINI_API_KEY` and `OPENAI_API_KEY` in the environment, and a person to approve.

```bash
uv run crawler eval judge benchmark --model-a <gemini model> --model-b <openai model>
```

Expected:
- the plan (models, requests per provider, limits) and the approval prompt;
- exit 7 with zero requests if the label definitions are not yet confirmed by the owner (T031);
- after approval, `results/crawler/evals/judge/<run_id>/` holds `report.json`, `report.md`, `verdicts.jsonl`, `run.log` and `plan.json`;
- every item is counted as agree, disagree or no verdict;
- each gate check shows its interval and a pass or fail;
- `labels.yaml` is unchanged (`git diff --stat crawler/evals/dumps/labels.yaml` is empty).

If it stops on overload (exit 1), rerun with `--resume <run_dir>`: only the missing batches are sent.

Without a terminal (for example piped input): exit 3, and nothing is sent.

## 5. Review page (free)

```bash
uv run --extra pipeline --extra crawler python -m orchestration.console   # then open http://127.0.0.1:8780/review
```

Expected:
- the Queue, Check reference, Spot-check, Recorded and Report tabs;
- the recordings must be here (`pipeline data pull`), and the judge's runs in `results/crawler/evals/judge/`;
- deciding a queued row records `source: person`;
- the page loads nothing from outside 127.0.0.1 (check the browser's network panel).

## 6. Recording labels (paid; only after a passing report)

```bash
uv run crawler eval judge label --gate results/crawler/evals/judge/<run_id>/report.json --model-a <m> --model-b <m>
```

Expected:
- with a failing report: exit 9, with the failing checks named and nothing recorded;
- with a passing report: new rows with `source: judge` and a `judge` record naming both models and `measured_on`, while existing rows are untouched;
- every other item appears in the Queue tab.
