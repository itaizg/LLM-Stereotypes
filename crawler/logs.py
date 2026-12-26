"""Console lines derived from spans: one structured line per finished step (spec 004).

The lines come from the same spans that go to ``trace.jsonl`` and Langfuse, so the
console and the trace cannot disagree about what happened (FR-013). A line holds the run
id, step, tool, outcome and duration, never prompt text or secret values: the processor
reads only those named fields, and the whole line is redacted again on the way out.

With a Langfuse export, the run's first line and every tool line carry ``trace_url``,
a link to the trace (to the tool's own span, for a tool line), so a step seen on the
console is one click from its detail in Langfuse (FR-013b).
"""

from __future__ import annotations

import json
import logging
import sys
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import IO, TYPE_CHECKING

from opentelemetry.context import Context
from opentelemetry.sdk.trace import ReadableSpan, Span, SpanProcessor

from crawler.tracing import redact_secrets

if TYPE_CHECKING:
    from crawler.tracing import TraceLinks

TEXT, JSON = "text", "json"
CLI_STEP = "crawler.cli"
TOOL_PREFIX = "tool."
ROOT_SPAN = "crawler.run"


def _stamp(moment: datetime) -> str:
    return (
        moment.astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    )


class TextFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        f: dict[str, object] = record.__dict__["fields"]
        line = (
            f"{f['ts']} {record.levelname:<5} run={f['run_id']} step={f['step']} "
            f"tool={f['tool']} outcome={f['outcome']} duration_ms={f['duration_ms']}"
        )
        if f.get("trace_url"):
            line = f"{line} trace_url={f['trace_url']}"
        message = f.get("msg")
        return f"{line} msg={message}" if message else line


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        f: dict[str, object] = record.__dict__["fields"]
        return json.dumps(
            {
                "ts": f["ts"],
                "level": record.levelname,
                **{k: v for k, v in f.items() if k != "ts"},
            },
            ensure_ascii=False,
        )


def configure_logging(
    env: Mapping[str, str], stream: IO[str] | None = None
) -> logging.Logger:
    """A private stderr logger in the ``CRAWLER_LOG_FORMAT`` (text by default)."""
    logger = logging.Logger("crawler.console", logging.INFO)
    handler = logging.StreamHandler(stream if stream is not None else sys.stderr)
    handler.setFormatter(
        JsonFormatter() if env.get("CRAWLER_LOG_FORMAT") == JSON else TextFormatter()
    )
    logger.addHandler(handler)
    return logger


def _emit(
    logger: logging.Logger,
    secrets: Sequence[str],
    level: int,
    fields: dict[str, object],
) -> None:
    clean = {
        k: redact_secrets(v, secrets) if isinstance(v, str) else v
        for k, v in fields.items()
    }
    logger.log(level, "", extra={"fields": clean})


class LogSpanProcessor(SpanProcessor):
    """Emits one console line when a span ends."""

    def __init__(
        self,
        logger: logging.Logger,
        secrets: Sequence[str],
        links: TraceLinks | None = None,
        *,
        links_missing: bool = False,
    ) -> None:
        self._logger = logger
        self._secrets = tuple(secrets)
        self._links = links
        self._links_missing = links_missing

    def _url(self, span: ReadableSpan | Span) -> str | None:
        context = span.get_span_context()
        if self._links is None or context is None:
            return None
        trace_id = f"{context.trace_id:032x}"
        if span.name.startswith(TOOL_PREFIX):
            return self._links.observation(trace_id, f"{context.span_id:016x}")
        if span.name == ROOT_SPAN:
            return self._links.trace(trace_id)
        return None

    def on_start(self, span: Span, parent_context: Context | None = None) -> None:
        """At the run's start, say where to watch it, or why there is no link."""
        if span.name != ROOT_SPAN or not (self._links or self._links_missing):
            return
        fields: dict[str, object] = {
            "ts": _stamp(datetime.now(UTC)),
            "run_id": str((span.attributes or {}).get("run_id", "")),
            "step": span.name,
            "tool": "",
            "outcome": "started",
            "duration_ms": 0,
        }
        if self._links is not None:
            fields["trace_url"] = self._url(span)
        else:
            fields["msg"] = (
                "no Langfuse link: set LANGFUSE_PROJECT_ID (and LANGFUSE_BASE_URL if "
                "the endpoint is not <host>/api/public/otel)"
            )
        _emit(self._logger, self._secrets, logging.INFO, fields)

    def on_end(self, span: ReadableSpan) -> None:
        attributes = span.attributes or {}
        failed = span.status.status_code.name == "ERROR" or "error" in attributes
        outcome = attributes.get("outcome") or ("error" if failed else "ok")
        start, end = span.start_time or 0, span.end_time or 0
        name = span.name
        _emit(
            self._logger,
            self._secrets,
            logging.ERROR if failed else logging.INFO,
            {
                "ts": _stamp(datetime.fromtimestamp(end / 1e9, UTC)),
                "run_id": str(attributes.get("run_id", "")),
                "step": name,
                "tool": name.removeprefix(TOOL_PREFIX)
                if name.startswith(TOOL_PREFIX)
                else "",
                "outcome": str(outcome),
                "duration_ms": max(0, (end - start) // 1_000_000),
                **({"trace_url": url} if (url := self._url(span)) else {}),
            },
        )


class RunLog:
    """Run-level lines (refusals, errors, the summary) in the same format."""

    def __init__(
        self, logger: logging.Logger, run_id: str, secrets: Sequence[str] = ()
    ) -> None:
        self._logger = logger
        self._run_id = run_id
        self._secrets = tuple(secrets)

    def _line(self, level: int, message: str, outcome: str) -> None:
        _emit(
            self._logger,
            self._secrets,
            level,
            {
                "ts": _stamp(datetime.now(UTC)),
                "run_id": self._run_id,
                "step": CLI_STEP,
                "tool": "",
                "outcome": outcome,
                "duration_ms": 0,
                "msg": message,
            },
        )

    def info(self, message: str) -> None:
        self._line(logging.INFO, message, "ok")

    def warning(self, message: str) -> None:
        self._line(logging.WARNING, message, "ok")

    def error(self, message: str) -> None:
        self._line(logging.ERROR, message, "error")
