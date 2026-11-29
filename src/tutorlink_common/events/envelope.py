"""Event envelope and the list of events from the API contract (zasnova-api.md, section 9)."""

import uuid
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel, Field, field_serializer, field_validator

EXCHANGE_NAME = "tutorlink.events"
DEAD_LETTER_EXCHANGE_NAME = "tutorlink.events.dlx"

# event_type -> routing key, exactly as in the contract.
EVENT_ROUTING_KEYS: dict[str, str] = {
    "SessionBooked": "session.booked",
    "SessionConfirmed": "session.confirmed",
    "SessionRejected": "session.rejected",
    "SessionCancelled": "session.cancelled",
    "SessionCompleted": "session.completed",
    "MessageSent": "message.sent",
    "ReviewCreated": "review.created",
}


class EventEnvelope(BaseModel):
    event_id: uuid.UUID
    event_type: str
    occurred_at: datetime
    data: dict[str, Any] = Field(default_factory=dict)

    @classmethod
    def new(cls, event_type: str, data: dict[str, Any]) -> "EventEnvelope":
        return cls(
            event_id=uuid.uuid4(),
            event_type=event_type,
            occurred_at=datetime.now(UTC),
            data=data,
        )

    @field_validator("occurred_at")
    @classmethod
    def _to_utc(cls, value: datetime) -> datetime:
        if value.tzinfo is None:
            return value.replace(tzinfo=UTC)
        return value.astimezone(UTC)

    @field_serializer("occurred_at")
    def _serialize_occurred_at(self, value: datetime) -> str:
        return value.isoformat().replace("+00:00", "Z")


def validate_event(routing_key: str, event_type: str) -> None:
    expected = EVENT_ROUTING_KEYS.get(event_type)
    if expected is None:
        raise ValueError(f"Unknown event type {event_type!r} (not in the API contract)")
    if expected != routing_key:
        raise ValueError(
            f"Routing key {routing_key!r} does not match event {event_type!r} "
            f"(expected {expected!r})"
        )
