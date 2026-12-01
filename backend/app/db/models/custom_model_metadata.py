from datetime import datetime

from sqlalchemy import DateTime, String, Text, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import CustomBase


class CustomModelMetadata(CustomBase):
    """What a model metadata Job read, kept so the Job does not run again for the same inputs."""

    __tablename__ = "custom_model_metadata"

    # Digest of everything the read depends on: model, revision, cluster, namespace, storage, image, hub settings.
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    model: Mapped[str] = mapped_column(Text)  # For whoever reads the table; lookups use the key.
    payload: Mapped[dict] = mapped_column(JSONB)  # The reader's result, or its failure.
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
