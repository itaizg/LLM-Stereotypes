"""Shared fixtures for the run console. No network, keys or real waiting."""

from __future__ import annotations

import threading
from collections.abc import Iterator
from pathlib import Path

import pytest
from console_fakes import FakeAsk, FakeClock, FakeLauncher

from orchestration.console.engine import Engine
from orchestration.console.paid import JudgeRuns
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
def server(
    home: Path, launcher: FakeLauncher, clock: FakeClock, judges: JudgeRuns
) -> Iterator[ConsoleServer]:
    store = Store(home)
    engine = Engine(store, launcher, clock, home, lambda: ("enem", "sat"), judges)
    built = ConsoleServer(0, store, engine, home, lambda _: {}, judges)
    thread = threading.Thread(target=built.serve_forever, args=(0.05,), daemon=True)
    thread.start()
    yield built
    built.shutdown()
    built.server_close()
