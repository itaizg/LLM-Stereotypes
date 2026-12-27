"""The two things the console tests replace: the clock and the external process."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path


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
    """Scripts are chosen by the argv's first words: ``("fetch",)`` or all of them."""

    scripts: dict[tuple[str, ...], Script] = field(default_factory=dict)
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
