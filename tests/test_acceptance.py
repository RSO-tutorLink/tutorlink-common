"""Acceptance criterion of phase 1 (SPEC 3.6) for an empty service built with create_app."""

import pytest
from fastapi import Depends, FastAPI

from tutorlink_common import CommonSettings, CurrentUser, create_app, require_roles


@pytest.fixture
def app() -> FastAPI:
    service = create_app("Empty service", CommonSettings(service_name="empty-service"))

    @service.get("/api/empty/protected")
    async def protected(user: CurrentUser = Depends(require_roles("tutor"))) -> dict:
        return {"sub": str(user.sub)}

    return service


@pytest.mark.parametrize("path", ["/health/live", "/health/ready", "/metrics", "/docs"])
async def test_common_endpoints(anon_client, path):
    assert (await anon_client.get(path)).status_code == 200


async def test_protected_without_token_is_401(anon_client):
    assert (await anon_client.get("/api/empty/protected")).status_code == 401


async def test_protected_with_wrong_role_is_403(client_factory):
    client = await client_factory(roles=("student",))
    assert (await client.get("/api/empty/protected")).status_code == 403


async def test_protected_with_valid_token_is_200(client_factory):
    client = await client_factory(roles=("tutor",))
    assert (await client.get("/api/empty/protected")).status_code == 200
