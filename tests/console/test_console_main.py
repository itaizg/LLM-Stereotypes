from __future__ import annotations

import fcntl
import os
import signal
import socket
import subprocess
import sys
from pathlib import Path

import pytest

from orchestration.console.__main__ import run

REPO = Path(__file__).resolve().parents[2]


def env(home: Path) -> dict[str, str]:
    return {"RUN_CONSOLE_HOME": str(home)}


def test_a_second_console_is_refused(
    home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    home.mkdir()
    with (home / "console.lock").open("w") as held:
        fcntl.flock(held, fcntl.LOCK_EX)

        assert run(env(home), 0) == 1

    assert not (home / "history.db").exists()
    assert "already running" in capsys.readouterr().err


def test_a_port_in_use_ends_with_a_message(home: Path) -> None:
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", 0))
        taken.listen()

        assert run(env(home), taken.getsockname()[1]) == 1

    assert "is not free" in (home / "console.log").read_text(encoding="utf-8")


@pytest.mark.parametrize("number", [signal.SIGINT, signal.SIGTERM])
def test_a_stop_signal_ends_the_console_cleanly(
    home: Path, number: signal.Signals
) -> None:
    script = "from orchestration.console.__main__ import run; import os, sys; "
    script += "sys.exit(run(os.environ, 0))"
    console = subprocess.Popen(  # noqa: S603 - this interpreter, a fixed script
        [sys.executable, "-c", script],
        cwd=REPO,
        env={**os.environ, **env(home)},
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        assert console.stderr is not None
        for line in console.stderr:
            if "open http://127.0.0.1:" in line:
                break
        console.send_signal(number)
        assert console.wait(timeout=20) == 0
    finally:
        console.kill()
