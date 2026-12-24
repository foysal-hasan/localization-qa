"""A second person in an organization, for products where not everything is visible to every member."""

import httpx

from tests.conftest import PASSWORD, World


async def join(world: World, owner: httpx.AsyncClient, email: str) -> httpx.AsyncClient:
    assert (await owner.post("/api/v1/account/invitations", json={"email": email})).status_code == 202
    await world.work()
    client = world.new_client()
    body = {"token": world.outbox.token(email), "name": "Kim", "password": PASSWORD}
    assert (await client.post("/api/v1/auth/accept-invitation", json=body)).status_code == 204
    return client
