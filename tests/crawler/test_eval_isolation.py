"""An isolated eval never touches real URL status, proposals or memory (FR-009a).

These tests need the loopback Postgres (``PIPELINE_TEST_DSN``) and skip without it.
"""

from __future__ import annotations

from collections.abc import Iterator

import psycopg
import pytest
from psycopg import sql

from crawler.config import RunConfig
from crawler.evals.recall.isolate import (
    EVAL_SCHEMA,
    EvalBusy,
    eval_run_state,
    isolated_eval,
)
from crawler.memory import NullMemory

RUN = RunConfig(run_id="cr_20261209T100000_a3f9")
INSERT = (
    "INSERT INTO crawler_url_status (normalised_url, last_reason, "
    "last_reason_class, last_checked_at) VALUES "
    "('https://a.example/x.pdf', 'blocked', 'permanent', now())"
)


@pytest.fixture(autouse=True)
def _clean_eval_schema(crawler_dsn: str, test_dsn: str) -> Iterator[None]:
    yield
    with psycopg.connect(test_dsn, autocommit=True) as admin:
        admin.execute(
            sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(
                sql.Identifier(EVAL_SCHEMA)
            )
        )


def count(conn: psycopg.Connection, table: str) -> int:
    row = conn.execute(
        sql.SQL("SELECT count(*) FROM {}").format(sql.Identifier(table))
    ).fetchone()
    assert row is not None
    return int(row[0])


def test_eval_writes_land_in_the_eval_schema_only(crawler_dsn: str) -> None:
    with (
        psycopg.connect(crawler_dsn, autocommit=True) as real,
        isolated_eval(crawler_dsn) as store,
    ):
        store.conn.execute(INSERT)
        assert count(store.conn, "crawler_url_status") == 1
        assert count(real, "crawler_url_status") == 0
        assert count(real, "crawler_proposals") == 0
        schema = store.conn.execute("SELECT current_schema()").fetchone()
        assert schema is not None and schema[0] == EVAL_SCHEMA


def test_slot_connection_uses_the_real_schema(crawler_dsn: str) -> None:
    with isolated_eval(crawler_dsn) as store:
        row = store.slot_conn.execute("SELECT current_schema()").fetchone()
        assert row is not None and row[0] != EVAL_SCHEMA
        store.slot_conn.execute("SELECT count(*) FROM host_requests")


def test_each_eval_starts_from_an_empty_schema(crawler_dsn: str) -> None:
    with isolated_eval(crawler_dsn) as store:
        store.conn.execute(INSERT)
    with isolated_eval(crawler_dsn) as store:
        assert count(store.conn, "crawler_url_status") == 0


def test_second_concurrent_eval_is_refused_and_touches_nothing(
    crawler_dsn: str,
) -> None:
    with isolated_eval(crawler_dsn) as first:
        first.conn.execute(INSERT)
        with (
            pytest.raises(EvalBusy, match="another eval is running"),
            isolated_eval(crawler_dsn),
        ):
            pytest.fail("the second eval must not start")
        assert count(first.conn, "crawler_url_status") == 1


def test_lock_is_released_when_the_eval_ends(crawler_dsn: str) -> None:
    with isolated_eval(crawler_dsn):
        pass
    with isolated_eval(crawler_dsn):
        pass


def test_lock_is_released_when_the_eval_fails(crawler_dsn: str) -> None:
    with pytest.raises(RuntimeError), isolated_eval(crawler_dsn):
        raise RuntimeError("boom")
    with isolated_eval(crawler_dsn):
        pass


def test_run_state_ignores_seen_and_remembers_nothing() -> None:
    state = eval_run_state(RUN)
    assert state.config.refresh is True
    assert isinstance(state.memory, NullMemory)
    assert RUN.refresh is False  # the caller's config is not changed
