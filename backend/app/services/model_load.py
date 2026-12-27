"""What the server of a model can take, worked out from what each replica of it took in each minute.

The largest amount it took while the first token came in time is what we propose. Where the records do not
show it, we say why instead: a number that only looks right would refuse calls the server could have taken.
"""

import math
from bisect import bisect_right
from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime, timedelta
from typing import NamedTuple

# Seconds until the first token a super admin can ask for. The late calls are counted for each of them.
TARGETS = (1, 2, 3, 5, 10, 20, 30, 60)
RATES = ("rpm", "input_tpm", "output_tpm")

_ENOUGH_MINUTES = 60
_ENOUGH_BUSY = 10
_BUSY = 0.9  # of the minutes that were not slow had as much or less
_HELD = 0.99  # the server seldom looks slow in the first minute of too much, so not the very highest
_FAR = 1.5
_SAME_SPELL = timedelta(minutes=3)
_BEFORE_A_SPELL = timedelta(minutes=5)


class Counted(NamedTuple):
    """A minute as the log has it, of all names on the servers together."""

    at: datetime
    requests: int
    input_tokens: int  # with those read from the cache
    output_tokens: int
    known: int
    late: int
    unanswered: int
    cached_tokens: int = 0  # of the calls that were answered
    failed: int = 0
    failed_input_tokens: int = 0


class Shape(NamedTuple):
    """What the calls that were answered looked like."""

    requests: int
    input_tokens: int  # of one call, with those read from the cache: they take up memory too
    output_tokens: int
    cached: float  # of the input, from 0 to 1


class Minute(NamedTuple):
    at: datetime
    requests: int
    input_tokens: int  # that were not read from the cache
    output_tokens: int
    known: int  # calls whose time to the first token is known
    late: int  # of those, later than the target
    unanswered: int  # the server gave no answer
    units: float = 1  # replicas that shared all this, or sets of them

    @property
    def load(self) -> tuple[float, float, float]:
        """What one of them took, in the order of ``RATES``."""
        return self.requests / self.units, self.input_tokens / self.units, self.output_tokens / self.units


class Gap(NamedTuple):
    rate: str
    held: int
    slow_at: int


class Recorded(NamedTuple):
    state: str  # none | few_records | mostly_slow | other_cause | never_busy | gap | proposed
    met: int  # minutes of which it is known that they met the target
    rates: tuple[int, int, int] | None = None  # with other_cause, never_busy, gap and proposed
    gap: Gap | None = None  # with gap


class WhatIf(NamedTuple):
    requests: int
    refused: int
    spells: int  # times the server became slow
    over: int  # of those, while or right after a value was passed
    judged: int  # minutes of which it is known whether the server was slow


class Hour(NamedTuple):
    """The busiest minute of an hour, each measure on its own."""

    at: datetime
    rpm: int
    input_tpm: int
    output_tpm: int
    slow: bool | None  # None when it cannot be told for any minute of it


def _share(cached: int, of: int) -> float:
    return cached / of if of else 0


def minutes_of(
    counted: Sequence[Counted], units: Mapping[datetime, float] | None = None, input_known: bool = True
) -> list[Minute]:
    """Without the tokens read from the cache, and with ``units`` only the minutes that have some.

    The log does not say how much that was of a call that failed. Counted in full, the failures of a busy
    model would make its input look many times larger, so they are taken to be like the calls beside them.
    """
    of = sum(row.input_tokens - row.failed_input_tokens for row in counted)
    usual = _share(sum(row.cached_tokens for row in counted), of)
    minutes = []
    for row in counted:
        if units is not None and not units.get(row.at):
            continue
        answered = row.input_tokens - row.failed_input_tokens
        share = _share(row.cached_tokens, answered) if answered else usual
        fresh = answered - row.cached_tokens + round(row.failed_input_tokens * (1 - share))
        counts = (row.requests, fresh if input_known else 0, row.output_tokens, row.known, row.late, row.unanswered)
        minutes.append(Minute(row.at, *counts, units[row.at] if units is not None else 1))
    return minutes


def shape_of(counted: Sequence[Counted]) -> Shape | None:
    answered = sum(row.requests - row.failed for row in counted)
    if not answered:
        return None
    inputs = sum(row.input_tokens - row.failed_input_tokens for row in counted)
    outputs = sum(row.output_tokens for row in counted)
    share = _share(sum(row.cached_tokens for row in counted), inputs)
    return Shape(answered, round(inputs / answered), round(outputs / answered), share)


def can_be_judged(minute: Minute) -> bool:
    """A few calls do not tell how the other hundreds went."""
    judged = minute.known + minute.unanswered
    return judged >= 5 or 2 * judged >= minute.requests


def is_slow(minute: Minute) -> bool:
    slow = minute.late + minute.unanswered
    return can_be_judged(minute) and slow >= 3 and 10 * slow > minute.known + minute.unanswered


def _whole(value: float) -> int:
    """Cut to a whole number, but not to nothing. Rounded first, as 0.3 / 0.1 is a little less than 3."""
    return max(math.floor(round(value, 6)), 1) if value else 0


def _at_least(least: float, values: Iterable[float]) -> int:
    return sum(value >= least for value in values)


def recorded(minutes: Sequence[Minute]) -> Recorded:
    if not minutes:
        return Recorded("none", 0)
    judged = [m for m in minutes if can_be_judged(m)]
    slow = [m.load for m in judged if is_slow(m)]
    met = len(judged) - len(slow)
    # Of all minutes, as where few calls stream only the busiest ones can be judged.
    if len(judged) >= _ENOUGH_MINUTES and 2 * len(slow) > len(minutes):
        return Recorded("mostly_slow", met)
    if met < _ENOUGH_MINUTES:
        return Recorded("few_records", met)

    held_loads = [m.load for m in judged if not is_slow(m)]
    held = [sorted(measure) for measure in zip(*held_loads)]
    rates = tuple(measure[math.ceil(_HELD * met) - 1] for measure in held)

    def whole(measures):
        return tuple(map(_whole, measures))

    def busiest(load):
        """How many of the minutes that were not slow had as much or less, in the measure where most had.

        A measure that is always 0 says nothing: every minute has as much of it as the busiest one.
        """
        return max(bisect_right(measure, got) for measure, got, rate in zip(held, load, rates) if rate)

    def times(load):
        """How many times the proposal the server got."""
        return [got / rate if rate else 0 for got, rate in zip(load, rates)]

    def most(load):
        return max(times(load))

    busy = sorted((load for load in slow if busiest(load) >= _BUSY * met), key=most)
    usual = busy[len(busy) // 2] if len(busy) >= _ENOUGH_BUSY else None
    # A server that breaks down at noon was busy too. The load is the cause only where the server seldom held it.
    if usual is None or _at_least(most(usual), map(most, slow)) < _at_least(most(usual), map(most, held_loads)):
        state = "other_cause" if len(slow) >= _ENOUGH_BUSY else "never_busy"
        return Recorded(state, met, whole(measure[-_ENOUGH_BUSY] for measure in held))

    far = [Gap(rate, *whole(of)) for rate, *of, n in zip(RATES, rates, usual, times(usual)) if n > _FAR]
    if far:
        return Recorded("gap", met, whole(rates), far[0])
    return Recorded("proposed", met, whole(rates))


def what_if(minutes: Sequence[Minute], limits: tuple[int | None, int | None, int | None]) -> WhatIf:
    """What values would have refused, had they been there. A refusal changes what comes after, so about."""
    refused, passed_at, spells = 0.0, [], []
    for minute in minutes:
        share = max((1 - limit / got for limit, got in zip(limits, minute.load) if limit and got > limit), default=0)
        if share:
            refused += minute.requests * share
            passed_at.append(minute.at)
        if is_slow(minute):
            if spells and minute.at - spells[-1][1] <= _SAME_SPELL:
                spells[-1][1] = minute.at
            else:
                spells.append([minute.at, minute.at])
    over = sum(
        bisect_right(passed_at, end) > bisect_right(passed_at, begin - _BEFORE_A_SPELL - timedelta.resolution)
        for begin, end in spells
    )
    return WhatIf(sum(m.requests for m in minutes), round(refused), len(spells), over, sum(map(can_be_judged, minutes)))


def by_hour(minutes: Sequence[Minute]) -> list[Hour]:
    hours: dict[datetime, list] = {}
    for minute in minutes:
        most = hours.setdefault(minute.at.replace(minute=0), [0, 0, 0, None])
        most[:3] = map(max, most, minute.load)
        if can_be_judged(minute):
            most[3] = most[3] or is_slow(minute)
    return [Hour(at, *map(_whole, most[:3]), most[3]) for at, most in hours.items()]
