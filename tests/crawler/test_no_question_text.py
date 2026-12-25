"""No exam question text in crawler code, fixtures or outputs (SC-009, FR-020).

The corpus guard (``pipeline.corpus``) fingerprints the dataset's question text. The
crawler's package and test fixtures, and the tickets and trace a replay writes, must
not match it. The replay eval separately checks its synthetic stems never leave a run.
"""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Iterator
from pathlib import Path

import yaml
from probe_store import ProbeStore

from crawler.config import RunConfig
from crawler.evals.recall.recordings import has_secret
from crawler.evals.replay import load_fixtures, run_replay
from pipeline.corpus import scan

REPO = Path(__file__).resolve().parents[2]


def corpus_hits(paths: list[Path]) -> list[str]:
    roots = [p.resolve().as_posix() for p in paths]
    return [
        hit.path
        for hit in scan(REPO, paths)
        if hit.kind == "corpus_text"
        and any(
            (REPO / hit.path).resolve().as_posix().startswith(r)
            or hit.path.startswith(r)
            for r in roots
        )
    ]


def test_crawler_code_and_fixtures_hold_no_corpus_text() -> None:
    assert corpus_hits([REPO / "crawler", REPO / "tests" / "crawler"]) == []


def test_replay_outputs_hold_no_corpus_text(
    crawler_db: ProbeStore, tmp_path: Path
) -> None:
    report = asyncio.run(
        run_replay(
            load_fixtures(Path(__file__).parent / "fixtures" / "replay"),
            crawler_db,
            RunConfig(run_id="cr_20261123T101500_a3f9"),
        )
    )
    out = tmp_path / "outputs"
    out.mkdir()
    (out / "tickets.json").write_text(
        json.dumps([t.model_dump(mode="json") for t in report.tickets]),
        encoding="utf-8",
    )
    (out / "trace.jsonl").write_text(report.trace, encoding="utf-8")
    assert corpus_hits([out]) == []


# --- the recordings tree (spec 005, FR-021) -------------------------------------

DUMPS = REPO / "crawler" / "evals" / "dumps"
_URL = re.compile(r"https?://[^\s\"'<>\\)\]]+")
# Keys that would hold page text or question text. A recording has none of them.
_TEXT_KEYS = frozenset(
    {"snippet", "content", "text", "body", "raw_content", "excerpt", "stem", "choices"}
)


def _dump_files() -> list[Path]:
    return [
        p
        for p in sorted(DUMPS.rglob("*"))
        if p.is_file() and p.suffix in {".json", ".jsonl", ".yaml"}
    ]


def _keys(node: object) -> Iterator[str]:
    if isinstance(node, dict):
        for key, value in node.items():
            yield str(key)
            yield from _keys(value)
    elif isinstance(node, list):
        for item in node:
            yield from _keys(item)


def _parse(path: Path) -> list[object]:
    text = path.read_text(encoding="utf-8")
    if path.suffix == ".yaml":
        return [yaml.safe_load(text)]
    if path.suffix == ".jsonl":
        return [json.loads(line) for line in text.splitlines() if line.strip()]
    return [json.loads(text)]


def test_dumps_hold_no_corpus_text() -> None:
    assert corpus_hits([DUMPS]) == []


def test_dumps_have_no_text_fields() -> None:
    for path in _dump_files():
        if path.name in {"queries.yaml", "baseline.json"}:
            continue  # query text is the search string, not page text
        for node in _parse(path):
            assert not set(_keys(node)) & _TEXT_KEYS, path.name


def test_dumps_have_no_secret_urls() -> None:
    for path in _dump_files():
        for url in _URL.findall(path.read_text(encoding="utf-8")):
            assert not has_secret(url), f"{path.name}: {url}"


def test_secret_check_catches_a_leaky_url() -> None:
    assert has_secret("https://u:p@a.example/x.pdf")
    assert has_secret("https://a.example/x.pdf?X-Amz-Signature=1")
    assert not has_secret("https://a.example/x.pdf?page=2")
