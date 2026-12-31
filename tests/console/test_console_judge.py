"""The Judge review page and the one command behind it (spec 007, review-page.md)."""

from __future__ import annotations

import json
import re
import subprocess
import sys
from http import HTTPStatus
from typing import Any

import pytest
from console_client import ask, assert_guarded, post

from orchestration.console import judge, output
from orchestration.console.judge import CommandError
from orchestration.console.kinds import PROJECT_ROOT
from orchestration.console.server import ConsoleServer

ANSWER = {"exam": "enem", "url": "https://site.example/a", "label": "hub"}
SAVE: dict[str, Any] = {
    "view": "queue",
    "labels_version": "a" * 64,
    "run_id": None,
    "answers": [ANSWER],
}
NO_SECRETS = output.Masker(())


class FakeRun:
    """Stands in for ``subprocess.run`` and records how it was called."""

    def __init__(self, code: int = 0, out: str = "{}", err: str = "") -> None:
        self.done = subprocess.CompletedProcess([], code, out, err)
        self.calls: list[tuple[list[str], dict[str, Any]]] = []
        self.error: Exception | None = None

    def __call__(self, command: list[str], **options: Any) -> Any:
        self.calls.append((command, options))
        if self.error:
            raise self.error
        return self.done


@pytest.fixture
def ran(monkeypatch: pytest.MonkeyPatch) -> FakeRun:
    fake = FakeRun()
    monkeypatch.setattr(judge.subprocess, "run", fake)
    return fake


# --- the command ----------------------------------------------------------------------


def test_the_state_comes_from_one_fixed_command(ran: FakeRun) -> None:
    ran.done.stdout = '{"queue": []}'

    assert judge.review(NO_SECRETS, None) == {"queue": []}

    [(command, options)] = ran.calls
    assert command == [sys.executable, "-m", "crawler", "eval", "judge", "review"]
    assert options["cwd"] == PROJECT_ROOT and options["input"] == ""
    assert options["timeout"] == 120 and "shell" not in options


def test_what_was_sent_reaches_the_command_only_as_input(ran: FakeRun) -> None:
    hostile = {**ANSWER, "url": "https://site.example/; --dumps /etc"}

    judge.review(NO_SECRETS, {**SAVE, "answers": [hostile]})

    [(command, options)] = ran.calls
    assert command == [*judge.COMMAND, "review", "--save"]
    assert json.loads(options["input"])["answers"] == [hostile]


@pytest.mark.parametrize(
    "change",
    [
        {"view": "report"},
        {"view": ["queue"]},
        {"labels_version": "short"},
        {"labels_version": None},
        {"run_id": 1},
        {"answers": []},
        {"answers": [ANSWER] * 101},
        {"answers": [{**ANSWER, "label": "maybe"}]},
        {"answers": [{**ANSWER, "url": 1}]},
        {"answers": [{**ANSWER, "source": "judge"}]},
        {"answers": ["x"]},
        {"extra": 1},
    ],
)
def test_a_bad_save_starts_nothing(ran: FakeRun, change: dict[str, Any]) -> None:
    with pytest.raises(CommandError) as refused:
        judge.review(NO_SECRETS, {**SAVE, **change})

    assert refused.value.status == HTTPStatus.UNPROCESSABLE_ENTITY
    assert ran.calls == []


@pytest.mark.parametrize(
    ("code", "expected"),
    [(2, 422), (7, 409), (1, 502), (4, 502), (-9, 502)],
)
def test_a_failed_command_becomes_a_status_and_one_masked_line(
    ran: FakeRun, code: int, expected: int
) -> None:
    ran.done = subprocess.CompletedProcess(
        [], code, "", "Traceback\ncrawler eval judge: hunter22 is wrong\n"
    )

    with pytest.raises(CommandError) as failed:
        judge.review(output.Masker(("hunter22",)), SAVE)

    assert failed.value.status == expected
    assert str(failed.value) == "*** is wrong"


@pytest.mark.parametrize("printed", ["", "[]", "not json"])
def test_output_that_is_not_the_state_is_502(ran: FakeRun, printed: str) -> None:
    ran.done.stdout = printed

    with pytest.raises(CommandError) as failed:
        judge.review(NO_SECRETS, None)

    assert failed.value.status == HTTPStatus.BAD_GATEWAY


@pytest.mark.parametrize("error", [subprocess.TimeoutExpired("x", 120), OSError("no")])
def test_a_command_that_hangs_or_cannot_start_is_502(
    ran: FakeRun, error: Exception
) -> None:
    ran.error = error

    with pytest.raises(CommandError) as failed:
        judge.review(NO_SECRETS, None)

    assert failed.value.status == HTTPStatus.BAD_GATEWAY


# --- the requests ---------------------------------------------------------------------


def test_both_pages_share_one_look_and_link_to_each_other(
    server: ConsoleServer,
) -> None:
    pages = [ask(server, path) for path in ("/", "/review")]

    for status, headers, page in pages:
        assert status == 200
        assert_guarded(headers)
        assert "script-src 'nonce-" in headers["Content-Security-Policy"]
        assert 'href="/review"' in page and 'href="/"' in page
        assert "--accent" in page and "async function post(" in page
        assert "__" not in re.sub(r"[A-Za-z0-9_-]{24,}", "", page)


def test_the_review_page_holds_nothing_unsafe_or_blocked(
    server: ConsoleServer,
) -> None:
    _, _, page = ask(server, "/review")

    assert server.token in page
    assert not re.search(
        r"innerHTML|outerHTML|insertAdjacentHTML|document\.write", page
    )
    assert " style=" not in page and re.search(r"\son[a-z]+=", page) is None
    assert re.search(r"https?://\w|url\(|@import|<link", page) is None
    assert re.search(r"<(script|style)>", page) is None


def test_the_state_and_a_save_go_through_the_api(
    server: ConsoleServer,
) -> None:
    asked: list[object] = []

    def review(save: dict[str, Any] | None) -> dict[str, Any]:
        asked.append(save)
        return {"queue": ["<b>"]}

    server.review = review

    assert ask(server, "/api/review")[2] == {"queue": ["<b>"]}
    assert post(server, "/api/review", SAVE) == (200, {"queue": ["<b>"]})
    assert asked == [None, SAVE]


@pytest.mark.parametrize(
    ("headers", "expected"),
    [
        ({"X-Console-Token": "wrong"}, 403),
        ({"Host": "evil.example"}, 403),
        ({"Content-Type": "text/plain"}, 415),
        ({"Content-Length": "70000"}, 413),
    ],
)
def test_a_refused_save_never_reaches_the_command(
    server: ConsoleServer,
    ran: FakeRun,
    headers: dict[str, str],
    expected: int,
) -> None:
    server.review = lambda save: judge.review(NO_SECRETS, save)

    assert post(server, "/api/review", SAVE, **headers)[0] == expected
    assert ran.calls == []


def test_another_site_cannot_start_the_command(
    server: ConsoleServer,
    ran: FakeRun,
) -> None:
    server.review = lambda save: judge.review(NO_SECRETS, save)
    sent = {"Sec-Fetch-Site": "cross-site"}

    assert ask(server, "/api/review", headers=sent)[0] == 403
    assert ran.calls == []


def test_a_refusal_keeps_its_status_and_reason(
    server: ConsoleServer,
    ran: FakeRun,
) -> None:
    server.review = lambda save: judge.review(NO_SECRETS, save)
    ran.done = subprocess.CompletedProcess([], 7, "", "crawler eval judge: changed\n")

    status, body = post(server, "/api/review", SAVE)

    assert (status, body) == (409, {"error": "changed"})
