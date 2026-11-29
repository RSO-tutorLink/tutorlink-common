import asyncio
import json
import uuid

import aio_pika

from tutorlink_common import check_rabbitmq
from tutorlink_common.events import EventConsumer, RabbitMQPublisher


async def test_publish_and_consume_round_trip(rabbitmq_url, session_factory):
    service = f"svc-{uuid.uuid4().hex[:8]}"
    received = []
    arrived = asyncio.Event()

    async def handler(envelope, session):
        received.append(envelope)
        arrived.set()

    consumer = EventConsumer(service, ["session.*"], session_factory)
    consumer.register("SessionBooked", handler)
    publisher = RabbitMQPublisher(rabbitmq_url)
    await consumer.start(rabbitmq_url)
    await publisher.connect()
    try:
        assert await check_rabbitmq(publisher, consumer)() is True
        # Not bound by this consumer: must never arrive.
        await publisher.publish("review.created", "ReviewCreated", {"rating": 5})
        sent = await publisher.publish("session.booked", "SessionBooked", {"subject": "fizika"})
        async with asyncio.timeout(10):
            await arrived.wait()
        await asyncio.sleep(0.3)
    finally:
        await publisher.close()
        await consumer.stop()

    assert [e.event_id for e in received] == [sent.event_id]
    assert received[0].data == {"subject": "fizika"}
    assert not publisher.is_connected and not consumer.is_connected


async def test_failed_handler_goes_to_dead_letter_queue(rabbitmq_url, session_factory):
    service = f"svc-{uuid.uuid4().hex[:8]}"
    attempts = 0
    failed = asyncio.Event()

    async def failing(envelope, session):
        nonlocal attempts
        attempts += 1
        failed.set()
        raise RuntimeError("boom")

    consumer = EventConsumer(service, ["session.completed"], session_factory)
    consumer.register("SessionCompleted", failing)
    publisher = RabbitMQPublisher(rabbitmq_url)
    await consumer.start(rabbitmq_url)
    await publisher.connect()
    try:
        sent = await publisher.publish("session.completed", "SessionCompleted", {"x": 1})
        async with asyncio.timeout(10):
            await failed.wait()
        await asyncio.sleep(0.3)  # let the nack reach the broker
    finally:
        await publisher.close()
        await consumer.stop()

    connection = await aio_pika.connect(rabbitmq_url)
    try:
        channel = await connection.channel()
        dlq = await channel.declare_queue(f"{service}.events.dlq", durable=True, passive=True)
        dead_lettered = asyncio.Event()
        bodies: list[aio_pika.abc.AbstractIncomingMessage] = []

        async def collect(message):
            bodies.append(message)
            dead_lettered.set()

        await dlq.consume(collect, no_ack=True)
        async with asyncio.timeout(10):
            await dead_lettered.wait()
        message = bodies[0]
        assert json.loads(message.body)["event_id"] == str(sent.event_id)
        assert message.message_id == str(sent.event_id)
    finally:
        await connection.close()
    assert attempts == 1  # not requeued
