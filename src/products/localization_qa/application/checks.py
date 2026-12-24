"""Saving files, checking them in the background, and accepting findings that are fine as they are."""

from __future__ import annotations

from uuid import UUID

from foundation.domain.errors import InvalidInput, LimitReached, NotFound
from foundation.domain.plans import PLANS
from products.localization_qa.domain.saved import CHARACTERS_PER_UNIT, Check, Files, SavedFinding, Status

from .ports import CheckUnits, FileReader, FindingFilter
from .reviewing import start_review

CHECK_JOB = "localization_qa.check"
MAX_ACCEPTED = 20_000
NOT_FOUND = "There is no such check."


class Checks:
    def __init__(self, units: CheckUnits, reader: FileReader):
        self._units, self._reader = units, reader

    async def add(self, org_id: UUID, files: Files, ai: bool, actor: str) -> Check:
        if not files.target.strip():
            raise InvalidInput("The translated file is empty.")
        async with self._units(org_id) as unit:
            await unit.store.lock_storage()
            limit = PLANS[await unit.store.plan()].storage_items
            if await unit.store.units() + files.units > limit:
                size = limit * CHARACTERS_PER_UNIT // 1_000_000
                raise LimitReached(
                    f"Your plan keeps up to {limit:,} checks or {size:,} million characters. "
                    "Delete a check or upgrade."
                )
            check_id = await unit.store.add(files, ai, actor)
            await unit.jobs.add(CHECK_JOB, {"check_id": str(check_id)}, org_id)
        return await self.get(org_id, check_id)

    async def run(self, org_id: UUID, check_id: UUID) -> None:
        async with self._units(org_id) as unit:
            check, files = await unit.store.get(check_id), await unit.store.files(check_id)
        if check is None or files is None or check.status is not Status.WORKING:
            return
        try:
            report = await self._reader.check(files)
        except InvalidInput as e:
            await self._fail(org_id, check_id, e.message)
            return
        async with self._units(org_id) as unit:
            if await unit.store.save_report(check_id, report) and await unit.store.wants_ai(check_id):
                await start_review(unit, org_id, check_id)

    async def give_up(self, org_id: UUID, check_id: UUID) -> None:
        await self._fail(org_id, check_id, "The app failed while checking this file.")

    async def get(self, org_id: UUID, check_id: UUID) -> Check:
        async with self._units(org_id) as unit:
            check = await unit.store.get(check_id)
        if check is None:
            raise NotFound(NOT_FOUND)
        return check

    async def page(self, org_id: UUID, before: UUID | None, limit: int) -> list[Check]:
        async with self._units(org_id) as unit:
            return await unit.store.page(before, limit)

    async def delete(self, org_id: UUID, check_id: UUID) -> None:
        async with self._units(org_id) as unit:
            if not await unit.store.delete(check_id):
                raise NotFound(NOT_FOUND)

    async def findings(
        self, org_id: UUID, check_id: UUID, wanted: FindingFilter, after: int, limit: int
    ) -> list[SavedFinding]:
        await self.get(org_id, check_id)
        async with self._units(org_id) as unit:
            return await unit.store.findings(check_id, wanted, after, limit)

    async def accept(self, org_id: UUID, check_id: UUID, position: int, accepted: bool, actor: str) -> SavedFinding:
        """Applies to the same finding in every check, until the text changes."""
        async with self._units(org_id) as unit:
            finding = await unit.store.finding(check_id, position)
            if finding is None:
                raise NotFound("There is no such finding.")
            if not accepted:
                await unit.store.restore(finding.fingerprint)
            elif await unit.store.accepted_count() >= MAX_ACCEPTED:
                raise LimitReached(f"You accepted {MAX_ACCEPTED:,} findings already. Restore some first.")
            else:
                await unit.store.accept(finding, actor)
            changed = await unit.store.finding(check_id, position)
        if changed is None:
            raise NotFound("There is no such finding.")
        return changed

    async def _fail(self, org_id: UUID, check_id: UUID, error: str) -> None:
        async with self._units(org_id) as unit:
            await unit.store.save_failure(check_id, error)
