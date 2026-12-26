"""What each model got per minute, on how many replicas, and what a super admin says it can take.

Nothing here refuses a call. The gateway does not read these tables.
"""

import uuid
from datetime import datetime

from sqlalchemy import BigInteger, DateTime, ForeignKey, Index, Integer, String, func
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, UUID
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


class CustomDeploymentReplicas(CustomBase):
    """From ``started_at`` to ``seen_at`` a deployment had this many replicas ready. Kept for 31 days."""

    __tablename__ = "custom_deployment_replicas"

    deployment_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("custom_model_deployment.id", ondelete="CASCADE"), primary_key=True
    )
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True)
    seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    # Per pool: {"aggregated": 5} or {"prefill": 6, "decode": 4}.
    ready: Mapped[dict] = mapped_column(JSONB, nullable=False)


class CustomModelCapacity(CustomBase):
    """One row per name. Names on the same servers are saved together, with the same values.

    The values are for ``basis``: {"aggregated": 1} is one replica, {"prefill": 3, "decode": 2} a set of both
    pools, and None the whole model, where there is no single deployment behind it.
    """

    __tablename__ = "custom_model_capacity"

    model: Mapped[str] = mapped_column(String(256), primary_key=True)
    rpm: Mapped[int | None] = mapped_column(BigInteger, nullable=True)  # None = unlimited
    input_tpm: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    output_tpm: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    first_token: Mapped[int] = mapped_column(Integer, nullable=False)  # the target in seconds it was found with
    basis: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True), nullable=True)
    # Where the values were found. That deployment may be gone, so nothing holds on to it.
    deployment_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    updated_by: Mapped[str | None] = mapped_column(String(256), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )
