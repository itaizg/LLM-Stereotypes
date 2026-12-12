"""The labelling page: served locally, escaped, token-guarded, one locked write."""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from collections.abc import Iterator
from pathlib import Path

import pytest
from recall_fixtures import label, put, queries, search, url, write

from crawler.evals.recall.label import read_labels
from crawler.evals.recall.label_web import LabelServer
from crawler.evals.recall.recordings import Recordings, verify_manifest

A, B, C = (url(n) for n in "abc")


class Site:
    def __init__(self, root: Path, server: LabelServer) -> None:
        self.root = root
        self.server = server
        self.base = f"http://127.0.0.1:{server.server_address[1]}"

    def call(
        self,
        path: str,
        body: object | None = None,
        *,
        headers: dict[str, str] | None = None,
    ) -> tuple[int, dict[str, object] | str, dict[str, str]]:
        data = None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(self.base + path, data=data)
        if data is not None:
            request.add_header("Content-Type", "application/json")
            request.add_header("X-Token", self.server.token)
        for name, value in (headers or {}).items():
            request.add_header(name, value)
        try:
            with urllib.request.urlopen(request) as response:
                status, raw, head = response.status, response.read(), response.headers
        except urllib.error.HTTPError as error:
            status, raw, head = error.code, error.read(), error.headers
        text = raw.decode()
        parsed = json.loads(text) if "json" in head.get("Content-Type", "") else text
        return status, parsed, dict(head)


@pytest.fixture
def site(tmp_path: Path) -> Iterator[Site]:
    rec = Recordings(queries=queries("sat-01"))
    put(rec, search("sat-01", "tavily", 1, [A, B, C]))
    rec.labels = [
        label("sat", A, "exam_file", confirmed=False),
        label("sat", B, "hub", confirmed=False),
        label("sat", C, "irrelevant", confirmed=True),
    ]
    write(tmp_path, rec)
    server = LabelServer(tmp_path, None, 0)
    thread = threading.Thread(
        target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True
    )
    thread.start()
    yield Site(tmp_path, server)
    server.shutdown()
    server.server_close()


def test_the_page_carries_the_token_and_a_strict_csp(site: Site) -> None:
    status, page, head = site.call("/")
    assert status == 200 and isinstance(page, str)
    assert site.server.token in page and "__TOKEN__" not in page
    csp = head["Content-Security-Policy"]
    assert "default-src 'none'" in csp and "script-src 'nonce-" in csp
    nonce = csp.split("script-src 'nonce-")[1].split("'")[0]
    assert f'nonce="{nonce}"' in page
    assert "innerHTML" not in page  # hit text only ever goes in as text


def test_only_the_unconfirmed_labels_are_listed(site: Site) -> None:
    status, data, _ = site.call("/api/items")
    assert status == 200 and isinstance(data, dict)
    assert [(i["url"], i["suggested"]) for i in data["items"]] == [  # type: ignore[union-attr]
        (A, "exam_file"),
        (B, "hub"),
    ]


def test_saving_a_page_confirms_every_row_and_keeps_the_manifest_valid(
    site: Site,
) -> None:
    body = {
        "answers": [
            {"exam": "sat", "url": A, "label": "exam_file"},
            {"exam": "sat", "url": B, "label": "irrelevant"},
        ]
    }
    status, data, _ = site.call("/api/answers", body)
    assert (status, data) == (200, {"saved": 2})
    saved = {x.url: x for x in read_labels(site.root)}
    assert all(saved[u].confirmed for u in (A, B))
    assert (saved[B].label, saved[B].suggested) == ("irrelevant", "hub")
    verify_manifest(site.root)
    assert site.call("/api/items")[1]["items"] == []  # type: ignore[index]


def test_a_write_without_the_token_is_refused_and_changes_nothing(site: Site) -> None:
    before = (site.root / "labels.yaml").read_bytes()
    request = urllib.request.Request(
        site.base + "/api/answers",
        data=json.dumps(
            {"answers": [{"exam": "sat", "url": A, "label": "hub"}]}
        ).encode(),
        headers={"Content-Type": "application/json"},
    )
    with pytest.raises(urllib.error.HTTPError) as refused:
        urllib.request.urlopen(request)
    assert refused.value.code == 403
    assert (site.root / "labels.yaml").read_bytes() == before


def test_a_foreign_host_header_is_refused(site: Site) -> None:
    status, _, _ = site.call("/api/items", headers={"Host": "evil.example"})
    assert status == 403


def test_a_form_post_is_refused(site: Site) -> None:
    request = urllib.request.Request(
        site.base + "/api/answers",
        data=b"answers=1",
        headers={
            "Content-Type": "application/x-www-form-urlencoded",
            "X-Token": site.server.token,
        },
    )
    with pytest.raises(urllib.error.HTTPError) as refused:
        urllib.request.urlopen(request)
    assert refused.value.code == 415


@pytest.mark.parametrize(
    "body",
    [
        {"answers": []},
        {"answers": [{"exam": "sat", "url": A, "label": "maybe"}]},
        {"answers": [{"exam": "sat", "url": A}]},
        {"answers": ["x"]},
        {"nope": 1},
    ],
)
def test_a_malformed_answer_is_a_400(site: Site, body: dict[str, object]) -> None:
    assert site.call("/api/answers", body)[0] == 400


def test_one_unknown_url_rejects_the_whole_page_and_writes_nothing(site: Site) -> None:
    before = (site.root / "labels.yaml").read_bytes()
    body = {
        "answers": [
            {"exam": "sat", "url": A, "label": "hub"},
            {"exam": "sat", "url": url("zzz"), "label": "hub"},
        ]
    }
    status, data, _ = site.call("/api/answers", body)
    assert status == 409 and "no label" in str(data)
    assert (site.root / "labels.yaml").read_bytes() == before


def test_a_hand_edited_tree_is_refused_not_overwritten(site: Site) -> None:
    (site.root / "queries.yaml").write_text("tampered\n")
    body = {"answers": [{"exam": "sat", "url": A, "label": "hub"}]}
    assert site.call("/api/answers", body)[0] == 409


def test_unknown_paths_are_404(site: Site) -> None:
    assert site.call("/etc/passwd")[0] == 404
    assert site.call("/api/answers", None)[0] == 404  # GET is not a route


def test_a_recording_changed_after_the_dump_is_refused_not_served(site: Site) -> None:
    path = site.root / "search" / "sat-01.tavily.p1.json"
    data = json.loads(path.read_text())
    data["hits"][0]["title"] = "\x1b[31m<script>alert(1)</script>"
    path.write_text(json.dumps(data))
    status, body, _ = site.call("/api/items")
    assert status == 409 and "manifest" in str(body).lower()
