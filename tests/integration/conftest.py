"""Integration fixtures (Docker via testcontainers). Skipped when Docker is not reachable."""

import asyncio
from collections.abc import AsyncIterator, Iterator

import pytest
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from tutorlink_common.events import EventsBase


def _docker_available() -> bool:
    try:
        import docker

        docker.from_env().ping()
    except Exception:  # noqa: BLE001
        return False
    return True


DOCKER_AVAILABLE = _docker_available()


def pytest_collection_modifyitems(config, items):
    for item in items:
        if "integration" in str(item.path):
            item.add_marker(pytest.mark.integration)
            if not DOCKER_AVAILABLE:
                item.add_marker(pytest.mark.skip(reason="Docker is not available"))


@pytest.fixture(scope="session")
def postgres_url() -> Iterator[str]:
    from testcontainers.community.postgres import PostgresContainer

    with PostgresContainer("postgres:16-alpine", driver="asyncpg") as container:
        yield container.get_connection_url()


@pytest.fixture(scope="session")
def rabbitmq_container():
    from testcontainers.community.rabbitmq import RabbitMqContainer

    with RabbitMqContainer("rabbitmq:3.13-alpine") as container:
        yield container


@pytest.fixture(scope="session")
def rabbitmq_url(rabbitmq_container) -> str:
    host = rabbitmq_container.get_container_host_ip()
    port = rabbitmq_container.get_exposed_port(5672)
    return f"amqp://guest:guest@{host}:{port}/"


@pytest.fixture
def rabbitmqctl(rabbitmq_container):
    """Run ``rabbitmqctl``; ``stop_app``/``start_app`` simulate an outage (the port stays)."""

    async def run(command: str) -> None:
        result = await asyncio.to_thread(rabbitmq_container.exec, ["rabbitmqctl", command])
        assert result.exit_code == 0, result.output

    return run


@pytest.fixture
async def engine(postgres_url: str) -> AsyncIterator[AsyncEngine]:
    engine = create_async_engine(postgres_url)
    async with engine.begin() as conn:
        await conn.run_sync(EventsBase.metadata.drop_all)
        await conn.run_sync(EventsBase.metadata.create_all)
    yield engine
    await engine.dispose()


@pytest.fixture
def session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False)
