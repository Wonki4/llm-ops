"""What was spent through the inference gateway, the source of every total a budget is held against.

One row per month, key, owner, model and answering deployment. The rows of a deleted key stay, so
a new key does not bring a budget back. The tokens allow the money to be worked out again after a
wrong price.
"""

from datetime import datetime

from sqlalchemy import BigInteger, DateTime, Index, String, func, text
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import CustomBase


class CustomModelSpend(CustomBase):
    __tablename__ = "custom_model_spend"
    __table_args__ = (
        Index("ix_custom_model_spend_user", "month", "user_id"),
        Index("ix_custom_model_spend_team", "month", "team_id", "user_id", postgresql_where=text("team_id <> ''")),
    )

    month: Mapped[str] = mapped_column(String(7), primary_key=True)  # 2026-12
    key_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(256), primary_key=True)
    team_id: Mapped[str] = mapped_column(String(256), primary_key=True)  # empty for a personal key
    model: Mapped[str] = mapped_column(String(256), primary_key=True)
    deployment_id: Mapped[str] = mapped_column(String(256), primary_key=True)
    nanos: Mapped[int] = mapped_column(BigInteger, nullable=False)  # nano-dollars
    requests: Mapped[int] = mapped_column(BigInteger, nullable=False)
    input_tokens: Mapped[int] = mapped_column(BigInteger, nullable=False)  # without cached ones
    output_tokens: Mapped[int] = mapped_column(BigInteger, nullable=False)
    cache_read_tokens: Mapped[int] = mapped_column(BigInteger, nullable=False)
    cache_write_tokens: Mapped[int] = mapped_column(BigInteger, nullable=False)


class CustomSpendBatch(CustomBase):
    """Numbers of the batches already added. A gateway sends a batch again when it got no answer."""

    __tablename__ = "custom_spend_batch"
    __table_args__ = (Index("ix_custom_spend_batch_received_at", "received_at"),)

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
