"""``crawler eval label``: a person confirms or corrects each suggested label.

Every URL and title came from the web, so each value is printed through ``printable()``,
which escapes control characters, ANSI escape sequences and bidi overrides: a crafted
title cannot drive the terminal. The recording keeps the original value.

Each answer is saved at once under the dumps lock, so the loop can be stopped and
resumed, and a dump that publishes meanwhile merges against the labels it re-reads,
never against an older copy (recordings rules 4 and 6). A label file's hash is part of
``MANIFEST.json``, so a save re-blesses the manifest in the same locked step.
"""

from __future__ import annotations

import hashlib
import unicodedata
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

import yaml

from crawler.contracts import normalise_url
from crawler.evals.recall.recordings import (
    ExpectedFile,
    HitLabel,
    LabelValue,
    RecordingError,
    Recordings,
    dump_yaml,
    dumps_lock,
    replace_recording,
    verify_manifest,
)
from crawler.evals.recall.suggest import Hit, recorded_hits

LABELS = "labels.yaml"
KEYS: dict[str, LabelValue] = {"e": "exam_file", "h": "hub", "i": "irrelevant"}
PROMPT = "[y] confirm  [e] exam_file  [h] hub  [i] irrelevant  [s] skip  [q] quit: "
WAIT_MESSAGE = "waiting for a dump that is publishing; labels save when it finishes…"

# The hub set (FR-005a): the two College Board pages are fixed anchors, because the
# paper page holds the 54 PDFs and the landing page reaches them only at hop 1.
PAPER_HUB = "https://satsuite.collegeboard.org/practice/practice-tests/paper"
LANDING_HUB = "https://satsuite.collegeboard.org/practice/practice-tests"
ANCHOR_HUBS = (("sat", PAPER_HUB), ("sat", LANDING_HUB))
HUBS_PER_EXAM = 5


def printable(text: str) -> str:
    """``text`` with control and format (bidi, zero-width) characters escaped.

    An ESC is escaped like any control character, so an ANSI sequence is shown as text
    and never reaches the terminal as a command.
    """
    out: list[str] = []
    for char in text:
        category = unicodedata.category(char)
        if category[0] == "C":
            code = ord(char)
            out.append(f"\\x{code:02x}" if code < 0x100 else f"\\u{code:04x}")
        else:
            out.append(char)
    return "".join(out)


def read_labels(root: Path) -> list[HitLabel]:
    path = root / LABELS
    if not path.is_file():
        return []
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or []
    except yaml.YAMLError as error:
        raise RecordingError(f"{LABELS}: not valid YAML ({error})") from None
    return [HitLabel.model_validate(item) for item in raw]


def write_labels(root: Path, labels: list[HitLabel]) -> str:
    """Write ``labels.yaml`` sorted by (exam, url) and re-bless the manifest.

    The caller holds ``dumps_lock``.
    """
    ordered = sorted(labels, key=lambda x: (x.exam, x.url))
    text = dump_yaml([x.model_dump(mode="json") for x in ordered])
    return replace_recording(root, LABELS, text)


Answer = tuple[str, str, LabelValue | None]


def answer_labels(
    root: Path, answers: Sequence[Answer], now: datetime
) -> list[HitLabel]:
    """Confirm several labels in one locked write (``None`` keeps the suggestion).

    Every answer is checked before anything is written, so one unknown URL leaves the
    file as it was. The web page confirms a page of rows at a time through this.
    """
    wanted = {(exam, normalise_url(url)): value for exam, url, value in answers}
    with dumps_lock(root, notify=[WAIT_MESSAGE]):
        verify_manifest(root)
        labels = read_labels(root)
        known = {(label.exam, label.url) for label in labels}
        for exam, url in wanted:
            if (exam, url) not in known:
                raise RecordingError(f"no label for {exam} {url}")
        saved: list[HitLabel] = []
        for index, label in enumerate(labels):
            key = (label.exam, label.url)
            if key in wanted:
                labels[index] = label.model_copy(
                    update={
                        "label": wanted[key] or label.suggested,
                        "confirmed": True,
                        "confirmed_at": now,
                    }
                )
                saved.append(labels[index])
        if saved:
            write_labels(root, labels)
        return saved


def answer_label(
    root: Path, exam: str, url: str, value: LabelValue | None, now: datetime
) -> HitLabel:
    """Confirm one label (``None`` keeps the suggestion) and save under the lock."""
    return answer_labels(root, [(exam, url, value)], now)[0]


@dataclass(frozen=True)
class Progress:
    confirmed: int
    corrected: int
    skipped: int
    remaining: int


def pending(
    root: Path, rec: Recordings, exam: str | None
) -> list[tuple[HitLabel, Hit]]:
    """Unconfirmed labels of URLs still recorded, in (exam, URL) order."""
    titles = {(h.exam, normalise_url(h.url)): h for h in recorded_hits(rec)}
    found = []
    for label in read_labels(root):
        hit = titles.get((label.exam, label.url))
        if label.confirmed or hit is None or (exam and label.exam != exam):
            continue
        found.append((label, hit))
    return found


def run_label_loop(
    root: Path,
    rec: Recordings,
    *,
    exam: str | None,
    ask: Callable[[str], str],
    out: Callable[[str], None],
    now: Callable[[], datetime],
) -> Progress:
    """Ask for one key per unconfirmed label until none are left or the person quits."""
    todo = pending(root, rec, exam)
    confirmed = corrected = skipped = 0
    for position, (label, hit) in enumerate(todo, start=1):
        out(
            f"\n[{position}/{len(todo)}] {printable(label.exam)}\n"
            f"  title: {printable(hit.title)}\n"
            f"  url:   {printable(hit.url)}\n"
            f"  suggested: {label.suggested}"
        )
        while True:
            key = ask(PROMPT).strip().lower()[:1]
            if key in {"y", "s", "q", *KEYS}:
                break
            out("one of y e h i s q")
        if key == "q":
            return Progress(confirmed, corrected, skipped, len(todo) - position + 1)
        if key == "s":
            skipped += 1
            continue
        value = KEYS.get(key)
        saved = answer_label(root, label.exam, label.url, value, now())
        confirmed += 1
        corrected += saved.label != saved.suggested
    return Progress(confirmed, corrected, skipped, skipped)


def handle_label(args: Any, env: Any, now: datetime) -> int:
    """``crawler eval label``: needs a terminal, makes no request, spends nothing."""
    import sys

    from crawler.evals.recall.cli import Precondition, dumps_root
    from crawler.evals.recall.recordings import load_tree

    root = dumps_root(env)
    if getattr(args, "web", False):
        from crawler.evals.recall.label_web import serve

        return serve(root, port=args.port, exam=args.exam)
    if not sys.stdin.isatty():
        raise Precondition("labelling needs a terminal (stdin is not a TTY)")
    progress = run_label_loop(
        root,
        load_tree(root),
        exam=args.exam,
        ask=input,
        out=print,
        now=lambda: datetime.now(UTC),
    )
    print(
        f"confirmed {progress.confirmed} ({progress.corrected} corrected), "
        f"skipped {progress.skipped}, {progress.remaining} still unconfirmed"
    )
    return 0


# --- the hub set (FR-005a) -----------------------------------------------------------


@dataclass(frozen=True)
class SelectedHub:
    exam: str
    url: str
    source: Literal["anchor", "e1_label"]
    rank: int | None


def best_ranks(rec: Recordings) -> dict[tuple[str, str], int]:
    """The best rank of each (exam, URL) across every query, provider and page."""
    exam_of = {q.id: q.exam for q in rec.queries.queries}
    ranks: dict[tuple[str, str], int] = {}
    for dump in rec.searches.values():
        for hit in dump.hits:
            key = (exam_of[dump.query_id], normalise_url(hit.url))
            ranks[key] = min(hit.rank, ranks.get(key, hit.rank))
    return ranks


def select_hubs(rec: Recordings) -> list[SelectedHub]:
    """The two anchors, then up to 5 confirmed ``hub`` labels per exam, best rank first.

    A hub found only by a site list has no search rank; it comes after the ranked ones,
    by URL, so the choice is stable. An anchor never takes one of an exam's 5 places.
    Blocked hubs are not filtered here: they stay in the set and E2 reports them. A hub
    known only from the sample of rejected URLs is left out: the crawler would never
    reach it, so its links say nothing about the crawler's harvest.
    """
    sampled: set[tuple[str, str]] = set()
    listed: set[tuple[str, str]] = set()
    for site in rec.sites.values():
        sampled |= {(site.exam, normalise_url(u)) for u, _ in site.rejected_sample}
        listed |= {(site.exam, normalise_url(u)) for u, _ in site.candidates}
    anchors = {(exam, normalise_url(url)) for exam, url in ANCHOR_HUBS}
    chosen = [SelectedHub(exam, url, "anchor", None) for exam, url in ANCHOR_HUBS]
    ranks = best_ranks(rec)
    by_exam: dict[str, list[SelectedHub]] = {}
    for label in rec.labels:
        key = (label.exam, label.url)
        if not label.confirmed or label.label != "hub" or key in anchors:
            continue
        if key in sampled and key not in listed and key not in ranks:
            continue
        hub = SelectedHub(label.exam, label.url, "e1_label", ranks.get(key))
        by_exam.setdefault(label.exam, []).append(hub)
    for exam in sorted(by_exam):
        hubs = sorted(by_exam[exam], key=lambda h: (h.rank is None, h.rank or 0, h.url))
        chosen.extend(hubs[:HUBS_PER_EXAM])
    return chosen


# --- crawler eval hubs: people write the expected files (FR-005) ----------------------

EXPECTED = "expected.yaml"
EXPECTED_HEADER = """\
# Expected exam files per hub (spec 005, FR-005). Written by people, never by a dump.
# For each hub, list the files you find on the page (hop 0) or one same-site page away
# (hop 1), from the page itself, not from what the crawler harvested:
#   - {url: https://.../paper.pdf, role: paper, hop: 0}
#   - {url: https://.../answers.pdf, role: key, hop: 1}
"""


@dataclass(frozen=True)
class HubStatus:
    recorded: list[SelectedHub]
    missing: list[SelectedHub]


def hub_status(rec: Recordings) -> HubStatus:
    have = {normalise_url(url) for url in rec.hubs}
    chosen = select_hubs(rec)
    return HubStatus(
        recorded=[h for h in chosen if normalise_url(h.url) in have],
        missing=[h for h in chosen if normalise_url(h.url) not in have],
    )


def expected_template(
    current: Mapping[str, list[ExpectedFile]], hubs: Sequence[SelectedHub]
) -> str:
    """The current expectations plus an empty list for each recorded hub without one.

    Expectations for hubs that left the set stay, so a person's work is never lost.
    """
    merged = {
        url: [f.model_dump(mode="json") for f in files]
        for url, files in current.items()
    }
    for hub in hubs:
        merged.setdefault(hub.url, [])
    return EXPECTED_HEADER + dump_yaml(dict(sorted(merged.items())))


def parse_expected(text: str) -> dict[str, list[ExpectedFile]]:
    """Validate an edited ``expected.yaml``: unknown fields and bad roles fail."""
    raw = yaml.safe_load(text) or {}
    if not isinstance(raw, dict):
        raise RecordingError("expected.yaml must map each hub URL to a list of files")
    out: dict[str, list[ExpectedFile]] = {}
    for url, files in raw.items():
        if not isinstance(files, list):
            raise RecordingError(f"expected files of {url} must be a list")
        out[str(url)] = [ExpectedFile.model_validate(f) for f in files]
    return out


BASE_MARK = "# base: "


def _base_line(root: Path) -> str:
    """Names the file an export started from, so an import can spot a later save."""
    path = root / EXPECTED
    digest = hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else "none"
    return f"{BASE_MARK}{digest}\n"


def export_expected(root: Path, rec: Recordings, target: Path) -> None:
    """Write the expectations to ``target`` for a person to edit in any way they like.

    The crawler never starts an editor: which programs run is decided in the code, not
    by a setting of the machine it runs on. An existing file is never overwritten,
    because it may hold an edit that is not imported yet.
    """
    text = _base_line(root) + expected_template(rec.expected, hub_status(rec).recorded)
    try:
        with target.open("x", encoding="utf-8") as handle:
            handle.write(text)
    except FileExistsError:
        raise RecordingError(f"{target} exists; it was not overwritten") from None
    except OSError as error:
        raise RecordingError(f"cannot write {target}: {error.strerror}") from None


def import_expected(
    root: Path, rec: Recordings, source: Path
) -> dict[str, list[ExpectedFile]] | None:
    """Validate an edited export and save it under the lock; ``source`` is only read.

    Returns ``None`` when nothing was changed. Refused when ``expected.yaml`` was saved
    after the export, so one person's edit never silently replaces another's.
    """
    try:
        text = source.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        raise RecordingError(f"cannot read {source}: {error}") from None
    base, _, body = text.partition("\n")
    if not base.startswith(BASE_MARK):
        raise RecordingError(
            f"{source} does not start with its '{BASE_MARK.strip()}' line: "
            "edit a file written by `crawler eval hubs --export`"
        )
    try:
        expected = parse_expected(body)
    except (ValueError, yaml.YAMLError) as error:
        raise RecordingError(f"{source}: {error}") from error
    with dumps_lock(root, notify=[WAIT_MESSAGE]):
        if base.strip() != _base_line(root).strip():
            raise RecordingError(
                f"{EXPECTED} was changed after {source} was exported: "
                "export again and repeat your edit there"
            )
        if body == expected_template(rec.expected, hub_status(rec).recorded):
            return None
        replace_recording(root, EXPECTED, body)
    return expected


def handle_hubs(args: Any, env: Any, now: datetime) -> int:
    """``crawler eval hubs``: makes no request and spends nothing."""
    from crawler.evals.recall.cli import dumps_root
    from crawler.evals.recall.recordings import load_tree

    root = dumps_root(env)
    rec = load_tree(root)
    status = hub_status(rec)
    print(f"hub set: {len(status.recorded) + len(status.missing)} hubs")
    for hub in [*status.recorded, *status.missing]:
        mark = "recorded" if hub in status.recorded else "MISSING "
        rank = "anchor" if hub.rank is None and hub.source == "anchor" else hub.rank
        print(f"  {mark}  {hub.exam:<13} rank {rank!s:<6} {printable(hub.url)}")
    if status.missing:
        print(
            f"{len(status.missing)} hubs have no recording yet; record them with:\n"
            "  uv run --extra crawler --extra pipeline crawler eval dump --only hubs"
        )
    if args.export_file:
        export_expected(root, rec, args.export_file)
        print(
            f"wrote {args.export_file}; edit it, then save it with:\n"
            f"  crawler eval hubs --import {args.export_file}"
        )
    elif args.import_file:
        saved = import_expected(root, rec, args.import_file)
        print(
            "expected.yaml unchanged"
            if saved is None
            else f"saved expected files for {sum(1 for v in saved.values() if v)} hubs"
        )
    elif status.recorded:
        print("to fill in the expected files: crawler eval hubs --export FILE")
    return 0
