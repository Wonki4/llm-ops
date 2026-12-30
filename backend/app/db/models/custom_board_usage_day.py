"""How busy the workloads of a cluster were on one day, for the model board."""

from datetime import date

from sqlalchemy import Date, String
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import CustomBase


class CustomBoardUsageDay(CustomBase):
    """The row of today is written over once a minute. Those of the seven days before stay as they are, then they go."""

    __tablename__ = "custom_board_usage_day"

    source: Mapped[str] = mapped_column(String(64), primary_key=True)  # as in custom_board_source
    day: Mapped[date] = mapped_column(Date, primary_key=True)  # in the time zone of the portal
    data: Mapped[dict] = mapped_column(JSONB, nullable=False)
