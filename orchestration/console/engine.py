"""One thread runs the saved queue, one step at a time, and records every change."""

from __future__ import annotations

import logging
import threading
from collections import deque
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from orchestration.console import kinds, output, policy
from orchestration.console.process import Clock, Launcher, Running, stamp
from orchestration.console.store import Run, Step, Store, StoreError

log = logging.getLogger(__name__)

POLL_S = 0.2
HEARTBEAT_S = 30.0
KEPT_LINES = 10_000


class Refused(Exception):
    """A start that must not happen; its message is shown to the maintainer."""


@dataclass
class _Output:
    out: deque[str] = field(default_factory=lambda: deque(maxlen=KEPT_LINES))
    err: deque[str] = field(default_factory=lambda: deque(maxlen=KEPT_LINES))
    # Collected as they arrive: the bounded lines above may drop the first ones.
    pending: list[str] = field(default_factory=list)


class Engine:
    def __init__(
        self,
        store: Store,
        launcher: Launcher,
        clock: Clock,
        home: Path,
        exams: Callable[[], tuple[str, ...]],
    ) -> None:
        self._store = store
        self._launcher = launcher
        self._clock = clock
        self._home = home
        self._exams = exams
        self._wake = threading.Event()
        self._stopping = threading.Event()
        self._running: Running | None = None
        self._busy = False
        self.paused: str | None = None
        self.history_error: str | None = None
        self._recover()

    def _now(self) -> str:
        return stamp(self._clock.now())

    def _recover(self) -> None:
        """Whatever was running when the console went away was cut off."""
        for run in self._store.running():
            for step in self._store.steps(run.id):
                self._close_step(step)
                self._store.set_step_state(step.id, "waiting", "not_run")
            self._store.set_run_state(
                run.id,
                "running",
                "interrupted",
                at=self._now(),
                reason="the console stopped while this run was active",
            )
            log.warning("run %d was interrupted when the console stopped", run.id)
        if self._store.queued():
            self.paused = "the console restarted; continue the queue when ready"

    def _close_step(self, step: Step) -> None:
        for attempt in self._store.attempts(step.id):
            if attempt.ended_at is None:
                self._store.finish_attempt(attempt.id, "console_lost", at=self._now())
        self._store.set_step_state(step.id, "running", "interrupted")

    # --- what the page asks for ---

    def exams(self) -> tuple[str, ...]:
        return self._exams()

    def start_run(
        self, kind: str, exams: Sequence[str], request_id: str
    ) -> tuple[int, bool]:
        """Queue a run; ``(id, False)`` when this request was already received."""
        if found := self._store.find_request(request_id):
            return found, False
        chosen = self._checked(kind, exams)
        run_id, created = self._store.add_run(
            kind,
            chosen,
            kinds.steps_for(kind, chosen),
            request_id=request_id,
            at=self._now(),
        )
        if created:
            log.info("run %d queued: %s %s", run_id, kind, " ".join(chosen))
            self._wake.set()
        return run_id, created

    def _checked(self, kind: str, exams: Sequence[str]) -> tuple[str, ...]:
        if kind not in kinds.KINDS:
            raise Refused("unknown kind of run")
        if kind not in kinds.EXAM_KINDS:
            if exams:
                raise Refused("a catalog run takes no exams")
            return ()
        if not exams:
            raise Refused("choose at least one exam")
        try:
            known = self._exams()
        except kinds.CatalogError as error:
            raise Refused(f"catalog: {error}") from None
        if unknown := sorted(set(exams) - set(known)):
            raise Refused(f"not in the catalog: {', '.join(unknown)[:200]}")
        return tuple(exam for exam in known if exam in exams)

    def cancel_queued(self, run_id: int) -> bool:
        return self._end_queued(run_id, "cancelled")

    def _end_queued(self, run_id: int, state: str, reason: str = "") -> bool:
        """End a run that never started, and its steps with it."""
        ended = self._store.set_run_state(
            run_id, "queued", state, at=self._now(), reason=reason
        )
        if ended:
            for step in self._store.steps(run_id):
                self._store.set_step_state(step.id, "waiting", "not_run")
        return ended

    def continue_queue(self) -> None:
        if self.orphan_pid() is not None:
            raise Refused("a stage from an earlier console is still running")
        if self._busy:
            # Its error is still being handled: unpaused now, it would run on.
            raise Refused("a run is still ending; try again in a moment")
        self.paused = None
        self._wake.set()

    def orphan_pid(self) -> int | None:
        return self._launcher.orphan_pid()

    # --- the engine thread ---

    def serve(self) -> None:
        while not self._stopping.is_set():
            try:
                busy = self.run_next()
            except (OSError, StoreError) as error:
                self._pause(error)
                busy = False
            if not busy:
                self._wake.wait(1.0)
                self._wake.clear()

    def shutdown(self) -> None:
        """Stop the running stage, then the thread (FR-036)."""
        self._stopping.set()
        self._wake.set()

    def run_next(self) -> bool:
        """Take the first queued run through all its steps; False if none can start."""
        if self.paused or self._stopping.is_set() or self.orphan_pid() is not None:
            return False
        # One engine, between runs: a run still marked running lost its record.
        for left in self._store.running():
            self._abandon(left)
        queued = self._store.queued()
        if not queued:
            return False
        run = queued[0]
        if reason := self._recheck(run):
            self._end_queued(run.id, "failed", reason)
            log.warning("run %d not started: %s", run.id, reason)
        elif self._store.set_run_state(run.id, "queued", "running", at=self._now()):
            self._busy = True
            try:
                self._execute(run)
            except Exception as error:  # whatever it was, the run must not stay open
                log.exception("run %d stopped by an error", run.id)
                self._pause(error)
                self._abandon(run)
            finally:
                self._busy = False
        return True

    def _abandon(self, run: Run) -> None:
        """Close a run that an error cut short; retried later if this fails too."""
        reason = self.paused or "an error stopped the run"
        try:
            for step in self._store.steps(run.id):
                for attempt in self._store.attempts(step.id):
                    if attempt.ended_at is None:
                        self._store.finish_attempt(
                            attempt.id, "finished", at=self._now(), headline=reason
                        )
                self._store.set_step_state(step.id, "running", "failed")
                self._store.set_step_state(step.id, "waiting", "not_run")
            self._store.set_run_state(
                run.id, "running", "failed", at=self._now(), reason=reason
            )
        except (OSError, StoreError) as error:
            self._pause(error)

    def _recheck(self, run: Run) -> str:
        if not run.exams:
            return ""
        try:
            gone = sorted(set(run.exams) - set(self._exams()))
        except kinds.CatalogError as error:
            return f"catalog: {error}"
        return f"no longer in the catalog: {', '.join(gone)}" if gone else ""

    def _execute(self, run: Run) -> None:
        steps = self._store.steps(run.id)
        log.info("run %d: starting, %d steps to do", run.id, len(steps))
        failed: set[str | None] = set()
        for number, step in enumerate(steps, start=1):
            # Paused here means output could not be recorded: run nothing more.
            if self._stopping.is_set() or self.paused:
                break
            if step.exam in failed:
                self._store.set_step_state(step.id, "waiting", "not_run")
            elif self._store.set_step_state(step.id, "waiting", "running"):
                label = f"run {run.id}: step {number} of {len(steps)} {step.name}"
                if self._step(step, f"{label} {step.exam or ''}".rstrip()) == "failed":
                    failed.add(step.exam)
        self._finish(run)

    def _finish(self, run: Run) -> None:
        for step in self._store.steps(run.id):
            self._store.set_step_state(step.id, "waiting", "not_run")
        states = [step.state for step in self._store.steps(run.id)]
        state = policy.run_state(states, interrupted=self._stopping.is_set())
        self._store.set_run_state(run.id, "running", state, at=self._now())
        log.info(
            "run %d: finished %s; %d of %d steps failed",
            run.id,
            state,
            states.count("failed"),
            len(states),
        )

    def _step(self, step: Step, label: str) -> str:
        number = len(self._store.attempts(step.id)) + 1
        log_file = f"logs/{step.run_id}/{step.position}-{step.name}-{number}.log"
        attempt_id = self._store.add_attempt(step.id, log_file, at=self._now())
        log.info("%s: starting", label)
        lines = _Output()

        def on_line(stream: str, line: str) -> None:
            (lines.out if stream == "out" else lines.err).append(line)
            if stream == "out":
                lines.pending += output.pending_ids([line])
            if stream == "err" and (found := output.progress(line)):
                self._store.set_progress(attempt_id, *found)

        process = self._launcher.start(
            kinds.command(step.name, step.exam), self._home / log_file, on_line
        )
        self._running = process
        try:
            self._store.set_attempt_pid(attempt_id, process.pid)
            code = self._wait(process, label)
        finally:
            if process.wait(0) is None:
                process.stop()
            self._running = None
        return self._record(step, attempt_id, label, code, lines, process.log_error)

    def _wait(self, process: Running, label: str) -> int | None:
        """The exit code; ``None`` when the console had to stop the command."""
        began = beat = self._clock.monotonic()
        while (code := process.wait(POLL_S)) is None:
            if self._stopping.is_set() or process.log_error:
                process.stop()
                return None
            if self._clock.monotonic() - beat >= HEARTBEAT_S:
                beat = self._clock.monotonic()
                log.info(
                    "still working: %s, %.0fs since the start", label, beat - began
                )
        return code

    def _record(
        self,
        step: Step,
        attempt_id: int,
        label: str,
        code: int | None,
        lines: _Output,
        log_error: str | None,
    ) -> str:
        if log_error:
            self._pause(log_error)
        if code is None or log_error:
            state = "failed" if log_error else "interrupted"
            ended_by = "finished" if log_error else "interrupted"
            self._store.finish_attempt(
                attempt_id, ended_by, at=self._now(), headline=log_error or ""
            )
            self._store.set_step_state(step.id, "running", state)
            log.warning("%s: %s", label, state)
            return state
        summary = output.summary_line(list(lines.out), step.name)
        state = policy.step_state(step.name, code, summary)
        facts = {"pending": lines.pending} if step.name == "candidates" else None
        headline = output.headline(list(lines.err)) if state == "failed" else ""
        self._store.finish_attempt(
            attempt_id,
            "finished",
            at=self._now(),
            exit_code=code,
            headline=headline,
        )
        self._store.set_step_state(
            step.id, "running", state, summary=summary, facts=facts
        )
        log.info("%s: %s (exit %d) %s", label, state, code, headline or summary)
        return state

    def _pause(self, error: object) -> None:
        self.paused = f"history or log could not be written: {error}"
        self.history_error = self.paused
        log.error("queue paused: %s", self.paused)
