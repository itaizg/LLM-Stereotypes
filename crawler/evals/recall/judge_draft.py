"""A second opinion on a drafted ``expected.yaml``: a model reads a sample of each hub.

Why this exists: the draft was made by rules from the recorded pages, and a person
has to verify 7,000 files. A model that reads a sample of every hub (files the draft
kept and files it left out) tells the person where to look first. It is advice only:

* its verdicts go to a report, never into ``expected.yaml``, so ground truth stays
  written by people (spec FR-005) and E2 never grades against a model's guess;
* it sends only URLs and link texts of public pages, never page text or a key;
* it is a paid, live step: it shows its plan and asks a person at the terminal first.

Run it with ``python -m crawler.evals.recall.judge_draft <draft.yaml>``.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import sys
from collections import Counter
from collections.abc import Awaitable, Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

import httpx

from crawler.contracts import normalise_url, redact_url
from crawler.evals.recall.label import parse_expected
from crawler.evals.recall.progress import HEARTBEAT_S, Progress, log, run_log
from crawler.evals.recall.recordings import (
    DUMPS_DIR,
    ExpectedFile,
    HubRecording,
    Recordings,
    load_tree,
)
from crawler.harvest import is_document_url

MODEL = "gemini-4-hydrogen"
KEY_ENV = "GEMINI_API_KEY"
ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"
SAMPLE = 30
# Status codes worth waiting for. A 503 "high demand" lasted over 15 minutes on two
# models on 2026-12-20, so one 5 s retry cannot ride it out: wait in growing steps.
# The steps are a guess, not a measurement; Retry-After wins when the server sends it.
BUSY = frozenset({429, 500, 502, 503, 504})
BACKOFF_S = (5.0, 30.0, 120.0)
RETRY_AFTER_MAX_S = 300.0
# Only these mean "the service is overloaded" rather than "this request is broken".
OVERLOADED = frozenset({429, 503})
STOP_AFTER = 3  # hubs in a row that stay overloaded after every retry
RESULTS = Path(__file__).resolve().parents[3] / "results" / "crawler" / "evals"

Judge = Callable[[str], Awaitable[str]]
Section = Literal["kept", "left_out"]

# A model's answer per file. ``kept`` files can be right, have the wrong role, or not be
# an exam file; ``left_out`` files can be rightly left out or should have been kept.
KEPT_VERDICTS = ("agree", "wrong_role", "not_exam_file")
LEFT_OUT_VERDICTS = ("agree", "should_include")


@dataclass(frozen=True)
class Item:
    id: str
    section: Section
    url: str
    anchor: str
    hop: int
    role: str | None  # the draft's role for a kept file


@dataclass
class HubResult:
    hub: str
    exam: str
    kept: int
    left_out: int
    sampled: int = 0
    verdicts: Counter[str] = field(default_factory=Counter)
    flagged: list[dict[str, str]] = field(default_factory=list)
    unjudged: int = 0
    error: str | None = None


def file_links(rec: Recordings, hub: HubRecording) -> dict[str, tuple[int, str, str]]:
    """Every document link on the hub (hop 0) and its recorded children (hop 1)."""
    found: dict[str, tuple[int, str, str]] = {}
    for url, anchor in hub.links:
        if is_document_url(url):
            found.setdefault(normalise_url(url), (0, url, anchor or ""))
    for child in hub.children:
        page = rec.hubs.get(child)
        for url, anchor in page.links if page else ():
            if is_document_url(url):
                found.setdefault(normalise_url(url), (1, url, anchor or ""))
    return found


def retry_after(headers: httpx.Headers, default: float) -> float:
    """The server's ``Retry-After`` in seconds, kept within bounds, else ``default``."""
    try:
        value = float(headers.get("retry-after", ""))
    except ValueError:
        return default
    return min(max(value, 0.0), RETRY_AFTER_MAX_S)


def is_overloaded(error: Exception) -> bool:
    return (
        isinstance(error, httpx.HTTPStatusError)
        and error.response.status_code in OVERLOADED
    )


def spread[T](items: Sequence[T], n: int) -> list[T]:
    """``n`` items spaced evenly through ``items``: stable, and not just the first n."""
    if len(items) <= n:
        return list(items)
    return [items[i * len(items) // n] for i in range(n)]


def hub_items(
    rec: Recordings, hub: HubRecording, kept: Sequence[ExpectedFile], n: int
) -> tuple[list[Item], int, int]:
    """A sample of the kept and left-out files of one hub, and the two totals."""
    drafted = {normalise_url(f.url): f for f in kept}
    seen = file_links(rec, hub)
    anchors = {key: anchor for key, (_, _, anchor) in seen.items()}
    kept_rows = sorted(drafted.items(), key=lambda kv: (kv[1].hop, kv[0]))
    out_rows = sorted(
        (kv for kv in seen.items() if kv[0] not in drafted), key=lambda kv: kv[0]
    )
    items = [
        Item(f"k{i}", "kept", f.url, anchors.get(key, ""), f.hop, f.role)
        for i, (key, f) in enumerate(spread(kept_rows, n), 1)
    ] + [
        Item(f"x{i}", "left_out", url, anchor, hop, None)
        for i, (_, (hop, url, anchor)) in enumerate(spread(out_rows, n), 1)
    ]
    return items, len(kept_rows), len(out_rows)


def build_prompt(hub: HubRecording, items: Sequence[Item]) -> str:
    """The question, the rules the draft followed, and one line per sampled file."""
    lines = [
        f"{i.id} | {i.section} | role={i.role or '-'} | hop {i.hop} | "
        f"{redact_url(i.url)} | {i.anchor[:80]}"
        for i in items
    ]
    return (
        "You review a draft list of exam files for one web page.\n"
        f"Exam: {hub.exam}. Hub page: {redact_url(hub.url)}\n"
        "An exam file is a past or practice exam paper (role paper) or its answer key, "
        "solutions or explanations (role key), for THIS exam. Guides, brochures, "
        "scoring guides, answer sheets, lessons, news, audio and other exams are not.\n"
        "Hop 0 means the link is on the hub page; hop 1 means it is on a page the hub "
        "links to.\n"
        "Section kept: the draft says each is an exam file with that role. Answer "
        f"{' | '.join(KEPT_VERDICTS)}.\n"
        "Section left_out: the draft says each is NOT an exam file. Answer "
        f"{' | '.join(LEFT_OUT_VERDICTS)}.\n"
        "Judge only from the URL and link text. Reply with JSON only, no prose: "
        '{"items": [{"id": "k1", "verdict": "...", "reason": "five words"}]}\n\n'
        + "\n".join(lines)
    )


def parse_answer(text: str) -> dict[str, tuple[str, str]]:
    """``{id: (verdict, reason)}`` from the model's reply; a fenced block is allowed."""
    body = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip())
    data = json.loads(body)
    return {
        str(row["id"]): (str(row["verdict"]), str(row.get("reason", "")))
        for row in data["items"]
    }


async def judge_hub(
    rec: Recordings,
    hub: HubRecording,
    kept: Sequence[ExpectedFile],
    judge: Judge,
    n: int,
) -> HubResult:
    items, n_kept, n_out = hub_items(rec, hub, kept, n)
    result = HubResult(hub.url, hub.exam, n_kept, n_out, sampled=len(items))
    if not items:
        return result
    answer = parse_answer(await judge(build_prompt(hub, items)))
    for item in items:
        verdict, reason = answer.get(item.id, ("unjudged", "no answer for this file"))
        allowed = KEPT_VERDICTS if item.section == "kept" else LEFT_OUT_VERDICTS
        if verdict not in allowed:
            verdict, reason = "unjudged", f"unknown verdict {verdict!r}"
        key = f"{item.section}:{verdict}"
        result.verdicts[key] += 1
        if verdict == "unjudged":
            result.unjudged += 1
        elif verdict != "agree":
            result.flagged.append(
                {"url": item.url, "section": item.section, "hop": str(item.hop),
                 "draft_role": item.role or "", "verdict": verdict, "reason": reason}
            )  # fmt: skip
    return result


async def judge_draft(
    rec: Recordings,
    draft: Mapping[str, Sequence[ExpectedFile]],
    judge: Judge,
    *,
    n: int = SAMPLE,
    heartbeat_s: float = HEARTBEAT_S,
    skip: Collection[str] = (),
    on_result: Callable[[HubResult], None] | None = None,
    stop_after: int = STOP_AFTER,
) -> list[HubResult]:
    """Judge each recorded hub of the draft: one call per hub, one hub at a time.

    ``skip`` holds hubs already judged (a resumed run); ``on_result`` is called after
    each hub so a caller can save it: a paid answer must survive a later failure.
    After ``stop_after`` hubs in a row that stay overloaded despite every retry, the
    run stops: more requests into an overload only add refusals. The hubs not tried are
    left out of the results, so ``--resume`` picks them up.
    """
    by_url = {h.url: h for h in rec.hubs.values()}
    todo = [
        (url, files)
        for url, files in draft.items()
        if url in by_url and url not in skip
    ]
    for url in draft.keys() - by_url.keys():
        log.warning("hub %s is in the draft but not recorded; skipped", redact_url(url))
    progress, results = Progress(), []
    overloaded_in_a_row = 0
    progress.phase("judge hubs", len(todo))
    async with progress.heartbeat(heartbeat_s):
        for url, files in todo:
            hub = by_url[url]
            try:
                with progress.unit(redact_url(url)) as unit:
                    result = await judge_hub(rec, hub, files, judge, n)
                    flagged = len(result.flagged)
                    unit.outcome = f"{result.sampled} sampled, {flagged} flagged"
            except (httpx.HTTPError, ValueError, KeyError, TypeError) as error:
                # progress.unit already logged the failure; the report keeps it too
                reason = f"{type(error).__name__}: {error}".rstrip(": ")
                result = HubResult(url, hub.exam, len(files), 0, error=reason)
                overloaded_in_a_row = (
                    overloaded_in_a_row + 1 if is_overloaded(error) else 0
                )
            else:
                if result.sampled:  # a hub with nothing to ask made no request
                    overloaded_in_a_row = 0
            results.append(result)
            if on_result:
                on_result(result)
            if overloaded_in_a_row >= stop_after:
                left = len(todo) - len(results)
                log.error(
                    "the model stayed overloaded for %d hubs in a row; stopping with "
                    "%d hubs not tried. Rerun later with --resume",
                    overloaded_in_a_row, left,
                )  # fmt: skip
                break
    return results


def gemini(
    client: httpx.AsyncClient,
    model: str,
    key: str,
    *,
    reasoning_effort: str | None = None,
    backoff: Sequence[float] = BACKOFF_S,
) -> Judge:
    """A ``Judge`` over Gemini's OpenAI-compatible endpoint.

    One retry on a timeout. A 429/5xx is retried after each wait in ``backoff`` (or the
    server's ``Retry-After``). ``reasoning_effort`` is sent only when set:
    a thinking model can take minutes on a long list, and an unknown field is better
    left out than guessed.
    """

    async def ask(prompt: str) -> str:
        body: dict[str, object] = {
            "model": model,
            "messages": [{"role": "user", "content": prompt}],
        }
        if reasoning_effort:
            body["reasoning_effort"] = reasoning_effort
        timed_out, busy = False, 0
        while True:
            try:
                reply = await client.post(
                    ENDPOINT, json=body, headers={"Authorization": f"Bearer {key}"}
                )
            except httpx.TimeoutException as error:
                if timed_out:
                    raise
                timed_out = True
                log.warning("model timed out (%s), retrying once", type(error).__name__)
                continue
            if reply.status_code in BUSY and busy < len(backoff):
                wait = retry_after(reply.headers, backoff[busy])
                busy += 1
                log.warning(
                    "model answered %s, retry %d of %d in %.0fs",
                    reply.status_code, busy, len(backoff), wait,
                )  # fmt: skip
                await asyncio.sleep(wait)
                continue
            reply.raise_for_status()
            return str(reply.json()["choices"][0]["message"]["content"])

    return ask


def summary(results: Sequence[HubResult]) -> dict[str, object]:
    total: Counter[str] = Counter()
    for r in results:
        total.update(r.verdicts)
    return {
        "hubs": len(results),
        "failed_hubs": sum(1 for r in results if r.error),
        "verdicts": dict(sorted(total.items())),
    }


def table(results: Sequence[HubResult]) -> str:
    rows = ["flagged  sampled  kept  left out  hub"]
    for r in sorted(results, key=lambda r: -len(r.flagged)):
        flag = "ERROR" if r.error else str(len(r.flagged))
        rows.append(
            f"{flag:>7}  {r.sampled:>7}  {r.kept:>4}  {r.left_out:>8}  {r.hub[:80]}"
        )
    return "\n".join(rows)


def write_report(path: Path, model: str, results: Sequence[HubResult]) -> None:
    """Save the report; called after every hub, so an interrupted run keeps its work."""
    report = {
        "model": model,
        "summary": summary(results),
        "hubs": [r.__dict__ | {"verdicts": dict(r.verdicts)} for r in results],
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(report, indent=2, ensure_ascii=False) + "\n"
    path.write_text(text, encoding="utf-8")


def read_report(path: Path) -> list[HubResult]:
    """The hubs of an earlier report that were judged without an error."""
    rows = json.loads(path.read_text(encoding="utf-8"))["hubs"]
    return [
        HubResult(
            hub=row["hub"],
            exam=row["exam"],
            kept=row["kept"],
            left_out=row["left_out"],
            sampled=row["sampled"],
            verdicts=Counter(row["verdicts"]),
            flagged=row["flagged"],
            unjudged=row["unjudged"],
        )
        for row in rows
        if not row["error"]
    ]


def main(argv: Sequence[str], env: Mapping[str, str], now: datetime) -> int:
    parser = argparse.ArgumentParser(prog="judge_draft", description=__doc__)
    parser.add_argument("draft", type=Path, help="the drafted expected.yaml")
    parser.add_argument("--model", default=MODEL)
    parser.add_argument("--sample", type=int, default=SAMPLE, help="files per section")
    parser.add_argument("--dumps", type=Path, default=DUMPS_DIR)
    parser.add_argument(
        "--timeout", type=float, default=120, help="seconds a reply may take"
    )
    parser.add_argument("--reasoning-effort", choices=["low", "medium", "high"])
    parser.add_argument(
        "--resume", type=Path, help="an earlier report: skip its good hubs"
    )
    args = parser.parse_args(argv)
    key = env.get(KEY_ENV)
    if not key:
        print(f"judge_draft: set {KEY_ENV}; nothing was sent", file=sys.stderr)
        return 7
    rec = load_tree(args.dumps)
    draft = parse_expected(args.draft.read_text(encoding="utf-8"))
    earlier = read_report(args.resume) if args.resume else []
    done = {r.hub for r in earlier}
    hubs = {h.url for h in rec.hubs.values()}
    calls = sum(1 for url in draft if url in hubs and url not in done)
    out = RESULTS / f"judge-draft-{now:%Y%m%dT%H%M%S}.json"
    with run_log(out.with_suffix(".log")):
        log.info(
            "judge_draft %s --model %s --sample %d --timeout %.0f --resume %s",
            args.draft, args.model, args.sample, args.timeout, args.resume or "-",
        )  # fmt: skip
        plan = (
            f"Send up to {calls} requests to {ENDPOINT.split('/v1beta')[0]} using "
            f"model {args.model}, each with up to {args.sample * 2} file URLs and "
            f"link texts of public pages ({len(done)} hubs kept from the earlier "
            "report). Paid, live. Results go to a report only."
        )
        print(plan)
        if not sys.stdin.isatty():
            print(
                "judge_draft: needs a person at the terminal to approve",
                file=sys.stderr,
            )
            return 3
        if input("Approve this spend? [y/N] ").strip().lower() not in {"y", "yes"}:
            print("judge_draft: not approved; nothing was sent", file=sys.stderr)
            return 3

        results = list(earlier)

        def keep(result: HubResult) -> None:
            results.append(result)
            write_report(out, args.model, results)

        async def run() -> None:
            timeout = httpx.Timeout(args.timeout, connect=15)
            async with httpx.AsyncClient(timeout=timeout) as client:
                judge = gemini(
                    client, args.model, key, reasoning_effort=args.reasoning_effort
                )
                await judge_draft(
                    rec, draft, judge, n=args.sample, skip=done, on_result=keep
                )

        began = datetime.now(UTC)
        try:
            asyncio.run(run())
        except KeyboardInterrupt:
            log.error("interrupted; %d hubs are saved in %s", len(results), out)
            print(table(results))
            return 130
        print(table(results))
        not_tried = calls - (len(results) - len(earlier))
        if not_tried:
            log.error("%d hubs were not tried; rerun with --resume %s", not_tried, out)
        log.info(
            "summary: %s in %.0fs; report %s",
            summary(results), (datetime.now(UTC) - began).total_seconds(), out,
        )  # fmt: skip
        return 1 if not_tried or any(r.error for r in results) else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:], os.environ, datetime.now(UTC)))
