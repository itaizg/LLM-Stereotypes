"""The label loop: safe printing, one key per label, saved at once under the lock."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime
from pathlib import Path

import pytest
from recall_fixtures import DOMAIN, T0, label, put, queries, search, url, write

from crawler.evals.recall.label import (
    answer_label,
    printable,
    read_labels,
    run_label_loop,
    write_labels,
)
from crawler.evals.recall.recordings import (
    HitLabel,
    ManifestMismatch,
    Recordings,
    dumps_lock,
    load_tree,
)

ONE, TWO, THREE = url("one"), url("two"), url("three")


def tree(tmp_path: Path) -> Recordings:
    rec = Recordings(queries=queries("sat-01"))
    put(rec, search("sat-01", "tavily", 1, [ONE, TWO, THREE]))
    rec.labels = [
        label("sat", ONE, "exam_file", confirmed=False),
        label("sat", TWO, "irrelevant", confirmed=False),
        label("sat", THREE, "hub", confirmed=False),
    ]
    write(tmp_path, rec)
    return load_tree(tmp_path)


def keys(*answers: str) -> Iterator[str]:
    yield from answers
    raise AssertionError("asked for more keys than the test gave")


def loop(tmp_path: Path, rec: Recordings, *answers: str, exam: str | None = None):
    scripted = keys(*answers)
    shown: list[str] = []
    progress = run_label_loop(
        tmp_path,
        rec,
        exam=exam,
        ask=lambda prompt: next(scripted),
        out=shown.append,
        now=lambda: T0,
    )
    return progress, "\n".join(shown)


def by_url(root: Path) -> dict[str, HitLabel]:
    return {x.url: x for x in read_labels(root)}


@pytest.mark.parametrize(
    ("raw", "shown"),
    [
        ("plain title", "plain title"),
        ("\x1b[31mred\x1b[0m", "\\x1b[31mred\\x1b[0m"),
        ("a‮evil‬", "a\\u202eevil\\u202c"),
        ("tab\there", "tab\\x09here"),
        ("zero​width", "zero\\u200bwidth"),
        ("日本語 ✓", "日本語 ✓"),
    ],
)
def test_printable_escapes_terminal_control_but_keeps_text(
    raw: str, shown: str
) -> None:
    assert printable(raw) == shown


def test_y_confirms_the_suggestion_and_e_h_i_correct_it(tmp_path: Path) -> None:
    rec = tree(tmp_path)
    # Labels are offered in (exam, URL) order: one, three, two.
    progress, _ = loop(tmp_path, rec, "y", "i", "h")
    saved = by_url(tmp_path)
    assert (saved[ONE].label, saved[ONE].confirmed) == ("exam_file", True)
    assert (saved[THREE].label, saved[THREE].suggested) == ("irrelevant", "hub")
    assert (saved[TWO].label, saved[TWO].suggested) == ("hub", "irrelevant")
    assert (progress.confirmed, progress.corrected) == (3, 2)


def test_skip_leaves_a_label_unconfirmed_and_q_stops(tmp_path: Path) -> None:
    rec = tree(tmp_path)
    progress, _ = loop(tmp_path, rec, "s", "y", "q")
    saved = by_url(tmp_path)
    assert not saved[ONE].confirmed and saved[THREE].confirmed
    assert not saved[TWO].confirmed
    assert (progress.confirmed, progress.skipped, progress.remaining) == (1, 1, 1)


def test_an_invalid_key_asks_again(tmp_path: Path) -> None:
    rec = tree(tmp_path)
    _, shown = loop(tmp_path, rec, "x", "?", "y", "q")
    assert shown.count("one of y e h i s q") == 2


def test_each_answer_is_saved_before_the_next_is_asked(tmp_path: Path) -> None:
    rec = tree(tmp_path)
    seen: list[bool] = []

    def ask(prompt: str) -> str:
        seen.append(by_url(tmp_path)[ONE].confirmed)
        return "y" if len(seen) == 1 else "q"

    run_label_loop(
        tmp_path, rec, exam=None, ask=ask, out=lambda _: None, now=lambda: T0
    )
    assert seen == [False, True]


def test_the_manifest_stays_valid_after_every_save(tmp_path: Path) -> None:
    rec = tree(tmp_path)
    loop(tmp_path, rec, "y", "q")
    load_tree(
        tmp_path
    )  # would raise ManifestMismatch if labels.yaml were not re-blessed


def test_a_hand_edited_tree_is_refused_not_blessed(tmp_path: Path) -> None:
    tree(tmp_path)
    (tmp_path / "labels.yaml").write_text("[]\n", encoding="utf-8")
    with pytest.raises(ManifestMismatch):
        answer_label(tmp_path, "sat", ONE, None, T0)


def test_a_confirmation_made_while_another_writer_ran_is_not_overwritten(
    tmp_path: Path,
) -> None:
    rec = tree(tmp_path)
    answer_label(tmp_path, "sat", ONE, "hub", T0)
    # A second writer saves from a fresh read, never from the copy it held earlier.
    answer_label(tmp_path, "sat", TWO, None, T0)
    saved = by_url(tmp_path)
    assert saved[ONE].label == "hub" and saved[TWO].confirmed
    assert rec.labels[0].label == "exam_file"  # the older in-memory copy is untouched


def test_labelling_one_exam_leaves_the_others_alone(tmp_path: Path) -> None:
    rec = Recordings(queries=queries("sat-01"))
    put(rec, search("sat-01", "tavily", 1, [ONE]))
    rec.labels = [
        label("sat", ONE, "exam_file", confirmed=False),
        label("enem", url("x", "download.inep.gov.br"), "hub", confirmed=False),
    ]
    write(tmp_path, rec)
    progress, _ = loop(tmp_path, load_tree(tmp_path), exam="enem")
    assert progress.confirmed == 0  # the enem label has no recorded hit to show


def test_an_unrecorded_label_is_not_offered(tmp_path: Path) -> None:
    tree(tmp_path)
    write_labels(
        tmp_path,
        [*read_labels(tmp_path), label("sat", url("old"), "hub", confirmed=False)],
    )
    progress, _ = loop(tmp_path, load_tree(tmp_path), "y", "y", "y")
    assert progress.confirmed == 3
    assert not by_url(tmp_path)[url("old")].confirmed


def test_a_save_waits_for_the_lock_a_publish_holds(tmp_path: Path, capsys) -> None:
    import threading

    tree(tmp_path)
    done = threading.Event()

    def save() -> None:
        answer_label(tmp_path, "sat", ONE, None, T0)
        done.set()

    with dumps_lock(tmp_path):
        worker = threading.Thread(target=save)
        worker.start()
        assert not done.wait(0.3)
    worker.join(5)
    assert done.is_set()
    assert "waiting for a dump" in capsys.readouterr().out


def test_the_time_of_a_confirmation_is_recorded(tmp_path: Path) -> None:
    tree(tmp_path)
    saved = answer_label(tmp_path, "sat", ONE, None, T0)
    assert isinstance(saved.confirmed_at, datetime) and saved.confirmed_at == T0
    assert DOMAIN in saved.url
