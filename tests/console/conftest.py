"""Shared fixtures for the run console. No network, keys or real waiting."""

from __future__ import annotations

import threading
from collections.abc import Iterator
from pathlib import Path

import pytest
from console_fakes import AGENT_PLAN, FakeAsk, FakeClock, FakeLauncher

from orchestration.console.agent_runs import AgentRuns
from orchestration.console.engine import Engine
from orchestration.console.judge_runs import JudgeRuns
from orchestration.console.server import ConsoleServer
from orchestration.console.store import Store


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def launcher() -> FakeLauncher:
    return FakeLauncher()


@pytest.fixture
def home(tmp_path: Path) -> Path:
    return tmp_path / "console-home"


@pytest.fixture
def ask() -> FakeAsk:
    return FakeAsk()


@pytest.fixture
def judges(home: Path, clock: FakeClock, ask: FakeAsk, tmp_path: Path) -> JudgeRuns:
    return JudgeRuns(Store(home), clock, ask, tmp_path)


@pytest.fixture
def agent_ask() -> FakeAsk:
    return FakeAsk(plan=dict(AGENT_PLAN))


@pytest.fixture
def agents(
    home: Path, clock: FakeClock, agent_ask: FakeAsk, tmp_path: Path
) -> AgentRuns:
    configs = tmp_path / "configs"
    configs.mkdir()
    for name in ("average_run", "simple_run"):
        (configs / f"{name}.yaml").write_text("budget: {}\n", encoding="utf-8")
    return AgentRuns(Store(home), clock, agent_ask, tmp_path)


@pytest.fixture
def server(
    home: Path,
    launcher: FakeLauncher,
    clock: FakeClock,
    judges: JudgeRuns,
    agents: AgentRuns,
) -> Iterator[ConsoleServer]:
    store = Store(home)
    paid = {"judges": judges, "agent": agents}
    engine = Engine(store, launcher, clock, home, lambda: ("enem", "sat"), paid)
    built = ConsoleServer(0, store, engine, home, lambda _: {}, paid)
    thread = threading.Thread(target=built.serve_forever, args=(0.05,), daemon=True)
    thread.start()
    yield built
    built.shutdown()
    built.server_close()
