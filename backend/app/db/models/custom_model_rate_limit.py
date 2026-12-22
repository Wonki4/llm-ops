"""Per-model RPM and TPM limits the inference gateway enforces.

A row with an empty subject is the default for its scope. A row that names a
subject is an exception and replaces the default as a whole. The subject columns
are empty strings instead of NULL so that the unique constraint covers defaults.

Scopes: ``user`` is a user's personal keys together, ``team_user`` their keys in
one team, ``key`` a single key, ``team`` all keys of a team.
"""

import uuid
from datetime import datetime

from sqlalchemy import BigInteger, DateTime, String, UniqueConstraint, func
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import CustomBase


class CustomModelRateLimit(CustomBase):
    __tablename__ = "custom_model_rate_limit"
    __table_args__ = (
        UniqueConstraint("model", "scope", "team_id", "user_id", "key_hash", name="uq_custom_model_rate_limit_subject"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    # The model name callers put in a request. "*" is reserved for limits over all models.
    model: Mapped[str] = mapped_column(String(256), nullable=False)
    scope: Mapped[str] = mapped_column(String(16), nullable=False)  # user | team_user | key | team
    team_id: Mapped[str] = mapped_column(String(256), nullable=False, default="", server_default="")
    user_id: Mapped[str] = mapped_column(String(256), nullable=False, default="", server_default="")
    # LiteLLM's token: the SHA-256 of the key. The raw key is never stored.
    key_hash: Mapped[str] = mapped_column(String(64), nullable=False, default="", server_default="")
    rpm: Mapped[int | None] = mapped_column(BigInteger, nullable=True)  # None = unlimited
    tpm: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    updated_by: Mapped[str | None] = mapped_column(String(256), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )
