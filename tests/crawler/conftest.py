"""Fixtures for the crawler tests: no network, no keys, no GPU, no real waiting.

The fakes live in ``crawler_fakes.py``. ``crawler_db`` is a fresh Postgres schema on the
loopback test server (``PIPELINE_TEST_DSN``), as ``tests/pipeline`` uses.

There is deliberately no ``__init__.py`` in this directory: it would make the test
directory a package named ``crawler``, shadowing the real one.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import Generator
from typing import LiteralString, cast

import psycopg
import pytest
from crawler_fakes import FakeReserve, FakeResolver, ReplayWeb, VirtualClock
from limited_login import APP_GRANTS, EVAL_GRANTS, limited_login
from probe_store import ProbeStore, probe
from psycopg import sql
from psycopg.conninfo import make_conninfo

from crawler.slots import HostSlots
from pipeline.access import EVAL_SCHEMA_SQL
from pipeline.store import SCHEMA_SQL


@pytest.fixture
def clock() -> VirtualClock:
    return VirtualClock()


@pytest.fixture
def web() -> ReplayWeb:
    return ReplayWeb()


@pytest.fixture
def resolver() -> FakeResolver:
    return FakeResolver()


@pytest.fixture
def slots(clock: VirtualClock) -> HostSlots:
    return HostSlots(FakeReserve(clock), clock, interval_s=5.0, concurrency=8)


@pytest.fixture(scope="session")
def test_dsn() -> str:
    dsn = os.environ.get("PIPELINE_TEST_DSN")
    if dsn:
        return dsn
    if os.environ.get("CI") == "true":
        pytest.fail("PIPELINE_TEST_DSN must be set in CI")
    pytest.skip("PIPELINE_TEST_DSN is not set; skipping database tests")


@pytest.fixture
def crawler_dsn(test_dsn: str) -> Generator[str]:
    """A DSN whose connections see one fresh schema with the pipeline schema applied."""
    schema = f"t_{uuid.uuid4().hex}"
    with psycopg.connect(test_dsn, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
    dsn = make_conninfo(test_dsn, options=f"-c search_path={schema}")
    try:
        with probe(dsn) as conn:
            conn.execute(cast("LiteralString", SCHEMA_SQL.read_text(encoding="utf-8")))
        yield dsn
    finally:
        with psycopg.connect(test_dsn, autocommit=True) as admin:
            admin.execute(
                sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema))
            )


@pytest.fixture
def app_dsn(crawler_dsn: str) -> Generator[str]:
    """The same schema on the row-only login, which is what commands accept."""
    with limited_login(crawler_dsn, APP_GRANTS) as dsn:
        yield dsn


@pytest.fixture
def eval_schema(crawler_dsn: str) -> Generator[None]:
    """The scratch schema ``pipeline migrate`` makes, which evals need."""
    with probe(crawler_dsn) as admin:
        admin.run(cast("LiteralString", EVAL_SCHEMA_SQL.read_text(encoding="utf-8")))
        yield
        admin.run("DROP SCHEMA IF EXISTS crawler_eval CASCADE")


@pytest.fixture
def eval_dsn(crawler_dsn: str, eval_schema: None) -> Generator[str]:
    """The same schema on the eval login, which is what evals accept."""
    with limited_login(crawler_dsn, EVAL_GRANTS) as dsn:
        yield dsn


@pytest.fixture
def crawler_db(crawler_dsn: str) -> Generator[ProbeStore]:
    with probe(crawler_dsn) as conn:
        yield conn
