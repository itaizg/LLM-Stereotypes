"""Only a database's own ``store.py`` touches its driver (constitution V).

Everything else asks a ``Store`` for rows or tells it to write. A module that reached
through to a connection or a cursor could run SQL that skips the store's rules
(parameters only, no plain ``str``), so here the Law of Demeter is a security layer.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
STORES = {
    REPO / "pipeline" / "store.py",  # Postgres
    REPO / "orchestration" / "console" / "store.py",  # the console's SQLite file
}
DRIVERS = {"psycopg", "psycopg2", "asyncpg", "sqlalchemy", "sqlite3"}
CURSOR_METHODS = {
    "cursor", "execute", "executemany", "fetchone", "fetchmany", "fetchall", "rowcount"
}  # fmt: skip
SESSION_FIELDS = {"_conn", "_db", "_slots_db"}


def violations(source: str) -> list[str]:
    """Each place ``source`` uses the driver, a cursor, or another object's session."""
    found = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import | ast.ImportFrom):
            names = (
                [node.module or ""]
                if isinstance(node, ast.ImportFrom)
                else [alias.name for alias in node.names]
            )
            driver = [n for n in names if n.split(".")[0] in DRIVERS]
            found += [f"{node.lineno}: import {name}" for name in driver]
        elif isinstance(node, ast.Attribute):
            own = isinstance(node.value, ast.Name) and node.value.id == "self"
            if node.attr in CURSOR_METHODS or (node.attr in SESSION_FIELDS and not own):
                found.append(f"{node.lineno}: .{node.attr}")
    return found


def test_only_the_store_touches_the_driver() -> None:
    offenders = {
        str(path.relative_to(REPO)): found
        for package in ("pipeline", "crawler", "orchestration")
        for path in sorted((REPO / package).rglob("*.py"))
        if path not in STORES
        and (found := violations(path.read_text(encoding="utf-8")))
    }
    assert offenders == {}


@pytest.mark.parametrize(
    "source",
    [
        "import psycopg",
        "import sqlite3",
        "from psycopg import sql",
        "db.one('SELECT 1').fetchone()",
        "store._conn",
        "services.db._db",
    ],
)
def test_the_check_sees_a_violation(source: str) -> None:
    assert violations(source)
