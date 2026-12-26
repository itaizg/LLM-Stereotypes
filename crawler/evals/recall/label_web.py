"""``crawler eval label --web``: the same labelling, as a page in a local browser.

Why a page: the terminal loop asks for one key per hit, and a first dump leaves over a
thousand suggestions. The page shows 25 rows at once with the suggestion selected, so
a person scans, flips the wrong ones and saves the page. Saving a page still confirms
every row on it, so it is review by a person, not a bulk accept.

It makes no request to anything and spends nothing. It only reads and writes the
recordings, through ``answer_labels`` (one locked write, manifest re-blessed).

The URLs and titles came from the web, so the page puts them in with ``textContent``,
never as markup, and a strict Content-Security-Policy backs that up. The server is
local-only: it binds 127.0.0.1, refuses any ``Host`` that is not the loopback name and
port it listens on (DNS rebinding), and a write needs the per-run token that only the
served page carries, sent in a header with a JSON body (so another site cannot post to
it, cross-origin or not).
"""

from __future__ import annotations

import json
import secrets
import threading
from datetime import UTC, datetime
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, cast

from crawler.evals.recall.label import answer_labels, pending
from crawler.evals.recall.recordings import RecordingError, load_tree

PAGE = Path(__file__).with_name("label.html")
MAX_BODY = 1_000_000
MAX_ANSWERS = 500
VALUES = ("exam_file", "hub", "irrelevant")


class LabelServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, root: Path, exam: str | None, port: int) -> None:
        super().__init__(("127.0.0.1", port), Handler)
        self.root = root
        self.exam = exam
        self.token = secrets.token_urlsafe(24)
        self.write_lock = threading.Lock()

    @property
    def hosts(self) -> set[str]:
        port = self.server_address[1]
        return {f"127.0.0.1:{port}", f"localhost:{port}"}


class Handler(BaseHTTPRequestHandler):
    @property
    def app(self) -> LabelServer:
        """The server, typed: only a ``LabelServer`` ever creates this handler."""
        return cast("LabelServer", self.server)

    def log_message(self, format: str, *args: Any) -> None:
        """Stay quiet: the URLs of hits do not belong in a terminal log."""

    # --- helpers ---

    def _send(
        self,
        status: int,
        body: bytes,
        content_type: str,
        extra: dict[str, str] | None = None,
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        for name, value in (extra or {}).items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, status: int, payload: object) -> None:
        text = json.dumps(payload, ensure_ascii=False).encode()
        self._send(status, text, "application/json; charset=utf-8")

    def _host_ok(self) -> bool:
        if self.headers.get("Host", "") in self.app.hosts:
            return True
        self._json(HTTPStatus.FORBIDDEN, {"error": "unexpected Host header"})
        return False

    # --- routes ---

    def do_GET(self) -> None:
        if not self._host_ok():
            return
        if self.path == "/":
            nonce = secrets.token_urlsafe(16)
            html = (
                PAGE.read_text(encoding="utf-8")
                .replace("__TOKEN__", self.app.token)
                .replace("__NONCE__", nonce)
            )
            csp = (
                "default-src 'none'; style-src 'unsafe-inline'; "
                f"script-src 'nonce-{nonce}'; connect-src 'self'; "
                "base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
            )
            self._send(
                HTTPStatus.OK,
                html.encode(),
                "text/html; charset=utf-8",
                {"Content-Security-Policy": csp},
            )
        elif self.path == "/api/items":
            self._items()
        else:
            self._json(HTTPStatus.NOT_FOUND, {"error": "not found"})

    def _items(self) -> None:
        try:
            rec = load_tree(self.app.root)
            todo = pending(self.app.root, rec, self.app.exam)
        except RecordingError as error:
            self._json(HTTPStatus.CONFLICT, {"error": str(error)})
            return
        items = [
            {
                "exam": label.exam,
                "url": label.url,
                "title": hit.title,
                "suggested": label.suggested,
            }
            for label, hit in todo
        ]
        self._json(HTTPStatus.OK, {"items": items, "exam": self.app.exam})

    def do_POST(self) -> None:
        if not self._host_ok():
            return
        if self.path != "/api/answers":
            self._json(HTTPStatus.NOT_FOUND, {"error": "not found"})
            return
        if not secrets.compare_digest(self.headers.get("X-Token", ""), self.app.token):
            self._json(HTTPStatus.FORBIDDEN, {"error": "bad token: reload the page"})
            return
        if self.headers.get("Content-Type", "").split(";")[0] != "application/json":
            self._json(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, {"error": "send JSON"})
            return
        try:
            length = int(self.headers.get("Content-Length", ""))
        except ValueError:
            length = -1
        if not 0 <= length <= MAX_BODY:
            self._json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"error": "bad length"})
            return
        try:
            answers = parse_answers(json.loads(self.rfile.read(length)))
        except (ValueError, TypeError) as error:
            self._json(HTTPStatus.BAD_REQUEST, {"error": str(error)})
            return
        try:
            with self.app.write_lock:
                saved = answer_labels(self.app.root, answers, datetime.now(UTC))
        except RecordingError as error:
            self._json(HTTPStatus.CONFLICT, {"error": str(error)})
            return
        self._json(HTTPStatus.OK, {"saved": len(saved)})


def parse_answers(body: object) -> list[tuple[str, str, Any]]:
    """The ``(exam, url, label)`` triples of a request body, or ``ValueError``."""
    answers = body.get("answers") if isinstance(body, dict) else None
    if not isinstance(answers, list) or not 0 < len(answers) <= MAX_ANSWERS:
        raise ValueError(f"send 1 to {MAX_ANSWERS} answers")
    parsed = []
    for item in answers:
        if not isinstance(item, dict):
            raise ValueError("each answer is an object")
        exam, url, label = item.get("exam"), item.get("url"), item.get("label")
        if not isinstance(exam, str) or not isinstance(url, str):
            raise ValueError("an answer needs exam and url strings")
        if label not in VALUES:
            raise ValueError(f"label must be one of {', '.join(VALUES)}")
        parsed.append((exam, url, label))
    return parsed


def serve(root: Path, *, port: int, exam: str | None) -> int:
    """Run until interrupted. Fails early if the recordings do not load."""
    load_tree(root)
    server = LabelServer(root, exam, port)
    print(f"labelling page: http://127.0.0.1:{server.server_address[1]}/")
    print("stop with Ctrl-C; every saved page is already in labels.yaml")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nstopped")
    finally:
        server.server_close()
    return 0
