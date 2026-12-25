"""A ``Store`` that tests can also look inside.

Production code never sees a cursor (constitution V, Law of Demeter), but a test sets up
odd states and checks rows directly, so this one hands them out.
"""

from __future__ import annotations

import psycopg

from pipeline.store import Params, Query, Store


class ProbeStore(Store):
    def __init__(self, conn: psycopg.Connection) -> None:
        super().__init__(conn)
        self._raw = conn

    def execute(
        self,
        query: Query,
        params: Params | None = None,
    ) -> psycopg.Cursor:
        return self._raw.execute(query, params)


def probe(dsn: str) -> ProbeStore:
    return ProbeStore(psycopg.connect(dsn, autocommit=True))
