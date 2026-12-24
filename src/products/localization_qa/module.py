"""Connects the parts of localization QA and hands them to the service."""

from __future__ import annotations

from pathlib import Path
from uuid import UUID

from foundation.infrastructure.jobs import Job
from foundation.services import ProductModule, Services

from .api.routes import build_router
from .api.schemas import FilesIn
from .application.checks import CHECK_JOB, Checks
from .application.reviewing import PRODUCT, REVIEW_JOB, Reviewing
from .infrastructure.reader import ChildProcessReader
from .infrastructure.store import PostgresCheckUnits

DATA = Path(__file__).parent / "data"


def load_example() -> FilesIn:
    target, source, glossary, limits = (
        (DATA / name).read_text(encoding="utf-8") for name in ("ru.json", "en.json", "glossary_ru.csv", "limits.json")
    )
    return FilesIn(name="example-ru.json", lang="ru", target=target, source=source, glossary=glossary, limits=limits)


def create(services: Services) -> ProductModule:
    units, reader = PostgresCheckUnits(services.database), ChildProcessReader()
    checks, reviewing = Checks(units, reader), Reviewing(units, reader, services.model)

    async def check(job: Job) -> None:
        await checks.run(*_target(job))

    async def check_failed(job: Job) -> None:
        await checks.give_up(*_target(job))

    async def review(job: Job) -> None:
        await reviewing.review(*_target(job), job.payload["run"], job.payload["start"])

    async def review_failed(job: Job) -> None:
        await reviewing.give_up(*_target(job), job.payload["run"])

    return ProductModule(
        slug=PRODUCT,
        name="Localization QA",
        summary="Find broken placeholders, plurals and terms in your translation files before they ship.",
        router=build_router(checks, reviewing, load_example()),
        jobs={CHECK_JOB: check, REVIEW_JOB: review},
        failed_jobs={CHECK_JOB: check_failed, REVIEW_JOB: review_failed},
    )


def _target(job: Job) -> tuple[UUID, UUID]:
    if job.org_id is None:
        raise ValueError(f"{job.kind} needs an organization")
    return job.org_id, UUID(job.payload["check_id"])
