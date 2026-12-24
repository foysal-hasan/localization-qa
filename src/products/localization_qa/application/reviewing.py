"""The AI reviews meaning, a few strings per job, so that a large file does not hold a worker."""

from __future__ import annotations

from uuid import UUID

from foundation.application.ports import LanguageModel
from foundation.domain.errors import Conflict, InvalidInput, LimitReached, NotFound, Unavailable
from products.localization_qa.domain.review import INSTRUCTIONS, Review, build_prompt, verify
from products.localization_qa.domain.saved import AiStatus, Check

from .ports import CheckUnit, CheckUnits, FileReader, Reviewed

PRODUCT = "localization-qa"
REVIEW_JOB = "localization_qa.review"


async def start_review(unit: CheckUnit, org_id: UUID, check_id: UUID) -> None:
    """A stopped review goes on where it was."""
    started = await unit.store.start_ai(check_id)
    if started is None:
        raise Conflict("The AI is at work on this file, has reviewed it, or the file is not checked yet.")
    await _add_job(unit, org_id, check_id, *started)


async def _add_job(unit: CheckUnit, org_id: UUID, check_id: UUID, run: int, start: int) -> None:
    await unit.jobs.add(REVIEW_JOB, {"check_id": str(check_id), "run": run, "start": start}, org_id)


class Reviewing:
    def __init__(self, units: CheckUnits, reader: FileReader, model: LanguageModel):
        self._units, self._reader, self._model = units, reader, model

    async def start(self, org_id: UUID, check_id: UUID) -> Check:
        async with self._units(org_id) as unit:
            if await unit.store.get(check_id) is None:
                raise NotFound("There is no such check.")
            await start_review(unit, org_id, check_id)
            check = await unit.store.get(check_id)
        if check is None:
            raise NotFound("There is no such check.")
        return check

    async def review(self, org_id: UUID, check_id: UUID, run: int, start: int) -> None:
        async with self._units(org_id) as unit:
            check, files = await unit.store.get(check_id), await unit.store.files(check_id)
            plan = await unit.store.plan()
        if check is None or files is None or check.ai_status is not AiStatus.WORKING:
            return
        if check.ai_run != run or check.ai_reviewed != start:
            return
        try:
            batch = await self._reader.batch(files, start)
            review = Review(issues=[])
            if batch.entries:
                review = await self._model.structured(
                    org_id=org_id, plan=plan, product=PRODUCT, system=INSTRUCTIONS,
                    prompt=build_prompt(batch.entries, files.lang), schema=Review,
                )
        except (InvalidInput, LimitReached, Unavailable) as e:
            await self._stop(org_id, check_id, run, e.message)
            return
        findings, rejected = verify(review, batch.entries, files.lang)
        end = start + len(batch.entries)
        reviewed = Reviewed(start, end, batch.total, [f.stored(files.lang) for f in findings], rejected)
        async with self._units(org_id) as unit:
            if not await unit.store.save_review(check_id, run, reviewed):
                return
            if end < batch.total:
                await _add_job(unit, org_id, check_id, run, end)
            else:
                await unit.store.finish_ai(check_id, run)

    async def give_up(self, org_id: UUID, check_id: UUID, run: int) -> None:
        await self._stop(org_id, check_id, run, "The app failed while reviewing this file.")

    async def _stop(self, org_id: UUID, check_id: UUID, run: int, error: str) -> None:
        async with self._units(org_id) as unit:
            await unit.store.finish_ai(check_id, run, error)
