"""What each deployment costs right now, by the rules LiteLLM bills by.

The gateway multiplies tokens by these prices. The time-of-day rules follow LiteLLM's
``apply_off_peak_pricing``, so that both arrive at the same money.
"""

import math
from datetime import UTC, datetime, time, tzinfo
from typing import Any
from zoneinfo import ZoneInfo

# Input, output, cache read, cache write: the order the gateway expects.
_RATES = (
    "input_cost_per_token",
    "output_cost_per_token",
    "cache_read_input_token_cost",
    "cache_creation_input_token_cost",
)
_WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
_SHORT = {"tues": 2, "thur": 4, "thurs": 4}


def current_prices(deployment: dict, now: datetime) -> list[float]:
    """Dollars per token for input, output, cache read and cache write. No price is 0."""
    params = deployment.get("litellm_params") or {}
    info = deployment.get("model_info") or {}
    off_peak = info.get("off_peak_pricing")
    low = off_peak if isinstance(off_peak, dict) and _is_open(off_peak, now.astimezone(UTC)) else {}
    prices = []
    for rate in _RATES:
        found = (_price(source.get(rate)) for source in (low, params, info))
        prices.append(next((p for p in found if p is not None), 0.0))
    return prices


def has_price(deployment: dict) -> bool:
    """Whether calls to it cost anything, at whatever time of the day."""
    sources = deployment.get("litellm_params") or {}, deployment.get("model_info") or {}
    return any(_price(source.get(rate)) for source in sources for rate in _RATES)


def _price(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float | str):
        return None
    try:
        price = float(value)
    except ValueError:
        return None
    return price if math.isfinite(price) and price >= 0 else None


def _is_open(off_peak: dict, now: datetime) -> bool:
    if _within(off_peak.get("hours_utc"), now):
        return True
    windows = off_peak.get("windows")
    return isinstance(windows, list) and any(
        isinstance(rule, dict)
        and _within(rule.get("hours_utc"), now)
        and _on(rule.get("weekdays"), now.astimezone(_calendar(off_peak.get("weekday_timezone"))))
        for rule in windows
    )


def _within(hours: Any, now: datetime) -> bool:
    """``hours`` is "16:30-00:30" or a list of those. The end is outside, and the same start and end is a whole day."""
    for window in [hours] if isinstance(hours, str) else hours if isinstance(hours, list) else []:
        try:
            start, end = (_clock(text) for text in window.split("-"))
        except (AttributeError, ValueError):
            continue
        if start <= now.time() < end if start < end else now.time() >= start or now.time() < end:
            return True
    return False


def _clock(text: str) -> time:
    return datetime.strptime(text.strip(), "%H:%M").time()


def _on(weekdays: Any, today: datetime) -> bool:
    if weekdays is None:
        return True
    return isinstance(weekdays, list) and today.isoweekday() in {_weekday(day) for day in weekdays}


def _weekday(day: Any) -> int | None:
    if isinstance(day, int) and not isinstance(day, bool):
        return day
    name = day.strip().lower() if isinstance(day, str) else ""
    numbers = (i for i, full in enumerate(_WEEKDAYS, 1) if name in (full, full[:3]))
    return _SHORT.get(name) or next(numbers, None)


def _calendar(name: Any) -> tzinfo:
    try:
        return ZoneInfo(name.strip())
    except (AttributeError, ValueError, OSError, KeyError):  # a name nobody knows is a KeyError
        return UTC
