"""The real runner against the stand-in program: real processes, short waits."""

from __future__ import annotations

import io
import os
import signal
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path

import pytest

from orchestration.console import output, process

STAND_IN = Path(__file__).with_name("stand_in.py")
REPO = Path(__file__).resolve().parents[2]


def argv(*extra: str) -> list[str]:
    return [sys.executable, "-m", "tests.console.stand_in", *extra]


def wait_until(ready: Callable[[], bool], seconds: float = 10.0) -> None:
    end = time.monotonic() + seconds
    while not ready():
        assert time.monotonic() < end, "timed out"
        time.sleep(0.02)


@pytest.fixture
def runner(tmp_path: Path) -> process.SubprocessLauncher:
    masker = output.Masker(("sk-planted-secret",))
    return process.SubprocessLauncher(tmp_path / "step.lock", masker)


def test_both_streams_reach_the_log_and_the_caller_masked(
    runner: process.SubprocessLauncher, tmp_path: Path
) -> None:
    seen: list[tuple[str, str]] = []
    log = tmp_path / "a.log"

    running = runner.start(
        argv("--line", "hi sk-planted-secret", "--err", "oh", "--exit", "3"),
        log,
        lambda stream, line: seen.append((stream, line)),
    )

    assert running.wait(20) == 3
    assert sorted(seen) == [("err", "oh"), ("out", "hi ***")]
    written = log.read_text(encoding="utf-8")
    assert " out hi ***\n" in written
    assert " err oh\n" in written
    assert "sk-planted-secret" not in written


def test_invalid_bytes_and_a_very_long_line_do_not_stop_the_log(
    runner: process.SubprocessLauncher, tmp_path: Path
) -> None:
    log = tmp_path / "a.log"

    running = runner.start(
        argv("--raw-bytes", "70000", "--line", "after"), log, lambda *_: None
    )

    assert running.wait(20) == 0
    assert "after" in log.read_text(encoding="utf-8")


def test_a_secret_split_by_a_long_line_is_still_masked(tmp_path: Path) -> None:
    masker = output.Masker(("sk-planted-secret",))
    text = "x" * (process.CHUNK - 5) + "sk-planted-secret" + "y" * 10 + "\n"

    lines = list(process.split_lines(io.BytesIO(text.encode()), masker))

    assert "sk-planted-secret" not in "".join(lines)
    assert "sk-pl" not in "".join(lines)


def test_the_process_id_is_in_the_lock_while_the_step_runs(
    runner: process.SubprocessLauncher, tmp_path: Path
) -> None:
    other = process.SubprocessLauncher(tmp_path / "step.lock", output.Masker(()))
    running = runner.start(argv("--sleep", "30"), tmp_path / "a.log", lambda *_: None)
    try:
        wait_until(lambda: other.orphan_pid() == running.pid)
        assert runner.orphan_pid() is None  # its own step is not an orphan
    finally:
        running.stop()

    assert other.orphan_pid() is None


def test_stop_kills_a_child_that_ignores_sigterm_and_its_child(tmp_path: Path) -> None:
    runner = process.SubprocessLauncher(
        tmp_path / "step.lock", output.Masker(()), grace_s=0.3
    )
    seen: list[str] = []
    running = runner.start(
        argv("--child", "--ignore-term", "--sleep", "60"),
        tmp_path / "a.log",
        lambda _, line: seen.append(line),
    )
    wait_until(lambda: any(line.startswith("child=") for line in seen))
    child = int(seen[0].removeprefix("child="))

    running.stop()

    assert running.wait(5) == -signal.SIGKILL

    def gone() -> bool:
        try:
            os.kill(child, 0)
        except ProcessLookupError:
            return True
        return False

    wait_until(gone)


def test_a_child_left_behind_by_a_finished_step_frees_the_lock(
    runner: process.SubprocessLauncher, tmp_path: Path
) -> None:
    running = runner.start(argv("--child"), tmp_path / "a.log", lambda *_: None)

    assert running.wait(20) == 0
    wait_until(lambda: runner.orphan_pid() is None, seconds=5)


def test_the_lock_stays_held_after_the_console_is_killed(tmp_path: Path) -> None:
    lock = tmp_path / "step.lock"
    script = (
        "import sys, time; from pathlib import Path\n"
        "from orchestration.console import output, process\n"
        "r = process.SubprocessLauncher(Path(sys.argv[1]), output.Masker(()))\n"
        "r.start([sys.executable, '-m', 'tests.console.stand_in', '--sleep', '30'],"
        " Path(sys.argv[2]), lambda *_: None)\n"
        "time.sleep(60)\n"
    )
    console = subprocess.Popen(  # noqa: S603 - this interpreter, a fixed script
        [sys.executable, "-c", script, str(lock), str(tmp_path / "a.log")], cwd=REPO
    )
    probe = process.SubprocessLauncher(lock, output.Masker(()))
    try:
        wait_until(lambda: bool(probe.orphan_pid()))  # 0 until the id is written
        orphan = probe.orphan_pid()
        console.kill()
        console.wait()
        assert probe.orphan_pid() == orphan
    finally:
        console.kill()
        if left := probe.orphan_pid():  # never 0: that is our own group
            os.killpg(left, signal.SIGKILL)
    wait_until(lambda: probe.orphan_pid() is None)


def test_a_log_that_cannot_be_written_is_reported(tmp_path: Path) -> None:
    runner = process.SubprocessLauncher(tmp_path / "step.lock", output.Masker(()))
    log = tmp_path / "a.log"

    def broken(stream: str, line: str) -> None:
        raise OSError("disk full")

    running = runner.start(argv("--line", "hi"), log, broken)

    assert running.wait(20) == 0
    assert running.log_error == "disk full"


@pytest.mark.parametrize(
    ("secrets", "text"),
    [
        ((), "x" * (process.CHUNK - 20) + "://u:hunter2-pass@host/db"),
        (("abcdef-secret", "abcdef"), "x" * (process.CHUNK - 8) + "abcdef-secret"),
    ],
)
def test_a_long_line_never_cuts_a_secret_in_two(
    secrets: tuple[str, ...], text: str
) -> None:
    lines = list(process.split_lines(io.BytesIO(text.encode()), output.Masker(secrets)))

    assert "hunter" not in "".join(lines)
    assert "secret" not in "".join(lines)
    assert all(len(line) <= process.CHUNK for line in lines)


def test_a_line_too_long_to_mask_is_left_out() -> None:
    stream = io.BytesIO(b"s" * (process.MAX_LINE + 10) + b"\nafter\n")

    lines = list(process.split_lines(stream, output.Masker(())))

    assert lines[1:] == ["after"]
    assert "left out" in lines[0]


def test_nothing_starts_when_the_log_cannot_be_opened(tmp_path: Path) -> None:
    runner = process.SubprocessLauncher(tmp_path / "step.lock", output.Masker(()))
    (tmp_path / "a.log").mkdir()

    with pytest.raises(OSError):
        runner.start(argv("--sleep", "30"), tmp_path / "a.log", lambda *_: None)

    assert runner.orphan_pid() is None
