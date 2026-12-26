"""The hub set (FR-005a) and ``crawler eval hubs``: people write the expected files."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from recall_fixtures import T0, label, put, queries, search, site, write

from crawler.cli import main
from crawler.evals.recall.label import (
    HUBS_PER_EXAM,
    LANDING_HUB,
    PAPER_HUB,
    export_expected,
    hub_status,
    import_expected,
    select_hubs,
)
from crawler.evals.recall.recordings import (
    ExpectedFile,
    HubRecording,
    RecordingError,
    Recordings,
    load_tree,
)

HUBS = [f"https://hub{n}.example/sat-practice-tests" for n in range(8)]
SITE_ONLY = "https://satsuite.collegeboard.org/sat/past-papers"


def build() -> Recordings:
    rec = Recordings(queries=queries("sat-01", "sat-02"))
    put(
        rec,
        search("sat-01", "brave", 1, [HUBS[3], HUBS[1], HUBS[0], HUBS[2]]),
        search("sat-02", "tavily", 1, [HUBS[4], HUBS[0], HUBS[5], HUBS[6], HUBS[7]]),
        site("sat", "satsuite.collegeboard.org", "sitemap", [SITE_ONLY]),
    )
    rec.labels = [label("sat", u, "hub") for u in HUBS]
    rec.labels += [
        label("sat", SITE_ONLY, "hub"),
        label("sat", PAPER_HUB, "hub"),  # an anchor never takes a place
        label("sat", "https://x.example/sat-pdfs", "hub", confirmed=False),
        label("sat", "https://y.example/sat.pdf", "exam_file"),
    ]
    return rec


def recorded(url: str, source: str = "e1_label") -> HubRecording:
    return HubRecording.model_validate(
        {
            "url": url,
            "exam": "sat",
            "source": source,
            "status": 200,
            "outcome": "ok",
            "recorded_at": T0,
        }
    )


def test_the_anchors_are_always_in_the_set() -> None:
    chosen = select_hubs(Recordings(queries=queries("sat-01")))
    assert [(h.url, h.source) for h in chosen] == [
        (PAPER_HUB, "anchor"),
        (LANDING_HUB, "anchor"),
    ]


def test_up_to_5_confirmed_hubs_per_exam_by_best_rank() -> None:
    chosen = [h for h in select_hubs(build()) if h.source == "e1_label"]
    assert len(chosen) == HUBS_PER_EXAM
    # best rank across queries: hub0 is 2nd on sat-02 (rank 2) and 3rd on sat-01
    assert [(h.url, h.rank) for h in chosen] == [
        (HUBS[3], 1),
        (HUBS[4], 1),
        (HUBS[0], 2),
        (HUBS[1], 2),
        (HUBS[5], 3),
    ]


def test_a_hub_found_only_by_a_site_list_comes_after_ranked_hubs() -> None:
    rec = build()
    rec.labels = [label("sat", SITE_ONLY, "hub"), label("sat", HUBS[7], "hub")]
    chosen = [h for h in select_hubs(rec) if h.source == "e1_label"]
    assert [(h.url, h.rank) for h in chosen] == [(HUBS[7], 5), (SITE_ONLY, None)]


def test_a_hub_known_only_from_the_rejected_sample_is_left_out() -> None:
    rec = build()
    domain = "satsuite.collegeboard.org"
    missed = f"https://{domain}/downloads"
    put(rec, site("sat", domain, "sitemap", [SITE_ONLY], rejected=[missed]))
    rec.labels = [label("sat", SITE_ONLY, "hub"), label("sat", missed, "hub")]
    chosen = [h.url for h in select_hubs(rec) if h.source == "e1_label"]
    assert chosen == [SITE_ONLY]


def test_hubs_without_a_recording_are_listed() -> None:
    rec = build()
    rec.hubs = {PAPER_HUB: recorded(PAPER_HUB, "anchor")}
    status = hub_status(rec)
    assert [h.url for h in status.recorded] == [PAPER_HUB]
    assert LANDING_HUB in [h.url for h in status.missing]
    assert len(status.missing) == 1 + HUBS_PER_EXAM


def tree(tmp_path: Path) -> tuple[Path, Recordings]:
    rec = build()
    rec.hubs = {u: recorded(u) for u in (HUBS[3], HUBS[4])}
    rec.hubs[PAPER_HUB] = recorded(PAPER_HUB, "anchor")
    rec.expected = {
        "https://gone.example/": [ExpectedFile(url="https://a/b.pdf", role="paper")]
    }
    root = tmp_path / "dumps"
    write(root, rec)
    return root, load_tree(root)


def edit(path: Path, files: list[dict[str, object]]) -> None:
    """Change the paper hub's files, as a person would, keeping the base line."""
    base, _, body = path.read_text().partition("\n")
    data = yaml.safe_load(body)
    data[PAPER_HUB] = files
    path.write_text(f"{base}\n{yaml.safe_dump(data)}")


def test_a_valid_edit_is_saved_and_the_manifest_stays_valid(tmp_path: Path) -> None:
    root, rec = tree(tmp_path)
    copy = tmp_path / "hubs.yaml"
    export_expected(root, rec, copy)
    # the export has every recorded hub, and keeps the gone hub's expectations
    assert set(yaml.safe_load(copy.read_text())) == {
        PAPER_HUB,
        HUBS[3],
        HUBS[4],
        "https://gone.example/",
    }
    edit(copy, [{"url": "https://a/sat-1.pdf", "role": "paper", "hop": 0}])
    saved = import_expected(root, rec, copy)
    assert saved is not None and saved[PAPER_HUB][0].url == "https://a/sat-1.pdf"
    reloaded = load_tree(root)
    assert reloaded.expected[PAPER_HUB] == saved[PAPER_HUB]
    assert reloaded.expected["https://gone.example/"][0].url == "https://a/b.pdf"
    assert "# base:" not in (root / "expected.yaml").read_text()


def test_an_unchanged_file_is_not_written(tmp_path: Path) -> None:
    root, rec = tree(tmp_path)
    before = (root / "expected.yaml").read_bytes()
    export_expected(root, rec, tmp_path / "hubs.yaml")
    assert import_expected(root, rec, tmp_path / "hubs.yaml") is None
    assert (root / "expected.yaml").read_bytes() == before


def test_an_edit_does_not_overwrite_one_saved_meanwhile(tmp_path: Path) -> None:
    root, rec = tree(tmp_path)
    first, second = tmp_path / "first.yaml", tmp_path / "second.yaml"
    for path in (first, second):
        export_expected(root, rec, path)
        edit(path, [{"url": f"https://a/{path.stem}.pdf", "role": "paper"}])
    import_expected(root, rec, first)
    with pytest.raises(RecordingError, match="changed after"):
        import_expected(root, load_tree(root), second)
    assert load_tree(root).expected[PAPER_HUB][0].url == "https://a/first.pdf"
    assert "second" in second.read_text()


def test_an_export_never_overwrites_a_file(tmp_path: Path) -> None:
    root, rec = tree(tmp_path)
    copy = tmp_path / "hubs.yaml"
    copy.write_text("an edit in progress")
    with pytest.raises(RecordingError, match="exists"):
        export_expected(root, rec, copy)
    assert copy.read_text() == "an edit in progress"


@pytest.mark.parametrize(
    "body",
    [
        f"{PAPER_HUB}:\n  - {{url: https://a/x.pdf, role: answers}}\n",  # bad role
        "a: [unclosed\n",  # not YAML
        "!!python/object/apply:os.system ['true']\n",  # a tag that would run code
    ],
)
def test_an_invalid_edit_is_refused(tmp_path: Path, body: str) -> None:
    root, rec = tree(tmp_path)
    before = (root / "expected.yaml").read_bytes()
    copy = tmp_path / "hubs.yaml"
    export_expected(root, rec, copy)
    copy.write_text(copy.read_text().partition("\n")[0] + "\n" + body)
    with pytest.raises(RecordingError):
        import_expected(root, rec, copy)
    assert (root / "expected.yaml").read_bytes() == before


def test_a_file_that_is_not_an_export_is_refused(tmp_path: Path) -> None:
    root, rec = tree(tmp_path)
    copy = tmp_path / "other.yaml"
    copy.write_text("{}\n")
    with pytest.raises(RecordingError, match="--export"):
        import_expected(root, rec, copy)


def test_the_command_lists_missing_hubs_with_the_dump_command(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path / "dumps"
    write(root, build())
    env = {"CRAWLER_EVAL_DUMPS": str(root)}
    assert main(["eval", "hubs"], env=env, now=lambda: T0) == 0
    out = capsys.readouterr().out
    assert "MISSING" in out and "crawler eval dump --only hubs" in out


def test_the_command_ignores_the_editor_settings_and_starts_no_program(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, _ = tree(tmp_path)
    ran = tmp_path / "ran"
    program = f"touch {ran}"
    monkeypatch.setenv("EDITOR", program)
    monkeypatch.setenv("VISUAL", program)
    env = {"CRAWLER_EVAL_DUMPS": str(root), "EDITOR": program, "VISUAL": program}
    copy = str(tmp_path / "hubs.yaml")
    for extra in ([], ["--export", copy], ["--import", copy]):
        assert main(["eval", "hubs", *extra], env=env, now=lambda: T0) == 0
    assert main(["eval", "hubs", "--export", copy], env=env, now=lambda: T0) == 7
    assert not ran.exists()
