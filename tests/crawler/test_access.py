"""What each database login can and cannot do (pipeline/access.py, grants.sql).

Runs in a throwaway database. The logins are taken on with ``SET ROLE``, so no password
is set or changed, even on a server that already has them.
"""

from __future__ import annotations

import uuid
from collections.abc import Generator
from dataclasses import dataclass
from pathlib import Path
from typing import LiteralString

import psycopg
import pytest
from probe_store import probe
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from crawler.evals.recall.isolate import isolated_eval
from pipeline import __main__ as cli
from pipeline import access
from pipeline.access import APP_LOGIN, EVAL_LOGIN, migrate
from pipeline.store import (
    EVAL_LOCK,
    RUN_LOCK,
    IntegrityRefusal,
    LockHeld,
    OwnerLogin,
    SchemaOutOfDate,
    StoreError,
    can_change_schema,
    connect,
    connect_app,
    require_schema,
    reserve_host_slot,
    schema_version,
)

DENIED = psycopg.errors.InsufficientPrivilege


@dataclass(frozen=True)
class Logins:
    owner: str
    app: str
    eval: str


@pytest.fixture
def logins(test_dsn: str) -> Generator[Logins]:
    """DSNs for the three logins on a new, empty database."""
    name = f"t_{uuid.uuid4().hex}"
    database = sql.Identifier(name)
    with probe(test_dsn) as admin:
        created = [name]
        for role in (APP_LOGIN, EVAL_LOGIN):
            if admin.one("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,)) is None:
                created.append(role)
        for role in created:
            admin.run(sql.SQL("CREATE ROLE {}").format(sql.Identifier(role)))
        admin.run(sql.SQL("CREATE DATABASE {0} OWNER {0}").format(database))
        try:
            yield Logins(
                *(
                    make_conninfo(test_dsn, dbname=name, options=f"-c role={role}")
                    for role in (name, APP_LOGIN, EVAL_LOGIN)
                )
            )
        finally:
            admin.run(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(database))
            for role in created:
                admin.run(sql.SQL("DROP ROLE {}").format(sql.Identifier(role)))


@pytest.fixture
def migrated(logins: Logins) -> Logins:
    with connect(logins.owner) as db:
        result = migrate(db)
    assert result.applied and result.missing == ()
    return logins


def test_the_app_login_writes_rows_but_never_tables(migrated: Logins) -> None:
    with connect(migrated.app) as db:
        require_schema(db)
        assert not can_change_schema(db)
        reserve_host_slot(db, "a.example", 5.0)
        assert db.run("DELETE FROM host_requests") == 1
        for statement in (
            "DROP TABLE questions",
            "TRUNCATE questions",
            "ALTER TABLE questions ADD COLUMN x int",
            "CREATE TABLE evil (x int)",
            "CREATE TEMP TABLE questions (x int)",
            "DROP SCHEMA crawler_eval CASCADE",
            "UPDATE schema_version SET version = 0",
        ):
            with pytest.raises(DENIED):
                db.run(statement)


def test_owning_a_table_counts_even_through_another_role(migrated: Logins) -> None:
    """No right on the schema is needed to drop a table one's role owns."""
    owner = f"o_{uuid.uuid4().hex}"
    role = sql.Identifier(owner)
    with probe(migrated.owner) as admin:
        admin.run("SET ROLE NONE")
        admin.run(sql.SQL("CREATE ROLE {}").format(role))
        admin.run(sql.SQL("ALTER TABLE questions OWNER TO {}").format(role))
        admin.run(sql.SQL("GRANT {} TO pipeline_app").format(role))
        try:
            with connect(migrated.app) as db:
                assert can_change_schema(db)
            with pytest.raises(OwnerLogin):
                connect_app(migrated.app)
        finally:
            admin.run(sql.SQL("DROP OWNED BY {} CASCADE").format(role))
            admin.run(sql.SQL("DROP ROLE {}").format(role))


def test_the_eval_login_reaches_only_its_schema_and_the_request_times(
    migrated: Logins,
) -> None:
    for _ in range(2):  # the second eval empties what the first one made
        with isolated_eval(migrated.eval) as store:
            store.reserve("a.example", 5.0)
            assert store.db.run("DELETE FROM exams") == 0
    with connect(migrated.eval) as db:
        for statement in (
            "SELECT * FROM public.crawler_proposals",
            "DELETE FROM public.host_requests",
            "DROP TABLE public.questions",
            "CREATE TABLE public.evil (x int)",
            "CREATE SCHEMA evil",
            "CREATE TEMP TABLE host_requests (x int)",
        ):
            with pytest.raises(DENIED):
                db.run(statement)


def test_migrate_again_keeps_rows_and_takes_back_extra_rights(
    migrated: Logins,
) -> None:
    with isolated_eval(migrated.eval):
        pass  # leaves tables that the eval login owns
    with connect(migrated.owner) as db:
        reserve_host_slot(db, "a.example", 5.0)
        db.run("GRANT SELECT ON questions TO pipeline_eval")
        assert migrate(db).applied is False
        assert db.one("SELECT count(*) FROM host_requests") == (1,)
    with connect(migrated.eval) as db, pytest.raises(DENIED):
        db.run("SELECT * FROM questions")


def test_migrate_refuses_a_login_with_more_rights_than_the_grants(
    logins: Logins, test_dsn: str
) -> None:
    owner = sql.Identifier(str(conninfo_to_dict(logins.owner)["dbname"]))
    app = sql.Identifier(APP_LOGIN)
    with probe(test_dsn) as admin, connect(logins.owner) as db:
        admin.run(sql.SQL("GRANT {} TO {}").format(owner, app))
        try:
            with pytest.raises(IntegrityRefusal, match=f"{APP_LOGIN} can do more"):
                migrate(db)
        finally:
            admin.run(sql.SQL("REVOKE {} FROM {}").format(owner, app))
        assert migrate(db).applied


def test_migrate_keeps_nothing_when_the_grants_fail(
    logins: Logins, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    broken = tmp_path / "grants.sql"
    broken.write_text("GRANT SELECT ON no_such_table TO pipeline_app;")
    monkeypatch.setattr(access, "GRANTS_SQL", broken)
    with connect(logins.owner) as db:
        with pytest.raises(StoreError):
            migrate(db)
        assert schema_version(db) == 0


def test_the_migrate_command_fails_without_the_logins(
    logins: Logins,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(access, "EVAL_LOGIN", "no_such_login")
    monkeypatch.setenv("PIPELINE_ADMIN_DSN", logins.owner)
    assert cli.main(["migrate"]) == cli.EXIT_ERROR
    assert "no grants: create no_such_login first" in capsys.readouterr().out


def test_migrate_waits_for_no_running_eval(migrated: Logins) -> None:
    with connect(migrated.eval) as running, connect(migrated.owner) as db:
        assert running.try_lock(EVAL_LOCK)
        with pytest.raises(LockHeld, match="an eval is running"):
            migrate(db)


def test_migrate_waits_for_no_running_crawl(migrated: Logins) -> None:
    with connect(migrated.app) as running, connect(migrated.owner) as db:
        assert running.try_lock(RUN_LOCK)
        with pytest.raises(LockHeld, match="a crawl is running"):
            migrate(db)


@pytest.mark.parametrize(
    "statement",
    [
        "CREATE VIEW crawler_eval.exams AS SELECT 1 AS x",
        "CREATE SEQUENCE crawler_eval.leftover",
        "CREATE TYPE crawler_eval.leftover AS ENUM ('a')",
        "CREATE FUNCTION crawler_eval.leftover() RETURNS int LANGUAGE sql "
        "AS 'SELECT 1'",
    ],
)
def test_an_eval_refuses_what_another_left_until_migrated(
    migrated: Logins, statement: LiteralString
) -> None:
    with connect(migrated.eval) as db:
        db.run(statement)
    with (
        pytest.raises(SchemaOutOfDate, match=r"exams|leftover"),
        isolated_eval(migrated.eval),
    ):
        pass
    with connect(migrated.owner) as db:
        migrate(db)
    with isolated_eval(migrated.eval) as store:
        assert store.db.run("DELETE FROM exams") == 0


def test_an_empty_database_is_refused_until_migrated(
    logins: Logins,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    with connect(logins.owner) as db:
        assert can_change_schema(db)
        with pytest.raises(SchemaOutOfDate, match="pipeline migrate"):
            require_schema(db)
    monkeypatch.delenv("PIPELINE_ADMIN_DSN", raising=False)
    assert cli.main(["migrate"]) == cli.EXIT_USAGE
    monkeypatch.setenv("PIPELINE_ADMIN_DSN", logins.owner)
    assert cli.main(["migrate"]) == cli.EXIT_OK
    assert "schema applied; grants set" in capsys.readouterr().out
    with connect(logins.app) as db:
        require_schema(db)


def test_the_store_error_is_what_the_driver_raises() -> None:
    assert issubclass(DENIED, StoreError)
