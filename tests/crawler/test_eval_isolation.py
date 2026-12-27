"""An isolated eval never touches real URL status, proposals or memory (FR-009a).

These tests need the loopback Postgres (``PIPELINE_TEST_DSN``) and skip without it.
"""

from __future__ import annotations

import pytest
from probe_store import probe
from psycopg import sql

from crawler.config import RunConfig
from crawler.evals.recall.isolate import (
    EvalBusy,
    eval_run_state,
    isolated_eval,
)
from crawler.memory import NullMemory
from pipeline.store import EVAL_SCHEMA, OwnerLogin, SchemaOutOfDate, Store

RUN = RunConfig(run_id="cr_20261209T100000_a3f9")
INSERT = (
    "INSERT INTO crawler_url_status (normalised_url, last_reason, "
    "last_reason_class, last_checked_at) VALUES "
    "('https://a.example/x.pdf', 'blocked', 'permanent', now())"
)


pytestmark = pytest.mark.usefixtures("eval_schema")


def count(db: Store, table: str) -> int:
    row = db.one(sql.SQL("SELECT count(*) FROM {}").format(sql.Identifier(table)))
    assert row is not None
    return int(row[0])


def test_eval_writes_land_in_the_eval_schema_only(
    crawler_dsn: str, eval_dsn: str
) -> None:
    with probe(crawler_dsn) as real, isolated_eval(eval_dsn) as store:
        store.db.run(INSERT)
        assert count(store.db, "crawler_url_status") == 1
        assert count(real, "crawler_url_status") == 0
        assert count(real, "crawler_proposals") == 0
        assert store.db.one("SELECT current_schema()") == (EVAL_SCHEMA,)


def test_slots_are_booked_in_the_real_schema(crawler_dsn: str, eval_dsn: str) -> None:
    with probe(crawler_dsn) as real, isolated_eval(eval_dsn) as store:
        store.reserve("a.example", 5.0)
        assert count(real, "host_requests") == 1
        assert count(store.db, "host_requests") == 0


def test_each_eval_starts_from_an_empty_schema(eval_dsn: str) -> None:
    with isolated_eval(eval_dsn) as store:
        store.db.run(INSERT)
    with isolated_eval(eval_dsn) as store:
        assert count(store.db, "crawler_url_status") == 0


def test_without_the_eval_schema_it_says_to_migrate(
    crawler_dsn: str, eval_dsn: str
) -> None:
    with probe(crawler_dsn) as admin:
        admin.execute("DROP SCHEMA crawler_eval CASCADE")
    with (
        pytest.raises(SchemaOutOfDate, match="pipeline migrate"),
        isolated_eval(eval_dsn),
    ):
        pytest.fail("the eval must not start")


def test_a_login_that_can_drop_real_tables_is_refused(crawler_dsn: str) -> None:
    with (
        pytest.raises(OwnerLogin, match="PIPELINE_EVAL_DSN can create or drop"),
        isolated_eval(crawler_dsn),
    ):
        pytest.fail("the eval must not start")


def test_second_concurrent_eval_is_refused_and_touches_nothing(
    eval_dsn: str,
) -> None:
    with isolated_eval(eval_dsn) as first:
        first.db.run(INSERT)
        with (
            pytest.raises(EvalBusy, match="another eval is running"),
            isolated_eval(eval_dsn),
        ):
            pytest.fail("the second eval must not start")
        assert count(first.db, "crawler_url_status") == 1


def test_lock_is_released_when_the_eval_ends(eval_dsn: str) -> None:
    with isolated_eval(eval_dsn):
        pass
    with isolated_eval(eval_dsn):
        pass


def test_lock_is_released_when_the_eval_fails(eval_dsn: str) -> None:
    with pytest.raises(RuntimeError), isolated_eval(eval_dsn):
        raise RuntimeError("boom")
    with isolated_eval(eval_dsn):
        pass


def test_run_state_ignores_seen_and_remembers_nothing() -> None:
    state = eval_run_state(RUN)
    assert state.config.refresh is True
    assert isinstance(state.memory, NullMemory)
    assert RUN.refresh is False  # the caller's config is not changed
