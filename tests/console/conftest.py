"""Shared fixtures for the run console. No network, keys or real waiting."""

from __future__ import annotations

from pathlib import Path

import pytest
from console_fakes import FakeClock, FakeLauncher


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def launcher() -> FakeLauncher:
    return FakeLauncher()


@pytest.fixture
def home(tmp_path: Path) -> Path:
    return tmp_path / "console-home"
