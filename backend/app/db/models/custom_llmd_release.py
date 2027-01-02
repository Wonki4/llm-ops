"""A registered llm-d release: chart source, feature set name and the images it ships.

A release is a fixed bundle, so deployments made from it get the same chart and images.
Image repositories hold the full address including the registry; the EPP image keeps the
registry apart because the chart takes the three parts separately.
"""

import uuid
from datetime import datetime

from sqlalchemy import Boolean, DateTime, Index, String, Text, func, text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import CustomBase


class CustomLlmdRelease(CustomBase):
    __tablename__ = "custom_llmd_release"
    __table_args__ = (
        Index("uq_llmd_release_default", "is_default", unique=True, postgresql_where=text("is_default")),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(128), nullable=False, unique=True)
    chart_repo: Mapped[str] = mapped_column(String(512), nullable=False)
    chart_name: Mapped[str] = mapped_column(String(256), nullable=False)
    chart_version: Mapped[str] = mapped_column(String(128), nullable=False)
    # Name of a feature set defined in code (app.services.llmd_features).
    feature_set: Mapped[str] = mapped_column(String(64), nullable=False)
    epp_registry: Mapped[str] = mapped_column(String(256), nullable=False)
    epp_repository: Mapped[str] = mapped_column(String(256), nullable=False)
    epp_tag: Mapped[str] = mapped_column(String(128), nullable=False)
    # NULL when the feature set does not use an Envoy proxy.
    envoy_repository: Mapped[str | None] = mapped_column(String(512), nullable=True)
    envoy_tag: Mapped[str | None] = mapped_column(String(128), nullable=True)
    sidecar_repository: Mapped[str] = mapped_column(String(512), nullable=False)
    sidecar_tag: Mapped[str] = mapped_column(String(128), nullable=False)
    sidecar_args: Mapped[list] = mapped_column(JSONB, nullable=False, default=list, server_default="[]")
    # Images beyond the three above, by the slot the feature set declares:
    # {slot: {"registry": ..., "repository": ..., "tag": ...}}. A feature that needs one names the slot.
    extra_images: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict, server_default="{}")
    is_default: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="false")
    archived: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="false")
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_by: Mapped[str | None] = mapped_column(String(128), nullable=True)
    updated_by: Mapped[str | None] = mapped_column(String(128), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )
