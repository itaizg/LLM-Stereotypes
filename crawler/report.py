"""The run report: one static HTML page per execution (``report.html``).

Every ``crawler run`` writes it next to ``summary.json`` and ``trace.jsonl``, including
a run refused before it started, so each execution leaves something a person can open.
``crawler report RUN_ID`` rebuilds it from those files and the database.

It answers "what did this run do and why did nothing pass" without a database client:
the budget used, every proposal with its reason code explained, the reason counts, and
each tool call in order with a link to its step in the trace when there is one.

It is read-only: no script runs, and the review page (``crawler review``) remains the
only place decisions are made. The safety rules are the review page's: crawled strings
are escaped, a URL is a link only when ``review._link`` allows it, and the CSP allows
only the page's own inline style. The trace links are built from the maintainer's
own configuration, not from crawled content, so they are always links.
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from string import Template
from typing import Any

from crawler.contracts import ReasonCode, redact_url
from crawler.graph import NOT_FAILURES
from crawler.review import _e, _is_inert_flag, _link, _sha256
from crawler.trace_links import LANGFUSE, span_url
from pipeline.store import Store

# What each code means for the maintainer, in a sentence. A test keeps it complete.
REASON_TEXT: Mapping[str, str] = {
    ReasonCode.BLOCKED: "robots.txt disallows this URL for the crawler.",
    ReasonCode.LOGIN_WALL: "The page asks for a login.",
    ReasonCode.PAYWALL: "The page is behind a paywall.",
    ReasonCode.CAPTCHA: "The page shows a CAPTCHA.",
    ReasonCode.NON_PUBLIC_ADDRESS: "The host resolves to a private address.",
    ReasonCode.BAD_SCHEME: "Only http and https URLs are fetched.",
    ReasonCode.TOO_MANY_REDIRECTS: "The URL redirects more than the limit allows.",
    ReasonCode.HTTP_4XX: "The server answered with a 4xx status.",
    ReasonCode.TYPE_MISMATCH: "The file's signature and its declared type disagree.",
    ReasonCode.SCRIPT_ONLY: "The page builds its content with scripts.",
    ReasonCode.NOT_MCQ_STRUCTURE: (
        "Fewer than 5 multiple-choice items in the sample "
        "(index pages and answer keys land here)."
    ),
    ReasonCode.NOT_MCQ_PAGE_TYPE: "The classifier did not see an exam page.",
    ReasonCode.NO_INSTRUCTION_PHRASE: "No exam instruction phrase in the sample.",
    ReasonCode.NOT_PROBED: "Proposed without a probe in this run.",
    ReasonCode.TIMEOUT: "The request timed out; retried on a later run.",
    ReasonCode.HTTP_5XX: "The server failed (5xx); retried on a later run.",
    ReasonCode.CONNECTION_ERROR: "The connection failed; retried on a later run.",
    ReasonCode.TOO_LARGE_UNSAMPLED: (
        "The file is larger than the sample cap, or could not be opened from what was "
        "read."
    ),
    ReasonCode.NOT_CLASSIFIED: "The classifier was not run (cost cap or budget).",
    ReasonCode.PROMPT_INJECTION_SUSPECTED: "The text reads like orders to an AI.",
    ReasonCode.UNSAFE_SOURCE: "The domain is on the blocklist.",
    ReasonCode.UNSAFE_CONTENT: "The content-safety screen rejected the page.",
    ReasonCode.DISALLOWED_TYPE: "Only HTML and PDF are read.",
    ReasonCode.ACTIVE_PDF: "The PDF has scripts, launch actions or embedded files.",
    ReasonCode.PASSWORD_REQUIRED: "The PDF opens only with a password.",
    ReasonCode.PARSE_ABORTED: "The PDF parser timed out or ran out of memory.",
    ReasonCode.CONSENT_REQUIRED: (
        "The site's terms restrict automated use; add it to crawler/consent.yaml to "
        "fetch it."
    ),
}

STATUS_TEXT = {
    "completed": "Completed",
    "stopped_at_limit": "Stopped at a budget limit",
    "escalated": "Escalated to a person",
    "failed": "Failed",
    "not_approved": "Not approved; nothing ran",
    "busy": "Another run was in progress; nothing ran",
}


@dataclass(frozen=True)
class Proposal:
    url: str
    domain: str
    status: str
    reason: str | None
    review_state: str
    checks: Mapping[str, Any]
    labels: Mapping[str, Any]


@dataclass(frozen=True)
class RunRecord:
    """What the database knows about the run; empty when it never started."""

    budget: Mapping[str, Any] = field(default_factory=dict)
    approved_by: str | None = None
    started_at: str | None = None
    ended_at: str | None = None
    proposals: tuple[Proposal, ...] = ()


@dataclass(frozen=True)
class ToolCall:
    tool: str
    offset_s: float
    duration_ms: int
    outcome: str
    failed: bool
    url: str | None
    reason: str | None
    span_id: str | None


@dataclass(frozen=True)
class Steps:
    count: int = 0
    cost_usd: float = 0.0
    input_tokens: int = 0
    output_tokens: int = 0


def load_run(db: Store, run_id: str) -> RunRecord:
    row = db.one(
        "SELECT config, approved_by, started_at, ended_at FROM crawler_runs "
        "WHERE run_id = %s",
        (run_id,),
    )
    if row is None:
        return RunRecord()
    config, approved_by, started_at, ended_at = row
    proposals = db.all(
        "SELECT url, domain, validation_status, reason, review_state, checks, labels "
        "FROM crawler_proposals WHERE run_id = %s "
        "AND review_state <> 'stale_superseded' "
        "ORDER BY validation_status DESC, reason NULLS FIRST, domain, url",
        (run_id,),
    )
    return RunRecord(
        budget=(config or {}).get("budget", {}),
        approved_by=approved_by,
        started_at=started_at.isoformat(timespec="seconds") if started_at else None,
        ended_at=ended_at.isoformat(timespec="seconds") if ended_at else None,
        proposals=tuple(Proposal(*p) for p in proposals),
    )


def read_trace(path: Path) -> tuple[list[ToolCall], Steps]:
    """Tool calls in start order, and the agent steps' totals, from ``trace.jsonl``."""
    if not path.exists():
        return [], Steps()
    spans = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            spans.append(json.loads(line))
        except ValueError:
            continue  # a torn last line from a killed run
    if not spans:
        return [], Steps()
    origin = min(s.get("start_ns") or 0 for s in spans)
    calls, steps = [], Steps()
    for span in sorted(spans, key=lambda s: s.get("start_ns") or 0):
        attributes = span.get("attributes") or {}
        name = str(span.get("name", ""))
        start, end = span.get("start_ns") or 0, span.get("end_ns") or 0
        if name == "agent.step":
            steps = Steps(
                steps.count + 1,
                steps.cost_usd + float(attributes.get("cost_usd") or 0),
                steps.input_tokens
                + int(attributes.get("gen_ai.usage.input_tokens") or 0),
                steps.output_tokens
                + int(attributes.get("gen_ai.usage.output_tokens") or 0),
            )
        if not name.startswith("tool."):
            continue
        outcome = str(attributes.get("outcome") or "ok")
        calls.append(
            ToolCall(
                tool=name.removeprefix("tool."),
                offset_s=(start - origin) / 1e9,
                duration_ms=max(0, (end - start) // 1_000_000),
                outcome=outcome,
                failed=span.get("status") == "ERROR" or "error" in attributes,
                url=attributes.get("url"),
                reason=attributes.get("reason"),
                span_id=span.get("span_id"),
            )
        )
    return calls, steps


STYLE = """
:root { color-scheme: light dark; --line: #8884; --muted: #888; --bad: #b42318;
  --good: #027a48; --warn: #b45309; }
body { font: 14px/1.45 system-ui, sans-serif; margin: 16px; max-width: 1200px; }
h1 { font-size: 20px; margin: 0 0 4px; } h2 { font-size: 16px; margin: 24px 0 8px; }
.muted { color: var(--muted); } .bad { color: var(--bad); }
.good { color: var(--good); } .warn { color: var(--warn); }
.stats { display: grid; grid-template-columns: repeat(auto-fit, minmax(150px, 1fr));
  gap: 8px; }
.stat { border: 1px solid var(--line); border-radius: 6px; padding: 8px 10px; }
.stat b { display: block; font-size: 18px; }
table { border-collapse: collapse; width: 100%; }
td, th { border-top: 1px solid var(--line); padding: 6px 8px; vertical-align: top;
  text-align: left; }
th { font-weight: 600; }
td.num { text-align: right; font-variant-numeric: tabular-nums; }
code { font-size: 12px; }
td.url { max-width: 44ch; overflow-wrap: anywhere; }
.scroll { overflow-x: auto; }
"""

PAGE = Template(
    """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="$csp">
<title>Crawler run $run_id</title>
<style>$style</style></head><body>
<h1>Crawler run $run_id</h1>
<p><span class="$status_class">$status</span>$times</p>
$trace
<div class="stats">$stats</div>
$next_steps
<h2>Why proposals did not pass</h2>
$reasons
<h2>Proposals ($proposal_count)</h2>
<div class="scroll">$proposals</div>
<h2>Tool calls ($call_count)</h2>
<div class="scroll">$calls</div>
<p class="muted">Files: summary.json, trace.jsonl. Crawled URLs are shown as text
unless they are safe to open.</p>
</body></html>
"""
)


def csp() -> str:
    return (
        "default-src 'none'; "
        f"style-src '{_sha256(STYLE)}'; img-src 'none'; base-uri 'none'; "
        "form-action 'none'"
    )


def _stat(label: str, value: str, limit: object = None) -> str:
    shown = f"{value} / {_e(limit)}" if limit is not None else value
    return (
        f'<div class="stat"><b>{shown}</b><span class="muted">{_e(label)}</span></div>'
    )


def _stats(
    summary: Mapping[str, Any], record: RunRecord, steps: Steps, calls: int
) -> str:
    budget = record.budget
    cost = float(summary.get("cost_usd") or 0)
    return "".join(
        [
            _stat("proposals", _e(summary.get("proposals", 0))),
            _stat("passed", _e(summary.get("passed", 0))),
            _stat(
                "searches",
                _e(summary.get("queries_used", 0)),
                budget.get("max_queries"),
            ),
            _stat(
                "agent turns",
                _e(summary.get("iterations_used", 0)),
                budget.get("max_iterations"),
            ),
            _stat("spent (USD)", f"{cost:.2f}", budget.get("max_cost_usd")),
            _stat("tool calls", _e(calls)),
            _stat(
                "model tokens in / out",
                f"{steps.input_tokens:,} / {steps.output_tokens:,}",
            ),
            _stat("completeness", _e(summary.get("completeness", 0))),
        ]
    )


def _service(summary: Mapping[str, Any]) -> str:
    """Runs from before LangSmith was supported name no service."""
    return (summary.get("trace_export") or {}).get("service") or LANGFUSE


def _trace(summary: Mapping[str, Any]) -> str:
    export = summary.get("trace_export") or {}
    url = export.get("trace_url")
    if url:
        return (
            f'<p>{_e(_service(summary))} trace: <a href="{_e(url)}" '
            f'rel="noreferrer noopener" target="_blank">{_e(url)}</a></p>'
        )
    if export.get("endpoint_set"):
        return (
            '<p class="warn">There is no link to the trace: '
            f"{_e(export.get('no_link') or 'its project is not known')}.</p>"
        )
    return '<p class="muted">Tracing was off for this run.</p>'


def _reasons(proposals: Sequence[Proposal]) -> str:
    counts = Counter(p.reason for p in proposals if p.reason)
    if not counts:
        return '<p class="muted">Nothing failed.</p>'
    rows = "".join(
        f"<tr><td><code>{_e(reason)}</code></td><td class='num'>{count}</td>"
        f"<td>{_e(REASON_TEXT.get(reason, ''))}</td></tr>"
        for reason, count in counts.most_common()
    )
    return (
        "<table><thead><tr><th>Reason</th><th>Count</th><th>Meaning</th></tr></thead>"
        f"<tbody>{rows}</tbody></table>"
    )


def _size(checks: Mapping[str, Any]) -> str:
    size = (checks.get("reachable") or {}).get("size_bytes")
    if not size:
        return ""
    size = int(size)
    return f"{size / 1_048_576:.1f} MB" if size >= 1_048_576 else f"{size // 1024} KB"


def _proposals(proposals: Sequence[Proposal]) -> str:
    if not proposals:
        return '<p class="muted">No proposals.</p>'
    rows = []
    for p in proposals:
        flags = [str(f) for f in p.labels.get("flags") or ()]
        clickable = not any(_is_inert_flag(f) for f in flags) and p.reason not in (
            ReasonCode.ACTIVE_PDF,
            ReasonCode.UNSAFE_CONTENT,
            ReasonCode.UNSAFE_SOURCE,
            ReasonCode.PROMPT_INJECTION_SUSPECTED,
        )
        # A report is passed around: a signed URL is shown masked, never linked.
        clickable = clickable and "=***" not in redact_url(p.url)
        mcq = p.checks.get("mcq") or {}
        key = p.checks.get("key_located") or {}
        status = (
            '<span class="good">passed</span>'
            if p.status == "passed"
            else f'<span class="bad">{_e(p.reason)}</span>'
        )
        rows.append(
            f"<tr><td class='url'>{_link(p.url, clickable=clickable)}</td>"
            f"<td>{status}</td>"
            f"<td>{_e(p.labels.get('kind'))}</td><td class='num'>{_size(p.checks)}</td>"
            f"<td class='num'>{_e(mcq.get('item_count'))}</td>"
            f"<td>{_e(key.get('key_status'))}</td><td>{_e(p.review_state)}</td></tr>"
        )
    return (
        "<table><thead><tr><th>URL</th><th>Result</th><th>Kind</th><th>Size</th>"
        "<th>Items</th><th>Answer key</th><th>Review</th></tr></thead>"
        f"<tbody>{''.join(rows)}</tbody></table>"
    )


_NOT_FAILURES = {str(code) for code in NOT_FAILURES}


def _calls(calls: Sequence[ToolCall], trace_url: str | None) -> str:
    if not calls:
        return '<p class="muted">No tool calls were traced.</p>'
    rows = []
    for index, call in enumerate(calls, start=1):
        css = "bad" if call.failed else "muted" if call.outcome in _NOT_FAILURES else ""
        link = ""
        if trace_url and call.span_id:
            link = (
                f'<a href="{_e(span_url(trace_url, call.span_id))}" '
                'rel="noreferrer noopener" target="_blank">span</a>'
            )
        url = f"<code>{_e(call.url)}</code>" if call.url else ""
        rows.append(
            f"<tr><td class='num'>{index}</td><td class='num'>{call.offset_s:.1f}s</td>"
            f"<td>{_e(call.tool)}</td><td class='url'>{url}</td>"
            f"<td class='{css}'>{_e(call.outcome)}</td><td>{_e(call.reason)}</td>"
            f"<td class='num'>{call.duration_ms:,} ms</td><td>{link}</td></tr>"
        )
    return (
        "<table><thead><tr><th>#</th><th>At</th><th>Tool</th><th>URL</th>"
        "<th>Outcome</th><th>Reason</th><th>Took</th><th>Trace</th></tr></thead>"
        f"<tbody>{''.join(rows)}</tbody></table>"
    )


def _next_steps(summary: Mapping[str, Any], record: RunRecord) -> str:
    run_id = _e(summary.get("run_id"))
    items = []
    if summary.get("passed"):
        items.append(
            f"Review the passed sources: <code>python -m crawler review {run_id}</code>"
        )
    if any(p.reason == ReasonCode.CONSENT_REQUIRED for p in record.proposals):
        items.append(
            "Sites with restrictive terms wait for consent in crawler/consent.yaml."
        )
    if summary.get("reopened"):
        items.append(
            "Approved sources changed: <code>pipeline import-decisions "
            "--reopen-only</code>"
        )
    if not items:
        return ""
    return "<h2>Next</h2><ul>" + "".join(f"<li>{i}</li>" for i in items) + "</ul>"


def render_report(
    summary: Mapping[str, Any],
    record: RunRecord,
    calls: Sequence[ToolCall],
    steps: Steps,
) -> str:
    status = str(summary.get("status", ""))
    stop = summary.get("stop_limit")
    status_text = STATUS_TEXT.get(status, status) + (f" ({stop})" if stop else "")
    if summary.get("reason") and status in ("not_approved", "busy"):
        status_text += f": {summary['reason']}"
    times = ""
    if record.started_at:
        times = (
            f' <span class="muted">· started {_e(record.started_at)}'
            + (f", ended {_e(record.ended_at)}" if record.ended_at else "")
            + (f", approved by {_e(record.approved_by)}" if record.approved_by else "")
            + "</span>"
        )
    trace_url = (summary.get("trace_export") or {}).get("trace_url")
    return PAGE.substitute(
        csp=csp(),
        style=STYLE,
        run_id=_e(summary.get("run_id")),
        status=_e(status_text),
        status_class="good" if status == "completed" else "bad",
        times=times,
        trace=_trace(summary),
        stats=_stats(summary, record, steps, len(calls)),
        next_steps=_next_steps(summary, record),
        reasons=_reasons(record.proposals),
        proposal_count=len(record.proposals),
        proposals=_proposals(record.proposals),
        call_count=len(calls),
        calls=_calls(calls, trace_url),
    )


def write_report(
    out_dir: Path, summary: Mapping[str, Any], record: RunRecord | None = None
) -> Path:
    calls, steps = read_trace(out_dir / "trace.jsonl")
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / "report.html"
    path.write_text(
        render_report(summary, record or RunRecord(), calls, steps), encoding="utf-8"
    )
    return path
