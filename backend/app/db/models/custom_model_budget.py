"""Budgets the inference gateway enforces, apart from LiteLLM's.

Scopes, subjects and exceptions are those of ``CustomModelRateLimit``. Budgets have their own
table because an exception replaces a default as a whole: in one row, an exception made for the
rate would also lift a budget that is set later.
"""

import uuid
from datetime import date, datetime

from sqlalchemy import BigInteger, Boolean, Date, DateTime, String, UniqueConstraint, false, func
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import CustomBase


class CustomModelBudget(CustomBase):
    __tablename__ = "custom_model_budget"
    __table_args__ = (
        UniqueConstraint("model", "scope", "team_id", "user_id", "key_hash", name="uq_custom_model_budget_subject"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    model: Mapped[str] = mapped_column(String(256), nullable=False)  # "*" = all models together
    scope: Mapped[str] = mapped_column(String(16), nullable=False)  # user | team_user | key | team
    team_id: Mapped[str] = mapped_column(String(256), nullable=False, default="", server_default="")
    user_id: Mapped[str] = mapped_column(String(256), nullable=False, default="", server_default="")
    key_hash: Mapped[str] = mapped_column(String(64), nullable=False, default="", server_default="")
    nanos: Mapped[int | None] = mapped_column(BigInteger, nullable=True)  # nano-dollars a period, None = unlimited
    period: Mapped[str] = mapped_column(String(8), nullable=False, default="1mo", server_default="1mo")
    since: Mapped[date | None] = mapped_column(Date, nullable=True)  # the first day, for "10d" and the like
    # Whether the model does not count in the person's total over all models. Only for people and access groups.
    outside_total: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=false())
    updated_by: Mapped[str | None] = mapped_column(String(256), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )
