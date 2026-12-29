"""The loopback page and its requests (contracts/http-api.md).

Every request must name this address as its ``Host`` (DNS rebinding), and a change
also needs the token only the served page carries, sent in a header with a JSON body
(so another site cannot post it).
"""

from __future__ import annotations

import json
import logging
import re
import secrets
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, cast
from urllib.parse import parse_qs, urlsplit

from orchestration.console import kinds, views
from orchestration.console.engine import Engine
from orchestration.console.judge import JudgeError, ReviewJudge
from orchestration.console.paid import (
    Asked,
    BadPlan,
    JudgeRuns,
    NeedsApproval,
    Refused,
    checked_options,
    to_micro,
)
from orchestration.console.store import Run, Store

log = logging.getLogger(__name__)

HERE = Path(__file__).parent
PAGES = {"/": "page.html", "/review": "review.html"}
SHARED = {
    "__BASE_CSS__": "base.css",
    "__BASE_JS__": "base.js",
    "__PAID_JS__": "paid.js",
}
MAX_BODY = 64 * 1024
MAX_EXAMS = 200
_ID = r"(\d{1,12})"
_NO_FRAMES = "frame-ancestors 'none'"


class ConsoleServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(
        self,
        port: int,
        store: Store,
        engine: Engine,
        home: Path,
        review: ReviewJudge,
        judges: JudgeRuns,
    ) -> None:
        super().__init__(("127.0.0.1", port), Handler)
        self.store = store
        self.engine = engine
        self.home = home
        self.review = review
        self.judges = judges
        self.token = secrets.token_urlsafe(24)

    @property
    def port(self) -> int:
        return self.server_address[1]


class _Bad(Exception):
    def __init__(self, status: HTTPStatus, message: str) -> None:
        super().__init__(message)
        self.status = status


def _request_id(body: dict[str, Any]) -> str:
    request_id = body.get("request_id")
    if not isinstance(request_id, str) or not 0 < len(request_id) <= 100:
        raise _Bad(HTTPStatus.UNPROCESSABLE_ENTITY, "bad request_id")
    return request_id


def _asked(body: dict[str, Any]) -> Asked:
    fingerprint, approve = body.get("fingerprint"), body.get("approve", False)
    if not isinstance(fingerprint, str) or not isinstance(approve, bool):
        raise _Bad(HTTPStatus.UNPROCESSABLE_ENTITY, "check the cost first")
    shown = body.get("expected_usd")
    return Asked(
        allowance=to_micro(body.get("allowance_usd")),
        fingerprint=fingerprint,
        expected=None if shown is None else to_micro(shown, "the expected cost"),
        approve=approve,
    )


def _start_fields(body: dict[str, Any]) -> tuple[str, list[str], str]:
    kind, exams = body.get("kind"), body.get("exams", [])
    if not isinstance(kind, str):
        raise _Bad(HTTPStatus.UNPROCESSABLE_ENTITY, "kind is needed")
    request_id = _request_id(body)
    if not isinstance(exams, list) or len(exams) > MAX_EXAMS:
        raise _Bad(HTTPStatus.UNPROCESSABLE_ENTITY, "exams must be a list")
    if not all(isinstance(exam, str) for exam in exams):
        raise _Bad(HTTPStatus.UNPROCESSABLE_ENTITY, "exams must be names")
    return kind, exams, request_id


class Handler(BaseHTTPRequestHandler):
    # A client that sends half a body must not hold a thread for ever.
    timeout = 30

    @property
    def app(self) -> ConsoleServer:
        """The server, typed: only a ``ConsoleServer`` ever creates this handler."""
        return cast("ConsoleServer", self.server)

    def log_message(self, format: str, *args: Any) -> None:
        """Quiet: the page asks every second."""

    def _send(
        self, status: int, body: bytes, content_type: str, policy: str = _NO_FRAMES
    ) -> None:
        self.send_response(status)
        for name, value in (
            ("Content-Type", content_type),
            ("Content-Length", str(len(body))),
            ("Cache-Control", "no-store"),
            ("X-Content-Type-Options", "nosniff"),
            ("Referrer-Policy", "no-referrer"),
            ("X-Frame-Options", "DENY"),
            ("Content-Security-Policy", policy),
        ):
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, status: int, payload: object) -> None:
        text = json.dumps(payload, ensure_ascii=False).encode()
        self._send(status, text, "application/json; charset=utf-8")

    def send_error(
        self, code: int, message: str | None = None, explain: str | None = None
    ) -> None:
        """The library's own refusals (an unknown method) get the same headers."""
        self.close_connection = True
        self._json(code, {"error": HTTPStatus(code).phrase})

    def _answer(self, route: Any) -> None:
        port = self.app.port
        try:
            if self.headers.get("Host", "") not in (
                f"127.0.0.1:{port}",
                f"localhost:{port}",
            ):
                raise _Bad(HTTPStatus.FORBIDDEN, "unexpected Host header")
            route()
        except _Bad as error:
            self.close_connection = True
            self._json(error.status, {"error": str(error)})
        except NeedsApproval as error:
            plan = error.plan
            answer = {"error": str(error), "plan": plan.shown}
            self._json(HTTPStatus.CONFLICT, answer)
        except Refused as error:
            self._json(HTTPStatus.UNPROCESSABLE_ENTITY, {"error": str(error)})
        except BadPlan as error:
            self._json(HTTPStatus.BAD_GATEWAY, {"error": str(error)})
        except JudgeError as error:
            self._json(error.status, {"error": str(error)})
        except Exception:
            log.exception("request failed: %s", self.command)
            self._json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": "internal error"})

    def do_GET(self) -> None:
        self._answer(self._get)

    def do_POST(self) -> None:
        self._answer(self._post)

    def _get(self) -> None:
        url = urlsplit(self.path)
        app = self.app
        # Another site cannot read an answer, but each lookup would start a process.
        site = self.headers.get("Sec-Fetch-Site", "none")
        if url.path not in PAGES and site not in ("same-origin", "none"):
            raise _Bad(HTTPStatus.FORBIDDEN, "ask from the console's own page")
        if url.path in PAGES:
            self._page(PAGES[url.path])
        elif url.path == "/api/review":
            self._json(HTTPStatus.OK, app.review(None))
        elif url.path == "/api/state":
            view = views.state_view(app.store, app.engine, app.judges)
            self._json(HTTPStatus.OK, view)
        elif url.path == "/api/options":
            self._json(HTTPStatus.OK, views.options_view(app.engine))
        elif url.path == "/api/judge":
            judges = app.judges
            self._json(HTTPStatus.OK, judges.form())
        elif match := re.fullmatch(f"/api/runs/{_ID}", url.path):
            self._run(HTTPStatus.OK, int(match[1]))
        elif match := re.fullmatch(f"/reports/{_ID}", url.path):
            self._report(int(match[1]))
        elif match := re.fullmatch(f"/api/attempts/{_ID}/log", url.path):
            self._log(int(match[1]), parse_qs(url.query).get("from"))
        else:
            raise _Bad(HTTPStatus.NOT_FOUND, "not found")

    def _page(self, name: str) -> None:
        nonce = secrets.token_urlsafe(16)
        html = (HERE / name).read_text(encoding="utf-8")
        # Inlined, so the policy can go on refusing every file but the page itself.
        for mark, shared in SHARED.items():
            html = html.replace(mark, (HERE / shared).read_text(encoding="utf-8"))
        html = html.replace("__TOKEN__", self.app.token).replace("__NONCE__", nonce)
        policy = (
            f"default-src 'none'; style-src 'nonce-{nonce}'; "
            f"script-src 'nonce-{nonce}'; connect-src 'self'; "
            f"base-uri 'none'; form-action 'none'; {_NO_FRAMES}"
        )
        self._send(HTTPStatus.OK, html.encode(), "text/html; charset=utf-8", policy)

    def _found(self, run_id: int) -> Run:
        store = self.app.store
        run = store.run(run_id)
        if run is None:
            raise _Bad(HTTPStatus.NOT_FOUND, "no such run")
        return run

    def _run(self, status: int, run_id: int) -> None:
        app = self.app
        self._json(status, views.run_view(app.store, self._found(run_id), app.judges))

    def _report(self, run_id: int) -> None:
        """As plain text under a policy that loads and runs nothing."""
        judges = self.app.judges
        path = judges.report(self._found(run_id))
        if path is None:
            raise _Bad(HTTPStatus.NOT_FOUND, "this run has no report")
        policy = f"default-src 'none'; sandbox; {_NO_FRAMES}"
        self._send(
            HTTPStatus.OK, path.read_bytes(), "text/plain; charset=utf-8", policy
        )

    def _log(self, attempt_id: int, start: list[str] | None) -> None:
        app = self.app
        store = app.store
        attempt = store.attempt(attempt_id)
        if attempt is None:
            raise _Bad(HTTPStatus.NOT_FOUND, "no such attempt")
        if start and not start[0].isdigit():
            raise _Bad(HTTPStatus.UNPROCESSABLE_ENTITY, "from must be a number")
        offset = int(start[0]) if start else None
        view = views.log_view(app.home, attempt.log_file, offset)
        self._json(HTTPStatus.OK, view)

    def _body(self) -> dict[str, Any]:
        token = self.headers.get("X-Console-Token", "")
        expected = self.app.token
        if not secrets.compare_digest(token.encode(), expected.encode()):
            raise _Bad(HTTPStatus.FORBIDDEN, "bad token: reload the page")
        if self.headers.get("Content-Type", "").split(";")[0] != "application/json":
            raise _Bad(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, "send JSON")
        length = self.headers.get("Content-Length", "")
        # Counted first: int() itself fails on a number of thousands of digits.
        if not length.isdigit() or len(length) > 10 or int(length) > MAX_BODY:
            raise _Bad(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "bad length")
        try:
            body = json.loads(self.rfile.read(int(length)) or b"{}")
        except (ValueError, RecursionError):
            raise _Bad(HTTPStatus.BAD_REQUEST, "not JSON") from None
        if not isinstance(body, dict):
            raise _Bad(HTTPStatus.BAD_REQUEST, "send an object")
        return body

    def _start(self, body: dict[str, Any]) -> None:
        engine, judges = self.app.engine, self.app.judges
        if body.get("kind") == kinds.JUDGES:
            request_id = _request_id(body)
            run_id, created = judges.start(
                body.get("options"), _asked(body), request_id
            )
            engine.wake()
        else:
            run_id, created = engine.start_run(*_start_fields(body))
        self._run(HTTPStatus.CREATED if created else HTTPStatus.OK, run_id)

    def _plan(self, body: dict[str, Any]) -> object:
        judges = self.app.judges
        run_id = body.get("resume_run_id")
        if isinstance(run_id, int) and not isinstance(run_id, bool):
            self._found(run_id)
            return judges.plan_to_resume(run_id).shown
        if body.get("kind") != kinds.JUDGES:
            raise _Bad(HTTPStatus.UNPROCESSABLE_ENTITY, "only judge runs have a plan")
        return judges.plan(checked_options(body.get("options")), None).shown

    def _resume(self, run_id: int, body: dict[str, Any]) -> None:
        engine, judges = self.app.engine, self.app.judges
        self._found(run_id)
        try:
            judges.resume(run_id, _asked(body) if body else None)
        except Refused as error:
            raise _Bad(HTTPStatus.CONFLICT, str(error)) from None
        engine.wake()
        self._run(HTTPStatus.ACCEPTED, run_id)

    def _post(self) -> None:
        body = self._body()
        engine = self.app.engine
        if self.path == "/api/runs":
            self._start(body)
        elif self.path == "/api/plan":
            self._json(HTTPStatus.OK, {"plan": self._plan(body)})
        elif match := re.fullmatch(f"/api/runs/{_ID}/resume", self.path):
            self._resume(int(match[1]), body)
        elif match := re.fullmatch(f"/api/runs/{_ID}/cancel", self.path):
            if not engine.cancel(int(match[1])):
                raise _Bad(HTTPStatus.CONFLICT, "this run has already ended")
            self._json(HTTPStatus.OK, {})
        elif self.path == "/api/queue/continue":
            try:
                engine.continue_queue()
            except Refused as error:
                raise _Bad(HTTPStatus.CONFLICT, str(error)) from None
            self._json(HTTPStatus.OK, {})
        elif self.path == "/api/review":
            self._json(HTTPStatus.OK, self.app.review(body))
        else:
            raise _Bad(HTTPStatus.NOT_FOUND, "not found")
