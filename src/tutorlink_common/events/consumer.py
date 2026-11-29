"""Idempotent event consumer with a dead-letter queue.

Topology per service::

    tutorlink.events (topic) --bindings--> <service>.events --(nack)--> tutorlink.events.dlx
                                                                        --> <service>.events.dlq
"""

import logging
import uuid
from collections.abc import Awaitable, Callable, Iterable
from typing import Any

import aio_pika
from aio_pika.abc import AbstractIncomingMessage, AbstractQueue, AbstractRobustConnection
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tutorlink_common.events.envelope import (
    DEAD_LETTER_EXCHANGE_NAME,
    EXCHANGE_NAME,
    EventEnvelope,
)
from tutorlink_common.events.models import claim_event
from tutorlink_common.events.publisher import REQUEST_ID_HEADER
from tutorlink_common.logging import request_id_var

logger = logging.getLogger("tutorlink_common.events.consumer")

EventHandler = Callable[[EventEnvelope, AsyncSession], Awaitable[None]]
ClaimFn = Callable[[AsyncSession, uuid.UUID], Awaitable[bool]]


class EventConsumer:
    def __init__(
        self,
        service: str,
        bindings: Iterable[str],
        session_factory: async_sessionmaker[AsyncSession],
        *,
        prefetch_count: int = 10,
        claim: ClaimFn = claim_event,
    ) -> None:
        self.service = service
        self.bindings = list(bindings)
        self.session_factory = session_factory
        self.prefetch_count = prefetch_count
        self._claim = claim
        self._handlers: dict[str, EventHandler] = {}
        self._connection: AbstractRobustConnection | None = None
        self._queue: AbstractQueue | None = None
        self._consumer_tag: str | None = None

    @property
    def queue_name(self) -> str:
        return f"{self.service}.events"

    @property
    def dead_letter_queue_name(self) -> str:
        return f"{self.service}.events.dlq"

    @property
    def is_connected(self) -> bool:
        return self._connection is not None and not self._connection.is_closed

    def register(self, event_type: str, handler: EventHandler) -> None:
        self._handlers[event_type] = handler

    async def start(self, url: str) -> None:
        self._connection = await aio_pika.connect_robust(url)
        channel = await self._connection.channel()
        await channel.set_qos(prefetch_count=self.prefetch_count)

        exchange = await channel.declare_exchange(
            EXCHANGE_NAME, aio_pika.ExchangeType.TOPIC, durable=True
        )
        dlx = await channel.declare_exchange(
            DEAD_LETTER_EXCHANGE_NAME, aio_pika.ExchangeType.DIRECT, durable=True
        )
        dlq = await channel.declare_queue(self.dead_letter_queue_name, durable=True)
        await dlq.bind(dlx, routing_key=self.queue_name)

        self._queue = await channel.declare_queue(
            self.queue_name,
            durable=True,
            arguments={
                "x-dead-letter-exchange": DEAD_LETTER_EXCHANGE_NAME,
                "x-dead-letter-routing-key": self.queue_name,
            },
        )
        for routing_key in self.bindings:
            await self._queue.bind(exchange, routing_key=routing_key)
        self._consumer_tag = await self._queue.consume(self.handle_message, no_ack=False)
        logger.info("consumer_started", extra={"queue": self.queue_name, "bindings": self.bindings})

    async def stop(self) -> None:
        if self._queue is not None and self._consumer_tag is not None:
            await self._queue.cancel(self._consumer_tag)
        if self._connection is not None:
            await self._connection.close()
        self._connection = None
        self._queue = None
        self._consumer_tag = None

    async def handle_message(self, message: AbstractIncomingMessage) -> None:
        headers: dict[str, Any] = dict(message.headers or {})
        request_id = headers.get(REQUEST_ID_HEADER)
        token = request_id_var.set(str(request_id) if request_id else None)
        try:
            await self._process(message)
        finally:
            request_id_var.reset(token)

    async def _process(self, message: AbstractIncomingMessage) -> None:
        try:
            envelope = EventEnvelope.model_validate_json(message.body)
        except ValidationError as exc:
            await self._dead_letter(message, None, exc)
            return

        log_extra = {"event_id": str(envelope.event_id), "event_type": envelope.event_type}
        handler = self._handlers.get(envelope.event_type)
        if handler is None:
            logger.warning("event_ignored_no_handler", extra=log_extra)
            await message.ack()
            return

        try:
            async with self.session_factory() as session, session.begin():
                if not await self._claim(session, envelope.event_id):
                    logger.info("event_duplicate_skipped", extra=log_extra)
                    processed = False
                else:
                    await handler(envelope, session)
                    processed = True
        except Exception as exc:  # noqa: BLE001 - any handler failure goes to the DLQ
            await self._dead_letter(message, envelope, exc)
            return

        # Ack only after the transaction (claim + handler) has been committed.
        await message.ack()
        if processed:
            logger.info("event_processed", extra=log_extra)

    async def _dead_letter(
        self,
        message: AbstractIncomingMessage,
        envelope: EventEnvelope | None,
        exc: Exception,
    ) -> None:
        logger.error(
            "event_dead_lettered",
            exc_info=exc,
            extra={
                "event_id": str(envelope.event_id) if envelope else message.message_id,
                "event_type": envelope.event_type if envelope else None,
                "queue": self.queue_name,
            },
        )
        await message.nack(requeue=False)
