"""Request and response shapes."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from foundation.api.text import Text
from products.localization_qa.domain.saved import AiStatus, Files, Status

MAX_FILE = 5_000_000


class Severity(StrEnum):
    ERROR = "error"
    WARNING = "warning"
    INFO = "info"


class FilesIn(BaseModel):
    name: Text = Field(min_length=1, max_length=200, description="The file name. It must end in .po for a PO file")
    lang: str = Field(pattern=r"^[A-Za-z]{2,3}([-_][A-Za-z0-9]{2,8}){0,3}$", description="Such as de or pt-BR")
    target: Text = Field(min_length=1, max_length=MAX_FILE, description="The translated file: JSON or gettext PO")
    source: Text = Field(default="", max_length=MAX_FILE, description="The original JSON file. Not needed for PO")
    glossary: Text = Field(default="", max_length=500_000, description="CSV: source, target, forbidden (split by ;)")
    limits: Text = Field(default="", max_length=1_000_000, description="JSON: key to maximum length")

    def files(self) -> Files:
        return Files(**{name: getattr(self, name) for name in FilesIn.model_fields})


class CheckIn(FilesIn):
    ai: bool = Field(default=False, description="Also let the AI review the meaning")


class CountsOut(BaseModel):
    error: int
    warning: int
    info: int


class CheckOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    name: str
    lang: str
    status: Status
    error: str | None
    strings: int
    counts: CountsOut = Field(description="Findings that nobody accepted. For a release gate, look at `error`")
    accepted: int
    left_out: int = Field(description="The least severe findings that were too many to keep")
    ai_status: AiStatus
    ai_reviewed: int
    ai_total: int | None
    ai_error: str | None = Field(description="Why the AI stopped. The other checks are still valid")
    ai_rejected: list[str] = Field(description="AI comments that failed a check, and why")
    created_by: str
    created_at: datetime


class FindingOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    position: int
    severity: Severity
    rule: str
    key: str
    message: str
    source: str
    target: str
    line: int | None
    origin: str = Field(description="`check` or `ai`")
    suggestion: str
    accepted_by: str | None
