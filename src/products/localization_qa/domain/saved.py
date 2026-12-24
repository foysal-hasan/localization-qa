"""A saved check of one translation file."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict, dataclass
from datetime import datetime
from enum import StrEnum
from typing import Any
from uuid import UUID

CHARACTERS_PER_UNIT = 20_000


class Status(StrEnum):
    WORKING = "working"
    READY = "ready"
    FAILED = "failed"


class AiStatus(StrEnum):
    NONE = "none"
    WORKING = "working"
    READY = "ready"
    FAILED = "failed"


@dataclass(frozen=True)
class Files:
    """What a person sends. The texts of the files, not their bytes."""

    name: str
    lang: str
    target: str
    source: str
    glossary: str
    limits: str

    @property
    def units(self) -> int:
        """What it counts against the plan."""
        size = len(self.target) + len(self.source) + len(self.glossary) + len(self.limits)
        return 1 + size // CHARACTERS_PER_UNIT

    def request(self, **more: Any) -> dict[str, Any]:
        return asdict(self) | more


@dataclass(frozen=True)
class Check:
    id: UUID
    name: str
    lang: str
    status: Status
    error: str | None
    strings: int
    left_out: int
    counts: Mapping[str, int]  # findings that nobody accepted, by severity
    accepted: int
    ai_status: AiStatus
    ai_run: int
    ai_reviewed: int
    ai_total: int | None
    ai_error: str | None
    ai_rejected: list[str]
    created_by: str
    created_at: datetime


@dataclass(frozen=True)
class SavedFinding:
    position: int
    severity: str
    rule: str
    key: str
    message: str
    source: str
    target: str
    line: int | None
    origin: str
    suggestion: str
    fingerprint: str
    accepted_by: str | None
