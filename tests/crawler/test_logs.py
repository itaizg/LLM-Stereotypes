"""Console lines derived from spans (spec 004 T029)."""

from __future__ import annotations

import io
import json
from collections.abc import Sequence
from pathlib import Path

from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.sdk.trace.export import SpanExporter, SpanExportResult

from crawler.logs import RunLog, configure_logging
from crawler.tracing import CONTENT_KEYS, Tracing, open_trace

RUN_ID = "cr_20261125T020000_abcd"
SECRET = "sk-ant-SECRET-9012"


def traced(fmt: str | None = None) -> tuple[Tracing, io.StringIO, io.StringIO]:
    env = {"ANTHROPIC_API_KEY": SECRET}
    if fmt:
        env["CRAWLER_LOG_FORMAT"] = fmt
    console, sink = io.StringIO(), io.StringIO()
    logger = configure_logging(env, console)
    return Tracing(RUN_ID, sink, env=env, console=logger), console, sink


def lines(console: io.StringIO) -> list[str]:
    return console.getvalue().splitlines()


def test_one_text_line_per_span_with_the_named_fields() -> None:
    tracing, console, _ = traced()
    with tracing.span("tool.probe_url") as span:
        span.set_attribute("outcome", "ok")
    tracing.shutdown()
    [line] = lines(console)
    assert " INFO " in line
    for part in (f"run={RUN_ID}", "step=tool.probe_url", "tool=probe_url"):
        assert part in line
    assert "outcome=ok" in line and "duration_ms=" in line


def test_failures_are_errors_and_skips_are_not() -> None:
    tracing, console, _ = traced()
    with tracing.span("tool.probe_url") as span:
        tracing.mark_failed(span, "timeout")
    with tracing.span("tool.web_search") as span:
        span.set_attribute("error", "RuntimeError")
    with tracing.span("tool.probe_url") as span:
        span.set_attribute("outcome", "skipped_dead_host")
    with tracing.span("agent.step"):
        pass
    tracing.shutdown()
    levels = [line.split()[1] for line in lines(console)]
    assert levels == ["ERROR", "ERROR", "INFO", "INFO"]
    assert "tool= " in lines(console)[-1]  # no tool on a non-tool span


def test_json_mode_is_one_object_per_line() -> None:
    tracing, console, _ = traced("json")
    with tracing.span("tool.probe_url") as span:
        span.set_attribute("outcome", "ok")
    tracing.shutdown()
    [record] = [json.loads(line) for line in lines(console)]
    assert record["level"] == "INFO" and record["run_id"] == RUN_ID
    assert record["step"] == "tool.probe_url" and record["tool"] == "probe_url"
    assert record["outcome"] == "ok" and isinstance(record["duration_ms"], int)


def test_lines_never_carry_content_or_secrets() -> None:
    tracing, console, _ = traced()
    with tracing.span("agent.step") as span:
        tracing.generation(
            span, "m", 1, 1, 0.0, f"prompt {SECRET} text", "response text"
        )
        tracing.mark_failed(span, f"bad {SECRET}")
    tracing.shutdown()
    text = console.getvalue()
    assert SECRET not in text and "prompt" not in text and "response text" not in text
    assert not any(key in text for key in CONTENT_KEYS)


def test_run_level_lines_use_the_cli_step_and_redact() -> None:
    console = io.StringIO()
    log = RunLog(configure_logging({}, console), RUN_ID, [SECRET])
    log.error(f"crawler: failed: {SECRET}")
    [line] = lines(console)
    assert "step=crawler.cli" in line and SECRET not in line and " ERROR " in line


def test_console_lines_match_trace_records(tmp_path: Path) -> None:
    console = io.StringIO()
    tracing = open_trace(RUN_ID, tmp_path, {}, configure_logging({}, console))
    for name in ("crawler.run", "agent.step", "tool.probe_url", "tool.sample"):
        with tracing.span(name):
            pass
    tracing.shutdown()
    records = (tmp_path / "trace.jsonl").read_text().splitlines()
    assert len(lines(console)) == len(records) == 4


# --- Langfuse links (spec 004 FR-013b) ----------------------------------------------

LANGFUSE = {
    "OTEL_EXPORTER_OTLP_ENDPOINT": "http://localhost:3000/api/public/otel",
    "LANGFUSE_PROJECT_ID": "proj123",
}


def linked(fmt: str | None = None) -> tuple[Tracing, io.StringIO]:
    from crawler.tracing import TraceLinks

    env = {**LANGFUSE, **({"CRAWLER_LOG_FORMAT": fmt} if fmt else {})}
    console = io.StringIO()
    links = TraceLinks.from_env(env)
    tracing = Tracing(
        RUN_ID,
        io.StringIO(),
        env=env,
        otlp_exporter=NullExporter(),
        console=configure_logging(env, console),
        links=links,
    )
    return tracing, console


class NullExporter(SpanExporter):
    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        return SpanExportResult.SUCCESS


def test_links_come_from_the_endpoint_and_the_project_id() -> None:
    from crawler.tracing import TraceLinks

    links = TraceLinks.from_env(LANGFUSE)
    assert links is not None and links.base_url == "http://localhost:3000"
    assert links.trace("ab" * 16) == (
        "http://localhost:3000/project/proj123/traces/" + "ab" * 16
    )
    assert links.observation("ab" * 16, "cd" * 8).endswith(
        "/traces/" + "ab" * 16 + "?observation=" + "cd" * 8
    )
    explicit = TraceLinks.from_env(
        {**LANGFUSE, "LANGFUSE_BASE_URL": "https://lf.example/"}
    )
    assert explicit is not None and explicit.base_url == "https://lf.example"


def test_no_links_without_export_or_project() -> None:
    from crawler.tracing import TraceLinks

    assert TraceLinks.from_env({}) is None
    no_project = {
        "OTEL_EXPORTER_OTLP_ENDPOINT": LANGFUSE["OTEL_EXPORTER_OTLP_ENDPOINT"]
    }
    assert TraceLinks.from_env(no_project) is None
    assert TraceLinks.from_env(no_project, lookup=lambda base, env: "p9") == (
        TraceLinks("http://localhost:3000", "p9")
    )
    odd = {
        "OTEL_EXPORTER_OTLP_ENDPOINT": "http://collector:4318",
        **{"LANGFUSE_PROJECT_ID": "p"},
    }
    assert TraceLinks.from_env(odd) is None  # not a Langfuse endpoint, no base URL


def test_the_run_start_and_each_tool_line_link_to_langfuse() -> None:
    tracing, console = linked()
    with tracing.span("crawler.run") as root:
        tracing.mark_root(root)
        trace_id = f"{root.get_span_context().trace_id:032x}"
        with tracing.span("tool.probe_url") as span:
            span.set_attribute("outcome", "ok")
            span_id = f"{span.get_span_context().span_id:016x}"
        with tracing.span("agent.step"):
            pass
    tracing.shutdown()
    start, tool, step, end = lines(console)
    trace_url = f"http://localhost:3000/project/proj123/traces/{trace_id}"
    assert "outcome=started" in start and f"trace_url={trace_url}" in start
    assert f"trace_url={trace_url}?observation={span_id}" in tool
    assert "trace_url=" not in step
    assert f"trace_url={trace_url}" in end
    assert tracing.export_status().trace_url == trace_url


def test_json_lines_carry_the_link_as_a_field() -> None:
    tracing, console = linked("json")
    with tracing.span("crawler.run") as root:
        tracing.mark_root(root)
        with tracing.span("tool.web_search") as span:
            span.set_attribute("outcome", "ok")
    tracing.shutdown()
    records = [json.loads(line) for line in lines(console)]
    assert all(r["trace_url"].startswith("http://localhost:3000/") for r in records)


def test_without_links_the_lines_are_unchanged() -> None:
    tracing, console, _ = traced()
    with tracing.span("crawler.run") as root:
        tracing.mark_root(root)
    tracing.shutdown()
    [line] = lines(console)
    assert "trace_url" not in line
    assert tracing.export_status().trace_url is None
