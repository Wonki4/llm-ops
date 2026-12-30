"""The model board: one picture from the called name to the GPUs (Super User only).

It is made from what the worker stored. Opening the screen asks neither a cluster nor LiteLLM.
"""

from datetime import UTC, datetime

from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.deps import require_super_user
from app.config import settings
from app.db.models.custom_board_source import CustomBoardSource
from app.db.models.custom_external_serving import CustomExternalServing
from app.db.models.custom_input_rule import CustomInputRule
from app.db.models.custom_k8s_cluster import CustomK8sCluster
from app.db.models.custom_llmd_stack import CustomLlmdStack
from app.db.models.custom_model_deployment import CustomModelDeployment
from app.db.models.custom_user import CustomUser
from app.db.session import get_db
from app.services.board_clusters import DEFAULT, LITELLM, Read
from app.services.model_board import build_board

router = APIRouter(prefix="/api/admin/serving", tags=["model-board"])


@router.get("/board")
async def get_board(_: CustomUser = Depends(require_super_user), db: AsyncSession = Depends(get_db)) -> dict:
    stored = {row.source: row for row in await db.scalars(select(CustomBoardSource))}

    def read(source: str, name: str | None) -> Read:
        if not (row := stored.get(source)):
            return Read(source, name, None, None, None)
        return Read(source, name, row.seen_at, row.error, row.data, row.usage, row.usage_seen_at, row.usage_error)

    names = await db.execute(select(CustomK8sCluster.id, CustomK8sCluster.name).order_by(CustomK8sCluster.name))
    reads = [read(str(cluster_id), name) for cluster_id, name in names]
    if settings.kubeconfig_path or DEFAULT in stored:
        reads.append(read(DEFAULT, None))

    async def rows(model) -> list:
        return list(await db.scalars(select(model)))

    return build_board(
        read(LITELLM, None),
        reads,
        await rows(CustomInputRule),
        await rows(CustomModelDeployment),
        await rows(CustomExternalServing),
        await rows(CustomLlmdStack),
        datetime.now(UTC),
    )
