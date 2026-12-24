"""What the checks need: storage, where each unit of work belongs to one organization, and a file reader."""

from __future__ import annotations

from collections.abc import Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from typing import Any, Protocol
from uuid import UUID

from foundation.application.ports import JobQueue
from products.localization_qa.domain.formats import Entry
from products.localization_qa.domain.saved import Check, Files, SavedFinding


@dataclass(frozen=True)
class Report:
    strings: int
    findings: Sequence[dict[str, Any]]
    left_out: int


@dataclass(frozen=True)
class Batch:
    entries: Sequence[Entry]
    total: int


@dataclass(frozen=True)
class Reviewed:
    """What the AI said about the strings from `start` to `end`."""

    start: int
    end: int
    total: int
    findings: Sequence[dict[str, Any]]
    rejected: Sequence[str]


@dataclass(frozen=True)
class FindingFilter:
    severity: str | None = None
    accepted: bool = False
    text: str = ""


class CheckStore(Protocol):
    async def plan(self) -> str: ...
    async def lock_storage(self) -> None: ...
    async def units(self) -> int: ...
    async def add(self, files: Files, ai: bool, actor: str) -> UUID: ...
    async def get(self, check_id: UUID) -> Check | None: ...
    async def files(self, check_id: UUID) -> Files | None: ...
    async def page(self, before: UUID | None, limit: int) -> list[Check]: ...
    async def delete(self, check_id: UUID) -> bool: ...

    async def save_report(self, check_id: UUID, report: Report) -> bool:
        """Only while the check is running."""

    async def save_failure(self, check_id: UUID, error: str) -> bool:
        """Only while the check is running."""

    async def wants_ai(self, check_id: UUID) -> bool: ...
    async def findings(
        self, check_id: UUID, wanted: FindingFilter, after: int, limit: int
    ) -> list[SavedFinding]: ...
    async def finding(self, check_id: UUID, position: int) -> SavedFinding | None: ...

    async def accepted_count(self) -> int: ...
    async def accept(self, finding: SavedFinding, actor: str) -> None:
        """Whoever accepted it first stays on record."""

    async def restore(self, fingerprint: str) -> None: ...

    async def start_ai(self, check_id: UUID) -> tuple[int, int] | None:
        """The new run number and the string to begin with. None if the AI is at work or the check is not ready."""

    async def save_review(self, check_id: UUID, run: int, reviewed: Reviewed) -> bool:
        """Only in the current run, and only once for the same strings."""

    async def finish_ai(self, check_id: UUID, run: int, error: str | None = None) -> bool:
        """Only if this run is still the current one."""


class CheckUnit(Protocol):
    @property
    def store(self) -> CheckStore: ...
    @property
    def jobs(self) -> JobQueue: ...


class CheckUnits(Protocol):
    def __call__(self, org_id: UUID) -> AbstractAsyncContextManager[CheckUnit]: ...


class FileReader(Protocol):
    """Both raise InvalidInput if a file cannot be read, or is too large to check."""

    async def check(self, files: Files) -> Report: ...
    async def batch(self, files: Files, start: int) -> Batch: ...
