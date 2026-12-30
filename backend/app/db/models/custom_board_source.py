"""What the worker last read for the model board, a row per cluster and one for LiteLLM."""

from datetime import datetime

from sqlalchemy import DateTime, String, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import CustomBase


class CustomBoardSource(CustomBase):
    """Written over each time. A read that fails leaves the data as it was and only notes the error."""

    __tablename__ = "custom_board_source"

    # "litellm", "default" (the cluster of the portal's own kubeconfig) or the id of a registered cluster
    source: Mapped[str] = mapped_column(String(64), primary_key=True)
    tried_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    error: Mapped[str | None] = mapped_column(String(128), nullable=True)
    data: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True), nullable=True)
    # How busy its GPUs are, from its Prometheus. Read after the rest, and it fails apart from the rest.
    usage: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True), nullable=True)
    usage_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    usage_error: Mapped[str | None] = mapped_column(String(128), nullable=True)
