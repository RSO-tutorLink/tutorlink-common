"""``processed_events`` table for idempotent consumers (PostgreSQL services).

It lives on its own ``EventsBase.metadata`` so it does not depend on a service's Base.
Add it to Alembic: ``target_metadata = [Base.metadata, EventsBase.metadata]``.
"""

import uuid
from datetime import datetime

from sqlalchemy import DateTime, func
from sqlalchemy.dialects.postgresql import UUID, insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class EventsBase(DeclarativeBase):
    pass


class ProcessedEvent(EventsBase):
    __tablename__ = "processed_events"

    event_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    processed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


async def claim_event(session: AsyncSession, event_id: uuid.UUID) -> bool:
    """Insert ``event_id``; ``True`` if it is new, ``False`` if it was already processed.

    Call inside the same transaction as the handler, so a failed handler rolls it back.
    """
    stmt = (
        insert(ProcessedEvent)
        .values(event_id=event_id)
        .on_conflict_do_nothing(index_elements=[ProcessedEvent.event_id])
        .returning(ProcessedEvent.event_id)
    )
    result = await session.execute(stmt)
    return result.scalar_one_or_none() is not None
