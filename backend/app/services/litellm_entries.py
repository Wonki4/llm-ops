"""One entry (model) of LiteLLM as its database has it."""

from sqlalchemy import text
from sqlalchemy.dialects.postgresql import JSONB

from app.db.session import litellm_session_factory

_ENTRY = text('SELECT litellm_params, model_info FROM "LiteLLM_ProxyModelTable" WHERE model_id = :model_id').columns(
    litellm_params=JSONB, model_info=JSONB
)


async def stored_entry(model_id: str) -> dict | None:
    """``litellm_params`` (its texts are encrypted, its numbers are not) and ``model_info``, or None without it.

    ``/model/info`` answers from the memory of one LiteLLM process, which can be 30 seconds behind the others:
    it may not have an entry yet, or still have one that is gone.
    """
    async with litellm_session_factory() as db:
        row = (await db.execute(_ENTRY, {"model_id": model_id})).mappings().first()
    return dict(row) if row else None
