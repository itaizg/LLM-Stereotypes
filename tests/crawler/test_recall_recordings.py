"""Recording models, redaction, safe names, the manifest and the lock (spec 005)."""

from __future__ import annotations

import threading
from datetime import UTC, datetime
from pathlib import Path

import pytest
from pydantic import ValidationError

from crawler.evals.recall import recordings as rec
from crawler.evals.recall.recordings import (
    DumpHit,
    ExpectedFile,
    HitLabel,
    HubRecording,
    ManifestMismatch,
    Query,
    QuerySet,
    RecordedVerdict,
    RecordingError,
    Recordings,
    RobotsOutcome,
    SearchDump,
    SiteCandidateList,
    VerifiedIndexEntry,
)

T0 = datetime(2026, 12, 9, 10, 0, tzinfo=UTC)
PDF = "https://satsuite.collegeboard.org/media/pdf/sat-practice-test-4-digital.pdf"


def verdict(**over: object) -> RecordedVerdict:
    base: dict[str, object] = {
        "url": PDF,
        "recorded_at": T0,
        "stage": "probe",
        "robots_allowed": True,
        "verdict": "failed",
    }
    return RecordedVerdict.model_validate({**base, **over})


def sampled(**over: object) -> RecordedVerdict:
    full: dict[str, object] = {
        "stage": "sampled",
        "kind": "pdf",
        "downloadable": "passed",
        "item_count": 54,
        "choice_counts": (4, 4),
        "instruction_hits": 2,
        "pages_read": 30,
        "page_type": "practice_test",
        "language": "en",
        "key_status": "linked_file",
        "verdict": "passed",
    }
    return verdict(**{**full, **over})


def tree() -> Recordings:
    queries = QuerySet(
        version=1,
        queries=(Query(id="sat-01", exam="sat", lang="en", text="sat past papers"),),
    )
    out = Recordings(queries=queries)
    dump = SearchDump(
        query_id="sat-01",
        provider="brave",
        page=1,
        recorded_at=T0,
        more_results_available=True,
        hits=(DumpHit(url=PDF, title="SAT Practice Test 4", rank=1),),
    )
    out.searches[rec.search_name(dump)] = dump
    site = SiteCandidateList(
        exam="sat",
        domain="satsuite.collegeboard.org",
        source="sitemap",
        recorded_at=T0,
        total_listed=10,
        complete=True,
        candidates=((PDF, None),),
    )
    out.sites[rec.site_name(site).removeprefix("sites/")] = site
    hub = HubRecording(
        url="https://satsuite.collegeboard.org/practice/practice-tests/paper",
        exam="sat",
        source="anchor",
        status=200,
        outcome="ok",
        links=((PDF, "Practice test 4"),),
        recorded_at=T0,
    )
    out.hubs[hub.url] = hub
    out.labels = [
        HitLabel(
            exam="sat",
            url=PDF,
            label="exam_file",
            suggested="exam_file",
            confirmed=True,
            confirmed_at=T0,
        )
    ]
    out.expected = {hub.url: [ExpectedFile(url=PDF, role="paper", hop=0)]}
    out.verdicts = [sampled()]
    out.robots = {
        "satsuite.collegeboard.org": RobotsOutcome(
            host="satsuite.collegeboard.org",
            allowed_paths=("/media/pdf/x.pdf",),
            recorded_at=T0,
        )
    }
    out.verified_index = [VerifiedIndexEntry(exam="sat", url=PDF, role="paper")]
    return out


# --- models ------------------------------------------------------------------------


def test_every_model_round_trips_through_the_tree(tmp_path: Path) -> None:
    original = tree()
    rec.write_tree(tmp_path, original, recorded_at=T0)
    loaded = rec.load_tree(tmp_path)
    assert loaded.queries == original.queries
    assert loaded.searches == original.searches
    assert loaded.sites == original.sites
    assert loaded.hubs == original.hubs
    assert loaded.labels == original.labels
    assert loaded.expected == original.expected
    assert loaded.verdicts == original.verdicts
    assert loaded.robots == original.robots
    assert loaded.verified_index == original.verified_index


def test_unknown_field_fails_at_load(tmp_path: Path) -> None:
    rec.write_tree(tmp_path, tree(), recorded_at=T0)
    hub = next((tmp_path / "hubs" / "sat").glob("*.json"))
    hub.write_text(hub.read_text().replace('"exam"', '"snippet": "x", "exam"'))
    rec.write_manifest(tmp_path, T0, 1)  # the hash is right; the shape is not
    with pytest.raises(ValidationError):
        rec.load_tree(tmp_path)


def test_missing_required_field_fails() -> None:
    with pytest.raises(ValidationError):
        HubRecording.model_validate({"url": "https://a.example/", "exam": "sat"})


def test_probe_verdict_cannot_carry_sample_fields() -> None:
    assert verdict(stage="gate", reason="blocked", verdict="blocked").kind is None
    with pytest.raises(ValidationError):
        verdict(stage="probe", item_count=3)


def test_sampled_verdict_needs_every_sample_field() -> None:
    assert sampled().item_count == 54
    with pytest.raises(ValidationError):
        sampled(item_count=None)


def test_confirmed_label_needs_a_time() -> None:
    with pytest.raises(ValidationError):
        HitLabel(exam="sat", url=PDF, label="hub", suggested="hub", confirmed=True)


def test_incomplete_site_list_needs_a_reason() -> None:
    with pytest.raises(ValidationError):
        SiteCandidateList(
            exam="sat",
            domain="a.example",
            source="commoncrawl",
            recorded_at=T0,
            total_listed=1,
            complete=False,
        )


def test_tavily_has_page_one_only() -> None:
    with pytest.raises(ValidationError):
        SearchDump(query_id="q", provider="tavily", page=2, recorded_at=T0, hits=())


def test_query_ids_are_unique() -> None:
    q = Query(id="a", exam="sat", lang="en", text="two words")
    with pytest.raises(ValidationError):
        QuerySet(version=1, queries=(q, q))


def test_title_is_capped() -> None:
    with pytest.raises(ValidationError):
        DumpHit(url=PDF, title="x" * 121, rank=1)


# --- redaction ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("url", "clean", "redacted"),
    [
        (PDF, PDF, False),
        ("https://u:p@h.example/a.pdf", "https://h.example/a.pdf", True),
        ("https://h.example/a.pdf#page=3", "https://h.example/a.pdf", False),
        ("https://h.example/a?token=abc&x=1", "https://h.example/a?x=1", True),
        (
            "https://h.example/a?X-Amz-Signature=1&id=7",
            "https://h.example/a?id=7",
            True,
        ),
        ("https://h.example/a?x-goog-credential=1", "https://h.example/a", True),
        (
            "https://h.example/a?Expires=1&Policy=2&Key-Pair-Id=3",
            "https://h.example/a",
            True,
        ),
        ("https://h.example/a?API_KEY=1&code=2&sid=3", "https://h.example/a", True),
        (
            "https://h.example/a?keyword=ok&session_id=1",
            "https://h.example/a?keyword=ok&session_id=1",
            False,
        ),
        (
            "https://h.example:8443/a.pdf?id=1",
            "https://h.example:8443/a.pdf?id=1",
            False,
        ),
    ],
)
def test_redact_url(url: str, clean: str, redacted: bool) -> None:
    assert rec.redact_url(url) == (clean, redacted)
    assert rec.has_secret(clean) is False


def test_redaction_keeps_pdf_paths_unchanged() -> None:
    url = "https://www.dnc.ac.jp/albums/abm.php?d=1&f=abm00001.pdf&n=%E5%9B%BD%E8%AA%9E.pdf"
    assert rec.redact_url(url) == (url, False)


# --- safe names --------------------------------------------------------------------


@pytest.mark.parametrize(
    "bad",
    [
        "",
        "a/b",
        "a\\b",
        "..",
        "a..b",
        "a%2fb",
        "host:8080",
        "u@host",
        "-a.example",
        "a-.example",
        "x" * 64 + ".example",
    ],
)
def test_hostname_validation_rejects(bad: str) -> None:
    with pytest.raises(RecordingError):
        rec.safe_hostname(bad)


def test_hostname_is_lowercased_idna() -> None:
    assert rec.safe_hostname("WWW.Example.COM") == "www.example.com"
    assert rec.safe_hostname("bücher.example") == "xn--bcher-kva.example"


def test_hostname_length_limit() -> None:
    long = ".".join(["a" * 60] * 5)
    with pytest.raises(RecordingError):
        rec.safe_hostname(long)


def test_slug_rejects_path_characters() -> None:
    assert rec.safe_slug("sat-01") == "sat-01"
    for bad in ("../x", "a/b", "A", ""):
        with pytest.raises(RecordingError):
            rec.safe_slug(bad)


def test_safe_path_refuses_escape(tmp_path: Path) -> None:
    assert rec.safe_path(tmp_path, "a", "b.json").parent.name == "a"
    with pytest.raises(RecordingError):
        rec.safe_path(tmp_path, "..", "x")
    with pytest.raises(RecordingError):
        rec.safe_path(tmp_path, "/etc/passwd")


def test_hub_slug_never_uses_the_path() -> None:
    slug = rec.hub_slug("https://a.example/some/path/../x?y=1")
    assert "/" not in slug and slug.startswith("a.example-")


def test_site_name_rejects_unsafe_domain() -> None:
    with pytest.raises(ValidationError):
        SiteCandidateList(
            exam="sat",
            domain="../etc",
            source="sitemap",
            recorded_at=T0,
            total_listed=0,
            complete=True,
        )


# --- writers, manifest, lock -------------------------------------------------------


def test_writes_are_deterministic(tmp_path: Path) -> None:
    a, b = tmp_path / "a", tmp_path / "b"
    assert rec.write_tree(a, tree(), recorded_at=T0) == rec.write_tree(
        b, tree(), recorded_at=T0
    )
    assert rec.recording_files(a) == rec.recording_files(b)
    text = (a / "verdicts.jsonl").read_text()
    assert "2026-12-09T10:00:00Z" in text


def test_json_is_sorted_two_space() -> None:
    assert (
        rec.dump_json({"b": 1, "a": [1]}) == '{\n  "a": [\n    1\n  ],\n  "b": 1\n}\n'
    )


def test_manifest_hash_mismatch_is_refused(tmp_path: Path) -> None:
    rec.write_tree(tmp_path, tree(), recorded_at=T0)
    assert rec.load_tree(tmp_path)
    (tmp_path / "verdicts.jsonl").write_text("")
    with pytest.raises(ManifestMismatch, match=r"verdicts\.jsonl"):
        rec.load_tree(tmp_path)


def test_extra_and_missing_files_are_refused(tmp_path: Path) -> None:
    rec.write_tree(tmp_path, tree(), recorded_at=T0)
    (tmp_path / "search" / "stray.json").write_text("{}")
    with pytest.raises(ManifestMismatch):
        rec.load_tree(tmp_path)


def test_baseline_readme_and_lock_stay_out_of_the_manifest(tmp_path: Path) -> None:
    rec.write_tree(tmp_path, tree(), recorded_at=T0)
    before = rec.recordings_version(tmp_path)
    (tmp_path / "baseline.json").write_text("{}")
    (tmp_path / "README.md").write_text("x")
    (tmp_path / ".lock").write_text("")
    assert rec.load_tree(tmp_path)
    assert rec.recordings_version(tmp_path) == before


def test_missing_manifest_is_an_error(tmp_path: Path) -> None:
    with pytest.raises(RecordingError, match="MANIFEST"):
        rec.load_tree(tmp_path)


def test_size_warning_above_budget(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    rec.write_tree(tmp_path, tree(), recorded_at=T0)
    monkeypatch.setattr(rec, "SIZE_WARN_BYTES", 10)
    with caplog.at_level("WARNING"):
        rec.load_tree(tmp_path)
    assert f"{rec.SIZE_BUDGET_MB} MB" in caplog.text
    assert rec.SIZE_BUDGET_MB == 200


def test_lock_excludes_a_second_writer(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # flock is per open file, so two threads conflict exactly as two processes do.
    started, release = threading.Event(), threading.Event()

    def hold() -> None:
        with rec.dumps_lock(tmp_path):
            started.set()
            release.wait(5)

    holder = threading.Thread(target=hold)
    holder.start()
    try:
        assert started.wait(5)
        threading.Timer(0.3, release.set).start()
        with rec.dumps_lock(tmp_path, notify=["waiting for the dump"]):
            assert release.is_set()
    finally:
        release.set()
        holder.join()
    assert "waiting for the dump" in capsys.readouterr().out


def test_stale_staging_is_cleared(tmp_path: Path) -> None:
    stale = tmp_path / ".dumps-staging-20260101"
    stale.mkdir()
    (stale / "x").write_text("1")
    rec.clear_staging(tmp_path)
    assert not stale.exists()


# --- the committed query set ---------------------------------------------------------


def test_query_set_covers_every_catalog_exam() -> None:
    import yaml

    repo = Path(__file__).resolve().parents[2]
    queries = QuerySet.model_validate(
        yaml.safe_load((rec.DUMPS_DIR / "queries.yaml").read_text(encoding="utf-8"))
    )
    catalog = yaml.safe_load((repo / "pipeline" / "catalog.yaml").read_text())["exams"]
    by_exam: dict[str, list[Query]] = {}
    for query in queries.queries:
        by_exam.setdefault(query.exam, []).append(query)
    assert set(by_exam) == set(catalog)
    for exam, items in by_exam.items():
        assert len(items) >= 3, exam
        assert {q.lang for q in items} == {catalog[exam]["language"]}, exam
        assert all(rec.safe_slug(q.id) == q.id for q in items)
