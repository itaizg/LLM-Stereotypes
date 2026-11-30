"""Recorded consent for sites with restrictive terms (spec 003 FR-012a).

The list is a committed, reviewed file, like the blocklist: consent is a maintainer's
act with evidence outside the repo, not something a run can infer. Nothing is fetched
to build it.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field

CONSENT_PATH = Path(__file__).parent / "consent.yaml"


class ConsentEntry(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    domain: str = Field(pattern=r"^[a-z0-9.-]+\.[a-z]{2,}$")
    granted: date
    evidence: str = Field(min_length=1, max_length=300)


class ConsentFile(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    consent: tuple[ConsentEntry, ...] = ()


class Consent:
    """Domains with recorded consent; a listed domain covers its subdomains."""

    def __init__(self, domains: frozenset[str] = frozenset()) -> None:
        self._domains = domains

    def covers(self, host: str) -> bool:
        host = host.lower().rstrip(".")
        return any(host == d or host.endswith(f".{d}") for d in self._domains)


def load_consent(path: Path = CONSENT_PATH) -> Consent:
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    parsed = ConsentFile.model_validate(data)
    return Consent(frozenset(entry.domain for entry in parsed.consent))
