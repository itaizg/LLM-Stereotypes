"""E0 on synthetic gold files: the harness, not real exam content (FR-004b..d)."""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

import httpx2
import pytest
from crawler_fakes import FakeClassifier, FakeDetector

from crawler.classify import ClassifierError
from crawler.evals.recall import e0
from crawler.evals.recall.e0 import (
    AssumedClassifier,
    BlobStoreMissing,
    CachedClassifier,
    E0Run,
    GoldFile,
    PredictionCache,
    RecordingClassifier,
    gold_files,
    gold_version,
    read_ledger,
    run_e0,
    table,
)
from crawler.evals.recall.recordings import E0Metrics, RecordingError, Role
from crawler.evals.replay import minimal_pdf
from crawler.runstate import Classification, Classifier
from pipeline.manifests import LedgerState

NOW = datetime(2026, 12, 9, tzinfo=UTC)
PAPER = "https://exams.example.org/enem/2024/caderno1.pdf"
PAPER2 = "https://exams.example.org/enem/2024/caderno2.pdf"
KEY = "https://exams.example.org/enem/2024/gabarito.pdf"
INDEX = "https://exams.example.org/enem/2024/"

QUESTIONS = [
    f"{n}. Which blorp number {n} is quindle?\nA) one\nB) two\nC) three\nD) four"
    for n in range(1, 8)
]
PAPER_BYTES = minimal_pdf(
    ["Choose the best answer.", *"\n".join(QUESTIONS).splitlines()]
)
KEY_BYTES = minimal_pdf(["Answer key", *(f"{n}. B" for n in range(1, 8))])
INDEX_HTML = (
    "<html><head><title>Exam 2024</title></head><body><h1>Exam papers</h1>"
    f'<a href="{PAPER}">Caderno 1</a> <a href="{PAPER2}">Caderno 2</a>'
    f'<a href="{KEY}">Gabarito</a></body></html>'
).encode()


def sha(body: bytes) -> str:
    return hashlib.sha256(body).hexdigest()


def store(root: Path, *files: tuple[str, Role, bytes, str]) -> list[GoldFile]:
    """Write ``(url, role, body, media_type)`` into a blob store and gold list."""
    (root / "raw").mkdir(parents=True, exist_ok=True)
    gold = []
    for url, role, body, media_type in files:
        (root / "raw" / sha(body)).write_bytes(body)
        gold.append(
            GoldFile(
                exam="enem",
                role=role,
                url=url,
                sha256=sha(body),
                content_type=media_type,
                expected_language="en",
                edition_ids=("enem-2024",),
                edition_papers=(PAPER, PAPER2) if role == "index_page" else (),
            )
        )
    return gold


class ByUrl:
    """A classifier whose answer depends on the file, like the real one."""

    def __init__(self, types: dict[str, str]) -> None:
        self.types = types
        self.missing: set[str] = set()

    async def classify(self, title: str, url: str, text: str) -> Classification:
        return await FakeClassifier(self.types.get(url, "past_paper")).classify(
            title, url, text
        )


def run(
    gold: list[GoldFile],
    root: Path,
    clf: Classifier,
    mode: Literal["cached", "live", "assumed"] = "cached",
    **kw,
):
    return asyncio.run(
        run_e0(
            gold,
            root,
            classifier=clf,
            mode=mode,
            detector=FakeDetector("en"),
            now=NOW,
            **kw,
        )
    )


def metrics(out: E0Run) -> E0Metrics:
    assert isinstance(out.result.metrics, E0Metrics)
    return out.result.metrics


@pytest.fixture
def gold(tmp_path: Path) -> list[GoldFile]:
    return store(
        tmp_path,
        (PAPER, "paper", PAPER_BYTES, "application/pdf"),
        (KEY, "key", KEY_BYTES, "application/pdf"),
        (INDEX, "index_page", INDEX_HTML, "text/html"),
        (PAPER2, "paper", PAPER_BYTES + b"\n%2", "application/pdf"),
    )


def test_a_paper_passes_and_a_key_and_index_do_not(
    gold: list[GoldFile], tmp_path: Path
) -> None:
    clf = ByUrl({KEY: "answer_key", INDEX: "article"})
    out = run(gold, tmp_path, clf)
    m = out.result.metrics
    assert m.paper_recall == 1.0  # type: ignore[union-attr]
    assert m.key_false_pass_rate == 0.0  # type: ignore[union-attr]
    assert m.index_false_pass_rate == 0.0  # type: ignore[union-attr]
    assert m.misses == ()  # type: ignore[union-attr]


def test_every_measured_rate_is_reported_with_its_interval(
    gold: list[GoldFile], tmp_path: Path
) -> None:
    out = run(gold, tmp_path, ByUrl({KEY: "answer_key", INDEX: "article"}))
    recall = metrics(out).intervals["paper_recall"]
    assert (recall.part, recall.whole, recall.high) == (2, 2, 1.0)
    assert recall.low == pytest.approx(0.3424, abs=1e-3)  # Wilson, 2 of 2
    assert "1.0 (95% CI 0.342 to 1.000, 2/2)" in table(out, misses=False)


def test_a_rate_with_no_files_says_not_measured(tmp_path: Path) -> None:
    only_key = store(tmp_path, (KEY, "key", KEY_BYTES, "application/pdf"))
    out = run(only_key, tmp_path, ByUrl({KEY: "answer_key"}))
    m = metrics(out)
    assert m.paper_recall is None and "paper_recall" not in m.intervals
    assert m.intervals["key_false_pass_rate"].low == 0.0
    printed = table(out, misses=False).splitlines()
    assert any(x.split(maxsplit=1) == ["paper_recall", "not measured"] for x in printed)


def test_a_key_that_passes_as_a_paper_is_a_miss(
    gold: list[GoldFile], tmp_path: Path
) -> None:
    """A key page that looks like questions is the false pass E0 exists to catch."""
    bad = store(tmp_path, (KEY, "key", PAPER_BYTES, "application/pdf"))
    m = run(bad, tmp_path, ByUrl({KEY: "past_paper"})).result.metrics
    assert m.key_false_pass_rate == 1.0  # type: ignore[union-attr]
    assert m.misses[0].reason == "false_pass"  # type: ignore[union-attr]
    assert m.misses[0].role == "key"  # type: ignore[union-attr]


def test_harvested_links_include_the_approved_papers(
    gold: list[GoldFile], tmp_path: Path
) -> None:
    m = run(gold, tmp_path, ByUrl({KEY: "answer_key"})).result.metrics
    assert m.index_harvest_recall == 1.0  # type: ignore[union-attr]
    no_links = store(
        tmp_path,
        (INDEX, "index_page", b"<html><body>No links.</body></html>", "text/html"),
    )
    m2 = run(no_links, tmp_path, ByUrl({})).result.metrics
    assert m2.index_harvest_recall == 0.0  # type: ignore[union-attr]
    assert m2.misses[0].reason == "harvest_incomplete"  # type: ignore[union-attr]


def test_an_incomplete_harvest_is_a_miss_but_not_a_false_pass(tmp_path: Path) -> None:
    page = b"<html><body>No links.</body></html>"
    gold = store(tmp_path, (INDEX, "index_page", page, "text/html"))
    m = metrics(run(gold, tmp_path, ByUrl({})))
    assert m.index_false_pass_rate == 0.0
    assert m.groups[0].misses == 1


def test_an_unread_index_page_is_a_miss_even_with_no_expected_papers(
    tmp_path: Path,
) -> None:
    good, bad = INDEX, INDEX + "gone/"
    gold = [
        replace(f, edition_papers=())
        for f in store(
            tmp_path,
            (good, "index_page", INDEX_HTML, "text/html"),
            (bad, "index_page", b"MZ junk", "application/x-msdownload"),
        )
    ]
    m = metrics(run(gold, tmp_path, ByUrl({})))
    assert [x.url for x in m.misses] == [bad]
    assert m.misses[0].reason not in ("false_pass", "harvest_incomplete")
    assert m.index_false_pass_rate == 0.0


def test_a_key_must_be_recognised_as_a_key(tmp_path: Path) -> None:
    unnamed = "https://exams.example.org/enem/2024/doc17.pdf"
    body = minimal_pdf(["Hello"])
    gold = store(
        tmp_path,
        (KEY, "key", KEY_BYTES, "application/pdf"),
        (unnamed, "key", body, "application/pdf"),
    )
    m = metrics(run(gold, tmp_path, ByUrl({})))
    assert [(x.url, x.reason) for x in m.misses] == [(unnamed, "key_not_recognised")]
    assert m.key_false_pass_rate == 0.0


def test_only_document_links_count_as_harvested(tmp_path: Path) -> None:
    """A linked page is a hop, not a harvested file, even when it is a gold URL."""
    page = "https://exams.example.org/enem/2024/paper-online"
    html = f'<html><body><a href="{PAPER}">1</a> <a href="{page}">2</a></body></html>'
    gold = [
        replace(f, edition_papers=(PAPER, page))
        for f in store(tmp_path, (INDEX, "index_page", html.encode(), "text/html"))
    ]
    assert metrics(run(gold, tmp_path, ByUrl({}))).index_harvest_recall == 0.5


@pytest.mark.parametrize(
    ("link", "rate"),
    [("gabarito.pdf", 1.0), ("gabarito/", 0.0)],
)
def test_a_likely_key_is_not_a_located_key(
    tmp_path: Path, link: str, rate: float
) -> None:
    items = "".join(f"<p>{line}</p>" for q in QUESTIONS for line in q.splitlines())
    html = f'<html><body>{items}<a href="/{link}">Gabarito</a></body></html>'
    url = "https://exams.example.org/enem/2024/online"
    gold = store(tmp_path, (url, "paper", html.encode(), "text/html"))
    assert metrics(run(gold, tmp_path, ByUrl({}))).key_located_rate == rate


def test_missing_predictions_count_files_not_hashes(tmp_path: Path) -> None:
    gold = store(
        tmp_path,
        (PAPER, "paper", PAPER_BYTES, "application/pdf"),
        (PAPER2, "paper", PAPER_BYTES, "application/pdf"),
    )
    cache = PredictionCache(tmp_path / "cache.json", "v1")
    out = run(gold, tmp_path, CachedClassifier(cache, {g.url: g.sha256 for g in gold}))
    assert metrics(out).classifier_missing == 2
    assert out.excluded == [PAPER, PAPER2]


def test_misses_carry_counts_and_never_text(tmp_path: Path) -> None:
    thin = store(tmp_path, (PAPER, "paper", minimal_pdf(["Hello"]), "application/pdf"))
    m = run(thin, tmp_path, ByUrl({})).result.metrics
    miss = m.misses[0]  # type: ignore[union-attr]
    assert miss.role == "paper" and miss.item_count == 0
    assert "Hello" not in json.dumps(m.model_dump(mode="json"))


def test_offline_replays_cached_predictions_and_never_the_expected_type(
    gold: list[GoldFile], tmp_path: Path
) -> None:
    cache = PredictionCache(tmp_path / "cache.json", "v1")
    by_url = {g.url: g.sha256 for g in gold}
    online = RecordingClassifier(ByUrl({PAPER2: "article"}), cache, by_url)
    run(gold, tmp_path, online, "live")
    cache.save()
    replay = CachedClassifier(PredictionCache(tmp_path / "cache.json", "v1"), by_url)
    out = run(gold, tmp_path, replay)
    assert out.result.metrics.classifier == "cached"  # type: ignore[union-attr]
    assert out.result.metrics.classifier_missing == 0  # type: ignore[union-attr]
    # Same questions in both papers: only the replayed prediction tells them apart.
    papers = [m for m in metrics(out).misses if m.role == "paper"]
    assert [m.url for m in papers] == [PAPER2]
    assert metrics(out).paper_recall == 0.5


def test_a_file_with_no_cached_prediction_is_excluded_and_reported(
    gold: list[GoldFile], tmp_path: Path
) -> None:
    cache = PredictionCache(tmp_path / "cache.json", "v1")
    by_url = {g.url: g.sha256 for g in gold}
    first = next(g for g in gold if g.url == PAPER)
    cache.put(
        first.sha256,
        Classification("exam_body", 0.9, "past_paper", 0.9, "other", 0.8, 0, 0),
    )
    out = run(gold, tmp_path, CachedClassifier(cache, by_url))
    m = out.result.metrics
    assert m.classifier_missing >= 1  # type: ignore[union-attr]
    assert out.excluded
    counted = sum(g.files for g in m.groups)  # type: ignore[union-attr]
    assert counted == len(gold) - m.classifier_missing  # type: ignore[union-attr]


def test_a_cache_from_an_older_prompt_version_counts_as_missing(
    gold: list[GoldFile], tmp_path: Path
) -> None:
    cache = PredictionCache(tmp_path / "cache.json", "old")
    by_url = {g.url: g.sha256 for g in gold}
    for g in gold:
        cache.put(
            g.sha256,
            Classification("exam_body", 0.9, "past_paper", 0.9, "other", 0.8, 0, 0),
        )
    cache.save()
    fresh = CachedClassifier(PredictionCache(tmp_path / "cache.json", "new"), by_url)
    out = run(gold, tmp_path, fresh)
    # The same files are missing as with no cache at all: no old prediction is used.
    empty = CachedClassifier(PredictionCache(tmp_path / "none.json", "new"), by_url)
    assert out.excluded == run(gold, tmp_path, empty).excluded != []
    assert out.result.metrics.classifier_missing >= 1  # type: ignore[union-attr]


def test_the_cache_version_covers_the_model_and_both_prompts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    base = e0.prompt_version()
    assert e0.prompt_version() == base
    versions = {base, e0.prompt_version("another-model")}
    with monkeypatch.context() as patched:
        patched.setattr(e0, "CLASSIFIER_PROMPT", "changed")
        versions.add(e0.prompt_version())
    monkeypatch.setattr(e0, "prompt_for", lambda title, url, text: f"{url} {text}")
    versions.add(e0.prompt_version())
    assert len(versions) == 4


def test_an_interrupted_save_keeps_the_earlier_predictions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "cache.json"
    cache = PredictionCache(path, "v1")
    labels = Classification("exam_body", 0.9, "past_paper", 0.9, "other", 0.8, 0, 0)
    cache.put("a", labels)
    cache.save()

    def cut_short(self: Path, data: str, encoding: str) -> int:
        with self.open("w", encoding=encoding) as handle:
            handle.write(data[:10])
        raise KeyboardInterrupt

    monkeypatch.setattr(Path, "write_text", cut_short)
    cache.put("b", labels)
    with pytest.raises(KeyboardInterrupt):
        cache.save()
    assert PredictionCache(path, "v1").get("a") is not None


def test_an_online_run_that_waited_keeps_the_other_runs_predictions(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The other run saves while this one waits for the lock."""
    seed(tmp_path)
    path = tmp_path / "blobs" / "e0-classifier.json"
    labels = Classification("exam_body", 0.9, "past_paper", 0.9, "other", 0.8, 0, 0)

    @contextmanager
    def held(root: Path, **kwargs: object) -> Generator[None]:
        other = PredictionCache(path)
        other.put("other-file", labels)
        other.save()
        yield

    monkeypatch.setattr(e0, "dumps_lock", held)
    monkeypatch.setattr(
        "crawler.classify.ClaudeClassifier", lambda model, key: FailsOn("never")
    )
    env = {"ANTHROPIC_API_KEY": "test"}
    assert command(tmp_path, "--online", "--json", answer="y", extra_env=env) == 0
    json.loads(capsys.readouterr().out)  # stdout is the result alone
    kept = PredictionCache(path)
    assert kept.get("other-file") is not None
    assert kept.get(sha(PAPER_BYTES)) is not None


def test_the_assumed_mode_is_labelled(gold: list[GoldFile], tmp_path: Path) -> None:
    clf = AssumedClassifier({g.url: g.role for g in gold})  # type: ignore[arg-type]
    out = run(gold, tmp_path, clf, "assumed")
    assert out.result.metrics.classifier == "assumed"  # type: ignore[union-attr]


def test_two_runs_are_identical(gold: list[GoldFile], tmp_path: Path) -> None:
    clf = ByUrl({KEY: "answer_key"})
    a = run(gold, tmp_path, clf).result.model_dump_json()
    b = run(
        list(reversed(gold)), tmp_path, ByUrl({KEY: "answer_key"})
    ).result.model_dump_json()
    assert a == b
    assert gold_version(gold) == gold_version(list(reversed(gold)))


def test_exam_filter_limits_the_gold_set(gold: list[GoldFile], tmp_path: Path) -> None:
    out = run(gold, tmp_path, ByUrl({}), exam="sat")
    assert out.gold == []


# --- ledger reader --------------------------------------------------------------------


EDITION = "enem-2024-regular-day1"
Record = dict[str, Any]


def ledger(
    url: str,
    source: str,
    body: bytes,
    role: str,
    decision: str = "approved",
    editions: tuple[str, ...] = (EDITION,),
) -> list[Record]:
    return [
        {"kind": "candidate", "source_id": source, "url": url},
        {
            "kind": "fetch",
            "source_id": source,
            "outcome": "fetched",
            "sha256": sha(body),
            "media_type": "application/pdf",
        },
        *(
            {
                "kind": "review",
                "source_id": source,
                "role": role,
                "decision": decision,
                "edition_id": edition,
            }
            for edition in editions
        ),
    ]


def lines(records: list[Record]) -> str:
    """The records as the pipeline writes them: ``seq`` rising, each with a time."""
    return "".join(
        json.dumps({"seq": n, "at": "2026-12-01T00:00:00Z", **r}) + "\n"
        for n, r in enumerate(records, start=1)
    )


def state(tmp_path: Path, records: list[Record], *bodies: bytes) -> LedgerState:
    """The folded ledger, with ``bodies`` in the blob store under ``tmp_path``."""
    (tmp_path / "raw").mkdir(exist_ok=True)
    for body in bodies:
        (tmp_path / "raw" / sha(body)).write_bytes(body)
    path = tmp_path / "ledger.jsonl"
    path.write_text(lines(records))
    return read_ledger(path)


def test_only_approved_sources_with_a_stored_blob_are_gold(tmp_path: Path) -> None:
    records = [
        *ledger(PAPER, "s1", PAPER_BYTES, "paper"),
        *ledger(KEY, "s2", KEY_BYTES, "key"),  # blob not stored
        *ledger(PAPER2, "s3", PAPER_BYTES, "paper", decision="rejected"),
        *ledger(INDEX, "s4", INDEX_HTML, "statement"),  # role outside the gold roles
    ]
    found, absent = gold_files(
        state(tmp_path, records, PAPER_BYTES), tmp_path, {"enem": "pt-BR"}
    )
    assert [(f.url, f.role, f.exam, f.expected_language) for f in found] == [
        (PAPER, "paper", "enem", "pt-BR")
    ]
    assert absent == [KEY]


def test_an_index_page_lists_its_editions_papers(tmp_path: Path) -> None:
    records = [
        *ledger(PAPER, "s1", PAPER_BYTES, "paper"),
        *ledger(INDEX, "s2", INDEX_HTML, "index_page"),
    ]
    found, _ = gold_files(
        state(tmp_path, records, PAPER_BYTES, INDEX_HTML), tmp_path, {}
    )
    index = next(f for f in found if f.role == "index_page")
    assert index.edition_papers == (PAPER,)


def test_an_index_page_covers_every_edition_it_was_approved_for(tmp_path: Path) -> None:
    """One results page often serves many editions; keeping the last undercounts."""
    records = [
        *ledger(PAPER, "s1", PAPER_BYTES, "paper", editions=("enem-2023",)),
        *ledger(PAPER2, "s2", KEY_BYTES, "paper", editions=("enem-2024",)),
        *ledger(
            INDEX, "s3", INDEX_HTML, "index_page", editions=("enem-2023", "enem-2024")
        ),
    ]
    found, _ = gold_files(
        state(tmp_path, records, PAPER_BYTES, KEY_BYTES, INDEX_HTML), tmp_path, {}
    )
    index = next(f for f in found if f.role == "index_page")
    assert index.edition_papers == (PAPER, PAPER2)


@pytest.mark.parametrize(
    "later",
    [
        {"kind": "review", "source_id": "s1", "decision": "rejected", "reason": "x"},
        {"kind": "review_reopened", "source_id": "s1", "to_revision": 2},
    ],
)
def test_a_source_that_lost_its_approval_is_not_gold(
    tmp_path: Path, later: Record
) -> None:
    records = [*ledger(PAPER, "s1", PAPER_BYTES, "paper"), later]
    assert gold_files(state(tmp_path, records, PAPER_BYTES), tmp_path, {}) == ([], [])


def test_two_gold_files_with_one_url_are_refused(tmp_path: Path) -> None:
    records = [
        *ledger(PAPER, "s1", PAPER_BYTES, "paper"),
        *ledger(PAPER + "#top", "s2", KEY_BYTES, "key"),
    ]
    with pytest.raises(RecordingError, match="more than one"):
        gold_files(state(tmp_path, records, PAPER_BYTES, KEY_BYTES), tmp_path, {})


@pytest.mark.parametrize("digest", ["../private.pdf", "", "A" * 64, "a" * 63])
def test_a_ledger_hash_that_is_not_a_digest_is_refused(
    tmp_path: Path, digest: str
) -> None:
    (tmp_path / "private.pdf").write_bytes(PAPER_BYTES)
    records = ledger(PAPER, "s1", PAPER_BYTES, "paper")
    records[1]["sha256"] = digest
    with pytest.raises(RecordingError, match="not a SHA-256"):
        gold_files(state(tmp_path, records), tmp_path, {})


def test_a_corrupt_blob_stops_the_run_before_it_is_classified(tmp_path: Path) -> None:
    gold = store(tmp_path, (PAPER, "paper", PAPER_BYTES, "application/pdf"))
    (tmp_path / "raw" / gold[0].sha256).write_bytes(PAPER_BYTES + b"\n%changed")
    clf = FailsOn("never")
    with pytest.raises(RecordingError, match="do not match"):
        run(gold, tmp_path, clf)
    assert clf.calls == []


def test_only_a_torn_final_ledger_line_is_ignored(tmp_path: Path) -> None:
    path = tmp_path / "ledger.jsonl"
    good = lines(ledger(PAPER, "s1", PAPER_BYTES, "paper"))
    path.write_text(good + '{"seq": 4, "ki')
    assert list(read_ledger(path).sources) == ["s1"]
    path.write_text('{"seq": 0, "ki\n' + good)
    with pytest.raises(RecordingError):
        read_ledger(path)


def test_a_missing_ledger_is_a_precondition_failure(tmp_path: Path) -> None:
    with pytest.raises(BlobStoreMissing):
        read_ledger(tmp_path / "ledger.jsonl")


# --- the command ----------------------------------------------------------------------


def command(
    tmp_path: Path,
    *argv: str,
    answer: str | None = "n",
    extra_env: dict[str, str] | None = None,
) -> int:
    from crawler.cli import main

    env = {
        "PIPELINE_BLOB_ROOT": str(tmp_path / "blobs"),
        "PIPELINE_LEDGER": str(tmp_path / "ledger.jsonl"),
        "PIPELINE_CATALOG": str(tmp_path / "catalog.yaml"),
        **(extra_env or {}),
    }
    return main(["eval", "e0", *argv], env=env, ask=lambda _: answer, now=lambda: NOW)


def seed(tmp_path: Path) -> None:
    blobs = tmp_path / "blobs"
    (blobs / "raw").mkdir(parents=True)
    (blobs / "raw" / sha(PAPER_BYTES)).write_bytes(PAPER_BYTES)
    (tmp_path / "ledger.jsonl").write_text(
        lines(ledger(PAPER, "s1", PAPER_BYTES, "paper"))
    )
    (tmp_path / "catalog.yaml").write_text("exams:\n  enem:\n    language: en\n")


def test_no_blob_store_exits_7(tmp_path: Path) -> None:
    (tmp_path / "ledger.jsonl").write_text("")
    (tmp_path / "catalog.yaml").write_text("exams: {}\n")
    assert command(tmp_path) == 7


def test_the_pipeline_files_must_be_named_by_the_maintainer(tmp_path: Path) -> None:
    from crawler.cli import main

    assert main(["eval", "e0"], env={}, now=lambda: NOW) == 7


def test_offline_without_a_cache_exits_7(tmp_path: Path) -> None:
    seed(tmp_path)
    assert command(tmp_path) == 7


def test_online_declined_exits_3_and_spends_nothing(tmp_path: Path) -> None:
    seed(tmp_path)
    assert command(tmp_path, "--online", answer="n") == 3
    assert not (tmp_path / "blobs" / "e0-classifier.json").exists()


def test_online_is_refused_without_a_terminal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A piped ``y`` is not a person approving a spend."""
    from crawler.cli import main

    seed(tmp_path)
    monkeypatch.setattr("sys.stdin", io.StringIO("y\n"))
    env = {
        "PIPELINE_BLOB_ROOT": str(tmp_path / "blobs"),
        "PIPELINE_LEDGER": str(tmp_path / "ledger.jsonl"),
        "PIPELINE_CATALOG": str(tmp_path / "catalog.yaml"),
        "ANTHROPIC_API_KEY": "test",
    }
    assert main(["eval", "e0", "--online"], env=env, now=lambda: NOW) == 3
    assert not (tmp_path / "blobs" / "e0-classifier.json").exists()


def test_the_assumed_diagnostic_runs_with_no_cache(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    seed(tmp_path)
    assert command(tmp_path, "--assume-classifier", "--misses") == 0
    assert "assumed classifier" in capsys.readouterr().out


def test_assume_classifier_cannot_be_combined_with_online(tmp_path: Path) -> None:
    seed(tmp_path)
    assert command(tmp_path, "--online", "--assume-classifier") == 2


class FailsOn:
    """A paid classifier whose reply for one file does not match the schema."""

    def __init__(self, bad_url: str) -> None:
        self.bad_url = bad_url
        self.calls: list[str] = []

    async def classify(self, title: str, url: str, text: str) -> Classification:
        self.calls.append(url)
        if url == self.bad_url:
            raise ClassifierError("no structured output")
        return await FakeClassifier("past_paper").classify(title, url, text)


def test_one_bad_reply_does_not_abort_the_run_or_lose_paid_predictions(
    gold: list[GoldFile], tmp_path: Path
) -> None:
    cache = PredictionCache(tmp_path / "cache.json", "v1")
    by_url = {g.url: g.sha256 for g in gold}
    online = RecordingClassifier(FailsOn(PAPER), cache, by_url)
    out = run(gold, tmp_path, online, "live")
    bad = by_url[PAPER]
    assert online.failures == {bad: "no structured output"}
    assert out.result.metrics.classifier_missing == 1  # type: ignore[union-attr]
    # Saved to disk already (no explicit save), without the failed file.
    on_disk = PredictionCache(tmp_path / "cache.json", "v1")
    assert on_disk.get(bad) is None
    assert on_disk.get(by_url[PAPER2]) is not None


def test_a_provider_timeout_leaves_one_file_out_and_a_bad_key_stops_the_run(
    gold: list[GoldFile], tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    import anthropic

    request = httpx2.Request("POST", "https://api.example/")
    by_url = {g.url: g.sha256 for g in gold}

    class Raises:
        def __init__(self, error: Exception) -> None:
            self.error = error

        async def classify(self, title: str, url: str, text: str) -> Classification:
            if url == PAPER:
                raise self.error
            return await FakeClassifier("past_paper").classify(title, url, text)

    slow = RecordingClassifier(
        Raises(anthropic.APITimeoutError(request)),
        PredictionCache(tmp_path / "a.json", "v1"),
        by_url,
    )
    with caplog.at_level("INFO", logger="crawler.evals"):
        out = run(gold, tmp_path, slow, "live")
    assert out.result.metrics.classifier_missing == 1  # type: ignore[union-attr]
    assert f"E0 files {len(gold)} of {len(gold)}" in caplog.text
    denied = anthropic.AuthenticationError(
        "bad key", response=httpx2.Response(401, request=request), body=None
    )
    refused = RecordingClassifier(
        Raises(denied), PredictionCache(tmp_path / "b.json", "v1"), by_url
    )
    with pytest.raises(anthropic.AuthenticationError):
        run(gold, tmp_path, refused, "live")


def test_a_second_online_run_reuses_kept_predictions_and_retries_only_failures(
    gold: list[GoldFile], tmp_path: Path
) -> None:
    by_url = {g.url: g.sha256 for g in gold}
    first = RecordingClassifier(
        FailsOn(PAPER), PredictionCache(tmp_path / "cache.json", "v1"), by_url
    )
    run(gold, tmp_path, first, "live")
    real = FailsOn("never")
    second = RecordingClassifier(
        real, PredictionCache(tmp_path / "cache.json", "v1"), by_url
    )
    out = run(gold, tmp_path, second, "live")
    assert real.calls == [PAPER]
    assert second.reused >= 1 and not second.failures
    assert out.result.metrics.classifier_missing == 0  # type: ignore[union-attr]
