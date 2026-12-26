"""What each model got per minute, and what a super admin says it can take.

Nothing here refuses a call. The gateway does not read these tables.
"""

from datetime import datetime

from sqlalchemy import BigInteger, DateTime, Index, Integer, String, func
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import CustomBase


class CustomModelMinute(CustomBase):
    """LiteLLM's request log added up by the minute a call started. Kept for 30 days."""

    __tablename__ = "custom_model_minute"
    __table_args__ = (Index("ix_custom_model_minute_minute", "minute"),)

    model: Mapped[str] = mapped_column(String(256), primary_key=True)  # the name callers use
    minute: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True)
    requests: Mapped[int] = mapped_column(BigInteger, nullable=False)
    input_tokens: Mapped[int] = mapped_column(BigInteger, nullable=False)  # with those read from the cache
    # What the server says it read from its cache, of the calls it answered.
    cached_tokens: Mapped[int] = mapped_column(BigInteger, nullable=False)
    output_tokens: Mapped[int] = mapped_column(BigInteger, nullable=False)
    known: Mapped[int] = mapped_column(Integer, nullable=False)  # calls whose time to the first token is known
    unanswered: Mapped[int] = mapped_column(Integer, nullable=False)  # the server gave no answer
    failed: Mapped[int] = mapped_column(Integer, nullable=False)  # unanswered, or it broke while it answered
    failed_input_tokens: Mapped[int] = mapped_column(BigInteger, nullable=False)
    # Of the known ones, those later than each of model_load.TARGETS.
    late: Mapped[list[int]] = mapped_column(ARRAY(Integer), nullable=False)


class CustomModelCapacity(CustomBase):
    """One row per name. Names on the same servers are saved together, with the same values."""

    __tablename__ = "custom_model_capacity"

    model: Mapped[str] = mapped_column(String(256), primary_key=True)
    rpm: Mapped[int | None] = mapped_column(BigInteger, nullable=True)  # None = unlimited
    input_tpm: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    output_tpm: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    first_token: Mapped[int] = mapped_column(Integer, nullable=False)  # the target in seconds it was found with
    updated_by: Mapped[str | None] = mapped_column(String(256), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )
