"""Judged items, the label definitions and the scored set (spec 007)."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError
from recall_fixtures import T0, label, put, queries, search, site, url

from crawler.contracts import normalise_url
from crawler.evals.recall.cli import Precondition
from crawler.evals.recall.judge.items import (
    DEFINITIONS_PATH,
    build_scored_set,
    judged_items,
    labels_fingerprint,
    load_definitions,
    reference_labels,
    require_confirmed_definitions,
)
from crawler.evals.recall.recordings import (
    DUMPS_DIR,
    HitLabel,
    LabelValue,
    Recordings,
    load_tree,
)

FIXTURE = Path(__file__).parent / "fixtures" / "definitions_ok.yaml"
#: The real recordings live in DATA_BUCKET, not in git (docs/data-storage.md).
needs_recordings = pytest.mark.skipif(
    not (DUMPS_DIR / "labels.yaml").is_file(),
    reason="the recordings are not in this checkout: run `pipeline data pull`",
)
ONE, TWO, THREE = url("one"), url("two"), url("three")


def world() -> Recordings:
    rec = Recordings(queries=queries("sat-01"))
    put(
        rec,
        search("sat-01", "tavily", 1, [ONE, TWO]),
        search("sat-01", "brave", 1, [TWO, THREE + "#top"]),
        site("sat", "satsuite.collegeboard.org", "sitemap", [THREE, url("four")]),
    )
    return rec


def test_there_is_one_item_per_exam_and_normalised_url_from_both_indexes() -> None:
    items, skipped = judged_items(world())
    assert skipped == []
    assert [i.url for i in items] == sorted([ONE, TWO, THREE, url("four")])
    by_url = {i.url: i for i in items}
    assert by_url[TWO].detail == "search:tavily"  # the first source wins
    assert by_url[THREE].method == "search" and by_url[THREE].detail == "search:brave"
    assert by_url[url("four")].method == "site"
    assert by_url[url("four")].detail == "site:sitemap"
    assert by_url[ONE].title == "title 0" and by_url[ONE].page is None
    assert by_url[ONE].key == ("sat", ONE)


def test_a_sampled_reject_is_an_item_so_its_label_is_scored() -> None:
    rec, dropped = world(), url("dropped")
    put(rec, site("sat", "example.org", "sitemap", [], rejected=[dropped]))
    items, _ = judged_items(rec)
    assert dropped in {i.url for i in items}
    labels = rows((dropped, "irrelevant", True))
    scored = build_scored_set(items, labels, load_definitions(FIXTURE))
    assert [r.item.url for r in scored.rows] == [dropped] and scored.unrecorded == 0


def test_the_same_url_under_two_exams_is_two_items() -> None:
    rec = world()
    rec.queries = queries("sat-01", "ap-01", exam="sat").model_copy(
        update={
            "queries": (
                *queries("sat-01").queries,
                *queries("ap-01", exam="ap").queries,
            )
        }
    )
    put(rec, search("ap-01", "tavily", 1, [ONE]))
    items, _ = judged_items(rec)
    assert sorted(i.exam for i in items if i.url == ONE) == ["ap", "sat"]


def test_a_hit_with_an_unknown_exam_is_skipped_with_its_reason() -> None:
    rec = world()
    put(rec, search("gone-01", "tavily", 1, [url("orphan")]))
    items, skipped = judged_items(rec)
    assert url("orphan") not in {i.url for i in items}
    assert [(s.url, s.reason) for s in skipped] == [
        (url("orphan"), "unknown or missing exam")
    ]


# --- definitions ----------------------------------------------------------------------


def test_the_definitions_file_loads_with_its_examples() -> None:
    definitions = load_definitions(FIXTURE)
    assert len(definitions.examples) == 6 and definitions.owner_confirmed
    assert set(definitions.labels) == {"exam_file", "hub", "irrelevant"}
    assert len(definitions.rules) == 3


def test_the_repo_definitions_file_is_valid_and_states_the_agreed_rules() -> None:
    definitions = load_definitions(DEFINITIONS_PATH)
    text = " ".join(definitions.rules)
    assert "psychotechnic" in text and "another site" in text
    assert "exam it was searched for" in text


def edited(tmp_path: Path, change: dict[str, object]) -> Path:
    data = yaml.safe_load(FIXTURE.read_text(encoding="utf-8")) | change
    path = tmp_path / "definitions.yaml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    return path


def test_a_file_missing_a_label_definition_is_rejected(tmp_path: Path) -> None:
    data = yaml.safe_load(FIXTURE.read_text(encoding="utf-8"))
    del data["labels"]["hub"]
    with pytest.raises(ValidationError):
        load_definitions(edited(tmp_path, {"labels": data["labels"]}))


def test_a_malformed_example_is_rejected(tmp_path: Path) -> None:
    bad = [{"exam": "sat", "url": ONE, "label": "maybe", "why": "x"}]
    with pytest.raises(ValidationError):
        load_definitions(edited(tmp_path, {"examples": bad}))
    with pytest.raises(ValidationError):
        load_definitions(edited(tmp_path, {"examples": [{"exam": "sat", "url": ONE}]}))


def test_confirmed_definitions_pass_the_guard() -> None:
    definitions = load_definitions(FIXTURE)
    assert require_confirmed_definitions(definitions) is definitions


def test_fewer_than_six_examples_refuse_a_model_request(tmp_path: Path) -> None:
    few = yaml.safe_load(FIXTURE.read_text(encoding="utf-8"))["examples"][:5]
    definitions = load_definitions(edited(tmp_path, {"examples": few}))
    with pytest.raises(Precondition, match="irrelevant"):
        require_confirmed_definitions(definitions)


def test_unconfirmed_definitions_refuse_a_model_request(tmp_path: Path) -> None:
    definitions = load_definitions(edited(tmp_path, {"owner_confirmed": False}))
    with pytest.raises(Precondition, match="owner_confirmed"):
        require_confirmed_definitions(definitions)


# --- the scored set -------------------------------------------------------------------


def rows(*specs: tuple[str, LabelValue, bool]) -> list[HitLabel]:
    return [label("sat", u, v, confirmed=c) for u, v, c in specs]


def judged_label(u: str, value: LabelValue = "hub") -> HitLabel:
    from test_recall_recordings import judge_record

    return HitLabel(
        exam="sat", url=u, label=value, suggested="irrelevant",
        confirmed=True, confirmed_at=T0, source="judge", judge=judge_record(),
    )  # fmt: skip


def test_only_confirmed_labels_not_made_by_the_judge_are_reference_labels() -> None:
    labels = [
        *rows((ONE, "exam_file", True), (TWO, "hub", False)),
        judged_label(THREE),
    ]
    assert sorted(u for _, u in reference_labels(labels)) == [ONE]


def test_the_scored_set_leaves_out_worked_examples_and_counts_them() -> None:
    definitions = load_definitions(FIXTURE)
    example_url = definitions.examples[0].url
    rec = world()
    put(rec, search("sat-01", "brave", 2, [example_url]))
    items, _ = judged_items(rec)
    labels = rows((ONE, "exam_file", True), (example_url, "exam_file", True))
    scored = build_scored_set(items, labels, definitions)
    assert [r.item.url for r in scored.rows] == [ONE]
    assert scored.left_out == {"worked_example": 1}


def test_a_reference_label_whose_url_is_no_longer_recorded_is_counted_not_scored() -> (
    None
):
    items, _ = judged_items(world())
    labels = rows((ONE, "hub", True), (url("gone"), "hub", True))
    scored = build_scored_set(items, labels, load_definitions(FIXTURE))
    assert [r.item.url for r in scored.rows] == [ONE] and scored.unrecorded == 1


def test_each_scored_row_carries_the_reference_and_the_rules_suggestion() -> None:
    items, _ = judged_items(world())
    labels = [label("sat", ONE, "exam_file", suggested="irrelevant")]
    [row] = build_scored_set(items, labels, load_definitions(FIXTURE)).rows
    assert (row.reference, row.rule) == ("exam_file", "irrelevant")


def test_a_judge_prompted_correction_is_left_out_only_when_it_moved_the_label() -> None:
    items, _ = judged_items(world())
    labels = [
        label("sat", ONE, "hub").model_copy(
            update={"source": "person", "prompted_by_judge": "run-1"}
        ),
        label("sat", TWO, "hub").model_copy(
            update={"source": "person", "prompted_by_judge": "run-1"}
        ),
        label("sat", THREE, "hub").model_copy(
            update={"source": "person", "prompted_by_judge": "run-1"}
        ),
    ]
    before: dict[tuple[str, str], LabelValue] = {
        ("sat", ONE): "irrelevant",
        ("sat", TWO): "hub",
    }  # THREE: unknown
    scored = build_scored_set(
        items, labels, load_definitions(FIXTURE), prompted_before=before
    )
    assert [r.item.url for r in scored.rows] == [TWO]  # kept the same label
    assert scored.left_out == {"judge_prompted_correction": 2}


def test_the_fingerprint_is_the_sha256_of_the_sorted_scored_rows() -> None:
    items, _ = judged_items(world())
    labels = rows((TWO, "hub", True), (ONE, "exam_file", True))
    scored = build_scored_set(items, labels, load_definitions(FIXTURE))
    text = f"sat\t{ONE}\texam_file\nsat\t{TWO}\thub\n"
    assert scored.fingerprint == hashlib.sha256(text.encode()).hexdigest()
    assert scored.fingerprint == labels_fingerprint(
        [("sat", TWO, "hub"), ("sat", ONE, "exam_file")]
    )


def test_changing_one_reference_label_changes_the_fingerprint() -> None:
    items, _ = judged_items(world())
    definitions = load_definitions(FIXTURE)
    a = build_scored_set(items, rows((ONE, "hub", True)), definitions)
    b = build_scored_set(items, rows((ONE, "irrelevant", True)), definitions)
    assert a.fingerprint != b.fingerprint


# --- the real definitions file (T031) -------------------------------------------------


def test_the_real_definitions_hold_two_worked_examples_per_label() -> None:
    from collections import Counter

    definitions = load_definitions()
    assert Counter(e.label for e in definitions.examples) == {
        "exam_file": 2,
        "hub": 2,
        "irrelevant": 2,
    }
    assert len({e.key for e in definitions.examples}) == 6


@needs_recordings
def test_each_real_worked_example_matches_its_confirmed_reference_label() -> None:
    """A typo in a URL would leave an example the benchmark still scores, and an
    example whose label disagrees with the reference would teach the models a rule
    the reference does not follow."""
    rec = load_tree(DUMPS_DIR)
    reference = {
        (x.exam, normalise_url(x.url)): x.label for x in rec.labels if x.confirmed
    }
    for example in load_definitions().examples:
        assert reference.get(example.key) == example.label, example.url


@needs_recordings
def test_the_real_worked_examples_are_left_out_of_the_scored_set() -> None:
    rec = load_tree(DUMPS_DIR)
    definitions = load_definitions()
    items, skipped = judged_items(rec)
    scored = build_scored_set(items, rec.labels, definitions, skipped=skipped)
    assert not {r.item.key for r in scored.rows} & {e.key for e in definitions.examples}
    assert scored.left_out["worked_example"] == 6
