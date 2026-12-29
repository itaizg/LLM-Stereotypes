"""Requests to a console server under test."""

from __future__ import annotations

import http.client
import json
from typing import Any

from orchestration.console.server import ConsoleServer


def ask(
    server: ConsoleServer,
    path: str,
    *,
    method: str = "GET",
    body: bytes | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, str], Any]:
    connection = http.client.HTTPConnection("127.0.0.1", server.port, timeout=5)
    connection.request(method, path, body=body, headers=headers or {})
    answer = connection.getresponse()
    raw = answer.read()
    connection.close()
    found = dict(answer.getheaders())
    is_json = found["Content-Type"].startswith("application/json")
    return answer.status, found, json.loads(raw) if is_json else raw.decode()


def post(
    server: ConsoleServer, path: str, payload: object, **headers: str
) -> tuple[int, Any]:
    sent = {
        "X-Console-Token": server.token,
        "Content-Type": "application/json",
        **headers,
    }
    status, _, body = ask(
        server,
        path,
        method="POST",
        body=json.dumps(payload).encode(),
        headers=sent,
    )
    return status, body


def assert_guarded(headers: dict[str, str]) -> None:
    assert headers["X-Frame-Options"] == "DENY"
    assert "frame-ancestors 'none'" in headers["Content-Security-Policy"]
    assert headers["Cache-Control"] == "no-store"
    assert headers["X-Content-Type-Options"] == "nosniff"
    assert headers["Referrer-Policy"] == "no-referrer"
