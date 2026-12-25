"""The eval commands' progress logs (constitution: logs for evaluation scripts)."""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path

import pytest

from crawler.evals.recall.progress import Progress, run_log

LOGGER = "crawler.evals"


def messages(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.name == LOGGER]


def test_a_unit_logs_its_count_against_the_total_its_outcome_and_its_time(
    caplog: pytest.LogCaptureFixture,
) -> None:
    progress = Progress()
    with caplog.at_level(logging.INFO, logger=LOGGER):
        progress.phase("hub pages", 2)
        with progress.unit("sat https://a.example/x") as unit:
            unit.outcome = "ok (http 200), 3 links"
        with progress.unit("sat https://b.example/y"):
            pass
    lines = messages(caplog)
    assert lines[0] == "hub pages: starting, 2 to do"
    assert lines[1].startswith(
        "hub pages 1 of 2  sat https://a.example/x  ok (http 200)"
    )
    assert lines[1].endswith("s")  # the elapsed time
    assert lines[2].startswith("hub pages 2 of 2  sat https://b.example/y  done")


def test_a_phase_without_a_known_total_says_so(
    caplog: pytest.LogCaptureFixture,
) -> None:
    progress = Progress()
    with caplog.at_level(logging.INFO, logger=LOGGER):
        progress.phase("listing")
        with progress.unit("x"):
            pass
    assert "listing 1 of ?  x" in messages(caplog)[1]


def test_a_failed_unit_is_logged_as_an_error_with_its_reason_and_raised_again(
    caplog: pytest.LogCaptureFixture,
) -> None:
    progress = Progress()
    with caplog.at_level(logging.INFO, logger=LOGGER):
        progress.phase("search queries", 1)
        with pytest.raises(ValueError), progress.unit("sat-01"):
            raise ValueError("quota exhausted")
    failed = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert len(failed) == 1
    assert "sat-01  FAILED ValueError: quota exhausted" in failed[0].getMessage()


def test_a_slow_unit_gets_a_heartbeat_line_naming_the_last_work(
    caplog: pytest.LogCaptureFixture,
) -> None:
    progress = Progress()

    async def slow() -> None:
        progress.phase("hub pages", 3)
        with progress.unit("sat https://a.example/x"):
            pass
        async with progress.heartbeat(0.01):
            with progress.unit("sat https://b.example/y"):
                await asyncio.sleep(0.1)

    with caplog.at_level(logging.INFO, logger=LOGGER):
        asyncio.run(slow())
    beats = [m for m in messages(caplog) if m.startswith("still working")]
    assert len(beats) >= 2
    assert "hub pages 1 of 3 done" in beats[0]
    assert "sat https://b.example/y (running)" in beats[0]


def test_the_heartbeat_stops_with_the_work(caplog: pytest.LogCaptureFixture) -> None:
    progress = Progress()

    async def run() -> None:
        async with progress.heartbeat(0.01):
            await asyncio.sleep(0.03)
        await asyncio.sleep(0.05)

    with caplog.at_level(logging.INFO, logger=LOGGER):
        asyncio.run(run())
        count = len(messages(caplog))
        asyncio.run(asyncio.sleep(0.05))
    assert len(messages(caplog)) == count


def test_run_log_writes_to_stderr_and_a_file_and_then_removes_its_handlers(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    logger = logging.getLogger(LOGGER)
    before = list(logger.handlers)
    path = tmp_path / "evals" / "dump-1.log"
    with run_log(path):
        Progress().phase("hub pages", 4)
    assert "hub pages: starting, 4 to do" in capsys.readouterr().err
    text = path.read_text(encoding="utf-8")
    assert "INFO hub pages: starting, 4 to do" in text
    assert logger.handlers == before
