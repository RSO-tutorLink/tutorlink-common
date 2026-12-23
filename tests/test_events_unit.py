import asyncio
import json
import uuid
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta, timezone

import aio_pika
import pytest

from tutorlink_common import check_rabbitmq
from tutorlink_common.events import (
    EVENT_ROUTING_KEYS,
    EventConsumer,
    EventEnvelope,
    RabbitMQPublisher,
)
from tutorlink_common.logging import get_request_id, request_id_var
from tutorlink_common.testing import FakePublisher

BOOKED = {
    "session_id": str(uuid.uuid4()),
    "student_id": str(uuid.uuid4()),
    "tutor_id": str(uuid.uuid4()),
    "subject": "matematika",
    "start_time": "2026-11-20T16:00:00Z",
    "duration_minutes": 60,
    "location": "Mestna knjižnica Ljubljana",
}


# --- envelope -------------------------------------------------------------------------------


def test_envelope_new_has_contract_fields():
    envelope = EventEnvelope.new("SessionBooked", BOOKED)
    payload = json.loads(envelope.model_dump_json())
    assert set(payload) == {"event_id", "event_type", "occurred_at", "data"}
    uuid.UUID(payload["event_id"])
    assert payload["event_type"] == "SessionBooked"
    assert payload["occurred_at"].endswith("Z")
    assert payload["data"] == BOOKED


def test_envelope_normalizes_to_utc():
    local = datetime(2026, 11, 20, 17, 0, tzinfo=timezone(timedelta(hours=1)))
    envelope = EventEnvelope(
        event_id=uuid.uuid4(), event_type="SessionBooked", occurred_at=local, data={}
    )
    assert envelope.occurred_at == datetime(2026, 11, 20, 16, 0, tzinfo=UTC)
    assert json.loads(envelope.model_dump_json())["occurred_at"] == "2026-11-20T16:00:00Z"


def test_contract_event_list():
    assert EVENT_ROUTING_KEYS == {
        "SessionBooked": "session.booked",
        "SessionConfirmed": "session.confirmed",
        "SessionRejected": "session.rejected",
        "SessionCancelled": "session.cancelled",
        "SessionCompleted": "session.completed",
        "MessageSent": "message.sent",
        "ReviewCreated": "review.created",
    }


# --- publisher ------------------------------------------------------------------------------


class FakeExchange:
    def __init__(self) -> None:
        self.published: list[tuple[aio_pika.Message, str]] = []

    async def publish(self, message: aio_pika.Message, routing_key: str) -> None:
        self.published.append((message, routing_key))


@pytest.fixture
def publisher() -> tuple[RabbitMQPublisher, FakeExchange]:
    pub = RabbitMQPublisher("amqp://unused/")
    exchange = FakeExchange()
    pub._exchange = exchange  # type: ignore[assignment]
    return pub, exchange


async def test_publish_message_properties(publisher):
    pub, exchange = publisher
    token = request_id_var.set("req-77")
    try:
        envelope = await pub.publish("session.booked", "SessionBooked", BOOKED)
    finally:
        request_id_var.reset(token)

    message, routing_key = exchange.published[0]
    assert routing_key == "session.booked"
    assert message.delivery_mode == aio_pika.DeliveryMode.PERSISTENT
    assert message.content_type == "application/json"
    assert message.message_id == str(envelope.event_id)
    assert message.headers["x-request-id"] == "req-77"
    body = json.loads(message.body)
    assert body["event_id"] == str(envelope.event_id)
    assert body["event_type"] == "SessionBooked"
    assert body["data"] == BOOKED


async def test_publish_without_request_id_has_no_header(publisher):
    pub, exchange = publisher
    await pub.publish("review.created", "ReviewCreated", {"rating": 5})
    assert "x-request-id" not in exchange.published[0][0].headers


@pytest.mark.parametrize(
    ("routing_key", "event_type"),
    [("session.booked", "SessionBookd"), ("session.confirmed", "SessionBooked")],
)
async def test_publish_rejects_events_outside_contract(publisher, routing_key, event_type):
    pub, exchange = publisher
    with pytest.raises(ValueError):
        await pub.publish(routing_key, event_type, {})
    assert exchange.published == []


async def test_publish_requires_connect():
    with pytest.raises(RuntimeError):
        await RabbitMQPublisher("amqp://unused/").publish("session.booked", "SessionBooked", {})


async def test_publish_gives_up_on_an_unresponsive_broker():
    class HangingExchange:
        async def publish(self, message, routing_key):
            await asyncio.Event().wait()

    pub = RabbitMQPublisher("amqp://unused/", publish_timeout=0.05)
    pub._exchange = HangingExchange()  # type: ignore[assignment]

    async with asyncio.timeout(5):
        with pytest.raises(TimeoutError):
            await pub.publish("session.booked", "SessionBooked", BOOKED)


class FakeConnection:
    def __init__(self, *, connected: bool, is_closed: bool) -> None:
        self.is_closed = is_closed
        self.connected = asyncio.Event()
        if connected:
            self.connected.set()


@pytest.mark.parametrize(
    ("connection", "expected"),
    [
        (None, False),
        (FakeConnection(connected=True, is_closed=False), True),
        (FakeConnection(connected=False, is_closed=False), False),  # reconnecting
        (FakeConnection(connected=False, is_closed=True), False),
    ],
    ids=["not-started", "open", "reconnecting", "closed"],
)
async def test_rabbitmq_check_follows_the_connection(connection, expected):
    publisher = RabbitMQPublisher("amqp://unused/")
    consumer = Harness().consumer
    publisher._connection = consumer._connection = connection

    assert await check_rabbitmq(publisher)() is expected
    assert await check_rabbitmq(consumer)() is expected


async def test_fake_publisher_records_events():
    fake = FakePublisher()
    await fake.publish("session.booked", "SessionBooked", BOOKED)
    await fake.publish("review.created", "ReviewCreated", {"rating": 4})
    assert [e.event_type for e in fake.events()] == ["SessionBooked", "ReviewCreated"]
    assert fake.events("ReviewCreated")[0].data == {"rating": 4}
    with pytest.raises(ValueError):
        await fake.publish("x.y", "Unknown", {})


# --- consumer -------------------------------------------------------------------------------


class FakeMessage:
    def __init__(self, body: bytes, headers: dict | None = None) -> None:
        self.body = body
        self.headers = headers or {}
        self.message_id = "m-1"
        self.acked = False
        self.nacked: bool | None = None  # requeue flag

    async def ack(self) -> None:
        self.acked = True

    async def nack(self, requeue: bool = True) -> None:
        self.nacked = requeue


class FakeSession:
    def __init__(self, log: list[str]) -> None:
        self.log = log

    async def __aenter__(self) -> "FakeSession":
        return self

    async def __aexit__(self, *exc: object) -> None:
        self.log.append("closed")

    @asynccontextmanager
    async def _transaction(self):
        try:
            yield
        except BaseException:
            self.log.append("rollback")
            raise
        self.log.append("commit")

    def begin(self):
        return self._transaction()


class Harness:
    def __init__(self) -> None:
        self.log: list[str] = []
        self.claimed: set[uuid.UUID] = set()
        self.handled: list[EventEnvelope] = []
        self.consumer = EventConsumer(
            service="notification",
            bindings=["session.*"],
            session_factory=lambda: FakeSession(self.log),  # type: ignore[arg-type,return-value]
            claim=self.claim,
        )

    async def claim(self, _session, event_id: uuid.UUID) -> bool:
        if event_id in self.claimed:
            return False
        self.claimed.add(event_id)
        self.log.append("claim")
        return True


def _message(envelope: EventEnvelope, headers: dict | None = None) -> FakeMessage:
    return FakeMessage(envelope.model_dump_json().encode(), headers)


def test_queue_names():
    harness = Harness()
    assert harness.consumer.queue_name == "notification.events"
    assert harness.consumer.dead_letter_queue_name == "notification.events.dlq"


async def test_consumer_success_acks_after_commit():
    harness = Harness()
    seen_request_ids: list[str | None] = []

    async def handler(envelope, session):
        harness.log.append("handler")
        seen_request_ids.append(get_request_id())
        harness.handled.append(envelope)

    harness.consumer.register("SessionBooked", handler)
    envelope = EventEnvelope.new("SessionBooked", BOOKED)
    message = _message(envelope, {"x-request-id": "rid-9"})
    await harness.consumer.handle_message(message)  # type: ignore[arg-type]

    assert message.acked and message.nacked is None
    assert harness.log == ["claim", "handler", "commit", "closed"]
    assert harness.handled[0].event_id == envelope.event_id
    assert seen_request_ids == ["rid-9"]
    assert get_request_id() is None


async def test_consumer_skips_duplicates():
    harness = Harness()
    calls = 0

    async def handler(envelope, session):
        nonlocal calls
        calls += 1

    harness.consumer.register("SessionBooked", handler)
    envelope = EventEnvelope.new("SessionBooked", BOOKED)
    first, second = _message(envelope), _message(envelope)
    await harness.consumer.handle_message(first)  # type: ignore[arg-type]
    await harness.consumer.handle_message(second)  # type: ignore[arg-type]
    assert calls == 1
    assert first.acked and second.acked


async def test_consumer_handler_error_dead_letters(caplog):
    harness = Harness()

    async def handler(envelope, session):
        raise RuntimeError("smtp down")

    harness.consumer.register("SessionBooked", handler)
    message = _message(EventEnvelope.new("SessionBooked", BOOKED))
    await harness.consumer.handle_message(message)  # type: ignore[arg-type]

    assert not message.acked
    assert message.nacked is False  # nack(requeue=False) -> DLX
    assert "rollback" in harness.log and "commit" not in harness.log
    assert any(r.getMessage() == "event_dead_lettered" for r in caplog.records)


async def test_consumer_malformed_body_dead_letters():
    harness = Harness()
    harness.consumer.register("SessionBooked", lambda e, s: None)  # type: ignore[arg-type,return-value]
    for body in (b"not json", b'{"event_type": "SessionBooked"}'):
        message = FakeMessage(body)
        await harness.consumer.handle_message(message)  # type: ignore[arg-type]
        assert message.nacked is False and not message.acked
    assert harness.log == []


async def test_consumer_unregistered_event_is_acked():
    harness = Harness()
    message = _message(EventEnvelope.new("SessionCancelled", {}))
    await harness.consumer.handle_message(message)  # type: ignore[arg-type]
    assert message.acked
    assert harness.log == []
