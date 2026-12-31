"""Start a command, keep its output, stop it, and know whether one is still running."""

from __future__ import annotations

import fcntl
import logging
import os
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator, Sequence
from contextlib import suppress
from datetime import UTC, datetime
from pathlib import Path
from typing import IO, Protocol

from orchestration.console.output import Masker

log = logging.getLogger(__name__)

# Characters in one log line; at most 64 KB once encoded.
CHUNK = 16 * 1024
# A line is masked whole, so no secret is cut in two. A longer one is left out.
MAX_LINE = 1024 * 1024
GRACE_S = 10.0
# The folder ``python -m`` imports from decides which code runs (constitution,
# Program execution), so it comes from this file's own path.
PROJECT_ROOT = Path(__file__).resolve().parents[2]

OnLine = Callable[[str, str], None]


class Clock(Protocol):
    def now(self) -> datetime: ...

    def monotonic(self) -> float: ...


class SystemClock:
    def now(self) -> datetime:
        return datetime.now(UTC)

    def monotonic(self) -> float:
        return time.monotonic()


def stamp(moment: datetime) -> str:
    """UTC, ISO 8601 with milliseconds."""
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


class Running(Protocol):
    @property
    def pid(self) -> int: ...

    @property
    def log_error(self) -> str | None: ...

    def wait(self, timeout_s: float) -> int | None:
        """The exit code, or ``None`` if it is still running after ``timeout_s``."""
        ...

    def stop(self) -> None: ...


class Launcher(Protocol):
    def start(
        self, argv: Sequence[str], log_file: Path, on_line: OnLine
    ) -> Running: ...

    def orphan_pid(self) -> int | None: ...


def split_lines(stream: IO[bytes], masker: Masker) -> Iterator[str]:
    """Masked lines of at most ``CHUNK`` characters."""
    while raw := stream.readline(MAX_LINE):
        if len(raw) == MAX_LINE and not raw.endswith(b"\n"):
            while (rest := stream.readline(MAX_LINE)) and not rest.endswith(b"\n"):
                pass
            yield f"[a line of more than {MAX_LINE} bytes was left out]"
            continue
        text = masker.mask(raw.decode("utf-8", "replace")).rstrip("\r\n")
        for start in range(0, len(text) or 1, CHUNK):
            yield text[start : start + CHUNK]


class _Process:
    def __init__(
        self,
        popen: subprocess.Popen[bytes],
        log_handle: IO[str],
        masker: Masker,
        on_line: OnLine,
        grace_s: float,
    ) -> None:
        self._popen = popen
        self._grace_s = grace_s
        self._log = log_handle
        self._write = threading.Lock()
        self.log_error: str | None = None
        self._readers = [
            threading.Thread(
                target=self._read, args=(pipe, name, masker, on_line), daemon=True
            )
            for name, pipe in (("out", popen.stdout), ("err", popen.stderr))
            if pipe is not None
        ]
        for reader in self._readers:
            reader.start()

    @property
    def pid(self) -> int:
        return self._popen.pid

    def _read(
        self, pipe: IO[bytes], name: str, masker: Masker, on_line: OnLine
    ) -> None:
        # The pipe is drained even after a write fails, so the child never blocks.
        for line in split_lines(pipe, masker):
            with self._write:
                if self.log_error is not None:
                    continue
                try:
                    now = stamp(datetime.now(UTC))
                    self._log.write(f"{now} {name} {line}\n")
                    self._log.flush()
                    on_line(name, line)
                except Exception as error:  # any failure to record stops the step
                    self.log_error = str(error)

    def wait(self, timeout_s: float) -> int | None:
        try:
            code = self._popen.wait(timeout=timeout_s)
        except subprocess.TimeoutExpired:
            return None
        # What the command left behind would hold the step lock and block the queue.
        self._signal(signal.SIGKILL)
        self._finish()
        return code

    def _finish(self) -> None:
        for reader in self._readers:
            reader.join(timeout=self._grace_s)
        if not any(reader.is_alive() for reader in self._readers):
            self._log.close()

    def _signal(self, signal_number: int) -> None:
        # The child has its own session, so this reaches what it started too.
        with suppress(ProcessLookupError, PermissionError):
            os.killpg(self._popen.pid, signal_number)

    def stop(self) -> None:
        if self._popen.poll() is None:
            self._signal(signal.SIGTERM)
            with suppress(subprocess.TimeoutExpired):
                self._popen.wait(timeout=self._grace_s)
        self._signal(signal.SIGKILL)
        self._popen.wait()
        self._finish()


class SubprocessLauncher:
    """Runs ``python -m <module>`` under the step lock."""

    def __init__(
        self, lock_file: Path, masker: Masker, *, grace_s: float = GRACE_S
    ) -> None:
        self._lock_file = lock_file
        self._masker = masker
        self._grace_s = grace_s
        # The page asks about the lock while the engine starts a step.
        self._mutex = threading.Lock()
        self._child: subprocess.Popen[bytes] | None = None

    def _open_lock(self) -> int:
        folder = self._lock_file.parent
        folder.mkdir(parents=True, exist_ok=True)
        return os.open(self._lock_file, os.O_RDWR | os.O_CREAT, 0o600)

    def start(self, argv: Sequence[str], log_file: Path, on_line: OnLine) -> Running:
        interpreter, flag, module, *args = argv
        if (interpreter, flag) != (sys.executable, "-m"):
            raise ValueError("only python -m commands are started")
        log_file.parent.mkdir(parents=True, exist_ok=True)
        # Opened first: a command must not start if its output cannot be kept.
        handle = log_file.open("a", encoding="utf-8")
        try:
            with self._mutex:
                popen = self._spawn(module, args)
                self._child = popen
        except BaseException:
            handle.close()
            raise
        return _Process(popen, handle, self._masker, on_line, self._grace_s)

    def _spawn(self, module: str, args: Sequence[str]) -> subprocess.Popen[bytes]:
        lock = self._open_lock()
        try:
            # Held by every process that keeps this descriptor, so it outlives us.
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            os.ftruncate(lock, 0)
            command = [
                sys.executable,
                "-m",
                "orchestration.console.launch",
                str(lock),
                module,
                *args,
            ]
            # A fixed argument list, no shell: built from constants and catalog ids.
            return subprocess.Popen(  # noqa: S603
                command,
                cwd=PROJECT_ROOT,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                pass_fds=(lock,),
                start_new_session=True,
                env=self._child_env(),
            )
        finally:
            os.close(lock)

    def _child_env(self) -> dict[str, str]:
        # Passed on unchanged but for one setting: unbuffered, or a pipe would hold
        # back the lines until the command ends.
        # The console reads the crawler's text lines, whatever the environment prefers.
        return {
            **os.environ,
            "PYTHONUNBUFFERED": "1",
            "CRAWLER_LOG_FORMAT": "text",
        }

    def orphan_pid(self) -> int | None:
        """The id of a step this launcher did not start that still holds the lock."""
        with self._mutex:
            child = self._child
            if child is not None and child.poll() is None:
                return None
            return self._holder()

    def _holder(self) -> int | None:
        lock = self._open_lock()
        try:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                written = os.pread(lock, 32, 0).decode().strip()
                return int(written) if written.isdigit() else 0
            return None
        finally:
            os.close(lock)
