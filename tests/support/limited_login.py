"""The limited logins that commands run on, for one test schema.

The test server's own login is a superuser, which every command refuses. These make a
role with the rights ``pipeline/grants.sql`` gives ``pipeline_app`` or ``pipeline_eval``
and take it on with ``-c role=``, so no password is set and existing logins are not
touched.
"""

from __future__ import annotations

import uuid
from collections.abc import Generator
from contextlib import contextmanager
from typing import LiteralString

from probe_store import probe
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

APP_GRANTS: tuple[LiteralString, ...] = (
    "GRANT USAGE ON SCHEMA {schema} TO {role}",
    "GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA {schema} TO {role}",
    "GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA {schema} TO {role}",
)
EVAL_GRANTS: tuple[LiteralString, ...] = (
    "GRANT USAGE ON SCHEMA {schema} TO {role}",
    "GRANT USAGE, CREATE ON SCHEMA crawler_eval TO {role}",
    "GRANT SELECT, INSERT, UPDATE ON {schema}.host_requests TO {role}",
)


@contextmanager
def limited_login(owner_dsn: str, grants: tuple[LiteralString, ...]) -> Generator[str]:
    """``owner_dsn`` on a new login with only ``grants``."""
    name = f"login_{uuid.uuid4().hex}"
    role = sql.Identifier(name)
    with probe(owner_dsn) as admin:
        row = admin.one("SELECT current_schema()")
        assert row is not None
        schema = sql.Identifier(row[0])
        admin.run(sql.SQL("CREATE ROLE {}").format(role))
        for grant in grants:
            admin.run(sql.SQL(grant).format(schema=schema, role=role))
        try:
            kept = conninfo_to_dict(owner_dsn).get("options") or ""
            yield make_conninfo(owner_dsn, options=f"{kept} -c role={name}".strip())
        finally:
            admin.run(sql.SQL("DROP OWNED BY {}").format(role))
            admin.run(sql.SQL("DROP ROLE {}").format(role))
