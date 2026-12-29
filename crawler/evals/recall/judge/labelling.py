"""``crawler eval judge label``: label the index items nobody has confirmed (spec 007).

Both classifiers judge every unconfirmed item. A label is recorded only when both are
sure and agree, and only when a passed benchmark allows it; the rest waits on the review
page, which reads this run's ``verdicts.jsonl``. When the benchmark, the carry-over
setting or the stop rule says no, the run still finishes: its answers are advice.

It is paid like ``benchmark``, and asks for approval at the terminal in the same way.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from collections import Counter
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from crawler.consent import Consent, load_consent
from crawler.contracts import normalise_url
from crawler.evals.recall.cli import (
    EXIT_ADVICE_ONLY,
    EXIT_FAILED,
    EXIT_OK,
    Precondition,
    UsageProblem,
    dumps_root,
)
from crawler.evals.recall.judge import JUDGE_RESULTS
from crawler.evals.recall.judge.classify import (
    PROVIDERS,
    Classifier,
    ClassifierName,
    RunStore,
    Unmetered,
    Verdict,
    instructions_fingerprint,
    make_batches,
    require_keys,
)
from crawler.evals.recall.judge.cli import (
    EXIT_INTERRUPTED,
    LABEL_RUN,
    Ask,
    OpenWeb,
    ask_input,
    check_label_resume,
    check_resume,
    classifier_lines,
    confirm,
    limit_lines,
    model_clients,
    open_web,
    preflight,
    read_pages,
    run_both,
    shared_settings,
)
from crawler.evals.recall.judge.combine import combine
from crawler.evals.recall.judge.console import BOTH, batch_options, with_pages
from crawler.evals.recall.judge.items import (
    DEFINITIONS_PATH,
    ItemKey,
    JudgedItem,
    LabelDefinitions,
    judged_items,
    load_definitions,
    require_confirmed_definitions,
)
from crawler.evals.recall.judge.pages import PAGES_DIR, PageCache, PageExcerpt
from crawler.evals.recall.judge.record import (
    Gate,
    Recorded,
    SpotRule,
    gate_refusals,
    record_verdicts,
    stop_refusals,
)
from crawler.evals.recall.judge.review import load_report_file, newest_passed, spot_rule
from crawler.evals.recall.progress import log, run_log
from crawler.evals.recall.recordings import (
    HitLabel,
    Pair,
    dumps_lock,
    load_tree,
)

SUMMARY = "labelling.json"  # not ``report.json``: that name marks a benchmark


@dataclass(frozen=True)
class Work:
    """What one run judges, and what it may do with the answers."""

    items: list[JudgedItem]
    no_row: int  # recorded items that have no label row yet
    definitions: LabelDefinitions
    gate: Gate
    rule: SpotRule
    refusals: list[str]  # known before anything is spent


def check_label_options(args: argparse.Namespace) -> None:
    if not (args.model_a and args.model_b):
        raise UsageProblem("--model-a and --model-b are required")
    if args.fetch_rate <= 0:
        raise UsageProblem("--fetch-rate must be above zero")
    if args.fetch_hosts < 1:
        raise UsageProblem("--fetch-hosts must be at least 1")
    check_label_resume(args)


def choose_items(
    items: list[JudgedItem], labels: list[HitLabel], exam: str | None
) -> tuple[list[JudgedItem], int]:
    """The items whose label nobody has confirmed, and how many have no row at all."""
    if exam is not None:
        known = {item.exam for item in items}
        if exam not in known:
            raise UsageProblem(f"--exam: {exam} is not one of {', '.join(known)}")
        items = [item for item in items if item.exam == exam]
    rows = {(label.exam, label.url): label for label in labels}
    waiting = [i for i in items if i.key in rows and not rows[i.key].confirmed]
    return waiting, sum(item.key not in rows for item in items)


def plan_lines(
    args: argparse.Namespace, work: Work, cache: PageCache, todo: list[JudgedItem]
) -> str:
    batches = make_batches(
        with_pages(todo, cache), work.definitions, **batch_options(args)
    )
    lines = ["Judge labelling plan", ""]
    lines.append(f"  items to label: {len(work.items)}, {len(todo)} still to send")
    if work.no_row:
        lines.append(
            f"  left out: {work.no_row} recorded items with no label row yet "
            "(`crawler eval dump` adds them)"
        )
    lines += classifier_lines(args)
    lines.append(
        f"  requests per classifier: about {len(batches)}, plus 1 test request each"
    )
    lines += limit_lines(args, cache.pending([item.url for item in work.items]))
    if work.refusals:
        lines.append("  recording: NOTHING, the answers will only be advice:")
        lines += [f"    - {why}" for why in work.refusals]
    else:
        gate = work.gate
        lines.append(
            f"  recording: labels both are sure of, allowed by {gate.run_id} "
            f"(measured on {gate.measured_on.a} and {gate.measured_on.b}, "
            f"carry-over {gate.carry_over})"
        )
    return "\n".join(lines)


def prepare(
    args: argparse.Namespace,
    root: Path,
    definitions_path: Path,
    results_root: Path,
) -> Work:
    report = load_report_file(args.gate)
    rec = load_tree(root)
    items, _ = judged_items(rec)
    definitions = load_definitions(definitions_path)
    require_confirmed_definitions(definitions)
    chosen, no_row = choose_items(items, rec.labels, args.exam)
    gate = Gate(
        report,
        args.carry_over,
        Pair[str](a=args.model_a, b=args.model_b),
        instructions_fingerprint(definitions),
    )
    rule = spot_rule(args)
    refusals = [
        *gate_refusals(gate),
        *stop_refusals(rec.labels, gate.run_id, newest_passed(results_root), rule),
    ]
    return Work(chosen, no_row, definitions, gate, rule, refusals)


def run_label(
    args: argparse.Namespace,
    env: Mapping[str, str],
    now: datetime,
    *,
    definitions_path: Path = DEFINITIONS_PATH,
    ask: Ask = ask_input,
    interactive: Callable[[], bool] = sys.stdin.isatty,
    classifiers: Mapping[ClassifierName, Classifier] | None = None,
    open_safe: OpenWeb = open_web,
    results_root: Path = JUDGE_RESULTS,
    pages_dir: Path = PAGES_DIR,
    consent: Consent | None = None,
) -> int:
    """The keyword arguments are test seams, not flags, as for ``run_benchmark``."""
    check_label_options(args)
    root = Path(args.dumps) if args.dumps else dumps_root(env)
    work = prepare(args, root, definitions_path, results_root)
    keys = require_keys(env)
    run_dir = _run_dir(args, results_root, now)
    store = RunStore(run_dir)
    if args.resume:
        check_resume(args, store, work.gate.instructions)
    done = {name: store.answered(name, 1) for name in BOTH}
    todo = [i for i in work.items if any(i.key not in done[name] for name in BOTH)]
    if not work.items:
        print(f"nothing to label: no unconfirmed item ({work.no_row} have no row yet)")
        return EXIT_OK
    print(plan_lines(args, work, PageCache(pages_dir, args.excerpt_chars), todo))
    if todo:
        confirm(ask, interactive, "Approve this spend? [y/N] ", "the labelling run")
    consent = consent if consent is not None else load_consent()
    with dumps_lock(run_dir, notify=[f"waiting for another process in {run_dir}…"]):
        store.write_plan(_plan(args, work, run_dir.name, now))
        try:
            with run_log(run_dir / "run.log"):
                problems = asyncio.run(
                    judge_items(
                        args,
                        work,
                        keys,
                        classifiers,
                        store,
                        lambda urls: read_pages(
                            urls, open_safe, consent, args, pages_dir
                        ),
                    )
                )
        except KeyboardInterrupt:
            print(
                f"interrupted: finished batches are saved in {run_dir} and nothing was "
                f"recorded; resume with --resume {run_dir}",
                file=sys.stderr,
            )
            return EXIT_INTERRUPTED
        verdicts = _verdicts(store, {item.key for item in work.items})
        recorded = record_verdicts(
            root,
            verdicts,
            gate=work.gate,
            run_id=run_dir.name,
            passed=newest_passed(results_root),
            rule=work.rule,
            now=now,
        )
        _summarise(run_dir, work, verdicts, recorded)
    if problems:
        print(
            f"incomplete: {'; '.join(problems)}. Resume with --resume {run_dir}",
            file=sys.stderr,
        )
        return EXIT_FAILED
    return EXIT_ADVICE_ONLY if recorded.refusals else EXIT_OK


def _run_dir(args: argparse.Namespace, results_root: Path, now: datetime) -> Path:
    if args.resume:
        given = Path(args.resume)
        if not given.is_dir():
            raise Precondition(f"--resume: {given} is not a run directory")
        return given.resolve()
    run_dir = results_root / f"{LABEL_RUN}{now:%Y%m%d-%H%M%S}"
    if run_dir.exists():
        raise Precondition(f"{run_dir} already exists: another run started this second")
    return run_dir


def _plan(
    args: argparse.Namespace, work: Work, run_id: str, now: datetime
) -> dict[str, object]:
    return {
        "run_id": run_id,
        "date": now.date().isoformat(),
        "models": {"a": args.model_a, "b": args.model_b},
        "items": len(work.items),
        "exam": args.exam,
        "gate_run_id": work.gate.run_id,
        "carry_over": args.carry_over,
        "settings": shared_settings(args),
        "instructions": work.gate.instructions,
        "key_variables": [PROVIDERS[name].key_env for name in BOTH],
    }


async def judge_items(
    args: argparse.Namespace,
    work: Work,
    keys: Mapping[ClassifierName, str],
    classifiers: Mapping[ClassifierName, Classifier] | None,
    store: RunStore,
    read: Callable[[list[str]], Awaitable[Mapping[str, PageExcerpt]]],
) -> list[str]:
    """Read the pages, then send what each classifier has not answered yet."""
    log.info("judge label: %d items", len(work.items))
    left = {
        name: [i for i in work.items if i.key not in store.answered(name, 1)]
        for name in BOTH
    }
    names = tuple(name for name in BOTH if left[name])
    if not names:
        return []
    async with model_clients(args, keys, classifiers, Unmetered()) as built:
        await preflight(built, store, names)
        pages = await read([item.url for item in work.items])
        batches = {
            name: make_batches(
                [
                    i.model_copy(update={"page": pages.get(normalise_url(i.url))})
                    for i in left[name]
                ],
                work.definitions,
                **batch_options(args),
            )
            for name in names
        }
        results = await run_both(built, batches, store, names)
    return [f"{name}: {run.stopped}" for name, run in results.items() if run.stopped]


def _verdicts(
    store: RunStore, wanted: set[ItemKey]
) -> dict[ItemKey, dict[ClassifierName, Verdict]]:
    found: dict[ItemKey, dict[ClassifierName, Verdict]] = {key: {} for key in wanted}
    for verdict in store.latest().values():
        if verdict.pass_no == 1 and verdict.key in wanted:
            found[verdict.key][verdict.classifier] = verdict
    return found


def _summarise(
    run_dir: Path,
    work: Work,
    verdicts: Mapping[ItemKey, Mapping[ClassifierName, Verdict]],
    recorded: Recorded,
) -> None:
    """Say, and keep in the run's folder, what was recorded and why the rest waits."""
    combined = [
        combine(pair.get("a"), pair.get("b"), exam=exam, url=url)
        for (exam, url), pair in sorted(verdicts.items())
    ]
    waiting = Counter(c.queued_because for c in combined if c.queued_because)
    agreed = sum(c.route == "record" for c in combined)
    summary = {
        "run_id": run_dir.name,
        "gate_run_id": work.gate.run_id,
        "items": len(work.items),
        "both_sure": agreed,
        "recorded": recorded.count,
        "queued": dict(sorted(waiting.items())),
        "refusals": recorded.refusals,
    }
    text = json.dumps(summary, indent=2, ensure_ascii=False)
    (run_dir / SUMMARY).write_text(text + "\n", encoding="utf-8")
    print(
        f"recorded {recorded.count} of {len(work.items)} items; both classifiers were "
        f"sure of {agreed}. The rest is in the queue of the Judge review page."
    )
    silent = sum(
        any(pair.get(name) is None or pair[name].label is None for name in BOTH)
        for pair in verdicts.values()
    )
    if silent:
        print(
            f"  {silent} items have no answer from one of them: --resume {run_dir} "
            "asks for those again"
        )
    for why in recorded.refusals:
        print(f"  nothing recorded: {why}")
