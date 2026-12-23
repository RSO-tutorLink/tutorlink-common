"""Ready-made readiness checks for ``create_app(readiness_checks=...)``.

Each helper returns an async callable. A check fails if it raises, returns ``False`` or
times out.
"""

from collections.abc import Awaitable, Callable
from typing import Any, Protocol

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

ReadinessCheck = Callable[[], Awaitable[bool | None]]


class _HasConnection(Protocol):
    @property
    def is_connected(self) -> bool: ...


def check_postgres(engine: AsyncEngine) -> ReadinessCheck:
    async def check() -> bool:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True

    return check


def check_rabbitmq(*clients: _HasConnection) -> ReadinessCheck:
    """Pass the RabbitMQPublisher and/or EventConsumer instances of the service.

    Fails while a client is reconnecting and passes again once the connection is back.
    """

    async def check() -> bool:
        return all(client.is_connected for client in clients)

    return check


def check_mongo(client: Any) -> ReadinessCheck:
    """``client`` is a ``pymongo.AsyncMongoClient`` (not imported here)."""

    async def check() -> bool:
        await client.admin.command("ping")
        return True

    return check
