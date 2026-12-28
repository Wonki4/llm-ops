"""Personal keys whose TPM and RPM only the gateway counts, with the values that LiteLLM would have."""

from datetime import datetime

from sqlalchemy import BigInteger, DateTime, String, func
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import CustomBase


class CustomPersonalKeyRate(CustomBase):
    __tablename__ = "custom_personal_key_rate"

    key_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    tpm: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    rpm: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
