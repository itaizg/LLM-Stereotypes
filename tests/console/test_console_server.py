from __future__ import annotations

import http.client
import json
import re
import sys
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from console_fakes import FakeClock, FakeLauncher, Script

from orchestration.console import kinds, output, process, views
from orchestration.console.engine import Engine
from orchestration.console.server import ConsoleServer
from orchestration.console.store import Store

HOSTILE = "<script>alert(1)</script>"


@pytest.fixture
def server(
    home: Path, launcher: FakeLauncher, clock: FakeClock
) -> Iterator[ConsoleServer]:
    store = Store(home)
    engine = Engine(store, launcher, clock, home, lambda: ("enem", "sat"))
    built = ConsoleServer(0, store, engine, home)
    thread = threading.Thread(target=built.serve_forever, args=(0.05,), daemon=True)
    thread.start()
    yield built
    built.shutdown()
    built.server_close()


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


START = {"kind": "fetch", "exams": ["sat"], "request_id": "one"}


def assert_guarded(headers: dict[str, str]) -> None:
    assert headers["X-Frame-Options"] == "DENY"
    assert "frame-ancestors 'none'" in headers["Content-Security-Policy"]
    assert headers["Cache-Control"] == "no-store"
    assert headers["X-Content-Type-Options"] == "nosniff"
    assert headers["Referrer-Policy"] == "no-referrer"


def test_the_page_carries_the_token_under_a_nonce_policy(
    server: ConsoleServer,
) -> None:
    status, headers, page = ask(server, "/")

    nonce = headers["Content-Security-Policy"].split("script-src 'nonce-")[1]
    assert status == 200
    assert server.token in page
    assert f'<script nonce="{nonce.split(chr(39))[0]}">' in page
    assert "innerHTML" not in page
    assert_guarded(headers)


def test_the_page_holds_nothing_its_policy_would_block(server: ConsoleServer) -> None:
    """The browser drops these silently, so the page would only look wrong."""
    _, _, page = ask(server, "/")

    assert " style=" not in page
    assert re.search(r"\son[a-z]+=", page) is None
    assert re.search(r"https?://|url\(|@import|<link", page) is None
    assert re.search(r"<(script|style)>", page) is None


@pytest.mark.parametrize(
    ("path", "method", "expected"),
    [("/nope", "GET", 404), ("/", "PUT", 501), ("/api/runs/9", "GET", 404)],
)
def test_every_answer_forbids_framing(
    server: ConsoleServer, path: str, method: str, expected: int
) -> None:
    status, headers, body = ask(server, path, method=method)

    assert status == expected
    assert set(body) == {"error"}
    assert_guarded(headers)


def test_a_foreign_host_name_is_refused(server: ConsoleServer) -> None:
    status, _, _ = ask(server, "/api/state", headers={"Host": "evil.example"})

    assert status == 403


@pytest.mark.parametrize("site", ["cross-site", "same-site"])
def test_another_site_cannot_start_lookups(server: ConsoleServer, site: str) -> None:
    sent = {"Sec-Fetch-Site": site}

    assert ask(server, "/api/options", headers=sent)[0] == 403
    assert ask(server, "/", headers=sent)[0] == 200  # a link to the page still works


@pytest.mark.parametrize(
    ("headers", "expected"),
    [
        ({"X-Console-Token": "wrong"}, 403),
        ({"Content-Type": "text/plain"}, 415),
        ({"Host": "evil.example"}, 403),
        ({"Content-Length": "70000"}, 413),
        ({"Content-Length": "9" * 5000}, 413),
    ],
)
def test_a_refused_request_changes_nothing(
    server: ConsoleServer,
    launcher: FakeLauncher,
    headers: dict[str, str],
    expected: int,
) -> None:
    status, _ = post(server, "/api/runs", START, **headers)

    assert status == expected
    assert server.store.queued() == []
    assert launcher.commands == []


@pytest.mark.parametrize(
    "payload",
    [
        {"kind": "fetch", "exams": ["nope"], "request_id": "a"},
        {"kind": "fetch", "exams": [1], "request_id": "a"},
        {"kind": "fetch", "exams": "sat", "request_id": "a"},
        {"kind": "fetch", "exams": ["sat"]},
    ],
)
def test_an_invalid_start_is_422_and_saves_nothing(
    server: ConsoleServer, payload: dict[str, object]
) -> None:
    status, body = post(server, "/api/runs", payload)

    assert status == 422
    assert "Traceback" not in body["error"]
    assert server.store.queued() == []


def test_a_repeated_request_id_creates_one_run(server: ConsoleServer) -> None:
    first = post(server, "/api/runs", START)
    again = post(server, "/api/runs", START)

    assert (first[0], again[0]) == (201, 200)
    assert first[1] == again[1]
    assert len(server.store.queued()) == 1


def test_a_waiting_run_can_be_removed_once(server: ConsoleServer) -> None:
    _, created = post(server, "/api/runs", START)
    path = f"/api/runs/{created['id']}/cancel"

    assert post(server, path, {})[0] == 200
    assert post(server, path, {})[0] == 409


def test_the_state_run_and_log_of_a_finished_run(
    server: ConsoleServer, launcher: FakeLauncher
) -> None:
    launcher.scripts[tuple(kinds.command("fetch", "sat"))] = Script(
        out=(HOSTILE, "fetch: errors=0")
    )
    post(server, "/api/runs", START)
    server.engine.run_next()

    _, _, state = ask(server, "/api/state")
    _, _, run = ask(server, f"/api/runs/{state['latest']}")
    attempt = run["steps"][0]["attempts"][0]["id"]
    _, _, part = ask(server, f"/api/attempts/{attempt}/log")
    _, _, rest = ask(server, f"/api/attempts/{attempt}/log?from={part['next']}")

    assert state["active"] is None
    assert state["history_error"] is None
    assert run["state"] == "succeeded"
    assert HOSTILE in part["text"]
    assert rest == {"text": "", "next": part["next"]}
    assert ask(server, f"/api/attempts/{attempt}/log?from=x")[0] == 422


def test_a_log_path_outside_the_log_folder_is_never_read(home: Path) -> None:
    Store(home)
    (home / "secret.txt").write_text("secret\n")

    assert views.log_view(home, "../console-home/secret.txt", None)["text"] == ""
    assert views.log_view(home, "secret.txt", 0)["text"] == ""


def test_a_printed_line_is_served_within_a_second(
    server: ConsoleServer, home: Path
) -> None:
    store = server.store
    one = [("catalog", None)]
    run_id, _ = store.add_run("catalog", (), one, request_id=None, at="t")
    step = store.steps(run_id)[0]
    attempt = store.add_attempt(step.id, "logs/1/a.log", at="t")
    runner = process.SubprocessLauncher(home / "step.lock", output.Masker(()))
    command = ["-m", "tests.console.stand_in", "--line", "hello", "--sleep", "30"]
    printed = threading.Event()
    running = runner.start(
        [sys.executable, *command],
        home / "logs/1/a.log",
        lambda *_: printed.set(),
    )
    try:
        assert printed.wait(20)
        began = time.monotonic()
        _, _, part = ask(server, f"/api/attempts/{attempt}/log")
        assert "hello" in part["text"]
        assert time.monotonic() - began < 1
    finally:
        running.stop()


def test_a_start_answers_with_the_run(server: ConsoleServer) -> None:
    status, body = post(server, "/api/runs", START)

    assert status == 201
    assert (body["state"], body["steps"][0]["name"]) == ("queued", "fetch")


def test_an_offset_inside_a_line_moves_to_the_next(home: Path) -> None:
    (home / "logs").mkdir(parents=True)
    (home / "logs/a.log").write_text("first\nsecond\n")

    assert views.log_view(home, "logs/a.log", 2) == {"text": "second\n", "next": 13}
    assert views.log_view(home, "logs/a.log", 6) == {"text": "second\n", "next": 13}
