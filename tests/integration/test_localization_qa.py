import asyncio
import json
from typing import Any
from uuid import uuid4

import httpx
import pytest

from foundation.domain.errors import Unavailable
from foundation.domain.plans import PLANS
from foundation.infrastructure.jobs import PostgresJobs
from tests.conftest import World
from tests.members import join

pytestmark = [pytest.mark.anyio, pytest.mark.integration]
BASE = "/api/v1/localization-qa"
BODY = {"name": "de.json", "lang": "de", "target": '{"a": "Hallo"}', "source": '{"a": "Hello {x}"}'}
ISSUE = {
    "id": 0, "category": "register", "severity": "warning", "target_quote": "Hallo", "explanation": "Too casual",
    "suggestion": "Guten Tag {x}",
}


async def add(world: World, client: httpx.AsyncClient, **change: Any) -> dict[str, Any]:
    response = await client.post(f"{BASE}/checks", json=BODY | change)
    assert response.status_code == 202 and response.json()["status"] == "working", response.text
    await world.work()
    return (await client.get(f"{BASE}/checks/{response.json()['id']}")).json()


async def findings(client: httpx.AsyncClient, check: dict[str, Any], query: str = "") -> list[dict[str, Any]]:
    response = await client.get(f"{BASE}/checks/{check['id']}/findings{query}")
    assert response.status_code == 200, response.text
    return response.json()


async def test_check_read_again_and_delete(world: World) -> None:
    client = await world.sign_up("sam@example.com")
    example = (await client.get(f"{BASE}/example")).json()
    check = await add(world, client, **example)
    assert check["status"] == "ready" and check["counts"]["error"] >= 4 and check["ai_status"] == "none"
    found = await findings(client, check)
    assert found[0]["severity"] == "error" and len(found) == sum(check["counts"].values())
    assert await findings(client, check, "?after=1&limit=1") == [found[1]]
    assert {f["severity"] for f in await findings(client, check, "?severity=warning")} == {"warning"}
    assert {f["key"] for f in await findings(client, check, "?q=NANE")} == {"home.greeting"}
    assert await findings(client, check, "?q=%25") == [f for f in found if "%" in str(f)]
    assert (await client.get(f"{BASE}/checks")).json() == [check] and world.model.prompts == []
    url = f"{BASE}/checks/{check['id']}"
    assert (await client.delete(url)).status_code == 204 and (await client.get(url)).status_code == 404


async def test_an_accepted_finding_stays_hidden_until_the_text_changes(world: World) -> None:
    sam = await world.sign_up("sam@example.com")
    kim = await join(world, sam, "kim@example.com")
    check = await add(world, sam)
    [finding] = await findings(sam, check)
    url = f"{BASE}/checks/{check['id']}/findings/{finding['position']}/accepted"
    answers = await asyncio.gather(sam.put(url), kim.put(url))
    assert {r.status_code for r in answers} == {200} and len({r.json()["accepted_by"] for r in answers}) == 1
    again = await add(world, kim)
    assert again["counts"]["error"] == 0 and again["accepted"] == 1 and await findings(kim, again) == []
    assert len(await findings(kim, again, "?accepted=true")) == 1
    assert (await add(world, sam, target='{"a": "Hallo!"}'))["counts"]["error"] == 1
    assert (await kim.delete(url)).json()["accepted_by"] is None
    assert (await sam.get(f"{BASE}/checks/{again['id']}")).json()["counts"]["error"] == 1


async def test_accepting_a_finding_in_one_language_does_not_hide_it_in_another(world: World) -> None:
    client = await world.sign_up("sam@example.com")
    german = await add(world, client, target='{"b": "x"}')
    url = f"{BASE}/checks/{german['id']}/findings/1/accepted"
    assert (await client.put(url)).json()["rule"] == "missing"
    assert (await add(world, client, target='{"b": "x"}', lang="DE"))["counts"]["error"] == 0
    assert (await add(world, client, target='{"b": "x"}', lang="fr"))["counts"]["error"] == 1


async def test_the_ai_reviews_every_string_and_its_comments_are_checked(world: World) -> None:
    client = await world.sign_up("sam@example.com")
    many = {str(i): "Hello" for i in range(50)}
    world.model.answers = [{"issues": [ISSUE | {"suggestion": ""}, ISSUE | {"id": 40}]}, {"issues": [ISSUE]}]
    check = await add(
        world, client, ai=True, source=json.dumps(many), target=json.dumps(dict.fromkeys(many, "Hallo"))
    )
    assert check["ai_status"] == "ready" and check["ai_reviewed"] == check["ai_total"] == 50
    assert len(world.model.prompts) == 2 and "unknown string 40" in check["ai_rejected"][0]
    assert "breaks placeholders" in check["ai_rejected"][1]
    assert [f["key"] for f in await findings(client, check) if f["origin"] == "ai"] == ["0", "40"]
    assert (await client.post(f"{BASE}/checks/{check['id']}/review")).status_code == 409


async def test_without_ai_the_checks_stay_and_the_review_can_go_on_later(world: World) -> None:
    client = await world.sign_up("sam@example.com")
    check = await add(world, client, ai=True)
    assert check["counts"]["error"] == 1 and check["ai_status"] == "failed" and "not switched on" in check["ai_error"]
    url = f"{BASE}/checks/{check['id']}"
    world.model.answers = [Unavailable("The AI service is busy.")]
    assert (await client.post(f"{url}/review")).json()["ai_status"] == "working"
    await world.work()
    assert "busy" in (await client.get(url)).json()["ai_error"]
    world.model.answers = [{"issues": [ISSUE]}]
    answers = await asyncio.gather(*(client.post(f"{url}/review") for _ in range(3)))
    assert sorted(r.status_code for r in answers) == [202, 409, 409]
    await world.work()
    check = (await client.get(url)).json()
    assert check["ai_status"] == "ready" and check["counts"]["warning"] == 1 and check["ai_error"] is None


async def test_a_repeated_or_old_job_changes_nothing(world: World) -> None:
    client = await world.sign_up("sam@example.com")
    world.model.answers = [{"issues": [ISSUE]}]
    check = await add(world, client, ai=True)
    before = await findings(client, check)
    async with world.services.database.transaction() as db:
        org = (await (await db.execute("SELECT id FROM organizations")).fetchone())["id"]
        queue = PostgresJobs(db)
        await queue.add("localization_qa.check", {"check_id": check["id"]}, org)
        for run in (1, 9):
            await queue.add("localization_qa.review", {"check_id": check["id"], "run": run, "start": 0}, org)
    await world.work()
    assert await findings(client, check) == before and len(world.model.prompts) == 1


async def test_bad_input(world: World) -> None:
    client = await world.sign_up("sam@example.com")
    for change, reason in (
        ({"target": "{"}, "not valid JSON"), ({"source": ""}, "need a source file"),
        ({"name": "a.po"}, "not understood"), ({"glossary": "a,b\n"}, "header row"), ({"limits": "[]"}, "limits file"),
        ({"target": '{"a":"\\ud800"}'}, "character"),
    ):
        failed = await add(world, client, **change)
        assert failed["status"] == "failed" and reason in failed["error"], failed
    assert (await client.post(f"{BASE}/checks/{failed['id']}/review")).status_code == 409
    for change in ({"lang": "german!"}, {"lang": ""}, {"target": " "}, {"target": "\x00"}, {"name": ""}):
        assert (await client.post(f"{BASE}/checks", json=BODY | change)).status_code == 422, change
    check = await add(world, client)
    for query in ("?severity=bad", "?after=-1", "?limit=101", f"?q={'x' * 201}"):
        assert (await client.get(f"{BASE}/checks/{check['id']}/findings{query}")).status_code == 422
    assert (await client.put(f"{BASE}/checks/{check['id']}/findings/99/accepted")).status_code == 404


async def test_customers_cannot_reach_each_other(world: World) -> None:
    ann, bob = await world.sign_up("ann@example.com"), await world.sign_up("bob@example.com")
    url = f"{BASE}/checks/{(await add(world, ann))['id']}"
    assert (await ann.put(f"{url}/findings/1/accepted")).status_code == 200
    attempts = [
        bob.get(url), bob.get(f"{url}/findings"), bob.post(f"{url}/review"), bob.put(f"{url}/findings/1/accepted"),
        bob.delete(f"{url}/findings/1/accepted"), bob.delete(url), ann.get(f"{BASE}/checks/{uuid4()}"),
    ]
    assert [r.status_code for r in await asyncio.gather(*attempts)] == [404] * len(attempts)
    assert (await bob.get(f"{BASE}/checks")).json() == []
    assert (await add(world, bob))["counts"]["error"] == 1  # What Ann accepted does not hide it for Bob.


@pytest.mark.parametrize("table", ["checks", "findings", "accepted"])
async def test_the_database_itself_separates_customers(world: World, table: str) -> None:
    client = await world.sign_up("sam@example.com")
    check = await add(world, client)
    await client.put(f"{BASE}/checks/{check['id']}/findings/1/accepted")
    query = f"SELECT count(*) AS n FROM localization_qa_{table}"
    async with world.services.database.transaction() as db:
        assert (await (await db.execute(query)).fetchone())["n"] == 0
        org = (await (await db.execute("SELECT id FROM organizations")).fetchone())["id"]
    async with world.services.database.transaction(org) as db:
        assert (await (await db.execute(query)).fetchone())["n"] == 1


async def test_paging_and_plan_limit(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    client = await world.sign_up("sam@example.com")
    monkeypatch.setitem(PLANS, "free", PLANS["free"].__class__(**{**vars(PLANS["free"]), "storage_items": 3}))
    assert (await client.post(f"{BASE}/checks", json=BODY | {"source": "x" * 60_000})).status_code == 402
    answers = await asyncio.gather(*(client.post(f"{BASE}/checks", json=BODY) for _ in range(5)))
    assert sorted(r.status_code for r in answers) == [202, 202, 202, 402, 402]
    first = (await client.get(f"{BASE}/checks?limit=2")).json()
    rest = (await client.get(f"{BASE}/checks?limit=2&before={first[-1]['id']}")).json()
    assert len({c["id"] for c in first + rest}) == 3 and len(rest) == 1
