"""Links to a run's trace in Langfuse and LangSmith (spec 008 FR-050, research R17)."""

from __future__ import annotations

import io
import json
import uuid
from collections.abc import Callable, Sequence

import httpx
import pytest
from langsmith.integrations.otel import langsmith_run_id_from_otel_span_id
from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.sdk.trace.export import SpanExporter, SpanExportResult
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from crawler.trace_links import (
    LangfuseLinks,
    LangSmithLinks,
    NoLinks,
    TraceLinks,
    find_links,
    span_url,
)
from crawler.tracing import CONTENT_KEYS, Tracing

RUN_ID = "cr_20261123T101500_a3f9"
TRACE, ROOT, SPAN = "ab" * 16, "0123456789abcdef", "cd" * 8
WORKSPACE = "11111111-1111-4111-8111-111111111111"
PROJECT = "22222222-2222-4222-8222-222222222222"
LANGFUSE = {
    "OTEL_EXPORTER_OTLP_ENDPOINT": "http://lf.test/api/public/otel",
    "OTEL_EXPORTER_OTLP_HEADERS": "Authorization=Basic%20abc,x-other=private",
}
LANGSMITH = {
    "OTEL_EXPORTER_OTLP_ENDPOINT": "https://api.smith.langchain.com/otel",
    "OTEL_EXPORTER_OTLP_HEADERS": "x-api-key=ls-key,Langsmith-Project=my%20crawler",
}


class Service:
    """A stand-in for the service's API that remembers what it was asked."""

    def __init__(self, answer: object, status: int = 200) -> None:
        self.answer, self.status = answer, status
        self.asked: list[httpx.Request] = []

    @property
    def transport(self) -> httpx.MockTransport:
        def handle(request: httpx.Request) -> httpx.Response:
            self.asked.append(request)
            return httpx.Response(self.status, json=self.answer)

        return httpx.MockTransport(handle)


def test_a_langfuse_link_names_the_project_and_the_trace() -> None:
    links = find_links({**LANGFUSE, "LANGFUSE_PROJECT_ID": "p1"})

    assert isinstance(links, LangfuseLinks)
    assert (links.base_url, links.project_id) == ("http://lf.test", "p1")
    url = f"http://lf.test/project/p1/traces/{TRACE}"
    assert links.trace(TRACE, ROOT) == url
    assert links.observation(TRACE, SPAN) == f"{url}?observation={SPAN}"
    moved = {"LANGFUSE_PROJECT_ID": "p1", "LANGFUSE_BASE_URL": "https://lf.example/"}
    assert find_links({**LANGFUSE, **moved}) == LangfuseLinks(
        "https://lf.example", "p1"
    )


def test_langfuse_is_asked_for_the_project_with_only_the_exports_own_key() -> None:
    service = Service({"data": [{"id": "p42"}]})

    found = find_links(LANGFUSE, service.transport)

    assert found == LangfuseLinks("http://lf.test", "p42")
    [request] = service.asked
    assert str(request.url) == "http://lf.test/api/public/projects"
    assert request.headers["authorization"] == "Basic abc"
    assert "x-other" not in request.headers


@pytest.mark.parametrize(
    ("endpoint", "sessions", "page"),
    [
        (
            "https://api.smith.langchain.com/otel",
            "https://api.smith.langchain.com/sessions",
            "https://smith.langchain.com",
        ),
        (
            "https://eu.api.smith.langchain.com/otel/",
            "https://eu.api.smith.langchain.com/sessions",
            "https://eu.smith.langchain.com",
        ),
        (
            "https://ls.example/api/v1/otel",
            "https://ls.example/api/v1/sessions",
            "https://ls.example",
        ),
    ],
)
def test_a_langsmith_link_names_the_run_as_langsmith_itself_does(
    endpoint: str, sessions: str, page: str
) -> None:
    service = Service([{"id": PROJECT, "tenant_id": WORKSPACE}])
    env = {**LANGSMITH, "OTEL_EXPORTER_OTLP_ENDPOINT": endpoint}

    links = find_links(env, service.transport)

    assert isinstance(links, LangSmithLinks)
    [request] = service.asked
    assert str(request.url.copy_with(query=None)) == sessions
    assert request.url.params["name"] == "my crawler"
    assert request.headers["x-api-key"] == "ls-key"
    assert "langsmith-project" not in request.headers
    base = f"{page}/o/{WORKSPACE}/projects/p/{PROJECT}/r"
    run = langsmith_run_id_from_otel_span_id(int(ROOT, 16))
    assert links.trace(TRACE, ROOT) == f"{base}/{run}"
    step = langsmith_run_id_from_otel_span_id(int(SPAN, 16))
    assert links.observation(TRACE, SPAN) == f"{base}/{step}"
    assert span_url(links.trace(TRACE, ROOT), SPAN) == f"{base}/{step}"


@pytest.mark.parametrize(
    ("env", "service", "reason"),
    [
        ({}, Service({}), "tracing is off"),
        (
            {"OTEL_EXPORTER_OTLP_ENDPOINT": "http://collector:4318"},
            Service({}),
            "LANGFUSE_BASE_URL",
        ),
        (LANGFUSE, Service({}, 401), "LANGFUSE_PROJECT_ID"),
        (LANGFUSE, Service({"data": []}), "LANGFUSE_PROJECT_ID"),
        (LANGSMITH, Service([]), "no project named 'my crawler' yet"),
        (LANGSMITH, Service({}, 403), "HTTPStatusError"),
        (LANGSMITH, Service([{"id": "../../x", "tenant_id": "y"}]), "ValueError"),
        (LANGSMITH, Service("nonsense"), "TypeError"),
    ],
)
def test_without_a_link_there_is_a_reason_and_never_a_key(
    env: dict[str, str], service: Service, reason: str
) -> None:
    found = find_links(env, service.transport)

    assert isinstance(found, NoLinks) and reason in found.reason
    assert "ls-key" not in found.reason and "abc" not in found.reason


# --- in a run -------------------------------------------------------------------------


class Failing(SpanExporter):
    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        raise ConnectionError("no route")


def traced(
    env: dict[str, str],
    exporter: SpanExporter,
    find: Callable[[], TraceLinks | NoLinks],
) -> tuple[Tracing, io.StringIO]:
    sink = io.StringIO()
    return Tracing(RUN_ID, sink, env, exporter, find=find), sink


def work(tracing: Tracing) -> None:
    with tracing.span("crawler.run") as root:
        tracing.mark_root(root)


LINKS = LangSmithLinks(
    "https://smith.langchain.com", uuid.UUID(WORKSPACE), uuid.UUID(PROJECT)
)


def test_the_link_is_known_as_soon_as_the_run_has_started() -> None:
    tracing, _ = traced(LANGSMITH, InMemorySpanExporter(), lambda: LINKS)
    assert tracing.export_status().line().startswith("trace: none, ")
    with tracing.span("crawler.run") as root:
        tracing.mark_root(root)
        line = tracing.export_status().line()
    assert line.startswith("trace: https://smith.langchain.com/o/")
    tracing.shutdown()
    assert tracing.export_status().line() == line
    assert tracing.export_status().as_json()["service"] == "LangSmith"


def test_a_project_that_appears_with_the_first_trace_is_linked_at_the_end() -> None:
    answers: list[TraceLinks | NoLinks] = [NoLinks("no project yet"), LINKS]
    tracing, _ = traced(LANGSMITH, InMemorySpanExporter(), lambda: answers.pop(0))
    work(tracing)
    assert tracing.export_status().line() == "trace: none, no project yet"

    tracing.shutdown()

    status = tracing.export_status()
    assert status.trace_url and status.no_link is None and answers == []


def test_a_trace_that_was_never_received_is_not_linked() -> None:
    tracing, _ = traced(LANGSMITH, Failing(), lambda: LINKS)
    work(tracing)
    tracing.shutdown()
    line = tracing.export_status().line()
    assert line == "trace: none, the trace could not be sent (ConnectionError)"


@pytest.mark.parametrize(
    ("env", "key", "other"),
    [
        (LANGSMITH, "gen_ai.prompt", "langfuse.observation.input"),
        (LANGFUSE, "langfuse.observation.input", "gen_ai.prompt"),
    ],
)
def test_the_text_goes_once_under_the_name_its_service_reads(
    env: dict[str, str], key: str, other: str
) -> None:
    exporter = InMemorySpanExporter()
    tracing, sink = traced(env, exporter, lambda: NoLinks("x"))
    with tracing.span("agent.step") as span:
        tracing.generation(span, "m", 1, 1, 0.1, "the prompt", "the answer")
    tracing.shutdown()
    [sent] = exporter.get_finished_spans()
    attributes = dict(sent.attributes or {})
    assert json.loads(str(attributes[key])) == "the prompt"
    assert other not in attributes and key in CONTENT_KEYS
    assert "the prompt" not in sink.getvalue()


@pytest.mark.parametrize(
    "env",
    [
        {**LANGFUSE, "OTEL_EXPORTER_OTLP_ENDPOINT": "http://[lf.test/api/public/otel"},
        {**LANGFUSE, "LANGFUSE_BASE_URL": "http://[lf.test"},
    ],
)
def test_an_address_that_cannot_be_read_is_a_reason_and_never_an_error(
    env: dict[str, str],
) -> None:
    found = find_links({**env, "LANGFUSE_PROJECT_ID": "p1"})
    assert isinstance(found, NoLinks) and "not a web address" in found.reason


def test_a_run_goes_on_when_the_export_address_cannot_be_read() -> None:
    broken = {**LANGFUSE, "OTEL_EXPORTER_OTLP_ENDPOINT": "http://[lf.test"}
    tracing = Tracing(RUN_ID, io.StringIO(), broken)
    with tracing.span("agent.step"):
        pass
    tracing.shutdown()
    assert tracing.export_status().line().startswith("trace: none, ")


def test_a_link_never_holds_the_login_of_its_address() -> None:
    login = "https://user:pw@lf.test"
    named = {**LANGFUSE, "LANGFUSE_BASE_URL": login}
    asked = find_links(named, Service({"data": [{"id": "p1"}]}).transport)
    given = find_links({**named, "LANGFUSE_PROJECT_ID": "p1"})
    assert asked == given == LangfuseLinks("https://lf.test", "p1")

    host = "https://user:pw@langsmith.example/api/v1/otel"
    env = {**LANGSMITH, "OTEL_EXPORTER_OTLP_ENDPOINT": host}
    service = Service([{"id": PROJECT, "tenant_id": WORKSPACE}])
    found = find_links(env, service.transport)
    assert isinstance(found, LangSmithLinks)
    assert found.trace(TRACE, ROOT).startswith("https://langsmith.example/o/")
