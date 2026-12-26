"""What a model can take, worked out from its minutes."""

import heapq
import math
import random
from datetime import UTC, datetime, timedelta

import pytest

from app.services.model_load import Gap, Minute, Recorded, by_hour, can_be_judged, is_slow, recorded, what_if

START = datetime(2026, 12, 1, tzinfo=UTC)


def minute(i, requests, known=None, late=0, unanswered=0, size=100):
    known = requests - unanswered if known is None else known
    tokens = requests * size
    return Minute(START + timedelta(minutes=i), requests, tokens, tokens // 2, known, late, unanswered)


def slow_at(rpm, count, size=100):
    return [minute(2000 + i, rpm, late=rpm, size=size) for i in range(count)]


GOOD = [minute(i, i + 1) for i in range(1000)]  # 1 to 1000 RPM, none slow


# ─── One minute ───────────────────────────────────────────────


@pytest.mark.parametrize(
    ("requests", "known", "judged"),
    [(900, 4, False), (900, 5, True), (8, 4, True), (9, 4, False), (1, 0, False), (1, 1, True)],
)
def test_a_minute_is_judged_from_five_calls_or_half_of_them(requests, known, judged):
    assert can_be_judged(minute(0, requests, known=known)) is judged


@pytest.mark.parametrize(
    ("known", "late", "unanswered", "slow"),
    [(2, 2, 0, False), (30, 3, 0, False), (29, 3, 0, True), (0, 0, 3, True), (27, 0, 3, False), (26, 0, 3, True)],
)
def test_a_minute_is_slow_from_three_calls_and_more_than_a_tenth(known, late, unanswered, slow):
    assert is_slow(minute(0, known + unanswered, known=known, late=late, unanswered=unanswered)) is slow


def test_a_minute_that_cannot_be_judged_is_not_slow():
    assert is_slow(minute(0, 900, known=4, late=4)) is False


# ─── The proposal ─────────────────────────────────────────────


def test_the_99th_percent_point_is_proposed():
    assert recorded(GOOD + slow_at(1000, 10)) == Recorded("proposed", 1000, (990, 99_000, 49_500))


def test_nine_busy_slow_minutes_are_too_few():
    assert recorded(GOOD + slow_at(1000, 9)) == Recorded("never_busy", 1000, (991, 99_100, 49_550))


def test_slow_only_far_above_what_was_held():
    assert recorded(GOOD + slow_at(1485, 10)).state == "proposed"
    assert recorded(GOOD + slow_at(1486, 10)) == Recorded(
        "gap", 1000, (990, 99_000, 49_500), Gap("rpm", 990, 1486)
    )


def test_the_gap_names_a_measure_that_is_far_and_the_calls_first():
    assert recorded(GOOD + slow_at(500, 10, size=1000)).gap == Gap("input_tpm", 99_000, 500_000)
    assert recorded(GOOD + slow_at(1980, 10, size=101)).gap == Gap("rpm", 990, 1980)


def test_slow_while_quiet():
    assert recorded(GOOD + slow_at(5, 10)) == Recorded("slow_while_quiet", 1000)
    assert recorded(GOOD + slow_at(5, 9)).state == "never_busy"


def unknown(count):
    return [minute(5000 + i, 5000, known=4, late=4) for i in range(count)]


def test_more_than_half_slow():
    assert recorded(GOOD[:60] + slow_at(100, 61)) == Recorded("mostly_slow", 60)
    assert recorded(GOOD[:60] + slow_at(100, 60)).state != "mostly_slow"


def test_an_hour_that_met_the_target_is_the_least():
    assert recorded(GOOD[:59]) == Recorded("few_records", 59)
    assert recorded(GOOD[:60]).state == "never_busy"
    assert recorded(GOOD[:59] + slow_at(100, 59)) == Recorded("few_records", 59)
    assert recorded(slow_at(100, 59)) == Recorded("few_records", 0)


def test_minutes_that_cannot_be_judged_change_nothing():
    assert recorded(GOOD + slow_at(1000, 10) + unknown(500)) == recorded(GOOD + slow_at(1000, 10))
    assert recorded(unknown(500)) == Recorded("few_records", 0)


def test_a_model_that_can_be_judged_only_when_busy_is_not_called_slow_for_most_of_the_time():
    """With one streamed call in a hundred, only the busiest minutes have the five that it takes."""
    assert recorded(GOOD + slow_at(1000, 1001)).state == "mostly_slow"
    assert recorded(GOOD + slow_at(1000, 1001) + unknown(1)) == Recorded("proposed", 1000, (990, 99_000, 49_500))
    assert recorded(GOOD[:59] + slow_at(1000, 100) + unknown(500)) == Recorded("few_records", 59)


def test_no_minutes():
    assert recorded([]) == Recorded("none", 0)


def test_a_model_that_puts_out_no_tokens():
    without = [m._replace(output_tokens=0) for m in GOOD + slow_at(1000, 10)]
    assert recorded(without) == Recorded("proposed", 1000, (990, 99_000, 0))


# ─── What a value would have done ─────────────────────────────


def test_what_would_have_been_refused():
    busy = [minute(0, 900)]  # 90,000 input tokens
    assert what_if(busy, (600, None, None))[:2] == (900, 300)
    assert what_if(busy, (600, 30_000, None)).refused == 600
    assert what_if(busy, (900, 90_000, 45_000)).refused == 0
    assert what_if(busy, (None, None, None)).refused == 0
    assert what_if([], (1, None, None)) == (0, 0, 0, 0)


def test_slow_minutes_within_three_are_one_spell():
    slow = [minute(i, 10, late=10) for i in (10, 13, 17)]
    assert what_if(slow, (100, None, None))[2:] == (2, 0)


@pytest.mark.parametrize(("at", "over"), [(4, 0), (5, 1), (9, 1), (11, 0)])
def test_a_spell_counts_when_the_value_was_passed_up_to_five_minutes_before(at, over):
    minutes = sorted([minute(at, 200), minute(10, 10, late=10)])
    assert what_if(minutes, (100, None, None))[2:] == (1, over)


def test_a_spell_counts_when_the_value_was_passed_in_the_middle_of_it():
    minutes = [minute(10, 10, late=10), minute(12, 200), minute(13, 10, late=10)]
    assert what_if(minutes, (100, None, None))[2:] == (1, 1)


def test_the_busiest_minute_of_each_hour():
    few_long, many_short = minute(5, 3, size=1000), minute(50, 20)
    next_hour = minute(60, 7, late=7)
    assert by_hour([few_long, many_short, next_hour]) == [
        (START, 20, 3000, 1500, False),
        (START + timedelta(hours=1), 7, 700, 350, True),
    ]


# ─── A server whose capacity is known ─────────────────────────

PLACES = 64  # calls it works on at a time. The others wait in the order they came.


def chat(rnd):
    """Input and output tokens, the seconds until the first token, and those after it."""
    inputs = max(1, int(512 * rnd.lognormvariate(0, 0.5)))
    outputs = max(1, int(256 * rnd.lognormvariate(0, 0.5)))
    return inputs, outputs, inputs * 0.5 / 20_000, outputs * 0.02


def capacity():
    rnd = random.Random(1)
    calls = [chat(rnd) for _ in range(40_000)]
    rpm = PLACES * 60 / (sum(first + rest for _, _, first, rest in calls) / len(calls))
    return rpm, rpm * sum(c[0] for c in calls) / len(calls), rpm * sum(c[1] for c in calls) / len(calls)


def a_day(quiet, noon):
    """The minutes of a day whose load goes from ``quiet`` to ``noon`` times the capacity and back."""
    rnd, rpm = random.Random(7), capacity()[0]
    free = [0.0] * PLACES
    minutes = []
    for i in range(24 * 60):
        load = quiet + (noon - quiet) * max(0, math.sin((i / 60 - 6) / 12 * math.pi))
        requests = inputs = outputs = late = 0
        at = i * 60 + rnd.expovariate(rpm * load / 60)
        while at < (i + 1) * 60:
            asked, answered, first, rest = chat(rnd)
            begin = max(at, heapq.heappop(free))
            heapq.heappush(free, begin + first + rest)
            requests, inputs, outputs = requests + 1, inputs + asked, outputs + answered
            late += begin + first - at > 5
            at += rnd.expovariate(rpm * load / 60)
        if requests:
            minutes.append(Minute(START + timedelta(minutes=i), requests, inputs, outputs, requests, late, 0))
    return minutes


def test_a_server_that_gets_too_much_at_noon():
    found = recorded(a_day(0.2, 1.3))
    assert found.state == "proposed"
    of_the_capacity = [value / holds for value, holds in zip(found.rates, capacity())]
    assert min(of_the_capacity) > 0.9 and max(of_the_capacity) < 1.1


def test_a_server_that_is_never_busy():
    found = recorded(a_day(0.1, 0.5))
    assert found.state == "never_busy"
    assert found.rates[0] < capacity()[0] * 0.75
