"""``crawler eval``: the subcommand group and its exit codes (contracts/cli-eval.md).

This module owns the parser, the exit-code mapping and the report path. The commands'
bodies are registered in ``HANDLERS`` by the module that implements each one, so a
command that is not built yet exits 1 with a plain message instead of pretending.

Exit codes keep spec 003's meanings and add two for evals only, so a caller never reads
one cause as another: 7 is a failed precondition (missing recordings, unconfirmed
labels, no blob store, a manifest mismatch) and 8 is a regression against the baseline.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path

from pydantic import ValidationError

from crawler.evals.recall.isolate import EvalBusy
from crawler.evals.recall.recordings import DUMPS_DIR, RecordingError
from pipeline.store import OwnerLogin, SchemaOutOfDate

REPO = Path(__file__).resolve().parents[3]
RESULTS = REPO / "results" / "crawler" / "evals"

EXIT_OK, EXIT_FAILED, EXIT_USAGE, EXIT_NOT_APPROVED, EXIT_BUSY = 0, 1, 2, 3, 4
# Stopped at the amount the run console approved; what was done is saved.
EXIT_LIMIT = 6
EXIT_PRECONDITION, EXIT_REGRESSION = 7, 8
# The judge ran but recorded nothing because its gate, carry-over or stop rule said no.
EXIT_ADVICE_ONLY = 9

COMMANDS = ("dump", "label", "hubs", "e0", "e1", "e2", "e3", "report", "judge")


def temperature(text: str) -> float | None:
    """``0`` is a number; ``none`` leaves the field out of a request (some models ignore
    a temperature or refuse one)."""
    if text.strip().lower() in {"none", "omit"}:
        return None
    try:
        return float(text)
    except ValueError as error:
        raise argparse.ArgumentTypeError("a number, or none") from error


def dollars(text: str) -> float:
    """An amount of money; 0 is for a resume that has nothing left to send."""
    try:
        value = float(text)
    except ValueError as error:
        raise argparse.ArgumentTypeError("an amount in dollars") from error
    if not 0 <= value < 10_000:
        raise argparse.ArgumentTypeError("an amount from 0 to below 10000")
    return value


class Precondition(Exception):
    """A precondition failed: the command did nothing and exits 7."""


class Regression(Exception):
    """The eval ran and found a regression against the baseline (exit 8)."""


class UsageProblem(Exception):
    """The arguments do not make sense together (exit 2)."""


class NotApproved(Exception):
    """The budget was not approved; nothing was spent (exit 3)."""


Handler = Callable[[argparse.Namespace, Mapping[str, str], datetime], int]
HANDLERS: dict[str, Handler] = {}


def register_eval(
    commands: argparse._SubParsersAction[argparse.ArgumentParser],
) -> None:
    """Add ``eval`` and its subcommands to the ``crawler`` parser."""
    eval_cmd = commands.add_parser(
        "eval", help="search-recall evals: dump, label, E0-E3, report"
    )
    sub = eval_cmd.add_subparsers(dest="eval_command", required=True)

    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--json", action="store_true", help="print the result as JSON, not a table"
    )

    dump = sub.add_parser("dump", parents=[common], help="record searches and sites")
    dump.add_argument("--exam")
    dump.add_argument("--only", choices=["search", "sites", "hubs", "verdicts"])
    dump.add_argument("--approve-standing", action="store_true")

    label = sub.add_parser("label", parents=[common], help="confirm suggested labels")
    label.add_argument("--exam")
    label.add_argument(
        "--web",
        action="store_true",
        help="label in a browser page served on 127.0.0.1 instead of the terminal loop",
    )
    label.add_argument("--port", type=int, default=8765, help="port for --web (0: any)")

    hubs = sub.add_parser("hubs", parents=[common], help="list the hub set")
    hub_file = hubs.add_mutually_exclusive_group()
    hub_file.add_argument(
        "--export",
        dest="export_file",
        type=Path,
        metavar="FILE",
        help="write the expected files to FILE for editing (never overwrites)",
    )
    hub_file.add_argument(
        "--import",
        dest="import_file",
        type=Path,
        metavar="FILE",
        help="check an edited export and save it as expected.yaml",
    )

    e0 = sub.add_parser("e0", parents=[common], help="validator accuracy (E0)")
    e0.add_argument("--online", action="store_true")
    e0.add_argument("--exam")
    e0.add_argument("--misses", action="store_true")
    e0.add_argument("--assume-classifier", action="store_true")

    e1 = sub.add_parser("e1", parents=[common], help="discovery recall (E1)")
    e1.add_argument("--allow-unlabelled", action="store_true")

    sub.add_parser("e2", parents=[common], help="browse yield (E2)")

    e3 = sub.add_parser("e3", parents=[common], help="end to end (E3)")
    e3.add_argument("--online", action="store_true")
    e3.add_argument("--runs", type=int, default=1)
    e3.add_argument("--live", action="store_true")

    report = sub.add_parser("report", parents=[common], help="compare to the baseline")
    report.add_argument("--baseline", action="store_true")
    report.add_argument("--write-baseline", action="store_true")

    judge = sub.add_parser(
        "judge", help="LLM-as-a-judge for the search-recall labels (spec 007)"
    )
    judge_sub = judge.add_subparsers(dest="judge_command", required=True)
    bench = judge_sub.add_parser(
        "benchmark",
        parents=[common],
        help="score both classifiers against the reference labels (paid)",
    )
    _add_run_flags(bench)
    bench.add_argument("--high-target", type=float, default=0.95)
    bench.add_argument("--recall-floor", type=float, default=0.90)
    bench.add_argument("--stability-items", type=int, default=120)
    bench.add_argument("--pages-only", action="store_true")
    bench.add_argument(
        "--trial",
        action="store_true",
        help="a test run: 10 items of each label; its score is never used",
    )
    # How the run console plans and approves a run (spec 008, paid-commands.md).
    bench.add_argument(
        "--plan-json", action="store_true", help="print the plan; send nothing"
    )
    bench.add_argument("--approval", choices=["terminal", "console"])
    bench.add_argument("--approved-usd", type=dollars, metavar="USD")
    bench.add_argument("--approved-plan", metavar="FINGERPRINT")
    bench.add_argument("--approved-by", metavar="NAME")
    bench.add_argument("--run-id", metavar="ID")

    judge_sub.add_parser("models", help="the models with a price, as JSON (free)")

    label = judge_sub.add_parser(
        "label", help="label the unconfirmed index items with both classifiers (paid)"
    )
    label.add_argument(
        "--gate",
        type=Path,
        required=True,
        metavar="REPORT_JSON",
        help="the benchmark report that allows recording",
    )
    label.add_argument(
        "--carry-over",
        choices=["any", "family", "exact"],
        default="any",
        help="which models a benchmark pass also holds for",
    )
    label.add_argument("--exam", help="label one exam only")
    _add_run_flags(label)
    _add_spot_flags(label)

    review = judge_sub.add_parser(
        "review", help="what the console's review page shows and saves, as JSON (free)"
    )
    review.add_argument(
        "--save", action="store_true", help="first save the decisions on standard input"
    )
    review.add_argument("--dumps", metavar="DIR")
    _add_spot_flags(review)


def _add_run_flags(command: argparse.ArgumentParser) -> None:
    """The flags of a paid judge run, the same for ``benchmark`` and ``label``.

    Defaults repeat the constants of ``judge/classify.py`` and ``judge/pages.py``: they
    are not imported so building the parser stays light. A test keeps them equal.
    """
    command.add_argument("--model-a", help="Gemini model (key GEMINI_API_KEY)")
    command.add_argument("--model-b", help="second-provider model (key OPENAI_API_KEY)")
    command.add_argument("--batch-tokens", type=int, default=30_000)
    command.add_argument("--batch-items", type=int, default=40)
    command.add_argument("--excerpt-chars", type=int, default=2_000)
    command.add_argument("--timeout", type=float, default=120.0, help="read timeout, s")
    command.add_argument("--temperature-a", type=temperature, default=0.0)
    command.add_argument("--temperature-b", type=temperature, default=0.0)
    command.add_argument(
        "--service-tier-a",
        choices=["priority"],
        help="Gemini's priority tier: fewer 503s, a higher price, Tier 2 or 3 accounts",
    )
    command.add_argument("--resume", metavar="RUN_DIR")
    command.add_argument("--dumps", metavar="DIR")
    command.add_argument("--fetch-rate", type=float, default=1.0)
    command.add_argument("--fetch-hosts", type=int, default=4)


def _add_spot_flags(command: argparse.ArgumentParser) -> None:
    """The spot-check and its stop rule: defaults repeat ``judge/record.py``."""
    command.add_argument("--spot-rate", type=float, default=0.10)
    command.add_argument("--spot-min", type=int, default=30)
    command.add_argument("--overturn-limit", type=float, default=0.05)
    command.add_argument("--spot-seed", default="spec-007")


DUMPS_ENV = "CRAWLER_EVAL_DUMPS"


def dumps_root(env: Mapping[str, str]) -> Path:
    """The recordings tree, or the folder ``CRAWLER_EVAL_DUMPS`` names."""
    return Path(env[DUMPS_ENV]) if env.get(DUMPS_ENV) else DUMPS_DIR


def report_dir(now: datetime) -> Path:
    """``results/crawler/evals/<YYYYMMDD-HHMMSS>/`` (gitignored)."""
    return RESULTS / f"{now.astimezone(UTC):%Y%m%d-%H%M%S}"


def emit(
    args: argparse.Namespace,
    name: str,
    payload: Mapping[str, object],
    table: str,
    now: datetime,
    *,
    out: Path | None = None,
) -> Path:
    """Print the table (or the JSON with ``--json``) and write the report file."""
    text = json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=False)
    print(text if args.json else table)
    folder = out or report_dir(now)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{name}.json"
    path.write_text(text + "\n", encoding="utf-8")
    return path


def _load_handlers() -> None:
    """Register the commands that exist, importing them only when one runs."""
    from crawler.evals.recall.dump import handle_dump
    from crawler.evals.recall.e0 import handle_e0
    from crawler.evals.recall.e1 import handle_e1
    from crawler.evals.recall.e2 import handle_e2
    from crawler.evals.recall.judge.cli import handle_judge
    from crawler.evals.recall.label import handle_hubs, handle_label

    HANDLERS.setdefault("dump", handle_dump)
    HANDLERS.setdefault("e0", handle_e0)
    HANDLERS.setdefault("e1", handle_e1)
    HANDLERS.setdefault("e2", handle_e2)
    HANDLERS.setdefault("label", handle_label)
    HANDLERS.setdefault("hubs", handle_hubs)
    HANDLERS.setdefault("judge", handle_judge)


def _not_built(name: str) -> Handler:
    def handler(args: argparse.Namespace, env: Mapping[str, str], now: datetime) -> int:
        print(f"crawler eval {name}: not implemented in this build", file=sys.stderr)
        return EXIT_FAILED

    return handler


def run_eval(
    args: argparse.Namespace,
    env: Mapping[str, str],
    now: datetime,
    ask: Callable[[str], str | None],
) -> int:
    """Run one eval command and map what it raises to its exit code.

    ``ask`` is the approval callback of ``crawler.cli.main``: ``None`` means nobody is
    at a terminal, so nothing paid may start. It travels on ``args``.
    """
    args.ask = ask
    name = args.eval_command
    _load_handlers()
    handler = HANDLERS.get(name) or _not_built(name)
    try:
        return handler(args, env, now)
    except EvalBusy as error:
        print(f"crawler eval {name}: {error}; nothing was touched", file=sys.stderr)
        return EXIT_BUSY
    except (
        OwnerLogin,
        Precondition,
        RecordingError,
        SchemaOutOfDate,
        ValidationError,
    ) as error:
        print(f"crawler eval {name}: {error}", file=sys.stderr)
        return EXIT_PRECONDITION
    except Regression as error:
        print(f"crawler eval {name}: regression: {error}", file=sys.stderr)
        return EXIT_REGRESSION
    except NotApproved as error:
        print(f"crawler eval {name}: budget not approved: {error}", file=sys.stderr)
        return EXIT_NOT_APPROVED
    except UsageProblem as error:
        print(f"crawler eval {name}: {error}", file=sys.stderr)
        return EXIT_USAGE
