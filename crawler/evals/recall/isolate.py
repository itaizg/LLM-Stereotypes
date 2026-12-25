"""Eval isolation (spec 005 FR-009a, research R16).

A refreshing eval must not touch what real runs rely on: URL status, proposals, the
review queue or memory. It runs against its own Postgres schema, ``crawler_eval``, with
``refresh=True`` (so "already seen" skips are ignored) and ``NullMemory``. One isolated
eval runs at a time: a session advisory lock is taken before the schema is reset, and a
second eval exits 4 without touching anything.

The shared host-slot table stays in the real schema on purpose: eval requests to a real
host must be spaced against real runs' requests, or the eval could push a real run over
a site's politeness interval.

The database enforces this too: the eval login (``PIPELINE_EVAL_DSN``) has no rights on
real tables other than that one (pipeline/grants.sql).
"""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime

from crawler.config import RunConfig
from crawler.memory import NullMemory
from crawler.runstate import RunState
from pipeline.store import (
    EVAL_LOCK,
    EVAL_SCHEMA,
    SchemaOutOfDate,
    Store,
    apply_schema,
    connect,
    connect_limited,
    empty_schema,
    has_schema,
    in_schema,
    reserve_host_slot,
)

EVAL_DSN_ENV = "PIPELINE_EVAL_DSN"


class EvalBusy(Exception):
    """Another isolated eval holds the lock (the CLI exits 4)."""


@dataclass(frozen=True)
class IsolatedStore:
    """What an eval run may touch.

    ``db`` sees only the ``crawler_eval`` schema. ``reserve`` books request slots in the
    real one, for the shared host-slot limiter.
    """

    db: Store
    _slots_db: Store

    def reserve(self, host: str, interval_s: float) -> tuple[float, datetime]:
        return reserve_host_slot(self._slots_db, host, interval_s)


def eval_run_state(config: RunConfig) -> RunState:
    """A ``RunState`` that ignores "already seen" and remembers nothing."""
    return RunState(
        config=config.model_copy(update={"refresh": True}), memory=NullMemory()
    )


@contextmanager
def isolated_eval(dsn: str) -> Generator[IsolatedStore]:
    """Take the eval lock, empty ``crawler_eval``, and yield the isolated store.

    ``dsn`` is the eval login's, which cannot create the schema: ``pipeline migrate``
    does. Raises ``OwnerLogin`` for a login that could drop real tables, and
    ``EvalBusy`` when another eval holds the lock, both before any write.
    """
    # Closing this session releases the advisory lock.
    with connect_limited(dsn, EVAL_DSN_ENV, "pipeline_eval") as lock_db:
        if not lock_db.try_lock(EVAL_LOCK):
            raise EvalBusy("another eval is running")
        if not has_schema(lock_db, EVAL_SCHEMA):
            raise SchemaOutOfDate(
                f"the database has no {EVAL_SCHEMA} schema: set PIPELINE_ADMIN_DSN and "
                "run `python -m pipeline migrate`"
            )
        empty_schema(lock_db, EVAL_SCHEMA)
        with connect(in_schema(dsn, EVAL_SCHEMA)) as db, connect(dsn) as slots_db:
            apply_schema(db)
            yield IsolatedStore(db, slots_db)
