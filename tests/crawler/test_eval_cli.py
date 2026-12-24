"""``crawler eval``: parser, exit codes and report path (contracts/cli-eval.md)."""

from __future__ import annotations

import argparse
import json
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path

import pytest

from crawler.cli import main
from crawler.evals.recall import cli as eval_cli
from crawler.evals.recall.cli import (
    COMMANDS,
    EXIT_BUSY,
    EXIT_FAILED,
    EXIT_NOT_APPROVED,
    EXIT_OK,
    EXIT_PRECONDITION,
    EXIT_REGRESSION,
    EXIT_USAGE,
    NotApproved,
    Precondition,
    Regression,
    UsageProblem,
)
from crawler.evals.recall.isolate import EvalBusy
from crawler.evals.recall.recordings import Query, RecordingError

NOW = datetime(2026, 12, 9, 10, 30, 5, tzinfo=UTC)


def run(*argv: str) -> int:
    return main(["eval", *argv], env={}, now=lambda: NOW)


def test_exit_codes_match_the_contract() -> None:
    assert (EXIT_OK, EXIT_FAILED, EXIT_USAGE) == (0, 1, 2)
    assert (EXIT_NOT_APPROVED, EXIT_BUSY) == (3, 4)
    assert (EXIT_PRECONDITION, EXIT_REGRESSION) == (7, 8)


BUILT = {"dump", "e0", "e1", "e2", "hubs", "judge", "label"}


@pytest.mark.parametrize("name", [c for c in COMMANDS if c not in BUILT])
def test_unbuilt_command_exits_one_with_a_message(
    name: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run(name) == EXIT_FAILED
    assert "not implemented" in capsys.readouterr().err


def test_arguments_parse_per_contract() -> None:
    top = main.__globals__["parser"]()
    args = top.parse_args(
        ["eval", "dump", "--exam", "sat", "--only", "hubs", "--approve-standing"]
    )
    assert (args.exam, args.only, args.approve_standing) == ("sat", "hubs", True)
    args = top.parse_args(["eval", "e3", "--online", "--runs", "3"])
    assert (args.online, args.runs, args.live) == (True, 3, False)
    args = top.parse_args(["eval", "report", "--write-baseline", "--json"])
    assert (args.write_baseline, args.json) == (True, True)
    assert top.parse_args(["eval", "e0", "--misses"]).misses is True
    assert top.parse_args(["eval", "e1", "--allow-unlabelled"]).allow_unlabelled


def test_unknown_option_is_a_usage_error() -> None:
    assert run("e1", "--nope") == EXIT_USAGE
    assert run("dump", "--only", "everything") == EXIT_USAGE
    assert main(["eval"], env={}) == EXIT_USAGE


@pytest.mark.parametrize(
    ("error", "code"),
    [
        (EvalBusy("another eval is running"), EXIT_BUSY),
        (Precondition("no blob store"), EXIT_PRECONDITION),
        (RecordingError("no MANIFEST.json"), EXIT_PRECONDITION),
        (Regression("paper_recall fell"), EXIT_REGRESSION),
        (NotApproved("declined"), EXIT_NOT_APPROVED),
        (UsageProblem("--runs needs --online"), EXIT_USAGE),
    ],
)
def test_exceptions_map_to_exit_codes(
    error: Exception,
    code: int,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def boom(args: argparse.Namespace, env: Mapping[str, str], now: datetime) -> int:
        raise error

    monkeypatch.setitem(eval_cli.HANDLERS, "e1", boom)
    assert run("e1") == code
    assert str(error) in capsys.readouterr().err


def test_a_damaged_recording_is_a_precondition_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def damaged(args: argparse.Namespace, env: Mapping[str, str], now: datetime) -> int:
        Query.model_validate({"id": "x"})
        return EXIT_OK

    monkeypatch.setitem(eval_cli.HANDLERS, "e2", damaged)
    assert run("e2") == EXIT_PRECONDITION


def test_report_dir_is_timestamped_under_results() -> None:
    repo = Path(__file__).resolve().parents[2]
    expected = repo / "results" / "crawler" / "evals" / "20261209-103005"
    assert eval_cli.report_dir(NOW) == expected


def test_emit_prints_json_and_writes_the_report(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def handler(args: argparse.Namespace, env: Mapping[str, str], now: datetime) -> int:
        path = eval_cli.emit(
            args, "e1", {"eval": "e1", "b": 1}, "TABLE", now, out=tmp_path
        )
        assert path == tmp_path / "e1.json"
        return EXIT_OK

    monkeypatch.setitem(eval_cli.HANDLERS, "e1", handler)
    assert run("e1", "--json") == EXIT_OK
    assert json.loads(capsys.readouterr().out) == {"eval": "e1", "b": 1}
    assert json.loads((tmp_path / "e1.json").read_text())["b"] == 1
    assert run("e1") == EXIT_OK
    assert capsys.readouterr().out.strip() == "TABLE"


def test_existing_commands_still_parse() -> None:
    top = main.__globals__["parser"]()
    assert top.parse_args(["status"]).command == "status"
    assert top.parse_args(["run", "--refresh"]).refresh is True
