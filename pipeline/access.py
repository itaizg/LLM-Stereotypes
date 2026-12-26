"""What each database login may do: the layer behind parameterized queries.

Three logins (docs/security.md). ``pipeline`` owns the tables and is used only by
``migrate``. ``pipeline_app`` runs everything else: it reads and writes rows but cannot
create, alter or drop a table. ``pipeline_eval`` owns nothing outside the scratch schema
and otherwise reaches only the shared request-timing table. So a query that did get
injected could not drop a table, and an eval could not read or change real data.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import LiteralString, cast

from pipeline.store import (
    EVAL_LOCK,
    RUN_LOCK,
    IntegrityRefusal,
    LockHeld,
    Store,
    apply_schema,
)

GRANTS_SQL = Path(__file__).parent / "grants.sql"
EVAL_SCHEMA_SQL = Path(__file__).parent / "eval_schema.sql"
APP_LOGIN = "pipeline_app"
EVAL_LOGIN = "pipeline_eval"


@dataclass(frozen=True)
class Migration:
    applied: bool  # the schema was created or upgraded
    missing: tuple[str, ...]  # logins that do not exist, so no grants were set


def _run_file(db: Store, path: Path) -> None:
    # Our own committed SQL, never user input (as in store.apply_schema).
    db.run(cast("LiteralString", path.read_text(encoding="utf-8")))


def _refuse_powerful(db: Store, logins: list[str]) -> None:
    """Grants limit nothing for a superuser or a member of a stronger role."""
    powerful = [
        name
        for (name,) in db.all(
            "SELECT rolname FROM pg_roles r WHERE rolname = ANY(%s) AND ("
            "rolsuper OR rolcreaterole OR rolcreatedb OR rolreplication "
            "OR rolbypassrls "
            "OR EXISTS (SELECT 1 FROM pg_auth_members WHERE member = r.oid)) "
            "ORDER BY rolname",
            (logins,),
        )
    ]
    if powerful:
        raise IntegrityRefusal(
            f"{' and '.join(powerful)} can do more than the grants say: remove its "
            "role attributes and memberships first (docs/security.md, database logins)"
        )


def migrate(db: Store) -> Migration:
    """Bring the schema up to date, recreate the eval schema, and set the grants.

    Grants are revoked and set again each time, so a table added by a migration gets
    them and a right added by hand does not survive. It is one transaction: a schema
    at the new version whose new tables lack their grants would pass
    ``require_schema`` and then fail in the middle of a run.
    """
    if not db.try_lock(EVAL_LOCK):
        raise LockHeld("an eval is running")
    if not db.try_lock(RUN_LOCK):
        raise LockHeld("a crawl is running")
    logins = [APP_LOGIN, EVAL_LOGIN]
    _refuse_powerful(db, logins)
    found = {
        name
        for (name,) in db.all(
            "SELECT rolname FROM pg_roles WHERE rolname = ANY(%s)", (logins,)
        )
    }
    missing = tuple(name for name in logins if name not in found)
    with db.transaction():
        applied = apply_schema(db)
        _run_file(db, EVAL_SCHEMA_SQL)
        if not missing:
            _run_file(db, GRANTS_SQL)
    return Migration(applied, missing)
