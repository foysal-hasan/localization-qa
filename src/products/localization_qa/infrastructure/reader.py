"""Reads and checks files in a child process, because hostile files can take very long."""

from __future__ import annotations

from foundation.infrastructure.limited import LimitedProcess
from products.localization_qa.application.ports import Batch, Report
from products.localization_qa.domain.formats import Entry
from products.localization_qa.domain.saved import Files

DOMAIN = "products.localization_qa.domain"


class ChildProcessReader:
    def __init__(self) -> None:
        self._process = LimitedProcess(seconds=60)

    async def check(self, files: Files) -> Report:
        return Report(**await self._process.run(f"{DOMAIN}.checks:check", files.request()))

    async def batch(self, files: Files, start: int) -> Batch:
        found = await self._process.run(f"{DOMAIN}.review:batch", files.request(start=start))
        return Batch([Entry(**e) for e in found["entries"]], found["total"])
