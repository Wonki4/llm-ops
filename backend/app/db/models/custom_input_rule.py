"""Which model answers a call to another one, by what its input is. The gateway follows these rules."""

from datetime import datetime

from sqlalchemy import DateTime, String, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import CustomBase


class CustomInputRule(CustomBase):
    """Steps are ``[{"up_to": 24000, "model": "glm"}, {"up_to": None, "model": "glm-long"}]``, the shortest first."""

    __tablename__ = "custom_input_rule"

    model: Mapped[str] = mapped_column(String(256), primary_key=True)  # the one that is called
    text_steps: Mapped[list[dict]] = mapped_column(JSONB, nullable=False)
    # For requests with an image or a file. None: they follow text_steps like all others.
    media_steps: Mapped[list[dict] | None] = mapped_column(JSONB(none_as_null=True), nullable=True)
    updated_by: Mapped[str | None] = mapped_column(String(256), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )
