"""The JSON the page reads."""

from __future__ import annotations

from dataclasses import asdict
from pathlib import Path

from orchestration.console.engine import Engine
from orchestration.console.kinds import CatalogError
from orchestration.console.store import Run, Step, Store

LOG_CHUNK = 256 * 1024


def _step(store: Store, step: Step) -> dict[str, object]:
    attempts = []
    for attempt in store.attempts(step.id):
        fields = asdict(attempt)
        del fields["log_file"], fields["step_id"]
        attempts.append(fields)
    return {
        "name": step.name,
        "exam": step.exam,
        "state": step.state,
        "summary": step.summary,
        "facts": dict(step.facts),
        "attempts": attempts,
    }


def run_view(store: Store, run: Run) -> dict[str, object]:
    fields: dict[str, object] = asdict(run)
    del fields["request_id"]
    fields["steps"] = [_step(store, step) for step in store.steps(run.id)]
    return fields


def state_view(store: Store, engine: Engine) -> dict[str, object]:
    running = store.running()
    return {
        "active": run_view(store, running[0]) if running else None,
        "queue": [
            {"id": run.id, "kind": run.kind, "exams": run.exams}
            for run in store.queued()
        ],
        "paused": engine.paused,
        "history_error": engine.history_error,
        "orphan": engine.orphan_pid(),
        "latest": store.latest_run_id(),
    }


def options_view(engine: Engine) -> dict[str, object]:
    try:
        return {"exams": engine.exams(), "catalog_error": None}
    except CatalogError as error:
        return {"exams": [], "catalog_error": str(error)}


def log_view(home: Path, log_file: str, start: int | None) -> dict[str, object]:
    """Whole lines from ``start``, or the latest part, and where to go on from."""
    path = (home / log_file).resolve()
    if not path.is_relative_to((home / "logs").resolve()) or not path.is_file():
        return {"text": "", "next": 0}
    size = path.stat().st_size
    offset = max(size - LOG_CHUNK, 0) if start is None else min(max(start, 0), size)
    with path.open("rb") as handle:
        if start is not None and offset:
            # An offset inside a line moves on to the next one.
            handle.seek(offset - 1)
            if handle.read(1) != b"\n":
                if not handle.readline().endswith(b"\n"):
                    return {"text": "", "next": offset}
                offset = handle.tell()
        handle.seek(offset)
        data = handle.read(LOG_CHUNK)
    if start is None and offset:
        skipped = data.find(b"\n") + 1
        data, offset = data[skipped:], offset + skipped
    end = data.rfind(b"\n") + 1  # no log line is longer than a chunk
    return {"text": data[:end].decode("utf-8", "replace"), "next": offset + end}
