"""FastAPI application entry point for the LLM inference gateway.

A thin reverse proxy in front of the LiteLLM proxy that exposes a single
``/v1/*`` inference endpoint to SDK clients, deployed independently from the
management backend.
"""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app import ledger, metering, rate_limit, spend
from app.proxy import router as proxy_router


@asynccontextmanager
async def _lifespan(_: FastAPI) -> AsyncIterator[None]:
    if not rate_limit.is_enabled():
        yield
        return
    beside = [asyncio.create_task(ledger.run()), asyncio.create_task(spend.keep_up())]
    yield
    for task in beside:
        task.cancel()  # another gateway goes on with what it had in hand
    await metering.finish()
    await spend.close()


app = FastAPI(
    title="LLM Inference Gateway",
    description="Reverse proxy for LiteLLM /v1 inference endpoints",
    version="0.1.0",
    lifespan=_lifespan,
)

app.include_router(proxy_router)


@app.get("/health")
async def health() -> dict:
    return {"status": "ok"}
