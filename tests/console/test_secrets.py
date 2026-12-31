"""A planted secret reaches nothing the console keeps or shows (spec 008, SC-010)."""

from __future__ import annotations

import json
import sys
import threading
from pathlib import Path

import pytest
from console_client import ask as get
from console_client import post
from console_fakes import FakeClock
from test_console_agent import START

from orchestration.console import kinds, output, process
from orchestration.console.agent_runs import AgentRuns
from orchestration.console.engine import Engine
from orchestration.console.server import ConsoleServer
from orchestration.console.store import Store

SECRET = "sk-planted-secret-0000"


def stand_in(*flags: str) -> list[str]:
    return [sys.executable, "-m", "tests.console.stand_in", *flags]


@pytest.mark.parametrize("code", ["0", "3"])
def test_a_printed_secret_is_in_no_file_answer_or_page(
    agents: AgentRuns,
    home: Path,
    clock: FakeClock,
    monkeypatch: pytest.MonkeyPatch,
    code: str,
) -> None:
    """Real processes that print it, in a free run and in a paid one."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", SECRET)
    address = f"trace: https://a.test/{SECRET}"
    noisy = stand_in("--line", SECRET, "--err", address, "--exit", code)
    monkeypatch.setattr(kinds, "command", lambda *_: noisy)
    monkeypatch.setattr(agents, "command", lambda *_: noisy)
    masker = output.Masker.from_env({"ANTHROPIC_API_KEY": SECRET})
    launcher = process.SubprocessLauncher(home / "step.lock", masker)
    store, paid = Store(home), {"agent": agents, "judges": agents}
    engine = Engine(store, launcher, clock, home, lambda: ("sat",), paid)
    server = ConsoleServer(0, store, engine, home, lambda _: {}, paid)
    threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True).start()
    try:
        assert post(server, "/api/runs", START)[0] == 201
        free = {"kind": "catalog", "exams": [], "request_id": "free"}
        assert post(server, "/api/runs", free)[0] == 201
        assert engine.run_next() and engine.run_next()

        shown = [get(server, path)[2] for path in ("/", "/api/state", "/api/options")]
        shown += [get(server, f"/api/runs/{run_id}")[2] for run_id in (1, 2)]
    finally:
        server.shutdown()
        server.server_close()

    kept = [path for path in home.rglob("*") if path.is_file()]
    logs = [path.read_text() for path in kept if path.suffix == ".log"]
    assert logs and all("***" in text for text in logs)
    assert not [path for path in kept if SECRET.encode() in path.read_bytes()]
    assert SECRET not in json.dumps(shown)


def test_the_crawlers_lines_stay_readable(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CRAWLER_LOG_FORMAT", "json")
    launcher = process.SubprocessLauncher(home / "step.lock", output.Masker(()))
    log = home / "a.log"

    argv = stand_in("--env", "CRAWLER_LOG_FORMAT")
    assert launcher.start(argv, log, lambda *_: None).wait(20) == 0

    assert "CRAWLER_LOG_FORMAT=text" in log.read_text(encoding="utf-8")
