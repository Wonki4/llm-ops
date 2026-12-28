"""When a budget starts again.

A period is written as LiteLLM writes it: ``1mo``, ``7d``, ``1d``, ``10d``, ``6h``. The time from one
start to the next is a window. LiteLLM 1.102.0 starts months on the first, ``7d`` on Mondays, hours
at midnight and other numbers of days on the day they were set, and so do the windows here. What it
counts unevenly (5h), wrongly (36h) or not at all (2mo) cannot be chosen.
"""

import re
from datetime import UTC, date, datetime, timedelta
from typing import Any, NamedTuple

from app.jobs.apply_cost_schedule import schedule_tz

MONTH, WEEK, DAY = "1mo", "7d", "1d"
HOURS = (1, 2, 3, 4, 6, 8, 12)
MOST_DAYS = 90
_AS_MONTH = 30  # LiteLLM starts 30d on the first of the month

_WORDS = {"monthly": MONTH, "weekly": WEEK, "daily": DAY, "hourly": "1h", "24h": DAY, f"{_AS_MONTH}d": MONTH}
_START = "%Y-%m-%dT%H"


class Window(NamedTuple):
    period: str
    start: datetime
    end: datetime

    @property
    def id(self) -> str:
        return f"{self.period}@{self.start:{_START}}"

    @property
    def month(self) -> str:
        """The month it starts in, as the monthly ledger names it."""
        return f"{self.start:%Y-%m}"

    @property
    def has_hours(self) -> bool:
        return self.period.endswith("h")

    def starts(self) -> list[datetime]:
        """When its days start, or its hours if it has hours."""
        if self.has_hours:
            return [self.start.replace(hour=self.start.hour + i) for i in range(_number(self.period))]
        return [self.start + timedelta(days=i) for i in range((self.end.date() - self.start.date()).days)]

    def shown(self) -> dict[str, str]:
        """For the screens: a day where it starts at midnight, a moment otherwise."""

        def text(moment: datetime) -> str:
            return moment.isoformat() if self.has_hours else moment.date().isoformat()

        return {"period": self.period, "start": text(self.start), "end": text(self.end)}


def _number(period: str) -> int:
    return int(re.match(r"\d+", period).group())


def hours_in(period: str) -> int:
    """How long it is, with a month as LiteLLM counts it: 30 days."""
    if period == MONTH:
        return _AS_MONTH * 24
    return _number(period) * (1 if period.endswith("h") else 24)


def is_period(value: Any) -> bool:
    if value == MONTH:
        return True
    if not isinstance(value, str) or not re.fullmatch(r"[1-9]\d?[hd]", value):
        return False
    number = _number(value)
    return number in HOURS if value.endswith("h") else number <= MOST_DAYS and number != _AS_MONTH


def counts_days(period: str | None) -> bool:
    """Whether it runs from the day it was set, and not from a fixed day."""
    return period is not None and period.endswith("d") and period not in (DAY, WEEK)


def known_period(duration: str | None) -> str | None:
    """The period LiteLLM means by a duration. None when there is none, or it cannot be chosen here."""
    if not duration:
        return None
    name = duration.strip().lower()
    if weeks := re.fullmatch(r"(\d{1,2})w", name):
        name = f"{int(weeks[1]) * 7}d"
    name = _WORDS.get(name, name)
    return name if is_period(name) else None


def today(now: datetime | None = None) -> date:
    return (now or datetime.now(UTC)).astimezone(schedule_tz()).date()


def _end(period: str, start: datetime) -> datetime:
    if period == MONTH:
        return (start + timedelta(days=32)).replace(day=1)
    if period.endswith("d"):
        return start + timedelta(days=_number(period))
    midnight = start.replace(hour=0)
    hour = start.hour + _number(period)
    return start.replace(hour=hour) if hour < 24 else midnight + timedelta(days=1)


def window(period: str, since: date | None, now: datetime) -> Window:
    """The window ``now`` is in. ``since`` is the day a number of days is counted from."""
    here = now.astimezone(schedule_tz())
    start = here.replace(hour=0, minute=0, second=0, microsecond=0, fold=0)
    if period == MONTH:
        start = start.replace(day=1)
    elif period == WEEK:
        start -= timedelta(days=start.weekday())
    elif period.endswith("h"):
        start = start.replace(hour=here.hour - here.hour % _number(period))
    elif counts_days(period):
        first = since or here.date()
        gone = max(0, (here.date() - first).days) // _number(period) * _number(period)
        day = first + timedelta(days=gone)
        start = start.replace(year=day.year, month=day.month, day=day.day)
    return Window(period, start, _end(period, start))


def window_until(period: str, end: datetime, now: datetime) -> Window:
    """The window ``now`` is in, of a period that was known to be over at ``end``."""
    return window(period, today(end) - timedelta(days=_number(period)) if counts_days(period) else None, now)


def cycle(period: str, since: date | None) -> str:
    """The same for all budgets that start at the same moments."""
    return f"{period}@{since}" if counts_days(period) else period


def windows(period: str, since: date | None, now: datetime, count: int = 3) -> list[Window]:
    """The window ``now`` is in and the next ones."""
    found = [window(period, since, now)]
    while len(found) < count:
        start = found[-1].end
        found.append(Window(period, start, _end(period, start)))
    return found


def parse(window_id: str) -> Window:
    period, _, start = window_id.partition("@")
    try:
        begins = datetime.strptime(start, _START).replace(tzinfo=schedule_tz())
    except ValueError:
        begins = None
    if begins is None or not is_period(period):
        raise ValueError(f"not a window: {window_id!r}")
    return Window(period, begins, _end(period, begins))
