"""A write cut off in the middle must not block the next command (FR-037, R6)."""

from __future__ import annotations

from pathlib import Path

import pytest

from pipeline.manifests import LedgerError, append_events, read_ledger

AT = "2026-01-01T00:00:00Z"


def _ledger(tmp_path: Path, notes: tuple[str, ...] = ("one", "two")) -> Path:
    path = tmp_path / "ledger.jsonl"
    append_events(path, [("review", {"note": note}) for note in notes], at=AT)
    return path


def _append(path: Path, note: str = "next") -> list[int]:
    append_events(path, [("review", {"note": note})], at=AT)
    return [event.seq for event in read_ledger(path)]


def test_an_append_after_a_torn_line_drops_only_the_torn_line(tmp_path: Path) -> None:
    path = _ledger(tmp_path)
    whole = path.read_bytes()
    path.write_bytes(whole + b'{"at":"2026-01-01T00:00:00Z","kind":"rev')

    assert _append(path) == [1, 2, 3]
    assert path.read_bytes().startswith(whole)


def test_a_complete_event_without_its_newline_is_kept(tmp_path: Path) -> None:
    path = _ledger(tmp_path)
    path.write_bytes(path.read_bytes().removesuffix(b"\n"))

    assert _append(path) == [1, 2, 3]
    assert [e.fields["note"] for e in read_ledger(path)] == ["one", "two", "next"]


def test_a_tear_inside_a_character_is_ignored_and_repaired(tmp_path: Path) -> None:
    path = _ledger(tmp_path, ("one", "שלום"))
    data = path.read_bytes()
    cut = data.rindex("ם".encode()) + 1  # half of a two-byte character
    path.write_bytes(data[:cut])

    assert [event.seq for event in read_ledger(path)] == [1]
    assert _append(path) == [1, 2]


def test_an_intact_ledger_is_left_byte_for_byte(tmp_path: Path) -> None:
    path = _ledger(tmp_path)
    before = path.read_bytes()

    _append(path)

    assert path.read_bytes().startswith(before)


def test_damage_in_the_middle_is_still_refused(tmp_path: Path) -> None:
    path = _ledger(tmp_path)
    first, second = path.read_bytes().splitlines(keepends=True)
    path.write_bytes(first[:20] + b"\n" + second)

    with pytest.raises(LedgerError):
        _append(path)


@pytest.mark.parametrize("line", [b'{"seq":3,"note":"by hand"}', b'["by hand"]', b"3"])
def test_a_parseable_last_line_that_is_not_an_event_is_refused_and_kept(
    tmp_path: Path, line: bytes
) -> None:
    """A torn write is never valid JSON, so this is someone's edit: do not delete it."""
    path = _ledger(tmp_path)
    path.write_bytes(path.read_bytes() + line)
    before = path.read_bytes()

    with pytest.raises(LedgerError):
        _append(path)

    assert path.read_bytes().startswith(before)
