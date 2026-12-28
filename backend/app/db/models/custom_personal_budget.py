"""More budget for the personal keys of one person: until a period ends, and what people ask for.

``user_id`` is the id in LiteLLM, as in the rules. Team members have ``custom_member_budget_boost`` and
``custom_team_join_requests`` for the same.
"""

import uuid
from datetime import datetime

from sqlalchemy import BigInteger, Boolean, DateTime, Index, String, Text, func, text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import CustomBase

PENDING, APPROVED, REJECTED, CANCELLED, EXPIRED = "pending", "approved", "rejected", "cancelled", "expired"


class CustomPersonalBudgetRaise(CustomBase):
    """An amount that counts instead of a smaller one that applies, in the ``period`` that ends at ``ends_at`` only."""

    __tablename__ = "custom_personal_budget_raise"

    user_id: Mapped[str] = mapped_column(String(256), primary_key=True)
    model: Mapped[str] = mapped_column(String(256), primary_key=True)  # * for all models together
    nanos: Mapped[int] = mapped_column(BigInteger, nullable=False)  # nano-dollars
    period: Mapped[str] = mapped_column(String(8), nullable=False)
    ends_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_by: Mapped[str | None] = mapped_column(String(256), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class CustomPersonalBudgetRequest(CustomBase):
    """What someone asks for, over all models. It waits at most once per person."""

    __tablename__ = "custom_personal_budget_request"
    __table_args__ = (
        Index(
            "uq_custom_personal_budget_request_waiting",
            "user_id",
            unique=True,
            postgresql_where=text(f"status = '{PENDING}'"),
        ),
        Index("ix_custom_personal_budget_request_user", "user_id", "created_at"),
        Index("ix_custom_personal_budget_request_status", "status", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[str] = mapped_column(String(256), nullable=False)
    nanos: Mapped[int] = mapped_column(BigInteger, nullable=False)
    period: Mapped[str] = mapped_column(String(8), nullable=False)  # of the budget at that time: the amount is for it
    once: Mapped[bool] = mapped_column(Boolean, nullable=False)  # for the period it was sent in, or for good
    # The end of that period. Whoever waits longer than that needs no answer: the budget started again.
    ends_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default=PENDING, server_default=PENDING)
    approved_nanos: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    approved_once: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    reviewed_by: Mapped[str | None] = mapped_column(String(256), nullable=True)
    comment: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
