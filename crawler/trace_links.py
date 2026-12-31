"""Links from a run to its trace in Langfuse or LangSmith (spec 008 FR-050).

``OTEL_EXPORTER_OTLP_ENDPOINT`` already says where spans go, so it also says which
service a link leads to. What the address does not hold (the project, and LangSmith's
workspace) is asked once, from that same service, with the export's own key. A link is
never required: every failure becomes a reason that can be shown.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Protocol
from urllib.parse import quote, unquote, urlsplit

import httpx

ENDPOINT = "OTEL_EXPORTER_OTLP_ENDPOINT"
HEADERS = "OTEL_EXPORTER_OTLP_HEADERS"
LANGFUSE, LANGSMITH = "Langfuse", "LangSmith"
LANGFUSE_OTLP_PATH = "/api/public/otel"
LANGSMITH_HOST = "smith.langchain.com"
LANGSMITH_SELF_HOSTED_PATH = "/api/v1/otel"
LANGSMITH_DEFAULT_PROJECT = "default"  # where LangSmith puts spans with no project
LOOKUP_TIMEOUT_S = 3.0
_LANGSMITH_RUN = re.compile(r"/r/[0-9a-f-]{36}$")


class TraceLinks(Protocol):
    def trace(self, trace_id: str, root_id: str) -> str:
        """The whole run; ``root_id`` is the span id of its first span."""
        ...

    def observation(self, trace_id: str, span_id: str) -> str:
        """One step of the run."""
        ...


@dataclass(frozen=True)
class NoLinks:
    """Why runs cannot be linked, in words for the maintainer."""

    reason: str


@dataclass(frozen=True)
class LangfuseLinks:
    """The trace address is the documented one.

    ``?observation=`` selects one span; it is the page's own parameter and not in the
    docs, so the plain trace link is the one to rely on.
    """

    base_url: str
    project_id: str

    def trace(self, trace_id: str, root_id: str) -> str:
        project = quote(self.project_id, safe="")
        return f"{self.base_url}/project/{project}/traces/{trace_id}"

    def observation(self, trace_id: str, span_id: str) -> str:
        return span_url(self.trace(trace_id, span_id), span_id)


@dataclass(frozen=True)
class LangSmithLinks:
    """LangSmith drops the OpenTelemetry trace id: a run is named by its span id."""

    host: str
    workspace_id: uuid.UUID
    project_id: uuid.UUID

    def trace(self, trace_id: str, root_id: str) -> str:
        project = f"{self.host}/o/{self.workspace_id}/projects/p/{self.project_id}"
        return f"{project}/r/{_langsmith_run(root_id)}"

    def observation(self, trace_id: str, span_id: str) -> str:
        return self.trace(trace_id, span_id)


def _langsmith_run(span_id: str) -> uuid.UUID:
    """As LangSmith's SDK does it (``langsmith/integrations/otel``)."""
    return uuid.UUID(int=int(span_id, 16))


def span_url(trace_url: str, span_id: str) -> str:
    """One step's address, from the run's: all that a finished run's summary holds."""
    if _LANGSMITH_RUN.search(trace_url):
        return _LANGSMITH_RUN.sub(f"/r/{_langsmith_run(span_id)}", trace_url)
    return f"{trace_url}?observation={span_id}"


def otlp_headers(raw: str) -> dict[str, str]:
    headers: dict[str, str] = {}
    for item in raw.split(","):
        name, sep, value = item.partition("=")
        if sep and name.strip():
            headers[name.strip()] = unquote(value.strip())
    return headers


def service_of(env: Mapping[str, str]) -> str | None:
    """Where this environment sends its spans; ``None`` when tracing is off."""
    endpoint = env.get(ENDPOINT, "").rstrip("/")
    if not endpoint:
        return None
    try:
        host = urlsplit(endpoint).hostname or ""
    except ValueError:  # not an address; ``find_links`` says so
        host = ""
    hosted = host == LANGSMITH_HOST or host.endswith(f".{LANGSMITH_HOST}")
    if hosted or endpoint.endswith(LANGSMITH_SELF_HOSTED_PATH):
        return LANGSMITH
    return LANGFUSE


def find_links(
    env: Mapping[str, str], transport: httpx.BaseTransport | None = None
) -> TraceLinks | NoLinks:
    service = service_of(env)
    if service is None:
        return NoLinks(f"tracing is off: {ENDPOINT} is not set")
    try:
        urlsplit(env.get(ENDPOINT, ""))
        urlsplit(env.get("LANGFUSE_BASE_URL", ""))
    except ValueError:
        return NoLinks(f"{ENDPOINT} or LANGFUSE_BASE_URL is not a web address")
    find = _langsmith if service == LANGSMITH else _langfuse
    return find(env, transport)


def _ask(
    url: str,
    env: Mapping[str, str],
    key: str,
    params: Mapping[str, str],
    transport: httpx.BaseTransport | None,
) -> Any:
    """The JSON at ``url``. Of the export's headers it sends only the one named key."""
    found = otlp_headers(env.get(HEADERS, ""))
    headers = {name: value for name, value in found.items() if name.lower() == key}
    with httpx.Client(timeout=LOOKUP_TIMEOUT_S, transport=transport) as client:
        response = client.get(url, headers=headers, params=params)
        response.raise_for_status()
        return response.json()


_UNREADABLE = (ValueError, KeyError, IndexError, TypeError, AttributeError)


def _langfuse(
    env: Mapping[str, str], transport: httpx.BaseTransport | None
) -> TraceLinks | NoLinks:
    endpoint = env.get(ENDPOINT, "").rstrip("/")
    base = env.get("LANGFUSE_BASE_URL", "").rstrip("/")
    if not base and endpoint.endswith(LANGFUSE_OTLP_PATH):
        base = endpoint.removesuffix(LANGFUSE_OTLP_PATH)
    if not base:
        return NoLinks(
            f"{ENDPOINT} is not a Langfuse or LangSmith address; for Langfuse, set "
            "LANGFUSE_BASE_URL"
        )
    if project := env.get("LANGFUSE_PROJECT_ID", "").strip():
        return LangfuseLinks(_without_login(base), project)
    try:
        found = _ask(f"{base}/api/public/projects", env, "authorization", {}, transport)
        return LangfuseLinks(_without_login(base), str(found["data"][0]["id"]))
    except (httpx.HTTPError, httpx.InvalidURL, *_UNREADABLE) as error:
        return NoLinks(
            f"Langfuse did not name the project ({type(error).__name__}); set "
            "LANGFUSE_PROJECT_ID"
        )


def _langsmith(
    env: Mapping[str, str], transport: httpx.BaseTransport | None
) -> TraceLinks | NoLinks:
    api = env.get(ENDPOINT, "").rstrip("/").removesuffix("/otel")
    names = {k.lower(): v for k, v in otlp_headers(env.get(HEADERS, "")).items()}
    project = names.get("langsmith-project") or LANGSMITH_DEFAULT_PROJECT
    query = {"name": project, "limit": "1", "include_stats": "false"}
    try:
        found = _ask(f"{api}/sessions", env, "x-api-key", query, transport)
        if not found:
            return NoLinks(f"LangSmith has no project named {project!r} yet")
        return LangSmithLinks(
            _langsmith_host(api),
            uuid.UUID(found[0]["tenant_id"]),
            uuid.UUID(found[0]["id"]),
        )
    except (httpx.HTTPError, httpx.InvalidURL, *_UNREADABLE) as error:
        return NoLinks(f"LangSmith did not name the project ({type(error).__name__})")


def _without_login(url: str) -> str:
    """A link is printed, stored and shown, so it never holds a name or password."""
    parts = urlsplit(url)
    return parts._replace(netloc=parts.netloc.rpartition("@")[2]).geturl()


def _langsmith_host(api: str) -> str:
    """The page's address: ``eu.api.smith…`` is the API of ``eu.smith…``."""
    api = _without_login(api)
    parts = urlsplit(api)
    host = parts.netloc.removeprefix("api.").replace(".api.", ".", 1)
    if not host.endswith(LANGSMITH_HOST):
        return api.removesuffix("/api/v1")
    return f"{parts.scheme}://{host}"
