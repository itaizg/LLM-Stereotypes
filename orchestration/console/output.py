"""What a command prints: masked before it is kept, then read (contracts/stage-output).

Changing a line the console reads is a breaking change for that command.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from urllib.parse import unquote

HEADLINE_LIMIT = 300
_SECRET_NAME = re.compile(r"KEY|TOKEN|SECRET|PASSWORD|DSN", re.IGNORECASE)
_HEADERS = "OTEL_EXPORTER_OTLP_HEADERS"
_SHORTEST_SECRET = 4
_URL_PASSWORD = re.compile(r"(://[^/\s:@]*:)[^/\s]*@")
# ``?password=…`` in an address, or the ``password=…`` form of a connection string.
_NAMED_PASSWORD = re.compile(
    r"(\b(?:ssl)?password\s*=\s*)(?:'(?:[^'\\]|\\.)*'|[^\s&'\"]+)", re.IGNORECASE
)
_LOG_PREFIX = re.compile(r"^(?:\d{4}-\d\d-\d\d \d\d:\d\d:\d\d,\d{3} [A-Z]+ |.*? msg=)")
_PROGRESS = re.compile(r"^[a-z_]+ (\d+) of (\d+|\?)\s")
_CANDIDATE = re.compile(r"^candidate (\S+) exam=(\S+) domain=(\S+)$")
_NAMED_ERROR = ("usage:", "refused:", "locked:", "error:", "crawler:")


def _header_secrets(raw: str) -> list[str]:
    found = []
    for item in raw.split(","):
        _, separator, value = item.partition("=")
        if separator:
            written = value.strip()
            decoded = unquote(written)
            found += [written, decoded, decoded.rpartition(" ")[2]]
    return found


@dataclass(frozen=True)
class Masker:
    """Replaces known secret values and passwords inside connection addresses."""

    secrets: tuple[str, ...]

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> Masker:
        found = [value for name, value in env.items() if _SECRET_NAME.search(name)]
        found += _header_secrets(env.get(_HEADERS, ""))
        # Output is read line by line, so a secret of several lines needs each one.
        found += [line.strip() for value in found for line in value.splitlines()]
        kept = {value for value in found if len(value) >= _SHORTEST_SECRET}
        # Longest first, so a secret that contains another is replaced whole.
        return cls(tuple(sorted(kept, key=len, reverse=True)))

    @property
    def longest(self) -> int:
        return max(map(len, self.secrets), default=0)

    def mask(self, text: str) -> str:
        for secret in self.secrets:
            text = text.replace(secret, "***")
        text = _URL_PASSWORD.sub(r"\1***@", text)
        return _NAMED_PASSWORD.sub(r"\1***", text)


def unprefixed(line: str) -> str:
    """``line`` without the time and level a log handler put in front."""
    return _LOG_PREFIX.sub("", line, count=1)


def progress(line: str) -> tuple[int, int | None] | None:
    """``(done, total)`` from an ``<phase> n of N`` line; done never passes total."""
    match = _PROGRESS.match(unprefixed(line))
    if not match:
        return None
    done = int(match[1])
    total = None if match[2] == "?" else int(match[2])
    return None if total is not None and done > total else (done, total)


def summary_line(lines: Sequence[str], prefix: str) -> str:
    """The command's last ``<prefix>: …`` line, or ``""``."""
    found = [line for line in map(unprefixed, lines) if line.startswith(f"{prefix}:")]
    return found[-1] if found else ""


def count(summary: str, key: str) -> int:
    """The number after ``key=`` in a summary line, 0 when it is not there."""
    match = re.search(rf"(?<!\S){re.escape(key)}=(\d+)", summary)
    return int(match[1]) if match else 0


def listed_ids(lines: Sequence[str], summary_prefix: str) -> list[str]:
    """The ids a listing command printed above its summary line."""
    marker = f"{summary_prefix}:"
    return [
        line for line in map(unprefixed, lines) if line and not line.startswith(marker)
    ]


def pending_ids(lines: Sequence[str]) -> list[str]:
    """Source ids from ``candidate <id> exam=<exam> domain=<domain>`` lines."""
    return [match[1] for line in lines if (match := _CANDIDATE.match(unprefixed(line)))]


def headline(errors: Sequence[str]) -> str:
    """One line saying why a step failed, from its error stream."""
    lines = [unprefixed(line).strip() for line in errors]
    named = [line for line in lines if line.startswith(_NAMED_ERROR)]
    chosen = (named or [line for line in lines if line] or [""])[-1]
    if len(chosen) <= HEADLINE_LIMIT:
        return chosen
    return chosen[: HEADLINE_LIMIT - 1] + "…"
