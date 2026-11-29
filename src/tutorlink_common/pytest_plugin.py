"""Pytest fixtures for services.

Enable in a service's ``tests/conftest.py``::

    pytest_plugins = ["tutorlink_common.pytest_plugin"]

    @pytest.fixture
    def app():
        return create_service_app()

Then in tests::

    async def test_me(client_factory):
        client = await client_factory(roles=("tutor",))
        response = await client.get("/api/catalog/tutors/me")
"""

import uuid
from collections.abc import AsyncIterator, Awaitable, Callable

import httpx
import pytest
from fastapi import FastAPI

from tutorlink_common.testing import jwks_override, make_token

ClientFactory = Callable[..., Awaitable[httpx.AsyncClient]]


@pytest.fixture
async def client_factory(app: FastAPI) -> AsyncIterator[ClientFactory]:
    """Create ``httpx.AsyncClient`` instances bound to ``app``.

    ``await client_factory()`` returns a client with a token for a random user with the
    ``student`` role; pass ``sub=``/``roles=`` (and other ``make_token`` kwargs) to change it,
    or ``authenticated=False`` for an anonymous client.
    """
    jwks_override(app)
    clients: list[httpx.AsyncClient] = []

    async def factory(
        sub: uuid.UUID | str | None = None,
        roles: tuple[str, ...] | list[str] = ("student",),
        *,
        authenticated: bool = True,
        **token_kwargs: object,
    ) -> httpx.AsyncClient:
        headers = {}
        if authenticated:
            headers["Authorization"] = f"Bearer {make_token(sub, roles, **token_kwargs)}"
        client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
            base_url="http://testserver",
            headers=headers,
        )
        clients.append(client)
        return client

    yield factory
    for client in clients:
        await client.aclose()


@pytest.fixture
async def anon_client(client_factory: ClientFactory) -> httpx.AsyncClient:
    return await client_factory(authenticated=False)
