"""The two things the console tests replace: the clock and the external process."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any


class FakeClock:
    def __init__(self) -> None:
        self.seconds = 0.0

    def now(self) -> datetime:
        return datetime(2026, 1, 1, tzinfo=UTC) + timedelta(seconds=self.seconds)

    def monotonic(self) -> float:
        return self.seconds

    def advance(self, seconds: float) -> None:
        self.seconds += seconds


@dataclass
class Script:
    """What one command prints and how it exits."""

    out: tuple[str, ...] = ()
    err: tuple[str, ...] = ()
    code: int = 0
    hang: bool = False
    log_error: str | None = None


class FakeProcess:
    pid = 4242

    def __init__(self, script: Script) -> None:
        self._script = script
        self.stopped = False
        self.log_error = script.log_error

    def wait(self, timeout_s: float) -> int | None:
        if self.stopped:
            return -15
        return None if self._script.hang else self._script.code

    def stop(self) -> None:
        self.stopped = True


@dataclass
class FakeLauncher:
    """Scripts are chosen by the argv's first words: ``("fetch",)`` or all of them.

    ``by_words`` is for a command with a long tail: the words it must contain.
    """

    scripts: dict[tuple[str, ...], Script] = field(default_factory=dict)
    by_words: dict[str, Script] = field(default_factory=dict)
    commands: list[tuple[str, ...]] = field(default_factory=list)
    processes: list[FakeProcess] = field(default_factory=list)
    orphan: int | None = None
    on_start: Callable[[tuple[str, ...]], None] | None = None

    def start(
        self,
        argv: Sequence[str],
        log_file: Path,
        on_line: Callable[[str, str], None],
    ) -> FakeProcess:
        command = tuple(argv)
        self.commands.append(command)
        if self.on_start:
            self.on_start(command)
        script = self.scripts.get(command) or self.scripts.get(command[:1]) or Script()
        for words, chosen in self.by_words.items():
            if words in " ".join(command):
                script = chosen
        log_file.parent.mkdir(parents=True, exist_ok=True)
        with log_file.open("a", encoding="utf-8") as handle:
            for stream, lines in (("out", script.out), ("err", script.err)):
                for line in lines:
                    handle.write(f"2026-01-01T00:00:00.000Z {stream} {line}\n")
                    on_line(stream, line)
        process = FakeProcess(script)
        self.processes.append(process)
        return process

    def orphan_pid(self) -> int | None:
        return self.orphan


PLAN: dict[str, Any] = {
    "command": "crawler eval judge benchmark",
    "expected_usd": 1.5,
    "unknown_cost_reason": None,
    "models": [
        {
            "role": "judge_a",
            "model": "model-a",
            "tier": "standard",
            "in_usd_per_mtok": 1.0,
            "out_usd_per_mtok": 5.0,
        }
    ],
    "limits": {"batch_items": 40},
    "notes": ["30 items, 4 requests to send."],
    "fingerprint": "a" * 64,
}


AGENT_PLAN: dict[str, Any] = {
    "command": "crawler run",
    "expected_usd": 1.0,
    "unknown_cost_reason": None,
    "models": [
        {
            "role": role,
            "model": model,
            "tier": None,
            "in_usd_per_mtok": price,
            "out_usd_per_mtok": 5 * price,
        }
        for role, model, price in (
            ("agent", "claude-opus-5-5", 4.0),
            ("agent_fallback", "claude-opus-5", 5.0),
            ("classifier", "claude-haiku-5-5", 0.1),
        )
    ],
    "limits": {"max_cost_usd": 1.0, "max_queries": 20, "max_iterations": 15},
    "notes": ["Search requests are limited by number and are not in the cost."],
    "fingerprint": "c" * 64,
}


@dataclass
class FakeAsk:
    """The crawler's free commands: a plan a test can change, and the model list."""

    plan: dict[str, Any] = field(default_factory=lambda: dict(PLAN))
    calls: list[tuple[str, ...]] = field(default_factory=list)
    error: Exception | None = None

    def __call__(self, name: str, *flags: str) -> dict[str, Any]:
        self.calls.append((name, *flags))
        if self.error:
            raise self.error
        if name == "models":
            return {"a": ["model-a"], "b": ["model-b"]}
        return dict(self.plan)
