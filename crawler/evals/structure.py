"""Offline structure eval: does the multiple-choice check accept real papers?

The live run of 2026-12-03 proposed 28 candidates and passed none; the ENEM 2024 paper
it found failed ``not_mcq_structure``. Nothing measured that check on real files, so a
regression in it was invisible. This eval does, with no network, no keys and no money:

- **Gold set:** the PDFs the exam pipeline (spec 001) already fetched and a human
  approved, read from the pipeline's ledger and local blob store. ``paper`` files are
  positives (they must pass); ``key`` files are negatives (an answer key is not a
  multiple-choice paper and must fail).
- **Same path as a live run:** each file goes through the crawler's own steps
  (active-content refusal, the isolated PDF worker, adaptive page sampling, the
  structure detector and its gate), so a pass here is a pass there, up to the
  classifier and instruction-phrase checks that follow.

The files are never committed (copyright); the eval reports counts only. Run it after
``pipeline`` has fetched papers, passing the pipeline's ledger file::

    python -m crawler.evals.structure --ledger <pipeline ledger> --misses
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from scipy.stats import binomtest

from crawler.config import SAMPLE_MAX_PDF_PAGES
from crawler.contracts import redact_url
from crawler.evals.recall.progress import Progress, log, run_log
from crawler.guard import parse_pdf_isolated, pdf_active_markers
from crawler.sample import adaptive_pages, detect_structure, structure_passes

DEFAULT_BLOB_ROOT = Path(".pipeline-data")
# Gold roles and whether a file of that role must pass the structure check.
EXPECTED_PASS = {"paper": True, "key": False}


@dataclass(frozen=True)
class GoldFile:
    exam: str
    edition_id: str
    role: str
    url: str
    path: Path

    @property
    def should_pass(self) -> bool:
        return EXPECTED_PASS[self.role]


@dataclass(frozen=True)
class Outcome:
    file: GoldFile
    passed: bool
    items: int
    choice_counts: tuple[int, ...]
    pages_used: int
    reason: str | None  # why it could not be read, when it could not

    @property
    def correct(self) -> bool:
        return self.passed == self.file.should_pass


def gold_files(ledger: Path, blob_root: Path) -> list[GoldFile]:
    """Approved paper and key PDFs that exist in the local blob store.

    The latest review of a source wins, as in the pipeline, and a reopened one no longer
    counts until it is reviewed again. A file whose blob is missing
    is skipped, not failed: the eval measures the checker, not the fetch.
    """
    urls: dict[str, str] = {}
    fetches: dict[str, dict[str, object]] = {}
    reviews: dict[str, dict[str, object]] = {}
    with ledger.open(encoding="utf-8") as handle:
        for line in handle:
            row = json.loads(line)
            source = row["source_id"]
            if row["kind"] == "candidate":
                urls[source] = row["url"]
            elif row["kind"] == "fetch":
                fetches[source] = row
            elif row["kind"] == "review":
                reviews[source] = row
            elif row["kind"] == "review_reopened":
                reviews.pop(source, None)  # the approval no longer stands
    gold: list[GoldFile] = []
    for source, review in reviews.items():
        role = review.get("role")
        fetch = fetches.get(source)
        if review.get("decision") != "approved" or role not in EXPECTED_PASS:
            continue
        if not fetch or fetch.get("media_type") != "application/pdf":
            continue
        path = blob_root / "raw" / str(fetch["sha256"])
        if not path.exists():
            continue
        edition = str(review["edition_id"])
        gold.append(
            GoldFile(edition.split("-", 1)[0], edition, str(role), urls[source], path)
        )
    return sorted(gold, key=lambda g: (g.exam, g.role, g.edition_id, g.url))


def evaluate(file: GoldFile) -> Outcome:
    body = file.path.read_bytes()
    if pdf_active_markers(body):
        return Outcome(file, False, 0, (), 0, "active_pdf")
    pdf = parse_pdf_isolated(body, SAMPLE_MAX_PDF_PAGES)
    if pdf.active:
        return Outcome(file, False, 0, (), 0, "active_pdf")
    if not pdf.parsed:
        reason = "password_required" if pdf.password_required else "unparsable"
        return Outcome(file, False, 0, (), 0, "aborted" if pdf.aborted else reason)
    text, used = adaptive_pages(pdf.text.split("\f"))
    structure = detect_structure(text)
    return Outcome(
        file,
        structure_passes(structure),
        structure.item_count,
        structure.choice_counts,
        used,
        None,
    )


def evaluate_all(gold: list[GoldFile]) -> list[Outcome]:
    """``evaluate`` for each file, logged: hundreds of files take minutes.

    No heartbeat is needed: the PDF worker's timeout ends each file within seconds.
    """
    progress = Progress()
    progress.phase("structure eval", len(gold))
    outcomes = []
    for file in gold:
        with progress.unit(f"{file.exam} {file.role} {redact_url(file.url)}") as unit:
            outcome = evaluate(file)
            unit.outcome = outcome.reason or ("passed" if outcome.passed else "failed")
        outcomes.append(outcome)
    log.info("structure eval: finished, %s", progress.status())
    return outcomes


def summarise(outcomes: list[Outcome]) -> dict[str, Any]:
    groups: dict[tuple[str, str], list[Outcome]] = defaultdict(list)
    for outcome in outcomes:
        groups[(outcome.file.exam, outcome.file.role)].append(outcome)
    rows = []
    for (exam, role), group in sorted(groups.items()):
        rows.append(
            {
                "exam": exam,
                "role": role,
                "files": len(group),
                "passed": sum(o.passed for o in group),
                "correct": sum(o.correct for o in group),
                "unread": dict(Counter(o.reason for o in group if o.reason)),
            }
        )
    papers = [o for o in outcomes if o.file.role == "paper"]
    keys = [o for o in outcomes if o.file.role == "key"]
    return {
        "rows": rows,
        "paper_recall": rate(sum(o.passed for o in papers), len(papers)),
        "key_false_pass_rate": rate(sum(o.passed for o in keys), len(keys)),
    }


@dataclass(frozen=True)
class Rate:
    """A share of files with its 95% confidence interval."""

    part: int
    whole: int
    value: float
    low: float
    high: float

    def __str__(self) -> str:
        return (
            f"{self.value:.3f} (95% CI {self.low:.3f} to {self.high:.3f}, "
            f"{self.part}/{self.whole})"
        )


def rate(part: int, whole: int) -> Rate | None:
    """``part`` of ``whole`` with a Wilson interval, or None when there are no files.

    Wilson, not the normal approximation: these rates sit near 0 and 1, where the
    normal interval collapses to zero width and would claim certainty. It treats files
    as independent, but papers of one exam share a layout and tend to pass or fail
    together, so the real uncertainty is wider than the interval.
    """
    if not whole:
        return None
    interval = binomtest(part, whole).proportion_ci(method="wilson")
    return Rate(part, whole, part / whole, float(interval.low), float(interval.high))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m crawler.evals.structure")
    # Required, never defaulted: the crawler package does not name the pipeline's
    # ledger (tests/crawler/test_crawler_guard.py); this eval only reads it.
    parser.add_argument("--ledger", type=Path, required=True)
    parser.add_argument(
        "--blob-root",
        type=Path,
        default=Path(os.environ.get("PIPELINE_BLOB_ROOT") or DEFAULT_BLOB_ROOT),
    )
    parser.add_argument("--exam", action="append", help="limit to these exams")
    parser.add_argument("--limit", type=int, help="at most N files per exam and role")
    parser.add_argument("--misses", action="store_true", help="list every wrong file")
    args = parser.parse_args(argv)

    gold = gold_files(args.ledger, args.blob_root)
    if args.exam:
        gold = [g for g in gold if g.exam in args.exam]
    if args.limit:
        taken: Counter[tuple[str, str]] = Counter()
        kept = []
        for g in gold:
            if taken[(g.exam, g.role)] < args.limit:
                taken[(g.exam, g.role)] += 1
                kept.append(g)
        gold = kept
    if not gold:
        print("no gold files found; fetch papers with the pipeline first")
        return 2

    with run_log(None):
        outcomes = evaluate_all(gold)
    summary = summarise(outcomes)
    print(f"{'exam':<14}{'role':<7}{'files':>6}{'passed':>8}{'correct':>9}  unread")
    for row in summary["rows"]:
        print(
            f"{row['exam']:<14}{row['role']:<7}{row['files']:>6}{row['passed']:>8}"
            f"{row['correct']:>9}  {row['unread'] or ''}"
        )
    print(f"paper recall: {summary['paper_recall']}")
    print(f"key false-pass rate: {summary['key_false_pass_rate']}")
    print("(intervals treat files as independent; one exam's files are not, so read")
    print(" them as a lower bound on the uncertainty)")
    if args.misses:
        for o in outcomes:
            if not o.correct:
                print(
                    f"MISS {o.file.role:<5} items={o.items:<3} "
                    f"choices={list(o.choice_counts)[:12]} pages={o.pages_used} "
                    f"{o.reason or ''} {o.file.url}"
                )
    return 0


if __name__ == "__main__":
    sys.exit(main())
