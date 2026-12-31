"""``python -m crawler run | approve | trigger | review | report | status``
(contracts/cli.md).

``run`` asks the maintainer to approve the budget on the terminal before anything that
costs money (FR-001, constitution HITL): without a TTY, or on any answer but ``y``, it
exits 3 and writes no database rows, only a ``summary.json`` that says so (spec 004).
``run --approval standing`` skips the prompt and relies on the 30-day approval that
``approve`` stored. Required keys are named when missing, never printed.

Every ``run`` ends by writing ``report.html`` next to ``summary.json`` (also for a run
refused before it started); ``report RUN_ID`` rebuilds it.

Exit codes: 0 completed; 1 failed; 2 usage error; 3 budget not approved; 4 busy
(another run holds the run lock); 5 escalated (five consecutive failures of one tool);
6 stopped at a limit.
"""

from __future__ import annotations

import argparse
import asyncio
import getpass
import json
import os
import signal
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from types import FrameType
from typing import Any

import httpx

from crawler import approval, console_plan
from crawler.config import (
    RUN_ID_PATTERN,
    RunConfig,
    catalog_gaps,
    load_overrides,
    new_run_id,
)
from crawler.contracts import Provider, RunStatus
from crawler.evals.recall.cli import register_eval, run_eval
from crawler.graph import ChatModel, Crawler, Tool, build_tools, chat_model
from crawler.lexicon import LexiconError, load_lexicon
from crawler.logs import RunLog, configure_logging
from crawler.memory import CrawlerMemory
from crawler.netsafe import SafeClient, SystemResolver
from crawler.report import RunRecord, load_run, write_report
from crawler.runstate import Classifier, Database, LanguageDetector, RunState, Services
from crawler.slots import HostSlots, postgres_reserve
from crawler.tracing import TraceExport, open_trace, redact_secrets, secret_values
from pipeline.manifests import DEFAULT_CATALOG, load_catalog
from pipeline.store import (
    RUN_LOCK,
    ConnectionFailed,
    Jsonb,
    OwnerLogin,
    SchemaOutOfDate,
    Store,
    StoreError,
    connect_app,
    require_schema,
)
from pipeline.web import SystemClock, new_client

REPO = Path(__file__).resolve().parent.parent
RESULTS = REPO / "results" / "crawler"
TODO = REPO / "TODO.md"

EXIT_OK, EXIT_FAILED, EXIT_USAGE, EXIT_ESCALATED, EXIT_LIMIT = 0, 1, 2, 5, 6
EXIT_NOT_APPROVED, EXIT_BUSY = 3, 4
KEY_ENV = {Provider.TAVILY: "TAVILY_API_KEY", Provider.BRAVE: "BRAVE_API_KEY"}


# One run at a time: the key of the Postgres advisory lock (spec 004 FR-003).


class UsageError(Exception):
    pass


class Terminated(BaseException):
    """Raised inside the run by the SIGTERM handler, so the failure path records it.

    A ``BaseException`` on purpose, like ``KeyboardInterrupt``: the agent's own retry
    loops catch ``Exception`` and must not swallow a stop request.
    """


def _on_sigterm(signum: int, frame: FrameType | None) -> None:
    raise Terminated("terminated by SIGTERM")


def results_root(env: Mapping[str, str]) -> Path:
    """Where run artifacts go: ``CRAWLER_RESULTS_DIR``, else ``results/crawler``.

    Configurable so a containerized run can write to a mounted volume (spec 004
    FR-005a); ``RESULTS`` stays the one default.
    """
    configured = env.get("CRAWLER_RESULTS_DIR")
    return Path(configured) if configured else RESULTS


def write_summary(out_dir: Path, summary: Mapping[str, object]) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "summary.json").write_text(
        json.dumps(summary, indent=2) + "\n", encoding="utf-8"
    )


def refusal_summary(run_id: str, status: str, reason: str) -> dict[str, object]:
    """The summary of a run that was refused before it spent anything."""
    return {
        "run_id": run_id,
        "status": status,
        "reason": reason,
        "stop_limit": None,
        "escalated_tool": None,
        "queries_used": 0,
        "iterations_used": 0,
        "cost_usd": 0.0,
        "completeness": 0.0,
        "proposals": 0,
        "passed": 0,
    }


@dataclass
class Factory:
    """How ``run`` builds what it talks to; tests replace each piece with a fake."""

    model: Callable[[RunConfig, Mapping[str, str], dict[str, Tool]], ChatModel]
    classifier: Callable[[RunConfig, Mapping[str, str]], Classifier]
    detector: Callable[[], LanguageDetector]
    memory: Callable[[Mapping[str, str]], CrawlerMemory]
    http: Callable[[], httpx.AsyncClient]
    resolver: Callable[[], Any]
    clock: Callable[[], Any]


def _real_model(
    config: RunConfig, env: Mapping[str, str], tools: dict[str, Tool]
) -> ChatModel:
    return chat_model(config.agent_model, env["ANTHROPIC_API_KEY"], tools)


def _real_classifier(config: RunConfig, env: Mapping[str, str]) -> Classifier:
    from crawler.classify import ClaudeClassifier

    return ClaudeClassifier(config.classifier_model, env["ANTHROPIC_API_KEY"])


def _real_detector() -> LanguageDetector:
    from crawler.sample import LinguaDetector

    return LinguaDetector()


def _real_memory(env: Mapping[str, str]) -> CrawlerMemory:
    from crawler.memory import open_memory

    return open_memory(env)


DEFAULT_FACTORY = Factory(
    model=_real_model,
    classifier=_real_classifier,
    detector=_real_detector,
    memory=_real_memory,
    http=new_client,
    resolver=SystemResolver,
    clock=SystemClock,
)


def _ask_tty(prompt: str) -> str | None:
    if not sys.stdin.isatty():
        return None
    try:
        return input(prompt)
    except EOFError:
        return None


def build_config(args: argparse.Namespace, run_id: str) -> RunConfig:
    overrides: dict[str, object] = (
        load_overrides(Path(args.config)) if args.config else {}
    )
    if getattr(args, "refresh", False):
        overrides["refresh"] = True
    if getattr(args, "provider", None):
        overrides["primary_provider"] = args.provider
    exams = tuple(sorted(load_catalog(DEFAULT_CATALOG).exams))
    overrides.setdefault("exams_first", exams)
    overrides.setdefault("gaps", catalog_gaps(TODO))
    return RunConfig.model_validate({**overrides, "run_id": run_id})


def describe(config: RunConfig) -> str:
    b, a, c = config.budget, config.agent_model, config.classifier_model
    f = a.fallback
    fallback = (
        f"{f.model} (${f.price_in_usd_per_mtok}/${f.price_out_usd_per_mtok} per Mtok), "
        "only for a request the agent model declines"
        if f
        else "none"
    )
    return (
        f"Crawler run {config.run_id}\n"
        f"  budget: {b.max_queries} searches, ${b.max_cost_usd:.2f} of model spend, "
        f"{b.max_iterations} turns (stops at the first; no automatic retry)\n"
        f"  agent model: {a.model} (${a.price_in_usd_per_mtok}/"
        f"${a.price_out_usd_per_mtok} per Mtok in/out)\n"
        f"  fallback: {fallback}\n"
        f"  classifier: {c.model} (${c.price_in_usd_per_mtok}/"
        f"${c.price_out_usd_per_mtok} per Mtok), at most "
        f"${config.classifier_max_cost_usd:.2f} per call\n"
        f"  search: {config.primary_provider} first; refresh: {config.refresh}\n"
        f"  exams first: {', '.join(config.exams_first) or 'none'}"
    )


def _require(env: Mapping[str, str], config: RunConfig) -> dict[Provider, str]:
    if not env.get("PIPELINE_DSN"):
        raise UsageError("PIPELINE_DSN is not set")
    if not env.get("ANTHROPIC_API_KEY"):
        raise UsageError("ANTHROPIC_API_KEY is not set")
    keys = {p: env[v] for p, v in KEY_ENV.items() if env.get(v)}
    if config.primary_provider not in keys:
        raise UsageError(f"{KEY_ENV[config.primary_provider]} is not set")
    return keys


def _status_of(state: RunState) -> tuple[RunStatus, int]:
    if state.escalated_tool is not None:
        return RunStatus.ESCALATED, EXIT_ESCALATED
    if state.stop_limit is not None:
        return RunStatus.STOPPED_AT_LIMIT, EXIT_LIMIT
    return RunStatus.COMPLETED, EXIT_OK


def reopened_count(db: Store, run_id: str) -> int:
    row = db.one(
        "SELECT count(*) FROM crawler_proposals WHERE run_id = %s "
        "AND labels->'flags' ? 'reopened_after_approval'",
        (run_id,),
    )
    return int(row[0]) if row else 0


async def _crawl(
    state: RunState,
    config: RunConfig,
    env: Mapping[str, str],
    factory: Factory,
    db: Store,
    slots_db: Store,
    keys: dict[Provider, str],
    out_dir: Path,
    exports: list[TraceExport],
    log: RunLog,
) -> RunState:
    tracing = open_trace(config.run_id, out_dir, env, log.logger)
    try:
        async with (
            factory.http() as client,
            httpx.AsyncClient(timeout=30) as search_client,
        ):
            clock = factory.clock()
            slots = HostSlots(
                postgres_reserve(slots_db),
                clock,
                config.host_interval_s,
                config.concurrency,
            )
            services = Services(
                safe=SafeClient(client, factory.resolver(), slots),
                lexicon=load_lexicon(),
                tracing=tracing,
                db=Database(db),
                search_client=search_client,
                search_keys=keys,
                classifier=factory.classifier(config, env),
                detector=factory.detector(),
            )
            tools = build_tools(state, services)
            model = factory.model(config, env, tools)
            return await Crawler(state, services, model, tools).run()
    finally:
        tracing.shutdown()
        exports.append(tracing.export_status())


def _load_record(log: RunLog, db: Store, run_id: str) -> RunRecord | None:
    """The report's database part, or ``None``: a finished run keeps its summary."""
    try:
        return load_run(db, run_id)
    except StoreError as error:
        log.error(f"crawler: report has no proposals: {type(error).__name__}")
        return None


def _write_report(
    log: RunLog,
    out_dir: Path,
    summary: Mapping[str, Any],
    record: RunRecord | None = None,
) -> None:
    """Write ``report.html``. A failure is reported and never changes the exit code."""
    try:
        path = write_report(out_dir, summary, record)
    except Exception as error:  # the report must never cost a run its result
        log.error(f"crawler: report not written: {type(error).__name__}")
        return
    log.info(f"crawler: report {path}")


def _refuse(
    env: Mapping[str, str],
    log: RunLog,
    run_id: str,
    status: str,
    reason: str,
    message: str,
) -> None:
    out_dir = results_root(env) / run_id
    summary = refusal_summary(run_id, status, reason)
    write_summary(out_dir, summary)
    _write_report(log, out_dir, summary)
    log.error(f"crawler: {message}; nothing was run")


def _install_sigterm() -> Callable[[], None]:
    """Make SIGTERM raise inside the run; return a function that undoes it."""
    try:
        previous = signal.signal(signal.SIGTERM, _on_sigterm)
    except ValueError:  # not the main thread: nothing to install
        return lambda: None

    def restore() -> None:
        signal.signal(signal.SIGTERM, previous)

    return restore


@dataclass(frozen=True)
class Granted:
    by: str
    at: datetime
    approval_id: str | None = None


@dataclass(frozen=True)
class Denied:
    reason: str
    why: str = ""


def _approval(
    args: argparse.Namespace,
    env: Mapping[str, str],
    config: RunConfig,
    db: Store,
    ask: Callable[[str], str | None],
    now: Callable[[], datetime],
) -> Granted | Denied:
    """Who agreed to this run's budget: a standing approval, the console, or a person"""
    if args.approval == "standing":
        checked = approval.check(db, config, now())
        if isinstance(checked, approval.Refusal):
            return Denied(checked.reason, f": {checked.message()}")
        return Granted(checked.approved_by, checked.approved_at, checked.approval_id)
    if args.approval == "console":
        if refused := console_plan.refusal(args, config):
            return Denied(refused[0], f": {refused[1]}")
        return Granted(args.approved_by, now())
    answer = ask("Approve this budget? [y/N] ")
    if (answer or "").strip().lower() != "y":
        return Denied("refused_at_prompt")
    return Granted(env.get("USER") or getpass.getuser(), now())


def _ending(state: RunState, failure: str) -> str:
    """Why a run that did not complete ended, or ``""``."""
    if failure:
        return f"failed: {failure}"
    if state.escalated_tool is not None:
        times = state.budget.max_consecutive_failures
        return f"gave up: {state.escalated_tool} failed {times} times in a row"
    return ""


def cmd_run(
    args: argparse.Namespace,
    env: Mapping[str, str],
    ask: Callable[[str], str | None],
    factory: Factory,
    now: Callable[[], datetime],
) -> int:
    run_id = args.run_id or new_run_id(now())
    log = RunLog(configure_logging(env), run_id, secret_values(env))
    try:
        if args.run_id and not RUN_ID_PATTERN.match(args.run_id):
            raise UsageError(f"--run-id must look like {new_run_id(now())}")
        console_plan.check_flags(args)
        config = build_config(args, run_id)
        if args.plan_json:
            print(console_plan.plan_json(config))
            return EXIT_OK
        load_lexicon()
        keys = _require(env, config)
    except (UsageError, LexiconError, ValueError) as error:
        log.error(f"crawler: {error}")
        return EXIT_USAGE
    print(describe(config), file=sys.stderr)
    secrets = secret_values(env)
    try:
        db = connect_app(env["PIPELINE_DSN"])
        slots_db = connect_app(env["PIPELINE_DSN"])
    except OwnerLogin as error:
        log.error(f"crawler: {error}")
        return EXIT_USAGE
    except ConnectionFailed as error:
        log.error(f"crawler: {error}")
        return EXIT_FAILED
    out_dir = results_root(env) / run_id
    with db, slots_db:
        require_schema(db)
        # Before any refusal: it writes into the run's folder, which is that run's.
        if args.run_id and db.one(
            "SELECT 1 FROM crawler_runs WHERE run_id = %s", (run_id,)
        ):
            log.error(f"crawler: run {run_id} already exists")
            return EXIT_USAGE
        log.keep_in(out_dir / "run.log")
        granted = _approval(args, env, config, db, ask, now)
        if isinstance(granted, Denied):
            _refuse(
                env,
                log,
                run_id,
                "not_approved",
                granted.reason,
                f"budget not approved{granted.why}",
            )
            return EXIT_NOT_APPROVED
        approved_by, approved_at = granted.by, granted.at
        if not db.try_lock(RUN_LOCK):
            _refuse(
                env,
                log,
                run_id,
                "busy",
                "run_in_progress",
                "another run is in progress",
            )
            return EXIT_BUSY
        config = config.model_copy(
            update={"approved_by": approved_by, "approved_at": approved_at}
        )
        memory = factory.memory(env)
        db.run(
            "INSERT INTO crawler_runs (run_id, config, approved_by, approved_at, "
            "status, memory_available, started_at, approval_id) "
            "VALUES (%s, %s, %s, %s, 'running', %s, %s, %s)",
            (
                run_id,
                Jsonb(config.model_dump(mode="json")),
                approved_by,
                approved_at,
                memory.available,
                approved_at,
                granted.approval_id,
            ),
        )
        state = RunState(
            config=config,
            memory=memory,
            now=now,
            log=log,
            approved_usd=args.approved_usd,
        )
        state.queries_tried |= memory.queries_tried()
        state.dead_hosts |= set(memory.dead_hosts(now()))
        status, code = RunStatus.FAILED, EXIT_FAILED
        terminated, failure = False, ""
        exports: list[TraceExport] = []
        restore_sigterm = _install_sigterm()
        try:
            asyncio.run(
                _crawl(
                    state,
                    config,
                    env,
                    factory,
                    db,
                    slots_db,
                    keys,
                    out_dir,
                    exports,
                    log,
                )
            )
            status, code = _status_of(state)
        except (Exception, Terminated) as error:
            terminated = isinstance(error, Terminated)
            failure = redact_secrets(repr(error), secrets)
        finally:
            restore_sigterm()
        db.run(
            "UPDATE crawler_runs SET status = %s, stop_limit = %s, queries_used = %s, "
            "iterations_used = %s, cost_usd = %s, completeness = %s, "
            "provider_switches = %s, ended_at = %s WHERE run_id = %s",
            (
                str(status),
                str(state.stop_limit) if state.stop_limit else None,
                state.queries_used,
                state.iterations_used,
                round(state.cost_usd, 4),
                state.completeness,
                Jsonb([s.as_json() for s in state.provider_switches]),
                now(),
                run_id,
            ),
        )
        reopened = reopened_count(db, run_id)
        record = _load_record(log, db, run_id)
    export = exports[0] if exports else TraceExport(mode="off", endpoint_set=False)
    summary = {
        "run_id": run_id,
        "status": str(status),
        "stop_limit": str(state.stop_limit) if state.stop_limit else None,
        "escalated_tool": state.escalated_tool,
        "queries_used": state.queries_used,
        "iterations_used": state.iterations_used,
        "cost_usd": round(state.cost_usd, 4),
        "completeness": state.completeness,
        "proposals": len(state.written),
        "passed": sum(1 for *_, s in state.written.values() if s == "passed"),
        "reopened": reopened,
        "provider_switches": [s.as_json() for s in state.provider_switches],
        "memory_available": state.memory.available,
        "fallback_steps": state.fallback_steps,
        "approval_id": granted.approval_id,
        "terminated": terminated,
        "trace_export": export.as_json(),
    }
    write_summary(out_dir, summary)
    _write_report(log, out_dir, summary, record)
    if export.spans_failed or export.error:
        # FR-012: a trace that did not reach Langfuse is reported, never silent.
        log.error(
            f"crawler: trace export failed: {export.spans_failed} spans, "
            f"{export.error or 'unknown'}"
        )
    log.info(json.dumps(summary))
    if reopened:
        log.info(
            f"crawler: {reopened} approved source(s) changed and are suspended until "
            "re-reviewed; run: pipeline import-decisions --reopen-only"
        )
    if exports:
        log.info(export.line())  # final: the link may have been found, or lost, since
    if why := _ending(state, failure):
        log.error(f"crawler: {why}")  # last, so that it is the reason a reader shows
    print(console_plan.result_line(summary), flush=True)
    return code


def cmd_approve(
    args: argparse.Namespace,
    env: Mapping[str, str],
    ask: Callable[[str], str | None],
    now: Callable[[], datetime],
) -> int:
    if not env.get("PIPELINE_DSN"):
        print("crawler: PIPELINE_DSN is not set", file=sys.stderr)
        return EXIT_USAGE
    if args.revoke:
        with connect_app(env["PIPELINE_DSN"]) as db:
            require_schema(db)
            revoked = approval.revoke(db, now())
        print("revoked: standing approval" if revoked else "revoked: none was active")
        return EXIT_OK
    try:
        config = build_config(args, new_run_id(now()))
    except (ValueError, OSError) as error:
        print(f"crawler: {error}", file=sys.stderr)
        return EXIT_USAGE
    print(describe(config), file=sys.stderr)
    answer = ask(
        f"Approve this standing budget for {approval.APPROVAL_DAYS} days? [y/N] "
    )
    if (answer or "").strip().lower() != "y":
        print("crawler: not approved; nothing was stored", file=sys.stderr)
        return EXIT_NOT_APPROVED
    with connect_app(env["PIPELINE_DSN"]) as db:
        require_schema(db)
        made = approval.create(db, config, env.get("USER") or getpass.getuser(), now())
    print(f"approval_id: {made.approval_id}")
    print(f"expires_at: {made.expires_at.isoformat()}")
    return EXIT_OK


def cmd_status(args: argparse.Namespace, env: Mapping[str, str]) -> int:
    if not env.get("PIPELINE_DSN"):
        print("crawler: PIPELINE_DSN is not set", file=sys.stderr)
        return EXIT_USAGE
    with connect_app(env["PIPELINE_DSN"]) as db:
        require_schema(db)
        if args.run_id is None:
            rows = db.all(
                "SELECT run_id, status, stop_limit, queries_used, cost_usd, "
                "completeness "
                "FROM crawler_runs ORDER BY started_at DESC LIMIT 20"
            )
            for row in rows:
                print("\t".join("" if v is None else str(v) for v in row))
            print(f"runs: count={len(rows)}")
            return EXIT_OK
        run = db.one(
            "SELECT status, stop_limit, queries_used, iterations_used, cost_usd, "
            "completeness, memory_available FROM crawler_runs WHERE run_id = %s",
            (args.run_id,),
        )
        if run is None:
            print(f"crawler: unknown run {args.run_id}", file=sys.stderr)
            return EXIT_USAGE
        names = (
            "status",
            "stop_limit",
            "queries_used",
            "iterations_used",
            "cost_usd",
            "completeness",
            "memory_available",
        )
        for name, value in zip(names, run, strict=True):
            print(f"{name}: {value}")
        counts = db.all(
            "SELECT validation_status, coalesce(reason, '-'), count(*) "
            "FROM crawler_proposals WHERE run_id = %s GROUP BY 1, 2 ORDER BY 1, 2",
            (args.run_id,),
        )
        for status, reason, count in counts:
            print(f"{status}\t{reason}\t{count}")
    return EXIT_OK


def cmd_review(args: argparse.Namespace, env: Mapping[str, str]) -> int:
    from crawler.review import write_review

    if not env.get("PIPELINE_DSN"):
        print("crawler: PIPELINE_DSN is not set", file=sys.stderr)
        return EXIT_USAGE
    with connect_app(env["PIPELINE_DSN"]) as db:
        require_schema(db)
        out = (
            Path(args.out)
            if args.out
            else results_root(env) / args.run_id / "review.html"
        )
        try:
            groups = write_review(db, args.run_id, out)
        except LookupError as error:
            print(f"crawler: {error}", file=sys.stderr)
            return EXIT_USAGE
    print(f"review: {out} groups={groups}")
    return EXIT_OK


def cmd_report(args: argparse.Namespace, env: Mapping[str, str]) -> int:
    """Rebuild a run's ``report.html`` from its summary, trace and database rows."""
    if not RUN_ID_PATTERN.match(args.run_id):  # it becomes a folder name
        print(f"crawler: not a run id: {args.run_id!r}", file=sys.stderr)
        return EXIT_USAGE
    out_dir = results_root(env) / args.run_id
    try:
        summary = json.loads((out_dir / "summary.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        print(f"crawler: no summary.json for run {args.run_id}", file=sys.stderr)
        return EXIT_USAGE
    record: RunRecord | None = None
    if env.get("PIPELINE_DSN"):
        try:
            with connect_app(env["PIPELINE_DSN"]) as db:
                record = load_run(db, args.run_id)
        except ConnectionFailed as error:
            print(f"crawler: {error}; the report has no proposals", file=sys.stderr)
        except StoreError as error:
            print(
                f"crawler: {type(error).__name__}; the report has no proposals",
                file=sys.stderr,
            )
    print(f"report: {write_report(out_dir, summary, record)}")
    return EXIT_OK


def parser() -> argparse.ArgumentParser:
    top = argparse.ArgumentParser(prog="python -m crawler")
    commands = top.add_subparsers(dest="command", required=True)
    run = commands.add_parser(
        "run", help="run the crawler (asks to approve the budget)"
    )
    run.add_argument("--config")
    run.add_argument("--refresh", action="store_true")
    run.add_argument("--provider", choices=[p.value for p in Provider])
    run.add_argument(
        "--approval",
        choices=["tty", "standing", "console"],
        default="tty",
        help="approve at the terminal, rely on the stored standing approval, or take "
        "the approval given in the run console",
    )
    run.add_argument("--run-id", help="use this run id (the trigger picks it)")
    console_plan.add_flags(run)
    approve = commands.add_parser(
        "approve", help="give or revoke a 30-day standing budget approval"
    )
    approve.add_argument("--config")
    approve.add_argument("--revoke", action="store_true")
    trigger = commands.add_parser("trigger", help="serve the local run trigger")
    trigger.add_argument("--port", type=int, default=8765)
    review = commands.add_parser("review", help="render a run's review page")
    review.add_argument("run_id")
    review.add_argument("--out")
    report = commands.add_parser("report", help="rebuild a run's report.html")
    report.add_argument("run_id")
    status = commands.add_parser("status", help="list runs, or one run's summary")
    status.add_argument("run_id", nargs="?")
    register_eval(commands)
    return top


def main(
    argv: Sequence[str] | None = None,
    *,
    env: Mapping[str, str] | None = None,
    ask: Callable[[str], str | None] = _ask_tty,
    factory: Factory = DEFAULT_FACTORY,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> int:
    environment = os.environ if env is None else env
    try:
        args = parser().parse_args(argv)
    except SystemExit as stop:
        return EXIT_USAGE if stop.code else EXIT_OK
    try:
        return _dispatch(args, environment, ask, factory, now)
    except OwnerLogin as error:
        print(f"crawler: {error}", file=sys.stderr)
        return EXIT_USAGE
    except SchemaOutOfDate as error:
        print(f"crawler: {error}", file=sys.stderr)
        return EXIT_FAILED


def _dispatch(
    args: argparse.Namespace,
    environment: Mapping[str, str],
    ask: Callable[[str], str | None],
    factory: Factory,
    now: Callable[[], datetime],
) -> int:
    if args.command == "run":
        return cmd_run(args, environment, ask, factory, now)
    if args.command == "approve":
        return cmd_approve(args, environment, ask, now)
    if args.command == "trigger":
        from crawler.trigger import serve

        return serve(args.port, environment)
    if args.command == "review":
        return cmd_review(args, environment)
    if args.command == "report":
        return cmd_report(args, environment)
    if args.command == "eval":
        return run_eval(args, environment, now(), ask)
    return cmd_status(args, environment)
