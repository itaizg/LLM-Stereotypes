"""The run report (``report.html``): what it shows; crawled text stays inert."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from crawler.contracts import ReasonCode
from crawler.report import (
    REASON_TEXT,
    STYLE,
    Proposal,
    RunRecord,
    Steps,
    ToolCall,
    csp,
    read_trace,
    render_report,
    write_report,
)
from crawler.review import _sha256

RUN_ID = "cr_20261203T095800_67cb"
TRACE_URL = "http://localhost:3000/project/p1/traces/" + "ab" * 16


def summary(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "run_id": RUN_ID,
        "status": "completed",
        "stop_limit": None,
        "queries_used": 9,
        "iterations_used": 15,
        "cost_usd": 0.8961,
        "completeness": 1.0,
        "proposals": 2,
        "passed": 1,
        "reopened": 0,
        "trace_export": {"mode": "full", "endpoint_set": True, "trace_url": TRACE_URL},
    }
    return {**base, **overrides}


def proposal(url: str, reason: str | None = None, **labels: Any) -> Proposal:
    return Proposal(
        url=url,
        domain="exams.example",
        status="failed" if reason else "passed",
        reason=reason,
        review_state="unreviewed",
        checks={"reachable": {"size_bytes": 3_500_000}, "mcq": {"item_count": 6}},
        labels={"kind": "pdf", **labels},
    )


def record(*proposals: Proposal) -> RunRecord:
    return RunRecord(
        budget={"max_queries": 20, "max_cost_usd": 1.0, "max_iterations": 15},
        approved_by="maintainer",
        started_at="2026-12-03T11:58:03+02:00",
        ended_at="2026-12-03T12:05:53+02:00",
        proposals=proposals,
    )


CALL = ToolCall(
    tool="probe_url",
    offset_s=4.5,
    duration_ms=812,
    outcome="ok",
    failed=False,
    url="https://exams.example/p.pdf",
    reason=None,
    span_id="cd" * 8,
)


def test_every_reason_code_is_explained() -> None:
    assert set(REASON_TEXT) == set(ReasonCode)


def test_the_page_shows_budget_reasons_proposals_and_calls() -> None:
    page = render_report(
        summary(),
        record(
            proposal("https://exams.example/paper.pdf"),
            proposal("https://exams.example/key.pdf", "not_mcq_structure"),
        ),
        [CALL],
        Steps(15, 0.9, 168_153, 11_176),
    )
    assert f"Crawler run {RUN_ID}" in page and "Completed" in page
    assert "9 / 20" in page and "0.90 / 1.0" in page and "15 / 15" in page
    assert "168,153 / 11,176" in page
    assert "not_mcq_structure" in page and REASON_TEXT["not_mcq_structure"] in page
    assert "3.3 MB" in page and "Proposals (2)" in page and "Tool calls (1)" in page
    assert f'href="{TRACE_URL}"' in page
    assert f'href="{TRACE_URL}?observation={"cd" * 8}"' in page
    assert "python -m crawler review" in page  # one passed: say how to review it


def test_crawled_strings_are_text_and_unsafe_urls_never_links() -> None:
    hostile = 'https://x.example/"><script>alert(1)</script>'
    page = render_report(
        summary(),
        record(
            proposal(hostile, "not_mcq_structure"),
            proposal("http://127.0.0.1:8080/admin", "http_4xx"),
            proposal("https://ok.example/active.pdf", "active_pdf"),
            proposal("https://ok.example/f.pdf?sig=S3CRET", None),
        ),
        [CALL],
        Steps(),
    )
    assert "<script" not in page
    assert 'href="http://127.0.0.1' not in page
    assert 'href="https://ok.example/active.pdf"' not in page
    assert "<code>https://ok.example/active.pdf</code>" in page
    assert "S3CRET" not in page and "f.pdf?sig=***" in page


def test_the_csp_allows_only_the_pages_own_style() -> None:
    policy = csp()
    assert "default-src 'none'" in policy and _sha256(STYLE) in policy
    assert "script-src" not in policy


def test_without_a_langfuse_link_the_page_says_why() -> None:
    off = summary(trace_export={"mode": "off", "endpoint_set": False})
    page = render_report(off, record(), [CALL], Steps())
    assert "Tracing was off" in page and "observation=" not in page
    no_project = summary(trace_export={"mode": "full", "endpoint_set": True})
    assert "project is not known" in render_report(no_project, record(), [], Steps())
    said = summary(trace_export={"endpoint_set": True, "no_link": "it <b>failed</b>"})
    assert "it &lt;b&gt;failed" in render_report(said, record(), [], Steps())


def test_a_langsmith_trace_is_named_and_each_call_links_to_its_own_run() -> None:
    base = "https://smith.langchain.com/o/w/projects/p/p/r/"
    url = f"{base}00000000-0000-0000-0123-456789abcdef"
    export = {"endpoint_set": True, "service": "LangSmith", "trace_url": url}
    page = render_report(summary(trace_export=export), record(), [CALL], Steps())
    assert "LangSmith trace: " in page and "Langfuse" not in page
    assert f'href="{base}00000000-0000-0000-cdcd-cdcdcdcdcdcd"' in page


def span(name: str, start: int, end: int, **attributes: Any) -> dict[str, Any]:
    return {
        "name": name,
        "span_id": f"{start:016x}",
        "start_ns": start,
        "end_ns": end,
        "status": "ERROR" if attributes.pop("failed", False) else "UNSET",
        "attributes": attributes,
    }


def test_the_trace_gives_calls_in_order_and_step_totals(tmp_path: Path) -> None:
    lines = [
        span(
            "tool.sample_content",
            3_000_000_000,
            4_000_000_000,
            outcome="ok",
            url="https://exams.example/p.pdf",
            reason="too_large_unsampled",
        ),
        span("crawler.run", 1_000_000_000, 9_000_000_000),
        span(
            "agent.step",
            1_000_000_000,
            2_000_000_000,
            cost_usd=0.25,
            **{"gen_ai.usage.input_tokens": 100, "gen_ai.usage.output_tokens": 7},
        ),
        span(
            "tool.probe_url",
            2_000_000_000,
            2_500_000_000,
            outcome="timeout",
            failed=True,
        ),
    ]
    path = tmp_path / "trace.jsonl"
    path.write_text(
        "\n".join(json.dumps(line) for line in lines) + '\n{"torn', encoding="utf-8"
    )
    calls, steps = read_trace(path)
    assert [(c.tool, c.offset_s, c.failed) for c in calls] == [
        ("probe_url", 1.0, True),
        ("sample_content", 2.0, False),
    ]
    assert calls[1].reason == "too_large_unsampled" and calls[1].duration_ms == 1000
    assert steps == Steps(1, 0.25, 100, 7)
    assert read_trace(tmp_path / "missing.jsonl") == ([], Steps())


def test_a_refused_run_still_gets_a_report(tmp_path: Path) -> None:
    refused = summary(status="not_approved", reason="refused_at_prompt", proposals=0)
    path = write_report(tmp_path / RUN_ID, refused)
    page = path.read_text(encoding="utf-8")
    assert "Not approved; nothing ran: refused_at_prompt" in page
    assert "No proposals." in page and "No tool calls were traced." in page
    assert not re.search(r"<a [^>]*href=\"http://127", page)
