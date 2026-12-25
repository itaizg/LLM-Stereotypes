"""The row-only login that commands run on, for one test schema.

The test server's own login is a superuser, which every command refuses. This makes a
role with the rights ``pipeline/grants.sql`` gives ``pipeline_app`` and takes it on with
``-c role=``, so no password is set and an existing ``pipeline_app`` is not touched.
"""

from __future__ import annotations

import uuid
from collections.abc import Generator
from contextlib import contextmanager

from probe_store import probe
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo


@contextmanager
def app_login(owner_dsn: str) -> Generator[str]:
    """``owner_dsn`` on a login that reads and writes rows and nothing else."""
    name = f"app_{uuid.uuid4().hex}"
    role = sql.Identifier(name)
    with probe(owner_dsn) as admin:
        row = admin.one("SELECT current_schema()")
        assert row is not None
        schema = sql.Identifier(row[0])
        admin.run(sql.SQL("CREATE ROLE {}").format(role))
        for grant in (
            "GRANT USAGE ON SCHEMA {} TO {}",
            "GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA {} TO {}",
            "GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA {} TO {}",
        ):
            admin.run(sql.SQL(grant).format(schema, role))
        try:
            kept = conninfo_to_dict(owner_dsn).get("options") or ""
            yield make_conninfo(owner_dsn, options=f"{kept} -c role={name}".strip())
        finally:
            admin.run(sql.SQL("DROP OWNED BY {}").format(role))
            admin.run(sql.SQL("DROP ROLE {}").format(role))
