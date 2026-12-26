"""Eval isolation (spec 005 FR-009a, research R16).

A refreshing eval must not touch what real runs rely on: URL status, proposals, the
review queue or memory. It runs against its own Postgres schema, ``crawler_eval``, with
``refresh=True`` (so "already seen" skips are ignored) and ``NullMemory``. One isolated
eval runs at a time: a session advisory lock is taken before the schema is reset, and a
second eval exits 4 without touching anything.

The shared host-slot table stays in the real schema on purpose: eval requests to a real
host must be spaced against real runs' requests, or the eval could push a real run over
a site's politeness interval.
"""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo

from crawler.config import RunConfig
from crawler.memory import NullMemory
from crawler.runstate import RunState
from pipeline.store import apply_schema, connect

EVAL_SCHEMA = "crawler_eval"
EVAL_LOCK = "crawler_eval"


class EvalBusy(Exception):
    """Another isolated eval holds the lock (the CLI exits 4)."""


@dataclass
class IsolatedStore:
    """The two connections an eval run needs.

    ``conn`` sees only the ``crawler_eval`` schema. ``slot_conn`` sees the real one, for
    the shared host-slot limiter.
    """

    conn: psycopg.Connection
    slot_conn: psycopg.Connection


def eval_dsn(dsn: str) -> str:
    """``dsn`` with its search path pinned to the eval schema."""
    return make_conninfo(dsn, options=f"-c search_path={EVAL_SCHEMA}")


def eval_run_state(config: RunConfig) -> RunState:
    """A ``RunState`` that ignores "already seen" and remembers nothing."""
    return RunState(
        config=config.model_copy(update={"refresh": True}), memory=NullMemory()
    )


def _try_lock(conn: psycopg.Connection) -> bool:
    row = conn.execute(
        "SELECT pg_try_advisory_lock(hashtext(%s))", (EVAL_LOCK,)
    ).fetchone()
    return bool(row and row[0])


@contextmanager
def isolated_eval(dsn: str) -> Generator[IsolatedStore]:
    """Take the eval lock, reset ``crawler_eval``, and yield the isolated store.

    Raises ``EvalBusy`` before any write when another eval holds the lock.
    """
    lock_conn = connect(dsn)
    try:
        if not _try_lock(lock_conn):
            raise EvalBusy("another eval is running")
        lock_conn.execute(
            sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(
                sql.Identifier(EVAL_SCHEMA)
            )
        )
        lock_conn.execute(
            sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(EVAL_SCHEMA))
        )
        with connect(eval_dsn(dsn)) as conn, connect(dsn) as slot_conn:
            apply_schema(conn)
            yield IsolatedStore(conn=conn, slot_conn=slot_conn)
    finally:
        lock_conn.close()  # closing the session releases the advisory lock
