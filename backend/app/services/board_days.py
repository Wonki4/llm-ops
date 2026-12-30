"""The highest values of the last days per workload, and which GPUs were hardly used in all of them.

A cluster has a row for each day. A row holds the highs of its day, and for how long there was something to tell: what
nobody saw is not idle. Time is counted, not readings, because these come early or late.
"""

from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

DAYS = 7  # before today
_READ = 0.9  # of a day: with less nobody knows what the rest was like
_LONGEST = 120  # seconds that one reading stands for
_IDLE_UTIL, _IDLE_RPM = 0.05, 10
_NUMBERS = ("kv", "running", "waiting", "rpm")
# Others have a new name each time, and many of them may come and go in a day.
_COME_BACK = ("Deployment", "StatefulSet", "DaemonSet", "LeaderWorkerSet")


def start_of(day: date, zone: ZoneInfo) -> datetime:
    return datetime(day.year, day.month, day.day, tzinfo=zone).astimezone(UTC)


def _higher(a: float | None, b: float | None) -> float | None:
    return b if a is None else a if b is None else max(a, b)


def _nothing() -> dict:
    return {"high": dict.fromkeys(_NUMBERS), "util": {}, "asked": False}


def _raise(of: dict, high: dict, util: dict, asked: bool) -> None:
    """``util``: by type of GPU the average of all and the busiest one."""
    for kind in _NUMBERS:
        of["high"][kind] = _higher(of["high"][kind], high[kind])
    for pool, values in util.items():
        of["util"][pool] = [max(pair) for pair in zip(values, of["util"].get(pool, values), strict=True)]
    of["asked"] = of["asked"] or asked


def _held(seconds: dict[str, float], length: float) -> int:
    """How many GPUs a workload had for nearly all of the time."""
    had = 0.0
    for gpus, of in sorted(((int(n), s) for n, s in seconds.items()), reverse=True):
        had += of
        if had >= _READ * length:
            return gpus
    return 0


def merge_past(rows: dict[date, dict], today: date, zone: ZoneInfo) -> dict:
    """The days before today as one. They do not change any more, so this is worked out once a day."""
    past = {"days": 0, "workloads": {}}
    last = rows[max(rows)]["workloads"] if rows else {}
    for back in range(1, DAYS + 1):
        day = today - timedelta(days=back)
        if not (row := rows.get(day)):
            continue
        past["days"] += 1
        length = (start_of(day + timedelta(days=1), zone) - start_of(day, zone)).total_seconds()
        for key, of in row["workloads"].items():
            if key not in last and key.split("/")[1] not in _COME_BACK:
                continue
            all_ = past["workloads"].setdefault(key, _nothing() | {"util_days": 0, "engine_days": 0, "held": None})
            _raise(all_, of["high"], of["util"], of["asked"])
            all_["util_days"] += of["util_read"] >= _READ * length
            all_["engine_days"] += of["engine_read"] >= _READ * length
            held = {pool: _held(seconds, length) for pool, seconds in of["gpus"].items()}
            before = held if all_["held"] is None else all_["held"]
            all_["held"] = {pool: min(n, before.get(pool, 0)) for pool, n in held.items()}
    return past


def add_reading(
    row: dict | None, past: dict | None, now: dict[str, dict], held: dict[str, dict[str, int]], at: datetime,
    zone: ZoneInfo,
) -> dict:
    """The row of today with one more reading. ``past`` is needed for the first one of a day.

    ``now`` is what ``read_usage`` tells, and ``held`` the GPUs of all workloads that are there.
    """
    row = row or {"at": None, "past": past, "workloads": {}}
    since = datetime.fromisoformat(row["at"]) if row["at"] else start_of(at.astimezone(zone).date(), zone)
    seconds = round(min(max((at - since).total_seconds(), 0), _LONGEST), 1)
    workloads = dict(row["workloads"])  # also those that are not there now: they may have been busy before
    for key, gpus in held.items():
        of = workloads.setdefault(key, _nothing() | {"util_read": 0, "engine_read": 0, "gpus": {}})
        for pool, n in gpus.items():
            by_number = of["gpus"].setdefault(pool, {})
            by_number[str(n)] = round(by_number.get(str(n), 0) + seconds, 1)
        if not (values := now.get(key)):
            continue
        util = {pool: [mean, values["busiest"][pool]] for pool, (mean, _) in values["util"].items()}
        _raise(of, values, util, values["asked"])
        for kind in ("util_read", "engine_read"):
            of[kind] = round(of[kind] + values[kind] * seconds, 1)
    return {"at": at.isoformat(), "past": row["past"], "workloads": workloads}


def _idle(
    today: dict, past: dict | None, length: float, held: dict[str, int], engine: bool,
) -> dict[str, int] | None:
    """The GPUs that were held for all of the days and did hardly anything, as far as that is certain."""
    if past is None:
        return None
    all_ = _nothing()
    for of in (past, today):
        _raise(all_, of["high"], of["util"], of["asked"])
    busiest = max((gpu for _, gpu in all_["util"].values()), default=None)
    rpm = all_["high"]["rpm"]

    def told(kind: str) -> bool:
        return past[f"{kind}_days"] == DAYS and today[f"{kind}_read"] >= _READ * length

    if busiest is not None and busiest >= _IDLE_UTIL:
        return None
    # Requests that come while the GPUs seem to do nothing: then it is the measuring that does not work.
    quiet = not engine or told("engine") and rpm is not None and rpm < _IDLE_RPM
    by_gpus = busiest is not None and told("util") and quiet
    if not by_gpus and not (told("engine") and not all_["asked"]):
        return None
    found = {
        pool: n for pool, now in held.items()
        if (n := min(now, past["held"].get(pool, 0), _held(today["gpus"].get(pool, {}), length)))
    }
    return found or None


def usage_of(
    row: dict, now: dict[str, dict], held: dict[str, dict[str, int]], at: datetime, zone: ZoneInfo,
) -> dict:
    """What the board shows: per workload the values of now, the highs of all days, and the idle GPUs."""
    length = (at - start_of(at.astimezone(zone).date(), zone)).total_seconds()
    found = {}
    for key, gpus in held.items():
        today, past = row["workloads"][key], row["past"]["workloads"].get(key)
        all_ = _nothing()
        for of in filter(None, (past, today)):
            _raise(all_, of["high"], of["util"], of["asked"])
        values = now.get(key)
        found[key] = {
            "now": values and {k: values[k] for k in ("util", *_NUMBERS, "stuck")},
            "high": {"util": {pool: mean for pool, (mean, _) in all_["util"].items()}} | all_["high"],
            "idle": values and _idle(today, past, length, gpus, values["engine"]),
        }
    return {"days": min(DAYS, row["past"]["days"] + 1), "workloads": found}
