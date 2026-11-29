"""Publishing events to the ``tutorlink.events`` topic exchange.

Publish only **after** the database transaction has been committed.
"""

import logging
from typing import Any, Protocol

import aio_pika
from aio_pika.abc import AbstractExchange, AbstractRobustConnection

from tutorlink_common.events.envelope import EXCHANGE_NAME, EventEnvelope, validate_event
from tutorlink_common.logging import get_request_id

logger = logging.getLogger("tutorlink_common.events.publisher")

REQUEST_ID_HEADER = "x-request-id"


class EventPublisher(Protocol):
    async def publish(
        self, routing_key: str, event_type: str, data: dict[str, Any]
    ) -> EventEnvelope: ...


def build_message(envelope: EventEnvelope) -> aio_pika.Message:
    headers: dict[str, Any] = {}
    request_id = get_request_id()
    if request_id:
        headers[REQUEST_ID_HEADER] = request_id
    return aio_pika.Message(
        body=envelope.model_dump_json().encode(),
        content_type="application/json",
        delivery_mode=aio_pika.DeliveryMode.PERSISTENT,
        message_id=str(envelope.event_id),
        type=envelope.event_type,
        headers=headers,
    )


class RabbitMQPublisher:
    def __init__(self, url: str, exchange_name: str = EXCHANGE_NAME) -> None:
        self.url = url
        self.exchange_name = exchange_name
        self._connection: AbstractRobustConnection | None = None
        self._exchange: AbstractExchange | None = None

    async def connect(self) -> None:
        self._connection = await aio_pika.connect_robust(self.url)
        channel = await self._connection.channel(publisher_confirms=True)
        self._exchange = await channel.declare_exchange(
            self.exchange_name, aio_pika.ExchangeType.TOPIC, durable=True
        )

    async def close(self) -> None:
        if self._connection is not None:
            await self._connection.close()
        self._connection = None
        self._exchange = None

    @property
    def is_connected(self) -> bool:
        return self._connection is not None and not self._connection.is_closed

    async def publish(
        self, routing_key: str, event_type: str, data: dict[str, Any]
    ) -> EventEnvelope:
        validate_event(routing_key, event_type)
        if self._exchange is None:
            raise RuntimeError("RabbitMQPublisher.connect() was not called")
        envelope = EventEnvelope.new(event_type, data)
        await self._exchange.publish(build_message(envelope), routing_key=routing_key)
        logger.info(
            "event_published",
            extra={
                "event_id": str(envelope.event_id),
                "event_type": event_type,
                "routing_key": routing_key,
            },
        )
        return envelope
