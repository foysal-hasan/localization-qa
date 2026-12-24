"""Checks in Postgres. Row-level security limits every query to one organization, and every query names it."""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from foundation.infrastructure.database import Database, Row
from foundation.infrastructure.jobs import PostgresJobs
from foundation.infrastructure.organization_store import OrganizationStore
from products.localization_qa.application.ports import FindingFilter, Report, Reviewed
from products.localization_qa.domain.saved import AiStatus, Check, Files, SavedFinding, Status

CHECK = """c.id, c.name, c.lang, c.status, c.error, c.strings, c.left_out, c.ai_status, c.ai_run, c.ai_reviewed,
    c.ai_total, c.ai_error, c.ai_rejected, c.created_by, c.created_at, n.error AS errors, n.warning, n.info, n.accepted
    FROM localization_qa_checks c CROSS JOIN LATERAL (
        SELECT count(*) FILTER (WHERE a.fingerprint IS NULL AND severity = 'error') AS error,
               count(*) FILTER (WHERE a.fingerprint IS NULL AND severity = 'warning') AS warning,
               count(*) FILTER (WHERE a.fingerprint IS NULL AND severity = 'info') AS info,
               count(a.fingerprint) AS accepted
        FROM localization_qa_findings f
        LEFT JOIN localization_qa_accepted a ON a.org_id = f.org_id AND a.fingerprint = f.fingerprint
        WHERE f.org_id = c.org_id AND f.check_id = c.id) n"""
FINDING = """f.position, f.severity, f.rule, f.key, f.message, f.source, f.target, f.line, f.origin, f.suggestion,
    f.fingerprint, a.accepted_by
    FROM localization_qa_findings f
    LEFT JOIN localization_qa_accepted a ON a.org_id = f.org_id AND a.fingerprint = f.fingerprint"""
COLUMNS = ("severity", "rule", "key", "message", "source", "target", "line", "origin", "suggestion", "fingerprint")
MAX_REJECTED = 200


class PostgresChecks(OrganizationStore):
    async def lock_storage(self) -> None:
        await self._one("SELECT pg_advisory_xact_lock(hashtextextended('localization_qa:' || %(org)s::text, 0))")

    async def units(self) -> int:
        row = await self._one(
            "SELECT coalesce(sum(units), 0)::bigint AS n FROM localization_qa_checks WHERE org_id = %(org)s"
        )
        return row["n"] if row else 0

    async def add(self, files: Files, ai: bool, actor: str) -> UUID:
        row = await self._one(
            """INSERT INTO localization_qa_checks
                 (org_id, name, lang, target, source, glossary, limits, units, wants_ai, created_by)
               VALUES (%(org)s, %(name)s, %(lang)s, %(target)s, %(source)s, %(glossary)s, %(limits)s, %(units)s,
                 %(ai)s, %(actor)s) RETURNING id""",
            **vars(files), units=files.units, ai=ai, actor=actor,
        )
        assert row is not None  # noqa: S101
        return row["id"]

    async def get(self, check_id: UUID) -> Check | None:
        row = await self._one(f"SELECT {CHECK} WHERE c.org_id = %(org)s AND c.id = %(id)s", id=check_id)
        return _check(row) if row else None

    async def files(self, check_id: UUID) -> Files | None:
        row = await self._one(
            """SELECT name, lang, target, source, glossary, limits FROM localization_qa_checks
               WHERE org_id = %(org)s AND id = %(id)s""",
            id=check_id,
        )
        return Files(**row) if row else None

    async def page(self, before: UUID | None, limit: int) -> list[Check]:
        older = " AND c.id < %(before)s" if before else ""
        rows = await self._all(
            f"SELECT {CHECK} WHERE c.org_id = %(org)s{older} ORDER BY c.id DESC LIMIT %(limit)s",
            before=before, limit=limit,
        )
        return [_check(r) for r in rows]

    async def delete(self, check_id: UUID) -> bool:
        return await self._changed(
            "DELETE FROM localization_qa_checks WHERE org_id = %(org)s AND id = %(id)s", id=check_id
        )

    async def save_report(self, check_id: UUID, report: Report) -> bool:
        saved = await self._changed(
            """UPDATE localization_qa_checks SET status = 'ready', strings = %(strings)s, left_out = %(left_out)s
               WHERE org_id = %(org)s AND id = %(id)s AND status = 'working'""",
            id=check_id, strings=report.strings, left_out=report.left_out,
        )
        if saved:
            await self._add_findings(check_id, report.findings, 1)
        return saved

    async def _add_findings(self, check_id: UUID, findings: Sequence[dict[str, Any]], first: int) -> None:
        async with self._db.cursor() as cursor:
            await cursor.executemany(
                f"""INSERT INTO localization_qa_findings (org_id, check_id, position, {", ".join(COLUMNS)})
                    VALUES (%s, %s, %s, {", ".join(["%s"] * len(COLUMNS))})""",  # noqa: S608
                [
                    (self._org, check_id, position, *(f[name] for name in COLUMNS))
                    for position, f in enumerate(findings, first)
                ],
            )

    async def save_failure(self, check_id: UUID, error: str) -> bool:
        return await self._changed(
            """UPDATE localization_qa_checks SET status = 'failed', error = %(error)s
               WHERE org_id = %(org)s AND id = %(id)s AND status = 'working'""",
            id=check_id, error=error,
        )

    async def wants_ai(self, check_id: UUID) -> bool:
        row = await self._one(
            "SELECT wants_ai FROM localization_qa_checks WHERE org_id = %(org)s AND id = %(id)s", id=check_id
        )
        return bool(row and row["wants_ai"])

    async def findings(self, check_id: UUID, wanted: FindingFilter, after: int, limit: int) -> list[SavedFinding]:
        filters = " AND f.severity = %(severity)s" if wanted.severity else ""
        if wanted.text:
            filters += " AND strpos(lower(concat_ws(' ', f.key, f.source, f.target, f.message)), lower(%(text)s)) > 0"
        rows = await self._all(
            f"""SELECT {FINDING} WHERE f.org_id = %(org)s AND f.check_id = %(id)s AND f.position > %(after)s
                  AND (a.fingerprint IS NOT NULL) = %(accepted)s{filters}
                ORDER BY f.position LIMIT %(limit)s""",
            id=check_id, after=after, limit=limit, **vars(wanted),
        )
        return [SavedFinding(**r) for r in rows]

    async def finding(self, check_id: UUID, position: int) -> SavedFinding | None:
        row = await self._one(
            f"""SELECT {FINDING}
                WHERE f.org_id = %(org)s AND f.check_id = %(id)s AND f.position = %(position)s""",
            id=check_id, position=position,
        )
        return SavedFinding(**row) if row else None

    async def accepted_count(self) -> int:
        row = await self._one("SELECT count(*) AS n FROM localization_qa_accepted WHERE org_id = %(org)s")
        return row["n"] if row else 0

    async def accept(self, finding: SavedFinding, actor: str) -> None:
        await self._changed(
            """INSERT INTO localization_qa_accepted (org_id, fingerprint, rule, key, accepted_by)
               VALUES (%(org)s, %(fingerprint)s, %(rule)s, %(key)s, %(actor)s) ON CONFLICT DO NOTHING""",
            fingerprint=finding.fingerprint, rule=finding.rule, key=finding.key, actor=actor,
        )

    async def restore(self, fingerprint: str) -> None:
        await self._changed(
            "DELETE FROM localization_qa_accepted WHERE org_id = %(org)s AND fingerprint = %(fingerprint)s",
            fingerprint=fingerprint,
        )

    async def start_ai(self, check_id: UUID) -> tuple[int, int] | None:
        row = await self._one(
            """UPDATE localization_qa_checks SET ai_status = 'working', ai_run = ai_run + 1, ai_error = NULL
               WHERE org_id = %(org)s AND id = %(id)s AND status = 'ready' AND ai_status IN ('none', 'failed')
               RETURNING ai_run, ai_reviewed""",
            id=check_id,
        )
        return (row["ai_run"], row["ai_reviewed"]) if row else None

    async def save_review(self, check_id: UUID, run: int, reviewed: Reviewed) -> bool:
        saved = await self._changed(
            """UPDATE localization_qa_checks SET ai_reviewed = %(end)s, ai_total = %(total)s,
                 ai_rejected = (ai_rejected || %(rejected)s::text[])[:%(most)s]
               WHERE org_id = %(org)s AND id = %(id)s AND ai_run = %(run)s AND ai_status = 'working'
                 AND ai_reviewed = %(start)s""",
            id=check_id, run=run, start=reviewed.start, end=reviewed.end, total=reviewed.total,
            rejected=list(reviewed.rejected), most=MAX_REJECTED,
        )
        if saved and reviewed.findings:
            last = await self._one(
                """SELECT coalesce(max(position), 0) AS n FROM localization_qa_findings
                   WHERE org_id = %(org)s AND check_id = %(id)s""",
                id=check_id,
            )
            await self._add_findings(check_id, reviewed.findings, (last["n"] if last else 0) + 1)
        return saved

    async def finish_ai(self, check_id: UUID, run: int, error: str | None = None) -> bool:
        return await self._changed(
            """UPDATE localization_qa_checks SET ai_status = %(status)s, ai_error = %(error)s
               WHERE org_id = %(org)s AND id = %(id)s AND ai_run = %(run)s AND ai_status = 'working'""",
            id=check_id, run=run, status="failed" if error else "ready", error=error,
        )


def _check(row: Row) -> Check:
    counts = {"error": row.pop("errors"), "warning": row.pop("warning"), "info": row.pop("info")}
    values: Row = row | {"status": Status(row["status"]), "ai_status": AiStatus(row["ai_status"]), "counts": counts}
    return Check(**values)


@dataclass(frozen=True)
class CheckSession:
    store: PostgresChecks
    jobs: PostgresJobs


class PostgresCheckUnits:
    def __init__(self, database: Database):
        self._database = database

    @asynccontextmanager
    async def __call__(self, org_id: UUID) -> AsyncIterator[CheckSession]:
        async with self._database.transaction(org_id) as connection:
            yield CheckSession(PostgresChecks(connection, org_id), PostgresJobs(connection))
