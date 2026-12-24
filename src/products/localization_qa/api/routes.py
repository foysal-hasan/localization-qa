"""HTTP routes. They translate between JSON and the use cases, and nothing else."""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Path, Query

from foundation.api.dependencies import PrincipalDep
from products.localization_qa.application.checks import Checks
from products.localization_qa.application.ports import FindingFilter
from products.localization_qa.application.reviewing import Reviewing

from .schemas import CheckIn, CheckOut, FilesIn, FindingOut, Severity

Limit = Annotated[int, Query(ge=1, le=100)]
Before = Annotated[UUID | None, Query(description="Return checks older than this id")]
After = Annotated[int, Query(ge=0, le=1_000_000, description="Return findings after this position")]
Position = Annotated[int, Path(ge=1, le=1_000_000)]


def build_router(checks: Checks, reviewing: Reviewing, example: FilesIn) -> APIRouter:
    router = APIRouter(tags=["Localization QA"])

    @router.get("/example")
    async def get_example(_: PrincipalDep) -> FilesIn:
        """Files of an invented app with deliberate mistakes, to try the product with."""
        return example

    @router.post("/checks", status_code=202)
    async def add_check(body: CheckIn, who: PrincipalDep) -> CheckOut:
        """Runs in the background. Read the check until neither `status` nor `ai_status` is `working`."""
        return CheckOut.model_validate(await checks.add(who.org_id, body.files(), body.ai, who.actor))

    @router.get("/checks")
    async def list_checks(who: PrincipalDep, before: Before = None, limit: Limit = 50) -> list[CheckOut]:
        """The newest first, with the number of open findings."""
        return [CheckOut.model_validate(c) for c in await checks.page(who.org_id, before, limit)]

    @router.get("/checks/{check_id}")
    async def get_check(check_id: UUID, who: PrincipalDep) -> CheckOut:
        """Its state, and how many findings are open for each severity."""
        return CheckOut.model_validate(await checks.get(who.org_id, check_id))

    @router.delete("/checks/{check_id}", status_code=204)
    async def delete_check(check_id: UUID, who: PrincipalDep) -> None:
        """Also deletes the files and findings. Accepted findings stay accepted."""
        await checks.delete(who.org_id, check_id)

    @router.get("/checks/{check_id}/findings")
    async def list_findings(
        check_id: UUID, who: PrincipalDep, severity: Severity | None = None, accepted: bool = False,
        q: Annotated[str, Query(max_length=200)] = "", after: After = 0, limit: Limit = 50,
    ) -> list[FindingOut]:
        """The most severe first, then comments by the AI."""
        wanted = FindingFilter(severity.value if severity else None, accepted, q.strip())
        found = await checks.findings(who.org_id, check_id, wanted, after, limit)
        return [FindingOut.model_validate(f) for f in found]

    @router.put("/checks/{check_id}/findings/{position}/accepted")
    async def accept(check_id: UUID, position: Position, who: PrincipalDep) -> FindingOut:
        """Hides this finding in every check of the same language in your organization, until the text changes."""
        return FindingOut.model_validate(await checks.accept(who.org_id, check_id, position, True, who.actor))

    @router.delete("/checks/{check_id}/findings/{position}/accepted")
    async def restore(check_id: UUID, position: Position, who: PrincipalDep) -> FindingOut:
        """Shows an accepted finding again, in every check of the same language."""
        return FindingOut.model_validate(await checks.accept(who.org_id, check_id, position, False, who.actor))

    @router.post("/checks/{check_id}/review", status_code=202)
    async def review(check_id: UUID, who: PrincipalDep) -> CheckOut:
        """The AI reviews the meaning of each string. After a failure it goes on where it stopped."""
        return CheckOut.model_validate(await reviewing.start(who.org_id, check_id))

    return router
