import uuid

from sqlalchemy import func, select

from tests.test_events_unit import FakeMessage
from tutorlink_common import check_postgres
from tutorlink_common.events import EventConsumer, EventEnvelope, ProcessedEvent, claim_event


async def _count(session_factory) -> int:
    async with session_factory() as session:
        return await session.scalar(select(func.count()).select_from(ProcessedEvent))


async def test_check_postgres(engine):
    assert await check_postgres(engine)() is True


async def test_claim_event_is_true_then_false(session_factory):
    event_id = uuid.uuid4()
    async with session_factory() as session, session.begin():
        assert await claim_event(session, event_id) is True
    async with session_factory() as session, session.begin():
        assert await claim_event(session, event_id) is False
    assert await _count(session_factory) == 1


async def test_duplicate_event_processed_once(session_factory):
    calls: list[uuid.UUID] = []

    async def handler(envelope, session):
        calls.append(envelope.event_id)

    consumer = EventConsumer("review", ["session.completed"], session_factory)
    consumer.register("SessionCompleted", handler)
    envelope = EventEnvelope.new("SessionCompleted", {"session_id": str(uuid.uuid4())})

    for _ in range(3):
        message = FakeMessage(envelope.model_dump_json().encode())
        await consumer.handle_message(message)  # type: ignore[arg-type]
        assert message.acked

    assert calls == [envelope.event_id]
    assert await _count(session_factory) == 1


async def test_failed_handler_rolls_back_claim(session_factory):
    attempts = 0

    async def flaky(envelope, session):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise RuntimeError("first attempt fails")

    consumer = EventConsumer("review", ["session.completed"], session_factory)
    consumer.register("SessionCompleted", flaky)
    envelope = EventEnvelope.new("SessionCompleted", {})

    failed = FakeMessage(envelope.model_dump_json().encode())
    await consumer.handle_message(failed)  # type: ignore[arg-type]
    assert failed.nacked is False
    assert await _count(session_factory) == 0  # claim rolled back with the handler

    retried = FakeMessage(envelope.model_dump_json().encode())
    await consumer.handle_message(retried)  # type: ignore[arg-type]
    assert retried.acked
    assert attempts == 2
    assert await _count(session_factory) == 1
