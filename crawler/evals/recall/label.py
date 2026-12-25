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

import os
import shlex
import subprocess
import tempfile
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


def edit_expected(
    root: Path, rec: Recordings, editor: Callable[[Path], int]
) -> dict[str, list[ExpectedFile]] | None:
    """Open the expectations in an editor; save them under the lock when they validate.

    The edit happens on a copy, without the lock, so a long edit never blocks a dump.
    A copy that does not validate is kept and named in the error, so no work is lost.
    Returns ``None`` when the person left the file unchanged.
    """
    status = hub_status(rec)
    path = root / EXPECTED
    opened = path.read_bytes() if path.is_file() else None
    before = expected_template(rec.expected, status.recorded)
    with tempfile.NamedTemporaryFile(
        "w", suffix=".yaml", prefix="expected-", delete=False, encoding="utf-8"
    ) as handle:
        handle.write(before)
        copy = Path(handle.name)
    if editor(copy) != 0:
        raise RecordingError(f"the editor failed; your copy is {copy}")
    after = copy.read_text(encoding="utf-8")
    if after == before:
        copy.unlink()
        return None
    try:
        expected = parse_expected(after)
    except (RecordingError, ValueError) as error:
        raise RecordingError(f"{error}; your edited copy is kept at {copy}") from error
    with dumps_lock(root, notify=[WAIT_MESSAGE]):
        if (path.read_bytes() if path.is_file() else None) != opened:
            raise RecordingError(
                f"{EXPECTED} was changed while you edited it; "
                f"your edited copy is kept at {copy}"
            )
        replace_recording(root, EXPECTED, after)
    copy.unlink()
    return expected


def run_editor(env: Mapping[str, str]) -> Callable[[Path], int]:
    command = env.get("VISUAL") or env.get("EDITOR")
    if not command:
        from crawler.evals.recall.cli import Precondition

        raise Precondition("set $EDITOR (or $VISUAL) to edit expected.yaml")

    def edit(path: Path) -> int:
        return subprocess.call([*shlex.split(command), str(path)])

    return edit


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
    if not status.recorded:
        return 0
    saved = edit_expected(root, rec, run_editor({**os.environ, **env}))
    print(
        "expected.yaml unchanged"
        if saved is None
        else (f"saved expected files for {sum(1 for v in saved.values() if v)} hubs")
    )
    return 0
