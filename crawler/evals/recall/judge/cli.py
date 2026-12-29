"""``crawler eval judge benchmark``: score both classifiers against the reference.

The command spends money and contacts third-party sites, so it is built around not
doing either by accident:

* it prints its plan (models, hosts, requests, limits, key variable *names*) and asks a
  person at the terminal; with no terminal it refuses and nothing is sent;
* keys and the confirmed label definitions are checked before anything is requested;
* every finished batch is saved before the next request, so ``--resume`` sends only
  what is missing, and an interrupt loses nothing that was paid for;
* it never writes ``labels.yaml`` or ``expected.yaml``: the benchmark only measures.

The run console approves a run on its page instead: it reads the plan with
``--plan-json`` and passes the approved amount, which the run never spends more than
(``console.py``, ``budget.py``). ``--trial`` sends 30 items, to test the set-up.

``--pages-only`` reads and caches the pages without calling a model. It contacts
third-party sites, so it also prints its plan and asks to proceed.
"""

from __future__ import annotations

import argparse
import asyncio
import dataclasses
import json
import signal
import sys
from collections.abc import AsyncGenerator, Callable, Mapping
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Literal

import httpx

from crawler.consent import Consent, load_consent
from crawler.contracts import domain_of, normalise_url
from crawler.evals.recall.cli import (
    EXIT_FAILED,
    EXIT_LIMIT,
    EXIT_OK,
    NotApproved,
    Precondition,
    UsageProblem,
    dumps_root,
)
from crawler.evals.recall.judge import JUDGE_RESULTS
from crawler.evals.recall.judge.benchmark import (
    BenchmarkReport,
    score,
    select_stability,
    stability_per_label,
    write_report,
)
from crawler.evals.recall.judge.budget import (
    MAX_OUTPUT_TOKENS,
    MICRO,
    Budget,
    BudgetReached,
    load_prices,
    priced_models,
    spent_so_far,
)
from crawler.evals.recall.judge.classify import (
    CONNECT_TIMEOUT_S,
    PROVIDERS,
    Batch,
    Classifier,
    ClassifierName,
    ClassifierRun,
    HttpClassifier,
    Meter,
    RunStore,
    Unmetered,
    instructions_fingerprint,
    make_batches,
    probe_model,
    refusal,
    require_keys,
    run_classifier,
)
from crawler.evals.recall.judge.console import (
    TRIAL_NOTE,
    approved_budget,
    batch_options,
    check_flags,
    console_plan,
    result_line,
    trial_of,
    with_pages,
)
from crawler.evals.recall.judge.items import (
    DEFINITIONS_PATH,
    LABEL_VALUES,
    ItemKey,
    JudgedItem,
    LabelDefinitions,
    PageExcerpt,
    Scored,
    ScoredSet,
    build_scored_set,
    judged_items,
    load_definitions,
    require_confirmed_definitions,
)
from crawler.evals.recall.judge.pages import (
    PAGES_DIR,
    HostPacer,
    PageCache,
    PageReader,
    make_terms_check,
    reason_counts,
)
from crawler.evals.recall.judge.review import prompted_before, run_review
from crawler.evals.recall.progress import log, run_log
from crawler.evals.recall.recordings import dumps_lock, load_tree
from crawler.guard import load_safety
from crawler.netsafe import SafeClient, SystemResolver
from crawler.probe import RobotsCache

EXIT_INTERRUPTED = 130
LABEL_RUN = "judge-label_"  # how a labelling run's folder is named
YES = frozenset({"y", "yes"})

Ask = Callable[[str], str]
OpenWeb = Callable[[], AbstractAsyncContextManager[SafeClient]]


@asynccontextmanager
async def open_web() -> AsyncGenerator[SafeClient]:
    """A client for third-party pages: public addresses only; redirects are ours."""
    async with httpx.AsyncClient(follow_redirects=False) as client:
        yield SafeClient(client, SystemResolver())


def ask_input(prompt: str) -> str:
    """The person's answer; no terminal means no approval."""
    try:
        return input(prompt)
    except EOFError:
        return ""


def check_options(args: argparse.Namespace) -> None:
    if args.fetch_rate <= 0:
        raise UsageProblem("--fetch-rate must be above zero")
    if args.fetch_hosts < 1:
        raise UsageProblem("--fetch-hosts must be at least 1")
    if args.stability_items < 0:
        raise UsageProblem("--stability-items cannot be negative")
    if args.stability_items % len(LABEL_VALUES):
        raise UsageProblem(
            f"--stability-items must be a multiple of {len(LABEL_VALUES)}: the same "
            "number is re-run for each label"
        )
    for name in ("high_target", "recall_floor"):
        if not 0 < getattr(args, name) <= 1:
            raise UsageProblem(
                f"--{name.replace('_', '-')} must be above 0 and at most 1"
            )
    if not args.pages_only and not (args.model_a and args.model_b):
        raise UsageProblem("--model-a and --model-b are required")
    check_label_resume(args)
    if args.trial and args.pages_only:
        raise UsageProblem("--trial and --pages-only cannot be combined")
    if args.resume and Path(args.resume).name.startswith("trial_") != args.trial:
        raise UsageProblem("--resume: a test run and a benchmark cannot be mixed")
    check_flags(args)


def check_label_resume(args: argparse.Namespace) -> None:
    """A labelling run and a benchmark judge different items: never mix them."""
    labelling = args.judge_command == "label"
    if args.resume and Path(args.resume).name.startswith(LABEL_RUN) != labelling:
        raise UsageProblem("--resume: a labelling run and a benchmark cannot be mixed")


# --- the plan -------------------------------------------------------------------------


def estimate_requests(
    items: list[JudgedItem],
    definitions: LabelDefinitions,
    cache: PageCache,
    args: argparse.Namespace,
    rows: list[Scored],
) -> tuple[int, int]:
    """About how many requests each classifier makes: (pass 1, stability pass).

    Estimated before any page is read, so every page not yet cached is taken as a
    full-size Latin page. A page in another script counts for more, so the real number
    can be a little higher.
    """
    options = batch_options(args)
    first = len(make_batches(with_pages(items, cache), definitions, **options))
    chosen = set(select_stability(rows, stability_per_label(args.stability_items)))
    picked = [i for i in items if i.key in chosen]
    second = len(
        make_batches(with_pages(picked, cache), definitions, pass_no=2, **options)
    )
    return first, second


def plan_text(
    args: argparse.Namespace,
    scored: ScoredSet,
    requests: tuple[int, int],
    pending: list[str],
) -> str:
    lines = ["Judge test run plan" if args.trial else "Judge benchmark plan", ""]
    lines.append(
        f"  items scored: {len(scored.rows)} "
        f"(left out: {sum(scored.left_out.values())}, no longer recorded: "
        f"{scored.unrecorded})"
    )
    lines += classifier_lines(args)
    lines.append(
        f"  requests per classifier: about {requests[0]} for the benchmark and "
        f"{requests[1]} for the stability re-run of {args.stability_items} items, "
        "plus 1 test request each"
    )
    lines += limit_lines(args, pending)
    return "\n".join(lines)


def classifier_lines(args: argparse.Namespace) -> list[str]:
    lines = []
    for name, model in (("a", args.model_a), ("b", args.model_b)):
        provider = PROVIDERS[name]  # type: ignore[index]
        temp = getattr(args, f"temperature_{name}")
        tier = ""
        if name == "a" and args.service_tier_a:
            tier = f", {args.service_tier_a} tier (costs more than standard)"
        lines.append(
            f"  classifier {name}: {model} at {provider.host}, key {provider.key_env}, "
            f"temperature {'not sent' if temp is None else temp}{tier}"
        )
    return lines


def limit_lines(args: argparse.Namespace, pending: list[str]) -> list[str]:
    hosts = {domain_of(u) for u in pending}
    return [
        f"  limits: at most {args.batch_items} items and about {args.batch_tokens} "
        f"tokens per request, {args.excerpt_chars} characters of page text, "
        f"read timeout {args.timeout:g}s",
        f"  pages first: {len(pending)} page requests to {len(hosts)} hosts "
        f"(robots.txt and terms are respected; {args.fetch_rate:g} request per second "
        f"per host, {args.fetch_hosts} hosts at once)",
    ]


def confirm(ask: Ask, interactive: Callable[[], bool], prompt: str, what: str) -> None:
    if not interactive():
        raise NotApproved(f"{what} needs a person at the terminal to approve it")
    if ask(prompt).strip().lower() not in YES:
        raise NotApproved(f"{what} was not approved")


# --- running --------------------------------------------------------------------------


def shared_settings(args: argparse.Namespace) -> dict[str, str | int | float | None]:
    """What every paid judge run is set up with, and what a resume must keep."""
    return {
        "excerpt_chars": args.excerpt_chars,
        "batch_tokens": args.batch_tokens,
        "batch_items": args.batch_items,
        "temperature_a": "not sent"
        if args.temperature_a is None
        else args.temperature_a,
        "temperature_b": "not sent"
        if args.temperature_b is None
        else args.temperature_b,
        "service_tier_a": args.service_tier_a or "standard",
        "read_timeout_s": args.timeout,
        "fetch_rate_per_s": args.fetch_rate,
        "fetch_hosts": args.fetch_hosts,
        "max_output_tokens": MAX_OUTPUT_TOKENS,
    }


def settings_of(args: argparse.Namespace) -> dict[str, str | int | float | None]:
    return {
        **shared_settings(args),
        "stability_items": args.stability_items,
        "high_target": args.high_target,
        "recall_floor": args.recall_floor,
        **({"test_run": "yes"} if args.trial else {}),
    }


def check_resume(args: argparse.Namespace, store: RunStore, instructions: str) -> None:
    """Refuse ``--resume`` if it would mix two set-ups in one report.

    A model and its temperature are fixed once that classifier has answers, so a model
    that never answered can be swapped. The excerpt size and the instructions are what
    both of them read, so any answer fixes those too.
    """
    answered = sorted({v.classifier for v in store.load_verdicts() if v.label})
    if not answered:
        return  # nothing to mix
    fixed = [
        *(f"model_{n}" for n in answered),
        *(f"temperature_{n}" for n in answered),
        "excerpt_chars",
    ]
    try:
        saved = json.loads(store.plan_path.read_text(encoding="utf-8"))
        kept = dict(saved["settings"])
        kept |= {f"model_{n}": model for n, model in saved["models"].items()}
        before = {name: kept[name] for name in fixed}
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        raise Precondition(
            f"--resume: {store.plan_path} is missing or unreadable, so the run's "
            "settings cannot be checked. Nothing was sent."
        ) from error
    if saved.get("instructions") != instructions:
        raise Precondition(
            "--resume: the label definitions (definitions.yaml) are not the ones this "
            "run's answers were given under. Start a new run. Nothing was sent."
        )
    now = shared_settings(args) | {"model_a": args.model_a, "model_b": args.model_b}
    changed = [
        f"--{name.replace('_', '-')} was {before[name]}, now {now[name]}"
        for name in fixed
        if before[name] != now[name]
    ]
    if changed:
        raise Precondition(
            f"--resume: {'; '.join(changed)}. A run keeps these once it has answers: "
            "use the same options, or start a new run. Nothing was sent."
        )


def settings_used(
    args: argparse.Namespace, classifiers: Mapping[ClassifierName, Classifier]
) -> dict[str, str | int | float | None]:
    """The settings as sent: a temperature a model refused is reported as not sent."""
    settings = settings_of(args)
    for name, classifier in classifiers.items():
        if "temperature" in getattr(classifier, "dropped", ()):
            settings[f"temperature_{name}"] = "not sent (the model refused it)"
    return settings


def reader_for(
    safe: SafeClient, consent: Consent, args: argparse.Namespace, directory: Path
) -> PageReader:
    robots = RobotsCache(load_safety())
    return PageReader(
        safe,
        robots,
        make_terms_check(safe, robots, consent),
        consent,
        directory=directory,
        excerpt_chars=args.excerpt_chars,
        pacer=HostPacer(args.fetch_rate),
    )


async def read_pages(
    urls: list[str],
    open_safe: OpenWeb,
    consent: Consent,
    args: argparse.Namespace,
    directory: Path,
) -> dict[str, PageExcerpt]:
    # One reader at a time: each keeps its own pace, so two would double a host's rate.
    with dumps_lock(directory, notify=["waiting for another run to read its pages…"]):
        async with open_safe() as safe:
            reader = reader_for(safe, consent, args, directory)
            return await reader.fetch_all(urls, hosts=args.fetch_hosts)


def pages_only(
    args: argparse.Namespace,
    scored: ScoredSet,
    cache: PageCache,
    *,
    ask: Ask,
    interactive: Callable[[], bool],
    open_safe: OpenWeb,
    consent: Consent,
    run_dir: Path,
) -> int:
    urls = [r.item.url for r in scored.rows]
    pending = cache.pending(urls)
    hosts = {domain_of(u) for u in pending}
    print(
        f"Page cache: {len(pending)} page requests to {len(hosts)} hosts "
        f"({len(set(map(normalise_url, urls))) - len(pending)} pages already cached). "
        f"{args.fetch_rate:g} request per second per host, {args.fetch_hosts} hosts at "
        "once, robots.txt and each site's terms respected. Nothing is sent to a model."
    )
    if pending:
        confirm(
            ask,
            interactive,
            f"Proceed with {len(pending)} page requests to {len(hosts)} hosts? [y/N] ",
            "fetching pages",
        )
    with run_log(run_dir / "run.log"):
        pages = asyncio.run(read_pages(urls, open_safe, consent, args, cache.directory))
    counts = reason_counts(pages.values())
    print(
        "Pages: "
        + ", ".join(f"{name} {n}" for name, n in sorted(counts.items()))
        + f" ({len(pages)} URLs)"
    )
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "pages-summary.json").write_text(
        json.dumps(dict(sorted(counts.items())), indent=2) + "\n", encoding="utf-8"
    )
    return EXIT_OK


def build_classifiers(
    keys: Mapping[ClassifierName, str],
    args: argparse.Namespace,
    client: httpx.AsyncClient,
    meter: Meter | None = None,
) -> dict[ClassifierName, Classifier]:
    meter = meter or Unmetered()
    return {
        "a": HttpClassifier(
            "a",
            args.model_a,
            keys["a"],
            client,
            PROVIDERS["a"],
            args.temperature_a,
            service_tier=args.service_tier_a,
            meter=meter,
        ),
        "b": HttpClassifier(
            "b",
            args.model_b,
            keys["b"],
            client,
            PROVIDERS["b"],
            args.temperature_b,
            meter=meter,
        ),
    }


async def run_both(
    classifiers: Mapping[ClassifierName, Classifier],
    batches: Mapping[ClassifierName, list[Batch]],
    store: RunStore,
    names: tuple[ClassifierName, ...] = ("a", "b"),
) -> dict[ClassifierName, ClassifierRun]:
    """Each classifier works through its own batches one at a time; the two run at once,
    so one provider's overload never holds the other back."""
    results = await asyncio.gather(
        *(run_classifier(classifiers[n], batches[n], store) for n in names)
    )
    return dict(zip(names, results, strict=True))


def unfinished(
    args: argparse.Namespace, scored: ScoredSet, store: RunStore
) -> tuple[ClassifierName, ...]:
    """The classifiers with something left to send: all of them unless resuming."""
    keys = {r.item.key for r in scored.rows}
    again: set[ItemKey] = set()
    if args.stability_items:
        per_label = stability_per_label(args.stability_items)
        again = set(select_stability(scored.rows, per_label))
    names: tuple[ClassifierName, ...] = ("a", "b")
    return tuple(
        n for n in names if keys - store.answered(n, 1) or again - store.answered(n, 2)
    )


async def preflight(
    classifiers: Mapping[ClassifierName, Classifier],
    store: RunStore,
    names: tuple[ClassifierName, ...],
) -> None:
    """One test request each, before minutes are spent reading pages.

    A refusal that every later request would repeat (account, key, model or setting)
    ends the run here. A busy or slow model does not: it may be back by the time the
    pages are read.
    """
    failures = await asyncio.gather(
        *(probe_model(classifiers[n], store) for n in names)
    )
    refused: list[str] = []
    for name, failure in zip(names, failures, strict=True):
        if failure is None:
            continue
        said = refusal(classifiers[name], failure)
        if said is not None:
            refused.append(said + (", then run again" if failure.billing else ""))
        else:
            log.warning(
                "judge %s: the test request failed (%s); going on, the model may be "
                "back once the pages are read",
                name, failure,
            )  # fmt: skip
    if refused:
        raise Precondition(
            "; ".join(refused) + ". No page was read and no item was sent."
        )


@asynccontextmanager
async def model_clients(
    args: argparse.Namespace,
    keys: Mapping[ClassifierName, str],
    classifiers: Mapping[ClassifierName, Classifier] | None,
    meter: Meter,
) -> AsyncGenerator[Mapping[ClassifierName, Classifier]]:
    """The given classifiers, or the two HTTP ones over one client."""
    if classifiers is not None:
        yield classifiers
        return
    timeout = httpx.Timeout(args.timeout, connect=CONNECT_TIMEOUT_S)
    async with httpx.AsyncClient(timeout=timeout) as client:
        yield build_classifiers(keys, args, client, meter)


async def execute(
    args: argparse.Namespace,
    scored: ScoredSet,
    definitions: LabelDefinitions,
    classifiers: Mapping[ClassifierName, Classifier],
    store: RunStore,
    pages: Mapping[str, PageExcerpt],
    run_id: str,
    date: str,
) -> tuple[BenchmarkReport, list[str]]:
    """Pages are already read. Runs pass 1 and the stability pass, then scores."""
    rows = [
        dataclasses.replace(
            r,
            item=r.item.model_copy(
                update={"page": pages.get(normalise_url(r.item.url))}
            ),
        )
        for r in scored.rows
    ]
    items = [r.item for r in rows]
    options = batch_options(args)
    names: tuple[ClassifierName, ...] = ("a", "b")
    problems: list[str] = [TRIAL_NOTE] if args.trial else []

    def batches_for(
        pool: list[JudgedItem], pass_no: Literal[1, 2]
    ) -> dict[ClassifierName, list[Batch]]:
        out: dict[ClassifierName, list[Batch]] = {}
        for name in names:
            done = store.answered(name, pass_no)
            todo = [i for i in pool if i.key not in done]
            if len(todo) < len(pool):
                log.info(
                    "judge %s pass %d: %d of %d items already answered, resuming",
                    name, pass_no, len(pool) - len(todo), len(pool),
                )  # fmt: skip
            out[name] = make_batches(todo, definitions, pass_no=pass_no, **options)
        return out

    first = await run_both(classifiers, batches_for(items, 1), store)
    problems += [f"{n}: {r.stopped}" for n, r in first.items() if r.stopped]
    chosen: set[ItemKey] = set()
    if args.stability_items:
        chosen = set(select_stability(rows, stability_per_label(args.stability_items)))
        again = [i for i in items if i.key in chosen]
        steady = tuple(n for n in names if first[n].stopped is None)
        for name in set(names) - set(steady):
            log.warning(
                "judge %s: no stability pass, its first pass stopped early", name
            )
        if steady:
            second = await run_both(classifiers, batches_for(again, 2), store, steady)
            problems += [
                f"{n} (re-run): {r.stopped}" for n, r in second.items() if r.stopped
            ]
    report = score(
        dataclasses.replace(scored, rows=rows),
        store.load_verdicts(),
        store.load_requests(),
        run_id=run_id,
        date=date,
        models={"a": classifiers["a"].model, "b": classifiers["b"].model},
        settings=settings_used(args, classifiers)
        | {"instructions": instructions_fingerprint(definitions)},
        high_target=args.high_target,
        recall_floor=args.recall_floor,
        stability_keys=chosen,
        incomplete="; ".join(problems) if problems else None,
        extra_notes=[n for n in [definitions.changed_after_results] if n],
    )
    return report, [p for p in problems if p != TRIAL_NOTE]


def run_benchmark(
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
    """``definitions_path``, ``classifiers`` and the rest are test seams, not flags."""
    check_options(args)
    if args.trial:
        args = argparse.Namespace(**{**vars(args), "stability_items": 0})
    root = Path(args.dumps) if args.dumps else dumps_root(env)
    rec = load_tree(root)
    items, skipped = judged_items(rec)
    definitions = load_definitions(definitions_path)
    scored = build_scored_set(
        items,
        rec.labels,
        definitions,
        skipped=skipped,
        prompted_before=prompted_before(rec.labels, results_root),
    )
    if not scored.rows:
        raise Precondition(f"no confirmed reference labels to score under {root}")
    if args.trial:
        scored = trial_of(scored)
    consent = consent if consent is not None else load_consent()
    cache = PageCache(pages_dir, args.excerpt_chars)
    kind = "trial" if args.trial else "judge"
    run_id = args.run_id or f"{kind}_{now:%Y%m%d-%H%M%S}"
    if args.pages_only:
        return pages_only(
            args,
            scored,
            cache,
            ask=ask,
            interactive=interactive,
            open_safe=open_safe,
            consent=consent,
            run_dir=results_root / run_id.replace("judge_", "pages_"),
        )
    # A plan needs no keys: it sends nothing.
    keys = {} if args.plan_json else require_keys(env)
    require_confirmed_definitions(definitions)
    if args.resume and not Path(args.resume).is_dir():
        raise Precondition(f"--resume: {args.resume} is not a run directory")
    run_dir = Path(args.resume) if args.resume else results_root / run_id
    if args.resume:
        run_id = run_dir.resolve().name  # the report names the run it belongs to
    elif run_dir.exists():
        raise Precondition(f"{run_dir} already exists: another run started this second")
    store = RunStore(run_dir)
    if args.resume:
        check_resume(args, store, instructions_fingerprint(definitions))
    urls = [r.item.url for r in scored.rows]
    pending = cache.pending(urls)
    requests = estimate_requests(
        [r.item for r in scored.rows], definitions, cache, args, scored.rows
    )
    text = plan_text(args, scored, requests, pending)
    budget: Budget | None = None
    if args.plan_json or args.approval == "console":
        plan = console_plan(
            args, scored, definitions, cache, store, pending, now, settings_of(args)
        )
        if args.plan_json:
            print(plan.as_json())
            return EXIT_OK
        budget = approved_budget(args, plan, store)
        print(text)
        print(f"  approved in the run console: at most ${args.approved_usd:.4f}")
    else:
        print(text)
        confirm(ask, interactive, "Approve this spend? [y/N] ", "the benchmark")
    # One writer per run directory: two resumes of one run would mix their answers.
    with dumps_lock(run_dir, notify=[f"waiting for another process in {run_dir}…"]):
        store.write_plan(
            {
                "run_id": run_id,
                "date": now.date().isoformat(),
                "models": {"a": args.model_a, "b": args.model_b},
                "items": len(scored.rows),
                "estimated_requests": {"pass_1": requests[0], "pass_2": requests[1]},
                "pending_page_requests": len(pending),
                "settings": settings_of(args),
                "instructions": instructions_fingerprint(definitions),
                "key_variables": [PROVIDERS[n].key_env for n in ("a", "b")],  # type: ignore[index]
                "approved_by": args.approved_by or "terminal",
                "approved_usd": args.approved_usd,
            }
        )
        try:
            with run_log(run_dir / "run.log"):
                report, problems = asyncio.run(
                    run_all(
                        args,
                        scored,
                        definitions,
                        keys,
                        classifiers,
                        store,
                        consent,
                        open_safe,
                        pages_dir,
                        run_id,
                        now,
                        budget or Unmetered(),
                    )
                )
        except BudgetReached as reached:
            print(
                f"crawler eval judge: stopped before any item: {reached}",
                file=sys.stderr,
            )
            return EXIT_LIMIT
        except KeyboardInterrupt:
            print(
                f"interrupted: finished batches are saved in {run_dir}; "
                f"resume with --resume {run_dir}",
                file=sys.stderr,
            )
            return EXIT_INTERRUPTED
    if budget is not None:
        total = sum(spent_so_far(store.load_spend())) / MICRO
        report = report.model_copy(update={"cost_usd": total})
    write_report(report, run_dir)
    word = "PASSED" if report.passed else "FAILED"
    print(("TEST RUN" if args.trial else word) + f": report in {run_dir / 'report.md'}")
    for line in report.failed_checks:
        print(f"  - {line}")
    print(result_line(report, trial=args.trial))
    if budget is not None and budget.reached:
        print(
            "crawler eval judge: stopped at the approved amount of "
            f"${args.approved_usd:.4f}; what was answered is saved in {run_dir}",
            file=sys.stderr,
        )
        return EXIT_LIMIT
    if problems:
        print(f"incomplete: resume with --resume {run_dir}", file=sys.stderr)
        return EXIT_FAILED
    return EXIT_OK


async def run_all(
    args: argparse.Namespace,
    scored: ScoredSet,
    definitions: LabelDefinitions,
    keys: Mapping[ClassifierName, str],
    classifiers: Mapping[ClassifierName, Classifier] | None,
    store: RunStore,
    consent: Consent,
    open_safe: OpenWeb,
    pages_dir: Path,
    run_id: str,
    now: datetime,
    meter: Meter,
) -> tuple[BenchmarkReport, list[str]]:
    log.info("judge benchmark %s: %d items", run_id, len(scored.rows))
    urls = [r.item.url for r in scored.rows]
    async with model_clients(args, keys, classifiers, meter) as built:
        await preflight(built, store, unfinished(args, scored, store))
        pages = await read_pages(urls, open_safe, consent, args, pages_dir)
        date = now.date().isoformat()
        return await execute(
            args, scored, definitions, built, store, pages, run_id, date
        )


def handle_judge(
    args: argparse.Namespace, env: Mapping[str, str], now: datetime
) -> int:
    """``crawler eval judge <command>``."""
    if args.judge_command in {"benchmark", "label"}:
        # It builds on this module, so it can only be imported from inside.
        from crawler.evals.recall.judge.labelling import run_label

        run = run_label if args.judge_command == "label" else run_benchmark
        # The console stops a run with SIGTERM: like Ctrl-C, nothing finished is lost.
        before = signal.signal(signal.SIGTERM, signal.default_int_handler)
        try:
            return run(args, env, now)
        finally:
            signal.signal(signal.SIGTERM, before)
    if args.judge_command == "models":
        print(json.dumps(priced_models(load_prices(), now.date())))
        return EXIT_OK
    if args.judge_command == "review":
        return run_review(args, env, now)
    raise UsageProblem(f"unknown judge command {args.judge_command!r}")
