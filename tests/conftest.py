from collections.abc import Mapping

import pytest
from fastapi import Depends, FastAPI
from pydantic import BaseModel

from tutorlink_common import (
    AppError,
    CommonSettings,
    CurrentUser,
    Page,
    PageParams,
    create_app,
    error_responses,
    get_current_user,
    get_optional_user,
    require_roles,
)
from tutorlink_common.health import ReadinessCheck

pytest_plugins = ["tutorlink_common.pytest_plugin"]


class Item(BaseModel):
    id: int


def build_app(readiness_checks: Mapping[str, ReadinessCheck] | None = None) -> FastAPI:
    settings = CommonSettings(service_name="test-service", log_level="INFO")
    app = create_app("Test service", settings, readiness_checks=readiness_checks)

    @app.get("/me")
    async def me(user: CurrentUser = Depends(get_current_user)) -> dict:
        return {
            "sub": str(user.sub),
            "roles": sorted(user.roles),
            "email": user.email,
            "given_name": user.given_name,
            "family_name": user.family_name,
        }

    @app.get("/optional")
    async def optional(user: CurrentUser | None = Depends(get_optional_user)) -> dict:
        return {"sub": str(user.sub) if user else None}

    @app.get("/tutor-only")
    async def tutor_only(user: CurrentUser = Depends(require_roles("tutor"))) -> dict:
        return {"sub": str(user.sub)}

    @app.get("/tutor-or-system")
    async def tutor_or_system(_: CurrentUser = Depends(require_roles("tutor", "system"))) -> dict:
        return {"ok": True}

    @app.get(
        "/items/{item_id}",
        responses=error_responses(
            {
                404: [("ITEM_NOT_FOUND", "Element ne obstaja.")],
                409: [("SLOT_TAKEN", "Termin je že zaseden."), ("INVALID_STATE", "Napačno.")],
            }
        ),
    )
    async def get_item(item_id: int) -> Item:
        if item_id == 404:
            raise AppError(404, "ITEM_NOT_FOUND", "Element ne obstaja.")
        return Item(id=item_id)

    @app.get("/items")
    async def list_items(params: PageParams = Depends()) -> Page[Item]:
        items = [Item(id=i) for i in range(params.offset, params.offset + params.limit)]
        return Page.create(items, total=1000, params=params)

    @app.get("/boom")
    async def boom() -> dict:
        raise RuntimeError("kaboom")

    return app


@pytest.fixture
def app() -> FastAPI:
    return build_app()
