"""Compare what the gateway and LiteLLM each counted between two moments. Reads only.

    python -m app.jobs.compare_spend start > start.json
    python -m app.jobs.compare_spend end < start.json

Run them a day or so apart, at a quiet hour: the gateway's ledger is up to a minute behind, so calls
around the two moments can be missing on one side.
"""

import asyncio
import json
import sys
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import NamedTuple

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.custom_model_spend import CustomModelSpend as Spend
from app.db.session import async_session_factory, litellm_session_factory
from app.services.budget_periods import MONTH, window
from app.services.model_budgets import DOLLAR

# Nano-dollars per key hash and answering deployment.
Amounts = dict[tuple[str, str], int]

_IGNORED = DOLLAR // 100, 0.01  # a cent, one percent
_LONGEST_CALL = timedelta(hours=1)
_PRINTED = 100


class Difference(NamedTuple):
    key_hash: str
    deployment_id: str
    gateway: int
    litellm: int


def differences(before: Amounts, after: Amounts, litellm: Amounts) -> list[Difference]:
    """What does not match, the largest difference first."""
    found = []
    for who in after.keys() | litellm.keys():
        one = Difference(*who, after.get(who, 0) - before.get(who, 0), litellm.get(who, 0))
        cent, part = _IGNORED
        if abs(one.gateway - one.litellm) > max(cent, part * max(one.gateway, one.litellm)):
            found.append(one)
    return sorted(found, key=lambda x: (-abs(x.gateway - x.litellm), x))


async def ledger_since(db: AsyncSession, month: str) -> Amounts:
    rows = await db.execute(
        select(Spend.key_hash, Spend.deployment_id, func.sum(Spend.nanos))
        .where(Spend.month >= month)
        .group_by(Spend.key_hash, Spend.deployment_id)
    )
    return {(key, deployment): int(nanos) for key, deployment, nanos in rows}


async def litellm_between(litellm_db: AsyncSession, start: datetime, end: datetime) -> Amounts:
    # LiteLLM keeps UTC without a time zone, and has an index on "startTime" alone.
    rows = await litellm_db.execute(
        text(
            "SELECT api_key, coalesce(model_id, '') AS deployment, sum(spend) AS spend "
            'FROM "LiteLLM_SpendLogs" '
            'WHERE "startTime" >= :earliest AND "startTime" < :end AND "endTime" >= :start AND "endTime" < :end '
            "GROUP BY 1, 2 HAVING sum(spend) <> 0"
        ),
        {
            "earliest": (start - _LONGEST_CALL).replace(tzinfo=None),
            "start": start.replace(tzinfo=None),
            "end": end.replace(tzinfo=None),
        },
    )
    return {(row.api_key, row.deployment): round(row.spend * DOLLAR) for row in rows}


def _now() -> datetime:
    return datetime.now(UTC)


async def start(db: AsyncSession) -> str:
    now = _now()
    month = window(MONTH, None, now).month
    ledger = [[*who, nanos] for who, nanos in (await ledger_since(db, month)).items()]
    return json.dumps({"at": now.isoformat(), "month": month, "ledger": ledger})


def _dollars(nanos: int) -> str:
    return f"{'-' if nanos < 0 else ''}${abs(nanos) / DOLLAR:,.2f}"


async def _aliases(litellm_db: AsyncSession, keys: list[str]) -> Mapping[str, str]:
    rows = await litellm_db.execute(
        text('SELECT token, key_alias FROM "LiteLLM_VerificationToken" WHERE token = ANY(:keys)'), {"keys": keys}
    )
    return {row.token: row.key_alias or "-" for row in rows}


async def end(db: AsyncSession, litellm_db: AsyncSession, started: str) -> str:
    begun = json.loads(started)
    at, now = datetime.fromisoformat(begun["at"]), _now()
    before = {(key, deployment): nanos for key, deployment, nanos in begun["ledger"]}
    after, litellm = await ledger_since(db, begun["month"]), await litellm_between(litellm_db, at, now)
    found = differences(before, after, litellm)
    lines = [
        f"{at:%Y-%m-%d %H:%M} to {now:%Y-%m-%d %H:%M} UTC: "
        f"gateway {_dollars(sum(after.values()) - sum(before.values()))}, LiteLLM {_dollars(sum(litellm.values()))}",
        f"{len(found)} of {len(after.keys() | litellm.keys())} pairs of key and deployment "
        "differ by more than $0.01 and 1%",
    ]
    if found:
        aliases = await _aliases(litellm_db, [x.key_hash for x in found[:_PRINTED]])
        lines.append(f"{'gateway':>12} {'LiteLLM':>12} {'difference':>12}  key, its alias, deployment")
    for x in found[:_PRINTED]:
        amounts = " ".join(f"{_dollars(n):>12}" for n in (x.gateway, x.litellm, x.gateway - x.litellm))
        lines.append(f"{amounts}  {x.key_hash[:12]} {aliases.get(x.key_hash, '-')} {x.deployment_id or '-'}")
    if len(found) > _PRINTED:
        lines.append(f"... and {len(found) - _PRINTED} more")
    return "\n".join(lines)


async def _main(command: str) -> None:
    async with async_session_factory() as db, litellm_session_factory() as litellm_db:
        print(await start(db) if command == "start" else await end(db, litellm_db, sys.stdin.read()))


if __name__ == "__main__":
    if sys.argv[1:] not in (["start"], ["end"]):
        sys.exit(__doc__)
    asyncio.run(_main(sys.argv[1]))
